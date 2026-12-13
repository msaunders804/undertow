"""The pre-game page: everything worth knowing before a game starts, as templated sentences
from stored numbers. Nothing is predicted here except the stored pre-game win chance, which the
web layer passes in when the predictions page is on.

What it tells:
- What's at stake. In the regular season: each team's record and place, and what a regulation
  win would do to the standings. In the playoffs: which game of the series this is, the series
  score, and whether a team can win the series or would be knocked out.
- How the teams have met: earlier games of a playoff series, this season's series, the all-time
  record between them (every season we hold), and the last meeting with its top storyline.
- Form: each team's last five results and any run of wins or losses.
- Who is hot: points over the team's last five games and point streaks; and who has done well
  against this opponent before (any season, any team they played for).
- Goalies: who has started lately and how they did. The feed names no starter, so neither do we.
- Strength against strength: the team-page measures side by side, and the "swing it / seal it"
  sentences (`game_changer`).

Shown for games on the score strip (the web layer checks), and folded into the gamecast once the
game starts. Reads the database once per game per few minutes (`get`); everything else is pure.
"""

import threading
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from undertow.content import game_review, team_profile
from undertow.content.game_changer import GameChangers, game_changers
from undertow.content.game_facts import Team, venue_name
from undertow.content.game_review import day_text, eastern, time_text
from undertow.content.team_profile import Measure, count, ordinal
from undertow.data.models import Game, GoalieGameStats, Player, ProTeam, Season, SkaterGameStats
from undertow.data.models.competition import PWHL_ID
from undertow.predict.standings import TeamLine, rank, table

CACHE_SECONDS = 300  # nothing here changes between polls; a result elsewhere can wait minutes
FORM_GAMES = 5  # "last five" for results, hot players and goalies
HOT_PLAYERS = 3
HOT_MIN_POINTS = 3  # points over the last five games to count as hot
STREAK_MIN = 3  # games in a row with a point worth naming
VS_PLAYERS = 3
VS_MIN_GAMES = 2
VS_MIN_POINTS = 2
# Every PWHL playoff series so far has been best of five. A named setting, not a guess spread
# through the code: change it here if the league changes the format.
PLAYOFF_SERIES_WINS = 3


# ---------------------------------------------------------------- the page's pieces


@dataclass(frozen=True)
class Meeting:
    """A finished game between the two teams."""

    game_id: int
    day: date
    season_name: str
    playoff: bool
    away_id: int
    home_id: int
    away_code: str
    home_code: str
    away_goals: int
    home_goals: int
    kind: str  # REG / OT / SO
    reviewed: bool  # has a Game in Review to link to

    @property
    def winner_id(self) -> int:
        return self.home_id if self.home_goals > self.away_goals else self.away_id

    @property
    def score(self) -> str:
        extra = f" ({self.kind})" if self.kind in ("OT", "SO") else ""
        return f"{self.away_code} {self.away_goals}, {self.home_code} {self.home_goals}{extra}"


@dataclass(frozen=True)
class FormGame:
    game_id: int
    day: date
    opponent_code: str
    home: bool
    goals_for: int
    goals_against: int
    kind: str
    playoff: bool

    @property
    def won(self) -> bool:
        return self.goals_for > self.goals_against

    @property
    def letter(self) -> str:
        if self.won:
            return "W"
        return "OTL" if self.kind in ("OT", "SO") else "L"

    @property
    def label(self) -> str:
        extra = {"OT": " in overtime", "SO": " in a shootout"}.get(self.kind, "")
        where = "vs" if self.home else "at"
        result = "Won" if self.won else "Lost"
        return f"{result} {self.goals_for}-{self.goals_against}{extra} {where} {self.opponent_code}"


@dataclass(frozen=True)
class PlayerNote:
    player_id: int
    name: str
    pos: str
    text: str  # "6 points (2 goals, 4 assists) in the last 5 games; a point in 4 straight"


@dataclass(frozen=True)
class GoalieNote:
    player_id: int
    name: str
    text: str  # "Started 4 of the last 5: 3 wins, .932 save percentage"


