"""Per-run exposure identity (filename no longer unique across runs) and exposure provenance.

Revision ID: v03
Revises: v02
"""
import sqlalchemy as sa
from alembic import op

revision = "v03"
down_revision = "v02"
branch_labels = None
depends_on = None


def upgrade():
    # exposures: drop the global UNIQUE(filename) and add identity + provenance.  SQLite cannot drop an
    # unnamed constraint, so the table is rebuilt from an explicit description of its 0.2 layout.
    nc = {"fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s", "uq": "uq_%(table_name)s_%(column_0_name)s"}
    meta = sa.MetaData(naming_convention=nc)
    old = sa.Table(
        "exposures", meta,
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("block_id", sa.Integer, sa.ForeignKey("blocks.id")),
        sa.Column("pointing_id", sa.Integer, sa.ForeignKey("pointings.id")),
        sa.Column("filename", sa.String),
        sa.Column("arm", sa.String),
        sa.Column("frame_type", sa.String),
        sa.Column("start_utc", sa.String),
        sa.Column("exptime_s", sa.Float),
        sa.Column("airmass", sa.Float),
        sa.Column("quality", sa.String),
        sa.Column("usable_s", sa.Float),
        sa.Column("configuration_id", sa.Integer, sa.ForeignKey("configurations.id")),
        sa.Column("notes", sa.Text),
        sa.Column("run_id", sa.Integer, sa.ForeignKey("runs.id")),
        sa.Column("night_id", sa.Integer, sa.ForeignKey("nights.id")),
        sa.Column("target_id", sa.Integer, sa.ForeignKey("targets.id")),
        sa.Column("standard_name", sa.String),
        sa.Column("object_name", sa.String),
        sa.Column("ra", sa.Float),
        sa.Column("dec", sa.Float),
        sa.Column("pa", sa.Float),
        sa.Column("stateid", sa.String),
        sa.Column("statename", sa.String),
        sa.Column("source", sa.String),
        sa.Column("header", sa.JSON),
        sa.Column("created", sa.DateTime),
    )
    with op.batch_alter_table("exposures", copy_from=old, recreate="always", naming_convention=nc) as b:
        b.add_column(sa.Column("identity_key", sa.String, nullable=True))
        b.add_column(sa.Column("recipe_id", sa.Integer, nullable=True))
        b.add_column(sa.Column("definition_version", sa.String, nullable=True))
        b.add_column(sa.Column("slicer", sa.String, nullable=True))
        b.add_column(sa.Column("match_confidence", sa.String, nullable=True))
        b.add_column(sa.Column("match_reasons", sa.JSON, nullable=True))
    conn = op.get_bind()
    # identity for existing rows: filename where known, else the row id
    conn.exec_driver_sql("UPDATE exposures SET identity_key = COALESCE(filename, 'manual:' || id)")
    conn.exec_driver_sql("UPDATE exposures SET match_confidence = CASE WHEN source = 'fits' THEN 'review' ELSE 'manual' END")
    with op.batch_alter_table("exposures", naming_convention=nc) as b:
        b.create_unique_constraint("uq_exposure_identity", ["run_id", "identity_key"])


def downgrade():
    pass
