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
import shutil
import warnings
from pathlib import Path

import numpy as np
from astropy.io import fits
from astropy.wcs import WCS, FITSFixedWarning

EXTS = (".fits", ".fit", ".fts", ".fits.gz", ".fits.fz", ".fz")
MAX_PLANES = 40                # at most this many planes of a cube are read for one picture, spread evenly over the range
COMBINE = ("mean", "sum", "median", "max")


def images_dir(data_dir: Path, target_id: int) -> Path:
    return Path(data_dir) / "images" / f"target-{int(target_id)}"


def safe_name(name: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9._+-]+", "_", Path(str(name)).name).strip("._") or "image"
    if not stem.lower().endswith(EXTS):
        stem += ".fits"
    return stem


def _sky_hdu(hl):
    """The first HDU holding an image with a sky WCS: ``(hdu, celestial WCS, numpy axis of x, numpy axis of y)``.
    Only headers are read."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", FITSFixedWarning)
        for h in hl:
            shape = getattr(h, "shape", None) or ()
            if len(shape) < 2:
                continue
            try:
                w = WCS(h.header)
            except Exception:
                continue
            if not w.has_celestial:
                continue
            if w.wcs.lng > w.wcs.lat:
                raise ValueError("Dec axis before RA axis is not supported; save the image with RA first")
            nd = len(shape)
            return h, w.celestial, nd - 1 - w.wcs.lng, nd - 1 - w.wcs.lat           # numpy axes run opposite to WCS axes
    raise ValueError("no image with a sky (celestial) WCS found in this file")


def _open(path):
    """Open without reading the pixels.  Scaling (BSCALE/BZERO/BLANK) is applied by :func:`_read` to the part
    that is used; astropy cannot memory-map a file when it applies the scaling itself."""
    return fits.open(path, memmap=True, do_not_scale_image_data=True)


def _read(h, index):
    """Part of an HDU's image without loading the rest.  A plain image is memory-mapped, so only the pixels asked
    for are touched; a tile-compressed image is read with ``section``, which unpacks only the tiles needed."""
    ways = [lambda: h.data[index], lambda: h.section[index]]
    if isinstance(h, fits.CompImageHDU):
        ways.reverse()
    try:
        raw = np.asarray(ways[0]())
    except Exception:
        raw = np.asarray(ways[1]())
    out = raw.astype(np.float32)
    hd = h.header
    if raw.dtype.kind in "iu":
        if hd.get("BLANK") is not None:
            out[raw == hd["BLANK"]] = np.nan
        if hd.get("BSCALE", 1) != 1 or hd.get("BZERO", 0) != 0:
            out = out * np.float32(hd.get("BSCALE", 1)) + np.float32(hd.get("BZERO", 0))
    return out


def _plane_axis(shape, xax, yax):
    """The numpy axis along which a cube has its planes (the longest axis that is not on the sky), or ``None``."""
    other = [i for i in range(len(shape)) if i not in (xax, yax) and shape[i] > 1]
    return max(other, key=lambda i: shape[i]) if other else None


def cube_axis(h, xax, yax) -> dict | None:
    """For a cube: the number of planes and what the plane axis measures, from the header (a linear axis:
    value of plane i = ``first + i * step``).  Velocities are given in km/s and wavelengths in Å."""
    ax = _plane_axis(h.shape, xax, yax)
    if ax is None:
        return None
    k, hd = len(h.shape) - ax, h.header                      # FITS axis number
    ctype, unit = str(hd.get(f"CTYPE{k}", "")).strip(), str(hd.get(f"CUNIT{k}", "")).strip()
    step = hd.get(f"CDELT{k}", hd.get(f"CD{k}_{k}"))
    out = dict(planes=int(h.shape[ax]), ctype=ctype, label="", unit="", first=None, step=None)
    if step in (None, 0) or hd.get(f"CRVAL{k}") is None:
        return out
    first = float(hd[f"CRVAL{k}"]) + (1 - float(hd.get(f"CRPIX{k}", 1))) * float(step)
    step, kind = float(step), ctype.split("-")[0].upper()
    scale = {"m/s": 1e-3, "m s-1": 1e-3, "m": 1e10, "nm": 10.0, "um": 1e4}.get(unit.lower() if unit != "m" else "m")
    if kind in ("VOPT", "VRAD", "VELO", "VELOCITY", "FELO") and scale == 1e-3:
        first, step, unit = first * 1e-3, step * 1e-3, "km/s"
    elif kind in ("WAVE", "AWAV", "LAMBDA") and scale and scale != 1e-3:
        first, step, unit = first * scale, step * scale, "Å"
    elif unit.lower() in ("angstrom", "angstroms"):
        unit = "Å"
    label = {"VOPT": "v", "VRAD": "v", "VELO": "v", "VELOCITY": "v", "FELO": "v", "WAVE": "λ", "AWAV": "λ", "LAMBDA": "λ",
             "FREQ": "ν"}.get(kind, ctype or "")
    out.update(label=label, unit=unit, first=first, step=step)
    return out


def _plane(h, xax, yax, ys, xs, planes=None, how="mean"):
    """A 2-D sky image for the given y and x slices.  Of a cube: ``planes=(first, last)`` (0-based, inclusive)
    combined with ``how`` (mean, sum, median or max); a single plane is returned as it is.  Without ``planes`` the
    whole cube is collapsed to its median.  At most MAX_PLANES planes are read, spread evenly over the range."""
    shape = h.shape
    other = [i for i in range(len(shape)) if i not in (xax, yax)]

    def at(pick):
        idx = [0] * len(shape)
        idx[yax], idx[xax] = ys, xs
        for i, v in pick.items():
            idx[i] = int(v)
        return _read(h, tuple(idx))
    if not other:
        return at({})
    long_ax = max(other, key=lambda i: shape[i])
    mid = {i: shape[i] // 2 for i in other if i != long_ax}
    n = shape[long_ax]
    if planes is None:
        p0, p1, how = 0, n - 1, "median"
    else:
        p0, p1 = sorted(min(max(int(v), 0), n - 1) for v in planes)
    picks = np.unique(np.linspace(p0, p1, min(p1 - p0 + 1, MAX_PLANES)).astype(int))
    if len(picks) == 1:
        return at({**mid, long_ax: picks[0]})
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        if how == "median":
            return np.nanmedian(np.stack([at({**mid, long_ax: k}) for k in picks]), axis=0)
        acc = cnt = None                                   # one plane in memory at a time
        for k in picks:
            a = at({**mid, long_ax: k})
            ok = np.isfinite(a)
            if acc is None:
                acc = np.where(ok, a, -np.inf if how == "max" else 0).astype(np.float32)
                cnt = ok.astype(np.int32)
            elif how == "max":
                np.maximum(acc, np.where(ok, a, -np.inf), out=acc)
                cnt += ok
            else:
                acc += np.where(ok, a, 0)
                cnt += ok
        if how == "max":
            return np.where(cnt > 0, acc, np.nan).astype(np.float32)
        mean = np.where(cnt > 0, acc / np.maximum(cnt, 1), np.nan).astype(np.float32)
        return mean * np.float32(p1 - p0 + 1) if how == "sum" else mean


def load_2d(path) -> tuple[np.ndarray, WCS]:
    """The whole sky image of a file and its WCS (cubes collapsed).  For display use :func:`resample`, which
    reads only what the view needs."""
    with _open(path) as hl:
        h, cel, xax, yax = _sky_hdu(hl)
        return _plane(h, xax, yax, slice(None), slice(None)), cel


def describe(path) -> dict:
    """Size, scale and center, from the header alone (fast for a file of any size)."""
    path = Path(path)
    with _open(path) as hl:
        h, w, xax, yax = _sky_hdu(hl)
        nx, ny = h.shape[xax], h.shape[yax]
        cube = cube_axis(h, xax, yax)
    c = w.pixel_to_world(nx / 2 - 0.5, ny / 2 - 0.5)
    scale = float(np.sqrt(abs(np.linalg.det(w.pixel_scale_matrix))) * 3600)
    st = path.stat()
    return dict(name=path.name, nx=int(nx), ny=int(ny), pixscale_arcsec=round(scale, 4),
                center_ra=float(c.ra.deg), center_dec=float(c.dec.deg), bytes=st.st_size, modified=int(st.st_mtime),
                cube=cube)


# ---------------------------------------------------------------- which images a target has
# Two kinds: copies kept in the target's folder, and links to files that stay where they are (for large files).
def _links(folder: Path) -> dict:
    try:
        return json.loads((folder / "links.json").read_text())
    except (OSError, ValueError):
        return {}


def _save_links(folder: Path, links: dict):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "links.json").write_text(json.dumps(links, indent=1))


def resolve(folder: Path, name: str) -> Path | None:
    """The file behind an image name: a linked path, or the copy in the folder; ``None`` if there is no such image."""
    name = safe_name(name)
    link = _links(folder).get(name)
    p = Path(link) if link else folder / name
    return p if link or p.exists() else None


def save_upload(folder: Path, filename: str, stream) -> dict:
    """Copy an uploaded file into the folder.  ``stream`` is bytes or a file object; it is written in pieces, so
    the size of the file does not matter for memory."""
    folder.mkdir(parents=True, exist_ok=True)
    dst = folder / safe_name(filename)
    tmp = dst.with_suffix(dst.suffix + ".part")
    with open(tmp, "wb") as f:
        if isinstance(stream, (bytes, bytearray)):
            f.write(stream)
        else:
            shutil.copyfileobj(stream, f, 4 * 1024 * 1024)
    try:
        describe(tmp)
    except Exception as e:
        tmp.unlink(missing_ok=True)
        raise ValueError(f"not a usable FITS image: {e}") from e
    tmp.replace(dst)
    links = _links(folder)
    if links.pop(dst.name, None) is not None:                  # a copy replaces a link of the same name
        _save_links(folder, links)
    return describe(dst)


def link_file(folder: Path, path: str) -> dict:
    """Use a FITS file where it is, without copying it."""
    p = Path(str(path).strip().strip('"').strip("'")).expanduser()
    if not p.is_absolute():
        raise ValueError("give the full path of the file, starting with / or ~")
    if not p.is_file():
        raise ValueError(f"no file at {p}")
    try:
        info = describe(p)
    except Exception as e:
        raise ValueError(f"not a usable FITS image: {e}") from e
    name, links, k = safe_name(p.name), _links(folder), 2
    while (name in links and links[name] != str(p)) or (folder / name).exists():
        name = safe_name(f"{p.name.split('.')[0]}_{k}{''.join(p.suffixes)}")
        k += 1
    links[name] = str(p)
    _save_links(folder, links)
    return dict(info, name=name, linked=True, path=str(p))


def remove(folder: Path, name: str) -> bool:
    """Forget an image.  A copy is deleted; a linked file is left alone."""
    name = safe_name(name)
    links = _links(folder)
    if name in links:
        del links[name]
        _save_links(folder, links)
        return True
    p = folder / name
    if p.exists():
        p.unlink()
        return True
    return False


def list_images(folder: Path) -> list[dict]:
    out = []
    if folder.exists():
        for p in sorted(folder.iterdir()):
            if p.name.lower().endswith(EXTS) and not p.name.endswith(".part"):
                try:
                    out.append(dict(describe(p), linked=False))
                except Exception as e:
                    out.append(dict(name=p.name, linked=False, error=str(e)))
    for name, path in sorted(_links(folder).items()):
        try:
            out.append(dict(describe(path), name=name, linked=True, path=path))
        except Exception as e:
            out.append(dict(name=name, linked=True, path=path,
                            error=f"not found at {path}" if not Path(path).exists() else str(e)))
    return out


# ---------------------------------------------------------------- resampling for display
def _interp(sub: np.ndarray, sy, sx, shape_out) -> np.ndarray:
    """Bilinear values of ``sub`` at fractional positions (sy, sx); NaN outside it and where it is blank."""
    from scipy.ndimage import map_coordinates
    out = np.full(sx.shape, np.nan)
    good = np.isfinite(sx) & np.isfinite(sy)
    if sub.size and good.any():
        d = np.where(np.isfinite(sub), sub, np.nan)
        filled = np.nan_to_num(d, nan=np.nanmedian(d) if np.isfinite(d).any() else 0.0)
        vals = map_coordinates(filled, [sy[good], sx[good]], order=1, mode="nearest")
        inside = (sx[good] >= -0.5) & (sx[good] <= sub.shape[1] - 0.5) & (sy[good] >= -0.5) & (sy[good] <= sub.shape[0] - 0.5)
        blank = map_coordinates(np.isnan(d).astype(float), [sy[good], sx[good]], order=0, mode="constant", cval=1.0) > 0.5
        vals[~inside | blank] = np.nan
        out[good] = vals
    return out.reshape(shape_out)


GRID_STEP = 32                 # the WCS is evaluated on every 32nd pixel of the view and interpolated between


def _grid_in(w_in: WCS, w_out: WCS, shape_out):
    """For every pixel of the view, its (x, y) position in the image.  The exact transformation is computed on a
    coarse lattice and interpolated linearly in between, which is exact for shift, rotation and scale and far
    below a pixel for the curvature of a projection over a field this size."""
    from scipy.ndimage import map_coordinates
    ny, nx = shape_out
    if max(ny, nx) <= 8 * GRID_STEP:
        yy, xx = np.mgrid[0:ny, 0:nx]
        px, py = w_in.world_to_pixel(w_out.pixel_to_world(xx.ravel(), yy.ravel()))
        return np.asarray(px, dtype=float), np.asarray(py, dtype=float)
    gy, gx = np.arange(0, ny + GRID_STEP, GRID_STEP), np.arange(0, nx + GRID_STEP, GRID_STEP)
    cy, cx = np.meshgrid(gy, gx, indexing="ij")
    px, py = w_in.world_to_pixel(w_out.pixel_to_world(cx.ravel(), cy.ravel()))
    yy, xx = np.mgrid[0:ny, 0:nx].astype(np.float32) / GRID_STEP
    out = []
    for c in (px, py):
        c = np.asarray(c, dtype=float).reshape(cy.shape)
        if not np.isfinite(c).all():                       # part of the view is off the projection: no shortcut
            yy, xx = np.mgrid[0:ny, 0:nx]
            px, py = w_in.world_to_pixel(w_out.pixel_to_world(xx.ravel(), yy.ravel()))
            return np.asarray(px, dtype=float), np.asarray(py, dtype=float)
        out.append(map_coordinates(c, [yy, xx], order=1, mode="nearest").ravel())
    return out[0], out[1]


def reproject_to(data: np.ndarray, w_in: WCS, w_out: WCS, shape_out) -> np.ndarray:
    """Bilinear resampling of an array onto the pixel grid of ``w_out`` (NaN outside the input)."""
    px, py = _grid_in(w_in, w_out, shape_out)
    return _interp(np.asarray(data, dtype=float), py, px, shape_out)


def resample(path, w_out: WCS, shape_out, planes=None, how="mean") -> np.ndarray:
    """A file's image on the grid of ``w_out``, reading only the part of the file the view covers; of a cube, the
    planes asked for (see :func:`_plane`).  When the view
    is coarser than the image, every n-th pixel is read, so a wide view of a very large image stays quick.  The
    work is done in bands of rows to keep memory near the size of the picture itself."""
    from scipy.ndimage import map_coordinates
    ny, nx = shape_out
    out = np.full((ny, nx), np.nan, dtype=np.float32)
    with _open(path) as hl:
        h, cel, xax, yax = _sky_hdu(hl)
        nx_in, ny_in = h.shape[xax], h.shape[yax]
        # where the view falls in the image, exactly, on a coarse lattice (see _grid_in)
        gy, gx = np.arange(0, ny + GRID_STEP, GRID_STEP), np.arange(0, nx + GRID_STEP, GRID_STEP)
        cy, cx = np.meshgrid(gy, gx, indexing="ij")
        lx, ly = cel.world_to_pixel(w_out.pixel_to_world(cx.ravel(), cy.ravel()))
        lx, ly = np.asarray(lx, dtype=float).reshape(cy.shape), np.asarray(ly, dtype=float).reshape(cy.shape)
        if not (np.isfinite(lx).all() and np.isfinite(ly).all()):
            px, py = _grid_in(cel, w_out, shape_out)                 # part of the view is off the projection
            return _interp(_plane(h, xax, yax, slice(None), slice(None), planes, how), py, px, shape_out).astype(np.float32)
        ok = (lx > -1) & (lx < nx_in) & (ly > -1) & (ly < ny_in)
        if not ok.any() and not _overlaps(lx, ly, nx_in, ny_in):
            return out
        x0, x1 = max(int(np.floor(lx.min())) - 1, 0), min(int(np.ceil(lx.max())) + 2, nx_in)
        y0, y1 = max(int(np.floor(ly.min())) - 1, 0), min(int(np.ceil(ly.max())) + 2, ny_in)
        if x1 <= x0 or y1 <= y0:
            return out
        # image pixels per pixel of the view, from neighbouring lattice points
        per_px = float(np.hypot(lx[0, 1] - lx[0, 0], ly[0, 1] - ly[0, 0])) / GRID_STEP
        step = max(1, int(round(per_px)))
        sub = _plane(h, xax, yax, slice(y0, y1, step), slice(x0, x1, step), planes, how)
    blank = ~np.isfinite(sub)
    if blank.any():
        good = sub[~blank]
        sub = np.where(blank, np.float32(np.median(good[:: max(1, good.size // 500_000)]) if good.size else 0), sub)
    else:
        blank = None
    hy, hx = sub.shape
    xs = np.arange(nx, dtype=np.float64) / GRID_STEP
    for r0 in range(0, ny, 256):
        r1 = min(r0 + 256, ny)
        yy, xx = np.meshgrid(np.arange(r0, r1, dtype=np.float64) / GRID_STEP, xs, indexing="ij")
        sx = (map_coordinates(lx, [yy, xx], order=1, mode="nearest") - x0) / step
        sy = (map_coordinates(ly, [yy, xx], order=1, mode="nearest") - y0) / step
        vals = map_coordinates(sub, [sy, sx], order=1, mode="nearest").astype(np.float32)
        bad = (sx < -0.5) | (sx > hx - 0.5) | (sy < -0.5) | (sy > hy - 0.5)
        if blank is not None:
            bad |= blank[np.clip(np.rint(sy).astype(int), 0, hy - 1), np.clip(np.rint(sx).astype(int), 0, hx - 1)]
        vals[bad] = np.nan
        out[r0:r1] = vals
    return out


def _overlaps(lx, ly, nx_in, ny_in) -> bool:
    """Whether the view's bounding box touches the image (a small image can sit between lattice points)."""
    return lx.max() > -1 and lx.min() < nx_in and ly.max() > -1 and ly.min() < ny_in


