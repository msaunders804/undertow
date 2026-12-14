"""Staff-only pages: an overview of every league and how the site is doing (read-only), and
the highlight videos matched to games, with a manual override."""

from datetime import UTC, datetime, timedelta
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from undertow.content import highlights_job
from undertow.data import get_session
from undertow.data.models import GameHighlight, User, YoutubeQuota
from undertow.fantasy import admin_view
from undertow.web import security
from undertow.web.accounts import check_csrf, page

router = APIRouter()


def require_staff(user: User = Depends(security.require_user)) -> User:
    """Staff only. Everyone else gets a 404, so the page's existence is not revealed."""
    if not user.is_admin:
        raise HTTPException(status_code=404)
    return user


@router.get("/admin", response_class=HTMLResponse)
async def admin_home(
    request: Request,
    user: User = Depends(require_staff),
    session: Session = Depends(get_session),
) -> Response:
    rows = await run_in_threadpool(admin_view.league_rows, session)
    totals = await run_in_threadpool(admin_view.summary, session)
    response = page(
        request,
        "admin.html",
        user=user,
        rows=rows,
        totals=totals,
        now=datetime.now(UTC),
        attention=sum(1 for r in rows if r.flags),
    )
    response.headers["Cache-Control"] = "no-store"
    return response


# ---- highlights: review the matching and override it ----

HIGHLIGHT_DAYS = 30


@router.get("/admin/highlights", response_class=HTMLResponse)
async def admin_highlights(
    request: Request,
    user: User = Depends(require_staff),
    session: Session = Depends(get_session),
) -> Response:
    def build():
        now = datetime.now(UTC)
        since = now - timedelta(days=HIGHLIGHT_DAYS)
        rep, labels = highlights_job.report(session, since, now)
        rows = session.scalars(
            select(GameHighlight)
            .where(GameHighlight.game_id.in_(list(labels)))
            .order_by(GameHighlight.game_id.desc(), GameHighlight.published_at)
        ).all()
        quota = session.scalars(select(YoutubeQuota).order_by(YoutubeQuota.day.desc()).limit(7))
        return rep, labels, rows, list(quota)

    rep, labels, rows, quota = await run_in_threadpool(build)
    response = page(
        request,
        "admin_highlights.html",
        user=user,
        rep=rep,
        labels=labels,
        rows=rows,
        quota=quota,
        channels=[c for c in highlights_job.channels() if c.key != "league"],
        days=HIGHLIGHT_DAYS,
        message=request.query_params.get("m", ""),
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/admin/highlights")
async def admin_highlights_change(
    request: Request,
    user: User = Depends(require_staff),
    session: Session = Depends(get_session),
) -> Response:
    form = await security.read_form(request)
    check_csrf(request, form)
    action = form.get("action", "")

    def change() -> str:
        try:
            game_id = int(form.get("game_id", ""))
        except ValueError:
            return "Give a game id."
        if action == "attach":
            try:
                video = highlights_job.attach(
                    session, game_id, form.get("video", ""), form.get("channel") or "league"
                )
            except ValueError as exc:
                return str(exc).capitalize() + "."
            message = f"Attached {video} to game {game_id}."
        elif action == "remove":
            if not highlights_job.remove(session, game_id, form.get("video", "")):
                return "No such video on that game."
            message = f"Removed {form.get('video')} from game {game_id}."
        else:
            return "Unknown action."
        session.commit()
        return message

    message = await run_in_threadpool(change)
    return RedirectResponse(f"/admin/highlights?m={quote(message)}", status_code=303)
