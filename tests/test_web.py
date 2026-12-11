import pytest
from fastapi.testclient import TestClient

from obsplan.web.app import PAGES, create_app


@pytest.fixture(scope="module")
def client(demo):
    p, rid, _ = demo
    app = create_app(str(p.path))
    return TestClient(app), rid


def test_pages_render(client):
    c, rid = client
    assert c.get("/").status_code == 200
    for page in PAGES:
        assert c.get(f"/runs/{rid}/{page}").status_code == 200, page


def test_api_round_trip(client):
    c, rid = client
    tg = c.get(f"/api/runs/{rid}/targets").json()
    t = next(x for x in tg if x["name"] == "NGC4214")
    r = c.patch(f"/api/targets/{t['id']}", json=dict(priority=1, revision=t["revision"]))
    assert r.status_code == 200 and r.json()["priority"] == 1
    r = c.patch(f"/api/targets/{t['id']}", json=dict(priority=2, revision=t["revision"]))   # stale
    assert r.status_code == 409 and r.json()["error"]["code"] == "stale_revision"
    v = c.post(f"/api/runs/{rid}/visibility", json=dict(date="2027-03-09")).json()
    assert v["targets"] and len(v["times_local_full"]) == len(v["times_utc"])
    meta = c.get(f"/api/targets/{t['id']}/image.json").json()
    assert meta["wcs"]["nx"] == 575
    assert c.get(f"/api/targets/{t['id']}/image.png").headers["content-type"] == "image/png"
    assert c.get(f"/api/targets/{t['id']}/chart.png").status_code == 200
    n1 = c.get(f"/api/runs/{rid}").json()["nights"][0]["id"]
    assert "errors" not in c.get(f"/api/runs/{rid}/nights/{n1}/validate").json()
    s = c.get(f"/api/runs/{rid}/export/starlist?night_id={n1}").json()
    assert s["n"] > 5
    std = c.post("/api/standards/recommend", json=dict(params=dict(slicer="medium", blue_grating="BM", blue_cwave=4950))).json()
    assert std["standards"]


def test_import_preview_then_commit(client):
    c, rid = client
    csv = "name,ra,dec,vel\nNewGal,10.5,-5.25,1500\n"
    pv = c.post(f"/api/runs/{rid}/targets/import", data=dict(text=csv, dry_run="true")).json()
    assert pv["targets"][0]["action"] == "create"
    assert not any(t["name"] == "NewGal" for t in c.get(f"/api/runs/{rid}/targets").json())
    res = c.post(f"/api/runs/{rid}/targets/import", data=dict(text=csv, dry_run="false")).json()
    assert res["created"] == ["NewGal"]


def test_static_assets_are_versioned(client):
    """After an upgrade the browser must not mix new pages with old cached scripts."""
    c, rid = client
    html = c.get(f"/runs/{rid}/schedule").text
    assert "/static/js/schedule.js?v=" in html and "/static/js/visplot.js?v=" in html
    assert c.get("/static/js/visplot.js").headers["cache-control"] == "no-cache"


def test_target_page(client):
    """Each target has its own page; reminder links with ?target= land there."""
    c, rid = client
    t = c.get(f"/api/runs/{rid}/targets").json()[0]
    r = c.get(f"/runs/{rid}/targets/{t['id']}")
    assert r.status_code == 200 and "targetPage()" in r.text and t["name"] in r.text
    r = c.get(f"/runs/{rid}/targets?target={t['id']}&pointing=5", follow_redirects=False)
    assert r.status_code in (302, 307) and r.headers["location"] == f"/runs/{rid}/targets/{t['id']}?pointing=5"
    assert c.get(f"/runs/{rid}/pointings").status_code == 404
    html = c.get(f"/runs/{rid}/overview").text
    assert html.index("Instrument setups") < html.index(">Targets")       # setups come before targets


def test_targets_page_has_the_visibility_plot(client):
    c, rid = client
    assert "visPage()" in c.get(f"/runs/{rid}/targets").text
    assert c.get("/visibility").status_code == 200                           # quick visibility needs no run


def test_target_overview(client):
    """Planned time per target comes from its fields' exposures; hours up are given per run night."""
    c, rid = client
    o = c.get(f"/api/runs/{rid}/targets/overview").json()
    run = c.get(f"/api/runs/{rid}").json()
    assert [n["id"] for n in o["nights"]] == [n["id"] for n in run["nights"]]
    pts = c.get(f"/api/runs/{rid}/pointings").json()
    with_fields = {p["target_id"] for p in pts if p["role"] == "science"}
    for tid in with_fields:
        v = o["targets"][str(tid)]
        assert v["n_fields"] >= 1 and v["planned_s"] > v["integration_s"] > 0
        assert len(v["nights"]) == len(run["nights"])
        n0 = v["nights"][0]
        assert len(n0["airmass"]) == len(o["nights"][0]["times_utc"]) and "intervals" in n0
    some = next(iter(with_fields))
    assert any(n and n["usable_hours"] > 0 for n in o["targets"][str(some)]["nights"])
    quick = c.get(f"/api/runs/{rid}/targets/overview?vis=0").json()
    assert quick["targets"][str(some)]["planned_s"] == o["targets"][str(some)]["planned_s"]
    assert quick["targets"][str(some)]["nights"] == []


def test_settings_without_a_run(client):
    """The gear on the start page opens Settings even with no run open."""
    c, rid = client
    r = c.get("/settings")
    assert r.status_code == 200 and "Connection" in r.text and "Default observing constraints" not in r.text
