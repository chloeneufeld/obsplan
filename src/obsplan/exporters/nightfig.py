"""The night at a glance, for the printed plan: the windows on a time axis and, under them, the airmass of each
scheduled target (thick while it is being observed), with sunset, the twilights and sunrise marked.

A plain version of the Schedule page's timeline and plot, drawn for paper: white background, text as text (SVG).
"""
from __future__ import annotations

import datetime as dt
import io
import re

import numpy as np

STD_COLOR, CAL_COLOR = "#b8860b", "#8a8f98"
MOON_COLOR = "#e0a800"


def moon_spans(times, moon_alt) -> list[tuple]:
    """When the Moon is above the horizon: ``[(start, end), ...]`` as astropy Times, the rising and setting
    interpolated between samples."""
    jd, a, out = times.jd, np.asarray(moon_alt, dtype=float), []
    from astropy.time import Time
    cross = lambda i: jd[i] + (jd[i + 1] - jd[i]) * (0 - a[i]) / (a[i + 1] - a[i])
    start = jd[0] if a[0] > 0 else None
    for i in range(len(a) - 1):
        if a[i] <= 0 < a[i + 1]:
            start = cross(i)
        elif a[i] > 0 >= a[i + 1] and start is not None:
            out.append((start, cross(i)))
            start = None
    if start is not None:
        out.append((start, jd[-1]))
    return [(Time(s, format="jd"), Time(e, format="jd")) for s, e in out]
CYCLE = ["#1f77b4", "#d62728", "#2ca02c", "#9467bd", "#ff7f0e", "#17becf", "#8c564b", "#e377c2"]


