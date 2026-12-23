import pytest
from sqlalchemy import create_engine

from undertow.config import get_settings
from undertow.worker.main import build_scheduler, set_draft_clock, try_acquire_scheduler_lock


@pytest.fixture(autouse=True)
def no_youtube_key(monkeypatch):
    """The job list must not depend on a key in the developer's own .env."""
    monkeypatch.setenv("YOUTUBE_API_KEY", "")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_highlights_job_runs_only_with_a_youtube_key(monkeypatch):
    assert "highlights" not in {j.id for j in build_scheduler().get_jobs()}
    monkeypatch.setenv("YOUTUBE_API_KEY", "test-key")
    get_settings.cache_clear()
    assert "highlights" in {j.id for j in build_scheduler().get_jobs()}


def test_scheduler_has_heartbeat_and_the_draft_watch_even_without_a_feed():
    assert {j.id for j in build_scheduler().get_jobs()} == {
        "heartbeat",
        "draft_watch",
        "lineup_lock",
        "calendar_sync",
        "matchup_status",
        "store_predictions",
        "store_season_odds",
        "fill_ice_events",
    }


def test_the_draft_clock_runs_only_while_a_draft_is_live():
    scheduler = build_scheduler()
    assert scheduler.get_job("draft_clock") is None
    set_draft_clock(scheduler, live=True)
    set_draft_clock(scheduler, live=True)  # already on: still one job
    assert [j.id for j in scheduler.get_jobs()].count("draft_clock") == 1
    set_draft_clock(scheduler, live=False)
    assert scheduler.get_job("draft_clock") is None
    set_draft_clock(scheduler, live=False)  # already off: nothing to remove


@pytest.mark.db
def test_advisory_lock_is_exclusive():
    engine = create_engine(get_settings().database_url)
    with engine.connect() as a, engine.connect() as b:
        assert try_acquire_scheduler_lock(a) is True
        assert try_acquire_scheduler_lock(b) is False


def test_ingestion_jobs_registered_only_when_a_feed_is_given():
    ids = {j.id for j in build_scheduler(feed=object()).get_jobs()}
    assert {"daily_sync", "nightly_resync", "poll_live", "reconcile_finals"} <= ids
    assert "play_by_play_catch_up" in ids
    assert {j.id for j in build_scheduler().get_jobs()} == {
        "heartbeat",
        "draft_watch",
        "lineup_lock",
        "calendar_sync",
        "matchup_status",
        "store_predictions",
        "store_season_odds",
        "fill_ice_events",
    }


def test_the_posting_job_runs_for_instagram_alone_too(monkeypatch):
    monkeypatch.setenv("INSTAGRAM_MODE", "live")
    get_settings.cache_clear()
    try:
        assert "post_social" in {j.id for j in build_scheduler().get_jobs()}
    finally:
        monkeypatch.delenv("INSTAGRAM_MODE")
        get_settings.cache_clear()


def test_the_facebook_job_runs_only_when_switched_on(monkeypatch):
    assert "post_social" not in {j.id for j in build_scheduler().get_jobs()}
    monkeypatch.setenv("FACEBOOK_MODE", "preview")
    get_settings.cache_clear()
    try:
        assert "post_social" in {j.id for j in build_scheduler().get_jobs()}
    finally:
        monkeypatch.delenv("FACEBOOK_MODE")
        get_settings.cache_clear()
