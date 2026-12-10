import pytest

from obsplan.instruments.kcwi import KCWI, KCWIConfig
from obsplan.instruments.kcwi import standards as S


@pytest.fixture(scope="module")
def k():
    return KCWI()


def test_red_band_reproduces_keck_examples(k):
    """At Keck's example central wavelengths the model returns Keck's ranges exactly."""
    for g, gd in k.definition["red_gratings"].items():
        for cw, lo, hi in gd["examples"]:
            b = k.bands(KCWIConfig(blue_grating=None, blue_cwave=None, red_grating=g, red_cwave=cw))["red"]
            assert b[0] == pytest.approx(max(lo, gd["total_range"][0], 5600), abs=0.01)
            assert b[1] == pytest.approx(min(hi, gd["total_range"][1]), abs=0.01)


def test_blue_band_and_validation(k):
    b = k.bands(KCWIConfig(blue_grating="BM", blue_cwave=4950))["blue"]
    assert b == pytest.approx((4525, 5375))
    assert not k.validate(KCWIConfig(blue_grating="BM", blue_cwave=6000)).ok          # outside grating range
    assert not k.validate(KCWIConfig(blue_grating=None, red_grating=None)).ok         # no arm
    assert not k.validate(KCWIConfig(blue_grating=None, red_grating="RM1", red_cwave=7250, nas=True)).ok  # no red NAS


def test_line_coverage(k):
    cov = k.coverage(KCWIConfig(blue_grating="BM", blue_cwave=4950, red_grating="RH2", red_cwave=6600),
                     z=1105 / 299792.458, lines=["Hbeta", "OIII5007", "Halpha", "OII3729"])
    st = {l["key"]: (l["status"], l["arm"]) for l in cov["lines"]}
    assert st["Hbeta"] == ("covered", "blue") and st["Halpha"] == ("covered", "red")
    assert st["OII3729"][0] == "outside"


def test_dual_arm_elapsed_is_max_not_sum(k):
    e = k.estimate(dict(n_exp=2, exptime_s=1000, red_exptime_s=500, n_red=4, acquisition_s=0),
                   KCWIConfig(red_grating="RM1", red_cwave=7250))
    ro, rr = e["assumptions"]["readout_blue_s"], e["assumptions"]["readout_red_s"]
    assert (ro, rr) == (170, 90 + 13)                     # Keck: dual-amp slow, red readout + pre-exposure erase
    assert e["breakdown"]["science_elapsed_s"] == pytest.approx(max(2 * (1000 + ro), 4 * (500 + rr)))
    assert e["integration"]["blue_s"] == 2000 and e["integration"]["red_s"] == 2000


def test_calibrations_one_set_per_state(k):
    a = dict(name="A", slicer="medium", blue_grating="BM", blue_cwave=4950)
    plan = k.calibrations([a, dict(a, name="A2"), dict(a, name="B", slicer="small")])
    assert len(plan) == 2 and plan[0]["used_by"] == ["A", "A2"]


def test_standards_sampling_rules():
    sparse = S.get_standard("bd08d2015")          # Oke-style: 29 points over 3200-8370 A
    dense = S.get_standard("feige34")
    narrow = (4850.0, 5350.0)                      # BH3-like band
    assert S.evaluate_band(sparse, narrow)["status"] == "unusable"
    assert S.evaluate_band(dense, narrow)["status"] == "good"
    red = (8700.0, 9700.0)                          # beyond bd08d2015's 8370 A limit
    assert not S.evaluate_band(sparse, red)["spans_band"]


def test_drp_names_and_aliases():
    assert S.drp_name("Feige 34") == "feige34"
    assert S.get_standard("Feige 34")["name"] == "feige34"
    chk = {c["name"]: c for c in S.check_names(["l970-30", "hz43", "g191b2b"])}
    assert chk["l970-30"]["rename_to"] == "wd1105m048"
    assert not chk["hz43"]["has_reference"] and chk["hz43"]["rename_to"] is None
    assert chk["g191b2b"]["has_reference"]


def test_recommend_ranks_usable_first(k):
    rows = k.recommend_standards(KCWIConfig(slicer="small", blue_grating="BH2", blue_cwave=4400), date="2027-03-09", limit=10)
    assert rows and all(r["status"] in ("good", "sparse") for r in rows)
    assert rows[0]["usable_hours"] > 0


def test_pa_conversions_round_trip(k):
    for pa in (0, 37.5, 181, 359.9):
        assert k.slice_axis_pa_for(k.rotdest_for(pa)) == pytest.approx(pa % 360)
    fp = k.footprint(10, 10, 40, KCWIConfig())
    assert fp.meta["slice_axis_pa"] == 40 and fp.meta["rotdest"] == k.rotdest_for(40) and fp.pa == k.footprint_orientation(40)


