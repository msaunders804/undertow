from dataclasses import replace
from datetime import timedelta

import pytest
from sqlalchemy import select

from undertow.data.models import (
    Game,
    GoalieGameStats,
    IceEvent,
    JobRun,
    Player,
    RawSnapshot,
    ShotEvent,
)
from undertow.ingest import jobs, sync
from undertow.ingest.feed import FeedError

pytestmark = pytest.mark.db


class NoNetworkFeed:
    """Any call fails: proves a job made no requests."""

    def __getattr__(self, name):
        raise AssertionError(f"unexpected feed call: {name}")


@pytest.fixture
def seeded(session_factory, feed):
    with session_factory() as s:
        sync.sync_seasons(s, feed)
        sync.sync_teams(s, feed, 11)
        sync.sync_schedule(s, feed, 8)
        s.commit()
        return s.get(Game, 227).start_utc


def game(session_factory, game_id=227):
    with session_factory() as s:
        return s.get(Game, game_id)


def test_poll_live_makes_no_requests_when_nothing_is_live(session_factory, seeded):
    detail = jobs.poll_live(session_factory, NoNetworkFeed(), now=seeded - timedelta(days=3))
    assert detail == "no live games"


def test_poll_live_fetches_games_in_window_and_stamps_final_at(session_factory, feed, seeded):
    now = seeded + timedelta(hours=2)
    # Other games starting near game 227 have no fixture; they fail individually and are skipped.
    jobs.poll_live(session_factory, feed, now=now)
    g = game(session_factory)
    assert g.status == "final" and g.final_at == now
    with session_factory() as s:
        assert s.get(GoalieGameStats, (227, 28)).decision == "W"


def test_poll_live_sets_the_score_before_the_schedule_catches_up(session_factory, feed, seeded):
    # Same day: the schedule was fetched before puck drop, so it still says 0-0.
    with session_factory() as s:
        g = s.get(Game, 227)
        g.status, g.status_text, g.result_type, g.home_goals, g.away_goals = (
            "scheduled",
            "",
            None,
            0,
            0,
        )
        s.commit()
    jobs.poll_live(session_factory, feed, now=seeded + timedelta(hours=2))
    g = game(session_factory)
    assert (g.home_goals, g.away_goals) == (1, 2)


def test_poll_live_window_excludes_finished_and_old_games(session_factory, feed, seeded):
    jobs.poll_live(session_factory, feed, now=seeded + timedelta(hours=2))
    with session_factory() as s:
        assert 227 not in jobs.live_game_ids(s, seeded + timedelta(hours=3))  # already final
        assert jobs.live_game_ids(s, seeded + timedelta(days=2)) == []


def test_reconcile_runs_at_6h_then_24h_after_final_only(session_factory, feed, seeded):
    t0 = seeded + timedelta(hours=2)
    jobs.poll_live(session_factory, feed, now=t0)

    jobs.reconcile_finals(session_factory, feed, now=t0 + timedelta(hours=5, minutes=59))
    assert game(session_factory).reconcile_count == 0
    jobs.reconcile_finals(session_factory, feed, now=t0 + timedelta(hours=6))
    assert game(session_factory).reconcile_count == 1
    jobs.reconcile_finals(session_factory, feed, now=t0 + timedelta(hours=23))
    assert game(session_factory).reconcile_count == 1
    jobs.reconcile_finals(session_factory, feed, now=t0 + timedelta(hours=24))
    assert game(session_factory).reconcile_count == 2
    # Both follow-ups done: nothing further, and no requests.
    assert jobs.reconcile_finals(session_factory, NoNetworkFeed(), now=t0 + timedelta(days=9)) == (
        "reconciled=0/0"
    )


def test_nightly_resync_refetches_last_seven_days_only(session_factory, feed, seeded):
    jobs.nightly_resync(session_factory, feed, [8], now=seeded + timedelta(days=3))
    with session_factory() as s:
        assert s.get(GoalieGameStats, (227, 28)) is not None
    with session_factory() as s:
        s.execute(GoalieGameStats.__table__.delete())
        s.commit()
    jobs.nightly_resync(session_factory, feed, [8], now=seeded + timedelta(days=30))
    with session_factory() as s:
        assert s.get(GoalieGameStats, (227, 28)) is None  # too old to be re-fetched


