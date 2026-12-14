"""The highlights job: find official highlight videos on YouTube and match them to games.

Every 30 minutes the worker reads the uploads of the league's and teams' channels
(`youtube_channels.json`), one `playlistItems.list` call (1 quota unit) per channel, asks the
running time of new candidates (`videos.list`, 1 unit per 50 videos), and stores each video of
20 minutes or less that matches a game (`game_highlight`). Longer ones are the edited full games
the league posts, which are not wanted. It makes no calls when no game has finished in
the last 8 days. Its first run, and `backfill`, read back to the start of the season instead.

It also records each game that reaches 48 hours after its final with nothing to show
(`highlight_gap`), and the day's quota spending (`youtube_quota`), which it logs every run.

By hand (needs YOUTUBE_API_KEY and DATABASE_URL):
    python -m undertow.content.highlights_job resolve @handle ...   # confirm a channel's id
    python -m undertow.content.highlights_job backfill               # read the whole season
    python -m undertow.content.highlights_job report                 # matched, unmatched, low
    python -m undertow.content.highlights_job attach GAME_ID URL     # add a video by hand
    python -m undertow.content.highlights_job remove GAME_ID VIDEO   # hide a video
"""

import argparse
import json
import logging
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
from importlib import resources
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from undertow.content import highlights as hl
from undertow.content.youtube import YouTube, YouTubeError
from undertow.data.models import (
    Game,
    GameHighlight,
    HighlightGap,
    ProTeam,
    Season,
    YoutubeQuota,
)
from undertow.data.models.competition import PWHL_ID

log = logging.getLogger(__name__)

SessionFactory = Callable[[], Session]
PACIFIC = ZoneInfo("America/Los_Angeles")  # YouTube's quota day
DAILY_QUOTA = 10_000
QUOTA_WARN = 0.8
LOOKBACK = timedelta(days=8)  # a normal run reads uploads this far back


@dataclass(frozen=True)
class ChannelConfig:
    key: str  # "league" or a team code
    handle: str
    channel_id: str
    uploads: str
    title: str


@lru_cache(maxsize=1)
def channels() -> tuple[ChannelConfig, ...]:
    raw = resources.files("undertow.content").joinpath("youtube_channels.json").read_text("utf-8")
    return tuple(ChannelConfig(**c) for c in json.loads(raw)["channels"])


def quota_day(now: datetime) -> date:
    return now.astimezone(PACIFIC).date()


def record_quota(session: Session, now: datetime, units: int, calls: int) -> int:
    """Add to today's spending and return today's total."""
    day = quota_day(now)
    stmt = insert(YoutubeQuota).values(day=day, units=units, calls=calls)
    stmt = stmt.on_conflict_do_update(
        index_elements=["day"],
        set_={
            "units": YoutubeQuota.units + stmt.excluded.units,
            "calls": YoutubeQuota.calls + stmt.excluded.calls,
        },
    )
    session.execute(stmt)
    return session.get(YoutubeQuota, day, populate_existing=True).units


def _teams(session: Session) -> tuple[hl.TeamIndex, dict[int, str], dict[str, int]]:
    rows = session.scalars(select(ProTeam).where(ProTeam.competition_id == PWHL_ID)).all()
    index = hl.team_index([hl.TeamName(t.id, t.code, t.name, t.city, t.nickname) for t in rows])
    return index, {t.id: t.code for t in rows}, {t.code: t.id for t in rows}


def season_start(session: Session, now: datetime) -> datetime:
    """The start of the season in progress: its first game that is not preseason."""
    current = session.scalars(
        select(Season).where(Season.competition_id == PWHL_ID, Season.is_current)
    ).first()
    q = select(func.min(Game.start_utc)).where(Game.competition_id == PWHL_ID)
    if current is not None:
        q = q.where(Game.season_id == current.id)
    else:
        q = q.where(Game.start_utc >= now - timedelta(days=200))
    first = session.scalar(q)
    return first or now - LOOKBACK


def _played(session: Session, since: datetime, now: datetime) -> list[hl.GameRef]:
    """Finished games that a video posted since `since` could be for (not preseason)."""
    preseason = select(Season.id).where(Season.name.ilike("%pre%season%"))
    rows = session.execute(
        select(Game.id, Game.home_team_id, Game.away_team_id, Game.start_utc).where(
            Game.competition_id == PWHL_ID,
            Game.status == "final",
            Game.start_utc >= since - hl.WINDOW,
            Game.start_utc <= now,
            Game.season_id.not_in(preseason),
        )
    ).all()
    return [hl.GameRef(*r) for r in rows]


