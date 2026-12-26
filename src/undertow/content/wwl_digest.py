"""What We Learned: the weekly data digest behind Megan's video series, and its takes.

The video gives one take per team for a stretch of games. This module does the number work so
the takes can be written (by Megan, or drafted by Claude for her to rewrite): `build_digest` reads
every finished game in a window from the database, through the same `load_facts` and
`build_review` the Game in Review uses, and lays out per team its games, its record, last
season's baseline, its playoff chances and every take already logged for it. Nothing here reads
the feed.

The takes themselves live in `docs/what_we_learned/LOG.md` (one entry per window, written by a
person). Once an entry is final, `write_takes` copies its takes into `content/takes.json`, so each
shows on the review page of the game it is about. Takes are never generated here.

    uv run python -m undertow.content.wwl_digest                  # since the last logged entry
    uv run python -m undertow.content.wwl_digest --since 2026-12-05 --until 2026-12-07
    uv run python -m undertow.content.wwl_digest --write-takes    # latest entry -> takes.json
"""

import argparse
import json
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from undertow.content import highlights_job
from undertow.content import takes as takes_module
from undertow.content.game_facts import GameFacts, load_facts
from undertow.content.game_review import EASTERN, build_review, eastern
from undertow.data.models import Game, GoalieGameStats, ProTeam, Season, SkaterGameStats
from undertow.data.models.competition import PWHL_ID
from undertow.predict import read

REPO_ROOT = Path(__file__).resolve().parents[3]
LOG_PATH = REPO_ROOT / "docs" / "what_we_learned" / "LOG.md"
TAKE_LINE = re.compile(r"-\s*\*\*([A-Z]{2,3})\*\*\s*(?:\[[^\]]*\])?\s*[—-]\s*(.+)")
ENTRY_END = re.compile(r"→\s*(\d{4}-\d{2}-\d{2})\)")
CLIP_GAME = re.compile(r"Clip:\s*([A-Z]{2,3})\s*@\s*([A-Z]{2,3})")


# ── The log (pure) ─────────────────────────────────────────────────────────────


def last_logged_until(log: str) -> date | None:
    """The latest window end in the log; entries are headed "## Title (start → end)"."""
    ends = ENTRY_END.findall(log)
    return max(date.fromisoformat(d) for d in ends) if ends else None


def entries(log: str) -> list[tuple[str, str]]:
    """(title, body) for every entry, oldest first. The format notes above the first entry are
    not an entry, even though they show the shape of one."""
    out: list[tuple[str, str]] = []
    for chunk in re.split(r"^## ", log, flags=re.M)[1:]:
        title, _, body = chunk.partition("\n")
        if ENTRY_END.search(title):
            out.append((title.strip(), body))
    return out


def prior_takes(log: str) -> dict[str, list[str]]:
    """Team code -> ['<entry title>: <take>', ...] from every logged entry, oldest first."""
    out: dict[str, list[str]] = defaultdict(list)
    for title, body in entries(log):
        for line in body.splitlines():
            m = TAKE_LINE.match(line)
            if m:
                out[m.group(1)].append(f"{title}: {m.group(2).strip()}")
    return out


# ── Games and records (pure) ───────────────────────────────────────────────────


@dataclass(frozen=True)
class Result:
    game_id: int
    day: date  # Eastern
    away: str
    home: str
    away_goals: int
    home_goals: int
    tag: str  # "", "OT" or "SO"

    def involves(self, code: str) -> bool:
        return code in (self.away, self.home)

    def side(self, code: str) -> tuple[int, int, bool]:
        """(goals for, goals against, at home) from `code`'s side."""
        if code == self.home:
            return self.home_goals, self.away_goals, True
        return self.away_goals, self.home_goals, False


def game_text(code: str, r: Result) -> str:
    """'W 4-2 vs OTT', 'L 1-2 (SO) @ TOR': the team's goals first, vs at home, @ on the road."""
    gf, ga, home = r.side(code)
    opponent = r.away if home else r.home
    tag = f" ({r.tag})" if r.tag else ""
    return f"{'W' if gf > ga else 'L'} {gf}-{ga}{tag} {'vs' if home else '@'} {opponent}"


