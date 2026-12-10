function configPage() {
  return {
    run: OP.run, defn: { slicers: {}, blue_gratings: {}, red_gratings: {}, geometry: {}, binning: [] }, configs: [], targets: [],
    cur: null, draft: null, p: {}, dirty: false, cov: null,
    get tab() { const t = Alpine.store("inst").tab; return t === "configs" ? "edit" : t; }, z: 0.004, dv: 300, zTarget: "",
    allLines: [], lineSel: [], cmp: [], std: [], stdNight: (OP.run.nights[0] || {}).date || "", stdAm: 1.6, stdAll: false, stdPick: null, stdPhase: "", stdLookHtml: "",
    async init() {
      this.$watch("$store.inst.tab", (t) => { if (t === "compare") this.compare(); if (t === "standards") this.loadStd(); if (t === "configs") this.$nextTick(() => this.plot()); });
      this.defn = await OP.instrument("kcwi");
      const [cfgs, tg, lines] = await Promise.all([OP.get(`/api/runs/${OP.runId}/configurations`), OP.get(`/api/runs/${OP.runId}/targets`), OP.get("/api/lines")]);
      this.configs = cfgs; this.targets = tg; this.allLines = lines.lines.filter((l) => l.wave > 3000);
      this.lineSel = lines.default.slice();
      const withZ = tg.find((t) => t.redshift);
      if (withZ) { this.z = +withZ.redshift.toFixed(5); this.zTarget = String(withZ.id); }
      const want = +new URLSearchParams(location.search).get("config");
      const ctxT = OP.ctx().target_id && tg.find((t) => t.id === OP.ctx().target_id && t.redshift);
      if (ctxT) { this.z = +ctxT.redshift.toFixed(5); this.zTarget = String(ctxT.id); }
      this.pick(cfgs.find((c) => c.id === want) || cfgs.find((c) => c.is_default) || cfgs[0]);
      if (this.tab === "compare") this.compare(); if (this.tab === "standards") this.loadStd();
    },
    async pick(c) {
      if (!c) return;
      if (this.dirty && !(await OP.confirm("Discard unsaved changes to this setup?", { ok: "Discard", danger: true }))) return;
      this.cur = c; this.draft = JSON.parse(JSON.stringify(c)); this.p = this.draft.params; this.dirty = false;
      this.p.blue_grating = this.p.blue_grating || ""; this.p.red_grating = this.p.red_grating || "";
      this.refresh(); if (this.tab === "standards") this.loadStd();
    },
    params() { const q = Object.assign({}, this.p); if (!q.blue_grating) { q.blue_grating = null; q.blue_cwave = null; } if (!q.red_grating) { q.red_grating = null; q.red_cwave = null; } return q; },
    useTarget() { const t = this.targets.find((x) => x.id === +this.zTarget); if (t && t.redshift != null) { this.z = +t.redshift.toFixed(5); this.refresh(); } },
    refresh: OP.debounce(async function () {
      if (this.p.blue_grating && !this.p.blue_cwave) { const g = this.defn.blue_gratings[this.p.blue_grating]; this.p.blue_cwave = Math.round((g.total_range[0] + g.total_range[1]) / 20) * 10; }
      if (this.p.red_grating && !this.p.red_cwave) { const g = this.defn.red_gratings[this.p.red_grating]; this.p.red_cwave = g.examples[0][0]; }
      this.cov = await OP.post("/api/configurations/coverage", { params: this.params(), z: this.z, lines: this.lineSel, dv_kms: this.dv });
      this.plot();
    }, 120),
    plot() {
      const el = document.getElementById("specplot"); if (!el || !this.cov) return;
      const sh = [], ann = [], c = this.cov;
      const col = { blue: "rgba(91,139,208,0.35)", red: "rgba(208,107,107,0.30)" };
      for (const [arm, b] of Object.entries(c.bands)) {
        sh.push({ type: "rect", x0: b[0], x1: b[1], y0: 0.1, y1: 0.75, yref: "paper", fillcolor: col[arm], line: { width: 0 } });
        ann.push({ x: (b[0] + b[1]) / 2, y: 0.8, yref: "paper", text: `${arm === "blue" ? c.config.blue_grating : c.config.red_grating}`, showarrow: false, font: { color: arm === "blue" ? "#8fb4ec" : "#e08f8f" } });
      }
      sh.push({ type: "line", x0: this.defn.dichroic, x1: this.defn.dichroic, y0: 0, y1: 1, yref: "paper", line: { color: OP.css("--faint"), dash: "dot", width: 1 } });
      c.lines.forEach((l, i) => {
        const clr = { covered: OP.css("--ok"), edge: OP.css("--warn"), partial: OP.css("--warn"), outside: OP.css("--faint") }[l.status];
        sh.push({ type: "rect", x0: l.observed_min, x1: l.observed_max, y0: 0.05, y1: 0.85, yref: "paper", fillcolor: clr, opacity: 0.25, line: { width: 0 } });
        sh.push({ type: "line", x0: l.observed, x1: l.observed, y0: 0.05, y1: 0.85, yref: "paper", line: { color: clr, width: 1.2 } });
        ann.push({ x: l.observed, y: 0.88 + (i % 3) * 0.06, yref: "paper", text: l.label, showarrow: false, font: { size: 10, color: clr } });
      });
      Plotly.react(el, [{ x: [3400, 10900], y: [0, 0], mode: "markers", marker: { opacity: 0 }, hoverinfo: "skip" }], OP.plotLayout({
        margin: { l: 20, r: 20, t: 8, b: 36 }, shapes: sh, annotations: ann, hovermode: false,
        xaxis: { range: [3400, 10900], title: "Observed wavelength (Å, " + (this.defn.wavelength_convention || "air") + ")", gridcolor: OP.css("--border") },
        yaxis: { visible: false, range: [0, 1] } }), OP.plotConfig);
    },
    async saveRevision() {
      const r = await OP.post(`/api/configurations/${this.cur.id}/revise`, { params: this.params(), name: this.draft.name });
      this.dirty = false; await this.reloadList(r.id); OP.toast(`Saved revision ${r.revision_number}; pointings and unlocked blocks now use it`, "ok");
    },
    async saveAsNew() {
      const r = await OP.post(`/api/runs/${OP.runId}/configurations`, { name: this.draft.name + (this.cur && this.draft.name === this.cur.name ? " (copy)" : ""), params: this.params() });
      this.dirty = false; await this.reloadList(r.id);
    },
    async removePreset() {
      const others = this.configs.filter((c) => c.id !== this.cur.id);
      const rep = others.find((c) => c.is_default) || others[0];
      if (!(await OP.confirm(`Delete “${this.cur.name}”? Pointings and planned blocks using it move to “${rep.name}”. Executed history keeps the old settings.`, { ok: "Delete", danger: true }))) return;
      const r = await OP.del(`/api/configurations/${this.cur.id}?replacement_id=${rep.id}`);
      OP.toast(`Deleted. ${r.moved_pointings} pointing(s) and ${r.moved_blocks} block(s) now use ${r.replacement.name}`, "ok", 6000);
      this.dirty = false; await this.reloadList(r.replacement.id);
    },
    async setDefault() { await OP.post(`/api/configurations/${this.cur.id}/default`); await this.reloadList(this.cur.id); },
    async reloadList(selId) { this.configs = await OP.get(`/api/runs/${OP.runId}/configurations`); this.dirty = false; this.pick(this.configs.find((c) => c.id === selId) || this.configs[0]); },
    newPreset() { this.cur = null; this.draft = { name: "New setup", params: { slicer: "medium", blue_grating: "BM", blue_cwave: 4800, red_grating: "", red_cwave: null, binning: "1x1", nas: false } }; this.p = this.draft.params; this.dirty = true; this.refresh(); },
    // one row per preset; overlapping calls (tab switch + button) must not interleave their rows
    async compare() {
      const gen = (this._cmpGen = (this._cmpGen || 0) + 1);
      const rows = await Promise.all(this.configs.map(async (c) => ({ id: c.id, name: c.name,
        cov: await OP.post("/api/configurations/coverage", { params: c.params, z: this.z, lines: this.lineSel, dv_kms: this.dv }) })));
      if (gen === this._cmpGen) this.cmp = rows;
    },
    async loadStd() {
      if (!this.draft) return;
      const r = await OP.post("/api/standards/recommend", { params: this.params(), date: this.stdNight || null, max_airmass: this.stdAm, include_unusable: this.stdAll, phase: this.stdPhase || null });
      this.std = r.standards; this.stdBands = r.bands;
      if (this.stdPick) this.pickStd(this.std.find((s) => s.name === this.stdPick) || this.std[0]);
    },
    closeStd() { this.stdPick = null; this.stdLookHtml = ""; },
    async pickStd(s, toggle) {
      if (!s) return;
      if (toggle && this.stdPick === s.name) { this.closeStd(); return; }
      this.stdPick = s.name;
      const info = await OP.get(`/api/standards/${encodeURIComponent(s.name)}/plot.json`).catch(() => null);
      if (this.stdPick !== s.name) return;
      this.stdLookHtml = OP.stdLookHtml(info, this.stdBands, s);
      const n = this.run.nights.find((x) => x.date === this.stdNight);
      if (n) {                       // its airmass through the chosen night
        const svg = await OP.stdAirmassSvg(s.name, n.id, this.stdAm);
        if (this.stdPick === s.name) this.stdLookHtml = svg + this.stdLookHtml;
      }
    },
    amText(a) { return a == null ? (this.stdNight ? "down" : "—") : a.toFixed(2); },
    amClass(a) { return a == null ? "faint" : a <= 1.3 ? "ok" : a <= 1.8 ? "warn" : "faint"; },
    async schedStd(s) {
      const n = this.run.nights.find((x) => x.date === this.stdNight);
      await OP.post(`/api/runs/${OP.runId}/blocks`, { kind: "standard", standard_name: s.name, night_id: n.id, configuration_id: this.cur ? this.cur.id : null });
      OP.toast(`${s.name} added to ${n.date} (unplaced — position it on the Schedule page)`, "ok", 6000);
    },
  };
}
