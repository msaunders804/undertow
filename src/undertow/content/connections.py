"""Storylines between the people in a game: who is facing a former team, who used to be
teammates, who went to the same college or played for the same country, who was drafted by
tonight's opponent, whose birthday it is, who is playing close to where they were born, and who
is near a milestone.

Where it comes from:
- Our own records (exact): rosters by season (`roster_spot`, so a backup goalie who never got
  into a game still counts) and box scores.
- The league's player profiles (`player_bio`): birthplace, and the bio the league writes. Bios
  are prose, so they are read carefully: a college counts only in a line about college hockey
  and only by a phrase from `schools.json`; "college teammates" is said only when the years
  given in both bios overlap, otherwise "both played college hockey at". A teammate named in
  a bio is quoted, not paraphrased.

Every sentence is templated from those facts. Shown on the pre-game page (and so the gamecast)
and in the Game in Review, where a line on what the player did in this game is added.
"""

import json
import re
import threading
import time
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from functools import lru_cache
from importlib import resources

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from undertow.content.game_facts import Team
from undertow.content.game_review import eastern
from undertow.content.team_profile import ordinal
from undertow.data.models import (
    Game,
    GoalieGameStats,
    Player,
    PlayerBio,
    ProTeam,
    RosterSpot,
    Season,
    SkaterGameStats,
)
from undertow.data.models.competition import PWHL_ID

CACHE_SECONDS = 300
MAX_SHOWN = 6
QUOTE_WORDS = 40  # a bio line quoted in full only up to this length
MAX_TEAMMATE_PAIRS = 2
MAX_NATIONAL = 2
MAX_COLLEGE = 2  # lines about a shared college; the biggest groups of real teammates first
# Milestones: points and goals every 25, goalie wins every 25, games every 50. A skater is
# "near" a points milestone within this many points; goals and wins only when the next one is it.
POINTS_STEP, GOALS_STEP, WINS_STEP, GAMES_STEP = 25, 25, 25, 50
POINTS_NEAR = 2

# Lower comes first.
PRIORITY = {
    "birthday": 5,
    "former_team": 10,
    "drafted": 12,
    "milestone": 14,
    "college_teammates": 15,
    "homecoming": 18,
    "named": 20,
    "college": 25,
    "teammates": 30,
    "national": 35,
}

# A bio line counts for college only if it talks about college hockey.
COLLEGE_WORDS = re.compile(
    r"universit|college|NCAA|U SPORTS|USports|freshman|sophomore|junior|senior|graduate|"
    r"collegiate|ECAC|Hockey East|WCHA|CHA|AHA|Frozen Four|RSEQ|OUA|Canada West|AUS",
    re.I,
)
YEARS = re.compile(r"\b((?:19|20)\d{2})(?:\s*[-–]\s*((?:19|20)?\d{2}))?\b")
DRAFTED = re.compile(
    r"Drafted by (?:PWHL )?(?P<team>[^,()]+?) (?:in|with) the (?P<round>\w+) round"
    r"(?: \((?P<pick>\d+)\w{2} overall\))?.*?(?P<year>(?:19|20)\d{2}) PWHL Draft",
    re.I,
)
COUNTRIES = {
    "Canada": ("Canada", "Team Canada", "Canadian"),
    "the United States": ("USA", "U.S.", "United States", "Team USA", "American"),
    "Finland": ("Finland", "Finnish"),
    "Sweden": ("Sweden", "Swedish"),
    "Czechia": ("Czechia", "Czech Republic", "Czech"),
    "Switzerland": ("Switzerland", "Swiss"),
    "Japan": ("Japan", "Japanese"),
    "Germany": ("Germany", "German"),
    "Hungary": ("Hungary", "Hungarian"),
    "Denmark": ("Denmark", "Danish"),
    "Austria": ("Austria", "Austrian"),
    "France": ("France", "French"),
    "Norway": ("Norway", "Norwegian"),
    "Slovakia": ("Slovakia", "Slovak"),
    "China": ("China", "Chinese"),
    "Italy": ("Italy", "Italian"),
}
EVENT_NAMES = {
    "olympics": "the {year} Olympics",
    "worlds": "the {year} World Championship",
    "u18": "the {year} U18 World Championship",
}
EVENT_RANK = {"olympics": 0, "worlds": 1, "u18": 2}


# ---------------------------------------------------------------- the pieces


@dataclass(frozen=True)
class Stint:
    """A player with a team in one season (regular season and playoffs together)."""

    label: str  # "2024-25", or "2024" for the first season
    team_id: int
    games: int = 0
    points: int = 0


@dataclass(frozen=True)
class Person:
    id: int
    name: str
    last: str
    position: str  # F, D, G or ""
    team_id: int  # the side in this game
    birthdate: date | None = None
    birth_place: str = ""
    nationality: str = ""
    bio: tuple[str, ...] = ()
    stints: tuple[Stint, ...] = ()

    @property
    def goalie(self) -> bool:
        return self.position == "G"


