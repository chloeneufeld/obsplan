"""Night windows, airmass curves and constraint-aware observing intervals.

This module replaces airmass.org for planning purposes.

Conventions
-----------
* Times are astropy ``Time`` in UTC internally; local strings use the site
  time zone (HST for Keck).
* An observing "night" is identified by the **local evening date** (the
  date on which the night starts), e.g. ``"2027-03-09"`` is the night of
  Feb 18 -> 19 HST.  The night is one continuous interval spanning midnight.
* Altitudes are topocentric and geometric (no refraction).  Airmass is
  ``sec z`` by default; ``"pickering2002"`` is available and is more
  accurate below ~15 deg (differences are < 0.5 % for airmass < 2.5).
* Sun altitude thresholds: sunset/sunrise -0.833 deg, civil -6, nautical
  -12, astronomical -18.
"""
from __future__ import annotations

import datetime as dt
import re
import warnings
from contextlib import contextmanager
from dataclasses import dataclass, field, asdict
from functools import lru_cache

import numpy as np
import astropy.units as u
from astropy.coordinates import AltAz, SkyCoord, get_body
from astropy.time import Time

from ..observatories import Site, get_site
from ..settings import settings

TWILIGHT_ALT = {"sunset": -0.833, "civil": -6.0, "nautical": -12.0, "astronomical": -18.0}
CALC_VERSION = "visibility-1.0 (astropy %s; geometric alt; sec z)"


def _configure_iers():
    from astropy.utils import iers
    try:
        iers.conf.iers_degraded_accuracy = "warn"
        iers.conf.remote_timeout = 5.0
        if settings.offline:
            iers.conf.auto_download = False
    except Exception:  # pragma: no cover - very old astropy
        pass


_configure_iers()


