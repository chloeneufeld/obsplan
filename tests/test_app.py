"""The web app end to end: quick visibility, reminders, Tonight, night plan, presets, NED, night sheet, survey images."""
import numpy as np
import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def client(demo):
    from obsplan.web.app import create_app
    p, rid, _ = demo
    return TestClient(create_app(str(p.path))), p, rid


# ------------------------------------------------------------------ quick visibility
def test_parse_quick_targets_formats():
    from obsplan.astronomy.quick import parse_targets
    t, issues = parse_targets("NGC4214 12:15:39.2 +36:19:37\nmyfield 183.913 36.327\n12 15 39.2 +36 19 37\n"
                              "NGC4214 12 15 39.20 +36 19 37.0 2000 rotdest=60 rotmode=pa\n# comment\n\nNGC 4214")
    assert [x["name"] for x in t] == ["NGC4214", "myfield", "target 3", "NGC4214"]
    assert all(abs(x["ra"] - 183.913) < 0.01 for x in t)
    assert len(issues) == 1 and "NGC 4214" in issues[0]          # offline: NED lookup cannot run


def test_quick_visibility_api_and_page(client):
    c, _, _ = client
    r = c.post("/api/visibility", json=dict(text="NGC4214 12:15:39.2 +36:19:37", date="2027-03-09", max_airmass=2))
    d = r.json()
    assert r.status_code == 200 and d["targets"][0]["name"] == "NGC4214" and d["targets"][0]["intervals"]
    assert len(d["targets"][0]["azimuth"]) == len(d["times_utc"])
    assert c.post("/api/visibility", json=dict(text="")).json()["targets"] == []
    cal = c.post("/api/calendar", json=dict(text="NGC4214 183.91 36.33", start="2027-03-01", days=3)).json()
    assert len(cal["dates"]) == 3 and len(cal["targets"][0]["hours"]) == 3
    assert c.get("/visibility").status_code == 200


# ------------------------------------------------------------------ overview reminders, tonight, print
def test_reminders_are_concrete(client):
    c, p, rid = client
    d = c.get(f"/api/runs/{rid}/overview").json()
    assert "reminders" in d and "readiness" not in d
    texts = " | ".join(r["text"] for r in d["reminders"])
    assert "no pointings" in texts                       # e.g. NGC1569 in the demo catalog has none
    assert all(r["link"].startswith(f"/runs/{rid}/") for r in d["reminders"])
    assert "verified" not in texts and "sky field" not in texts   # no judgment calls, only problems
    assert d["counts"]["targets"] > 0


def test_tonight_toggle_done_and_reopen(client):
    c, p, rid = client
    n = p.get_run(rid)["nights"][0]["id"]
    b = next(x for x in p.list_blocks(rid, night_id=n) if x["start_utc"] and x["status"] == "planned")
    assert c.post(f"/api/blocks/{b['id']}/finish", json={"status": "done"}).status_code == 200
    assert next(x for x in p.list_blocks(rid, night_id=n) if x["id"] == b["id"])["status"] == "done"
    assert c.post(f"/api/blocks/{b['id']}/reopen").json()["status"] == "planned"
    back = next(x for x in p.list_blocks(rid, night_id=n) if x["id"] == b["id"])
    assert back["status"] == "planned" and back.get("actual_start_utc") is None
    assert c.get(f"/runs/{rid}/tonight").status_code == 200


