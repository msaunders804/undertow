"""Storylines between the people in a game: former teams, teammates, colleges, national teams,
drafts, birthdays, homecomings and milestones."""

from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from undertow.content import connections as cx
from undertow.content.connections import Career, Context, Person, Stint
from undertow.content.game_facts import Team
from undertow.data.models import (
    Game,
    GoalieGameStats,
    Player,
    PlayerBio,
    ProTeam,
    RosterSpot,
    Season,
    SkaterGameStats,
)

MTL = Team(id=3, code="MTL", name="Montréal Victoire", city="Montréal")
SJ = Team(id=10, code="SJ", name="San Jose", city="San Jose")
VAN = Team(id=9, code="VAN", name="Vancouver Goldeneyes", city="Vancouver")
TOR = Team(id=6, code="TOR", name="Toronto Sceptres", city="Toronto")
TEAMS = {t.id: t for t in (MTL, SJ, VAN, TOR)}


def ctx(home=MTL, away=SJ, **kw) -> Context:
    values = dict(
        teams=TEAMS,
        current_label="2026-27",
        previous_label="2025-26",
        game_day=date(2026, 12, 9),
        home_id=home.id,
        away_id=away.id,
        arena_city=home.city,
    )
    values.update(kw)
    return Context(**values)


def person(pid, name, team, pos="F", **kw) -> Person:
    return Person(id=pid, name=name, last=name.split()[-1], position=pos, team_id=team.id, **kw)


# ---------------------------------------------------------------- former teams


def test_a_backup_goalie_facing_last_seasons_team():
    keeper = person(1, "Sandra Abstreiter", SJ, "G", stints=(Stint("2025-26", MTL.id, 6),))
    c = ctx(goalie_games={(MTL.id, "2025-26"): {1: 6, 2: 24, 3: 0}})
    found = cx.former_team(keeper, MTL, c)
    assert found.text == "Sandra Abstreiter was Montréal's backup goalie last season (6 games)."
    assert found.kind == "former_team" and found.player_ids == (1,)


def test_a_goalie_who_never_played_still_counts_from_the_roster():
    keeper = person(1, "Sandra Abstreiter", SJ, "G", stints=(Stint("2025-26", MTL.id, 0),))
    found = cx.former_team(keeper, MTL, ctx())
    assert found.text == (
        "Sandra Abstreiter was on Montréal's roster last season as a goalie, without playing "
        "a game."
    )


def test_first_game_against_a_former_team_since_leaving():
    skater = person(5, "Ann Player", SJ, stints=(Stint("2024-25", MTL.id, 30, 12),))
    found = cx.former_team(skater, MTL, ctx(games_against_since={(5, MTL.id): 0}))
    assert found.text == (
        "Ann Player played for Montréal in 2024-25 (30 games, 12 points). "
        "This is the first game against Montréal since."
    )
    played = cx.former_team(skater, MTL, ctx(games_against_since={(5, MTL.id): 0}, past=True))
    assert played.text.endswith("This was the first game against Montréal since.")
    seen = cx.former_team(skater, MTL, ctx(games_against_since={(5, MTL.id): 3}))
    assert "first game" not in seen.text


def test_several_seasons_with_a_former_team():
    stints = (Stint("2024", MTL.id, 20, 5), Stint("2024-25", MTL.id, 28, 9))
    found = cx.former_team(person(5, "Ann Player", SJ, stints=stints), MTL, ctx())
    assert found.text == (
        "Ann Player played 2 seasons for Montréal, most recently in 2024-25 (48 games, "
        "14 points in all)."
    )


def test_no_former_team_for_a_player_still_there_or_never_there():
    assert (
        cx.former_team(person(5, "A B", MTL, stints=(Stint("2025-26", MTL.id, 3),)), MTL, ctx())
        is None
    )
    assert (
        cx.former_team(person(5, "A B", SJ, stints=(Stint("2025-26", TOR.id, 3),)), MTL, ctx())
        is None
    )


