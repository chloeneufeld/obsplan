"""Tonight state and schema migration."""
import pytest



@pytest.fixture()
def run(tmp_path):
    from obsplan.project import Project
    from obsplan.examples import load_demo
    p = Project(tmp_path / "x.sqlite")
    rid = load_demo(p)["run"]["id"]
    return p, rid, p.get_run(rid)["nights"][0]["id"]


def test_tonight_state_and_history(run):
    p, rid, n1 = run
    st = p.console_state(rid, n1, "2027-03-10T05:18:00Z")
    std = next(b for b in st["blocks"] if b["id"] == st["next_id"])
    assert std["label"] == "g191b2b" and st["twilight"]["nautical"][0]["utc"] < st["now_utc"]
    cur = st["current"]
    assert cur["block_id"] == std["id"] and 1 < cur["airmass_now"] < 1.5 and cur["issues_if_now"] == []
    p.finish_block(std["id"], "2027-03-10T05:36:00Z")
    st = p.console_state(rid, n1, "2027-03-10T05:36:00Z")
    assert st["next_id"] != std["id"] and p.get_block(std["id"])["status"] == "done"
    assert p.reopen_block(std["id"])["status"] == "planned"


def _schema(e):
    from sqlalchemy import inspect
    i = inspect(e)
    return {t: sorted(c["name"] for c in i.get_columns(t)) for t in i.get_table_names() if t != "alembic_version"}


def test_upgrade_real_v02_database(tmp_path):
    """The fixture was written by obsplan 0.2 itself."""
    import shutil
    from pathlib import Path
    from obsplan.project import Project
    from obsplan.project.db import make_engine, init_db
    src = Path(__file__).with_name("fixtures") / "db_v0_2.sqlite"
    db = tmp_path / "v02.sqlite"
    shutil.copy(src, db)
    p = Project(db)
    assert p.migration["upgraded_from"] and Path(p.migration["backup"]).exists()      # backed up first
    fresh = make_engine(tmp_path / "fresh.sqlite")
    init_db(fresh)
    assert _schema(p.engine) == _schema(fresh)
    assert len(p.list_targets(1)) == 34
    with p.engine.connect() as c:                                                   # rows of the old frame table survive
        assert c.exec_driver_sql("select filename from exposures").scalar() == "kb270310_00002.fits"
    assert Project(db).migration["upgraded_from"] is None                           # idempotent


def test_upgrade_v01_style_database(tmp_path):
    import shutil
    from pathlib import Path
    from obsplan.project import Project
    db = tmp_path / "v01.sqlite"
    shutil.copy(Path(__file__).with_name("fixtures") / "db_v0_2.sqlite", db)
    from obsplan.project.db import make_engine
    e = make_engine(db)
    with e.begin() as c:        # remove what 0.2 added (non-FK parts), as in a 0.1 database
        for t, col in (("configurations", "deleted"), ("blocks", "actual_start_utc"), ("blocks", "actual_end_utc"),
                       ("schedules", "meta"), ("exposures", "source"), ("exposures", "header")):
            c.exec_driver_sql(f'ALTER TABLE {t} DROP COLUMN {col}')
        c.exec_driver_sql("DROP TABLE log_notes")
    e.dispose()
    p = Project(db)
    assert "configurations.deleted" in p.migration["legacy"] and "log_notes" in p.migration["legacy"]
    assert len(p.list_configurations(1)) >= 1
