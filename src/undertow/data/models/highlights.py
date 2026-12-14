"""Official game highlight videos on YouTube, matched to games (content/highlights.py).

Only the video's id, title and channel are stored: the page embeds YouTube's own player, and no
footage is ever downloaded or hosted here."""

from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from undertow.data import Base


class GameHighlight(Base):
    """A video matched to a game. Every match is kept; the page shows the best public one."""

    __tablename__ = "game_highlight"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    game_id: Mapped[int] = mapped_column(ForeignKey("game.id"))
    video_id: Mapped[str] = mapped_column(String(20))
    channel_key: Mapped[str] = mapped_column(String(20))  # "league" or a team code
    channel_title: Mapped[str] = mapped_column(String(200), default="")
    title: Mapped[str] = mapped_column(String(300), default="")
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    duration_seconds: Mapped[int | None] = mapped_column(Integer)
    confidence: Mapped[str] = mapped_column(String(10))  # high / low
    reason: Mapped[str] = mapped_column(String(300), default="")  # why, for review
    source: Mapped[str] = mapped_column(String(10), default="auto")  # auto / manual
    # Set by the manual override: kept for the record, never shown, never revived by the job.
    removed: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("game_id", "video_id", name="uq_game_highlight_game_video"),
        Index("ix_game_highlight_video", "video_id"),
    )


class HighlightGap(Base):
    """A game that reached 48 hours after its final with no official highlights to show."""

    __tablename__ = "highlight_gap"

    game_id: Mapped[int] = mapped_column(ForeignKey("game.id"), primary_key=True)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # Set if a video turns up later (late posts happen); the row stays as the record.
    filled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class YoutubeQuota(Base):
    """YouTube Data API units spent per quota day (YouTube resets at midnight Pacific)."""

    __tablename__ = "youtube_quota"

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    units: Mapped[int] = mapped_column(Integer, default=0)
    calls: Mapped[int] = mapped_column(Integer, default=0)