def test_printable_night_plan(client):
    from obsplan.exporters.nightplan import night_plan
    c, p, rid = client
    n = p.get_run(rid)["nights"][0]
    d = night_plan(p, rid, n["id"])
    assert d["zones"] == ["Keck II (HST)", "UT"] and d["starlist"]
    assert all(len(r["times"]) == 2 and all("–" in t for t in r["times"]) for r in d["rows"])     # every zone: the whole slot
    assert d["times"]["names"][0] == "Sunset" and [len(r["values"]) for r in d["times"]["rows"]] == [6, 6]
    sci = next(r for r in d["rows"] if r["kind"] == "science")
    assert sci["ra"] and sci["dec"].startswith(("+", "-")) and sci["airmass"]
    assert any(r["warnings"] for r in d["rows"]) and d["any_warnings"]               # warnings are kept apart from notes
    t = next(x for x in d["targets"] if x["id"] == sci["target_id"])                 # each target with its pointings
    q = next(x for x in t["pointings"] if x["role"] == "science")
    assert q["configuration_name"] and q["exposure_summary"] and t["windows"] == [sci["times"][0]]
    assert d["figure"].startswith("<svg") and "sunset" in d["figure"] and sci["label"] in d["figure"]   # the night at a glance
    assert "Moon" in d["figure"]                                                     # ... with the hours the Moon is up
    (s,) = d["setups"]                                                               # the setups, as entered at the telescope
    assert s["name"] == sci["config"] and s["slicer"] == "Medium" and s["binning"]
    assert s["blue"]["grating"] == "BM" and s["blue"]["cwave"] == "4950" and s["blue"]["readout"] and "–" in s["blue"]["band"]
    assert s["red"]["grating"] == "RH2" and s["red"]["cwave"] == "6600"
    # a third zone of your choosing; one that matches the site or UT adds nothing
    d3 = night_plan(p, rid, n["id"], tz_name="America/Chicago", figure=False)
    assert d3["zones"][2] == "Chicago (CST)" and len(d3["rows"][0]["times"]) == 3 and d3["figure"] == ""
    hst, ut, chi = (int(x[:2]) for x in d3["rows"][0]["times"])
    assert (ut - hst) % 24 == 10 and (ut - chi) % 24 == 6
    for same in ("Pacific/Honolulu", "UTC", "Not/AZone", None):
        assert len(night_plan(p, rid, n["id"], tz_name=same, figure=False)["zones"]) == 2
    p.update_target(sci["target_id"], notes="guide star is faint")
    html = c.get(f"/runs/{rid}/print?night={n['id']}&tz=America/Chicago").text
    assert "Afternoon calibrations" in html and sci["label"] in html and q["name"] in html and q["exposure_summary"] in html
    assert "guide star is faint" in html and "Chicago (CST)" in html and f"/api/targets/{t['id']}/chart.png" in html
    assert "LST" not in html and "<th>#</th>" not in html and '<svg class="nightfig"' in html
    assert "Instrument setups" in html and "Cwave" in html


def test_moon_spans():
    """The hours the Moon is up, with rising and setting interpolated between samples."""
    import numpy as np
    from astropy.time import Time
    from obsplan.exporters.nightfig import moon_spans
    t = Time("2027-03-10T04:00:00") + np.arange(7) * 3600 * __import__("astropy.units", fromlist=["s"]).s
    hm = lambda x: x.isot[11:16]
    assert [(hm(a), hm(b)) for a, b in moon_spans(t, [10, 5, -5, -10, -2, 2, 6])] == [("04:00", "05:30"), ("08:30", "10:00")]
    assert moon_spans(t, [-5] * 7) == [] and [(hm(a), hm(b)) for a, b in moon_spans(t, [5] * 7)] == [("04:00", "10:00")]


def test_rubin_on_quick_visibility(client):
    from obsplan.observatories import get_site, list_sites
    c, _, _ = client
    assert list_sites() == ["keck2", "rubin"]
    s = get_site("rubin")
    assert (s.latitude_deg, s.longitude_deg, s.elevation_m, s.timezone) == (-30.24463, -70.74942, 2647, "America/Santiago")
    assert "Vera C. Rubin Observatory" in c.get("/visibility").text


def test_simple_preset_overhead():
    from obsplan.instruments import get_instrument
    k = get_instrument("kcwi")
    cfg = dict(slicer="medium", blue_grating="BM", blue_cwave=4950, red_grating="RH2", red_cwave=6600)
    e = k.estimate(dict(n_exp=3, exptime_s=1200, n_sky=1, sky_exptime_s=600, overhead_s=900), cfg)
    assert e["total_s"] == pytest.approx(85 * 60)
    d = k.estimate(dict(n_exp=3, exptime_s=1200, n_sky=1, sky_exptime_s=600), cfg)
    assert d["total_s"] == pytest.approx(3600 + 600 + d["overhead_total_s"], abs=1)


# ------------------------------------------------------------------ NED parsing (astroquery's own fixtures + old layout)
def test_ned_object_table_current_and_old_columns():
    from astropy.table import Table
    from obsplan.resolvers.ned import parse_object_table, parse_distance_table
    new = Table(rows=[("NGC 4214", 183.91337, 36.32705, 0.000970, 291.0, "G")],
                names=["Object Name", "RA", "Dec", "Redshift (z)", "cz", "Phys Type"])
    d = parse_object_table(new, "ngc 4214")
    assert d == dict(name="NGC 4214", ra=183.91337, dec=36.32705, velocity_kms=291.0, redshift=0.000970, object_type="G")
    old = Table(rows=[("NGC 4214", 183.91337, 36.32705, 291.0, 0.000970, "G")],
                names=["Object Name", "RA", "DEC", "Velocity", "Redshift", "Type"])
    assert parse_object_table(old, "x")["dec"] == 36.32705 and parse_object_table(old, "x")["velocity_kms"] == 291.0
    only_z = Table(rows=[("X", 10.0, -5.0, 0.01)], names=["Object Name", "RA", "Dec", "Redshift (z)"])
    assert parse_object_table(only_z, "x")["velocity_kms"] == pytest.approx(2997.9, abs=0.1)
    dist = Table(rows=[(1, 22.1, "TRGB"), (2, 20.9, "SBF"), (3, 0.0, "x")], names=["No.", "Distance", "Method"])
    assert parse_distance_table(dist) == [22.1, 20.9]


