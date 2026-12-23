"""Share images and the post queue.

`/share` lists what is worth posting right now, each with its picture and a caption to copy.
It is public but unlinked and marked noindex: it holds nothing that is not already on the site.
The `.png` routes draw the pictures; pages also name them as their link-preview image. The post
pictures are also served as `.jpg`, the same picture, because Instagram takes no PNG.

Team logos are fetched from the league's asset host the first time a picture needs them and
kept in memory. A logo that cannot be fetched is drawn as the team code, and tests never fetch.
"""

import io
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import UTC, date, datetime

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse
from PIL import Image
from sqlalchemy.orm import Session

from undertow.config import get_settings
from undertow.content import game_review, records, share, share_image
from undertow.data import get_session
from undertow.predict import read
from undertow.web.games import logos_by_code

router = APIRouter()
log = logging.getLogger(__name__)
IMAGE_CACHE = "public, max-age=600"
IMAGE_SECONDS = 600
LOGO_RETRY_SECONDS = 600
LOGO_TIMEOUT = 4.0  # one logo
LOGO_DEADLINE = 4.0  # all the logos one picture is waiting for
IMAGE_CACHE_MAX = 200

_lock = threading.Lock()
_logos: dict[str, tuple[float, Image.Image | None]] = {}  # url -> (retry after, image)
_fetching: set[str] = set()
_images: dict[str, tuple[float, bytes]] = {}
_fetchers = ThreadPoolExecutor(max_workers=8, thread_name_prefix="share-logo")


def clear_cache() -> None:
    with _lock:
        _logos.clear()
        _images.clear()


def _fetch_logo(url: str) -> None:
    image = None
    try:
        got = httpx.get(url, timeout=LOGO_TIMEOUT, follow_redirects=True)
        got.raise_for_status()
        image = Image.open(io.BytesIO(got.content)).convert("RGBA")
    except Exception:
        log.warning("share: could not load logo %s", url)
    with _lock:
        _logos[url] = (time.monotonic() + LOGO_RETRY_SECONDS, image)
        _fetching.discard(url)


def load_logos(session: Session, codes: set[str]) -> share_image.Logos:
    """The logos already in memory, after giving the missing ones a few seconds to arrive.

    Missing logos are fetched together, off the request, and the request waits for them under
    one deadline (`LOGO_DEADLINE`) however many there are. Whatever has not arrived by then is
    drawn as the team code this time and is there for the next picture.
    """
    if get_settings().environment == "test":
        return {}  # no live network in tests: every mark is drawn as its code
    urls = {code: url for code, url in logos_by_code(session).items() if code in codes}
    started = []
    with _lock:
        for url in set(urls.values()):
            hit = _logos.get(url)
            if hit is not None and (hit[1] is not None or time.monotonic() < hit[0]):
                continue  # have it, or it failed recently
            if url not in _fetching:
                _fetching.add(url)
                started.append(_fetchers.submit(_fetch_logo, url))
        waiting = bool(started) or any(url in _fetching for url in urls.values())
    if started:
        wait(started, timeout=LOGO_DEADLINE)
    elif waiting:
        time.sleep(min(LOGO_DEADLINE, 0.5))  # another request is already fetching them
    with _lock:
        return {code: _logos.get(url, (0.0, None))[1] for code, url in urls.items()}


def _cached(key: str, draw) -> bytes | None:
    """`draw()` at most once every few minutes per picture. A picture that does not exist is
    never remembered, and when the cache is full only the oldest entry goes."""
    with _lock:
        hit = _images.get(key)
        if hit is not None and time.monotonic() <= hit[0]:
            return hit[1]
    data = draw()
    if data is None:
        return None
    with _lock:
        while len(_images) >= IMAGE_CACHE_MAX:
            _images.pop(min(_images, key=lambda k: _images[k][0]))
        _images[key] = (time.monotonic() + IMAGE_SECONDS, data)
    return data


def _png(data: bytes | None) -> Response:
    if data is None:
        raise HTTPException(status_code=404)
    return Response(data, media_type="image/png", headers={"Cache-Control": IMAGE_CACHE})


FORMATS = {"png": "image/png", "jpg": "image/jpeg"}


def _check_format(ext: str) -> None:
    if ext not in FORMATS:
        raise HTTPException(status_code=404)


def to_jpeg(png: bytes) -> bytes:
    out = io.BytesIO()
    Image.open(io.BytesIO(png)).convert("RGB").save(out, "JPEG", quality=92, optimize=True)
    return out.getvalue()


def _drawn(key: str, draw, ext: str) -> bytes | None:
    """The picture as PNG, or converted once to JPEG; each kept like any other picture."""
    png = _cached(key, draw)
    if png is None or ext == "png":
        return png
    return _cached(f"{key}.jpg", lambda: to_jpeg(png))