def test_goalie_role_needs_a_clear_order():
    c = ctx(goalie_games={(MTL.id, "2025-26"): {1: 12, 2: 12}})
    assert cx.goalie_role(1, MTL.id, "2025-26", c) == ""
    c = ctx(goalie_games={(MTL.id, "2025-26"): {1: 20, 2: 9, 3: 1}})
    assert cx.goalie_role(1, MTL.id, "2025-26", c) == "starting goalie"
    assert cx.goalie_role(2, MTL.id, "2025-26", c) == "backup goalie"
    assert cx.goalie_role(3, MTL.id, "2025-26", c) == ""


# ---------------------------------------------------------------- from the bios


HARVEY = (
    "Played four seasons at the University of Wisconsin (2021-25), winning two NCAA titles.",
    "Born in Salem, New Hampshire.",
)
EDWARDS = (
    "Spent 2022-23 through 2024-25 with the Wisconsin Badgers, scoring 60 points as a junior "
    "in 2024-25.",
)


def test_college_teammates_when_the_years_overlap():
    a = person(20, "Caroline Harvey", VAN, "D", bio=HARVEY)
    b = person(21, "Laila Edwards", SJ, bio=EDWARDS)
    found = cx.college(a, b)
    assert found.kind == "college_teammates"
    assert found.text == (
        "Caroline Harvey and Laila Edwards were college teammates at Wisconsin (2022-25)."
    )


def test_same_school_years_apart_is_not_called_teammates():
    a = person(20, "Old Grad", VAN, bio=("Captained the University of Wisconsin in 2012-13.",))
    b = person(21, "New Grad", SJ, bio=("A senior at the University of Wisconsin in 2024-25.",))
    found = cx.college(a, b)
    assert found.kind == "college"
    assert found.text == "Old Grad and New Grad both played college hockey at Wisconsin."


def test_a_school_counts_only_in_a_line_about_college():
    assert cx.colleges(("Born in Ottawa, Ontario.", "Grew up a Gophers fan.")) == {}
    assert set(cx.colleges(("A freshman at Quinnipiac University in 2019-20.",))) == {"Quinnipiac"}
    # A shared nickname names no school.
    assert cx.colleges(("Played four college seasons with the Huskies.",)) == {}


def test_season_years():
    assert cx.season_years("in 2021-22") == {2021}
    assert cx.season_years("from 2019-2023") == {2019, 2020, 2021, 2022}
    assert cx.season_years("won the 2023 Frozen Four") == {2022}


def test_a_bio_that_names_a_player_on_the_other_side_is_quoted():
    line = "Served as co-captain at Quinnipiac in 2022-23, along with Lexie Adzija."
    a = person(30, "Zoe Boyd", VAN, "D", bio=(line,))
    b = person(31, "Lexie Adzija", SJ)
    found = cx.named(a, b, ctx(home=VAN))
    assert found.text == f"Zoe Boyd's league bio names Lexie Adzija, now with San Jose: “{line}”"
    assert found.source == "league bio"


def test_national_teammates_are_grouped_by_event():
    worlds = ("Won gold with Team Canada at the 2024 IIHF Women's World Championship.",)
    u18 = ("Represented Canada at the 2018 IIHF U-18 Women's World Championships.",)
    people = [
        person(40, "Ann One", MTL, bio=worlds, nationality="Canadian"),
        person(41, "Bea Two", SJ, bio=worlds),
        person(42, "Cat Three", SJ, bio=u18),
    ]
    found = cx.national(
        [p for p in people if p.team_id == MTL.id], [p for p in people if p.team_id == SJ.id], ctx()
    )
    assert [c.text for c in found] == [
        "Bea Two (San Jose) and Ann One (Montréal) were teammates for Canada at the 2024 "
        "World Championship."
    ]


