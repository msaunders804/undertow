"""Social posts: captions built from what the site shows, and pictures that always draw."""

import io
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from undertow.content import records, share, share_image
from undertow.content.records import Mark, build

BASE = "https://example.test"


def size_of(data: bytes) -> tuple[int, int]:
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    return Image.open(io.BytesIO(data)).size


def test_long_text_wraps_and_ends_in_an_ellipsis_rather_than_running_off():
    draw = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    f = share_image.font("body", 30)
    lines = share_image.wrap(
        draw, "one two three four five six seven eight nine ten " * 6, f, 300, 2
    )
    assert len(lines) == 2 and lines[-1].endswith("…")
    assert all(draw.textlength(line, font=f) <= 300 for line in lines)
    assert share_image.wrap(draw, "short", f, 300, 2) == ["short"]


def test_every_picture_draws_without_logos_at_its_size():
    game = share_image.GameLine(
        "HAM", "Hamilton", 2, "TOR", "Toronto", 10, "OT", "A story.", ("B",)
    )
    for count in (1, 2, 3, 4, 6):
        assert size_of(share_image.night_image("Tuesday", [game] * count, {})) == (1080, 1350)
    teams = [
        share_image.RaceLine("TOR", "Toronto", 71, 12),
        share_image.RaceLine("HAM", "H", 3, -9),
    ]
    race = share_image.race_image("Updated Monday", [("Eastern Conference", teams * 3)] * 2, 4, {})
    assert size_of(race) == (1080, 1350)
    record = share_image.record_image("TOR", 10, "goals", "Toronto scored 10.", ["x"], "Dec 8", {})
    assert size_of(record) == (1080, 1350)
    assert size_of(share_image.wide_image("Kicker", "Headline", "Sub", ("HAM", "TOR"))) == (
        1200,
        630,
    )


def test_a_record_post_leads_with_the_team_record_and_lists_the_rest(monkeypatch):
    monkeypatch.setattr(records, "MIN_EARLIER_GAMES", 0)
    now = datetime(2026, 12, 9, 15, tzinfo=UTC)
    old, new = now - timedelta(days=300), now - timedelta(hours=14)

    def mark(key, value, game, when, holder, player=None):
        return Mark(key, value, game, when, holder, 6, "TOR", "Hamilton", "HAM", player)

    book = build(
        [
            mark("team_goals", 8, 1, old, "Minnesota"),
            mark("margin", 7, 1, old, "Minnesota"),
            mark("points", 4, 1, old, "Hilary Knight", 10),
            mark("team_goals", 10, 2, new, "Toronto"),
            mark("margin", 8, 2, new, "Toronto"),
            mark("points", 5, 2, new, "Kirsten Simms", 11),
        ],
        [1, 2],
    )
    (group,) = share.record_groups(book, now)
    post = share.record_post(group, BASE)
    assert (post.kind, post.key, post.image) == ("record", "record-2", "/share/record/2.png")
    assert post.caption.startswith("New PWHL record.\n\nToronto scored 10 goals against Hamilton")
    assert "• The biggest win (8 goals)" in post.caption
    assert "• Kirsten Simms: 5 points, the most by one player in a PWHL game" in post.caption
    assert f"{BASE}/pwhl/games/2" in post.caption and f"{BASE}/pwhl/records" in post.caption


@pytest.mark.db
def test_a_game_night_post_says_what_the_games_page_says(loaded):
    now = datetime(2025, 12, 18, 15, tzinfo=UTC)  # game 227 was the night before
    nights = share.nights(loaded, now)
    assert nights and all(games for _, games in nights)
    day, games = nights[0]
    post = share.night_post(day, games, BASE)
    assert post.key == f"night-{day.isoformat()}"
    ids = "-".join(str(r.game_id) for r in games)
    assert post.image == f"/share/night/{day.isoformat()}.png?g={ids}"
    for r in games:
        assert r.winner.short in post.caption
        if r.top_storyline:
            assert r.top_storyline.sentence in post.caption
    assert BASE in post.caption and "#PWHL" in post.caption
    assert share.nights(loaded, now + timedelta(days=60)) == []  # old nights drop off


