# ruff: noqa: E501  (real titles read best one per line)
"""Official highlight videos: reading YouTube titles and matching them to games. The titles are
real ones from the league's and teams' channels (December 2026), plus edge cases."""

from datetime import UTC, date, datetime, timedelta

import pytest

from undertow.content import highlights as hl

TEAMS = [
    hl.TeamName(1, "BOS", "Boston Fleet", "Boston", "Fleet"),
    hl.TeamName(2, "MIN", "Minnesota Frost", "Minnesota", "Frost"),
    hl.TeamName(3, "MTL", "Montréal Victoire", "Montréal", "Victoire"),
    hl.TeamName(4, "NY", "New York Sirens", "New York", "Sirens"),
    hl.TeamName(5, "OTT", "Ottawa Charge", "Ottawa", "Charge"),
    hl.TeamName(6, "TOR", "Toronto Sceptres", "Toronto", "Sceptres"),
    hl.TeamName(8, "SEA", "Seattle Torrent", "Seattle", "Torrent"),
    hl.TeamName(9, "VAN", "Vancouver Goldeneyes", "Vancouver", "Goldeneyes"),
    # The feed may still carry the expansion teams' placeholder names; the aliases add the brands.
    hl.TeamName(10, "DET", "PWHL Detroit", "Detroit", "PWHL"),
    hl.TeamName(11, "HAM", "PWHL Hamilton", "Hamilton", "PWHL"),
    hl.TeamName(12, "VGS", "PWHL Las Vegas", "Las Vegas", "PWHL"),
    hl.TeamName(13, "SJ", "PWHL San Jose", "San Jose", "PWHL"),
]
INDEX = hl.team_index(TEAMS)
CODE = {t.id: t.code for t in TEAMS}
POSTED = datetime(2026, 12, 13, 4, 0, tzinfo=UTC)


def read(title: str, posted: datetime = POSTED) -> tuple[set[str], date | None, bool]:
    p = hl.parse_title(title, INDEX, posted)
    return {CODE[i] for i in p.team_ids}, p.date, p.highlight


# ---------------------------------------------------------------- titles, channel by channel


