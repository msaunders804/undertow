"""Chart geometry for the game review, worked out here so the template only draws. Pure.

Four pictures, all from play-by-play:

- Game flow: each team's running count of shots on goal across the game, with goals marked.
- Momentum: minute by minute, which team had more shot attempts (on goal or blocked) in the
  few minutes around it. A stand-in for "who was pressing"; the feed has no possession or
  zone time, and no shots that missed the net (docs/feed.md).
- Territory: the share of everything with a location (shot attempts, faceoffs, hits) that
  happened in each third of the ice. A stand-in for zone time, which the feed does not have.
- Shot map: where each shot on goal was taken from, on a rink drawn to the feed's own
  600 x 300 coordinate space (home team attacks the left end; docs/feed.md).

All are sized for a phone first (the flow chart's view box is 360 units wide, so text set at
11 units is about 11 px on a small screen).
"""

from dataclasses import dataclass

from undertow.content.game_facts import PERIOD_SECONDS, GameFacts, Shot, clock, period_label
from undertow.content.review_config import CONFIG, ReviewConfig

OVERTIME_SECONDS = 5 * 60

FLOW_W, FLOW_H = 360, 236
LEFT, RIGHT, TOP, BOTTOM = 30, 52, 14, 30  # the right margin fits a label like "HAM 26"


@dataclass(frozen=True)
class Marker:
    x: float
    y: float
    label: str  # read by screen readers and shown on hover


@dataclass(frozen=True)
class FlowLine:
    side: str  # "away" or "home": picks the colour
    code: str
    name: str
    total: int
    path: str
    end_x: float
    end_y: float
    label_y: float
    goals: list[Marker]


@dataclass(frozen=True)
class Tick:
    pos: float
    label: str


@dataclass(frozen=True)
class FlowChart:
    width: int
    height: int
    plot_left: float
    plot_right: float
    plot_top: float
    plot_bottom: float
    lines: list[FlowLine]
    y_ticks: list[Tick]
    period_lines: list[float]
    period_labels: list[Tick]
    show_totals: bool  # false when play-by-play is a shot off the box score
    summary: str  # the text alternative


MOMENTUM_H = 204
M_LEFT, M_RIGHT, M_TOP, M_BOTTOM = 34, 10, 10, 26
GOAL_BAND = 13  # room above and below the bars for the goal dots
# Each minute is judged on the attempts from two minutes before it to two minutes after it.
MOMENTUM_BEFORE, MOMENTUM_AFTER = 120, 180
MOMENTUM_MIN_SCALE = 4  # a one-attempt gap never fills the chart
SPELL_MIN_MINUTES = 6  # the shortest run of minutes worth a sentence
SHARED_GAP_MINUTES = 6  # closer than this and the pressure is called shared


@dataclass(frozen=True)
class Bar:
    x: float
    y: float
    w: float
    h: float
    side: str  # "away" (drawn above the centre line) or "home" (below)
    label: str


@dataclass(frozen=True)
class GoalDot:
    x: float
    y: float
    side: str
    label: str


@dataclass(frozen=True)
class Momentum:
    width: int
    height: int
    plot_left: float
    plot_right: float
    plot_top: float
    plot_bottom: float
    mid_y: float
    bars: list[Bar]
    goals: list[GoalDot]
    period_lines: list[float]
    period_labels: list[Tick]
    away_code: str
    home_code: str
    away_y: float  # where each team's code sits on the left edge
    home_y: float
    away_minutes: int  # minutes in which that team had more of the attempts
    home_minutes: int
    minutes: int
    takeaway: str  # templated sentences on who had the pressure, and for how long
    summary: str  # the text alternative: how to read the chart


@dataclass(frozen=True)
class Dot:
    x: int
    y: int
    side: str
    goal: bool
    label: str


@dataclass(frozen=True)
class ShotMap:
    dots: list[Dot]  # saves first, goals last so they sit on top
    home_label: str
    away_label: str
    summary: str


def _when(shot: Shot) -> str:
    return f"{period_label(shot.period)} {shot.seconds // 60}:{shot.seconds % 60:02d}"


