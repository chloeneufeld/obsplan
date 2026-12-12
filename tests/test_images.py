"""Your own FITS images on a target's page: upload, listing, resampling onto the display grid, removal."""
import numpy as np
import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def client(demo):
    from obsplan.web.app import create_app
    p, rid, _ = demo
    return TestClient(create_app(str(p.path))), p, rid


def _fits_bytes(ra, dec, rot_deg=30.0, n=120, scale=0.5, cube=False):
    import io
    from astropy.io import fits
    from astropy.wcs import WCS
    w = WCS(naxis=3 if cube else 2)
    w.wcs.ctype = ["RA---TAN", "DEC--TAN"] + (["WAVE"] if cube else [])
    w.wcs.crval = [ra, dec] + ([5000] if cube else [])
    w.wcs.crpix = [n / 2 + 0.5, n / 2 + 0.5] + ([1] if cube else [])
    s, th = scale / 3600, np.radians(rot_deg)
    if cube:
        w.wcs.cdelt = [-s, s, 1]
    else:
        w.wcs.cd = [[-s * np.cos(th), s * np.sin(th)], [s * np.sin(th), s * np.cos(th)]]
    yy, xx = np.mgrid[0:n, 0:n]
    img = np.exp(-(((xx - n / 2 + 0.5) / 4) ** 2 + ((yy - n / 2 + 0.5) / 4) ** 2))   # point at the center
    data = np.repeat(img[None], 3, 0) if cube else img
    buf = io.BytesIO()
    fits.PrimaryHDU(data, header=w.to_header()).writeto(buf)
    return buf.getvalue()


def test_reprojection_keeps_sky_positions():
    """A source at (ra, dec) in a rotated image lands on the cutout pixel of (ra, dec)."""
    import io
    from astropy.io import fits
    from astropy.wcs import WCS
    from obsplan.surveys.custom import reproject_to, load_2d
    ra, dec = 150.1, 0.5
    off = 6 / 3600                                            # put the source 6" north of the cutout center
    raw = _fits_bytes(ra, dec + off, rot_deg=37)
    import tempfile, os
    with tempfile.NamedTemporaryFile(suffix=".fits", delete=False) as f:
        f.write(raw)
    data, w_in = load_2d(f.name)
    os.unlink(f.name)
    w_out = WCS(naxis=2)
    w_out.wcs.ctype = ["RA---TAN", "DEC--TAN"]; w_out.wcs.crval = [ra, dec]; w_out.wcs.crpix = [50.5, 50.5]
    w_out.wcs.cdelt = [-0.262 / 3600, 0.262 / 3600]
    out = reproject_to(data, w_in, w_out, (100, 100))
    y, x = np.unravel_index(np.nanargmax(out), out.shape)
    exp_x, exp_y = w_out.world_to_pixel_values(ra, dec + off)
    assert abs(x - exp_x) <= 1 and abs(y - exp_y) <= 1
    assert np.isnan(out).any() is False or np.isfinite(out).sum() > 0


def test_fits_upload_list_render_delete(client):
    c, p, rid = client
    t = next(x for x in p.list_targets(rid) if x["name"] == "NGC4214")
    r = c.post(f"/api/targets/{t['id']}/fits", files={"file": ("my map.fits", _fits_bytes(t["ra"], t["dec"]), "application/fits")})
    assert r.status_code == 200, r.text
    name = r.json()["name"]
    assert name == "my_map.fits" and r.json()["pixscale_arcsec"] == pytest.approx(0.5, rel=1e-3)
    cube = c.post(f"/api/targets/{t['id']}/fits", files={"file": ("cube.fits", _fits_bytes(t["ra"], t["dec"], cube=True), "application/fits")})
    assert cube.status_code == 200 and cube.json()["nx"] == 120
    bad = c.post(f"/api/targets/{t['id']}/fits", files={"file": ("x.fits", b"nope", "application/fits")})
    assert bad.status_code == 422
    assert {x["name"] for x in c.get(f"/api/targets/{t['id']}/fits").json()} == {"my_map.fits", "cube.fits"}
    png = c.get(f"/api/targets/{t['id']}/fits/{name}.png?size=200&pixscale=0.262&cmap=magma")
    assert png.status_code == 200 and png.content[:4] == b"\x89PNG"
    assert "max-age" in c.get(f"/api/targets/{t['id']}/fits/{name}.png?size=100&v=1").headers["cache-control"]
    meta = c.get(f"/api/targets/{t['id']}/fits/{name}.json?size=200&pixscale=0.262").json()      # the grid it is shown on
    assert meta["wcs"]["nx"] == 200 and meta["warnings"] == [] and meta["provenance"]["name"] == name
    far = c.get(f"/api/targets/{t['id']}/fits/{name}.json?size=200&pixscale=0.262&ra={t['ra'] + 1}&dec={t['dec']}").json()
    assert "does not cover" in far["warnings"][0]
    assert (p.path.parent / "images" / f"target-{t['id']}" / name).exists()      # kept in the data folder
    for n in ("my_map.fits", "cube.fits"):
        assert c.delete(f"/api/targets/{t['id']}/fits/{n}").status_code == 200
    assert c.get(f"/api/targets/{t['id']}/fits").json() == []
    assert c.delete(f"/api/targets/{t['id']}/fits/..%2F..%2Fobsplan.sqlite").status_code == 404   # names are sanitized
    assert p.path.exists()