@dataclass(frozen=True)
class Side:
    team: Team
    record: str  # one sentence on the record and place, or "" before the season starts
    form: list[FormGame]  # newest first
    form_text: str
    hot: list[PlayerNote]
    versus: list[PlayerNote]  # good against this opponent before
    goalies: list[GoalieNote]
    stakes: str  # what a win would change, or ""
    measures: tuple[Measure, ...] = ()


@dataclass(frozen=True)
class Series:
    """A playoff series between the two teams: where it stands before this game."""

    game_number: int
    wins: dict[int, int]
    wins_needed: int
    games: list[Meeting]  # oldest first
    text: str  # "Ottawa lead the series 2-1."
    stakes: str  # "A win sends Ottawa through. Lose, and Hamilton's season is over."


@dataclass(frozen=True)
class Matchup:
    """One measure, both teams: the team pages' numbers side by side."""

    label: str
    tip: str
    away: Measure
    home: Measure


@dataclass(frozen=True)
class Pregame:
    game_id: int
    away: Team
    home: Team
    start_utc: datetime
    day: str
    time: str
    venue: str
    location: str
    season_name: str
    playoff: bool
    regular_season_id: int | None  # for the playoff race's chances
    series: Series | None  # playoffs only
    season_series: list[Meeting]  # this regular season, oldest first
    season_series_text: str
    all_time_text: str
    last_meeting: Meeting | None
    last_meeting_story: str  # the review's top storyline for it, or ""
    away_side: Side
    home_side: Side
    matchups: list[Matchup] = field(default_factory=list)

    def side(self, team_id: int) -> Side:
        return self.home_side if team_id == self.home.id else self.away_side


# ---------------------------------------------------------------- pure: counting and wording


def head_to_head_text(meetings: list[Meeting], a: Team, b: Team, scope: str) -> str:
    """'Ottawa lead the season series 2-1.' / 'All-time, Hamilton have won 4 of 7.' / ''."""
    if not meetings:
        return ""
    wins = {a.id: 0, b.id: 0}
    for m in meetings:
        wins[m.winner_id] = wins.get(m.winner_id, 0) + 1
    games = len(meetings)
    if scope == "season":
        if wins[a.id] == wins[b.id]:
            return f"The season series is level at {wins[a.id]}-{wins[b.id]}."
        lead, trail = (a, b) if wins[a.id] > wins[b.id] else (b, a)
        return f"{lead.short} lead the season series {wins[lead.id]}-{wins[trail.id]}."
    if wins[a.id] == wins[b.id]:
        return f"All-time they have won {count(wins[a.id], 'game')} each."
    lead = a if wins[a.id] > wins[b.id] else b
    return f"All-time, {lead.short} have won {wins[lead.id]} of the {count(games, 'meeting')}."


def form_text(form: list[FormGame]) -> str:
    """'Won 3 straight.' / 'Lost the last 2.' / '3 wins in the last 5.' (newest first)."""
    if not form:
        return ""
    run = 1
    while run < len(form) and form[run].won == form[0].won:
        run += 1
    if run >= 3:
        return f"Won {run} straight." if form[0].won else f"Lost the last {run}."
    wins = sum(1 for g in form if g.won)
    return f"{count(wins, 'win')} in the last {len(form)}."


def point_streak(points_by_game: list[int]) -> int:
    """Games in a row with a point, counting back from the newest (newest first)."""
    run = 0
    for points in points_by_game:
        if points <= 0:
            break
        run += 1
    return run


def series_state(
    meetings: list[Meeting], a: Team, b: Team, wins_needed: int = PLAYOFF_SERIES_WINS
) -> Series:
    """Where a playoff series stands before its next game, from its finished games."""
    wins = {a.id: 0, b.id: 0}
    for m in meetings:
        wins[m.winner_id] = wins.get(m.winner_id, 0) + 1
    number = len(meetings) + 1
    best_of = 2 * wins_needed - 1
    if wins[a.id] == wins[b.id]:
        text = (
            f"Game 1 of a best-of-{best_of} series."
            if not meetings
            else f"Game {number}: the best-of-{best_of} series is tied {wins[a.id]}-{wins[b.id]}."
        )
    else:
        lead, trail = (a, b) if wins[a.id] > wins[b.id] else (b, a)
        text = (
            f"Game {number}: {lead.short} lead the best-of-{best_of} series "
            f"{wins[lead.id]}-{wins[trail.id]}."
        )
    one_away = [t for t in (a, b) if wins[t.id] == wins_needed - 1]
    if len(one_away) == 2:
        stakes = f"Game {number} decides it: the winner goes through and the loser goes home."
    elif one_away:
        close, other = one_away[0], b if one_away[0] is a else a
        stakes = f"A win sends {close.short} through. Lose, and {other.short}'s season is over."
    else:
        stakes = ""
    return Series(number, wins, wins_needed, meetings, text, stakes)