def test_national_events_reads_the_kind_country_and_year():
    bio = (
        "Represented Canada at the 2018 IIHF U-18 Women's World Championships. Won bronze.",
        "Won Olympic gold with the United States at the 2026 Winter Olympics.",
        "Played for Canada at the 2023 U Sports Universiade.",
    )
    assert cx.national_events(bio, "Canadian") == {
        ("Canada", "u18", 2018),
        ("the United States", "olympics", 2026),
    }


def test_drafted_by_the_opponent():
    bio = ("Drafted by Ottawa in the 9th round (53rd overall) in the 2023 PWHL Draft.",)
    ott = Team(id=5, code="OTT", name="Ottawa Charge", city="Ottawa")
    assert cx.drafted(person(1, "Zoe Boyd", MTL, "D", bio=bio), ott) == ("2023", ", 53rd overall")
    assert cx.drafted(person(1, "Zoe Boyd", MTL, "D", bio=bio), SJ) is None


# ---------------------------------------------------------------- profile and records


def test_birthday():
    p = person(1, "Ann Player", SJ, birthdate=date(2000, 12, 9))
    assert cx.birthday(p, ctx()).text == "Ann Player turns 26 today."
    assert cx.birthday(p, ctx(past=True)).text == "Ann Player turned 26 that day."
    assert cx.birthday(p, ctx(game_day=date(2026, 12, 10))) is None


def test_homecoming_is_for_a_visitor_born_near_the_arena():
    born = "Laval, Québec, Canada"
    visitor = person(1, "Ann Player", SJ, birth_place=born)
    assert cx.homecoming(visitor, ctx()).text == (
        "Ann Player, born in Laval, Québec, plays a road game close to home."
    )
    assert cx.homecoming(person(2, "Home Player", MTL, birth_place=born), ctx()) is None
    assert cx.homecoming(person(3, "Far Away", SJ, birth_place="Laval, France"), ctx()) is None


def test_milestones():
    p = person(1, "Ann Player", SJ)
    assert cx.milestone(p, Career(games=80, goals=40, points=98), False).text == (
        "Ann Player is 2 points from 100 in the PWHL regular season."
    )
    assert cx.milestone(p, Career(games=80, goals=49, points=90), False).text == (
        "Ann Player has 49 regular-season goals; the next is the 50th."
    )
    assert cx.milestone(p, Career(games=99, goals=10, points=30), False).text == (
        "Ann Player has played 99 PWHL regular-season games; the next is the 100th."
    )
    assert cx.milestone(p, Career(games=80, goals=40, points=95), False) is None
    assert cx.milestone(p, Career(games=80, goals=40, points=98), True) is None
    keeper = person(2, "Kay Goalie", SJ, "G")
    assert cx.milestone(keeper, Career(games=60, wins=49), False).text == (
        "Kay Goalie has 49 regular-season wins; the next is the 50th."
    )


def test_former_teammates_on_a_third_team_keep_only_the_longest():
    shared = (Stint("2024-25", TOR.id, 20), Stint("2025-26", TOR.id, 20))
    a = person(1, "Ann One", SJ, stints=shared)
    b = person(2, "Bea Two", MTL, stints=shared)
    found = cx.teammates(a, b, ctx())
    assert (
        found.text
        == "Ann One and Bea Two were teammates in Toronto for 2 seasons, through 2025-26."
    )


def test_find_orders_and_folds_the_draft_into_the_former_team():
    bio = ("Drafted by Montréal in the 2nd round (10th overall) in the 2024 PWHL Draft.",)
    keeper = person(
        1, "Sandra Abstreiter", SJ, "G", bio=bio, stints=(Stint("2025-26", MTL.id, 6),),
        birthdate=date(1998, 12, 9),
    )  # fmt: skip
    found = cx.find([keeper], ctx(goalie_games={(MTL.id, "2025-26"): {1: 6, 2: 24}}))
    assert [c.kind for c in found] == ["birthday", "former_team"]
    assert found[1].text.endswith("Montréal drafted Sandra Abstreiter in 2024, 10th overall.")


