// The airmass / altitude plot used on the Visibility page and under the Schedule timeline.
//   OP.visPlot(el, v, o)   v: /visibility response
//   o: { mode: "airmass"|"altitude", maxAm, show(t) -> bool, focus: name|null, blocks: [], cursor: index|null,
//        selected: block id|null, xrange: [ms, ms]|null, onClick(i) }
(function () {
  const amAlt = (X) => 90 - (Math.acos(1 / X) * 180) / Math.PI;
  const altAm = (e) => 1 / Math.cos(((90 - e) * Math.PI) / 180);

  // How the night is shaded, the same on the Schedule timeline and in the plot: daylight strongest, then the
  // twilights in steps (sunset -> 6 -> 12 -> 18 deg), and nothing when it is dark.  [[from, to, opacity], ...] (ISO UTC).
  // On the dark theme the shading is a lighter wash (daylight brightest), so it stands out from the panel as the grey
  // does on the printed plan; on the light theme it is a darker one.
  OP.skyColor = () => (OP.theme() === "light" ? "#1c2a4a" : "#9fb4dc");
  OP.skyBands = function (v) {
    const n = v.night, s = OP.theme() === "light" ? 0.16 : 0.30, t0 = v.times_utc[0], t1 = v.times_utc[v.times_utc.length - 1];
    return [[t0, n.sunset.utc, s], [n.sunset.utc, n.civil[0].utc, s * 0.72], [n.civil[0].utc, n.nautical[0].utc, s * 0.48], [n.nautical[0].utc, n.astronomical[0].utc, s * 0.24],
            [n.astronomical[1].utc, n.nautical[1].utc, s * 0.24], [n.nautical[1].utc, n.civil[1].utc, s * 0.48], [n.civil[1].utc, n.sunrise.utc, s * 0.72], [n.sunrise.utc, t1, s]];
  };
  // When the Moon is above the horizon: [[from, to], ...] (ISO UTC), the crossings interpolated between samples.
  OP.moonSpans = function (v) {
    const t = v.times_utc.map((x) => Date.parse(x)), a = v.moon_alt || [], out = [];
    const iso = (ms) => new Date(ms).toISOString().slice(0, 19) + "Z";
    const cross = (i) => t[i] + ((t[i + 1] - t[i]) * (0 - a[i])) / (a[i + 1] - a[i]);
    let start = a[0] > 0 ? t[0] : null;
    for (let i = 0; i < a.length - 1; i++) {
      if (a[i] <= 0 && a[i + 1] > 0) start = cross(i);
      else if (a[i] > 0 && a[i + 1] <= 0 && start != null) { out.push([iso(start), iso(cross(i))]); start = null; }
    }
    if (start != null) out.push([iso(start), v.times_utc[t.length - 1]]);
    return out;
  };
  // The tint laid over the night while the Moon is up: stronger for a fuller Moon.
  OP.moonTint = (v) => ({ color: OP.theme() === "light" ? "#c99700" : "#f3dc8c", opacity: (OP.theme() === "light" ? 0.07 : 0.06) + 0.16 * ((v.night && v.night.moon_illumination) || 0) });

  OP.visShapes = function (v, o) {
    const n = v.night, L = (iso) => OP.zoneISO(iso), alt = o.mode === "altitude";
    const x0 = L(v.times_utc[0]), x1 = L(v.times_utc[v.times_utc.length - 1]);
    const sh = [];
    // darkness: shaded bands (sunset -> 6 -> 12 -> 18 deg) with labelled lines at each twilight
    const band = (a, b, op, color) => sh.push({ type: "rect", xref: "x", yref: "paper", x0: a, x1: b, y0: 0, y1: 1, fillcolor: color || OP.skyColor(), opacity: op, line: { width: 0 }, layer: "below" });
    for (const [a, b, op] of OP.skyBands(v)) band(L(a), L(b), op);
    if (o.moon !== false) { const m = OP.moonTint(v); for (const [a, b] of OP.moonSpans(v)) band(L(a), L(b), m.opacity, m.color); }
    if (o.twilight !== false) {
      const vl = (t, col, w, dash) => t && sh.push({ type: "line", xref: "x", yref: "paper", x0: L(t.utc), x1: L(t.utc), y0: 0, y1: 0.95,
        line: { color: OP.css(col), width: w, dash }, opacity: 0.8 });
      vl(n.sunset, "--faint", 0.8, "dot"); vl(n.sunrise, "--faint", 0.8, "dot");
      for (const e of n.civil || []) vl(e, "--muted", 0.8, "dot");
      for (const e of n.nautical || []) vl(e, "--accent", 1.1, "dot");
      for (const e of n.astronomical || []) vl(e, "--accent", 1.1, "dash");
    }
    const hline = (y, color, dash, width = 1) => sh.push({ type: "line", xref: "paper", x0: 0, x1: 1, y0: y, y1: y, line: { color, width, dash } });
    if (o.amLimit !== false) hline(alt ? amAlt(o.maxAm) : o.maxAm, OP.css("--err"), "dot", 1.4);      // not dashed yellow: that is how standard stars are drawn
    const lim = v.limits;
    if (lim && o.limits !== false) {
      const els = [lim.min_elevation_deg, ...(lim.zones || []).map((z) => z.min_elevation_deg)];
      for (const e of els) { const y = alt ? e : altAm(e); if (alt || y < 3.3) hline(y, OP.css("--err"), "dot", 0.9); }
      if (alt && lim.guiding_warning_deg) hline(lim.guiding_warning_deg, OP.css("--faint"), "dot", 0.6);
    }
    if (o.cursor != null && v.times_utc[o.cursor]) {
      const xc = L(v.times_utc[o.cursor]);
      sh.push({ type: "line", xref: "x", yref: "paper", x0: xc, x1: xc, y0: 0, y1: 1, line: { color: OP.css("--text"), width: 1, dash: "dot" } });
    }
    for (const b of o.blocks || []) {
      const sel = o.selected != null && b.id === o.selected;
      sh.push({ type: "rect", xref: "x", yref: "paper", x0: L(b.start_utc), x1: L(b.end_utc), y0: 0.955, y1: 1,
        fillcolor: b.color || OP.css(b.kind === "standard" ? "--cal" : "--sci"), opacity: 0.85, line: { width: sel ? 2 : 0, color: "#fff" } });
      if (sel) sh.push({ type: "rect", xref: "x", yref: "paper", x0: L(b.start_utc), x1: L(b.end_utc), y0: 0, y1: 0.955,
        fillcolor: OP.css("--text"), opacity: 0.06, line: { width: 0 }, layer: "below" });
    }
    return sh;
  };

  OP.visPlot = function (el, v, o) {
    if (!el || !v || !v.targets || !window.Plotly) return;
    const alt = o.mode === "altitude";
    const x = v.times_utc.map((u) => OP.zoneISO(u));
    const val = (t, i) => (alt ? t.altitude[i] : t.airmass[i]);
    const inRange = (y) => y != null && (alt ? y > -5 : y <= 3.4);
    const show = o.show || (() => true);
    const tr = [];
    for (const t of v.targets.filter(show)) {
      const col = OP.color(t.color, t.kind === "standard" ? OP.css("--cal") : undefined), focus = o.focus && t.name === o.focus;
      const dim = o.focus && !focus ? 0.55 : 1;
      const lim = t.limit_el || [];
      const reach = (i) => o.limits === false || lim[i] == null || t.altitude[i] >= lim[i];
      // reachable part solid; below the telescope limit dotted and faded (joined at the crossings)
      const yOk = [], yLow = [];
      for (let i = 0; i < x.length; i++) {
        const y = val(t, i), ok = inRange(y);
        const r = reach(i), rPrev = i > 0 && reach(i - 1), rNext = i + 1 < x.length && reach(i + 1);
        yOk.push(ok && r ? y : null);
        yLow.push(ok && (!r || !rPrev || !rNext) ? y : null);
      }
      const isStd = t.kind === "standard";
      tr.push({ x, y: yOk, meta: { target: t.name }, name: (isStd ? "★ " : "") + t.name, mode: "lines", legendgroup: t.name, line: { color: col, width: focus ? 4.5 : 2, dash: isStd ? "dash" : "solid" }, opacity: dim,
        hovertemplate: `${OP.esc(t.name)}: %{y:${alt ? ".0f}°" : ".2f}"}<extra></extra>` });
      tr.push({ x, y: yLow, name: t.name + " (out of reach)", mode: "lines", legendgroup: t.name, showlegend: false, hoverinfo: "skip",
        line: { color: col, width: 1.2, dash: "dot" }, opacity: 0.45 * dim });
      const ev = (t.limit_events || []).filter((e) => e.time_utc >= v.times_utc[0] && e.time_utc <= v.times_utc[v.times_utc.length - 1]);
      if (ev.length && o.limits !== false) tr.push({ x: ev.map((e) => OP.zoneISO(e.time_utc)), y: ev.map((e) => (alt ? e.limit_deg : altAm(e.limit_deg))),
        mode: "markers", legendgroup: t.name, showlegend: false, marker: { color: col, size: 8, symbol: ev.map((e) => (e.kind === "enters" ? "triangle-up" : "triangle-down")) },
        text: ev.map((e) => `${OP.esc(t.name)} ${e.kind === "enters" ? "comes within reach" : "goes out of reach"} at ${OP.t(e.time_utc)}: limit ${e.limit_deg}° (azimuth ${Math.round(e.az_deg)}°)`),
        hovertemplate: "%{text}<extra></extra>", opacity: dim });
    }
    tr.push({ x, y: v.moon_alt.map((a) => (a < 0 ? null : a)), name: "Moon alt", yaxis: alt ? "y" : "y2", mode: "lines",
      line: { color: OP.css("--faint"), width: 1, dash: "dot" }, hovertemplate: "Moon %{y:.0f}°<extra></extra>" });
    // name labels: at transit if it is within reach on the plot, otherwise at the highest point in the night
    const ann = [], annTargets = [];
    for (const t of v.targets.filter(show)) {
      let i = -1, best = -99;
      t.altitude.forEach((a, k) => { if (a != null && a > best && v.sun_alt[k] < -6) { best = a; i = k; } });
      if (i < 0 || best < (alt ? 0 : 17.9)) continue;
      annTargets[ann.length] = t;
      ann.push({ x: x[i], y: alt ? best : Math.max(t.airmass[i], 1), text: OP.esc((t.kind === "standard" ? "★ " : "") + t.name), showarrow: false, yshift: 9, captureevents: !!o.onLabel,
        font: { size: 10, color: OP.color(t.color, t.kind === "standard" ? OP.css("--cal") : undefined) } });
    }
    const n = v.night;
    if (o.twilight !== false) {
      const lab = (t, text, col) => t && ann.push({ x: OP.zoneISO(t.utc), xanchor: "center", yref: "paper", y: 0, yanchor: "bottom", yshift: 2, text, showarrow: false,
        font: { size: 9, color: OP.css(col) }, bgcolor: OP.css("--panel"), borderpad: 1 });
      lab(n.sunset, "sunset", "--faint"); lab(n.sunrise, "sunrise", "--faint");
      for (const [k, t, col] of [["civil", "6°", "--muted"], ["nautical", "12°", "--accent"], ["astronomical", "18°", "--accent"]])
        for (const e of n[k] || []) lab(e, t, col);
    }
    if (!alt && o.amLimit !== false) ann.push({ xref: "paper", x: 0.01, xanchor: "left", y: o.maxAm, yshift: 8, text: `your limit ${o.maxAm}`, showarrow: false, font: { size: 9, color: OP.css("--err") } });
    const lim = v.limits;
    if (lim && alt && o.limits !== false) for (const z of [{ e: lim.min_elevation_deg, l: `${lim.min_elevation_deg}° limit` }, ...(lim.zones || []).map((z) => ({ e: z.min_elevation_deg, l: `${z.min_elevation_deg}° az ${z.az_min}–${z.az_max}° (setting side)` }))])
      ann.push({ xref: "paper", x: 0.005, xanchor: "left", y: z.e, yshift: 7, text: z.l, showarrow: false, font: { size: 9, color: OP.css("--err") } });
    const layout = OP.plotLayout(Object.assign({
      yaxis: alt ? { range: [0, 90], title: "Altitude (°)", gridcolor: OP.css("--border"), zeroline: false, dtick: 15 }
                 : { range: [3.3, 0.9], title: "Airmass", tickvals: [1, 1.5, 2, 2.5, 3], gridcolor: OP.css("--border"), zeroline: false },
      yaxis2: alt ? undefined : { range: [0, 90], overlaying: "y", side: "right", title: "Moon alt (°)", showgrid: false, zeroline: false },
      xaxis: { type: "date", tickformat: "%H:%M", gridcolor: OP.css("--border"), title: `Time (${OP.tzLabel(v.night.midnight.utc)})` },
      shapes: OP.visShapes(v, o), annotations: ann,
    }, o.layout || {}));
    if (alt) delete layout.yaxis2;
    if (o.xrange) layout.xaxis.range = o.xrange.map((t) => OP.zoneISO(new Date(t).toISOString()));
    if (o.margin) layout.margin = Object.assign({}, layout.margin, o.margin);
    Plotly.react(el, tr, layout, OP.plotConfig);
    if (el.removeAllListeners) { el.removeAllListeners("plotly_click"); el.removeAllListeners("plotly_clickannotation"); }
    if (o.cursorEl) OP.alignCursor(el, o.cursorEl, o.cursorSpan && o.cursorSpan[0], o.cursorSpan && o.cursorSpan[1]);
    if (o.onClick) el.on("plotly_click", (ev) => { const i = ev.points[0].pointIndex; if (i != null) o.onClick(i, ev.points[0]); });
    // a click on (or within 10 px of) a target's curve picks that target; a click on its name label opens it
    if (o.onPick) el.on("plotly_click", (ev) => {
      if (!ev.event) return;
      const py = ev.event.clientY - el.getBoundingClientRect().top;
      let best = null, d = 10;
      for (const p of ev.points) {
        const name = p.data.meta && p.data.meta.target; if (!name || p.y == null) continue;
        const k = Math.abs(p.yaxis.l2p(p.yaxis.d2l(p.y)) + p.yaxis._offset - py);
        if (k < d) { d = k; best = name; }
      }
      const t = best && v.targets.find((x) => x.name === best);
      if (t) o.onPick(t);
    });
    if (o.onLabel) el.on("plotly_clickannotation", (ev) => { const t = annTargets[ev.index]; if (t) o.onLabel(t); });
  };

  // put a range slider exactly under the plot's x axis, so its thumb sits on the cursor line
  OP.alignCursor = function (plotEl, rangeEl, t0, t1) {
    const fl = plotEl && plotEl._fullLayout;
    if (!fl || !rangeEl || !rangeEl.parentElement || !fl.xaxis) return;
    const thumb = 14, pr = plotEl.getBoundingClientRect(), cr = rangeEl.parentElement.getBoundingClientRect();
    if (!pr.width) return;
    // pixel x of the slider's first and last time on the plot's axis, so the thumb sits on the cursor line
    const px = (iso) => fl._size.l + fl.xaxis.l2p(fl.xaxis.d2l(OP.zoneISO(iso)));
    const x0 = t0 ? px(t0) : fl._size.l, x1 = t1 ? px(t1) : fl._size.l + fl._size.w;
    rangeEl.style.marginLeft = `${pr.left - cr.left + x0 - thumb / 2}px`;
    rangeEl.style.width = `${x1 - x0 + thumb}px`;
  };

  // sky view (alt-az, zenith at centre), as on the Visibility page
  OP.skySvg = function (v, o) {
    if (!v || !v.targets) return "";
    const R = 200, r = (alt) => (R * (90 - alt)) / 90;
    const P = (alt, az) => { const a = (az * Math.PI) / 180, rr = r(alt); return [-rr * Math.sin(a), -rr * Math.cos(a)]; };
    const c = (n) => OP.css(n), show = o.show || (() => true);
    let s = `<circle r="${R}" fill="${c("--panel-2")}" stroke="${c("--border-2")}"/>`;
    for (const alt of [30, 60]) s += `<circle r="${r(alt)}" fill="none" stroke="${c("--border")}" stroke-dasharray="3 3"/><text x="3" y="${-r(alt) + 10}" font-size="8" fill="${c("--faint")}">${alt}°</text>`;
    if (o.amLimit !== false) {
      const amAlt = 90 - (Math.acos(1 / o.maxAm) * 180) / Math.PI;
      // below your airmass limit: a grey wash outside a thin dotted circle (not a dashed yellow line, which reads as a standard star's track)
      s += `<path d="M${-R} 0A${R} ${R} 0 1 0 ${R} 0A${R} ${R} 0 1 0 ${-R} 0ZM${-r(amAlt)} 0A${r(amAlt)} ${r(amAlt)} 0 1 1 ${r(amAlt)} 0A${r(amAlt)} ${r(amAlt)} 0 1 1 ${-r(amAlt)} 0Z" fill="${c("--muted")}" fill-opacity="0.10" fill-rule="evenodd"/>
        <circle r="${r(amAlt)}" fill="none" stroke="${c("--muted")}" stroke-width="0.8" stroke-dasharray="1 3"/><text x="4" y="${-r(amAlt) - 3}" font-size="9" fill="${c("--muted")}">airmass ${o.maxAm}</text>`;
    }
    if (o.limits !== false) {
      const L = v.limits, limAt = (az) => { let e = L ? L.min_elevation_deg : 18; for (const z of (L && L.zones) || []) if (az >= z.az_min && az <= z.az_max) e = Math.max(e, z.min_elevation_deg); return e; };
      let lp = ""; for (let az = 0; az <= 360; az += 1) { const [x, y] = P(limAt(az), az); lp += (az ? "L" : "M") + x.toFixed(1) + " " + y.toFixed(1); }
      // where the telescope cannot point: filled, from the limit out to the horizon
      s += `<path d="M${-R} 0A${R} ${R} 0 1 0 ${R} 0A${R} ${R} 0 1 0 ${-R} 0Z${lp}Z" fill="${c("--err")}" fill-opacity="0.16" fill-rule="evenodd"/><path d="${lp}Z" fill="none" stroke="${c("--err")}" stroke-width="1.2"/>
        <text x="${-R + 6}" y="${R - 6}" font-size="9" fill="${c("--err")}">pointing limit</text>`;
    }
    for (const [lab, az] of [["N", 0], ["E", 90], ["S", 180], ["W", 270]]) { const [x, y] = P(-8, az); s += `<text x="${x}" y="${y}" text-anchor="middle" dominant-baseline="middle" font-size="12" fill="${c("--muted")}">${lab}</text>`; }
    const i = o.cursor;
    // the Moon: its path while it is up, and where it is at the chosen time
    if (o.moon !== false && v.moon_az && v.moon_alt) {
      const mc = OP.moonTint(v).color; let d = "", pen = false;
      v.moon_alt.forEach((a, k) => { if (a > 0) { const [x, y] = P(a, v.moon_az[k]); d += (pen ? "L" : "M") + x.toFixed(1) + " " + y.toFixed(1); pen = true; } else pen = false; });
      if (d) s += `<path d="${d}" fill="none" stroke="${mc}" stroke-width="1.2" stroke-dasharray="1 4" stroke-linecap="round" opacity="0.8"/>`;
      if (i != null && v.moon_alt[i] > 0) {
        const [x, y] = P(v.moon_alt[i], v.moon_az[i]), f = (v.night && v.night.moon_illumination) || 0;
        s += `<g><title>Moon, ${Math.round(f * 100)}% illuminated, altitude ${Math.round(v.moon_alt[i])}°</title><circle cx="${x}" cy="${y}" r="7" fill="${mc}" fill-opacity="${0.35 + 0.65 * f}" stroke="${mc}" stroke-width="1.2"/>
          <text x="${x + 10}" y="${y + 3}" font-size="10" fill="${mc}">Moon</text></g>`;
      }
    }
    for (const t of v.targets.filter(show)) {
      const focus = o.focus && t.name === o.focus;
      const pts = t.altitude.map((a, k) => (a > 0 && v.sun_alt[k] < -6 ? P(a, t.azimuth[k]) : null));
      let d = "", pen = false;
      pts.forEach((p) => { if (p) { d += (pen ? "L" : "M") + p[0].toFixed(1) + " " + p[1].toFixed(1); pen = true; } else pen = false; });
      const col = OP.color(t.color, t.kind === "standard" ? c("--cal") : undefined);
      s += `<path d="${d}" fill="none" stroke="${col}" stroke-width="${focus ? 3.2 : 1.6}" opacity="${o.focus && !focus ? 0.5 : 0.85}"${t.kind === "standard" ? ' stroke-dasharray="5 3"' : ""}/>`;
      if (i != null && t.altitude[i] > 0) { const [x, y] = P(t.altitude[i], t.azimuth[i]); s += `<circle cx="${x}" cy="${y}" r="${focus ? 5 : 4}" fill="${col}"/><text x="${x + 6}" y="${y + 3}" font-size="10" fill="${c("--text")}">${OP.esc((t.kind === "standard" ? "★ " : "") + t.name)}</text>`; }
    }
    return s;
  };
})();
