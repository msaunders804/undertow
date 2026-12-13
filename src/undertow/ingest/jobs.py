"""Worker jobs. Each takes a session factory, a Feed and an injectable `now` (so tests and
season replay can drive a simulated clock) and returns a short detail string.

Per-game failures are logged and skipped so one bad box score never blocks the rest.
"""

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from undertow.data.models import (
    Game,
    IceEvent,
    JobRun,
    PlayerBio,
    RosterSpot,
    Season,
    ShotEvent,
)
from undertow.data.models.competition import PWHL_ID
from undertow.ingest import store, sync
from undertow.ingest.feed import Feed, play_by_play_urls
from undertow.ingest.parsing import parse_play_by_play

log = logging.getLogger(__name__)

SessionFactory = Callable[[], Session]

# A game is polled from just before puck drop until this long after, unless it goes final.
LIVE_WINDOW_BEFORE = timedelta(minutes=10)
LIVE_WINDOW_AFTER = timedelta(hours=5)
# Follow-up fetches after a game first reports final: +6 h then +24 h.
RECONCILE_DELAYS = (timedelta(hours=6), timedelta(hours=24))
RESYNC_LOOKBACK = timedelta(days=7)
# Play-by-play (shots and penalties) costs one request per game. It is fetched when a game
# first goes final and again with each reconcile. The catch-up job looks this far back for
# finals that still have none, and fetches at most this many per run.
PBP_CATCH_UP_LOOKBACK = timedelta(days=14)
PBP_CATCH_UP_LIMIT = 12


def _now() -> datetime:
    return datetime.now(UTC)


def _fetch_games(
    session_factory: SessionFactory, feed: Feed, game_ids: list[int], now: datetime
) -> int:
    """Fetch each box score in its own transaction; stamp `final_at` the first time one is final.

    A game seen final for the first time also gets its play-by-play, once.
    """
    done = 0
    for game_id in game_ids:
        newly_final = False
        try:
            with session_factory() as session:
                if not sync.sync_game(session, feed, game_id):
                    continue
                game = session.get(Game, game_id)
                if game.status == "final" and game.final_at is None:
                    game.final_at = now
                    newly_final = True
                session.commit()
                done += 1
        except Exception:
            log.exception("box score fetch failed for game %s", game_id)
        if newly_final:
            _fetch_play_by_play(session_factory, feed, [game_id])
    return done


def _fetch_play_by_play(
    session_factory: SessionFactory, feed: Feed, game_ids: list[int], keep_raw: bool = True
) -> int:
    """Fetch each game's shots and penalties in its own transaction. A failure is logged and
    skipped: the box score is what scoring needs, and the catch-up job retries later."""
    done = 0
    for game_id in game_ids:
        try:
            with session_factory() as session:
                if sync.sync_play_by_play(session, feed, game_id, keep_raw=keep_raw):
                    done += 1
                session.commit()
        except Exception:
            log.exception("play-by-play fetch failed for game %s", game_id)
    return done


def daily_sync(session_factory: SessionFactory, feed: Feed, season_ids: list[int]) -> str:
    """Seasons, teams, schedule and rosters (signings, releases, position changes)."""
    with session_factory() as session:
        sync.sync_seasons(session, feed, current_season_id=season_ids[-1] if season_ids else None)
        session.commit()
    games = players = 0
    for season_id in season_ids:
        with session_factory() as session:
            team_ids = sync.sync_teams(session, feed, season_id)
            games += sync.sync_schedule(session, feed, season_id)
            session.commit()
        for team_id in team_ids:
            try:
                with session_factory() as session:
                    players += sync.sync_roster(session, feed, team_id, season_id)
                    session.commit()
            except Exception:
                log.exception("roster sync failed for team %s season %s", team_id, season_id)
    return f"games={games} roster_players={players}"


def live_game_ids(session: Session, now: datetime) -> list[int]:
    return list(
        session.scalars(
            select(Game.id).where(
                Game.competition_id == PWHL_ID,
                # Also games the schedule calls final but whose box score we have not captured yet.
                or_(Game.status != "final", Game.final_at.is_(None)),
                Game.start_utc <= now + LIVE_WINDOW_BEFORE,
                Game.start_utc >= now - LIVE_WINDOW_AFTER,
            )
        )
    )


