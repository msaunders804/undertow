"""The gamecast: one game as it is being played, for the page the score strip opens.

Built from the same facts as the Game in Review (`game_facts.load_facts(..., live=True)`): the
box score the worker polls every 90 seconds and the play-by-play fetched with it. Pure except
`get`, which reads the database and keeps the result for a few seconds. Sections whose numbers
do not add up yet are left out (`review_checks`, in its live mode), never shown wrong.

Once the game is final the same address shows the Game in Review instead.
"""

import threading
import time
from dataclasses import dataclass

from sqlalchemy.orm import Session

from undertow.content import review_charts
from undertow.content.game_facts import (
    PERIOD_SECONDS,
    GameFacts,
    Goal,
    Goalie,
    Penalty,
    Skater,
    Team,
    load_facts,
)
from undertow.content.game_review import (
    Standout,
    TeamStats,
    day_text,
    review_period_name,
    standouts,
    team_stats,
    time_text,
)
from undertow.content.review_checks import check
from undertow.content.scoreboard import live_label

CACHE_SECONDS = 20  # the worker polls every 90 seconds; every reader shares one build meanwhile


@dataclass(frozen=True)
class Moment:
    """One line of the timeline: a goal or a penalty."""

    kind: str  # goal / penalty
    period: int
    seconds: int
    team: Team
    goal: Goal | None = None
    penalty: Penalty | None = None

    @property
    def time(self) -> str:
        return (self.goal or self.penalty).time


@dataclass(frozen=True)
class Gamecast:
    game_id: int
    away: Team
    home: Team
    away_goals: int
    home_goals: int
    clock: str  # "3rd 16:45", "End of 2nd", or "Live"
    day: str
    start_time: str
    venue: str
    location: str
    # Newest period first, and the newest moment first within it. None: hidden.
    periods: list[tuple[str, list[Moment]]] | None
    team_stats: list[TeamStats] | None  # away then home
    period_labels: list[str]
    goalies: list[Goalie] | None
    standouts: list[tuple[Team, list[Standout]]] | None
    flow: review_charts.FlowChart | None
    momentum: review_charts.Momentum | None
    shot_map: review_charts.ShotMap | None
    box: list[tuple[Team, list[Skater]]] | None
    updated: str  # when the box score behind this page was fetched
    problems: tuple[str, ...] = ()

    @property
    def leader(self) -> Team | None:
        if self.away_goals == self.home_goals:
            return None
        return self.away if self.away_goals > self.home_goals else self.home


def timeline(facts: GameFacts, goals_ok: bool) -> list[tuple[str, list[Moment]]]:
    """Goals (when their numbers check out) and penalties, by period, newest first."""
    summary = facts.summary
    if summary is None:
        return []
    moments = [
        Moment("penalty", p.period, p.seconds, facts.team(p.team_id), penalty=p)
        for p in summary.penalties
        if p.team_id in (facts.home.id, facts.away.id)
    ]
    if goals_ok:
        moments += [
            Moment("goal", g.period, g.seconds, facts.team(g.team_id), goal=g)
            for g in summary.goals
        ]
    # A goal sorts after a penalty at the same second: the power play came first.
    moments.sort(key=lambda m: (m.period, m.seconds, m.kind == "goal"), reverse=True)
    # Periods begun: from the box score, the moments, and the clock (whose "0:00 remaining in
    # 1st" is still the 1st).
    played = max(
        [1, *(len(p) for p in summary.shots_by_period.values()), *(m.period for m in moments)]
    )
    if facts.elapsed_seconds:
        played = max(played, (facts.elapsed_seconds - 1) // PERIOD_SECONDS + 1)
    return [
        (review_period_name(p), [m for m in moments if m.period == p]) for p in range(played, 0, -1)
    ]


def build(facts: GameFacts) -> Gamecast:
    """Facts of a game being played to a page-ready gamecast. Pure."""
    checks = check(facts)
    summary = facts.summary
    show_flow = bool(facts.shots) and checks.ok("flow", "box")
    box = None
    if checks.ok("box"):
        box = [
            (
                team,
                sorted(
                    facts.team_skaters(team.id),
                    key=lambda s: (-s.points, -s.goals, -s.shots, s.name),
                ),
            )
            for team in (facts.away, facts.home)
        ]
    stats = team_stats(facts, checks) if checks.ok("box") else None
    period_count = max((len(t.shots_by_period or []) for t in stats or []), default=0)
    fetched = summary.fetched_at if summary else None
    return Gamecast(
        game_id=facts.game_id,
        away=facts.away,
        home=facts.home,
        away_goals=facts.away_goals,
        home_goals=facts.home_goals,
        clock=live_label(facts.status_text),
        day=day_text(facts.start_utc),
        start_time=time_text(facts.start_utc),
        venue=facts.venue,
        location=facts.location,
        periods=timeline(facts, checks.ok("scoring", "box")) if summary else None,
        team_stats=stats,
        period_labels=[review_period_name(p, short=True) for p in range(1, period_count + 1)],
        goalies=facts.goalies if checks.ok("goalies") and facts.goalies else None,
        standouts=standouts(facts) if checks.ok("box") else None,
        flow=review_charts.flow_chart(facts) if show_flow else None,
        momentum=review_charts.momentum(facts) if show_flow else None,
        shot_map=review_charts.shot_map(facts) if show_flow and checks.ok("shot_map") else None,
        box=box,
        updated=time_text(fetched) if fetched else "",
        problems=checks.problems,
    )


_lock = threading.Lock()
_cache: dict[int, tuple[float, Gamecast]] = {}


def get(session: Session, game_id: int) -> Gamecast | None:
    """The gamecast for a game being played, or None if the game is not being played."""
    with _lock:
        hit = _cache.get(game_id)
        if hit is not None and time.monotonic() <= hit[0]:
            return hit[1]
    facts = load_facts(session, game_id, live=True)
    if facts is None:
        return None
    cast = build(facts)
    with _lock:
        for stale in [k for k, (until, _) in _cache.items() if until < time.monotonic()]:
            del _cache[stale]
        _cache[game_id] = (time.monotonic() + CACHE_SECONDS, cast)
    return cast


def clear_cache() -> None:
    with _lock:
        _cache.clear()