@pytest.mark.parametrize(
    ("title", "teams", "day"),
    [
        # The PWHL (league channel): no "Highlights" in the title.
        ("PWHL: Boston Fleet at Toronto Sceptres | December 12, 2026", {"BOS", "TOR"}, date(2026, 12, 12)),
        ("PWHL: San Jose Sea Lions at Montréal Victoire | December 12, 2026", {"SJ", "MTL"}, date(2026, 12, 12)),
        ("PWHL: Minnesota Frost at Vegas Vanguards | December 10, 2026", {"MIN", "VGS"}, date(2026, 12, 10)),
        ("PWHL: Hamilton Havoc at Toronto Sceptres | December 8, 2026", {"HAM", "TOR"}, date(2026, 12, 8)),
        # Boston Fleet
        ("PWHL Highlights | Boston Fleet vs. Toronto Sceptres | Dec. 12, 2026", {"BOS", "TOR"}, date(2026, 12, 12)),
        # Detroit: teams and date only.
        ("New York Sirens at Detroit Clutch | December 12, 2026", {"NY", "DET"}, date(2026, 12, 12)),
        ("PWHL Highlights | Detroit Clutch at Vegas Vanguards | Dec 6, 2026", {"DET", "VGS"}, date(2026, 12, 6)),
        # Minnesota: codes and ordinal dates.
        ("Dec. 13th, 2026 - MIN vs SEA - Game Highlights", {"MIN", "SEA"}, date(2026, 12, 13)),
        ("Dec. 10th Frost vs. Vanguards | Game Highlights", {"MIN", "VGS"}, date(2026, 12, 10)),
        # Montréal: French, codes joined by @, playoff game codes.
        ("Faits saillants | SJ@MTL | 12 décembre 2026", {"SJ", "MTL"}, date(2026, 12, 12)),
        ("Victoire Faits saillants | MTL@OTT  R2M4 - 20 mai 2026", {"MTL", "OTT"}, date(2026, 5, 20)),
        # New York
        ("HIGHLIGHTS | Boston Fleet at New York Sirens | December 6, 2026", {"BOS", "NY"}, date(2026, 12, 6)),
        ("PWHL Highlights | Ottawa Charge. New York Sirens | January 20, 2026", {"OTT", "NY"}, date(2026, 1, 20)),
        # Ottawa
        ("PWHL Highlights | Ottawa Charge at Hamilton Havoc | Dec 13, 2026", {"OTT", "HAM"}, date(2026, 12, 13)),
        ("PWHL Playoff Highlights | Ottawa Charge at Boston Fleet | Apr 30, 2026", {"OTT", "BOS"}, date(2026, 4, 30)),
        # Seattle: cities only.
        ("PWHL Highlights | Seattle at San Jose | December 9, 2026", {"SEA", "SJ"}, date(2026, 12, 9)),
        # San Jose: no date, or month-first numbers.
        ("Seattle Torrent vs San Jose Sea Lions Game Highlights", {"SEA", "SJ"}, None),
        ("Minnesota Frost vs. San Jose Sea Lions Game Highlights 12.5.26", {"MIN", "SJ"}, date(2026, 12, 5)),
        # Toronto
        ("PWHL Highlights | Toronto Sceptres vs Hamilton Havoc | Dec 8, 2026", {"TOR", "HAM"}, date(2026, 12, 8)),
        # Vancouver: a comma in an odd place.
        ("Seattle Torrent vs Vancouver Goldeneyes Game Highlights | April, 14th 2026", {"SEA", "VAN"}, date(2026, 4, 14)),
        ("Vegas Vanguards vs Vancouver Goldeneyes Game Highlights | December 12th, 2026", {"VGS", "VAN"}, date(2026, 12, 12)),
        # Shootouts and overtime do not stop a teams-and-date title from counting.
        ("PWHL: Boston Fleet at Ottawa Charge (SO) | December 12, 2026", {"BOS", "OTT"}, date(2026, 12, 12)),
        ("PWHL: Toronto Sceptres at Minnesota Frost - Shootout | December 12, 2026", {"TOR", "MIN"}, date(2026, 12, 12)),
        ("PWHL Highlights | Boston Fleet at New York Sirens (OT) | Dec 6, 2026", {"BOS", "NY"}, date(2026, 12, 6)),
        # Abbreviations that are not the league's codes.
        ("PWHL Highlights | LV vs NYS | Dec 6, 2026", {"VGS", "NY"}, date(2026, 12, 6)),
        ("SAN JOSE SEA LIONS VS SEATTLE TORRENT | HIGHLIGHTS", {"SJ", "SEA"}, None),
    ],
)  # fmt: skip
def test_highlight_titles(title, teams, day):
    assert read(title) == (teams, day, True)


@pytest.mark.parametrize(
    "title",
    [
        "Post Game Press | SEA @ MIN | December 13, 2026",
        "Dec. 13th, 2026 - SEA at MIN - Minnesota Frost Post Game Press Conference",
        "Victoire Conférence de presse d'après-match | SJ@MTL - 12 décembre 2026",
        "MTL@OTT R2M4 : Dispo médias d’avant-match avec Kori Cheverie | 19 mai 2026",
        "Pregame Media - Troy Ryan | SJ vs. MTL 12.12.26",
        "Nov 24, 2026 | OTT at TOR| Ottawa Charge Post Game Press | Preseason",
        "Jamie Lee Rattray, Allie Munroe, Pascal Rhéaume | Postgame Sceptres vs. Fleet",
        "Shiann Darkangelo Goal vs. Vegas Vanguards",
        "Catherine Dubois trouve le fond du filet | SJ 0, MTL 3",
        "Locker Room Access | Toronto Sceptres vs Hamilton Havoc | December 8, 2026",
        "Every Fanuza Kadirova Goal From 2025-2026 | Ottawa Charge | PWHL Highlights",
        "Hilary Knight Highlights | our Knight in shining armor",
        "Une belle victoire à domicile!",
    ],
)
def test_not_highlights(title):
    teams, _, is_highlight = read(title)
    assert not (is_highlight and len(teams) == 2)