@contextmanager
def _quiet():
    """Silence astropy IERS/ERFA 'dubious year' chatter for future dates."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        yield


def airmass_from_alt(alt_deg, model: str = "secz"):
    alt = np.asarray(alt_deg, float)
    with np.errstate(divide="ignore", invalid="ignore"):
        if model == "pickering2002":
            h = np.clip(alt, 0.0, 90.0)
            am = 1.0 / np.sin(np.radians(h + 244.0 / (165.0 + 47.0 * h ** 1.1)))
        else:
            am = 1.0 / np.sin(np.radians(alt))
    return np.where(alt > 0, am, np.inf)


def resolve_tz(tz, site: Site | None = None):
    """'site' (default) | 'utc' | 'local' (this computer) | any IANA name -> tzinfo."""
    from zoneinfo import ZoneInfo
    if tz is None or tz == "site":
        return (site or get_site("keck2")).tz
    if str(tz).lower() in ("utc", "ut"):
        return dt.timezone.utc
    if tz == "local":
        return dt.datetime.now().astimezone().tzinfo
    return ZoneInfo(tz)


def local_str(t: Time, site: Site, fmt: str = "%H:%M", tz=None) -> str:
    return t.to_datetime(timezone=dt.timezone.utc).astimezone(resolve_tz(tz, site)).strftime(fmt)


_TOKEN = re.compile(r"\[\[t:([0-9T:\-]+Z)\]\]")


def tok(t: Time) -> str:
    """A time placeholder inside messages; rendered in the reader's chosen zone.

    The browser replaces these in whatever zone the user selected (HST, UT or
    their own); Python callers use :func:`render_times`.
    """
    return f"[[t:{t.isot[:19]}Z]]"


def render_times(text: str, site: Site | None = None, tz=None, label: bool = True) -> str:
    z = resolve_tz(tz, site)
    def rep(m):
        d = dt.datetime.fromisoformat(m.group(1).replace("Z", "+00:00")).astimezone(z)
        return d.strftime("%H:%M") + (" " + (d.tzname() or "") if label else "")
    return _TOKEN.sub(rep, text)


# ------------------------------------------------------------------ night
@dataclass
class NightTimes:
    date: str                     # local evening date YYYY-MM-DD
    site_key: str
    sunset: Time
    sunrise: Time
    civil: tuple
    nautical: tuple
    astronomical: tuple
    midnight: Time
    moon_illumination: float      # fraction at local midnight
    lst_midnight_h: float

    def window(self, twilight: str = "nautical") -> tuple[Time, Time]:
        if twilight == "sunset":
            return self.sunset, self.sunrise
        return getattr(self, twilight)

    @property
    def dark_hours(self) -> float:
        a, b = self.nautical
        return float((b - a).to_value(u.hour))

    def to_dict(self, site: Site | None = None) -> dict:
        site = site or get_site(self.site_key)
        f = lambda t: dict(utc=t.isot[:19] + "Z", local=local_str(t, site))
        return dict(date=self.date, site=self.site_key, sunset=f(self.sunset), sunrise=f(self.sunrise),
                    civil=[f(t) for t in self.civil], nautical=[f(t) for t in self.nautical],
                    astronomical=[f(t) for t in self.astronomical], midnight=f(self.midnight),
                    moon_illumination=round(self.moon_illumination, 3),
                    lst_midnight_h=round(self.lst_midnight_h, 3),
                    dark_hours_nautical=round(self.dark_hours, 2), timezone=site.timezone)


def _crossings(times: Time, alt: np.ndarray, level: float):
    """Times where alt crosses ``level`` going down (first) and up (last)."""
    s = alt - level
    idx = np.where(np.sign(s[:-1]) != np.sign(s[1:]))[0]
    down = up = None
    jd = times.jd
    for i in idx:
        f = s[i] / (s[i] - s[i + 1])
        tc = Time(jd[i] + f * (jd[i + 1] - jd[i]), format="jd", scale="utc")
        if s[i] > 0 and down is None:
            down = tc
        elif s[i] < 0:
            up = tc
    return down, up


def _local_noon_utc(date: str, site: Site) -> Time:
    d = dt.date.fromisoformat(str(date))
    noon = dt.datetime(d.year, d.month, d.day, 12, 0, tzinfo=site.tz)
    return Time(noon.astimezone(dt.timezone.utc))


@lru_cache(maxsize=256)
def _night_times_cached(date: str, site_key: str) -> NightTimes:
    site = get_site(site_key)
    t0 = _local_noon_utc(date, site)
    times = t0 + np.linspace(0, 24, 24 * 30 + 1) * u.hour  # 2-minute grid
    with _quiet():
        frame = AltAz(obstime=times, location=site.location)
        sun = get_body("sun", times, site.location).transform_to(frame)
        alt = sun.alt.deg
        res = {k: _crossings(times, alt, v) for k, v in TWILIGHT_ALT.items()}
        midnight = Time(res["sunset"][0].jd / 2 + res["sunset"][1].jd / 2, format="jd", scale="utc")
        moon = get_body("moon", midnight, site.location)
        sun_m = get_body("sun", midnight, site.location)
        elong = sun_m.separation(moon).rad
        illum = float((1 - np.cos(elong)) / 2)
        lst = float(midnight.sidereal_time("apparent", longitude=site.longitude_deg * u.deg).hour)
    return NightTimes(date=str(date), site_key=site.key, sunset=res["sunset"][0], sunrise=res["sunset"][1],
                      civil=res["civil"], nautical=res["nautical"], astronomical=res["astronomical"],
                      midnight=midnight, moon_illumination=illum, lst_midnight_h=lst)


def night_times(date: str, site: Site | str = "keck2") -> NightTimes:
    """Sunset/twilights/sunrise for the night starting on local ``date``."""
    key = site.key if isinstance(site, Site) else get_site(site).key
    return _night_times_cached(str(date), key)


# ------------------------------------------------------------------ constraints
@dataclass
class Constraints:
    max_airmass: float = 2.0
    twilight: str = "nautical"
    min_elevation_deg: float | None = None     # None -> site limit
    max_elevation_deg: float | None = None     # None -> site limit (keyhole)
    min_moon_sep_deg: float = 0.0
    start_utc: str | None = None               # optional partial-night bounds (ISO)
    end_utc: str | None = None
    airmass_model: str = "secz"

    def merged(self, override: dict | None) -> "Constraints":
        if not override:
            return self
        d = asdict(self)
        d.update({k: v for k, v in override.items() if k in d and v is not None})
        return Constraints(**d)

    def to_dict(self):
        return asdict(self)


def _as_coord(t):
    if isinstance(t, SkyCoord):
        return t
    if isinstance(t, dict):
        return SkyCoord(t["ra"] * u.deg, t["dec"] * u.deg)
    if hasattr(t, "coord"):
        return t.coord
    return SkyCoord(t.ra * u.deg, t.dec * u.deg)


def _name(t, i):
    if isinstance(t, dict):
        return t.get("name", f"target{i}")
    return getattr(t, "name", f"target{i}")


@dataclass
class Interval:
    start: Time
    end: Time

    @property
    def hours(self) -> float:
        return float((self.end - self.start).to_value(u.hour))


@dataclass
class TargetVisibility:
    name: str
    ra: float
    dec: float
    altitude: np.ndarray
    azimuth: np.ndarray
    airmass: np.ndarray
    moon_sep: np.ndarray
    ok: np.ndarray
    intervals: list
    transit: Time | None
    transit_airmass: float | None
    best_airmass: float
    reasons: list = field(default_factory=list)
    constraints: Constraints | None = None
    limit_el: np.ndarray | None = None          # telescope elevation limit along the track (deg)
    limit_events: list = field(default_factory=list)   # [{kind: enters|leaves, time, limit_deg}] in the dark window

    @property
    def usable_hours(self) -> float:
        return sum(iv.hours for iv in self.intervals)


@dataclass
class VisibilityResult:
    date: str
    site: Site
    night: NightTimes
    times: Time
    sun_alt: np.ndarray
    moon_alt: np.ndarray
    targets: list
    constraints: Constraints

    def __getitem__(self, name) -> TargetVisibility:
        for t in self.targets:
            if t.name == name:
                return t
        raise KeyError(name)

    def summary(self, tz=None):
        """A list of dicts (one per target) — handy as a DataFrame.

        ``tz``: 'site' (default, HST for Keck), 'utc', 'local' (this computer) or an IANA name.
        """
        s = self.site
        rows = []
        for t in self.targets:
            rows.append(dict(
                name=t.name, usable_hours=round(t.usable_hours, 2),
                best_airmass=round(t.best_airmass, 3) if np.isfinite(t.best_airmass) else None,
                transit=local_str(t.transit, s, tz=tz) if t.transit is not None else None,
                windows=", ".join(f"{local_str(i.start, s, tz=tz)}–{local_str(i.end, s, tz=tz)}" for i in t.intervals) or "—",
                reasons="; ".join(render_times(r, s, tz, label=False) for r in t.reasons)))
        return rows

    def to_dict(self) -> dict:
        s = self.site
        def fin(a, nd=3, cap=None):
            return [None if not np.isfinite(x) or (cap is not None and x > cap) else round(float(x), nd) for x in a]
        return dict(
            date=self.date, site=s.key, timezone=s.timezone, calc_version=CALC_VERSION % _astropy_version(),
            constraints=self.constraints.to_dict(), night=self.night.to_dict(s),
            times_utc=[t[:19] + "Z" for t in self.times.isot],
            times_local=[local_str(t, s) for t in self.times],
            sun_alt=fin(self.sun_alt, 2), moon_alt=fin(self.moon_alt, 2),
            targets=[dict(
                name=t.name, ra=t.ra, dec=t.dec, airmass=fin(t.airmass, 3, 50), altitude=fin(t.altitude, 2),
                moon_sep=fin(t.moon_sep, 1), ok=[bool(x) for x in t.ok],
                intervals=[dict(start=i.start.isot[:19] + "Z", end=i.end.isot[:19] + "Z",
                                start_local=local_str(i.start, s), end_local=local_str(i.end, s),
                                hours=round(i.hours, 2)) for i in t.intervals],
                transit_utc=t.transit.isot[:19] + "Z" if t.transit is not None else None,
                transit_local=local_str(t.transit, s) if t.transit is not None else None,
                transit_airmass=t.transit_airmass, best_airmass=None if not np.isfinite(t.best_airmass) else round(t.best_airmass, 3),
                usable_hours=round(t.usable_hours, 2), reasons=t.reasons,
                limit_el=fin(t.limit_el, 1) if t.limit_el is not None else None, limit_events=t.limit_events,
                constraints=t.constraints.to_dict() if t.constraints else None) for t in self.targets],
            limits=dict(min_elevation_deg=s.min_elevation_deg, max_elevation_deg=s.max_elevation_deg,
                        zones=[dict(z) for z in s.pointing_limits], text=s.limit_text(),
                        guiding_warning_deg=s.guiding_warning_deg))

    def plot(self, ax=None, names=None, show_moon=True, max_airmass=None, tz=None):
        """airmass.org-style plot; ``tz`` as in :meth:`summary` (default: site time)."""
        import matplotlib.pyplot as plt
        import matplotlib.dates as mdates
        s = self.site
        tz = resolve_tz(tz, s)
        x = [t.to_datetime(timezone=dt.timezone.utc).astimezone(tz).replace(tzinfo=None) for t in self.times]
        if ax is None:
            fig, ax = plt.subplots(figsize=(11, 6))
        n = self.night
        def lx(t):
            return t.to_datetime(timezone=dt.timezone.utc).astimezone(tz).replace(tzinfo=None)
        for (a, b), alpha in ((n.civil, 0.10), (n.nautical, 0.10), (n.astronomical, 0.10)):
            ax.axvspan(x[0], lx(a), color="0.2", alpha=alpha, lw=0)
            ax.axvspan(lx(b), x[-1], color="0.2", alpha=alpha, lw=0)
        ma = max_airmass or self.constraints.max_airmass
        ax.axhline(ma, color="0.5", ls="--", lw=0.8)
        cmap = plt.get_cmap("tab20")
        for k, t in enumerate(self.targets):
            if names and t.name not in names:
                continue
            am = np.where(t.airmass < 4, t.airmass, np.nan)
            (ln,) = ax.plot(x, am, lw=1.6, label=t.name, color=cmap(k % 20), ls="-" if k < 20 else "--")
            if t.transit is not None and t.transit_airmass and t.transit_airmass < 3:
                ax.annotate(t.name, (lx(t.transit), t.transit_airmass), color=ln.get_color(), fontsize=8,
                            ha="center", va="bottom", xytext=(0, 3), textcoords="offset points")
        if show_moon:
            ax2 = ax.twinx()
            ax2.plot(x, self.moon_alt, color="0.6", ls=":", lw=1, label="Moon alt")
            ax2.set_ylim(0, 90)
            ax2.set_ylabel(f"Moon altitude (deg) · illum {n.moon_illumination:.0%}", color="0.5")
        ax.set_ylim(3.0, 1.0)
        ax.set_ylabel("Airmass")
        ax.set_xlim(x[0], x[-1])
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M"))
        zname = getattr(tz, "key", None) or str(tz)
        ax.set_xlabel(f"Time ({zname}) — night of {self.date}")
        ax.legend(fontsize=8, loc="upper left", bbox_to_anchor=(1.07, 1.0), frameon=False)
        ax.grid(alpha=0.25)
        return ax


def _astropy_version():
    import astropy
    return astropy.__version__


def _runs(mask: np.ndarray):
    """(start, stop) index pairs of contiguous True runs (stop inclusive)."""
    m = np.concatenate([[False], mask, [False]]).astype(int)
    d = np.diff(m)
    return list(zip(np.where(d == 1)[0], np.where(d == -1)[0] - 1))


def _ang_sep_altaz(alt1, az1, alt2, az2):
    a1, z1, a2, z2 = map(np.radians, (alt1, az1, alt2, az2))
    c = np.sin(a1) * np.sin(a2) + np.cos(a1) * np.cos(a2) * np.cos(z1 - z2)
    return np.degrees(np.arccos(np.clip(c, -1, 1)))


def compute_visibility(targets, date: str, site: Site | str = "keck2",
                       constraints: Constraints | None = None, step_min: float = 5.0,
                       per_target_constraints: dict | None = None,
                       pad_hours: float = 0.5) -> VisibilityResult:
    """Airmass/altitude curves and valid intervals for many targets in one night.

    ``targets`` may be SkyCoords, dicts with name/ra/dec, or objects with
    ``name``, ``ra``, ``dec`` (degrees).  ``per_target_constraints`` maps
    target name -> dict of Constraints overrides (e.g. {"max_airmass": 1.5}).
    """
    site = site if isinstance(site, Site) else get_site(site)
    cons = constraints or Constraints(twilight=site.default_twilight)
    night = night_times(date, site)
    t0 = night.sunset - pad_hours * u.hour
    t1 = night.sunrise + pad_hours * u.hour
    n = int(np.ceil((t1 - t0).to_value(u.min) / step_min)) + 1
    times = t0 + np.linspace(0, (t1 - t0).to_value(u.min), n) * u.min
    coords = [_as_coord(t) for t in targets]
    names = [_name(t, i) for i, t in enumerate(targets)]
    with _quiet():
        frame = AltAz(obstime=times, location=site.location)
        sun = get_body("sun", times, site.location).transform_to(frame)
        moon = get_body("moon", times, site.location).transform_to(frame)
        if coords:
            sc = SkyCoord([c.ra.deg for c in coords] * u.deg, [c.dec.deg for c in coords] * u.deg)
            big = AltAz(obstime=times[:, None], location=site.location)
            aa = sc[None, :].transform_to(big)
            alt_all, az_all = aa.alt.deg, aa.az.deg
            lst = times.sidereal_time("apparent", longitude=site.longitude_deg * u.deg).deg
    sun_alt, moon_alt = sun.alt.deg, moon.alt.deg
    results = []
    for j, (nm, c) in enumerate(zip(names, coords)):
        tc = cons.merged((per_target_constraints or {}).get(nm))
        w0, w1 = night.window(tc.twilight)
        if tc.start_utc:
            w0 = max(w0, Time(tc.start_utc), key=lambda t: t.jd)
        if tc.end_utc:
            w1 = min(w1, Time(tc.end_utc), key=lambda t: t.jd)
        alt, az = alt_all[:, j], az_all[:, j]
        am = airmass_from_alt(alt, tc.airmass_model)
        msep = _ang_sep_altaz(alt, az, moon.alt.deg, moon.az.deg)
        # telescope limit depends on azimuth (Keck II: 36.8 deg over the Nasmyth deck, else 18 deg)
        lim = np.asarray(site.elevation_limit(az), dtype=float)
        min_el_arr = lim if tc.min_elevation_deg is None else np.maximum(lim, tc.min_elevation_deg)
        min_el = site.min_elevation_deg if tc.min_elevation_deg is None else tc.min_elevation_deg
        max_el = site.max_elevation_deg if tc.max_elevation_deg is None else tc.max_elevation_deg
        dark = (times.jd >= w0.jd) & (times.jd <= w1.jd)
        c_el = alt >= min_el_arr
        c_key = alt <= max_el
        c_am = am <= tc.max_airmass
        c_moon = (msep >= tc.min_moon_sep_deg) | (moon_alt < 0)
        ok = dark & c_el & c_key & c_am & c_moon
        intervals = [Interval(times[a], times[b]) for a, b in _runs(ok) if b > a]
        # transit: hour angle zero crossing within the padded night
        ha = ((lst - c.ra.deg + 180) % 360) - 180
        idx = np.where((ha[:-1] < 0) & (ha[1:] >= 0))[0]
        transit = transit_am = None
        if idx.size:
            i = idx[0]
            f = -ha[i] / (ha[i + 1] - ha[i])
            transit = Time(times.jd[i] + f * (times.jd[i + 1] - times.jd[i]), format="jd", scale="utc")
            dec, lat = np.radians(c.dec.deg), np.radians(site.latitude_deg)
            transit_alt = np.degrees(np.arcsin(np.sin(dec) * np.sin(lat) + np.cos(dec) * np.cos(lat)))
            transit_am = round(float(airmass_from_alt(transit_alt, tc.airmass_model)), 3)
        best = float(np.min(np.where(dark, am, np.inf))) if dark.any() else float("inf")
        reasons = _reasons(ok, dark, c_el, c_key, c_am, c_moon, tc, min_el, max_el, am, intervals, times, w0, w1, site)
        events = _limit_events(alt, min_el_arr, dark, times, az, site)
        step = 2.5 * (times.jd[1] - times.jd[0]) if len(times) > 1 else 0
        if intervals:   # when a window edge *is* the telescope limit, say so instead of "rises/sets out of constraints"
            if any(e["kind"] == "enters" and abs(Time(e["time_utc"]).jd - intervals[0].start.jd) < step for e in events):
                reasons = [r for r in reasons if not r.startswith("rises into constraints")]
            if any(e["kind"] == "leaves" and abs(Time(e["time_utc"]).jd - intervals[-1].end.jd) < step for e in events):
                reasons = [r for r in reasons if not r.startswith("sets out of constraints")]
        for e in events:
            side = "rising" if e["kind"] == "enters" else "setting"
            reasons.append(f"{'reaches' if e['kind'] == 'enters' else 'goes below'} the {site.short} pointing limit "
                           f"({e['limit_deg']:g}°, {side}, azimuth {e['az_deg']:.0f}°) at {tok(Time(e['time_utc']))}")
        if site.guiding_warning_deg and dark.any() and float(np.max(np.where(dark, alt, -90))) > site.guiding_warning_deg:
            reasons.append(f"passes above {site.guiding_warning_deg:g}° elevation: guiding not guaranteed when it is highest")
        results.append(TargetVisibility(name=nm, ra=float(c.ra.deg), dec=float(c.dec.deg), altitude=alt,
                                        azimuth=az, airmass=am, moon_sep=msep, ok=ok, intervals=intervals,
                                        transit=transit, transit_airmass=transit_am, best_airmass=best,
                                        reasons=reasons, constraints=tc, limit_el=min_el_arr, limit_events=events))
    return VisibilityResult(date=str(date), site=site, night=night, times=times, sun_alt=sun_alt,
                            moon_alt=moon_alt, targets=results, constraints=cons)


def _limit_events(alt, lim, dark, times, az, site):
    """When, inside the dark window, the target crosses the telescope's (azimuth-dependent) elevation limit."""
    above = alt >= lim
    out = []
    for i in range(1, len(alt)):
        if above[i] != above[i - 1] and (dark[i] or dark[i - 1]):
            # interpolate the crossing of alt - lim
            d0, d1 = alt[i - 1] - lim[i - 1], alt[i] - lim[i]
            f = 0.0 if d1 == d0 else float(np.clip(-d0 / (d1 - d0), 0, 1))
            t = Time(times.jd[i - 1] + f * (times.jd[i] - times.jd[i - 1]), format="jd", scale="utc")
            out.append(dict(kind="enters" if above[i] else "leaves", time_utc=t.isot[:19] + "Z",
                            limit_deg=round(float(lim[i] if above[i] else lim[i - 1]), 1), az_deg=round(float(az[i]), 1)))
    return out


