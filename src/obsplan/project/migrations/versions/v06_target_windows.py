"""Science blocks become windows of the night for a whole target.

Adds ``blocks.target_id``.  Blocks that scheduled single pointings are merged into target windows when the
database is opened (``Project._convert_pointing_blocks``), which also covers runs imported from older archives.

Revision ID: v06
Revises: v05
"""
from alembic import op

revision = "v06"
down_revision = "v05"
branch_labels = None
depends_on = None


def upgrade():
    # a plain ADD COLUMN: rebuilding the table (batch mode) is refused while frames and notes refer to its rows
    op.execute("ALTER TABLE blocks ADD COLUMN target_id INTEGER REFERENCES targets(id)")


def downgrade():
    op.execute("ALTER TABLE blocks DROP COLUMN target_id")
