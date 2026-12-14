"""The highlights job against the database, with a stand-in for YouTube (no network)."""

from datetime import timedelta

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.orm import sessionmaker

from undertow.content import highlights as hl
from undertow.content import highlights_job as job
from undertow.content.youtube import Upload, YouTubeError
from undertow.data import get_engine
from undertow.data.models import Game, GameHighlight, HighlightGap, ProTeam, YoutubeQuota

pytestmark = pytest.mark.db


class FakeYouTube:
    """Uploads by playlist id; counts a unit per call like the real client."""

    def __init__(
        self,
        uploads: dict[str, list[Upload]],
        fail: set[str] = frozenset(),
        seconds: dict[str, int] | None = None,
    ):
        self._uploads = uploads
        self._fail = fail
        self._seconds = seconds or {}
        self.units = self.calls = 0
        self.asked: list[str] = []

    def durations(self, video_ids):
        self.units += 1
        self.calls += 1
        self.asked += video_ids
        return {v: self._seconds.get(v, 300) for v in video_ids}  # five minutes unless told

    def uploads(self, playlist_id, since, max_pages=10):
        self.units += 1
        self.calls += 1
        if playlist_id in self._fail:
            raise YouTubeError("playlistItems: HTTP 500")
        return [u for u in self._uploads.get(playlist_id, []) if u.published_at >= since]


def playlist(key: str) -> str:
    return next(c.uploads for c in job.channels() if c.key == key)


@pytest.fixture
def factory(loaded):
    with get_engine().begin() as conn:
        conn.execute(text("TRUNCATE game_highlight, highlight_gap, youtube_quota"))
    return sessionmaker(get_engine(), expire_on_commit=False)


def title_for(session, game_id: int, template: str) -> tuple[str, Game]:
    g = session.get(Game, game_id)
    home, away = session.get(ProTeam, g.home_team_id), session.get(ProTeam, g.away_team_id)
    day = g.start_utc.astimezone(hl.EASTERN)
    return template.format(
        away=away.name, home=home.name, date=f"{day:%B} {day.day}, {day.year}"
    ), g


def test_the_leagues_full_game_is_turned_away_and_the_teams_highlight_shown(factory):
    with factory() as s:
        title, g = title_for(s, 210, "PWHL: {away} at {home} | {date}")
        start, home_code = g.start_utc, s.get(ProTeam, g.home_team_id).code
    posted = start + timedelta(hours=4)
    yt = FakeYouTube(
        {
            playlist("league"): [Upload("fullgame001", title, posted, "The PWHL")],
            playlist(home_code): [Upload("homevideo01", "PWHL Highlights | " + title, posted, "h")],
        },
        seconds={"fullgame001": 4449, "homevideo01": 600},
    )
    now = start + timedelta(days=1)
    detail = job.poll(factory, yt, now=now)
    assert "new_high=1" in detail and "too_long=1" in detail
    with factory() as s:
        page = job.for_page(s, 210, now=now)
        assert page.video_id == "homevideo01"
        assert s.scalars(select(GameHighlight)).one().duration_seconds == 600
    # The full game's running time is not asked again, nor a stored video's.
    again = FakeYouTube(yt._uploads, seconds=yt._seconds)
    job.poll(factory, again, now=now)
    assert again.asked == []


def test_a_league_highlight_is_matched_shown_and_counted(factory):
    with factory() as s:
        title, g = title_for(s, 210, "PWHL: {away} at {home} | {date}")
        start, home_code = g.start_utc, s.get(ProTeam, g.home_team_id).code
    posted = start + timedelta(hours=4)
    press = Upload("press000001", "Post Game Press | " + title, posted, "x")
    yt = FakeYouTube(
        {
            playlist("league"): [Upload("league00001", title, posted, "The PWHL"), press],
            playlist(home_code): [Upload("homevideo01", "PWHL Highlights | " + title, posted, "h")],
        }
    )
    detail = job.poll(factory, yt, now=start + timedelta(days=1))
    assert "new_high=2" in detail and "new_low=0" in detail
    assert f"units={len(job.channels()) + 1}" in detail  # one call per channel, one for lengths
    with factory() as s:
        assert s.scalar(select(func.count()).select_from(GameHighlight)) == 2
        page = job.for_page(s, 210, now=start + timedelta(days=1))
        assert (page.state, page.video_id) == ("video", "league00001")  # the league's first
        assert page.credit == "Highlights via The PWHL on YouTube."
        assert s.get(YoutubeQuota, job.quota_day(start + timedelta(days=1))).units == yt.units


