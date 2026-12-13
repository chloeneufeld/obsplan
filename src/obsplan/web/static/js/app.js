/* obsplan shared browser helpers: API calls, formatting, WCS/TAN math, footprints.
   The math here mirrors obsplan.astronomy.footprints (tested against astropy in
   tests/test_js_math.py) so drag previews match what the server stores. */
(function () {
  const OP = (window.OP = window.OP || {});
  const D2R = Math.PI / 180, AS = Math.PI / 180 / 3600;

  // ------------------------------------------------------------ api + feedback
  OP.api = async function (method, url, body, opts = {}) {
    const init = { method, headers: {} };
    if (body instanceof FormData) init.body = body;
    else if (body !== undefined) { init.headers["Content-Type"] = "application/json"; init.body = JSON.stringify(body); }
    // a small save is allowed to finish even if the page is being left (closing the tab, following a link)
    if (method !== "GET" && typeof init.body === "string" && init.body.length < 60000) init.keepalive = true;
    OP.saving(true);
    let r;
    try { r = await fetch(url, init); } finally { OP.saving(false); }
    const ct = r.headers.get("content-type") || "";
    const data = ct.includes("json") ? await r.json() : await r.text();
    if (!r.ok) {
      const e = (data && data.error) || { message: typeof data === "string" ? data : r.statusText, code: r.status };
      if (!opts.quiet) OP.toast(e.message || "Request failed", "error");
      const err = new Error(e.message); err.code = e.code; err.status = r.status; err.details = e.details; throw err;
    }
    return data;
  };
  OP.get = (u) => OP.api("GET", u);
  OP.post = (u, b) => OP.api("POST", u, b ?? {});
  OP.patch = (u, b) => OP.api("PATCH", u, b);
  // Nothing typed may be lost.  Boxes save when they are left, so when the page itself is left (tab closed, link
  // followed, reload) the box being typed in is made to give up focus first, and pages with their own delayed
  // saving register a function here that saves at once.
  OP._leave = [];
  OP.onLeave = (fn) => OP._leave.push(fn);
  const leaving = () => {
    const el = document.activeElement;
    if (el && /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName)) el.blur();
    for (const fn of OP._leave) { try { fn(); } catch (e) { /* keep going */ } }
  };
  if (typeof window.addEventListener === "function") { window.addEventListener("pagehide", leaving); window.addEventListener("beforeunload", leaving); }
  OP.del = (u) => OP.api("DELETE", u);
  // ------------------------------------------------------------ dialogs in the app's own style
  // OP.confirm(message, {ok, danger}) -> Promise<bool>; OP.prompt(message, value, {ok, placeholder}) -> Promise<string|null>
  // alt: an optional third button; the promise then resolves to "alt"
  OP.dialog = function ({ title = "", message = "", input = null, ok = "OK", cancel = "Cancel", danger = false, mono = false, select = false, alt = null }) {
    return new Promise((resolve) => {
      const bg = document.createElement("div");
      bg.className = "modal-bg op-dialog";
      bg.innerHTML = `<div class="modal" role="dialog" aria-modal="true" style="width:min(560px, 92vw)">
          ${title ? `<h2>${OP.esc(title)}</h2>` : ""}
          ${message ? `<div class="dlg-msg">${OP.esc(message)}</div>` : ""}
          ${input !== null ? `<input class="dlg-input${mono ? " mono" : ""}" style="width:100%;margin-top:10px" value="${OP.esc(input)}" ${select ? "readonly" : ""}>` : ""}
          <div class="row" style="justify-content:flex-end;margin-top:14px;gap:8px">
            ${cancel ? `<button class="dlg-cancel">${OP.esc(cancel)}</button>` : ""}
            ${alt ? `<button class="dlg-alt">${OP.esc(alt)}</button>` : ""}
            <button class="dlg-ok ${danger ? "danger" : "primary"}">${OP.esc(ok)}</button></div></div>`;
      document.body.appendChild(bg);
      const inp = bg.querySelector(".dlg-input"), okb = bg.querySelector(".dlg-ok");
      const done = (v) => { document.removeEventListener("keydown", key, true); bg.remove(); resolve(v); };
      const key = (e) => {
        if (e.key === "Escape") { e.preventDefault(); done(input !== null ? null : false); }
        if (e.key === "Enter" && (!inp || document.activeElement === inp)) { e.preventDefault(); done(input !== null ? inp.value : true); }
      };
      document.addEventListener("keydown", key, true);
      okb.onclick = () => done(input !== null ? inp.value : true);
      const cb = bg.querySelector(".dlg-cancel"); if (cb) cb.onclick = () => done(input !== null ? null : false);
      const ab = bg.querySelector(".dlg-alt"); if (ab) ab.onclick = () => done("alt");
      bg.addEventListener("mousedown", (e) => { if (e.target === bg) done(input !== null ? null : false); });
      setTimeout(() => { if (inp) { inp.focus(); inp.select(); } else okb.focus(); }, 0);
    });
  };
  OP.confirm = (message, o = {}) => OP.dialog(Object.assign({ message, ok: o.ok || "OK" }, o));
  OP.prompt = (message, value = "", o = {}) => OP.dialog(Object.assign({ message, input: value ?? "", ok: o.ok || "OK" }, o));
  // Copy text; falls back to a selectable box if the browser blocks clipboard access.
  OP.copy = async function (text, what = "Copied") {
    try { await navigator.clipboard.writeText(text); OP.toast(what, "ok"); return true; } catch (e) { /* fall through */ }
    try {
      const ta = document.createElement("textarea"); ta.value = text; ta.style.position = "fixed"; ta.style.opacity = "0";
      document.body.appendChild(ta); ta.select(); const ok = document.execCommand("copy"); ta.remove();
      if (ok) { OP.toast(what, "ok"); return true; }
    } catch (e) { /* fall through */ }
    await OP.dialog({ title: "Copy", message: "Press ⌘C / Ctrl+C to copy:", input: text, mono: true, select: true, cancel: "", ok: "Done" });
    return false;
  };
  // ------------------------------------------------------------ Legacy Survey Viewer link
  // OP.legacyUrl(ra, dec, marks, zoom) or OP.legacyUrl(ra, dec, {survey, marks, zoom});
  // marks: [[ra, dec], ...] drawn as circles by the viewer; the layer follows the survey chosen on the target page.
  OP.legacyUrl = function (ra, dec, opts = {}, zoomArg) {
    const o = Array.isArray(opts) ? { marks: opts, zoom: zoomArg } : opts || {};
    const survey = o.survey || OP.pref("survey", "auto"), zoom = o.zoom || 15;
    // Legacy: DR11 (DECam) covers most of Dec < +32; north of that only DR9 has BASS/MzLS imaging
    const legacy = +dec > 32 ? "ls-dr9" : "ls-dr11";
    const layer = { auto: legacy, "ls-dr11": "ls-dr11", "ls-dr10": "ls-dr10", "ls-dr9": "ls-dr9", sdss: "sdss", galex: "galex" }[survey] || legacy;
    const m = (o.marks || []).filter((p) => p && p[0] != null).slice(0, 40).map(([r, d]) => `${(+r).toFixed(6)},${(+d).toFixed(6)}`).join(";");
    return `https://www.legacysurvey.org/viewer?ra=${(+ra).toFixed(6)}&dec=${(+dec).toFixed(6)}&layer=${layer}&zoom=${zoom}` + (m ? `&mark=${m}` : "");
  };
  // ------------------------------------------------------------ flux-standard quick look (the DRP's own plot)
  // bands: {blue: [lo, hi], red: [lo, hi]} of the configuration; row: a recommend_standards row (optional)
  OP.stdLookHtml = function (info, bands, row) {
    if (!info || !info.url) return `<div class="faint small">No DRP plot for this star.</div>`;
    const a = info.axes, px = (L) => a.x4000 + ((L - 4000) * (a.x11000 - a.x4000)) / 7000;
    const pct = (x, W) => (100 * x) / W;
    let ov = "";
    for (const [arm, b] of Object.entries(bands || {})) {
      if (!b) continue;
      const x0 = Math.max(px(b[0]), a.left), x1 = Math.min(px(b[1]), a.right); if (x1 <= x0) continue;
      ov += `<div class="stdband ${arm}" style="left:${pct(x0, a.w)}%;width:${pct(x1 - x0, a.w)}%;top:${pct(a.top, a.h)}%;height:${pct(a.bottom - a.top, a.h)}%">
        <span>${arm} ${Math.round(b[0])}–${Math.round(b[1])} Å</span></div>`;
    }
    let facts = "";
    if (row && row.arms) facts = Object.entries(row.arms).map(([arm, x]) =>
      `<span class="pill ${x.status === "good" ? "ok" : x.status === "sparse" ? "warn" : "err"}">${arm}: ${x.n_points} reference points${x.spans_band ? "" : ", doesn't span the band"}</span>`).join(" ");
    return `<div class="stdlook"><img src="${info.url}" alt="DRP reference spectrum of ${OP.esc(info.name)}">${ov}</div>
      <div class="row small" style="margin-top:6px;gap:6px;flex-wrap:wrap">${facts}</div>
      <div class="faint small" style="margin-top:4px">Plot from the KCWI DRP (${OP.esc(info.source)}): reference flux with each sample marked. Shaded: this setup's bands. Narrow, high-resolution bands need many marks inside them.</div>`;
  };
  // Airmass of one standard through a run night, with the night's scheduled science targets faint behind it.
  OP.stdAirmassSvg = async function (name, nightId, maxAm = 2) {
    if (!OP.runId || !nightId) return "";
    const v = await OP.post(`/api/runs/${OP.runId}/visibility`, { night_id: nightId, standards: [name], step_min: 10 }).catch(() => null);
    if (!v || !v.targets) return "";
    const st = v.targets.find((t) => t.name.toLowerCase() === String(name).toLowerCase());
    if (!st) return "";
    const blocks = await OP.get(`/api/runs/${OP.runId}/blocks`).catch(() => []);
    const sciNames = new Set(blocks.filter((b) => b.night_id === nightId && b.kind === "science" && b.start_utc).map((b) => b.target_name));
    const W = 640, H = 150, L = 34, R = 8, T = 8, B = 22, top = Math.max(maxAm + 0.6, 2.4);
    const a = Date.parse(v.times_utc[0]), b = Date.parse(v.times_utc[v.times_utc.length - 1]);
    const X = (iso) => L + ((W - L - R) * (Date.parse(iso) - a)) / (b - a), Y = (am) => T + ((Math.min(am, top) - 1) / (top - 1)) * (H - T - B);
    const n = v.night, c = (k) => OP.css(k);
    let s = `<rect x="${L}" y="${T}" width="${W - L - R}" height="${H - T - B}" fill="${c("--panel-2")}"/>`;
    s += `<rect x="${X(n.nautical[0].utc)}" y="${T}" width="${X(n.nautical[1].utc) - X(n.nautical[0].utc)}" height="${H - T - B}" fill="${c("--shade-2")}"/>`;
    for (const am of [1, 1.5, 2, 2.5].filter((x) => x <= top)) s += `<line x1="${L}" x2="${W - R}" y1="${Y(am)}" y2="${Y(am)}" stroke="${c("--border")}" stroke-width="0.6"/><text x="${L - 4}" y="${Y(am) + 3}" font-size="9" text-anchor="end" fill="${c("--faint")}">${am}</text>`;
    s += `<line x1="${L}" x2="${W - R}" y1="${Y(maxAm)}" y2="${Y(maxAm)}" stroke="${c("--warn")}" stroke-dasharray="4 4" stroke-width="0.8"/>`;
    const path = (t) => { let d = "", pen = false; t.airmass.forEach((am, i) => { if (am != null && am <= top) { d += (pen ? "L" : "M") + X(v.times_utc[i]).toFixed(1) + " " + Y(am).toFixed(1); pen = true; } else pen = false; }); return d; };
    for (const t of v.targets.filter((t) => sciNames.has(t.name))) s += `<path d="${path(t)}" fill="none" stroke="${OP.color(t.color, "#888")}" stroke-width="1.2" opacity="0.45"/>`;
    s += `<path d="${path(st)}" fill="none" stroke="#d9b44a" stroke-width="2.4" stroke-dasharray="7 4"/>`;
    const h0 = new Date(a); h0.setUTCMinutes(0, 0, 0);
    for (let t = h0.getTime() + 3600e3; t < b; t += 3600e3) s += `<text x="${X(new Date(t).toISOString())}" y="${H - 7}" font-size="9" text-anchor="middle" fill="${c("--faint")}">${OP.t(new Date(t).toISOString()).slice(0, 2)}</text>`;
    const up = (st.intervals || []).map((i) => `${OP.t(i.start)}–${OP.t(i.end)}`).join(", ");
    return `<div class="small muted" style="margin:2px 0 4px"><b style="color:#d9b44a">★ ${OP.esc(st.name)}</b> airmass through the night${sciNames.size ? " (faint: tonight's science targets)" : ""} · ${up ? "up " + up : "not within the limits"}</div>
      <svg viewBox="0 0 ${W} ${H}" style="width:100%;max-width:680px;display:block;margin-bottom:10px">${s}</svg>`;
  };
  OP.stdLook = async function (name, bands, row, opts = {}) {
    const info = await OP.get(`/api/standards/${encodeURIComponent(name)}/plot.json`).catch(() => null);
    const am = opts.night_id ? await OP.stdAirmassSvg(name, opts.night_id, opts.maxAm || 2) : "";
    const bg = document.createElement("div");
    bg.className = "modal-bg op-dialog";
    bg.innerHTML = `<div class="modal" style="width:min(720px, 94vw)"><div class="row"><h2 style="margin:0">${OP.esc((info && info.name) || name)}</h2>
        ${row && row.status ? `<span class="pill ${row.status === "good" ? "ok" : "warn"}">${row.status}</span>` : ""}
        ${row && row.vmag != null ? `<span class="muted small">V = ${(+row.vmag).toFixed(1)}${row.sptype ? " · " + OP.esc(row.sptype) : ""}</span>` : ""}
        <span style="flex:1"></span>${row && row.ra != null ? `<a class="btn sm" target="_blank" rel="noopener" href="${OP.legacyUrl(row.ra, row.dec, [[row.ra, row.dec]], 15)}">Open in Legacy ↗</a>` : ""}
        <button class="dlg-ok">✕ Close</button></div>
      <div style="margin-top:10px">${am}${OP.stdLookHtml(info, bands, row)}</div></div>`;
    document.body.appendChild(bg);
    const close = () => { bg.remove(); document.removeEventListener("keydown", key, true); };
    const key = (e) => { if (e.key === "Escape") { e.preventDefault(); close(); } };
    document.addEventListener("keydown", key, true);
    bg.querySelector(".dlg-ok").onclick = close;
    bg.addEventListener("mousedown", (e) => { if (e.target === bg) close(); });
  };
  OP.toast = function (msg, kind = "info", ms = 4200) {
    const w = document.getElementById("toasts"); if (!w) return;
    const d = document.createElement("div"); d.className = "toast " + kind; d.textContent = msg; w.appendChild(d);
    setTimeout(() => d.remove(), ms);
  };
  let pending = 0;
  OP.saving = function (on) {
    pending += on ? 1 : -1;
    document.querySelectorAll("[data-saving]").forEach((el) => (el.textContent = pending > 0 ? "Saving…" : "All changes saved"));
  };
  OP.debounce = function (fn, ms = 350) { let t; return function (...a) { const self = this; clearTimeout(t); t = setTimeout(() => fn.apply(self, a), ms); }; };
  OP.theme = () => { try { return localStorage.getItem("op.theme") === "light" ? "light" : "dark"; } catch (e) { return "dark"; } };
  OP.setTheme = (t) => { document.documentElement.dataset.theme = t; try { localStorage.setItem("op.theme", t); } catch (e) {} };
  OP.pref = (k, d) => { try { const v = localStorage.getItem("op." + k); return v === null ? d : JSON.parse(v); } catch (e) { return d; } };
  OP.setPref = (k, v) => { try { localStorage.setItem("op." + k, JSON.stringify(v)); } catch (e) {} };
  OP.css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

  // ------------------------------------------------------------ formatting
  function sexa(v, div, prec, sign) {
    const neg = v < 0; v = Math.abs(v) / div;
    let a = Math.floor(v), b = Math.floor((v - a) * 60), c = ((v - a) * 60 - b) * 60;
    c = +c.toFixed(prec); if (c >= 60) { c -= 60; b += 1; } if (b >= 60) { b -= 60; a += 1; }
    const p2 = (x) => String(x).padStart(2, "0");
    const cs = c.toFixed(prec).padStart(prec ? prec + 3 : 2, "0");
    return (neg ? "-" : sign ? "+" : "") + p2(a) + ":" + p2(b) + ":" + cs;
  }
  OP.fmtRA = (deg, prec = 2) => sexa(((deg % 360) + 360) % 360, 15, prec, false);
  OP.fmtDec = (deg, prec = 1) => sexa(deg, 1, prec, true);
  // a value of any size in about four significant digits (image levels, plane velocities)
  OP.fmtSig = (v) => { if (v == null || Number.isNaN(v)) return "—"; const a = Math.abs(v); return a !== 0 && (a < 1e-3 || a >= 1e6) ? v.toExponential(2) : String(+v.toPrecision(4)); };
  OP.fmtNum = (v, d = 2) => (v === null || v === undefined || Number.isNaN(v) ? "—" : (+v).toFixed(d));
  OP.fmtDur = (s) => { if (s == null) return "—"; const m = Math.round(s / 60); return m >= 60 ? `${Math.floor(m / 60)}h${String(m % 60).padStart(2, "0")}` : `${m}m`; };
  OP.parseSexa = function (s, hours) {
    s = String(s).trim(); if (!s) return null;
    if (/^[-+]?\d+(\.\d+)?$/.test(s)) return parseFloat(s);
    const neg = s.startsWith("-"); const p = s.replace(/^[-+]/, "").split(/[:\s]+/).map(Number);
    const v = (p[0] || 0) + (p[1] || 0) / 60 + (p[2] || 0) / 3600;
    return (neg ? -1 : 1) * v * (hours ? 15 : 1);
  };


  // ------------------------------------------------------------ time display (site / UT / your own zone)
  // A global choice kept in an Alpine store so every expression that formats a time re-renders when it changes.
  OP.siteZone = OP.siteZone || "Pacific/Honolulu";
  OP.browserZone = (() => { try { return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC"; } catch (e) { return "UTC"; } })();
  OP.timeState = () => (window.Alpine && Alpine.store("time")) || { mode: OP.pref("timeMode", "site"), userZone: OP.pref("userZone", OP.browserZone) };
  OP.zoneFor = (mode, st) => (mode === "utc" ? "UTC" : mode === "user" ? (st.userZone || OP.browserZone) : OP.siteZone);
  OP.zone = () => { const st = OP.timeState(); return OP.zoneFor(st.mode, st); };
  OP.zoneLabel = function (zone, at) {
    zone = zone || OP.zone();
    if (zone === "UTC") return "UT";
    try { const p = new Intl.DateTimeFormat("en-US", { timeZone: zone, timeZoneName: "short" }).formatToParts(at ? new Date(at) : new Date());
      return (p.find((x) => x.type === "timeZoneName") || {}).value || zone; } catch (e) { return zone; }
  };
  OP.tzLabel = (at) => OP.zoneLabel(OP.zone(), at);
  OP.t = function (iso, opts = {}) {                       // "HH:MM" in the chosen zone
    if (!iso) return "—";
    const z = opts.zone || OP.zone();
    const s = new Date(iso).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit", second: opts.seconds ? "2-digit" : undefined, timeZone: z, hourCycle: "h23" });
    return opts.label ? `${s} ${OP.zoneLabel(z, iso)}` : s;
  };
  // An instant in every zone that matters: at the telescope, UT, and where you are (when that is a third zone).
  // OP.clocks(iso) -> [{label, time}]; OP.times(iso, {lst}) -> "07:12 HST · 17:12 UT · 11:12 CST · LST 03:20"
  OP.clocks = function (iso) {
    const mine = OP.timeState().userZone || OP.browserZone, off = (z) => OP.zoneISO(iso, z);
    const out = [{ label: OP.zoneLabel(OP.siteZone, iso), time: OP.t(iso, { zone: OP.siteZone }) }, { label: "UT", time: OP.t(iso, { zone: "UTC" }) }];
    if (mine && off(mine) !== off(OP.siteZone) && off(mine) !== off("UTC")) out.push({ label: OP.zoneLabel(mine, iso), time: OP.t(iso, { zone: mine }) });
    return out;
  };
  OP.lstText = (iso) => OP.fmtHours(OP.lst(new Date(iso), OP.siteLon)).slice(0, 5);
  OP.times = (iso, opts = {}) => OP.clocks(iso).map((c) => `${c.time} ${c.label}`).join(" · ") + (opts.lst ? ` · LST ${OP.lstText(iso)}` : "");
  OP.zoneISO = function (iso, zone) {                      // "YYYY-MM-DD HH:MM:SS" wall time in zone (for Plotly axes)
    const p = Object.fromEntries(new Intl.DateTimeFormat("en-CA", { timeZone: zone || OP.zone(), year: "numeric", month: "2-digit", day: "2-digit",
      hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" }).formatToParts(new Date(iso)).map((x) => [x.type, x.value]));
    return `${p.year}-${p.month}-${p.day} ${p.hour}:${p.minute}:${p.second}`;
  };
  OP.msg = (text) => String(text ?? "").replace(/\[\[t:([0-9T:\-]+Z)\]\]/g, (_, iso) => OP.t(iso, { label: true }));
  OP.setTimeMode = function (mode) { OP.timeState().mode = mode; OP.setPref("timeMode", mode); };
  OP.setUserZone = function (z) { OP.timeState().userZone = z; OP.setPref("userZone", z); };
  // ------------------------------------------------------------ shared context (night / target / pointing)
  // Persisted per run, so selecting a galaxy on one page keeps it selected on every other page.
  const ctxKey = () => "ctx." + (OP.runId || "none");
  OP.ctx = () => (window.Alpine && Alpine.store("ctx")) || OP.pref(ctxKey(), {});
  document.addEventListener("alpine:init", () => {
    // "site" is set by the quick visibility page when another observatory is chosen there, so times are drawn again
    Alpine.store("time", { mode: OP.pref("timeMode", "site"), userZone: OP.pref("userZone", OP.browserZone), site: null });
    const saved = OP.pref(ctxKey(), {});
    const nights = OP.runNights || [];
    if (!saved.night_id || !nights.some((n) => n.id === saved.night_id)) saved.night_id = OP.defaultNightId(nights);
    Alpine.store("ctx", Object.assign({ night_id: null, target_id: null, pointing_id: null }, saved, {
      set(patch) {
        Object.assign(this, patch);
        OP.setPref(ctxKey(), { night_id: this.night_id, target_id: this.target_id, pointing_id: this.pointing_id });
        document.dispatchEvent(new CustomEvent("op-ctx", { detail: patch }));
      },
    }));
  });
  // tonight if it is a run night (site time, before noon counts as the previous evening), else the next one, else the first
  OP.defaultNightId = function (nights) {
    if (!nights || !nights.length) return null;
    const local = new Date(Date.now() - 12 * 3600e3).toLocaleDateString("en-CA", { timeZone: OP.siteZone });
    const n = nights.find((x) => x.date === local) || nights.find((x) => x.date >= local) || nights[0];
    return n.id;
  };
  // escape user-supplied text before it goes into generated SVG/HTML
  OP.esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  OP.color = (c, fallback = "#888888") => (/^#[0-9a-fA-F]{3,8}$/.test(String(c || "")) ? c : fallback);
  // local sidereal time (hours) — Meeus GMST, good to ~0.1 s
  OP.lst = function (date, lonDeg) {
    const jd = date.getTime() / 86400000 + 2440587.5, T = (jd - 2451545.0) / 36525;
    let g = 280.46061837 + 360.98564736629 * (jd - 2451545.0) + 0.000387933 * T * T - (T * T * T) / 38710000;
    return ((((g + lonDeg) % 360) + 360) % 360) / 15;
  };
  OP.fmtHours = (h) => { const hh = Math.floor(h), mm = Math.floor((h - hh) * 60), ss = Math.floor(((h - hh) * 60 - mm) * 60); return [hh, mm, ss].map((x) => String(x).padStart(2, "0")).join(":"); };

  // ------------------------------------------------------------ TAN projection
  OP.tan = {
    // world (deg) -> tangent-plane standard coords (arcsec, xi east, eta north) about (ra0, dec0)
    s2t(ra0, dec0, ra, dec) {
      const a0 = ra0 * D2R, d0 = dec0 * D2R, a = ra * D2R, d = dec * D2R;
      const cc = Math.sin(d0) * Math.sin(d) + Math.cos(d0) * Math.cos(d) * Math.cos(a - a0);
      return [Math.cos(d) * Math.sin(a - a0) / cc / AS,
              (Math.cos(d0) * Math.sin(d) - Math.sin(d0) * Math.cos(d) * Math.cos(a - a0)) / cc / AS];
    },
    t2s(ra0, dec0, xi, eta) {
      const a0 = ra0 * D2R, d0 = dec0 * D2R, x = xi * AS, y = eta * AS, rho = Math.hypot(x, y);
      if (rho === 0) return [ra0, dec0];
      const c = Math.atan(rho), sc = Math.sin(c), cc = Math.cos(c);
      const dec = Math.asin(cc * Math.sin(d0) + y * sc * Math.cos(d0) / rho);
      const ra = a0 + Math.atan2(x * sc, rho * Math.cos(d0) * cc - y * Math.sin(d0) * sc);
      return [((ra / D2R) % 360 + 360) % 360, dec / D2R];
    },
    // FITS TAN with CD matrix; pixel coords 0-based (FITS origin lower-left)
    world2pix(w, ra, dec) {
      const [xi, eta] = OP.tan.s2t(w.crval[0], w.crval[1], ra, dec);
      const X = xi / 3600, Y = eta / 3600, cd = w.cd, det = cd[0][0] * cd[1][1] - cd[0][1] * cd[1][0];
      return [w.crpix0[0] + (cd[1][1] * X - cd[0][1] * Y) / det, w.crpix0[1] + (-cd[1][0] * X + cd[0][0] * Y) / det];
    },
    pix2world(w, px, py) {
      const dx = px - w.crpix0[0], dy = py - w.crpix0[1], cd = w.cd;
      const X = cd[0][0] * dx + cd[0][1] * dy, Y = cd[1][0] * dx + cd[1][1] * dy;
      return OP.tan.t2s(w.crval[0], w.crval[1], X * 3600, Y * 3600);
    },
  };
  // offsets on the sky (arcsec east/north) via the tangent plane at ref
  OP.offsetBy = (ra, dec, e, n) => OP.tan.t2s(ra, dec, e, n);
  OP.offsetOf = (ra0, dec0, ra, dec) => OP.tan.s2t(ra0, dec0, ra, dec);

  // rectangle corners: length along PA (deg E of N), width along PA+90; returns [[ra,dec] x4]
  OP.rect = function (ra, dec, length, width, pa, cx = 0, cy = 0) {
    const p = pa * D2R, u = [Math.sin(p), Math.cos(p)], v = [Math.cos(p), -Math.sin(p)];
    const hl = length / 2, hw = width / 2;
    return [[hl, hw], [hl, -hw], [-hl, -hw], [-hl, hw]].map(([a, b]) =>
      OP.tan.t2s(ra, dec, cx + a * u[0] + b * v[0], cy + a * u[1] + b * v[1]));
  };
  // KCWI footprint from instrument definition + slicer
  OP.footprint = function (defn, ra, dec, pa, slicer, withSlices) {
    const s = defn.slicers[slicer] || defn.slicers.medium, L = defn.geometry.slice_length_arcsec, W = s.across_arcsec;
    const fpa = defn.geometry.pa_reference_axis === "slice_axis" ? pa : pa + 90;
    const out = { corners: OP.rect(ra, dec, L, W, fpa), slices: [] };
    if (withSlices) {
      const n = Math.round(W / s.slice_width_arcsec), sw = W / n, q = (fpa + 90) * D2R;
      for (let i = 0; i < n; i++) {
        const off = -W / 2 + sw * (i + 0.5);
        out.slices.push(OP.rect(ra, dec, L, sw, fpa, off * Math.sin(q), off * Math.cos(q)));
      }
    }
    return out;
  };
  OP._defs = {};
  OP.instrument = async (key = "kcwi") => (OP._defs[key] ||= await OP.get("/api/instruments/" + key));

  // ------------------------------------------------------------ plotly theme
  OP.plotLayout = function (extra = {}) {
    const fg = OP.css("--muted"), grid = OP.css("--border");
    return Object.assign({
      paper_bgcolor: "rgba(0,0,0,0)", plot_bgcolor: "rgba(0,0,0,0)", font: { color: fg, size: 11.5, family: OP.css("--font") },
      margin: { l: 52, r: 50, t: 16, b: 40 }, hovermode: "x unified",
      xaxis: { gridcolor: grid, zerolinecolor: grid, linecolor: grid },
      yaxis: { gridcolor: grid, zerolinecolor: grid, linecolor: grid },
      legend: { orientation: "h", y: -0.18 }, showlegend: false,
    }, extra);
  };
  // One night's visibility for one target as a small strip: dark time, when it is up (green), its airmass curve
  // (higher = better) and the airmass limit (dashed). night: a /targets/overview night; tn: that target's entry.
  OP.visStrip = (night, tn, color, W = 92, H = 22) => {
    if (!night || !night.times_utc || !tn) return "";
    const ts = night.times_utc, a = Date.parse(ts[0]), b = Date.parse(ts[ts.length - 1]);
    const X = (iso) => ((W * (Date.parse(iso) - a)) / (b - a)).toFixed(1);
    const lim = night.max_airmass || 2, top = Math.max(lim + 0.6, 2.4);
    const Y = (am) => (1.5 + ((Math.min(am, top) - 1) / (top - 1)) * (H - 3)).toFixed(1);
    let s = `<rect width="${W}" height="${H}" rx="3" fill="${OP.css("--panel-3")}"/>`;
    s += `<rect x="${X(night.dusk_utc)}" width="${X(night.dawn_utc) - X(night.dusk_utc)}" height="${H}" fill="${OP.css("--shade-2")}"/>`;
    for (const [s0, s1] of tn.intervals || []) s += `<rect x="${X(s0)}" width="${Math.max(X(s1) - X(s0), 1)}" height="${H}" fill="${OP.css("--ok")}" opacity="0.35"/>`;
    s += `<line x1="0" x2="${W}" y1="${Y(lim)}" y2="${Y(lim)}" stroke="${OP.css("--warn")}" stroke-width="0.6" stroke-dasharray="2 2"/>`;
    let d = "", pen = false;
    (tn.airmass || []).forEach((am, i) => { if (am != null && am < top) { d += (pen ? "L" : "M") + X(ts[i]) + " " + Y(am); pen = true; } else pen = false; });
    if (d) s += `<path d="${d}" fill="none" stroke="${color || OP.css("--accent")}" stroke-width="1.4"/>`;
    return s;
  };
  OP.upTitle = (night, tn, i) => {
    if (!night || !tn) return "";
    const head = `Night ${i + 1} · ${night.date}: `;
    if (tn.usable_hours > 0)
      return head + `up ${(tn.intervals || []).map(([x, y]) => `${OP.t(x)}–${OP.t(y)}`).join(", ")} (${OP.fmtNum(tn.usable_hours, 1)} h)` +
        (tn.transit_utc ? ` · highest at ${OP.t(tn.transit_utc)}` + (tn.transit_airmass ? ` (airmass ${OP.fmtNum(tn.transit_airmass, 2)})` : "") : "");
    return head + "not observable" + (tn.best_airmass ? ` (lowest airmass ${OP.fmtNum(tn.best_airmass, 2)}, limit ${night.max_airmass || 2})` : " (below the telescope limit all night)");
  };
  OP.plotConfig = { displaylogo: false, responsive: true, modeBarButtonsToRemove: ["lasso2d", "select2d", "autoScale2d"] };
})();

