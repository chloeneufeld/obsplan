"""Night execution: marking blocks done or not observed, and what the Tonight page shows."""
from __future__ import annotations

import datetime as dt

import numpy as np
import astropy.units as u
from astropy.coordinates import AltAz, SkyCoord
from astropy.time import Time

from ..astronomy.visibility import check_interval, airmass_from_alt, night_times
from ..observatories import get_site
from .models import ObservationBlock



def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _iso(t) -> str:
    return Time(t).isot[:19] + "Z"


class ExecutionMixin:
    # ------------------------------------------------------------ helpers
    def _airmass_at(self, ra, dec, t_utc, site):
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            aa = SkyCoord(ra * u.deg, dec * u.deg).transform_to(AltAz(obstime=Time(t_utc), location=site.location))
        am = float(airmass_from_alt(aa.alt.deg))
        return (round(am, 3) if np.isfinite(am) and am < 20 else None), round(float(aa.alt.deg), 2)

    def _site_for(self, run_id):
        return get_site(self.get_run(run_id)["observatory"])

    # ------------------------------------------------------------ block actions

    def finish_block(self, block_id, at_utc=None, status="done", note=None) -> dict:
        if status not in ("done", "aborted"):
            raise self.ValidationError("status must be done or aborted")
        with self.session() as s:
            b = self._get(s, ObservationBlock, block_id)
            if b.status != "active":
                b.actual_start_utc = b.actual_start_utc or at_utc or _now()
            b.status, b.actual_end_utc = status, at_utc or _now()
            if note:
                b.notes = ((b.notes or "") + "\n" + note).strip()
            b.revision += 1
            bid = b.id
        return self.get_block(bid)

    def reopen_block(self, block_id) -> dict:
        """Undo done/aborted/active: back to planned (logged frames are kept)."""
        with self.session() as s:
            b = self._get(s, ObservationBlock, block_id)
            b.status, b.actual_start_utc, b.actual_end_utc = "planned", None, None
            b.revision += 1
        return dict(id=block_id, status="planned")

    def get_block(self, block_id) -> dict:
        with self.session() as s:
            b = self._get(s, ObservationBlock, block_id)
            rid = b.schedule.run_id
            d = self._block_dict(s, b, self.instrument(rid, s), self._default_config(s, rid))
            d.update(actual_start_utc=b.actual_start_utc, actual_end_utc=b.actual_end_utc)
            return d


    # ------------------------------------------------------------ console state & replanning
    def console_state(self, run_id, night_id, now_utc=None) -> dict:
        """What the Tonight page shows: the night's placed blocks, which one is next, twilight times,
        and for the next block its airmass now and at its end plus any problem with starting it now."""
        run = self.get_run(run_id)
        site = get_site(run["observatory"])
        cons = self._constraints(run, site)
        n = next(x for x in run["nights"] if x["id"] == night_id)
        now = Time(now_utc or _now())
        placed = [b for b in self.list_blocks(run_id, night_id=night_id) if b["start_utc"]]
        active = next((b for b in placed if b["status"] == "active"), None)
        upcoming = sorted((b for b in placed if b["status"] == "planned"), key=lambda b: b["start_utc"])
        cur = active or (upcoming[0] if upcoming else None)
        info = None
        if cur and cur.get("ra") is not None:
            end = now + cur["duration_s"] * u.s
            am, alt = self._airmass_at(cur["ra"], cur["dec"], now, site)
            am_end, _ = self._airmass_at(cur["ra"], cur["dec"], end, site)
            info = dict(block_id=cur["id"], airmass_now=am, alt_now=alt, airmass_end=am_end, end_if_now_utc=_iso(end),
                        issues_if_now=check_interval(dict(ra=cur["ra"], dec=cur["dec"]), now, end, site,
                                                     cons.merged(cur.get("target_constraints") or {})))
        return dict(night=n, window=self.night_window(n, site.key, cons.twilight), now_utc=_iso(now), blocks=placed,
                    next_id=cur["id"] if cur else None, current=info, twilight=night_times(n["date"], site).to_dict(site))
