"""The browser's TAN/footprint math must agree with astropy and the Python library."""
import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
from astropy.io import fits
from astropy.wcs import WCS

from obsplan.astronomy.footprints import rectangle_on_sky
from obsplan.surveys.legacy import blank_cutout

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


@pytest.mark.parametrize("ra,dec,rot", [(183.91, 36.33, 0.0), (129.06, -26.41, 0.0), (150.1, 0.82, 0.0), (200.0, 46.4, 7.0), (10.0, 85.0, -3.0)])
def test_world2pix_matches_astropy(ra, dec, rot):
    c = blank_cutout(ra, dec, size=575, pixscale=0.262)
    h = c.header
    if rot:
        t = np.radians(rot)
        s = 0.262 / 3600
        h["CD1_1"], h["CD1_2"], h["CD2_1"], h["CD2_2"] = -s * np.cos(t), s * np.sin(t), s * np.sin(t), s * np.cos(t)
    w = c.wcs
    rng = np.random.default_rng(1)
    pts = [[ra + rng.uniform(-0.02, 0.02) / max(np.cos(np.radians(dec)), 0.1), dec + rng.uniform(-0.02, 0.02)] for _ in range(20)]
    pix = [[rng.uniform(0, 574), rng.uniform(0, 574)] for _ in range(20)]
    inp = dict(wcs=c.wcs_dict(), points=pts, pixels=pix, rect=dict(ra=ra, dec=dec, length=20.4, width=16.5, pa=37.0))
    js = Path(__file__).with_name("js_math_check.js")
    out = json.loads(subprocess.check_output(["node", str(js), json.dumps(inp)], text=True))
    ref = np.array(w.wcs_world2pix(np.array(pts), 0))
    assert np.allclose(np.array(out["pix"]), ref, atol=1e-6)
    refw = np.array(w.wcs_pix2world(np.array(pix), 0))
    got = np.array(out["world"])
    dra = (got[:, 0] - refw[:, 0] + 180) % 360 - 180
    assert np.allclose(dra * np.cos(np.radians(dec)), 0, atol=1e-9) and np.allclose(got[:, 1], refw[:, 1], atol=1e-9)
    r, d = rectangle_on_sky(ra, dec, 20.4, 16.5, 37.0)
    assert np.allclose(np.array(out["rect"]), np.c_[r, d], atol=1e-10)


def test_js_time_formatting_and_lst():
    from astropy.time import Time
    import astropy.units as u
    isos = ["2027-03-10T10:35:31Z", "2026-07-01T05:00:00Z"]
    inp = dict(wcs=blank_cutout(1, 1, size=10).wcs_dict(), points=[], pixels=[], rect=dict(ra=1, dec=1, length=1, width=1, pa=0),
               lst=isos, lon=-155.47502,
               times=[["2027-03-10T10:35:31Z", "Pacific/Honolulu"], ["2027-03-10T10:35:31Z", "UTC"],
                      ["2027-03-10T10:35:31Z", "America/Chicago"]],
               msg="sets at [[t:2027-03-10T15:48:00Z]]")
    js = Path(__file__).with_name("js_math_check.js")
    out = json.loads(subprocess.check_output(["node", str(js), json.dumps(inp)], text=True))
    for iso, got in zip(isos, out["lst"]):
        ref = Time(iso.rstrip("Z")).sidereal_time("mean", longitude=-155.47502 * u.deg).hour
        assert abs(((got - ref + 12) % 24) - 12) * 3600 < 1.0          # < 1 s of time
    assert out["times"] == ["00:35 HST", "10:35 UT", "04:35 CST"]
    assert out["msg"].startswith("sets at 05:48")


def test_all_page_scripts_parse():
    """Every static script must at least parse (a syntax error blanks the whole page)."""
    import shutil, subprocess
    from pathlib import Path
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    js_dir = Path(__file__).parents[1] / "src" / "obsplan" / "web" / "static" / "js"
    for f in sorted(js_dir.glob("*.js")):
        r = subprocess.run([node, "--check", str(f)], capture_output=True, text=True)
        assert r.returncode == 0, f"{f.name}: {r.stderr[:400]}"
