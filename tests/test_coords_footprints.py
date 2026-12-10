import numpy as np
import pytest
import astropy.units as u
from astropy.coordinates import SkyCoord

from obsplan.astronomy.coords import parse_coord, format_ra, format_dec, offset_arcsec, apply_offset
from obsplan.astronomy.footprints import Footprint, rectangle_on_sky, sky_to_tangent, tangent_to_sky
from obsplan.instruments.kcwi import KCWI, KCWIConfig


def test_parse_many_formats():
    ref = SkyCoord(150.1 * u.deg, 0.5 * u.deg)                     # a near-zero Dec exercises the "+0:" forms
    for a in [(150.1, 0.5), ("10 00 24.00", "+00 30 00.00"), ("10:00:24.00 +0:30:00.00",),
              ("150.1 0.5",), ("10 00 24.00, 00 30 00.00",)]:
        c = parse_coord(*a) if len(a) == 2 else parse_coord(a[0])
        assert c.separation(ref).arcsec < 0.01


def test_format_sign_and_carry():
    assert format_dec(-0.5, 1) == "-00 30 00.0"          # Keck: -00 for 0 > dec > -1
    assert format_dec(0.5, 1) == "00 30 00.0"
    assert format_dec(0.5, 1, plus=True) == "+00 30 00.0"
    assert format_ra(359.9999999, 2) == "00 00 00.00"     # rounding carries through 60
    assert format_ra(15.0, 4) == "01 00 00.0000"


@pytest.mark.parametrize("dec", [-60, -20.6, 0.8, 46.4, 80])
def test_offsets_round_trip(dec):
    c = parse_coord(150.0, dec)
    d = apply_offset(c, 37.5, -12.25)
    e, n = offset_arcsec(c, d)
    assert abs(e - 37.5) < 1e-6 and abs(n + 12.25) < 1e-6


@pytest.mark.parametrize("dec,pa", [(0.8, 60), (-20.6, 165), (46.4, 0), (85.0, 123.4)])
def test_rectangle_corners_match_astropy_wcs(dec, pa):
    """Corners agree with astropy's own TAN deprojection at any declination."""
    from astropy.wcs import WCS
    ra = 120.0
    r, d = rectangle_on_sky(ra, dec, 20.4, 16.5, pa)
    w = WCS(naxis=2)
    w.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    w.wcs.crval = [ra, dec]
    w.wcs.crpix = [1, 1]                               # FITS 1-based; origin=0 below
    w.wcs.cd = [[1 / 3600, 0], [0, 1 / 3600]]          # 1 "pixel" = 1 arcsec, x = east, y = north
    p = np.radians(pa)
    xi = np.array([10.2 * np.sin(p) + 8.25 * np.cos(p)])
    eta = np.array([10.2 * np.cos(p) - 8.25 * np.sin(p)])
    rr, dd = w.wcs_pix2world(xi, eta, 0)
    assert SkyCoord(r[0] * u.deg, d[0] * u.deg).separation(SkyCoord(rr[0] * u.deg, dd[0] * u.deg)).arcsec < 1e-6
    # and the long side really is 20.4" on the sky, the short side 16.5"
    c = SkyCoord(r * u.deg, d * u.deg)
    assert c[0].separation(c[3]).arcsec == pytest.approx(20.4, abs=1e-5)
    assert c[0].separation(c[1]).arcsec == pytest.approx(16.5, abs=1e-5)


def test_tangent_round_trip():
    xi, eta = np.array([0, 10, -300.5]), np.array([0, -20, 120.0])
    r, d = tangent_to_sky(10.0, -45.0, xi, eta)
    x2, y2 = sky_to_tangent(10.0, -45.0, r, d)
    assert np.allclose(x2, xi, atol=1e-8) and np.allclose(y2, eta, atol=1e-8)


def test_kcwi_footprint_geometry():
    k = KCWI()
    for slicer, w, n in (("large", 33.0, 24), ("medium", 16.5, 24), ("small", 8.4, 24)):
        fp = k.footprint(10.0, 20.0, 30.0, KCWIConfig(slicer=slicer))
        assert fp.length_arcsec == 20.4 and fp.width_arcsec == w and len(fp.slices()) == n
        assert abs(fp.area_arcsec2 - 20.4 * w) < 1e-9
    fp = k.footprint(10.0, 20.0, 0.0, KCWIConfig(slicer="medium"))
    c = SkyCoord(10 * u.deg, 20 * u.deg)
    inside_n = c.directional_offset_by(0 * u.deg, 10.0 * u.arcsec)      # along slices (PA axis)
    outside_e = c.directional_offset_by(90 * u.deg, 8.5 * u.arcsec)    # just beyond half-width
    assert fp.contains(inside_n.ra.deg, inside_n.dec.deg)
    assert not fp.contains(outside_e.ra.deg, outside_e.dec.deg)
