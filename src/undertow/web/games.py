"""Public game pages: the games index and a Game in Review page for every finished game.

No login needed. Everything comes from the app's own database (the same box scores and
play-by-play the worker stores); nothing here calls the feed. Pages are cached for a few
minutes, like the stats pages.
"""

import logging
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from undertow.config import get_settings
from undertow.content import (
    connections,
    game_review,
    gamecast,
    highlights_job,
    pregame,
    scoreboard,
    takes,
)
from undertow.content.storylines import TIPS
from undertow.data import get_session
from undertow.data.models import ProTeam
from undertow.data.models.competition import PWHL_ID
from undertow.predict import read as predictions

log = logging.getLogger(__name__)
router = APIRouter()
CACHE = "public, max-age=300"
SCOREBOARD_CACHE = "public, max-age=120"
SCOREBOARD_LIVE_CACHE = "public, max-age=30"
GAMECAST_CACHE = "public, max-age=30"  # the page asks again every minute while the game is on
PREGAME_CACHE = "public, max-age=120"

# Short tags on goals, spelled out under the scoring summary when they appear.
GOAL_TAGS = {
    "PP": "power-play goal, scored with an extra skater while the other team had a penalty",
    "SH": "short-handed goal, scored while playing a skater short",
    "EN": "empty-net goal, scored after the other team took its goalie off for an extra skater",
    "PS": "penalty-shot goal",
    "GWG": "game-winning goal, the one that put the winner ahead for good",
}
DECISIONS = {"W": "Win", "L": "Loss", "OTL": "Overtime loss", "SOL": "Shootout loss"}
RESULT_LABELS = {"REG": "Final", "OT": "Final in overtime", "SO": "Final in a shootout"}

# A short label above each storyline, by the detector that produced it. "celebrate" ones get
# the warm accent: firsts and debuts are the moments worth a little confetti.
KICKERS = {
    "league_record": ("PWHL record", True),
    "league_record_tied": ("Ties a PWHL record", True),
    "franchise_first": ("Franchise first", True),
    "first_goal": ("Franchise first", True),
    "first_game": ("Franchise first", True),
    "debut": ("Debut", True),
    "goalie_debut": ("Debut", True),
    "comeback": ("Comeback", False),
    "built_lead": ("Fast start", False),
    "overtime_winner": ("Overtime winner", False),
    "shootout_win": ("Shootout", False),
    "late_winner": ("Late winner", False),
    "third_period_winner": ("Game-winner", False),
    "goalie_busy": ("Busy night in goal", False),
    "control": ("Controlled the game", False),
    "control_in_loss": ("Carried the play", False),
    "play_edge": ("More of the play", False),
    "play_edge_in_loss": ("More of the play", False),
    "big_period": ("Big period", False),
    "shutout": ("Shutout", True),
    "shot_edge": ("Shot edge", False),
    "special_teams": ("Power play", False),
    "perfect_kill": ("Penalty kill", False),
    "big_crowd": ("In the building", True),
    "team_leader": ("Led the way", False),
}


def story_faces(review: game_review.GameReview, ids: dict[str, int]) -> dict[str, tuple[int, str]]:
    """Storyline sentence to the (player id, name) it is about, when it names one player first.

    Uses the storyline's own subject when it has one, else the first player named in the
    sentence. A team-wide line (a penalty kill, a crowd) has no face and shows the team mark.
    """
    by_id = {player_id: name for name, player_id in ids.items()}
    out = {}
    for story in [*review.storylines, *review.more_storylines]:
        if story.subject in by_id:
            out[story.sentence] = (story.subject, by_id[story.subject])
            continue
        named = [(story.sentence.find(name), name) for name in ids if name in story.sentence]
        if named:
            name = min(named)[1]
            out[story.sentence] = (ids[name], name)
    return out


def team_logos(session: Session) -> dict[int, str]:
    return {
        team_id: url
        for team_id, url in session.execute(
            select(ProTeam.id, ProTeam.logo_url).where(ProTeam.competition_id == PWHL_ID)
        )
        if url
    }


def logos_by_code(session: Session) -> dict[str, str]:
    """Team code to logo, for pages whose rows carry a team code and not a team id."""
    return {
        code: url
        for code, url in session.execute(
            select(ProTeam.code, ProTeam.logo_url).where(ProTeam.competition_id == PWHL_ID)
        )
        if url
    }


def player_ids(review: game_review.GameReview) -> dict[str, int]:
    """Name to player id for everyone who played, so a name on the page can carry a photo."""
    ids = {g.name: g.player_id for g in review.goalies or []}
    for _, skaters in review.box or []:
        ids.update({s.name: s.player_id for s in skaters})
    return ids


