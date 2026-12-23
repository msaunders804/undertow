"""League addresses: the PWHL's pages live under /pwhl, the old addresses still lead there,
and the registry decides what the site shows and what a worker runs."""

import pytest
from fastapi.testclient import TestClient

from undertow import leagues
from undertow.config import Settings
from undertow.web import app as web_app
from undertow.worker.main import CORE, build_scheduler, lock_id


@pytest.fixture
def client():
    return TestClient(web_app.create_app(), follow_redirects=False)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("/games", "/pwhl/games"),
        ("/games/371", "/pwhl/games/371"),
        ("/games?page=2", "/pwhl/games?page=2"),
        ("/teams", "/pwhl/teams"),
        ("/teams/tor", "/pwhl/teams/tor"),
        ("/stats", "/pwhl/stats"),
        ("/stats/player/52", "/pwhl/stats/player/52"),
        ("/stats?season=8", "/pwhl/stats?season=8"),
        ("/records", "/pwhl/records"),
        ("/predictions", "/pwhl/predictions"),
        ("/playoff-race", "/pwhl/playoff-race"),
    ],
)
def test_every_old_hockey_address_redirects_for_good(client, old, new):
    response = client.get(old)
    assert response.status_code == 308
    assert response.headers["location"] == new


def test_addresses_that_must_not_move_are_not_redirected(client):
    for path in ("/share/og/site.png", "/about", "/fantasy", "/how-predictions-work", "/healthz"):
        assert client.get(path).status_code != 308, path


def test_the_league_address_alone_leads_to_its_games(client):
    response = client.get("/pwhl")
    assert response.status_code == 302 and response.headers["location"] == "/pwhl/games"


def test_an_unknown_league_is_not_found(client):
    assert client.get("/lovb/games").status_code == 404


def test_one_league_shows_no_switcher_and_the_header_lists_its_sections(client):
    page = client.get("/about").text
    assert page.count('class="nav-menu"') == 1 and 'data-menu="pwhl"' in page
    assert '<a class="nav-item" href="/pwhl/games">Games</a>' in page
    assert '<a class="nav-item" href="/pwhl/records">Records</a>' in page
    assert "wordmark-sport" not in page  # a page of no league is plain "undertow"


def test_a_league_page_names_its_sport_beside_the_wordmark(client):
    page = client.get("/pwhl/basics").text
    assert '<small class="wordmark-sport">hockey</small>' in page
    assert "wordmark-sport" not in client.get("/fantasy-101").text


def test_the_registry_reads_the_settings_and_ignores_names_it_does_not_know():
    one = Settings(secret_key="test-secret")
    assert [spec.slug for spec in leagues.enabled(one)] == ["pwhl"]
    assert leagues.worker_groups(one) == [CORE, "pwhl"]
    typo = Settings(secret_key="test-secret", leagues="pwhl, PWHL ,nope")
    assert [spec.slug for spec in leagues.enabled(typo)] == ["pwhl"]
    split = Settings(secret_key="test-secret", worker_leagues="pwhl,nope")
    assert leagues.worker_groups(split) == ["pwhl"]
    assert leagues.get("pwhl").url("games/12") == "/pwhl/games/12"


def test_a_worker_runs_only_the_job_groups_it_is_given():
    core = {job.id for job in build_scheduler(groups=[CORE]).get_jobs()}
    pwhl = {job.id for job in build_scheduler(feed=object(), groups=["pwhl"]).get_jobs()}
    assert {"heartbeat", "draft_watch", "lineup_lock", "matchup_status"} <= core
    assert {"daily_sync", "poll_live", "store_predictions", "fill_ice_events"} <= pwhl
    assert not core & pwhl
    both = {job.id for job in build_scheduler(feed=object()).get_jobs()}
    assert both == core | pwhl


def test_each_job_group_has_its_own_lock_and_core_keeps_the_original():
    assert lock_id(CORE) == 0x554E4452
    assert lock_id("pwhl") != lock_id(CORE) and lock_id("pwhl") == lock_id("pwhl")
    assert lock_id("pwhl") != lock_id("lovb")


def test_leagues_of_one_sport_share_a_header_menu(monkeypatch):
    """Volleyball is one entry in the header; LOVB and a second league each head their own
    links inside it. Hockey keeps a menu under the league's own name."""
    from undertow.config import get_settings
    from undertow.leagues import registry
    from undertow.leagues.spec import LeagueSpec, Section

    second = LeagueSpec(
        slug="mlv",
        name="MLV",
        sport="volleyball",
        sport_label="women's pro volleyball",
        menu="Volleyball",
        sections=(Section("games", "Matches"),),
    )
    monkeypatch.setitem(registry._KNOWN, "mlv", second)
    monkeypatch.setenv("LEAGUES", "pwhl,lovb,mlv")
    get_settings.cache_clear()
    try:
        page = TestClient(web_app.create_app(), follow_redirects=False).get("/about").text
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()
    assert page.count('class="nav-menu"') == 2
    assert 'data-menu="pwhl"' in page and 'data-menu="volleyball"' in page
    menu = page.split('data-menu="volleyball"')[1].split("</details>")[0]
    assert menu.index('data-group="lovb">LOVB<') < menu.index('href="/lovb/games"')
    assert menu.index('href="/lovb/teams"') < menu.index('data-group="mlv">MLV<')
    assert menu.index('data-group="mlv">MLV<') < menu.index('href="/mlv/games"')
    assert 'data-group="pwhl"' not in page
