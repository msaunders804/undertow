"""The score strip: games being played, the next day of games, then the last week's results."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from undertow.content import scoreboard
from undertow.content.game_review import eastern
from undertow.data.models import Game


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("In Progress (16:45 remaining in 3rd)", "3rd 16:45"),  # as seen on Dec 13, 2026
        ("In Progress (0:00 remaining in 2nd)", "End of 2nd"),
        ("In Progress (3:05 remaining in OT)", "OT 3:05"),
        ("In Progress (3:42 remaining in 1st OT)", "OT 3:42"),  # seen Dec 13, 2026
        ("In Progress (3:42 remaining in 1st Overtime)", "OT 3:42"),
        ("In Progress (12:10 remaining in 2nd OT)", "2OT 12:10"),
        ("In Progress (8:00 remaining in 2OT)", "2OT 8:00"),
        ("In Progress (0:00 remaining in 1st OT)", "End of OT"),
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
def test_results_go_back_a_week_newest_first_with_reviews_linked(loaded):
    shootout = loaded.get(Game, 227)
    now = shootout.start_utc + timedelta(days=1)
    board = scoreboard.build(loaded, now=now)
    week = loaded.scalars(
        select(Game.id)
        .where(
            Game.status == "final",
            Game.start_utc <= now,
            Game.start_utc >= now - timedelta(days=scoreboard.RESULT_DAYS),
        )
        .order_by(Game.start_utc.desc(), Game.id.desc())
    ).all()
    assert [t.game_id for t in board.tiles] == list(week) and 227 in week
    assert {t.state for t in board.tiles} == {"final"} and not board.live
    assert 210 not in week  # November: more than a week back

    by_id = {t.game_id: t for t in board.tiles}
    # Only games with a box score have a review to open.
    assert by_id[227].href == "/pwhl/games/227" and by_id[227].label == "Final/SO"
    assert sum(1 for t in board.tiles if t.href) == 1
    assert by_id[227].winner in (by_id[227].home.id, by_id[227].away.id)

    long_after = scoreboard.build(loaded, now=datetime(2026, 6, 1, tzinfo=UTC))
    assert long_after.tiles == []  # nothing in the last week: the strip hides itself


@pytest.mark.db
def test_a_live_game_shows_its_score_and_status_then_the_next_day_of_games(loaded):
    live = loaded.get(Game, 300)
    now = live.start_utc + timedelta(minutes=50)
    live.status, live.status_text = "live", "In Progress (4:12 remaining in 2nd)"
    live.home_goals, live.away_goals = 1, 0
    after = loaded.scalars(select(Game).where(Game.start_utc > live.start_utc)).all()
    for g in after:
        g.status, g.home_goals, g.away_goals = "scheduled", 0, 0
    loaded.flush()

    board = scoreboard.build(loaded, now=now)
    states = [t.state for t in board.tiles]
    assert states == sorted(states, key=["live", "upcoming", "final"].index)  # live on the left
    assert states[0] == "live"
    tile = next(t for t in board.tiles if t.state == "live")
    assert (tile.game_id, tile.label, tile.home_score, tile.away_score) == (300, "2nd 4:12", 1, 0)
    assert tile.href == "/pwhl/games/300" and tile.winner is None  # the gamecast
    assert board.live

    coming = [t for t in board.tiles if t.state == "upcoming"]
    soon = [g for g in after if g.start_utc <= now + timedelta(days=scoreboard.LOOKAHEAD_DAYS)]
    next_day = min(eastern(g.start_utc).date() for g in soon)
    expected = {g.id for g in soon if eastern(g.start_utc).date() == next_day}
    assert {t.game_id for t in coming} == expected and coming
    assert all(t.home_score is None and t.away_score is None for t in coming)
    assert all(t.href == f"/pwhl/games/{t.game_id}" for t in coming)  # their pre-game pages
    # Results: the week before, newest first, and nothing from after the live game.
    results = [t for t in board.tiles if t.state == "final"]
    starts = [loaded.get(Game, t.game_id).start_utc for t in results]
    assert results and starts == sorted(starts, reverse=True)
    assert all(now - timedelta(days=scoreboard.RESULT_DAYS) <= s <= now for s in starts)
    assert not {t.game_id for t in results} & {g.id for g in after}
