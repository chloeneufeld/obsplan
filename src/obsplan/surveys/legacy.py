"""Legacy Surveys cutouts (FITS, with WCS), cached by canonical request.

Every cutout is stored as ``<cache>/legacy/<key>.fits`` with a JSON sidecar
recording the request (layer, center, pixel scale, size, bands), the URL,
retrieval time and coverage diagnostics.  JPEG cutouts are never used as a
coordinate grid: overlays are always computed from the FITS WCS.

Surveys (``survey=`` in :func:`get_cutout`):

* ``auto`` (default, "Legacy Surveys"): the newest release that has the field.  DR11 and DR10 are
  DECam-only (DECaLS/DES/DELVE, mostly Dec < +32); DR9 adds the northern BASS/MzLS area.  So it tries
  ``ls-dr11``, then ``ls-dr10``, then ``ls-dr9``, moving on when an image is empty;
* ``ls-dr11``, ``ls-dr10``, ``ls-dr9``: that release only (kept for old settings; not in the menu);
* ``sdss``: SDSS gri FITS from the same cutout service;
* ``galex``: GALEX FUV+NUV color image.  The viewer serves GALEX only as a
  JPEG cutout, so its WCS is constructed from the request (the viewer's cutouts
  are centered, north-up TAN grids at the requested pixel scale, the same as its
  FITS cutouts).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import warnings
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from astropy.io import fits
from astropy.wcs import WCS, FITSFixedWarning

from ..net import describe

log = logging.getLogger("obsplan.surveys")

from ..settings import settings

BASE_URL = "https://www.legacysurvey.org/viewer/cutout.fits"
JPEG_URL = "https://www.legacysurvey.org/viewer/jpeg-cutout"
DEFAULT_LAYERS = ("ls-dr11", "ls-dr10", "ls-dr9")
SURVEYS = {
    "auto": dict(label="Legacy Surveys (grz)", layers=DEFAULT_LAYERS),
    "sdss": dict(label="SDSS (gri)", layers=("sdss",), bands="gri"),
    "galex": dict(label="GALEX (FUV + NUV)", layers=("galex",), jpeg=True),
    # single releases: still accepted (old preferences / links), not offered in the menu
    "ls-dr11": dict(label="Legacy DR11", layers=("ls-dr11",), hidden=True),
    "ls-dr10": dict(label="Legacy DR10", layers=("ls-dr10",), hidden=True),
    "ls-dr9": dict(label="Legacy DR9", layers=("ls-dr9",), hidden=True),
}
MAX_SIZE = 3000


@dataclass
class Cutout:
    data: np.ndarray                  # (nband, ny, nx)
    header: fits.Header
    bands: list
    layer: str
    pixscale: float
    request: dict
    path: Path | None = None
    from_cache: bool = False
    synthetic: bool = False
    rgb: bool = False                 # data are display colors (R, G, B in 0..1), e.g. GALEX JPEG
    warnings: list = field(default_factory=list)

    @property
    def wcs(self) -> WCS:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", FITSFixedWarning)
            return WCS(self.header).celestial

    @property
    def shape(self):
        return self.data.shape[-2:]

    def wcs_dict(self) -> dict:
        """TAN parameters for the browser (pixel coords are 0-based, origin lower-left)."""
        w = self.wcs
        cd = w.wcs.cd if w.wcs.has_cd() else w.pixel_scale_matrix
        ny, nx = self.shape
        return dict(ctype=list(w.wcs.ctype), crval=[float(x) for x in w.wcs.crval],
                    crpix0=[float(w.wcs.crpix[0] - 1), float(w.wcs.crpix[1] - 1)],
                    cd=[[float(cd[0, 0]), float(cd[0, 1])], [float(cd[1, 0]), float(cd[1, 1])]],
                    nx=int(nx), ny=int(ny), pixscale=self.pixscale)

    def provenance(self) -> dict:
        return dict(layer=self.layer, bands=self.bands, request=self.request, synthetic=self.synthetic,
                    from_cache=self.from_cache, warnings=self.warnings,
                    path=str(self.path) if self.path else None)


def _key(ra, dec, layer, pixscale, size, bands) -> str:
    canon = f"{layer}|{ra:.6f}|{dec:.6f}|{pixscale:.4f}|{int(size)}|{bands}"
    return hashlib.sha1(canon.encode()).hexdigest()[:16]


def _cache_dir() -> Path:
    d = settings.cache_dir / "legacy"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _diagnose(data: np.ndarray) -> list[str]:
    w = []
    finite = np.isfinite(data)
    if not finite.any() or np.nanmax(np.abs(data)) == 0:
        w.append("no survey coverage (image is empty)")
    else:
        frac_zero = float(np.mean((data == 0) | ~finite))
        if frac_zero > 0.2:
            w.append(f"partial coverage: {frac_zero:.0%} of pixels empty")
    return w


def _bands_from_header(h: fits.Header, n: int) -> list:
    b = [h.get(f"BAND{i}") for i in range(n)]
    return [x.strip() if isinstance(x, str) else None for x in b]


def load_fits_cutout(path, layer="local", pixscale=None, request=None, bands=None) -> Cutout:
    """Load a FITS image (2D or a (band, y, x) cube) as a Cutout."""
    path = Path(path)
    with fits.open(path) as hdul:
        hdu = next(h for h in hdul if getattr(h, "data", None) is not None and h.data.ndim >= 2)
        data = np.asarray(hdu.data, dtype=np.float32)
        header = hdu.header.copy()
    if data.ndim == 2:
        data = data[None]
    req_bands = list(bands) if bands else None
    bands = _bands_from_header(header, data.shape[0])
    if any(b is None for b in bands):
        if req_bands and len(req_bands) == data.shape[0]:
            bands = req_bands
        else:
            bands = ["g", "r", "z"][: data.shape[0]] if data.shape[0] <= 3 else [f"b{i}" for i in range(data.shape[0])]
    if pixscale is None:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            ps = WCS(header).celestial.proj_plane_pixel_scales()
        pixscale = float(ps[0].to_value("arcsec"))
    return Cutout(data=data, header=header, bands=bands, layer=layer, pixscale=pixscale,
                  request=request or dict(path=str(path)), path=path, from_cache=True,
                  warnings=_diagnose(data))


def tan_header(ra, dec, size, pixscale, nbands=1) -> fits.Header:
    """Centered, north-up TAN header as used by the Legacy viewer's cutouts."""
    h = fits.Header()
    h["NAXIS"] = 3
    h["NAXIS1"] = size
    h["NAXIS2"] = size
    h["NAXIS3"] = nbands
    h["CTYPE1"], h["CTYPE2"] = "RA---TAN", "DEC--TAN"
    h["CRVAL1"], h["CRVAL2"] = float(ra), float(dec)
    h["CRPIX1"], h["CRPIX2"] = (size + 1) / 2.0, (size + 1) / 2.0
    h["CD1_1"], h["CD1_2"] = -pixscale / 3600.0, 0.0
    h["CD2_1"], h["CD2_2"] = 0.0, pixscale / 3600.0
    h["CTYPE3"] = "BAND"
    return h