def test_daily_sync_isolates_roster_failures(session_factory, feed):
    # Only BOS has a roster fixture; the other 11 teams raise and must not abort the job.
    detail = jobs.daily_sync(session_factory, feed, [8])
    with session_factory() as s:
        assert s.scalar(select(Game).limit(1)) is not None
        assert s.scalars(select(Player)).first() is not None
    assert "games=120" in detail


def test_run_job_records_success_and_failure_without_raising(session_factory):
    assert jobs.run_job(session_factory, "ok_job", lambda: "did things") is True

    def boom():
        raise FeedError("feed down")

    assert jobs.run_job(session_factory, "bad_job", boom) is False
    with session_factory() as s:
        runs = {r.job: r for r in s.scalars(select(JobRun))}
    assert runs["ok_job"].ok and runs["ok_job"].detail == "did things"
    assert not runs["bad_job"].ok and "feed down" in runs["bad_job"].detail


class CountingFeed:
    """Wraps a feed and counts the calls made to each endpoint."""

    def __init__(self, inner):
        self._inner = inner
        self.calls: list[tuple[str, tuple]] = []

    def __getattr__(self, name):
        def call(*args):
            self.calls.append((name, args))
            return getattr(self._inner, name)(*args)

        return call

    def count(self, name: str) -> int:
        return sum(1 for n, _ in self.calls if n == name)


def shot_count(session_factory, game_id=210) -> int:
    with session_factory() as s:
        return len(s.scalars(select(ShotEvent.id).where(ShotEvent.game_id == game_id)).all())


def test_play_by_play_is_fetched_once_when_a_game_first_goes_final(session_factory, feed, seeded):
    # Game 210 has a recorded play-by-play; pretend it is being played now.
    start = game(session_factory, 210).start_utc
    counting = CountingFeed(feed)
    jobs._fetch_games(session_factory, counting, [210], start + timedelta(hours=3))
    assert counting.calls == [("game_summary", (210,)), ("play_by_play", (210,))]
    assert shot_count(session_factory) == 70
    # Later box-score fetches (live poll, nightly re-sync) do not fetch it again.
    jobs._fetch_games(session_factory, counting, [210], start + timedelta(hours=4))
    assert counting.count("play_by_play") == 1


def test_a_play_by_play_failure_never_blocks_the_box_score(session_factory, feed, seeded):
    # Game 227 has no play-by-play fixture, so that fetch fails; the box score is still stored.
    now = seeded + timedelta(hours=2)
    assert jobs._fetch_games(session_factory, feed, [227], now) == 1
    assert game(session_factory).final_at == now
    assert shot_count(session_factory, 227) == 0


def test_reconcile_refetches_play_by_play_with_the_box_score(session_factory, feed, seeded):
    start = game(session_factory, 210).start_utc
    t0 = start + timedelta(hours=3)
    counting = CountingFeed(feed)
    jobs._fetch_games(session_factory, counting, [210], t0)
    jobs.reconcile_finals(session_factory, counting, now=t0 + timedelta(hours=6))
    jobs.reconcile_finals(session_factory, counting, now=t0 + timedelta(hours=24))
    assert counting.count("play_by_play") == 3  # at the final, +6 h and +24 h
    assert shot_count(session_factory) == 70  # replaced each time, never doubled
    jobs.reconcile_finals(session_factory, counting, now=t0 + timedelta(days=5))
    assert counting.count("play_by_play") == 3


def test_catch_up_fetches_only_recent_finals_that_have_no_play_by_play(
    session_factory, feed, seeded
):
    with session_factory() as s:
        sync.sync_game(s, feed, 210)  # a final with a box score and no shots, as in production
        s.commit()
    start = game(session_factory, 210).start_utc
    with session_factory() as s:
        # Leave only game 210 final, so the job has exactly one game to consider.
        for g in s.scalars(select(Game).where(Game.id != 210)):
            g.status = "scheduled"
        s.commit()
    counting = CountingFeed(feed)
    detail = jobs.catch_up_play_by_play(
        session_factory, counting, [8], now=start + timedelta(days=2)
    )
    assert detail == "play_by_play=1/1 missing=1"
    assert counting.calls == [("play_by_play", (210,))]
    assert shot_count(session_factory) == 70
    with session_factory() as s:
        assert s.scalar(select(RawSnapshot).where(RawSnapshot.url == "fixture://pxp:210"))
    # Nothing missing now: no requests at all.
    again = jobs.catch_up_play_by_play(
        session_factory, NoNetworkFeed(), [8], now=start + timedelta(days=2)
    )
    assert again == "no finals missing play-by-play"