def points(code: str, results: list[Result]) -> int:
    """Standings points: 3 for a regulation win, 2 for an OT or shootout win, 1 for an OT or
    shootout loss (the same rule as `predict.standings`)."""
    total = 0
    for r in results:
        if r.involves(code):
            gf, ga, _ = r.side(code)
            total += (2 if r.tag else 3) if gf > ga else (1 if r.tag else 0)
    return total


def record(code: str, results: list[Result]) -> str:
    """W-L-OTL; overtime and shootout losses count in the third number."""
    wins = losses = otl = 0
    for r in results:
        if not r.involves(code):
            continue
        gf, ga, _ = r.side(code)
        if gf > ga:
            wins += 1
        elif r.tag:
            otl += 1
        else:
            losses += 1
    return f"{wins}-{losses}-{otl}"


def games_line(code: str, results: list[Result]) -> str:
    """The on-screen line: 'Games: 2-1-0 · W 4-2 vs OTT · ...', the team's games oldest first."""
    mine = sorted((r for r in results if r.involves(code)), key=lambda r: (r.day, r.game_id))
    return " · ".join([f"Games: {record(code, mine)}", *(game_text(code, r) for r in mine)])


# ── Takes for the site (pure) ──────────────────────────────────────────────────


def entry_takes(body: str, results: list[Result]) -> dict[int, list[tuple[str, str]]]:
    """Game id -> [(team, take)] for one log entry.

    A take belongs to the game its `Clip:` line names (`HAM @ TOR, ...`). With no clip, or a clip
    that matches none of the team's games, it goes on the team's last game of the window. A team
    with no game in the window is left out.
    """
    out: dict[int, list[tuple[str, str]]] = defaultdict(list)
    current: tuple[str, str] | None = None
    clip: tuple[str, str] | None = None

    def place() -> None:
        if current is None:
            return
        team, text_ = current
        mine = sorted((r for r in results if r.involves(team)), key=lambda r: (r.day, r.game_id))
        if not mine:
            return
        picked = [r for r in mine if clip and (r.away, r.home) == clip]
        out[(picked or mine)[-1].game_id].append((team, text_))

    for line in body.splitlines():
        m = TAKE_LINE.match(line)
        if m:
            place()
            current, clip = (m.group(1), m.group(2).strip()), None
            continue
        c = CLIP_GAME.search(line)
        if c and current is not None:
            clip = (c.group(1), c.group(2))
    place()
    return dict(out)


def merge_takes(existing: dict, new: dict[int, list[tuple[str, str]]]) -> dict:
    """`takes.json` with `new` added. A team's take for a game replaces the one it had there;
    other teams' takes and every other game stay as they were."""
    merged = dict(existing)
    for game_id, pairs in new.items():
        key = str(game_id)
        kept = [t for t in merged.get(key, []) if t["team"] not in {team for team, _ in pairs}]
        merged[key] = kept + [{"team": team, "text": text_} for team, text_ in pairs]
    about = {k: v for k, v in merged.items() if k.startswith("_")}
    games = sorted((k for k in merged if not k.startswith("_")), key=int)
    return {**about, **{k: merged[k] for k in games}}


def takes_json_text(data: dict) -> str:
    """The file as people edit it: one take per line."""
    lines = ["{"]
    items = list(data.items())
    for i, (key, value) in enumerate(items):
        end = "," if i < len(items) - 1 else ""
        if isinstance(value, list):
            lines.append(f"  {json.dumps(key)}: [")
            for j, take in enumerate(value):
                comma = "," if j < len(value) - 1 else ""
                lines.append(f"    {json.dumps(take, ensure_ascii=False)}{comma}")
            lines.append(f"  ]{end}")
        else:
            lines.append(f"  {json.dumps(key)}: {json.dumps(value, ensure_ascii=False)}{end}")
    lines.append("}")
    return "\n".join(lines) + "\n"