def test_ned_fixture_from_astroquery():
    import os
    from astropy.io.votable import parse
    import astroquery.ipac.ned as ned_mod
    from obsplan.resolvers.ned import parse_object_table
    path = os.path.join(os.path.dirname(ned_mod.__file__), "tests", "data", "query_object.xml")
    t = parse(path).get_first_table().to_table(use_names_over_ids=True)     # as astroquery itself parses it
    d = parse_object_table(t, "crab")
    assert d["ra"] == pytest.approx(83.633107) and d["dec"] == pytest.approx(22.014486) and d["name"] == "Crab Pulsar"


def test_resolve_target_fills_velocity_distance_redshift(project, monkeypatch):
    from obsplan.resolvers import ned
    from obsplan.settings import settings
    monkeypatch.setattr(settings, "offline", False)
    monkeypatch.setattr(ned, "_ned_object", lambda n: dict(name="NGC 4214", ra=183.91337, dec=36.32705,
                                                            velocity_kms=291.0, redshift=0.000970, object_type="G"))
    monkeypatch.setattr(ned, "_ned_distances", lambda n: [3.1, 2.8, 2.9])
    r = project.create_run("N")
    t = project.add_target(r["id"], name="NGC4214_nedtest", ra=183.9133, dec=36.3269)
    out = project.resolve_target(t["id"])
    nt = out["target"]
    assert nt["velocity_kms"] == 291.0 and nt["redshift"] == 0.000970 and nt["distance_mpc"] == pytest.approx(2.9)
    assert "NED-D" in nt["distance_source"] and out["resolved"]["offset_from_catalog_arcsec"] < 10


# ------------------------------------------------------------------ night sheet, starlist line, survey layers
def test_night_log_defaults_save_and_plan_rows(client):
    c, p, rid = client
    n = p.get_run(rid)["nights"][0]
    log = c.get(f"/api/runs/{rid}/nights/{n['id']}/log").json()
    assert log["title_date"].startswith("2027 Mar 09") and "KCWI" in log["telescope"]
    assert log["setups"] and log["setups"][0]["slicer"] and log["setups"][0]["blue_grating"]
    rows = c.get(f"/api/runs/{rid}/nights/{n['id']}/log/from_plan").json()
    assert rows and {"sci", "std"} <= {r["obs_type"] for r in rows}
    sci = [r for r in rows if r["obs_type"] == "sci"]
    assert sci[0]["b_exptime"] and sci[0]["pa"] != ""
    rows[0]["b_frame"], rows[0]["r_frame"] = "30", "36-37"
    body = dict(revision=log["revision"], observers="A. Observer, B. Observer", rows=rows + [dict(kind="separator", target="")])
    saved = c.put(f"/api/runs/{rid}/nights/{n['id']}/log", json=body).json()
    assert saved["revision"] == log["revision"] + 1 and saved["rows"][-1]["kind"] == "separator"
    stale = c.put(f"/api/runs/{rid}/nights/{n['id']}/log", json=dict(revision=log["revision"], rows=[]))
    assert stale.status_code == 409
    csv = c.get(f"/api/runs/{rid}/nights/{n['id']}/log.csv")
    assert csv.status_code == 200 and "2027mar09_log.csv" in csv.headers["content-disposition"]
    text = csv.text
    assert "Observers: A. Observer, B. Observer" in text and "Target Type,Slicer,Blue Grating" in text and ",30," in text
    tsv = c.get(f"/api/runs/{rid}/nights/{n['id']}/log.tsv").text
    assert "TARGET\tFrame #\tExptime\tPA\tUT Time" in tsv
    # the sheet travels with the run archive
    arch = p.export_run_archive(rid)
    assert any(x["night_id"] == n["id"] for x in arch["tables"]["night_logs"])


