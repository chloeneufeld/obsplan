"""Observing-night sheets (night_logs).

Revision ID: v04
Revises: v03
"""
import sqlalchemy as sa
from alembic import op

revision = "v04"
down_revision = "v03"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "night_logs",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("run_id", sa.Integer, sa.ForeignKey("runs.id", name="fk_night_logs_run_id_runs"), nullable=False),
        sa.Column("night_id", sa.Integer, sa.ForeignKey("nights.id", name="fk_night_logs_night_id_nights"), nullable=False),
        sa.Column("observers", sa.String, nullable=True),
        sa.Column("telescope", sa.String, nullable=True),
        sa.Column("setups", sa.JSON, nullable=True),
        sa.Column("rows", sa.JSON, nullable=True),
        sa.Column("revision", sa.Integer, nullable=True),
        sa.Column("created", sa.DateTime, nullable=True),
        sa.Column("updated", sa.DateTime, nullable=True),
        sa.UniqueConstraint("night_id", name="uq_night_logs_night"),
    )


def downgrade():
    op.drop_table("night_logs")
