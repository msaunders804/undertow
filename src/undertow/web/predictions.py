"""Public predictions page: the coming week's games with each team's chance of winning.

Read-only, no login. It shows only predictions that the worker stored before the game started
(`undertow.predict.read`); it never runs the model. Probabilities only: no odds, no picks, no
betting language (docs/decisions.md, 2026-12-08).
"""

import logging
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from undertow.config import get_settings
from undertow.content import team_profile
from undertow.content.game_changer import GameChangers, game_changers
from undertow.data import get_session
from undertow.predict import read
from undertow.web.games import logos_by_code

router = APIRouter()
log = logging.getLogger(__name__)
CACHE = "public, max-age=300"
EASTERN = ZoneInfo("America/New_York")


def eastern_day(when: datetime) -> str:
    local = when.astimezone(EASTERN)
    return f"{local:%A, %B} {local.day}"


def eastern_time(when: datetime) -> str:
    local = when.astimezone(EASTERN)
    return f"{local.hour % 12 or 12}:{local:%M} {'AM' if local.hour < 12 else 'PM'} ET"


def by_day(cards: list[read.GameCard]) -> list[tuple[str, list[read.GameCard]]]:
    days: list[tuple[str, list[read.GameCard]]] = []
    for card in cards:
        label = eastern_day(card.start_utc)
        if not days or days[-1][0] != label:
            days.append((label, []))
        days[-1][1].append(card)
    return days


def changers_for(session: Session, cards: list[read.GameCard]) -> dict[int, GameChangers]:
    """Game-changers for each upcoming game that has a stored prediction: what could swing it
    for the team with the lower chance, and what would seal it for the other. Each game uses
    the numbers of its own season, and teams are matched by id, not by code."""
    cards = [c for c in cards if c.prediction is not None]
    if not cards:
        return {}
    clubs = team_profile.clubs(session)
    totals = {s: team_profile.team_totals(session, s) for s in {c.season_id for c in cards}}
    out: dict[int, GameChangers] = {}
    for card in cards:
        home, away = clubs.get(card.home_team_id), clubs.get(card.away_team_id)
        if home is None or away is None:
            continue
        # The stored chances decide who has the edge, not the rounded ones; an exact tie goes
        # to the home team. When the page shows them as even, the sentences name no leader.
        p = card.prediction
        fav, dog = (home, away) if p.p_home_win >= p.p_away_win else (away, home)
        season = totals[card.season_id]
        found = game_changers(
            fav.short,
            team_profile.measures_for(fav.id, season),
            dog.short,
            team_profile.measures_for(dog.id, season),
            level=card.home_pct == card.away_pct,
        )
        if found is not None:
            out[card.game_id] = found
    return out


@router.get("/predictions", response_class=HTMLResponse)
async def predictions_page(request: Request, session: Session = Depends(get_session)) -> Response:
    from undertow.web.app import templates  # the app's shared Jinja environment

    settings = get_settings()

    def build():
        upcoming, recent = read.week_view(session, settings.season_ids, datetime.now(UTC))
        logos = logos_by_code(session)
        try:
            changers = changers_for(session, upcoming)
        except Exception:
            # The percentages are the page; a problem with the extra sentences must not hide them.
            # Roll back so a failed query does not leave the session unusable for the request.
            log.exception("predictions: could not build game-changers")
            session.rollback()
            changers = {}
        return upcoming, recent, logos, changers

    upcoming, recent, logos, changers = await run_in_threadpool(build)
    shown = [c for c in upcoming if c.prediction is not None]
    response = templates.TemplateResponse(
        request,
        "predictions.html",
        {
            "app_name": settings.app_name,
            "upcoming_days": by_day(upcoming),
            "recent": recent,
            "logos": logos,
            "changers": changers,
            "any_upcoming": bool(upcoming),
            "any_predictions": bool(shown),
            "early_season": any(c.early_season for c in shown),
            "time_of": eastern_time,
            "day_of": eastern_day,
        },
    )
    response.headers["Cache-Control"] = CACHE
    return response


@router.get("/track-record", response_class=HTMLResponse)
async def track_record_page(request: Request, session: Session = Depends(get_session)) -> Response:
    """Every saved prediction against what happened, for the season so far."""
    from undertow.web.app import templates  # the app's shared Jinja environment

    settings = get_settings()
    record = await run_in_threadpool(read.season_record, session, settings.season_ids)
    response = templates.TemplateResponse(
        request,
        "track_record.html",
        {
            "app_name": settings.app_name,
            "r": record,
            "day_of": eastern_day,
            "min_games": read.EARLY_RECORD_GAMES,
        },
    )
    response.headers["Cache-Control"] = CACHE
    return response
