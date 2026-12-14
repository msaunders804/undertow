"""The public /predictions page: shows only what was stored before puck drop."""

import re
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from prediction_fixtures import FUTURE, SEASON, STARTED, add_game
from sqlalchemy import text

from undertow.config import get_settings
from undertow.data import get_engine
from undertow.predict import job
from undertow.web import app as web_app

pytestmark = pytest.mark.db

BETTING_WORDS = re.compile(r"\b(odds|bets?|betting line|wager|picks?|locks?|stake|parlay)\b", re.I)


@pytest.fixture
def client(db):
    return TestClient(web_app.create_app(), follow_redirects=False)


def main_text(page) -> str:
    body = page.text[page.text.index("<main") : page.text.index("</main>")]
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", body))


def test_with_nothing_stored_the_page_says_so_plainly(client):
    page = client.get("/pwhl/predictions")  # no login
    assert page.status_code == 200
    text_ = main_text(page)
    assert "don't have any predictions saved" in text_
    assert "No prediction saved for this game yet" in text_
    assert "%" not in text_.split("How to read this")[0]  # no numbers invented
    # The game that started without a prediction is listed, with no prediction shown.
    assert "No prediction was saved before this game started" in text_


def test_stored_predictions_are_shown_as_percentages_that_add_to_100(client, db):
    job.store_pregame_predictions(db, [SEASON])
    text_ = main_text(client.get("/pwhl/predictions"))
    upcoming = text_.split("How to read this")[0]
    pcts = [int(p) for p in re.findall(r"(\d+)%", upcoming)]
    assert len(pcts) == 3  # away, home, overtime
    assert pcts[0] + pcts[1] == 100 and 35 <= pcts[1] <= 65 and 20 <= pcts[2] <= 35
    assert "HAM at TOR" in upcoming and "before the game" in upcoming
    assert "Early season" in text_ and "preseason projection" in text_
    assert "lose about 4 times in every 10" in text_
    assert "not betting advice" in text_


def test_the_page_uses_no_betting_language(client, db):
    job.store_pregame_predictions(db, [SEASON])
    text_ = main_text(client.get("/pwhl/predictions")).replace("not betting advice", "")
    assert BETTING_WORDS.search(text_) is None


def test_a_finished_game_shows_what_was_said_before_it(client, db):
    job.store_pregame_predictions(db, [SEASON])
    with get_engine().begin() as conn:
        # The game is played: it started an hour ago and ended 3-2 in overtime.
        conn.execute(
            text(
                "UPDATE game SET status = 'final', home_goals = 3, away_goals = 2, "
                "result_type = 'OT' WHERE id = :g"
            ),
            {"g": FUTURE},
        )
    recent = main_text(client.get("/pwhl/predictions")).split("How recent games went")[1]
    assert "Final: HAM 2, TOR 3 (overtime)" in recent
    # Still a pregame prediction (stored days before the scheduled start), so it is shown.
    assert re.search(r"\d+%", recent)


def test_a_prediction_stored_after_the_start_is_never_shown(client, db):
    job.store_pregame_predictions(db, [SEASON])
    with get_engine().begin() as conn:
        # The schedule now says the game started before our prediction was saved.
        conn.execute(
            text("UPDATE game SET start_utc = :t WHERE id = :g"),
            {"t": datetime.now(UTC) - timedelta(hours=2), "g": FUTURE},
        )
    text_ = main_text(client.get("/pwhl/predictions"))
    assert not re.search(r"\d+%", text_.split("How recent games went")[1])


def test_no_games_in_the_next_week(client, db):
    with get_engine().begin() as conn:
        conn.execute(text("TRUNCATE game CASCADE"))
        add_game(conn, FUTURE, datetime.now(UTC) + timedelta(days=30))
    assert "no games on the schedule in the next week" in main_text(client.get("/pwhl/predictions"))


