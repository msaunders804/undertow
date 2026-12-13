"""What storylines need from the feed: rosters by season (past ones without moving anyone) and
the league's player profiles (birthplace and bio, without keeping the 40 KB response)."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select

from undertow.data.models import Player, PlayerBio, RawSnapshot, RosterSpot
from undertow.ingest import jobs, sync
from undertow.ingest.parsing import bio_lines, parse_player_profile

FIXTURES = Path(__file__).parent.parent / "fixtures" / "hockeytech"


def profile() -> dict:
    raw = (FIXTURES / "player_52.json").read_text(encoding="utf-8").strip()
    return json.loads(raw[raw.index("{") : raw.rindex("}") + 1])


def test_profile_parses_birthplace_nationality_and_bio_lines():
    bio = parse_player_profile(profile(), 52)
    assert (bio.birth_place, bio.nationality) == ("Caledon East, Ontario, Canada", "Canadian")
    lines = bio.bio.splitlines()
    assert lines[0] == "Drafted by Ottawa in the 9th round (53rd overall) in the 2023 PWHL Draft."
    assert "Seattle Torrent’s Lexie Adzija" in lines[6]
    assert all("<" not in line and "&" not in line for line in lines)


def test_bio_lines():
    assert bio_lines("<ul><li>One &amp; two.</li><li> </li><li>Three<br>Four</li></ul>") == [
        "One & two.",
        "Three",
        "Four",
    ]
    assert bio_lines("") == []


def seed(session, feed):
    sync.sync_seasons(session, feed, current_season_id=11)
    sync.sync_teams(session, feed, 11)
    sync.sync_schedule(session, feed, 8)
    session.flush()


@pytest.mark.db
def test_a_past_roster_is_remembered_without_moving_anyone(session, feed):
    seed(session, feed)
    n = sync.sync_roster(session, feed, 1, 10)  # this season's: Boston
    session.flush()
    before = {p.id: (p.pro_team_id, p.status) for p in session.scalars(select(Player))}
    sync.sync_roster(session, feed, 1, 8, history_only=True)
    session.flush()
    for pid, was in before.items():
        p = session.get(Player, pid)
        assert (p.pro_team_id, p.status) == was
    spots = session.scalars(select(RosterSpot).where(RosterSpot.season_id == 8)).all()
    assert spots and all(s.team_id == 1 for s in spots)
    assert session.scalar(select(func.count()).select_from(RosterSpot)) >= n
    # Someone only on the old roster exists, but is not active and on no team.
    old_only = {s.player_id for s in spots} - set(before)
    for pid in old_only:
        p = session.get(Player, pid)
        assert (p.pro_team_id, p.status) == (None, "inactive")


@pytest.mark.db
def test_roster_history_backfill_fetches_each_missing_team_season_once(session_factory, feed):
    with session_factory() as s:
        seed(s, feed)
        s.commit()
    # Only Boston's 2025-26 roster is in the fixtures: the other teams fail and are retried.
    first = jobs.backfill_roster_history(session_factory, feed, [11])
    done, wanted = (int(x) for x in first.split("=")[1].split("/"))
    assert done == 1 and wanted > 1
    second = jobs.backfill_roster_history(session_factory, feed, [11])
    assert second == f"rosters=0/{wanted - 1}"


@pytest.mark.db
def test_player_bios_are_fetched_for_current_rosters_and_kept_a_week(
    session_factory, feed, monkeypatch
):
    with session_factory() as s:
        seed(s, feed)
        sync.sync_roster(s, feed, 1, 8)
        s.commit()
        snapshots = s.scalar(select(func.count()).select_from(RawSnapshot))
    now = datetime(2026, 12, 13, tzinfo=UTC)
    detail = jobs.refresh_player_bios(session_factory, feed, [8], now=now)
    assert detail.startswith("bios=1/")  # only player 52's profile is in the fixtures
    with session_factory() as s:
        bio = s.get(PlayerBio, 52)
        assert "Quinnipiac University" in bio.bio and bio.birth_place.startswith("Caledon East")
        # The profile response itself is not kept.
        assert s.scalar(select(func.count()).select_from(RawSnapshot)) == snapshots
    stale_before = int(detail.split("/")[1])
    again = jobs.refresh_player_bios(session_factory, feed, [8], now=now + timedelta(days=1))
    assert again.endswith(f"/{stale_before - 1}")
    later = jobs.refresh_player_bios(session_factory, feed, [8], now=now + timedelta(days=8))
    assert later.endswith(f"/{stale_before}")
