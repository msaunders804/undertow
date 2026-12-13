"""The facts of one game, read from the database. No HTTP, no feed requests.

Normally a finished game, for its review. `load_facts(..., live=True)` also reads a game being
played, for the gamecast: the same facts as they stand at the last poll.

`load_facts` gathers everything the review needs: the game row, the stored box-score lines,
shots from play-by-play, and the extras that only the stored raw box score has (goal times and
assists, attendance, the three stars, power plays, shots by period). `parse_summary` and the
dataclasses are pure. Anything missing stays `None` so the page can leave that section out.
"""

import logging
import re
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from undertow.content import location_repair, records
from undertow.content.location_repair import Fix
from undertow.content.records import RecordEvent
from undertow.data.models import (
    Game,
    GoalieGameStats,
    IceEvent,
    Player,
    ProTeam,
    RawSnapshot,
    Season,
    ShotEvent,
    SkaterGameStats,
)
from undertow.ingest import store
from undertow.ingest.feed import game_summary_urls

log = logging.getLogger(__name__)
PERIOD_SECONDS = 20 * 60


def period_label(period: int) -> str:
    """1st, 2nd, 3rd, then OT (a second overtime, in the playoffs, is 2OT)."""
    if period <= 3:
        return ("1st", "2nd", "3rd")[period - 1]
    return "OT" if period == 4 else f"{period - 3}OT"


# The box score's status while a game is played: "In Progress (16:45 remaining in 3rd)", and in
# overtime "In Progress (3:42 remaining in 1st OT)" (seen Dec 13, 2026).
_LIVE_CLOCK = re.compile(r"(\d{1,2}):(\d{2}) remaining in ([^)]+)", re.I)
_OVERTIME = re.compile(r"\bOT\b|overtime|\dOT\b", re.I)


def period_number(name: str) -> int | None:
    """The feed's period name as a number: "1st" 1 ... "3rd" 3, "OT" or "1st OT" 4, "2nd OT"
    or "2OT" 5. None for anything else (a shootout, or wording not seen before)."""
    name = name.strip()
    nth = re.match(r"\D*(\d+)", name)
    if _OVERTIME.search(name):
        return 3 + (int(nth.group(1)) if nth else 1)
    if nth and 1 <= int(nth.group(1)) <= 3:
        return int(nth.group(1))
    return None


def elapsed_from_status(status_text: str, overtime_seconds: int = 5 * 60) -> int | None:
    """Seconds of game time played, from the live status; None when it does not say.
    `overtime_seconds`: five minutes in the regular season, a full period in the playoffs."""
    found = _LIVE_CLOCK.search(status_text or "")
    if not found:
        return None
    minutes, seconds, name = found.groups()
    period = period_number(name)
    if period is None:
        return None
    left = int(minutes) * 60 + int(seconds)
    length = PERIOD_SECONDS if period <= 3 else overtime_seconds
    return (period - 1) * PERIOD_SECONDS + max(0, length - left)


def clock(seconds: int) -> str:
    return f"{seconds // 60}:{seconds % 60:02d}"


def _clock_seconds(text: str | None) -> int:
    try:
        minutes, seconds = str(text or "").split(":")[-2:]
        return int(minutes) * 60 + int(seconds)
    except ValueError:
        return 0


def _int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True)
class Team:
    id: int
    code: str
    name: str  # "Vancouver Goldeneyes"
    city: str  # "Vancouver", the short name sentences use

    @property
    def short(self) -> str:
        return self.city or self.name


