"""The score strip along the top of the site: games being played now on the left, then the
next day of games, then the last week's results, newest first. `build` is the PWHL's;
`build_league` is any other league's; `combined` puts leagues side by side for the picker.

Read-only, from stored data only. Scores and the live status are as fresh as the worker's live
poll (`ingest.jobs.poll_live`, every 90 seconds). The game clock shown while a game is on is the
feed's own status ("In Progress (16:45 remaining in 3rd)", shown as "3rd 16:45"), so it moves
in those steps rather than ticking.
"""

import re
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from undertow.content.game_facts import Team, period_label, period_number
from undertow.content.game_review import eastern, time_text
from undertow.data.models import Game, ProTeam, SkaterGameStats
from undertow.data.models.competition import PWHL_ID
from undertow.data.scope import competition_id

CACHE_SECONDS = 20  # every page asks for the strip; one read serves them all for a few seconds
LOOKAHEAD_DAYS = 7  # how far ahead the next day of games is looked for
RESULT_DAYS = 7  # how far back results go
FINAL_TAGS = {"OT": "Final/OT", "SO": "Final/SO"}
# Status text that says nothing about where a live game is: a start time, or a bare "not started".
_NO_CLOCK = re.compile(r"^\s*(\d{1,2}:\d{2}\s*[ap]m\b.*|not started|scheduled|tbd)?\s*$", re.I)
# The feed's live status, seen Dec 13, 2026: "In Progress (16:45 remaining in 3rd)", and in
# overtime a period name such as "1st OT", so the whole name up to the bracket is read.
_CLOCK = re.compile(r"(\d{1,2}:\d{2}) remaining in ([^)]+)", re.I)


def period_name(raw: str) -> str:
    """The feed's period name, short: "3rd"; overtime as "OT", a second one as "2OT"."""
    number = period_number(raw)
    if number is not None:
        return period_label(number)
    return "Shootout" if re.search(r"shoot", raw, re.I) else raw.strip()


@dataclass(frozen=True)
class Tile:
    game_id: int
    state: str  # final / live / upcoming
    away: Team
    home: Team
    away_score: int | None  # None before the game starts
    home_score: int | None
    label: str  # "Final/OT", "2nd period", "Sat 7:00 PM ET"
    href: str | None  # pre-game, gamecast while live, then the Game in Review once there is one
    league: str = "pwhl"  # the league's slug, for the picker
    league_name: str = "PWHL"
    start_utc: datetime | None = None  # for ordering leagues together

    @property
    def winner(self) -> int | None:
        if self.state != "final" or self.away_score == self.home_score:
            return None
        return self.away.id if self.away_score > self.home_score else self.home.id


@dataclass(frozen=True)
class Scoreboard:
    tiles: list[Tile]

    @property
    def live(self) -> bool:
        return any(t.state == "live" for t in self.tiles)


def live_label(status_text: str) -> str:
    """What a game being played shows beside its score: "3rd 16:45", "End of 2nd" when the
    period's clock has run out (an intermission), the feed's own words when they are in another
    form, or plain "Live" when the feed has nothing better yet."""
    text = " ".join(status_text.split())
    if _NO_CLOCK.match(text) or text.lower().startswith("final"):
        return "Live"
    clock = _CLOCK.search(text)
    if clock:
        left, raw = clock.groups()
        period = period_name(raw)
        return f"End of {period}" if left in ("0:00", "00:00") else f"{period} {left}"
    return text


def upcoming_label(start_utc: datetime, now: datetime) -> str:
    """'7:00 PM ET' for a game later today, else 'Sat 7:00 PM ET' (Eastern days)."""
    if eastern(start_utc).date() == eastern(now).date():
        return time_text(start_utc)
    return f"{eastern(start_utc):%a} {time_text(start_utc)}"


def build(session: Session, now: datetime | None = None, url_prefix: str = "/pwhl") -> Scoreboard:
    """Games being played now, then the next Eastern day with games to come, then results from
    the last `RESULT_DAYS` days, newest first."""
    now = now or datetime.now(UTC)
    teams = {
        t.id: Team(id=t.id, code=t.code, name=t.name, city=t.city)
        for t in session.scalars(select(ProTeam).where(ProTeam.competition_id == PWHL_ID))
    }
    live = list(
        session.scalars(
            select(Game)
            .where(Game.competition_id == PWHL_ID, Game.status == "live", Game.start_utc <= now)
            .order_by(Game.start_utc, Game.id)
        )
    )
    finals = list(
        session.scalars(
            select(Game)
            .where(
                Game.competition_id == PWHL_ID,
                Game.status == "final",
                Game.start_utc <= now,
                Game.start_utc >= now - timedelta(days=RESULT_DAYS),
            )
            .order_by(Game.start_utc.desc(), Game.id.desc())
        )
    )
    later = list(
        session.scalars(
            select(Game)
            .where(
                Game.competition_id == PWHL_ID,
                Game.status != "final",
                Game.start_utc > now - timedelta(hours=6),
                Game.start_utc <= now + timedelta(days=LOOKAHEAD_DAYS),
            )
            .order_by(Game.start_utc, Game.id)
        )
    )
    # A game whose start has passed but the poll has not yet seen begin is still "coming up";
    # one the schedule left behind (postponed, never played) drops off after a few hours.
    later = [g for g in later if g.status == "scheduled"]
    if later:
        # Today's remaining games, else the next day that has any.
        first_day = eastern(later[0].start_utc).date()
        later = [g for g in later if eastern(g.start_utc).date() == first_day]
    boxed = set(
        session.scalars(
            select(SkaterGameStats.game_id)
            .where(SkaterGameStats.game_id.in_([g.id for g in finals]))
            .distinct()
        )
    )

    tiles = []
    for g in [*live, *later, *finals]:
        if g.home_team_id not in teams or g.away_team_id not in teams:
            continue
        if g.status == "final":
            state = "final"
            label = FINAL_TAGS.get(g.result_type or "", "Final")
            href = f"{url_prefix}/games/{g.id}" if g.id in boxed else None
        elif g.status == "live":
            # The gamecast: the same address becomes the review at the final horn.
            state, label = "live", live_label(g.status_text)
            href = f"{url_prefix}/games/{g.id}"
        else:
            # The pre-game page: games on the strip have one.
            state, label = "upcoming", upcoming_label(g.start_utc, now)
            href = f"{url_prefix}/games/{g.id}"
        shown = state != "upcoming"
        tiles.append(
            Tile(
                game_id=g.id,
                state=state,
                away=teams[g.away_team_id],
                home=teams[g.home_team_id],
                away_score=g.away_goals if shown else None,
                home_score=g.home_goals if shown else None,
                label=label,
                href=href,
                start_utc=g.start_utc,
            )
        )
    return Scoreboard(tiles)