def _big_file(path, n=6000, scale=0.2, planes=0, bscale=False):
    """A large image written straight to disk (never held in memory): a point source every 500 pixels."""
    from astropy.io import fits
    from astropy.wcs import WCS
    w = WCS(naxis=3 if planes else 2)
    w.wcs.ctype = ["RA---TAN", "DEC--TAN"] + (["WAVE"] if planes else [])
    w.wcs.crval = [150.0, 2.0] + ([5000] if planes else [])
    w.wcs.crpix = [n / 2 + 0.5, n / 2 + 0.5] + ([1] if planes else [])
    w.wcs.cdelt = [-scale / 3600, scale / 3600] + ([1] if planes else [])
    shape = ((planes, n, n) if planes else (n, n))
    hdr = fits.Header()
    hdr["SIMPLE"], hdr["BITPIX"], hdr["NAXIS"] = True, (16 if bscale else -32), len(shape)
    for i, v in enumerate(reversed(shape), 1):
        hdr[f"NAXIS{i}"] = v
    if bscale:
        hdr["BSCALE"], hdr["BZERO"] = 0.5, 100.0
    hdr.extend(w.to_header())
    hdr.tofile(path, overwrite=True)
    with open(path, "rb+") as f:
        size = len(hdr.tostring()) + int(np.prod(shape)) * abs(hdr["BITPIX"]) // 8
        f.seek(-(-size // 2880) * 2880 - 1)                 # FITS files are padded to blocks of 2880 bytes
        f.write(b"\0")
    with fits.open(path, mode="update", memmap=True, do_not_scale_image_data=True) as hl:
        d = hl[0].data
        d[..., ::500, ::500] = 1000
        d[..., n // 2, n // 2] = 5000                      # brightest pixel exactly at the reference position
    return w


@pytest.mark.parametrize("kind", ["image", "cube", "scaled integers"])
def test_large_files_are_read_only_where_needed(tmp_path, kind):
    """A view of a 144 MB image (or a 0.5 GB cube) reads a small part of the file, not all of it."""
    import tracemalloc
    from astropy.wcs import WCS
    from obsplan.surveys.custom import describe, resample
    p = tmp_path / "big.fits"
    n = 6000 if kind != "cube" else 3000
    _big_file(p, n=n, planes=15 if kind == "cube" else 0, bscale=kind == "scaled integers")
    assert p.stat().st_size > (70e6 if kind == "scaled integers" else 140e6)
    out_w = WCS(naxis=2)
    out_w.wcs.ctype = ["RA---TAN", "DEC--TAN"]; out_w.wcs.crval = [150.0, 2.0]; out_w.wcs.crpix = [150.5, 150.5]
    out_w.wcs.cdelt = [-0.262 / 3600, 0.262 / 3600]
    tracemalloc.start()
    info = describe(p)
    out = resample(p, out_w, (300, 300))                           # a 79" view: about 400 x 400 input pixels
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert (info["nx"], info["ny"]) == (n, n) and info["pixscale_arcsec"] == pytest.approx(0.2, rel=1e-3)
    y, x = np.unravel_index(np.nanargmax(out), out.shape)
    assert abs(x - 149.5) <= 1 and abs(y - 149.5) <= 1             # the bright pixel is at the view's center
    assert np.nanmax(out) > (500 if kind != "scaled integers" else 1000)
    assert peak < 80e6, f"peak memory {peak / 1e6:.0f} MB"
    # a view wider than the whole image: every n-th pixel is read, and the picture has a border of blank sky
    out_w.wcs.cdelt = [-6.0 / 3600, 6.0 / 3600]
    tracemalloc.start()
    wide = resample(p, out_w, (300, 300))
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert np.isnan(wide[0, 0]) and np.isfinite(wide[150, 150]) and peak < 60e6, f"peak memory {peak / 1e6:.0f} MB"


def test_link_a_file_in_place(client, tmp_path):
    c, p, rid = client
    t = next(x for x in p.list_targets(rid) if x["name"] == "NGC4449")
    src = tmp_path / "deep field.fits"
    src.write_bytes(_fits_bytes(t["ra"], t["dec"]))
    r = c.post(f"/api/targets/{t['id']}/fits/link", json=dict(path=str(src)))
    assert r.status_code == 200 and r.json()["linked"] and r.json()["name"] == "deep_field.fits"
    listed = c.get(f"/api/targets/{t['id']}/fits").json()
    assert [(x["name"], x["linked"], x["path"]) for x in listed] == [("deep_field.fits", True, str(src))]
    assert not (p.path.parent / "images" / f"target-{t['id']}" / "deep_field.fits").exists()       # nothing was copied
    assert c.get(f"/api/targets/{t['id']}/fits/deep_field.fits.png?size=100").content[:4] == b"\x89PNG"
    assert c.post(f"/api/targets/{t['id']}/fits/link", json=dict(path="relative.fits")).status_code == 422
    assert "no file" in c.post(f"/api/targets/{t['id']}/fits/link", json=dict(path=str(tmp_path / "nope.fits"))).json()["error"]["message"]
    src.rename(tmp_path / "moved.fits")                                                           # the file goes away
    assert "not found" in c.get(f"/api/targets/{t['id']}/fits").json()[0]["error"]
    assert c.get(f"/api/targets/{t['id']}/fits/deep_field.fits.json").status_code == 422
    assert c.delete(f"/api/targets/{t['id']}/fits/deep_field.fits").status_code == 200           # forgets the link
    assert c.get(f"/api/targets/{t['id']}/fits").json() == [] and (tmp_path / "moved.fits").exists()


def test_own_image_keeps_its_resolution(client, tmp_path):
    """The picture of your own image has the image's pixel size, not the survey's, over the same field of view."""
    from astropy.io import fits
    from astropy.wcs import WCS
    from PIL import Image
    import io
    c, p, rid = client
    t = next(x for x in p.list_targets(rid) if x["name"] == "NGC4449")
    n = 3000                                                     # 0.05"/px: a 150" field with two stars 0.2" apart
    w = WCS(naxis=2); w.wcs.ctype = ["RA---TAN", "DEC--TAN"]; w.wcs.crval = [t["ra"], t["dec"]]
    w.wcs.crpix = [n / 2 + 0.5, n / 2 + 0.5]; w.wcs.cdelt = [-0.05 / 3600, 0.05 / 3600]
    d = np.zeros((n, n), np.float32); d[n // 2, n // 2 - 2] = d[n // 2, n // 2 + 2] = 100
    f = tmp_path / "sharp.fits"; fits.PrimaryHDU(d, header=w.to_header()).writeto(f)
    assert c.post(f"/api/targets/{t['id']}/fits/link", json=dict(path=str(f))).status_code == 200
    q = "size=575&pixscale=0.262"                                # the 2.5' field: 575 survey pixels
    meta = c.get(f"/api/targets/{t['id']}/fits/sharp.fits.json?{q}").json()
    assert meta["wcs"]["nx"] == round(575 * 0.262 / 0.05) and meta["wcs"]["pixscale"] == pytest.approx(0.05, rel=1e-3)
    img = np.asarray(Image.open(io.BytesIO(c.get(f"/api/targets/{t['id']}/fits/sharp.fits.png?{q}&stretch=linear&pmax=100").content)))
    assert img.shape[0] == meta["wcs"]["nx"]
    row = img[img.shape[0] // 2 - 3: img.shape[0] // 2 + 3, :, 0].max(axis=0).astype(int)
    peaks = np.flatnonzero(row > 0.5 * row.max())
    assert peaks.max() - peaks.min() >= 3 and row[(peaks.min() + peaks.max()) // 2] < 0.5 * row.max()      # two stars, not one blob
    wide = c.get(f"/api/targets/{t['id']}/fits/sharp.fits.json?size=1000&pixscale=2.62").json()          # 44' field
    assert wide["wcs"]["nx"] == 4096 and wide["provenance"]["shown_arcsec"] == pytest.approx(2620 / 4096, rel=1e-3)
    c.delete(f"/api/targets/{t['id']}/fits/sharp.fits")


def test_cube_planes_and_raw_pixels(client):
    """A cube: its plane axis is described from the header, any plane or range of planes can be shown, and the
    page gets the pixel values themselves (it applies scale, levels and colors without asking again)."""
    import io
    from astropy.io import fits
    from astropy.wcs import WCS
    c, p, rid = client
    t = p.add_target(rid, "Cube", ra=150.0, dec=2.0)
    n, k = 60, 16
    w = WCS(naxis=3)
    w.wcs.ctype, w.wcs.cunit = ["RA---TAN", "DEC--TAN", "VOPT"], ["deg", "deg", "m/s"]
    w.wcs.crval, w.wcs.crpix, w.wcs.cdelt = [150.0, 2.0, 750e3], [n / 2 + 0.5, n / 2 + 0.5, 1], [-0.5 / 3600, 0.5 / 3600, 100e3]
    data = np.stack([np.full((n, n), float(i + 1), dtype=np.float32) for i in range(k)])      # plane i has the value i+1
    data[3, 28:32, 28:32] = np.nan
    buf = io.BytesIO()
    fits.PrimaryHDU(data, header=w.to_header()).writeto(buf)
    info = c.post(f"/api/targets/{t['id']}/fits", files={"file": ("cube.fits", buf.getvalue(), "application/fits")}).json()
    cube = info["cube"]
    assert cube["planes"] == 16 and cube["unit"] == "km/s" and cube["label"] == "v"
    assert cube["first"] == pytest.approx(750.0) and cube["step"] == pytest.approx(100.0)       # 750 ... 2250 km/s
    base = f"/api/targets/{t['id']}/fits/cube.fits"
    meta = c.get(f"{base}.json?size=40&pixscale=0.5").json()
    assert meta["cube"]["planes"] == 16 and meta["wcs"]["nx"] == 40

    def px(q=""):
        r = c.get(f"{base}.f32?size=40&pixscale=0.5{q}")
        assert r.status_code == 200 and r.headers["x-image-shape"] == "40,40"
        a = np.frombuffer(r.content, dtype="<f4").reshape(40, 40)
        return a
    assert np.nanmax(px("&p0=9&p1=9")) == np.nanmin(px("&p0=9&p1=9")) == 10.0                     # one plane
    assert px("&p0=9")[5, 5] == 10.0                                                          # p1 defaults to p0
    assert px("&p0=2&p1=5")[5, 5] == pytest.approx(4.5)                                       # mean of 3, 4, 5, 6
    assert px("&p0=2&p1=5&how=sum")[5, 5] == pytest.approx(18.0)
    assert px("&p0=2&p1=5&how=max")[5, 5] == 6.0 and px("&p0=2&p1=5&how=median")[5, 5] == pytest.approx(4.5)
    assert px("&p0=5&p1=2")[5, 5] == pytest.approx(4.5) and px("&p0=14&p1=99")[5, 5] == pytest.approx(15.5)   # any order, clamped
    assert px()[5, 5] == pytest.approx(8.5)                                                   # no planes given: the whole cube
    one = px("&p0=3&p1=3")
    assert np.isnan(one).any() and np.nanmax(one) == 4.0                                        # blank pixels stay blank
    assert not np.isnan(px("&p0=2&p1=5")).any()                                                 # ... and are skipped in a range
    assert c.get(f"{base}.png?size=40&pixscale=0.5&p0=1&p1=3").content[:4] == b"\x89PNG"
    flat = c.post(f"/api/targets/{t['id']}/fits", files={"file": ("flat.fits", _fits_bytes(150.0, 2.0), "application/fits")}).json()
    assert flat["cube"] is None and c.get(f"/api/targets/{t['id']}/fits/flat.fits.json?size=40").json()["cube"] is None
