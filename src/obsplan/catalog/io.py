"""Target catalog import (CSV / ECSV / whitespace tables) and Keck starlist parsing.

Column names are matched case-insensitively against ``COLUMN_ALIASES``;
anything unrecognized is preserved in the target's ``metadata``.  RA given
as sexagesimal (``hh mm ss`` or ``hh:mm:ss``) is read in hours; numeric RA
in degrees.

A common catalog format (``id,ra,dec,vel,logmsun,dist``) uses 0.0 for
"unknown"; with ``zero_is_missing=True`` (default) zeros in velocity,
distance and stellar-mass columns are imported as empty and reported.
"""
from __future__ import annotations

import io
import re
from pathlib import Path

import numpy as np
from astropy.io import ascii
from astropy.table import Table

from ..astronomy.coords import parse_coord

COLUMN_ALIASES = {
    "name": ["name", "id", "objname", "object", "target", "obj", "source"],
    "ra": ["ra", "ra_deg", "radeg", "raj2000", "ra_j2000", "_raj2000", "alpha"],
    "dec": ["dec", "dec_deg", "decdeg", "dej2000", "decj2000", "dec_j2000", "_dej2000", "delta"],
    "velocity_kms": ["vel", "velocity", "cz", "v", "vhelio", "v_helio", "vel_kms", "velocity_kms"],
    "redshift": ["z", "redshift", "zspec"],
    "distance_mpc": ["dist", "distance", "dist_mpc", "distance_mpc", "d_mpc"],
    "log_mstar": ["logmsun", "logmstar", "log_mstar", "logm", "mstar_log", "lmstar"],
    "priority": ["priority", "prio", "rank"],
    "group": ["group", "sample", "category"],
    "magnitude": ["mag", "vmag", "rmag", "magnitude"],
    "size_arcsec": ["size", "size_arcsec", "diameter", "r_eff", "reff"],
    "notes": ["notes", "note", "comment", "comments"],
}
ZERO_MISSING = {"velocity_kms", "distance_mpc", "log_mstar"}


def _read_table(source) -> Table:
    if isinstance(source, Table):
        return source
    text = None
    if isinstance(source, (str, Path)) and Path(str(source)).exists():
        text = Path(source).read_text()
    elif isinstance(source, bytes):
        text = source.decode()
    else:
        text = str(source)
    text = text.strip("﻿")
    if text.lstrip().startswith("# %ECSV"):
        return Table.read(io.StringIO(text), format="ascii.ecsv")
    first = next((ln for ln in text.splitlines() if ln.strip() and not ln.startswith("#")), "")
    fmt = "csv" if "," in first else ("tab" if "\t" in first else "basic")
    return ascii.read(text, format=fmt, guess=False, fast_reader=False) if fmt != "basic" else ascii.read(text)


def map_columns(colnames) -> dict:
    """{canonical_field: source_column} for recognized columns."""
    low = {c.lower().strip(): c for c in colnames}
    out = {}
    for field, aliases in COLUMN_ALIASES.items():
        for a in aliases:
            if a in low:
                out[field] = low[a]
                break
    return out


def _clean(v):
    if v is None or (np.ma.is_masked(v)):
        return None
    if isinstance(v, (bytes, np.bytes_)):
        v = v.decode()
    if isinstance(v, str):
        v = v.strip()
        return v or None
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (np.floating, float)):
        return None if not np.isfinite(v) else float(v)
    return v


def read_targets(source, mapping: dict | None = None, zero_is_missing: bool = True) -> tuple[list[dict], list[dict]]:
    """Parse a catalog into (targets, issues).

    Each target dict has canonical keys (name, ra, dec, velocity_kms, ...)
    plus ``metadata`` for unrecognized columns.  ``issues`` lists per-row
    problems (row index, level, message) — nothing is silently dropped.
    """
    t = _read_table(source)
    m = dict(map_columns(t.colnames))
    if mapping:
        m.update({k: v for k, v in mapping.items() if v})
    used = set(m.values())
    targets, issues, seen = [], [], {}
    if "ra" not in m or "dec" not in m:
        issues.append(dict(row=None, level="error", message=f"No RA/Dec columns found in {t.colnames}"))
        return [], issues
    for i, row in enumerate(t):
        rec = {f: _clean(row[c]) for f, c in m.items()}
        name = rec.get("name") or f"target_{i + 1}"
        rec["name"] = str(name)
        try:
            c = parse_coord(rec["ra"], rec["dec"])
            rec["ra"], rec["dec"] = float(c.ra.deg), float(c.dec.deg)
        except Exception as e:
            issues.append(dict(row=i, name=name, level="error", message=f"Unparseable coordinates: {e}"))
            continue
        for f in ("velocity_kms", "redshift", "distance_mpc", "log_mstar", "magnitude", "size_arcsec"):
            if rec.get(f) is not None:
                try:
                    rec[f] = float(rec[f])
                except (TypeError, ValueError):
                    issues.append(dict(row=i, name=name, level="warning", message=f"{f}={rec[f]!r} is not numeric; ignored"))
                    rec[f] = None
            if zero_is_missing and f in ZERO_MISSING and rec.get(f) == 0.0:
                rec[f] = None
                issues.append(dict(row=i, name=name, level="info", message=f"{f}=0 treated as unknown"))
        if rec.get("priority") is not None:
            try:
                rec["priority"] = int(float(rec["priority"]))
            except (TypeError, ValueError):
                rec["priority"] = None
        if rec.get("velocity_kms") is not None and rec.get("redshift") is None:
            rec["redshift"] = rec["velocity_kms"] / 299792.458
        rec["metadata"] = {c: _clean(row[c]) for c in t.colnames if c not in used}
        key = rec["name"].lower()
        if key in seen:
            issues.append(dict(row=i, name=name, level="warning", message=f"duplicate name (also row {seen[key]})"))
        seen[key] = i
        targets.append(rec)
    return targets, issues