def pregame_extras(session: Session, pre: pregame.Pregame) -> dict:
    """What the pre-game section adds from the predictions side, only while that page is on: the
    win chance stored before the game, and each team's playoff chances (regular season only).
    The game-changer sentences come from team numbers, so they show either way."""
    from undertow.web.app import templates

    on = bool(templates.env.globals.get("predictions_enabled"))
    stored = predictions.latest_pregame_predictions(session, [pre.game_id]).get(pre.game_id)
    stored = stored if on else None
    chance = None
    if stored is not None:
        chance = (round(stored.p_away_win * 100), round(stored.p_home_win * 100))
    odds = {}
    if on and not pre.playoff and pre.regular_season_id:
        race = predictions.playoff_race(session, pre.regular_season_id)
        if race is not None:
            odds = {row.team_id: row.pct for row in race.rows}
    changers = pregame.changers(
        pre,
        stored.p_home_win if stored else None,
        level=bool(chance and chance[0] == chance[1]),
    )
    return {"chance": chance, "changers": changers, "odds": odds}


def player_ids_live(cast: gamecast.Gamecast) -> dict[str, int]:
    """Name to player id for everyone in a gamecast, for photos beside their names."""
    ids = {g.name: g.player_id for g in cast.goalies or []}
    for _, skaters in cast.box or []:
        ids.update({s.name: s.player_id for s in skaters})
    for _, moments in cast.periods or []:
        for m in moments:
            if m.goal and m.goal.scorer_id:
                ids.setdefault(m.goal.scorer, m.goal.scorer_id)
            if m.penalty and m.penalty.player_id:
                ids.setdefault(m.penalty.player, m.penalty.player_id)
    return ids


def render(request: Request, template: str, status_code: int = 200, **context) -> Response:
    from undertow.web.app import templates  # the app's shared Jinja environment

    response = templates.TemplateResponse(
        request,
        template,
        {"app_name": get_settings().app_name, "tips": TIPS, **context},
        status_code=status_code,
    )
    response.headers["Cache-Control"] = CACHE
    return response


@router.get("/games", response_class=HTMLResponse)
async def games_page(
    request: Request, page: str | None = None, session: Session = Depends(get_session)
) -> Response:
    try:
        number = int(page) if page else 1
    except ValueError as exc:
        raise HTTPException(status_code=404) from exc
    if number < 1:
        raise HTTPException(status_code=404)

    from undertow.web.app import templates

    def build():
        results = game_review.results(session, number)
        coming = game_review.upcoming(session) if results.page == 1 else []
        chances = {}
        if coming and templates.env.globals.get("predictions_enabled"):
            # Only predictions stored before puck drop; a game without one shows no number.
            stored = predictions.latest_pregame_predictions(
                session, [g.game_id for group in coming for g in group.games]
            )
            chances = {game_id: round(p.p_home_win * 100) for game_id, p in stored.items()}
        return results, coming, chances, team_logos(session)

    results, coming, chances, logos = await run_in_threadpool(build)
    if number > results.pages:
        raise HTTPException(status_code=404)
    featured = results.days[0].games[0] if results.page == 1 and results.days else None
    return render(
        request,
        "games.html",
        results=results,
        coming=coming,
        chances=chances,
        logos=logos,
        featured=featured,
        featured_ids=player_ids(featured) if featured else {},
        today=game_review.eastern(datetime.now(UTC)).date(),
        kickers=KICKERS,
        result_labels=RESULT_LABELS,
    )


@router.get("/scoreboard", response_class=HTMLResponse, include_in_schema=False)
async def scoreboard_strip(request: Request, session: Session = Depends(get_session)) -> Response:
    """The score strip every PWHL page loads into its top: an HTML fragment, not a page.

    Pages are cached for minutes, so the strip comes separately and is cached for seconds while
    a game is on; the page's script asks again every minute until no game is live.
    """
    from undertow.web.app import templates

    board, logos = await run_in_threadpool(lambda: (scoreboard.get(session), team_logos(session)))
    response = templates.TemplateResponse(
        request, "partials/scoreboard.html", {"board": board, "logos": logos}
    )
    response.headers["Cache-Control"] = SCOREBOARD_LIVE_CACHE if board.live else SCOREBOARD_CACHE
    response.headers["X-Robots-Tag"] = "noindex"
    return response


