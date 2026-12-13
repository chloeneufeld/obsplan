/* The target page: a target's pointings on a survey image, its setup and exposures, and when it is up.
   SVG user units == image pixels (x right, y down; FITS y is flipped). */
function targetPage() {
  const T = OP.tan;
  const blank = () => ({ url: null, wcs: null, warnings: [], prov: null, cube: null });
  // the pixel values of your own image now on screen: kept outside the page's state, which must not wrap 16 million numbers
  let RAW = null;
  return {
    targets: [], pts: [], configs: [], recipes: [], defn: null, ov: null, sched: {},
    selT: null, selP: null, showL: true,
    // image
    img: blank(), imgPreset: OP.pref("imgPreset", "575|0.262"), imgCenter: null, qval: 20, _gen: 0,
    surveys: [{ key: "auto", label: "Legacy (newest)" }], survey: OP.pref("survey", "auto"),
    vb: { x: 0, y: 0, w: 575, h: 575 }, layers: Object.assign({ slices: false, others: true, labels: true, guider: false, solo: false }, OP.pref("ptLayers", {})),
    // editing
    mode: "select", drag: null, hud: "", meas: [], measText: "", undoStack: [], redoStack: [],
    mos: { show: false, n_along: 3, n_across: 1, overlap: 2, pa: 0, preview: [] },
    ptEst: null, slLine: "",
    // your own FITS images of this target; shown with the same overlay as a survey image
    own: [], ownBad: [], ownPath: "", ownBusy: "", ownView: Object.assign({ stretch: "asinh", pmin: 1, pmax: 99.5, cmap: "gray", lock: false }, OP.pref("ownView", {})), otherImage: null,
    cubeSel: OP.pref("cubeSel", {}), levels: null, imgBusy: false,
    reg: { show: false, text: "", file: "", items: [], warnings: [], cfg: null, error: "", busy: false },
    // target-level setup
    newCfg: { show: false, slicer: "medium", name: "" },
    typed: null,
    os: { open: false, busy: false, pid: null, ref: null, stars: [], message: "", radius: 180, gmax: 17, ra: "", dec: "", hover: null },
    pending: { cfg: null, rec: null, repeats: null },          // the setup chosen before the first pointing exists
    ex: null, exDirty: false, exEst: null, _exT: null,
    sw: { open: false, q: "", i: 0, pos: "" },

    // Notes being typed, held with the target or pointing they belong to.  They are saved when the box is left and
    // when another target or pointing is selected: selecting happens on the press of the mouse, before the box
    // reports its change, so saving "the selected one" at that moment would write to the wrong place and lose the text.
    draftNote(kind, obj, text) { this.typed = { kind, obj, text }; },
    async flushNote() {
      const d = this.typed; this.typed = null;
      if (!d || d.text === (d.saved ?? d.obj._notes0 ?? "")) return;
      const r = await OP.patch(d.kind === "t" ? `/api/targets/${d.obj.id}` : `/api/pointings/${d.obj.id}`, { notes: d.text || null });
      d.obj.notes = r.notes; d.obj.revision = r.revision;
      if (d.kind === "p") this.refreshSl();
    },
    async init() {
      this.$watch("selP", () => this.flushNote()); this.$watch("selT", () => this.flushNote());
      this.$watch("layers", (v) => OP.setPref("ptLayers", v), { deep: true });
      this.defn = await OP.instrument("kcwi");
      OP.get("/api/surveys").then((s) => { this.surveys = s; if (!this.ownName() && !s.some((x) => x.key === this.survey)) this.survey = "auto"; });
      [this.targets, this.pts, this.configs, this.recipes] = await Promise.all([
        OP.get(`/api/runs/${OP.runId}/targets`), OP.get(`/api/runs/${OP.runId}/pointings`),
        OP.get(`/api/runs/${OP.runId}/configurations`), OP.get(`/api/runs/${OP.runId}/recipes`)]);
      this.targets = this.targets.filter((t) => t.kind !== "standard" || t.id === OP.target.id);
      const t = this.targets.find((x) => x.id === OP.target.id) || OP.target;
      if (!this.targets.some((x) => x.id === t.id)) this.targets.push(t);
      const pid = +new URLSearchParams(location.search).get("pointing");     // read before selectTarget clears the URL
      this.selectTarget(t);
      const p = pid && this.pts.find((x) => x.id === pid); if (p) this.selectPointing(p);
      this.loadEx(); this.loadOv(); this.loadSched();
      new ResizeObserver(() => this.fitAspect()).observe(this.$refs.viewer);
      window.addEventListener("popstate", () => {
        const id = +(location.pathname.match(/targets\/(\d+)/) || [])[1];
        const x = this.targets.find((q) => q.id === id);
        if (x) this.switchTo(x, false);
      });
    },

    // ------------------------------------------------ lookups
    ptsOf(tid) { return this.pts.filter((p) => p.target_id === tid); },
    fieldsOf() {            // this target's pointings: science first, then sky
      if (!this.selT) return [];
      const rank = (p) => (p.role === "sky" ? 1 : 0);
      return this.ptsOf(this.selT.id).sort((a, b) => rank(a) - rank(b) || a.id - b.id);
    },
    sciFields() { return this.fieldsOf().filter((p) => p.role !== "sky"); },
    nameOf(id) { const p = this.pts.find((x) => x.id === id); return p ? p.name : "#" + id; },
    cfgOf(p) { return this.configs.find((c) => c.id === p.configuration_id) || this.configs.find((c) => c.is_default) || this.configs[0]; },
    slicerOf(p) { const c = this.cfgOf(p); return (c && c.params.slicer) || "medium"; },
    groups() { return [...new Set(this.targets.map((t) => t.group).filter(Boolean))]; },
    closePointing() { this.selP = null; history.replaceState(null, "", location.pathname); },

    selectTarget(t) {
      if (!this.selT || this.selT.id !== t.id) {
        this.selT = t; this.imgCenter = null; this.own = []; this.otherImage = null;
        if (this.ownName()) this.survey = OP.pref("survey", "auto");          // another target's image does not carry over
        this.loadImage(); this.loadOwn();
      }
      this.closePointing();
      Alpine.store("ctx").set({ target_id: t.id, pointing_id: null });
    },
    selectPointing(p) {
      this.selP = p; this.ptEst = null; this.ptEstimate(); this.slLine = ""; this.refreshSl();
      history.replaceState(null, "", `${location.pathname}?pointing=${p.id}`);
      Alpine.store("ctx").set({ target_id: p.target_id, pointing_id: p.id });
    },

    // ------------------------------------------------ moving between targets
    sortedTargets() { return this.targets.filter((t) => t.kind === "science" || t.id === OP.target.id).sort((a, b) => a.id - b.id); },
    navIndex() { return this.sortedTargets().findIndex((t) => this.selT && t.id === this.selT.id); },
    nav(d) { const i = this.navIndex(); return i < 0 ? null : this.sortedTargets()[i + d] || null; },
    navPos() { const i = this.navIndex(); return i < 0 ? "" : `${i + 1} / ${this.sortedTargets().length}`; },
    goTarget(d) { const t = this.nav(d); if (t) this.switchTo(t); },
    async switchTo(t, push = true) {
      this.sw.open = false;
      if (!t || (this.selT && t.id === this.selT.id)) return;
      if (this.exDirty && !(await OP.confirm("Discard the unsaved exposure changes?", { ok: "Discard" }))) return;
      if (push) history.pushState(null, "", `/runs/${OP.runId}/targets/${t.id}`);
      this.pending = { cfg: null, rec: null, repeats: null }; this.newCfg.show = false;
      this.undoStack = []; this.redoStack = []; this.mos.show = false; this.mos.preview = []; this.meas = []; this.measText = "";
      OP.target = t; this.selectTarget(t);
      document.title = document.title.replace(/^[^·]*·/, `${t.name} ·`);
      this.loadEx();
    },
    // the switcher: every target with its pointings, planned time and a strip per night
    async loadOv(vis = true) {
      try {
        const o = await OP.get(`/api/runs/${OP.runId}/targets/overview` + (vis ? "" : "?vis=0"));
        if (vis || !this.ov) this.ov = o;
        else for (const [k, v] of Object.entries(o.targets)) this.ov.targets[k] = Object.assign(this.ov.targets[k] || {}, v, { nights: (this.ov.targets[k] || {}).nights || v.nights });
      } catch (e) { /* the page works without it */ }
    },
    ovOf(t) { return (this.ov && t && this.ov.targets[t.id]) || null; },
    swList() {
      const q = this.sw.q.trim().toLowerCase();
      return this.sortedTargets().filter((t) => !q || t.name.toLowerCase().includes(q) || (t.group || "").toLowerCase().includes(q));
    },
    openSw() {
      this.sw.open = !this.sw.open; if (!this.sw.open) return;
      const b = this.$refs.head.getBoundingClientRect();
      this.sw.pos = `top:${b.bottom + 4}px;left:${b.left + 6}px`;
      this.sw.q = ""; this.sw.i = Math.max(0, this.swList().findIndex((t) => this.selT && t.id === this.selT.id));
      this.$nextTick(() => { this.$refs.swq && this.$refs.swq.focus(); this.swScroll(); });
      this.loadOv(!this.ov);                                   // planned times may have changed; visibility has not
    },
    swScroll() { const el = document.querySelector(`.tsw-menu [data-i="${this.sw.i}"]`); if (el) el.scrollIntoView({ block: "nearest" }); },
    swKey(e) {
      const l = this.swList();
      if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); this.sw.i = Math.max(0, Math.min(l.length - 1, this.sw.i + (e.key === "ArrowDown" ? 1 : -1))); this.$nextTick(() => this.swScroll()); }
      else if (e.key === "Enter") { e.preventDefault(); if (l[this.sw.i]) this.switchTo(l[this.sw.i]); }
      else if (e.key === "Escape") { this.sw.open = false; }
    },
    stripW() { const k = this.ov ? this.ov.nights.length : 3; return k <= 3 ? 92 : k <= 5 ? 72 : 54; },
    nightLabel(n) { return new Date(n.date + "T12:00:00Z").toLocaleDateString("en-US", { month: "short", day: "numeric", timeZone: "UTC" }); },
    // when this target is up: one row per night, from the same data as the switcher
    visRows() {
      const o = this.ovOf(this.selT); if (!o || !this.ov) return [];
      return this.ov.nights.map((n, i) => ({ n, i, t: (o.nights || [])[i] || null })).filter((r) => r.n.times_utc);
    },

    // ------------------------------------------------ target details
    tLine() {
      const t = this.selT; if (!t) return "";
      const b = [];
      if (t.velocity_kms != null) b.push(`cz ${Math.round(t.velocity_kms)} km/s`);
      if (t.distance_mpc) b.push(`${OP.fmtNum(t.distance_mpc, 2)} Mpc (1″ = ${OP.fmtNum(t.distance_mpc * 1000 / 206.265, 1)} pc)`);
      b.push(`priority ${t.priority}`);
      if (t.group) b.push(t.group);
      return b.join(" · ");
    },
    num(v) { return v === "" || v == null ? null : +v; },
    async saveT(fields) {
      const t = this.selT, body = { revision: t.revision };
      fields.forEach((f) => (body[f] = t[f] === "" ? null : t[f]));
      try {
        const r = await OP.patch(`/api/targets/${t.id}`, body);
        Object.assign(t, r); OP.target = r;
        if (fields.includes("name")) document.title = document.title.replace(/^[^·]*·/, `${t.name} ·`);
        if (fields.includes("ra") || fields.includes("dec")) { this.imgCenter = null; this.loadImage(); }
        if (fields.some((f) => ["ra", "dec", "constraints"].includes(f))) this.loadOv();
      } catch (e) { if (e.status === 409) { OP.toast("Target changed elsewhere — reloaded", "error"); Object.assign(t, await OP.get(`/api/targets/${t.id}`)); } }
    },
    setCons(k, v) { const c = Object.assign({}, this.selT.constraints || {}); if (v === "" || v == null) delete c[k]; else c[k] = +v; this.selT.constraints = c; this.saveT(["constraints"]); },
    async resolveT() {
      const t = this.selT, r = await OP.post(`/api/targets/${t.id}/resolve`, {});
      const ch = Object.keys(r.changed).filter((k) => k !== "coord_verified").map((k) => ({ velocity_kms: "cz", distance_mpc: "distance", redshift: "z", ra: "RA", dec: "Dec", distance_source: null }[k] ?? k)).filter(Boolean);
      const w = (r.resolved.warnings || []).join("; ");
      OP.toast(r.resolved.ra != null ? `${t.name}: ${ch.length ? "filled " + ch.join(", ") : "nothing new to fill"}${w ? " · " + w : ""}` : `${t.name}: not found (${w})`, r.resolved.ra != null ? "ok" : "error", 7000);
      Object.assign(t, await OP.get(`/api/targets/${t.id}`));
      if (ch.includes("RA") || ch.includes("Dec")) { this.imgCenter = null; this.loadImage(); this.loadOv(); }
    },
    async removeT() {
      const t = this.selT;
      const placed = this.fieldsOf().flatMap((p) => this.schedOf(p).placed);
      const wins = [...new Map(placed.map((x) => [x.block_id, x])).values()];      // a window is listed under each pointing
      const msg = `Delete ${t.name} and its ${this.fieldsOf().length} pointing(s)?` + (wins.length ? `\n\nIt is on the schedule: ${this.schedWords(wins)}. Its ${wins.length} window${wins.length === 1 ? "" : "s"} will be removed too.` : "");
      if (!(await OP.confirm(msg, { ok: placed.length ? "Delete and unschedule" : "Delete", danger: true }))) return;
      await OP.del(`/api/targets/${t.id}?remove_blocks=true`); location.href = `/runs/${OP.runId}/targets`;
    },
    // the schedule works per target: staging puts this target (all its pointings) on the Schedule page's Staged list
    async queueT() {
      const made = await OP.post(`/api/runs/${OP.runId}/stage`, { target_ids: [this.selT.id] });
      OP.toast(made.length ? `${this.selT.name} is staged on the Schedule page` : `${this.selT.name} is already staged or on a night`, "ok");
      this.loadSched();
    },
    exportReg() { location.href = `/api/targets/${this.selT.id}/regions.reg`; },
    downloadCutout() { location.href = `/api/targets/${this.selT.id}/cutout.fits?${this.img.grid}&survey=${this.survey}`; },
    // ---- offset stars: a bright star to acquire on, with the move from it to the pointing (for faint targets)
    starsFor(p) { return this.pts.filter((x) => x.role === "offset" && x.offset_for_id === p.id); },
    offsetText(p) { const e = p.raoffset, n = p.decoffset; return e == null ? "" : `${Math.abs(e).toFixed(2)}″ ${e >= 0 ? "E" : "W"}, ${Math.abs(n).toFixed(2)}″ ${n >= 0 ? "N" : "S"}`; },
    async openOs(p) {
      const ref = p && p.role === "science" ? p : this.sciFields()[0] || null;
      Object.assign(this.os, { open: true, pid: ref ? ref.id : null, stars: [], message: "", ra: "", dec: "", hover: null });
      await this.loadOs();
    },
    async loadOs() {
      this.os.busy = true;
      try {
        const r = await OP.get(`/api/targets/${this.selT.id}/offset-stars?radius=${this.os.radius}&gmax=${this.os.gmax}` + (this.os.pid ? `&pointing_id=${this.os.pid}` : ""));
        Object.assign(this.os, { ref: r.reference, stars: r.stars, message: r.message });
      } catch (e) { this.os.message = e.message || "The star list could not be read."; } finally { this.os.busy = false; }
    },
    async addOs(st) {
      const body = st ? { ra: st.ra, dec: st.dec, gmag: st.gmag, source_id: st.source_id } : { ra: this.os.ra.trim(), dec: this.os.dec.trim() };
      if (!st && (!body.ra || !body.dec)) return OP.toast("Give the star's RA and Dec", "error");
      const made = await OP.post(`/api/targets/${this.selT.id}/offset-stars`, Object.assign(body, { pointing_id: this.os.pid }));
      this.pts = await OP.get(`/api/runs/${OP.runId}/pointings`);
      if (this.selP) this.selP = this.pts.find((x) => x.id === this.selP.id) || null;
      this.os.open = false; this.refreshSl();
      OP.toast(`${made.name} added: ${this.offsetText(made)} from the star to ${this.os.ref ? this.os.ref.name : "the target"}`, "ok", 6000);
    },
    // where this target is scheduled (every plan): windows on a night, and windows staged; listed under each pointing
    async loadSched() { try { this.sched = await OP.get(`/api/runs/${OP.runId}/pointings/schedule`); } catch (e) { /* the page works without it */ } },
    schedOf(p) { return (p && this.sched[p.id]) || { placed: [], queued: 0 }; },
    schedDate(x) { return new Date(x.date + "T12:00:00Z").toLocaleDateString("en-US", { month: "short", day: "numeric", timeZone: "UTC" }); },
    schedText(x) { return `Night ${x.night_number} · ${this.schedDate(x)} · ${OP.t(x.start_utc)}` + (x.status === "done" ? " · done" : x.status === "aborted" ? " · not observed" : ""); },
    schedPill(p) { const d = [...new Set(this.schedOf(p).placed.filter((x) => x.active).map((x) => this.schedDate(x)))]; return d.join(", "); },
    schedWords(list) {            // "Night 1 (Dec 12), and in plan “B”" for a confirmation
      const act = [...new Set(list.filter((x) => x.active).map((x) => `night ${x.night_number} (${this.schedDate(x)})`))];
      const other = [...new Set(list.filter((x) => !x.active).map((x) => `plan “${x.schedule_name}”`))];
      return [...act, ...other].join(", ");
    },

    // ------------------------------------------------ setup and exposures: what this target's pointings use
    defaultCfgId() { const c = this.configs.find((x) => x.is_default) || this.configs[0]; return c ? c.id : null; },
    defaultRecId() { const r = this.recipes.find((x) => x.is_default) || this.recipes[0]; return r ? r.id : null; },
    uniform(list, f) { const v = [...new Set(list.map(f))]; return v.length === 1 ? v[0] : v.length ? "mixed" : undefined; },
    setupCfgId() { const u = this.uniform(this.fieldsOf(), (p) => p.configuration_id || this.defaultCfgId()); return u === undefined ? (this.pending.cfg || this.defaultCfgId()) : u; },
    setupCfg() { const id = this.setupCfgId(); return this.configs.find((c) => c.id === id) || null; },
    setupRecId() { const u = this.uniform(this.sciFields(), (p) => p.recipe_id || this.defaultRecId()); return u === undefined ? (this.pending.rec || this.defaultRecId()) : u; },
    setupRec() { const id = this.setupRecId(); return this.recipes.find((r) => r.id === id) || null; },
    setupRepeats() { const u = this.uniform(this.sciFields(), (p) => p.repeats ?? null); return u === undefined ? this.pending.repeats : u; },
    setupForNew(role) {
      const o = {}, c = this.setupCfgId(), r = this.setupRecId(), k = this.setupRepeats();
      if (c !== "mixed" && c) o.configuration_id = c;
      if (role !== "sky" && r !== "mixed" && r && r !== this.defaultRecId()) o.recipe_id = r;
      if (role !== "sky" && k !== "mixed" && k) o.repeats = k;
      return o;
    },
    arms(q) {
      return [q.blue_grating && `${q.blue_grating} ${q.blue_cwave || ""}`.trim(), q.red_grating && `${q.red_grating} ${q.red_cwave || ""}`.trim()].filter(Boolean).join(" / ");
    },
    cfgLine(c) { return c ? `${c.params.slicer} slicer · ${this.arms(c.params) || "no grating set"} · ${c.params.binning || "1x1"}` : ""; },
    async patchPt(p, body) {
      const r = await OP.patch(`/api/pointings/${p.id}`, Object.assign({ revision: p.revision }, body));
      Object.assign(p, r, { sky_ids: p.sky_ids, science_ids: p.science_ids });
    },
    // a pointing that doesn't follow the rest of its target (its own setup, exposures or number of blocks)
    modeOf(list, f) { const c = new Map(); list.forEach((x) => c.set(f(x), (c.get(f(x)) || 0) + 1)); let best, n = -1; c.forEach((v, k) => { if (v > n) { n = v; best = k; } }); return best; },
    diffKeys() {
      return [["instrument setup", "configuration_id", (x) => x.configuration_id || this.defaultCfgId()],
              ["exposure preset", "recipe_id", (x) => x.recipe_id || this.defaultRecId()], ["number of blocks", "repeats", (x) => x.repeats ?? null]];
    },
    fieldDiffers(p) {
      const sci = this.sciFields(); if (!p || p.role === "sky" || sci.length < 2) return [];
      return this.diffKeys().filter(([, , f]) => f(p) !== this.modeOf(sci, f)).map(([lbl]) => lbl);
    },
    async matchTarget(p) {
      const sci = this.sciFields(), body = {};
      this.diffKeys().forEach(([, k, f]) => { const m = this.modeOf(sci, f); if (f(p) !== m) body[k] = m; });
      await this.patchPt(p, body); this.ptEstimate(); this.loadEx();
    },
    async applyToFields(list, body, what) {
      if (!list.length) return;
      for (const p of list) { try { await this.patchPt(p, body); } catch (e) { if (e.status === 409) { await this.reload(); } } }
      OP.toast(`${what} set for ${list.length} pointing${list.length === 1 ? "" : "s"}`, "ok");
      if (this.selP) { this.ptEstimate(); this.refreshSl(); }
    },
    async setSetupCfg(id) {
      if (!this.fieldsOf().length) { this.pending.cfg = id; this.exEstimate(); return; }
      if (this.setupCfgId() === "mixed" && !(await OP.confirm(`Use “${this.configs.find((c) => c.id === id).name}” for all ${this.fieldsOf().length} pointings of ${this.selT.name}?`, { ok: "Set all" }))) return;
      await this.applyToFields(this.fieldsOf(), { configuration_id: id }, "Setup");
      this.exEstimate();
    },
    async setSetupRec(id) {
      if (!this.sciFields().length) { this.pending.rec = id; this.loadEx(); return; }
      await this.applyToFields(this.sciFields(), { recipe_id: id === this.defaultRecId() ? null : id }, "Exposures");
      this.loadEx();
    },
    async setSetupRepeats(v) {
      const k = v === "" ? null : Math.max(1, Math.round(+v));
      if (!this.sciFields().length) { this.pending.repeats = k; this.exEstimate(); return; }
      await this.applyToFields(this.sciFields(), { repeats: k }, "Blocks");
      this.exEstimate();
    },
    openNewCfg(ev) {
      ev.target.value = String(this.setupCfgId());
      const c = this.setupCfg(); this.newCfg = { show: true, slicer: (c && c.params.slicer) || "medium", name: "" };
    },
    async createCfg() {
      const src = this.setupCfg() || this.configs.find((c) => c.is_default) || this.configs[0];
      const params = Object.assign({}, src ? src.params : {}, { slicer: this.newCfg.slicer });
      delete params.name;
      const sl = this.newCfg.slicer;
      const name = this.newCfg.name.trim() || `${sl[0].toUpperCase() + sl.slice(1)} · ${this.arms(params) || "new"}`;
      const c = await OP.post(`/api/runs/${OP.runId}/configurations`, { name, params });
      this.configs = await OP.get(`/api/runs/${OP.runId}/configurations`);
      this.newCfg.show = false;
      await this.setSetupCfg(c.id);
      OP.toast(`Created “${c.name}”. Set its gratings and wavelengths on Instrument setups.`, "ok", 6000);
    },
    // exposures: edit the preset these pointings use, right here
    hasRed() { const c = this.setupCfg(); return !c || !!c.params.red_grating; },
    loadEx() {
      const r = this.setupRec(); this.exDirty = false;
      if (r) {
        const q = JSON.parse(JSON.stringify(r.params));
        if (!q.sky_pattern) q.sky_pattern = +q.n_sky > 0 ? "after" : "none";
        if (q.sky_pattern === "none") { q.n_sky = q.n_sky || 1; q.sky_exptime_s = q.sky_exptime_s || 600; }
        this.ex = q;
      } else this.ex = null;
      this.exEstimate();
    },
    exParams() { const q = Object.assign({}, this.ex); if (q.sky_pattern === "none") q.n_sky = 0; return q; },
    exEstimate() {
      clearTimeout(this._exT);
      this._exT = setTimeout(async () => {
        if (!this.ex) { this.exEst = null; return; }
        const c = this.setupCfg(), k = this.setupRepeats();
        this.exEst = await OP.post(`/api/runs/${OP.runId}/recipes/estimate`, { params: this.exParams(), config: c ? c.params : null, repeats: k === "mixed" ? null : k });
      }, 150);
    },
    // other targets whose pointings use this preset (pointings without their own preset use the run default)
    recUsers(rid) {
      const d = this.defaultRecId(), ids = new Set(this.pts.filter((p) => p.role !== "sky" && p.target_id !== this.selT.id && (p.recipe_id || d) === rid).map((p) => p.target_id));
      return this.targets.filter((t) => ids.has(t.id));
    },
    usersNote() {
      const r = this.setupRec(); if (!r) return "";
      const n = this.recUsers(r.id).length;
      return n ? `also used by ${n} other target${n === 1 ? "" : "s"}` : "";
    },
    async saveEx() {
      const r = this.setupRec(); if (!r || !this.ex) return;
      const params = this.exParams(), users = this.recUsers(r.id);
      let choice = true;
      if (users.length) {
        choice = await OP.dialog({ title: "Change exposures", message: `“${r.name}” is also used by ${users.map((t) => t.name).slice(0, 6).join(", ")}${users.length > 6 ? ` and ${users.length - 6} more` : ""}.`,
          ok: `Change for all ${users.length + 1} targets`, alt: `Copy just for ${this.selT.name}`, cancel: "Cancel" });
        if (!choice) return;
      }
      if (choice === "alt") {
        let name = `${this.selT.name} exposures`, k = 2;
        while (this.recipes.some((x) => x.name === name)) name = `${this.selT.name} exposures ${k++}`;
        const nr = await OP.post(`/api/runs/${OP.runId}/recipes`, { name, params });
        this.recipes = await OP.get(`/api/runs/${OP.runId}/recipes`);
        if (this.sciFields().length) await this.applyToFields(this.sciFields(), { recipe_id: nr.id }, "Exposures"); else this.pending.rec = nr.id;
        OP.toast(`Saved as “${name}”`, "ok");
      } else {
        Object.assign(r, await OP.patch(`/api/recipes/${r.id}`, { params, revision: r.revision }));
        OP.toast(`Saved “${r.name}”`, "ok");
      }
      this.loadEx();
      if (this.selP) this.ptEstimate();
    },
    // time for the selected pointing with its own preset and number of blocks
    ptPreset() {
      if (!this.selP) return null;
      return this.recipes.find((r) => r.id === this.selP.recipe_id) || this.recipes.find((r) => r.is_default) || this.recipes[0] || null;
    },
    async ptEstimate() {
      const r = this.ptPreset(), p = this.selP; if (!r || !p || p.role === "sky") { this.ptEst = null; return; }
      const cfg = this.cfgOf(p);
      const e = await OP.post(`/api/runs/${OP.runId}/recipes/estimate`, { params: r.params, config: cfg ? cfg.params : null, repeats: p.repeats });
      if (this.selP && this.selP.id === p.id) this.ptEst = e;
    },

    // ------------------------------------------------ image
    // Switching targets quickly must never leave the previous target's image (or its WCS) on screen:
    // every request carries a generation number and stale answers are dropped.
    async loadImage() {
      if (!this.selT) return;
      const gen = ++this._gen, t = this.selT;
      OP.setPref("imgPreset", this.imgPreset);
      let [size, ps] = this.imgPreset.split("|");
      if (this.survey === "galex" && +ps < 1) { ps = 1.5; size = Math.round((+size * 0.262) / 1.5); }   // GALEX is ~5" resolution
      const c = this.imgCenter || { ra: t.ra, dec: t.dec };
      const grid = `size=${size}&pixscale=${ps}&ra=${c.ra}&dec=${c.dec}`, own = this.ownName();
      // switching between images of the same field keeps the old one on screen until the new one is ready
      const flip = this.img.wcs && this.img.tid === t.id && this.img.grid === grid;
      if (!flip) this.img = blank();
      if (t.ra == null || t.dec == null) return;
      let meta, url;
      if (own) {
        const f = this.own.find((x) => x.name === own), path = `/api/targets/${t.id}/fits/${encodeURIComponent(own)}`;
        meta = await OP.get(`${path}.json?${grid}`);
        if (gen !== this._gen) return;
        // the pixel values come once per view (and per choice of planes); the picture is made here, see pixels.js
        const sel = meta.cube ? this.planeSel(own, meta.cube) : null;
        const planes = sel ? `&p0=${sel.p0}&p1=${sel.p1}&how=${sel.how}` : "";
        this.imgBusy = true;
        let buf;
        try {
          const r = await fetch(`${path}.f32?${grid}${planes}&v=${f ? f.modified : 0}`);
          if (!r.ok) throw new Error(((await r.json().catch(() => ({}))).error || {}).message || r.statusText);
          buf = await r.arrayBuffer();
        } catch (e) { if (gen === this._gen) { this.imgBusy = false; OP.toast(`Could not read ${own}: ${e.message}`, "error"); } return; }
        if (gen !== this._gen || !this.selT || this.selT.id !== t.id) return;
        this.imgBusy = false;
        const data = new Float32Array(buf);
        if (!RAW || RAW.name !== own) this.levels = null;            // another image: its own levels
        RAW = { name: own, data, nx: meta.wcs.nx, ny: meta.wcs.ny, sorted: OP.pix.sample(data) };
        url = this.ownPicture();
      } else {
        const qs = `${grid}&survey=${this.survey}`;
        meta = await OP.get(`/api/targets/${t.id}/image.json?${qs}`);
        url = `/api/targets/${t.id}/image.png?${qs}&q=${this.qval}`;
        RAW = null;
      }
      if (gen !== this._gen || !this.selT || this.selT.id !== t.id) return;     // a newer request superseded this one
      // your own image keeps its own pixel size, so the same field can be more pixels across than the survey image:
      // when switching, the view is rescaled so that it stays on the same piece of sky
      const k = flip && this.img.wcs ? meta.wcs.nx / this.img.wcs.nx : 1;
      this.img = { wcs: meta.wcs, warnings: meta.warnings, prov: meta.provenance, url, tid: t.id, grid, cube: meta.cube || null };
      if (!flip) this.fit();
      else if (k !== 1) this.vb = { x: this.vb.x * k, y: this.vb.y * k, w: this.vb.w * k, h: this.vb.h * k };
    },
    // ---- your own FITS images
    ownName() { return this.survey.startsWith("own:") ? this.survey.slice(4) : null; },
    surveyKey() { return this.ownName() ? OP.pref("survey", "auto") : this.survey; },        // for charts and the Legacy viewer
    async loadOwn() {
      const t = this.selT; if (!t) return;
      const l = await OP.api("GET", `/api/targets/${t.id}/fits`, undefined, { quiet: true }).catch(() => []);
      if (this.selT === t) { this.own = l.filter((x) => !x.error); this.ownBad = l.filter((x) => x.error); }
    },
    ownIsLinked() { const f = this.own.find((x) => x.name === this.ownName()); return !!(f && f.linked); },
    async ownAdded(last) {
      await this.loadOwn();
      if (!last) return;
      if (this.$refs.addimg) this.$refs.addimg.open = false;
      this.showImage("own:" + last.name);
      OP.toast(`Added ${last.name}. B switches between it and the survey image.`, "ok", 6000);
    },
    // a copy kept in the data folder
    async addOwn(ev) {
      const files = [...ev.target.files]; ev.target.value = ""; if (!files.length) return;
      let last = null;
      for (const f of files) {
        this.ownBusy = `Copying ${f.name} (${f.size > 1e9 ? (f.size / 1e9).toFixed(1) + " GB" : Math.max(1, Math.round(f.size / 1e6)) + " MB"})…`;
        const fd = new FormData(); fd.append("file", f);
        try { last = await OP.api("POST", `/api/targets/${this.selT.id}/fits`, fd); } catch (e) { /* the reason is shown as a message */ }
      }
      this.ownBusy = "";
      await this.ownAdded(last);
    },
    // a file used where it is
    async linkOwn() {
      const path = this.ownPath.trim(); if (!path) return;
      this.ownBusy = "Reading the header…";
      try { const r = await OP.post(`/api/targets/${this.selT.id}/fits/link`, { path }); this.ownPath = ""; this.ownBusy = ""; await this.ownAdded(r); }
      catch (e) { this.ownBusy = ""; }
    },
    async forgetOwn(name) {
      await OP.del(`/api/targets/${this.selT.id}/fits/${encodeURIComponent(name)}`);
      await this.loadOwn();
    },
    async removeOwn() {
      const name = this.ownName(); if (!name) return;
      const linked = this.ownIsLinked();
      const msg = linked ? `Unlink ${name} from ${this.selT.name}? The file itself is not touched.` : `Remove ${name} from ${this.selT.name}? The copy in your data folder is deleted.`;
      if (!(await OP.confirm(msg, { ok: linked ? "Unlink" : "Remove", danger: !linked }))) return;
      await OP.del(`/api/targets/${this.selT.id}/fits/${encodeURIComponent(name)}`);
      this.otherImage = null; this.survey = OP.pref("survey", "auto"); await this.loadOwn(); this.loadImage();
    },
    // ---- the picture of your own image: made here from the pixel values, so the controls answer at once
    // black and white levels: percentiles of what is in view; "lock" keeps the values while you step through planes
    ownLevels() {
      if (this.ownView.lock && this.levels) return this.levels;
      const lo = OP.pix.percentile(RAW.sorted, this.ownView.pmin), hi = OP.pix.percentile(RAW.sorted, this.ownView.pmax);
      return (this.levels = { lo, hi: hi > lo ? hi : lo + 1e-30 });
    },
    ownPicture(quick) {
      const lv = this.ownLevels(), big = Math.max(RAW.nx, RAW.ny);
      const blob = OP.pix.bmp(RAW.data, RAW.nx, RAW.ny, lv.lo, lv.hi, OP.pix.lut(this.ownView.stretch, this.ownView.cmap), quick ? Math.ceil(big / 1400) : 1, 0x050506);
      const old = this._blobUrl; this._blobUrl = URL.createObjectURL(blob);
      if (old) setTimeout(() => URL.revokeObjectURL(old), 2000);
      return this._blobUrl;
    },
    // while a slider moves: a quick picture at reduced size; when it is let go: the full one
    setOwnView(live, keepLevels) {
      if (!keepLevels) this.levels = null;
      if (!live) OP.setPref("ownView", this.ownView);
      if (RAW && this.ownName() === RAW.name && this.img.url) this.img.url = this.ownPicture(live);
    },
    levelText() { const l = this.levels; return l ? `${OP.fmtSig(l.lo)} … ${OP.fmtSig(l.hi)}` : ""; },
    // ---- cubes: which planes are shown (one, or a range combined)
    planeSel(name, cube) {
      const n = cube.planes, s = Object.assign({ p0: 0, p1: n - 1, how: "mean" }, this.cubeSel[name] || {});
      s.p0 = Math.min(Math.max(+s.p0 || 0, 0), n - 1); s.p1 = Math.min(Math.max(+s.p1 || 0, s.p0), n - 1);
      return s;
    },
    curPlanes() { return this.img.cube && this.ownName() ? this.planeSel(this.ownName(), this.img.cube) : null; },
    setPlanes(patch) {
      const name = this.ownName(), c = this.img.cube; if (!name || !c) return;
      const s = Object.assign(this.curPlanes(), patch);
      if (patch.p0 != null && s.p1 < s.p0) s.p1 = s.p0;
      if (patch.p1 != null && s.p0 > s.p1) s.p0 = s.p1;
      this.cubeSel = Object.assign({}, this.cubeSel, { [name]: s }); OP.setPref("cubeSel", this.cubeSel);
      clearTimeout(this._planeT); this._planeT = setTimeout(() => this.loadImage(), 60);
    },
    // one plane at a time: both ends move together
    stepPlane(d) { const s = this.curPlanes(), n = this.img.cube.planes, w = s.p1 - s.p0, p0 = Math.min(Math.max(s.p0 + d, 0), n - 1 - w); this.setPlanes({ p0, p1: p0 + w }); },
    onePlane() { const s = this.curPlanes(); this.setPlanes({ p1: s.p0 }); },
    allPlanes() { this.setPlanes({ p0: 0, p1: this.img.cube.planes - 1 }); },
    planeValue(i) { const c = this.img.cube; return c.first == null ? "" : `${c.label ? c.label + " " : ""}${OP.fmtSig(c.first + i * c.step)}${c.unit ? " " + c.unit : ""}`; },
    planeText() {
      const s = this.curPlanes(), c = this.img.cube; if (!s) return "";
      const one = s.p0 === s.p1;
      return (one ? `plane ${s.p0 + 1} of ${c.planes}` : `planes ${s.p0 + 1}–${s.p1 + 1} of ${c.planes}`) +
        (c.first == null ? "" : one ? ` · ${this.planeValue(s.p0)}` : ` · ${this.planeValue(s.p0)} – ${this.planeValue(s.p1)}`);
    },
    showImage(key) {
      if (key === this.survey) return;
      this.otherImage = this.survey; this.survey = key;
      if (!this.ownName()) OP.setPref("survey", key);
      this.loadImage();
    },
    // switch between the two images last looked at: by default the first of your images and the survey image
    blink() {
      const other = this.otherImage && (this.otherImage.startsWith("own:") ? this.own.some((x) => "own:" + x.name === this.otherImage) : true)
        ? this.otherImage : this.ownName() ? OP.pref("survey", "auto") : this.own.length ? "own:" + this.own[0].name : null;
      if (other) this.showImage(other);
    },
    imgSource() {
      const p = this.img.prov; if (!p) return "";
      if (p.layer === "own") return `${p.name} · ${p.pixscale_arcsec}″/px` + (this.img.cube ? ` · ${this.planeText()}` : "") + (p.shown_arcsec > p.pixscale_arcsec * 1.05 ? ` (shown at ${p.shown_arcsec.toFixed(2)}″/px; choose a smaller field for full resolution)` : "");
      if (p.synthetic) return "no survey image";
      if (p.layer === "galex") return "GALEX FUV+NUV";
      if (p.layer === "sdss") return "SDSS gri";
      return `Legacy ${p.layer.replace("ls-", "").toUpperCase()} ${p.bands.join("")}`;
    },
    legacyLink() {
      if (!this.selT) return "#";
      const c = this.selP || this.selT, pts = this.ptsOf(this.selT.id);
      const zoom = +this.imgPreset.split("|")[1] > 0.6 ? 14 : 15;
      return OP.legacyUrl(c.ra, c.dec, { survey: this.surveyKey(), marks: pts.length ? pts.map((p) => [p.ra, p.dec]) : [[this.selT.ra, this.selT.dec]], zoom });
    },
    centerOnSelection() { if (this.selP) { this.imgCenter = { ra: this.selP.ra, dec: this.selP.dec }; this.loadImage(); } },
    fit() { const w = this.img.wcs; if (!w) return; this.vb = { x: 0, y: 0, w: w.nx, h: w.ny }; this.fitAspect(); },
    fitAspect() {
      const el = this.$refs.viewer; if (!el || !this.img.wcs) return;
      const r = el.clientWidth / Math.max(el.clientHeight, 1);
      const cx = this.vb.x + this.vb.w / 2, cy = this.vb.y + this.vb.h / 2;
      let w = Math.max(this.vb.w, this.vb.h * r), h = w / r;
      if (h < this.vb.h) { h = this.vb.h; w = h * r; }
      this.vb = { x: cx - w / 2, y: cy - h / 2, w, h };
    },
    toggleMeasure() { this.mode = this.mode === "measure" ? "select" : "measure"; this.meas = []; this.measText = ""; },

    // ------------------------------------------------ coordinates
    sky2svg(ra, dec) { const w = this.img.wcs; const [px, py] = T.world2pix(w, ra, dec); return [px + 0.5, w.ny - (py + 0.5)]; },
    svg2sky(x, y) { const w = this.img.wcs; return T.pix2world(w, x - 0.5, w.ny - y - 0.5); },
    evtSvg(e) { const s = this.$refs.svg, pt = s.createSVGPoint(); pt.x = e.clientX; pt.y = e.clientY; const q = pt.matrixTransform(s.getScreenCTM().inverse()); return [q.x, q.y]; },
    pxPerUnit() { const el = this.$refs.viewer; return el ? el.clientWidth / this.vb.w : 1; },
    scalePx() { return this.img.wcs ? (10 / this.img.wcs.pixscale) * this.pxPerUnit() : 0; },

    // ------------------------------------------------ drawing
    poly(corners) { return corners.map(([r, d]) => this.sky2svg(r, d).map((v) => v.toFixed(2)).join(",")).join(" "); },
    overlay() {
      if (!this.img.wcs || !this.defn) return "";
      const sw = 1.6 / this.pxPerUnit(), fs = 11 / this.pxPerUnit();
      const mine = (id) => this.selT && id === this.selT.id;
      let s = "";
      for (const t of this.targets.filter((x) => x.ra != null && (this.layers.others || mine(x.id)) && !(this.layers.solo && this.selP))) {
        const [x, y] = this.sky2svg(t.ra, t.dec), k = 7 / this.pxPerUnit();
        s += `<path d="M${x - k} ${y}h${2 * k}M${x} ${y - k}v${2 * k}" stroke="#fff" stroke-width="${sw * 0.7}" opacity="0.8"/>`;
      }
      // offset-star candidates, numbered as in the list, while that dialog is open
      if (this.os.open) this.os.stars.forEach((st, k) => {
        const [x, y] = this.sky2svg(st.ra, st.dec), hot = this.os.hover === k, rr = (hot ? 11 : 8) / this.pxPerUnit();
        s += `<circle cx="${x}" cy="${y}" r="${rr}" fill="none" stroke="${OP.css("--warn")}" stroke-width="${hot ? sw * 1.6 : sw}"/>
          <text x="${x + rr * 1.3}" y="${y}" fill="${OP.css("--warn")}" font-size="${fs}" dominant-baseline="middle" pointer-events="none" style="paint-order:stroke;stroke:#000;stroke-width:${fs * 0.25}px">${k + 1}</text>`;
      });
      const solo = this.layers.solo && this.selP ? this.selP.id : null;       // only the selected pointing, to acquire on
      for (const p of this.pts.filter((x) => (this.layers.others || mine(x.target_id)) && (!solo || x.id === solo || x.offset_for_id === solo))) {
        const t = this.targets.find((x) => x.id === p.target_id); if (!t) continue;
        if (p.role === "offset") {                             // an offset star: a ring on the star and a line to where it leads
          const [x, y] = this.sky2svg(p.ra, p.dec), sel = this.selP && this.selP.id === p.id, rr = 8 / this.pxPerUnit(), col = OP.css("--warn");
          const ref = this.pts.find((q) => q.id === p.offset_for_id) || (p.raoffset != null ? t : null);
          if (ref && ref.ra != null) { const [rx, ry] = this.sky2svg(ref.ra, ref.dec); s += `<line x1="${x}" y1="${y}" x2="${rx}" y2="${ry}" stroke="${col}" stroke-width="${sw * 0.7}" stroke-dasharray="${4 * sw} ${3 * sw}" pointer-events="none"/>`; }
          s += `<circle data-pid="${p.id}" cx="${x}" cy="${y}" r="${rr}" fill="${col}" fill-opacity="${sel ? 0.35 : 0.12}" stroke="${col}" stroke-width="${sel ? sw * 1.5 : sw}" style="cursor:move"/>`;
          if (this.layers.labels) s += `<text x="${x + rr * 1.3}" y="${y}" fill="${col}" font-size="${fs}" dominant-baseline="middle" pointer-events="none" style="paint-order:stroke;stroke:#000;stroke-width:${fs * 0.25}px">${OP.esc(p.name.split("_").pop())}</text>`;
          continue;
        }
        // guider view: the three slicers on this pointing, as on the KCWI guider display (the pointing's own one stays filled)
        if (this.layers.guider) for (const [name, sl] of Object.entries(this.defn.slicers)) {
          if (name === this.slicerOf(p)) continue;
          const g = OP.footprint(this.defn, p.ra, p.dec, p.pa, name, false);
          s += `<polygon points="${this.poly(g.corners)}" fill="none" stroke="#fff" stroke-opacity="0.75" stroke-width="${sw * 0.7}" stroke-dasharray="${3 * sw} ${2 * sw}" pointer-events="none"/>`;
          const top = g.corners[0], [tx, ty] = this.sky2svg(top[0], top[1]);
          if (this.layers.labels && this.selP && this.selP.id === p.id) s += `<text x="${tx}" y="${ty}" fill="#fff" fill-opacity="0.8" font-size="${fs * 0.8}" pointer-events="none" style="paint-order:stroke;stroke:#000;stroke-width:${fs * 0.2}px">${OP.esc(name)}</text>`;
        }
        const fp = OP.footprint(this.defn, p.ra, p.dec, p.pa, this.slicerOf(p), this.layers.slices);
        const sel = this.selP && this.selP.id === p.id, col = p.role === "sky" ? OP.css("--sky") : OP.color(t.color);
        s += `<polygon data-pid="${p.id}" points="${this.poly(fp.corners)}" fill="${col}" fill-opacity="${sel ? 0.16 : 0.04}" stroke="${col}" stroke-width="${sel ? sw * 1.5 : sw}" ${p.role === "sky" ? `stroke-dasharray="${6 * sw} ${4 * sw}"` : ""} style="cursor:move"/>`;
        if (this.layers.slices) for (const sl of fp.slices) s += `<polygon points="${this.poly(sl)}" fill="none" stroke="#fff" stroke-opacity="0.35" stroke-width="${sw * 0.4}" pointer-events="none"/>`;
        const [cx, cy] = this.sky2svg(p.ra, p.dec);
        if (this.layers.labels) s += `<text x="${cx}" y="${cy}" fill="${col}" font-size="${fs}" text-anchor="middle" dominant-baseline="middle" pointer-events="none" style="paint-order:stroke;stroke:#000;stroke-width:${fs * 0.25}px">${OP.esc(p.name.split("_").pop())}</text>`;
        if (sel) {
          const L = this.defn.geometry.slice_length_arcsec;
          const h = OP.offsetBy(p.ra, p.dec, (L / 2 + 4) * Math.sin(p.pa * Math.PI / 180), (L / 2 + 4) * Math.cos(p.pa * Math.PI / 180));
          const [hx, hy] = this.sky2svg(h[0], h[1]);
          s += `<line x1="${cx}" y1="${cy}" x2="${hx}" y2="${hy}" stroke="${col}" stroke-width="${sw * 0.8}" pointer-events="none"/>`;
          s += `<circle data-rot="${p.id}" cx="${hx}" cy="${hy}" r="${6 / this.pxPerUnit()}" fill="${col}" stroke="#000" stroke-width="${sw * 0.5}" style="cursor:grab"/>`;
        }
      }
      for (const m of [...this.mos.preview, ...this.regPolys()]) s += `<polygon points="${this.poly(m)}" fill="none" stroke="#fff" stroke-dasharray="${5 * sw} ${3 * sw}" stroke-width="${sw}" pointer-events="none"/>`;
      if (this.meas.length) {
        const a = this.sky2svg(...this.meas[0]), b = this.meas[1] ? this.sky2svg(...this.meas[1]) : a;
        s += `<line x1="${a[0]}" y1="${a[1]}" x2="${b[0]}" y2="${b[1]}" stroke="${OP.css("--warn")}" stroke-width="${sw}"/>`;
      }
      return s;
    },
    compass() {
      if (!this.img.wcs) return "";
      const c = this.svg2sky(this.vb.x + this.vb.w / 2, this.vb.y + this.vb.h / 2);
      const dir = (e, n) => { const p0 = this.sky2svg(c[0], c[1]), q = OP.offsetBy(c[0], c[1], e, n), p1 = this.sky2svg(q[0], q[1]); const dx = p1[0] - p0[0], dy = p1[1] - p0[1], L = Math.hypot(dx, dy); return [24 * dx / L, 24 * dy / L]; };
      const [nx, ny] = dir(0, 5), [ex, ey] = dir(5, 0);
      const a = (x, y, l) => `<line x1="0" y1="0" x2="${x}" y2="${y}" stroke="#fff" stroke-width="1.6"/><text x="${x * 1.32}" y="${y * 1.32}" fill="#fff" font-size="11" text-anchor="middle" dominant-baseline="middle">${l}</text>`;
      return a(nx, ny, "N") + a(ex, ey, "E");
    },
    paTitle() {
      const g = this.defn && this.defn.geometry; if (!g) return "";
      return `Direction of the ${g.slice_length_arcsec}″ slice axis, degrees east of north; written to the starlist as rotdest with rotmode=pa.`;
    },

    // ------------------------------------------------ mouse
    down(e) {
      if (!this.img.wcs) return;
      const [x, y] = this.evtSvg(e), sky = this.svg2sky(x, y), tgt = e.target;
      if (this.mode === "measure") { this.meas = [sky]; this.drag = { kind: "measure" }; return; }
      const rot = tgt.getAttribute && tgt.getAttribute("data-rot"), pid = tgt.getAttribute && tgt.getAttribute("data-pid");
      if (rot) { this.drag = { kind: "rot", before: this.snap() }; return; }
      if (pid) {
        const p = this.pts.find((q) => q.id === +pid);
        if (!this.selT || p.target_id !== this.selT.id) { const t = this.targets.find((q) => q.id === p.target_id); if (t) this.switchTo(t).then(() => this.selT === t && this.selectPointing(p)); return; }
        this.selectPointing(p);
        if (p.locked) { OP.toast(`${p.name} is locked`); return; }
        this.drag = { kind: "move", start: sky, ra0: p.ra, dec0: p.dec, before: this.snap() }; return;
      }
      this.drag = { kind: "pan", sx: e.clientX, sy: e.clientY, vb: Object.assign({}, this.vb) };
    },
    move(e) {
      if (!this.img.wcs) return;
      const [x, y] = this.evtSvg(e), sky = this.svg2sky(x, y);
      let h = `${OP.fmtRA(sky[0], 2)} ${OP.fmtDec(sky[1], 1)}`;
      if (this.selT && this.selT.ra != null) { const [de, dn] = OP.offsetOf(this.selT.ra, this.selT.dec, sky[0], sky[1]); h += `  ·  ${de.toFixed(1)}″E ${dn.toFixed(1)}″N of ${this.selT.name}`; }
      this.hud = h;
      const d = this.drag; if (!d) return;
      if (d.kind === "pan") { const k = this.vb.w / this.$refs.viewer.clientWidth; this.vb = Object.assign({}, d.vb, { x: d.vb.x - (e.clientX - d.sx) * k, y: d.vb.y - (e.clientY - d.sy) * k }); }
      else if (d.kind === "move") {
        const [a, b] = OP.offsetOf(d.ra0, d.dec0, d.start[0], d.start[1]), [c, f] = OP.offsetOf(d.ra0, d.dec0, sky[0], sky[1]);
        const n = OP.offsetBy(d.ra0, d.dec0, c - a, f - b); this.selP.ra = n[0]; this.selP.dec = n[1]; this.refreshOffsets();
      } else if (d.kind === "rot") {
        const [xi, eta] = OP.offsetOf(this.selP.ra, this.selP.dec, sky[0], sky[1]);
        let pa = (Math.atan2(xi, eta) * 180 / Math.PI + 360) % 360; if (e.shiftKey) pa = Math.round(pa / 5) * 5;
        this.selP.pa = +pa.toFixed(2);
      } else if (d.kind === "measure") { this.meas = [this.meas[0], sky]; this.updateMeas(); }
    },
    up() {
      const d = this.drag; this.drag = null; if (!d) return;
      if (d.kind === "move" || d.kind === "rot") { this.pushUndo(d.before); this.commitGeom(); }
    },
    wheel(e) {
      if (!this.img.wcs) return;
      const [x, y] = this.evtSvg(e), k = Math.exp(e.deltaY * 0.0015);
      const w = Math.min(Math.max(this.vb.w * k, 20), Math.max(8000, 2 * this.img.wcs.nx)), h = w * this.vb.h / this.vb.w;
      this.vb = { x: x - (x - this.vb.x) * (w / this.vb.w), y: y - (y - this.vb.y) * (h / this.vb.h), w, h };
    },
    updateMeas() {
      const [a, b] = this.meas; if (!b) return;
      const [xi, eta] = OP.offsetOf(a[0], a[1], b[0], b[1]);
      const sep = Math.hypot(xi, eta), pa = (Math.atan2(xi, eta) * 180 / Math.PI + 360) % 360;
      const kpc = this.selT && this.selT.distance_mpc ? ` · ${(sep * this.selT.distance_mpc / 206.265).toFixed(2)} kpc` : "";
      this.measText = `${sep.toFixed(2)}″ at PA ${pa.toFixed(1)}°${kpc}`;
    },
    refreshOffsets() { if (this.selT && this.selP) { const [e, n] = OP.offsetOf(this.selT.ra, this.selT.dec, this.selP.ra, this.selP.dec); this.selP.east_arcsec = e; this.selP.north_arcsec = n; } },

    // ------------------------------------------------ keyboard
    key(e) {
      const tag = e.target.tagName; if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
      const cmd = e.ctrlKey || e.metaKey, k = e.key.toLowerCase();
      if (cmd && k === "z") { e.preventDefault(); return e.shiftKey ? this.redo() : this.undo(); }
      if (cmd && k === "y") { e.preventDefault(); return this.redo(); }
      if (cmd || e.altKey) return;
      if (k === "n") return this.goTarget(1);
      if (k === "p") return this.goTarget(-1);
      if (k === "t") { e.preventDefault(); return this.openSw(); }
      if (k === "f") return this.fit();
      if (k === "m") return this.toggleMeasure();
      if (k === "b") return this.blink();
      if (e.key === "Escape" && this.reg.show) return this.closeReg();
      if (e.key === "Escape" && !this.sw.open) { if (this.mos.show) { this.mos.show = false; this.mos.preview = []; } else if (this.selP) this.closePointing(); return; }
      if (!this.selP) return;
      if (k === "d") return this.duplicate();
      if (this.selP.locked) return;
      const st = e.shiftKey ? 5 : 0.5, mv = { ArrowLeft: [st, 0], ArrowRight: [-st, 0], ArrowUp: [0, st], ArrowDown: [0, -st] }[e.key];
      if (mv) { e.preventDefault(); this.pushUndo(this.snap()); const n = OP.offsetBy(this.selP.ra, this.selP.dec, mv[0], mv[1]); this.selP.ra = n[0]; this.selP.dec = n[1]; this.refreshOffsets(); this.commitSoon(); }
      if ("[]{}".includes(e.key)) { this.pushUndo(this.snap()); const s = (e.shiftKey ? 15 : 1) * (e.key === "]" || e.key === "}" ? 1 : -1); this.selP.pa = ((this.selP.pa + s) % 360 + 360) % 360; this.commitSoon(); }
    },

    // ------------------------------------------------ saving and undo
    snap() { return this.selP ? { id: this.selP.id, ra: this.selP.ra, dec: this.selP.dec, pa: this.selP.pa } : null; },
    pushUndo(s) { if (s) { this.undoStack.push(s); this.redoStack = []; if (this.undoStack.length > 100) this.undoStack.shift(); } },
    async restore(s, into) {
      const p = this.pts.find((q) => q.id === s.id); if (!p) return;
      into.push({ id: p.id, ra: p.ra, dec: p.dec, pa: p.pa });
      Object.assign(p, { ra: s.ra, dec: s.dec, pa: s.pa }); this.selectPointing(p); this.refreshOffsets(); await this.commitGeom();
    },
    async undo() { const s = this.undoStack.pop(); if (s) await this.restore(s, this.redoStack); },
    async redo() { const s = this.redoStack.pop(); if (s) await this.restore(s, this.undoStack); },
    commitSoon: OP.debounce(function () { this.commitGeom(); }, 400),
    async commitGeom() { if (this.selP) await this.save({ ra: this.selP.ra, dec: this.selP.dec, pa: this.selP.pa }); },
    async save(fields) {
      const p = this.selP; if (!p) return;
      try { await this.patchPt(p, fields); this.refreshSl(); } catch (e) { if (e.status === 409) await this.reload(); }
    },
    async saveSetup(fields) { await this.save(fields); this.ptEstimate(); this.loadEx(); },
    async reload() {
      const id = this.selP && this.selP.id; this.pts = await OP.get(`/api/runs/${OP.runId}/pointings`);
      this.selP = this.pts.find((p) => p.id === id) || null;
    },
    setRaDec(ra, dec) {
      const r = ra != null ? OP.parseSexa(ra, !/^[-+]?\d+(\.\d+)?$/.test(ra.trim())) : this.selP.ra;
      const d = dec != null ? OP.parseSexa(dec, false) : this.selP.dec;
      this.pushUndo(this.snap()); this.selP.ra = r; this.selP.dec = d; this.refreshOffsets(); this.commitGeom();
    },
    setPa(v) { this.pushUndo(this.snap()); this.selP.pa = ((+v % 360) + 360) % 360; this.commitGeom(); },

    // ------------------------------------------------ pointings: add, copy, delete, sky
    async addPointing(role) {
      const t = this.selT; if (!t) return;
      if (t.ra == null || t.dec == null) return OP.toast("Give the target coordinates first (Details)", "error");
      const first = this.fieldsOf()[0];
      const body = Object.assign({ role, pa: this.selP ? this.selP.pa : first ? first.pa : 0 }, this.setupForNew(role));
      if (role === "sky") Object.assign(body, { east_arcsec: 60, north_arcsec: 0 });
      else if (first) Object.assign(body, { east_arcsec: 0, north_arcsec: this.defn.geometry.slice_length_arcsec });
      const sci = this.selP && this.selP.role === "science" ? this.selP : null;
      const p = await OP.post(`/api/targets/${t.id}/pointings`, body);
      if (role === "sky" && sci) await OP.post(`/api/pointings/${sci.id}/sky`, { sky_id: p.id });
      await this.reload(); this.selectPointing(this.pts.find((q) => q.id === p.id)); this.loadOv(false);
    },
    async duplicate() {
      if (!this.selP) return; const L = this.defn.geometry.slice_length_arcsec, a = this.selP.pa * Math.PI / 180;
      const p = await OP.post(`/api/pointings/${this.selP.id}/duplicate`, { east_arcsec: L * Math.sin(a), north_arcsec: L * Math.cos(a) });
      await this.reload(); this.selectPointing(this.pts.find((q) => q.id === p.id)); this.loadOv(false);
    },
    async remove() {
      await this.loadSched();                                    // the schedule may have changed in another tab
      const placed = this.schedOf(this.selP).placed;
      const msg = `Delete ${this.selP.name}?` + (placed.length ? `\n\n${this.selT.name} stays on the schedule (${this.schedWords(placed)}) with its other pointings.` : "");
      if (!(await OP.confirm(msg, { ok: "Delete", danger: true }))) return;
      await OP.del(`/api/pointings/${this.selP.id}`); this.closePointing(); await this.reload(); this.loadOv(false); this.loadSched();
    },
    skyCandidates() { return this.pts.filter((p) => p.role === "sky" && !(this.selP.sky_ids || []).includes(p.id)); },
    sepTo(id) { const q = this.pts.find((x) => x.id === id); if (!q || !this.selP) return ""; const [e, n] = OP.offsetOf(this.selP.ra, this.selP.dec, q.ra, q.dec); const s = Math.hypot(e, n); return s > 120 ? (s / 60).toFixed(1) + "′" : s.toFixed(0) + "″"; },
    async link(id) { if (!id) return; await OP.post(`/api/pointings/${this.selP.id}/sky`, { sky_id: +id }); await this.reload(); this.refreshSl(); },
    async unlink(sid) { await OP.del(`/api/pointings/${this.selP.id}/sky/${sid}`); await this.reload(); },
    // the Keck starlist line for this pointing, exactly as it is exported
    slUrl(p, extra = "") { return `/api/pointings/${p.id}/starlist?style=${OP.pref("starlistStyle", "keck")}${extra}`; },
    async refreshSl() {
      const p = this.selP; if (!p) return;
      const r = await OP.api("GET", this.slUrl(p), undefined, { quiet: true }).catch(() => null);
      if (r && this.selP === p) this.slLine = r.lines[0] || "";
    },
    async copySl(which) {
      const p = this.selP; if (!p) return;
      const r = await OP.get(this.slUrl(p, which === "sky" ? "&sky=true" : which === "target" ? "&target=true" : ""));
      const what = which === "target" ? `${r.lines.length} lines for ${this.selT.name}` : which === "sky" ? `${p.name} + ${r.lines.length - 1} sky` : p.name;
      await OP.copy(r.lines.join("\n") + "\n", `Starlist copied: ${what}`);
    },

    // ------------------------------------------------ DS9 regions as pointings (preview, then create)
    openReg() {
      if (this.selT.ra == null) return OP.toast("Give the target coordinates first (Details)", "error");
      const c = this.setupCfgId();
      this.reg = { show: true, text: "", file: "", items: [], warnings: [], cfg: c === "mixed" || !c ? this.defaultCfgId() : c, error: "", busy: false };
    },
    closeReg() { this.reg.show = false; this.reg.items = []; },
    async regFile(ev) {
      const f = ev.target.files[0]; ev.target.value = ""; if (!f) return;
      this.reg.file = f.name; this.reg.text = await f.text(); this.regRead();
    },
    async regRead() {
      this.reg.error = ""; this.reg.items = []; this.reg.warnings = [];
      if (!this.reg.text.trim()) return;
      try {
        const r = await OP.api("POST", `/api/targets/${this.selT.id}/regions/preview`, { text: this.reg.text }, { quiet: true });
        // far-away regions and bare centers start unticked: usually another target, or a marker
        this.reg.items = r.items.map((it, i) => Object.assign(it, { i, on: it.shape !== "point" && it.shape !== "circle" && !(it.sep_arcsec > 600) }));
        this.reg.warnings = r.warnings;
        if (!r.items.length) this.reg.error = "No box, polygon, circle or point regions were found in that file.";
      } catch (e) { this.reg.error = (e && e.message) || "That file could not be read."; }
    },
    regCfg() { return this.configs.find((c) => c.id === this.reg.cfg) || null; },
    regSlicer() { const c = this.regCfg(); return (c && c.params.slicer) || "medium"; },
    regOn() { return this.reg.items.filter((it) => it.on); },
    regPolys() {
      if (!this.reg.show || !this.defn) return [];
      return this.regOn().map((it) => OP.footprint(this.defn, it.ra, it.dec, it.pa, this.regSlicer()).corners);
    },
    regMismatch() {            // regions drawn for another slicer than the chosen setup's
      const sl = this.regSlicer(), n = this.regOn().filter((it) => it.slicer && it.slicer !== sl).length;
      return n ? `${n} region${n === 1 ? " was" : "s were"} drawn for another slicer; the pointing${n === 1 ? "" : "s"} will use this setup's ${sl} slicer.` : "";
    },
    async regImport() {
      const items = this.regOn().map((it) => ({ ra: it.ra, dec: it.dec, pa: it.pa, role: it.role, name: it.label }));
      if (!items.length) return;
      this.reg.busy = true;
      try {
        const made = await OP.post(`/api/targets/${this.selT.id}/pointings/import`, Object.assign({ items, configuration_id: this.reg.cfg }, (({ recipe_id }) => (recipe_id ? { recipe_id } : {}))(this.setupForNew("science"))));
        this.closeReg(); await this.reload(); this.loadOv(false); this.loadSched();
        OP.toast(`Added ${made.length} pointing${made.length === 1 ? "" : "s"}`, "ok");
      } finally { this.reg.busy = false; }
    },

    // ------------------------------------------------ mosaic (preview, then create)
    openMosaic() { Object.assign(this.mos, { show: true, pa: this.selP.pa }); this.mosPreview(); },
    mosCenters() {
      const p = this.selP, m = this.mos, L = this.defn.geometry.slice_length_arcsec, W = this.defn.slicers[this.slicerOf(p)].across_arcsec;
      const a = m.pa * Math.PI / 180, u = [Math.sin(a), Math.cos(a)], v = [Math.cos(a), -Math.sin(a)], out = [];
      for (let i = 0; i < m.n_along; i++) for (let j = 0; j < m.n_across; j++) {
        const da = (i - (m.n_along - 1) / 2) * (L - m.overlap), db = (j - (m.n_across - 1) / 2) * (W - m.overlap);
        out.push([da * u[0] + db * v[0], da * u[1] + db * v[1]]);
      }
      return out;
    },
    mosPreview() {
      if (!this.mos.show || !this.selP) { this.mos.preview = []; return; }
      this.mos.preview = this.mosCenters().map(([e, n]) => { const c = OP.offsetBy(this.selP.ra, this.selP.dec, e, n); return OP.footprint(this.defn, c[0], c[1], this.mos.pa, this.slicerOf(this.selP)).corners; });
    },
    async makeMosaic() {
      const p = this.selP, cs = this.mosCenters();
      let made = 0;
      for (const [e, n] of cs) {
        if (Math.hypot(e, n) < 1e-6) { await this.patchPt(p, { pa: this.mos.pa }); continue; }
        made++;
        const c = OP.offsetBy(p.ra, p.dec, e, n);
        await OP.post(`/api/targets/${p.target_id}/pointings`, { ra: c[0], dec: c[1], pa: this.mos.pa, role: "science", configuration_id: p.configuration_id, recipe_id: p.recipe_id, repeats: p.repeats });
      }
      this.mos.show = false; this.mos.preview = []; await this.reload(); this.loadOv(false);
      OP.toast(`Created ${made} pointing${made === 1 ? "" : "s"}`, "ok");
    },
  };
}