# ── Reading the database ───────────────────────────────────────────────────────


def regular_seasons(session: Session) -> list[Season]:
    """The PWHL's regular seasons, oldest first."""
    return list(
        session.scalars(
            select(Season)
            .where(
                Season.competition_id == PWHL_ID,
                Season.is_playoff.is_(False),
                Season.name.ilike("%regular season%"),
            )
            .order_by(Season.start_date, Season.id)
        )
    )


def _window(since: date, until: date) -> tuple[datetime, datetime]:
    start = datetime.combine(since, time.min, tzinfo=EASTERN)
    return start, datetime.combine(until + timedelta(days=1), time.min, tzinfo=EASTERN)


def results(
    session: Session, season_id: int, since: date | None = None, until: date | None = None
) -> list[Result]:
    codes = dict(session.execute(select(ProTeam.id, ProTeam.code)).tuples().all())
    query = select(Game).where(Game.season_id == season_id, Game.status == "final")
    if since and until:
        start, end = _window(since, until)
        query = query.where(Game.start_utc >= start, Game.start_utc < end)
    out = []
    for g in session.scalars(query.order_by(Game.start_utc, Game.id)):
        tag = g.result_type if g.result_type in ("OT", "SO") else ""
        out.append(
            Result(
                g.id,
                eastern(g.start_utc).date(),
                codes.get(g.away_team_id, "?"),
                codes.get(g.home_team_id, "?"),
                g.away_goals,
                g.home_goals,
                tag,
            )
        )
    return out


def _shots(session: Session, game_ids: list[int]) -> dict[tuple[int, str], int]:
    rows = session.execute(
        select(SkaterGameStats.game_id, ProTeam.code, func.sum(SkaterGameStats.shots))
        .join(ProTeam, ProTeam.id == SkaterGameStats.team_id)
        .where(SkaterGameStats.game_id.in_(game_ids))
        .group_by(SkaterGameStats.game_id, ProTeam.code)
    )
    return {(g, c): int(n or 0) for g, c, n in rows}


def team_line(code: str, games: list[Result], shots: dict[tuple[int, str], int]) -> str:
    """'2-1-0 (6 pts, 67% of max) · GF/GP 3.00 · GA/GP 1.67 · SF/GP 31.0 · SA/GP 24.3'."""
    mine = [r for r in games if r.involves(code)]
    if not mine:
        return "—"
    gf = ga = sf = sa = 0
    for r in mine:
        f, a, home = r.side(code)
        gf, ga = gf + f, ga + a
        sf += shots.get((r.game_id, code), 0)
        sa += shots.get((r.game_id, r.away if home else r.home), 0)
    gp, pts = len(mine), points(code, mine)
    return (
        f"{record(code, mine)} ({pts} pts, {pts / (3 * gp):.0%} of max) · "
        f"GF/GP {gf / gp:.2f} · GA/GP {ga / gp:.2f} · SF/GP {sf / gp:.1f} · SA/GP {sa / gp:.1f}"
    )


def _earlier_games(session: Session, model, player_ids: set[int], seasons: list[int]):
    if not player_ids or not seasons:
        return {}
    rows = session.execute(
        select(model.player_id, func.count(func.distinct(model.game_id)))
        .join(Game, Game.id == model.game_id)
        .where(model.player_id.in_(player_ids), Game.season_id.in_(seasons))
        .group_by(model.player_id)
    )
    return dict(rows.tuples().all())


def _goalie_careers(session: Session, player_ids: set[int], seasons: list[int]):
    if not player_ids or not seasons:
        return {}
    rows = session.execute(
        select(
            GoalieGameStats.player_id,
            func.count(func.distinct(GoalieGameStats.game_id)),
            func.sum(GoalieGameStats.saves),
            func.sum(GoalieGameStats.shots_against),
        )
        .join(Game, Game.id == GoalieGameStats.game_id)
        .where(
            GoalieGameStats.player_id.in_(player_ids),
            Game.season_id.in_(seasons),
            GoalieGameStats.toi_seconds > 0,
        )
        .group_by(GoalieGameStats.player_id)
    )
    return {p: (gp, (sv / sa) if sa else None) for p, gp, sv, sa in rows}


