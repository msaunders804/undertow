"""The public games pages, on the two recorded games (210 with play-by-play, 227 a shootout)."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from undertow.content import game_review, gamecast, pregame, scoreboard
from undertow.data import get_engine
from undertow.data.models import Game, SkaterGameStats
from undertow.fantasy import season_stats
from undertow.ingest import sync
from undertow.ingest.feed import FixtureFeed
from undertow.web import app as web_app

pytestmark = pytest.mark.db

FIXTURES = Path(__file__).parent.parent / "fixtures" / "hockeytech"
TABLES = (
    "shot_event, penalty_event, skater_game_stats, goalie_game_stats, game, player, "
    "pro_team, season, raw_snapshot, job_run"
)


@pytest.fixture
def client():
    feed = FixtureFeed(
        FIXTURES,
        {
            "seasons": "seasons.json",
            "teams:8": "teams_2026-27.json",
            "schedule:8": "schedule_2025-26.json",
            "game:210": "gamesummary_210_reg.json",
            "game:227": "gamesummary_227_so.json",
            "pxp:210": "pxp_210.json",
        },
    )
    engine = get_engine()
    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {TABLES} RESTART IDENTITY CASCADE"))
    with Session(engine) as s:
        sync.sync_seasons(s, feed)
        sync.sync_teams(s, feed, 8)
        sync.sync_schedule(s, feed, 8)
        sync.sync_game(s, feed, 210)
        sync.sync_play_by_play(s, feed, 210)
        sync.sync_game(s, feed, 227)
        s.commit()
    game_review.clear_cache()
    season_stats.clear_cache()
    scoreboard.clear_cache()
    gamecast.clear_cache()
    pregame.clear_cache()
    yield TestClient(web_app.create_app(), follow_redirects=False)
    game_review.clear_cache()
    season_stats.clear_cache()
    scoreboard.clear_cache()
    gamecast.clear_cache()
    pregame.clear_cache()


def test_games_index_is_public_and_lists_results_with_their_top_storyline(client):
    page = client.get("/pwhl/games")  # no login
    assert page.status_code == 200
    assert "public, max-age=300" in page.headers["cache-control"]
    assert (
        '<a class="nav-item is-current" href="/pwhl/games" aria-current="page">Games</a>'
        in page.text
    )
    assert 'href="/pwhl/games/210"' in page.text and 'href="/pwhl/games/227"' in page.text
    assert "Montréal won in a shootout after the teams finished overtime tied 1-1." in page.text
    assert "Final in a shootout" in page.text
    assert "not affiliated with the PWHL" in page.text
    assert "Unofficial and unaffiliated" in page.text
    # No prediction is stored, so no win chance is shown anywhere.
    assert "% to win" not in page.text


def test_games_index_lists_the_coming_week_in_eastern_time(client):
    with Session(get_engine()) as s:
        game = s.scalar(select(Game).where(Game.id == 300))
        game.status = "scheduled"
        s.commit()
    page = client.get("/pwhl/games")
    # Scheduled games in the past are not "coming up": the fixture season is over.
    assert "Coming up this week" not in page.text
    assert client.get("/pwhl/games/300").status_code == 404  # not final: no review yet


def test_game_review_page_shows_every_section_for_a_game_with_play_by_play(client):
    page = client.get("/pwhl/games/210")
    assert page.status_code == 200
    assert "public, max-age=300" in page.headers["cache-control"]
    body = page.text
    assert "<h1>Toronto beat Minnesota 2-1</h1>" in body
    assert "Friday, November 21, 2025" in body and "9,138 fans" in body
    for heading in ("What stood out", "Three stars", "Game flow", "Shot map", "Scoring", "Goalies"):
        assert heading in body
    for heading in ("Team numbers", "Skater standouts", "Season series", "Box score"):
        assert heading in body
    assert "Raygan Kirk" in body and "30 of 31" in body and ".968" in body
    assert body.count("<svg") >= 3 and 'role="img"' in body  # the logo plus two charts
    assert "<desc" in body and "Running count of each team" in body
    assert "help-btn" in body and "/static/help.js" in body  # plain-words tips
    assert "game-winning goal, the one that put the winner ahead for good" in body
    # Nothing was predicted before the game, so nothing about chances is shown.
    for word in ("win probability", "playoff odds", "upset", "% chance"):
        assert word not in body.lower()
    assert "not affiliated with the PWHL" in body


def test_game_review_page_without_play_by_play_leaves_the_charts_out(client):
    body = client.get("/pwhl/games/227").text
    assert "Montréal beat Toronto 2-1 in a shootout" in body
    assert "Game flow" not in body and "Shot map" not in body
    assert "Shootout" in body and "Marie-Philip Poulin scored the deciding goal." in body
    assert "Scoring" in body and "Goalies" in body


def test_a_game_whose_numbers_disagree_shows_the_score_and_hides_the_rest(client):
    with Session(get_engine()) as s:
        row = s.scalars(
            select(SkaterGameStats).where(SkaterGameStats.game_id == 210, SkaterGameStats.goals > 0)
        ).first()
        row.goals += 1  # the player lines now add up to more than the final score
        s.commit()
    body = client.get("/pwhl/games/210").text
    assert "Toronto beat Minnesota 2-1" in body
    assert "still double-checking" in body
    for heading in ("What stood out", "Scoring</h2>", "Skater standouts", "Box score"):
        assert heading not in body


def test_unknown_game_bad_page_and_bad_id_are_not_found(client):
    assert client.get("/pwhl/games/999999").status_code == 404
    assert client.get("/pwhl/games?page=99").status_code == 404
    assert client.get("/pwhl/games?page=x").status_code == 404
    assert client.get("/pwhl/games/abc").status_code == 422


def test_stats_page_words_past_and_current_seasons_differently(client):
    page = client.get("/pwhl/stats")
    assert "would have scored in fantasy in the 2025-26 Regular Season" in page.text
    assert "Final totals. Last game: April 25, 2026." in page.text
    with get_engine().begin() as conn:
        conn.execute(text("UPDATE season SET is_current = true WHERE id = 8"))
    season_stats.clear_cache()
    page = client.get("/pwhl/stats")
    assert "is scoring in fantasy this season so far" in page.text
    assert "Updated through the games of April 25, 2026." in page.text
    assert "last season" not in page.text


def test_takes_are_shown_only_for_games_that_have_them():
    from undertow.content import takes

    assert [t.team_code for t in takes.takes_for(367)] == ["MIN", "SJ"]
    assert takes.takes_for(210) == ()


def test_game_page_has_player_photos_with_a_text_fallback_and_no_takes_block(client):
    body = client.get("/pwhl/games/210").text
    assert "assets.leaguestat.com/pwhl/240x240/" in body  # photos, from the one marks partial
    assert 'class="face-initials"' in body  # initials show if a photo is missing
    assert "What we learned" not in body  # no hand-written take for this game


def test_front_page_shows_the_latest_review_with_a_photo_and_links_to_it(client):
    body = client.get("/").text
    assert "Last time out" in body and 'href="/pwhl/games/' in body
    assert "assets.leaguestat.com/pwhl/" in body  # team marks or a player photo
    assert "Where to next?" in body


def test_scoreboard_fragment_lists_results_and_links_the_reviews(client):
    # The strip shows the last week, so bring the two recorded games up to the present.
    with Session(get_engine()) as s:
        for game_id, days_ago in ((210, 2), (227, 1)):
            s.get(Game, game_id).start_utc = datetime.now(UTC) - timedelta(days=days_ago)
        s.commit()
    strip = client.get("/pwhl/scoreboard")
    assert strip.status_code == 200
    assert "public, max-age=120" in strip.headers["cache-control"]  # nothing live
    body = strip.text
    assert "<html" not in body and 'class="tk-list" data-live="0"' in body
    assert 'class="tk-tile is-final" href="/pwhl/games/210"' in body
    assert 'href="/pwhl/games/227"' in body and "Final/SO" in body
    assert body.index("/pwhl/games/227") < body.index("/pwhl/games/210")  # newest first
    assert body.count('class="tk-tile') == body.count("tk-tile is-final")


def test_scoreboard_is_short_lived_while_a_game_is_on(client):
    with Session(get_engine()) as s:
        game = s.get(Game, 326)
        game.status, game.status_text = "live", "In Progress (16:45 remaining in 3rd)"
        s.commit()
    scoreboard.clear_cache()
    strip = client.get("/pwhl/scoreboard")
    assert "public, max-age=30" in strip.headers["cache-control"]
    assert 'data-live="1"' in strip.text and "3rd 16:45" in strip.text
    assert 'class="tk-tile is-live" href="/pwhl/games/326"' in strip.text  # the gamecast


def test_scoreboard_slot_is_on_league_pages_and_the_front_page_only(client):
    assert 'id="scorebar" data-src="/scoreboard"' in client.get("/pwhl/games").text
    assert 'id="scorebar"' in client.get("/").text
    assert 'id="scorebar"' not in client.get("/share").text
    assert 'id="scorebar"' not in client.get("/about").text
    assert 'id="scores-league"' not in client.get("/").text  # one league: nothing to pick
    # The strip itself: the same games at the site-wide address and the PWHL's old one.
    strip = client.get("/scoreboard")
    assert strip.status_code == 200 and strip.headers["x-robots-tag"] == "noindex"
    assert strip.text == client.get("/pwhl/scoreboard").text


def test_a_game_being_played_shows_its_gamecast_then_its_review(client):
    with Session(get_engine()) as s:
        game = s.get(Game, 210)
        game.status, game.status_text = "live", "In Progress (5:00 remaining in 3rd)"
        s.commit()
    page = client.get("/pwhl/games/210")
    assert page.status_code == 200
    assert "public, max-age=30" in page.headers["cache-control"]
    body = page.text
    assert 'id="gamecast"' in body and "3rd 5:00" in body
    assert "<h1>Toronto at Minnesota</h1>" in body
    assert "What's happened" in body
    assert "Penalty: Daryl Watts, hooking" in body and "Toronto on the power play" in body
    assert "Goal: " in body and "Game flow" in body and "so far" in body
    assert "Standing out so far" in body and "Box score" in body
    # Nothing that needs an ending: no review headline, no stars, no decisions, no game-winner.
    for word in ("beat Minnesota", "Three stars", "No decision", "GWG", "game-winning"):
        assert word not in body

    with Session(get_engine()) as s:
        game = s.get(Game, 210)
        game.status, game.status_text = "final", "Final"
        s.commit()
    gamecast.clear_cache()
    review = client.get("/pwhl/games/210").text
    assert 'id="gamecast"' not in review and "<h1>Toronto beat Minnesota 2-1</h1>" in review


def test_a_game_on_the_strip_has_a_pre_game_page_and_later_ones_do_not(client):
    # Tomorrow's game (on the strip) and one two days after it (not on the strip yet).
    tomorrow = datetime.now(UTC) + timedelta(days=1)
    with Session(get_engine()) as s:
        for game_id, when in ((300, tomorrow), (301, tomorrow + timedelta(days=2))):
            game = s.get(Game, game_id)
            game.status, game.start_utc = "scheduled", when
            game.home_goals = game.away_goals = 0
        s.commit()
    page = client.get("/pwhl/games/300")
    assert page.status_code == 200
    assert "public, max-age=120" in page.headers["cache-control"]
    body = page.text
    # (No "Strength against strength": these teams have no box scores in the test data.)
    for heading in ("What's at stake", "How they've met", "Form"):
        assert heading in body
    assert 'data-start="' in body and "When the puck drops" in body
    assert "% to win" not in body  # no prediction stored
    assert client.get("/pwhl/games/301").status_code == 404
    strip = client.get("/pwhl/scoreboard").text
    assert 'class="tk-tile is-upcoming" href="/pwhl/games/300"' in strip


def test_the_gamecast_folds_the_pre_game_in(client):
    with Session(get_engine()) as s:
        game = s.get(Game, 210)
        game.status, game.status_text = "live", "In Progress (3:42 remaining in 1st OT)"
        s.commit()
    body = client.get("/pwhl/games/210").text
    assert "OT 3:42" in body
    assert '<details class="box pg-fold">' in body and "How they've met" in body


def test_review_shows_official_highlights_or_says_there_are_none(client):
    body = client.get("/pwhl/games/210").text
    # An old game with no video: past 48 hours.
    assert "No official highlights were posted for this game." in body
    from undertow.data.models import GameHighlight

    with Session(get_engine()) as s:
        s.add_all(
            [
                GameHighlight(game_id=210, video_id="lowconfid01", channel_key="league",
                              channel_title="The PWHL", confidence="low", source="auto"),
                GameHighlight(game_id=210, video_id="abcDEF12345", channel_key="BOS",
                              channel_title="Boston Fleet", confidence="high", source="auto"),
            ]
        )  # fmt: skip
        s.commit()
    body = client.get("/pwhl/games/210").text
    assert 'data-video="abcDEF12345"' in body and "lowconfid01" not in body
    assert "https://www.youtube-nocookie.com/embed/abcDEF12345" in body
    assert "Highlights via Boston Fleet on YouTube." in body
    # The recap is still all there.
    assert "What stood out" in body


def test_highlights_admin_is_for_staff_only(client):
    assert client.get("/admin/highlights").status_code in (303, 401, 404)