def test_transition_costs(k):
    a = KCWIConfig(slicer="medium", blue_grating="BM", blue_cwave=4950)
    assert k.transition_s(a, a) == 0
    # Keck's estimated-overheads page: blue camera rotation ~90 s, blue grating 5 min, red grating 2 min,
    # red camera ~30 s, slicer 60 s per station (S, M, FPC, L)
    assert k.transition_s(a, KCWIConfig(slicer="medium", blue_grating="BM", blue_cwave=4500)) == 90
    assert k.transition_s(a, KCWIConfig(slicer="medium", blue_grating="BL", blue_cwave=4500)) == 300
    r = KCWIConfig(slicer="medium", blue_grating="BM", blue_cwave=4950, red_grating="RL", red_cwave=7150)
    assert k.transition_s(r, KCWIConfig(slicer="medium", blue_grating="BM", blue_cwave=4950, red_grating="RL", red_cwave=7500)) == 30
    assert k.transition_s(r, KCWIConfig(slicer="medium", blue_grating="BM", blue_cwave=4950, red_grating="RM1", red_cwave=7250)) == 120
    assert k.transition_s(KCWIConfig(slicer="small"), KCWIConfig(slicer="large")) == 180


def test_readouts_and_calibration_time(k):
    assert k.readouts(KCWIConfig(binning="2x2"))["blue_s"] == 53
    assert k.readouts(KCWIConfig(blue_readout="single_slow"))["blue_s"] == 337
    assert any(m["code"] == "blue_readout" for m in k.validate(KCWIConfig(blue_readout="quad_slow")).to_dict()["messages"])
    # one blue-only BL set, large slicer: 6 CAL-script runs (3 min each) + exposures + readouts
    t = k.calibration_time(KCWIConfig(slicer="large", blue_grating="BL", blue_cwave=4550, red_grating=None))
    exp = 6 * 180 + (7 * 0 + 1 * 10 + 1 * 20 + 6 * 0.5 + 1 * 0.5 + 3 * 6) + (7 + 1 + 1 + 6 + 1 + 3) * 170
    assert t == pytest.approx(exp)


def test_verify_pa_on_synthetic_cube(tmp_path):
    """A cube whose slice axis is at PA 30 with ROTDEST=30 is consistent; ROTDEST=120 is a mismatch."""
    import numpy as np
    from astropy.io import fits
    from obsplan.tools.verify_pa import compare
    for rot, expect in ((30.0, "consistent"), (120.0, "MISMATCH")):
        h = fits.Header()
        t = np.radians(30.0)       # along-slice axis = pixel x; PA 30 E of N
        s = 0.29 / 3600
        # FITS intermediate x is +east: pixel x step -> (east, north) = s (sin t, cos t); keep sky parity (det < 0)
        h["CTYPE1"], h["CTYPE2"], h["CTYPE3"] = "RA---TAN", "DEC--TAN", "AWAV"
        h["CRVAL1"], h["CRVAL2"], h["CRVAL3"] = 150.0, 2.0, 4500.0
        h["CRPIX1"], h["CRPIX2"], h["CRPIX3"] = 30, 12, 1
        h["CD1_1"], h["CD2_1"] = s * np.sin(t), s * np.cos(t)
        h["CD1_2"], h["CD2_2"] = s * np.cos(t), -s * np.sin(t)
        h["CD3_3"] = 0.5
        h["ROTDEST"] = rot
        f = tmp_path / f"c{int(rot)}.fits"
        fits.PrimaryHDU(np.zeros((5, 24, 60), np.float32), h).writeto(f)
        r = compare([f])[0]
        assert r["status"] == expect, r


def test_two_back_to_back_exposures_overheads(k):
    """2 x 600 s: 20 min open + 2 readouts (Keck dual-amp slow 170 s) + 2 min acquisition. The slew to the
    next target is hidden behind the last readout, so it adds nothing."""
    cfg = KCWIConfig(slicer="medium", blue_grating="BM", blue_cwave=4950, red_grating="RH2", red_cwave=6600)
    e = k.estimate(dict(n_exp=2, exptime_s=600), cfg)
    parts = {p["label"]: p["s"] for p in e["parts"]}
    assert parts == {"exposures": 1200, "readout": 340, "acquisition": 120}
    assert e["total_s"] == pytest.approx(1660)                      # 27.7 min
    assert e["assumptions"]["slew_hidden_s"] == 120
    # 2x2 binning reads out in 53 s, so part of the slew shows
    e2 = k.estimate(dict(n_exp=2, exptime_s=600), KCWIConfig(slicer="medium", blue_grating="BM", blue_cwave=4950, binning="2x2"))
    assert e2["total_s"] == pytest.approx(1200 + 2 * 53 + 120 + (120 - 53))