def test_game_note():
    assert cx.game_note(True, (31, 33, "W")) == "In this game: 31 saves on 33 shots and the win."
    assert cx.game_note(False, (1, 1)) == "In this game: 1 goal and 1 assist."
    assert cx.game_note(False, (0, 0)) == ""


def test_labels():
    assert cx.season_label("2024-25 Regular Season") == "2024-25"
    assert cx.season_label("2024 Playoffs") == "2024"
    assert cx.is_preseason("2026-27 Pre-Season") and not cx.is_preseason("2025 Playoffs")


# ---------------------------------------------------------------- from the database


@pytest.fixture
def db():
    from undertow.data import get_engine

    engine = get_engine()
    with engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE roster_spot, player_bio, skater_game_stats, goalie_game_stats, game, "
                "player, pro_team, season RESTART IDENTITY CASCADE"
            )
        )
    cx.clear_cache()
    with Session(engine) as s:
        yield s
        s.rollback()


@pytest.mark.db
def test_build_finds_a_backup_goalie_facing_last_seasons_team(db):
    db.add_all(
        [
            Season(id=8, name="2025-26 Regular Season", source_id="8"),
            Season(id=11, name="2026-27 Regular Season", source_id="11", is_current=True),
            ProTeam(id=3, name="Montréal Victoire", code="MTL", city="Montréal", source_id="3"),
            ProTeam(id=10, name="San Jose", code="SJ", city="San Jose", source_id="10"),
        ]
    )
    db.flush()
    db.add_all(
        [
            Player(id=1, first_name="Sandra", last_name="Abstreiter", position="G",
                   pro_team_id=10, source_id="1"),
            Player(id=2, first_name="Ann", last_name="Starter", position="G", pro_team_id=3,
                   source_id="2"),
            Player(id=3, first_name="Ann", last_name="Skater", position="F", pro_team_id=3,
                   source_id="3", birthdate=date(2001, 12, 9)),
        ]
    )  # fmt: skip
    db.flush()
    start = datetime(2026, 12, 10, 0, 0, tzinfo=UTC)
    db.add_all(
        [
            RosterSpot(season_id=8, team_id=3, player_id=1, position="G"),
            RosterSpot(season_id=8, team_id=3, player_id=2, position="G"),
            RosterSpot(season_id=11, team_id=10, player_id=1, position="G"),
            RosterSpot(season_id=11, team_id=3, player_id=2, position="G"),
            RosterSpot(season_id=11, team_id=3, player_id=3, position="F"),
            PlayerBio(player_id=1, fetched_at=start, birth_place="Freising, Bavaria, Germany",
                      nationality="German", bio=""),
            Game(id=500, season_id=11, home_team_id=3, away_team_id=10, status="scheduled",
                 start_utc=start, source_id="500"),
        ]
    )  # fmt: skip
    # Last season: Starter played 3 games for Montréal, Abstreiter 1.
    for n in range(4):
        gid = 400 + n
        db.add(Game(id=gid, season_id=8, home_team_id=3, away_team_id=10, status="final",
                    start_utc=start - timedelta(days=300 - n), source_id=str(gid)))  # fmt: skip
        db.flush()
        db.add(GoalieGameStats(game_id=gid, player_id=1 if n == 0 else 2, team_id=3,
                               toi_seconds=3600, shots_against=30, saves=28))  # fmt: skip
        db.add(SkaterGameStats(game_id=gid, player_id=3, team_id=3, goals=1, assists=0))
    db.flush()
    found = cx.build(db, 500)
    texts = [c.text for c in found]
    assert "Sandra Abstreiter was Montréal's backup goalie last season (1 game)." in texts[1]
    assert texts[0] == "Ann Skater turns 25 today."