def test_catch_up_ignores_old_games_and_other_seasons(session_factory, feed, seeded):
    with session_factory() as s:
        sync.sync_game(s, feed, 210)
        s.commit()
    start = game(session_factory, 210).start_utc
    none = "no finals missing play-by-play"
    late = start + jobs.PBP_CATCH_UP_LOOKBACK + timedelta(days=200)
    assert jobs.catch_up_play_by_play(session_factory, NoNetworkFeed(), [8], now=late) == none
    soon = start + timedelta(days=1)
    assert jobs.catch_up_play_by_play(session_factory, NoNetworkFeed(), [11], now=soon) == none


def test_faceoffs_and_hits_are_filled_from_the_stored_response_without_a_request(
    session_factory, feed, seeded, monkeypatch
):
    from sqlalchemy import delete, func

    monkeypatch.setattr(jobs, "_NO_ICE_EVENTS", set())
    with session_factory() as s:
        sync.sync_play_by_play(s, feed, 210)
        # As in production before this table existed: shots stored, no faceoffs or hits.
        s.execute(delete(IceEvent))
        s.commit()
    assert jobs.fill_ice_events(session_factory) == "filled=1/1 remaining=0"
    with session_factory() as s:
        assert s.scalar(select(func.count()).select_from(IceEvent)) == 67
        assert s.scalar(select(func.count()).select_from(ShotEvent)) == 70
    assert jobs.fill_ice_events(session_factory) == "nothing to fill"

    # A game whose stored response is gone is tried once, then left alone.
    with session_factory() as s:
        s.execute(delete(IceEvent))
        s.execute(delete(RawSnapshot))
        s.commit()
    assert jobs.fill_ice_events(session_factory) == "filled=0/1 remaining=0"
    assert jobs.fill_ice_events(session_factory) == "nothing to fill"


class InProgressFeed(CountingFeed):
    """Game 210's recorded box score, made to say the game is still being played."""

    def game_summary(self, game_id):
        self.calls.append(("game_summary", (game_id,)))
        raw = self._inner.game_summary(game_id)
        body = raw.body.replace('"final":"1"', '"final":"0"').replace(
            '"status":"Final"', '"status":"In Progress (5:00 remaining in 3rd)"'
        )
        return replace(raw, body=body)


def test_poll_live_fetches_play_by_play_while_a_game_is_played_but_keeps_no_copy(
    session_factory, feed, seeded
):
    start = game(session_factory, 210).start_utc
    live = InProgressFeed(feed)
    detail = jobs.poll_live(session_factory, live, now=start + timedelta(hours=1))
    assert "play_by_play=1/1" in detail
    g = game(session_factory, 210)
    assert g.status == "live" and g.final_at is None
    assert g.status_text == "In Progress (5:00 remaining in 3rd)"
    assert shot_count(session_factory) == 70  # the gamecast's shot map and game flow
    with session_factory() as s:
        urls = s.scalars(select(RawSnapshot.url)).all()
        assert not [u for u in urls if "pxp" in u]  # each poll's response is not kept
    # Polled again: the rows are replaced, not added to.
    jobs.poll_live(session_factory, live, now=start + timedelta(hours=1, minutes=2))
    assert shot_count(session_factory) == 70 and live.count("play_by_play") == 2

    # Once final, the play-by-play is fetched again and this time its response is kept.
    done = CountingFeed(feed)
    jobs.poll_live(session_factory, done, now=start + timedelta(hours=3))
    # (Other fixture games in the window are polled too; only game 210's calls matter here.)
    assert [c for c in done.calls if c[1] == (210,)] == [
        ("game_summary", (210,)),
        ("play_by_play", (210,)),
    ]
    with session_factory() as s:
        assert [u for u in s.scalars(select(RawSnapshot.url)).all() if "pxp" in u]
