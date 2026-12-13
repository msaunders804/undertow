"""The score strip along the top of the PWHL's pages: the season's results, any game being
played now, and the next day of games.

Read-only, from stored data only. Scores and the live status are as fresh as the worker's live
poll (`ingest.jobs.poll_live`, every 90 seconds). The game clock shown while a game is on is the
feed's own status text, so it moves in those steps rather than ticking.
"""

import re
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from undertow.content.game_facts import Team
from undertow.content.game_review import eastern, time_text
from undertow.data.models import Game, ProTeam, SkaterGameStats
from undertow.data.models.competition import PWHL_ID

CACHE_SECONDS = 20  # every page asks for the strip; one read serves them all for a few seconds
LOOKAHEAD_DAYS = 7  # how far ahead the next day of games is looked for
FINAL_TAGS = {"OT": "Final/OT", "SO": "Final/SO"}
# Status text that says nothing about where a live game is: a start time, or a bare "not started".
_NO_CLOCK = re.compile(r"^\s*(\d{1,2}:\d{2}\s*[ap]m\b.*|not started|scheduled|tbd)?\s*$", re.I)


@dataclass(frozen=True)
class Tile:
    game_id: int
    state: str  # final / live / upcoming
    away: Team
    home: Team
    away_score: int | None  # None before the game starts
    home_score: int | None
    label: str  # "Final/OT", "2nd period", "Sat 7:00 PM ET"
    href: str | None  # the Game in Review, once there is one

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

    @property
    def focus(self) -> int | None:
        """The tile the strip opens scrolled to: the first live game, else the last result."""
        for state in ("live", "final"):
            found = [i for i, t in enumerate(self.tiles) if t.state == state]
            if found:
                return found[0] if state == "live" else found[-1]
        return 0 if self.tiles else None


def live_label(status_text: str) -> str:
    """What a game being played shows beside its score: the feed's status ("2nd Period",
    "Intermission"), or plain "Live" when the feed has nothing better yet."""
    text = " ".join(status_text.split())
    if _NO_CLOCK.match(text) or text.lower().startswith("final"):
        return "Live"
    return text


def upcoming_label(start_utc: datetime, now: datetime) -> str:
    """'7:00 PM ET' for a game later today, else 'Sat 7:00 PM ET' (Eastern days)."""
    if eastern(start_utc).date() == eastern(now).date():
        return time_text(start_utc)
    return f"{eastern(start_utc):%a} {time_text(start_utc)}"


def build(session: Session, now: datetime | None = None, url_prefix: str = "/pwhl") -> Scoreboard:
    """Every game of the season under way (the season of the latest game to start), then the
    next Eastern day with games still to come."""
    now = now or datetime.now(UTC)
    teams = {
        t.id: Team(id=t.id, code=t.code, name=t.name, city=t.city)
        for t in session.scalars(select(ProTeam).where(ProTeam.competition_id == PWHL_ID))
    }
    season_id = session.scalar(
        select(Game.season_id)
        .where(Game.competition_id == PWHL_ID, Game.start_utc <= now)
        .order_by(Game.start_utc.desc(), Game.id.desc())
        .limit(1)
    )
    started: list[Game] = []
    if season_id is not None:
        started = list(
            session.scalars(
                select(Game)
                .where(
                    Game.season_id == season_id,
                    Game.start_utc <= now,
                    Game.status.in_(("final", "live")),
                )
                .order_by(Game.start_utc, Game.id)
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
            .where(SkaterGameStats.game_id.in_([g.id for g in started if g.status == "final"]))
            .distinct()
        )
    )

    tiles = []
    for g in [*started, *later]:
        if g.home_team_id not in teams or g.away_team_id not in teams:
            continue
        if g.status == "final":
            state = "final"
            label = FINAL_TAGS.get(g.result_type or "", "Final")
            href = f"{url_prefix}/games/{g.id}" if g.id in boxed else None
        elif g.status == "live":
            state, label, href = "live", live_label(g.status_text), None
        else:
            state, label, href = "upcoming", upcoming_label(g.start_utc, now), None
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
            )
        )
    return Scoreboard(tiles)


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


def clear_cache() -> None:
    global _cached
    with _lock:
        _cached = None
