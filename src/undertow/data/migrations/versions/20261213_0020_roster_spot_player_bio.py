"""roster_spot and player_bio: who was on which team each season, and the league's player bios

New tables only. `roster_spot` is filled by the roster sync from now on and, for past seasons,
by a worker backfill (one roster request per team per season, about 30 in all). `player_bio` is
filled by a worker job from the league's player profiles (one request per player, weekly).
Both feed the storylines in content/connections.py.

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-13 18:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "roster_spot",
        sa.Column("season_id", sa.Integer(), sa.ForeignKey("season.id"), nullable=False),
        sa.Column("team_id", sa.Integer(), sa.ForeignKey("pro_team.id"), nullable=False),
        sa.Column("player_id", sa.Integer(), sa.ForeignKey("player.id"), nullable=False),
        sa.Column("position", sa.String(length=1), nullable=True),
        sa.Column(
            "seen_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("season_id", "team_id", "player_id"),
    )
    op.create_index("ix_roster_spot_player", "roster_spot", ["player_id"])
    op.create_table(
        "player_bio",
        sa.Column("player_id", sa.Integer(), sa.ForeignKey("player.id"), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("birth_place", sa.String(length=200), nullable=False, server_default=""),
        sa.Column("nationality", sa.String(length=60), nullable=False, server_default=""),
        sa.Column("bio", sa.Text(), nullable=False, server_default=""),
        sa.PrimaryKeyConstraint("player_id"),
    )


def downgrade() -> None:
    op.drop_table("player_bio")
    op.drop_index("ix_roster_spot_player", table_name="roster_spot")
    op.drop_table("roster_spot")
