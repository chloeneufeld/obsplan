"""Versioned schema migrations (Alembic).

Revision history:
  v02 — schema of obsplan 0.2 (baseline; databases from 0.1 are first brought
        here by the additive ``legacy_upgrade`` and then stamped)
  v03 — per-run exposure identity (filename uniqueness is now scoped to a
        run) and exposure provenance (slicer, recipe, definition version, match confidence)

New databases are created from the current models and stamped at head.
A copy of the database file is written next to it before any upgrade.
"""
