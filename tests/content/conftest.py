from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from undertow.content import game_review
from undertow.data import get_engine
from undertow.ingest import sync
from undertow.ingest.feed import FixtureFeed

FIXTURES = Path(__file__).parent.parent / "fixtures" / "hockeytech"

TABLES = (
    "shot_event, penalty_event, skater_game_stats, goalie_game_stats, game, player, "
    "pro_team, season, raw_snapshot, job_run, roster_spot, player_bio"
)


@pytest.fixture(autouse=True)
def fresh_review_cache():
    game_review.clear_cache()
    yield
    game_review.clear_cache()


@pytest.fixture
def feed() -> FixtureFeed:
    return FixtureFeed(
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


@pytest.fixture
def loaded(feed):
    """A database holding the 2025-26 schedule, with game 210 (regulation, with play-by-play)
    and game 227 (shootout, box score only) stored the way the worker stores them."""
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
    with Session(engine) as s:
        yield s
        s.rollback()