def _load_jpeg(path, ra, dec, size, pixscale, layer, req) -> Cutout:
    from PIL import Image
    img = np.asarray(Image.open(path).convert("RGB"), dtype=np.float32) / 255.0      # row 0 = top (north)
    ny, nx = img.shape[:2]
    data = np.moveaxis(img[::-1], -1, 0)                                              # FITS order: row 0 = bottom
    h = tan_header(ra, dec, nx, pixscale, 3)
    h["NAXIS2"] = ny
    h["CRPIX2"] = (ny + 1) / 2.0
    c = Cutout(data=data, header=h, bands=["R", "G", "B"], layer=layer, pixscale=pixscale, request=req, path=Path(path),
               from_cache=True, rgb=True)
    if float(np.max(img)) < 0.02:
        c.warnings.append("no survey coverage (image is empty)")
    return c


def get_cutout(ra: float, dec: float, size: int = 575, pixscale: float = 0.262,
               layers=None, bands: str = "grz", offline: bool | None = None,
               timeout: float | None = None, survey: str = "auto") -> Cutout:
    """Fetch (or load from cache) a Legacy Surveys FITS cutout.

    Falls back through ``layers`` when a layer returns an empty image, and
    to a synthetic blank field (same WCS, no pixels) when offline or every
    request fails — overlays still work, and the warning says why.
    """
    offline = settings.offline if offline is None else offline
    size = int(min(size, MAX_SIZE))
    if layers is None:
        sv = SURVEYS.get(survey or "auto", SURVEYS["auto"])
        layers = sv["layers"]
        bands = sv.get("bands", bands)
    if isinstance(layers, str):
        layers = (layers,)
    errors = []
    for layer in layers:
        if layer == "galex":
            c = _get_jpeg(ra, dec, size, pixscale, layer, offline, timeout, errors)
            if c is not None:
                return c
            continue
        key = _key(ra, dec, layer, pixscale, size, bands)
        path = _cache_dir() / f"{key}.fits"
        meta_path = path.with_suffix(".json")
        req = dict(ra=ra, dec=dec, layer=layer, pixscale=pixscale, size=size, bands=bands)
        if path.exists():
            c = load_fits_cutout(path, layer=layer, pixscale=pixscale, request=req, bands=bands)
            if meta_path.exists():
                c.request = json.loads(meta_path.read_text()).get("request", req)
            if not any("no survey coverage" in w for w in c.warnings):
                return c
            errors.append(f"{layer}: cached image is empty")
            continue
        if offline:
            errors.append(f"{layer}: not downloaded yet, and offline mode is on")
            continue
        url = f"{BASE_URL}?ra={ra:.6f}&dec={dec:.6f}&layer={layer}&pixscale={pixscale}&size={size}&bands={bands}"
        try:
            import requests
            r = requests.get(url, timeout=timeout or settings.http_timeout_s,
                             headers={"User-Agent": settings.user_agent})
            if r.status_code != 200 or not r.content.startswith(b"SIMPLE"):
                errors.append(f"{layer}: HTTP {r.status_code}")
                continue
            path.write_bytes(r.content)
            c = load_fits_cutout(path, layer=layer, pixscale=pixscale, request=req, bands=bands)
            c.from_cache = False
            meta_path.write_text(json.dumps(dict(request=req, url=url, retrieved=dt.datetime.utcnow().isoformat() + "Z",
                                                 bands=c.bands, warnings=c.warnings), indent=1))
            if any("no survey coverage" in w for w in c.warnings):
                errors.append(f"{layer}: no coverage")
                continue
            return c
        except Exception as e:  # network errors -> try next layer / blank
            log.warning("cutout %s failed: %s", url, e)
            errors.append(f"{layer}: {describe(e, 'legacysurvey.org')}")
    blank = blank_cutout(ra, dec, size=size, pixscale=pixscale)
    blank.warnings = summarize_errors(errors)
    return blank


