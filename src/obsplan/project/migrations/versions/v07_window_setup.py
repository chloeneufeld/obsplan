"""A window can be limited to some of its target's pointings (and, through the existing ``configuration_id``,
observed in a setup of its own).

Revision ID: v07
Revises: v06
"""
from alembic import op

revision = "v07"
down_revision = "v06"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE blocks ADD COLUMN only_pointings JSON")


def downgrade():
    op.execute("ALTER TABLE blocks DROP COLUMN only_pointings")
