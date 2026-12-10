"""RGB rendering of grz cutouts (Lupton-style asinh, as in the Legacy viewer).

``sdss_rgb``/``dr2_rgb`` are the observer's existing ``rgb_imgs.py``
functions, kept numerically identical (scales g=(2,6.0), r=(1,3.4),
z=(0,2.2), m=0.02, Q=20) so charts look the same as before.
"""
from __future__ import annotations

import io

import numpy as np

DR2_SCALES = dict(g=(2, 6.0), r=(1, 3.4), z=(0, 2.2))


def sdss_rgb(imgs, bands, scales=None, m=0.02, qval=20):
    rgbscales = {"u": (2, 1.5), "g": (2, 2.5), "r": (1, 1.5), "i": (0, 1.0), "z": (0, 0.4)}
    if scales is not None:
        rgbscales.update(scales)
    I = 0
    for img, band in zip(imgs, bands):
        plane, scale = rgbscales[band]
        I = I + np.maximum(0, img * scale + m)
    I = I / len(bands)
    fI = np.arcsinh(qval * I) / np.sqrt(qval)
    I = I + (I == 0.0) * 1e-6
    H, W = I.shape
    rgb = np.zeros((H, W, 3), np.float32)
    for img, band in zip(imgs, bands):
        plane, scale = rgbscales[band]
        rgb[:, :, plane] = (img * scale + m) * fI / I
    return np.clip(rgb, 0, 1)


def dr2_rgb(rimgs, bands, scales=DR2_SCALES, m=0.02, qval=20):
    return sdss_rgb(rimgs, bands, scales, m, qval)


def rgb_image(cutout, stretch: str = "lupton", q: float = 20, m: float = 0.02) -> np.ndarray:
    """(ny, nx, 3) float image with origin at the lower-left (FITS order)."""
    data = np.nan_to_num(cutout.data)
    if getattr(cutout, "rgb", False):
        return np.clip(np.moveaxis(data, 0, -1), 0, 1).astype(np.float32)
    if cutout.synthetic:
        return np.full(data.shape[-2:] + (3,), 0.06, np.float32)
    bands = [b for b in cutout.bands if b in "ugriz"]
    if stretch == "lupton" and set(bands) >= {"g", "r", "z"}:
        idx = [cutout.bands.index(b) for b in ("g", "r", "z")]
        return dr2_rgb([data[i] for i in idx], ["g", "r", "z"], m=m, qval=q)
    if stretch == "lupton" and set(bands) >= {"g", "r", "i"}:          # SDSS
        idx = [cutout.bands.index(b) for b in ("g", "r", "i")]
        return sdss_rgb([data[i] for i in idx], ["g", "r", "i"], m=m, qval=q)
    img = data.mean(axis=0)
    lo, hi = np.percentile(img, [1, 99.7])
    g = np.clip((img - lo) / max(hi - lo, 1e-12), 0, 1)
    g = np.arcsinh(10 * g) / np.arcsinh(10)
    return np.repeat(g[..., None], 3, axis=2).astype(np.float32)


def save_png(rgb: np.ndarray, path=None) -> bytes:
    """Write RGB (origin lower-left) as a PNG with north up; returns bytes."""
    import matplotlib.image as mpimg
    buf = io.BytesIO()
    mpimg.imsave(buf, np.flipud(rgb), format="png")
    b = buf.getvalue()
    if path:
        with open(path, "wb") as f:
            f.write(b)
    return b
