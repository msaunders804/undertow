"""game_highlight, highlight_gap, youtube_quota: official highlight videos matched to games

New tables only. Filled by the worker's highlights job (content/highlights_job.py), which reads
the league's and teams' YouTube uploads; only video ids and titles are stored.

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-14 12:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "game_highlight",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("game_id", sa.Integer(), sa.ForeignKey("game.id"), nullable=False),
        sa.Column("video_id", sa.String(length=20), nullable=False),
        sa.Column("channel_key", sa.String(length=20), nullable=False),
        sa.Column("channel_title", sa.String(length=200), nullable=False),
        sa.Column("title", sa.String(length=300), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("duration_seconds", sa.Integer(), nullable=True),
        sa.Column("confidence", sa.String(length=10), nullable=False),
        sa.Column("reason", sa.String(length=300), nullable=False),
        sa.Column("source", sa.String(length=10), nullable=False),
        sa.Column("removed", sa.Boolean(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("game_id", "video_id", name="uq_game_highlight_game_video"),
    )
    op.create_index("ix_game_highlight_video", "game_highlight", ["video_id"])
    op.create_table(
        "highlight_gap",
        sa.Column("game_id", sa.Integer(), sa.ForeignKey("game.id"), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("filled_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("game_id"),
    )
    op.create_table(
        "youtube_quota",
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("units", sa.Integer(), nullable=False),
        sa.Column("calls", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("day"),
    )


def downgrade() -> None:
    op.drop_table("youtube_quota")
    op.drop_table("highlight_gap")
    op.drop_index("ix_game_highlight_video", table_name="game_highlight")
    op.drop_table("game_highlight")
