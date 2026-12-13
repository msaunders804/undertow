"""The pre-game page: stakes, how the teams have met, form, players to watch, goalies."""

from datetime import date, timedelta

import pytest
from sqlalchemy import select

from undertow.content import pregame
from undertow.content.game_facts import Team
from undertow.content.pregame import FormGame, Meeting
from undertow.data.models import Game
from undertow.data.models.competition import PWHL_ID
from undertow.predict.standings import TeamLine

OTT = Team(id=1, code="OTT", name="Ottawa Charge", city="Ottawa")
HAM = Team(id=2, code="HAM", name="Hamilton", city="Hamilton")


def meeting(winner: Team, game_id: int = 1, playoff: bool = False) -> Meeting:
    home, away = (OTT, HAM) if game_id % 2 else (HAM, OTT)
    hg, ag = (3, 1) if winner is home else (1, 3)
    return Meeting(
        game_id, date(2026, 12, game_id), "x", playoff, away.id, home.id, away.code,
        home.code, ag, hg, "REG", True,
    )  # fmt: skip


def result(won: bool, kind: str = "REG") -> FormGame:
    return FormGame(
        1, date(2026, 12, 1), "HAM", True, 3 if won else 2, 2 if won else 3, kind, False
    )


def test_form_names_a_run_of_three_or_more_else_counts_wins():
    assert pregame.form_text([result(True)] * 3 + [result(False)] * 2) == "Won 3 straight."
    assert pregame.form_text([result(False)] * 4 + [result(True)]) == "Lost the last 4."
    mixed = [result(True), result(False), result(True), result(True), result(False)]
    assert pregame.form_text(mixed) == "3 wins in the last 5."
    assert pregame.form_text([]) == ""
    assert result(False, "OT").letter == "OTL" and result(False).letter == "L"


def test_point_streak_counts_back_from_the_newest_game():
    assert pregame.point_streak([2, 1, 1, 0, 3]) == 3
    assert pregame.point_streak([0, 4, 4]) == 0
    assert pregame.point_streak([]) == 0


def test_head_to_head_wording():
    assert pregame.head_to_head_text([], OTT, HAM, "season") == ""
    two_one = [meeting(OTT, 1), meeting(HAM, 2), meeting(OTT, 3)]
    assert pregame.head_to_head_text(two_one, OTT, HAM, "season") == (
        "Ottawa lead the season series 2-1."
    )
    assert pregame.head_to_head_text(two_one, OTT, HAM, "all") == (
        "All-time, Ottawa have won 2 of the 3 meetings."
    )
    level = [meeting(OTT, 1), meeting(HAM, 2)]
    assert pregame.head_to_head_text(level, HAM, OTT, "season") == (
        "The season series is level at 1-1."
    )


@pytest.mark.parametrize(
    ("winners", "text", "stakes"),
    [
        ([], "Game 1 of a best-of-5 series.", ""),
        ([OTT], "Game 2: Ottawa lead the best-of-5 series 1-0.", ""),
        ([OTT, HAM], "Game 3: the best-of-5 series is tied 1-1.", ""),
        (
            [OTT, OTT],
            "Game 3: Ottawa lead the best-of-5 series 2-0.",
            "A win sends Ottawa through. Lose, and Hamilton's season is over.",
        ),
        (
            [OTT, HAM, HAM, OTT],
            "Game 5: the best-of-5 series is tied 2-2.",
            "Game 5 decides it: the winner goes through and the loser goes home.",
        ),
    ],
)
def test_playoff_series_state(winners, text, stakes):
    series = pregame.series_state(
        [meeting(w, i + 1, playoff=True) for i, w in enumerate(winners)], OTT, HAM
    )
    assert (series.text, series.stakes) == (text, stakes)
    assert series.game_number == len(winners) + 1


def test_stakes_only_when_a_regulation_win_moves_the_team_up():
    teams = [1, 2, 3]
    # Team 3 has a big lead; Ottawa (1) trail Hamilton (2) by a point.
    results = [(3, 2, 4, 0, "REG"), (3, 1, 4, 0, "REG"), (2, 1, 2, 1, "OT"), (1, 3, 1, 2, "OT")]
    lift = pregame.stakes_text(OTT, HAM, teams, results, teams, "league", home=True)
    assert lift == "A win in regulation would lift Ottawa from 3rd to 2nd in the league."
    # Team 3 cannot be caught by one game.
    leader = Team(id=3, code="T3", name="Three", city="Three")
    assert pregame.stakes_text(leader, OTT, teams, results, teams, "league", home=True) == ""


