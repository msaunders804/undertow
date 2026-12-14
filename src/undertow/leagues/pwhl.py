"""The PWHL: the league Undertow started with. Its pages and jobs are the hockey code in
`content`, `predict`, `ingest` and `web`; this spec is how the rest of the site finds them."""

import logging
from datetime import UTC, datetime

from undertow.content import highlights_job
from undertow.content.youtube import YouTube
from undertow.data.session import session_factory
from undertow.ingest import jobs
from undertow.ingest.feed import FeedError, HockeyTechFeed
from undertow.leagues.spec import LeagueSpec, Section
from undertow.predict import job as prediction_job
from undertow.predict import season_job

log = logging.getLogger(__name__)

EASTERN = "America/New_York"
NO_FEED = object()  # "make the real feed", as opposed to None: "run without one"


def register_jobs(scheduler, settings, feed=NO_FEED) -> None:
    """The PWHL's scheduled jobs. `feed`: a feed to use (tests), None for none, or leave it
    out to connect to HockeyTech; without a key the jobs that need the feed are left off."""
    if feed is NO_FEED:
        try:
            feed = HockeyTechFeed()
        except FeedError as exc:
            log.warning("PWHL ingestion jobs disabled: %s", exc)
            feed = None
    sf = session_factory()
    season_ids = settings.season_ids

    def add(fn, name: str, trigger: str, **trigger_args) -> None:
        scheduler.add_job(
            jobs.run_job,
            trigger,
            args=[sf, name, fn],
            id=name,
            max_instances=1,
            coalesce=True,
            **trigger_args,
        )

    if settings.prediction_job_enabled:
        # Stores a prediction for each upcoming game before it starts. It reads only our own
        # tables, so it runs even when ingestion is off; every 30 minutes and once at startup,
        # because a game with no stored prediction is lost to the track record for good.
        add(
            lambda: prediction_job.store_pregame_predictions(sf, season_ids),
            "store_predictions",
            "interval",
            minutes=30,
            next_run_time=datetime.now(UTC),
        )
        # Weekly playoff chances. Checked every hour and at startup; it only does the work (a
        # ten-second simulation) when Monday 06:00 Eastern has passed with no snapshot since.
        add(
            lambda: season_job.store_season_odds(sf, season_ids),
            "store_season_odds",
            "interval",
            hours=1,
            next_run_time=datetime.now(UTC),
        )
    # Faceoffs and hits for games stored before those rows existed, read from the play-by-play
    # responses we already hold. No requests; one cheap query once every game is filled.
    add(
        lambda: jobs.fill_ice_events(sf),
        "fill_ice_events",
        "interval",
        hours=1,
        next_run_time=datetime.now(UTC),
    )
    if settings.youtube_api_key:
        # Official highlight videos for the Game in Review. Every 30 minutes; it makes no calls
        # when no game has finished in the last 8 days. The first run reads the whole season.
        add(
            lambda: highlights_job.poll(sf, YouTube(settings.youtube_api_key)),
            "highlights",
            "interval",
            minutes=30,
            next_run_time=datetime.now(UTC),
        )
    if feed is None:
        return
    add(
        lambda: jobs.daily_sync(sf, feed, season_ids),
        "daily_sync",
        "cron",
        hour=4,
        minute=30,
        timezone=EASTERN,
    )
    add(
        lambda: jobs.nightly_resync(sf, feed, season_ids),
        "nightly_resync",
        "cron",
        hour=5,
        minute=0,
        timezone=EASTERN,
    )
    # Finals with no play-by-play stored: after the nightly re-sync, and once at startup so a
    # deploy catches up straight away. Makes no requests when nothing is missing.
    add(
        lambda: jobs.catch_up_play_by_play(sf, feed, season_ids),
        "play_by_play_catch_up",
        "cron",
        hour=5,
        minute=15,
        timezone=EASTERN,
        next_run_time=datetime.now(UTC),
    )
    # Storylines: past rosters (once, about 30 requests) and player profiles (weekly, about 200
    # requests spread over hourly runs). Both make no requests when nothing is missing or stale.
    add(
        lambda: jobs.backfill_roster_history(sf, feed, season_ids),
        "roster_history",
        "cron",
        hour=5,
        minute=30,
        timezone=EASTERN,
        next_run_time=datetime.now(UTC),
    )
    add(
        lambda: jobs.refresh_player_bios(sf, feed, season_ids),
        "player_bios",
        "interval",
        hours=1,
        next_run_time=datetime.now(UTC),
    )
    add(lambda: jobs.poll_live(sf, feed), "poll_live", "interval", seconds=90)
    add(lambda: jobs.reconcile_finals(sf, feed), "reconcile_finals", "interval", minutes=30)


SPEC = LeagueSpec(
    slug="pwhl",
    name="PWHL",
    sport="hockey",
    sport_label="women's hockey",
    timezone=EASTERN,
    hashtags="#PWHL #WomensHockey",
    segment_label="Period",
    sections=(
        Section("games", "Games"),
        Section("basics", "Basics"),
        Section("teams", "Teams"),
        Section("stats", "Stats"),
        Section("records", "Records"),
        Section("predictions", "Predictions", needs_predictions=True),
        Section("track-record", "How we've done", needs_predictions=True),
        Section("playoff-race", "Playoff race", needs_predictions=True),
    ),
    jobs=register_jobs,
)