def _picture(data: bytes | None, ext: str) -> Response:
    if data is None:
        raise HTTPException(status_code=404)
    return Response(data, media_type=FORMATS[ext], headers={"Cache-Control": IMAGE_CACHE})


def _season_id() -> int | None:
    ids = get_settings().season_ids
    return ids[0] if ids else None


def _predictions_on() -> bool:
    from undertow.web.app import templates

    return bool(templates.env.globals.get("predictions_enabled"))


@router.get("/share/night/{day}.{ext}")
async def night_png(day: str, ext: str, session: Session = Depends(get_session)) -> Response:
    _check_format(ext)
    try:
        wanted = date.fromisoformat(day)
    except ValueError as exc:
        raise HTTPException(status_code=404) from exc

    def build() -> bytes | None:
        games = dict(share.nights(session, datetime.now(UTC))).get(wanted)
        if not games:
            return None
        lines = [share.game_line(r) for r in games]
        codes = {c for g in lines for c in (g.away_code, g.home_code)}
        label = f"{wanted:%A, %B} {wanted.day}"
        # Keyed by the parsed day and the games in it: a night that gains a game is redrawn.
        key = f"night-{wanted.isoformat()}-{'-'.join(str(r.game_id) for r in games)}"
        return _drawn(
            key, lambda: share_image.night_image(label, lines, load_logos(session, codes)), ext
        )

    return _picture(await run_in_threadpool(build), ext)


@router.get("/share/playoff-race.{ext}")
async def race_png(ext: str, session: Session = Depends(get_session)) -> Response:
    _check_format(ext)
    if not _predictions_on():
        raise HTTPException(status_code=404)

    def build() -> bytes | None:
        season_id = _season_id()
        race = read.playoff_race(session, season_id) if season_id else None
        if race is None:
            return None
        made = game_review.eastern(race.made_at).date()
        stamp = f"Chances updated {made:%A, %B} {made.day}"
        logos = load_logos(session, {r.code for r in race.rows})
        return share_image.race_image(stamp, share.race_lines(race), read.PLAYOFF_SPOTS, logos)

    return _picture(await run_in_threadpool(lambda: _drawn("race", build, ext)), ext)


@router.get("/share/record/{game_id}.{ext}")
async def record_png(game_id: int, ext: str, session: Session = Depends(get_session)) -> Response:
    _check_format(ext)

    def build() -> bytes | None:
        # Any game that broke a record, however long ago, so an old post's picture still loads.
        events = [e for e in records.load(session).for_game(game_id) if e.broke]
        if not events:
            return None
        events.sort(key=lambda e: (e.mark.player_id is not None, records.ORDER[e.mark.key]))
        lead, rest = events[0], events[1:]
        m = lead.mark
        return share_image.record_image(
            m.team_code,
            m.value,
            lead.definition.unit,
            records.sentence(lead),
            [share.also_line(e) for e in rest],
            f"{m.day:%A}, {m.day_text}",
            load_logos(session, {m.team_code}),
        )

    return _picture(await run_in_threadpool(lambda: _drawn(f"record-{game_id}", build, ext)), ext)


@router.get("/share/og/game/{game_id}.png")
async def game_preview_png(game_id: int, session: Session = Depends(get_session)) -> Response:
    def build() -> bytes | None:
        r = game_review.get_review(session, game_id)
        if r is None:
            return None
        return share_image.wide_image(
            f"Game in Review · {r.day}",
            r.headline,
            r.top_storyline.sentence if r.top_storyline else "",
            (r.away.code, r.home.code),
            load_logos(session, {r.away.code, r.home.code}),
        )

    return _png(await run_in_threadpool(lambda: _cached(f"og-game-{game_id}", build)))


@router.get("/share/og/{page}.png")
async def page_preview_png(page: str) -> Response:
    cards = {
        "playoff-race": (
            "Playoff race",
            "Who's on track for the playoffs?",
            "Every PWHL team's chance of making it, updated each Monday.",
        ),
        "records": (
            "Record book",
            "Has that ever happened before?",
            "The PWHL's single-game records, and the nights they were broken.",
        ),
        "site": (
            "PWHL, in plain words",
            "Scores, stories and stats for every game",
            "By women, for women's hockey fans. New here? You're who we built this for.",
        ),
    }
    if page not in cards:
        raise HTTPException(status_code=404)
    data = _cached(f"og-{page}", lambda: share_image.wide_image(*cards[page]))
    return _png(data)


@router.get("/share", response_class=HTMLResponse)
async def share_page(request: Request, session: Session = Depends(get_session)) -> Response:
    from undertow.web.app import templates

    settings = get_settings()
    base = settings.base_url.rstrip("/")

    def build():
        season_id = _season_id() if _predictions_on() else None
        return share.queue(session, season_id, base)

    posts = await run_in_threadpool(build)
    response = templates.TemplateResponse(
        request, "share.html", {"app_name": settings.app_name, "posts": posts}
    )
    response.headers["Cache-Control"] = "private, max-age=60"
    return response