def test_block_starlist_line_matches_export(client):
    c, p, rid = client
    n = p.get_run(rid)["nights"][0]["id"]
    b = next(x for x in p.list_blocks(rid, night_id=n) if x["kind"] == "science" and x["start_utc"])
    lines = c.get(f"/api/blocks/{b['id']}/starlist_line").json()["line"].splitlines()   # one per pointing of the target
    full = p.starlist(rid, night_id=n, comments=False)["text"].splitlines()
    assert len(lines) == len(p.list_pointings(target_id=b["target_id"])) > 1
    assert all(l in full and "rotdest=" in l and "rotmode=pa" in l for l in lines)
    std = next(x for x in p.list_blocks(rid, night_id=n) if x["kind"] == "standard")
    assert "vmag=" in c.get(f"/api/blocks/{std['id']}/starlist_line").json()["line"]


def test_survey_choice_and_galex_wcs(client):
    import numpy as np
    from PIL import Image
    from obsplan.surveys import legacy
    from obsplan.surveys.render import rgb_image
    c, p, rid = client
    keys = [s["key"] for s in c.get("/api/surveys").json()]
    assert keys == ["auto", "ls-dr11", "ls-dr10", "ls-dr9", "sdss", "galex"]
    assert legacy.SURVEYS["auto"]["layers"] == ("ls-dr11", "ls-dr10", "ls-dr9") and legacy.SURVEYS["sdss"]["bands"] == "gri"
    ra, dec, size, ps = 150.0, 2.0, 120, 1.5
    img = np.zeros((size, size, 3), np.uint8)
    img[:10, :, 2] = 255                                      # top of the JPEG = north
    Image.fromarray(img).save(legacy._cache_dir() / f"{legacy._key(ra, dec, 'galex', ps, size, 'jpeg')}.jpg")
    cut = legacy.get_cutout(ra, dec, size=size, pixscale=ps, survey="galex", offline=True)
    assert cut.layer == "galex" and cut.rgb and not cut.synthetic
    sky = cut.wcs.pixel_to_world(size / 2 - 0.5, size / 2 - 0.5)
    assert abs(sky.ra.deg - ra) < 1e-6 and abs(sky.dec.deg - dec) < 1e-6
    north = cut.wcs.pixel_to_world(size / 2 - 0.5, size - 1)
    assert north.dec.deg > dec                                  # last FITS row is north
    rgb = rgb_image(cut)
    assert rgb[-3:, :, 2].mean() > 0.9 and rgb[:3, :, 2].mean() < 0.1
    # a release that is not cached gives a blank WCS grid with a warning, never an error
    t = p.list_targets(rid)[0]
    meta = c.get(f"/api/targets/{t['id']}/image.json?survey=ls-dr11").json()
    assert meta["wcs"]["nx"] > 0 and meta["warnings"]
    assert c.get(f"/api/targets/{t['id']}/image.json?survey=bogus").status_code == 200


def test_pa_convention_marked_verified():
    from obsplan.instruments import get_instrument
    d = get_instrument("kcwi").describe()
    assert d["geometry"]["pa_convention_verified"] is True
    orient = next(x for x in d["provenance"] if x["parameter"].startswith("Footprint orientation"))
    assert orient["status"] == "verified" and orient["empirical_validation"] == "passed"


def test_standard_quick_look_plots(client):
    c, p, rid = client
    info = c.get("/api/standards/g191b2b/plot.json").json()
    assert info["url"] and info["axes"]["x4000"] < info["axes"]["x11000"]
    png = c.get(info["url"])
    assert png.status_code == 200 and png.content[:4] == b"\x89PNG"
    alias = c.get("/api/standards/l970-30/plot.json").json()          # starlist alias -> DRP name
    assert alias["name"] == "wd1105m048" and alias["url"]
    cfg = p.list_configurations(rid)[0]
    withcfg = c.get(f"/api/standards/gd71/plot.json?config_id={cfg['id']}").json()
    assert withcfg["bands"] and withcfg["row"]["arms"]
    from obsplan.instruments.kcwi.standards import load_standards, plot_info
    missing = [s["name"] for s in load_standards()["stars"] if not plot_info(s["name"])["path"]]
    assert not missing, missing


