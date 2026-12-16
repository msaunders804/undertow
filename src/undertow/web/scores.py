"""The score strip for the whole site: every league Undertow shows, or one of them.

An HTML fragment, not a page. `base.html` loads it into the top of the home page and every
league page, and its picker asks again with `?league=`. Pages are cached for minutes, so the
strip comes separately and is cached for seconds while something is being played.
"""

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.orm import Session

from undertow import leagues
from undertow.config import get_settings
from undertow.content import scoreboard
from undertow.data import get_session
from undertow.web.games import SCOREBOARD_CACHE, SCOREBOARD_LIVE_CACHE, team_logos

router = APIRouter()
ALL = "all"


def board_for(session: Session, wanted: str) -> tuple[scoreboard.Scoreboard, bool]:
    """(the strip, whether tiles should name their league). An unknown or switched-off league
    is treated as "all", so an old saved choice never leaves the strip empty."""
    shown = leagues.enabled(get_settings()) or leagues.known()[:1]
    picked = [spec for spec in shown if spec.slug == wanted] or shown
    boards = [
        scoreboard.get(session)
        if spec.slug == "pwhl"
        else scoreboard.get_league(session, spec.slug, spec.name)
        for spec in picked
    ]
    board = boards[0] if len(boards) == 1 else scoreboard.combined(boards)
    return board, len(picked) > 1


@router.get("/scoreboard", response_class=HTMLResponse, include_in_schema=False)
async def scoreboard_strip(
    request: Request, league: str = ALL, session: Session = Depends(get_session)
) -> Response:
    from undertow.web.app import templates

    (board, tagged), logos = await run_in_threadpool(
        lambda: (board_for(session, league.lower()), team_logos(session))
    )
    response = templates.TemplateResponse(
        request, "partials/scoreboard.html", {"board": board, "logos": logos, "tagged": tagged}
    )
    response.headers["Cache-Control"] = SCOREBOARD_LIVE_CACHE if board.live else SCOREBOARD_CACHE
    response.headers["X-Robots-Tag"] = "noindex"
    return response
