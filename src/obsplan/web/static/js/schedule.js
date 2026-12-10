function schedPage() {
  const run = OP.run, qp = new URLSearchParams(location.search);
  const W = 1000, Y0 = 28, BH = 46, AM0 = 92;
  // left / right gutters (px) shared by the timeline and the plot under it, so their time axes line up
  const GUT_L = 84, GUT_R = 56;
  return {
    GUT_L, GUT_R,
    run, W, tab: +qp.get("night") || OP.ctx().night_id || (run.nights[0] && run.nights[0].id), sched: {}, schedId: null,
    blocks: [], queue: [], val: null, vis: null, selB: null, qf: "", qsort: "priority", qUpOnly: false, plotMode: OP.pref("schedPlot", "airmass"), showLimits: OP.pref("schedLimits", true), showAmLimit: OP.pref("schedAmLimit", true), cursor: null,
    configs: [], recipes: [], multi: [],
    drag: null, dragIdx: null, stdModal: false, stdPhase: "start", stdBands: {}, stdList: [], stdCfgName: "", tzs: "HST", maxAm: run.constraints.max_airmass || 2,
    async init() {
      this.$watch("$store.time", () => { this.blocks = this.blocks.slice(); this.replot(); });
      window.addEventListener("resize", () => this.replot());
      this.sched = await OP.get(`/api/runs/${OP.runId}/schedule`); this.schedId = this.sched.id;
      [this.configs, this.recipes] = await Promise.all([OP.get(`/api/runs/${OP.runId}/configurations`), OP.get(`/api/runs/${OP.runId}/recipes`)]);
      if (this.tab) await this.loadAll();
      const bid = +qp.get("block"); const b = bid && (this.blocks.find((x) => x.id === bid) || this.queue.find((x) => x.id === bid)); if (b) this.select(b);
      this.$watch("tab", (t) => { if (typeof t === "number") Alpine.store("ctx").set({ night_id: t }); });
      document.addEventListener("op-ctx", (e) => { if (e.detail.night_id && e.detail.night_id !== this.tab) { this.tab = e.detail.night_id; this.loadNight(); } });
    },
    isActive() { const v = (this.sched.versions || []).find((s) => s.id === this.schedId); return v && v.active; },
    nightIdx() { return run.nights.findIndex((n) => n.id === this.tab); },
    async loadAll() { await this.loadNight(); },
    async loadNight() {
      if (this.tab === "multi" || !this.tab) return;
      const all = await OP.get(`/api/runs/${OP.runId}/blocks?schedule_id=${this.schedId}`);
      this.blocks = all.filter((b) => b.night_id === this.tab);
      this.queue = all.filter((b) => !b.night_id);
      this.val = await OP.get(`/api/runs/${OP.runId}/nights/${this.tab}/validate?schedule_id=${this.schedId}`);
      if (this.selB) this.selB = this.blocks.find((b) => b.id === this.selB.id) || this.queue.find((b) => b.id === this.selB.id) || null;
      const tids = [...new Set(this.blocks.concat(this.queue).map((b) => b.target_id).filter(Boolean))];
      this.vis = tids.length ? await OP.post(`/api/runs/${OP.runId}/visibility`, { night_id: this.tab, target_ids: tids, kinds: ["science", "standard", "sky"], step_min: 10, max_airmass: this.maxAm }) : null;
      this.visBy = {};
      for (const t of (this.vis && this.vis.targets) || []) { if (t.id != null) this.visBy[t.id] = t; this.visBy["std:" + t.name.toLowerCase()] = t; }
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
    cursorAt(iso) {
      const ts = (this.vis && this.vis.times_utc) || []; if (!ts.length) return null;
      const t = Date.parse(iso); let best = 0;
      ts.forEach((u, i) => { if (Math.abs(Date.parse(u) - t) < Math.abs(Date.parse(ts[best]) - t)) best = i; });
      const [i0, i1] = this.cursorRange(); return Math.min(Math.max(best, i0), i1);
    },
    defaultCursor() {
      if (this.selB && this.selB.start_utc) return this.cursorAt(new Date((Date.parse(this.selB.start_utc) + Date.parse(this.selB.end_utc)) / 2).toISOString());
      const now = Date.now(), [a, b] = this.val ? this.range() : [0, 0];
      if (now > a && now < b) return this.cursorAt(new Date(now).toISOString());
      const p = this.placed(); if (p.length) return this.cursorAt(p[0].start_utc);
      return this.vis && this.vis.night ? this.cursorAt(this.vis.night.midnight.utc) : null;
    },
    cursorLabel() {
      const ts = this.vis && this.vis.times_utc; if (!ts || this.cursor == null || !ts[this.cursor]) return "";
      const iso = ts[this.cursor];
      const other = OP.timeState().mode === "site" ? OP.t(iso, { zone: "UTC", label: true }) : OP.t(iso, { zone: OP.siteZone, label: true });
      return `${OP.t(iso, { label: true })} · ${other} · LST ${OP.fmtHours(OP.lst(new Date(iso), OP.siteLon)).slice(0, 5)}`;
    },
    plotOpts() {
      const keys = new Set(this.shownTargets());
      if (this.selB && !this.selB.night_id && this.visKey(this.selB)) keys.add(this.visKey(this.selB));
      const names = new Set([...keys].map((k) => this.visBy[k] && this.visBy[k].name).filter(Boolean));
      const fk = this.selB && this.visKey(this.selB), focus = fk && this.visBy[fk] ? this.visBy[fk].name : null;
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
    // observable window of a queued block's target tonight: {start, end} (ISO) or null if not observable
    qWin(b) {
      const t = this.visBy && this.visBy[b.target_id]; if (!t) return undefined;
      const iv = t.intervals || []; if (!iv.length) return null;
      return { start: iv[0].start, end: iv[iv.length - 1].end };
    },
    qWinText(b) {
      const w = this.qWin(b);
      if (w === undefined) return b.kind === "science" ? "" : b.kind;
      if (w === null) return "not observable tonight";
      return `observable ${OP.t(w.start)}–${OP.t(w.end)}`;
    },
    queueList() {
      const q = this.qf.toLowerCase();
      let list = this.queue.filter((b) => !q || (b.label + " " + (b.target_name || "")).toLowerCase().includes(q));
      if (this.qUpOnly) list = list.filter((b) => this.qWin(b));
      const setT = (b) => { const w = this.qWin(b); return w ? Date.parse(w.end) : 9e15; };
      const by = { priority: (a, b) => (a.priority || 3) - (b.priority || 3) || setT(a) - setT(b),
                   sets: (a, b) => setT(a) - setT(b) || (a.priority || 3) - (b.priority || 3),
                   name: (a, b) => (a.label > b.label ? 1 : -1) };
      return list.sort(by[this.qsort] || by.priority);
    },
    issues(b) { return (this.val && this.val.blocks[b.id]) || []; },
    hasErr(b) { return this.issues(b).some((i) => i.level === "error"); },
    blkColor(b) { return b.kind === "standard" ? OP.css("--cal") : b.kind === "buffer" ? OP.css("--buf") : b.kind === "calibration" ? OP.css("--ovh") : b.color || OP.css("--sci"); },
    lt(iso) { return OP.t(iso); },
    // ------------------------------------------------ timeline geometry
    range() { const w = this.val.window, a = Date.parse(w.start_utc) - 20 * 60e3, b = Date.parse(w.end_utc) + 20 * 60e3; return [a, b]; },
    tx(iso) { const [a, b] = this.range(); return (W * (Date.parse(iso) - a)) / (b - a); },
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
    shownTargets() { return [...new Set(this.placed().map((b) => this.visKey(b)).filter((k) => k && this.visBy && this.visBy[k]))]; },
    get H() { return AM0 + Math.max(this.shownTargets().length, 1) * 18 + 8; },
    svg() {
      if (!this.val) return "";
      const H = this.H;
      const c = (n) => OP.css(n), w = this.val.window, [a, b] = this.range();
      let s = `<rect x="0" y="0" width="${W}" height="${H}" fill="${c("--panel")}"/>`;
      const x0 = this.tx(w.start_utc), x1 = this.tx(w.end_utc);
      s += `<rect x="0" y="0" width="${x0}" height="${H}" fill="${c("--shade-2")}"/><rect x="${x1}" y="0" width="${W - x1}" height="${H}" fill="${c("--shade-2")}"/>`;
      const h0 = new Date(a); h0.setUTCMinutes(0, 0, 0);
      for (let t = h0.getTime() + 3600e3; t < b; t += 3600e3) {
        const x = (W * (t - a)) / (b - a);
        s += `<line x1="${x}" y1="16" x2="${x}" y2="${H}" stroke="${c("--border")}" stroke-width="0.6"/><text x="${x}" y="11" font-size="10" text-anchor="middle" fill="${c("--muted")}">${this.lt(new Date(t).toISOString()).slice(0, 2)}</text>`;
      }
      // twilight: 6 / 12 (nautical) / 18 (astronomical) degree lines, labelled
      const n = this.vis && this.vis.night;
      if (n) for (const [k, lab, col, dash] of [["civil", "6°", "--muted", "2 3"], ["nautical", "12°", "--accent", "2 3"], ["astronomical", "18°", "--accent", "6 3"]])
        for (const e of n[k] || []) {
          const x = this.tx(e.utc); if (x < 0 || x > W) continue;
          s += `<line x1="${x}" y1="14" x2="${x}" y2="${H}" stroke="${c(col)}" stroke-width="1" stroke-dasharray="${dash}" opacity="0.8"/>
            <text x="${x + 2}" y="24" font-size="9" fill="${c(col)}">${lab}</text>`;
        }
      // observable windows of the scheduled targets, one row each, on the same time axis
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
      // time cursor (shared with the plot / sky view below)
      if (this.plotMode !== "off" && this.cursor != null && this.vis && this.vis.times_utc[this.cursor]) {
        const x = this.tx(this.vis.times_utc[this.cursor]);
        if (x >= 0 && x <= W) s += `<line x1="${x}" y1="14" x2="${x}" y2="${H}" stroke="${c("--text")}" stroke-width="1" stroke-dasharray="1 2" opacity="0.7"/>`;
      }
      // blocks
      for (const bl of this.placed()) {
        const bx = this.tx(bl.start_utc), bw = Math.max(this.tx(bl.end_utc) - bx, 2), sel = this.selB && this.selB.id === bl.id;
        const err = this.hasErr(bl), warn = !err && this.issues(bl).length;
        s += `<g class="blk" data-bid="${bl.id}"><rect data-bid="${bl.id}" x="${bx + 0.5}" y="${Y0}" width="${bw - 1}" height="${BH}" rx="5" fill="${OP.color(this.blkColor(bl), c("--sci"))}" opacity="${bl.kind === "buffer" ? 0.5 : 0.9}"
          stroke="${err ? c("--err") : sel ? "#fff" : warn ? c("--warn") : "none"}" stroke-width="${err || sel ? 2 : 1.2}"/>`;
        if (bw > 34) s += `<text x="${bx + bw / 2}" y="${Y0 + 19}" font-size="11" text-anchor="middle" fill="#fff" font-weight="600">${OP.esc(bl.label.length * 6 > bw ? bl.label.slice(0, Math.max(3, Math.floor(bw / 6.5))) + "…" : bl.label)}</text>
          <text x="${bx + bw / 2}" y="${Y0 + 34}" font-size="10" text-anchor="middle" fill="#fff" opacity="0.85">${OP.fmtDur(bl.duration_s)}${bl.locked ? " 🔒" : ""}</text>`;
        s += `</g>`;
      }
      return s;
    },
    // ------------------------------------------------ dragging on the timeline
    svgX(e) { const r = this.$refs.svg.getBoundingClientRect(); return ((e.clientX - r.left) / r.width) * W; },
    dragStartFromEvent(e) {
      const bid = e.target.getAttribute && e.target.getAttribute("data-bid"); if (!bid) return;
      const b = this.blocks.find((x) => x.id === +bid); this.select(b);
      if (b.locked) { OP.toast(`${b.label} is locked`); return; }
      this.drag = { b, x0: this.svgX(e), t0: Date.parse(b.start_utc), moved: false };
    },
    dragMove(e) {
      const d = this.drag; if (!d) return;
      const dx = this.svgX(e) - d.x0, [a, b] = this.range(); let t = d.t0 + (dx / W) * (b - a);
      const snap = (e.shiftKey ? 5 : 1) * 60e3; t = Math.round(t / snap) * snap;
      d.moved = true; d.b.start_utc = new Date(t).toISOString().slice(0, 19) + "Z"; d.b.end_utc = new Date(t + d.b.duration_s * 1e3).toISOString().slice(0, 19) + "Z";
    },
    async dragEnd() { const d = this.drag; this.drag = null; if (d && d.moved) await this.patch({ start_utc: d.b.start_utc }, d.b); },
    key(e) {
      if (e.key === "Escape" && this.selB && !this.stdModal && !document.querySelector(".op-dialog, dialog[open]")) { this.deselect(); return; }
      const tag = e.target.tagName; if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || !this.selB || !this.selB.start_utc || this.selB.locked) return;
      if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
      e.preventDefault(); const k = (e.shiftKey ? 10 : 1) * 60e3 * (e.key === "ArrowLeft" ? -1 : 1);
      const t = Date.parse(this.selB.start_utc) + k; this.patch({ start_utc: new Date(t).toISOString().slice(0, 19) + "Z" });
    },
    // ------------------------------------------------ actions
    select(b, keepCursor) {
      this.selB = b;
      if (!keepCursor && b && b.start_utc && this.vis) this.cursor = this.defaultCursor();
      this.replot();
    },
    deselect() { this.selB = null; this.replot(); },
    async patch(fields, b = this.selB) {
      try { await OP.patch(`/api/blocks/${b.id}`, Object.assign({ revision: b.revision }, fields)); }
      catch (e) { if (e.status === 422 && /confirm_resize/.test(e.message) && (await OP.confirm("This overrides the duration from the exposure preset. Continue?"))) await OP.patch(`/api/blocks/${b.id}`, Object.assign({ revision: b.revision, confirm_resize: true }, fields)); }
      await this.loadNight();
    },
    async resize(sec) { await this.patch({ duration_s: sec }); },
    async append(b) { if (!b) return; await OP.post(`/api/runs/${OP.runId}/blocks/${b.id}/schedule`, { night_id: this.tab }); this.selB = b; await this.loadNight(); },
    async toQueue(b) { await OP.post(`/api/runs/${OP.runId}/blocks/${b.id}/schedule`, { night_id: null }); await this.loadNight(); },
    async removeBlock(b) { if (!(await OP.confirm(`Remove ${b.label} from the plan?`, { ok: "Remove", danger: true }))) return; await OP.del(`/api/blocks/${b.id}`); this.selB = null; await this.loadNight(); },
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
    async queueAll() { const r = await OP.post(`/api/runs/${OP.runId}/queue`, {}); OP.toast(`${r.length} block(s) queued`, "ok"); await this.loadNight(); },
    async branch() { const label = await OP.prompt("Name for the copy (e.g. bad weather plan)", "copy of " + ((this.sched.versions || []).find((v) => v.id === this.schedId) || {}).label); if (!label) return; const r = await OP.post(`/api/schedules/${this.schedId}/branch`, { label }); this.sched = await OP.get(`/api/runs/${OP.runId}/schedule`); this.schedId = r.id; await this.loadAll(); },
    async promote() { await OP.post(`/api/schedules/${this.schedId}/promote`); this.sched = await OP.get(`/api/runs/${OP.runId}/schedule?schedule_id=${this.schedId}`); OP.toast("This plan is now used for exports and Tonight", "ok"); await this.loadAll(); },
    async dropScenario() {
      if (!(await OP.confirm("Delete this plan copy and its blocks?", { ok: "Delete", danger: true }))) return;
      await OP.del(`/api/schedules/${this.schedId}`); this.sched = await OP.get(`/api/runs/${OP.runId}/schedule`); this.schedId = this.sched.id; await this.loadAll();
    },
    async loadMulti() {
      const [all, tg, ov] = await Promise.all([OP.get(`/api/runs/${OP.runId}/blocks?schedule_id=${this.schedId}`), OP.get(`/api/runs/${OP.runId}/targets`),
        OP.get(`/api/runs/${OP.runId}/targets/overview?vis=0`)]);
      this.multi = tg.filter((t) => t.kind === "science").map((t) => {
        const per = run.nights.map((n) => all.filter((b) => b.target_id === t.id && b.night_id === n.id && b.kind === "science").reduce((a, b) => a + (b.estimate ? Math.max(b.estimate.integration.blue_s, b.estimate.integration.red_s) : 0), 0));
        return { name: t.name, planned: (ov.targets[t.id] || {}).integration_s || null, per, total: per.reduce((a, b) => a + b, 0) };
      }).filter((r) => r.total || r.planned);
    },
  };
}
