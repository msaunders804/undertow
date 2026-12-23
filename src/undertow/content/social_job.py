"""The worker job that posts to the Facebook Page. The only writer of `social_post`.

Each run looks at what `content.share.queue` says is worth posting, picks at most one post that
is due and has not gone out, and sends it. `FACEBOOK_MODE` decides what "sends" means:

- `off`: the job is not scheduled at all.
- `preview`: nothing reaches Facebook. The caption and a link to the picture are emailed to
  `ALERT_EMAIL` (and logged), so the timing and wording can be watched for a while first.
- `live`: the post is published on the Page.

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
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from undertow import notify
from undertow.config import Settings, get_settings
from undertow.content import share
from undertow.content.facebook import FacebookError, FacebookPage, Page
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
MODES = ("off", "preview", "live")


def status(settings: Settings) -> tuple[bool, str]:
    """(nothing is wrong, one line on what this worker will do about Facebook). Logged when the
    worker starts, so "why is nothing being posted" can be answered from its log. It names which
    settings are missing and never shows a value that is secret."""
    mode = settings.facebook_mode
    if mode not in MODES:
        # The value is not shown: a secret pasted into the wrong box must not reach the log.
        return False, (
            "FACEBOOK_MODE is set to something other than off, preview or live "
            f"({len(mode)} characters): nothing will be posted"
        )
    if mode == "off":
        return True, "off (FACEBOOK_MODE is off or not set on this service)"
    problems = []
    base = settings.base_url.rstrip("/")
    if not base.startswith("https://") or "localhost" in base:
        problems.append(
            f"BASE_URL is {base}, and Facebook can only fetch pictures from the public site"
        )
    if mode == "preview":
        if not settings.email_api_key or not settings.alert_email:
            problems.append("ALERT_EMAIL or the email key is not set, so previews are only logged")
        text = "preview: each post is emailed, nothing reaches Facebook (live does that)"
    else:
        missing = [
            name
            for name, value in (
                ("FACEBOOK_PAGE_ID", settings.facebook_page_id),
                ("FACEBOOK_PAGE_TOKEN", settings.facebook_page_token),
            )
            if not value
        ]
        if missing:
            problems.append(f"{' and '.join(missing)} not set on this service, so nothing posts")
        elif not settings.facebook_page_id.isdigit():
            problems.append("FACEBOOK_PAGE_ID should be the Page's number")
        text = (
            f"live: posting to Page {settings.facebook_page_id or '(none)'}, pictures from {base}"
        )
    return not problems, "; ".join([text, *problems])


def channel(mode: str) -> str:
    """Previews are remembered apart from real posts, so a post that was only previewed still
    goes out once the job is switched to live."""
    return "facebook" if mode == "live" else "facebook-preview"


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


def _preview_text(post: share.Post, image_url: str, base: str) -> str:
    return (
        "This is what would have been posted to the Facebook Page just now. "
        "Nothing was posted.\n\n"
        f"Picture: {image_url}\n\n"
        "Caption:\n"
        "----------\n"
        f"{post.caption}\n"
        "----------\n\n"
        f"Post it yourself from {base}/share, or set FACEBOOK_MODE=live in Railway (worker "
        "service) to have these published for you."
    )


TOKEN_HELP = (
    "This usually means the Page access token has expired or lost a permission. Make a new "
    "one, set FACEBOOK_PAGE_TOKEN on the worker service in Railway, and posting resumes on "
    "its own."
)
OTHER_HELP = (
    "Facebook refused this post for a reason a new token may not fix. The post is tried "
    f"{MAX_ATTEMPTS} times and then left alone; later posts are still tried."
)


def _alert_owner(
    session: Session, mailer: Mailer, now: datetime, problem: str, token: bool = True
) -> None:
    """Tell the owner a post was refused, at most once a day. `token`: the token or its
    permissions need fixing (nothing will post until then)."""
    row = session.scalar(
        select(SocialPost).where(
            SocialPost.channel == "facebook", SocialPost.key == OWNER_ALERT_KEY
        )
    )
    if row is not None and now - row.updated_at < OWNER_ALERT_EVERY:
        return
    mailer(
        "Facebook posting has stopped",
        "The worker could not post to the Facebook Page:\n\n"
        f"{problem}\n\n"
        f"{TOKEN_HELP if token else OTHER_HELP} "
        "Posts that were missed can still be made by hand from /share.",
    )
    if row is None:
        row = SocialPost(channel="facebook", key=OWNER_ALERT_KEY, kind="alert", status="alert")
        session.add(row)
    row.error, row.updated_at = problem[:1000], now


def run(
    session_factory: sessionmaker,
    settings: Settings | None = None,
    now: datetime | None = None,
    page: Page | None = None,
    mailer: Mailer | None = None,
) -> str:
    """Send at most one due post. Returns a one-line summary for `job_run`."""
    settings = settings or get_settings()
    now = now or datetime.now(UTC)
    mode = settings.facebook_mode
    if mode not in ("preview", "live"):
        return "off"
    mailer = mailer or default_mailer(settings)
    base = settings.base_url.rstrip("/")
    predictions_on = settings.predictions_enabled or not settings.is_prod
    season_id = settings.season_ids[0] if settings.season_ids and predictions_on else None
    where = channel(mode)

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
        image_url = f"{base}{post.image}"
        row = rows.get(post.key)
        if row is None:
            row = SocialPost(
                channel=where, key=post.key, kind=post.kind, status="failed", attempts=0
            )
            session.add(row)
        row.caption, row.attempts, row.updated_at = post.caption, row.attempts + 1, now

        if mode == "preview":
            log.info("facebook preview: %s\n%s\n%s", post.key, image_url, post.caption)
            sent = mailer(
                f"Facebook post preview: {post.title}", _preview_text(post, image_url, base)
            )
            row.status, row.error = "preview", ""
            session.commit()
            return f"preview: {post.key}" + ("" if sent else " (logged only, no email)")

        if page is None:
            if not settings.facebook_page_id or not settings.facebook_page_token:
                session.rollback()
                log.warning("facebook: %s is due but %s", post.key, status(settings)[1])
                return "live: FACEBOOK_PAGE_ID or FACEBOOK_PAGE_TOKEN is not set"
            page = FacebookPage(settings.facebook_page_id, settings.facebook_page_token)
        try:
            row.external_id = page.post_photo(image_url, post.caption)
        except FacebookError as exc:
            row.status, row.error = "failed", f"{exc.code}: {exc}"[:1000]
            if exc.needs_owner:
                row.attempts -= 1  # not this post's fault: try it again once the token is fixed
            _alert_owner(session, mailer, now, row.error, token=exc.needs_owner)
            session.commit()
            log.error("facebook: could not post %s: %s", post.key, row.error)
            return f"live: failed {post.key} ({row.error[:120]})"
        row.status, row.error = "posted", ""
        session.commit()
        log.info("facebook: posted %s as %s", post.key, row.external_id)
        return f"live: posted {post.key}"