@dataclass(frozen=True)
class Goal:
    period: int
    seconds: int  # elapsed in the period
    team_id: int
    scorer_id: int
    scorer: str
    assists: tuple[str, ...]
    power_play: bool = False
    short_handed: bool = False
    empty_net: bool = False
    penalty_shot: bool = False
    game_winner: bool = False
    # The score once this goal counted.
    away_score: int = 0
    home_score: int = 0

    @property
    def time(self) -> str:
        return clock(self.seconds)

    @property
    def period_label(self) -> str:
        return period_label(self.period)

    @property
    def tags(self) -> list[str]:
        flags = (
            ("PP", self.power_play),
            ("SH", self.short_handed),
            ("EN", self.empty_net),
            ("PS", self.penalty_shot),
            ("GWG", self.game_winner),
        )
        return [tag for tag, on in flags if on]


@dataclass(frozen=True)
class Shootout:
    winner_team_id: int | None
    decider: str | None  # who scored the deciding goal, when the feed says
    attempts: dict[int, tuple[int, int]]  # team id -> (goals, attempts)


@dataclass(frozen=True)
class Penalty:
    period: int
    seconds: int  # elapsed in the period
    team_id: int  # the team that took it
    player_id: int | None
    player: str  # who took it; "" for a bench minor
    minutes: int
    infraction: str  # "Hooking"
    power_play: bool  # it gave the other team a power play

    @property
    def time(self) -> str:
        return clock(self.seconds)


@dataclass(frozen=True)
class Summary:
    """What only the raw box score knows."""

    goals: list[Goal]
    attendance: int | None
    stars: list[tuple[str, str]]  # (name, team code), first star first
    shots_by_period: dict[int, list[int]]  # team id -> shots in each period
    power_plays: dict[int, tuple[int, int]]  # team id -> (goals, chances)
    team_shots: dict[int, int]
    shootout: Shootout | None
    fetched_at: datetime | None = None
    penalties: list[Penalty] = field(default_factory=list)


@dataclass(frozen=True)
class Skater:
    player_id: int
    name: str
    pos: str
    team_id: int
    goals: int
    assists: int
    shots: int
    hits: int
    blocks: int
    toi_seconds: int
    faceoff_wins: int
    faceoff_attempts: int
    pp_goals: int
    gwg: int
    en_goals: int

    @property
    def points(self) -> int:
        return self.goals + self.assists


@dataclass(frozen=True)
class Goalie:
    player_id: int
    name: str
    team_id: int
    toi_seconds: int
    shots_against: int
    saves: int
    goals_against: int
    decision: str | None
    shutout: bool
    started: bool

    @property
    def save_pct(self) -> float | None:
        return self.saves / self.shots_against if self.shots_against else None

    @property
    def save_pct_text(self) -> str:
        """Hockey style: .941, or 1.000 for a perfect night."""
        pct = self.save_pct
        if pct is None:
            return "-"
        text = f"{pct:.3f}"
        return text if pct >= 1 else text[1:]


@dataclass(frozen=True)
class Shot:
    """One shot attempt from play-by-play. `on_goal` is false for a blocked attempt."""

    period: int
    seconds: int  # elapsed in the period
    team_id: int
    is_home: bool
    shooter: str
    x: int | None
    y: int | None
    on_goal: bool
    is_goal: bool
    empty_net: bool = False

    @property
    def game_seconds(self) -> int:
        return (self.period - 1) * PERIOD_SECONDS + self.seconds


@dataclass(frozen=True)
class Spot:
    """A faceoff or hit, kept only for where and when it happened."""

    kind: str  # faceoff / hit
    period: int
    x: int
    seconds: int = 0  # elapsed in the period


@dataclass(frozen=True)
class SeriesGame:
    game_id: int
    start_utc: datetime
    away_code: str
    home_code: str
    away_goals: int
    home_goals: int
    result_type: str | None
    winner_id: int


@dataclass(frozen=True)
class NextMeeting:
    game_id: int
    start_utc: datetime
    home: Team
    venue: str
    location: str


