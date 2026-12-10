"""Visibility engine checked against astroplan (an independent implementation)."""
import numpy as np
import pytest
import astropy.units as u
from astropy.coordinates import SkyCoord
from astropy.time import Time

from obsplan.astronomy.visibility import Constraints, compute_visibility, check_interval, night_times, airmass_from_alt
from obsplan.observatories import get_site

astroplan = pytest.importorskip("astroplan")


def _observer():
    s = get_site("keck2")
    return astroplan.Observer(location=s.location, timezone=s.timezone)


@pytest.mark.parametrize("date", ["2027-03-09", "2025-06-21", "2026-12-08"])
def test_twilights_match_astroplan(date):
    n = night_times(date)
    obs = _observer()
    t = n.midnight
    for ours, theirs in ((n.nautical[0], obs.twilight_evening_nautical(t, which="previous")),
                         (n.astronomical[1], obs.twilight_morning_astronomical(t, which="next")),
                         (n.sunset, obs.sun_set_time(t, which="previous", horizon=-0.833 * u.deg))):
        assert abs((ours - theirs).to_value(u.s)) < 60     # 2-min grid, linear interpolation


def test_night_is_local_evening_date():
    n = night_times("2027-03-09")
    assert n.sunset.isot.startswith("2027-03-10T04")       # 18:22 HST on Feb 18
    assert 10 < n.dark_hours < 12


def test_airmass_matches_astroplan():
    tg = SkyCoord(183.91333 * u.deg, 36.32694 * u.deg)
    v = compute_visibility([dict(name="NGC4214", ra=tg.ra.deg, dec=tg.dec.deg)], "2027-03-09")
    obs = _observer()
    alt = obs.altaz(v.times, tg).alt.deg
    ref = airmass_from_alt(alt)
    m = alt > 20
    assert np.allclose(v.targets[0].airmass[m], ref[m], rtol=1e-4)


def test_constraints_and_reasons():
    v = compute_visibility([dict(name="low", ra=183.91, dec=-60.0), dict(name="ok", ra=183.91, dec=36.33)],
                           "2027-03-09", constraints=Constraints(max_airmass=2.0))
    low, ok = v["low"], v["ok"]
    assert low.usable_hours == 0 and low.reasons
    assert 7 < ok.usable_hours < 8.5 and ok.transit is not None
    v15 = compute_visibility([dict(name="ok", ra=183.91, dec=36.33)], "2027-03-09", constraints=Constraints(max_airmass=1.5))
    assert v15["ok"].usable_hours < ok.usable_hours


def test_full_block_check_not_just_start():
    """A block that starts fine but sets below the limit must be flagged."""
    tg = dict(ra=129.06125, dec=-26.40917)  # He 2-10: sets in the SW on 2027-03-09
    start = Time("2027-03-10T09:10:00")     # 23:10 HST, above the 36.8 deg Nasmyth-deck limit until ~23:35
    assert not check_interval(tg, start, start + 20 * u.min)
    issues = check_interval(tg, start, start + 2 * u.hour)
    assert {i["code"] for i in issues} & {"airmass", "elevation"}


def test_momentary_visibility_does_not_crash():
    """Regression: a target meeting the airmass limit at a single grid sample has no interval."""
    from obsplan.instruments.kcwi import KCWI, KCWIConfig
    cfg = KCWIConfig(slicer="medium", blue_grating="BM", blue_cwave=4950, red_grating="RH2", red_cwave=6600)
    rows = KCWI().recommend_standards(cfg, date="2025-01-01", max_airmass=1.3)
    assert rows


def test_keck2_pointing_limit_depends_on_azimuth():
    """Keck II: 18 deg except 36.8 deg at azimuth 185.3-332.8 (Nasmyth deck), per Keck's TelLimits page."""
    from obsplan.observatories import get_site
    s = get_site("keck2")
    assert s.elevation_limit(90) == 18.0 and s.elevation_limit(200) == 36.8 and s.elevation_limit(332.9) == 18.0
    tg = dict(ra=129.06125, dec=-26.40917)
    issues = check_interval(tg, Time("2027-03-10T10:00:00"), Time("2027-03-10T10:20:00"))
    assert issues and issues[0]["code"] == "elevation" and "36.8" in issues[0]["message"]


def test_setting_targets_are_lost_at_the_deck_limit():
    v = compute_visibility([dict(name="NGC4214", ra=183.9133, dec=36.3269)], "2027-03-09", step_min=2)
    t = v.targets[0]
    rise = next(e for e in t.limit_events if e["kind"] == "enters")
    sets = next(e for e in t.limit_events if e["kind"] == "leaves")
    assert rise["limit_deg"] == 18.0 and rise["az_deg"] < 180          # rises in the east at 18 deg
    assert sets["limit_deg"] == 36.8 and 185.3 <= sets["az_deg"] <= 332.8   # lost in the west at 36.8 deg
    i = int(np.searchsorted(v.times.jd, Time(sets["time_utc"]).jd))
    assert abs(t.altitude[i] - 36.8) < 1.0
    d = v.to_dict()
    assert d["limits"]["zones"][0]["min_elevation_deg"] == 36.8 and d["targets"][0]["limit_el"]


def test_zenith_keyhole_is_a_hard_limit():
    """A block that passes within 0.5 deg of the zenith can't be tracked through: an error, found even
    when the passage lasts only a minute or two."""
    import astropy.units as u
    from astropy.time import Time
    from obsplan.observatories import get_site
    from obsplan.astronomy.visibility import check_interval, keyhole_window
    site = get_site("keck2")
    t0 = Time("2027-03-10T10:00:00")
    lst = t0.sidereal_time("apparent", longitude=site.longitude_deg * u.deg).deg
    tgt = dict(ra=(lst + 5) % 360, dec=site.latitude_deg + 0.6)        # grazes the keyhole for ~1 min
    kw = keyhole_window(tgt, t0, t0 + 1 * u.hour, site, 89.5)
    assert kw is not None and 0.5 < (kw[1] - kw[0]).to_value(u.min) < 2
    iss = [i for i in check_interval(tgt, t0, t0 + 1 * u.hour, site) if i["code"] == "keyhole"]
    assert iss and "can't track" in iss[0]["message"]
    assert not [i for i in check_interval(dict(ra=tgt["ra"], dec=site.latitude_deg + 1.0), t0, t0 + 1 * u.hour, site)
                if i["code"] == "keyhole"]