def test_removed_by_hand_stays_removed_and_a_hand_added_video_wins(factory):
    with factory() as s:
        title, g = title_for(s, 210, "PWHL: {away} at {home} | {date}")
        start = g.start_utc
    posted = start + timedelta(hours=4)
    yt = FakeYouTube({playlist("league"): [Upload("league00001", title, posted, "The PWHL")]})
    now = start + timedelta(days=1)
    job.poll(factory, yt, now=now)
    with factory() as s:
        assert job.remove(s, 210, "league00001")
        s.commit()
    job.poll(factory, FakeYouTube(yt._uploads), now=now, backfill=True)
    with factory() as s:
        assert job.for_page(s, 210, now=now).state == "waiting"
        job.attach(s, 210, "https://youtu.be/manual00001", "league")
        s.commit()
        assert job.for_page(s, 210, now=now).video_id == "manual00001"


def test_one_team_titles_are_stored_low_and_not_shown(factory):
    with factory() as s:
        g = s.get(Game, 210)
        home = s.get(ProTeam, g.home_team_id)
        start = g.start_utc
    posted = start + timedelta(hours=4)
    yt = FakeYouTube(
        {playlist("league"): [Upload("onlyone0001", f"{home.name} Game Highlights", posted, "x")]}
    )
    detail = job.poll(factory, yt, now=start + timedelta(days=1))
    assert "new_low=1" in detail
    with factory() as s:
        row = s.scalars(select(GameHighlight)).one()
        assert row.confidence == "low"
        assert job.for_page(s, 210, now=start + timedelta(days=1)).state == "waiting"


def test_a_game_past_48_hours_with_nothing_is_recorded_once(factory):
    with factory() as s:
        start = s.get(Game, 210).start_utc
    now = start + timedelta(days=3)
    job.poll(factory, FakeYouTube({}), now=now)
    job.poll(factory, FakeYouTube({}), now=now + timedelta(hours=1))
    with factory() as s:
        assert s.get(HighlightGap, 210) is not None
        assert job.for_page(s, 210, now=now).state == "none"


def test_no_calls_when_no_game_finished_lately(factory):
    with factory() as s:
        last = s.scalar(select(func.max(Game.start_utc)))
        s.add(
            GameHighlight(game_id=210, video_id="seenbefore1", channel_key="league",
                          confidence="high", source="auto")
        )  # fmt: skip
        s.commit()

    class NoCalls:
        units = calls = 0

        def uploads(self, *args, **kwargs):
            raise AssertionError("no YouTube call expected")

    assert job.poll(factory, NoCalls(), now=last + timedelta(days=30)).startswith("no games")


def test_a_failing_channel_does_not_stop_the_others(factory):
    with factory() as s:
        title, g = title_for(s, 210, "PWHL: {away} at {home} | {date}")
        start = g.start_utc
    posted = start + timedelta(hours=4)
    yt = FakeYouTube(
        {playlist("league"): [Upload("league00001", title, posted, "The PWHL")]},
        fail={playlist("BOS")},
    )
    detail = job.poll(factory, yt, now=start + timedelta(days=1))
    assert "new_high=1" in detail and "failed=BOS" in detail


def test_report_lists_matched_unmatched_and_low(factory):
    with factory() as s:
        title, g = title_for(s, 210, "PWHL: {away} at {home} | {date}")
        start = g.start_utc
    posted = start + timedelta(hours=4)
    yt = FakeYouTube({playlist("league"): [Upload("league00001", title, posted, "x")]})
    job.poll(factory, yt, now=start + timedelta(days=1))
    with factory() as s:
        rep, labels = job.report(s, start - timedelta(days=1), start + timedelta(days=1))
    assert [m[0] for m in rep.matched] == [210]
    assert 210 not in rep.unmatched
    assert "Games matched: 1" in rep.text(labels)