@dataclass(frozen=True)
class History:
    """What came before this game, for the "first" storylines. `complete` is false when the
    database is missing any earlier regular-season game, and then no "first" is ever claimed."""

    complete: bool = False
    team_games: dict[int, int] = field(default_factory=dict)  # earlier regular-season games
    team_wins: dict[int, int] = field(default_factory=dict)
    skater_games: dict[int, int] = field(default_factory=dict)  # player id -> earlier games
    skater_goals: dict[int, int] = field(default_factory=dict)
    goalie_games: dict[int, int] = field(default_factory=dict)
    # Attendance of every finished game this season that has one (this game included).
    season_crowds: dict[int, int] = field(default_factory=dict)


@dataclass(frozen=True)
class GameFacts:
    game_id: int
    season_id: int
    season_name: str
    start_utc: datetime
    away: Team
    home: Team
    away_goals: int
    home_goals: int
    result_type: str  # REG / OT / SO
    venue: str
    location: str
    skaters: list[Skater]
    goalies: list[Goalie]
    summary: Summary | None
    shots: list[Shot]  # empty when no play-by-play is stored
    series: list[SeriesGame]
    next_meeting: NextMeeting | None
    history: History
    # League records broken or tied in this game (`content/records.py`); empty unless the
    # record book's history is complete.
    records: tuple[RecordEvent, ...] = ()
    # False while the record book cannot vouch for its history (or could not be read): this
    # game's record storylines may be missing, so the review must not be cached for long.
    records_settled: bool = True
    # Faceoffs and hits that have a location; empty for a game stored before these were kept.
    spots: tuple[Spot, ...] = ()
    # Stretches whose locations the arena entered at the wrong end and we turned back
    # (`content/location_repair.py`). `shots` and `spots` above are already corrected.
    location_fixes: tuple[Fix, ...] = ()
    # A game being played (`load_facts(..., live=True)`): what the box score's status says, and
    # how many seconds of it have been played, when the status says.
    live: bool = False
    status_text: str = ""
    elapsed_seconds: int | None = None

    def team(self, team_id: int) -> Team:
        return self.home if team_id == self.home.id else self.away

    def opponent(self, team_id: int) -> Team:
        return self.away if team_id == self.home.id else self.home

    def score_of(self, team_id: int) -> int:
        return self.home_goals if team_id == self.home.id else self.away_goals

    @property
    def winner(self) -> Team:
        return self.home if self.home_goals > self.away_goals else self.away

    @property
    def loser(self) -> Team:
        return self.opponent(self.winner.id)

    def goals_in_play(self, team_id: int) -> int:
        """Goals scored by skaters: the final score without the extra goal the feed adds to the
        winner of a shootout (docs/feed.md)."""
        score = self.score_of(team_id)
        if self.result_type == "SO" and team_id == self.winner.id:
            return score - 1
        return score

    def team_skaters(self, team_id: int) -> list[Skater]:
        return [s for s in self.skaters if s.team_id == team_id]

    def team_goalies(self, team_id: int) -> list[Goalie]:
        return [g for g in self.goalies if g.team_id == team_id]

    def skater_shots(self, team_id: int) -> int:
        return sum(s.shots for s in self.team_skaters(team_id))

    def team_shots(self, team_id: int) -> int:
        """Shots on goal during play: the box score's shots by period added up, else the
        skaters' sum. The two agree except in rare games where a skater line is a shot short.
        The box score's single team total is not used: for a shootout winner it also counts
        the deciding shootout goal as a shot (docs/feed.md)."""
        by_period = self.summary.shots_by_period.get(team_id) if self.summary else None
        return sum(by_period) if by_period else self.skater_shots(team_id)


def _name(info: dict | None) -> str:
    info = info or {}
    return f"{info.get('firstName') or ''} {info.get('lastName') or ''}".strip()


