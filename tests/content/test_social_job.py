"""The posting job (Facebook and Instagram): what goes out, when, once, and never with the token
in a log."""

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import sessionmaker

from undertow.config import Settings
from undertow.content import share, social_job
from undertow.content.facebook import FacebookError, FacebookPage, InstagramAccount
from undertow.data.models import SocialPost

BASE = "https://example.test"
NOW = datetime(2026, 12, 9, 15, tzinfo=UTC)  # 10:00 Eastern on December 9


def post(kind: str, key: str, when: datetime) -> share.Post:
    return share.Post(kind, key, f"Title {key}", when, f"Caption {key}", f"{BASE}/x", f"/{key}.png")


def settings(mode: str, **extra) -> Settings:
    return Settings(
        secret_key="test-secret",
        facebook_mode=mode,
        base_url=BASE,
        facebook_page_id="123",
        facebook_page_token="s3cret-token",
        **extra,
    )


class FakePage:
    def __init__(self, error: FacebookError | None = None) -> None:
        self.error, self.sent = error, []

    def post_photo(self, image_url: str, caption: str) -> str:
        if self.error:
            raise self.error
        self.sent.append((image_url, caption))
        return f"post_{len(self.sent)}"


# ---- timing (pure) -------------------------------------------------------------------------


def test_a_night_waits_for_the_next_morning_and_then_expires():
    night = post("night", "night-2026-12-08", datetime(2026, 12, 9, 3, tzinfo=UTC))
    eight = datetime(2026, 12, 9, 13, tzinfo=UTC)  # 8:00 Eastern
    assert social_job.release_time(night) == eight
    assert not social_job.is_due(night, eight - timedelta(minutes=1))
    assert social_job.is_due(night, eight)
    assert not social_job.is_due(night, eight + timedelta(hours=31))


def test_a_record_goes_at_once_and_the_race_at_nine_eastern():
    record = post("record", "record-371", NOW - timedelta(minutes=5))
    assert social_job.is_due(record, NOW)
    assert not social_job.is_due(record, NOW + timedelta(hours=40))
    race = post("race", "race-2026-12-14", datetime(2026, 12, 14, 10, tzinfo=UTC))  # 5am Eastern
    assert social_job.release_time(race) == datetime(2026, 12, 14, 14, tzinfo=UTC)
    midnight = datetime(2026, 12, 15, 5, tzinfo=UTC)
    assert not social_job.is_due(race, midnight) and social_job.is_due(
        race, NOW + timedelta(days=6)
    )
    assert social_job.is_due(post("record", "record-9", midnight), midnight)
    late = post("race", "race-2026-12-14", datetime(2026, 12, 14, 18, tzinfo=UTC))
    assert social_job.release_time(late) == late.when


# ---- the Graph client (fake transport, no network) -----------------------------------------


def client_answering(status: int, body: dict, seen: list) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, json=body)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_a_photo_post_sends_the_token_in_the_body_and_returns_the_post_id():
    seen: list[httpx.Request] = []
    page = FacebookPage(
        "123", "s3cret-token", client_answering(200, {"id": "1", "post_id": "123_9"}, seen)
    )
    assert page.post_photo(f"{BASE}/a.png", "Hello") == "123_9"
    request = seen[0]
    assert str(request.url) == "https://graph.facebook.com/v27.0/123/photos"
    assert "s3cret-token" not in str(request.url)
    body = request.content.decode()
    assert "access_token=s3cret-token" in body and "caption=Hello" in body


def test_a_refusal_carries_its_code_and_never_the_token():
    error = {
        "error": {"message": "Invalid OAuth access token.", "type": "OAuthException", "code": 190}
    }
    page = FacebookPage("123", "s3cret-token", client_answering(400, error, []))
    with pytest.raises(FacebookError) as caught:
        page.post_photo(f"{BASE}/a.png", "Hello")
    assert caught.value.code == 190 and caught.value.needs_owner
    assert "s3cret-token" not in str(caught.value)

    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route to graph.facebook.com?access_token=s3cret-token")

    page = FacebookPage("123", "s3cret-token", httpx.Client(transport=httpx.MockTransport(boom)))
    with pytest.raises(FacebookError) as caught:
        page.post_photo(f"{BASE}/a.png", "Hello")
    assert "s3cret-token" not in str(caught.value) and not caught.value.needs_owner