def _has_recent_final(session: Session, now: datetime) -> bool:
    return (
        session.scalar(
            select(func.count())
            .select_from(Game)
            .where(
                Game.competition_id == PWHL_ID,
                Game.status == "final",
                Game.start_utc >= now - LOOKBACK,
                Game.start_utc <= now,
            )
        )
        > 0
    )


# Videos seen to be longer than a highlight, so their running time is not asked again.
_too_long: set[str] = set()


def _store(
    session: Session, game_id: int, ch: ChannelConfig, up, m: hl.Match, seconds: int | None
) -> bool:
    """Store a match once; never revive one removed by hand. True if it is new."""
    stmt = (
        insert(GameHighlight)
        .values(
            game_id=game_id,
            video_id=up.video_id,
            channel_key=ch.key,
            channel_title=ch.title,
            title=up.title[:300],
            published_at=up.published_at,
            duration_seconds=seconds,
            confidence=m.confidence,
            reason=m.reason[:300],
            source="auto",
            removed=False,
        )
        .on_conflict_do_nothing(constraint="uq_game_highlight_game_video")
        .returning(GameHighlight.id)
    )
    return session.execute(stmt).scalar() is not None


def record_gaps(session: Session, now: datetime, since: datetime) -> int:
    """Note each game 48 hours past its final with nothing to show; mark filled ones."""
    shown = {
        gid
        for gid, conf, source in session.execute(
            select(GameHighlight.game_id, GameHighlight.confidence, GameHighlight.source).where(
                GameHighlight.removed.is_(False)
            )
        )
        if source == "manual" or conf == "high"
    }
    gaps = {g.game_id: g for g in session.scalars(select(HighlightGap))}
    new = 0
    for gid, start, final_at in session.execute(
        select(Game.id, Game.start_utc, Game.final_at).where(
            Game.competition_id == PWHL_ID,
            Game.status == "final",
            Game.start_utc >= since,
        )
    ):
        if gid in shown:
            gap = gaps.get(gid)
            if gap is not None and gap.filled_at is None:
                gap.filled_at = now
            continue
        if hl.missing_state(start, final_at, now) == "none" and gid not in gaps:
            session.add(HighlightGap(game_id=gid, recorded_at=now))
            log.info("highlights: none posted for game %s 48 hours after it ended", gid)
            new += 1
    return new