def _reasons(ok, dark, c_el, c_key, c_am, c_moon, tc, min_el, max_el, am, intervals, times, w0, w1, site):
    """Human-readable explanations for why time inside the dark window is excluded."""
    out = []
    inside = dark
    if not inside.any():
        return ["no dark time in window"]
    if not ok[inside].any():
        if not (c_el[inside]).any():
            out.append(f"below the {site.short} pointing limit all night ({site.limit_text()})")
        elif not (c_am[inside]).any():
            out.append(f"airmass never below {tc.max_airmass:g} (best {np.min(am[inside]):.2f})")
        elif not (c_moon[inside]).any():
            out.append(f"within {tc.min_moon_sep_deg:g}° of the Moon")
        else:
            out.append("no time satisfies all constraints")
        return out
    lost_am = inside & c_el & ~c_am
    if lost_am.any():
        hrs = lost_am.sum() * (times[1] - times[0]).to_value(u.hour)
        out.append(f"{hrs:.1f} h of dark time at airmass > {tc.max_airmass:g}")
    if (inside & ~c_key).any():
        out.append(f"crosses zenith keyhole (> {max_el:g}° elevation)")
    if (inside & ~c_moon).any():
        out.append(f"closer than {tc.min_moon_sep_deg:g}° to the Moon for part of the night")
    if not intervals:  # constraints met only at isolated grid samples (e.g. just touching max airmass)
        out.append(f"meets the constraints only momentarily (best airmass {np.min(am[inside]):.2f})")
        return out
    first, last = intervals[0], intervals[-1]
    tol = 1.5 * (times.jd[1] - times.jd[0])
    if first.start.jd > w0.jd + tol:
        out.append(f"rises into constraints at {tok(first.start)}")
    if last.end.jd < w1.jd - tol:
        out.append(f"sets out of constraints at {tok(last.end)}")
    return out


