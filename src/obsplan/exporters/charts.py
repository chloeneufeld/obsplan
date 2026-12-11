"""Finding charts: survey image + true-sky footprints + compass + scale.

Footprints are drawn by projecting their RA/Dec corners through the image
WCS, and the compass arrows are computed from the WCS too, so charts stay
correct if the image is not exactly north-up.
"""
from __future__ import annotations

import datetime as dt
import textwrap

import numpy as np

from ..astronomy.coords import format_ra, format_dec
from ..surveys.render import rgb_image

COLORS = ["#4cc9f0", "#f72585", "#ffd166", "#06d6a0", "#ffffff", "#ff9f1c", "#b8b8ff", "#ef476f"]


def _compass(ax, wcs, x0, y0, length_px):
    from astropy.coordinates import SkyCoord
    import astropy.units as u
    c0 = wcs.pixel_to_world(x0, y0)
    for dlon, dlat, lab in ((0, 1, "N"), (1, 0, "E")):
        c1 = c0.spherical_offsets_by(dlon * 10 * u.arcsec, dlat * 10 * u.arcsec)
        x1, y1 = wcs.world_to_pixel(c1)
        v = np.array([x1 - x0, y1 - y0])
        v = v / np.hypot(*v) * length_px
        ax.annotate("", xy=(x0 + v[0], y0 + v[1]), xytext=(x0, y0),
                    arrowprops=dict(arrowstyle="->", color="w", lw=1.5))
        ax.text(x0 + 1.25 * v[0], y0 + 1.25 * v[1], lab, color="w", ha="center", va="center", fontsize=10)


def finding_chart(cutout, footprints=(), target=None, title=None, info_lines=(), path=None,
                  show_slices=False, scale_arcsec=10.0, kpc_per_arcsec=None, figsize=(8.5, 9.5), dpi=150):
    """Make a finding chart; returns the matplotlib Figure (and saves if ``path``)."""
    import matplotlib
    matplotlib.use("Agg", force=False)
    import matplotlib.pyplot as plt
    from matplotlib.patches import Polygon

    wcs = cutout.wcs
    rgb = rgb_image(cutout)
    ny, nx = cutout.shape
    fig = plt.figure(figsize=figsize, dpi=dpi)
    ax = fig.add_axes([0.04, 0.17, 0.92, 0.78])
    ax.imshow(rgb, origin="lower", interpolation="nearest")
    ax.set_xlim(-0.5, nx - 0.5)
    ax.set_ylim(-0.5, ny - 0.5)
    ax.set_xticks([])
    ax.set_yticks([])
    handles = []
    for i, fp in enumerate(footprints):
        col = fp.meta.get("color") or (("#ffd166" if fp.meta.get("role") == "sky" else COLORS[i % len(COLORS)]))
        ra, dec = fp.corners
        x, y = wcs.wcs_world2pix(ra, dec, 0)
        ls = "--" if fp.meta.get("role") == "sky" else "-"
        poly = Polygon(np.c_[x, y], closed=True, fill=False, ec=col, lw=1.6, ls=ls)
        ax.add_patch(poly)
        cx, cy = wcs.wcs_world2pix([fp.ra], [fp.dec], 0)
        ax.text(cx[0], cy[0], fp.label.split("_")[-1] if fp.label else str(i), color=col, fontsize=8,
                ha="center", va="center", fontweight="bold")
        if show_slices:
            for r, d in fp.slices():
                sx, sy = wcs.wcs_world2pix(r, d, 0)
                ax.add_patch(Polygon(np.c_[sx, sy], closed=True, fill=False, ec=col, lw=0.3, alpha=0.6))
        handles.append((poly, f"{fp.label}  PA={fp.meta.get('rotdest', fp.pa):.1f}°  {fp.meta.get('slicer', '')}"))
    if target is not None:
        tx, ty = wcs.wcs_world2pix([target["ra"]], [target["dec"]], 0)
        ax.plot(tx, ty, "+", color="w", ms=14, mew=1.2)
    # scale bar (bottom right) and compass (top left)
    px = cutout.pixscale
    L = scale_arcsec / px
    x0, y0 = nx * 0.95 - L, ny * 0.05
    ax.plot([x0, x0 + L], [y0, y0], color="w", lw=2)
    ax.text(x0 + L / 2, y0 + ny * 0.015, f'{scale_arcsec:g}"', color="w", ha="center", va="bottom", fontsize=10)
    if kpc_per_arcsec:
        ax.text(x0 + L / 2, y0 - ny * 0.03, f"{scale_arcsec * kpc_per_arcsec:.2f} kpc", color="w",
                ha="center", va="top", fontsize=8)
    _compass(ax, wcs, nx * 0.15, ny * 0.84, min(nx, ny) * 0.07)
    if handles:
        ax.legend([h[0] for h in handles], [h[1] for h in handles], loc="upper right", fontsize=7,
                  framealpha=0.6, facecolor="black", labelcolor="white", edgecolor="0.4")
    t = title or (target["name"] if target else "Finding chart")
    fig.text(0.04, 0.965, t, fontsize=14, fontweight="bold")
    prov = cutout.provenance()
    src = ("no survey image (blank WCS grid)" if cutout.synthetic
           else "GALEX FUV+NUV (via Legacy Surveys viewer)" if prov["layer"] == "galex"
           else f"SDSS {''.join(cutout.bands)} (via Legacy Surveys viewer)" if prov["layer"] == "sdss"
           else f"Legacy Surveys {prov['layer'].replace('ls-', '').upper()} {''.join(cutout.bands)}")
    lines = list(info_lines)
    if target:
        lines.insert(0, f"Target {target['name']}: {format_ra(target['ra'], 2)}  {format_dec(target['dec'], 1, True)} (J2000)")
    for i, fp in enumerate(footprints):
        if i >= 8:
            lines.append(f"... {len(footprints) - 8} more pointings")
            break
        lines.append(f"{fp.label:<16} {format_ra(fp.ra, 2)} {format_dec(fp.dec, 1, True)}  rotdest={fp.meta.get('rotdest', fp.pa):.2f}"
                     + (f"  [{fp.meta['role']}]" if fp.meta.get("role") else ""))
    lines.append(f"Image: {src}; {px:g}\"/pix; {nx}x{ny} px; orientation from WCS.")
    for w in cutout.warnings[:2]:
        lines += textwrap.wrap("Note: " + w, 110)
    lines.append(f"obsplan {dt.datetime.now().strftime('%Y-%m-%d %H:%M')}")
    fig.text(0.04, 0.155, "\n".join(lines), fontsize=7.5, family="monospace", va="top")
    if path:
        fig.savefig(path, dpi=dpi)
        plt.close(fig)
    return fig
