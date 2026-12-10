import os
import tempfile

import pytest

_HOME = tempfile.mkdtemp(prefix="obsplan-test-")
os.environ["OBSPLAN_HOME"] = _HOME
os.environ["OBSPLAN_DATA"] = os.path.join(_HOME, "obsplan-data")
os.environ["OBSPLAN_OFFLINE"] = "1"


@pytest.fixture()
def project(tmp_path):
    from obsplan.project import Project
    return Project(tmp_path / "test.sqlite")


@pytest.fixture(scope="session")
def demo(tmp_path_factory):
    from obsplan.project import Project
    from obsplan.examples import load_demo
    p = Project(tmp_path_factory.mktemp("demo") / "demo.sqlite")
    out = load_demo(p)
    return p, out["run"]["id"], out