def parse_summary(
    payload: dict, home_id: int, away_id: int, fetched_at: datetime | None = None
) -> Summary:
    """Pull the review's extras out of a stored `gameSummary` response. Pure."""
    goals: list[Goal] = []
    penalties: list[Penalty] = []
    shots_by_period: dict[int, list[int]] = {home_id: [], away_id: []}
    away_score = home_score = 0
    for index, period in enumerate(payload.get("periods") or [], start=1):
        number = _int((period.get("info") or {}).get("id")) or index
        stats = period.get("stats") or {}
        shots_by_period[home_id].append(_int(stats.get("homeShots")) or 0)
        shots_by_period[away_id].append(_int(stats.get("visitingShots")) or 0)
        for goal in period.get("goals") or []:
            team_id = _int((goal.get("team") or {}).get("id"))
            scorer = goal.get("scoredBy") or {}
            props = goal.get("properties") or {}
            if team_id == home_id:
                home_score += 1
            else:
                away_score += 1
            goals.append(
                Goal(
                    period=number,
                    seconds=_clock_seconds(goal.get("time")),
                    team_id=team_id or 0,
                    scorer_id=_int(scorer.get("id")) or 0,
                    scorer=_name(scorer),
                    assists=tuple(_name(a) for a in goal.get("assists") or []),
                    power_play=props.get("isPowerPlay") == "1",
                    short_handed=props.get("isShortHanded") == "1",
                    empty_net=props.get("isEmptyNet") == "1",
                    penalty_shot=props.get("isPenaltyShot") == "1",
                    game_winner=props.get("isGameWinningGoal") == "1",
                    away_score=away_score,
                    home_score=home_score,
                )
            )
        for penalty in period.get("penalties") or []:
            taker = penalty.get("takenBy") or {}
            penalties.append(
                Penalty(
                    period=number,
                    seconds=_clock_seconds(penalty.get("time")),
                    team_id=_int((penalty.get("againstTeam") or {}).get("id")) or 0,
                    player_id=None if penalty.get("isBench") else _int(taker.get("id")),
                    player="" if penalty.get("isBench") else _name(taker),
                    minutes=_int(penalty.get("minutes")) or 0,
                    infraction=str(penalty.get("description") or "").strip(),
                    power_play=bool(penalty.get("isPowerPlay")),
                )
            )

    power_plays: dict[int, tuple[int, int]] = {}
    team_shots: dict[int, int] = {}
    for side, team_id in (("homeTeam", home_id), ("visitingTeam", away_id)):
        stats = (payload.get(side) or {}).get("stats") or {}
        pp_goals, chances = (
            _int(stats.get("powerPlayGoals")),
            _int(stats.get("powerPlayOpportunities")),
        )
        if pp_goals is not None and chances is not None:
            power_plays[team_id] = (pp_goals, chances)
        if _int(stats.get("shots")) is not None:
            team_shots[team_id] = int(stats["shots"])

    stars = []
    for entry in payload.get("mostValuablePlayers") or []:
        name = _name((entry.get("player") or {}).get("info"))
        if name:
            stars.append((name, (entry.get("team") or {}).get("abbreviation") or ""))

    shootout = None
    details = payload.get("shootoutDetails")
    if payload.get("hasShootout") and isinstance(details, dict):
        attempts: dict[int, tuple[int, int]] = {}
        decider = None
        for key in ("homeTeamShots", "visitingTeamShots"):
            for shot in details.get(key) or []:
                team_id = _int((shot.get("shooterTeam") or {}).get("id"))
                if team_id is None:
                    continue
                made, tried = attempts.get(team_id, (0, 0))
                attempts[team_id] = (made + (1 if shot.get("isGoal") else 0), tried + 1)
                if shot.get("isGameWinningGoal"):
                    decider = _name(shot.get("shooter")) or None
        shootout = Shootout(
            winner_team_id=_int((details.get("winningTeam") or {}).get("id")),
            decider=decider,
            attempts=attempts,
        )

    attendance = _int((payload.get("details") or {}).get("attendance"))
    return Summary(
        goals=goals,
        attendance=attendance if attendance and attendance > 0 else None,
        stars=stars,
        shots_by_period=shots_by_period,
        power_plays=power_plays,
        team_shots=team_shots,
        shootout=shootout,
        fetched_at=fetched_at,
        penalties=penalties,
    )