def test_lowercase_words_are_not_team_names():
    teams, _, _ = read("Une victoire en charge, a clutch win in the frost")
    assert teams == set()


# ---------------------------------------------------------------- matching


def game(gid, away, home, when: datetime) -> hl.GameRef:
    return hl.GameRef(gid, home, away, when)


BOS, MIN, NY, OTT, TOR, SEA = 1, 2, 4, 5, 6, 8
NIGHT = datetime(2026, 12, 13, 0, 0, tzinfo=UTC)  # 7 pm Eastern on December 12


def parsed(title: str, posted: datetime) -> hl.ParsedTitle:
    return hl.parse_title(title, INDEX, posted)


def test_both_teams_and_the_date_is_high():
    games = [game(100, BOS, TOR, NIGHT), game(101, NY, OTT, NIGHT)]
    posted = NIGHT + timedelta(hours=4)
    m = hl.match(
        parsed("PWHL: Boston Fleet at Toronto Sceptres | December 12, 2026", posted), posted, games
    )
    assert (m.game_id, m.confidence) == (100, "high")


def test_a_video_before_the_game_or_over_a_week_later_matches_nothing():
    games = [game(100, BOS, TOR, NIGHT)]
    title = "PWHL Highlights | Boston Fleet vs. Toronto Sceptres"
    early = NIGHT - timedelta(hours=1)
    assert hl.match(parsed(title, early), early, games) is None
    late = NIGHT + timedelta(days=8)
    assert hl.match(parsed(title, late), late, games) is None


def test_two_games_in_a_week_the_date_decides():
    games = [game(200, SEA, MIN, NIGHT - timedelta(days=4)), game(201, SEA, MIN, NIGHT)]
    posted = NIGHT + timedelta(hours=3)
    first = hl.match(
        parsed("PWHL Highlights | Seattle at Minnesota | December 8, 2026", posted), posted, games
    )
    assert (first.game_id, first.confidence) == (200, "high")
    second = hl.match(
        parsed("Dec. 12th, 2026 - MIN vs SEA - Game Highlights", posted), posted, games
    )
    assert (second.game_id, second.confidence) == (201, "high")


def test_two_games_in_a_week_without_a_date():
    title = "Seattle Torrent vs Minnesota Frost Game Highlights"
    # Days apart: the latest, if posted within 48 hours of it.
    games = [game(200, SEA, MIN, NIGHT - timedelta(days=4)), game(201, SEA, MIN, NIGHT)]
    posted = NIGHT + timedelta(hours=3)
    m = hl.match(parsed(title, posted), posted, games)
    assert (m.game_id, m.confidence) == (201, "high")
    # Back to back: could be either, so low.
    games = [game(200, SEA, MIN, NIGHT - timedelta(days=1)), game(201, SEA, MIN, NIGHT)]
    m = hl.match(parsed(title, posted), posted, games)
    assert m.confidence == "low"


def test_a_date_that_matches_no_game_is_low():
    games = [game(100, BOS, NY, NIGHT)]
    posted = NIGHT + timedelta(hours=3)
    m = hl.match(
        parsed("PWHL Highlights | Boston Fleet at New York Sirens | Dec. 2, 2026", posted),
        posted,
        games,
    )
    assert (m.game_id, m.confidence) == (100, "low")


def test_a_late_game_dated_by_its_local_day():
    # 10 pm Pacific on December 12 is already December 13 in UTC.
    late = datetime(2026, 12, 13, 6, 0, tzinfo=UTC)
    games = [game(300, SEA, 9, late)]
    posted = late + timedelta(hours=2)
    m = hl.match(
        parsed("PWHL: Seattle Torrent at Vancouver Goldeneyes | December 12, 2026", posted),
        posted,
        games,
    )
    assert (m.game_id, m.confidence) == (300, "high")


