(function () {
  "use strict";

  // MRStash Sourcerer: a wand button in Stash's navbar opens a modal with three tabs.
  //   Civitai Info  fill scenes from Civitai Collection Sync's .json sidecars: options,
  //                 a preview of every change, then apply all or a selection.
  //   Folder Tags   tag everything under a library folder; saved rules tag new files on scan.
  //   Collections   the Civitai collection sync: API key, collections, progress, pacing.
  // The Python side (MRStashSourcerer.py) does the Civitai work as plugin tasks and writes
  // civitai_status.json / civitai_report.json into assets/, which this polls.

  const PLUGIN_ID = "MRStashSourcerer";
  const SANITIZE_ID = "MRStashSanitize";
  const RULES_SETTING = "folder_tag_rules";
  const BULK_CHUNK = 200;

  const PluginApi = window.PluginApi;
  const React = window.React || PluginApi.React;
  const ReactDOM = window.ReactDOM || PluginApi.ReactDOM;
  const { useState, useEffect, useRef, useMemo, useCallback } = React;
  const memo = React.memo || (f => f);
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
    const d = await gqlQuery(
      `mutation RunPluginTask($plugin_id: ID!, $task_name: String!, $args: [PluginArgInput!]) {
        runPluginTask(plugin_id: $plugin_id, task_name: $task_name, args: $args)
      }`,
      { plugin_id: PLUGIN_ID, task_name: taskName, args: list }
    );
    return d && d.runPluginTask;    // the job id
  }

  // A quick, read-only call answered at once (no job in Stash's task queue), e.g. mode "browse".
  async function runPluginOperation(args) {
    const d = await gqlQuery(
      `mutation RunPluginOperation($plugin_id: ID!, $args: Map) { runPluginOperation(plugin_id: $plugin_id, args: $args) }`,
      { plugin_id: PLUGIN_ID, args: args || {} });
    const out = d && d.runPluginOperation;
    if (out && typeof out === "object" && out.error) throw new Error(out.error);
    return out;
  }

  // no-store instead of a ?t=<now> cache-buster: a new address per poll left one more cached
  // response behind every 0.7–10 s for as long as the modal stayed open (task #589).
  async function fetchAssetJSON(filename) {
    const res = await fetch(`/plugin/${PLUGIN_ID}/assets/${filename}`, { cache: "no-store" });
    if (!res.ok) return null;
    try { return await res.json(); } catch (_) { return null; }
  }

  // Polls the status file until the run tagged runId reports done or error.
  // One request at a time (the next is scheduled after the last one answered, so a slow Stash
  // doesn't pile up overlapping fetches), and onUpdate only fires when the status actually
  // changed, so an unchanged status doesn't re-render the whole list every 0.7 s (task #589).
  // A background browser tab skips its polls (task #591): with links opening Stash in more tabs,
  // only the tab you're looking at asks for status files.
  function pageHidden() { return typeof document !== "undefined" && !!document.hidden; }

  function pollRun(runId, onUpdate, onDone, onError, maxMs) {
    const start = Date.now();
    let stopped = false;
    let timer = null;
    let last = "";
    async function tick() {
      timer = null;
      if (stopped) return;
      if (Date.now() - start > (maxMs || 1_800_000)) {
        stop(); onError("Timed out waiting for the task. It may still be running; see Settings → Logs.");
        return;
      }
      if (pageHidden()) { timer = setTimeout(tick, 2000); return; }
      const s = await fetchAssetJSON("civitai_status.json").catch(() => null);
      if (stopped) return;
      if (s && s.run_id === runId) {
        const sig = JSON.stringify(s);
        if (sig !== last) { last = sig; onUpdate(s); }
        if (s.status === "done") { stop(); onDone(s); return; }
        if (s.status === "error") { stop(); onError(s.message || "Task failed."); return; }
      }
      timer = setTimeout(tick, 700);
    }
    function stop() { stopped = true; if (timer) clearTimeout(timer); timer = null; }
    timer = setTimeout(tick, 700);
    return stop;
  }

  async function loadPluginConfig(id) {
    const d = await gqlQuery(`query { configuration { plugins } }`);
    return ((d.configuration || {}).plugins || {})[id || PLUGIN_ID] || {};
  }

  // configurePlugin replaces the plugin's whole settings map, so always merge.
  // A patch value of undefined removes that setting (JSON drops it), so it falls back to its default.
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
  const IconCloud   = () => svg(14, 2, ce("path", { d: "M18 10h-1.26A8 8 0 1 0 9 20h9a5 5 0 0 0 0-10z" }));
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

  // ── Open in a new tab (task #591) ─────────────────────────────────────────────
  // Each row links its creator and tags to Stash's own pages (/studios/<id>/scenes,
  // /performers/<id>/scenes, /tags/<id>/scenes): real links, so middle-click, Ctrl/Cmd-click and
  // "Open in new tab" work, and the page's filter state lives in Stash's own URL. A plain click uses
  // a named target per studio/performer/tag, so clicking the same tag again goes to the tab that
  // already shows it instead of opening another one. Nothing is fetched until a tab is opened, and
  // those tabs are ordinary Stash pages: Sourcerer doesn't poll in them (its modal isn't open there).
  const TAGS_SHOWN = 12;   // per row before "+N more"; the report holds at most 40 (LINK_TAGS)
  function tabName(kind, id) { return `mrstash-${kind}-${id}`; }
  function stashLink(kind, id, label, title) {
    return ce("a", { key: kind + id, className: `src-open-link src-open-${kind}`, href: `/${kind}s/${encodeURIComponent(id)}/scenes`,
      target: tabName(kind, id), title }, label);
  }

  const RowLinks = memo(function RowLinks({ links }) {
    const [all, setAll] = useState(false);
    if (!links) return null;
    const c = links.creator;
    const tags = links.tags || NO_ROWS;
    const drawn = all ? tags : tags.slice(0, TAGS_SHOWN);
    return ce("div", { className: "src-open" },
      c && ce("div", { className: "src-open-who" },
        ce("span", { className: "src-muted" }, "By "), ce("strong", null, c.username), " ",
        c.studio_id && stashLink("studio", c.studio_id, "their scenes", `Scenes of the studio ${c.username} in a new tab`),
        c.performer_id && stashLink("performer", c.performer_id, c.studio_id ? "as performer" : "their scenes",
          `Scenes with the performer ${c.username} in a new tab`),
        !c.studio_id && !c.performer_id && ce("span", { className: "src-muted", title: "No studio or performer by this name in Stash yet; apply, then preview again" }, "not in Stash yet"),
        c.url && ce("a", { className: "src-open-link src-open-civitai", href: `${c.url}/videos`, target: "_blank", rel: "noreferrer",
          title: `${c.username}'s videos on Civitai, in a new tab` }, ce(IconLink), " videos on Civitai")),
      tags.length > 0 && ce("div", { className: "src-open-tags" },
        ce("span", { className: "src-muted" }, "Open tag: "),
        drawn.map(t => t.id
          ? stashLink("tag", t.id, t.name, `Scenes tagged ${t.name}, in a new tab`)
          : ce("span", { key: "n:" + t.name, className: "src-open-link src-open-none", title: "Not a Stash tag yet" }, t.name)),
        tags.length > drawn.length && ce("button", { type: "button", className: "src-open-more", onClick: () => setAll(true) },
          `+${tags.length - drawn.length} more`))
    );
  });

  // Rows are drawn ROW_PAGE at a time ("Show more"): a preview of a whole library can list
  // thousands of scenes, each with a handful of chips, and drawing them all made every keystroke
  // in the filter and every progress update slow (task #589).
  const ROW_PAGE = 200;
  const NO_ROWS = [];

  // memo + stable onToggle/onApplyOne: a row only re-renders when its own item, selection,
  // applied mark or the busy flag changes, not on every status poll or selection elsewhere.
  const CivitaiRow = memo(function CivitaiRow({ item, selected, onToggle, onApplyOne, busy, applied }) {
    return ce("div", { className: `src-row ${selected ? "src-row-selected" : ""} ${applied ? "src-row-applied" : ""}` },
      ce("input", { type: "checkbox", className: "src-row-check", checked: selected, disabled: busy || applied,
        onChange: () => onToggle(item.scene_id) }),
      ce("div", { className: "src-row-main" },
        ce("div", { className: "src-row-head" },
          ce("a", { className: "src-row-title", href: `/scenes/${item.scene_id}`, target: tabName("scene", item.scene_id),
            title: "Open the scene in a new tab" }, item.title || basename(item.path)),
          item.civitai_url && ce("a", { className: "src-row-link", href: item.civitai_url, target: "_blank", rel: "noreferrer" },
            ce(IconLink), " Civitai")
        ),
        ce("div", { className: "src-row-path", title: item.path }, item.path),
        ce(DiffChips, { diff: item.diff || {} }),
        ce(RowLinks, { links: item.links })
      ),
      applied
        ? ce("span", { className: "src-applied" }, ce(IconCheck), " Applied")
        : ce("button", { className: "src-btn src-btn-secondary src-btn-sm", disabled: busy, onClick: () => onApplyOne(item.scene_id),
            title: "Apply just this scene" }, "Apply")
    );
  });

  // Lower-cased text the filter box searches, worked out once per report rather than per keystroke.
  function rowHaystack(p) { return `${p.title} ${p.path} ${(p.changes || []).join(" ")}`.toLowerCase(); }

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
    const [limit, setLimit]         = useState(ROW_PAGE);
    const stopRef = useRef(null);
    const startedRef = useRef(false);
    const aliveRef = useRef(true);

    const busy = phase !== "idle";
    useEffect(() => { setBusyFlag("civitai", busy); }, [busy]);

    useEffect(() => {
      loadPluginConfig().then(cfg => { const o = optionsFromConfig(cfg); setOpts(o); setSavedOpts(o); })
        .catch(e => { setOpts({ ...CIVITAI_DEFAULTS }); setSavedOpts({ ...CIVITAI_DEFAULTS }); setErrorMsg("Couldn't load settings: " + e.message); });
      fetchAssetJSON("civitai_report.json").then(r => {
        if (r && !startedRef.current) loadReport(r);
      }).catch(() => {});
      return () => { aliveRef.current = false; if (stopRef.current) stopRef.current(); stopRef.current = null; };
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
      // Closed while the task was being started: don't leave a poll running with nothing to show it.
      if (!aliveRef.current) return;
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

    // Task #567: files named after a Civitai id but without a sidecar get one from Civitai (and their scene filled).
    async function lookup() {
      setErrorMsg(""); setMessage("");
      setPhase("looking");
      try { if (dirty) await saveOptions(); }
      catch (e) { setPhase("idle"); setErrorMsg("Couldn't save the options: " + e.message); return; }
      await startRun("Look up Civitai metadata", { scene_ids: "all" }, async s => {
        setMessage((s.message || "Look-up finished.") + " Preview again to see the rest.");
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

    const applyRef = useRef(apply);
    applyRef.current = apply;
    const onToggle = useCallback(id => setSelected(prev => { const n = new Set(prev); n.has(id) ? n.delete(id) : n.add(id); return n; }), []);
    const onApplyOne = useCallback(id => applyRef.current([id]), []);

    const pending = (report && report.pending) || NO_ROWS;
    const q = search.trim().toLowerCase();
    const haystacks = useMemo(() => pending.map(rowHaystack), [pending]);
    const shown = useMemo(() => q ? pending.filter((p, i) => haystacks[i].includes(q)) : pending, [pending, haystacks, q]);
    useEffect(() => { setLimit(ROW_PAGE); }, [pending, q]);
    const drawn = shown.length > limit ? shown.slice(0, limit) : shown;
    const selectable = shown.filter(p => !applied.has(p.scene_id));
    const allShownSelected = selectable.length > 0 && selectable.every(p => selected.has(p.scene_id));
    const selCount = pending.filter(p => selected.has(p.scene_id) && !applied.has(p.scene_id)).length;
    const counts = (report && report.counts) || null;

    return ce("div", { className: "src-tab" },
      ce("div", { className: "src-bar" },
        ce("button", { className: "src-btn src-btn-primary", disabled: busy || !opts, onClick: preview },
          phase === "previewing" ? ce(IconSpinner) : ce(IconScan), " ", report ? "Preview again" : "Preview"),
        ce("button", { className: "src-btn src-btn-secondary", disabled: busy || !opts, onClick: lookup,
            title: "For files named after a Civitai image id (48213380.mp4) without a .json sidecar: ask Civitai, write the sidecar and fill the scene. Uses the Civitai API key from the Collections tab; paced, at most 100 per run." },
          phase === "looking" ? ce(IconSpinner) : ce(IconCloud), " Look up on Civitai"),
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
          drawn.map(item => ce(CivitaiRow, {
            key: item.scene_id, item, busy, applied: applied.has(item.scene_id), selected: selected.has(item.scene_id),
            onToggle, onApplyOne,
          })),
          shown.length > drawn.length && ce("div", { className: "src-more" },
            ce("span", { className: "src-muted" }, `Showing ${drawn.length} of ${shown.length}${q ? " matching" : ""}.`), " ",
            ce("button", { type: "button", className: "src-btn src-btn-secondary src-btn-sm src-more-btn",
              onClick: () => setLimit(l => l + ROW_PAGE) }, `Show ${Math.min(ROW_PAGE, shown.length - drawn.length)} more`))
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

  // ══ Collections tab ═══════════════════════════════════════════════════════════
  // The in-Stash Civitai collection sync (civitai_sync.py). The engine runs as plugin tasks;
  // this tab reads the files it writes into assets/ (no secrets in them) and Stash's job queue:
  //   civitai_sync.json         every collection's size, files on disk, backoff, last run; the loop
  //   civitai_sync_status.json  the running sync task (and the small tasks' results, by run_id)
  //   civitai_collections.json  the account's collections from the last "List"
  // Collection on/off, folder and limit are edited straight in the civitai_sync_collections
  // setting, so they don't wait for the sync to step aside. Adding by link runs the Add task,
  // which looks the collection up on Civitai.

  const SYNC_VIEW_FILE = "civitai_sync.json";
  const SYNC_STATUS_FILE = "civitai_sync_status.json";
  const SYNC_LIST_FILE = "civitai_collections.json";
  const IMPORT_FILE = "civitai_import.json";
  const IMPORT_TASK = "Import from Civitai Collection Sync";
  const IMPORT_STATE_SETTING = "civitai_sync_import_state";
  const IMPORT_MAP_SETTING = "civitai_sync_import_map";
  const KEY_SETTING = "civitai_api_key";
  const COLLECTIONS_SETTING = "civitai_sync_collections";
  const LOOP_TASK = "Sync Civitai collections (keeps running)";
  const ONCE_TASK = "Sync Civitai collections once";
  const STALE_SECONDS = 15 * 60;
  const SYNCABLE = ["Image", "Post"];

  // The pacing settings: [key, label, kind, default shown as placeholder, hint].
  const PACING = [
    ["civitai_sync_interval_hours", "Hours between rounds", "number", "6", "at least 0.25"],
    ["civitai_sync_max_files", "Max new files per collection per round", "number", "300", "0 = no cap"],
    ["civitai_sync_file_sleep", "Seconds before each file", "range", "4-10", "a number or a range like 4-10"],
    ["civitai_sync_api_sleep", "Seconds between API calls", "range", "2-5", "a number or a range"],
    ["civitai_sync_rate", "Bandwidth cap per download", "rate", "2M", "bytes a second: 500k, 1.5M; 0 = none"],
    ["civitai_sync_sleep_429", "Wait after a 429 inside a run (s)", "number", "120", "random up to 3×"],
    ["civitai_sync_pause_between", "Pause between collections (s)", "number", "30", ""],
    ["civitai_sync_max_backfill", "Max metadata backfills per round", "number", "200", "files already on disk; 0 = none"],
  ];
  const PACING_FLAGS = [
    ["civitai_sync_pg_only", "PG only (off = every rating)"],
    ["civitai_sync_no_workflows", "Don't save ComfyUI workflows"],
    ["civitai_sync_no_scan", "Don't ask Stash to scan new files"],
  ];

  function validRange(v) {
    const m = String(v).trim().match(/^(\d+(?:\.\d+)?)(?:\s*-\s*(\d+(?:\.\d+)?))?$/);
    return !!m && (m[2] === undefined || parseFloat(m[2]) >= parseFloat(m[1]));
  }
  function validRate(v) {
    return /^(0|none|off|-|\d+(\.\d+)?\s*[kKmMgG]?[bB]?)$/.test(String(v).trim());
  }
  function asFlag(v) {
    return typeof v === "string" ? ["1", "true", "yes", "on"].includes(v.trim().toLowerCase()) : !!v;
  }

  // The civitai_sync_collections setting as the raw list (unknown fields are kept on save).
  function rawCollections(cfg) {
    try {
      const v = cfg && cfg[COLLECTIONS_SETTING];
      const list = typeof v === "string" ? (v.trim() ? JSON.parse(v) : []) : v;
      return Array.isArray(list) ? list.filter(c => c && /^\d+$/.test(String(c.id || "").trim())) : [];
    } catch (_) {
      WARN("civitai_sync_collections setting is not valid JSON; ignoring it");
      return [];
    }
  }
  function normCollection(c) {
    const lim = c.max_files;
    return { ...c, id: String(c.id).trim(), name: c.name || `Collection ${c.id}`, type: c.type || "Image",
      folder: String(c.folder || ""), enabled: c.enabled !== false && asFlag(c.enabled === undefined ? true : c.enabled),
      max_files: lim === null || lim === undefined || lim === "" || isNaN(Number(lim)) || Number(lim) < 0 ? null : Math.floor(Number(lim)) };
  }

  // Same as civitai_sync.slug(): a collection name as a folder name.
  function folderSlug(name) {
    const s = String(name || "").replace(/[^\p{L}\p{N}_\- ]+/gu, "").trim().replace(/\s+/g, " ");
    return s.slice(0, 80) || "collection";
  }
  function joinPath(dir, name) { return String(dir).replace(/\/+$/, "") + "/" + name; }

  function num(n) { return Number(n || 0).toLocaleString(); }
  // Bytes in binary units, as file managers show them: 0 B, 812 KB, 3.4 GB.
  function bytes(n) {
    let v = Number(n || 0), i = 0;
    const units = ["B", "KB", "MB", "GB", "TB", "PB"];
    while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
    return `${i === 0 || v >= 100 ? Math.round(v) : v.toFixed(1)} ${units[i]}`;
  }
  // "5 min ago" / "in 2 h"
  function ago(t) {
    if (!t) return "never";
    const s = Math.round(Date.now() / 1000 - t), a = Math.abs(s);
    const txt = a < 90 ? `${a} s` : a < 5400 ? `${Math.round(a / 60)} min` : a < 172800 ? `${(a / 3600).toFixed(1)} h` : `${Math.round(a / 86400)} d`;
    return s >= 0 ? `${txt} ago` : `in ${txt}`;
  }
  function clock(t) {
    if (!t) return "";
    const d = new Date(t * 1000);
    const sameDay = d.toDateString() === new Date().toDateString();
    return sameDay ? d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })
                   : d.toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit" });
  }

  async function fetchJobs() {
    try {
      const d = await gqlQuery(`query { jobQueue { id status description progress } }`);
      return d.jobQueue || [];
    } catch (_) { return null; }   // unknown: don't guess from it
  }
  const isTaskJob = (j, task) => String(j.description || "").includes(task);

  // What the scheduled sync is doing, from the job queue (the truth while Stash is up) and the
  // loop's heartbeat in civitai_sync.json. kind: running | queued | once | handover | stalled | stopped | unknown.
  function syncState(view, jobs, now) {
    now = now || Date.now() / 1000;
    const loop = (view && view.loop) || {};
    const list = jobs || [];
    const loopJob = list.find(j => isTaskJob(j, LOOP_TASK) && j.status === "RUNNING") || list.find(j => isTaskJob(j, LOOP_TASK));
    const onceJob = list.find(j => isTaskJob(j, ONCE_TASK));
    const fresh = loop.heartbeat && now - loop.heartbeat < STALE_SECONDS;
    if (loopJob && loopJob.status === "RUNNING") {
      return { kind: "running", live: true, label: "Scheduled sync is running", detail: loop.state === "waiting" && loop.message ? `Waiting: ${loop.message}.` : "" };
    }
    if (loopJob) return { kind: "queued", label: "Scheduled sync is queued", detail: "It starts when the Stash tasks ahead of it finish." };
    if (onceJob) {
      return { kind: "once", live: onceJob.status === "RUNNING", label: onceJob.status === "RUNNING" ? "Syncing one round now" : "One round is queued",
        detail: loop.wanted ? "" : "The scheduled sync is paused; this round ends by itself." };
    }
    if (!view) return { kind: "unknown", label: "Sync status not known yet", detail: "Press Refresh to read it." };
    if (loop.wanted && jobs === null) {
      return fresh ? { kind: "running", label: "Scheduled sync is on", detail: `Last heard from ${ago(loop.heartbeat)}.` }
                   : { kind: "stalled", label: "Scheduled sync should be running but has gone quiet",
                       detail: `Last heard from ${ago(loop.heartbeat)}. Press Resume to start it again.` };
    }
    if (loop.wanted && fresh) {
      return { kind: "handover", label: "Scheduled sync is stepping aside",
        detail: "It let other Stash tasks go first and queues itself again after them." };
    }
    if (loop.wanted) {
      return { kind: "stalled", label: "Scheduled sync should be running but isn't",
        detail: `Last heard from ${ago(loop.heartbeat)} (Stash restarted, or the task was cancelled). Press Resume, ` +
                "or it restarts by itself on the next scan that adds a file." };
    }
    return { kind: "stopped", label: "Scheduled sync is paused",
      detail: `Press Resume to start it. It is the "${LOOP_TASK}" task, so Settings → Tasks → Plugin Tasks starts it too.` };
  }

  // Runs a short sync task and resolves with its status (or null if it finished without
  // writing one we could see: a sync task may overwrite the status file straight after).
  // Rejects with the task's error. alive() false stops waiting quietly (tab closed).
  function runSyncTask(task, args, { alive, onWait } = {}) {
    return new Promise(async (resolve, reject) => {
      const runId = newRunId();
      let jobId;
      try { jobId = await runPluginTask(task, { ...(args || {}), run_id: runId }); }
      catch (e) { reject(new Error(`Couldn't start "${task}": ${e.message}`)); return; }
      const start = Date.now();
      let n = 0, gone = 0;
      const tick = async () => {
        if (alive && !alive()) return;
        const s = await fetchAssetJSON(SYNC_STATUS_FILE).catch(() => null);
        if (s && s.run_id === runId && s.status === "done") { resolve(s); return; }
        if (s && s.run_id === runId && s.status === "error") { reject(new Error(s.message || `"${task}" failed`)); return; }
        if (jobId && ++n % 3 === 0) {
          const jobs = await fetchJobs();
          if (jobs) {
            const mine = jobs.find(j => String(j.id) === String(jobId));
            if (!mine) { if (++gone >= 2) { resolve(null); return; } }
            else {
              gone = 0;
              if (mine.status === "READY" && onWait) onWait(jobs.some(j => isTaskJob(j, LOOP_TASK) || isTaskJob(j, ONCE_TASK)));
            }
          }
        }
        if (Date.now() - start > 20 * 60 * 1000) {
          reject(new Error(`"${task}" hasn't finished after 20 minutes. It may still be queued; see Settings → Tasks.`));
          return;
        }
        setTimeout(tick, 700);
      };
      setTimeout(tick, 500);
    });
  }

  // ── Folder picker (in-page dialog over the Stash library tree) ────────────────

  function useFolderPicker() {
    const [pending, setPending] = useState(null);
    const pick = opts => new Promise(done => setPending({ ...(opts || {}), done }));
    const dialog = pending && ce(FolderPickerDialog, {
      ...pending, onAnswer: p => { setPending(null); pending.done(p); },
    });
    return [pick, dialog];
  }

  function FolderPickerDialog({ title, name, current, suggested, onAnswer }) {
    const [roots, setRoots] = useState(null);
    const [error, setError] = useState("");
    const [childrenById, setChildrenById] = useState({});
    const [expanded, setExpanded] = useState(new Set());
    const [selected, setSelected] = useState(null);
    const [sub, setSub] = useState(!!name);
    const pressRef = useRef(false);
    const okRef = useRef(null);
    const answeredRef = useRef(false);
    const answer = p => { if (!answeredRef.current) { answeredRef.current = true; onAnswer(p); } };

    (React.useLayoutEffect || useEffect)(() => {
      const prevFocus = document.activeElement;
      // Esc closes this dialog only, not the Sourcerer modal under it.
      const onKey = e => { if (e.key === "Escape") { e.stopPropagation(); e.preventDefault(); answer(null); } };
      window.addEventListener("keydown", onKey, true);
      return () => {
        window.removeEventListener("keydown", onKey, true);
        if (prevFocus && prevFocus.focus && document.contains(prevFocus)) prevFocus.focus();
      };
    }, []);

    useEffect(() => {
      fetchLibraryRoots().then(r => {
        setRoots(r);
        setExpanded(new Set(r.filter(x => x.id).map(x => x.id)));
      }).catch(e => setError("Couldn't load library folders: " + e.message));
    }, []);

    async function toggle(node) {
      const next = new Set(expanded);
      if (next.has(node.id)) { next.delete(node.id); setExpanded(next); return; }
      next.add(node.id); setExpanded(next);
      if (!childrenById[node.id]) {
        try {
          const f = await fetchFolderById(node.id);
          setChildrenById(prev => ({ ...prev, [node.id]: sortFolders(f.sub_folders) }));
        } catch (e) { setError("Couldn't load sub-folders: " + e.message); }
      }
    }

    const result = selected ? (sub && name ? joinPath(selected.path, folderSlug(name)) : selected.path) : null;
    const el = ce("div", {
      className: "src-confirm-overlay",
      onMouseDown: e => { pressRef.current = e.target === e.currentTarget; },
      onClick: e => { const out = pressRef.current && e.target === e.currentTarget; pressRef.current = false; if (out) answer(null); },
    },
      ce("div", { className: "src-confirm src-picker", role: "dialog", "aria-modal": "true", "aria-label": title || "Choose a folder" },
        ce("h3", { className: "src-confirm-title" }, title || "Choose a folder"),
        current && ce("div", { className: "src-muted src-picker-now" }, "Now: ", ce("code", null, current)),
        suggested && ce("div", { className: "src-picker-suggest" },
          ce("button", { type: "button", className: "src-btn src-btn-secondary src-btn-sm src-picker-default", onClick: () => answer(suggested) },
            "Use the default folder"), " ", ce("code", null, suggested)),
        error && ce("div", { className: "src-error-bar src-inline-bar" }, error),
        ce("div", { className: "src-tree src-picker-tree" },
          roots === null
            ? ce("div", { className: "src-muted" }, ce(IconSpinner), " Loading library folders…")
            : roots.length === 0
              ? ce("div", { className: "src-muted" }, "No library folders are set up in Stash.")
              : roots.map(r => ce(FolderNode, { key: r.id || r.path, node: r, depth: 0, selectedId: selected && selected.id,
                  onSelect: setSelected, expanded, onToggle: toggle, childrenById }))),
        name && ce("label", { className: "src-check" },
          ce("input", { type: "checkbox", checked: sub, onChange: () => setSub(!sub) }),
          " In a new sub-folder named ", ce("code", null, folderSlug(name))),
        ce("div", { className: "src-picker-result" },
          result ? ce(React.Fragment, null, "Syncs into ", ce("code", null, result))
                 : ce("span", { className: "src-muted" }, "Pick a folder inside the Stash library.")),
        ce("div", { className: "src-confirm-actions" },
          ce("button", { type: "button", className: "src-btn src-btn-secondary src-picker-cancel", onClick: () => answer(null) }, "Cancel"),
          ce("button", { ref: okRef, type: "button", className: "src-btn src-btn-primary src-picker-ok", disabled: !result,
            onClick: () => answer(result) }, "Use this folder"))
      )
    );
    return ReactDOM.createPortal ? ReactDOM.createPortal(el, document.body) : el;
  }

  // ── File browser (the whole filesystem Stash sees, files included) ───────────
  // For the Move over panel: finding Civitai Collection Sync's state folder without typing its path.
  // Each folder is one runPluginOperation (mode browse), answered at once. Resolves
  // { path, state } (state: what the folder's state.json holds, or null) or null.

  function useFileBrowser() {
    const [pending, setPending] = useState(null);
    const browse = opts => new Promise(done => setPending({ ...(opts || {}), done }));
    const dialog = pending && ce(FileBrowserDialog, {
      ...pending, onAnswer: p => { setPending(null); pending.done(p); },
    });
    return [browse, dialog];
  }

  function fmtSize(n) {
    n = Number(n || 0);
    if (n < 1024) return `${n} B`;
    const u = ["KB", "MB", "GB", "TB"];
    let i = -1;
    do { n /= 1024; i++; } while (n >= 1024 && i < u.length - 1);
    return `${n.toFixed(n < 10 ? 1 : 0)} ${u[i]}`;
  }

  function FileBrowserDialog({ title, start, onAnswer }) {
    const [dir, setDir] = useState(null);         // the browse answer for the folder shown
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState("");
    const pressRef = useRef(false);
    const answeredRef = useRef(false);
    const seqRef = useRef(0);
    const answer = p => { if (!answeredRef.current) { answeredRef.current = true; onAnswer(p); } };

    (React.useLayoutEffect || useEffect)(() => {
      const prevFocus = document.activeElement;
      const onKey = e => { if (e.key === "Escape") { e.stopPropagation(); e.preventDefault(); answer(null); } };
      window.addEventListener("keydown", onKey, true);
      return () => {
        window.removeEventListener("keydown", onKey, true);
        if (prevFocus && prevFocus.focus && document.contains(prevFocus)) prevFocus.focus();
      };
    }, []);

    async function open(path, fallback) {
      const seq = ++seqRef.current;
      setLoading(true); setError("");
      try {
        const d = await runPluginOperation({ mode: "browse", path: path || "" });
        if (seq !== seqRef.current) return;
        setDir(d);
      } catch (e) {
        if (seq !== seqRef.current) return;
        if (fallback !== undefined) { open(fallback); return; }   // a saved folder that's gone: start over
        setError(e.message);
      } finally { if (seq === seqRef.current) setLoading(false); }
    }
    useEffect(() => { open(start || "", start ? "" : undefined); }, []);

    const state = dir && dir.state;
    const isState = !!(state && !state.error);
    const crumbs = [];
    if (dir) {
      let acc = "";
      crumbs.push({ name: "/", path: "/" });
      for (const part of dir.path.split("/").filter(Boolean)) { acc += "/" + part; crumbs.push({ name: part, path: acc }); }
    }
    const el = ce("div", {
      className: "src-confirm-overlay",
      onMouseDown: e => { pressRef.current = e.target === e.currentTarget; },
      onClick: e => { const out = pressRef.current && e.target === e.currentTarget; pressRef.current = false; if (out) answer(null); },
    },
      ce("div", { className: "src-confirm src-picker src-fb", role: "dialog", "aria-modal": "true", "aria-label": title || "Choose a folder" },
        ce("h3", { className: "src-confirm-title" }, title || "Choose a folder"),
        ce("div", { className: "src-fb-crumbs" },
          crumbs.map((c, i) => ce(React.Fragment, { key: c.path },
            i > 1 ? ce("span", { className: "src-muted" }, "/") : null,
            ce("button", { type: "button", className: "src-fb-crumb", disabled: loading, onClick: () => open(c.path) }, c.name))),
          loading && ce(IconSpinner)),
        error && ce("div", { className: "src-error-bar src-inline-bar" }, error),
        ce("div", { className: "src-tree src-picker-tree src-fb-list" },
          !dir ? ce("div", { className: "src-muted" }, loading ? "Loading…" : "")
            : ce(React.Fragment, null,
                dir.parent && ce("div", { className: "src-node src-fb-up", onClick: () => !loading && open(dir.parent) },
                  ce("span", { className: "src-caret" }, "↰"), ce("span", { className: "src-node-name" }, "..")),
                dir.dirs.map(n => ce("div", { key: "d" + n, className: "src-node src-fb-dir", title: joinPath(dir.path, n),
                  onClick: () => !loading && open(joinPath(dir.path, n)) },
                  ce("span", { className: "src-caret" }, "▸"), ce(IconFolder), " ", ce("span", { className: "src-node-name" }, n))),
                dir.files.map(f => ce("div", { key: "f" + f.name,
                  className: `src-node src-fb-file ${f.name === "state.json" ? "src-fb-hit" : ""}` },
                  ce("span", { className: "src-caret" }), ce("span", { className: "src-node-name" }, f.name),
                  ce("span", { className: "src-muted src-fb-size" }, fmtSize(f.size)))),
                !dir.dirs.length && !dir.files.length && ce("div", { className: "src-muted src-fb-empty" }, "Empty folder."),
                dir.truncated && ce("div", { className: "src-muted" }, "Only the first 2000 folders and files are shown."))),
        ce("div", { className: "src-picker-result src-fb-verdict" },
          !dir ? null
            : isState ? ce("div", { className: "src-fb-ok" },
                ce(IconCheck), " Civitai Collection Sync's state folder: ",
                `${state.collections.length} collection${state.collections.length === 1 ? "" : "s"}, ${state.archives} download archive${state.archives === 1 ? "" : "s"}`,
                state.collections.length ? ce("div", { className: "src-muted" },
                  state.collections.slice(0, 8).map(c => c.name).join(" · ") + (state.collections.length > 8 ? " · …" : "")) : null)
            : state && state.error ? ce("div", { className: "src-cbad" }, state.error)
            : ce("span", { className: "src-muted" }, "Open the folder that holds state.json and archives/ (the Docker service's /state volume).")),
        ce("div", { className: "src-confirm-actions" },
          ce("button", { type: "button", className: "src-btn src-btn-secondary src-picker-cancel", onClick: () => answer(null) }, "Cancel"),
          ce("button", { type: "button", className: "src-btn src-btn-primary src-picker-ok", disabled: !isState || loading,
            onClick: () => answer({ path: dir.path, state }) }, "Use this folder"))
      )
    );
    return ReactDOM.createPortal ? ReactDOM.createPortal(el, document.body) : el;
  }

  // ── Pieces ────────────────────────────────────────────────────────────────────

  function SyncBar({ have, total, live }) {
    const pct = total > 0 ? Math.min(100, (have / total) * 100) : 0;
    return ce("div", { className: `src-cbar ${total > 0 && have >= total ? "src-cbar-done" : ""} ${live ? "src-cbar-live" : ""}` },
      ce("i", { style: { width: `${pct.toFixed(1)}%` } }));
  }

  const RESULT_LABEL = { ok: "done", capped: "stopped at the per-round cap", rate_limited: "rate-limited", error: "error" };

  function CollectionCard({ c, stats, live, busy, onToggle, onFolder, onLimit, onSyncNow, onRecheck, onRemove, globalMax }) {
    const s = stats || {};
    const total = live && live.total != null ? live.total : s.total;
    const have = s.on_disk || 0;
    const folderStale = s.folder && s.folder !== c.folder;
    const [limit, setLimit] = useState(c.max_files == null ? "" : String(c.max_files));
    useEffect(() => { setLimit(c.max_files == null ? "" : String(c.max_files)); }, [c.max_files]);
    const commitLimit = () => {
      const v = limit.trim();
      const next = v === "" ? null : Math.max(0, parseInt(v, 10));
      if (v !== "" && isNaN(next)) { setLimit(c.max_files == null ? "" : String(c.max_files)); return; }
      if (next !== c.max_files) onLimit(next);
    };
    const syncable = SYNCABLE.includes(c.type);
    const resting = s.backing_off || (s.backoff_until && s.backoff_until > Date.now() / 1000);
    const last = s.last_end
      ? [RESULT_LABEL[s.last_result] || s.last_result || "finished", `${num(s.last_downloaded)} new`, `${num(s.last_skipped)} already had`,
         s.last_metadata ? `${num(s.last_metadata)} metadata` : null, s.last_failed ? `${num(s.last_failed)} failed` : null, ago(s.last_end)]
          .filter(Boolean).join(" · ")
      : "not synced yet";

    return ce("div", { className: `src-ccard ${c.enabled ? "" : "src-ccard-off"}`, "data-id": c.id },
      ce("div", { className: "src-ccard-head" },
        ce("div", { className: "src-ccard-title" },
          ce("a", { href: `https://civitai.com/collections/${c.id}`, target: "_blank", rel: "noreferrer", className: "src-ccard-name" }, c.name),
          ce("span", { className: "src-pill" }, c.type),
          live && ce("span", { className: "src-pill src-pill-live" }, "syncing"),
          !c.enabled && ce("span", { className: "src-pill" }, "off"),
          resting && ce("span", { className: "src-pill src-pill-warn" }, "resting")),
        ce("label", { className: "src-switch", title: c.enabled ? "Synced in every round" : "Left out of the rounds" },
          ce("input", { type: "checkbox", className: "src-ccard-toggle", checked: !!c.enabled, disabled: busy, onChange: () => onToggle(!c.enabled) }),
          c.enabled ? " On" : " Off")),
      ce("div", { className: "src-ccard-folder" },
        ce(IconFolder), " ", ce("code", { title: c.folder }, c.folder),
        ce("button", { className: "src-btn src-btn-secondary src-btn-sm", disabled: busy, onClick: onFolder }, "Change")),
      !syncable && ce("div", { className: "src-cwarn" }, `${c.type} collections aren't synced by Sourcerer.`),
      s.docker_overlap && c.enabled && ce("div", { className: `src-cline src-coverlap ${s.docker_overlap.active ? "src-cbad" : "src-cwarn"}` },
        "⚠ ", s.docker_overlap.message),
      total != null
        ? ce(React.Fragment, null,
            ce(SyncBar, { have, total }),
            ce("div", { className: "src-cline" },
              `${num(Math.min(have, total))} of ${num(total)} on disk · `,
              have >= total ? "all here" : `${num(total - have)} left`,
              have > total ? ` (+${num(have - total)} more in the folder than the collection has)` : "",
              s.bytes != null ? ce("span", { className: "src-cbytes", title: "Space the folder's files take (media, sidecars, workflows)" }, ` · ${bytes(s.bytes)}`) : null))
        : ce("div", { className: "src-cline" }, `${num(have)} on disk · collection size not known yet (the next sync counts it)`,
            s.bytes != null ? ce("span", { className: "src-cbytes", title: "Space the folder's files take (media, sidecars, workflows)" }, ` · ${bytes(s.bytes)}`) : null),
      folderStale && ce("div", { className: "src-cline src-muted" }, "Counts are for the old folder until the next sync or Refresh."),
      live && ce(React.Fragment, null,
        live.total ? ce(SyncBar, { have: live.checked || 0, total: live.total, live: true }) : null,
        ce("div", { className: "src-cline src-clive" },
          live.total != null ? `This run: ${num(live.checked)} of ${num(live.total)} checked` : "This run: listing the collection…",
          ` · ${num(live.new)} new · ${num(live.skipped)} already had`)),
      ce("div", { className: `src-cline ${s.last_result === "error" ? "src-cbad" : s.last_result === "ok" ? "src-cok" : ""}` }, "Last run: ", last),
      resting && ce("div", { className: "src-cwarn" },
        `Rate-limited by Civitai: resting until ${clock(s.backoff_until)} (${ago(s.backoff_until)}). Sync now overrides it.`),
      s.last_error && !resting && ce("div", { className: "src-cbad src-cline" }, s.last_error),
      ce("div", { className: "src-ccard-foot" },
        ce("label", { className: "src-limit", title: "Max new files this collection takes per round. Blank = the global setting." },
          "Max new files / round ",
          ce("input", { className: "src-input src-limit-input", type: "number", min: 0, inputMode: "numeric", value: limit, disabled: busy,
            placeholder: globalMax === "0" ? "no cap" : globalMax,
            onChange: e => setLimit(e.target.value), onBlur: commitLimit,
            onKeyDown: e => { if (e.key === "Enter") { e.preventDefault(); commitLimit(); } } })),
        ce("span", { className: "src-ccard-btns" },
          ce("button", { className: "src-btn src-btn-secondary src-btn-sm", disabled: busy || !syncable, onClick: onSyncNow,
            title: "Sync just this collection now, ignoring its rest after a 429" }, "Sync now"),
          ce("button", { className: "src-btn src-btn-secondary src-btn-sm", disabled: busy, onClick: onRecheck,
            title: "Forget what was downloaded; files on disk are still skipped, deleted ones come back" }, "Re-check all"),
          ce("button", { className: "src-btn src-btn-secondary src-btn-sm src-btn-warn", disabled: busy, onClick: onRemove }, "Remove")))
    );
  }

  // ── The tab ───────────────────────────────────────────────────────────────────

  function CollectionsTab({ active, setBusyFlag }) {
    const [cfgLoaded, setCfgLoaded] = useState(false);
    const [hasKey, setHasKey]       = useState(false);   // only whether a key is saved; the key itself is never kept
    const [keyInput, setKeyInput]   = useState("");
    const [cols, setCols]           = useState([]);
    const [root, setRoot]           = useState("");
    const [pacing, setPacing]       = useState({});
    const [savedPacing, setSavedPacing] = useState({});
    const [showPacing, setShowPacing] = useState(false);
    const [view, setView]           = useState(null);
    const [status, setStatus]       = useState(null);
    const [jobs, setJobs]           = useState(null);
    const [found, setFound]         = useState(null);    // civitai_collections.json
    const [link, setLink]           = useState("");
    const [linkFolder, setLinkFolder] = useState("");
    const [work, setWork]           = useState({});      // what's in flight: { list: "msg", add: "msg", ... }
    const [message, setMessage]     = useState("");
    const [errorMsg, setErrorMsg]   = useState("");
    const [impSource, setImpSource] = useState("");
    const [impMap, setImpMap]       = useState("");
    const [impReport, setImpReport] = useState(null);   // civitai_import.json
    const [showImport, setShowImport] = useState(false);
    const aliveRef = useRef(true);
    const [askConfirm, confirmDialog] = useConfirm();
    const [pickFolder, pickerDialog] = useFolderPicker();
    const [browseFiles, browserDialog] = useFileBrowser();

    const saving = !!work.save;
    useEffect(() => { setBusyFlag("collections", saving); }, [saving]);
    const begin = (k, msg) => setWork(w => ({ ...w, [k]: msg || "Working…" }));
    const end = k => setWork(w => { const n = { ...w }; delete n[k]; return n; });

    function applyConfig(cfg) {
      setHasKey(!!String(cfg[KEY_SETTING] || "").trim());
      setCols(rawCollections(cfg).map(normCollection));
      setRoot(String(cfg.civitai_sync_root || ""));
      setImpSource(String(cfg[IMPORT_STATE_SETTING] || ""));
      setImpMap(String(cfg[IMPORT_MAP_SETTING] || ""));
      const p = {};
      for (const [k] of PACING) p[k] = cfg[k] === undefined || cfg[k] === null ? "" : String(cfg[k]);
      for (const [k] of PACING_FLAGS) p[k] = asFlag(cfg[k]);
      setPacing(p); setSavedPacing(p);
      setCfgLoaded(true);
    }
    async function reloadConfig() {
      try { applyConfig(await loadPluginConfig()); }
      catch (e) { setErrorMsg("Couldn't load the plugin settings: " + e.message); }
    }

    // One poll at a time (a slow Stash must not stack them up), and state is only replaced when the
    // answer changed, so an idle tab doesn't re-render every collection card every few seconds (task #589).
    const pollingRef = useRef(null);
    const seenRef = useRef({});
    const setChanged = (k, val, set) => {
      const sig = JSON.stringify(val === undefined ? null : val);
      if (seenRef.current[k] !== sig) { seenRef.current[k] = sig; set(val); }
    };
    const [, setMinute] = useState(0);
    function poll() {
      const p = (async () => {
        const [v, s, j] = await Promise.all([
          fetchAssetJSON(SYNC_VIEW_FILE).catch(() => null),
          fetchAssetJSON(SYNC_STATUS_FILE).catch(() => null),
          fetchJobs(),
        ]);
        if (aliveRef.current) {
          if (v) setChanged("view", v, setView);
          setChanged("status", s, setStatus);
          setChanged("jobs", j, setJobs);
          // "Last heard from 3 min ago" and the stalled check depend on the clock: redraw once a minute.
          setChanged("minute", Math.floor(Date.now() / 60000), setMinute);
        }
        return { v, j };
      })().finally(() => { if (pollingRef.current === p) pollingRef.current = null; });
      pollingRef.current = p;
      return p;
    }

    useEffect(() => {
      aliveRef.current = true;
      reloadConfig();
      fetchAssetJSON(SYNC_LIST_FILE).then(f => { if (f && aliveRef.current) setFound(f); }).catch(() => {});
      fetchAssetJSON(IMPORT_FILE).then(f => { if (f && aliveRef.current) setImpReport(f); }).catch(() => {});
      poll().then(({ v, j }) => {
        // An old (or missing) view: refresh it, unless a sync task is busy (it would have to step aside).
        const syncing = (j || []).some(x => isTaskJob(x, LOOP_TASK) || isTaskJob(x, ONCE_TASK));
        if (!syncing && (!v || Date.now() / 1000 - (v.updated_at || 0) > 600)) refresh(true);
      });
      return () => { aliveRef.current = false; };
    }, []);

    // Poll while the tab is showing: every 4 s while something runs, else every 10 s.
    const st = syncState(view, jobs);
    const liveRun = !!st.live && !!status && status.status === "running";
    useEffect(() => {
      if (!active) return undefined;
      const iv = setInterval(() => { if (!pollingRef.current && !pageHidden()) poll(); }, st.live || Object.keys(work).length ? 4000 : 10000);
      // Back in the foreground: catch up straight away rather than at the next tick.
      const onVis = () => { if (!pageHidden() && !pollingRef.current) poll(); };
      document.addEventListener("visibilitychange", onVis);
      return () => { clearInterval(iv); document.removeEventListener("visibilitychange", onVis); };
    }, [active, !!st.live, Object.keys(work).length]);

    const alive = () => aliveRef.current;
    async function task(key, msg, name, args) {
      begin(key, msg); setErrorMsg("");
      try {
        return await runSyncTask(name, args, { alive,
          onWait: syncing => aliveRef.current && begin(key, syncing ? `${msg} (waiting for the sync to step aside)` : `${msg} (queued behind other Stash tasks)`) });
      } finally {
        if (aliveRef.current) end(key);
      }
    }

    async function refresh(quiet) {
      try {
        await task("refresh", "Refreshing counts…", "Civitai sync status", {});
        await poll();
      } catch (e) { if (!quiet && aliveRef.current) setErrorMsg(e.message); }
    }

    // ── API key
    async function saveKey() {
      const k = keyInput.trim();
      if (!k) return;
      if (/\s/.test(k) || k.length < 16) { setErrorMsg("That doesn't look like a Civitai API key (one long word, no spaces)."); return; }
      begin("save"); setErrorMsg(""); setMessage("");
      try {
        await savePluginSettings({ [KEY_SETTING]: k });
        setKeyInput(""); setHasKey(true);
        setMessage("API key saved. It is kept in Stash's plugin settings and isn't shown here again.");
      } catch (e) { setErrorMsg("Couldn't save the key: " + e.message); }
      finally { end("save"); }
    }
    async function clearKey() {
      if (!await askConfirm("Remove the saved Civitai API key?\nThe sync stops working until you paste a key again.",
        { title: "Clear the API key?", okLabel: "Clear key", danger: true })) return;
      begin("save"); setErrorMsg(""); setMessage("");
      try { await savePluginSettings({ [KEY_SETTING]: undefined }); setHasKey(false); setMessage("API key cleared."); }
      catch (e) { setErrorMsg("Couldn't clear the key: " + e.message); }
      finally { end("save"); }
    }

    // ── Collections setting edits (read fresh, change one entry, write back)
    async function editCollections(fn, okMsg) {
      begin("save"); setErrorMsg(""); setMessage("");
      try {
        const cfg = await loadPluginConfig();
        const list = rawCollections(cfg);
        const next = fn(list) || list;
        await savePluginSettings({ [COLLECTIONS_SETTING]: JSON.stringify(next) });
        setCols(next.map(normCollection));
        if (okMsg) setMessage(okMsg);
      } catch (e) { setErrorMsg("Couldn't save the collections: " + e.message); }
      finally { end("save"); }
    }
    const patchOne = (id, patch, msg) => editCollections(list => list.map(c => String(c.id) === id ? { ...c, ...patch } : c), msg);

    async function changeFolder(c) {
      const path = await pickFolder({ title: `Folder for ${c.name}`, name: c.name, current: c.folder });
      if (!path || path === c.folder) return;
      if (!await askConfirm(`Sync ${c.name} into\n${path}?\nIt fills the new folder from scratch (files already there are kept and skipped). ` +
        "The old folder keeps its files.", { title: "Change folder?", okLabel: "Change folder" })) return;
      await patchOne(c.id, { folder: path }, `${c.name} now syncs into ${path}.`);
    }
    async function removeCollection(c) {
      if (!await askConfirm(`Stop syncing ${c.name}?\nIts files in ${c.folder} stay where they are.`,
        { title: "Remove collection?", okLabel: "Remove", danger: true })) return;
      await editCollections(list => list.filter(x => String(x.id) !== c.id), `${c.name} removed; its files stay.`);
    }
    async function recheck(c) {
      if (!await askConfirm(`Forget what was downloaded for ${c.name}?\nThe next sync looks at every item again. ` +
        "Files still in the folder are skipped; files you deleted are downloaded again.",
        { title: "Re-check all?", okLabel: "Re-check" })) return;
      try { const s = await task("recheck:" + c.id, `Re-check ${c.name}…`, "Re-check Civitai collection", { collection: c.id });
        if (s) setMessage(s.message); }
      catch (e) { if (aliveRef.current) setErrorMsg(e.message); }
    }

    // ── Running
    async function fire(name, args, msg) {
      setErrorMsg(""); setMessage("");
      try {
        await runPluginTask(name, { ...(args || {}), run_id: newRunId() });
        setMessage(msg);
        setTimeout(() => aliveRef.current && poll(), 1200);
      } catch (e) { setErrorMsg(`Couldn't start "${name}": ${e.message}`); }
    }
    const needKey = () => { if (!hasKey) { setErrorMsg("Paste your Civitai API key first."); return true; } return false; };
    const syncNow = () => !needKey() && fire(ONCE_TASK, {}, "Sync started: one round over every collection that's on. Progress shows here.");
    const syncOne = c => !needKey() && fire(ONCE_TASK, { collection: c.id }, `Syncing ${c.name} now.`);
    async function resume() {
      if (needKey()) return;
      await fire(LOOP_TASK, {}, "Scheduled sync started. It runs a round now (or when due) and every few hours after, stepping aside for other Stash tasks.");
    }
    async function pause() {
      if (!await askConfirm("Pause the scheduled sync?\nThe round in progress stops at its next step. Downloaded files stay, " +
        "and a half-done download resumes later.", { title: "Pause the sync?", okLabel: "Pause" })) return;
      try { await task("pause", "Pausing…", "Stop Civitai sync", {}); await poll(); setMessage("Scheduled sync paused."); }
      catch (e) { if (aliveRef.current) setErrorMsg(e.message); }
    }

    // ── Adding
    async function loadMine() {
      if (needKey()) return;
      try {
        const s = await task("list", "Asking Civitai for your collections…", "List my Civitai collections", {});
        const f = await fetchAssetJSON(SYNC_LIST_FILE);
        if (f && aliveRef.current) setFound(f);
        if (s && aliveRef.current) setMessage(s.message);
      } catch (e) { if (aliveRef.current) setErrorMsg(e.message + " · You can still add a collection by its link below."); }
    }
    async function addFound(c) {
      const folder = await pickFolder({ title: `Folder for ${c.name}`, name: c.name,
        suggested: root ? joinPath(root, folderSlug(c.name)) : undefined });
      if (!folder) return;
      await editCollections(list => list.some(x => String(x.id) === c.id) ? list :
        [...list, { id: c.id, name: c.name, type: c.type, folder, enabled: true, added: Math.floor(Date.now() / 1000) }],
        `${c.name} added: syncs into ${folder} from the next round. Press Sync now to start it straight away.`);
    }
    async function addLink() {
      if (needKey()) return;
      if (!/^\s*(\d+|.*civitai\.(com|red|green)\/collections\/\d+.*)\s*$/.test(link)) {
        setErrorMsg("Paste a collection link like https://civitai.com/collections/123456, or its number."); return;
      }
      if (!linkFolder && !root) { setErrorMsg("Choose a folder for it first (or set a default folder in Pacing and settings)."); return; }
      try {
        const s = await task("add", "Looking the collection up on Civitai…", "Add Civitai collection",
          { collection: link.trim(), ...(linkFolder ? { folder: linkFolder } : {}) });
        if (!aliveRef.current) return;
        setLink(""); setLinkFolder("");
        await reloadConfig();
        setMessage((s && s.message ? s.message[0].toUpperCase() + s.message.slice(1) + "." : "Added.") + " It syncs from the next round.");
      } catch (e) { if (aliveRef.current) setErrorMsg(e.message); }
    }

    // ── Taking over from the Docker service (Civitai Collection Sync)
    async function runImport(dry, source = impSource, map = impMap) {
      if (!source.trim()) { setErrorMsg("Choose the Docker service's state folder first (it holds state.json and archives/)."); return; }
      if (!dry && !await askConfirm("Take over these collections from Civitai Collection Sync?\n" +
        "Its archives are copied and files already on disk are skipped, so nothing is downloaded again. " +
        "Turn the collections off in the Docker service (or stop its container) before Sourcerer syncs them.",
        { title: "Import from the Docker service?", okLabel: "Import" })) return;
      setMessage("");
      try {
        const s = await task("import", dry ? "Reading the Docker service's state…" : "Importing from the Docker service…", IMPORT_TASK,
          { source: source.trim(), map: map.trim(), dry_run: dry ? "true" : "false" });
        const f = await fetchAssetJSON(IMPORT_FILE).catch(() => null);
        if (!aliveRef.current) return;
        if (f) {
          setImpReport(f);
          setTimeout(() => { const r = document.querySelector(".src-import-report"); if (r && r.scrollIntoView) r.scrollIntoView({ block: "nearest", behavior: "smooth" }); }, 50);
        }
        if (!dry) { await reloadConfig(); await poll(); }
        if (s) setMessage(s.message[0].toUpperCase() + s.message.slice(1) + "." +
          (dry ? " This was only a preview: nothing is set up until you press Import." : ""));
      } catch (e) { if (aliveRef.current) setErrorMsg(e.message); }
    }

    // Pick the state folder in the file browser, take the path mapping it guessed (when none is set),
    // and preview straight away, so the whole move needs no typing.
    async function chooseImportSource() {
      const got = await browseFiles({ title: "Civitai Collection Sync's state folder", start: impSource.trim() });
      if (!got || !aliveRef.current) return;
      const map = impMap.trim() || (got.state && got.state.map) || "";
      setImpSource(got.path); setImpMap(map);
      await runImport(true, got.path, map);
    }
    async function chooseImportMedia() {
      const cur = (impMap.split(/[;\n]/).map(x => x.split("=")).find(([src]) => (src || "").trim() === "/media") || [])[1];
      const p = await pickFolder({ title: "Where Stash sees the Docker service's media folder", current: cur && cur.trim() });
      if (!p || !aliveRef.current) return;
      const map = `/media=${p}`;
      setImpMap(map);
      if (impSource.trim()) await runImport(true, impSource, map);
    }

    // ── Pacing
    const pacingDirty = JSON.stringify(pacing) !== JSON.stringify(savedPacing);
    const pacingErrors = PACING.filter(([k, , kind]) => {
      const v = String(pacing[k] || "").trim();
      if (!v) return false;
      if (kind === "range") return !validRange(v);
      if (kind === "rate") return !validRate(v);
      return isNaN(Number(v)) || Number(v) < 0;
    }).map(([k]) => k);
    async function savePacing() {
      if (pacingErrors.length) return;
      const patch = {};
      for (const [k, , kind] of PACING) {
        const v = String(pacing[k] || "").trim();
        patch[k] = v === "" ? undefined : kind === "number" ? Number(v) : v;
      }
      for (const [k] of PACING_FLAGS) patch[k] = !!pacing[k];
      begin("save"); setErrorMsg(""); setMessage("");
      try {
        await savePluginSettings(patch);
        setSavedPacing(pacing);
        setMessage("Settings saved. A running sync picks them up when it next steps aside or hands over (within 40 minutes).");
      } catch (e) { setErrorMsg("Couldn't save the settings: " + e.message); }
      finally { end("save"); }
    }
    async function pickRoot() {
      const path = await pickFolder({ title: "Default folder for new collections", current: root || undefined });
      if (!path) return;
      begin("save");
      try { await savePluginSettings({ civitai_sync_root: path }); setRoot(path); setMessage(`New collections go into ${path}/<collection name> by default.`); }
      catch (e) { setErrorMsg("Couldn't save the default folder: " + e.message); }
      finally { end("save"); }
    }

    // ── Render
    const statsById = {};
    for (const v of (view && view.collections) || []) statsById[v.id] = v;
    const cur = liveRun && status.current ? status.current : null;
    const configured = new Set(cols.map(c => c.id));
    const globalMax = String(pacing.civitai_sync_max_files || "300");
    const busy = saving;
    const loopOn = ["running", "queued", "handover", "stalled"].includes(st.kind) || (st.kind === "once" && view && view.loop && view.loop.wanted);
    const roundPct = liveRun ? status.progress || 0 : 0;
    const workMsgs = Object.entries(work).filter(([k]) => k !== "save").map(([, m]) => m);

    return ce("div", { className: "src-tab src-cs" },
      confirmDialog, pickerDialog, browserDialog,
      ce("div", { className: "src-cs-scroll" },
        errorMsg && ce("div", { className: "src-error-bar src-inline-bar" }, errorMsg),
        message && ce("div", { className: "src-success-bar src-inline-bar" }, message),

        // Status and global controls
        ce("div", { className: `src-card src-cs-status src-state-${st.kind}` },
          ce("div", { className: "src-cs-state" },
            ce("span", { className: "src-dot" }),
            ce("div", { className: "src-cs-state-text" },
              ce("strong", { className: "src-cs-state-label" }, st.label),
              st.detail && ce("div", { className: "src-muted" }, st.detail),
              view && view.next_round_at > 0 && loopOn && !liveRun &&
                ce("div", { className: "src-muted" }, `Next round ${clock(view.next_round_at)} (${ago(view.next_round_at)}).`))),
          liveRun && ce("div", { className: "src-cs-live" },
            (status.current || roundPct < 100) && ce(SyncBar, { have: roundPct, total: 100, live: true }),
            ce("div", { className: "src-cline src-clive" }, status.message || "Syncing…", status.updated_at ? ` · ${ago(status.updated_at)}` : "")),
          ce("div", { className: "src-cs-actions" },
            ce("button", { className: "src-btn src-btn-primary", disabled: busy || st.kind === "once", onClick: syncNow,
              title: "Run one round over every collection that's on, now" }, ce(IconScan), " Sync now"),
            loopOn
              ? ce("button", { className: "src-btn src-btn-secondary", disabled: busy || !!work.pause, onClick: pause,
                  title: "Stop the scheduled sync (and the round in progress) until you resume it" }, work.pause ? ce(IconSpinner) : null, " Pause scheduled sync")
              : ce("button", { className: "src-btn src-btn-secondary src-btn-on", disabled: busy, onClick: resume,
                  title: `Starts the "${LOOP_TASK}" task` }, " Resume scheduled sync"),
            ce("button", { className: "src-btn src-btn-secondary", disabled: busy || !!work.refresh, onClick: () => refresh(false),
              title: "Recount files on disk and re-read the sync state" }, work.refresh ? ce(IconSpinner) : null, " Refresh")),
          workMsgs.length > 0 && ce("div", { className: "src-progress-msg src-cs-work" }, ce(IconSpinner), " ", workMsgs.join(" · "))
        ),

        // API key
        ce("div", { className: "src-card src-cs-key" },
          ce("div", { className: "src-card-head" },
            ce("span", { className: "src-label" }, "Civitai API key"),
            cfgLoaded && ce("span", { className: `src-pill ${hasKey ? "src-pill-ok" : "src-pill-warn"} src-key-state` }, hasKey ? "A key is saved" : "No key saved")),
          ce("div", { className: "src-cs-row" },
            ce("input", { className: "src-input src-key-input", type: "password", autoComplete: "off", spellCheck: false,
              placeholder: hasKey ? "Paste a new key to replace the saved one" : "Paste your key here",
              value: keyInput, disabled: busy, onChange: e => setKeyInput(e.target.value),
              onKeyDown: e => { if (e.key === "Enter") { e.preventDefault(); saveKey(); } } }),
            ce("button", { className: "src-btn src-btn-primary src-key-save", disabled: busy || !keyInput.trim(), onClick: saveKey }, "Save key"),
            hasKey && ce("button", { className: "src-btn src-btn-secondary src-key-clear", disabled: busy, onClick: clearKey }, "Clear")),
          ce("div", { className: "src-opt-hint" },
            "civitai.com → your avatar → Account settings → API Keys. Saved as this plugin's setting: anyone who can open this Stash's settings can read it.")
        ),

        // Collections
        ce("div", { className: "src-cs-section" },
          ce("span", { className: "src-label" }, `Synced collections (${cols.length})`),
          view && view.bytes != null && cols.length > 0 && ce("span", { className: "src-muted src-cs-total",
            title: "Space all synced collections' folders take on disk (a folder shared by two collections counts once)" },
            ` · ${bytes(view.bytes)} on disk`)),
        cfgLoaded && cols.length === 0 && ce("div", { className: "src-muted src-cs-none" }, "None yet. Load yours from Civitai or paste a link below."),
        cols.map(c => ce(CollectionCard, {
          key: c.id, c, stats: statsById[c.id], busy, globalMax,
          live: cur && String(cur.collection) === c.id ? cur : null,
          onToggle: on => patchOne(c.id, { enabled: on }, `${c.name} is ${on ? "on" : "off"}.`),
          onFolder: () => changeFolder(c),
          onLimit: n => patchOne(c.id, { max_files: n === null ? undefined : n },
            n === null ? `${c.name} uses the global limit.` : `${c.name}: at most ${n || "unlimited"} new files a round.`),
          onSyncNow: () => syncOne(c), onRecheck: () => recheck(c), onRemove: () => removeCollection(c),
        })),

        // Add
        ce("div", { className: "src-cs-section" }, ce("span", { className: "src-label" }, "Add collections")),
        ce("div", { className: "src-card" },
          ce("div", { className: "src-cs-row" },
            ce("button", { className: "src-btn src-btn-primary src-load-mine", disabled: busy || !!work.list, onClick: loadMine },
              work.list ? ce(IconSpinner) : null, " Load my collections from Civitai"),
            found && ce("span", { className: "src-muted" }, `${plural((found.collections || []).length, "collection")} · listed ${ago(found.fetched_at)}`)),
          found && ce("div", { className: "src-found" },
            (found.collections || []).map(f => ce("div", { key: f.id, className: "src-found-row" },
              ce("div", { className: "src-found-main" },
                ce("a", { href: `https://civitai.com/collections/${f.id}`, target: "_blank", rel: "noreferrer", className: "src-ccard-name" }, f.name),
                ce("span", { className: "src-muted" }, ` ${f.type}${f.read ? " · " + String(f.read).toLowerCase() : ""}`),
                !f.syncable && ce("div", { className: "src-muted" }, f.reason || `${f.type} collections can't be synced here.`)),
              configured.has(f.id)
                ? ce("span", { className: "src-pill src-pill-ok" }, "syncing")
                : f.syncable && ce("button", { className: "src-btn src-btn-secondary src-btn-sm src-found-add", disabled: busy,
                    onClick: () => addFound(f) }, ce(IconPlus), " Add"))))),
        ce("div", { className: "src-card" },
          ce("div", { className: "src-opt-label" }, "Or paste a collection link"),
          ce("div", { className: "src-cs-row" },
            ce("input", { className: "src-input src-link-input", type: "url", inputMode: "url", value: link, disabled: busy,
              placeholder: "https://civitai.com/collections/123456", onChange: e => setLink(e.target.value) })),
          ce("div", { className: "src-cs-row" },
            ce("button", { className: "src-btn src-btn-secondary src-link-folder", disabled: busy,
              onClick: async () => { const p = await pickFolder({ title: "Folder for the new collection" }); if (p) setLinkFolder(p); } },
              ce(IconFolder), linkFolder ? " Change folder" : " Choose folder"),
            ce("span", { className: "src-muted src-link-dest" },
              linkFolder ? ce("code", null, linkFolder) : root ? `default: ${root}/<collection name>` : "no folder chosen"),
            ce("button", { className: "src-btn src-btn-primary src-link-add", disabled: busy || !!work.add || !link.trim(), onClick: addLink },
              work.add ? ce(IconSpinner) : ce(IconPlus), " Add"))),

        // Moving over from the Docker service
        ce("button", { className: `src-btn src-btn-secondary src-import-toggle ${showImport ? "src-btn-on" : ""}`, onClick: () => setShowImport(!showImport) },
          ce(IconFolder), " Move over from Civitai Collection Sync (Docker)"),
        showImport && ce("div", { className: "src-card src-import" },
          ce("div", { className: "src-opt-hint" },
            "Takes over the Docker service's Image and Post collections with their folders. Its download archives are copied and files " +
            "already on disk are recognised by the Civitai id in their name, so nothing is downloaded again. Model collections (poses, " +
            "workflows) stay with the Docker service. Preview first; it reads the Docker files and changes nothing."),
          ce("div", { className: "src-opt" },
            ce("span", { className: "src-opt-label" }, "Docker service's state folder"),
            ce("div", { className: "src-cs-row" },
              ce("button", { className: "src-btn src-btn-secondary src-import-browse", disabled: busy || !!work.import, onClick: chooseImportSource },
                ce(IconFolder), impSource ? " Change" : " Browse…"),
              ce("span", { className: "src-muted src-import-source" }, impSource ? ce("code", null, impSource) : "not chosen")),
            ce("span", { className: "src-opt-hint" }, "The folder with state.json and archives/ (its /state volume). It must be mounted into Stash; read-only is fine. Choosing it previews at once.")),
          ce("div", { className: "src-opt" },
            ce("span", { className: "src-opt-label" }, "Where Stash sees the Docker service's media folder"),
            ce("div", { className: "src-cs-row" },
              ce("button", { className: "src-btn src-btn-secondary src-import-media", disabled: busy || !!work.import, onClick: chooseImportMedia },
                ce(IconFolder), " Choose library folder"),
              ce("input", { className: "src-input src-import-map", type: "text", spellCheck: false, value: impMap, disabled: busy,
                placeholder: "same paths as Docker", "aria-label": "Path mapping, Docker path = Stash path", onChange: e => setImpMap(e.target.value) })),
            ce("span", { className: "src-opt-hint" }, "Guessed from the folders Stash can see when you choose the state folder. If the preview says a folder isn't found, choose the library folder that holds the collection folders.")),
          ce("div", { className: "src-cs-row" },
            ce("button", { className: "src-btn src-btn-secondary src-import-preview", disabled: busy || !!work.import, onClick: () => runImport(true) },
              work.import ? ce(IconSpinner) : null, " Preview"),
            ce("button", { className: "src-btn src-btn-primary src-import-run", disabled: busy || !!work.import, onClick: () => runImport(false) },
              " Import")),
          view && view.docker && view.docker.error && ce("div", { className: "src-cwarn src-import-docker-error" },
            "Can't check for the Docker service syncing the same folders: ", view.docker.error),
          impReport && ce("div", { className: "src-import-report" },
            ce("div", { className: "src-muted" }, `${impReport.dry_run ? "Preview" : "Imported"} ${ago(impReport.at)} from `, ce("code", null, impReport.source)),
            // A preview looks a lot like a finished import (task: the auto-preview after Browse), so say so
            // and put Import right here.
            impReport.dry_run && (() => {
              const n = (impReport.collections || []).filter(r => ["added", "merged"].includes(r.action)).length;
              return ce("div", { className: "src-cwarn src-import-pending" },
                ce("span", null, n ? `Preview only: nothing is set up yet. Import to take over ${n} collection${n === 1 ? "" : "s"}.`
                                   : "Preview only: nothing here can be taken over; see each row."),
                n ? ce("button", { className: "src-btn src-btn-primary src-btn-sm src-import-run-inline", disabled: busy || !!work.import,
                  onClick: () => runImport(false) }, work.import ? ce(IconSpinner) : null, ` Import ${n}`) : null);
            })(),
            (impReport.collections || []).map(r => ce("div", { key: r.id, className: `src-import-row src-import-${r.action}` },
              ce("div", { className: "src-found-main" },
                ce("strong", null, r.name), ce("span", { className: "src-muted" }, ` ${r.type}${r.enabled ? "" : " · off"}`),
                ce("div", { className: "src-muted" }, ce("code", null, r.docker_folder), " → ", r.folder ? ce("code", null, r.folder) : "not mapped"),
                ["added", "merged"].includes(r.action) && ce("div", { className: "src-muted" },
                  `${num(r.archive)} in its download archive · ${num(r.on_disk)} files recognised on disk`),
                r.note && ce("div", { className: r.action === "error" ? "src-cbad" : "src-muted" }, r.note),
                ["added", "merged"].includes(r.action) && r.enabled && r.active &&
                  ce("div", { className: "src-cwarn" }, "Still syncing in the Docker service: turn it off there before Sourcerer syncs it.")),
              ce("span", { className: `src-pill ${r.action === "error" ? "src-pill-warn" : ["added", "merged"].includes(r.action) ? "src-pill-ok" : ""}` },
                { added: impReport.dry_run ? "will be added" : "added", merged: impReport.dry_run ? "will merge" : "merged",
                  kept: "stays in Docker", skipped: "left as is", error: "problem" }[r.action] || r.action))))),

        // Pacing and settings
        ce("button", { className: `src-btn src-btn-secondary src-pacing-toggle ${showPacing ? "src-btn-on" : ""}`, onClick: () => setShowPacing(!showPacing) },
          ce(IconGear), " Pacing and settings", pacingDirty ? " •" : ""),
        showPacing && ce("div", { className: "src-card src-pacing" },
          ce("div", { className: "src-opt-grid" },
            PACING.map(([k, label, kind, def, hint]) => ce("label", { key: k, className: "src-opt" },
              ce("span", { className: "src-opt-label" }, label),
              ce("input", { className: `src-input ${pacingErrors.includes(k) ? "src-input-bad" : ""}`, "data-key": k,
                type: kind === "number" ? "number" : "text", min: kind === "number" ? 0 : undefined, step: "any",
                inputMode: kind === "number" ? "decimal" : undefined,
                value: pacing[k] || "", placeholder: def, disabled: busy, onChange: e => setPacing({ ...pacing, [k]: e.target.value }) }),
              hint && ce("span", { className: "src-opt-hint" }, hint)))),
          ce("div", { className: "src-check-row" },
            PACING_FLAGS.map(([k, label]) => ce("label", { key: k, className: "src-check" },
              ce("input", { type: "checkbox", checked: !!pacing[k], disabled: busy, onChange: () => setPacing({ ...pacing, [k]: !pacing[k] }) }), " ", label))),
          ce("div", { className: "src-cs-row src-root-row" },
            ce("span", { className: "src-opt-label" }, "Default folder for new collections"),
            ce("code", null, root || "none"),
            ce("button", { className: "src-btn src-btn-secondary src-btn-sm", disabled: busy, onClick: pickRoot }, "Choose")),
          ce("div", { className: "src-options-foot" },
            ce("span", { className: pacingErrors.length ? "src-cbad" : "src-muted" },
              pacingErrors.length ? "Fix the fields marked red." : "Blank = the default shown. Saved as the plugin's settings."),
            ce("button", { className: "src-btn src-btn-primary src-btn-sm src-pacing-save", disabled: busy || !pacingDirty || pacingErrors.length > 0,
              onClick: savePacing }, "Save settings")))
      )
    );
  }

  // ══ Modal shell ═══════════════════════════════════════════════════════════════

  const TABS = [
    ["civitai", "Civitai Info", "Fill scenes from Civitai Collection Sync's sidecars. Preview first; nothing is written until you apply."],
    ["folders", "Folder Tags", "Tag every scene, image and gallery in a library folder and its sub-folders, and keep tagging new files there."],
    ["collections", "Collections", "Download your Civitai collections into library folders, slowly and over time, inside Stash."],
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
        // Every tab stays mounted once opened, so switching keeps a preview or a picked folder.
        ce("div", { className: "src-modal-body", style: view === "civitai" ? undefined : { display: "none" } },
          mounted.civitai && ce(CivitaiTab, { busyRef, setBusyFlag })),
        ce("div", { className: "src-modal-body", style: view === "folders" ? undefined : { display: "none" } },
          mounted.folders && ce(FolderTagsTab, { setBusyFlag })),
        ce("div", { className: "src-modal-body", style: view === "collections" ? undefined : { display: "none" } },
          mounted.collections && ce(CollectionsTab, { active: view === "collections", setBusyFlag }))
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
    btn.title = "Sourcerer: Civitai Info / Folder Tags / Collections";
    btn.setAttribute("aria-label", btn.title);
    btn.innerHTML = WAND_SVG;
    btn.addEventListener("click", openModal);
    target.insertBefore(btn, target.firstChild);
    LOG("Nav button injected");
  }

  // Exposed for tests and for other plugins that want to open it.
  window.MRStashSourcerer = { open: openModal, close: closeModal, injectNavButton, mergeRules, optionsFromConfig,
    syncState, validRange, validRate, folderSlug, rawCollections };

  setTimeout(injectNavButton, 800);
  if (PluginApi && PluginApi.Event && PluginApi.Event.addEventListener) {
    PluginApi.Event.addEventListener("stash:location", () => setTimeout(injectNavButton, 300));
  }
  LOG("Plugin loaded");
})();
