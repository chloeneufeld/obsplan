"""Instrument footprints as true sky polygons.

A footprint is defined in the tangent plane at its center (gnomonic/TAN
projection) and deprojected to RA/Dec, so corners are exact on the sphere
at any declination (no "RA/Dec pixel arithmetic").

Geometry convention for a rectangle:
  * ``length`` lies along the position angle ``pa`` (deg E of N);
  * ``width`` lies along ``pa + 90``.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import astropy.units as u
from astropy.coordinates import SkyCoord

ARCSEC = np.pi / (180.0 * 3600.0)


def tangent_to_sky(ra0: float, dec0: float, xi_arcsec, eta_arcsec):
    """Inverse gnomonic projection. xi = east, eta = north (arcsec)."""
    a0, d0 = np.radians(ra0), np.radians(dec0)
    xi = np.asarray(xi_arcsec, float) * ARCSEC
    eta = np.asarray(eta_arcsec, float) * ARCSEC
    rho = np.hypot(xi, eta)
    c = np.arctan(rho)
    sinc, cosc = np.sin(c), np.cos(c)
    with np.errstate(invalid="ignore", divide="ignore"):
        dec = np.where(rho == 0, d0, np.arcsin(cosc * np.sin(d0) + eta * sinc * np.cos(d0) / np.where(rho == 0, 1, rho)))
        ra = a0 + np.arctan2(xi * sinc, rho * np.cos(d0) * cosc - eta * np.sin(d0) * sinc)
    return np.degrees(ra) % 360.0, np.degrees(dec)


def sky_to_tangent(ra0: float, dec0: float, ra, dec):
    """Gnomonic projection about (ra0, dec0); returns (xi_east, eta_north) arcsec."""
    a0, d0 = np.radians(ra0), np.radians(dec0)
    a, d = np.radians(np.asarray(ra, float)), np.radians(np.asarray(dec, float))
    cosc = np.sin(d0) * np.sin(d) + np.cos(d0) * np.cos(d) * np.cos(a - a0)
    xi = np.cos(d) * np.sin(a - a0) / cosc
    eta = (np.cos(d0) * np.sin(d) - np.sin(d0) * np.cos(d) * np.cos(a - a0)) / cosc
    return xi / ARCSEC, eta / ARCSEC


def _rect_tangent(length: float, width: float, pa_deg: float, cx: float = 0.0, cy: float = 0.0):
    """Corners (xi, eta) of a rectangle centered at (cx, cy) in the tangent plane."""
    p = np.radians(pa_deg)
    u_ = np.array([np.sin(p), np.cos(p)])     # unit vector along PA       (east, north)
    v_ = np.array([np.cos(p), -np.sin(p)])    # unit vector along PA + 90  (= east when PA = 0)
    hl, hw = length / 2.0, width / 2.0
    pts = [(+hl, +hw), (+hl, -hw), (-hl, -hw), (-hl, +hw)]
    xs = [cx + a * u_[0] + b * v_[0] for a, b in pts]
    ys = [cy + a * u_[1] + b * v_[1] for a, b in pts]
    return np.array(xs), np.array(ys)


def rectangle_on_sky(ra: float, dec: float, length_arcsec: float, width_arcsec: float, pa_deg: float):
    """RA/Dec arrays (4 corners) of a rectangle on the sky."""
    xi, eta = _rect_tangent(length_arcsec, width_arcsec, pa_deg)
    return tangent_to_sky(ra, dec, xi, eta)


@dataclass
class Footprint:
    """A placed IFU field: outline plus optional slice outlines."""
    ra: float
    dec: float
    pa: float
    length_arcsec: float          # along PA (KCWI: slice length 20.4")
    width_arcsec: float           # across PA (KCWI: slicer width)
    n_slices: int = 0             # slices stacked across the width
    label: str = ""
    meta: dict = field(default_factory=dict)

    @property
    def center(self) -> SkyCoord:
        return SkyCoord(self.ra * u.deg, self.dec * u.deg)

    @property
    def corners(self):
        return rectangle_on_sky(self.ra, self.dec, self.length_arcsec, self.width_arcsec, self.pa)

    def slices(self):
        """List of (ra[4], dec[4]) for every slice (empty if n_slices == 0)."""
        out = []
        if not self.n_slices:
            return out
        sw = self.width_arcsec / self.n_slices
        p = np.radians(self.pa + 90.0)
        for i in range(self.n_slices):
            off = -self.width_arcsec / 2 + sw * (i + 0.5)
            cx, cy = off * np.sin(p), off * np.cos(p)
            xi, eta = _rect_tangent(self.length_arcsec, sw, self.pa, cx, cy)
            out.append(tangent_to_sky(self.ra, self.dec, xi, eta))
        return out

    def contains(self, ra, dec) -> np.ndarray:
        """True where (ra, dec) falls inside the footprint."""
        xi, eta = sky_to_tangent(self.ra, self.dec, ra, dec)
        p = np.radians(self.pa)
        along = xi * np.sin(p) + eta * np.cos(p)
        across = xi * np.cos(p) - eta * np.sin(p)
        return (np.abs(along) <= self.length_arcsec / 2) & (np.abs(across) <= self.width_arcsec / 2)

    @property
    def area_arcsec2(self) -> float:
        return self.length_arcsec * self.width_arcsec

    def to_dict(self, with_slices: bool = False) -> dict:
        ra_c, dec_c = self.corners
        d = dict(ra=self.ra, dec=self.dec, pa=self.pa, length_arcsec=self.length_arcsec,
                 width_arcsec=self.width_arcsec, label=self.label,
                 corners=[[float(a), float(b)] for a, b in zip(ra_c, dec_c)], meta=self.meta)
        if with_slices:
            d["slices"] = [[[float(a), float(b)] for a, b in zip(r, dd)] for r, dd in self.slices()]
        return d
