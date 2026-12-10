"""Resolve object names to coordinates, velocity, redshift and distance via NED.

Order of operations for ``resolve("NGC 4214")``:

1. NED object lookup (astroquery ``Ned.query_object``): preferred name,
   J2000 position, heliocentric velocity, redshift.
2. NED-D redshift-independent distances (astroquery ``Ned.get_table(name, table='distances')``):
   the median of all listed metric distances (Mpc) and how many there are.
3. If NED-D has none, a Hubble-flow estimate ``v / H0`` (H0 = 70) labeled
   as such.  For very nearby dwarfs this can be badly wrong (peculiar
   velocities): the result always says which method produced it.
4. If NED cannot resolve the name, Sesame (CDS) is tried for coordinates.

Responses are cached in ``<cache>/ned/`` so re-planning works offline.
"""
from __future__ import annotations

import datetime as dt
import io
import json
import re
from dataclasses import asdict, dataclass, field

import numpy as np

from ..settings import settings

H0_DEFAULT = 70.0


@dataclass
class ResolvedObject:
    query: str
    name: str | None = None
    ra: float | None = None
    dec: float | None = None
    velocity_kms: float | None = None
    redshift: float | None = None
    distance_mpc: float | None = None
    distance_method: str | None = None
    distance_n: int = 0
    object_type: str | None = None
    source: str = ""
    retrieved: str = ""
    warnings: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.ra is not None and self.dec is not None

    def to_dict(self):
        return asdict(self)


def _cache_path(name: str):
    d = settings.cache_dir / "ned"
    d.mkdir(parents=True, exist_ok=True)
    return d / (re.sub(r"[^A-Za-z0-9_.+-]", "_", name.strip().lower()) + ".json")


def _col(t, *names, ucd=None):
    """Find a column by any of its known names (NED has renamed them over time), case-insensitively."""
    low = {c.lower(): c for c in t.colnames}
    for n in names:
        if n.lower() in low:
            return low[n.lower()]
    if ucd:
        for c in t.colnames:
            meta = getattr(t[c], "meta", {}) or {}
            if str(meta.get("ucd", "")).lower() == ucd:
                return c
    return None


def _num(v):
    try:
        if v is None or np.ma.is_masked(v):
            return None
        f = float(v)
        return f if np.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def parse_object_table(t, name: str) -> dict:
    """Extract name, position, velocity, redshift and type from a NED object table.

    Current NED columns are ``Object Name, RA, Dec, Redshift (z), cz, Phys Type``; older
    astroquery/NED versions used ``DEC, Velocity, Redshift, Type``.  Both are accepted.
    """
    row = t[0]
    c_name = _col(t, "Object Name", "prefname")
    c_ra, c_dec = _col(t, "RA", "ra"), _col(t, "Dec", "DEC", "dec")
    c_v = _col(t, "cz", "Velocity", "velocity")
    c_z = _col(t, "Redshift (z)", "Redshift", "z")
    c_type = _col(t, "Phys Type", "Type", "ptype")
    get = lambda c: _num(row[c]) if c else None
    ra, dec = get(c_ra), get(c_dec)
    if (ra is None or dec is None) and _col(t, "RA-s") and _col(t, "Dec-s"):
        from astropy.coordinates import SkyCoord
        sc = SkyCoord(str(row[_col(t, "RA-s")]), str(row[_col(t, "Dec-s")]))
        ra, dec = float(sc.ra.deg), float(sc.dec.deg)
    v, z = get(c_v), get(c_z)
    if v is None and z is not None:
        v = round(z * 299792.458, 1)
    typ = str(row[c_type]).strip() if c_type and not np.ma.is_masked(row[c_type]) else None
    return dict(name=str(row[c_name]).strip() if c_name else name, ra=ra, dec=dec, velocity_kms=v, redshift=z,
                object_type=typ or None)


def _ned_object(name: str) -> dict:
    from astroquery.ipac.ned import Ned
    return parse_object_table(Ned.query_object(name), name)


def parse_distance_table(t) -> list[float]:
    """Metric distances (Mpc) from a NED-D table (column ``Distance`` in Mpc, or any 'dist…' column in Mpc)."""
    pick = _col(t, "Distance", "Metric Distance (Mpc)")
    if pick is None:
        for cname in t.colnames:
            low, unit = cname.lower(), str(getattr(t[cname], "unit", "") or "").lower()
            if "dist" in low and ("mpc" in low or "mpc" in unit) and "err" not in low and "unc" not in low:
                pick = cname
                break
    if pick is None:
        return []
    vals = np.array([_num(v) for v in t[pick]], dtype=float)
    vals = vals[np.isfinite(vals) & (vals > 0)]
    return [float(v) for v in vals]


def _ned_distances(name: str) -> list[float]:
    from astroquery.ipac.ned import Ned
    try:
        t = Ned.get_table(name, table="distances")
    except Exception as e:
        if "no" in str(e).lower() and "distance" in str(e).lower():
            return []
        raise
    return parse_distance_table(t)


def resolve(name: str, use_cache: bool = True, h0: float = H0_DEFAULT, offline: bool | None = None) -> ResolvedObject:
    offline = settings.offline if offline is None else offline
    cp = _cache_path(name)
    if use_cache and cp.exists():
        return ResolvedObject(**json.loads(cp.read_text()))
    res = ResolvedObject(query=name, retrieved=dt.datetime.utcnow().isoformat() + "Z")
    if offline:
        res.warnings.append("offline and not cached")
        return res
    try:
        d = _ned_object(name)
        res.name, res.ra, res.dec = d["name"], d["ra"], d["dec"]
        res.velocity_kms, res.redshift, res.object_type = d["velocity_kms"], d["redshift"], d["object_type"]
        res.source = "NED"
    except Exception as e:
        from ..net import describe
        res.warnings.append(f"NED lookup failed: {describe(e, 'NED')}")
        try:
            from astropy.coordinates import SkyCoord
            c = SkyCoord.from_name(name)
            res.name, res.ra, res.dec, res.source = name, float(c.ra.deg), float(c.dec.deg), "Sesame"
        except Exception as e2:
            res.warnings.append(f"Sesame lookup failed: {type(e2).__name__}")
    if res.ok and res.source == "NED":
        try:
            dists = _ned_distances(res.name or name)
            if dists:
                res.distance_mpc = round(float(np.median(dists)), 3)
                res.distance_n = len(dists)
                res.distance_method = f"NED-D median of {len(dists)} redshift-independent distance(s)"
        except Exception as e:
            res.warnings.append(f"NED-D distances unavailable: {type(e).__name__}")
    if res.distance_mpc is None and res.velocity_kms and res.velocity_kms > 0:
        res.distance_mpc = round(res.velocity_kms / h0, 3)
        res.distance_method = f"Hubble flow v/H0 (H0={h0:g}); peculiar velocities not corrected"
    if res.ok:
        cp.write_text(json.dumps(res.to_dict(), indent=1))
    return res


def resolve_many(names, **kw) -> list[ResolvedObject]:
    return [resolve(n, **kw) for n in names]