@dataclass(frozen=True)
class Connection:
    kind: str
    text: str
    player_ids: tuple[int, ...]  # the first is the one the sentence is about
    priority: int
    source: str = ""  # "league bio" when the fact comes from a bio
    note: str = ""  # in a played game: what the player did in it
    subject: str = ""  # the first player's name (for the face)
    # What `grouped` folds lines on: the team or school, and when. Empty: never folded.
    where: str = ""
    span: str = ""
    first_since: bool = False  # former team: this is the first game against it since leaving
    played: bool = True  # former team: got into a game there (a roster-only goalie did not)


@dataclass(frozen=True)
class Career:
    """Regular-season PWHL totals before this game."""

    games: int = 0
    goals: int = 0
    points: int = 0
    wins: int = 0


@dataclass
class Context:
    """What the pure detectors need besides the people."""

    teams: dict[int, Team]
    current_label: str
    previous_label: str  # the season before this one, or ""
    game_day: date
    home_id: int
    away_id: int
    arena_city: str
    past: bool = False  # the game has been played
    # Filled by `find` from the people in the game, for lines about several players.
    names: dict[int, str] = field(default_factory=dict)
    lasts: dict[int, str] = field(default_factory=dict)
    side: dict[int, int] = field(default_factory=dict)
    goalie_games: dict[tuple[int, str], dict[int, int]] = field(default_factory=dict)
    games_against_since: dict[tuple[int, int], int] = field(default_factory=dict)
    careers: dict[int, Career] = field(default_factory=dict)


# ---------------------------------------------------------------- pure: text helpers


def fold(text: str) -> str:
    """Lower case without accents, for matching names and places."""
    plain = unicodedata.normalize("NFKD", text)
    return "".join(c for c in plain if not unicodedata.combining(c)).casefold()


def season_label(name: str) -> str:
    """'2024-25 Regular Season' -> '2024-25'; '2024 Playoffs' -> '2024'."""
    m = re.search(r"(\d{4})(?:\s*-\s*(\d{2,4}))?", name)
    if not m:
        return name
    return f"{m.group(1)}-{m.group(2)[-2:]}" if m.group(2) else m.group(1)


def labels_by_id(seasons: dict) -> dict[int, str]:
    """Each season's label, with a playoff season under the regular season it ends: the
    feed names them '2026 Playoffs' after '2025-26 Regular Season', so '2026' becomes
    '2025-26'. The first season ('2024') has a one-year name for both."""
    regular = {season_label(s.name) for s in seasons.values() if not s.is_playoff}
    out = {}
    for sid, s in seasons.items():
        label = season_label(s.name)
        if s.is_playoff and label not in regular and label.isdigit():
            year = int(label)
            label = f"{year - 1}-{str(year)[-2:]}"
        out[sid] = label
    return out


def is_preseason(name: str) -> bool:
    return bool(re.search(r"pre-?\s?season", name, re.I))


def when_text(label: str, ctx: Context) -> str:
    if label == ctx.current_label:
        return "earlier this season"
    if label == ctx.previous_label:
        return "last season"
    return f"in {label}"


def plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def join_names(names: list[str]) -> str:
    if len(names) <= 2:
        return " and ".join(names)
    return ", ".join(names[:-1]) + f" and {names[-1]}"


