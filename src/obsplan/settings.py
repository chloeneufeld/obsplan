"""Locations and global switches.

obsplan keeps **your data** and **its own files** in two separate places.

Your data folder (you choose it; default ``~/obsplan-data``)::

    obsplan-data/
        obsplan.sqlite          every run: targets, pointings, schedules, observing log
        backups/runs/           one readable JSON file per run, kept up to date automatically
        backups/snapshots/      rolling copies of obsplan.sqlite
        backups/deleted/        a JSON copy of every run you delete
        exports/                starlists, finding charts and other files you export

    Choose or change it with ``obsplan data-dir PATH`` (``--move`` brings the
    current data along), per command with ``obsplan --data PATH ...``, or with
    the ``OBSPLAN_DATA`` environment variable.  Put it wherever you keep your
    work (a synced Dropbox/iCloud folder works; avoid opening the same folder
    from two computers at the same time).

obsplan's own folder (``~/.obsplan``, override with ``OBSPLAN_HOME``)::

    ~/.obsplan/
        config.json             remembers where your data folder is
        cache/legacy/, cache/ned/   downloaded survey images and NED answers (re-creatable)

Nothing is stored inside the installed package, and the browser only keeps
display preferences, so upgrading obsplan, reinstalling it, or clearing the
browser cache never touches your runs.

Set ``OBSPLAN_OFFLINE=1`` to never touch the network (cached data only).
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_DATA_DIRNAME = "obsplan-data"


def _truthy(v: str | None) -> bool:
    return str(v).lower() in {"1", "true", "yes", "on"}


@dataclass
class Settings:
    home: Path = field(default_factory=lambda: Path(os.environ.get("OBSPLAN_HOME", Path.home() / ".obsplan")).expanduser())
    offline: bool = field(default_factory=lambda: _truthy(os.environ.get("OBSPLAN_OFFLINE")))
    http_timeout_s: float = 30.0
    user_agent: str = "obsplan (observing planner)"
    data_override: Path | None = None           # set by ``obsplan --data PATH``

    # ------------------------------------------------------------ config file (pointer to the data folder)
    @property
    def config_path(self) -> Path:
        return self.home / "config.json"

    def _config(self) -> dict:
        try:
            return json.loads(self.config_path.read_text())
        except (OSError, ValueError):
            return {}

    @property
    def data_dir_source(self) -> str:
        if self.data_override:
            return "--data"
        if os.environ.get("OBSPLAN_DATA"):
            return "OBSPLAN_DATA"
        if self._config().get("data_dir"):
            return "config"
        return "default"

    @property
    def data_dir(self) -> Path:
        src = self.data_dir_source
        if src == "--data":
            p = self.data_override
        elif src == "OBSPLAN_DATA":
            p = os.environ["OBSPLAN_DATA"]
        elif src == "config":
            p = self._config()["data_dir"]
        else:
            p = Path.home() / DEFAULT_DATA_DIRNAME
        return Path(p).expanduser().resolve()

    @property
    def configured(self) -> bool:
        return self.data_dir_source != "default"

    def set_data_dir(self, path) -> Path:
        """Remember ``path`` as the data folder (writes ``~/.obsplan/config.json``)."""
        p = Path(path).expanduser().resolve()
        self.home.mkdir(parents=True, exist_ok=True)
        cfg = self._config()
        cfg["data_dir"] = str(p)
        tmp = self.config_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg, indent=1))
        os.replace(tmp, self.config_path)
        return p

    # ------------------------------------------------------------ derived locations
    @property
    def db_path(self) -> Path:
        return Path(os.environ.get("OBSPLAN_DB") or (self.data_dir / "obsplan.sqlite")).expanduser()

    @property
    def export_dir(self) -> Path:
        return self.data_dir / "exports"

    @property
    def cache_dir(self) -> Path:
        return self.home / "cache"

    def ensure(self) -> "Settings":
        for p in (self.home, self.cache_dir, self.data_dir, self.export_dir):
            p.mkdir(parents=True, exist_ok=True)
        return self


settings = Settings()