def stakes_text(
    team: Team,
    opponent: Team,
    teams: list[int],
    results: list[tuple],
    group: list[int],
    group_name: str,
    home: bool,
) -> str:
    """What a regulation win would do to the team's place in `group` (its conference, or the
    league): 'A win in regulation would lift Ottawa from 5th to 3rd in the East.' Only said
    when the place would change; a game cannot drop a winning team."""
    if team.id not in group:
        return ""
    before = rank(group, table(teams, results), results).index(team.id) + 1
    won = (team.id, opponent.id, 1, 0, "REG") if home else (opponent.id, team.id, 0, 1, "REG")
    after_results = [*results, won]
    after = rank(group, table(teams, after_results), after_results).index(team.id) + 1
    if after >= before:
        return ""
    return (
        f"A win in regulation would lift {team.short} from {ordinal(before)} to "
        f"{ordinal(after)} in the {group_name}."
    )


def record_text(team: Team, line: TeamLine | None, place: int, group_name: str) -> str:
    if line is None or line.gp == 0:
        return f"{team.short} have not played yet this season."
    losses = line.reg_losses + line.ot_losses
    text = (
        f"{count(line.wins, 'win')} and {count(losses, 'loss', 'losses')}, "
        f"{count(line.points, 'point')} from {count(line.gp, 'game')}: "
        f"{ordinal(place)} in the {group_name}."
    )
    if line.ot_losses:
        text += f" {count(line.ot_losses, 'loss', 'losses')} came after regulation."
    return text


def hot_text(goals: int, assists: int, games: int, streak: int) -> str:
    points = goals + assists
    text = (
        f"{count(points, 'point')} ({count(goals, 'goal')}, {count(assists, 'assist')}) "
        f"in the last {count(games, 'game')}"
    )
    if streak >= STREAK_MIN:
        text += f"; a point in {streak} straight"
    return text + "."


# ---------------------------------------------------------------- reading the database


def _team(row: ProTeam) -> Team:
    return Team(id=row.id, code=row.code, name=row.name, city=row.city)


def _regular_season(session: Session, game: Game, season: Season) -> Season | None:
    """The regular season this game belongs to, or follows (for a playoff game)."""
    if not season.is_playoff:
        return season
    return session.scalar(
        select(Season)
        .join(Game, Game.season_id == Season.id)
        .where(
            Season.competition_id == PWHL_ID,
            Season.is_playoff.is_(False),
            Season.name.ilike("%regular season%"),
            Game.start_utc < game.start_utc,
        )
        .order_by(Game.start_utc.desc())
        .limit(1)
    )


def _meetings(session: Session, game: Game, teams: dict[int, Team]) -> list[Meeting]:
    """Every finished game between the two teams before this one, oldest first, any season
    (preseason games left out)."""
    a, b = game.home_team_id, game.away_team_id
    seasons = {
        s.id: s
        for s in session.scalars(
            select(Season).where(
                Season.competition_id == PWHL_ID,
                or_(Season.is_playoff.is_(True), Season.name.ilike("%regular season%")),
            )
        )
    }
    rows = session.scalars(
        select(Game)
        .where(
            Game.season_id.in_(seasons),
            Game.status == "final",
            Game.start_utc < game.start_utc,
            or_(
                (Game.home_team_id == a) & (Game.away_team_id == b),
                (Game.home_team_id == b) & (Game.away_team_id == a),
            ),
        )
        .order_by(Game.start_utc, Game.id)
    ).all()
    boxed = set(
        session.scalars(
            select(SkaterGameStats.game_id)
            .where(SkaterGameStats.game_id.in_([g.id for g in rows]))
            .distinct()
        )
    )
    return [
        Meeting(
            game_id=g.id,
            day=eastern(g.start_utc).date(),
            season_name=seasons[g.season_id].name,
            playoff=seasons[g.season_id].is_playoff,
            away_id=g.away_team_id,
            home_id=g.home_team_id,
            away_code=teams[g.away_team_id].code,
            home_code=teams[g.home_team_id].code,
            away_goals=g.away_goals,
            home_goals=g.home_goals,
            kind=g.result_type or "REG",
            reviewed=g.id in boxed,
        )
        for g in rows
    ]