def test_playoffs_count_as_the_season_they_end():
    seasons = {
        1: Season(id=1, name="2024 Regular Season", is_playoff=False),
        2: Season(id=2, name="2024 Playoffs", is_playoff=True),
        5: Season(id=5, name="2024-25 Regular Season", is_playoff=False),
        6: Season(id=6, name="2025 Playoffs", is_playoff=True),
        8: Season(id=8, name="2025-26 Regular Season", is_playoff=False),
        9: Season(id=9, name="2026 Playoffs", is_playoff=True),
    }
    assert cx.labels_by_id(seasons) == {
        1: "2024",
        2: "2024",
        5: "2024-25",
        6: "2024-25",
        8: "2025-26",
        9: "2025-26",
    }


# ---------------------------------------------------------------- one line for many players


def test_players_who_left_the_same_team_in_the_same_season_are_one_line():
    last = (Stint("2025-26", MTL.id, 30, 10),)
    two_seasons = (Stint("2024-25", MTL.id, 28, 4), Stint("2025-26", MTL.id, 25, 3))
    people = [
        person(1, "Natálie Mlýnková", SJ, stints=last),
        person(2, "Kristin O'Neill", SJ, stints=two_seasons),
        person(3, "Sandra Abstreiter", SJ, "G", stints=(Stint("2025-26", MTL.id, 5),)),
        person(4, "Laura Kluge", SJ, stints=(Stint("2024-25", MTL.id, 13, 2),)),  # a year earlier
        person(5, "Bea Home", MTL),
    ]
    since = {(1, MTL.id): 0, (2, MTL.id): 0, (3, MTL.id): 0}
    found = [c for c in cx.find(people, ctx(games_against_since=since)) if c.kind == "former_team"]
    assert [c.text for c in found] == [
        "Sandra Abstreiter, Natálie Mlýnková and Kristin O'Neill all played for Montréal last "
        "season. This is their first game against Montréal since.",
        "Laura Kluge played for Montréal in 2024-25 (13 games, 2 points).",  # alone: full detail
    ]
    assert found[0].player_ids == (3, 1, 2)  # by last name


def test_a_group_says_with_not_played_for_when_one_never_got_into_a_game():
    people = [
        person(1, "Ann One", SJ, stints=(Stint("2025-26", MTL.id, 30, 10),)),
        person(2, "Bea Two", SJ, "G", stints=(Stint("2025-26", MTL.id, 0),)),
    ]
    (found,) = cx.find(people, ctx(past=True, games_against_since={(1, MTL.id): 0}))
    assert found.text == "Ann One and Bea Two were both with Montréal last season."


def test_former_players_on_each_side_are_separate_lines():
    people = [
        person(1, "Ann One", SJ, stints=(Stint("2025-26", MTL.id, 30, 10),)),
        person(2, "Bea Two", SJ, stints=(Stint("2025-26", MTL.id, 30, 10),)),
        person(3, "Cat Three", MTL, stints=(Stint("2025-26", SJ.id, 30, 10),)),
    ]
    texts = [c.text for c in cx.find(people, ctx())]
    assert texts[0] == "Ann One and Bea Two both played for Montréal last season."
    assert texts[1].startswith("Cat Three played for San Jose last season")


def test_a_college_is_one_line_however_many_players_went_there():
    def bio(years):
        return (f"Played college hockey at Ohio State ({years}).",)

    same_year = [
        person(1, "Madison Bizal", SJ, bio=bio("2021-22")),
        person(2, "Gabby Rosenthal", MTL, bio=bio("2021-22")),
        person(3, "Jenn Gardiner", MTL, bio=bio("2021-22")),
    ]
    (line,) = cx.find(same_year, ctx())
    assert line.text == (
        "Madison Bizal, Jenn Gardiner and Gabby Rosenthal were all college teammates at "
        "Ohio State (2021-22)."
    )
    assert line.source == "league bios" and len(line.player_ids) == 3
    # Different years: only said to be the same school, with "some of them together".
    mixed = same_year + [person(4, "Old Timer", MTL, bio=bio("2012-13"))]
    (line,) = cx.find(mixed, ctx())
    assert line.text == (
        "Madison Bizal, Jenn Gardiner, Gabby Rosenthal and Old Timer all played college "
        "hockey at Ohio State, some of them together."
    )
    never = [
        person(1, "Ann One", SJ, bio=bio("2021-22")),
        person(4, "Old Timer", MTL, bio=bio("2012-13")),
        person(5, "Eve Elder", MTL, bio=bio("2008-09")),
    ]
    (line,) = cx.find(never, ctx())
    assert line.text == "Eve Elder, Ann One and Old Timer all played college hockey at Ohio State."


