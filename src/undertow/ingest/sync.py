"""Sync jobs: fetch via the Feed, store a raw snapshot, then upsert normalized rows.

Each function takes a Session and commits nothing; the caller owns the transaction.
"""

import logging
from datetime import datetime

from sqlalchemy.orm import Session

from undertow.data.models import Game, Player
from undertow.ingest import store
from undertow.ingest.feed import Feed
from undertow.ingest.parsing import (
    parse_box_score,
    parse_play_by_play,
    parse_player_profile,
    parse_roster,
    parse_schedule,
    parse_seasons,
    parse_teams,
    strip_jsonp,
)

log = logging.getLogger(__name__)


def sync_seasons(session: Session, feed: Feed, current_season_id: int | None = None) -> None:
    _, payload = store.save_snapshot(session, feed.seasons())
    store.upsert_seasons(session, parse_seasons(payload), current_season_id)


def sync_teams(session: Session, feed: Feed, season_id: int) -> list[int]:
    _, payload = store.save_snapshot(session, feed.teams(season_id))
    teams = parse_teams(payload)
    store.upsert_teams(session, teams)
    return [t.id for t in teams]


def sync_roster(
    session: Session, feed: Feed, team_id: int, season_id: int, history_only: bool = False
) -> int:
    """Store a team's roster for a season and remember who was on it (`roster_spot`).

    `history_only`, for a past season: the players' current team, jersey and status are left
    alone (a missing player gets an inactive bare row), so an old roster never moves anyone."""
    _, payload = store.save_snapshot(session, feed.roster(team_id, season_id))
    players = parse_roster(payload)
    if history_only:
        store.ensure_players(session, players, history_only=True)
    else:
        store.upsert_roster_players(session, players)
    store.upsert_roster_spots(session, season_id, team_id, players)
    return len(players)


def sync_player_bio(
    session: Session, feed: Feed, player_id: int, season_id: int, now: datetime | None = None
) -> bool:
    """Fetch one player's league profile and keep the parts storylines use. The response
    (about 40 KB, mostly the league's page furniture) is not kept: only the parsed bio is."""
    if session.get(Player, player_id) is None:
        return False
    raw = feed.player_profile(player_id, season_id)
    payload = strip_jsonp(raw.body)
    if not isinstance(payload, dict):
        return False
    store.upsert_player_bio(
        session, parse_player_profile(payload, player_id), now or raw.fetched_at
    )
    return True


def sync_schedule(session: Session, feed: Feed, season_id: int) -> int:
    snap, payload = store.save_snapshot(session, feed.schedule(season_id))
    if snap is None:
        return 0  # unchanged since last fetch
    games = parse_schedule(payload)
    store.upsert_games(session, games)
    return len(games)


def sync_game(session: Session, feed: Feed, game_id: int, history_only: bool = False) -> bool:
    """Fetch and store one box score. Returns False if the game is not in the schedule."""
    if session.get(Game, game_id) is None:
        log.warning("skipping box score for unknown game %s", game_id)
        return False
    _, payload = store.save_snapshot(session, feed.game_summary(game_id))
    store.upsert_box_score(session, parse_box_score(payload), history_only=history_only)
    return True


def sync_play_by_play(
    session: Session, feed: Feed, game_id: int, history_only: bool = False, keep_raw: bool = True
) -> bool:
    """Fetch and store one game's shots and penalties. False if the game is not in the schedule.

    `keep_raw=False` stores the rows but not the response: used while a game is being played,
    when each poll's response is a longer copy of the last and only the final one is worth
    keeping (it is fetched, and kept, when the game goes final)."""
    if session.get(Game, game_id) is None:
        log.warning("skipping play-by-play for unknown game %s", game_id)
        return False
    raw = feed.play_by_play(game_id)
    if keep_raw:
        _, payload = store.save_snapshot(session, raw)
    else:
        payload = strip_jsonp(raw.body)
    store.upsert_play_by_play(session, parse_play_by_play(payload, game_id), history_only)
    return True
