"""Coordinate parsing, formatting and rigorous on-sky offsets.

Conventions (used everywhere in obsplan):
  * RA/Dec are ICRS degrees.
  * Offsets are on-sky arcseconds: ``east`` positive toward increasing RA
    (already multiplied by cos Dec), ``north`` positive toward increasing Dec.
  * Position angles are degrees east of north.
"""
from __future__ import annotations

from collections import Counter

import numpy as np
import astropy.units as u
from astropy.coordinates import Angle, SkyCoord


def parse_coord(ra, dec=None) -> SkyCoord:
    """Parse almost anything into a SkyCoord.

    Accepts degrees (numbers or numeric strings), sexagesimal strings with
    spaces or colons (RA in hours), a single combined string
    ("12 15 39.2 +36 19 37", "12:15:39.2, 36:19:37", "183.913 36.327"), or a
    SkyCoord.
    """
    if isinstance(ra, SkyCoord):
        return ra.icrs
    if dec is None:
        return _parse_string(str(ra))
    # each part on its own: a plain number is degrees, anything sexagesimal is hours (RA) / degrees (Dec),
    # so "188.7" with "+12:30:00" works too
    from astropy.coordinates import Angle
    def num(x):
        try:
            return float(x)
        except (TypeError, ValueError):
            return None
    r, d = num(ra), num(dec)
    ra_a = Angle(r, u.deg) if r is not None else Angle(str(ra).strip(), unit=u.hourangle)
    dec_a = Angle(d, u.deg) if d is not None else Angle(str(dec).strip(), unit=u.deg)
    if not (0 <= ra_a.deg < 360):
        raise ValueError(f"RA {ra!r} is outside 0–24 h / 0–360°")
    if abs(dec_a.deg) > 90:
        raise ValueError(f"Dec {dec!r} is outside ±90°")
    return SkyCoord(ra=ra_a, dec=dec_a, frame="icrs")


def _parse_string(s: str) -> SkyCoord:
    s = s.strip()
    if "," in s:
        a, b = (p.strip() for p in s.split(",", 1))
        if " " in a or ":" in a:
            return SkyCoord(f"{a} {b}", unit=(u.hourangle, u.deg), frame="icrs")
        return SkyCoord(float(a) * u.deg, float(b) * u.deg, frame="icrs")
    if ":" in s:
        return SkyCoord(s, unit=(u.hourangle, u.deg), frame="icrs")
    n = Counter(" ".join(s.split()))[" "]
    if n > 1:
        return SkyCoord(" ".join(s.split()), unit=(u.hourangle, u.deg), frame="icrs")
    if n == 1:
        a, b = s.split()
        return SkyCoord(float(a) * u.deg, float(b) * u.deg, frame="icrs")
    raise ValueError(f"Cannot parse coordinates from {s!r}")


def format_ra(ra_deg: float, precision: int = 4) -> str:
    """'HH MM SS.ssss' (rounding carries correctly into minutes/hours; 24h wraps to 00)."""
    s = Angle(ra_deg % 360.0, u.deg).to_string(unit=u.hourangle, sep=" ", precision=precision, pad=True)
    return "00" + s[2:] if s.startswith("24") else s


def format_dec(dec_deg: float, precision: int = 4, plus: bool = False) -> str:
    """'(-)DD MM SS.ssss'; declinations between 0 and -1 keep the '-00' sign."""
    s = Angle(dec_deg, u.deg).to_string(unit=u.deg, sep=" ", precision=precision, pad=True, alwayssign=True)
    if s.startswith("+") and not plus:
        s = s[1:]
    return s


def offset_arcsec(ref: SkyCoord, target: SkyCoord) -> tuple[float, float]:
    """(east, north) arcsec that take you from ``ref`` to ``target``."""
    dlon, dlat = ref.spherical_offsets_to(target)
    return float(dlon.to_value(u.arcsec)), float(dlat.to_value(u.arcsec))


def apply_offset(ref: SkyCoord, east_arcsec: float, north_arcsec: float) -> SkyCoord:
    """Position reached by moving (east, north) arcsec from ``ref``."""
    return ref.spherical_offsets_by(east_arcsec * u.arcsec, north_arcsec * u.arcsec)


def separation_arcsec(a: SkyCoord, b: SkyCoord) -> float:
    return float(a.separation(b).to_value(u.arcsec))


def position_angle_deg(a: SkyCoord, b: SkyCoord) -> float:
    """PA (deg E of N) of ``b`` as seen from ``a``, in [0, 360)."""
    return float(a.position_angle(b).to_value(u.deg)) % 360.0


def normalize_pa(pa: float) -> float:
    return float(np.mod(pa, 360.0))