def test_old_teammates_from_one_club_are_one_line():
    shared = (Stint("2025-26", TOR.id, 20),)
    people = [
        person(1, "Ann One", SJ, stints=shared),
        person(2, "Bea Two", MTL, stints=shared),
        person(3, "Cat Three", MTL, stints=shared),
    ]
    (line,) = cx.find(people, ctx())
    assert line.text == "Ann One, Cat Three and Bea Two were all teammates in Toronto last season."


def test_a_long_bio_line_is_quoted_only_where_it_names_the_player():
    long_line = (
        "Was the first player from her province to play in the league...Parents are Sean and "
        "Susan, who are both cardiologists...Has two brothers, Michael and Chris...Loves to "
        "fish and to cook for the whole team on the road...Grew up playing minor hockey with "
        "Emma Maltais...Volunteers with a youth reading programme every summer at home"
    )
    a = person(1, "Maggie Connors", SJ, bio=(long_line,))
    b = person(2, "Emma Maltais", MTL)
    found = cx.named(a, b, ctx())
    assert found.text == (
        "Maggie Connors's league bio names Emma Maltais, now with Montréal: "
        "“Grew up playing minor hockey with Emma Maltais”"
    )


def test_a_groups_note_names_each_player_who_did_something():
    names = {1: "Ann One", 2: "Bea Two", 3: "Cat Three"}
    people = {pid: person(pid, name, SJ) for pid, name in names.items()}
    notes = {1: "In this game: 1 goal.", 2: "", 3: "In this game: 30 saves on 32 shots."}
    group = cx.Connection("former_team", "…", (1, 2, 3), 10)
    assert cx.note_for(group, notes, people) == (
        "In this game: One 1 goal; Three 30 saves on 32 shots."
    )
    assert cx.note_for(cx.Connection("former_team", "…", (1,), 10), notes, people) == notes[1]
    # Two former players: the note still says whose line it is.
    pair = cx.Connection("former_team", "…", (3, 1), 10)
    assert cx.note_for(pair, notes, people) == (
        "In this game: Three 30 saves on 32 shots; One 1 goal."
    )
    assert cx.note_for(cx.Connection("college", "…", (1, 2), 25), notes, people) == notes[1]
    assert cx.note_for(cx.Connection("college", "…", (1, 2, 3), 25), notes, people) == ""
    assert cx.note_for(cx.Connection("national", "…", (1, 3), 35), notes, people) == ""


def test_only_the_two_strongest_college_lines_are_kept():
    def bio(school, years):
        return (f"Played college hockey at {school} ({years}).",)

    people = [
        person(1, "Ann One", SJ, bio=bio("Clarkson", "2012-13")),
        person(2, "Bea Two", MTL, bio=bio("Clarkson", "2019-20")),
        person(3, "Cat Three", SJ, bio=bio("Yale", "2012-13")),
        person(4, "Dee Four", MTL, bio=bio("Yale", "2019-20")),
        person(5, "Eve Five", MTL, bio=bio("Yale", "2020-21")),
        person(6, "Fay Six", SJ, bio=bio("Ohio State", "2021-22")),
        person(7, "Gia Seven", MTL, bio=bio("Ohio State", "2021-22")),
    ]
    texts = [c.text for c in cx.find(people, ctx())]
    assert texts == [
        "Fay Six and Gia Seven were college teammates at Ohio State (2021-22).",  # teammates first
        "Eve Five, Dee Four and Cat Three all played college hockey at Yale.",  # then the biggest
    ]
