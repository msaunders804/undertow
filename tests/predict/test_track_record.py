"""The track record: saved predictions against results. Pure sums, no database."""

from datetime import UTC, date, datetime, timedelta

from undertow.predict import track_record
from undertow.predict.track_record import Call, summarize

START = datetime(2026, 11, 28, 0, tzinfo=UTC)


def call(n, p_home, home_goals, away_goals, result="REG", day=None, p_ot=0.25):
    start = START + timedelta(days=n)
    return Call(
        game_id=n,
        start_utc=start,
        day=day or start.date(),
        home="Toronto",
        away="Boston",
        home_goals=home_goals,
        away_goals=away_goals,
        result_type=result,
        p_home_win=p_home,
        p_overtime=p_ot,
    )


def test_a_call_knows_its_favourite_and_what_we_gave_the_winner():
    home_fav = call(1, 0.62, 1, 3)
    assert (home_fav.favourite, home_fav.favourite_won, home_fav.winner) == (
        "Toronto", False, "Boston",
    )  # fmt: skip
    assert round(home_fav.p_winner, 2) == 0.38 and round(home_fav.p_favourite, 2) == 0.62
    away_fav = call(2, 0.44, 2, 3, "OT")
    assert (away_fav.favourite, away_fav.favourite_won, away_fav.went_long) == (
        "Boston",
        True,
        True,
    )
    assert round(away_fav.p_favourite, 2) == 0.56
    assert call(3, 0.5, 2, 1).favourite == "Toronto"  # an exact tie goes to the home team


def test_the_record_adds_up_favourites_home_teams_and_overtime():
    calls = [
        call(1, 0.62, 3, 1),  # home favourite won
        call(2, 0.44, 2, 3, "OT"),  # away favourite won
        call(3, 0.71, 1, 2, "SO"),  # home favourite lost
        call(4, 0.53, 4, 0),  # home favourite won
    ]
    r = summarize(calls, missing=2)
    assert (r.games, r.missing, r.overall.favourite_wins, r.home_wins) == (4, 2, 3, 2)
    assert r.overall.said_pct == 61 and r.overall.won_pct == 75  # (62 + 56 + 71 + 53) / 4
    assert (r.went_long, r.expected_long) == (2, 1.0)
    assert [c.game_id for c in r.calls] == [4, 3, 2, 1]  # newest first
    assert r.early and not r.overall.enough
    # Only the upset counts as a surprise: we gave the winner 29%.
    assert [(c.game_id, round(c.p_winner, 2)) for c in r.surprises] == [(3, 0.29)]


def test_groups_and_months_split_the_same_games():
    december = date(2026, 12, 2)
    calls = [call(n, 0.52, 2, 1) for n in range(12)]  # twelve slight home favourites, all won
    calls += [call(20 + n, 0.25, 1, 2, day=december) for n in range(3)]  # away at 75%, all won
    r = summarize(calls)
    assert [(g.label, g.games, g.enough) for g in r.groups] == [
        ("50 to 55%", 12, True), ("70% or more", 3, False),
    ]  # fmt: skip
    months = [(m.label, m.games, m.favourite_wins) for m in r.months]
    assert sum(games for _, games, _ in months) == 15 and months[-1][0] == "December 2026"
    assert sum(g.games for g in r.groups) == r.games
    assert r.surprises == ()  # every favourite won


def test_the_score_is_a_coin_flips_when_every_call_is_even_and_better_when_right():
    even = summarize([call(n, 0.5, 2, 1) for n in range(4)])
    assert round(even.score, 3) == 0.693 and not even.beats_coin_flip
    sure_and_right = summarize([call(n, 0.8, 2, 1) for n in range(4)])
    sure_and_wrong = summarize([call(n, 0.8, 1, 2) for n in range(4)])
    assert sure_and_right.score < even.score < sure_and_wrong.score
    assert sure_and_right.beats_coin_flip


def test_no_games_is_an_empty_record_not_an_error():
    r = summarize([], missing=3)
    assert (r.games, r.missing, r.score, r.groups, r.months) == (0, 3, 0.0, (), ())
    assert r.overall.won_pct == 0 and track_record.EARLY_GAMES > track_record.MIN_GROUP_GAMES
