"""Baseline: the schema written by obsplan 0.2.

Revision ID: v02
"""
revision = "v02"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    pass   # databases reach this point via create_all (0.2) or the legacy additive upgrade (0.1)


def downgrade():
    pass