def render_png(arr: np.ndarray, stretch="asinh", pmin=1.0, pmax=99.5, cmap="gray", opaque=True) -> bytes:
    """PNG of ``arr`` (row 0 = bottom, FITS order); NaN is transparent."""
    import matplotlib
    from matplotlib import colormaps
    from PIL import Image
    a = np.asarray(arr, dtype=np.float32)
    fin = np.isfinite(a)
    if fin.any():
        sample = a[fin]
        if sample.size > 2_000_000:                        # the cut levels do not need every pixel
            sample = sample[:: sample.size // 1_000_000]
        lo, hi = np.percentile(sample, [float(pmin), float(pmax)])
    else:
        lo, hi = 0.0, 1.0
    x = np.linspace(0, 1, 1024)                            # the stretch and colors as a table, looked up per pixel
    if stretch == "asinh":
        x = np.arcsinh(10 * x) / np.arcsinh(10)
    elif stretch == "log":
        x = np.log10(1 + 999 * x) / 3
    elif stretch == "sqrt":
        x = np.sqrt(x)
    lut = (colormaps.get_cmap(cmap if cmap in colormaps else "gray")(x) * 255).astype(np.uint8)
    idx = np.clip((np.nan_to_num(a) - lo) * (1023 / max(hi - lo, 1e-12)), 0, 1023).astype(np.uint16)
    rgba = lut[idx[::-1]]
    rgba[..., 3] = np.where(fin[::-1], 255, 0)
    img = Image.fromarray(rgba, "RGBA")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()
