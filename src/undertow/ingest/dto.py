"""Source-independent data shapes produced by the feed parsers.

Everything downstream of the adapter (DB upserts, scoring input) uses these, never raw
HockeyTech JSON.
"""

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum


class Position(StrEnum):
    F = "F"
    D = "D"
    G = "G"


class GameStatus(StrEnum):
    SCHEDULED = "scheduled"
    LIVE = "live"
    FINAL = "final"


class ResultType(StrEnum):
    REG = "REG"
    OT = "OT"
    SO = "SO"


@dataclass(frozen=True, slots=True)
class SeasonDTO:
    id: int
    name: str
    start: date | None
    end: date | None
    is_playoff: bool
    is_career: bool


@dataclass(frozen=True, slots=True)
class TeamDTO:
    id: int
    name: str
    code: str
    city: str
    nickname: str
    logo_url: str


@dataclass(frozen=True, slots=True)
class PlayerDTO:
    id: int
    person_id: int | None
    first_name: str
    last_name: str
    position: Position | None
    raw_position: str
    team_id: int | None
    jersey: int | None
    feed_status: str
    shoots: str
    birthdate: date | None


@dataclass(frozen=True, slots=True)
class PlayerBioDTO:
    """The parts of a league player profile used for storylines."""

    player_id: int
    birth_place: str
    nationality: str
    bio: str  # the league's bio as plain text, one item per line


@dataclass(frozen=True, slots=True)
class GameDTO:
    id: int
    season_id: int
    home_team_id: int
    away_team_id: int
    start_utc: datetime
    status: GameStatus
    status_text: str
    result_type: ResultType | None
    home_goals: int
    away_goals: int
    venue_name: str
    venue_location: str
    notes: str
    last_modified: str


@dataclass(frozen=True, slots=True)
class SkaterLineDTO:
    player_id: int
    team_id: int
    position: Position | None
    goals: int = 0
    assists: int = 0
    shots: int = 0
    hits: int = 0
    blocks: int = 0
    penalty_minutes: int = 0
    plus_minus: int = 0
    toi_seconds: int = 0
    faceoff_wins: int = 0
    faceoff_attempts: int = 0
    pp_goals: int = 0
    pp_assists: int = 0
    sh_goals: int = 0
    sh_assists: int = 0
    gwg: int = 0
    # Goals scored into an empty net. These are not charged to the opposing goalie.
    en_goals: int = 0


@dataclass(frozen=True, slots=True)
class GoalieLineDTO:
    player_id: int
    team_id: int
    toi_seconds: int
    shots_against: int
    goals_against: int
    saves: int
    decision: str | None
    shutout: bool
    started: bool


@dataclass(frozen=True, slots=True)
class BoxScoreDTO:
    game_id: int
    season_id: int
    status: GameStatus
    status_text: str
    result_type: ResultType | None
    # Team scores from the box score (shootout winner's +1 included, like the schedule's counts).
    # None if the payload has none, so the schedule's value is kept.
    home_goals: int | None = None
    away_goals: int | None = None
    skaters: list[SkaterLineDTO] = field(default_factory=list)
    goalies: list[GoalieLineDTO] = field(default_factory=list)
    # Minimal bio for players seen in the box score, so FK rows can be created for players
    # the roster feed has not (yet) listed.
    players: list[PlayerDTO] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class ShotEventDTO:
    kind: str  # shot / blocked_shot / penalty_shot / goal
    feed_id: int
    period: int
    period_seconds: int
    team_id: int
    is_home: bool
    shooter_id: int
    goalie_id: int | None
    blocker_id: int | None
    x: int | None
    y: int | None
    shot_type: str
    quality: int | None
    quality_label: str
    is_goal: bool
    is_empty_net: bool
    is_power_play: bool
    is_short_handed: bool
    is_penalty_shot: bool


@dataclass(frozen=True, slots=True)
class PenaltyEventDTO:
    feed_id: int
    period: int
    period_seconds: int
    team_id: int
    player_id: int | None
    served_by_id: int | None
    minutes: Decimal
    penalty_class: str
    description: str
    is_bench: bool
    is_penalty_shot: bool


@dataclass(frozen=True, slots=True)
class IceEventDTO:
    """A faceoff or a hit: an event that says where on the ice the play was."""

    kind: str  # faceoff / hit
    seq: int  # position in the feed's event list; the feed's own ids repeat for faceoffs
    period: int
    period_seconds: int
    team_id: int | None  # faceoff: the team that won it; hit: the hitter's team
    player_id: int | None  # faceoff: who won it; hit: who threw it
    other_player_id: int | None  # faceoff: who lost it
    x: int | None
    y: int | None


@dataclass(frozen=True, slots=True)
class PlayByPlayDTO:
    game_id: int
    shots: list[ShotEventDTO]
    penalties: list[PenaltyEventDTO]
    players: list[PlayerDTO]  # everyone named in an event, for bare player rows
    ice_events: list[IceEventDTO] = field(default_factory=list)