def test_visibility_includes_chosen_standards(client):
    c, p, rid = client
    n = p.get_run(rid)["nights"][0]["id"]
    sched = {b["standard_name"] for b in p.list_blocks(rid, night_id=n) if b.get("standard_name")}
    d = c.post(f"/api/runs/{rid}/visibility", json=dict(night_id=n, standards=["hz44"])).json()
    names = {t["name"]: t for t in d["targets"]}
    assert "hz44" in names and names["hz44"]["kind"] == "standard" and names["hz44"]["airmass"]
    assert sched and sched <= set(names)                     # standards scheduled that night come along
    only = c.post(f"/api/runs/{rid}/visibility", json=dict(night_id=n, target_ids=[], standards=["l970-30"], night_standards=False)).json()
    assert [t["name"] for t in only["targets"]] == ["wd1105m048"]


def test_high_airmass_rising_is_a_warning_not_an_error(project):
    """Above the run's max airmass is a preference (warning); below the telescope's pointing limit is an error."""
    from astropy.time import Time
    import astropy.units as u
    from obsplan.astronomy.visibility import compute_visibility
    r = project.create_run("Rising")
    n = project.add_night(r["id"], "2027-03-09")
    t = project.add_target(r["id"], name="riser", ra=183.9133, dec=36.3269)          # NGC 4214: rises in the east
    pt = project.add_pointing(t["id"], ra=183.9133, dec=36.3269, pa=0)
    v = compute_visibility([dict(name="riser", ra=183.9133, dec=36.3269)], "2027-03-09", step_min=2)
    tv = v.targets[0]
    rise = Time(next(e for e in tv.limit_events if e["kind"] == "enters")["time_utc"])
    def issues(start):
        b = project.add_block(r["id"], pointing_id=pt["id"], night_id=n["id"], start_utc=start.isot[:19] + "Z", duration_s=900)
        out = project.validate_night(r["id"], n["id"])["blocks"].get(b["id"], [])
        project.delete_block(b["id"])
        return {i["code"]: i["level"] for i in out}
    after_rise = issues(rise + 10 * u.min)               # airmass ~3: above 2, but reachable
    assert after_rise.get("airmass") == "warning" and "elevation" not in after_rise
    before_rise = issues(rise - 30 * u.min)               # still below 18 deg
    assert before_rise.get("elevation") == "error"


def test_sdss_gri_cutout_renders_in_color(tmp_path):
    """An SDSS cutout (gri, no BAND keywords) keeps its bands and renders with the Lupton stretch."""
    import numpy as np
    from obsplan.surveys.legacy import load_fits_cutout, tan_header
    from obsplan.surveys.render import rgb_image
    from astropy.io import fits
    h = tan_header(150.0, 2.0, 40, 0.396, 3)
    data = np.random.default_rng(1).normal(0.01, 0.002, (3, 40, 40)).astype("f4")
    data[:, 18:22, 18:22] += np.array([1.0, 2.0, 3.0])[:, None, None]
    fits.writeto(tmp_path / "s.fits", data, h)
    c = load_fits_cutout(tmp_path / "s.fits", layer="sdss", bands="gri")
    assert c.bands == ["g", "r", "i"]
    rgb = rgb_image(c)
    assert rgb.shape == (40, 40, 3) and rgb[20, 20, 0] > rgb[20, 20, 2]   # i (red) brightest here


def test_database_works_in_synced_folders(tmp_path):
    """No write-ahead log (it fails with "disk I/O error" in OneDrive and similar folders); a database left in that
    mode by an older version is switched over when it is opened, keeping its contents."""
    import sqlite3
    from obsplan.project.db import make_engine
    f = tmp_path / "old.sqlite"
    c = sqlite3.connect(f)
    assert c.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
    c.execute("CREATE TABLE t (x)"); c.execute("INSERT INTO t VALUES (7)"); c.commit(); c.close()
    eng = make_engine(f)
    with eng.connect() as conn:
        assert conn.exec_driver_sql("PRAGMA journal_mode").scalar() == "truncate"
        assert conn.exec_driver_sql("SELECT x FROM t").scalar() == 7
    eng.dispose()
    assert not (tmp_path / "old.sqlite-wal").exists() and not (tmp_path / "old.sqlite-shm").exists()


def test_write_failure_is_reported(client, monkeypatch):
    from sqlalchemy.exc import OperationalError
    c, p, rid = client
    def fail(*a, **k):
        raise OperationalError("COMMIT", {}, Exception("disk I/O error"))
    monkeypatch.setattr(type(p), "update_recipe", fail)
    rc = p.list_recipes(rid)[0]
    r = c.patch(f"/api/recipes/{rc['id']}", json=dict(name="x", revision=rc["revision"]))
    assert r.status_code == 503 and "disk I/O error" in r.json()["error"]["message"] and "not saved" in r.json()["error"]["message"]