def _recent_games(
    session: Session, team_id: int, season_ids: list[int], before: datetime
) -> list[Game]:
    """The team's last finished games in these seasons, newest first."""
    return list(
        session.scalars(
            select(Game)
            .where(
                Game.season_id.in_(season_ids),
                Game.status == "final",
                Game.start_utc < before,
                or_(Game.home_team_id == team_id, Game.away_team_id == team_id),
            )
            .order_by(Game.start_utc.desc(), Game.id.desc())
            .limit(FORM_GAMES)
        )
    )


def _hot(session: Session, team_id: int, games: list[Game], season_ids: list[int]) -> list:
    """Skaters with the most points over the team's last games, with their point streaks."""
    if not games:
        return []
    ids = [g.id for g in games]
    totals: dict[int, list[int]] = defaultdict(lambda: [0, 0, 0])  # goals, assists, games
    names: dict[int, tuple[str, str]] = {}
    for row, player in session.execute(
        select(SkaterGameStats, Player)
        .join(Player, Player.id == SkaterGameStats.player_id)
        .where(SkaterGameStats.game_id.in_(ids), SkaterGameStats.team_id == team_id)
    ):
        t = totals[row.player_id]
        t[0] += row.goals
        t[1] += row.assists
        t[2] += 1
        names[row.player_id] = (f"{player.first_name} {player.last_name}".strip(), player.position)
    ranked = sorted(
        (pid for pid, t in totals.items() if t[0] + t[1] >= HOT_MIN_POINTS),
        key=lambda pid: (-(totals[pid][0] + totals[pid][1]), -totals[pid][0], names[pid][0]),
    )[:HOT_PLAYERS]
    out = []
    for pid in ranked:
        history = [
            goals + assists
            for goals, assists in session.execute(
                select(SkaterGameStats.goals, SkaterGameStats.assists)
                .join(Game, Game.id == SkaterGameStats.game_id)
                .where(
                    SkaterGameStats.player_id == pid,
                    SkaterGameStats.team_id == team_id,
                    Game.season_id.in_(season_ids),
                    Game.status == "final",
                    Game.start_utc <= games[0].start_utc,
                )
                .order_by(Game.start_utc.desc())
            )
        ]
        goals, assists, played = totals[pid]
        out.append(
            PlayerNote(
                pid,
                names[pid][0],
                names[pid][1] or "",
                hot_text(goals, assists, played, point_streak(history)),
            )
        )
    return out


def _versus(
    session: Session, team_id: int, opponent: Team, meetings: list[Meeting], season_id: int
) -> list[PlayerNote]:
    """This season's skaters for the team who have done well against this opponent before,
    in any season and for any team they played for then."""
    roster = select(SkaterGameStats.player_id).join(Game, Game.id == SkaterGameStats.game_id)
    roster = roster.where(Game.season_id == season_id, SkaterGameStats.team_id == team_id)
    played_against = {
        m.game_id: (m.home_id if m.away_id == opponent.id else m.away_id) for m in meetings
    }
    if not played_against:
        return []
    totals: dict[int, list[int]] = defaultdict(lambda: [0, 0, 0])
    names: dict[int, tuple[str, str]] = {}
    for row, player in session.execute(
        select(SkaterGameStats, Player)
        .join(Player, Player.id == SkaterGameStats.player_id)
        .where(
            SkaterGameStats.game_id.in_(played_against),
            SkaterGameStats.team_id != opponent.id,
            SkaterGameStats.player_id.in_(roster),
        )
    ):
        t = totals[row.player_id]
        t[0] += row.goals
        t[1] += row.assists
        t[2] += 1
        names[row.player_id] = (f"{player.first_name} {player.last_name}".strip(), player.position)
    ranked = sorted(
        (pid for pid, t in totals.items() if t[2] >= VS_MIN_GAMES and t[0] + t[1] >= VS_MIN_POINTS),
        key=lambda pid: (
            -(totals[pid][0] + totals[pid][1]) / totals[pid][2],
            -(totals[pid][0] + totals[pid][1]),
            names[pid][0],
        ),
    )[:VS_PLAYERS]
    return [
        PlayerNote(
            pid,
            names[pid][0],
            names[pid][1] or "",
            f"{count(totals[pid][0] + totals[pid][1], 'point')} "
            f"({count(totals[pid][0], 'goal')}, {count(totals[pid][1], 'assist')}) in "
            f"{count(totals[pid][2], 'game')} against {opponent.short}.",
        )
        for pid in ranked
    ]