def test_instagram_makes_a_container_waits_for_it_then_publishes():
    seen: list[httpx.Request] = []
    answers = iter(
        [
            {"id": "c1"},
            {"status_code": "IN_PROGRESS"},
            {"status_code": "FINISHED"},
            {"id": "m1"},
        ]
    )

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=next(answers))

    naps: list[float] = []
    account = InstagramAccount(
        "1789", "s3cret-token", httpx.Client(transport=httpx.MockTransport(handler)), naps.append
    )
    assert account.post_photo(f"{BASE}/a.jpg", "Hello") == "m1"
    assert [(r.method, r.url.path) for r in seen] == [
        ("POST", "/v27.0/1789/media"),
        ("GET", "/v27.0/c1"),
        ("GET", "/v27.0/c1"),
        ("POST", "/v27.0/1789/media_publish"),
    ]
    assert all("s3cret-token" not in str(r.url) for r in seen)
    assert "image_url=https%3A%2F%2Fexample.test%2Fa.jpg" in seen[0].content.decode()
    assert "creation_id=c1" in seen[3].content.decode()
    assert naps == [3.0]


def test_instagram_gives_up_on_a_picture_it_cannot_prepare_and_flags_a_bad_token():
    answers = iter([{"id": "c1"}, {"status_code": "ERROR"}])
    client = httpx.Client(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json=next(answers)))
    )
    with pytest.raises(FacebookError, match="ERROR") as caught:
        InstagramAccount("1789", "t", client, lambda s: None).post_photo(f"{BASE}/a.jpg", "Hi")
    assert not caught.value.needs_owner
    error = {"error": {"message": "Missing permission", "code": 10}}
    account = InstagramAccount("1789", "s3cret-token", client_answering(400, error, []))
    with pytest.raises(FacebookError) as caught:
        account.post_photo(f"{BASE}/a.jpg", "Hi")
    assert caught.value.needs_owner and "s3cret-token" not in str(caught.value)


# ---- the job (database) --------------------------------------------------------------------


@pytest.fixture
def factory(monkeypatch):
    from undertow.data import get_engine

    engine = get_engine()
    with engine.begin() as conn:
        conn.execute(text("TRUNCATE social_post RESTART IDENTITY"))
    monkeypatch.setattr(social_job, "held_nights", lambda session, now: set())
    return sessionmaker(engine, expire_on_commit=False)


def queue_of(monkeypatch, *posts: share.Post) -> None:
    monkeypatch.setattr(share, "queue", lambda session, season_id, base, now=None: list(posts))


def live(factory, now, page, mailer=lambda subject, body: True) -> str:
    return social_job.run(factory, settings("live"), now, page, mailer)


def rows(factory) -> dict[tuple[str, str], SocialPost]:
    with factory() as session:
        return {(r.channel, r.key): r for r in session.scalars(select(SocialPost))}


RECORD = post("record", "record-371", NOW - timedelta(hours=1))
NIGHT = post("night", "night-2026-12-08", NOW - timedelta(hours=12))


@pytest.mark.db
def test_live_posts_one_at_a_time_record_first_and_never_twice(factory, monkeypatch):
    queue_of(monkeypatch, NIGHT, RECORD)
    page, mails = FakePage(), []
    run = lambda: social_job.run(  # noqa: E731
        factory, settings("live"), NOW, page, lambda s, t: mails.append(s) or True
    )
    assert run() == "live: posted record-371"
    assert run() == "live: posted night-2026-12-08"
    assert run() == "live: nothing new"
    assert page.sent == [
        (f"{BASE}/record-371.png", "Caption record-371"),
        (f"{BASE}/night-2026-12-08.png", "Caption night-2026-12-08"),
    ]
    saved = rows(factory)[("facebook", "record-371")]
    assert (saved.status, saved.external_id, saved.attempts) == ("posted", "post_1", 1)
    assert mails == []


@pytest.mark.db
def test_preview_emails_instead_of_posting_and_does_not_block_going_live(factory, monkeypatch):
    queue_of(monkeypatch, RECORD)
    page, mails = FakePage(), []
    mailer = lambda subject, body: mails.append((subject, body)) or True  # noqa: E731
    assert social_job.run(factory, settings("preview"), NOW, page, mailer) == "preview: record-371"
    assert social_job.run(factory, settings("preview"), NOW, page, mailer) == "preview: nothing new"
    assert page.sent == [] and len(mails) == 1
    assert "Caption record-371" in mails[0][1] and f"{BASE}/record-371.png" in mails[0][1]
    assert "s3cret-token" not in mails[0][1]
    assert social_job.run(factory, settings("live"), NOW, page, mailer) == "live: posted record-371"


@pytest.mark.db
def test_a_failure_is_retried_three_times_then_left_alone(factory, monkeypatch):
    queue_of(monkeypatch, RECORD)
    page = FakePage(FacebookError("Invalid parameter", 100))
    for _ in range(3):
        assert live(factory, NOW, page).startswith("live: failed record-371")
    assert live(factory, NOW, page) == "live: nothing new"
    assert rows(factory)[("facebook", "record-371")].attempts == 3