def preview_table(source, mapping=None) -> dict:
    """What the import dialog shows before committing."""
    t = _read_table(source)
    targets, issues = read_targets(t, mapping)
    return dict(columns=t.colnames, mapping=map_columns(t.colnames) | (mapping or {}),
                n_rows=len(t), targets=targets, issues=issues)


# ------------------------------------------------------------------ Keck starlists
_LINE = re.compile(
    r"^(?P<name>.{1,16}?)\s+(?P<ra>\d{1,2}\s+\d{1,2}\s+\d{1,2}(?:\.\d*)?)\s+"
    r"(?P<dec>[-+]?\d{1,2}\s+\d{1,2}\s+\d{1,2}(?:\.\d*)?)\s+(?P<epoch>\S+)(?P<rest>.*)$")


def parse_starlist(text: str) -> tuple[list[dict], list[dict]]:
    """Parse a Keck starlist into entries and issues (tolerant of extra spaces)."""
    if isinstance(text, Path) or (isinstance(text, str) and "\n" not in text and Path(text).exists()):
        text = Path(text).read_text()
    entries, issues = [], []
    for ln_no, raw in enumerate(text.splitlines(), 1):
        line = raw.rstrip()
        if not line.strip() or line.startswith("#"):
            continue
        body, _, comment = line.partition("#")
        m = _LINE.match(body)
        if not m:
            issues.append(dict(line=ln_no, level="error", message=f"cannot parse: {raw!r}"))
            continue
        name = m["name"].strip()
        try:
            c = parse_coord(f"{m['ra']} {m['dec']}")
        except Exception as e:
            issues.append(dict(line=ln_no, level="error", message=str(e)))
            continue
        kw = dict(re.findall(r"([A-Za-z_]+)=(\S+?)(?=\s|$|[A-Za-z_]+=)", m["rest"]))
        e = dict(name=name, ra=float(c.ra.deg), dec=float(c.dec.deg), epoch=m["epoch"], keywords=kw,
                 comment=comment.strip(), line=ln_no)
        for k, f in (("rotdest", "pa"), ("raoffset", "raoffset"), ("decoffset", "decoffset"), ("vmag", "vmag")):
            if k in kw:
                try:
                    e[f] = float(kw[k])
                except ValueError:
                    issues.append(dict(line=ln_no, level="warning", message=f"bad {k}={kw[k]!r}"))
        if len(name) > 15:
            issues.append(dict(line=ln_no, level="warning", message=f"name {name!r} longer than 15 characters"))
        entries.append(e)
    return entries, issues


_SUFFIX = re.compile(r"^(?P<base>.+?)[_-](?P<suffix>p\d+|sky\d*|on|of|off|os[_-]?\d*|c|offset\d*)$", re.I)


def group_starlist_entries(entries: list[dict]) -> dict:
    """Group pointings by target using name suffixes.

    ``NGC4214_p0`` -> target NGC4214, role science; ``*_sky*``/``*_of``/
    ``*_off`` -> sky; ``*_OS_1`` -> offset star (``raoffset``/``decoffset``
    point to the target).  Unrecognized names become their own target.
    """
    groups: dict[str, list] = {}
    for e in entries:
        m = _SUFFIX.match(e["name"])
        base, suffix = (m["base"], m["suffix"].lower()) if m else (e["name"], "")
        if suffix.startswith("sky") or suffix in {"of", "off"}:
            role = "sky"
        elif suffix.startswith("os") or "raoffset" in e or "decoffset" in e:
            role = "offset"
        else:
            role = "science"
        e = dict(e, role=role, target=base)
        groups.setdefault(base, []).append(e)
    return groups
