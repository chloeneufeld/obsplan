// Schedule: pick the windows of each night you want to be on which target.
// All targets -> stage the ones you are considering -> put them on a night, then drag to move and drag an edge to
// lengthen or shorten.  Times are kept to the minute (dragging snaps to 5 min); exposures stay on the pointings and
// only show up here as a reminder and as a warning when a target's windows look too short for them.
function schedPage() {
  const run = OP.run, qp = new URLSearchParams(location.search);
  const W = 1000, Y0 = 28, BH = 46, AM0 = 92, EDGE = 9;
  // left / right gutters (px) shared by the timeline and the plot under it, so their time axes line up
  const GUT_L = 84, GUT_R = 56;
  const iso = (ms) => new Date(ms).toISOString().slice(0, 19) + "Z";
  return {
    GUT_L, GUT_R,
    run, W, tab: +qp.get("night") || OP.ctx().night_id || (run.nights[0] && run.nights[0].id), sched: {}, schedId: null,
    all: [], blocks: [], staged: [], targets: [], ov: {}, val: null, vis: null, visBy: {}, selB: null,
    tf: "", tsort: "priority", tUpOnly: false, tHideDone: OP.pref("schedHidePlaced", false),
    plotMode: OP.pref("schedPlot", "airmass"), showLimits: OP.pref("schedLimits", true), showAmLimit: OP.pref("schedAmLimit", true), cursor: null,
    configs: [], multi: [],
    typed: null, drag: null, dragIdx: null, dragStage: null, dropX: null, stdModal: false, stdPhase: "start", stdBands: {}, stdList: [], stdCfgName: "", stdCfg: null, maxAm: run.constraints.max_airmass || 2,
    async init() {
      this.$watch("$store.time", () => { this.blocks = this.blocks.slice(); this.replot(); });
      window.addEventListener("resize", () => this.replot());
      this.sched = await OP.get(`/api/runs/${OP.runId}/schedule`); this.schedId = this.sched.id;
      this.configs = await OP.get(`/api/runs/${OP.runId}/configurations`);
      await this.loadTargets();
      if (this.tab) await this.loadAll();
      const bid = +qp.get("block"); const b = bid && this.all.find((x) => x.id === bid); if (b) this.select(b);
      this.$watch("tab", (t) => { if (typeof t === "number") Alpine.store("ctx").set({ night_id: t }); });
      document.addEventListener("op-ctx", (e) => { if (e.detail.night_id && e.detail.night_id !== this.tab) { this.tab = e.detail.night_id; this.loadNight(); } });
    },
    isActive() { const v = (this.sched.versions || []).find((s) => s.id === this.schedId); return v && v.active; },
    nightIdx() { return run.nights.findIndex((n) => n.id === this.tab); },
    nightNo(id) { return run.nights.findIndex((n) => n.id === id) + 1; },
    async loadTargets() {
      const [tg, ov] = await Promise.all([OP.get(`/api/runs/${OP.runId}/targets`), OP.get(`/api/runs/${OP.runId}/targets/overview?vis=0`)]);
      this.targets = tg.filter((t) => t.kind === "science"); this.ov = ov.targets || {};
    },
    async loadAll() { if (this.tab === "multi") await this.loadMulti(); else await this.loadNight(); },
    async loadNight() {
      if (this.tab === "multi" || !this.tab) return;
      const all = await OP.get(`/api/runs/${OP.runId}/blocks?schedule_id=${this.schedId}`);
      this.all = all;
      this.blocks = all.filter((b) => b.night_id === this.tab);
      this.staged = all.filter((b) => !b.night_id);
      this.val = await OP.get(`/api/runs/${OP.runId}/nights/${this.tab}/validate?schedule_id=${this.schedId}`);
      if (this.selB) this.selB = all.find((b) => b.id === this.selB.id) || null;
      const tids = [...new Set(this.targets.filter((t) => t.ra != null).map((t) => t.id).concat(all.map((b) => b.target_id).filter(Boolean)))];
      this.vis = tids.length || this.blocks.length ? await OP.post(`/api/runs/${OP.runId}/visibility`, { night_id: this.tab, target_ids: tids, kinds: ["science", "standard", "sky"], step_min: 10, max_airmass: this.maxAm }) : null;
      const by = {};
      for (const t of (this.vis && this.vis.targets) || []) { if (t.id != null) by[t.id] = t; by["std:" + t.name.toLowerCase()] = t; }
      this.visBy = by;
      this.replot();
    },
    // ------------------------------------------------ visibility plot / sky view (same as the Visibility page)
    setPlot(m) { this.plotMode = m; OP.setPref("schedPlot", m); this.replot(); },
    setToggle(k, pref) { this[k] = !this[k]; OP.setPref(pref, this[k]); this.replot(); },
    async setMaxAm(v) { const x = +v; if (!(x >= 1.05 && x <= 4)) return; this.maxAm = x; await this.loadNight(); },
    // the slider covers the timeline's time range, snapped to the visibility time grid
    cursorRange() {
      const ts = (this.vis && this.vis.times_utc) || [];
      if (!ts.length || !this.val) return [0, Math.max(ts.length - 1, 0)];
      const [a, b] = this.range();
      let i0 = ts.findIndex((t) => Date.parse(t) >= a); if (i0 < 0) i0 = 0;
      let i1 = ts.length - 1; while (i1 > i0 && Date.parse(ts[i1]) > b) i1--;
      return [i0, i1];
    },
    cursorAt(t0) {
      const ts = (this.vis && this.vis.times_utc) || []; if (!ts.length) return null;
      const t = Date.parse(t0); let best = 0;
      ts.forEach((u, i) => { if (Math.abs(Date.parse(u) - t) < Math.abs(Date.parse(ts[best]) - t)) best = i; });
      const [i0, i1] = this.cursorRange(); return Math.min(Math.max(best, i0), i1);
    },
    defaultCursor() {
      if (this.selB && this.selB.start_utc && this.selB.night_id === this.tab) return this.cursorAt(new Date((Date.parse(this.selB.start_utc) + Date.parse(this.selB.end_utc)) / 2).toISOString());
      const now = Date.now(), [a, b] = this.val ? this.range() : [0, 0];
      if (now > a && now < b) return this.cursorAt(new Date(now).toISOString());
      const p = this.placed(); if (p.length) return this.cursorAt(p[0].start_utc);
      return this.vis && this.vis.night ? this.cursorAt(this.vis.night.midnight.utc) : null;
    },
    cursorLabel() {
      const ts = this.vis && this.vis.times_utc; if (!ts || this.cursor == null || !ts[this.cursor]) return "";
      const t = ts[this.cursor];
      const other = OP.timeState().mode === "site" ? OP.t(t, { zone: "UTC", label: true }) : OP.t(t, { zone: OP.siteZone, label: true });
      return `${OP.t(t, { label: true })} · ${other} · LST ${OP.fmtHours(OP.lst(new Date(t), OP.siteLon)).slice(0, 5)}`;
    },
    plotOpts() {
      const keys = new Set(this.shownTargets());
      const fk = this.selB && this.visKey(this.selB);
      if (fk && this.visBy[fk]) keys.add(fk);               // a staged window that is selected is drawn too
      const names = new Set([...keys].map((k) => this.visBy[k] && this.visBy[k].name).filter(Boolean));
      const focus = fk && this.visBy[fk] ? this.visBy[fk].name : null;
      const [i0, i1] = this.cursorRange(), ts = this.vis.times_utc;
      return { mode: this.plotMode, maxAm: this.maxAm, show: (t) => names.has(t.name), focus, limits: this.showLimits, amLimit: this.showAmLimit,
        blocks: this.placed().map((b) => Object.assign({}, b, { color: this.blkColor(b) })), selected: this.selB && this.selB.id,
        xrange: this.val ? this.range() : null, margin: { l: GUT_L, r: GUT_R }, cursorSpan: [ts[i0], ts[i1]],
        cursor: this.cursor, cursorEl: document.getElementById("scursor"),
        onClick: (i) => { this.cursor = i; const t = Date.parse(ts[i]); const b = this.placed().find((x) => Date.parse(x.start_utc) <= t && t < Date.parse(x.end_utc)); if (b) this.select(b, true); else this.moveCursor(); } };
    },
    moveCursor() {
      const el = document.getElementById("schedplot");
      if (this.plotMode !== "sky" && el && el.data && this.vis) Plotly.relayout(el, { shapes: OP.visShapes(this.vis, this.plotOpts()) });
    },
    skySvg() { return this.vis && this.vis.targets && this.plotMode === "sky" ? OP.skySvg(this.vis, this.plotOpts()) : ""; },
    replot() {
      this.$nextTick(() => {
        if (!this.vis || !this.vis.targets) return;
        if (this.cursor == null || this.cursor > this.vis.times_utc.length - 1) this.cursor = this.defaultCursor();
        const el = document.getElementById("schedplot");
        if (!el || this.plotMode === "off" || this.plotMode === "sky") return;
        OP.visPlot(el, this.vis, this.plotOpts());
      });
    },
    placed() { return this.blocks.filter((b) => b.start_utc).sort((a, b) => (a.start_utc < b.start_utc ? -1 : 1)); },
    unplaced() { return this.blocks.filter((b) => !b.start_utc); },
    issues(b) { return (this.val && this.val.blocks[b.id]) || []; },
    hasErr(b) { return this.issues(b).some((i) => i.level === "error"); },
    blkColor(b) { return b.kind === "standard" ? OP.css("--cal") : b.kind === "buffer" ? OP.css("--buf") : b.kind === "calibration" ? OP.css("--ovh") : b.color || OP.css("--sci"); },
    lt(t) { return OP.t(t); },
    // setup changes: the ones that fall before a block, and the ones between the pointings of one target
    switchesBefore(b) { return ((this.val && this.val.switches) || []).filter((s) => s.block_id === b.id && !s.within); },
    switchesIn(b) { return ((this.val && this.val.switches) || []).filter((s) => s.block_id === b.id && s.within); },
    swText(s) { return `${s.from_name} → ${s.to_name}` + (s.minutes ? ` · allow about ${s.minutes} min` : ""); },
    // "3 pointings · needs 1.4 h (85 min)", for a row in a list
    needText(n, needed) { return (n ? `${n} pointing${n === 1 ? "" : "s"}` : "no pointings yet") + (needed ? ` · needs ${(needed / 3600).toFixed(1)} h (${Math.round(needed / 60)} min)` : ""); },
    // the same in full, for the selected window: "needs 1.4 hours (85 minutes) for 3 pointings"
    needFull(n, needed) {
      const pts = `${n} pointing${n === 1 ? "" : "s"}`; if (!n) return "no pointings yet"; if (!needed) return pts;
      const h = (needed / 3600).toFixed(1), m = Math.round(needed / 60);
      return `needs ${h} hour${h === "1.0" ? "" : "s"} (${m} minute${m === 1 ? "" : "s"}) for ${pts}`;
    },
    // a window of its own: another setup than the pointings', or only some of the pointings
    async setWindowSetup(id) { await this.patch({ configuration_id: +id || null }); },
    async togglePointing(id, on) {
      const now = new Set(this.selB.pointings.map((q) => q.id)); if (on) now.add(id); else now.delete(id);
      if (!now.size) { OP.toast("A window needs at least one pointing", "error"); await this.loadNight(); return; }
      await this.patch({ only_pointings: [...now] });
    },
    async anotherWindow() {
      const r = await OP.post(`/api/runs/${OP.runId}/stage`, { target_ids: [this.selB.target_id], schedule_id: this.schedId, again: true });
      await this.loadNight(); if (r[0]) { this.select(this.all.find((b) => b.id === r[0].id)); OP.toast(`Another window for ${r[0].label} is staged: choose its setup and pointings`, "ok"); }
    },
    // what tells two windows of one target apart, for the lists
    ownText(b) { return [b.setup_id ? b.configuration_name : "", (b.other_pointings || []).length ? `${b.pointings.length} of ${b.pointings.length + b.other_pointings.length} pointings` : ""].filter(Boolean).join(" · "); },
    isShort(b) { return this.issues(b).some((i) => i.code === "short"); },
    // ------------------------------------------------ all targets -> staged -> on a night
    tState(t) {
      const bs = this.all.filter((b) => b.target_id === t.id);
      return { staged: bs.filter((b) => !b.night_id), placed: bs.filter((b) => b.night_id && b.start_utc).sort((a, b) => (a.start_utc < b.start_utc ? -1 : 1)) };
    },
    tNeed(t) { const o = this.ov[t.id] || {}; return this.needText(o.n_fields || 0, o.planned_s || 0); },
    // observable window of a target tonight: {start, end} (ISO), null if not observable, undefined if unknown
    upWin(tid) {
      const t = this.visBy[tid]; if (!t) return undefined;
      const iv = t.intervals || []; if (!iv.length) return null;
      return { start: iv[0].start, end: iv[iv.length - 1].end };
    },
    upText(tid) {
      const w = this.upWin(tid);
      return w === undefined ? "" : w === null ? "not observable tonight" : `up ${OP.t(w.start)}–${OP.t(w.end)}`;
    },
    targetList() {
      const q = this.tf.toLowerCase();
      let list = this.targets.filter((t) => !q || (t.name + " " + (t.group || "")).toLowerCase().includes(q));
      if (this.tUpOnly) list = list.filter((t) => this.upWin(t.id));
      if (this.tHideDone) list = list.filter((t) => { const s = this.tState(t); return !s.placed.length && !s.staged.length; });
      const setT = (t) => { const w = this.upWin(t.id); return w ? Date.parse(w.end) : 9e15; };
      const by = { priority: (a, b) => (a.priority || 3) - (b.priority || 3) || setT(a) - setT(b),
                   sets: (a, b) => setT(a) - setT(b) || (a.priority || 3) - (b.priority || 3),
                   name: (a, b) => a.name.localeCompare(b.name) };
      return list.sort(by[this.tsort] || by.priority);
    },
    nUnplanned() { return this.targets.filter((t) => !this.all.some((b) => b.target_id === t.id)).length; },
    async stage(t, again) {
      const r = await OP.post(`/api/runs/${OP.runId}/stage`, { target_ids: [t.id], schedule_id: this.schedId, again: !!again });
      await this.loadNight(); if (r[0]) this.select(this.all.find((b) => b.id === r[0].id));
    },
    async stageAll() {
      const r = await OP.post(`/api/runs/${OP.runId}/stage`, { schedule_id: this.schedId });
      OP.toast(r.length ? `${r.length} target${r.length === 1 ? "" : "s"} staged` : "Every target is already staged or on a night", "ok"); await this.loadNight();
    },
    async unstage(b) { await OP.del(`/api/blocks/${b.id}`); if (this.selB && this.selB.id === b.id) this.selB = null; await this.loadNight(); },
    async clearStaged() {
      if (!(await OP.confirm(`Take all ${this.staged.length} staged targets off the list? They stay in All targets.`, { ok: "Clear staged" }))) return;
      for (const b of this.staged.slice()) await OP.del(`/api/blocks/${b.id}`);
      if (this.selB && !this.selB.night_id) this.selB = null; await this.loadNight();
    },
    // ------------------------------------------------ timeline geometry
    // the time axis: from a little before sunset to a little after sunrise (the usable window with a margin until the night's times are in)
    range() {
      const w = this.val.window, n = this.vis && this.vis.night;
      let a = Date.parse(w.start_utc) - 20 * 60e3, b = Date.parse(w.end_utc) + 20 * 60e3;
      if (n) { a = Math.min(a, Date.parse(n.sunset.utc) - 15 * 60e3); b = Math.max(b, Date.parse(n.sunrise.utc) + 15 * 60e3); }
      return [a, b];
    },
    tx(t) { const [a, b] = this.range(); return (W * (Date.parse(t) - a)) / (b - a); },
    xt(x) { const [a, b] = this.range(); return a + (x / W) * (b - a); },
    // x-ranges (svg units) where the telescope can reach target t during the schedulable night
    reachSegs(t) {
      const out = [], ts = this.vis.times_utc, W0 = Date.parse(this.val.window.start_utc), W1 = Date.parse(this.val.window.end_utc);
      let a = null;
      for (let i = 0; i <= ts.length; i++) {
        const ok = i < ts.length && t.altitude[i] != null && Date.parse(ts[i]) >= W0 && Date.parse(ts[i]) <= W1 &&
          (t.limit_el && t.limit_el[i] != null ? t.altitude[i] >= t.limit_el[i] : t.altitude[i] >= 18);
        if (ok && a === null) a = i;
        if (!ok && a !== null) { out.push([Math.max(this.tx(ts[a]), 0), Math.min(this.tx(ts[i - 1]), W)]); a = null; }
      }
      return out.filter(([x0, x1]) => x1 > x0);
    },
    visKey(b) { return b.target_id ? b.target_id : b.standard_name ? "std:" + b.standard_name.toLowerCase() : null; },
    // rows under the timeline: targets on this night, then the selected or dragged staged one
    shownTargets() {
      const keys = this.placed().map((b) => this.visKey(b));
      for (const b of [this.selB, this.dragStage]) if (b && !b.night_id) keys.push(this.visKey(b));
      return [...new Set(keys.filter((k) => k && this.visBy[k]))];
    },
    get H() { return AM0 + Math.max(this.shownTargets().length, 1) * 18 + 8; },
    svg() {
      if (!this.val) return "";
      const H = this.H;
      const c = (n) => OP.css(n), w = this.val.window, [a, b] = this.range();
      let s = `<rect x="0" y="0" width="${W}" height="${H}" fill="${c("--panel")}"/>`;
      const clampX = (t) => Math.min(Math.max(this.tx(t), 0), W);
      if (this.vis && this.vis.night) {
        // daylight and the twilights in steps, as in the plot below and on the printed plan; clear when it is dark
        for (const [t0, t1, op] of OP.skyBands(this.vis)) { const xa = clampX(t0), xb = clampX(t1); if (xb > xa) s += `<rect x="${xa}" y="0" width="${xb - xa}" height="${H}" fill="${OP.skyColor()}" opacity="${op}"/>`; }
        // the Moon above the horizon: a tint over that part of the night, and a bar along the top that says so
        const m = OP.moonTint(this.vis), pct = Math.round(100 * (this.vis.night.moon_illumination || 0));
        for (const [t0, t1] of OP.moonSpans(this.vis)) {
          const xa = clampX(t0), xb = clampX(t1); if (xb <= xa) continue;
          s += `<g><title>Moon up ${this.lt(t0)}–${this.lt(t1)} · ${pct}% illuminated</title><rect x="${xa}" y="14" width="${xb - xa}" height="${H - 14}" fill="${m.color}" opacity="${m.opacity}"/>
            <rect x="${xa}" y="14" width="${xb - xa}" height="3.5" fill="${m.color}" opacity="0.85"/>
            ${xb - xa > 70 ? `<text x="${xa + 4}" y="${H - 5}" font-size="10.5" fill="${m.color}">☾ Moon up${xb - xa > 150 ? ` until ${this.lt(t1)} · ${pct}%` : ""}</text>` : ""}</g>`;
        }
      } else {
        const x0 = this.tx(w.start_utc), x1 = this.tx(w.end_utc);
        s += `<rect x="0" y="0" width="${x0}" height="${H}" fill="${c("--shade-2")}"/><rect x="${x1}" y="0" width="${W - x1}" height="${H}" fill="${c("--shade-2")}"/>`;
      }
      const h0 = new Date(a); h0.setUTCMinutes(0, 0, 0);
      for (let t = h0.getTime() + 3600e3; t < b; t += 3600e3) {
        const x = (W * (t - a)) / (b - a);
        s += `<line x1="${x}" y1="16" x2="${x}" y2="${H}" stroke="${c("--border")}" stroke-width="0.6"/><text x="${x}" y="11" font-size="10" text-anchor="middle" fill="${c("--muted")}">${this.lt(new Date(t).toISOString()).slice(0, 2)}</text>`;
      }
      // twilight: 6 / 12 (nautical) / 18 (astronomical) degree lines, labelled
      const n = this.vis && this.vis.night;
      if (n) for (const [k, lab, col, dash] of [["sun", "sun", "--text", ""], ["civil", "6°", "--muted", "2 3"], ["nautical", "12°", "--accent", "2 3"], ["astronomical", "18°", "--accent", "6 3"]])
        for (const e of k === "sun" ? [n.sunset, n.sunrise] : n[k] || []) {
          const x = this.tx(e.utc); if (x < 0 || x > W) continue;
          const evening = e === n.sunset;             // "sunset" is written to the left of its line, clear of the 6° label
          s += `<line x1="${x}" y1="14" x2="${x}" y2="${H}" stroke="${c(col)}" stroke-width="1" stroke-dasharray="${dash}" opacity="0.8"/>
            <text x="${evening ? x - 2 : x + 2}" y="24" font-size="9" ${evening ? 'text-anchor="end"' : ""} fill="${c(col)}">${k === "sun" ? (evening ? "sunset" : "sunrise") : lab}</text>`;
        }
      // observable windows of the targets on the night, one row each, on the same time axis
      const shown = this.shownTargets();
      const rowH = 18;
      shown.forEach((id, k) => {
        const t = this.visBy[id], y = AM0 + k * rowH;
        const nm = (t.kind === "standard" ? "★ " : "") + t.name;
        s += `<text x="-6" y="${y + rowH * 0.72}" font-size="13" text-anchor="end" fill="${c("--muted")}"><title>${OP.esc(nm)}</title>${OP.esc(nm.length > 11 ? nm.slice(0, 10) + "…" : nm)}</text>`;
        const col = OP.color(t.color, c("--sci"));
        // light: the telescope can reach it (above the pointing limit) but airmass is above your limit
        for (const [xa, xb] of this.reachSegs(t)) s += `<rect x="${xa + 0.5}" y="${y + 2.5}" width="${Math.max(xb - xa - 1, 1)}" height="${rowH - 6}" rx="3" fill="${col}" fill-opacity="0.18" stroke="${col}" stroke-opacity="0.85" stroke-width="1" stroke-dasharray="3 2"/>`;
        // strong: within your airmass limit
        for (const iv of t.intervals || []) {
          const xa = Math.max(this.tx(iv.start), 0), xb = Math.min(this.tx(iv.end), W);
          if (xb > xa) s += `<rect x="${xa}" y="${y + 2}" width="${xb - xa}" height="${rowH - 5}" rx="3" fill="${col}" opacity="0.5"/>`;
        }
      });
      // setup changes between blocks: a tick at the boundary
      for (const sw of (this.val.switches || []).filter((q) => !q.within && q.at_utc)) {
        const x = this.tx(sw.at_utc);
        s += `<g><title>Setup change: ${OP.esc(this.swText(sw))}</title><path d="M${x - 5} ${Y0 - 9} L${x + 5} ${Y0 - 9} L${x} ${Y0 - 1} Z" fill="${c("--warn")}"/></g>`;
      }
      // time cursor (shared with the plot / sky view below)
      if (this.plotMode !== "off" && this.cursor != null && this.vis && this.vis.times_utc[this.cursor]) {
        const x = this.tx(this.vis.times_utc[this.cursor]);
        if (x >= 0 && x <= W) s += `<line x1="${x}" y1="14" x2="${x}" y2="${H}" stroke="${c("--text")}" stroke-width="1" stroke-dasharray="1 2" opacity="0.7"/>`;
      }
      // blocks: drag the body to move, an edge to change the length
      // the selected block is drawn last, so it is on top where blocks overlap and both of its edges can be grabbed
      const selId = this.selB && this.selB.id;
      for (const bl of this.placed().sort((x, y) => (x.id === selId) - (y.id === selId))) {
        const bx = this.tx(bl.start_utc), bw = Math.max(this.tx(bl.end_utc) - bx, 2), sel = this.selB && this.selB.id === bl.id;
        const err = this.hasErr(bl), warn = !err && this.issues(bl).length;
        s += `<g class="blk" data-bid="${bl.id}"><rect data-bid="${bl.id}" x="${bx + 0.5}" y="${Y0}" width="${bw - 1}" height="${BH}" rx="5" fill="${OP.color(this.blkColor(bl), c("--sci"))}" opacity="${bl.kind === "buffer" ? 0.5 : 0.9}"
          stroke="${err ? c("--err") : sel ? "#fff" : warn ? c("--warn") : "none"}" stroke-width="${err || sel ? 2 : 1.2}"/>`;
        if (bw > 34) s += `<text x="${bx + bw / 2}" y="${Y0 + 19}" font-size="11" text-anchor="middle" fill="#fff" font-weight="600">${OP.esc(bl.label.length * 6 > bw ? bl.label.slice(0, Math.max(3, Math.floor(bw / 6.5))) + "…" : bl.label)}</text>
          <text x="${bx + bw / 2}" y="${Y0 + 34}" font-size="10" text-anchor="middle" fill="#fff" opacity="0.85">${bw > 80 ? `${this.lt(bl.start_utc)}–${this.lt(bl.end_utc)} · ` : ""}${OP.fmtDur(bl.duration_s)}${bl.locked ? " 🔒" : ""}</text>`;
        if (!bl.locked && bw > 2.5 * EDGE) {
          const grip = (gx) => (sel ? `<line x1="${gx}" y1="${Y0 + 14}" x2="${gx}" y2="${Y0 + BH - 14}" stroke="#fff" stroke-width="2" stroke-linecap="round" opacity="0.9" pointer-events="none"/>` : "");
          s += `<rect class="edge" data-bid="${bl.id}" data-edge="l" x="${bx}" y="${Y0}" width="${EDGE}" height="${BH}" fill="transparent"/>${grip(bx + 4.5)}
            <rect class="edge" data-bid="${bl.id}" data-edge="r" x="${bx + bw - EDGE}" y="${Y0}" width="${EDGE}" height="${BH}" fill="transparent"/>${grip(bx + bw - 4.5)}`;
        }
        s += `</g>`;
      }
      // where a staged target being dragged would start
      if (this.dragStage && this.dropX != null) {
        const t0 = this.snap(this.xt(this.dropX), 5), xa = this.tx(iso(t0)), xb = this.tx(iso(t0 + this.dragStage.duration_s * 1e3));
        s += `<rect x="${xa}" y="${Y0}" width="${Math.max(xb - xa, 2)}" height="${BH}" rx="5" fill="${OP.color(this.blkColor(this.dragStage), c("--sci"))}" opacity="0.35" stroke="#fff" stroke-dasharray="4 3" pointer-events="none"/>
          <text x="${xa + 4}" y="${Y0 - 4}" font-size="10" fill="${c("--text")}" pointer-events="none">${this.lt(iso(t0))}</text>`;
      }
      return s;
    },
    // ------------------------------------------------ dragging on the timeline: move, or pull an edge
    svgX(e) { const r = this.$refs.svg.getBoundingClientRect(); return ((e.clientX - r.left) / r.width) * W; },
    snap(ms, min) { const k = min * 60e3; return Math.round(ms / k) * k; },
    dragStartFromEvent(e) {
      const bid = e.target.getAttribute && e.target.getAttribute("data-bid"); if (!bid) return;
      const b = this.blocks.find((x) => x.id === +bid); this.select(b);
      if (b.locked) { OP.toast(`${b.label} is locked`); return; }
      this.drag = { b, edge: e.target.getAttribute("data-edge") || null, x0: this.svgX(e), t0: Date.parse(b.start_utc), t1: Date.parse(b.end_utc), moved: false };
    },
    dragMove(e) {
      const d = this.drag; if (!d) return;
      const [a, b] = this.range(), dt = ((this.svgX(e) - d.x0) / W) * (b - a), min = e.shiftKey ? 1 : 5;
      let t0 = d.t0, t1 = d.t1;
      if (d.edge === "l") t0 = Math.min(this.snap(d.t0 + dt, min), d.t1 - 5 * 60e3);
      else if (d.edge === "r") t1 = Math.max(this.snap(d.t1 + dt, min), d.t0 + 5 * 60e3);
      else { t0 = this.snap(d.t0 + dt, min); t1 = t0 + (d.t1 - d.t0); }
      if (t0 === Date.parse(d.b.start_utc) && t1 === Date.parse(d.b.end_utc)) return;
      d.moved = true; d.b.start_utc = iso(t0); d.b.end_utc = iso(t1); d.b.duration_s = (t1 - t0) / 1e3;
    },
    async dragEnd() {
      const d = this.drag; this.drag = null; if (!d || !d.moved) return;
      await this.patch(d.edge ? { start_utc: d.b.start_utc, duration_s: d.b.duration_s } : { start_utc: d.b.start_utc }, d.b);
    },
    // a staged target dragged from the list onto the timeline starts where it is dropped
    stageDragStart(e, b) {
      e.dataTransfer.effectAllowed = "move"; try { e.dataTransfer.setData("text/plain", b.label); } catch (x) { /* some browsers refuse */ }
      setTimeout(() => { this.dragStage = b; }, 0);            // after the drag has started: changing the page inside dragstart can cancel it
    },
    stageDragEnd() { this.dragStage = null; this.dropX = null; },
    stageDragOver(e) { if (!this.dragStage) return; e.preventDefault(); this.dropX = this.svgX(e); },
    async stageDrop(e) {
      const b = this.dragStage; if (!b) return; e.preventDefault();
      const t0 = this.snap(this.xt(this.svgX(e)), 5); this.stageDragEnd();
      await OP.post(`/api/runs/${OP.runId}/blocks/${b.id}/schedule`, { night_id: this.tab, start_utc: iso(t0) });
      this.selB = b; await this.loadNight();
    },
    key(e) {
      if (e.key === "Escape" && this.selB && !this.stdModal && !document.querySelector(".op-dialog, dialog[open]")) { this.deselect(); return; }
      const tag = e.target.tagName; if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || !this.selB || !this.selB.start_utc || this.selB.locked || this.selB.night_id !== this.tab) return;
      if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
      e.preventDefault(); const k = (e.shiftKey ? 1 : 5) * 60e3 * (e.key === "ArrowLeft" ? -1 : 1);
      if (e.altKey) this.patch({ duration_s: Math.max(300, this.selB.duration_s + k / 1e3) });      // Alt: longer / shorter
      else this.patch({ start_utc: iso(Date.parse(this.selB.start_utc) + k) });
    },
    // ------------------------------------------------ actions
    // Text being typed into the selected block (notes, label).  It is held with the block it belongs to and saved when
    // the box is left or another block is picked: pressing on the timeline selects the other block before the box
    // reports its change, so saving "the selected block" then would lose the text.
    draft(field, text) { this.typed = { id: this.selB.id, field, text, was: this.selB[field] || "" }; },
    async flush() {
      const d = this.typed; this.typed = null;
      if (!d || d.text === d.was) return;
      await OP.patch(`/api/blocks/${d.id}`, { [d.field]: d.text });
      await this.loadNight();
    },
    select(b, keepCursor) {
      this.flush();
      this.selB = b;
      if (!keepCursor && b && b.start_utc && this.vis) this.cursor = this.defaultCursor();
      this.replot();
    },
    deselect() { this.flush(); this.selB = null; this.replot(); },
    async patch(fields, b = this.selB) {
      await OP.patch(`/api/blocks/${b.id}`, Object.assign({ revision: b.revision }, fields));
      await this.loadNight();
    },
    // a clock time typed in the selected zone, as the instant nearest to `near` (so the date never has to be typed)
    clockNear(text, near) {
      const m = /^\s*(\d{1,2})[:.h]?(\d{2})?\s*$/.exec(text || ""); if (!m || +m[1] > 23 || +(m[2] || 0) > 59) return null;
      const [h0, m0] = OP.t(near).split(":").map(Number);
      let d = (+m[1] * 60 + +(m[2] || 0)) - (h0 * 60 + m0);
      if (d > 720) d -= 1440; if (d <= -720) d += 1440;
      return Date.parse(near) + d * 60e3;
    },
    async setStart(text) {
      const t = this.clockNear(text, this.selB.start_utc); if (t == null) return OP.toast("Type a time as HH:MM", "error");
      await this.patch({ start_utc: iso(t) });
    },
    async setEnd(text) {
      const t = this.clockNear(text, this.selB.end_utc); if (t == null) return OP.toast("Type a time as HH:MM", "error");
      const s0 = Date.parse(this.selB.start_utc); if (t <= s0) return OP.toast("The end has to be after the start", "error");
      await this.patch({ duration_s: (t - s0) / 1e3 });
    },
    async setLength(min) { if (!(min >= 1)) return; await this.patch({ duration_s: min * 60 }); },
    async fitToNeed() { await this.patch({ duration_from_recipe: true }); },
    async append(b) { if (!b) return; await OP.post(`/api/runs/${OP.runId}/blocks/${b.id}/schedule`, { night_id: this.tab }); this.selB = b; await this.loadNight(); },
    async toStaged(b) { await OP.post(`/api/runs/${OP.runId}/blocks/${b.id}/schedule`, { night_id: null }); await this.loadNight(); },
    async removeBlock(b) { if (!(await OP.confirm(`Remove ${b.label} from this night?` + (b.target_id ? " The target stays in All targets." : ""), { ok: "Remove", danger: true }))) return; await OP.del(`/api/blocks/${b.id}`); this.selB = null; await this.loadNight(); },
    async pack(order) { await OP.post(`/api/runs/${OP.runId}/nights/${this.tab}/pack`, { order: order || this.placed().map((b) => b.id).concat(this.unplaced().map((b) => b.id)), schedule_id: this.schedId }); await this.loadNight(); },
    async moveSel(d) {
      const ps = this.placed(), i = ps.findIndex((b) => b.id === this.selB.id); const j = i + d; if (i < 0 || j < 0 || j >= ps.length) return;
      const ids = ps.map((b) => b.id); [ids[i], ids[j]] = [ids[j], ids[i]]; await this.pack(ids);
    },
    async dropAt(j) { const ps = this.placed().map((b) => b.id); const i = this.dragIdx; if (i == null || i === j) return; const [m] = ps.splice(i, 1); ps.splice(j, 0, m); this.dragIdx = null; await this.pack(ps); },
    async addSimple(kind) { const b = await OP.post(`/api/runs/${OP.runId}/blocks`, { kind, label: kind === "buffer" ? "Buffer" : "Calibration", night_id: this.tab, duration_s: kind === "buffer" ? 1800 : 1200, schedule_id: this.schedId }); await this.append(b); },
    async addStdOpen() {
      const cfgId = (this.placed().find((b) => b.kind === "science") || {}).effective_configuration_id;
      const cfg = this.configs.find((c) => c.id === cfgId) || this.configs.find((c) => c.is_default) || this.configs[0];
      this.stdCfgName = cfg.name; this.stdCfg = cfg; this.stdModal = true; this.stdList = [];
      // default: the end of the night that has no standard yet
      const hasFirst = this.placed().length && this.placed()[0].kind === "standard", hasLast = this.placed().length && this.placed().slice(-1)[0].kind === "standard";
      this.stdPhase = hasFirst && !hasLast ? "end" : "start";
      await this.loadStdList();
    },
    async setStdCfg(id) { this.stdCfg = this.configs.find((c) => c.id === +id) || this.stdCfg; this.stdCfgName = this.stdCfg.name; await this.loadStdList(); },
    look(s) { OP.stdLook(s.name, this.stdBands, s, { night_id: this.tab }); },
    async loadStdList() {
      const date = run.nights.find((n) => n.id === this.tab).date;
      const r = await OP.post("/api/standards/recommend", { params: this.stdCfg.params, date, max_airmass: 1.8, limit: 25, phase: this.stdPhase });
      this.stdList = r.standards; this.stdBands = r.bands;
    },
    amText(a) { return a == null ? "down" : a.toFixed(2); },
    amClass(a) { return a == null ? "faint" : a <= 1.3 ? "ok" : a <= 1.8 ? "warn" : "faint"; },
    async addStd(name, where) {
      const b = await OP.post(`/api/runs/${OP.runId}/blocks`, { kind: "standard", standard_name: name, night_id: this.tab, configuration_id: this.stdCfg.id, schedule_id: this.schedId });
      const ps = this.placed(), ids = ps.map((x) => x.id);
      if (where === "start") ids.unshift(b.id);
      else if (where === "middle") {      // before the first block that starts after the middle of the night
        const mid = (Date.parse(this.val.window.start_utc) + Date.parse(this.val.window.end_utc)) / 2;
        const k = ps.findIndex((x) => Date.parse(x.start_utc) >= mid); ids.splice(k < 0 ? ids.length : k, 0, b.id);
      } else ids.push(b.id);
      this.stdModal = false; await this.pack(ids);
    },
    async branch() { const label = await OP.prompt("Name for the copy (e.g. bad weather plan)", "copy of " + ((this.sched.versions || []).find((v) => v.id === this.schedId) || {}).label); if (!label) return; const r = await OP.post(`/api/schedules/${this.schedId}/branch`, { label }); this.sched = await OP.get(`/api/runs/${OP.runId}/schedule`); this.schedId = r.id; await this.loadAll(); },
    async promote() { await OP.post(`/api/schedules/${this.schedId}/promote`); this.sched = await OP.get(`/api/runs/${OP.runId}/schedule?schedule_id=${this.schedId}`); OP.toast("This plan is now used for exports and Tonight", "ok"); await this.loadAll(); },
    async dropScenario() {
      if (!(await OP.confirm("Delete this plan copy and its blocks?", { ok: "Delete", danger: true }))) return;
      await OP.del(`/api/schedules/${this.schedId}`); this.sched = await OP.get(`/api/runs/${OP.runId}/schedule`); this.schedId = this.sched.id; await this.loadAll();
    },
    // all nights: per target, the windows it has on each night against what its pointings need
    async loadMulti() {
      this.all = await OP.get(`/api/runs/${OP.runId}/blocks?schedule_id=${this.schedId}`);
      this.staged = this.all.filter((b) => !b.night_id);
      this.multi = this.targets.map((t) => {
        const per = run.nights.map((n) => this.all.filter((b) => b.target_id === t.id && b.night_id === n.id && b.start_utc).reduce((a, b) => a + b.duration_s, 0));
        const o = this.ov[t.id] || {};
        return { id: t.id, name: t.name, color: t.color, n: o.n_fields || 0, needed: o.planned_s || null, per, total: per.reduce((a, b) => a + b, 0), staged: this.staged.some((b) => b.target_id === t.id) };
      }).filter((r) => r.total || r.staged).sort((a, b) => a.name.localeCompare(b.name));
    },
  };
}
