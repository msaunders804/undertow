"""LOVB: reading the schedule page, storing it, standings, pages, and how often we ask."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from lovb_fixture import ATL, ATX, HOU, LA, MAD, NEB, item, opening_week, page
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from undertow.content import league_standings, league_view, scoreboard
from undertow.data import get_engine
from undertow.data.scope import competition_id
from undertow.ingest import lovb as site
from undertow.leagues import lovb
from undertow.web import app as web_app

BEFORE = datetime(2026, 12, 10, 12, tzinfo=UTC)
FIVE = [(22, 25), (25, 20), (22, 25), (25, 22), (15, 9)]
SWEEP = [(25, 20), (26, 24), (25, 19)]


# ---- reading the page (pure) ----


def test_a_schedule_page_gives_every_real_match_and_skips_the_all_star_one():
    matches = site.parse_schedule(page(opening_week()), BEFORE)
    assert [m.source_id for m in matches] == ["first-serve", "161", "162", "170"]
    first = matches[0]
    assert (first.home_slug, first.away_slug) == (ATX[1], NEB[1])
    assert first.start_utc == datetime(2026, 12, 17, 1, tzinfo=UTC)
    assert (first.status, first.sets, first.label) == ("scheduled", (), "LOVB First Serve")
    assert (first.venue, first.city) == ("Berry Center", "Houston, TX")
    assert first.id_is_stable is False and matches[1].id_is_stable is True
    assert matches[1].venue == ""  # the site wrote "$undefined" for this venue


def test_a_result_makes_a_match_final_even_though_the_site_still_says_scheduled():
    html = page(opening_week(first_id="157", first_sets=FIVE, second_sets=SWEEP))
    first, second, third, _ = site.parse_schedule(html, datetime(2026, 12, 19, 2, tzinfo=UTC))
    assert (first.status, first.home_sets, first.away_sets) == ("final", 3, 2)
    assert first.sets == tuple(FIVE)
    assert (second.status, second.home_sets, second.away_sets, len(second.sets)) == (
        "final", 3, 0, 3,
    )  # fmt: skip
    assert third.status == "live"  # started two hours ago, no result yet


def test_a_match_part_way_through_is_not_given_a_score():
    two_sets = item("161", HOU, LA, "2026-12-19T01:00:00.000Z", [(25, 20), (20, 25)])
    (match,) = site.parse_schedule(page([two_sets]), datetime(2026, 12, 19, 2, tzinfo=UTC))
    assert (match.status, match.home_sets, match.away_sets, match.sets) == ("live", 0, 0, ())


def test_playoff_matches_are_marked_and_a_changed_page_fails_loudly():
    playoff = item("68", HOU, ATX, "2027-04-20T00:00:00.000Z", SWEEP, tag="LOVB Playoffs")
    (match,) = site.parse_schedule(page([playoff]), BEFORE)
    assert match.postseason is True
    with pytest.raises(site.LovbError):
        site.parse_schedule("<html><body>redesigned</body></html>", BEFORE)
    with pytest.raises(site.LovbError):
        site.parse_schedule(page([]).replace("games", "fixtures"), BEFORE)


# ---- standings (pure) ----


def result(home, away, sets):
    return league_standings.Result(
        home, away, sum(h > a for h, a in sets), sum(a > h for h, a in sets), tuple(sets)
    )


def test_standings_rank_by_share_of_matches_won_and_list_teams_yet_to_play():
    rows = league_standings.standings(
        [1, 2, 3, 4], [result(1, 2, SWEEP), result(1, 3, FIVE), result(2, 3, SWEEP)]
    )
    assert [(r.team_id, r.wins, r.losses, r.rank) for r in rows] == [
        (1, 2, 0, 1), (2, 1, 1, 2), (3, 0, 2, 3), (4, 0, 0, 4),
    ]  # fmt: skip
    assert (rows[0].sets_won, rows[0].sets_lost) == (6, 2)
    assert (rows[0].points_won, rows[0].points_lost) == (76 + 109, 63 + 101)


def test_teams_level_on_wins_are_split_by_the_match_between_them():
    # 1 and 2 both finish 1-1; 2 beat 1, so 2 is ahead even though 1 has the better set count.
    rows = league_standings.standings(
        [1, 2, 3], [result(2, 1, FIVE), result(1, 3, SWEEP), result(3, 2, SWEEP)]
    )
    assert [r.win_pct for r in rows] == [0.5, 0.5, 0.5]
    games = [result(2, 1, FIVE), result(1, 3, SWEEP), result(4, 2, SWEEP), result(4, 3, SWEEP)]
    two_way = league_standings.standings([1, 2, 3, 4], games)
    assert [r.team_id for r in two_way] == [4, 2, 1, 3]


# ---- storing and the pages ----


@pytest.fixture
def db():
    engine = get_engine()
    with engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE shot_event, penalty_event, skater_game_stats, goalie_game_stats, game, "
                "player, pro_team, season, raw_snapshot, job_run RESTART IDENTITY CASCADE"
            )
        )
    yield engine
    with engine.begin() as conn:
        conn.execute(text("TRUNCATE game, player, pro_team, season, raw_snapshot CASCADE"))
        conn.execute(text("DELETE FROM competition WHERE slug = 'lovb'"))


class FakeSite:
    def __init__(self, html):
        self.html, self.calls = html, 0

    def schedule_page(self, season):
        self.calls += 1
        return self.html


def counts(engine) -> tuple:
    with engine.connect() as conn:
        comp = conn.execute(text("SELECT id FROM competition WHERE slug = 'lovb'")).scalar()
        return tuple(
            conn.execute(
                text(f"SELECT count(*) FROM {table} WHERE competition_id = :c"), {"c": comp}
            ).scalar()
            for table in ("season", "pro_team", "game")
        )


@pytest.mark.db
def test_storing_twice_changes_nothing_and_a_placeholder_id_becomes_the_real_one(db):
    sf = sessionmaker(db)
    source = FakeSite(page(opening_week()))
    assert lovb.sync(sf, source, 2027, BEFORE) == "matches=4 final=0 teams=6"
    assert counts(db) == (1, 6, 4)
    lovb.sync(sf, source, 2027, BEFORE)
    assert counts(db) == (1, 6, 4)

    # Opening night: the first match now has its real id and a result.
    source.html = page(opening_week(first_id="157", first_sets=FIVE))
    after = datetime(2026, 12, 17, 4, tzinfo=UTC)
    assert lovb.sync(sf, source, 2027, after) == "matches=4 final=1 teams=6"
    assert counts(db) == (1, 6, 4)  # the same four matches, not five
    with Session(db) as s:
        row = s.execute(
            text(
                "SELECT g.id, g.source_id, g.status, g.home_goals, g.away_goals, g.final_at, "
                "h.code AS home, a.code AS away, g.competition_id "
                "FROM game g JOIN pro_team h ON h.id = g.home_team_id "
                "JOIN pro_team a ON a.id = g.away_team_id WHERE g.source_id = '157'"
            )
        ).one()
        assert (row.status, row.home_goals, row.away_goals) == ("final", 3, 2)
        assert (row.home, row.away, row.final_at) == ("ATX", "NEB", after)
        assert row.id >= 10_000_000 and row.competition_id == competition_id(s, "lovb")
        sets = s.execute(
            text(
                "SELECT home_points, away_points FROM game_segment "
                "WHERE game_id = :g ORDER BY number"
            ),
            {"g": row.id},
        ).all()
        assert [tuple(r) for r in sets] == FIVE
        assert (
            s.execute(text("SELECT count(*) FROM raw_snapshot WHERE source = 'lovb'")).scalar() == 2
        )
        assert s.execute(text("SELECT count(*) FROM game WHERE competition_id = 1")).scalar() == 0


@pytest.mark.db
def test_results_are_asked_for_only_while_one_is_awaited(db):
    sf = sessionmaker(db)
    source = FakeSite(page(opening_week()))
    lovb.sync(sf, source, 2027, BEFORE)
    start = datetime(2026, 12, 17, 1, tzinfo=UTC)  # the first match
    source.calls = 0
    for when, asked in (
        (start - timedelta(hours=3), False),  # not started
        (start + timedelta(minutes=60), False),  # still being played
        (start + timedelta(minutes=95), True),  # could be over
        (start + timedelta(hours=5), True),
        (start + timedelta(hours=6), False),  # we stop asking; the morning read catches it
    ):
        before = source.calls
        lovb.check_results(sf, source, 2027, when)
        assert (source.calls > before) is asked, when

    # Once the result is in, nothing more is asked that night.
    source.html = page(opening_week(first_id="157", first_sets=FIVE))
    lovb.check_results(sf, source, 2027, start + timedelta(hours=2))
    calls = source.calls
    assert lovb.check_results(sf, source, 2027, start + timedelta(hours=3)) == "nothing due"
    assert source.calls == calls


@pytest.mark.db
def test_the_league_pages_show_matches_standings_and_teams(db, monkeypatch):
    sf = sessionmaker(db)
    html = page(opening_week(first_id="157", first_sets=FIVE, second_sets=SWEEP))
    lovb.sync(sf, FakeSite(html), 2027, datetime(2026, 12, 20, tzinfo=UTC))

    with Session(db) as s:
        data = league_view.load(s, competition_id(s, "lovb"), "America/New_York")
    assert data.season_name == "2026-27" and len(data.matches) == 4
    first = data.match(next(m.id for m in data.matches if m.home.code == "ATX"))
    assert first.headline == "Austin beat Nebraska 3-2"
    assert (str(first.day), first.time) == ("2026-12-16", "8:00 PM ET")  # an Eastern evening
    west = data.standings()["West"]
    assert [(r.team.code, r.row.wins, r.row.losses) for r in west] == [
        ("HOU", 1, 0), ("ATX", 1, 0), ("LA", 0, 1),
    ]  # fmt: skip

    monkeypatch.setenv("LEAGUES", "pwhl,lovb")
    from undertow.config import get_settings

    get_settings.cache_clear()
    try:
        client = TestClient(web_app.create_app(), follow_redirects=False)
        assert client.get("/lovb").headers["location"] == "/lovb/games"
        games = client.get("/lovb/games")
        assert games.status_code == 200 and "Austin beat Nebraska 3-2" in games.text
        assert "(22-25, 25-20, 22-25, 25-22, 15-9)" in games.text
        assert (
            'data-menu="volleyball"' in games.text
            and ">Volleyball<svg" in games.text
            and '<p class="nav-group is-current" data-group="lovb">LOVB</p>' in games.text
            and 'data-menu="pwhl"' in games.text
            and 'data-group="pwhl"' not in games.text
            and "New PWHL record" not in games.text
        )
        assert (
            '<a class="nav-item is-current" href="/lovb/games" aria-current="page">' in games.text
        )
        assert "the PWHL, LOVB or any of their teams" not in games.text
        assert "sponsored by PWHL or LOVB, or any of their teams" in games.text
        match = client.get(f"/lovb/games/{first.id}")
        assert match.status_code == 200 and "Set by set" in match.text
        assert "best of five sets" in match.text
        standings = client.get("/lovb/standings")
        assert standings.status_code == 200 and "Western Conference" in standings.text
        assert client.get("/lovb/teams").status_code == 200
        team = client.get("/lovb/teams/atx")
        assert team.status_code == 200 and "1 win and 0 losses" in team.text
        assert "<img" not in match.text.split("<main")[1].split("</main>")[0]  # no league marks
        assert client.get("/lovb/teams/zzz").status_code == 404
        assert client.get("/lovb/games/1").status_code == 404
        home = client.get("/")
        assert (
            "Also on Undertow" in home.text and "Latest: Houston beat Los Angeles 3-0." in home.text
        )
        # Hockey is untouched by a second league being on.
        assert client.get("/pwhl/games").status_code == 200
    finally:
        monkeypatch.delenv("LEAGUES")
        get_settings.cache_clear()
        web_app.create_app()


@pytest.mark.db
def test_the_score_strip_shows_a_league_read_from_a_schedule(db):
    sf = sessionmaker(db)
    html = page(opening_week(first_id="157", first_sets=FIVE))
    lovb.sync(sf, FakeSite(html), 2027, datetime(2026, 12, 17, 6, tzinfo=UTC))
    # Friday evening: Atlanta-Madison started an hour ago, Houston-LA is an hour off.
    now = datetime(2026, 12, 19, 0, 30, tzinfo=UTC)
    with Session(db) as s:
        board = scoreboard.build_league(s, "lovb", "LOVB", now)
    seen = [(t.state, t.away.code, t.home.code, t.label) for t in board.tiles]
    assert seen == [
        ("live", "MAD", "ATL", "Under way"),
        ("upcoming", "LA", "HOU", "8:00 PM ET"),  # the next day of matches only, not Dec 26
        ("final", "NEB", "ATX", "Final"),
    ]
    live, _, final = board.tiles
    assert (live.away_score, live.home_score) == (None, None)  # no score until it ends
    assert (final.away_score, final.home_score, final.winner) == (2, 3, final.home.id)
    assert final.href == f"/lovb/games/{final.game_id}" and final.league_name == "LOVB"
    assert board.live
    # Four hours after its start, a match with no result stops being called under way.
    with Session(db) as s:
        late = scoreboard.build_league(s, "lovb", "LOVB", now + timedelta(hours=5))
    assert "live" not in {t.state for t in late.tiles}
    with Session(db) as s:
        assert scoreboard.build_league(s, "nope", "Nope", now).tiles == []


def test_leagues_together_go_live_then_next_by_time_then_newest_result():
    def tile(game_id, state, hours, league):
        team = scoreboard.Team(id=game_id, code="AAA", name="A", city="A")
        return scoreboard.Tile(
            game_id=game_id, state=state, away=team, home=team, away_score=None,
            home_score=None, label="", href=None, league=league,
            start_utc=datetime(2026, 12, 16, tzinfo=UTC) + timedelta(hours=hours),
        )  # fmt: skip

    hockey = scoreboard.Scoreboard(
        [
            tile(1, "upcoming", 30, "pwhl"),
            tile(2, "final", -40, "pwhl"),
            tile(3, "final", -90, "pwhl"),
        ]
    )
    volley = scoreboard.Scoreboard(
        [
            tile(4, "live", -1, "lovb"),
            tile(5, "upcoming", 20, "lovb"),
            tile(6, "final", -60, "lovb"),
        ]
    )
    together = scoreboard.combined([hockey, volley])
    assert [t.game_id for t in together.tiles] == [4, 5, 1, 2, 6, 3]


@pytest.mark.db
def test_the_strip_has_a_league_picker_once_two_leagues_are_on(db, monkeypatch):
    sf = sessionmaker(db)
    recent = datetime.now(UTC) - timedelta(days=1)
    stamp = recent.strftime("%Y-%m-%dT%H:%M:%S.000Z")
    lovb.sync(sf, FakeSite(page([item("157", ATX, NEB, stamp, FIVE)])), 2027, datetime.now(UTC))
    scoreboard.clear_cache()
    from undertow.config import get_settings

    # One league: no picker, and tiles do not name the league.
    client = TestClient(web_app.create_app(), follow_redirects=False)
    alone = client.get("/pwhl/games").text
    assert 'id="scorebar" data-src="/scoreboard"' in alone and 'id="scores-league"' not in alone
    assert "tk-league" not in client.get("/scoreboard").text
    assert "/lovb/games/" not in client.get("/scoreboard?league=lovb").text  # switched off

    monkeypatch.setenv("LEAGUES", "pwhl,lovb")
    get_settings.cache_clear()
    try:
        client = TestClient(web_app.create_app(), follow_redirects=False)
        for address in ("/", "/pwhl/games", "/lovb/games"):
            html = client.get(address).text
            assert '<select id="scores-league"' in html, address
            assert '<option value="all">All leagues</option>' in html
            assert '<option value="pwhl">PWHL</option>' in html
            assert '<option value="lovb">LOVB</option>' in html
        assert 'id="scorebar"' not in client.get("/about").text
        everything = client.get("/scoreboard")
        assert everything.status_code == 200 and "<html" not in everything.text
        assert '<span class="tk-league">LOVB</span>Final' in everything.text
        assert 'aria-label="LOVB: Nebraska 2, Austin 3, Final: game review"' in everything.text
        assert "<img" not in everything.text  # no league marks for LOVB
        assert client.get("/scoreboard?league=all").text == everything.text
        assert client.get("/scoreboard?league=zzz").text == everything.text  # an old saved choice
        only = client.get("/scoreboard?league=lovb").text
        assert "/lovb/games/" in only and "tk-league" not in only
        hockey = client.get("/scoreboard?league=PWHL").text
        assert "/lovb/games/" not in hockey and "tk-league" not in hockey
    finally:
        monkeypatch.delenv("LEAGUES")
        get_settings.cache_clear()
        scoreboard.clear_cache()
        web_app.create_app()


def test_the_job_schedule_is_light():
    from undertow.worker.main import build_scheduler

    jobs = {j.id: j for j in build_scheduler(groups=["lovb"]).get_jobs()}
    assert set(jobs) == {"lovb_schedule", "lovb_results", "lovb_history"}
    assert jobs["lovb_history"].trigger.__class__.__name__ == "DateTrigger"  # once per start
    assert jobs["lovb_results"].trigger.interval == timedelta(minutes=20)
    assert lovb.team_in("new-team", "Tulsa").code == "TUL"
    assert lovb.season_name(2027) == "2026-27"
    assert {ATL[1], MAD[1], LA[1]} <= set(lovb.TEAMS)


class SeasonSite:
    """A site with one page per season, counting what is asked for."""

    def __init__(self, pages):
        self.pages, self.asked = pages, []

    def schedule_page(self, season):
        self.asked.append(season)
        return self.pages[season]


@pytest.mark.db
def test_earlier_seasons_are_loaded_once_and_never_become_the_current_one(db):
    sf = sessionmaker(db)
    last = [
        item("90", ATX, NEB, "2026-01-10T01:00:00.000Z", FIVE),
        item("91", HOU, ATL, "2026-04-10T01:00:00.000Z", FIVE, tag="LOVB Finals"),  # 2025's name
    ]
    source = SeasonSite({2027: page(opening_week()), 2026: page(last)})
    lovb.sync(sf, source, 2027, BEFORE)
    source.asked.clear()

    assert lovb.fill_history(sf, source, [2026], BEFORE).startswith("2026: matches=2 final=2")
    assert lovb.fill_history(sf, source, [2026], BEFORE) == "nothing to load"
    assert source.asked == [2026]  # one request, the first time only

    with Session(db) as s:
        seasons = s.execute(
            text(
                "SELECT s.name, s.is_current, s.is_playoff, count(g.id) FROM season s "
                "JOIN competition c ON c.id = s.competition_id AND c.slug = 'lovb' "
                "LEFT JOIN game g ON g.season_id = s.id GROUP BY 1, 2, 3 ORDER BY 1"
            )
        ).all()
        assert [tuple(r) for r in seasons] == [
            ("2025-26", False, False, 1),
            ("2025-26 Playoffs", False, True, 1),
            ("2026-27", True, False, 4),
        ]
        # The pages still show this season, not the one just loaded.
        comp = competition_id(s, "lovb")
        assert league_view.load(s, comp, "America/New_York").season_name == "2026-27"


def test_past_seasons_come_from_the_setting_and_never_include_the_current_one():
    class S:
        lovb_season = 2027
        lovb_past_seasons = "2026, 2025,2027,,x"

    assert lovb.past_seasons(S) == [2025, 2026]
    S.lovb_past_seasons = ""
    assert lovb.past_seasons(S) == []
