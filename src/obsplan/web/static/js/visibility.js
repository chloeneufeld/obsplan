function toLocalISO(isoUtc, tz) {
  const d = new Date(isoUtc);
  const p = Object.fromEntries(new Intl.DateTimeFormat("en-CA", { timeZone: tz, year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" }).formatToParts(d).map((x) => [x.type, x.value]));
  return `${p.year}-${p.month}-${p.day} ${p.hour}:${p.minute}:${p.second}`;
}

function visPage() {
  const quick = !OP.runId;
  const run = OP.run || { nights: [], constraints: {} };
  const params = new URLSearchParams(location.search);
  return {
    run, quick, v: {}, tab: "airmass", text: OP.pref("quickTargets", "NGC4214 12:15:39.2 +36:19:37\nNGC4449 12:28:11.1 +44:05:37"),
    site: OP.pref("quickSite", "keck2"), nightKey: params.get("date") ? "custom" : params.get("night") || (OP.ctx().night_id ? String(OP.ctx().night_id) : (run.nights[0] ? String(run.nights[0].id) : "custom")),
    ymode: OP.pref("visMode", "airmass"),
    customDate: params.get("date") || new Date(Date.now() - 12 * 3600e3).toLocaleDateString("en-CA", { timeZone: OP.siteZone }), maxAm: run.constraints.max_airmass || 2.0,
    twilight: run.constraints.twilight || "nautical", moonSep: run.constraints.min_moon_sep_deg || 0, showStd: false,
    shown: {}, cursor: 0, sortKey: "transit", tz: "HST", blocks: [],
    cal: { start: (run.nights[0] && run.nights[0].date) || new Date().toISOString().slice(0, 10), days: 14, every: 1, data: null, busy: false },
    async init() {
      await this.load(); window.addEventListener("resize", () => this.plot()); this.$watch("$store.time", () => this.plot());
      document.addEventListener("op-vis-list", () => { if (this.syncList()) this.plot(); });
      document.addEventListener("op-ctx", (e) => {
        if (e.detail.night_id && String(e.detail.night_id) !== this.nightKey) { this.nightKey = String(e.detail.night_id); this.load(); }
        else if ("target_id" in e.detail) { this.focusCtx(); this.plot(); }
      });
    },
    // ------------------------------------------------ date navigation (run nights as tabs, any date with ◀ ▶)
    todayLocal() { return new Date(Date.now() - 12 * 3600e3).toLocaleDateString("en-CA", { timeZone: OP.siteZone }); },
    currentDate() {
      if (this.nightKey !== "custom") { const n = run.nights.find((x) => String(x.id) === this.nightKey); if (n) return n.date; }
      return this.customDate;
    },
    setDate(d) {
      if (!d) return;
      const n = run.nights.find((x) => x.date === d);
      if (n) { this.nightKey = String(n.id); } else { this.nightKey = "custom"; this.customDate = d; }
      if (!quick) {
        const u = new URLSearchParams(location.search); u.delete("night"); u.delete("date");
        if (n) u.set("night", n.id); else u.set("date", d);
        history.replaceState(null, "", `${location.pathname}?${u}`);
      }
      this.load();
    },
    goNight(id) { this.setDate(run.nights.find((x) => x.id === id).date); },
    shiftDate(k) { const d = new Date(this.currentDate() + "T12:00:00Z"); d.setUTCDate(d.getUTCDate() + k); this.setDate(d.toISOString().slice(0, 10)); },
    setMode(m) { this.ymode = m; OP.setPref("visMode", m); this.$nextTick(() => this.plot()); },
    limitNote() {
      const L = this.v.limits; if (!L) return "";
      return `${this.v.site === "keck2" ? "Keck II" : OP.siteShort || "Telescope"} pointing limits: ${L.text}. Faded dotted lines: below the limit, not reachable. ▲/▼ mark where a target comes within / goes out of reach.`;
    },
    ctxName() { if (quick) return null; const t = (this.v.targets || []).find((x) => x.id === OP.ctx().target_id); return t ? t.name : null; },
    saveText() { OP.setPref("quickTargets", this.text); },
    focusCtx() { const n = this.ctxName(); if (n) this.shown[n] = true; },
    async load() {
      if (quick) return this.loadQuick();
      const body = { max_airmass: this.maxAm, twilight: this.twilight, min_moon_sep_deg: this.moonSep,
        kinds: this.showStd ? ["science", "standard"] : ["science"] };
      if (this.nightKey === "custom") body.date = this.customDate; else body.night_id = +this.nightKey;
      const key = this.nightKey + "|" + this.customDate;
      if (this._lastKey !== key) { this.shown = {}; this._lastKey = key; }
      this.blocks = [];
      if (this.nightKey !== "custom") {
        const all = await OP.get(`/api/runs/${OP.runId}/blocks`);
        this.blocks = all.filter((b) => b.night_id === +this.nightKey && b.start_utc);
      }
      this.v = await OP.post(`/api/runs/${OP.runId}/visibility`, body);
      this.tz = this.v.timezone === "Pacific/Honolulu" ? "HST" : this.v.timezone;
      // default selection: targets scheduled tonight; otherwise the 15 best-placed observable targets
      const sched = new Set(this.blocks.map((b) => b.target_name || b.standard_name).filter(Boolean));
      // standards chosen for this night are always shown
      this.v.targets.forEach((t) => { if (t.standard_name && sched.has(t.name)) this.shown[t.name] = true; });
      const best = this.v.targets.filter((t) => t.usable_hours > 0).sort((a, b) => (a.priority ?? 3) - (b.priority ?? 3) || b.usable_hours - a.usable_hours).slice(0, 15).map((t) => t.name);
      const fresh = Object.keys(this.shown).length === 0;
      this.v.targets.forEach((t) => { if (fresh || !(t.name in this.shown)) this.shown[t.name] = sched.size ? sched.has(t.name) : best.includes(t.name); });
      const mid = this.v.times_utc.findIndex((x) => x >= this.v.night.midnight.utc);
      this.cursor = mid > 0 ? mid : 0;
      const want = +new URLSearchParams(location.search).get("target");
      if (want && want !== OP.ctx().target_id) Alpine.store("ctx").set({ target_id: want });
      this.focusCtx();
      this.syncList();
      if (this.nightKey !== "custom" && +this.nightKey !== OP.ctx().night_id) Alpine.store("ctx").set({ night_id: +this.nightKey });
      this.$nextTick(() => this.plot());
    },
    async loadQuick() {
      OP.setPref("quickSite", this.site);
      // "site time" on this page is the time at the observatory chosen here
      const s = (window.OP_SITES || []).find((x) => x.key === this.site);
      if (s && OP.siteZone !== s.timezone) { OP.siteZone = s.timezone; OP.siteLon = s.longitude_deg; OP.siteShort = s.short; Alpine.store("time").site = s.key; }
      const v = await OP.post("/api/visibility", { text: this.text, date: this.currentDate(), site: this.site, max_airmass: this.maxAm,
        twilight: this.twilight, min_moon_sep_deg: this.moonSep });
      this.v = v; if (!v.times_utc) { this.$nextTick(() => this.plot()); return; }
      v.targets.forEach((t) => { if (!(t.name in this.shown)) this.shown[t.name] = true; });
      const mid = v.times_utc.findIndex((x) => x >= v.night.midnight.utc); this.cursor = mid > 0 ? mid : 0;
      this.$nextTick(() => this.plot());
    },
    nightLine() {
      const n = this.v.night; if (!n) return "";
      const T = (x) => OP.t(x.utc);
      return `Sunset ${T(n.sunset)} · 12° ${T(n.nautical[0])}–${T(n.nautical[1])} · 18° ${T(n.astronomical[0])}–${T(n.astronomical[1])} · sunrise ${T(n.sunrise)} ${OP.tzLabel(n.midnight.utc)} · Moon ${Math.round(n.moon_illumination * 100)}% · LST at midnight ${n.lst_midnight_h.toFixed(2)} h`;
    },
    sorted() {
      const k = this.sortKey, ts = (this.v.targets || []).slice();
      const key = { transit: (t) => t.transit_utc || "9", name: (t) => t.name, hours: (t) => -t.usable_hours, priority: (t) => t.priority ?? 9 }[k];
      return ts.sort((a, b) => (key(a) > key(b) ? 1 : key(a) < key(b) ? -1 : 0));
    },
    // on the Targets page the list decides what is plotted (its filters, or the ticked rows)
    syncList() {
      if (!OP.visList || !this.v.targets) return false;
      const L = OP.visList(), want = new Set(L.names);
      this.v.targets.forEach((t) => { this.shown[t.name] = t.standard_name ? this.showStd : want.has(t.name); });
      return true;
    },
    listNote() {
      if (!OP.visList) return "";
      const L = OP.visList();
      return L.names.length === L.listed ? `all ${L.listed} targets · the eye in each row shows or hides its curve`
        : `${L.names.length} of ${L.listed} targets · the eye in each row shows or hides its curve`;
    },
    selAll(on) { (this.v.targets || []).forEach((t) => (this.shown[t.name] = on)); this.plot(); },
    amAt(t) { const a = t.airmass[this.cursor]; return a == null || a > 9 ? "—" : a.toFixed(2); },
    statusAt(t) {
      const i = this.cursor; if (t.ok[i]) return { l: "Observable", c: "ok" };
      const sun = this.v.sun_alt[i], lim = { sunset: -0.833, civil: -6, nautical: -12, astronomical: -18 }[this.twilight];
      if (sun > lim) return { l: "Twilight", c: "faint" };
      const a = t.altitude[i]; if (a == null || a < 0) return { l: "Down", c: "faint" };
      const elLim = t.limit_el && t.limit_el[i] != null ? t.limit_el[i] : 18;
      if (a < elLim) return { l: "Below limit", c: "faint" };
      return { l: "Airmass too high", c: "warn" };
    },
    cursorLabel() {
      const u = this.v.times_utc; if (!u) return ""; const iso = u[this.cursor];
      const other = OP.timeState().mode === "site" ? OP.t(iso, { zone: "UTC", label: true }) : OP.t(iso, { zone: OP.siteZone, label: true });
      return `${OP.t(iso, { label: true })} · ${other} · LST ${OP.fmtHours(OP.lst(new Date(iso), OP.siteLon)).slice(0, 5)}`;
    },
    plotOpts() {
      return { mode: this.ymode, maxAm: this.maxAm, show: (t) => this.shown[t.name], focus: this.ctxName(), blocks: this.blocks, cursor: this.cursor,
               cursorEl: document.getElementById("vcursor"),
               onClick: (i) => { this.cursor = i; this.moveCursor(); },
               // run targets only: a click on a curve highlights the target (here and in the list), a click on its name opens its page
               onPick: quick ? null : (t) => { if (t.id) { Alpine.store("ctx").set({ target_id: t.id, pointing_id: null }); document.dispatchEvent(new CustomEvent("op-vis-pick", { detail: t.id })); } },
               onLabel: quick ? null : (t) => { if (t.id) location.href = `/runs/${OP.runId}/targets/${t.id}`; } };
    },
    moveCursor() { const el = document.getElementById("amplot"); if (el && el.data) Plotly.relayout(el, { shapes: OP.visShapes(this.v, this.plotOpts()) }); },
    plot() {
      const el = document.getElementById("amplot"); if (!el || !this.v.targets || this.tab !== "airmass") return;
      OP.visPlot(el, this.v, this.plotOpts());
    },
    skySvg() { return OP.skySvg(this.v, this.plotOpts()); },
    async loadCal() {
      this.cal.busy = true;
      try {
        this.cal.data = quick
          ? await OP.post("/api/calendar", { text: this.text, site: this.site, start: this.cal.start, days: this.cal.days, every: this.cal.every, max_airmass: this.maxAm, twilight: this.twilight })
          : await OP.post(`/api/runs/${OP.runId}/calendar`, { start: this.cal.start, days: this.cal.days, every: this.cal.every, max_airmass: this.maxAm });
      }
      finally { this.cal.busy = false; }
    },
  };
}