def poll_live(session_factory: SessionFactory, feed: Feed, now: datetime | None = None) -> str:
    """Fetch box scores for games in their live window, and the play-by-play of those being
    played, for the gamecast's shot map and game flow. No-op (no requests) when none are.

    Live play-by-play replaces the game's shot, penalty, faceoff and hit rows each poll but
    keeps no copy of the response; the final one is kept when the game goes final."""
    now = now or _now()
    with session_factory() as session:
        ids = live_game_ids(session, now)
    if not ids:
        return "no live games"
    polled = _fetch_games(session_factory, feed, ids, now)
    with session_factory() as session:
        playing = list(
            session.scalars(select(Game.id).where(Game.id.in_(ids), Game.status == "live"))
        )
    detail = f"polled={polled}/{len(ids)}"
    if playing:
        fetched = _fetch_play_by_play(session_factory, feed, playing, keep_raw=False)
        detail += f" play_by_play={fetched}/{len(playing)}"
    return detail


def reconcile_finals(
    session_factory: SessionFactory, feed: Feed, now: datetime | None = None
) -> str:
    """Re-fetch games +6 h and +24 h after they first went final, to catch scorer changes."""
    now = now or _now()
    with session_factory() as session:
        due = [
            g.id
            for g in session.scalars(
                select(Game).where(
                    Game.competition_id == PWHL_ID,
                    Game.final_at.is_not(None),
                    Game.reconcile_count < len(RECONCILE_DELAYS),
                )
            )
            if now >= g.final_at + RECONCILE_DELAYS[g.reconcile_count]
        ]
    fetched = 0
    for game_id in due:
        n = _fetch_games(session_factory, feed, [game_id], now)
        if n:
            with session_factory() as session:
                session.get(Game, game_id).reconcile_count += 1
                session.commit()
            fetched += n
            _fetch_play_by_play(session_factory, feed, [game_id])
    return f"reconciled={fetched}/{len(due)}"


def catch_up_play_by_play(
    session_factory: SessionFactory, feed: Feed, season_ids: list[int], now: datetime | None = None
) -> str:
    """Fetch play-by-play for recent finals that have none stored (a failed fetch, or games
    that finished before the worker fetched play-by-play at all). No requests when none are
    missing. Bounded per run, and by the lookback, so a game the feed has no shots for is
    retried at most once a run for two weeks."""
    now = now or _now()
    with session_factory() as session:
        have = select(ShotEvent.game_id).distinct()
        missing = list(
            session.scalars(
                select(Game.id)
                .where(
                    Game.season_id.in_(season_ids),
                    Game.status == "final",
                    Game.start_utc >= now - PBP_CATCH_UP_LOOKBACK,
                    Game.start_utc <= now,
                    Game.id.not_in(have),
                )
                .order_by(Game.start_utc, Game.id)
            )
        )
    if not missing:
        return "no finals missing play-by-play"
    todo = missing[:PBP_CATCH_UP_LIMIT]
    fetched = _fetch_play_by_play(session_factory, feed, todo)
    return f"play_by_play={fetched}/{len(todo)} missing={len(missing)}"


# Games already looked at by `fill_ice_events` in this process whose stored response had no
# faceoffs or hits, so they are not read again on every run.
_NO_ICE_EVENTS: set[int] = set()
ICE_EVENT_FILL_LIMIT = 400


def fill_ice_events(session_factory: SessionFactory, limit: int = ICE_EVENT_FILL_LIMIT) -> str:
    """Fill in faceoffs and hits for games that have shots stored but none of these, from the
    play-by-play response already saved in `raw_snapshot`. Makes no requests. Newest games
    first, a bounded number per run; once every game is done a run is one cheap query."""
    with session_factory() as session:
        have = select(IceEvent.game_id).distinct()
        todo = [
            g
            for g in session.scalars(
                select(ShotEvent.game_id)
                .where(ShotEvent.game_id.not_in(have))
                .distinct()
                .order_by(ShotEvent.game_id.desc())
            )
            if g not in _NO_ICE_EVENTS
        ]
    if not todo:
        return "nothing to fill"
    filled = 0
    for game_id in todo[:limit]:
        try:
            with session_factory() as session:
                snapshot = store.latest_snapshot(session, play_by_play_urls(game_id))
                count = 0
                if snapshot is not None and isinstance(snapshot.payload, dict):
                    pbp = parse_play_by_play(snapshot.payload, game_id)
                    count = store.replace_ice_events(session, pbp, history_only=True)
                    session.commit()
                if count:
                    filled += 1
                else:
                    _NO_ICE_EVENTS.add(game_id)
        except Exception:
            log.exception("could not fill faceoffs and hits for game %s", game_id)
            _NO_ICE_EVENTS.add(game_id)
    return f"filled={filled}/{min(len(todo), limit)} remaining={max(len(todo) - limit, 0)}"


