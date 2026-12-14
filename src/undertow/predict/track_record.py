"""How the saved game predictions have done against what happened. Pure: no database.

Each `Call` is one finished game with the last prediction stored before it started. Nothing is
recomputed: a game with no prediction saved in time is counted as missing, never filled in.

The page built from this leads with "did favourites win as often as we said", not with right
and wrong: most games are close to even, so a 55% favourite losing is not a miss.
"""

import math
from dataclasses import dataclass
from datetime import date, datetime

MIN_GROUP_GAMES = 10  # a group with fewer games says nothing either way
EARLY_GAMES = 30  # below this the whole record is too short to judge
SURPRISES_SHOWN = 3
SURPRISE_BELOW = 0.45  # a winner we gave less than this; 48% against 52% is no upset
# Groups by the chance we gave our favourite: [low, high) in percent.
GROUPS = (
    (50, 55, "50 to 55%"),
    (55, 60, "55 to 60%"),
    (60, 70, "60 to 70%"),
    (70, 101, "70% or more"),
)


@dataclass(frozen=True)
class Call:
    game_id: int
    start_utc: datetime
    day: date  # in Eastern time, for grouping by month
    home: str
    away: str
    home_goals: int
    away_goals: int
    result_type: str | None  # REG / OT / SO
    p_home_win: float
    p_overtime: float

    @property
    def home_won(self) -> bool:
        return self.home_goals > self.away_goals

    @property
    def favourite_is_home(self) -> bool:
        """An exact tie goes to the home team, as on the predictions page."""
        return self.p_home_win >= 0.5

    @property
    def favourite(self) -> str:
        return self.home if self.favourite_is_home else self.away

    @property
    def p_favourite(self) -> float:
        return max(self.p_home_win, 1 - self.p_home_win)

    @property
    def favourite_won(self) -> bool:
        return self.favourite_is_home == self.home_won

    @property
    def winner(self) -> str:
        return self.home if self.home_won else self.away

    @property
    def p_winner(self) -> float:
        """The chance we gave the team that went on to win."""
        return self.p_home_win if self.home_won else 1 - self.p_home_win

    @property
    def went_long(self) -> bool:
        return self.result_type in ("OT", "SO")


@dataclass(frozen=True)
class Tally:
    """A set of calls: how confident we were in the favourites, and how they did."""

    label: str
    games: int
    favourite_wins: int
    avg_favourite: float  # the average chance we gave our favourite, 0 to 1

    @property
    def said_pct(self) -> int:
        return _pct(self.avg_favourite)

    @property
    def won_pct(self) -> int:
        return _pct(self.favourite_wins / self.games) if self.games else 0

    @property
    def enough(self) -> bool:
        return self.games >= MIN_GROUP_GAMES


@dataclass(frozen=True)
class Record:
    calls: tuple[Call, ...]  # newest first
    missing: int  # finished games with no prediction saved before they started
    overall: Tally
    groups: tuple[Tally, ...]
    months: tuple[Tally, ...]  # oldest first
    home_wins: int  # what "always take the home team" would have got
    expected_long: float  # games we expected to need overtime or a shootout
    went_long: int
    score: float  # log loss, lower is better; a coin flip scores 0.693
    surprises: tuple[Call, ...]  # the results we gave the smallest chance

    @property
    def games(self) -> int:
        return self.overall.games

    @property
    def early(self) -> bool:
        return self.games < EARLY_GAMES

    @property
    def beats_coin_flip(self) -> bool:
        return self.score < COIN_FLIP


COIN_FLIP = math.log(2)


def _pct(x: float) -> int:
    return int(x * 100 + 0.5)


def tally(label: str, calls: list[Call]) -> Tally:
    n = len(calls)
    return Tally(
        label=label,
        games=n,
        favourite_wins=sum(c.favourite_won for c in calls),
        avg_favourite=sum(c.p_favourite for c in calls) / n if n else 0.0,
    )


def _clamped(p: float) -> float:
    return min(max(p, 1e-6), 1 - 1e-6)


def summarize(calls: list[Call], missing: int = 0) -> Record:
    ordered = sorted(calls, key=lambda c: (c.start_utc, c.game_id), reverse=True)
    groups = []
    for low, high, label in GROUPS:
        inside = [c for c in ordered if low <= c.p_favourite * 100 < high]
        if inside:
            groups.append(tally(label, inside))
    by_month: dict[tuple[int, int], list[Call]] = {}
    for c in ordered:
        by_month.setdefault((c.day.year, c.day.month), []).append(c)
    months = [
        tally(date(year, month, 1).strftime("%B %Y"), rows)
        for (year, month), rows in sorted(by_month.items())
    ]
    n = len(ordered)
    surprises = sorted(ordered, key=lambda c: (c.p_winner, -c.start_utc.timestamp()))
    return Record(
        calls=tuple(ordered),
        missing=missing,
        overall=tally("All games", ordered),
        groups=tuple(groups),
        months=tuple(months),
        home_wins=sum(c.home_won for c in ordered),
        expected_long=sum(c.p_overtime for c in ordered),
        went_long=sum(c.went_long for c in ordered),
        score=-sum(math.log(_clamped(c.p_winner)) for c in ordered) / n if n else 0.0,
        surprises=tuple(c for c in surprises[:SURPRISES_SHOWN] if c.p_winner < SURPRISE_BELOW),
    )
