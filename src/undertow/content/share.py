"""Social posts: what to post, the words that go with it, and the data its picture is drawn from.

Three kinds, all built from what the site already shows, so a post can never say something a
page does not: a night's scores with each game's top storyline, the weekly playoff race, and a
broken record. Captions are templated like every other sentence on the site; nothing is
generated. `queue` lists what is worth posting right now. It keeps no memory of what has been
posted: that belongs to whoever does the posting.
"""

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from sqlalchemy.orm import Session

from undertow.content import game_review, records
from undertow.content.game_review import GameReview
from undertow.content.share_image import GameLine, RaceLine
from undertow.predict import read

NIGHT_DAYS = 7  # how far back the queue offers game nights
TAGS = "#PWHL #WomensHockey"


@dataclass(frozen=True)
class Post:
    kind: str  # night / race / record
    key: str  # stable and unique, so a poster can tell what it has already sent
    title: str
    when: datetime
    caption: str
    link: str
    image: str  # site path of the picture


LINK = re.compile(r"https?://\S+")


def instagram_caption(caption: str) -> str:
    """The caption for Instagram, where a link in a caption cannot be tapped: each one points to
    the profile instead ("Every game in review: link in bio")."""
    return LINK.sub("link in bio", caption)


def jpeg_path(image: str) -> str:
    """The JPEG version of a picture's path (Instagram takes no PNG). Every `/share/...png`
    picture is also served as `.jpg`, query string and all."""
    path, mark, query = image.partition("?")
    if path.endswith(".png"):
        path = path[: -len(".png")] + ".jpg"
    return path + mark + query


def _day(d: date) -> str:
    return f"{d:%A, %B} {d.day}"


def _score(r: GameReview) -> str:
    winner, loser = (r.home, r.away) if r.winner.id == r.home.id else (r.away, r.home)
    high, low = max(r.home_goals, r.away_goals), min(r.home_goals, r.away_goals)
    how = {"OT": " in overtime", "SO": " in a shootout"}.get(r.result_tag, "")
    return f"{winner.short} {high}, {loser.short} {low}{how}"


def game_line(r: GameReview) -> GameLine:
    return GameLine(
        away_code=r.away.code,
        away_name=r.away.short,
        away_goals=r.away_goals,
        home_code=r.home.code,
        home_name=r.home.short,
        home_goals=r.home_goals,
        tag=r.result_tag,
        story=r.top_storyline.sentence if r.top_storyline else "",
        more=tuple(s.sentence for s in r.storylines[1:3]),
    )


def night_post(day: date, games: list[GameReview], base: str) -> Post:
    """One post for a night of games. `games` in the order they should read."""
    parts = []
    for r in games:
        story = f"\n{r.top_storyline.sentence}" if r.top_storyline else ""
        parts.append(f"{_score(r)}{story}")
    if len(games) == 1:
        opener = f"PWHL final, {_day(day)}:"
        link = f"{base}/pwhl/games/{games[0].game_id}"
        closer = f"The full game in review: {link}"
    else:
        opener = f"PWHL scores, {_day(day)}:"
        link = f"{base}/pwhl/games"
        closer = f"Every game in review: {link}"
    caption = "\n\n".join([opener, *parts, closer, TAGS])
    return Post(
        kind="night",
        key=f"night-{day.isoformat()}",
        title=f"Game night: {_day(day)}",
        when=max(r.start_utc for r in games),
        caption=caption,
        link=link,
        # The games are in the address, so a changed night is a new picture to every cache.
        image=f"/share/night/{day.isoformat()}.png?g={'-'.join(str(r.game_id) for r in games)}",
    )


def nights(session: Session, now: datetime) -> list[tuple[date, list[GameReview]]]:
    """Recent game nights that are over, newest first; within a night, the earliest game first.

    A night is only offered once every game that day has ended and has its box score, so a
    post never goes out with the late game missing. Read by date, not from the games index,
    so a busy week cannot push part of a night out of view.
    """
    since = game_review.eastern(now).date() - timedelta(days=NIGHT_DAYS)
    return [(n.day, n.games) for n in game_review.nights(session, since, now) if n.finished]