def summarize_errors(errors: list[str]) -> list[str]:
    """'layer: reason' lines → short warnings; one line when every layer failed for the same reason."""
    reasons = [e.split(": ", 1)[1] if ": " in e else e for e in errors]
    if reasons and len(set(reasons)) == 1:
        return [f"No survey image: {reasons[0]}"]
    return ["No survey image (showing a blank grid)"] + list(dict.fromkeys(errors))


def _get_jpeg(ra, dec, size, pixscale, layer, offline, timeout, errors):
    key = _key(ra, dec, layer, pixscale, size, "jpeg")
    path = _cache_dir() / f"{key}.jpg"
    req = dict(ra=ra, dec=dec, layer=layer, pixscale=pixscale, size=size, bands="jpeg")
    if path.exists():
        c = _load_jpeg(path, ra, dec, size, pixscale, layer, req)
        if not c.warnings:
            return c
        errors.append(f"{layer}: cached image is empty")
        return None
    if offline:
        errors.append(f"{layer}: not downloaded yet, and offline mode is on")
        return None
    url = f"{JPEG_URL}?ra={ra:.6f}&dec={dec:.6f}&layer={layer}&pixscale={pixscale}&size={size}"
    try:
        import requests
        r = requests.get(url, timeout=timeout or settings.http_timeout_s, headers={"User-Agent": settings.user_agent})
        if r.status_code != 200 or not r.content[:3] == b"\xff\xd8\xff":
            errors.append(f"{layer}: HTTP {r.status_code}")
            return None
        path.write_bytes(r.content)
        path.with_suffix(".json").write_text(json.dumps(dict(request=req, url=url, retrieved=dt.datetime.utcnow().isoformat() + "Z"), indent=1))
        c = _load_jpeg(path, ra, dec, size, pixscale, layer, req)
        c.from_cache = False
        if c.warnings:
            errors.append(f"{layer}: no coverage")
            return None
        return c
    except Exception as e:
        log.warning("cutout %s failed: %s", url, e)
        errors.append(f"{layer}: {describe(e, 'legacysurvey.org')}")
        return None


def blank_cutout(ra: float, dec: float, size: int = 575, pixscale: float = 0.262) -> Cutout:
    """A TAN-projected empty image so footprints/charts work without imagery."""
    h = tan_header(ra, dec, size, pixscale, 1)
    data = np.zeros((1, size, size), np.float32)
    return Cutout(data=data, header=h, bands=["none"], layer="blank", pixscale=pixscale,
                  request=dict(ra=ra, dec=dec, size=size, pixscale=pixscale), synthetic=True)