def _last_team(session: Session, player_ids: set[int], season_id: int | None) -> dict[int, str]:
    """Player id -> the team they played most games for in `season_id`."""
    if not player_ids or season_id is None:
        return {}
    rows = session.execute(
        select(SkaterGameStats.player_id, ProTeam.code, func.count())
        .join(Game, Game.id == SkaterGameStats.game_id)
        .join(ProTeam, ProTeam.id == SkaterGameStats.team_id)
        .where(SkaterGameStats.player_id.in_(player_ids), Game.season_id == season_id)
        .group_by(SkaterGameStats.player_id, ProTeam.code)
        .order_by(func.count().desc())
    )
    out: dict[int, str] = {}
    for player_id, code, _ in rows:
        out.setdefault(player_id, code)
    return out


# ── The digest ─────────────────────────────────────────────────────────────────


YOUTUBE_WATCH = "https://www.youtube.com/watch?v="


def highlight_line(h: highlights_job.PageHighlight | None) -> str:
    """The game's official highlight video, as the Game in Review shows it, for the clip list."""
    if h is None:
        return "- Highlights: could not be read"
    if h.state == "video":
        return f"- Highlights: {YOUTUBE_WATCH}{h.video_id} ({h.credit.removesuffix('.')})"
    if h.state == "none":
        return "- Highlights: none posted by the league or either team"
    return "- Highlights: not posted yet"


def _game_section(facts: GameFacts, conference: dict[str, str], notes) -> list[str]:
    review = build_review(facts)
    away, home = facts.away.code, facts.home.code
    tag = review.result_tag
    ca, ch = conference.get(away, "?"), conference.get(home, "?")
    kind = f"{ch} conference game" if ca == ch else f"cross-conference: {away} {ca} vs {home} {ch}"
    day = eastern(facts.start_utc).date().isoformat()
    score = f"{away} {facts.away_goals} @ {home} {facts.home_goals}{f' ({tag})' if tag else ''}"
    out = [f"### {day} — {score}  [game {facts.game_id} · {kind}]"]
    out.append(f"- Venue: {facts.venue or '—'} · Attendance: {review.attendance or '—'}")
    out.append(highlight_line(notes["highlight"](facts.game_id)))
    stats = {s.team.code: s for s in review.team_stats or []}
    for team in (facts.away, facts.home):
        s = stats.get(team.code)
        parts = []
        if s is not None:
            by_period = "/".join(str(n) for n in s.shots_by_period or [])
            parts.append(f"shots {s.shots}" + (f" (by period {by_period})" if by_period else ""))
            if s.power_play:
                parts.append(f"PP {s.power_play[0]}/{s.power_play[1]}")
            if s.faceoff_pct is not None:
                parts.append(f"FO {s.faceoff_pct}%")
            parts.append(f"hits {s.hits}")
        goalies = [g for g in facts.goalies if g.team_id == team.id and g.toi_seconds > 0]
        parts.append("G: " + "; ".join(notes["goalie"](g) for g in goalies))
        out.append(f"- **{team.code}**: " + " · ".join(parts))
    codes = {facts.away.id: away, facts.home.id: home}
    for g in facts.summary.goals if facts.summary else []:
        team = codes.get(g.team_id, "?")
        assists = f" ({', '.join(g.assists)})" if g.assists else " (unassisted)"
        tags = f" [{','.join(g.tags)}]" if g.tags else ""
        extra = notes["scorer"](g.scorer_id, team)
        out.append(
            f"  - P{g.period} {g.seconds // 60}:{g.seconds % 60:02d} **{team}** {g.scorer}"
            f"{assists}{tags}{f' — {extra}' if extra else ''}"
        )
    if review.shootout_text:
        out.append(f"- Shootout: {review.shootout_text}")
    if review.stars:
        out.append("- Stars: " + ", ".join(f"{n} ({c})" for n, c in review.stars))
    lines = [s.sentence for s in [*review.storylines, *review.more_storylines]]
    if lines:
        out.append("- Storylines (from the Game in Review):")
        out += [f"  - {line}" for line in lines]
    for problem in review.problems:
        out.append(f"- Data check failed (don't quote the affected numbers): {problem}")
    out.append("")
    return out