@pytest.mark.db
def test_the_queue_page_and_the_pictures(loaded):
    from undertow.web import app as web_app
    from undertow.web import share as web_share

    web_share.clear_cache()
    client = TestClient(web_app.create_app())
    page = client.get("/share")
    assert page.status_code == 200 and 'content="noindex"' in page.text
    assert size_of(client.get("/share/og/site.png").content) == (1200, 630)
    assert size_of(client.get("/share/og/game/210.png").content) == (1200, 630)
    assert client.get("/share/og/game/999999.png").status_code == 404
    assert client.get("/share/night/not-a-day.png").status_code == 404
    assert client.get("/share/record/210.png").status_code == 404  # no record fell that night
    assert client.get("/share/record/210.gif").status_code == 404  # PNG or JPEG only
    game = client.get("/pwhl/games/210").text
    assert 'property="og:image" content="http://localhost:8000/share/og/game/210.png"' in game
    assert (
        'property="og:title" content="' in game
        and "Undertow Fantasy" not in game.split("</head>")[0]
    )


@pytest.mark.db
def test_a_night_is_held_back_until_its_last_game_has_ended(loaded):
    from sqlalchemy import text

    day = datetime(2025, 12, 17, tzinfo=UTC).date()
    now = datetime(2025, 12, 18, 4, tzinfo=UTC)  # late on the 17th, Eastern
    # The fixture marks the whole season final without box scores: keep only the two real games
    # and one more, which is still being played that evening.
    other = loaded.execute(text("SELECT min(id) FROM game WHERE id NOT IN (210, 227)")).scalar()
    loaded.execute(text("DELETE FROM game WHERE id NOT IN (210, 227, :o)"), {"o": other})
    loaded.execute(
        text("UPDATE game SET status = 'live', start_utc = :t WHERE id = :o"),
        {"t": now - timedelta(hours=2), "o": other},
    )
    loaded.flush()
    assert day not in dict(share.nights(loaded, now))
    # The next afternoon it is still "live": a stale row, not a game. The night goes out.
    assert day in dict(share.nights(loaded, now + timedelta(hours=14)))


def test_a_missing_picture_is_not_remembered_and_a_full_cache_drops_only_the_oldest(monkeypatch):
    from undertow.web import share as web_share

    web_share.clear_cache()
    monkeypatch.setattr(web_share, "IMAGE_CACHE_MAX", 3)
    assert web_share._cached("missing", lambda: None) is None
    assert "missing" not in web_share._images
    for name in ("a", "b", "c", "d"):
        web_share._cached(name, lambda name=name: name.encode())
    assert set(web_share._images) == {"b", "c", "d"}
    assert web_share._cached("b", lambda: b"redrawn") == b"b"  # still cached
    web_share.clear_cache()


def test_instagram_gets_link_in_bio_instead_of_links_it_cannot_tap():
    caption = (
        "PWHL scores, Tuesday, December 22:\n\nToronto 4, New York 2\n\n"
        "Every game in review: https://undertowsports.com/pwhl/games\n\n#PWHL #WomensHockey"
    )
    out = share.instagram_caption(caption)
    assert "Every game in review: link in bio" in out
    assert "https://" not in out and out.endswith("#PWHL #WomensHockey")
    assert out.startswith("PWHL scores, Tuesday, December 22:")


def test_every_post_picture_has_a_jpeg_twin_for_instagram():
    night = "/share/night/2026-12-22"
    assert share.jpeg_path(f"{night}.png?g=1-2") == f"{night}.jpg?g=1-2"
    assert share.jpeg_path("/share/playoff-race.png") == "/share/playoff-race.jpg"
    assert share.jpeg_path("/share/record/371.png") == "/share/record/371.jpg"


def test_a_picture_converts_to_a_jpeg_of_the_same_size():
    from undertow.web import share as web_share

    png = io.BytesIO()
    Image.new("RGBA", share_image.POST, (10, 20, 40, 255)).save(png, "PNG")
    jpeg = Image.open(io.BytesIO(web_share.to_jpeg(png.getvalue())))
    assert jpeg.format == "JPEG" and jpeg.size == share_image.POST == (1080, 1350)
