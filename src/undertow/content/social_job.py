"""The worker job that posts to the Facebook Page and to Instagram. The only writer of
`social_post`.

Each run looks at what `content.share.queue` says is worth posting and, for each network that is
switched on, picks at most one post that is due and has not gone out there, and sends it. Each
network has its own mode (`FACEBOOK_MODE`, `INSTAGRAM_MODE`), which decides what "sends" means:

- `off`: nothing goes to that network (with both off, the job is not scheduled at all).
- `preview`: nothing reaches the network. The caption and a link to the picture are emailed to
  `ALERT_EMAIL` (and logged), so the timing and wording can be watched for a while first.
- `live`: the post is published.

The networks keep separate records, so a post that failed on one never holds up the other.
Instagram gets the JPEG version of the picture (it takes no PNG) and a caption whose links read
"link in bio", because links in Instagram captions cannot be tapped.

When a post goes out:
- a broken record, as soon as it is in the queue (the game has ended and its box score is in);
- a night of games, from 8:00 Eastern the next morning;
- the playoff race, from 9:00 Eastern on the day its numbers were made.

Only a record is posted overnight (10pm to 8am Eastern). Each has a shelf life, so switching
the job on never floods the Page with old news. A post is remembered by its key, so it never
goes out twice; a failed one is tried again on later runs, up to `MAX_ATTEMPTS`. A night whose
reviews failed a data check is held back, not posted wrong.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from undertow import notify
from undertow.config import Settings, get_settings
from undertow.content import share
from undertow.content.facebook import FacebookError, FacebookPage, InstagramAccount, Page
from undertow.data.models import SocialPost

log = logging.getLogger(__name__)
EASTERN = ZoneInfo("America/New_York")
MAX_ATTEMPTS = 3
NIGHT_HOUR, RACE_HOUR = 8, 9  # Eastern
DAY_STARTS, DAY_ENDS = 8, 22  # Eastern; only a record is posted outside these hours
SHELF_LIFE = {
    "record": timedelta(hours=36),
    "night": timedelta(hours=30),
    "race": timedelta(days=3),
}
ORDER = {"record": 0, "night": 1, "race": 2}  # when several are due, which goes first
OWNER_ALERT_KEY = "owner-alert"
OWNER_ALERT_EVERY = timedelta(hours=24)

Mailer = Callable[[str, str], bool]  # (subject, text) -> sent


@dataclass(frozen=True)
class Network:
    """What differs between the places we post to."""

    name: str  # "facebook" / "instagram": the `social_post.channel` of real posts
    label: str  # for people: "Facebook Page" / "Instagram"
    mode_setting: str  # the Railway variable that switches it
    fix: str  # what to tell the owner when the token or its permissions fail
    picture: Callable[[str], str]  # site path of the PNG -> the path this network fetches
    caption: Callable[[str], str]

    def mode(self, settings: Settings) -> str:
        return getattr(settings, self.mode_setting.lower())

    def missing(self, settings: Settings) -> str:
        """The settings live posting needs that are empty, as their variable names."""
        if self.name == "facebook":
            needed = ("FACEBOOK_PAGE_ID", "FACEBOOK_PAGE_TOKEN")
        else:
            needed = ("INSTAGRAM_USER_ID", "FACEBOOK_PAGE_TOKEN")
        return " or ".join(n for n in needed if not getattr(settings, n.lower()))

    def client(self, settings: Settings) -> Page:
        if self.name == "facebook":
            return FacebookPage(settings.facebook_page_id, settings.facebook_page_token)
        return InstagramAccount(settings.instagram_user_id, settings.facebook_page_token)


FACEBOOK = Network(
    name="facebook",
    label="Facebook Page",
    mode_setting="FACEBOOK_MODE",
    fix="This usually means the Page access token has expired or lost a permission. Make a new "
    "one, set FACEBOOK_PAGE_TOKEN on the worker service in Railway, and posting resumes on its "
    "own.",
    picture=lambda path: path,
    caption=lambda text: text,
)
INSTAGRAM = Network(
    name="instagram",
    label="Instagram",
    mode_setting="INSTAGRAM_MODE",
    fix="This usually means the Page access token is missing instagram_basic or "
    "instagram_content_publish, or the Instagram account is no longer a professional account "
    "linked to the Page. Fix that, set FACEBOOK_PAGE_TOKEN and INSTAGRAM_USER_ID on the worker "
    "service in Railway, and posting resumes on its own.",
    picture=lambda path: share.jpeg_path(path),
    caption=lambda text: share.instagram_caption(text),
)
NETWORKS = (FACEBOOK, INSTAGRAM)


def channel(mode: str, network: Network = FACEBOOK) -> str:
    """Previews are remembered apart from real posts, so a post that was only previewed still
    goes out once the network is switched to live."""
    return network.name if mode == "live" else f"{network.name}-preview"


def release_time(post: share.Post) -> datetime:
    """The earliest moment this post may go out."""
    if post.kind == "night":
        night = date.fromisoformat(post.key.removeprefix("night-"))
        return datetime.combine(night + timedelta(days=1), time(NIGHT_HOUR), tzinfo=EASTERN)
    if post.kind == "race":
        made = post.when.astimezone(EASTERN)
        return max(post.when, datetime.combine(made.date(), time(RACE_HOUR), tzinfo=EASTERN))
    return post.when


def is_due(post: share.Post, now: datetime) -> bool:
    if post.kind != "record" and not DAY_STARTS <= now.astimezone(EASTERN).hour < DAY_ENDS:
        return False
    start = release_time(post)
    return start <= now <= start + SHELF_LIFE[post.kind]


def held_nights(session: Session, now: datetime) -> set[str]:
    """Keys of game nights that must wait: a review in them failed one of its data checks."""
    return {
        f"night-{day.isoformat()}"
        for day, games in share.nights(session, now)
        if any(r.problems for r in games)
    }


def default_mailer(settings: Settings) -> Mailer:
    def send(subject: str, text: str) -> bool:
        if not settings.email_api_key or not settings.alert_email:
            return False
        return notify.send_alert(settings, subject, text)

    return send


def _preview_text(
    post: share.Post, image_url: str, caption: str, base: str, network: Network
) -> str:
    return (
        f"This is what would have been posted to {network.label} just now. "
        "Nothing was posted.\n\n"
        f"Picture: {image_url}\n\n"
        "Caption:\n"
        "----------\n"
        f"{caption}\n"
        "----------\n\n"
        f"Post it yourself from {base}/share, or set {network.mode_setting}=live in Railway "
        "(worker service) to have these published for you."
    )


def _alert_owner(
    session: Session, mailer: Mailer, now: datetime, problem: str, network: Network = FACEBOOK
) -> None:
    """Tell the owner the token or its permissions need fixing, at most once a day."""
    row = session.scalar(
        select(SocialPost).where(
            SocialPost.channel == network.name, SocialPost.key == OWNER_ALERT_KEY
        )
    )
    if row is not None and now - row.updated_at < OWNER_ALERT_EVERY:
        return
    mailer(
        f"{network.label.split()[0]} posting has stopped",
        f"The worker could not post to {network.label}:\n\n"
        f"{problem}\n\n"
        f"{network.fix} Posts that were missed can still be made by hand from /share.",
    )
    if row is None:
        row = SocialPost(channel=network.name, key=OWNER_ALERT_KEY, kind="alert", status="alert")
        session.add(row)
    row.error, row.updated_at = problem[:1000], now


def run(
    session_factory: sessionmaker,
    settings: Settings | None = None,
    now: datetime | None = None,
    page: Page | None = None,
    mailer: Mailer | None = None,
    instagram: Page | None = None,
) -> str:
    """Send at most one due post to each network that is switched on. Returns a one-line
    summary for `job_run`: Facebook's result as it always read, then Instagram's."""
    settings = settings or get_settings()
    now = now or datetime.now(UTC)
    mailer = mailer or default_mailer(settings)
    parts = []
    if FACEBOOK.mode(settings) in ("preview", "live"):
        parts.append(post_next(session_factory, FACEBOOK, settings, now, page, mailer))
    if INSTAGRAM.mode(settings) in ("preview", "live"):
        result = post_next(session_factory, INSTAGRAM, settings, now, instagram, mailer)
        parts.append(f"instagram {result}")
    return "; ".join(parts) or "off"


def post_next(
    session_factory: sessionmaker,
    network: Network,
    settings: Settings,
    now: datetime,
    client: Page | None,
    mailer: Mailer,
) -> str:
    """Send at most one due post to one network."""
    mode = network.mode(settings)
    base = settings.base_url.rstrip("/")
    predictions_on = settings.predictions_enabled or not settings.is_prod
    season_id = settings.season_ids[0] if settings.season_ids and predictions_on else None
    where = channel(mode, network)

    with session_factory() as session:
        queue = share.queue(session, season_id, base, now)
        due = [p for p in queue if is_due(p, now)]
        if not due:
            return f"{mode}: nothing due"
        held = held_nights(session, now)
        rows = {
            r.key: r
            for r in session.scalars(
                select(SocialPost).where(
                    SocialPost.channel == where, SocialPost.key.in_([p.key for p in due])
                )
            )
        }
        todo = [
            p
            for p in due
            if p.key not in held
            and (
                p.key not in rows
                or (rows[p.key].status == "failed" and rows[p.key].attempts < MAX_ATTEMPTS)
            )
        ]
        if not todo:
            waiting = sum(1 for p in due if p.key in held)
            return f"{mode}: nothing new" + (f", {waiting} held by data checks" if waiting else "")
        post = min(todo, key=lambda p: (ORDER[p.kind], release_time(p)))
        image_url = f"{base}{network.picture(post.image)}"
        caption = network.caption(post.caption)
        row = rows.get(post.key)
        if row is None:
            row = SocialPost(
                channel=where, key=post.key, kind=post.kind, status="failed", attempts=0
            )
            session.add(row)
        row.caption, row.attempts, row.updated_at = caption, row.attempts + 1, now

        if mode == "preview":
            log.info("%s preview: %s\n%s\n%s", network.name, post.key, image_url, caption)
            sent = mailer(
                f"{network.label.split()[0]} post preview: {post.title}",
                _preview_text(post, image_url, caption, base, network),
            )
            row.status, row.error = "preview", ""
            session.commit()
            return f"preview: {post.key}" + ("" if sent else " (logged only, no email)")

        if client is None:
            missing = network.missing(settings)
            if missing:
                session.rollback()
                return f"live: {missing} is not set"
            client = network.client(settings)
        try:
            row.external_id = client.post_photo(image_url, caption)
        except FacebookError as exc:
            row.status, row.error = "failed", f"{exc.code}: {exc}"[:1000]
            if exc.needs_owner:
                row.attempts -= 1  # not this post's fault: try it again once the token is fixed
                _alert_owner(session, mailer, now, str(exc), network)
            session.commit()
            log.error("%s: could not post %s: %s", network.name, post.key, row.error)
            return f"live: failed {post.key} ({row.error[:120]})"
        row.status, row.error = "posted", ""
        session.commit()
        log.info("%s: posted %s as %s", network.name, post.key, row.external_id)
        return f"live: posted {post.key}"
