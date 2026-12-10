"""Check the KCWI position-angle convention against a reduced cube.

The planner assumes ``rotdest = sign * slice_axis_pa + offset`` (see
``geometry`` in the KCWI definition).  A KCWI DRP cube (``*_icube*.fits``)
records the rotator destination (``ROTDEST``) and a celestial WCS; the cube's
spatial axis with the fewest pixels runs *across* the slices, the other runs
*along* them.  This tool measures the sky PA of the slice axis from the WCS
and compares it with what the planner predicts from ``ROTDEST``.

Axes have no head/tail, so the comparison is modulo 180 deg.  Run it on a few
cubes at different rotator angles; a consistent difference gives the offset
(and sign) to put in the definition, after which set
``pa_convention_verified: true``.
"""
from __future__ import annotations

import warnings

import numpy as np
from astropy.io import fits
from astropy.wcs import WCS


def slice_axis_pa_from_cube(path) -> dict:
    with fits.open(path) as hdul:
        hdu = next(h for h in hdul if getattr(h, "data", None) is not None and h.data.ndim >= 2)
        h = hdu.header
        shape = hdu.data.shape
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        w = WCS(h).celestial
    # numpy shape is (..., ny, nx); celestial WCS axes are (x, y)
    ny, nx = shape[-2], shape[-1]
    along = 0 if nx >= ny else 1                # the longer spatial axis runs along the slices
    cx, cy = (nx - 1) / 2, (ny - 1) / 2
    step = np.array([1.0, 0.0]) if along == 0 else np.array([0.0, 1.0])
    c0 = w.pixel_to_world(cx, cy)
    c1 = w.pixel_to_world(cx + 10 * step[0], cy + 10 * step[1])
    pa = float(c0.position_angle(c1).deg) % 360.0
    rot = h.get("ROTDEST", h.get("ROTPOSN"))
    return dict(file=str(path), slice_axis_pa=pa, rotdest=None if rot is None else float(rot),
                rot_keyword="ROTDEST" if "ROTDEST" in h else ("ROTPOSN" if "ROTPOSN" in h else None),
                ifu=h.get("IFUNAM"), spatial_shape=[ny, nx])


def compare(paths, instrument=None) -> list[dict]:
    from ..instruments import get_instrument
    inst = instrument or get_instrument("kcwi")
    rows = []
    for p in paths:
        m = slice_axis_pa_from_cube(p)
        if m["rotdest"] is None:
            m.update(status="no ROTDEST in header")
            rows.append(m)
            continue
        pred = inst.slice_axis_pa_for(m["rotdest"])
        diff = ((m["slice_axis_pa"] - pred + 90) % 180) - 90
        m.update(predicted_slice_axis_pa=pred, difference_deg=round(diff, 2),
                 status="consistent" if abs(diff) < 1.0 else "MISMATCH")
        rows.append(m)
    return rows
