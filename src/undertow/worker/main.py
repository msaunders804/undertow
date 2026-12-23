"""Worker process: the only place scheduled jobs run.

A Postgres advisory lock guarantees a single active scheduler even if the worker is
accidentally scaled to more than one instance. A standby instance waits and retries.
"""

import logging
import signal
import threading
import zlib
from datetime import UTC, datetime

from apscheduler.schedulers.background import BackgroundScheduler
from sqlalchemy import text
from sqlalchemy.engine import Connection

from undertow import leagues
from undertow.config import get_settings
from undertow.content import social_job
from undertow.data import get_engine
from undertow.data.session import session_factory
from undertow.fantasy import draft_room, lineups, matchup_jobs, rankings, season_calendar
from undertow.ingest import jobs
from undertow.leagues import pwhl
from undertow.leagues.registry import CORE

log = logging.getLogger("undertow.worker")

# Arbitrary constant identifying the scheduler lock ("UNDR"). It is the lock for the `core`
# group, unchanged from when there was one lock, so an old and a new worker running side by
# side during a deploy still keep each other out.
SCHEDULER_LOCK_ID = 0x554E4452


def lock_id(group: str) -> int:
    """The advisory lock for one job group. Stable across processes (crc32, not hash())."""
    if group == CORE:
        return SCHEDULER_LOCK_ID
    return SCHEDULER_LOCK_ID + 1 + zlib.crc32(group.encode()) % 1_000_000


def try_acquire_scheduler_lock(conn: Connection, groups: list[str] | None = None) -> bool:
    """Take the lock of every job group this worker runs, or none of them. A group can then
    never run in two workers at once, however the groups are divided between services."""
    taken: list[int] = []
    for group in groups or [CORE]:
        key = lock_id(group)
        if conn.execute(text("SELECT pg_try_advisory_lock(:id)"), {"id": key}).scalar():
            taken.append(key)
            continue
        for held in taken:
            conn.execute(text("SELECT pg_advisory_unlock(:id)"), {"id": held})
        return False
    return True


def heartbeat() -> None:
    log.info("worker heartbeat")


def draft_clock_tick() -> None:
    """Autopick for any draft whose pick timer has run out. Never raises, so the job keeps going."""
    try:
        draft_room.process_due_drafts(session_factory(), rankings.default_ranking)
    except Exception:
        log.exception("draft clock tick failed")


DRAFT_CLOCK = "draft_clock"


def set_draft_clock(scheduler: BackgroundScheduler, live: bool) -> None:
    """Run the one-second draft clock only while a draft is live: drafts happen once a season,
    and a job every second the rest of the year is wasted work and buries the log."""
    running = scheduler.get_job(DRAFT_CLOCK) is not None
    if live and not running:
        scheduler.add_job(
            draft_clock_tick,
            "interval",
            seconds=1,
            id=DRAFT_CLOCK,
            max_instances=1,
            coalesce=True,
        )
        log.info("draft clock on: a draft is live")
    elif running and not live:
        scheduler.remove_job(DRAFT_CLOCK)
        log.info("draft clock off: no draft is live")


def draft_watch_tick(scheduler: BackgroundScheduler) -> None:
    """Every 10 seconds: switch the draft clock on or off. A draft that is started or resumed
    gets its clock within 10 seconds (the shortest pick timer is 10). Never raises."""
    try:
        with session_factory()() as session:
            live = draft_room.any_live_draft(session)
    except Exception:
        log.exception("draft watch failed")
        return
    set_draft_clock(scheduler, live)


def lineup_lock_tick() -> None:
    """Freeze lineups for games that have started. Runs every 30 seconds, so it only logs when it
    actually did something (or failed), and never raises."""
    try:
        summary = lineups.run_lock_job(session_factory())
        if summary != "locked=0 released=0 repaired=0":
            log.info("lineup lock: %s", summary)
    except Exception:
        log.exception("lineup lock tick failed")


def matchup_job_tick() -> None:
    """Update matchup statuses and finalize results whose time has come. Every 5 minutes; only
    logs when something changed, and never raises."""
    try:
        summary = matchup_jobs.run_matchup_job(session_factory())
        if summary != "status_changes=0 finalized=0":
            log.info("matchups: %s", summary)
    except Exception:
        log.exception("matchup job failed")


