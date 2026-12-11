"""Exposure-block repeats on pointings and blocks; exposure presets get an explicit sequence.

Revision ID: v05
Revises: v04
"""
import json

import sqlalchemy as sa
from alembic import op

revision = "v05"
down_revision = "v04"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("pointings") as b:
        b.add_column(sa.Column("repeats", sa.Integer, nullable=True))
    with op.batch_alter_table("blocks") as b:
        b.add_column(sa.Column("repeats", sa.Integer, nullable=True))
    # presets: make the old implicit sequence explicit (one block, sky after it) -- totals are unchanged
    from obsplan.instruments.kcwi import normalize_recipe
    conn = op.get_bind()
    for rid, params in conn.execute(sa.text("select id, params from recipes")).fetchall():
        p = json.loads(params) if isinstance(params, str) else (params or {})
        conn.execute(sa.text("update recipes set params = :p where id = :i"), dict(p=json.dumps(normalize_recipe(p)), i=rid))
    # queued blocks used to copy their pointing's preset; un-pin those copies so a block follows its pointing
    # (the effective preset is the same, so nothing changes until the pointing's preset is changed)
    conn.execute(sa.text("""
        update blocks set recipe_id = null
        where pointing_id is not null and recipe_id is not null and (
            recipe_id = (select p.recipe_id from pointings p where p.id = blocks.pointing_id)
            or ((select p.recipe_id from pointings p where p.id = blocks.pointing_id) is null
                and recipe_id = (select min(r.id) from recipes r join schedules s on s.run_id = r.run_id
                                 where s.id = blocks.schedule_id)))"""))


def downgrade():
    with op.batch_alter_table("blocks") as b:
        b.drop_column("repeats")
    with op.batch_alter_table("pointings") as b:
        b.drop_column("repeats")