def build_digest(session: Session, season_id: int, since: date, until: date, log: str) -> str:
    earlier = earlier_seasons(regular_seasons(session), season_id)
    previous = earlier[-1] if earlier else None
    window = results(session, season_id, since, until)
    if not window:
        return f"No finished games in season {season_id} between {since} and {until}."

    facts = [f for f in (load_facts(session, r.game_id) for r in window) if f is not None]
    teams = {
        t.code: t for t in session.scalars(select(ProTeam).where(ProTeam.competition_id == PWHL_ID))
    }
    conference = {code: t.conference or "?" for code, t in teams.items()}

    scorers = {g.scorer_id for f in facts for g in (f.summary.goals if f.summary else [])}
    goalie_ids = {g.player_id for f in facts for g in f.goalies}
    earlier_gp = _earlier_games(session, SkaterGameStats, scorers, earlier)
    last_team = _last_team(session, scorers, previous)
    careers = _goalie_careers(session, goalie_ids, earlier)

    def scorer_note(player_id: int, team: str) -> str:
        notes = []
        if earlier_gp.get(player_id, 0) == 0:
            notes.append("no prior PWHL reg-season games in DB")
        was = last_team.get(player_id)
        if was and was != team:
            notes.append(f"was {was} last season")
        return "; ".join(notes)

    def goalie_note(g) -> str:
        text_ = f"{g.name} {g.saves}/{g.shots_against}"
        if g.shots_against:
            text_ += f" ({g.saves / g.shots_against:.3f})"
        gp, sv = careers.get(g.player_id, (0, None))
        if gp and sv is not None:
            return text_ + f" [career {gp} GP, {sv:.3f}]"
        return text_ + " [first PWHL reg-season start]"

    def highlight(game_id: int) -> highlights_job.PageHighlight | None:
        try:
            return highlights_job.for_page(session, game_id)
        except Exception:  # a missing video must never stop the digest
            session.rollback()
            return None

    notes = {"scorer": scorer_note, "goalie": goalie_note, "highlight": highlight}
    out = [f"# What We Learned — data digest ({since} → {until})", ""]
    out.append(
        f"{len(window)} games. Baseline = the previous regular season (id {previous}). "
        "Playoff chances = the site's latest season simulation."
    )
    out += ["", "## Games"]
    for f in facts:
        out += _game_section(f, conference, notes)

    season = results(session, season_id, until=None)
    season = [r for r in season if r.day <= until]
    prev_games = results(session, previous) if previous else []
    shots = _shots(session, [r.game_id for r in [*season, *prev_games]])
    race = read.playoff_race(session, season_id)
    odds = {row.code: row for row in race.rows} if race else {}
    takes = prior_takes(log)
    played = {code for r in window for code in (r.away, r.home)}

    in_season = {code for r in season for code in (r.away, r.home)}
    for conf in sorted({conference.get(c, "?") for c in played}):
        members = sorted(
            (c for c, k in conference.items() if k == conf and c in in_season),
            key=lambda c: (-points(c, season), c),
        )
        out.append(f"## Teams — {conf}")
        table = ", ".join(f"{c} {points(c, season)}" for c in members)
        out.append(f"Conference standings to date: {table}")
        out.append("")
        for code in [c for c in members if c in played]:
            out.append(f"### {code}")
            out.append(f"- {games_line(code, window)}")
            out.append(f"- Window: {team_line(code, window, shots)}{_special_teams(code, facts)}")
            out.append(f"- Season to date: {team_line(code, season, shots)}")
            last = team_line(code, prev_games, shots)
            out.append(f"- Last season: {last if last != '—' else 'no games (expansion team)'}")
            row = odds.get(code)
            if row is not None:
                out.append(
                    f"- Playoff chances: {row.playoff_pct:.0f}% · projected "
                    f"{row.proj_points:.0f} pts ({row.proj_points_lo}–{row.proj_points_hi})"
                )
            out.append("- Previous takes:" if takes.get(code) else "- Previous takes: none")
            out += [f"  - {t}" for t in takes.get(code, [])]
            out.append("")
    return "\n".join(out)