def race_lines(race: read.RaceView) -> list[tuple[str, list[RaceLine]]]:
    return [
        (
            f"{conference}ern Conference",
            [RaceLine(r.code, r.city, r.pct, r.change_pts) for r in race.in_conference(conference)],
        )
        for conference in race.conferences
    ]


def race_post(race: read.RaceView, base: str) -> Post:
    made = game_review.eastern(race.made_at).date()
    parts = [f"PWHL playoff race, updated {_day(made)}."]
    tops = []
    for conference in race.conferences:
        teams = race.in_conference(conference)[: read.PLAYOFF_SPOTS]
        tops.append(f"{conference}: " + ", ".join(f"{t.city} {t.pct}%" for t in teams))
    parts.append("Most likely to make it:\n" + "\n".join(tops))
    moved = [r for r in race.rows if r.change_pts]
    if moved:
        up = max(moved, key=lambda r: r.change_pts)
        down = min(moved, key=lambda r: r.change_pts)
        lines = []
        if up.change_pts > 0:
            lines.append(f"Biggest climb: {up.city}, up {up.change_pts} to {up.pct}%.")
        if down.change_pts < 0:
            lines.append(f"Biggest drop: {down.city}, down {-down.change_pts} to {down.pct}%.")
        if lines:
            parts.append("\n".join(lines))
    link = f"{base}/pwhl/playoff-race"
    parts.append(f"Every team's chance, and how we work it out: {link}")
    parts.append(TAGS)
    return Post(
        kind="race",
        key=f"race-{made.isoformat()}",
        title=f"Playoff race: {_day(made)}",
        when=race.made_at,
        caption="\n\n".join(parts),
        link=link,
        image="/share/playoff-race.png",
    )


def also_line(event: records.RecordEvent) -> str:
    """A broken record as one short line under the main one."""
    d, m = event.definition, event.mark
    if m.player_id is not None:
        return f"{m.holder}: {m.value} {d.unit}, {d.most.format(scope='PWHL')}"
    text_ = d.also.format(value=m.value)
    if "(" not in text_:
        text_ += f" ({m.value})"
    return text_[:1].upper() + text_[1:]


def record_groups(book: records.RecordBook, now: datetime) -> list[list[records.RecordEvent]]:
    """Recently broken records, one group per game, the lead record first in each."""
    by_game: dict[int, list[records.RecordEvent]] = {}
    for e in book.broken_since(now, records.RECENT_DAYS):
        by_game.setdefault(e.mark.game_id, []).append(e)
    return [
        sorted(group, key=lambda e: (e.mark.player_id is not None, records.ORDER[e.mark.key]))
        for group in by_game.values()
    ]


def record_post(group: list[records.RecordEvent], base: str) -> Post:
    lead, rest = group[0], group[1:]
    link = f"{base}/pwhl/games/{lead.mark.game_id}"
    parts = ["New PWHL record.", records.sentence(lead)]
    if rest:
        parts.append("Also that night:\n" + "\n".join(f"• {also_line(e)}" for e in rest))
    parts.append(f"The game in review: {link}\nThe record book: {base}/pwhl/records")
    parts.append(TAGS)
    return Post(
        kind="record",
        key=f"record-{lead.mark.game_id}",
        title=f"Record: {lead.definition.title.lower()}",
        when=lead.mark.start_utc,
        caption="\n\n".join(parts),
        link=link,
        image=f"/share/record/{lead.mark.game_id}.png",
    )


def queue(
    session: Session, season_id: int | None, base: str, now: datetime | None = None
) -> list[Post]:
    """Everything worth posting right now, newest first."""
    now = now or datetime.now(UTC)
    posts = [record_post(g, base) for g in record_groups(records.load(session), now)]
    posts += [night_post(day, games, base) for day, games in nights(session, now)]
    race = read.playoff_race(session, season_id) if season_id else None
    if race is not None:
        posts.append(race_post(race, base))
    return sorted(posts, key=lambda p: p.when, reverse=True)