def nightly_resync(
    session_factory: SessionFactory, feed: Feed, season_ids: list[int], now: datetime | None = None
) -> str:
    """Refresh the schedule, then re-fetch the past week of games to pick up stat corrections."""
    now = now or _now()
    for season_id in season_ids:
        with session_factory() as session:
            sync.sync_schedule(session, feed, season_id)
            session.commit()
    with session_factory() as session:
        ids = list(
            session.scalars(
                select(Game.id).where(
                    Game.start_utc >= now - RESYNC_LOOKBACK,
                    Game.start_utc <= now,
                    Game.season_id.in_(season_ids),
                )
            )
        )
    return f"resynced={_fetch_games(session_factory, feed, ids, now)}/{len(ids)}"


def run_job(session_factory: SessionFactory, name: str, fn: Callable[[], str]) -> bool:
    """Run a job, record the outcome in `job_run`, never raise (the scheduler keeps going)."""
    started = _now()
    ok, detail = True, ""
    try:
        detail = fn()
    except Exception as exc:
        ok, detail = False, f"{type(exc).__name__}: {exc}"
        log.exception("job %s failed", name)
    try:
        with session_factory() as session:
            session.add(
                JobRun(
                    job=name, started_at=started, finished_at=_now(), ok=ok, detail=detail[:1000]
                )
            )
            session.commit()
    except Exception:
        log.exception("could not record job_run for %s", name)
    return ok


# Past rosters: at most this many roster requests a run (about 30 are needed once, in all).
ROSTER_HISTORY_LIMIT = 40
# Player profiles: refreshed weekly, at most this many requests a run (the job runs hourly, so
# about 200 current players are fetched within a few hours of a deploy, then spread out).
BIO_MAX_AGE = timedelta(days=7)
BIO_LIMIT = 40


def backfill_roster_history(
    session_factory: SessionFactory, feed: Feed, season_ids: list[int]
) -> str:
    """Store the rosters of past seasons (`roster_spot`), once: a team in a season with games
    but no roster rows is fetched. History only: nobody's current team or status changes.
    Makes no requests once every past season is filled."""
    with session_factory() as session:
        filled = set(session.execute(select(RosterSpot.season_id, RosterSpot.team_id)).all())
        rows = session.execute(
            select(Game.season_id, Game.home_team_id, Game.away_team_id)
            .join(Season, Season.id == Game.season_id)
            .where(Game.competition_id == PWHL_ID, Game.season_id.not_in(season_ids))
            .distinct()
        ).all()
    wanted = sorted(
        {(s, t) for s, h, a in rows for t in (h, a)} - filled, key=lambda x: (-x[0], x[1])
    )
    done = 0
    for season_id, team_id in wanted[:ROSTER_HISTORY_LIMIT]:
        try:
            with session_factory() as session:
                sync.sync_roster(session, feed, team_id, season_id, history_only=True)
                session.commit()
                done += 1
        except Exception:
            log.exception("past roster failed for team %s season %s", team_id, season_id)
    return f"rosters={done}/{len(wanted)}"


def refresh_player_bios(
    session_factory: SessionFactory, feed: Feed, season_ids: list[int], now: datetime | None = None
) -> str:
    """Fetch the league profile of each player on a current roster whose bio is missing or a
    week old, oldest first. Makes no requests when all are fresh."""
    now = now or _now()
    if not season_ids:
        return "no seasons"
    with session_factory() as session:
        stale = list(
            session.scalars(
                select(RosterSpot.player_id)
                .outerjoin(PlayerBio, PlayerBio.player_id == RosterSpot.player_id)
                .where(
                    RosterSpot.season_id.in_(season_ids),
                    or_(PlayerBio.fetched_at.is_(None), PlayerBio.fetched_at < now - BIO_MAX_AGE),
                )
                .group_by(RosterSpot.player_id, PlayerBio.fetched_at)
                .order_by(PlayerBio.fetched_at.asc().nulls_first(), RosterSpot.player_id)
            )
        )
    done = 0
    for player_id in stale[:BIO_LIMIT]:
        try:
            with session_factory() as session:
                if sync.sync_player_bio(session, feed, player_id, season_ids[-1], now):
                    done += 1
                session.commit()
        except Exception:
            log.exception("player profile failed for player %s", player_id)
    return f"bios={done}/{len(stale)}"