def _goalies(session: Session, team_id: int, games: list[Game]) -> list[GoalieNote]:
    if not games:
        return []
    by_goalie: dict[int, list] = defaultdict(lambda: [0, 0, 0, 0])  # starts, wins, saves, shots
    names: dict[int, str] = {}
    order: list[int] = []
    for row, player in session.execute(
        select(GoalieGameStats, Player)
        .join(Player, Player.id == GoalieGameStats.player_id)
        .join(Game, Game.id == GoalieGameStats.game_id)
        .where(
            GoalieGameStats.game_id.in_([g.id for g in games]),
            GoalieGameStats.team_id == team_id,
            GoalieGameStats.toi_seconds > 0,
        )
        .order_by(Game.start_utc.desc())
    ):
        g = by_goalie[row.player_id]
        g[0] += 1 if row.started else 0
        g[1] += 1 if row.decision == "W" else 0
        g[2] += row.saves
        g[3] += row.shots_against
        names[row.player_id] = f"{player.first_name} {player.last_name}".strip()
        if row.player_id not in order:
            order.append(row.player_id)  # whoever played most recently first
    out = []
    for pid in order:
        starts, wins, saves, shots = by_goalie[pid]
        if not starts:
            continue
        pct = f"{saves / shots:.3f}".lstrip("0") if shots else "-"
        out.append(
            GoalieNote(
                pid,
                names[pid],
                f"Started {starts} of the last {len(games)}: {count(wins, 'win')}, "
                f"{pct} save percentage.",
            )
        )
    return out


def _form(games: list[Game], team_id: int, teams: dict[int, Team], playoff_ids: set[int]):
    out = []
    for g in games:
        home = g.home_team_id == team_id
        other = g.away_team_id if home else g.home_team_id
        out.append(
            FormGame(
                g.id,
                eastern(g.start_utc).date(),
                teams[other].code if other in teams else "",
                home,
                g.home_goals if home else g.away_goals,
                g.away_goals if home else g.home_goals,
                g.result_type or "REG",
                g.season_id in playoff_ids,
            )
        )
    return out


MATCHUP_ORDER = ("shots_for", "shots_against", "shooting", "saves", "power_play", "discipline")