def keyhole_window(target, start, end, site: Site, max_el: float):
    """When the target is above ``max_el`` (within the zenith keyhole) during [start, end], as
    (enter, leave) Times clipped to the interval, else None.  Solved from the hour angle, so a passage
    of a minute or two is never missed between samples."""
    from astropy.coordinates import TETE
    with _quiet():
        c = _as_coord(target).transform_to(TETE(obstime=start, location=site.location))   # apparent place of date
    phi, dec = np.radians(site.latitude_deg), np.radians(c.dec.deg)
    cos_hk = (np.cos(np.radians(90.0 - max_el)) - np.sin(phi) * np.sin(dec)) / (np.cos(phi) * np.cos(dec))
    if cos_hk > 1:                                 # never gets that high
        return None
    hk = np.degrees(np.arccos(min(cos_hk, 1.0)))   # half-width of the keyhole passage in hour angle (deg)
    sid = 360.98564736629 / 24.0                   # hour angle advances this many deg per solar hour
    lst0 = start.sidereal_time("apparent", longitude=site.longitude_deg * u.deg).deg
    ha0 = ((lst0 - c.ra.deg + 180.0) % 360.0) - 180.0
    span_h = (end - start).to_value(u.hour)
    for k in (-1, 0, 1):                           # transits near the interval
        tr_h = (-ha0 + 360.0 * k) / sid            # hours after start
        a, b = tr_h - hk / sid, tr_h + hk / sid
        if b > 0 and a < span_h:
            return start + max(a, 0.0) * u.hour, start + min(b, span_h) * u.hour
    return None


