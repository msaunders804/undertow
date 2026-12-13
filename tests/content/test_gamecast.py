"""The gamecast: a game as it is being played, from the same facts as the Game in Review."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from undertow.content import gamecast, review_charts
from undertow.content.game_facts import elapsed_from_status, load_facts, parse_summary
from undertow.content.game_review import get_review
from undertow.content.review_checks import check
from undertow.data.models import Game

FIXTURES = Path(__file__).parent.parent / "fixtures" / "hockeytech"


@pytest.mark.parametrize(
    ("text", "overtime", "elapsed"),
    [
        ("In Progress (16:45 remaining in 3rd)", 300, 2 * 1200 + 195),
        ("In Progress (0:00 remaining in 2nd)", 300, 2 * 1200),
        ("In Progress (20:00 remaining in 1st)", 300, 0),
        ("In Progress (3:00 remaining in OT)", 300, 3 * 1200 + 120),
        ("In Progress (15:00 remaining in OT)", 1200, 3 * 1200 + 300),  # playoff overtime
        ("In Progress (10:00 remaining in 2OT)", 1200, 4 * 1200 + 600),
        ("In Progress (3:42 remaining in 1st OT)", 300, 3 * 1200 + 78),  # seen Dec 13, 2026
        ("In Progress (5:00 remaining in 2nd OT)", 1200, 4 * 1200 + 900),
        ("In Progress", 300, None),
        ("", 300, None),
    ],
)
def test_elapsed_time_comes_from_the_live_status(text, overtime, elapsed):
    assert elapsed_from_status(text, overtime) == elapsed


def test_penalties_are_read_from_the_box_score():
    payload = json.loads(
        (FIXTURES / "gamesummary_210_reg.json").read_text(encoding="utf-8").strip()[1:-1]
    )
    summary = parse_summary(payload, home_id=2, away_id=6)
    assert len(summary.penalties) == 6
    first = summary.penalties[0]
    assert (first.period, first.time, first.team_id) == (1, "15:49", 6)
    assert (first.player, first.infraction, first.minutes, first.power_play) == (
        "Daryl Watts",
        "Hooking",
        2,
        False,
    )
    assert summary.penalties[1].power_play  # Knoll's hooking call gave Toronto a power play


def _make_live(session, status_text="In Progress (5:00 remaining in 3rd)"):
    game = session.get(Game, 210)
    game.status, game.status_text = "live", status_text
    session.flush()


@pytest.mark.db
def test_a_live_game_has_facts_and_a_gamecast_but_no_review_yet(loaded):
    assert load_facts(loaded, 210, live=True) is None  # final: the review's, not the gamecast's
    _make_live(loaded)
    assert get_review(loaded, 210) is None
    facts = load_facts(loaded, 210, live=True)
    assert facts.live and facts.result_type == "" and facts.elapsed_seconds == 3300
    assert facts.records == ()  # the record book counts finished games only

    cast = gamecast.build(facts)
    assert cast.clock == "3rd 5:00" and not cast.problems
    assert [name for name, _ in cast.periods] == ["3rd period", "2nd period", "1st period"]
    third = cast.periods[0][1]
    assert [m.seconds for m in third] == sorted((m.seconds for m in third), reverse=True)
    kinds = {m.kind for _, moments in cast.periods for m in moments}
    assert kinds == {"goal", "penalty"}
    goals = [m.goal for _, ms in cast.periods for m in ms if m.goal]
    assert len(goals) == 3 and goals[0].away_score + goals[0].home_score == 3  # newest first
    assert cast.flow is not None and "so far" in cast.flow.summary
    assert cast.team_stats and cast.goalies and cast.box and cast.standouts
    assert cast.leader is not None


@pytest.mark.db
def test_live_checks_wait_for_an_ending(loaded):
    _make_live(loaded)
    facts = load_facts(loaded, 210, live=True)
    # No game-winner flagged yet: fine while live, a problem once final.
    unflagged = replace(
        facts.summary, goals=[replace(g, game_winner=False) for g in facts.summary.goals]
    )
    assert check(replace(facts, summary=unflagged)).ok("scoring")
    final = replace(facts, summary=unflagged, live=False, result_type="REG")
    assert not check(final).ok("scoring")
    # Play-by-play a few shots off the box score (they are fetched a moment apart) still draws
    # while live; a finished game allows one shot of difference, not three.
    drop = [s for s in facts.shots if s.on_goal and s.team_id == facts.home.id][-3:]
    behind = replace(facts, shots=[s for s in facts.shots if s not in drop])
    assert check(behind).ok("flow")
    assert not check(replace(behind, live=False, result_type="REG")).ok("flow")


@pytest.mark.db
def test_live_charts_stop_at_the_clock(loaded):
    _make_live(loaded, "In Progress (15:00 remaining in 2nd)")
    facts = load_facts(loaded, 210, live=True)
    # Only what had happened by then, as the live play-by-play would have it.
    early = replace(facts, shots=[s for s in facts.shots if s.game_seconds <= 1500])
    flow = review_charts.flow_chart(early)
    assert flow is not None
    axis_end = flow.plot_right
    assert all(line.end_x < axis_end for line in flow.lines)  # the lines stop at "now"
    assert [t.label for t in flow.period_labels] == ["1st", "2nd", "3rd"]  # the axis is a game
