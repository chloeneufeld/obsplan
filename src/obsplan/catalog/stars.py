"""Bright stars near a position, for offset stars: Gaia DR3 through VizieR.

A faint target is acquired by centring a bright star nearby and offsetting.  The star's position has to be good
at the time of observing, so positions are moved from the catalog epoch (2016.0) with the star's proper motion.
Results are kept in the cache folder, so a list fetched once is there again without the network.
"""
from __future__ import annotations

import datetime as dt
import json
import math

import numpy as np

from ..settings import settings

GAIA = "I/355/gaiadr3"
EPOCH = 2016.0


def _cache_file(ra, dec, radius_arcsec, gmax):
    d = settings.cache_dir / "gaia"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{ra:.4f}_{dec:+.4f}_{int(radius_arcsec)}_{gmax:.1f}.json"


def rows_from_table(table) -> list[dict]:
    """Stars from a VizieR Gaia DR3 table (columns Source, RA_ICRS, DE_ICRS, Gmag, pmRA, pmDE), as plain numbers.
    Proper motions are mas/yr (pmRA includes cos Dec); a star without one is taken as not moving."""
    out = []
    def num(v):
        if v is None or np.ma.is_masked(v):
            return None
        try:
            f = float(v)
        except (TypeError, ValueError):
            return None
        return f if math.isfinite(f) else None
    for r in table:
        ra, dec, g = num(r["RA_ICRS"]), num(r["DE_ICRS"]), num(r["Gmag"])
        if ra is None or dec is None or g is None:
            continue
        out.append(dict(source_id=str(r["Source"]), ra=ra, dec=dec, gmag=round(g, 2),
                        pmra_mas=num(r["pmRA"]) or 0.0, pmdec_mas=num(r["pmDE"]) or 0.0))
    return out


def at_epoch(star: dict, year: float) -> dict:
    """The star's position at ``year`` (decimal), moved from the catalog epoch by its proper motion."""
    t = year - EPOCH
    dec = star["dec"] + star["pmdec_mas"] * t / 3.6e6
    ra = star["ra"] + star["pmra_mas"] * t / 3.6e6 / max(math.cos(math.radians(star["dec"])), 1e-6)
    return dict(star, ra=ra % 360.0, dec=dec, epoch=round(year, 2))


def nearby_stars(ra: float, dec: float, radius_arcsec: float = 180.0, gmax: float = 17.0, year: float | None = None) -> list[dict]:
    """Gaia DR3 stars brighter than ``gmax`` within ``radius_arcsec`` of a position, brightest first, at ``year``
    (today when not given).  Raises ``RuntimeError`` with a plain message when the catalog cannot be reached."""
    year = year or (dt.date.today().year + dt.date.today().timetuple().tm_yday / 365.25)
    path = _cache_file(ra, dec, radius_arcsec, gmax)
    if path.exists():
        stars = json.loads(path.read_text())
    else:
        if settings.offline:
            raise RuntimeError("Offline mode is on, so the Gaia catalog was not asked. Enter the star's coordinates instead.")
        try:
            import astropy.units as u
            from astropy.coordinates import SkyCoord
            from astroquery.vizier import Vizier
            from ..net import use_system_certificates
            try:
                use_system_certificates()
            except Exception:
                pass
            v = Vizier(columns=["Source", "RA_ICRS", "DE_ICRS", "Gmag", "pmRA", "pmDE"], column_filters={"Gmag": f"<{gmax}"}, row_limit=500)
            v.TIMEOUT = 30
            res = v.query_region(SkyCoord(ra * u.deg, dec * u.deg), radius=radius_arcsec * u.arcsec, catalog=GAIA)
        except Exception as e:                      # no network, a certificate problem, the service is down
            raise RuntimeError(f"The Gaia catalog (VizieR) could not be reached: {type(e).__name__}: {e}. "
                               "Enter the star's coordinates instead.") from e
        stars = rows_from_table(res[0]) if len(res) else []
        path.write_text(json.dumps(stars))
    return sorted((at_epoch(s, year) for s in stars), key=lambda s: s["gmag"])
