"""KCWI/KCRM spectral coverage model.

Blue: the instantaneous bandpass is taken as the midpoint of Keck's quoted
range for the grating, centered on the central wavelength (or the
nod-and-shuffle bandpass when NAS is in).  Red: band edges are linearly
interpolated between the two (central wavelength -> range) examples Keck
gives for each grating.  Both are then clipped to the grating's total
range and to the 5600 A dichroic.  This is a *nominal* model: it does not
know detector-edge vignetting or exact bandpasses, so lines within
``margin_A`` of a band edge are flagged instead of reported as covered.
"""
from __future__ import annotations

import numpy as np

from ..base import Validation
from ...astronomy.lines import LINES, C_KMS, observed_range


def blue_band(defn: dict, grating: str, cwave: float, nas: bool = False, v: Validation | None = None):
    g = defn["blue_gratings"].get(grating)
    if g is None:
        if v:
            v.error("blue_grating", f"Unknown blue grating {grating!r}", "blue_grating")
        return None
    lo_t, hi_t = g["total_range"]
    if not (lo_t <= cwave <= hi_t):
        if v:
            v.error("blue_cwave", f"{grating} central wavelength {cwave:.0f} Å outside {lo_t}–{hi_t} Å", "blue_cwave")
        return None
    width = g["nas_bandpass_A"] if nas else float(np.mean(g["instantaneous_A"]))
    lo, hi = cwave - width / 2, cwave + width / 2
    clo, chi = max(lo, lo_t), min(hi, hi_t, defn["dichroic_cut_angstrom"])
    if v and (clo > lo or chi < hi):
        v.warn("blue_clipped", f"Blue band clipped to {clo:.0f}–{chi:.0f} Å by grating range/dichroic", "blue_cwave")
    return (float(clo), float(chi))


def red_band(defn: dict, grating: str, cwave: float, v: Validation | None = None):
    g = defn["red_gratings"].get(grating)
    if g is None:
        if v:
            v.error("red_grating", f"Unknown red grating {grating!r}", "red_grating")
        return None
    lo_t, hi_t = g["total_range"]
    (c1, l1, h1), (c2, l2, h2) = sorted(g["examples"])
    if not (lo_t <= cwave <= hi_t):
        if v:
            v.error("red_cwave", f"{grating} central wavelength {cwave:.0f} Å outside {lo_t}–{hi_t} Å", "red_cwave")
        return None
    f = (cwave - c1) / (c2 - c1)
    lo, hi = l1 + f * (l2 - l1), h1 + f * (h2 - h1)
    if v and not (c1 <= cwave <= c2):
        v.warn("red_extrapolated", f"{grating} band extrapolated beyond Keck's examples ({c1}–{c2} Å)", "red_cwave")
    clo, chi = max(lo, lo_t, defn["dichroic_cut_angstrom"]), min(hi, hi_t)
    if v and (clo > lo + 1 or chi < hi - 1):
        v.warn("red_clipped", f"Red band clipped to {clo:.0f}–{chi:.0f} Å", "red_cwave")
    return (float(clo), float(chi))


def line_coverage(bands: dict, z: float, line_keys=None, dv_kms: float = 300.0, margin_A: float = 20.0,
                  convention: str = "air", extra_lines: dict | None = None) -> list[dict]:
    """Where each (redshifted, +/- dv) line falls relative to the arms' bands."""
    keys = list(line_keys) if line_keys else list(LINES)
    rows = []
    catalog = {k: (LINES[k].label, LINES[k].rest(convention)) for k in keys if k in LINES}
    for k, w in (extra_lines or {}).items():
        catalog[k] = (k, float(w))
    for k, (label, rest) in catalog.items():
        lo, hi = observed_range(rest, z, dv_kms)
        obs = rest * (1 + z)
        status, arm = "outside", None
        for name in ("blue", "red"):
            b = bands.get(name)
            if not b:
                continue
            if lo >= b[0] + margin_A and hi <= b[1] - margin_A:
                status, arm = "covered", name
                break
            if hi >= b[0] and lo <= b[1]:
                inside_core = b[0] <= obs <= b[1]
                status, arm = ("edge" if inside_core else "partial"), name
        rows.append(dict(key=k, label=label, rest=round(rest, 2), observed=round(obs, 2),
                         observed_min=round(lo, 2), observed_max=round(hi, 2), status=status, arm=arm))
    return rows


def resolution_summary(defn: dict, slicer: str, blue_grating: str | None, red_grating: str | None,
                       binning: str = "1x1") -> dict:
    out = {}
    spec_bin = int(binning.split("x")[0]) if "x" in binning else 1
    for arm, table, g in (("blue", "blue_gratings", blue_grating), ("red", "red_gratings", red_grating)):
        if not g or g not in defn[table]:
            continue
        gd = defn[table][g]
        R = gd["resolving_power"][slicer]
        out[arm] = dict(grating=g, resolving_power=R, lower_limit=bool(gd.get("resolving_power_is_lower_limit")),
                        velocity_resolution_kms=round(C_KMS / R, 1),
                        dispersion_A_per_pix=gd["dispersion_A_per_pix"] * spec_bin,
                        verified=bool(gd.get("verified")))
    return out
