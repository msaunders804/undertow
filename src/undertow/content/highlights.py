"""Official highlight videos for games: reading YouTube titles and matching them to games.

Pure: no database and no network. The worker job (`highlights_job.py`) feeds it uploads from the
league's and teams' channels and stores what it returns; the Game in Review shows the best
public match with YouTube's own player.

A title is a highlight when it says so ("Highlights", "Faits saillants") or when it is nothing
but the two teams and a date ("PWHL: Boston Fleet at Toronto Sceptres | December 12, 2026", the
league's own format). Press conferences, single goals, player reels and preseason are not.

A match is high confidence when the title names both teams, a game between them started
between 7 days before the video and the video, and the game is the one meant: the title's date
is its date, or it is the only such game, or it started within 48 hours before the video. Anything
less (one team named, two games it could be, a date that points elsewhere) is low: stored and
listed for review, never shown.
"""

import json
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import lru_cache
from importlib import resources
from zoneinfo import ZoneInfo

EASTERN = ZoneInfo("America/New_York")
WINDOW = timedelta(days=7)  # a video counts for games up to this long before it
RECENT = timedelta(hours=48)  # the latest game within this long is the one meant
NO_SHOW_AFTER = timedelta(hours=48)  # after this, "no official highlights were posted"
GAME_LENGTH = timedelta(hours=3)  # a game with no final time is taken as over by then
# Highlights run 2 to 15 minutes; the league also posts edited full games (over an hour).
MAX_HIGHLIGHT_SECONDS = 20 * 60

HIGHLIGHT = re.compile(r"highlights?|faits saillants|temps forts", re.I)
NOT_HIGHLIGHT = re.compile(
    r"press|post[\s-]?game|pre[\s-]?game|pre[\s-]?season|conf[ée]rence|dispo|m[ée]dias?|"
    r"mic'?d|interview|practice|entra[iî]nement|training camp|behind the scenes|vlog|"
    r"every .* goal|shorts?\b|#shorts|full game|condensed|replay|draft|reel",
    re.I,
)
GOAL_CLIP = re.compile(r"\bgoals?\b|\bbut\b|\bsave\b|\barr[êe]t\b", re.I)
SEPARATORS = re.compile(
    r"\bPWHL\b|\bLPHF\b|\bvs\b\.?|\bv\b\.?|\bat\b|\bcontre\b|@|[|:\-–—.,/()]|\bgame\s*\d+\b|"
    r"\br\d+\s*m\d+\b|\bround\s*\d+\b|\bplayoffs?\b|\bséries\b|\bregular season\b|"
    r"\bSO\b|\bOT\b|\b\d?OT\b|shootout|overtime|tirs de barrage|prolongation|\bfinal\b",
    re.I,
)

MONTHS = {
    "jan": 1, "january": 1, "janvier": 1,
    "feb": 2, "february": 2, "février": 2, "fevrier": 2,
    "mar": 3, "march": 3, "mars": 3,
    "apr": 4, "april": 4, "avril": 4,
    "may": 5, "mai": 5,
    "jun": 6, "june": 6, "juin": 6,
    "jul": 7, "july": 7, "juillet": 7,
    "aug": 8, "august": 8, "août": 8, "aout": 8,
    "sep": 9, "sept": 9, "september": 9, "septembre": 9,
    "oct": 10, "october": 10, "octobre": 10,
    "nov": 11, "november": 11, "novembre": 11,
    "dec": 12, "december": 12, "décembre": 12, "decembre": 12,
}  # fmt: skip
_MONTH = "|".join(sorted(MONTHS, key=len, reverse=True))
DATE_EN = re.compile(rf"\b({_MONTH})\.?,?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})\b", re.I)
DATE_EN_NO_YEAR = re.compile(rf"\b({_MONTH})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?\b(?!,?\s*\d)", re.I)
DATE_FR = re.compile(rf"\b(\d{{1,2}})(?:er)?\s+({_MONTH})\s+(\d{{4}})\b", re.I)
DATE_NUM = re.compile(r"\b(\d{1,2})[./](\d{1,2})[./](\d{2}|\d{4})\b")


# ---------------------------------------------------------------- teams


@dataclass(frozen=True)
class TeamName:
    id: int
    code: str
    name: str
    city: str
    nickname: str


@lru_cache(maxsize=1)
def _aliases() -> dict[str, tuple[str, ...]]:
    raw = resources.files("undertow.content").joinpath("team_aliases.json").read_text("utf-8")
    return {k: tuple(v) for k, v in json.loads(raw).items() if not k.startswith("_")}