def check_interval(target, start, end, site: Site | str = "keck2",
                   constraints: Constraints | None = None, step_s: float = 120.0) -> list[dict]:
    """Validate a whole block [start, end] (not just its start time).

    Returns a list of problems; an empty list means the full interval is
    observable under ``constraints``.
    """
    site = site if isinstance(site, Site) else get_site(site)
    cons = constraints or Constraints(twilight=site.default_twilight)
    start, end = Time(start), Time(end)
    if end <= start:
        return [dict(code="duration", message="block has zero or negative duration")]
    n = max(2, int(np.ceil((end - start).to_value(u.s) / step_s)) + 1)
    times = start + np.linspace(0, (end - start).to_value(u.s), n) * u.s
    c = _as_coord(target)
    with _quiet():
        frame = AltAz(obstime=times, location=site.location)
        aa = c.transform_to(frame)
        sun = get_body("sun", times, site.location).transform_to(frame)
        moon = get_body("moon", times, site.location).transform_to(frame) if cons.min_moon_sep_deg else None
    alt = aa.alt.deg
    am = airmass_from_alt(alt, cons.airmass_model)
    issues = []
    lim = np.asarray(site.elevation_limit(aa.az.deg), dtype=float)
    min_el_arr = lim if cons.min_elevation_deg is None else np.maximum(lim, cons.min_elevation_deg)
    min_el = site.min_elevation_deg if cons.min_elevation_deg is None else cons.min_elevation_deg
    max_el = site.max_elevation_deg if cons.max_elevation_deg is None else cons.max_elevation_deg
    lvl = TWILIGHT_ALT.get(cons.twilight, -12.0)

    def first(mask, code, msg):
        if mask.any():
            i = int(np.argmax(mask))
            issues.append(dict(code=code, message=msg(i), time_utc=times[i].isot[:19] + "Z",
                               time_local=local_str(times[i], site),
                               fraction=round(float(mask.mean()), 3)))
    first(sun.alt.deg > lvl + 0.05, "twilight", lambda i: f"Sun above {cons.twilight} twilight at {tok(times[i])}")
    first(alt < min_el_arr, "elevation",
          lambda i: f"below the {site.short} pointing limit ({min_el_arr[i]:g}° at azimuth {aa.az.deg[i]:.0f}°) at {tok(times[i])}")
    first((alt >= min_el_arr) & (am > cons.max_airmass), "airmass",
          lambda i: f"airmass {am[i]:.2f} at {tok(times[i])}, above your limit of {cons.max_airmass:g} "
                    f"(still within the telescope's reach)")
    kw = keyhole_window(target, start, end, site, max_el)
    if kw is not None:
        a, b = kw
        mins = (b - a).to_value(u.min)
        issues.append(dict(code="keyhole", time_utc=a.isot[:19] + "Z", time_local=local_str(a, site),
                           fraction=round(float((b - a).to_value(u.s) / max((end - start).to_value(u.s), 1)), 3),
                           message=f"above {max_el:g}° (zenith keyhole) {tok(a)}–{tok(b)} ({max(mins, 1):.0f} min): the telescope "
                                   f"can't track there; split the block around the time it is highest, or move it"))
    if moon is not None:
        sep = _ang_sep_altaz(alt, aa.az.deg, moon.alt.deg, moon.az.deg)
        first((sep < cons.min_moon_sep_deg) & (moon.alt.deg > 0), "moon",
              lambda i: f"{sep[i]:.0f}° from the Moon at {tok(times[i])}")
    if cons.start_utc and start < Time(cons.start_utc):
        issues.append(dict(code="window", message="starts before the allowed window"))
    if cons.end_utc and end > Time(cons.end_utc):
        issues.append(dict(code="window", message="ends after the allowed window"))
    return issues