def test_the_page_is_off_in_production_until_enabled(monkeypatch, db):
    monkeypatch.setenv("ENVIRONMENT", "prod")
    monkeypatch.setenv("SECRET_KEY", "a-long-random-production-secret")
    get_settings.cache_clear()
    try:
        off = TestClient(web_app.create_app())
        assert off.get("/pwhl/predictions").status_code == 404
        assert "/pwhl/predictions" not in off.get("/").text
        monkeypatch.setenv("PREDICTIONS_ENABLED", "true")
        get_settings.cache_clear()
        on = TestClient(web_app.create_app())
        assert on.get("/pwhl/predictions").status_code == 200
        assert 'href="/pwhl/predictions"' in on.get("/").text
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()
        web_app.create_app()  # put the shared template globals back for later tests


def test_no_game_changers_are_shown_for_teams_that_have_not_played(client, db):
    job.store_pregame_predictions(db, [SEASON])
    page = client.get("/pwhl/predictions")
    assert page.status_code == 200 and "%" in main_text(page)
    assert 'class="changers"' not in page.text  # no box scores yet, so nothing to build them from
    assert not BETTING_WORDS.search(main_text(page))


def test_a_database_error_in_the_game_changers_does_not_take_the_page_down(client, db, monkeypatch):
    from undertow.web import predictions as page_module

    def broken(session, cards):
        session.execute(text("SELECT no_such_column FROM game"))  # leaves the transaction failed

    monkeypatch.setattr(page_module, "changers_for", broken)
    job.store_pregame_predictions(db, [SEASON])
    page = client.get("/pwhl/predictions")
    assert page.status_code == 200 and "%" in main_text(page)
    assert 'class="changers"' not in page.text
    # The session is usable again afterwards: a second query in the same request would work.
    monkeypatch.undo()
    assert client.get("/pwhl/predictions").status_code == 200


def test_cards_carry_their_own_season_and_team_ids(db):
    from undertow.data.session import session_factory
    from undertow.predict import read

    with session_factory()() as session:
        upcoming, _ = read.week_view(session, [SEASON], datetime.now(UTC))
    card = next(c for c in upcoming if c.game_id == FUTURE)
    assert (card.season_id, card.home_team_id, card.away_team_id) == (SEASON, 6, 11)


def finish(db, game_id, home_goals, away_goals, result="REG"):
    with get_engine().begin() as conn:
        conn.execute(
            text(
                "UPDATE game SET status = 'final', home_goals = :h, away_goals = :a, "
                "result_type = :r WHERE id = :g"
            ),
            {"g": game_id, "h": home_goals, "a": away_goals, "r": result},
        )


def test_the_track_record_is_empty_until_a_predicted_game_finishes(client, db):
    page = client.get("/pwhl/track-record")
    assert page.status_code == 200
    assert "No game with a saved prediction has finished yet" in main_text(page)
    assert 'href="/pwhl/track-record" aria-current="page">' in page.text  # in the PWHL menu


def test_the_track_record_counts_saved_predictions_and_leaves_out_unpredicted_games(client, db):
    job.store_pregame_predictions(db, [SEASON])  # saved for the game three days away only
    finish(db, FUTURE, 2, 3, "OT")  # the home team lost in overtime
    finish(db, STARTED, 4, 1)  # finished, but no prediction was saved before it started
    text_ = main_text(client.get("/pwhl/track-record"))
    assert "1 game predicted" in text_ and "Too early to judge" in text_
    assert "HAM at TOR" in text_ and "2-3 OT" not in text_ and "3-2 OT" in text_  # away first
    assert "1 finished game has no prediction saved in time" in text_
    assert "would have been right 0 of 1 times" in text_  # the home team lost
    assert text_.count("HAM at TOR") == 1  # the unpredicted game is not listed
    assert BETTING_WORDS.search(text_.replace("not betting advice", "")) is None
    assert "/pwhl/track-record" in client.get("/pwhl/predictions").text