def calendar_sync_job() -> None:
    """Rebuild the fantasy calendar from the stored schedule. Weeks that have started never move."""
    try:
        sf = session_factory()
        for season_id in get_settings().season_ids:
            with sf() as session:
                weeks = season_calendar.sync_calendar(session, season_id)
            log.info("calendar: season %s has %s fantasy weeks", season_id, len(weeks))
    except Exception:
        log.exception("calendar sync failed")


def build_scheduler(feed=None, groups: list[str] | None = None) -> BackgroundScheduler:
    """Every job this worker runs. `groups`: the job groups to register (`core` and league
    names); by default what the settings say. `feed` is handed to the PWHL's jobs: None runs
    them without a feed, which is what tests and a worker with no key get."""
    settings = get_settings()
    if groups is None:
        groups = leagues.worker_groups(settings)
    scheduler = BackgroundScheduler(timezone="UTC")
    if CORE in groups:
        add_core_jobs(scheduler, settings)
    for name in groups:
        spec = leagues.get(name)
        if spec is not None and spec.jobs is not None:
            if name == pwhl.SPEC.slug:
                spec.jobs(scheduler, settings, feed=feed)
            else:
                spec.jobs(scheduler, settings)
    return scheduler


def add_core_jobs(scheduler: BackgroundScheduler, settings) -> None:
    """Jobs that belong to the site, not to one league: fantasy clocks and social posts."""
    scheduler.add_job(heartbeat, "interval", minutes=5, id="heartbeat")
    # The draft clock does not need the HockeyTech feed, so it runs even when ingestion is off,
    # but only while a draft is live: this watch switches it on and off.
    scheduler.add_job(
        draft_watch_tick,
        "interval",
        seconds=10,
        args=[scheduler],
        id="draft_watch",
        max_instances=1,
        coalesce=True,
        next_run_time=datetime.now(UTC),
    )
    scheduler.add_job(
        lineup_lock_tick,
        "interval",
        seconds=30,
        id="lineup_lock",
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        matchup_job_tick,
        "interval",
        minutes=5,
        id="matchup_status",
        max_instances=1,
        coalesce=True,
    )
    # After the 04:30 schedule sync, and once at startup so a fresh deploy has a calendar.
    scheduler.add_job(
        calendar_sync_job,
        "cron",
        hour=4,
        minute=45,
        timezone="America/New_York",
        id="calendar_sync",
        max_instances=1,
        coalesce=True,
        next_run_time=datetime.now(UTC),
    )
    if "preview" in (settings.facebook_mode, settings.instagram_mode) or "live" in (
        settings.facebook_mode,
        settings.instagram_mode,
    ):
        # Posts to the Facebook Page and Instagram (or, in preview mode, emails what it would
        # have posted).
        # At most one post per network per run; it reads only our own tables.
        social_sf = session_factory()
        scheduler.add_job(
            jobs.run_job,
            "interval",
            minutes=10,
            args=[social_sf, "post_social", lambda: social_job.run(social_sf)],
            id="post_social",
            max_instances=1,
            coalesce=True,
        )
    # Later phases register scoring recompute and waiver processing here.


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    # httpx logs full request URLs at INFO, which would put the API key in the logs.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())

    # The lock is session-scoped, so hold this connection open for the process lifetime.
    # AUTOCOMMIT so the connection is not left "idle in transaction" while holding the lock.
    with get_engine().connect().execution_options(isolation_level="AUTOCOMMIT") as lock_conn:
        groups = leagues.worker_groups(get_settings())
        while not stop.is_set():
            if try_acquire_scheduler_lock(lock_conn, groups):
                break
            log.info("scheduler lock held by another instance; standing by")
            stop.wait(15)
        else:
            return
        log.info("scheduler lock acquired for %s", ", ".join(groups))
        # The PWHL's jobs connect to its feed themselves; without a key they run without it.
        scheduler = build_scheduler(feed=pwhl.NO_FEED, groups=groups)
        scheduler.start()
        stop.wait()
        scheduler.shutdown(wait=False)


if __name__ == "__main__":
    main()
