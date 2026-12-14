"""The highlights admin page: staff only, and the manual override."""

import re
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from undertow.data.models import Game, GameHighlight, ProTeam
from undertow.fantasy import auth
from undertow.web import accounts
from undertow.web import app as web_app

PASSWORD = "a long enough password"


LIMITERS = (
    accounts.login_ip_limiter,
    accounts.login_email_limiter,
    accounts.register_limiter,
)


@pytest.fixture(autouse=True)
def fresh_limiters():
    """Login attempts are limited per address across the whole test run: leave none behind."""
    for limiter in LIMITERS:
        limiter._events.clear()
    yield
    for limiter in LIMITERS:
        limiter._events.clear()


def csrf(client, path="/login") -> str:
    return re.search(r'name="csrf" value="([0-9a-f]+)"', client.get(path).text).group(1)


def sign_in(client, engine, admin: bool) -> None:
    with Session(engine) as s:
        user = auth.register_user(
            s, email="staff@example.com", display_name="Staff", password=PASSWORD
        ).user
        user.is_admin = admin
        s.commit()
    client.post(
        "/login",
        data={"csrf": csrf(client), "email": "staff@example.com", "password": PASSWORD},
    )


pytestmark = pytest.mark.db


@pytest.fixture
def client(fantasy_db):
    with Session(fantasy_db) as s:
        s.merge(ProTeam(id=1, name="Boston Fleet", code="BOS", city="Boston", source_id="1"))
        s.merge(ProTeam(id=6, name="Toronto Sceptres", code="TOR", city="Toronto", source_id="6"))
        s.flush()
        s.add(Game(id=900, season_id=11, home_team_id=6, away_team_id=1, status="final",
                   start_utc=datetime.now(UTC) - timedelta(days=1), source_id="900"))  # fmt: skip
        s.commit()
    return TestClient(web_app.create_app(), follow_redirects=False)


def test_staff_can_attach_and_remove_a_video(client, fantasy_db):
    sign_in(client, fantasy_db, admin=True)
    page = client.get("/admin/highlights")
    assert page.status_code == 200 and "Add or remove a video" in page.text
    token = csrf(client, "/admin/highlights")
    r = client.post(
        "/admin/highlights",
        data={"csrf": token, "action": "attach", "game_id": "900",
              "video": "https://www.youtube.com/watch?v=abcDEF12345", "channel": "TOR"},
    )  # fmt: skip
    assert r.status_code == 303
    with Session(fantasy_db) as s:
        row = s.scalars(select(GameHighlight)).one()
        assert (row.video_id, row.source, row.channel_title) == (
            "abcDEF12345",
            "manual",
            "Toronto Sceptres",
        )
    client.post(
        "/admin/highlights",
        data={"csrf": token, "action": "remove", "game_id": "900", "video": "abcDEF12345"},
    )
    with Session(fantasy_db) as s:
        assert s.scalars(select(GameHighlight)).one().removed


def test_members_who_are_not_staff_get_not_found(client, fantasy_db):
    sign_in(client, fantasy_db, admin=False)
    assert client.get("/admin/highlights").status_code == 404