def game_highlight(session: Session, game_id: int):
    """The official highlights for a finished game, or what to say instead. Never breaks the
    page: on a failure the section is left out."""
    try:
        return highlights_job.for_page(session, game_id)
    except Exception:
        log.exception("highlights failed for game %s", game_id)
        session.rollback()
        return None


def game_links(session: Session, game_id: int) -> list:
    """The connections between the players in a game. A storyline is never worth a broken
    page: a failure is logged and the section left out."""
    try:
        return connections.get(session, game_id)
    except Exception:
        log.exception("connections failed for game %s", game_id)
        session.rollback()
        return []


@router.get("/games/{game_id}", response_class=HTMLResponse)
async def game_page(
    request: Request, game_id: int, session: Session = Depends(get_session)
) -> Response:
    def build():
        review = game_review.get_review(session, game_id)
        cast = pre = None
        extras: dict = {}
        if review is None:
            cast = gamecast.get(session, game_id)
            # Pre-game pages are for games on the score strip (today's, or the next day's).
            on_strip = cast is not None or any(
                t.game_id == game_id and t.state == "upcoming"
                for t in scoreboard.get(session).tiles
            )
            pre = pregame.get(session, game_id) if on_strip else None
            if pre is not None:
                extras = pregame_extras(session, pre)
        links = game_links(session, game_id) if (review or cast or pre) else []
        video = game_highlight(session, game_id) if review else None
        return review, cast, pre, extras, team_logos(session), links, video

    review, cast, pre, extras, logos, links, video = await run_in_threadpool(build)
    if cast is None and pre is not None:
        response = render(request, "pregame.html", p=pre, logos=logos, links=links, **extras)
        response.headers["Cache-Control"] = PREGAME_CACHE
        return response
    if cast is not None:
        # Being played: the gamecast. The same address becomes the review at the final horn.
        ids = player_ids_live(cast)
        response = render(
            request,
            "gamecast.html",
            c=cast,
            p=pre,
            **extras,
            logos=logos,
            links=links,
            ids=ids,
            goal_tags=[
                (tag, GOAL_TAGS[tag])
                for tag in GOAL_TAGS
                # No game-winner until there is a winner.
                if tag != "GWG"
                and any(m.goal and tag in m.goal.tags for _, ms in cast.periods or [] for m in ms)
            ],
        )
        response.headers["Cache-Control"] = GAMECAST_CACHE
        return response
    if review is None:
        raise HTTPException(status_code=404)
    tags = [
        (tag, GOAL_TAGS[tag]) for tag in GOAL_TAGS if any(tag in g.tags for g in review.goals or [])
    ]
    return render(
        request,
        "game_review.html",
        r=review,
        logos=logos,
        links=links,
        highlight=video,
        ids=player_ids(review),
        faces=story_faces(review, player_ids(review)),
        kickers=KICKERS,
        takes=takes.takes_for(game_id),
        goal_tags=tags,
        decisions=DECISIONS,
        result_label=RESULT_LABELS.get(review.result_type, "Final"),
    )


def front_page_context(session: Session, predictions_on: bool) -> dict:
    """What the public front page shows: the next game, the latest reviews, and the faces in them.

    Everything is read from stored data. A win chance appears only if one was saved before the
    game and the predictions page is on.
    """
    results = game_review.results(session, 1)
    latest = [r for group in results.days for r in group.games][:4]
    coming = [g for group in game_review.upcoming(session) for g in group.games]
    next_game = coming[0] if coming else None
    chance = None
    if next_game and predictions_on:
        stored = predictions.latest_pregame_predictions(session, [next_game.game_id])
        if next_game.game_id in stored:
            chance = round(stored[next_game.game_id].p_home_win * 100)
    faces = {}
    for review in latest:
        if review.top_storyline:
            found = story_faces(review, player_ids(review)).get(review.top_storyline.sentence)
            if found:
                faces[review.game_id] = found
    feature = latest[0] if latest else None
    stars = []
    if feature:
        ids = player_ids(feature)
        stars = [(ids.get(name), name) for name, _ in feature.stars]
    today = game_review.eastern(datetime.now(UTC)).date()
    return {
        "feature": feature,
        "more": latest[1:],
        "faces": faces,
        "stars": stars,
        "next_game": next_game,
        "next_day": game_review.day_text(next_game.start_utc, year=False) if next_game else "",
        "next_is_today": bool(
            next_game and game_review.eastern(next_game.start_utc).date() == today
        ),
        "coming_count": len(coming),
        "chance": chance,
        "logos": team_logos(session),
        "kickers": KICKERS,
        "result_labels": RESULT_LABELS,
    }