def fold(text: str) -> str:
    """Accents off, case kept."""
    plain = unicodedata.normalize("NFKD", text)
    return "".join(c for c in plain if not unicodedata.combining(c))


@dataclass(frozen=True)
class TeamIndex:
    """Every phrase that names a team, longest first, so 'San Jose Sea Lions' is read before
    'SEA' could be."""

    phrases: tuple[tuple[re.Pattern, int], ...]
    by_id: dict[int, TeamName]


def team_index(teams: list[TeamName]) -> TeamIndex:
    found: dict[str, tuple[int, bool]] = {}  # phrase -> (team id, is a code)
    for t in teams:
        words = [t.name, t.city, *_aliases().get(t.code, ())]
        if t.nickname and t.nickname.upper() != "PWHL":
            words.append(t.nickname)
        for w in words:
            w = fold(w).strip()
            if w and fold(w).upper() not in ("PWHL",):
                found.setdefault(w, (t.id, False))
        found.setdefault(t.code, (t.id, True))
        for alias in _aliases().get(t.code, ()):
            if alias.isupper() and len(alias) <= 3:
                found[alias] = (t.id, True)
    patterns = []
    for phrase, (team_id, is_code) in sorted(found.items(), key=lambda kv: -len(kv[0])):
        if is_code or (phrase.isupper() and len(phrase) <= 3):
            pattern = re.compile(rf"(?<![A-Za-z0-9]){re.escape(phrase)}(?![A-Za-z0-9])")
        else:
            # As written ("Charge", not "in charge"), or all in capitals ("BOSTON FLEET").
            forms = {phrase, phrase.upper()}
            words = "|".join(r"\s+".join(re.escape(p) for p in f.split()) for f in forms)
            pattern = re.compile(rf"(?<![A-Za-z0-9])(?:{words})(?![A-Za-z0-9])")
        patterns.append((pattern, team_id))
    return TeamIndex(tuple(patterns), {t.id: t for t in teams})


# ---------------------------------------------------------------- titles


@dataclass(frozen=True)
class ParsedTitle:
    team_ids: tuple[int, ...]  # in the order the title names them
    date: date | None
    highlight: bool
    why: str  # why it is or is not a highlight


def title_date(title: str, published: datetime | None = None) -> date | None:
    """The date a title gives: 'Dec. 13th, 2026', 'December 12, 2026', '12 décembre 2026',
    '12.12.26' (month first), or 'Dec. 10th' with the year taken from when the video was
    posted. None if none or not a real date."""
    text = fold(title)
    m = DATE_EN.search(text)
    try:
        if m:
            return date(int(m.group(3)), MONTHS[m.group(1).lower()], int(m.group(2)))
        m = DATE_FR.search(text)
        if m:
            return date(int(m.group(3)), MONTHS[fold(m.group(2)).lower()], int(m.group(1)))
        m = DATE_NUM.search(text)
        if m:
            year = int(m.group(3))
            year = year + 2000 if year < 100 else year
            return date(year, int(m.group(1)), int(m.group(2)))
        m = DATE_EN_NO_YEAR.search(text)
        if m and published is not None:
            posted = published.astimezone(EASTERN).date()
            day = date(posted.year, MONTHS[m.group(1).lower()], int(m.group(2)))
            # A December game in a video posted in January belongs to the year before.
            return day.replace(year=day.year - 1) if day > posted + timedelta(days=1) else day
    except (ValueError, KeyError):
        return None
    return None


def parse_title(title: str, index: TeamIndex, published: datetime | None = None) -> ParsedTitle:
    text = fold(title)
    found: list[int] = []
    rest = text
    for pattern, team_id in index.phrases:
        if pattern.search(rest) and team_id not in found:
            found.append(team_id)
        rest = pattern.sub(" ", rest)
    when = title_date(title, published)
    for pattern in (DATE_EN, DATE_FR, DATE_NUM, DATE_EN_NO_YEAR):
        rest = pattern.sub(" ", rest)
    if NOT_HIGHLIGHT.search(text):
        return ParsedTitle(tuple(found), when, False, "press, preseason or other non-game video")
    if HIGHLIGHT.search(text):
        if GOAL_CLIP.search(text) and len(found) < 2:
            return ParsedTitle(tuple(found), when, False, "a player clip")
        return ParsedTitle(tuple(found), when, True, "says highlights")
    leftover = SEPARATORS.sub(" ", rest).split()
    if not leftover and len(found) == 2:
        return ParsedTitle(tuple(found), when, True, "teams and date only")
    return ParsedTitle(tuple(found), when, False, "no highlights wording")


