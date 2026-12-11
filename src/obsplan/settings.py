"""Where things are kept.

Your data folder (you choose it; default ``~/obsplan-data``) holds ``obsplan.sqlite``, ``backups/`` and
``exports/``.  ``obsplan serve --data PATH`` or the ``OBSPLAN_DATA`` environment variable selects it.

obsplan's own folder (``~/.obsplan``, override with ``OBSPLAN_HOME``) holds ``config.json``, which remembers
the data folder, and ``cache/`` with downloaded survey images and NED answers (safe to delete).

``OBSPLAN_OFFLINE=1`` never touches the network.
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
        if os.environ.get("OBSPLAN_DATA"):
            return "OBSPLAN_DATA"
        if self._config().get("data_dir"):
            return "config"
        return "default"

    @property
    def data_dir(self) -> Path:
        src = self.data_dir_source
        if src == "OBSPLAN_DATA":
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