def season_years(text: str) -> set[int]:
    """The seasons (by their starting year) a bio line's years point to. '2021-22' is 2021;
    '2019-2023' is 2019 to 2022; a lone year (a title won in 2023) is the season ending then."""
    out: set[int] = set()
    for m in YEARS.finditer(text):
        start = int(m.group(1))
        if m.group(2):
            end = (
                int(m.group(2)) if len(m.group(2)) == 4 else (start // 100) * 100 + int(m.group(2))
            )
            if end == start + 1:
                out.add(start)
            elif start < end <= start + 6:
                out.update(range(start, end))
        else:
            out.add(start - 1)
    return out


@lru_cache(maxsize=1)
def schools() -> dict[str, tuple[re.Pattern, ...]]:
    data = json.loads(
        resources.files("undertow.content").joinpath("schools.json").read_text("utf-8")
    )
    return {
        name: tuple(re.compile(rf"(?<![\w-]){re.escape(a)}(?![\w-])") for a in aliases)
        for name, aliases in data.items()
        if not name.startswith("_")
    }


@lru_cache(maxsize=1)
def hometowns() -> dict[str, frozenset[str]]:
    data = json.loads(
        resources.files("undertow.content").joinpath("hometowns.json").read_text("utf-8")
    )
    return {
        fold(city): frozenset(fold(t) for t in towns)
        for city, towns in data.items()
        if not city.startswith("_")
    }


def colleges(bio: tuple[str, ...]) -> dict[str, set[int]]:
    """College -> the seasons the bio's lines about it name (may be empty)."""
    found: dict[str, set[int]] = {}
    for line in bio:
        if not COLLEGE_WORDS.search(line):
            continue
        for name, patterns in schools().items():
            if any(p.search(line) for p in patterns):
                found.setdefault(name, set()).update(season_years(line))
    return found


def country_of(line: str, nationality: str) -> str:
    for country, words in COUNTRIES.items():
        if any(re.search(rf"(?<!\w){re.escape(w)}(?!\w)", line) for w in words):
            return country
    for country, words in COUNTRIES.items():
        if nationality and any(fold(nationality) == fold(w) for w in words):
            return country
    return ""


def national_events(bio: tuple[str, ...], nationality: str) -> set[tuple[str, str, int]]:
    """(country, event, year) for each Olympics, World Championship or U18 worlds a bio names."""
    out: set[tuple[str, str, int]] = set()
    for line in bio:
        for sentence in re.split(r"(?<=[.!?])\s+", line):
            if re.search(r"U-?18|Under-?18", sentence, re.I):
                kind = "u18"
            elif re.search(r"Olympi", sentence, re.I):
                kind = "olympics"
            elif re.search(r"World Championship|\bWorlds\b", sentence, re.I):
                kind = "worlds"
            else:
                continue
            if re.search(r"U-?22|U-?20|Under-?2\d|Universiade|University Games", sentence, re.I):
                continue
            country = country_of(sentence, nationality)
            if not country:
                continue
            for m in re.finditer(r"\b(19[89]\d|20\d{2})\b", sentence):
                out.add((country, kind, int(m.group(1))))
    return out


def names_in(line: str, person: Person) -> bool:
    return fold(person.name) in fold(line)


def quote(line: str, person: Person) -> str:
    """The part of a bio line worth quoting. The league runs many facts together with "...";
    a long line is cut to the piece that names the player."""
    if len(line.split()) <= QUOTE_WORDS:
        return line
    pieces = [piece.strip() for piece in re.split(r"\.{3,}|…", line) if piece.strip()]
    for piece in pieces:
        if names_in(piece, person):
            return piece
    return line


# ---------------------------------------------------------------- pure: the detectors


def former_team(p: Person, opponent: Team, ctx: Context) -> Connection | None:
    """A player facing a team they were on (rosters count, so a backup who never played does)."""
    stints = sorted(
        (s for s in p.stints if s.team_id == opponent.id and s.label <= ctx.current_label),
        key=lambda s: s.label,
    )
    if not stints or p.team_id == opponent.id:
        return None
    last = stints[-1]
    when = when_text(last.label, ctx)
    games = sum(s.games for s in stints)
    points = sum(s.points for s in stints)
    who, there = p.name, opponent.short
    if len(stints) == 1:
        if p.goalie:
            role = goalie_role(p.id, opponent.id, last.label, ctx)
            if last.games == 0:
                text = f"{who} was on {there}'s roster {when} as a goalie, without playing a game."
            elif role:
                text = f"{who} was {there}'s {role} {when} ({plural(last.games, 'game')})."
            else:
                text = f"{who} played in goal for {there} {when} ({plural(last.games, 'game')})."
        elif last.games == 0:
            text = f"{who} was on {there}'s roster {when}."
        else:
            text = (
                f"{who} played for {there} {when} "
                f"({plural(last.games, 'game')}, {plural(last.points, 'point')})."
            )
    else:
        tally = plural(games, "game") if p.goalie else f"{plural(games, 'game')}, "
        tally += "" if p.goalie else plural(points, "point")
        where = "in goal for" if p.goalie else "for"
        text = (
            f"{who} played {len(stints)} seasons {where} {there}, most recently {when} "
            f"({tally} in all)."
        )
    since = ctx.games_against_since.get((p.id, opponent.id))
    if since == 0:
        verb = "was" if ctx.past else "is"
        text += f" This {verb} the first game against {there} since."
    return Connection(
        "former_team",
        text,
        (p.id,),
        PRIORITY["former_team"],
        where=there,
        span=when,
        first_since=since == 0,
        played=games > 0,
    )


def goalie_role(player_id: int, team_id: int, label: str, ctx: Context) -> str:
    """'starting goalie' or 'backup goalie' by games played among the team's goalies that
    season; '' when it is not clear (a tie, or a third goalie)."""
    games = ctx.goalie_games.get((team_id, label), {})
    mine = games.get(player_id, 0)
    if mine == 0 or len(games) < 2:
        return ""
    ranked = sorted(games.values(), reverse=True)
    if mine == ranked[0] and ranked[0] > ranked[1]:
        return "starting goalie"
    if mine == ranked[1] and ranked[0] > ranked[1] and (len(ranked) < 3 or ranked[1] > ranked[2]):
        return "backup goalie"
    return ""


def drafted(p: Person, opponent: Team) -> tuple[str, str] | None:
    """(year, pick text) if the bio says the opponent drafted this player."""
    for line in p.bio:
        m = DRAFTED.search(line)
        if not m:
            continue
        team = fold(m.group("team"))
        if fold(opponent.city) in team or fold(opponent.name) in team:
            pick = f", {ordinal(int(m.group('pick')))} overall" if m.group("pick") else ""
            return m.group("year"), pick
    return None


def teammates(a: Person, b: Person, ctx: Context) -> Connection | None:
    """Former teammates on a third team, now on opposite sides."""
    a_spots = {(s.label, s.team_id) for s in a.stints}
    shared = sorted(
        (label, team)
        for label, team in a_spots & {(s.label, s.team_id) for s in b.stints}
        if team not in (ctx.home_id, ctx.away_id) and label <= ctx.current_label
    )
    if not shared or team_of(ctx, shared[-1][1]) is None:
        return None
    label, team_id = shared[-1]
    club = team_of(ctx, team_id).short
    labels = sorted({lbl for lbl, t in shared if t == team_id})
    span = (
        when_text(label, ctx) if len(labels) == 1 else f"for {len(labels)} seasons, through {label}"
    )
    text = f"{a.name} and {b.name} were teammates in {club} {span}."
    return Connection(
        "teammates",
        text,
        (a.id, b.id),
        PRIORITY["teammates"] + 1 - len(labels),
        where=club,
        span=span,
    )


def team_of(ctx: Context, team_id: int) -> Team | None:
    return ctx.teams.get(team_id)


def college(a: Person, b: Person) -> Connection | None:
    mine, theirs = colleges(a.bio), colleges(b.bio)
    for school in sorted(set(mine) & set(theirs)):
        overlap = mine[school] & theirs[school]
        if overlap:
            first, last = min(overlap), max(overlap)
            span = f"{first}-{str(first + 1)[-2:]}"
            if last > first:
                span = f"{first}-{str(last + 1)[-2:]}"
            text = f"{a.name} and {b.name} were college teammates at {school} ({span})."
            kind = "college_teammates"
        else:
            text = f"{a.name} and {b.name} both played college hockey at {school}."
            kind, span = "college", ""
        return Connection(
            kind, text, (a.id, b.id), PRIORITY[kind], source="league bios", where=school, span=span
        )
    return None


def named(a: Person, b: Person, ctx: Context) -> Connection | None:
    """A bio that names a player on the other side: quoted as the league wrote it."""
    for line in a.bio:
        if names_in(line, b):
            other = team_of(ctx, b.team_id)
            now = f", now with {other.short}" if other else ""
            text = f"{a.name}'s league bio names {b.name}{now}: “{quote(line, b)}”"
            return Connection("named", text, (a.id, b.id), PRIORITY["named"], source="league bio")
    return None


def national(home: list[Person], away: list[Person], ctx: Context) -> list[Connection]:
    """Players on both sides who were on the same national team at the same event."""
    by_event: dict[tuple[str, str, int], dict[int, list[Person]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for p in home + away:
        for event in national_events(p.bio, p.nationality):
            by_event[event][p.team_id].append(p)
    out = []
    events = sorted(
        (e for e, sides in by_event.items() if len(sides) == 2),
        key=lambda e: (EVENT_RANK[e[1]], -e[2]),
    )
    for country, kind, year in events[:MAX_NATIONAL]:
        sides = by_event[(country, kind, year)]
        event = EVENT_NAMES[kind].format(year=year)
        parts = []
        for team_id in (ctx.away_id, ctx.home_id):
            people = sorted(sides[team_id], key=lambda p: p.last)
            team = ctx.teams[team_id].short
            if len(people) > 3:
                parts.append(f"{len(people)} {team} players")
            else:
                parts.append(f"{join_names([p.name for p in people])} ({team})")
        if sum(len(v) for v in sides.values()) == 2:
            text = f"{parts[0]} and {parts[1]} were teammates for {country} at {event}."
        else:
            text = f"{parts[0]} and {parts[1]} all played for {country} at {event}."
        ids = tuple(p.id for team_id in (ctx.away_id, ctx.home_id) for p in sides[team_id])
        rank = PRIORITY["national"] + EVENT_RANK[kind]
        out.append(Connection("national", text, ids, rank, source="league bios"))
    return out


def birthday(p: Person, ctx: Context) -> Connection | None:
    b = p.birthdate
    if b is None or (b.month, b.day) != (ctx.game_day.month, ctx.game_day.day):
        return None
    age = ctx.game_day.year - b.year
    verb = "turned" if ctx.past else "turns"
    day = "that day" if ctx.past else "today"
    return Connection("birthday", f"{p.name} {verb} {age} {day}.", (p.id,), PRIORITY["birthday"])


def homecoming(p: Person, ctx: Context) -> Connection | None:
    """A visiting player born near the arena."""
    if p.team_id != ctx.away_id or not p.birth_place:
        return None
    towns = hometowns().get(fold(ctx.arena_city))
    parts = [x.strip() for x in p.birth_place.split(",")]
    if not towns or len(parts) < 2 or fold(f"{parts[0]}, {parts[1]}") not in towns:
        return None
    town = f"{parts[0]}, {parts[1]}"
    verb = "played" if ctx.past else "plays"
    text = f"{p.name}, born in {town}, {verb} a road game close to home."
    return Connection("homecoming", text, (p.id,), PRIORITY["homecoming"], source="league profile")


def milestone(p: Person, career: Career, past: bool) -> Connection | None:
    """The next goal, win or game is a round number, or a points milestone is close."""
    if past:
        return None  # in a played game the totals already include it; the review has records
    who = p.name
    if p.goalie:
        if career.wins and (career.wins + 1) % WINS_STEP == 0:
            n = career.wins + 1
            text = f"{who} has {career.wins} regular-season wins; the next is the {ordinal(n)}."
            return Connection("milestone", text, (p.id,), PRIORITY["milestone"])
    else:
        nxt = (career.points // POINTS_STEP + 1) * POINTS_STEP
        if career.points and 0 < nxt - career.points <= POINTS_NEAR:
            gap = nxt - career.points
            text = f"{who} is {plural(gap, 'point')} from {nxt} in the PWHL regular season."
            return Connection("milestone", text, (p.id,), PRIORITY["milestone"])
        if career.goals and (career.goals + 1) % GOALS_STEP == 0:
            n = career.goals + 1
            text = f"{who} has {career.goals} regular-season goals; the next is the {ordinal(n)}."
            return Connection("milestone", text, (p.id,), PRIORITY["milestone"])
    if career.games and (career.games + 1) % GAMES_STEP == 0:
        n = career.games + 1
        text = (
            f"{who} has played {career.games} PWHL regular-season games; "
            f"the next is the {ordinal(n)}."
        )
        return Connection("milestone", text, (p.id,), PRIORITY["milestone"] + 2)
    return None


def find(people: list[Person], ctx: Context) -> list[Connection]:
    """Every connection in the game, best first, one per player pair and kind."""
    home = [p for p in people if p.team_id == ctx.home_id]
    away = [p for p in people if p.team_id == ctx.away_id]
    teams = ctx.teams
    ctx.names = {p.id: p.name for p in people}
    ctx.lasts = {p.id: fold(p.last) for p in people}
    ctx.side = {p.id: p.team_id for p in people}
    out: list[Connection] = []
    for p in people:
        opponent = teams[ctx.away_id if p.team_id == ctx.home_id else ctx.home_id]
        former = former_team(p, opponent, ctx)
        draft = drafted(p, opponent)
        if former is not None:
            if draft is not None:
                year, pick = draft
                former = replace(
                    former,
                    text=former.text + f" {opponent.short} drafted {p.name} in {year}{pick}.",
                )
            out.append(former)
        elif draft is not None:
            year, pick = draft
            text = f"{p.name} was drafted by {opponent.short} in {year}{pick}."
            out.append(
                Connection("drafted", text, (p.id,), PRIORITY["drafted"], source="league bio")
            )
        for detector in (birthday, homecoming):
            found = detector(p, ctx)
            if found is not None:
                out.append(found)
        found = milestone(p, ctx.careers.get(p.id, Career()), ctx.past)
        if found is not None:
            out.append(found)

    pairs: dict[frozenset[int], Connection] = {}
    shared_teams: list[Connection] = []
    for a in away:
        for b in home:
            for found in (college(a, b), named(a, b, ctx), named(b, a, ctx)):
                if found is None:
                    continue
                key = frozenset(found.player_ids)
                if key not in pairs or found.priority < pairs[key].priority:
                    pairs[key] = found
            mates = teammates(a, b, ctx)
            if mates is not None:
                shared_teams.append(mates)
    out.extend(pairs.values())
    # Many players share a past team (expansion drafts moved dozens): one line per club, and
    # only the longest-standing few.
    shared_teams = grouped([c for c in shared_teams if frozenset(c.player_ids) not in pairs], ctx)
    shared_teams.sort(key=lambda c: (c.priority, -len(c.player_ids), c.text))
    out = grouped(out, ctx) + shared_teams[:MAX_TEAMMATE_PAIRS]
    # Most players went to one of a dozen colleges, so every game has several such lines.
    schools = [c for c in out if c.kind in ("college", "college_teammates")]
    schools.sort(key=lambda c: (c.priority, -len(c.player_ids), c.text))
    dropped = {id(c) for c in schools[MAX_COLLEGE:]}
    out = [c for c in out if id(c) not in dropped]
    out.extend(national(home, away, ctx))
    out.sort(key=lambda c: (c.priority, -len(c.player_ids), c.text))
    return out


def grouped(found: list[Connection], ctx: Context) -> list[Connection]:
    """Fold lines that say the same thing about different players into one: four players who
    all left Montréal last season are one sentence, not four. A line that stands alone keeps
    its own wording, with its detail."""
    names = {p_id: name for p_id, name in ctx.names.items()}
    order = {p_id: last for p_id, last in ctx.lasts.items()}
    keys: dict[tuple, list[Connection]] = defaultdict(list)
    out: list[Connection] = []
    for c in found:
        if not c.where or c.kind not in (
            "former_team",
            "teammates",
            "college_teammates",
            "college",
        ):
            out.append(c)
        elif c.kind == "former_team":
            keys[(c.kind, c.where, c.span, ctx.side.get(c.player_ids[0]))].append(c)
        elif c.kind == "teammates":
            keys[(c.kind, c.where, c.span)].append(c)
        else:
            keys[("college", c.where)].append(c)
    for key, items in keys.items():
        ids = sorted({i for c in items for i in c.player_ids}, key=lambda i: (order.get(i, ""), i))
        if len(items) == 1 or any(i not in names for i in ids):
            out.extend(items)
            continue
        who = join_names([names[i] for i in ids])
        both = "both" if len(ids) == 2 else "all"
        first = min(items, key=lambda c: c.priority)
        where, span = first.where, first.span
        if key[0] == "former_team":
            verb = f"{both} played for" if all(c.played for c in items) else f"were {both} with"
            text = f"{who} {verb} {where} {span}."
            if all(c.first_since for c in items):
                was = "was" if ctx.past else "is"
                text += f" This {was} their first game against {where} since."
        elif key[0] == "teammates":
            text = f"{who} were {both} teammates in {where} {span}."
        else:
            spans = {c.span for c in items if c.kind == "college_teammates"}
            if len(spans) == 1 and all(c.kind == "college_teammates" for c in items):
                text = f"{who} were {both} college teammates at {where} ({spans.pop()})."
            elif spans:
                text = f"{who} {both} played college hockey at {where}, some of them together."
            else:
                text = f"{who} {both} played college hockey at {where}."
        out.append(replace(first, text=text, player_ids=tuple(ids), first_since=False, played=True))
    return out


def game_note(goalie: bool, line: tuple | None) -> str:
    """What a player did in this game, for a connection in the review or gamecast."""
    if line is None:
        return ""
    if goalie:
        saves, shots, decision = line
        if not shots:
            return ""
        result = " and the win" if decision == "W" else ""
        return f"In this game: {saves} saves on {shots} shots{result}."
    goals, assists = line
    if goals + assists == 0:
        return ""
    bits = [plural(goals, "goal")] if goals else []
    if assists:
        bits.append(plural(assists, "assist"))
    return f"In this game: {' and '.join(bits)}."


def note_for(c: Connection, notes: dict[int, str], people: dict[int, Person]) -> str:
    """The line on what a connection's players did in this game. One or two players: the first
    one's line, as before. A group of former players: each one who did something, by name."""
    if c.kind == "national":
        return ""
    if len(c.player_ids) == 1 or (len(c.player_ids) == 2 and c.kind != "former_team"):
        return notes.get(c.player_ids[0], "")
    if c.kind != "former_team":
        return ""
    prefix = "In this game: "
    bits = [
        f"{people[pid].last} {notes[pid][len(prefix) :].rstrip('.')}"
        for pid in c.player_ids
        if notes.get(pid, "").startswith(prefix)
    ]
    return f"{prefix}{'; '.join(bits)}." if bits else ""


# ---------------------------------------------------------------- loading


def _sides(session: Session, game: Game) -> dict[int, set[int]]:
    """The players on each side: the box score once there is one, else this season's roster
    (players still with the team and available)."""
    sides: dict[int, set[int]] = {game.home_team_id: set(), game.away_team_id: set()}
    if game.status in ("live", "final"):
        for model in (SkaterGameStats, GoalieGameStats):
            for pid, tid in session.execute(
                select(model.player_id, model.team_id).where(model.game_id == game.id)
            ):
                if tid in sides:
                    sides[tid].add(pid)
        if all(sides.values()):
            return sides
    for team_id in sides:
        rostered = set(
            session.scalars(
                select(RosterSpot.player_id).where(
                    RosterSpot.season_id == game.season_id, RosterSpot.team_id == team_id
                )
            )
        )
        current = select(Player.id).where(Player.pro_team_id == team_id, Player.status == "active")
        if rostered:
            current = current.where(Player.id.in_(rostered))
        sides[team_id] = set(session.scalars(current))
    return sides


def _seasons(session: Session) -> dict[int, Season]:
    return {
        s.id: s
        for s in session.scalars(select(Season).where(Season.competition_id == PWHL_ID))
        if not is_preseason(s.name)
    }


def _stints(
    session: Session, ids: set[int], seasons: dict[int, Season], before: datetime
) -> dict[int, dict[tuple[str, int], list[int]]]:
    """player -> (label, team) -> [games, points], from rosters and box scores before the game."""
    out: dict[int, dict[tuple[str, int], list[int]]] = defaultdict(dict)
    labels = labels_by_id(seasons)
    for pid, sid, tid in session.execute(
        select(RosterSpot.player_id, RosterSpot.season_id, RosterSpot.team_id).where(
            RosterSpot.player_id.in_(ids)
        )
    ):
        if sid in seasons:
            out[pid].setdefault((labels[sid], tid), [0, 0])
    for pid, sid, tid, goals, assists in session.execute(
        select(
            SkaterGameStats.player_id,
            Game.season_id,
            SkaterGameStats.team_id,
            SkaterGameStats.goals,
            SkaterGameStats.assists,
        )
        .join(Game, Game.id == SkaterGameStats.game_id)
        .where(SkaterGameStats.player_id.in_(ids), Game.start_utc < before)
    ):
        if sid in seasons:
            tally = out[pid].setdefault((labels[sid], tid), [0, 0])
            tally[0] += 1
            tally[1] += goals + assists
    for pid, sid, tid in session.execute(
        select(GoalieGameStats.player_id, Game.season_id, GoalieGameStats.team_id)
        .join(Game, Game.id == GoalieGameStats.game_id)
        .where(
            GoalieGameStats.player_id.in_(ids),
            GoalieGameStats.toi_seconds > 0,
            Game.start_utc < before,
        )
    ):
        if sid in seasons:
            out[pid].setdefault((labels[sid], tid), [0, 0])[0] += 1
    return out


def _goalie_games(
    session: Session, wanted: set[tuple[int, str]], seasons: dict[int, Season]
) -> dict[tuple[int, str], dict[int, int]]:
    """For each (team, season label): games played by each of its goalies."""
    if not wanted:
        return {}
    by_label = labels_by_id(seasons)
    sids = [sid for sid, lbl in by_label.items() if any(lbl == w[1] for w in wanted)]
    out: dict[tuple[int, str], dict[int, int]] = defaultdict(lambda: defaultdict(int))
    for pid, sid, tid in session.execute(
        select(GoalieGameStats.player_id, Game.season_id, GoalieGameStats.team_id)
        .join(Game, Game.id == GoalieGameStats.game_id)
        .where(
            Game.season_id.in_(sids),
            GoalieGameStats.team_id.in_({w[0] for w in wanted}),
            GoalieGameStats.toi_seconds > 0,
        )
    ):
        key = (tid, by_label[sid])
        if key in wanted:
            out[key][pid] += 1
    # Goalies on the roster who never played count too (as 0), so a third goalie is seen.
    for pid, sid, tid in session.execute(
        select(RosterSpot.player_id, RosterSpot.season_id, RosterSpot.team_id)
        .join(Player, Player.id == RosterSpot.player_id)
        .where(RosterSpot.season_id.in_(sids), Player.position == "G")
    ):
        key = (tid, by_label[sid])
        if key in wanted:
            out[key].setdefault(pid, 0)
    return {k: dict(v) for k, v in out.items()}


def _games_against_since(
    session: Session,
    people: list[Person],
    game: Game,
    seasons: dict[int, Season],
) -> dict[tuple[int, int], int]:
    """For each player who was on the opponent: games played against them since leaving."""
    out: dict[tuple[int, int], int] = {}
    labels = labels_by_id(seasons)
    for p in people:
        opponent = game.away_team_id if p.team_id == game.home_team_id else game.home_team_id
        mine = [s for s in p.stints if s.team_id == opponent]
        if not mine:
            continue
        last_label = max(s.label for s in mine)
        last_game = None
        for model in (SkaterGameStats, GoalieGameStats):
            found = session.scalar(
                select(Game.start_utc)
                .join(model, model.game_id == Game.id)
                .where(model.player_id == p.id, model.team_id == opponent)
                .order_by(Game.start_utc.desc())
                .limit(1)
            )
            if found is not None and (last_game is None or found > last_game):
                last_game = found
        count = 0
        for model in (SkaterGameStats, GoalieGameStats):
            rows = session.execute(
                select(Game.start_utc, Game.season_id)
                .join(model, model.game_id == Game.id)
                .where(
                    model.player_id == p.id,
                    model.team_id != opponent,
                    or_(Game.home_team_id == opponent, Game.away_team_id == opponent),
                    Game.start_utc < game.start_utc,
                    Game.status == "final",
                )
            ).all()
            for start, sid in rows:
                if sid not in labels:
                    continue
                if last_game is not None:
                    count += start > last_game
                else:
                    count += labels[sid] > last_label
        out[(p.id, opponent)] = count
    return out


def _careers(
    session: Session, people: list[Person], seasons: dict[int, Season], before: datetime
) -> dict[int, Career]:
    regular = [sid for sid, s in seasons.items() if not s.is_playoff]
    ids = [p.id for p in people]
    totals: dict[int, list[int]] = defaultdict(lambda: [0, 0, 0, 0])  # games goals points wins
    for pid, goals, assists in session.execute(
        select(SkaterGameStats.player_id, SkaterGameStats.goals, SkaterGameStats.assists)
        .join(Game, Game.id == SkaterGameStats.game_id)
        .where(
            SkaterGameStats.player_id.in_(ids),
            Game.season_id.in_(regular),
            Game.status == "final",
            Game.start_utc < before,
        )
    ):
        t = totals[pid]
        t[0] += 1
        t[1] += goals
        t[2] += goals + assists
    for pid, decision in session.execute(
        select(GoalieGameStats.player_id, GoalieGameStats.decision)
        .join(Game, Game.id == GoalieGameStats.game_id)
        .where(
            GoalieGameStats.player_id.in_(ids),
            GoalieGameStats.toi_seconds > 0,
            Game.season_id.in_(regular),
            Game.status == "final",
            Game.start_utc < before,
        )
    ):
        t = totals[pid]
        t[0] += 1
        t[3] += decision == "W"
    return {pid: Career(*t) for pid, t in totals.items()}


def _notes(session: Session, game: Game, people: dict[int, Person]) -> dict[int, str]:
    notes: dict[int, str] = {}
    for pid, goals, assists in session.execute(
        select(SkaterGameStats.player_id, SkaterGameStats.goals, SkaterGameStats.assists).where(
            SkaterGameStats.game_id == game.id
        )
    ):
        if pid in people and not people[pid].goalie:
            notes[pid] = game_note(False, (goals, assists))
    for pid, saves, shots, decision in session.execute(
        select(
            GoalieGameStats.player_id,
            GoalieGameStats.saves,
            GoalieGameStats.shots_against,
            GoalieGameStats.decision,
        ).where(GoalieGameStats.game_id == game.id, GoalieGameStats.toi_seconds > 0)
    ):
        if pid in people:
            notes[pid] = game_note(True, (saves, shots, decision if game.status == "final" else ""))
    return notes


def arena_city(game: Game, home: Team) -> str:
    """The arena's city: from the venue when it names one of our cities (a neutral-site game),
    else the home team's."""
    place = fold(f"{game.venue_name} {game.venue_location}")
    for city in hometowns():
        if city and city in place:
            return city
    return home.city


def build(session: Session, game_id: int) -> list[Connection]:
    game = session.get(Game, game_id)
    if game is None or game.competition_id != PWHL_ID:
        return []
    seasons = _seasons(session)
    season = session.get(Season, game.season_id)
    if season is None:
        return []
    teams = {
        t.id: Team(id=t.id, code=t.code, name=t.name, city=t.city)
        for t in session.scalars(select(ProTeam).where(ProTeam.competition_id == PWHL_ID))
    }
    if game.home_team_id not in teams or game.away_team_id not in teams:
        return []
    sides = _sides(session, game)
    ids = set().union(*sides.values())
    if not ids:
        return []
    side_of = {pid: tid for tid, pids in sides.items() for pid in pids}
    players = {p.id: p for p in session.scalars(select(Player).where(Player.id.in_(ids)))}
    bios = {
        b.player_id: b
        for b in session.scalars(select(PlayerBio).where(PlayerBio.player_id.in_(ids)))
    }
    stints = _stints(session, ids, seasons, game.start_utc)
    people = []
    for pid, player in players.items():
        bio = bios.get(pid)
        people.append(
            Person(
                id=pid,
                name=f"{player.first_name} {player.last_name}".strip(),
                last=player.last_name,
                position=player.position or "",
                team_id=side_of[pid],
                birthdate=player.birthdate,
                birth_place=bio.birth_place if bio else "",
                nationality=bio.nationality if bio else "",
                bio=tuple(bio.bio.splitlines()) if bio and bio.bio else (),
                stints=tuple(
                    Stint(label, team, games, points)
                    for (label, team), (games, points) in stints.get(pid, {}).items()
                ),
            )
        )
    season_labels = labels_by_id({**seasons, season.id: season})
    current = season_labels[season.id]
    labels = sorted(set(season_labels.values()))
    earlier = [lbl for lbl in labels if lbl < current]
    home = teams[game.home_team_id]
    ctx = Context(
        teams=teams,
        current_label=current,
        previous_label=earlier[-1] if earlier else "",
        game_day=eastern(game.start_utc).date(),
        home_id=game.home_team_id,
        away_id=game.away_team_id,
        arena_city=arena_city(game, home),
        past=game.status == "final",
    )
    wanted_roles = {
        (s.team_id, s.label)
        for p in people
        if p.goalie
        for s in p.stints
        if s.team_id in (game.home_team_id, game.away_team_id) and s.team_id != p.team_id
    }
    ctx.goalie_games = _goalie_games(session, wanted_roles, seasons)
    ctx.games_against_since = _games_against_since(session, people, game, seasons)
    if game.status != "final":
        ctx.careers = _careers(session, people, seasons, game.start_utc)
    by_id = {p.id: p for p in people}
    found = [replace(c, subject=by_id[c.player_ids[0]].name) for c in find(people, ctx)]
    if game.status in ("live", "final"):
        notes = _notes(session, game, by_id)
        found = [replace(c, note=note_for(c, notes, by_id)) for c in found]
    return found[:MAX_SHOWN]


_lock = threading.Lock()
_cache: dict[int, tuple[float, list[Connection]]] = {}


def get(session: Session, game_id: int) -> list[Connection]:
    """`build`, kept a few minutes per game."""
    with _lock:
        hit = _cache.get(game_id)
        if hit is not None and time.monotonic() <= hit[0]:
            return hit[1]
    found = build(session, game_id)
    with _lock:
        for stale in [k for k, (until, _) in _cache.items() if until < time.monotonic()]:
            del _cache[stale]
        _cache[game_id] = (time.monotonic() + CACHE_SECONDS, found)
    return found


def clear_cache() -> None:
    with _lock:
        _cache.clear()