def test_record_wording():
    line = TeamLine(gp=10, points=17, reg_wins=4, ot_wins=1, so_wins=0, ot_losses=2, reg_losses=3)
    assert pregame.record_text(OTT, line, 3, "East") == (
        "5 wins and 5 losses, 17 points from 10 games: 3rd in the East. "
        "2 losses came after regulation."
    )
    assert pregame.record_text(OTT, None, 0, "league") == "Ottawa have not played yet this season."


# ---------------------------------------------------------------- from the database


def _upcoming_rematch(session):
    """The first game after the shootout (227) between the same two teams, made upcoming,
    with every game from then on unplayed."""
    shootout = session.get(Game, 227)
    pair = {shootout.home_team_id, shootout.away_team_id}
    later = session.scalars(
        select(Game).where(Game.start_utc > shootout.start_utc).order_by(Game.start_utc)
    ).all()
    rematch = next(g for g in later if {g.home_team_id, g.away_team_id} == pair)
    for g in later:
        if g.start_utc >= rematch.start_utc:
            g.status, g.home_goals, g.away_goals, g.result_type = "scheduled", 0, 0, None
    session.flush()
    return shootout, rematch


@pytest.mark.db
def test_pregame_for_a_regular_season_rematch(loaded):
    shootout, rematch = _upcoming_rematch(loaded)
    pre = pregame.build(loaded, rematch.id)
    assert pre is not None and not pre.playoff and pre.series is None
    assert pre.last_meeting.game_id == 227 and pre.last_meeting.kind == "SO"
    assert pre.last_meeting_story  # the shootout's review has a top storyline
    assert [m.game_id for m in pre.season_series][-1] == 227
    assert pre.season_series_text.endswith(".") and pre.all_time_text
    for side in (pre.away_side, pre.home_side):
        assert side.record and len(side.form) == pregame.FORM_GAMES
        assert side.form[0].day >= side.form[-1].day  # newest first
        assert side.form_text
    # Box scores are stored for two games only, so the goalie notes come from those.
    shootout_teams = {shootout.home_team_id, shootout.away_team_id}
    assert any(pre.side(t).goalies for t in shootout_teams)
    assert pre.matchups and {m.label for m in pre.matchups}
    # No predictions stored: game-changers still come from team numbers, worded for both.
    found = pregame.changers(pre, None)
    assert found is None or found.level
    assert pregame.build(loaded, 227) is None  # a finished game has its review instead


@pytest.mark.db
def test_pregame_in_the_playoffs_tells_the_series(loaded):
    shootout = loaded.get(Game, 227)
    start = shootout.start_utc.replace(year=2026, month=5, day=1)
    home, away = shootout.home_team_id, shootout.away_team_id
    rows = [
        (9001, start, "final", 3, 1),  # home wins game 1
        (9002, start + timedelta(days=2), "final", 0, 2),  # away wins game 2
        (9003, start + timedelta(days=4), "scheduled", 0, 0),
    ]
    for game_id, when, status, hg, ag in rows:
        loaded.add(
            Game(
                id=game_id,
                competition_id=PWHL_ID,
                season_id=9,  # "2026 Playoffs" in the fixture seasons
                home_team_id=home,
                away_team_id=away,
                start_utc=when,
                status=status,
                home_goals=hg,
                away_goals=ag,
                result_type="REG" if status == "final" else None,
            )
        )
    loaded.flush()
    pre = pregame.build(loaded, 9003)
    assert pre.playoff and pre.season_name == "2026 Playoffs"
    assert pre.series.game_number == 3 and pre.series.wins == {home: 1, away: 1}
    assert pre.series.text == "Game 3: the best-of-5 series is tied 1-1."
    assert [m.game_id for m in pre.series.games] == [9001, 9002]
    # The regular season still gives records, and nothing about regular-season stakes.
    assert pre.home_side.record.startswith("Regular season: ")
    assert pre.home_side.stakes == "" and pre.away_side.stakes == ""
    assert pre.last_meeting.game_id == 9002 and pre.last_meeting.playoff
    assert pre.home_side.form[0].game_id == 9002 and pre.home_side.form[0].playoff
