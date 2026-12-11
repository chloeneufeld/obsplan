function targetsPage() {
  return {
    targets: [], sel: null, checked: [], q: "", kind: "science", group: "", sort: { k: "id", d: 1 },
    shown: OP.pref("targetCols", []),
    // targets hidden from the plot (remembered per run, in this browser)
    plotHidden: OP.pref(`plotHidden:${OP.runId}`, []),
    isShown(t) { return !this.plotHidden.includes(t.id); },
    savePlotHidden() { OP.setPref(`plotHidden:${OP.runId}`, this.plotHidden); },
    togglePlot(t) { this.plotHidden = this.isShown(t) ? [...this.plotHidden, t.id] : this.plotHidden.filter((x) => x !== t.id); this.savePlotHidden(); },
    allShown() { return this.rows().every((t) => this.isShown(t)); },
    setAllPlot(on) {
      const ids = new Set(this.rows().map((t) => t.id));
      this.plotHidden = on ? this.plotHidden.filter((x) => !ids.has(x)) : [...new Set([...this.plotHidden, ...ids])];
      this.savePlotHidden();
    },
    configs: [],
    maxAm: (OP.run && OP.run.constraints && OP.run.constraints.max_airmass) || 2,
    // optional columns (essential ones are always shown); catalog columns kept from imports are offered too
    optCols() {
      const n = (k, d) => (t) => (t[k] == null ? "—" : (+t[k]).toFixed(d));
      const base = [{ k: "velocity_kms", l: "cz", fmt: n("velocity_kms", 0) }, { k: "redshift", l: "z", fmt: n("redshift", 5) },
        { k: "distance_mpc", l: "D (Mpc)", fmt: n("distance_mpc", 1) }, { k: "log_mstar", l: "log M*", fmt: n("log_mstar", 2) },
        { k: "magnitude", l: "mag", fmt: n("magnitude", 1) }, { k: "size_arcsec", l: "size ″", fmt: n("size_arcsec", 0) }];
      const meta = [...new Set(this.targets.flatMap((t) => Object.keys(t.metadata || {})))].slice(0, 20)
        .map((k) => ({ k: "meta:" + k, l: k, fmt: (t) => (t.metadata || {})[k] ?? "" }));
      return base.concat(meta);
    },
    toggleCol(k) { this.shown = this.shown.includes(k) ? this.shown.filter((x) => x !== k) : this.shown.concat([k]); OP.setPref("targetCols", this.shown); },
    arrow(k) { return this.sort.k === k ? (this.sort.d > 0 ? " ▲" : " ▼") : ""; },
    sci() { return this.targets.filter((t) => t.kind === "science"); },
    add: { show: false, name: "", ra: "", dec: "", msg: "", err: "", busy: false }, imp: { show: false, mode: "catalog", text: "", file: null, res: null, rename: true, update: false },
    bulk: { show: false, priority: "", group: "", kind: "", preview: null }, ov: null, ovBusy: false,
    get groups() { return [...new Set(this.targets.map((t) => t.group).filter(Boolean))]; },
    pts: [], recipes: [], configsN: 0,
    async init() {
      // the plot above the list shows the listed targets, or only the ticked ones
      // the plot above the list shows the listed targets, minus the ones hidden with the eye
      OP.visList = () => { const r = this.rows(); const pick = r.filter((t) => this.isShown(t)); return { names: pick.map((t) => t.name), listed: r.length }; };
      const ping = () => document.dispatchEvent(new Event("op-vis-list"));
      ["q", "group", "kind", "targets", "plotHidden"].forEach((k) => this.$watch(k, ping));
      await this.load();
      const want = OP.ctx().target_id;
      const t = this.targets.find((x) => x.id === want); if (t) this.sel = t;
      document.addEventListener("op-vis-pick", (e) => {          // a curve was clicked on the plot
        const x = this.targets.find((q) => q.id === e.detail); if (!x) return;
        this.sel = x;
        this.$nextTick(() => { const row = document.querySelector(`tr[data-tid="${x.id}"]`); if (row) row.scrollIntoView({ block: "nearest", behavior: "smooth" }); });
      });
    },
    async load() {
      let cfgs;
      [this.targets, this.pts, cfgs, this.recipes] = await Promise.all([OP.get(`/api/runs/${OP.runId}/targets`), OP.get(`/api/runs/${OP.runId}/pointings`),
        OP.get(`/api/runs/${OP.runId}/configurations`), OP.get(`/api/runs/${OP.runId}/recipes`)]);
      this.configs = cfgs; this.configsN = cfgs.length;
      this.loadOv();
      if (this.sel) this.sel = this.targets.find((t) => t.id === this.sel.id) || null;
    },
    // planned time and hours up per night, for every target (computed on the server; visibility takes a second or two)
    async loadOv() { this.ovBusy = true; try { this.ov = await OP.get(`/api/runs/${OP.runId}/targets/overview`); } catch (e) {} finally { this.ovBusy = false; } },
    ovOf(t) { return (this.ov && this.ov.targets[t.id]) || null; },
    stripW() { const k = this.ov ? this.ov.nights.length : 3; return k <= 3 ? 92 : k <= 5 ? 72 : 54; },
    nightLabel(n, i) { return new Date(n.date + "T12:00:00Z").toLocaleDateString("en-US", { month: "short", day: "numeric", timeZone: "UTC" }); },
    open(t) { Alpine.store("ctx").set({ target_id: t.id, pointing_id: null, pointing_name: null }); location.href = `/runs/${OP.runId}/targets/${t.id}`; },
    // what a target's fields use (blank when it has none, "mixed" when they differ)
    _uni(vals) { const v = [...new Set(vals)]; return v.length === 1 ? v[0] : v.length ? "mixed" : undefined; },
    setupOf(t) {
      const d = (this.configs.find((c) => c.is_default) || this.configs[0] || {}).id;
      const u = this._uni(this.pts.filter((p) => p.target_id === t.id).map((p) => p.configuration_id || d));
      if (u === undefined) return "";
      if (u === "mixed") return "mixed";
      const c = this.configs.find((x) => x.id === u); return c ? `${c.name} · ${c.params.slicer}` : "";
    },
    expoOf(t) {
      const d = (this.recipes.find((r) => r.is_default) || this.recipes[0] || {}).id;
      const u = this._uni(this.pts.filter((p) => p.target_id === t.id && p.role !== "sky").map((p) => p.recipe_id || d));
      if (u === undefined) return "";
      if (u === "mixed") return "mixed";
      const r = this.recipes.find((x) => x.id === u); return r ? r.name : "";
    },
    rows() {
      const q = this.q.toLowerCase();
      let r = this.targets.filter((t) => (!this.kind || t.kind === this.kind) && (!this.group || t.group === this.group) &&
        (!q || [t.name, t.group, t.notes, ...(t.aliases || [])].join(" ").toLowerCase().includes(q)));
      const k = this.sort.k, d = this.sort.d;
      const o = (t) => this.ovOf(t) || {};
      const v = (t) => {
        let x;
        if (k.startsWith("meta:")) x = (t.metadata || {})[k.slice(5)];
        else if (k === "planned") x = o(t).planned_s;
        else if (k.startsWith("up:")) { const n = (o(t).nights || [])[+k.slice(3)]; x = n ? -n.usable_hours : undefined; }   // most hours first
        else x = t[k];
        return x ?? Infinity;
      };
      return r.sort((a, b) => (v(a) > v(b) ? d : v(a) < v(b) ? -d : 0));
    },
    sortBy(k) { this.sort = { k, d: this.sort.k === k ? -this.sort.d : 1 }; },
    key(e) {
      if (e.target.tagName === "INPUT" || e.target.tagName === "TEXTAREA" || e.target.tagName === "SELECT") return;
      const r = this.rows(); const i = this.sel ? r.findIndex((t) => t.id === this.sel.id) : -1;
      if (e.key === "j" || e.key === "ArrowDown") { if (r[i + 1]) this.sel = r[i + 1]; e.preventDefault(); }
      if (e.key === "Enter" && this.sel) { this.open(this.sel); e.preventDefault(); }
      if (e.key === "k" || e.key === "ArrowUp") { if (r[i - 1]) this.sel = r[i - 1]; e.preventDefault(); }
    },
    // inline edit from the table
    async quick(t, field, value) {
      try {
        const r = await OP.patch(`/api/targets/${t.id}`, { revision: t.revision, [field]: value });
        const i = this.targets.findIndex((x) => x.id === t.id); this.targets[i] = r;
        if (this.sel && this.sel.id === t.id) this.sel = JSON.parse(JSON.stringify(r));
      } catch (e) { if (e.status === 409) { OP.toast("Target changed elsewhere; reloaded", "error"); await this.load(); } }
    },
    // Enter in a cell: same column, next row (spreadsheet-like)
    down(e) {
      const r = +e.target.dataset.row + 1, c = e.target.dataset.col;
      this.$nextTick(() => { const el = document.querySelector(`.sheet [data-col="${c}"][data-row="${r}"]`); if (el) { el.focus(); if (el.select) el.select(); } });
    },
    async queueTargets(ids) {
      const r = await OP.post(`/api/runs/${OP.runId}/stage`, { target_ids: ids });
      OP.toast(r.length ? `${r.length} target${r.length === 1 ? "" : "s"} staged on the Schedule page` : "Already staged or on a night", "ok");
    },
    // delete the ticked targets with their pointings; says first which of them are on the schedule
    async deleteChecked() {
      const ids = this.checked.filter((id) => this.targets.some((t) => t.id === id)); if (!ids.length) return;
      const names = ids.map((id) => this.targets.find((t) => t.id === id).name);
      const on = (await OP.post(`/api/runs/${OP.runId}/targets/delete`, { ids, check: true })).scheduled;
      const nPts = ids.reduce((a, id) => a + (this.targets.find((t) => t.id === id).n_pointings || 0), 0);
      const list = names.slice(0, 12).join(", ") + (names.length > 12 ? `, and ${names.length - 12} more` : "");
      let msg = `Delete ${ids.length} target${ids.length === 1 ? "" : "s"}` + (nPts ? ` and ${nPts === 1 ? "its pointing" : `their ${nPts} pointings`}` : "") + `?\n\n${list}`;
      if (on.length) msg += `\n\n${on.length === 1 ? "One is" : on.length + " are"} on the schedule (${on.map((d) => d.name).join(", ")}); ${on.length === 1 ? "its windows" : "their windows"} will be removed from the nights too.`;
      msg += "\n\nThis cannot be undone from the page; the automatic backups in your data folder keep earlier copies.";
      if (!(await OP.confirm(msg, { ok: on.length ? "Delete and unschedule" : `Delete ${ids.length}`, danger: true }))) return;
      const r = await OP.post(`/api/runs/${OP.runId}/targets/delete`, { ids, remove_blocks: true });
      this.checked = []; if (this.sel && ids.includes(this.sel.id)) this.sel = null;
      OP.toast(`${r.deleted} target${r.deleted === 1 ? "" : "s"} deleted`, "ok");
      await this.load();
    },
    async resolve(t) {
      const r = await OP.post(`/api/targets/${t.id}/resolve`, {});
      const w = (r.resolved.warnings || []).join("; ");
      const ch = Object.keys(r.changed).filter((k) => k !== "coord_verified").map((k) => ({ velocity_kms: "cz", distance_mpc: "distance", redshift: "z", ra: "RA", dec: "Dec", distance_source: null }[k] ?? k)).filter(Boolean);
      const off = r.resolved.offset_from_catalog_arcsec != null ? ` · catalog position is ${r.resolved.offset_from_catalog_arcsec}″ from NED's` : "";
      OP.toast(r.resolved.ra != null ? `${t.name}: ${ch.length ? "filled " + ch.join(", ") : "nothing new to fill"}${off}${w ? " · " + w : ""}` : `${t.name}: not found (${w})`, r.resolved.ra != null ? "ok" : "error", 7000);
      this.load();
    },
    async resolveChecked() { for (const id of this.checked) { const t = this.targets.find((x) => x.id === id); if (t) await this.resolve(t); } },
    openAdd() { this.add = { show: true, name: "", ra: "", dec: "", group: "", priority: 3, velocity_kms: null, redshift: null, distance_mpc: null, msg: "", warn: false, busy: false, err: "" }; this.$nextTick(() => this.$refs.addName && this.$refs.addName.focus()); },
    async lookup() {
      this.add.busy = true; this.add.msg = "Querying NED…";
      try {
        const r = await OP.get(`/api/resolve?name=${encodeURIComponent(this.add.name)}`);
        if (r.ra == null) { this.add.msg = "Not resolved: " + (r.warnings || []).join("; "); this.add.warn = true; return; }
        Object.assign(this.add, { ra: OP.fmtRA(r.ra, 3), dec: OP.fmtDec(r.dec, 2), velocity_kms: r.velocity_kms, redshift: r.redshift,
          distance_mpc: r.distance_mpc, _res: r });
        const bits = [r.object_type, r.velocity_kms != null ? `cz ${Math.round(r.velocity_kms)} km/s` : "no velocity in NED",
          r.distance_mpc != null ? `${r.distance_mpc} Mpc (${r.distance_method})` : "no distance"].filter(Boolean);
        this.add.msg = `${r.source}: ${r.name} · ${bits.join(" · ")}`; this.add.warn = !!(r.warnings && r.warnings.length);
      } finally { this.add.busy = false; }
    },
    async create() {
      const a = this.add, num = (v) => (v === "" || v == null ? null : v);
      if (!String(a.ra).trim()) { a.err = "Enter RA and Dec, or look the name up in NED first."; return; }
      const body = { name: a.name.trim(), ra: String(a.ra).trim(), dec: String(a.dec).trim(), group: a.group || null, priority: +a.priority,
        velocity_kms: num(a.velocity_kms), redshift: num(a.redshift), distance_mpc: num(a.distance_mpc) };
      if (a._res) Object.assign(body, { resolver: a._res, coord_verified: true, distance_source: a._res.distance_method });
      a.err = ""; a.busy = true;
      try {
        const t = await OP.api("POST", `/api/runs/${OP.runId}/targets`, body, { quiet: true });
        this.add.show = false; OP.toast(`Added ${t.name}`, "ok");
        location.href = `/runs/${OP.runId}/targets/${t.id}`;
      } catch (e) { a.err = e.message || "Couldn't add the target"; }
      finally { a.busy = false; }
    },
    form(dry) {
      const f = new FormData();
      if (this.imp.file) f.append("file", this.imp.file); else f.append("text", this.imp.text);
      f.append("dry_run", dry ? "true" : "false");
      if (this.imp.mode === "starlist") f.append("on_conflict", this.imp.rename ? "rename" : "skip");
      else f.append("update_existing", this.imp.update ? "true" : "false");
      return f;
    },
    url() { return this.imp.mode === "catalog" ? `/api/runs/${OP.runId}/targets/import` : `/api/runs/${OP.runId}/starlist/import`; },
    async preview() {
      if (!this.imp.file && !this.imp.text.trim()) { this.imp.res = null; return; }
      try { this.imp.res = await OP.api("POST", this.url(), this.form(true)); } catch (e) { this.imp.res = null; }
    },
    async commit() {
      const r = await OP.api("POST", this.url(), this.form(false));
      const n = this.imp.mode === "catalog" ? `${r.created.length} created, ${r.updated.length} updated, ${r.skipped.length} skipped`
        : `${r.created_targets.length} targets, ${r.created_pointings.length} pointings` + (r.renamed.length ? `, ${r.renamed.length} renamed` : "");
      OP.toast("Imported: " + n, "ok", 6000); this.imp.show = false; this.imp.res = null; this.imp.text = ""; this.load();
    },
    async bulkRun(preview) {
      const fields = {};
      if (this.bulk.priority) fields.priority = +this.bulk.priority;
      if (this.bulk.group) fields.group = this.bulk.group;
      if (this.bulk.kind) fields.kind = this.bulk.kind;
      const r = await OP.post(`/api/runs/${OP.runId}/targets/bulk`, { ids: this.checked, fields, preview });
      if (preview) this.bulk.preview = r; else { this.bulk.show = false; this.bulk.preview = null; OP.toast(`Updated ${r.length} targets`, "ok"); this.load(); }
    },
  };
}