# ---------------------------------------------------------------- matching


@dataclass(frozen=True)
class GameRef:
    id: int
    home_id: int
    away_id: int
    start_utc: datetime

    @property
    def day(self) -> date:
        return self.start_utc.astimezone(EASTERN).date()


@dataclass(frozen=True)
class Match:
    game_id: int
    confidence: str  # high / low
    reason: str


def match(parsed: ParsedTitle, published: datetime, games: list[GameRef]) -> Match | None:
    """The game a highlight video is for, or None. `games`: played games, any teams."""
    if not parsed.highlight or not parsed.team_ids or len(parsed.team_ids) > 2:
        return None
    teams = set(parsed.team_ids)
    in_window = [
        g
        for g in games
        if g.start_utc <= published <= g.start_utc + WINDOW and teams <= {g.home_id, g.away_id}
    ]
    if not in_window:
        return None
    in_window.sort(key=lambda g: g.start_utc, reverse=True)  # newest first
    both = len(teams) == 2

    def result(game: GameRef, high: bool, reason: str) -> Match:
        if not both:
            high, reason = False, "only one team named; " + reason
        return Match(game.id, "high" if high else "low", reason)

    if parsed.date is not None:
        exact = [g for g in in_window if g.day == parsed.date]
        if len(exact) == 1:
            return result(exact[0], True, "both teams and the date in the title")
        near = [g for g in in_window if abs((g.day - parsed.date).days) == 1]
        if len(near) == 1 and not exact:
            return result(near[0], True, "both teams; the title's date is a day off the game's")
        return Match(in_window[0].id, "low", "the title's date matches no game between them")
    if len(in_window) == 1:
        return result(in_window[0], True, "both teams, and the only game between them that week")
    latest, earlier = in_window[0], in_window[1]
    if published - latest.start_utc <= RECENT < published - earlier.start_utc:
        return result(latest, True, "both teams; the latest of their games that week")
    return Match(latest.id, "low", "two games between them that week and no date in the title")


# ---------------------------------------------------------------- choosing and showing


@dataclass(frozen=True)
class Candidate:
    video_id: str
    channel_key: str  # "league" or a team code
    channel_title: str
    title: str
    published_at: datetime | None
    confidence: str
    source: str  # auto / manual
    removed: bool = False


def short_enough(seconds: int | None) -> bool:
    """A highlight, not a full game: known to run 20 minutes or less."""
    return seconds is not None and 0 < seconds <= MAX_HIGHLIGHT_SECONDS


def public(candidates: list[Candidate]) -> list[Candidate]:
    return [
        c for c in candidates if not c.removed and (c.source == "manual" or c.confidence == "high")
    ]


def best(candidates: list[Candidate], home_code: str, away_code: str) -> Candidate | None:
    """The video to show: one added by hand, else the league's, then the home team's, then the
    away team's, then any other official channel; the earliest posted breaks a tie."""
    shown = public(candidates)
    if not shown:
        return None
    order = {"league": 1, home_code: 2, away_code: 3}

    def rank(c: Candidate):
        when = c.published_at.timestamp() if c.published_at else float("inf")
        return (0 if c.source == "manual" else 1, order.get(c.channel_key, 4), when)

    return min(shown, key=rank)


def game_over_at(start_utc: datetime, final_at: datetime | None) -> datetime:
    return final_at or start_utc + GAME_LENGTH


def missing_state(start_utc: datetime, final_at: datetime | None, now: datetime) -> str:
    """With no video to show: 'waiting' for the first 48 hours after the game, then 'none'."""
    return "none" if now - game_over_at(start_utc, final_at) > NO_SHOW_AFTER else "waiting"


def credit(channel_title: str) -> str:
    return f"Highlights via {channel_title} on YouTube."


def video_id_from(text: str) -> str | None:
    """A video id from a YouTube address or a bare id (for the manual override)."""
    text = text.strip()
    m = re.search(r"(?:v=|youtu\.be/|/embed/|/shorts/|/live/)([A-Za-z0-9_-]{11})", text)
    if m:
        return m.group(1)
    return text if re.fullmatch(r"[A-Za-z0-9_-]{11}", text) else None
