"""Run archives (JSON) and automatic backups: nothing is lost on upgrade, delete or a fresh machine."""
import json

import pytest


def _counts(data):
    return {k: len(v) for k, v in data["tables"].items()}


def test_archive_round_trip_into_other_database(demo, tmp_path):
    from obsplan import Project
    p, rid, _ = demo
    data = p.export_run_archive(rid)
    assert data["format"] == "obsplan-run" and data["tables"]["targets"] and data["tables"]["pointings"]
    json.dumps(data)                                       # plain JSON
    q = Project(tmp_path / "other.sqlite")
    r = q.import_run_archive(json.loads(json.dumps(data)))
    back = q.export_run_archive(r["run_id"])
    assert _counts(back) == _counts(data)
    # references are remapped consistently: every pointing still points at a target of the same name
    t_old = {t["id"]: t["name"] for t in p.list_targets(rid)}
    t_new = {t["id"]: t["name"] for t in q.list_targets(r["run_id"])}
    assert sorted(t_old[x["target_id"]] for x in p.list_pointings(rid)) == \
        sorted(t_new[x["target_id"]] for x in q.list_pointings(r["run_id"]))
    assert len(q.list_blocks(r["run_id"])) == len(p.list_blocks(rid))


def test_import_next_to_original_gets_new_name_and_ids(demo):
    p, rid, _ = demo
    data = p.export_run_archive(rid)
    r = p.import_run_archive(data)
    try:
        assert r["run_id"] != rid and "(imported" in r["name"]
        assert {t["name"] for t in p.list_targets(r["run_id"])} == {t["name"] for t in p.list_targets(rid)}
        assert not set(x["id"] for x in p.list_targets(r["run_id"])) & set(x["id"] for x in p.list_targets(rid))
    finally:
        p.delete_run(r["run_id"])


def test_import_rejects_garbage(project):
    with pytest.raises(project.ValidationError):
        project.import_run_archive({"hello": 1})
    with pytest.raises(project.ValidationError):
        project.import_run_archive({"format": "obsplan-run", "format_version": 99, "tables": {}})


def test_unknown_columns_are_ignored(project):
    r = project.create_run("Old")
    project.add_night(r["id"], "2027-03-09")
    data = project.export_run_archive(r["id"])
    data["tables"]["nights"][0]["column_from_the_future"] = 7
    out = project.import_run_archive(data, rename="Copy")
    assert out["name"] == "Copy" and project.list_runs()


def test_auto_backup_writes_json_and_snapshot_and_tracks_changes(project):
    r = project.create_run("Backup me")
    first = project.backups.tick()
    assert first["exported"] and first["snapshot"]
    d = project.backups.dir
    files = list((d / "runs").glob("*.json"))
    assert len(files) == 1 and json.loads(files[0].read_text())["run_name"] == "Backup me"
    assert project.backups.tick()["exported"] == []        # nothing changed
    project.add_night(r["id"], "2027-03-01")
    assert project.backups.tick()["exported"]              # change detected
    st = project.storage_info()
    assert st["backups"]["last_snapshot"] and st["database"].endswith("test.sqlite")


def test_deleted_run_is_archived_first(project):
    r = project.create_run("Doomed")
    project.add_night(r["id"], "2027-03-01")
    project.backups.tick()
    project.delete_run(r["id"])
    deleted = list((project.backups.dir / "deleted").glob("Doomed-*.json"))
    assert deleted
    back = project.import_run_archive(json.loads(deleted[0].read_text()))
    assert back["name"] == "Doomed" and project.get_run(back["run_id"])["nights"]
    project.backups.tick()
    live = [f.name for f in (project.backups.dir / "runs").glob("*.json")]
    assert live == [f"Doomed-{back['run_id']}.json"]


def test_snapshot_pruning(tmp_path):
    from obsplan.project.archive import prune_snapshots
    for i in range(30):
        (tmp_path / f"obsplan-20200101-0000{i:02d}.sqlite").write_text("x")
    prune_snapshots(tmp_path, keep_recent=5)
    assert len(list(tmp_path.glob("*.sqlite"))) == 5


def test_web_archive_download_and_upload(demo):
    from fastapi.testclient import TestClient
    from obsplan.web.app import create_app
    p, rid, _ = demo
    app = create_app(str(p.path))
    c = TestClient(app)
    res = c.get(f"/api/runs/{rid}/archive.json")
    assert res.status_code == 200 and "attachment" in res.headers["content-disposition"]
    up = c.post("/api/runs/import-archive", files={"file": ("a.json", res.content, "application/json")},
                data={"rename": "Uploaded"})
    assert up.status_code == 200, up.text
    assert up.json()["name"] == "Uploaded"
    bad = c.post("/api/runs/import-archive", files={"file": ("a.json", b"nope", "application/json")})
    assert bad.status_code == 422
    s = c.get("/api/storage").json()
    assert s["database"] and s["backups"]["directory"]
    app.state.project.delete_run(up.json()["run_id"])


def test_data_folder_choice(tmp_path, monkeypatch):
    from obsplan.settings import Settings
    monkeypatch.delenv("OBSPLAN_DATA", raising=False)
    monkeypatch.delenv("OBSPLAN_DB", raising=False)
    s = Settings(home=tmp_path / "dot-obsplan")
    assert not s.configured and s.data_dir.name == "obsplan-data"
    s.set_data_dir(tmp_path / "my data")
    assert s.configured and s.data_dir == (tmp_path / "my data").resolve()
    assert s.db_path == s.data_dir / "obsplan.sqlite" and s.export_dir.parent == s.data_dir
    assert s.cache_dir.parent == s.home                     # re-creatable cache is not user data
    monkeypatch.setenv("OBSPLAN_DATA", str(tmp_path / "env"))
    assert s.data_dir_source == "OBSPLAN_DATA"


def test_cli_data_dir_move(tmp_path, monkeypatch, capsys):
    from obsplan import cli, settings as S
    monkeypatch.delenv("OBSPLAN_DATA", raising=False)
    monkeypatch.setattr(S.settings, "home", tmp_path / "dot")
    old, new = tmp_path / "old", tmp_path / "new"
    S.settings.set_data_dir(old)
    cli.main(["new-run", "Moved run"])
    cli.main(["data-dir", str(new), "--move"])
    assert S.settings.data_dir == new.resolve()
    capsys.readouterr()
    cli.main(["runs"])
    assert "Moved run" in capsys.readouterr().out
    assert (old / "obsplan.sqlite").exists()               # the original is left in place
