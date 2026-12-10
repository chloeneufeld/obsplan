"""Database engine/session helpers."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import create_engine, event, inspect, select
from sqlalchemy.orm import sessionmaker

from .models import Base, Meta, SCHEMA_VERSION


def make_engine(path: str | Path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    eng = create_engine(f"sqlite:///{path}", future=True)

    @event.listens_for(eng, "connect")
    def _fk(dbapi_conn, _):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA journal_mode=WAL")
        cur.close()

    return eng


HEAD = "v05"
MIGRATIONS = Path(__file__).parent / "migrations"


def _sql_default(col) -> str:
    d = col.default
    if d is None or not getattr(d, "is_scalar", False):
        return ""
    v = d.arg
    if isinstance(v, bool):
        return f" DEFAULT {int(v)}"
    if isinstance(v, (int, float)):
        return f" DEFAULT {v}"
    if isinstance(v, str):
        return " DEFAULT '" + v.replace("'", "''") + "'"
    return ""


# The 0.1 -> 0.2 difference was purely additive; these are the columns/tables 0.2 added.
_V02_ADDED = {
    "configurations": [("deleted", "BOOLEAN DEFAULT 0")],
    "schedules": [("meta", "JSON")],
    "blocks": [("actual_start_utc", "VARCHAR"), ("actual_end_utc", "VARCHAR")],
    "exposures": [("run_id", "INTEGER REFERENCES runs(id)"), ("night_id", "INTEGER REFERENCES nights(id)"),
                  ("target_id", "INTEGER REFERENCES targets(id)"), ("standard_name", "VARCHAR"), ("object_name", "VARCHAR"),
                  ("ra", "FLOAT"), ("dec", "FLOAT"), ("pa", "FLOAT"), ("stateid", "VARCHAR"), ("statename", "VARCHAR"),
                  ("source", "VARCHAR DEFAULT 'manual'"), ("header", "JSON"), ("created", "DATETIME")],
}
_V02_LOG_NOTES = """CREATE TABLE log_notes (id INTEGER NOT NULL PRIMARY KEY, run_id INTEGER NOT NULL REFERENCES runs(id),
 night_id INTEGER REFERENCES nights(id), block_id INTEGER REFERENCES blocks(id), time_utc VARCHAR NOT NULL,
 kind VARCHAR NOT NULL, seeing_arcsec FLOAT, clouds VARCHAR, text TEXT)"""


def legacy_upgrade_to_v02(engine) -> list[str]:
    """Bring a 0.1 database to the 0.2 layout (additive), so Alembic can take over from 'v02'."""
    done = []
    insp = inspect(engine)
    tables = set(insp.get_table_names())
    with engine.begin() as conn:
        for t, cols in _V02_ADDED.items():
            if t not in tables:
                continue
            have = {c["name"] for c in insp.get_columns(t)}
            for name, ddl in cols:
                if name not in have:
                    conn.exec_driver_sql(f'ALTER TABLE "{t}" ADD COLUMN "{name}" {ddl}')
                    done.append(f"{t}.{name}")
        if "log_notes" not in tables:
            conn.exec_driver_sql(_V02_LOG_NOTES)
            done.append("log_notes")
    return done


def _alembic_cfg(connection):
    from alembic.config import Config
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS))
    cfg.attributes["connection"] = connection
    return cfg


def current_revision(engine) -> str | None:
    from alembic.runtime.migration import MigrationContext
    with engine.connect() as c:
        return MigrationContext.configure(c).get_current_revision()


def backup(path: Path, tag: str) -> Path:
    """Consistent copy of a SQLite database (online backup API) next to the original."""
    import sqlite3
    import datetime as _dt
    path = Path(path)
    folder = path.parent / "backups" / "upgrades" if path.name == "obsplan.sqlite" else path.parent
    folder.mkdir(parents=True, exist_ok=True)
    dst = folder / f"{path.stem}.backup-{tag}-{_dt.datetime.now().strftime('%Y%m%d-%H%M%S')}{path.suffix}"
    src = sqlite3.connect(str(path))
    out = sqlite3.connect(str(dst))
    with out:
        src.backup(out)
    src.close()
    out.close()
    return dst


def init_db(engine) -> dict:
    """Create or upgrade the schema; returns what was done.

    * empty database -> tables from the current models, stamped at head;
    * database from 0.1/0.2 (no Alembic version) -> backup, additive 0.1->0.2
      if needed, stamp 'v02', then Alembic upgrade to head;
    * Alembic-managed database behind head -> backup, then upgrade.
    """
    from alembic import command
    info = dict(created=False, backup=None, legacy=[], upgraded_from=None)
    insp = inspect(engine)
    tables = set(insp.get_table_names())
    db_path = Path(engine.url.database) if engine.url.database else None
    if not tables or tables <= {"alembic_version"}:
        Base.metadata.create_all(engine)
        with engine.begin() as conn:
            command.stamp(_alembic_cfg(conn), HEAD)
        info["created"] = True
    else:
        rev = current_revision(engine)
        if rev != HEAD:
            if db_path and db_path.exists():
                info["backup"] = str(backup(db_path, f"from-{rev or 'v01-v02'}"))
            info["upgraded_from"] = rev or "unversioned (0.1/0.2)"
            if rev is None:
                info["legacy"] = legacy_upgrade_to_v02(engine)
                with engine.begin() as conn:
                    command.stamp(_alembic_cfg(conn), "v02")
            with engine.begin() as conn:
                command.upgrade(_alembic_cfg(conn), HEAD)
    S = sessionmaker(engine, future=True)
    with S() as s:
        m = s.get(Meta, "schema_version")
        if m is None:
            s.add(Meta(key="schema_version", value=str(SCHEMA_VERSION)))
        else:
            m.value = str(SCHEMA_VERSION)
        s.commit()
    return info


def schema_version(engine) -> int | None:
    if "meta" not in inspect(engine).get_table_names():
        return None
    S = sessionmaker(engine, future=True)
    with S() as s:
        m = s.execute(select(Meta).where(Meta.key == "schema_version")).scalar_one_or_none()
        return int(m.value) if m else None


@contextmanager
def session_scope(Session):
    s = Session()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()