def build(session: Session, game_id: int, now: datetime | None = None) -> Pregame | None:
    """The pre-game page for a game not yet final, or None."""
    now = now or datetime.now(UTC)
    game = session.get(Game, game_id)
    if game is None or game.status == "final" or game.competition_id != PWHL_ID:
        return None
    season = session.get(Season, game.season_id)
    teams = {
        t.id: _team(t)
        for t in session.scalars(select(ProTeam).where(ProTeam.competition_id == PWHL_ID))
    }
    if season is None or game.home_team_id not in teams or game.away_team_id not in teams:
        return None
    home, away = teams[game.home_team_id], teams[game.away_team_id]
    playoff = bool(season.is_playoff)
    regular = _regular_season(session, game, season)
    scope = [s for s in (regular.id if regular else None, season.id if playoff else None) if s]
    playoff_ids = {season.id} if playoff else set()

    meetings = _meetings(session, game, teams)
    in_series = [m for m in meetings if playoff and m.playoff and m.season_name == season.name]
    this_season = [m for m in meetings if regular and m.season_name == regular.name]
    last = meetings[-1] if meetings else None
    story = ""
    if last is not None and last.reviewed:
        review = game_review.get_review(session, last.game_id)
        if review is not None and review.top_storyline is not None:
            story = review.top_storyline.sentence

    # The regular-season table: records, places and, before the playoffs, the stakes.
    clubs = team_profile.clubs(session)
    lines: dict[int, TeamLine] = {}
    results: list[tuple] = []
    in_season: list[int] = []
    if regular is not None:
        finals = session.execute(
            select(
                Game.home_team_id,
                Game.away_team_id,
                Game.home_goals,
                Game.away_goals,
                Game.result_type,
                Game.status,
            ).where(Game.season_id == regular.id)
        ).all()
        in_season = sorted({t for r in finals for t in (r[0], r[1])} | {home.id, away.id})
        results = [(r[0], r[1], r[2], r[3], r[4] or "REG") for r in finals if r[5] == "final"]
        lines = table(in_season, results)
    measures = team_profile.team_totals(session, regular.id) if regular else {}

    def side(team: Team, opponent: Team, is_home: bool) -> Side:
        conference = clubs[team.id].conference if team.id in clubs else ""
        group = [t for t in in_season if t in clubs and clubs[t].conference == conference]
        group_name = conference if conference and len(group) < len(in_season) else "league"
        if group_name == "league":
            group = in_season
        place = rank(group, lines, results).index(team.id) + 1 if team.id in group else 0
        record = record_text(team, lines.get(team.id), place, group_name)
        if playoff and team.id in lines:
            record = f"Regular season: {record}"
        recent = _recent_games(session, team.id, scope, game.start_utc)
        form = _form(recent, team.id, teams, playoff_ids)
        stakes = ""
        if not playoff and results:
            stakes = stakes_text(team, opponent, in_season, results, group, group_name, is_home)
        return Side(
            team=team,
            record=record,
            form=form,
            form_text=form_text(form),
            hot=_hot(session, team.id, recent, scope),
            versus=_versus(session, team.id, opponent, meetings, regular.id) if regular else [],
            goalies=_goalies(session, team.id, recent),
            stakes=stakes,
            measures=team_profile.measures_for(team.id, measures) if measures else (),
        )

    away_side, home_side = side(away, home, False), side(home, away, True)
    by_key_away = {m.key: m for m in away_side.measures}
    by_key_home = {m.key: m for m in home_side.measures}
    matchups = [
        Matchup(by_key_away[k].label, by_key_away[k].tip, by_key_away[k], by_key_home[k])
        for k in MATCHUP_ORDER
        if k in by_key_away and k in by_key_home
    ]
    return Pregame(
        game_id=game.id,
        away=away,
        home=home,
        start_utc=game.start_utc,
        day=day_text(game.start_utc),
        time=time_text(game.start_utc),
        venue=venue_name(game.venue_name),
        location=game.venue_location,
        season_name=season.name,
        playoff=playoff,
        regular_season_id=regular.id if regular else None,
        series=series_state(in_series, away, home) if playoff else None,
        season_series=this_season,
        season_series_text=head_to_head_text(this_season, away, home, "season"),
        all_time_text=head_to_head_text(meetings, away, home, "all"),
        last_meeting=last,
        last_meeting_story=story,
        away_side=away_side,
        home_side=home_side,
        matchups=matchups,
    )


def changers(pre: Pregame, p_home_win: float | None, level: bool = False) -> GameChangers | None:
    """'Swing it' and 'seal it' for this game. The stored win chance decides who is favoured;
    without one (predictions off, or none stored) both sentences say 'win it'."""
    if not pre.away_side.measures or not pre.home_side.measures:
        return None
    home_fav = p_home_win is None or p_home_win >= 0.5
    fav, dog = (pre.home_side, pre.away_side) if home_fav else (pre.away_side, pre.home_side)
    return game_changers(
        fav.team.short,
        fav.measures,
        dog.team.short,
        dog.measures,
        level=level or p_home_win is None,
    )


_lock = threading.Lock()
_cache: dict[int, tuple[float, Pregame | None]] = {}


def get(session: Session, game_id: int) -> Pregame | None:
    """`build`, kept a few minutes per game."""
    with _lock:
        hit = _cache.get(game_id)
        if hit is not None and time.monotonic() <= hit[0]:
            return hit[1]
    pre = build(session, game_id)
    with _lock:
        for stale in [k for k, (until, _) in _cache.items() if until < time.monotonic()]:
            del _cache[stale]
        _cache[game_id] = (time.monotonic() + CACHE_SECONDS, pre)
    return pre


def clear_cache() -> None:
    with _lock:
        _cache.clear()