def _team(row: ProTeam) -> Team:
    return Team(id=row.id, code=row.code, name=row.name, city=row.city)


def _regular_season_ids(session: Session) -> list[int]:
    return records.regular_season_ids(session)


def _history_complete(session: Session, game: Game, regular: list[int]) -> bool:
    """True when every regular-season game before this one is final and has its box score, so
    "no earlier games" really means a first. Relies on the `season` table listing every season,
    which the daily sync keeps true (it stores the feed's whole season list); an earlier
    regular season with no games loaded makes this false."""
    if game.season_id not in regular:
        return False
    earlier = [s for s in regular if s < game.season_id]
    for season_id in earlier:
        if not session.scalar(
            select(func.count()).select_from(Game).where(Game.season_id == season_id)
        ):
            return False
    has_box = select(SkaterGameStats.game_id).distinct()
    gaps = session.scalar(
        select(func.count())
        .select_from(Game)
        .where(
            Game.season_id.in_([*earlier, game.season_id]),
            Game.start_utc < game.start_utc,
            (Game.status != "final") | Game.id.not_in(has_box),
        )
    )
    return gaps == 0


def season_crowds(session: Session, season_id: int) -> dict[int, int]:
    """Attendance for each finished game of a season, from the newest stored box score."""
    ids = list(
        session.scalars(select(Game.id).where(Game.season_id == season_id, Game.status == "final"))
    )
    by_url = {url: game_id for game_id in ids for url in game_summary_urls(game_id)}
    if not by_url:
        return {}
    attendance = RawSnapshot.payload["details"]["attendance"].astext
    crowds: dict[int, int] = {}
    rows = session.execute(
        select(RawSnapshot.url, attendance)
        .where(RawSnapshot.url.in_(list(by_url)))
        .order_by(RawSnapshot.fetched_at, RawSnapshot.id)
    )
    for url, value in rows:  # oldest first, so the newest wins
        number = _int(value)
        if number and number > 0:
            crowds[by_url[url]] = number
        else:
            crowds.pop(by_url[url], None)
    return crowds


def _history(session: Session, game: Game, player_ids: list[int]) -> History:
    regular = _regular_season_ids(session)
    if not _history_complete(session, game, regular):
        return History(complete=False, season_crowds=season_crowds(session, game.season_id))
    before = (Game.season_id.in_(regular), Game.status == "final", Game.start_utc < game.start_utc)
    teams = (game.home_team_id, game.away_team_id)
    team_games: dict[int, int] = dict.fromkeys(teams, 0)
    team_wins: dict[int, int] = dict.fromkeys(teams, 0)
    rows = session.execute(
        select(Game.home_team_id, Game.away_team_id, Game.home_goals, Game.away_goals).where(
            *before, Game.home_team_id.in_(teams) | Game.away_team_id.in_(teams)
        )
    )
    for home_id, away_id, home_goals, away_goals in rows:
        winner = home_id if home_goals > away_goals else away_id
        for team_id in (home_id, away_id):
            if team_id in team_games:
                team_games[team_id] += 1
                team_wins[team_id] += 1 if team_id == winner else 0
    skater_games: dict[int, int] = {}
    skater_goals: dict[int, int] = {}
    for player_id, games, goals in session.execute(
        select(SkaterGameStats.player_id, func.count(), func.sum(SkaterGameStats.goals))
        .join(Game, Game.id == SkaterGameStats.game_id)
        .where(*before, SkaterGameStats.player_id.in_(player_ids), SkaterGameStats.toi_seconds > 0)
        .group_by(SkaterGameStats.player_id)
    ):
        skater_games[player_id] = games
        skater_goals[player_id] = int(goals or 0)
    goalie_games = dict(
        session.execute(
            select(GoalieGameStats.player_id, func.count())
            .join(Game, Game.id == GoalieGameStats.game_id)
            .where(
                *before, GoalieGameStats.player_id.in_(player_ids), GoalieGameStats.toi_seconds > 0
            )
            .group_by(GoalieGameStats.player_id)
        ).all()
    )
    return History(
        complete=True,
        team_games=team_games,
        team_wins=team_wins,
        skater_games=skater_games,
        skater_goals=skater_goals,
        goalie_games=goalie_games,
        season_crowds=season_crowds(session, game.season_id),
    )