@pytest.mark.db
def test_a_dead_token_alerts_once_a_day_and_the_post_goes_out_once_fixed(factory, monkeypatch):
    queue_of(monkeypatch, RECORD)
    mails: list[str] = []
    mailer = lambda subject, body: mails.append(body) or True  # noqa: E731
    dead = FakePage(FacebookError("Invalid OAuth access token.", 190))
    for minutes in (0, 10, 20, 30, 40):
        social_job.run(factory, settings("live"), NOW + timedelta(minutes=minutes), dead, mailer)
    assert len(mails) == 1 and "FACEBOOK_PAGE_TOKEN" in mails[0]
    assert "s3cret-token" not in mails[0]
    fixed = FakePage()
    later = NOW + timedelta(hours=1)
    assert live(factory, later, fixed, mailer) == "live: posted record-371"


@pytest.mark.db
def test_held_stale_and_unconfigured_posts_do_not_go_out(factory, monkeypatch):
    page = FakePage()
    queue_of(monkeypatch, NIGHT)
    monkeypatch.setattr(social_job, "held_nights", lambda session, now: {NIGHT.key})
    result = live(factory, NOW, page)
    assert result == "live: nothing new, 1 held by data checks"
    queue_of(monkeypatch, post("record", "record-1", NOW - timedelta(days=4)))
    assert live(factory, NOW, page) == "live: nothing due"
    queue_of(monkeypatch, RECORD)
    bare = Settings(secret_key="test-secret", facebook_mode="live", base_url=BASE)
    assert "not set" in social_job.run(factory, bare, NOW, None, lambda s, t: True)
    assert social_job.run(factory, settings("off"), NOW, page, lambda s, t: True) == "off"
    assert page.sent == [] and rows(factory) == {}


def both(facebook: str, instagram: str) -> Settings:
    return settings(facebook, instagram_mode=instagram, instagram_user_id="1789")


@pytest.mark.db
def test_instagram_gets_the_jpeg_and_link_in_bio_and_keeps_its_own_record(factory, monkeypatch):
    linked = share.Post(
        "record",
        "record-371",
        "Title",
        NOW - timedelta(hours=1),
        f"New record.\n\nThe game in review: {BASE}/pwhl/games/371",
        f"{BASE}/x",
        "/share/record/371.png",
    )
    queue_of(monkeypatch, linked)
    page, insta = FakePage(), FakePage()
    run = lambda: social_job.run(  # noqa: E731
        factory, both("live", "live"), NOW, page, lambda s, t: True, insta
    )
    assert run() == "live: posted record-371; instagram live: posted record-371"
    assert run() == "live: nothing new; instagram live: nothing new"
    assert page.sent == [(f"{BASE}/share/record/371.png", linked.caption)]
    assert insta.sent == [
        (f"{BASE}/share/record/371.jpg", "New record.\n\nThe game in review: link in bio")
    ]
    saved = rows(factory)
    assert {k for k in saved} == {("facebook", "record-371"), ("instagram", "record-371")}


@pytest.mark.db
def test_one_network_failing_does_not_hold_up_the_other(factory, monkeypatch):
    queue_of(monkeypatch, RECORD)
    mails: list[tuple[str, str]] = []
    mailer = lambda subject, body: mails.append((subject, body)) or True  # noqa: E731
    dead = FakePage(FacebookError("Missing permission", 10))
    page = FakePage()
    result = social_job.run(factory, both("live", "live"), NOW, page, mailer, dead)
    assert result.startswith("live: posted record-371; instagram live: failed record-371")
    assert page.sent and [s for s, _ in mails] == ["Instagram posting has stopped"]
    assert "instagram_content_publish" in mails[0][1] and "s3cret-token" not in mails[0][1]


@pytest.mark.db
def test_instagram_on_its_own_previews_and_needs_its_account_id(factory, monkeypatch):
    queue_of(monkeypatch, RECORD)
    mails: list[tuple[str, str]] = []
    mailer = lambda subject, body: mails.append((subject, body)) or True  # noqa: E731
    only = both("off", "preview")
    assert social_job.run(factory, only, NOW, None, mailer) == "instagram preview: record-371"
    assert mails[0][0] == "Instagram post preview: Title record-371"
    assert "/record-371.jpg" in mails[0][1] and "INSTAGRAM_MODE=live" in mails[0][1]
    bare = settings("off", instagram_mode="live")
    assert social_job.run(factory, bare, NOW, None, mailer) == (
        "instagram live: INSTAGRAM_USER_ID is not set"
    )
