(function () {
  "use strict";

  // MRStash Sourcerer: a wand button in Stash's navbar opens a modal with two tabs.
  //   Civitai Info  fill scenes from Civitai Collection Sync's .json sidecars: options,
  //                 a preview of every change, then apply all or a selection.
  //   Folder Tags   tag everything under a library folder; saved rules tag new files on scan.
  // The Python side (MRStashSourcerer.py) does the Civitai work as plugin tasks and writes
  // civitai_status.json / civitai_report.json into assets/, which this polls.

  const PLUGIN_ID = "MRStashSourcerer";
  const SANITIZE_ID = "MRStashSanitize";
  const RULES_SETTING = "folder_tag_rules";
  const BULK_CHUNK = 200;

  const PluginApi = window.PluginApi;
  const React = window.React || PluginApi.React;
  const ReactDOM = window.ReactDOM || PluginApi.ReactDOM;
  const { useState, useEffect, useRef } = React;
  const ce = React.createElement;

  const LOG  = (...a) => console.log("[MRStashSourcerer]",  ...a);
  const WARN = (...a) => console.warn("[MRStashSourcerer]", ...a);

  // ── GraphQL / plugin plumbing ─────────────────────────────────────────────────

  async function gqlQuery(query, variables) {
    const res = await fetch("/graphql", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ query, variables }),
    });
    const json = await res.json();
    if (json.errors) throw new Error(json.errors[0].message);
    return json.data;
  }

  async function runPluginTask(taskName, args) {
    const list = Object.entries(args || {}).map(([key, v]) => ({ key, value: { str: String(v) } }));
    await gqlQuery(
      `mutation RunPluginTask($plugin_id: ID!, $task_name: String!, $args: [PluginArgInput!]) {
        runPluginTask(plugin_id: $plugin_id, task_name: $task_name, args: $args)
      }`,
      { plugin_id: PLUGIN_ID, task_name: taskName, args: list }
    );
  }

  async function fetchAssetJSON(filename) {
    const res = await fetch(`/plugin/${PLUGIN_ID}/assets/${filename}?t=${Date.now()}`);
    if (!res.ok) return null;
    try { return await res.json(); } catch (_) { return null; }
  }

  // Polls the status file until the run tagged runId reports done or error.
  function pollRun(runId, onUpdate, onDone, onError, maxMs) {
    const start = Date.now();
    let stopped = false;
    const iv = setInterval(async () => {
      if (stopped) return;
      if (Date.now() - start > (maxMs || 1_800_000)) {
        stop(); onError("Timed out waiting for the task. It may still be running; see Settings → Logs.");
        return;
      }
      const s = await fetchAssetJSON("civitai_status.json").catch(() => null);
      if (stopped || !s || s.run_id !== runId) return;
      onUpdate(s);
      if (s.status === "done") { stop(); onDone(s); }
      else if (s.status === "error") { stop(); onError(s.message || "Task failed."); }
    }, 700);
    function stop() { stopped = true; clearInterval(iv); }
    return stop;
  }

  async function loadPluginConfig(id) {
    const d = await gqlQuery(`query { configuration { plugins } }`);
    return ((d.configuration || {}).plugins || {})[id || PLUGIN_ID] || {};
  }

  // configurePlugin replaces the plugin's whole settings map, so always merge.
  async function savePluginSettings(patch) {
    const cfg = await loadPluginConfig();
    await gqlQuery(
      `mutation ConfigurePlugin($id: ID!, $input: Map!) { configurePlugin(plugin_id: $id, input: $input) }`,
      { id: PLUGIN_ID, input: { ...cfg, ...patch } }
    );
  }

  async function createTag(name) {
    const d = await gqlQuery(`mutation TagCreate($input: TagCreateInput!) { tagCreate(input: $input) { id name } }`,
      { input: { name } });
    return d.tagCreate;
  }

  async function fetchAllTags() {
    const d = await gqlQuery(`query { allTags { id name aliases } }`);
    return d.allTags || [];
  }

  function basename(p) { return String(p || "").split(/[\\/]/).pop(); }
  function newRunId() { return Date.now().toString(36) + Math.random().toString(36).slice(2, 8); }
  function plural(n, word) { return `${n} ${word}${n === 1 ? "" : "s"}`; }
  function timeAgo(sec) {
    if (!sec) return "";
    const d = Math.max(0, Math.round(Date.now() / 1000 - sec));
    if (d < 60) return "just now";
    if (d < 3600) return `${Math.round(d / 60)} min ago`;
    if (d < 86400) return `${Math.round(d / 3600)} h ago`;
    return new Date(sec * 1000).toLocaleString();
  }

  // ── Icons ─────────────────────────────────────────────────────────────────────

  const svg = (size, sw, ...kids) => ce("svg", { xmlns: "http://www.w3.org/2000/svg", viewBox: "0 0 24 24", width: size, height: size,
    fill: "none", stroke: "currentColor", strokeWidth: sw, strokeLinecap: "round", strokeLinejoin: "round" }, ...kids);
  const IconX       = () => svg(14, 2.5, ce("line", { x1: 18, y1: 6, x2: 6, y2: 18 }), ce("line", { x1: 6, y1: 6, x2: 18, y2: 18 }));
  const IconCheck   = () => svg(14, 2.5, ce("polyline", { points: "20 6 9 17 4 12" }));
  const IconScan    = () => svg(16, 2, ce("circle", { cx: 11, cy: 11, r: 8 }), ce("line", { x1: 21, y1: 21, x2: 16.65, y2: 16.65 }));
  const IconTag     = () => svg(12, 2, ce("path", { d: "M20.59 13.41l-7.17 7.17a2 2 0 0 1-2.83 0L2 12V2h10l8.59 8.59a2 2 0 0 1 0 2.82z" }), ce("line", { x1: 7, y1: 7, x2: "7.01", y2: 7 }));
  const IconPlus    = () => svg(11, 2.5, ce("line", { x1: 12, y1: 5, x2: 12, y2: 19 }), ce("line", { x1: 5, y1: 12, x2: 19, y2: 12 }));
  const IconFolder  = () => svg(12, 2, ce("path", { d: "M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z" }));
  const IconLink    = () => svg(12, 2, ce("path", { d: "M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71" }), ce("path", { d: "M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71" }));
  const IconGear    = () => svg(14, 2, ce("circle", { cx: 12, cy: 12, r: 3 }), ce("path", { d: "M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06A1.65 1.65 0 0 0 4.68 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06A1.65 1.65 0 0 0 9 4.68a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z" }));
  const IconSpinner = () => ce("div", { className: "src-spinner" });
  const WAND_SVG = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
      <path d="M15 4V2"/><path d="M15 16v-2"/><path d="M8 9h2"/><path d="M20 9h2"/><path d="M17.8 11.8 19 13"/>
      <path d="M15 9h.01"/><path d="M17.8 6.2 19 5"/><path d="m3 21 9-9"/><path d="M12.2 6.2 11 5"/></svg>`;

  // Closes on a click that both began and ended on the backdrop, so dragging a text
  // selection out of an input onto the backdrop doesn't throw away the user's work.
  function backdropHandlers(onClose, busyRef, pressRef) {
    return {
      onMouseDown: e => { pressRef.current = e.target === e.currentTarget; },
      onClick: e => {
        const ok = pressRef.current && e.target === e.currentTarget;
        pressRef.current = false;
        if (ok && !busyRef.current) onClose();
      },
    };
  }

  // ── In-page confirm dialog ────────────────────────────────────────────────────
  // Used instead of window.confirm(): embedded browsers (e.g. the headset's web view)
  // don't show native dialogs, so confirm() there returns false without asking.
  // useConfirm() returns [ask, dialog]: render `dialog`, then `await ask(message, opts)`
  // resolves true (OK / Enter) or false (Cancel / Esc / backdrop click).

  function useConfirm() {
    const [pending, setPending] = useState(null);
    const ask = (message, opts) => new Promise(done => setPending({ ...(opts || {}), message, done }));
    const dialog = pending && ce(ConfirmDialog, {
      ...pending, onAnswer: ok => { setPending(null); pending.done(ok); },
    });
    return [ask, dialog];
  }

  function ConfirmDialog({ title, message, okLabel, danger, onAnswer }) {
    const okRef = useRef(null);
    const cancelRef = useRef(null);
    const pressRef = useRef(false);
    const answeredRef = useRef(false);
    const answer = ok => { if (!answeredRef.current) { answeredRef.current = true; onAnswer(ok); } };

    // Layout effect: focus and key capture are in place before the browser paints the dialog.
    (React.useLayoutEffect || useEffect)(() => {
      const prevFocus = document.activeElement;
      if (okRef.current) okRef.current.focus();
      // Capture on window so Esc/Enter reach this dialog before the Sourcerer modal's own
      // Esc handler or Stash's hotkeys; every key stays inside the dialog while it's open.
      const onKey = e => {
        e.stopPropagation();
        if (e.key === "Escape") { e.preventDefault(); answer(false); }
        else if (e.key === "Enter") { e.preventDefault(); answer(document.activeElement !== cancelRef.current); }
        else if (e.key === "Tab") {
          e.preventDefault();
          const order = [cancelRef.current, okRef.current];
          const i = order.indexOf(document.activeElement);
          const next = order[(i + (e.shiftKey ? order.length - 1 : 1) + order.length) % order.length] || okRef.current;
          next.focus();
        }
      };
      window.addEventListener("keydown", onKey, true);
      return () => {
        window.removeEventListener("keydown", onKey, true);
        if (prevFocus && prevFocus.focus && document.contains(prevFocus)) prevFocus.focus();
      };
    }, []);

    const lines = String(message || "").split("\n");
    const el = ce("div", {
      className: "src-confirm-overlay",
      onMouseDown: e => { pressRef.current = e.target === e.currentTarget; },
      onClick: e => { const out = pressRef.current && e.target === e.currentTarget; pressRef.current = false; if (out) answer(false); },
    },
      ce("div", { className: "src-confirm", role: "alertdialog", "aria-modal": "true",
        "aria-labelledby": "src-confirm-title", "aria-describedby": "src-confirm-msg" },
        ce("h3", { id: "src-confirm-title", className: "src-confirm-title" }, title || "Are you sure?"),
        ce("div", { id: "src-confirm-msg", className: "src-confirm-msg" },
          lines.map((l, i) => ce("p", { key: i, className: i ? "src-muted" : undefined }, l))),
        ce("div", { className: "src-confirm-actions" },
          ce("button", { ref: cancelRef, type: "button", className: "src-btn src-btn-secondary src-confirm-cancel",
            onClick: () => answer(false) }, "Cancel"),
          ce("button", { ref: okRef, type: "button", className: `src-btn ${danger ? "src-btn-danger" : "src-btn-primary"} src-confirm-ok`,
            onClick: () => answer(true) }, okLabel || "OK"))
      )
    );
    return ReactDOM.createPortal ? ReactDOM.createPortal(el, document.body) : el;
  }

  // ══ Civitai Info tab ══════════════════════════════════════════════════════════

  const CIVITAI_DEFAULTS = {
    civitai_creator_as: "studio", civitai_parent_studio: "Civitai", civitai_tag_mode: "all",
    civitai_max_tags: 0, civitai_extra_tags: "", civitai_overwrite: false, civitai_skip_prompt: false,
    civitai_path_filter: "", civitai_disable_hook: false,
  };

  function optionsFromConfig(cfg) {
    const out = { ...CIVITAI_DEFAULTS };
    for (const k of Object.keys(CIVITAI_DEFAULTS)) {
      if (cfg[k] !== undefined && cfg[k] !== null && cfg[k] !== "") out[k] = cfg[k];
    }
    return out;
  }

  function CivitaiOptions({ opts, onChange, disabled }) {
    const field = (key, label, input, hint) => ce("label", { className: "src-opt", key },
      ce("span", { className: "src-opt-label" }, label), input, hint && ce("span", { className: "src-opt-hint" }, hint));
    const set = (k, v) => onChange({ ...opts, [k]: v });
    const select = (k, choices) => ce("select", { className: "src-input", value: opts[k], disabled,
      onChange: e => set(k, e.target.value) }, choices.map(([v, l]) => ce("option", { key: v, value: v }, l)));
    const text = (k, ph) => ce("input", { className: "src-input", type: "text", value: opts[k] == null ? "" : opts[k],
      placeholder: ph, disabled, onChange: e => set(k, e.target.value) });
    const check = (k, label) => ce("label", { className: "src-check", key: k },
      ce("input", { type: "checkbox", checked: !!opts[k], disabled, onChange: () => set(k, !opts[k]) }), " ", label);
    return ce("div", { className: "src-options" },
      ce("div", { className: "src-opt-grid" },
        field("creator", "Creator as", select("civitai_creator_as",
          [["studio", "Studio"], ["performer", "Performer"], ["both", "Studio + performer"], ["none", "Don't record"]])),
        field("parent", "Parent studio", text("civitai_parent_studio", "Civitai"), "- for none"),
        field("tags", "Tags", select("civitai_tag_mode",
          [["all", "All (create missing)"], ["existing", "Only existing tags"], ["none", "None"]])),
        field("max", "Max tags", ce("input", { className: "src-input", type: "number", min: 0, value: opts.civitai_max_tags || 0,
          disabled, onChange: e => set("civitai_max_tags", Math.max(0, parseInt(e.target.value, 10) || 0)) }), "0 = all"),
        field("extra", "Extra tags", text("civitai_extra_tags", "e.g. Civitai"), "comma-separated, added to every match"),
        field("filter", "Only paths containing", text("civitai_path_filter", "e.g. /data/civitai"), "comma-separated; blank = whole library")
      ),
      ce("div", { className: "src-check-row" },
        check("civitai_overwrite", "Overwrite title/details/date/code/studio already set"),
        check("civitai_skip_prompt", "Leave the prompt out of the details"),
        check("civitai_disable_hook", "Don't fill new scenes on scan")
      )
    );
  }

  function DiffChips({ diff }) {
    const chips = [];
    const chip = (key, cls, content, title) => chips.push(ce("span", { key, className: `src-chip ${cls}`, title }, content));
    if (diff.title) chip("title", "src-chip-field", ["Title: ", ce("strong", { key: "v" }, diff.title.to)], diff.title.from ? `was: ${diff.title.from}` : "");
    if (diff.date) chip("date", "src-chip-field", `Date: ${diff.date.to}`, diff.date.from ? `was: ${diff.date.from}` : "");
    if (diff.code) chip("code", "src-chip-field", `Code: ${diff.code.to}`);
    if (diff.details) chip("details", "src-chip-field", "Details", String(diff.details.to || "").slice(0, 600));
    if (diff.studio) chip("studio", diff.studio.new ? "src-chip-new" : "src-chip-studio",
      `Studio: ${diff.studio.to}${diff.studio.new ? " (new)" : ""}`, diff.studio.from ? `was: ${diff.studio.from}` : "");
    if (diff.performer) chip("perf", diff.performer.new ? "src-chip-new" : "src-chip-studio",
      `Performer: ${diff.performer.to}${diff.performer.new ? " (new)" : ""}`);
    if (diff.urls) chip("urls", "src-chip-field", [ce(IconLink, { key: "i" }), ` +${diff.urls.length} URL${diff.urls.length === 1 ? "" : "s"}`], diff.urls.join("\n"));
    for (const t of diff.tags || []) {
      chip("t:" + t.name, t.new ? "src-chip-new" : "src-chip-tag", [ce(IconTag, { key: "i" }), " ", t.name, t.new ? " (new)" : ""],
        t.new ? "New tag; created when you apply" : "Existing tag");
    }
    return ce("div", { className: "src-chips" }, chips);
  }

  function CivitaiRow({ item, selected, onToggle, onApplyOne, busy, applied }) {
    return ce("div", { className: `src-row ${selected ? "src-row-selected" : ""} ${applied ? "src-row-applied" : ""}` },
      ce("input", { type: "checkbox", className: "src-row-check", checked: selected, disabled: busy || applied,
        onChange: () => onToggle(item.scene_id) }),
      ce("div", { className: "src-row-main" },
        ce("div", { className: "src-row-head" },
          ce("a", { className: "src-row-title", href: `/scenes/${item.scene_id}`, target: "_blank", rel: "noreferrer",
            title: "Open the scene in a new tab" }, item.title || basename(item.path)),
          item.civitai_url && ce("a", { className: "src-row-link", href: item.civitai_url, target: "_blank", rel: "noreferrer" },
            ce(IconLink), " Civitai")
        ),
        ce("div", { className: "src-row-path", title: item.path }, item.path),
        ce(DiffChips, { diff: item.diff || {} })
      ),
      applied
        ? ce("span", { className: "src-applied" }, ce(IconCheck), " Applied")
        : ce("button", { className: "src-btn src-btn-secondary src-btn-sm", disabled: busy, onClick: () => onApplyOne(item.scene_id),
            title: "Apply just this scene" }, "Apply")
    );
  }

  function CivitaiTab({ busyRef, setBusyFlag }) {
    const [opts, setOpts]           = useState(null);
    const [savedOpts, setSavedOpts] = useState(null);
    const [showOpts, setShowOpts]   = useState(false);
    const [report, setReport]       = useState(null);
    const [status, setStatus]       = useState(null);    // running task's status
    const [phase, setPhase]         = useState("idle");  // idle | previewing | applying
    const [selected, setSelected]   = useState(new Set());
    const [applied, setApplied]     = useState(new Set());
    const [search, setSearch]       = useState("");
    const [message, setMessage]     = useState("");
    const [errorMsg, setErrorMsg]   = useState("");
    const stopRef = useRef(null);
    const startedRef = useRef(false);

    const busy = phase !== "idle";
    useEffect(() => { setBusyFlag("civitai", busy); }, [busy]);

    useEffect(() => {
      loadPluginConfig().then(cfg => { const o = optionsFromConfig(cfg); setOpts(o); setSavedOpts(o); })
        .catch(e => { setOpts({ ...CIVITAI_DEFAULTS }); setSavedOpts({ ...CIVITAI_DEFAULTS }); setErrorMsg("Couldn't load settings: " + e.message); });
      fetchAssetJSON("civitai_report.json").then(r => {
        if (r && !startedRef.current) loadReport(r);
      }).catch(() => {});
      return () => { if (stopRef.current) stopRef.current(); };
    }, []);

    function loadReport(r) {
      setReport(r);
      setSelected(new Set((r.pending || []).map(p => p.scene_id)));
      setApplied(new Set());
    }

    const dirty = opts && savedOpts && JSON.stringify(opts) !== JSON.stringify(savedOpts);

    async function saveOptions() {
      await savePluginSettings(opts);
      setSavedOpts(opts);
    }

    async function startRun(task, args, onDone) {
      const runId = newRunId();
      startedRef.current = true;
      setStatus({ status: "running", message: "Starting…", progress: 0 });
      try {
        await runPluginTask(task, { ...args, run_id: runId });
      } catch (e) {
        setPhase("idle"); setStatus(null);
        setErrorMsg(`Couldn't start "${task}": ${e.message}`);
        return;
      }
      if (stopRef.current) stopRef.current();
      stopRef.current = pollRun(runId, setStatus,
        async s => { await onDone(s); setStatus(null); setPhase("idle"); },
        err => { setErrorMsg(err); setStatus(null); setPhase("idle"); });
    }

    async function preview() {
      setErrorMsg(""); setMessage("");
      setPhase("previewing");
      try { if (dirty) await saveOptions(); }
      catch (e) { setPhase("idle"); setErrorMsg("Couldn't save the options: " + e.message); return; }
      setReport(null); setSelected(new Set()); setApplied(new Set());
      await startRun("Preview Civitai Info", {}, async s => {
        const r = await fetchAssetJSON("civitai_report.json");
        if (r) loadReport(r);
        setMessage(s.message || "Preview finished.");
      });
    }

    async function apply(ids) {
      if (ids.length === 0) return;
      if (dirty) {
        setErrorMsg("The options changed since the preview. Preview again (or save the options) before applying.");
        return;
      }
      setErrorMsg(""); setMessage("");
      setPhase("applying");
      await startRun("Apply Civitai Info", { scene_ids: ids.join(",") }, async s => {
        const failed = new Set((s.failed || []).map(f => String(f.scene_id)));
        const ok = ids.filter(id => !failed.has(String(id)));
        setApplied(prev => { const n = new Set(prev); ok.forEach(id => n.add(id)); return n; });
        setSelected(prev => { const n = new Set(prev); ok.forEach(id => n.delete(id)); return n; });
        const fails = (s.failed || []).map(f => `scene ${f.scene_id}: ${f.error}`).join("; ");
        setMessage(s.message || "Applied.");
        if (fails) setErrorMsg("Some scenes failed: " + fails);
      });
    }

    async function saveOnly() {
      setErrorMsg("");
      try { await saveOptions(); setMessage("Options saved. Preview again to see their effect."); }
      catch (e) { setErrorMsg("Couldn't save the options: " + e.message); }
    }

    const pending = (report && report.pending) || [];
    const q = search.trim().toLowerCase();
    const shown = q ? pending.filter(p => `${p.title} ${p.path} ${(p.changes || []).join(" ")}`.toLowerCase().includes(q)) : pending;
    const selectable = shown.filter(p => !applied.has(p.scene_id));
    const allShownSelected = selectable.length > 0 && selectable.every(p => selected.has(p.scene_id));
    const selCount = pending.filter(p => selected.has(p.scene_id) && !applied.has(p.scene_id)).length;
    const counts = (report && report.counts) || null;

    return ce("div", { className: "src-tab" },
      ce("div", { className: "src-bar" },
        ce("button", { className: "src-btn src-btn-primary", disabled: busy || !opts, onClick: preview },
          phase === "previewing" ? ce(IconSpinner) : ce(IconScan), " ", report ? "Preview again" : "Preview"),
        ce("button", { className: `src-btn src-btn-secondary ${showOpts ? "src-btn-on" : ""}`, onClick: () => setShowOpts(!showOpts) },
          ce(IconGear), " Options", dirty ? " •" : ""),
        status
          ? ce("div", { className: "src-progress" },
              ce("div", { className: "src-progress-track" },
                ce("div", { className: "src-progress-fill", style: { width: `${Math.max(2, status.progress || 0)}%` } })),
              ce("span", { className: "src-progress-msg" }, status.message || "Working…"))
          : report && ce("div", { className: "src-summary" },
              ce("span", null, ce("strong", null, pending.length), " to update"),
              counts && ce("span", { className: "src-muted" }, `${counts.unchanged} up to date · ${counts.no_sidecar} without a sidecar`),
              ce("span", { className: "src-muted" }, "· previewed " + timeAgo(report.generated_at)))
      ),

      showOpts && opts && ce("div", { className: "src-options-wrap" },
        ce(CivitaiOptions, { opts, onChange: setOpts, disabled: busy }),
        ce("div", { className: "src-options-foot" },
          ce("span", { className: "src-muted" }, "Saved as the plugin's settings; the scan hook uses them too."),
          ce("button", { className: "src-btn src-btn-secondary src-btn-sm", disabled: busy || !dirty, onClick: saveOnly }, "Save options"))
      ),

      errorMsg && ce("div", { className: "src-error-bar" }, errorMsg),
      message && ce("div", { className: "src-success-bar" }, message),

      !report && !busy && ce("div", { className: "src-empty" },
        ce("p", null, "Fills scenes from the ", ce("code", null, ".json"), " sidecars Civitai Collection Sync writes next to each file: title, details, date, code, URLs, the creator as a studio or performer, and tags."),
        ce("p", null, "Press ", ce("strong", null, "Preview"), " to list what would change. Nothing is written until you apply. Only empty fields are filled unless Overwrite is on; URLs and tags are only ever added.")),

      report && pending.length === 0 && !busy && ce("div", { className: "src-empty" },
        ce("p", null, "Nothing to update: every scene with a sidecar is up to date.")),

      pending.length > 0 && ce(React.Fragment, null,
        ce("div", { className: "src-list-head" },
          ce("label", { className: "src-check" },
            ce("input", { type: "checkbox", checked: allShownSelected, disabled: busy || selectable.length === 0,
              onChange: () => setSelected(prev => {
                const n = new Set(prev);
                selectable.forEach(p => allShownSelected ? n.delete(p.scene_id) : n.add(p.scene_id));
                return n;
              }) }), " Select all", q ? " shown" : ""),
          ce("input", { className: "src-input src-search", type: "search", placeholder: "Filter by title, path or change…",
            value: search, onChange: e => setSearch(e.target.value) })
        ),
        ce("div", { className: "src-list" },
          shown.map(item => ce(CivitaiRow, {
            key: item.scene_id, item, busy, applied: applied.has(item.scene_id), selected: selected.has(item.scene_id),
            onToggle: id => setSelected(prev => { const n = new Set(prev); n.has(id) ? n.delete(id) : n.add(id); return n; }),
            onApplyOne: id => apply([id]),
          }))
        ),
        ce("div", { className: "src-footer" },
          ce("span", { className: "src-muted" }, `${selCount} of ${pending.length} selected`),
          ce("button", { className: "src-btn src-btn-primary", disabled: busy || selCount === 0,
            onClick: () => apply(pending.filter(p => selected.has(p.scene_id) && !applied.has(p.scene_id)).map(p => p.scene_id)) },
            phase === "applying" ? ce(IconSpinner) : ce(IconCheck), ` Apply ${selCount} selected`)
        )
      )
    );
  }

  // ══ Folder Tags tab ═══════════════════════════════════════════════════════════

  const KINDS = [
    { key: "scenes",    label: "Scenes",    find: "findScenes",    filterArg: "scene_filter",   filterType: "SceneFilterType",   list: "scenes",    bulk: "bulkSceneUpdate",   bulkInput: "BulkSceneUpdateInput" },
    { key: "images",    label: "Images",    find: "findImages",    filterArg: "image_filter",   filterType: "ImageFilterType",   list: "images",    bulk: "bulkImageUpdate",   bulkInput: "BulkImageUpdateInput" },
    { key: "galleries", label: "Galleries", find: "findGalleries", filterArg: "gallery_filter", filterType: "GalleryFilterType", list: "galleries", bulk: "bulkGalleryUpdate", bulkInput: "BulkGalleryUpdateInput" },
  ];
  const ALL_KIND_KEYS = KINDS.map(k => k.key);

  function parseRules(cfg) {
    try {
      const r = JSON.parse((cfg && cfg[RULES_SETTING]) || "[]");
      return Array.isArray(r) ? r.filter(x => x && x.folder_path && Array.isArray(x.tags)) : [];
    } catch (_) {
      WARN("folder_tag_rules setting is not valid JSON; ignoring it");
      return [];
    }
  }

  async function saveRules(rules) {
    await savePluginSettings({ [RULES_SETTING]: JSON.stringify(rules) });
  }

  // Adds `incoming` rules into `rules`: tags and kinds are unioned per folder.
  function mergeRules(rules, incoming) {
    const out = rules.map(r => ({ ...r, tags: [...r.tags], kinds: r.kinds ? [...r.kinds] : undefined }));
    let added = 0;
    for (const r of incoming) {
      const ex = out.find(x => x.folder_path === r.folder_path);
      if (!ex) { out.push({ folder_path: r.folder_path, tags: [...r.tags], kinds: r.kinds || ALL_KIND_KEYS }); added++; continue; }
      for (const t of r.tags) if (!ex.tags.some(x => String(x.id) === String(t.id))) { ex.tags.push(t); added++; }
      ex.kinds = ALL_KIND_KEYS.filter(k => (ex.kinds || ALL_KIND_KEYS).includes(k) || (r.kinds || ALL_KIND_KEYS).includes(k));
    }
    return { rules: out, added };
  }

  const FOLDER_FIELDS = `id path basename sub_folders { id path basename }`;

  function sortFolders(list) {
    return [...(list || [])].sort((a, b) =>
      a.basename.localeCompare(b.basename, undefined, { numeric: true, sensitivity: "base" }));
  }

  async function fetchFolderById(id) {
    const d = await gqlQuery(`query F($id: ID) { findFolder(id: $id) { ${FOLDER_FIELDS} } }`, { id });
    return d.findFolder;
  }

  // findFolder(path) errors when the folder isn't in the database (not scanned yet).
  async function fetchFolderByPath(path) {
    const candidates = [path, path.replace(/[\\/]+$/, "")].filter((p, i, a) => p && a.indexOf(p) === i);
    for (const p of candidates) {
      try {
        const d = await gqlQuery(`query F($path: String) { findFolder(path: $path) { ${FOLDER_FIELDS} } }`, { path: p });
        if (d.findFolder) return d.findFolder;
      } catch (_) {}
    }
    return null;
  }

  async function fetchLibraryRoots() {
    const d = await gqlQuery(`query { configuration { general { stashes { path } } } }`);
    const stashes = ((d.configuration || {}).general || {}).stashes || [];
    const roots = [];
    for (const s of stashes) {
      const f = await fetchFolderByPath(s.path);
      roots.push(f ? { ...f, sub_folders: sortFolders(f.sub_folders) } : { id: null, path: s.path, basename: s.path, missing: true });
    }
    return roots;
  }

  // Everything in `folder` or below. Scene/image files match on their parent folder
  // (depth -1 = all descendants, the folder itself included). A folder-based gallery's
  // parent_folder is the folder *above* it, so the picked folder's own gallery is OR'd in.
  function kindFilter(kindKey, folder) {
    const pf = { value: [folder.id], modifier: "INCLUDES", depth: -1 };
    if (kindKey === "galleries") {
      return { parent_folder: pf, OR: { folders_filter: { path: { value: folder.path, modifier: "EQUALS" } } } };
    }
    return { files_filter: { parent_folder: pf } };
  }

  async function countKind(kind, folder) {
    const d = await gqlQuery(
      `query C($f: ${kind.filterType}) { ${kind.find}(${kind.filterArg}: $f, filter: { per_page: 1 }) { count } }`,
      { f: kindFilter(kind.key, folder) });
    return d[kind.find].count;
  }

  async function idsOfKind(kind, folder) {
    const d = await gqlQuery(
      `query I($f: ${kind.filterType}) { ${kind.find}(${kind.filterArg}: $f, filter: { per_page: -1 }) { ${kind.list} { id } } }`,
      { f: kindFilter(kind.key, folder) });
    return d[kind.find][kind.list].map(x => x.id);
  }

  async function bulkSetTags(kind, ids, tagIds, mode, onChunk) {
    for (let i = 0; i < ids.length; i += BULK_CHUNK) {
      const chunk = ids.slice(i, i + BULK_CHUNK);
      await gqlQuery(`mutation B($input: ${kind.bulkInput}!) { ${kind.bulk}(input: $input) { id } }`,
        { input: { ids: chunk, tag_ids: { ids: tagIds, mode } } });
      if (onChunk) onChunk(Math.min(i + BULK_CHUNK, ids.length), ids.length);
    }
  }

  // Adds (mode "ADD") or removes ("REMOVE") tagIds on every item of the chosen kinds
  // under folder. Returns { scenes: n, images: n, galleries: n }.
  async function tagFolder(folder, tagIds, kindKeys, mode, onProgress) {
    const done = {};
    for (const kind of KINDS) {
      if (!kindKeys.includes(kind.key)) continue;
      if (onProgress) onProgress(`Finding ${kind.label.toLowerCase()}…`);
      const ids = await idsOfKind(kind, folder);
      await bulkSetTags(kind, ids, tagIds, mode, (n, total) => {
        if (onProgress) onProgress(`${mode === "ADD" ? "Tagging" : "Untagging"} ${kind.label.toLowerCase()} ${n}/${total}…`);
      });
      done[kind.key] = ids.length;
    }
    return done;
  }

  function describeCounts(done) {
    return KINDS.filter(k => done[k.key] !== undefined).map(k => `${done[k.key]} ${k.label.toLowerCase()}`).join(", ") || "nothing";
  }

  function findTagByName(allTags, name) {
    const n = name.trim().toLowerCase();
    return allTags.find(t => t.name.toLowerCase() === n) ||
           allTags.find(t => (t.aliases || []).some(a => a.toLowerCase() === n)) || null;
  }

  function FolderNode({ node, depth, selectedId, onSelect, expanded, onToggle, childrenById }) {
    const isOpen = expanded.has(node.id);
    const children = childrenById[node.id] || node.sub_folders;
    const hasKids = !children || children.length > 0;
    return ce(React.Fragment, null,
      ce("div", {
        className: `src-node ${selectedId === node.id ? "src-node-selected" : ""} ${node.missing ? "src-node-missing" : ""}`,
        style: { paddingLeft: 8 + depth * 16 },
        title: node.missing ? "Not in the Stash database yet; run a scan first." : node.path,
        onClick: () => { if (!node.missing) onSelect(node); },
      },
        ce("span", { className: "src-caret", onClick: e => { e.stopPropagation(); if (hasKids && !node.missing) onToggle(node); } },
          node.missing || !hasKids ? "" : (isOpen ? "▾" : "▸")),
        ce(IconFolder), " ",
        ce("span", { className: "src-node-name" }, depth === 0 ? node.path : node.basename)
      ),
      isOpen && (children || []).map(c =>
        ce(FolderNode, { key: c.id, node: c, depth: depth + 1, selectedId, onSelect, expanded, onToggle, childrenById }))
    );
  }

  function FolderTagsTab({ setBusyFlag }) {
    const [roots, setRoots]               = useState(null);
    const [childrenById, setChildrenById] = useState({});
    const [expanded, setExpanded]         = useState(new Set());
    const [selected, setSelected]         = useState(null);
    const [counts, setCounts]             = useState(null);
    const [kinds, setKinds]               = useState(new Set(ALL_KIND_KEYS));
    const [allTags, setAllTags]           = useState([]);
    const [tagInput, setTagInput]         = useState("");
    const [pickedTags, setPickedTags]     = useState([]);   // [{ id|null, name }]
    const [saveRule, setSaveRule]         = useState(true);
    const [rules, setRules]               = useState([]);
    const [sanitizeRules, setSanitizeRules] = useState([]);
    const [busy, setBusy]                 = useState(false);
    const [progress, setProgress]         = useState("");
    const [message, setMessage]           = useState("");
    const [errorMsg, setErrorMsg]         = useState("");
    const countReqRef = useRef(0);
    const [askConfirm, confirmDialog] = useConfirm();

    useEffect(() => { setBusyFlag("folders", busy); }, [busy]);

    useEffect(() => {
      fetchLibraryRoots().then(r => {
        setRoots(r);
        setExpanded(new Set(r.filter(x => x.id).map(x => x.id)));
      }).catch(e => setErrorMsg("Couldn't load library folders: " + e.message));
      fetchAllTags().then(setAllTags).catch(() => {});
      loadPluginConfig().then(cfg => setRules(parseRules(cfg))).catch(() => {});
      loadPluginConfig(SANITIZE_ID).then(cfg => setSanitizeRules(parseRules(cfg))).catch(() => {});
    }, []);

    async function toggleNode(node) {
      const next = new Set(expanded);
      if (next.has(node.id)) { next.delete(node.id); setExpanded(next); return; }
      next.add(node.id);
      setExpanded(next);
      if (!childrenById[node.id]) {
        try {
          const f = await fetchFolderById(node.id);
          setChildrenById(prev => ({ ...prev, [node.id]: sortFolders(f.sub_folders) }));
        } catch (e) {
          setErrorMsg("Couldn't load sub-folders: " + e.message);
        }
      }
    }

    async function refreshCounts(folder) {
      const req = ++countReqRef.current;
      setCounts(null);
      try {
        const out = {};
        for (const kind of KINDS) out[kind.key] = await countKind(kind, folder);
        if (req === countReqRef.current) setCounts(out);
      } catch (e) {
        if (req === countReqRef.current) setErrorMsg("Couldn't count items: " + e.message);
      }
    }

    function selectFolder(folder) {
      setSelected(folder); setMessage(""); setErrorMsg("");
      refreshCounts(folder);
    }

    function addTagFromInput(nameArg) {
      const name = (nameArg !== undefined ? nameArg : tagInput).trim();
      if (!name) return;
      const existing = findTagByName(allTags, name);
      const entry = existing ? { id: existing.id, name: existing.name } : { id: null, name };
      if (!pickedTags.some(t => t.name.toLowerCase() === entry.name.toLowerCase())) setPickedTags([...pickedTags, entry]);
      setTagInput("");
    }

    // Creates any picked tags that don't exist yet; returns the resolved list.
    async function resolveTags() {
      let tags = allTags;
      const out = [];
      for (const t of pickedTags) {
        if (t.id) { out.push(t); continue; }
        const existing = findTagByName(tags, t.name);
        if (existing) { out.push({ id: existing.id, name: existing.name }); continue; }
        const created = await createTag(t.name);
        tags = [...tags, { ...created, aliases: [] }];
        out.push({ id: created.id, name: created.name });
      }
      setAllTags(tags);
      setPickedTags(out);
      return out;
    }

    async function run(mode) {
      if (!selected || pickedTags.length === 0 || kinds.size === 0) return;
      const kindKeys = ALL_KIND_KEYS.filter(k => kinds.has(k));
      const total = kindKeys.reduce((s, k) => s + ((counts && counts[k]) || 0), 0);
      const verb = mode === "ADD" ? "Add" : "Remove";
      const names = pickedTags.map(t => t.name).join(", ");
      if (!await askConfirm(`${verb} ${names} ${mode === "ADD" ? "to" : "from"} ${total} item(s) under\n${selected.path}?`,
        { title: `${verb} tags?`, okLabel: `${verb} tags`, danger: mode !== "ADD" })) return;

      setBusy(true); setMessage(""); setErrorMsg("");
      try {
        const tags = await resolveTags();
        const done = await tagFolder(selected, tags.map(t => t.id), kindKeys, mode, setProgress);
        let msg = `${mode === "ADD" ? "Tagged" : "Untagged"} ${describeCounts(done)} under ${selected.path}.`;
        if (mode === "ADD" && saveRule) {
          const { rules: next } = mergeRules(rules, [{ folder_path: selected.path, tags, kinds: kindKeys }]);
          await saveRules(next);
          setRules(next);
          msg += " Saved as a rule: new files in this folder get these tags as they're scanned.";
        }
        setMessage(msg);
      } catch (e) {
        setErrorMsg(`${verb} failed: ${e.message}`);
      } finally {
        setBusy(false); setProgress("");
      }
    }

    async function deleteRule(idx) {
      const r = rules[idx];
      if (!await askConfirm(`Delete the rule for ${r.folder_path}?\n(Tags already applied stay on the files.)`,
        { title: "Delete rule?", okLabel: "Delete rule", danger: true })) return;
      const next = rules.filter((_, i) => i !== idx);
      try { await saveRules(next); setRules(next); }
      catch (e) { setErrorMsg("Couldn't save rules: " + e.message); }
    }

    async function applyAllRules() {
      if (rules.length === 0) return;
      setBusy(true); setMessage(""); setErrorMsg("");
      const lines = [];
      try {
        for (const r of rules) {
          const folder = await fetchFolderByPath(r.folder_path);
          if (!folder) { lines.push(`${r.folder_path}: folder not found (not scanned yet?)`); continue; }
          const tagIds = r.tags.map(t => t.id).filter(id => allTags.length === 0 || allTags.some(t => t.id === id));
          if (tagIds.length === 0) { lines.push(`${r.folder_path}: its tags no longer exist`); continue; }
          const done = await tagFolder(folder, tagIds, r.kinds || ALL_KIND_KEYS, "ADD", p => setProgress(`${r.folder_path}: ${p}`));
          lines.push(`${r.folder_path}: ${describeCounts(done)}`);
        }
        setMessage("Applied all rules. " + lines.join(" · "));
      } catch (e) {
        setErrorMsg("Applying rules failed: " + e.message);
      } finally {
        setBusy(false); setProgress("");
      }
    }

    async function importSanitizeRules() {
      const { rules: next, added } = mergeRules(rules, sanitizeRules);
      if (!await askConfirm(`Copy ${plural(sanitizeRules.length, "rule")} from the Filename Sanitizer's Folder Tags into Sourcerer?\n` +
        "Both plugins apply their own rules on scan; delete them in MRStashSanitize afterwards if you only want one to do it.",
        { title: "Import rules from Sanitize?", okLabel: "Import" })) return;
      try {
        await saveRules(next); setRules(next);
        setMessage(added ? `Imported: ${plural(added, "new rule or tag")}.` : "Nothing new to import; all those rules are already here.");
      } catch (e) { setErrorMsg("Couldn't save rules: " + e.message); }
    }

    function tagLabel(t) {
      const live = allTags.find(x => x.id === t.id);
      return live ? live.name : (allTags.length ? `${t.name} (deleted)` : t.name);
    }

    const folderBase = selected ? (selected.basename || basename(selected.path)) : "";
    const canRun = selected && pickedTags.length > 0 && kinds.size > 0 && !busy;
    const tagListId = "src-tag-options";

    return ce("div", { className: "src-tab" },
      confirmDialog,
      errorMsg && ce("div", { className: "src-error-bar" }, errorMsg),
      message && ce("div", { className: "src-success-bar" }, message),

      ce("div", { className: "src-ft-body" },
        ce("div", { className: "src-tree" },
          roots === null
            ? ce("div", { className: "src-muted" }, ce(IconSpinner), " Loading folders…")
            : roots.length === 0
              ? ce("div", { className: "src-muted" }, "No library paths configured.")
              : roots.map(r => ce(FolderNode, {
                  key: r.id || r.path, node: r, depth: 0, selectedId: selected && selected.id,
                  onSelect: selectFolder, expanded, onToggle: toggleNode, childrenById,
                }))
        ),

        ce("div", { className: "src-panel" },
          !selected
            ? ce("div", { className: "src-muted" }, "Select a folder on the left.")
            : ce(React.Fragment, null,
                ce("div", { className: "src-label" }, "Folder"),
                ce("code", { className: "src-path" }, selected.path),

                ce("div", { className: "src-label" }, "Include"),
                ce("div", { className: "src-kinds" },
                  KINDS.map(k => ce("label", { key: k.key, className: "src-check" },
                    ce("input", { type: "checkbox", checked: kinds.has(k.key), disabled: busy,
                      onChange: () => { const n = new Set(kinds); n.has(k.key) ? n.delete(k.key) : n.add(k.key); setKinds(n); } }),
                    ` ${k.label} `,
                    ce("span", { className: "src-muted" }, counts ? `(${counts[k.key]})` : "(…)")))
                ),

                ce("div", { className: "src-label" }, "Tags"),
                ce("div", { className: "src-chips" },
                  pickedTags.length === 0 && ce("span", { className: "src-muted" }, "No tags picked yet."),
                  pickedTags.map(t => ce("span", {
                    key: t.name, className: `src-chip ${t.id ? "src-chip-tag" : "src-chip-new"}`,
                    title: t.id ? "Existing tag" : "New tag; created when you apply",
                  },
                    ce(IconTag), " ", t.name, t.id ? "" : " (new)",
                    ce("button", { className: "src-chip-x", disabled: busy, title: "Remove",
                      onClick: () => setPickedTags(pickedTags.filter(x => x !== t)) }, "×")))
                ),
                ce("div", { className: "src-tag-input-row" },
                  ce("input", { className: "src-input src-tag-input", type: "text", list: tagListId,
                    placeholder: "Type a tag name, Enter to add", value: tagInput, disabled: busy,
                    onChange: e => setTagInput(e.target.value),
                    onKeyDown: e => { if (e.key === "Enter") { e.preventDefault(); addTagFromInput(); } } }),
                  ce("datalist", { id: tagListId }, allTags.map(t => ce("option", { key: t.id, value: t.name }))),
                  ce("button", { className: "src-btn src-btn-secondary", onClick: () => addTagFromInput(), disabled: busy || !tagInput.trim() },
                    ce(IconPlus), " Add"),
                  ce("button", { className: "src-btn src-btn-secondary", disabled: busy, title: "Add a tag named after this folder",
                    onClick: () => addTagFromInput(folderBase) }, ce(IconFolder), ` "${folderBase}"`)
                ),

                ce("label", { className: "src-check src-save-rule" },
                  ce("input", { type: "checkbox", checked: saveRule, disabled: busy, onChange: () => setSaveRule(!saveRule) }),
                  " Also tag new files added to this folder later (save as a rule)"),

                ce("div", { className: "src-actions" },
                  ce("button", { className: "src-btn src-btn-primary", disabled: !canRun, onClick: () => run("ADD") }, ce(IconTag), " Add tags"),
                  ce("button", { className: "src-btn src-btn-secondary", disabled: !canRun, onClick: () => run("REMOVE"),
                    title: "Remove these tags from everything in the folder" }, "Remove tags"),
                  busy && ce("span", { className: "src-progress-msg" }, ce(IconSpinner), " ", progress || "Working…"))
              )
        )
      ),

      ce("div", { className: "src-rules" },
        ce("div", { className: "src-rules-head" },
          ce("span", { className: "src-label" }, `Rules (${rules.length})`),
          ce("span", { className: "src-muted" }, "New files found by a scan under these folders get the rule's tags."),
          ce("span", { className: "src-rules-btns" },
            sanitizeRules.length > 0 && ce("button", { className: "src-btn src-btn-secondary src-btn-sm", disabled: busy,
              onClick: importSanitizeRules, title: "Copy the Folder Tags rules saved by MRStashSanitize" },
              `Import ${plural(sanitizeRules.length, "rule")} from Sanitize`),
            ce("button", { className: "src-btn src-btn-secondary src-btn-sm", disabled: busy || rules.length === 0, onClick: applyAllRules,
              title: "Re-apply every rule to everything already in its folder" }, "Apply all rules now"))
        ),
        rules.map((r, i) => ce("div", { key: r.folder_path, className: "src-rule" },
          ce("code", { className: "src-path src-rule-path", title: r.folder_path,
            onClick: async () => { const f = await fetchFolderByPath(r.folder_path).catch(() => null); if (f) selectFolder(f); } },
            r.folder_path),
          ce("span", { className: "src-chips" },
            r.tags.map(t => ce("span", { key: t.id, className: "src-chip src-chip-tag" }, ce(IconTag), " ", tagLabel(t)))),
          ce("span", { className: "src-muted" }, (r.kinds || ALL_KIND_KEYS).join(", ")),
          ce("button", { className: "src-icon-btn", title: "Delete rule", disabled: busy, onClick: () => deleteRule(i) }, ce(IconX))
        ))
      )
    );
  }

  // ══ Modal shell ═══════════════════════════════════════════════════════════════

  const TABS = [
    ["civitai", "Civitai Info", "Fill scenes from Civitai Collection Sync's sidecars. Preview first; nothing is written until you apply."],
    ["folders", "Folder Tags", "Tag every scene, image and gallery in a library folder and its sub-folders, and keep tagging new files there."],
  ];

  function SourcererModal({ onClose }) {
    const [view, setView] = useState("civitai");
    const [mounted, setMounted] = useState({ civitai: true });
    const [busyMap, setBusyMap] = useState({});
    const busyRef = useRef(false);
    const pressRef = useRef(false);
    const busy = Object.values(busyMap).some(Boolean);
    busyRef.current = busy;
    const setBusyFlag = (k, v) => setBusyMap(m => (m[k] === v ? m : { ...m, [k]: v }));

    useEffect(() => {
      const prevOverflow = document.body.style.overflow;
      document.body.style.overflow = "hidden";
      const onKey = e => { if (e.key === "Escape" && !busyRef.current) onClose(); };
      document.addEventListener("keydown", onKey);
      return () => { document.body.style.overflow = prevOverflow; document.removeEventListener("keydown", onKey); };
    }, []);

    function switchView(v) { setMounted(m => ({ ...m, [v]: true })); setView(v); }
    const current = TABS.find(t => t[0] === view);

    return ce("div", { className: "src-overlay", ...backdropHandlers(onClose, busyRef, pressRef) },
      ce("div", { className: "src-modal", role: "dialog", "aria-label": "Sourcerer" },
        ce("div", { className: "src-modal-header" },
          ce("div", { className: "src-header-left" },
            ce("div", { className: "src-tabs" },
              TABS.map(([key, label]) => ce("button", { key, className: `src-tab-btn ${view === key ? "src-tab-active" : ""}`,
                onClick: () => switchView(key) }, label))),
            ce("h2", null, "Sourcerer · ", current[1]),
            ce("p", { className: "src-subtitle" }, current[2])
          ),
          ce("button", { className: "src-close-btn", onClick: onClose, disabled: busy, title: busy ? "Busy…" : "Close (Esc)" }, ce(IconX))
        ),
        // Both tabs stay mounted once opened, so switching keeps a preview or a picked folder.
        ce("div", { className: "src-modal-body", style: view === "civitai" ? undefined : { display: "none" } },
          mounted.civitai && ce(CivitaiTab, { busyRef, setBusyFlag })),
        ce("div", { className: "src-modal-body", style: view === "folders" ? undefined : { display: "none" } },
          mounted.folders && ce(FolderTagsTab, { setBusyFlag }))
      )
    );
  }

  // ── Mount / unmount ───────────────────────────────────────────────────────────

  let modalRoot = null;
  let reactRoot = null;

  function openModal() {
    if (!modalRoot) {
      modalRoot = document.createElement("div");
      modalRoot.id = "src-modal-root";
      document.body.appendChild(modalRoot);
    }
    const el = ce(SourcererModal, { onClose: closeModal });
    if (ReactDOM.createRoot && !ReactDOM.render) {
      reactRoot = reactRoot || ReactDOM.createRoot(modalRoot);
      reactRoot.render(el);
    } else {
      ReactDOM.render(el, modalRoot);
    }
  }

  function closeModal() {
    if (reactRoot) { reactRoot.unmount(); reactRoot = null; }
    else if (modalRoot) ReactDOM.unmountComponentAtNode(modalRoot);
  }

  // ── Navbar button ─────────────────────────────────────────────────────────────

  function injectNavButton() {
    if (document.getElementById("src-nav-btn")) return;
    const navbar = document.querySelector(".navbar") || document.querySelector("nav");
    if (!navbar) return;
    const target =
      navbar.querySelector(".navbar-buttons") ||
      navbar.querySelector(".ml-auto.navbar-nav") ||
      navbar.querySelector(".navbar-nav:last-child") ||
      navbar;
    const btn = document.createElement("button");
    btn.id = "src-nav-btn";
    btn.type = "button";
    btn.title = "Sourcerer: Civitai Info / Folder Tags";
    btn.setAttribute("aria-label", btn.title);
    btn.innerHTML = WAND_SVG;
    btn.addEventListener("click", openModal);
    target.insertBefore(btn, target.firstChild);
    LOG("Nav button injected");
  }

  // Exposed for tests and for other plugins that want to open it.
  window.MRStashSourcerer = { open: openModal, close: closeModal, injectNavButton, mergeRules, optionsFromConfig };

  setTimeout(injectNavButton, 800);
  if (PluginApi && PluginApi.Event && PluginApi.Event.addEventListener) {
    PluginApi.Event.addEventListener("stash:location", () => setTimeout(injectNavButton, 300));
  }
  LOG("Plugin loaded");
})();