def earlier_seasons(seasons: list[Season], season_id: int) -> list[int]:
    """Ids of the regular seasons before `season_id`, oldest first."""
    current = next((s for s in seasons if s.id == season_id), None)

    def before(s: Season) -> bool:
        if current is None or current.start_date is None or s.start_date is None:
            return s.id < season_id
        return s.start_date < current.start_date

    return [s.id for s in seasons if s.id != season_id and before(s)]


def _special_teams(code: str, facts: list[GameFacts]) -> str:
    pp_goals = pp_chances = pk_against = pk_chances = 0
    for f in facts:
        if f.summary is None or code not in (f.away.code, f.home.code):
            continue
        mine = f.home if f.home.code == code else f.away
        other = f.away if mine is f.home else f.home
        g, c = f.summary.power_plays.get(mine.id, (0, 0))
        og, oc = f.summary.power_plays.get(other.id, (0, 0))
        pp_goals, pp_chances = pp_goals + g, pp_chances + c
        pk_against, pk_chances = pk_against + og, pk_chances + oc
    if not pp_chances and not pk_chances:
        return ""
    return f" · PP {pp_goals}/{pp_chances} · PK {pk_chances - pk_against}/{pk_chances}"


# ── Command line ───────────────────────────────────────────────────────────────


def write_takes(log: str, session: Session, season_id: int, title: str | None = None) -> str:
    """Copy one log entry's takes (the latest, or the one named) into `takes.json`."""
    found = entries(log)
    if title:
        found = [e for e in found if e[0].startswith(title)]
    if not found:
        return "No matching entry in the log."
    entry_title, body = found[-1]
    end = ENTRY_END.search(entry_title)
    start = re.search(r"\((\d{4}-\d{2}-\d{2})", entry_title)
    if not (start and end):
        return f"Entry '{entry_title}' has no date range."
    window = results(
        session, season_id, date.fromisoformat(start.group(1)), date.fromisoformat(end.group(1))
    )
    placed = entry_takes(body, window)
    path = takes_module.TAKES_PATH
    path.write_text(takes_json_text(merge_takes(json.loads(path.read_text()), placed)))
    takes_module._all.cache_clear()
    count = sum(len(v) for v in placed.values())
    return f"Wrote {count} takes from '{entry_title}' to {path.name} ({len(placed)} games)."


def main() -> None:
    from undertow.config import get_settings
    from undertow.data.session import session_factory

    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--since", type=date.fromisoformat)
    ap.add_argument("--until", type=date.fromisoformat)
    ap.add_argument("--log", type=Path, default=LOG_PATH)
    ap.add_argument("--season", type=int, help="season id (default: the ingested season)")
    ap.add_argument(
        "--write-takes",
        nargs="?",
        const="",
        metavar="TITLE",
        help="copy the latest log entry (or the one whose title starts with TITLE) "
        "into content/takes.json instead of printing a digest",
    )
    args = ap.parse_args()

    season_id = args.season or get_settings().season_ids[0]
    log = args.log.read_text(encoding="utf-8") if args.log.exists() else ""
    with session_factory()() as session:
        if args.write_takes is not None:
            print(write_takes(log, session, season_id, args.write_takes or None))
            return
        until = args.until or eastern(datetime.now(UTC)).date()
        since = args.since
        if since is None:
            last = last_logged_until(log)
            since = last + timedelta(days=1) if last else until - timedelta(days=7)
        print(build_digest(session, season_id, since, until, log))


if __name__ == "__main__":
    main()
