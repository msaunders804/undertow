"""The score strip: the season's results, the game being played, and the next day of games."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from undertow.content import scoreboard
from undertow.content.game_review import eastern
from undertow.data.models import Game


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("2nd Period", "2nd Period"),
        ("  Intermission ", "Intermission"),
        ("7:00 pm EST", "Live"),
        ("", "Live"),
        ("Not Started", "Live"),
        ("Final", "Live"),  # the poll has not caught up: never call a live game final
    ],
)
def test_live_label_uses_the_feed_status_only_when_it_says_where_the_game_is(text, shown):
    assert scoreboard.live_label(text) == shown


def test_upcoming_label_names_the_day_unless_it_is_today():
    now = datetime(2026, 12, 12, 15, 0, tzinfo=UTC)  # Saturday, 10:00 Eastern
    assert scoreboard.upcoming_label(datetime(2026, 12, 13, 0, 0, tzinfo=UTC), now) == "7:00 PM ET"
    assert (
        scoreboard.upcoming_label(datetime(2026, 12, 14, 0, 0, tzinfo=UTC), now) == "Sun 7:00 PM ET"
    )


@pytest.mark.db
def test_after_the_season_every_result_is_shown_oldest_first_with_reviews_linked(loaded):
    board = scoreboard.build(loaded, now=datetime(2026, 6, 1, tzinfo=UTC))
    finals = loaded.scalars(
        select(Game.id).where(Game.status == "final").order_by(Game.start_utc, Game.id)
    ).all()
    assert [t.game_id for t in board.tiles] == list(finals)
    assert {t.state for t in board.tiles} == {"final"}
    assert not board.live and board.focus == len(board.tiles) - 1  # opens on the latest result

    by_id = {t.game_id: t for t in board.tiles}
    # Only games with a box score have a review to open.
    assert by_id[210].href == "/pwhl/games/210" and by_id[227].href == "/pwhl/games/227"
    assert sum(1 for t in board.tiles if t.href) == 2
    assert by_id[227].label == "Final/SO" and by_id[210].label == "Final"
    toronto_won = by_id[210]
    assert toronto_won.winner in (toronto_won.home.id, toronto_won.away.id)
    assert {toronto_won.away_score, toronto_won.home_score} == {1, 2}


@pytest.mark.db
def test_a_live_game_shows_its_score_and_status_then_the_next_day_of_games(loaded):
    live = loaded.get(Game, 300)
    now = live.start_utc + timedelta(minutes=50)
    live.status, live.status_text = "live", "2nd Period"
    live.home_goals, live.away_goals = 1, 0
    after = loaded.scalars(select(Game).where(Game.start_utc > live.start_utc)).all()
    for g in after:
        g.status, g.home_goals, g.away_goals = "scheduled", 0, 0
    loaded.flush()

    board = scoreboard.build(loaded, now=now)
    states = [t.state for t in board.tiles]
    assert states == sorted(states, key=["final", "live", "upcoming"].index)
    tile = next(t for t in board.tiles if t.state == "live")
    assert (tile.game_id, tile.label, tile.home_score, tile.away_score) == (300, "2nd Period", 1, 0)
    assert tile.href is None and tile.winner is None
    assert board.live and board.tiles[board.focus] is tile

    coming = [t for t in board.tiles if t.state == "upcoming"]
    soon = [g for g in after if g.start_utc <= now + timedelta(days=scoreboard.LOOKAHEAD_DAYS)]
    next_day = min(eastern(g.start_utc).date() for g in soon)
    expected = {g.id for g in soon if eastern(g.start_utc).date() == next_day}
    assert {t.game_id for t in coming} == expected and coming
    assert all(t.home_score is None and t.away_score is None for t in coming)
    # Nothing from after the live game counts as a result.
    assert not {t.game_id for t in board.tiles if t.state == "final"} & {g.id for g in after}