def poll(
    session_factory: SessionFactory,
    youtube: YouTube,
    now: datetime | None = None,
    backfill: bool = False,
) -> str:
    """One run of the job. Returns a short summary for the job log."""
    now = now or datetime.now(UTC)
    with session_factory() as session:
        first_run = session.scalar(select(func.count()).select_from(GameHighlight)) == 0
        backfill = backfill or first_run
        if not backfill and not _has_recent_final(session, now):
            return "no games in the last 8 days: no calls"
        since = season_start(session, now) if backfill else now - LOOKBACK
        index, codes, _ = _teams(session)
        games = _played(session, since, now)
    new_high = new_low = videos = too_long = 0
    failed: list[str] = []
    found: list[tuple[ChannelConfig, object, hl.Match]] = []
    for ch in channels():
        try:
            uploads = youtube.uploads(ch.uploads, since)
        except YouTubeError as exc:
            failed.append(f"{ch.key}: {exc}")
            log.warning("highlights: %s uploads failed: %s", ch.key, exc)
            if "quota" in str(exc).lower():
                break
            continue
        videos += len(uploads)
        for up in uploads:
            parsed = hl.parse_title(up.title, index, up.published_at)
            m = hl.match(parsed, up.published_at, games)
            if m is not None:
                found.append((ch, up, m))
    # Running times, for videos not stored or already turned away: the league also posts
    # edited full games under titles like its highlights', and only highlights are wanted.
    with session_factory() as session:
        stored = set(
            session.scalars(
                select(GameHighlight.video_id).where(
                    GameHighlight.video_id.in_([up.video_id for _, up, _ in found])
                )
            )
        )
    unknown = sorted({up.video_id for _, up, _ in found} - stored - _too_long)
    seconds: dict[str, int] = {}
    if unknown:
        try:
            seconds = youtube.durations(unknown)
        except YouTubeError as exc:
            failed.append(f"durations: {exc}")
            log.warning("highlights: video durations failed: %s", exc)
    with session_factory() as session:
        for ch, up, m in found:
            if up.video_id in stored:
                continue
            length = seconds.get(up.video_id)
            if not hl.short_enough(length):
                if length is not None:
                    _too_long.add(up.video_id)
                    too_long += 1
                continue  # a full game, or no running time yet: try again next run
            if _store(session, m.game_id, ch, up, m, length):
                if m.confidence == "high":
                    new_high += 1
                else:
                    new_low += 1
                    log.info(
                        "highlights: low-confidence match for game %s: %r (%s, %s)",
                        m.game_id,
                        up.title,
                        ch.key,
                        m.reason,
                    )
        session.commit()
    with session_factory() as session:
        gaps = record_gaps(session, now, since)
        today = record_quota(session, now, youtube.units, youtube.calls)
        session.commit()
    log.info(
        "highlights: youtube quota %s units this run, %s of %s today (Pacific day %s)",
        youtube.units,
        today,
        DAILY_QUOTA,
        quota_day(now),
    )
    if today > DAILY_QUOTA * QUOTA_WARN:
        log.warning("highlights: youtube quota at %s of %s today", today, DAILY_QUOTA)
    detail = (
        f"{'backfill ' if backfill else ''}videos={videos} new_high={new_high} "
        f"new_low={new_low} too_long={too_long} gaps={gaps} units={youtube.units} "
        f"today={today}/{DAILY_QUOTA}"
    )
    if failed:
        detail += " failed=" + "; ".join(failed)
    return detail


# ---------------------------------------------------------------- reading and the override


def for_game(session: Session, game_id: int) -> list[hl.Candidate]:
    return [
        hl.Candidate(
            r.video_id,
            r.channel_key,
            r.channel_title,
            r.title,
            r.published_at,
            r.confidence,
            r.source,
            r.removed,
        )
        for r in session.scalars(select(GameHighlight).where(GameHighlight.game_id == game_id))
    ]


def attach(session: Session, game_id: int, url: str, channel_key: str = "league") -> str:
    """Attach a video to a game by hand: shown first, whatever the matching thinks."""
    video_id = hl.video_id_from(url)
    if video_id is None:
        raise ValueError("not a YouTube video address or id")
    if session.get(Game, game_id) is None:
        raise ValueError(f"no game {game_id}")
    title = next((c.title for c in channels() if c.key == channel_key), "")
    values = dict(
        game_id=game_id,
        video_id=video_id,
        channel_key=channel_key,
        channel_title=title,
        title="",
        confidence="high",
        reason="added by hand",
        source="manual",
        removed=False,
    )
    stmt = insert(GameHighlight).values(**values)
    stmt = stmt.on_conflict_do_update(
        constraint="uq_game_highlight_game_video",
        set_={"source": "manual", "removed": False, "confidence": "high"},
    )
    session.execute(stmt)
    return video_id


def remove(session: Session, game_id: int, video: str) -> bool:
    """Hide a video from a game for good (the job will not bring it back)."""
    video_id = hl.video_id_from(video) or video
    row = session.scalars(
        select(GameHighlight).where(
            GameHighlight.game_id == game_id, GameHighlight.video_id == video_id
        )
    ).first()
    if row is None:
        return False
    row.removed = True
    return True


@dataclass(frozen=True)
class Report:
    matched: list[tuple[int, str, str]]  # game, video, channel
    unmatched: list[int]
    low: list[tuple[int, str, str, str]]  # game, title, channel, reason
    gaps: list[int]

    def text(self, labels: dict[int, str]) -> str:
        lines = [
            f"Games matched: {len(self.matched)}",
            f"Games unmatched: {len(self.unmatched)}",
            f"Low-confidence matches (not shown): {len(self.low)}",
            "",
            "Unmatched games:",
        ]
        lines += [f"  {labels.get(g, g)}" for g in self.unmatched] or ["  none"]
        lines += ["", "Low-confidence matches:"]
        lines += [f"  {labels.get(g, g)} | {ch} | {t} | {why}" for g, t, ch, why in self.low] or [
            "  none"
        ]
        return "\n".join(lines)