def _series(
    session: Session, game: Game, teams: dict[int, Team]
) -> tuple[list[SeriesGame], NextMeeting | None]:
    pair = (game.home_team_id, game.away_team_id)
    rows = list(
        session.scalars(
            select(Game)
            .where(
                Game.season_id == game.season_id,
                Game.home_team_id.in_(pair),
                Game.away_team_id.in_(pair),
            )
            .order_by(Game.start_utc, Game.id)
        )
    )
    played = [
        SeriesGame(
            game_id=g.id,
            start_utc=g.start_utc,
            away_code=teams[g.away_team_id].code,
            home_code=teams[g.home_team_id].code,
            away_goals=g.away_goals,
            home_goals=g.home_goals,
            result_type=g.result_type,
            winner_id=g.home_team_id if g.home_goals > g.away_goals else g.away_team_id,
        )
        for g in rows
        if g.status == "final" and g.start_utc <= game.start_utc
    ]
    upcoming = next((g for g in rows if g.status != "final" and g.start_utc > game.start_utc), None)
    next_meeting = None
    if upcoming is not None:
        next_meeting = NextMeeting(
            game_id=upcoming.id,
            start_utc=upcoming.start_utc,
            home=teams[upcoming.home_team_id],
            venue=venue_name(upcoming.venue_name),
            location=upcoming.venue_location,
        )
    return played, next_meeting


def venue_name(raw: str) -> str:
    """The feed writes "Pacific Coliseum | Vancouver"; the arena is the part before the bar."""
    return (raw or "").split("|")[0].strip()


