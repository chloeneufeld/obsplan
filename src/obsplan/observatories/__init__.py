"""Versioned observatory/site definitions (see sites.yaml)."""
from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml
import astropy.units as u
from astropy.coordinates import EarthLocation

_HERE = Path(__file__).parent


@dataclass(frozen=True)
class Site:
    key: str
    name: str
    short: str
    latitude_deg: float
    longitude_deg: float
    elevation_m: float
    timezone: str
    min_elevation_deg: float = 0.0
    max_elevation_deg: float = 90.0
    default_twilight: str = "nautical"
    instruments: tuple = ()
    source: str = ""
    verified: bool = False
    note: str = ""
    provenance: tuple = ()
    pointing_limits: tuple = ()        # ({az_min, az_max, min_elevation_deg, label}, ...)
    guiding_warning_deg: float | None = None

    def elevation_limit(self, az_deg):
        """Lowest usable elevation (deg) at azimuth ``az_deg`` (scalar or array): the general limit,
        raised inside any azimuth zone listed in ``pointing_limits`` (e.g. Keck II's Nasmyth deck)."""
        import numpy as np
        az = np.mod(np.asarray(az_deg, dtype=float), 360.0)
        lim = np.full(az.shape, float(self.min_elevation_deg))
        for z in self.pointing_limits:
            a0, a1 = float(z["az_min"]), float(z["az_max"])
            inside = (az >= a0) & (az <= a1) if a0 <= a1 else (az >= a0) | (az <= a1)
            lim = np.where(inside, np.maximum(lim, float(z["min_elevation_deg"])), lim)
        return lim if lim.ndim else float(lim)

    def limit_text(self) -> str:
        z = "; ".join(f"{float(x['min_elevation_deg']):g}° at azimuth {float(x['az_min']):g}–{float(x['az_max']):g}°"
                      for x in self.pointing_limits)
        return f"{self.min_elevation_deg:g}–{self.max_elevation_deg:g}° elevation" + (f" ({z})" if z else "")

    @property
    def location(self) -> EarthLocation:
        return EarthLocation.from_geodetic(self.longitude_deg * u.deg, self.latitude_deg * u.deg,
                                           self.elevation_m * u.m)

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    def to_dict(self) -> dict:
        d = {k: getattr(self, k) for k in self.__dataclass_fields__}
        d["instruments"] = list(self.instruments)
        d["provenance"] = [dict(x) for x in self.provenance]
        d["pointing_limits"] = [dict(x) for x in self.pointing_limits]
        d["limit_text"] = self.limit_text()
        return d


@lru_cache
def _load() -> dict:
    return yaml.safe_load((_HERE / "sites.yaml").read_text())


def get_site(key: str = "keck2") -> Site:
    data = _load()
    aliases = {"keck": "keck2", "keckii": "keck2", "keck 2": "keck2"}
    k = aliases.get(key.lower(), key.lower())
    if k not in data:
        raise KeyError(f"Unknown observatory {key!r}; known: {sorted(data)}")
    d = dict(data[k])
    d["instruments"] = tuple(d.get("instruments", ()))
    d["provenance"] = tuple(d.get("provenance", ()))
    d["pointing_limits"] = tuple(d.get("pointing_limits", ()))
    return Site(key=k, **d)


def list_sites() -> list[str]:
    return sorted(_load())