def _game_length(facts: GameFacts, shots: list[Shot]) -> int:
    """Seconds on the x axis: three periods, plus overtime when it was played (or, in a game
    being played, once it has begun)."""
    last = max((s.game_seconds for s in shots), default=0)
    if facts.live:
        played = max(last, facts.elapsed_seconds or 0)
        if played <= 3 * PERIOD_SECONDS:
            return 3 * PERIOD_SECONDS
        return max(3 * PERIOD_SECONDS + OVERTIME_SECONDS, played)
    if facts.result_type == "REG" and last <= 3 * PERIOD_SECONDS:
        return 3 * PERIOD_SECONDS
    return max(3 * PERIOD_SECONDS + OVERTIME_SECONDS, last)


def _live_end(facts: GameFacts, shots: list[Shot]) -> int:
    """How far into a game being played the lines go: the clock, or the latest shot if the
    status does not say (never before a shot already drawn)."""
    last = max((s.game_seconds for s in shots), default=0)
    return max(last + 1, facts.elapsed_seconds or 0)


def _period_marks(length: int, px) -> tuple[list[float], list[Tick]]:
    """Where the lines between periods go, and each period's label under its middle."""
    periods = -(-length // PERIOD_SECONDS) if length > 3 * PERIOD_SECONDS else 3
    lines = [px(p * PERIOD_SECONDS) for p in range(1, periods) if p * PERIOD_SECONDS < length]
    labels = []
    for p in range(1, periods + 1):
        start, stop = (p - 1) * PERIOD_SECONDS, min(p * PERIOD_SECONDS, length)
        if stop > start:
            labels.append(Tick(px((start + stop) / 2), period_label(p)))
    return lines, labels


def flow_chart(facts: GameFacts) -> FlowChart | None:
    shots = [s for s in facts.shots if s.on_goal]
    if not shots:
        return None
    length = _game_length(facts, shots)
    # Where each line stops: the final horn, the overtime goal that ended the game, or, while
    # the game is played, the latest moment we know of.
    end = length
    if facts.live:
        end = _live_end(facts, shots)
    elif facts.result_type == "OT":
        end = max(s.game_seconds for s in shots)
    most = max(sum(1 for s in shots if s.team_id == t.id) for t in (facts.away, facts.home))
    top_value = max(10, -(-most // 10) * 10)
    plot_w, plot_h = FLOW_W - LEFT - RIGHT, FLOW_H - TOP - BOTTOM

    def px(seconds: float) -> float:
        return round(LEFT + plot_w * seconds / length, 1)

    def py(count: float) -> float:
        return round(TOP + plot_h * (1 - count / top_value), 1)

    lines: list[FlowLine] = []
    for side, team in (("away", facts.away), ("home", facts.home)):
        count = 0
        path = [f"M{px(0)},{py(0)}"]
        goals: list[Marker] = []
        for shot in shots:
            if shot.team_id != team.id:
                continue
            count += 1
            path.append(f"H{px(shot.game_seconds)}V{py(count)}")
            if shot.is_goal:
                goals.append(
                    Marker(
                        px(shot.game_seconds),
                        py(count),
                        f"{team.code} goal: {shot.shooter}, {_when(shot)}",
                    )
                )
        path.append(f"H{px(end)}")
        lines.append(
            FlowLine(
                side,
                team.code,
                team.short,
                count,
                "".join(path),
                px(end),
                py(count),
                py(count),
                goals,
            )
        )
    # Keep the two end labels from sitting on top of each other.
    a, b = lines
    if abs(a.label_y - b.label_y) < 13:
        upper, lower = (a, b) if (a.end_y, a.side) <= (b.end_y, b.side) else (b, a)
        mid = (upper.end_y + lower.end_y) / 2
        moved = {upper.side: mid - 6.5, lower.side: mid + 6.5}
        lines = [FlowLine(**{**ln.__dict__, "label_y": round(moved[ln.side], 1)}) for ln in lines]

    period_lines, period_labels = _period_marks(length, px)
    step = 10 if top_value <= 50 else 20
    y_ticks = [Tick(py(v), str(v)) for v in range(0, top_value + 1, step)]

    away, home = lines
    # Play-by-play may be one shot off the box score (docs/feed.md). Totals are only printed
    # when the two agree, so the chart never shows a number the tables contradict.
    exact = away.total == facts.team_shots(facts.away.id) and home.total == facts.team_shots(
        facts.home.id
    )
    goal_count = len(away.goals) + len(home.goals)
    summary = "Running count of each team's shots on goal through the game"
    summary += " so far. " if facts.live else ". "
    if exact:
        verb = "has" if facts.live else "finished with"
        summary += f"{away.name} {verb} {away.total} and {home.name} {home.total}"
        summary += " so far. " if facts.live else ". "
    if goal_count:
        summary += "The dot marks the goal." if goal_count == 1 else "Dots mark the goals."
    return FlowChart(
        width=FLOW_W,
        height=FLOW_H,
        plot_left=LEFT,
        plot_right=FLOW_W - RIGHT,
        plot_top=TOP,
        plot_bottom=FLOW_H - BOTTOM,
        lines=lines,
        y_ticks=y_ticks,
        period_lines=period_lines,
        period_labels=period_labels,
        show_totals=exact,
        summary=summary.strip(),
    )


def minute_gaps(shots: list[Shot], away_id: int, end: int) -> list[int]:
    """For each minute of the game, away attempts minus home attempts in the window around it.

    The window never reaches into another period: an intermission separates them, so pressure
    late in one says nothing about the start of the next.
    """
    gaps = []
    for start in range(0, end, 60):
        period = start // PERIOD_SECONDS + 1
        low, high = start - MOMENTUM_BEFORE, start + MOMENTUM_AFTER
        gap = 0
        for shot in shots:
            if shot.period == period and low <= shot.game_seconds < high:
                gap += 1 if shot.team_id == away_id else -1
        gaps.append(gap)
    return gaps


def _longest_spell(gaps: list[int]) -> tuple[int, int, int]:
    """(length, first minute, sign) of the longest run of minutes one team led, kept inside
    one period. Ties go to the earlier run."""
    best = (0, 0, 0)
    run_start, run_sign = 0, 0
    for minute, gap in enumerate([*gaps, 0]):
        sign = (gap > 0) - (gap < 0)
        new_period = minute % (PERIOD_SECONDS // 60) == 0
        if minute == len(gaps) or sign != run_sign or new_period:
            if run_sign and minute - run_start > best[0]:
                best = (minute - run_start, run_start, run_sign)
            run_start, run_sign = minute, sign
    return best


def _takeaway(facts: GameFacts, gaps: list[int], end: int) -> str:
    away_minutes = sum(1 for g in gaps if g > 0)
    home_minutes = sum(1 for g in gaps if g < 0)
    if not away_minutes and not home_minutes:
        return ""
    ahead, behind = (facts.away, facts.home), (away_minutes, home_minutes)
    if home_minutes > away_minutes:
        ahead, behind = (facts.home, facts.away), (home_minutes, away_minutes)
    (lead, trail), (most, fewest) = ahead, behind
    even = len(gaps) - most - fewest
    rest = "" if not even else f" The other {even} {'was' if even == 1 else 'were'} even."
    span = "the first" if facts.live else "the game's"
    if most - fewest < SHARED_GAP_MINUTES:
        text = (
            f"The pressure {'has been' if facts.live else 'was'} shared: {lead.short} had more "
            f"of it in {most} of {span} {len(gaps)} minutes and {trail.short} in {fewest}.{rest}"
        )
    else:
        text = (
            f"{lead.short} had more of the pressure in {most} of {span} {len(gaps)} "
            f"minutes, {trail.short} in {fewest}.{rest}"
        )
    length, first, sign = _longest_spell(gaps)
    if length >= SPELL_MIN_MINUTES:
        team = facts.away if sign > 0 else facts.home
        period = first * 60 // PERIOD_SECONDS + 1
        start = first * 60 - (period - 1) * PERIOD_SECONDS
        stop = min((first + length) * 60, end) - (period - 1) * PERIOD_SECONDS
        name = period_label(period)
        where = name if "OT" in name else f"the {name} period"
        text += (
            f" The longest spell belonged to {team.short}: {length} minutes in a row, from "
            f"{clock(start)} to {clock(stop)} of {where}."
        )
    return text


def _pressure(facts: GameFacts) -> tuple[list[Shot], int, int, list[int]] | None:
    """(shot attempts, seconds on the axis, seconds played, each minute's gap), or None when
    there is too little play-by-play to say."""
    shots = [s for s in facts.shots if s.period >= 1]
    if not shots:
        return None
    length = _game_length(facts, shots)
    end = length
    if facts.live:
        end = _live_end(facts, shots)
    elif facts.result_type == "OT":
        end = max(s.game_seconds for s in shots) + 1
    gaps = minute_gaps(shots, facts.away.id, end)
    if not any(gaps):
        return None
    return shots, length, end, gaps


def pressure_minutes(facts: GameFacts) -> tuple[int, int, int] | None:
    """(minutes the away team had more of the shot attempts, minutes the home team did, minutes
    played): the numbers behind the momentum chart's sentence."""
    found = _pressure(facts)
    if found is None:
        return None
    gaps = found[3]
    return sum(1 for g in gaps if g > 0), sum(1 for g in gaps if g < 0), len(gaps)


def momentum(facts: GameFacts) -> Momentum | None:
    """Minute by minute, who had more of the shot attempts. None when there is too little
    play-by-play to say."""
    found = _pressure(facts)
    if found is None:
        return None
    shots, length, end, gaps = found
    scale = max(MOMENTUM_MIN_SCALE, max(abs(g) for g in gaps))
    plot_w = FLOW_W - M_LEFT - M_RIGHT
    plot_top, plot_bottom = M_TOP, MOMENTUM_H - M_BOTTOM
    mid = (plot_top + plot_bottom) / 2
    half = mid - plot_top - GOAL_BAND

    def px(seconds: float) -> float:
        return round(M_LEFT + plot_w * seconds / length, 1)

    bars = []
    for minute, gap in enumerate(gaps):
        if not gap:
            continue
        team = facts.away if gap > 0 else facts.home
        left, right = px(minute * 60), px(min((minute + 1) * 60, end))
        height = round(half * abs(gap) / scale, 1)
        period = minute * 60 // PERIOD_SECONDS + 1
        at = clock(minute * 60 - (period - 1) * PERIOD_SECONDS)
        more = "1 more shot attempt" if abs(gap) == 1 else f"{abs(gap)} more shot attempts"
        bars.append(
            Bar(
                x=round(left + 0.4, 1),
                y=round(mid - height, 1) if gap > 0 else mid,
                w=round(max(right - left - 0.8, 0.8), 1),
                h=height,
                side="away" if gap > 0 else "home",
                label=f"{period_label(period)} {at}: {team.code} had {more} around this minute",
            )
        )
    goals = [
        GoalDot(
            x=px(s.game_seconds),
            y=round(plot_bottom - 5 if s.is_home else plot_top + 5, 1),
            side="home" if s.is_home else "away",
            label=f"{facts.team(s.team_id).code} goal: {s.shooter}, {_when(s)}",
        )
        for s in shots
        if s.is_goal
    ]
    period_lines, period_labels = _period_marks(length, px)
    summary = (
        f"Bars above the middle line are minutes when {facts.away.short} had more shot "
        f"attempts; bars below it are {facts.home.short}. A taller bar means a bigger gap."
    )
    if goals:
        summary += " The dot marks the goal." if len(goals) == 1 else " Dots mark the goals."
    return Momentum(
        width=FLOW_W,
        height=MOMENTUM_H,
        plot_left=M_LEFT,
        plot_right=FLOW_W - M_RIGHT,
        plot_top=plot_top,
        plot_bottom=plot_bottom,
        mid_y=mid,
        bars=bars,
        goals=goals,
        period_lines=period_lines,
        period_labels=period_labels,
        away_code=facts.away.code,
        home_code=facts.home.code,
        away_y=round(mid - half / 2, 1),
        home_y=round(mid + half / 2, 1),
        away_minutes=sum(1 for g in gaps if g > 0),
        home_minutes=sum(1 for g in gaps if g < 0),
        minutes=len(gaps),
        takeaway=_takeaway(facts, gaps, end),
        summary=summary,
    )


# The blue lines, in the feed's 600-wide frame (the shot map draws them at the same places).
# The home team attacks toward low x in every period (docs/feed.md).
HOME_ATTACKS_BELOW, AWAY_ATTACKS_ABOVE = 225, 375


@dataclass(frozen=True)
class TerritoryRow:
    label: str  # "Whole game", "1st", "2nd", ...
    home_attack: int  # % of the action in the away team's end (home attacking), left of bar
    middle: int
    away_attack: int  # % in the home team's end (away attacking), right of bar
    events: int


@dataclass(frozen=True)
class Territory:
    home_code: str
    away_code: str
    home_name: str
    away_name: str
    game: TerritoryRow
    periods: list[TerritoryRow]
    takeaway: str
    summary: str


def _percentages(counts: tuple[int, int, int]) -> tuple[int, int, int]:
    """Whole percentages that add up to 100 (largest remainders get the spare points)."""
    total = sum(counts)
    exact = [100 * c / total for c in counts]
    whole = [int(v) for v in exact]
    spare = sorted(range(3), key=lambda i: exact[i] - whole[i], reverse=True)
    for i in spare[: 100 - sum(whole)]:
        whole[i] += 1
    return whole[0], whole[1], whole[2]


def _territory_row(label: str, xs: list[int]) -> TerritoryRow:
    low = sum(1 for x in xs if x < HOME_ATTACKS_BELOW)
    high = sum(1 for x in xs if x > AWAY_ATTACKS_ABOVE)
    home_attack, middle, away_attack = _percentages((low, len(xs) - low - high, high))
    return TerritoryRow(label, home_attack, middle, away_attack, len(xs))


def territory(facts: GameFacts, config: ReviewConfig = CONFIG) -> Territory | None:
    """Where the game was played: the share of located shot attempts, faceoffs and hits in each
    third of the ice. None without faceoffs and hits, or with too few events to say."""
    located = [(s.period, s.x) for s in facts.shots if s.x is not None]
    located += [(s.period, s.x) for s in facts.spots]
    if not facts.spots or len(located) < config.territory_min_events:
        return None
    game = _territory_row("Whole game", [x for _, x in located])
    periods = []
    for period in sorted({p for p, _ in located}):
        xs = [x for p, x in located if p == period]
        if xs:
            periods.append(_territory_row(period_label(period), xs))

    home, away = facts.home, facts.away
    # More action in the away team's end means the home team had the territory.
    if abs(game.home_attack - game.away_attack) < config.territory_even_gap:
        takeaway = (
            f"The play was split almost evenly: {game.home_attack}% of the action was in "
            f"{away.short}'s end and {game.away_attack}% in {home.short}'s."
        )
    else:
        pinned, other = (away, home) if game.home_attack > game.away_attack else (home, away)
        most = max(game.home_attack, game.away_attack)
        least = min(game.home_attack, game.away_attack)
        takeaway = (
            f"More of the game was played in {pinned.short}'s end: {most}% of the action "
            f"was there, against {least}% in {other.short}'s."
        )
    countable = [r for r in periods if r.events >= config.territory_min_period_events]
    if countable:
        tilted = max(countable, key=lambda r: abs(r.home_attack - r.away_attack))
        if abs(tilted.home_attack - tilted.away_attack) >= config.territory_period_gap:
            pinned = away if tilted.home_attack > tilted.away_attack else home
            share = max(tilted.home_attack, tilted.away_attack)
            name = tilted.label if "OT" in tilted.label else f"The {tilted.label} period"
            takeaway += f" {name} tilted the most, with {share}% of it in {pinned.short}'s end."
    summary = (
        f"Each bar splits the action into three parts: in {away.short}'s end "
        f"({home.short} attacking), in the middle of the ice, and in {home.short}'s end "
        f"({away.short} attacking). Counted from {game.events} shot attempts, faceoffs and hits."
    )
    return Territory(
        home_code=home.code,
        away_code=away.code,
        home_name=home.short,
        away_name=away.short,
        game=game,
        periods=periods,
        takeaway=takeaway,
        summary=summary,
    )


def shot_map(facts: GameFacts) -> ShotMap | None:
    shots = [s for s in facts.shots if s.on_goal and s.x is not None and s.y is not None]
    if not shots:
        return None
    dots = [
        Dot(
            x=s.x,
            y=s.y,
            side="home" if s.is_home else "away",
            goal=s.is_goal,
            label=(
                f"{facts.team(s.team_id).code} {'goal' if s.is_goal else 'shot'}: "
                f"{s.shooter}, {_when(s)}"
            ),
        )
        for s in sorted(shots, key=lambda s: s.is_goal)
    ]
    return ShotMap(
        dots=dots,
        home_label=f"{facts.home.short} shooting this way",
        away_label=f"{facts.away.short} shooting this way",
        summary=(
            f"Where each shot on goal was taken from. {facts.home.short} "
            f"{'is attacking' if facts.live else 'attacked'} the left end and "
            f"{facts.away.short} the right end. Filled dots are goals."
        ),
    )