def report(session: Session, since: datetime, now: datetime) -> tuple[Report, dict[int, str]]:
    codes = {t.id: t.code for t in session.scalars(select(ProTeam))}
    games = session.execute(
        select(Game.id, Game.home_team_id, Game.away_team_id, Game.start_utc).where(
            Game.competition_id == PWHL_ID,
            Game.status == "final",
            Game.start_utc >= since,
            Game.start_utc <= now,
        )
    ).all()
    labels = {
        g: f"{start.astimezone(hl.EASTERN):%b %d} {codes.get(a, a)} at {codes.get(h, h)} ({g})"
        for g, h, a, start in games
    }
    rows = session.scalars(
        select(GameHighlight).where(GameHighlight.game_id.in_(list(labels)))
    ).all()
    by_game: dict[int, list] = defaultdict(list)
    for r in rows:
        by_game[r.game_id].append(r)
    matched, low = [], []
    for g in labels:
        shown = [
            r
            for r in by_game[g]
            if not r.removed and (r.source == "manual" or r.confidence == "high")
        ]
        if shown:
            matched.append((g, shown[0].video_id, shown[0].channel_key))
        low += [(g, r.title, r.channel_key, r.reason) for r in by_game[g] if r.confidence == "low"]
    unmatched = sorted(
        (g for g in labels if g not in {m[0] for m in matched}), key=lambda g: labels[g]
    )
    gaps = [g.game_id for g in session.scalars(select(HighlightGap)) if g.filled_at is None]
    return Report(matched, unmatched, low, gaps), labels


def main(argv: list[str] | None = None) -> None:
    from undertow.config import get_settings
    from undertow.data.session import session_factory

    parser = argparse.ArgumentParser(prog="highlights_job")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("resolve")
    p.add_argument("handles", nargs="+")
    sub.add_parser("backfill")
    sub.add_parser("report")
    p = sub.add_parser("attach")
    p.add_argument("game_id", type=int)
    p.add_argument("url")
    p.add_argument("--channel", default="league")
    p = sub.add_parser("remove")
    p.add_argument("game_id", type=int)
    p.add_argument("video")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    settings = get_settings()
    if args.cmd == "resolve":
        yt = YouTube(settings.youtube_api_key)
        for handle in args.handles:
            c = yt.channel(handle)
            if c is None:
                print(f"{handle}: not found")
            else:
                print(
                    f"{handle}: id={c.channel_id} uploads={c.uploads} title={c.title!r} "
                    f"subscribers={c.subscribers} videos={c.videos}"
                )
        print(f"quota used: {yt.units} units")
        return
    sf = session_factory()
    now = datetime.now(UTC)
    if args.cmd == "backfill":
        print(poll(sf, YouTube(settings.youtube_api_key), now, backfill=True))
        args.cmd = "report"
    if args.cmd == "report":
        with sf() as session:
            rep, labels = report(session, season_start(session, now), now)
        print(rep.text(labels))
        return
    with sf() as session:
        if args.cmd == "attach":
            print("attached", attach(session, args.game_id, args.url, args.channel))
        else:
            print("removed" if remove(session, args.game_id, args.video) else "no such video")
        session.commit()


if __name__ == "__main__":
    main()


@dataclass(frozen=True)
class PageHighlight:
    """What the Game in Review shows: a video, or 'waiting' / 'none' with no video."""

    state: str  # video / waiting / none
    video_id: str = ""
    credit: str = ""
    title: str = ""


def for_page(session: Session, game_id: int, now: datetime | None = None) -> PageHighlight:
    now = now or datetime.now(UTC)
    game = session.get(Game, game_id)
    if game is None:
        return PageHighlight("waiting")
    codes = {
        t.id: t.code
        for t in session.scalars(
            select(ProTeam).where(ProTeam.id.in_([game.home_team_id, game.away_team_id]))
        )
    }
    chosen = hl.best(
        for_game(session, game_id),
        codes.get(game.home_team_id, ""),
        codes.get(game.away_team_id, ""),
    )
    if chosen is not None:
        source = chosen.channel_title or "the PWHL"
        return PageHighlight("video", chosen.video_id, hl.credit(source), chosen.title)
    return PageHighlight(hl.missing_state(game.start_utc, game.final_at, now))