def test_only_one_team_named_is_low():
    games = [game(100, BOS, TOR, NIGHT)]
    posted = NIGHT + timedelta(hours=3)
    m = hl.match(parsed("Boston Fleet Game Highlights | December 12, 2026", posted), posted, games)
    assert (m.game_id, m.confidence) == (100, "low")
    assert "only one team" in m.reason


def test_a_shootout_game_is_matched_like_any_other():
    games = [game(400, BOS, OTT, NIGHT)]
    posted = NIGHT + timedelta(hours=4)
    m = hl.match(
        parsed("PWHL: Boston Fleet at Ottawa Charge (SO) | December 12, 2026", posted),
        posted,
        games,
    )
    assert (m.game_id, m.confidence) == (400, "high")


def test_press_conferences_never_match():
    games = [game(201, SEA, MIN, NIGHT)]
    posted = NIGHT + timedelta(hours=3)
    assert (
        hl.match(parsed("Post Game Press | SEA @ MIN | December 12, 2026", posted), posted, games)
        is None
    )


# ---------------------------------------------------------------- choosing and showing


def cand(vid, key, confidence="high", source="auto", removed=False, hours=0):
    return hl.Candidate(
        vid, key, key, "t", NIGHT + timedelta(hours=hours), confidence, source, removed
    )


def test_best_prefers_hand_added_then_league_then_home_then_away():
    home, away = "TOR", "BOS"
    assert (
        hl.best(
            [cand("a", "BOS"), cand("b", "TOR"), cand("c", "league", hours=9)], home, away
        ).video_id
        == "c"
    )
    assert hl.best([cand("a", "BOS"), cand("b", "TOR")], home, away).video_id == "b"
    assert hl.best([cand("a", "BOS"), cand("m", "MIN")], home, away).video_id == "a"
    assert (
        hl.best([cand("c", "league"), cand("x", "BOS", source="manual")], home, away).video_id
        == "x"
    )


def test_low_confidence_and_removed_are_never_shown():
    assert hl.best([cand("a", "league", confidence="low")], "TOR", "BOS") is None
    assert hl.best([cand("a", "league", removed=True)], "TOR", "BOS") is None
    assert (
        hl.best([cand("a", "league", confidence="low", source="manual")], "TOR", "BOS").video_id
        == "a"
    )


def test_missing_state_turns_after_48_hours():
    final = NIGHT + timedelta(hours=2, minutes=30)
    assert hl.missing_state(NIGHT, final, final + timedelta(hours=47)) == "waiting"
    assert hl.missing_state(NIGHT, final, final + timedelta(hours=49)) == "none"
    # No final time: the game is taken as over 3 hours after it started.
    assert hl.missing_state(NIGHT, None, NIGHT + timedelta(hours=50)) == "waiting"
    assert hl.missing_state(NIGHT, None, NIGHT + timedelta(hours=52)) == "none"


def test_video_ids_from_addresses():
    for text in (
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=3",
        "https://youtu.be/dQw4w9WgXcQ",
        "https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ",
        "dQw4w9WgXcQ",
    ):
        assert hl.video_id_from(text) == "dQw4w9WgXcQ"
    assert hl.video_id_from("https://example.com/") is None


def test_credit():
    assert hl.credit("Toronto Sceptres") == "Highlights via Toronto Sceptres on YouTube."


def test_full_games_are_not_highlights():
    from undertow.content.youtube import iso_seconds

    assert iso_seconds("PT1H14M9S") == 4449
    assert iso_seconds("PT13M47S") == 827
    assert iso_seconds("PT43S") == 43
    assert iso_seconds("P0D") is None or iso_seconds("P0D") == 0
    assert hl.short_enough(827) and hl.short_enough(43)
    assert not hl.short_enough(4449) and not hl.short_enough(None) and not hl.short_enough(0)
    assert not hl.parse_title(
        "PWHL Condensed Game | Boston Fleet at Toronto Sceptres", INDEX
    ).highlight