def night_figure(vis, blocks: list[dict], window: dict, max_airmass: float | None = None, colors: dict | None = None) -> str:
    """``vis``: a VisibilityResult for the night (its targets are matched to blocks by name); ``blocks``: the
    placed blocks in order; ``window``: the usable night (start_utc, end_utc).  Returns an ``<svg>`` element."""
    import matplotlib
    matplotlib.use("Agg", force=False)
    import matplotlib.dates as mdates
    import matplotlib.pyplot as plt
    from astropy.time import Time

    tz, utc, nt = vis.site.tz, dt.timezone.utc, vis.night
    loc = lambda t: Time(t).to_datetime(timezone=utc).astimezone(tz).replace(tzinfo=None)     # site wall-clock time
    x = lambda t: mdates.date2num(loc(t))
    hm = lambda t: loc(t).strftime("%H:%M")
    x0, x1 = x(nt.sunset) - 20 / 1440, x(nt.sunrise) + 20 / 1440
    colors = dict(colors or {})
    k = 0
    for b in blocks:                                    # one color per target, the same in both panels
        key = b["label"]
        if key not in colors or not colors[key]:
            if b["kind"] == "standard":
                colors[key] = STD_COLOR
            elif b["kind"] != "science":
                colors[key] = CAL_COLOR
            else:
                colors[key] = CYCLE[k % len(CYCLE)]
                k += 1
    with plt.rc_context({"svg.fonttype": "none", "font.family": "sans-serif", "font.size": 8, "axes.linewidth": 0.6}):
        fig, (top, ax) = plt.subplots(2, 1, figsize=(10.4, 3.7), sharex=True, gridspec_kw=dict(height_ratios=[1, 3.4], hspace=0.06))
        for a in (top, ax):
            a.axvspan(x0, x(nt.sunset), color="#000", alpha=0.20, lw=0)
            a.axvspan(x(nt.sunrise), x1, color="#000", alpha=0.20, lw=0)
            for (ev0, ev1), alpha in (((nt.sunset, nt.nautical[0]), 0.12), ((nt.nautical[0], nt.astronomical[0]), 0.05),
                                      ((nt.astronomical[1], nt.nautical[1]), 0.05), ((nt.nautical[1], nt.sunrise), 0.12)):
                a.axvspan(x(ev0), x(ev1), color="#000", alpha=alpha, lw=0)
            for t, ls in ((nt.sunset, "-"), (nt.nautical[0], "--"), (nt.astronomical[0], ":"), (nt.astronomical[1], ":"),
                          (nt.nautical[1], "--"), (nt.sunrise, "-")):
                a.axvline(x(t), color="#555", lw=0.7, ls=ls)
        # the Moon above the horizon: a yellow tint over that part of the night (stronger for a fuller Moon), a bar
        # along the top of the timeline, and when it rises or sets
        illum = float(nt.moon_illumination)
        for m0, m1 in moon_spans(vis.times, vis.moon_alt):
            a0, a1 = max(x(m0), x0), min(x(m1), x1)
            if a1 <= a0:
                continue
            for a in (top, ax):
                a.axvspan(a0, a1, color=MOON_COLOR, alpha=0.10 + 0.22 * illum, lw=0)
            top.axvspan(a0, a1, ymin=0.93, ymax=1.0, color=MOON_COLOR, alpha=0.95, lw=0)
            rises, sets = x(m0) > x0 + 1e-6, x(m1) < x1 - 1e-6
            what = (f"Moon up {hm(m0)}–{hm(m1)}" if rises and sets else f"Moon rises {hm(m0)}" if rises
                    else f"Moon sets {hm(m1)}" if sets else "Moon up all night") + f" · {round(illum * 100)}%"
            ax.annotate(what, ((a0 + a1) / 2, 0), xycoords=("data", "axes fraction"), xytext=(0, 4), textcoords="offset points",
                        ha="center", va="bottom", fontsize=7.5, color="#8a6500")
        # sunset, twilights and sunrise, named with their times above the timeline (18 deg a line higher, so they never collide)
        for t, name, up, ha in ((nt.sunset, "sunset", 0, "right"), (nt.nautical[0], "12°", 0, "center"), (nt.astronomical[0], "18°", 1, "center"),
                                (nt.astronomical[1], "18°", 1, "center"), (nt.nautical[1], "12°", 0, "center"), (nt.sunrise, "sunrise", 0, "left")):
            top.annotate(f"{name} {hm(t)}", (x(t), 1), xycoords=("data", "axes fraction"), xytext=(0, 3 + 10 * up),
                         textcoords="offset points", ha=ha, va="bottom", fontsize=7.5, color="#222")
        # the windows
        top.set_ylim(0, 1)
        top.set_yticks([])
        for b in blocks:
            a, w = x(b["start_utc"]), x(b["end_utc"]) - x(b["start_utc"])
            c = colors[b["label"]]
            top.broken_barh([(a, w)], (0.12, 0.76), facecolors=c, edgecolors="white", linewidth=0.8, alpha=0.9 if b["kind"] != "buffer" else 0.45)
            minutes = b["duration_s"] / 60
            if minutes >= 40:
                name = b["label"] if len(b["label"]) * 5.2 < minutes * 0.75 else b["label"][: max(3, int(minutes * 0.75 / 5.2))] + "…"
                top.text(a + w / 2, 0.5, name, ha="center", va="center", color="white", fontsize=7.5, fontweight="bold", clip_on=True)
            elif b["kind"] == "standard":
                top.text(a + w / 2, 0.5, "★", ha="center", va="center", color="white", fontsize=7, clip_on=True)
        # airmass of each target on the night: thin all night, thick inside its windows
        tx = np.array([x(t) for t in vis.times])
        by_name = {t.name.lower(): t for t in vis.targets}
        drawn = set()
        for b in blocks:
            t = by_name.get((b.get("standard_name") or b["label"]).lower())
            if t is None:
                continue
            am = np.where((t.altitude > 5) & np.isfinite(t.airmass), t.airmass, np.nan)
            c = colors[b["label"]]
            if b["label"] not in drawn and b["kind"] == "science":
                ax.plot(tx, am, color=c, lw=0.8, alpha=0.55)
                drawn.add(b["label"])
            inside = (tx >= x(b["start_utc"])) & (tx <= x(b["end_utc"]))
            if b["kind"] == "science" or b["kind"] == "standard":
                # the window's own ends, interpolated, so short blocks (a 15 min standard) still show
                xs = np.concatenate([[x(b["start_utc"])], tx[inside], [x(b["end_utc"])]])
                ys = np.interp(xs, tx, np.nan_to_num(am, nan=99.0))
                ys = np.where(ys > 20, np.nan, ys)
                ax.plot(xs, ys, color=c, lw=2.6, solid_capstyle="round")
        lim = 2.6 if not max_airmass else max(2.6, min(float(max_airmass) + 0.4, 4.0))
        ax.set_ylim(lim, 0.97)
        ax.set_yticks([v for v in (1.0, 1.2, 1.5, 2.0, 2.5, 3.0, 3.5) if v <= lim])
        ax.set_ylabel("airmass")
        if max_airmass and max_airmass < lim:
            ax.axhline(float(max_airmass), color="#b00", lw=0.6, ls=(0, (4, 3)))
            ax.annotate(f"airmass {float(max_airmass):g}", (1, float(max_airmass)), xycoords=("axes fraction", "data"), xytext=(-3, 2),
                        textcoords="offset points", ha="right", va="bottom", fontsize=7, color="#b00")
        ax.grid(axis="y", color="#ccc", lw=0.4)
        ax.set_xlim(x0, x1)
        ax.xaxis.set_major_locator(mdates.HourLocator())
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%H"))
        ax.set_xlabel(f"{vis.site.short} time ({Time(nt.midnight).to_datetime(timezone=utc).astimezone(tz).tzname()}), hours")
        # the same instants in UT along the top of the lower panel's twin
        off = Time(nt.midnight).to_datetime(timezone=utc).astimezone(tz).utcoffset().total_seconds() / 86400.0
        ut = ax.secondary_xaxis("bottom", functions=(lambda v: v - off, lambda v: v + off))
        ut.spines["bottom"].set_position(("outward", 30))
        ut.xaxis.set_major_locator(mdates.HourLocator())
        ut.xaxis.set_major_formatter(mdates.DateFormatter("%H"))
        ut.set_xlabel("UT, hours")
        for a in (top, ax):
            a.tick_params(length=2.5, width=0.5)
        buf = io.StringIO()
        fig.savefig(buf, format="svg", bbox_inches="tight", pad_inches=0.04)
        plt.close(fig)
    svg = buf.getvalue()
    svg = svg[svg.index("<svg"):]
    # scale with the page instead of a fixed size in points
    return re.sub(r'<svg ([^>]*?)width="[^"]+" height="[^"]+"', r'<svg \1', svg, count=1).replace("<svg ", '<svg class="nightfig" ', 1)
