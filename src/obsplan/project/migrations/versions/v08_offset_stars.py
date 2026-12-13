"""An offset star remembers the pointing it leads to; a night remembers which reminders were ticked.

Revision ID: v08
Revises: v07
"""
from alembic import op

revision = "v08"
down_revision = "v07"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE pointings ADD COLUMN offset_for_id INTEGER")
    op.execute("ALTER TABLE nights ADD COLUMN checklist JSON")


def downgrade():
    op.execute("ALTER TABLE pointings DROP COLUMN offset_for_id")
    op.execute("ALTER TABLE nights DROP COLUMN checklist")
