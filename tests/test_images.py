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