UNDER_WAY_FOR = timedelta(hours=4)  # a match with no result yet counts as being played this long


def build_league(session: Session, slug: str, name: str, now: datetime | None = None) -> Scoreboard:
    """The same three groups for a league read from a schedule (LOVB, MLV). Its results arrive
    when a match ends, so a match being played shows "Under way" and no score."""
    now = now or datetime.now(UTC)
    comp = competition_id(session, slug)
    if comp is None:
        return Scoreboard([])
    teams = {
        t.id: Team(id=t.id, code=t.code, name=t.name, city=t.city)
        for t in session.scalars(select(ProTeam).where(ProTeam.competition_id == comp))
    }
    games = list(
        session.scalars(
            select(Game)
            .where(
                Game.competition_id == comp,
                Game.start_utc >= now - timedelta(days=RESULT_DAYS),
                Game.start_utc <= now + timedelta(days=LOOKAHEAD_DAYS),
            )
            .order_by(Game.start_utc, Game.id)
        )
    )
    finals = [g for g in games if g.status == "final" and g.start_utc <= now][::-1]
    open_ = [g for g in games if g.status != "final"]
    live = [g for g in open_ if g.start_utc <= now < g.start_utc + UNDER_WAY_FOR]
    later = [g for g in open_ if g.start_utc > now]
    if later:
        first_day = eastern(later[0].start_utc).date()
        later = [g for g in later if eastern(g.start_utc).date() == first_day]
    tiles = []
    for state, group in (("live", live), ("upcoming", later), ("final", finals)):
        for g in group:
            if g.home_team_id not in teams or g.away_team_id not in teams:
                continue
            label = {"live": "Under way", "final": "Final"}.get(state) or upcoming_label(
                g.start_utc, now
            )
            tiles.append(
                Tile(
                    game_id=g.id,
                    state=state,
                    away=teams[g.away_team_id],
                    home=teams[g.home_team_id],
                    away_score=g.away_goals if state == "final" else None,
                    home_score=g.home_goals if state == "final" else None,
                    label=label,
                    href=f"/{slug}/games/{g.id}",
                    league=slug,
                    league_name=name,
                    start_utc=g.start_utc,
                )
            )
    return Scoreboard(tiles)


def combined(boards: list[Scoreboard]) -> Scoreboard:
    """Several leagues as one strip: everything being played, then what is next by start time,
    then results, newest first."""
    tiles = [t for board in boards for t in board.tiles]
    far = datetime.max.replace(tzinfo=UTC)

    def of(state: str, newest_first: bool = False) -> list[Tile]:
        rows = [t for t in tiles if t.state == state]
        return sorted(rows, key=lambda t: t.start_utc or far, reverse=newest_first)

    return Scoreboard([*of("live"), *of("upcoming"), *of("final", newest_first=True)])


_lock = threading.Lock()
_cached: tuple[float, Scoreboard] | None = None


def get(session: Session) -> Scoreboard:
    """`build`, kept for a few seconds so a busy minute reads the database once."""
    global _cached
    with _lock:
        if _cached is not None and time.monotonic() < _cached[0]:
            return _cached[1]
    board = build(session)
    with _lock:
        _cached = (time.monotonic() + CACHE_SECONDS, board)
    return board


_league_cache: dict[str, tuple[float, Scoreboard]] = {}


def get_league(session: Session, slug: str, name: str) -> Scoreboard:
    """`build_league`, kept for the same few seconds."""
    with _lock:
        hit = _league_cache.get(slug)
        if hit is not None and time.monotonic() < hit[0]:
            return hit[1]
    board = build_league(session, slug, name)
    with _lock:
        _league_cache[slug] = (time.monotonic() + CACHE_SECONDS, board)
    return board


def clear_cache() -> None:
    global _cached
    with _lock:
        _cached = None
        _league_cache.clear()
