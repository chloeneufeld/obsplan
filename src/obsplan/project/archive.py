"""Portable run archives (JSON) and automatic backups.

Where your data lives
---------------------
* ``<data folder>/obsplan.sqlite`` holds every run; the data folder is yours to
  choose (``obsplan data-dir PATH``, default ``~/obsplan-data``; see
  :mod:`obsplan.settings`).  It sits outside the installed package, so
  ``pip install -U``, deleting the source folder or clearing the browser cache
  never touches it.  The browser only remembers view preferences.
* ``<data folder>/backups/`` (or ``$OBSPLAN_BACKUP_DIR``) receives, automatically:

  - ``runs/<run-name>.json`` — one readable, portable JSON file per run,
    rewritten whenever the run changes; import it with ``obsplan import-run``
    or *Settings → Import run* on any machine and any later obsplan version;
  - ``snapshots/obsplan-<timestamp>.sqlite`` — rolling copies of the whole
    database (the newest 20 plus one per day for 30 days);
  - ``deleted/`` — a JSON archive of every run just before it is deleted.

  Schema upgrades additionally write a backup next to the database first.

The JSON format (``format: obsplan-run``) stores each table's rows with their
original ids; import assigns new ids and remaps every reference, so a run can
be imported next to an existing copy.  Unknown columns (from a newer version)
are ignored and missing ones take their defaults.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import shutil
import sqlite3
from pathlib import Path

from sqlalchemy import DateTime, select, text

from .db import HEAD
from .models import Base

FORMAT = "obsplan-run"
FORMAT_VERSION = 1

# (table, how its rows belong to a run)
ORDER = [
    ("runs", ("id", "run")),
    ("nights", ("run_id", "run")),
    ("night_logs", ("run_id", "run")),
    ("groups", ("run_id", "run")),
    ("targets", ("run_id", "run")),
    ("configurations", ("run_id", "run")),
    ("recipes", ("run_id", "run")),
    ("pointings", ("target_id", "targets")),
    ("sky_links", ("science_id", "pointings")),
    ("schedules", ("run_id", "run")),
    ("blocks", ("schedule_id", "schedules")),
    ("exposures", ("run_id", "run")),
    ("log_notes", ("run_id", "run")),
]
EXTRA_REFS = {("exposures", "recipe_id"): "recipes"}     # id columns without a database FK


def _tables():
    return {t.name: t for t in Base.metadata.sorted_tables}


def _refs(table):
    out = {}
    for c in table.columns:
        for fk in c.foreign_keys:
            out[c.name] = fk.column.table.name
    for (tn, col), ref in EXTRA_REFS.items():
        if tn == table.name:
            out[col] = ref
    return out


def _jsonable(v):
    if isinstance(v, (_dt.datetime, _dt.date)):
        return v.isoformat()
    return v


def slug(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9._-]+", "_", str(name)).strip("_")
    return s or "run"


# ---------------------------------------------------------------------------- export / import
def export_run(engine, run_id: int) -> dict:
    T = _tables()
    out = dict(format=FORMAT, format_version=FORMAT_VERSION, schema=HEAD,
               exported_utc=_dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"), tables={})
    ids = {"run": [run_id]}
    from .. import __version__
    out["obsplan_version"] = __version__
    with engine.connect() as c:
        for name, (col, owner) in ORDER:
            t = T[name]
            parent = ids.get(owner, [])
            rows = [] if not parent else c.execute(select(t).where(t.c[col].in_(parent)).order_by(t.c.id)).mappings().all()
            out["tables"][name] = [{k: _jsonable(v) for k, v in r.items()} for r in rows]
            ids[name] = [r["id"] for r in rows]
    if not out["tables"]["runs"]:
        raise KeyError(f"run {run_id} not found")
    out["run_name"] = out["tables"]["runs"][0]["name"]
    return out


def delete_run_rows(engine, run_id: int) -> dict:
    """Delete a run and everything that belongs to it, children first, in one transaction."""
    T = _tables()
    ids = {"run": [run_id]}
    with engine.connect() as c:
        for name, (col, owner) in ORDER:
            t = T[name]
            parent = ids.get(owner, [])
            ids[name] = [r[0] for r in c.execute(select(t.c.id).where(t.c[col].in_(parent)))] if parent else []
    counts = {}
    with engine.begin() as c:
        # references from rows of this run to other rows of this run (exposures -> blocks, schedules -> parent, ...)
        c.execute(T["configurations"].update().where(T["configurations"].c.id.in_(ids["configurations"])).values(parent_id=None))
        c.execute(T["schedules"].update().where(T["schedules"].c.id.in_(ids["schedules"])).values(parent_id=None))
        for name, _ in reversed(ORDER):
            t = T[name]
            if ids[name]:
                counts[name] = c.execute(t.delete().where(t.c.id.in_(ids[name]))).rowcount
        # sky links pointing *at* a sky field of this run from elsewhere (should not exist, but never block a delete)
        c.execute(T["sky_links"].delete().where(T["sky_links"].c.sky_id.in_(ids["pointings"])))
    return counts


def import_run(engine, data: dict, rename: str | None = None) -> dict:
    """Insert an exported run as a new run; returns {run_id, name, counts}."""
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise ValueError("not an obsplan run archive (expected format 'obsplan-run')")
    if int(data.get("format_version", 0)) > FORMAT_VERSION:
        raise ValueError(f"archive format {data.get('format_version')} is newer than this obsplan supports; upgrade obsplan")
    T = _tables()
    maps = {name: {} for name, _ in ORDER}
    counts = {}
    with engine.begin() as c:
        existing = {r[0] for r in c.execute(text("select name from runs"))}
        for name, _ in ORDER:
            t = T[name]
            refs = _refs(t)
            cols = {col.name: col for col in t.columns}
            rows = sorted(data.get("tables", {}).get(name, []), key=lambda r: r.get("id") or 0)
            n = 0
            for r in rows:
                old = r.get("id")
                vals = {}
                for k, v in r.items():
                    if k == "id" or k not in cols:
                        continue
                    if k in refs and v is not None:
                        v = maps.get(refs[k], {}).get(v)
                        if v is None and not cols[k].nullable:
                            raise ValueError(f"{name}.{k}: reference {r[k]} is not in the archive")
                    elif v is not None and isinstance(cols[k].type, DateTime) and isinstance(v, str):
                        v = _dt.datetime.fromisoformat(v.replace("Z", "+00:00")).replace(tzinfo=None)
                    vals[k] = v
                if name == "runs":
                    base = rename or vals.get("name") or "Imported run"
                    nm, k = base, 1
                    while nm in existing:
                        k += 1
                        nm = f"{base} (imported{'' if k == 2 else ' ' + str(k - 1)})"
                    vals["name"] = nm
                res = c.execute(t.insert().values(**vals))
                maps[name][old] = res.inserted_primary_key[0]
                n += 1
            counts[name] = n
    rid = next(iter(maps["runs"].values()), None)
    if rid is None:
        raise ValueError("archive contains no run")
    with engine.connect() as c:
        nm = c.execute(text("select name from runs where id=:i"), dict(i=rid)).scalar()
    return dict(run_id=rid, name=nm, counts=counts)


def write_json(data: dict, path: Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=1, default=str))
    os.replace(tmp, path)                   # atomic: never a half-written archive
    return path


# ---------------------------------------------------------------------------- backups
def backup_dir(db_path: Path | None = None) -> Path:
    """``$OBSPLAN_BACKUP_DIR``, else ``backups/`` beside the database in your data folder
    (``<name>-backups/`` for a database file with another name)."""
    from ..settings import settings
    if os.environ.get("OBSPLAN_BACKUP_DIR"):
        return Path(os.environ["OBSPLAN_BACKUP_DIR"]).expanduser()
    db_path = Path(db_path) if db_path else settings.db_path
    return db_path.parent / ("backups" if db_path.name == "obsplan.sqlite" else f"{db_path.stem}-backups")


def _run_ids(engine):
    with engine.connect() as c:
        return [r[0] for r in c.execute(text("select id from runs order by id"))]


def _digest(data: dict) -> str:
    import hashlib
    return hashlib.sha1(json.dumps(data["tables"], sort_keys=True, default=str).encode()).hexdigest()


def snapshot_db(db_path: Path, dest_dir: Path, tag: str = "") -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    dst = dest_dir / f"obsplan-{stamp}{('-' + tag) if tag else ''}.sqlite"
    src = sqlite3.connect(str(db_path))
    out = sqlite3.connect(str(dst))
    with out:
        src.backup(out)
    src.close()
    out.close()
    return dst


def prune_snapshots(dest_dir: Path, keep_recent: int = 20, keep_days: int = 30):
    snaps = sorted(dest_dir.glob("obsplan-*.sqlite"), key=lambda p: p.name, reverse=True)
    keep, days = set(snaps[:keep_recent]), set()
    cutoff = (_dt.datetime.now() - _dt.timedelta(days=keep_days)).strftime("%Y%m%d")
    for p in snaps:
        day = p.name[8:16]
        if day >= cutoff and day not in days:
            days.add(day)
            keep.add(p)
    removed = [p for p in snaps if p not in keep]
    for p in removed:
        p.unlink(missing_ok=True)
    return removed


class AutoBackup:
    """Keeps ``backups/`` current; call :meth:`tick` periodically (the web app does every few minutes)."""

    STATE = ".state.json"

    def __init__(self, engine, db_path, directory: Path | None = None, min_snapshot_interval_min: float = 60):
        self.engine, self.db_path = engine, Path(db_path)
        self.dir = Path(directory) if directory else backup_dir(self.db_path)
        self.min_interval = min_snapshot_interval_min * 60
        self.last = None

    def _state(self):
        try:
            return json.loads((self.dir / self.STATE).read_text())
        except Exception:
            return {}

    def _save_state(self, st):
        write_json(st, self.dir / self.STATE)

    def status(self) -> dict:
        st = self._state()
        snaps = sorted((self.dir / "snapshots").glob("obsplan-*.sqlite"), reverse=True) if (self.dir / "snapshots").exists() else []
        runs = sorted((self.dir / "runs").glob("*.json")) if (self.dir / "runs").exists() else []
        return dict(directory=str(self.dir), last_run_export=st.get("last_export"), last_snapshot=st.get("last_snapshot"),
                    snapshots=[dict(name=p.name, bytes=p.stat().st_size) for p in snaps[:30]],
                    run_files=[p.name for p in runs], configured_by_env=bool(os.environ.get("OBSPLAN_BACKUP_DIR")))

    def tick(self, force: bool = False) -> dict:
        """Export changed runs to JSON; snapshot the database if anything changed (at most hourly unless forced)."""
        st = self._state()
        fp_old = st.get("fingerprints", {})
        fp = {}
        now = _dt.datetime.now(_dt.timezone.utc)
        written = []
        names = st.get("files", {})
        for rid_i in _run_ids(self.engine):
            rid = str(rid_i)
            data = export_run(self.engine, rid_i)
            fp[rid] = _digest(data)
            if force or fp_old.get(rid) != fp[rid] or not (self.dir / "runs" / names.get(rid, "-")).is_file():
                fname = f"{slug(data['run_name'])}-{rid}.json"
                if names.get(rid) and names[rid] != fname:
                    (self.dir / "runs" / names[rid]).unlink(missing_ok=True)       # run renamed
                write_json(data, self.dir / "runs" / fname)
                names[rid] = fname
                written.append(fname)
        for rid in set(names) - set(fp):          # deleted runs: their archive lives on in deleted/
            old = self.dir / "runs" / names.pop(rid)
            if old.exists():
                (self.dir / "deleted").mkdir(parents=True, exist_ok=True)
                shutil.move(str(old), str(self.dir / "deleted" / old.name))
        snap = None
        last_snap = st.get("last_snapshot")
        due = force or not last_snap or (now - _dt.datetime.fromisoformat(last_snap)).total_seconds() >= self.min_interval
        if (written or force or not last_snap) and due and self.db_path.exists():
            snap = snapshot_db(self.db_path, self.dir / "snapshots")
            prune_snapshots(self.dir / "snapshots")
            st["last_snapshot"] = now.isoformat(timespec="seconds")
        if written:
            st["last_export"] = now.isoformat(timespec="seconds")
        st.update(fingerprints=fp, files=names)
        self._save_state(st)
        self.last = dict(exported=written, snapshot=snap.name if snap else None)
        return self.last

    def archive_before_delete(self, run_id: int) -> Path:
        data = export_run(self.engine, run_id)
        stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        return write_json(data, self.dir / "deleted" / f"{slug(data['run_name'])}-{run_id}-{stamp}.json")
