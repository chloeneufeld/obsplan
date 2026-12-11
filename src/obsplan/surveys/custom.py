"""Your own FITS images (with a sky WCS) as the background of a target's page.

Uploaded files are kept in the data folder, ``<data>/images/target-<id>/``.  For display they are resampled onto
a north-up grid of the size and scale chosen on the page, so footprints, the compass and the scale bar are drawn
the same way as on a survey image, whatever projection or rotation the file uses.  The planner only shows the
image; it never analyses it.
"""
from __future__ import annotations

import io
import json
import re
import warnings
from pathlib import Path

import numpy as np
from astropy.io import fits
from astropy.wcs import WCS, FITSFixedWarning

MAX_BYTES = 200 * 1024 * 1024


def images_dir(data_dir: Path, target_id: int) -> Path:
    return Path(data_dir) / "images" / f"target-{int(target_id)}"


def safe_name(name: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9._+-]+", "_", Path(str(name)).name).strip("._") or "image"
    if not stem.lower().endswith((".fits", ".fit", ".fts", ".fits.gz")):
        stem += ".fits"
    return stem


def load_2d(path) -> tuple[np.ndarray, WCS]:
    """First HDU with a celestial WCS; cubes are collapsed (median) along the non-celestial axes."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", FITSFixedWarning)
        with fits.open(path, memmap=False) as hl:
            for h in hl:
                if h.data is None or getattr(h.data, "ndim", 0) < 2:
                    continue
                try:
                    w = WCS(h.header)
                except Exception:
                    continue
                if not w.has_celestial:
                    continue
                data = np.asarray(h.data, dtype=float)
                cel = w.celestial
                if w.wcs.lng > w.wcs.lat:
                    raise ValueError("Dec axis before RA axis is not supported; save the image with RA first")
                if data.ndim > 2:
                    # numpy axes are reversed w.r.t. WCS axes: collapse everything but the RA/Dec pair
                    keep = {data.ndim - 1 - w.wcs.lng, data.ndim - 1 - w.wcs.lat}
                    other = tuple(i for i in range(data.ndim) if i not in keep)
                    with warnings.catch_warnings():
                        warnings.simplefilter("ignore", RuntimeWarning)
                        data = np.nanmedian(data, axis=other)
                return data, cel
    raise ValueError("no image with a sky (celestial) WCS found in this file")


def describe(path) -> dict:
    data, w = load_2d(path)
    ny, nx = data.shape
    c = w.pixel_to_world(nx / 2 - 0.5, ny / 2 - 0.5)
    scale = float(np.sqrt(abs(np.linalg.det(w.pixel_scale_matrix))) * 3600)
    st = Path(path).stat()
    return dict(name=Path(path).name, nx=int(nx), ny=int(ny), pixscale_arcsec=round(scale, 4),
                center_ra=float(c.ra.deg), center_dec=float(c.dec.deg), bytes=st.st_size, modified=int(st.st_mtime))


def save_upload(folder: Path, filename: str, raw: bytes) -> dict:
    if len(raw) > MAX_BYTES:
        raise ValueError("file larger than 200 MB")
    folder.mkdir(parents=True, exist_ok=True)
    dst = folder / safe_name(filename)
    tmp = dst.with_suffix(dst.suffix + ".part")
    tmp.write_bytes(raw)
    try:
        info = describe(tmp)
    except Exception as e:
        tmp.unlink(missing_ok=True)
        raise ValueError(f"not a usable FITS image: {e}") from e
    tmp.replace(dst)
    info["name"] = dst.name
    return info


def list_images(folder: Path) -> list[dict]:
    if not folder.exists():
        return []
    out = []
    for p in sorted(folder.iterdir()):
        if p.suffix.lower() in (".fits", ".fit", ".fts", ".gz") and not p.name.endswith(".part"):
            try:
                out.append(describe(p))
            except Exception as e:
                out.append(dict(name=p.name, error=str(e)))
    return out


def reproject_to(data: np.ndarray, w_in: WCS, w_out: WCS, shape_out) -> np.ndarray:
    """Bilinear resampling of ``data`` onto the pixel grid of ``w_out`` (NaN outside the input)."""
    from scipy.ndimage import map_coordinates
    ny, nx = shape_out
    yy, xx = np.mgrid[0:ny, 0:nx]
    sky = w_out.pixel_to_world(xx.ravel(), yy.ravel())
    px, py = w_in.world_to_pixel(sky)
    good = np.isfinite(px) & np.isfinite(py)
    out = np.full(px.shape, np.nan)
    d = np.where(np.isfinite(data), data, np.nan)
    filled = np.nan_to_num(d, nan=np.nanmedian(d) if np.isfinite(d).any() else 0.0)
    vals = map_coordinates(filled, [py[good], px[good]], order=1, mode="constant", cval=np.nan)
    inside = (px[good] >= -0.5) & (px[good] <= data.shape[1] - 0.5) & (py[good] >= -0.5) & (py[good] <= data.shape[0] - 0.5)
    vals[~inside] = np.nan
    out[good] = vals
    # keep the input's own blank pixels blank
    nanmask = map_coordinates(np.isnan(d).astype(float), [py[good], px[good]], order=0, mode="constant", cval=1.0)
    tmp = out[good]
    tmp[nanmask > 0.5] = np.nan
    out[good] = tmp
    return out.reshape(ny, nx)


def render_png(arr: np.ndarray, stretch="asinh", pmin=1.0, pmax=99.5, cmap="gray", opaque=True) -> bytes:
    """PNG of ``arr`` (row 0 = bottom, FITS order); NaN is transparent."""
    import matplotlib
    from matplotlib import colormaps
    from PIL import Image
    a = np.array(arr, dtype=float)
    fin = np.isfinite(a)
    if fin.any():
        lo, hi = np.nanpercentile(a[fin], [float(pmin), float(pmax)])
    else:
        lo, hi = 0.0, 1.0
    x = np.clip((a - lo) / max(hi - lo, 1e-12), 0, 1)
    if stretch == "asinh":
        x = np.arcsinh(10 * x) / np.arcsinh(10)
    elif stretch == "log":
        x = np.log10(1 + 999 * x) / 3
    elif stretch == "sqrt":
        x = np.sqrt(x)
    rgba = colormaps.get_cmap(cmap if cmap in colormaps else "gray")(np.nan_to_num(x))
    rgba[..., 3] = np.where(fin, 1.0, 0.0)
    img = Image.fromarray((rgba[::-1] * 255).astype(np.uint8), "RGBA")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()