def load_facts(session: Session, game_id: int, live: bool = False) -> GameFacts | None:
    """Everything stored about a finished game, or None if it is unknown or not final. With
    `live`, a game being played instead (and None for any other)."""
    game = session.get(Game, game_id)
    if game is None or game.status != ("live" if live else "final"):
        return None
    teams = {
        t.id: _team(t)
        for t in session.scalars(
            select(ProTeam).where(ProTeam.id.in_((game.home_team_id, game.away_team_id)))
        )
    }
    if len(teams) != 2:
        return None
    season = session.get(Season, game.season_id)

    skaters = [
        Skater(
            player_id=player.id,
            name=f"{player.first_name} {player.last_name}".strip(),
            pos=player.position or "",
            team_id=row.team_id,
            goals=row.goals,
            assists=row.assists,
            shots=row.shots,
            hits=row.hits,
            blocks=row.blocks,
            toi_seconds=row.toi_seconds,
            faceoff_wins=row.faceoff_wins,
            faceoff_attempts=row.faceoff_attempts,
            pp_goals=row.pp_goals,
            gwg=row.gwg,
            en_goals=row.en_goals,
        )
        for row, player in session.execute(
            select(SkaterGameStats, Player)
            .join(Player, Player.id == SkaterGameStats.player_id)
            .where(SkaterGameStats.game_id == game_id, SkaterGameStats.toi_seconds > 0)
            .order_by(Player.last_name, Player.first_name, Player.id)
        )
    ]
    goalies = [
        Goalie(
            player_id=player.id,
            name=f"{player.first_name} {player.last_name}".strip(),
            team_id=row.team_id,
            toi_seconds=row.toi_seconds,
            shots_against=row.shots_against,
            saves=row.saves,
            goals_against=row.goals_against,
            decision=row.decision,
            shutout=row.shutout,
            started=row.started,
        )
        for row, player in session.execute(
            select(GoalieGameStats, Player)
            .join(Player, Player.id == GoalieGameStats.player_id)
            .where(GoalieGameStats.game_id == game_id, GoalieGameStats.toi_seconds > 0)
            .order_by(GoalieGameStats.started.desc(), Player.last_name, Player.id)
        )
    ]
    shots = [
        Shot(
            period=row.period,
            seconds=row.period_seconds,
            team_id=row.team_id,
            is_home=row.is_home,
            shooter=f"{player.first_name} {player.last_name}".strip(),
            x=row.x,
            y=row.y,
            on_goal=row.kind != "blocked_shot",
            is_goal=row.is_goal,
            empty_net=row.is_empty_net,
        )
        for row, player in session.execute(
            select(ShotEvent, Player)
            .join(Player, Player.id == ShotEvent.shooter_id)
            .where(ShotEvent.game_id == game_id)
            .order_by(ShotEvent.period, ShotEvent.period_seconds, ShotEvent.id)
        )
    ]

    spots = tuple(
        Spot(kind, period, x, seconds)
        for kind, period, x, seconds in session.execute(
            select(IceEvent.kind, IceEvent.period, IceEvent.x, IceEvent.period_seconds)
            .where(IceEvent.game_id == game_id, IceEvent.x.is_not(None))
            .order_by(IceEvent.seq)
        )
    )
    shots, spots, location_fixes = location_repair.repair(shots, spots)
    if location_fixes:
        log.info(
            "game %s: turned around %s shot attempts and %s faceoffs and hits entered at the "
            "wrong end (%s)",
            game_id,
            sum(f.shots for f in location_fixes),
            sum(f.others for f in location_fixes),
            ", ".join(
                f"period {f.period} {clock(f.start)} to "
                f"{'the end' if f.end is None else clock(f.end)}"
                for f in location_fixes
            ),
        )

    summary = None
    snapshot = store.latest_snapshot(session, game_summary_urls(game_id))
    if snapshot is not None and isinstance(snapshot.payload, dict):
        try:
            summary = parse_summary(
                snapshot.payload, game.home_team_id, game.away_team_id, snapshot.fetched_at
            )
        except (AttributeError, KeyError, TypeError, ValueError):
            summary = None  # an unexpected shape: the page simply leaves those sections out

    series, next_meeting = _series(session, game, teams)
    history = _history(
        session, game, [s.player_id for s in skaters] + [g.player_id for g in goalies]
    )
    try:
        # A game being played has no records yet: the record book counts finished games.
        book = None if live else records.load(session)
        record_events, records_settled = (
            (book.for_game(game.id), book.complete) if book else ((), True)
        )
    except Exception:
        # The record book is an extra: a problem reading it must not take the review down.
        log.exception("game facts: could not load the record book for game %s", game.id)
        session.rollback()
        record_events, records_settled = (), False
    return GameFacts(
        game_id=game.id,
        season_id=game.season_id,
        season_name=season.name if season else "",
        start_utc=game.start_utc,
        away=teams[game.away_team_id],
        home=teams[game.home_team_id],
        away_goals=game.away_goals,
        home_goals=game.home_goals,
        result_type="" if live else game.result_type or "REG",
        venue=venue_name(game.venue_name),
        location=game.venue_location,
        skaters=skaters,
        goalies=goalies,
        summary=summary,
        shots=shots,
        series=series,
        next_meeting=next_meeting,
        history=history,
        records=record_events,
        records_settled=records_settled,
        spots=spots,
        location_fixes=location_fixes,
        live=live,
        status_text=game.status_text if live else "",
        elapsed_seconds=(
            elapsed_from_status(
                game.status_text, PERIOD_SECONDS if season and season.is_playoff else 5 * 60
            )
            if live
            else None
        ),
    )
