(function () {
  "use strict";

  // MRStash Reaper: find scenes rated under a threshold (optionally with some
  // tags), pick some or all, and "Reap" them into MRStashDeviceAuth's delete
  // queue. It has no delete call of its own: everything goes through
  // window.MRStashDeviceAuth.requestDeletes().

  const PluginApi = window.PluginApi;
  const React = window.React || PluginApi.React;
  const ReactDOM = window.ReactDOM || PluginApi.ReactDOM;
  const { useState, useEffect, useRef } = React;
  const ce = React.createElement;

  const LOG = (...a) => console.log("[MRStashReaper]", ...a);
  const SOURCE = "Stash Reaper";
  const STORE_KEY = "mrstash-reaper";
  const PAGE = 500;       // scenes per GraphQL page
  const BATCH = 200;      // scenes per queue request (Device Auth's limit)
  const ROWS = 50;        // rows drawn at a time

  // ── GraphQL ────────────────────────────────────────────────────────────────

  async function gql(query, variables) {
    const res = await fetch("/graphql", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ query, variables }),
    });
    const json = await res.json();
    if (json.errors) throw new Error(json.errors[0].message);
    return json.data;
  }

  // Stash stores ratings as 1-100 and shows them as stars (of 5) or decimals (of 10).
  async function loadScale() {
    let o = {};
    try {
      o = ((await gql("query { configuration { ui } }")).configuration.ui || {}).ratingSystemOptions || {};
    } catch (e) { LOG("rating settings unavailable, using stars", e); }
    if (o.type === "decimal") return { per: 10, max: 10, step: 0.1, unit: "" };
    const step = { full: 1, half: 0.5, quarter: 0.25, tenth: 0.1 }[o.starPrecision] || 1;
    return { per: 20, max: 5, step, unit: " stars" };
  }

  const shown = (rating100, scale) => String(Math.round(rating100 / scale.per * 100) / 100);

  const SCENE_FIELDS = `id title rating100 created_at
    studio { name } tags { id name } files { basename size } paths { screenshot }`;

  async function findAll(sceneFilter, fields, alive) {
    const out = [];
    for (let page = 1; ; page++) {
      const r = (await gql(
        `query($sf: SceneFilterType, $f: FindFilterType) {
          findScenes(scene_filter: $sf, filter: $f) { count scenes { ${fields} } }
        }`,
        { sf: sceneFilter, f: { page, per_page: PAGE, sort: "id", direction: "ASC" } }
      )).findScenes;
      out.push(...r.scenes);
      if (!alive() || r.scenes.length < PAGE || out.length >= r.count) return out;
    }
  }

  // Unrated scenes never match LESS_THAN; they come from a query of their own,
  // and only when asked for.
  async function findMatches(c, fields, alive) {
    const tags = c.tags.length
      ? { tags: { value: c.tags.map(t => t.id), modifier: c.all ? "INCLUDES_ALL" : "INCLUDES", depth: -1 } }
      : {};
    const low = (await findAll(
      { ...tags, rating100: { value: c.under, modifier: "LESS_THAN" } }, fields, alive
    )).filter(s => typeof s.rating100 === "number" && s.rating100 < c.under);
    if (!c.unrated || !alive()) return low;
    const none = (await findAll({ ...tags, rating100: { value: 0, modifier: "IS_NULL" } }, fields, alive))
      .filter(s => s.rating100 === null);
    return [...low, ...none];
  }

  async function searchTags(q) {
    return (await gql(
      `query($f: FindFilterType) { findTags(filter: $f) { tags { id name } } }`,
      { f: { q, per_page: 12, sort: "name", direction: "ASC" } }
    )).findTags.tags;
  }

  // ── Helpers ────────────────────────────────────────────────────────────────

  const sizeOf = s => (s.files || []).reduce((n, f) => n + (Number(f.size) || 0), 0);
  const titleOf = s => s.title || (s.files && s.files[0] && s.files[0].basename) || `Scene ${s.id}`;
  const scenes = n => `${n} scene${n === 1 ? "" : "s"}`;

  function fmtSize(bytes) {
    const u = ["B", "KB", "MB", "GB", "TB"];
    let i = 0, n = bytes || 0;
    while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
    return `${n.toFixed(n >= 10 || i === 0 ? 0 : 1)} ${u[i]}`;
  }

  // Stash may return screenshot URLs for another host name than the page's.
  function screenshotUrl(s) {
    try {
      const u = new URL(s.paths.screenshot, window.location.origin);
      return u.pathname + u.search;
    } catch (_) { return `/scene/${s.id}/screenshot`; }
  }

  function loadPrefs() {
    try { return JSON.parse(localStorage.getItem(STORE_KEY)) || {}; } catch (_) { return {}; }
  }
  function savePrefs(p) {
    try { localStorage.setItem(STORE_KEY, JSON.stringify(p)); } catch (_) { /* private mode */ }
  }

  function describe(c, scale) {
    return `Rated under ${shown(c.under, scale)}${scale.unit}${c.unrated ? " or unrated" : ""}` +
      (c.tags.length ? `, tagged ${c.tags.map(t => t.name).join(c.all ? " and " : " or ")}` : "");
  }

  // ── Delete queue (MRStashDeviceAuth) ───────────────────────────────────────

  async function queueState() {
    const da = window.MRStashDeviceAuth;
    if (!da || typeof da.requestDeletes !== "function") {
      return { ready: false, why: "Reaping needs the MRStashDeviceAuth plugin, version 0.16.0 or newer. Install or update it, then reload this page." };
    }
    const s = await da.status();
    if (!s.online) return { ready: false, why: "Device Auth's sidecar is offline, so nothing can be queued right now." };
    if (!s.canQueue) return { ready: false, why: s.error ? `Device Auth: ${s.error}` : "Device Auth's sidecar is still the old version. Restart it, then try again." };
    return { ready: true, auto: s.autoApprove, files: s.autoDeleteFiles };
  }

  // scene id -> its newest delete request
  async function queuedScenes() {
    const map = {};
    for (const a of await window.MRStashDeviceAuth.listRequests()) {
      if (a.type === "delete_scene" && !map[a.scene_id]) map[a.scene_id] = a;
    }
    return map;
  }

  const isOpen = a => !!a && (a.status === "pending" || a.status === "processing");
  const isGone = a => !!a && a.status === "approved";
  const PILLS = {
    pending: ["In delete queue", "queued"], processing: ["Deleting…", "queued"],
    approved: ["Deleted", "gone"], denied: ["Denied before", "denied"], failed: ["Delete failed", "failed"],
  };

  // ── Tag picker ─────────────────────────────────────────────────────────────

  function TagPicker({ tags, onChange }) {
    const [q, setQ] = useState("");
    const [hits, setHits] = useState([]);
    const seq = useRef(0);

    useEffect(() => {
      const n = ++seq.current;
      if (!q.trim()) { setHits([]); return undefined; }
      const t = setTimeout(async () => {
        try {
          const found = await searchTags(q.trim());
          if (n === seq.current) setHits(found);
        } catch (e) { LOG("tag search failed", e); }
      }, 200);
      return () => clearTimeout(t);
    }, [q]);
    useEffect(() => () => { seq.current++; }, []);

    const options = hits.filter(h => !tags.some(t => t.id === h.id));
    const add = t => { onChange([...tags, { id: t.id, name: t.name }]); setQ(""); setHits([]); };

    return ce("div", { className: "rpr-tags" },
      tags.map(t => ce("span", { key: t.id, className: "rpr-chip" }, t.name,
        ce("button", {
          type: "button", "aria-label": `Remove ${t.name}`,
          onClick: () => onChange(tags.filter(x => x.id !== t.id)),
        }, "✕"))),
      ce("div", { className: "rpr-tag-search" },
        ce("input", {
          type: "text", value: q, placeholder: tags.length ? "Add a tag…" : "Any tag", "aria-label": "Search tags",
          onChange: e => setQ(e.target.value),
          onKeyDown: e => {
            if (e.key === "Enter" && options.length) { e.preventDefault(); add(options[0]); }
            if (e.key === "Escape" && q) { e.stopPropagation(); setQ(""); }
          },
        }),
        options.length > 0 && ce("div", { className: "rpr-tag-menu" },
          options.map(t => ce("button", { key: t.id, type: "button", onClick: () => add(t) }, t.name)))
      )
    );
  }

  // ── Window ─────────────────────────────────────────────────────────────────

  const SORTS = {
    rating: ["Lowest rating", (a, b) => (a.rating100 === null ? 101 : a.rating100) - (b.rating100 === null ? 101 : b.rating100)],
    size: ["Largest", (a, b) => sizeOf(b) - sizeOf(a)],
    oldest: ["Oldest", (a, b) => String(a.created_at).localeCompare(String(b.created_at))],
    newest: ["Newest", (a, b) => String(b.created_at).localeCompare(String(a.created_at))],
  };

  function ReaperModal({ onClose }) {
    const prefs = useRef(null);
    if (!prefs.current) prefs.current = loadPrefs();
    const [scale, setScale] = useState(null);
    const [under, setUnder] = useState("");
    const [tags, setTags] = useState(Array.isArray(prefs.current.tags) ? prefs.current.tags : []);
    const [all, setAll] = useState(!!prefs.current.all);
    const [unrated, setUnrated] = useState(false);   // never remembered: off each time
    const [scan, setScan] = useState(null);          // {criteria, scenes}
    const [busy, setBusy] = useState("");            // "", "scan", "check" or "reap"
    const [queue, setQueue] = useState(null);        // queueState()
    const [requests, setRequests] = useState({});    // scene id -> request
    const [picked, setPicked] = useState(() => new Set());
    const [sort, setSort] = useState("rating");
    const [limit, setLimit] = useState(ROWS);
    const [note, setNote] = useState(null);          // {kind, text}
    const [ask, setAsk] = useState(null);
    const lastRow = useRef(null);
    const alive = useRef(true);
    const scanNo = useRef(0);

    const confirmBox = opts => new Promise(done => setAsk({ ...opts, done }));
    const answer = ok => { if (ask) ask.done(ok); setAsk(null); };

    async function refreshQueue() {
      const q = await queueState();
      const r = q.ready ? await queuedScenes().catch(() => null) : null;
      if (!alive.current) return;
      setQueue(q);
      if (!r) return;
      setRequests(r);
      setPicked(p => {
        const next = [...p].filter(id => !isOpen(r[id]) && !isGone(r[id]));
        return next.length === p.size ? p : new Set(next);
      });
    }

    useEffect(() => {
      document.body.style.overflow = "hidden";
      loadScale().then(s => {
        if (!alive.current) return;
        setScale(s);
        setUnder(shown(prefs.current.under || 40, s));
      });
      let polling = false;
      const poll = async () => {
        if (polling) return;
        polling = true;
        try { await refreshQueue(); } catch (e) { LOG("queue check failed", e); } finally { polling = false; }
      };
      poll();
      const iv = setInterval(poll, 4000);
      return () => { alive.current = false; clearInterval(iv); document.body.style.overflow = ""; };
    }, []);

    const value = Number(under);
    const valid = !!scale && under !== "" && value > 0 && value <= scale.max;
    const criteria = valid ? { under: Math.round(value * scale.per), tags, all, unrated } : null;
    const stale = !!scan && JSON.stringify(criteria) !== JSON.stringify(scan.criteria);

    async function runScan() {
      if (!criteria || busy) return;
      const n = ++scanNo.current;
      const current = () => alive.current && n === scanNo.current;
      setBusy("scan"); setNote(null); setPicked(new Set()); setScan(null); setLimit(ROWS);
      lastRow.current = null;
      savePrefs({ under: criteria.under, tags, all });
      try {
        const found = await findMatches(criteria, SCENE_FIELDS, current);
        if (current()) setScan({ criteria, scenes: found });
      } catch (e) {
        if (current()) setNote({ kind: "error", text: `Scan failed: ${e.message}` });
      } finally {
        if (current()) setBusy("");
      }
    }

    const list = scan ? [...scan.scenes].sort((a, b) => SORTS[sort][1](a, b) || Number(a.id) - Number(b.id)) : [];
    const canPick = s => !isOpen(requests[s.id]) && !isGone(requests[s.id]);
    const denied = s => !!requests[s.id] && requests[s.id].status === "denied";
    const selectAllIds = list.filter(s => canPick(s) && !denied(s)).map(s => s.id);
    const allPicked = selectAllIds.length > 0 && selectAllIds.every(id => picked.has(id));
    const pickedScenes = list.filter(s => picked.has(s.id));
    const pickedSize = pickedScenes.reduce((n, s) => n + sizeOf(s), 0);

    function toggle(i, shift) {
      const on = !picked.has(list[i].id);
      const from = shift && lastRow.current !== null ? lastRow.current : i;
      const next = new Set(picked);
      for (let k = Math.min(from, i); k <= Math.max(from, i); k++) {
        if (!list[k] || !canPick(list[k])) continue;
        if (on) next.add(list[k].id); else next.delete(list[k].id);
      }
      lastRow.current = i;
      setPicked(next);
    }

    function askReap(n, size, auto, files, skipped) {
      const gone = skipped ? [`${scenes(skipped)} you picked no longer match${skipped === 1 ? "es" : ""} and ${skipped === 1 ? "is" : "are"} left out.`] : [];
      if (!auto) {
        return confirmBox({
          title: `Reap ${scenes(n)}?`, okLabel: `Reap ${n}`,
          lines: [`${fmtSize(size)} in total. They go to Device Auth's Pending Actions and wait for your approval. Nothing is deleted yet.`, ...gone],
        });
      }
      return confirmBox({
        title: "Are you sure? Auto-approve is on", okLabel: `Delete ${scenes(n)} now`, danger: true,
        lines: [
          `"Auto-approve delete requests" is on in Device Auth, so ${n === 1 ? "this scene" : `these ${n} scenes`} (${fmtSize(size)}) will be deleted immediately, without waiting for your approval.`,
          files ? "The video files are deleted from disk too. This can't be undone."
                : "They are removed from Stash's library. The video files stay on disk.",
          "To review them first, cancel and turn auto-approve off under Device Auth → Settings.",
          ...gone,
        ],
      });
    }

    async function reap() {
      if (busy || !pickedScenes.length) return;
      setNote(null); setBusy("check");
      const done = { queued: 0, already_queued: 0, not_found: 0 };
      let auto = false, stopped = "";
      try {
        const q = await queueState();
        setQueue(q);
        if (!q.ready) return;
        // Ratings or tags may have changed since the scan.
        const now = new Set((await findMatches(scan.criteria, "id rating100", () => alive.current)).map(s => s.id));
        if (!alive.current) return;
        const todo = pickedScenes.filter(s => now.has(s.id));
        const left = pickedScenes.length - todo.length;
        if (left) {
          setScan(c => c && { ...c, scenes: c.scenes.filter(s => now.has(s.id)) });
          setPicked(new Set(todo.map(s => s.id)));
        }
        if (!todo.length) {
          setNote({ kind: "error", text: "None of the scenes you picked match any more. Nothing was queued." });
          return;
        }
        const total = l => l.reduce((n, s) => n + sizeOf(s), 0);
        if (!(await askReap(todo.length, total(todo), q.auto, q.files, left))) return;
        let confirmAuto = q.auto ? { delete_files: q.files } : undefined;

        setBusy("reap");
        const reason = describe(scan.criteria, scale);
        for (let i = 0; i < todo.length;) {
          const part = todo.slice(i, i + BATCH);
          try {
            const r = await window.MRStashDeviceAuth.requestDeletes(part.map(s => s.id), { source: SOURCE, reason, confirmAuto });
            for (const x of r.results) done[x.status] = (done[x.status] || 0) + 1;
            auto = auto || r.auto;
            i += BATCH;
          } catch (e) {
            // Auto-approve, or its file setting, was switched on after the question.
            if (e.code === "auto_approve_on") {
              const rest = todo.slice(i);
              if (await askReap(rest.length, total(rest), true, e.autoDeleteFiles, 0)) {
                confirmAuto = { delete_files: e.autoDeleteFiles };
                continue;
              }
              stopped = `Cancelled: ${scenes(rest.length)} not sent.`;
            } else {
              stopped = `Stopped: ${e.message}. ${scenes(todo.length - i)} not confirmed as queued.`;
            }
            break;
          }
        }
        if (!alive.current) return;
        const parts = [
          done.queued && (auto ? `${scenes(done.queued)} sent, being deleted now.` : `${scenes(done.queued)} added to the delete queue.`),
          done.already_queued && `${scenes(done.already_queued)} already in the queue.`,
          done.not_found && `${scenes(done.not_found)} no longer in Stash.`,
          stopped,
        ].filter(Boolean);
        setNote({ kind: stopped ? "error" : "ok", text: parts.join(" "), link: true });
        setPicked(new Set());
      } catch (e) {
        if (alive.current) setNote({ kind: "error", text: `Reap failed: ${e.message}` });
      } finally {
        if (alive.current) { setBusy(""); refreshQueue().catch(() => {}); }
      }
    }

    function row(s, i) {
      const req = requests[s.id];
      const pill = req && PILLS[req.status];
      const ok = canPick(s);
      const tagNames = (s.tags || []).map(t => t.name);
      return ce("div", {
        key: s.id, "data-id": s.id,
        className: `rpr-row${picked.has(s.id) ? " picked" : ""}${ok ? "" : " off"}`,
        onClick: e => { if (ok && !busy) toggle(i, e.shiftKey); },
      },
        ce("input", {
          type: "checkbox", checked: picked.has(s.id), disabled: !ok || !!busy, readOnly: true,
          "aria-label": `Select ${titleOf(s)}`,
          onClick: e => { e.stopPropagation(); toggle(i, e.shiftKey); },
          onChange: () => {},
        }),
        ce("img", { src: screenshotUrl(s), alt: "", loading: "lazy" }),
        ce("div", { className: "rpr-info" },
          ce("a", {
            className: "rpr-title", href: `/scenes/${s.id}`, target: "_blank", rel: "noopener",
            onClick: e => e.stopPropagation(),
          }, titleOf(s)),
          ce("div", { className: "rpr-meta" }, [
            s.studio && s.studio.name, sizeOf(s) ? fmtSize(sizeOf(s)) : "No file",
            tagNames.slice(0, 6).join(", ") + (tagNames.length > 6 ? ` +${tagNames.length - 6}` : ""),
          ].filter(Boolean).join(" · "))
        ),
        pill && ce("span", { className: `rpr-pill ${pill[1]}`, title: req.error || "" }, pill[0]),
        ce("span", { className: "rpr-rating" }, s.rating100 === null ? "Unrated" : `★ ${shown(s.rating100, scale)}`)
      );
    }

    const dialog = ask && ce("div", {
      className: "rpr-overlay rpr-ask",
      onClick: e => { if (e.target === e.currentTarget) answer(false); },
    },
      ce("div", { className: `rpr-box rpr-ask-box${ask.danger ? " danger" : ""}`, role: "alertdialog", "aria-modal": "true", "aria-label": ask.title },
        ce("h3", null, ask.title),
        ask.lines.map((l, i) => ce("p", { key: i }, l)),
        ce("div", { className: "rpr-actions" },
          ce("button", { className: "rpr-btn rpr-cancel", autoFocus: true, onClick: () => answer(false) }, "Cancel"),
          ce("button", { className: `rpr-btn ${ask.danger ? "rpr-danger" : "rpr-primary"} rpr-ok`, onClick: () => answer(true) }, ask.okLabel))
      )
    );

    const total = scan ? scan.scenes.reduce((n, s) => n + sizeOf(s), 0) : 0;

    return ce("div", {
      className: "rpr-overlay",
      onClick: e => { if (e.target === e.currentTarget && !ask) onClose(); },
      onKeyDown: e => { if (e.key === "Escape") { if (ask) answer(false); else onClose(); } },
    },
      dialog,
      ce("div", { className: "rpr-box", role: "dialog", "aria-modal": "true", "aria-label": "Stash Reaper" },
        ce("div", { className: "rpr-head" },
          ce("h2", null, "Stash Reaper"),
          ce("button", { className: "rpr-close", onClick: onClose, "aria-label": "Close" }, "✕")),
        ce("div", { className: "rpr-sub" }, "Find low-rated scenes and send them to the delete queue."),

        ce("form", { className: "rpr-form", onSubmit: e => { e.preventDefault(); runScan(); } },
          ce("label", { className: "rpr-field" }, "Rating under",
            ce("span", { className: "rpr-under" },
              ce("input", {
                type: "number", value: under, min: scale ? scale.step : 0, max: scale ? scale.max : 5,
                step: scale ? scale.step : 1, disabled: !scale, autoFocus: true, "aria-label": "Rating under",
                onChange: e => setUnder(e.target.value),
              }),
              scale ? (scale.unit || " of 10") : "")),
          ce("div", { className: "rpr-field rpr-grow" },
            ce("span", null, "Tags (optional)",
              tags.length > 1 && ce("select", {
                value: all ? "all" : "any", "aria-label": "Match tags", onChange: e => setAll(e.target.value === "all"),
              }, ce("option", { value: "any" }, "any of them"), ce("option", { value: "all" }, "all of them"))),
            ce(TagPicker, { tags, onChange: setTags })),
          ce("label", { className: "rpr-check" },
            ce("input", { type: "checkbox", checked: unrated, onChange: e => setUnrated(e.target.checked) }),
            "Include unrated scenes"),
          ce("button", { type: "submit", className: "rpr-btn rpr-primary rpr-scan", disabled: !valid || !!busy },
            busy === "scan" ? "Scanning…" : "Scan")
        ),

        queue && !queue.ready && ce("div", { className: "rpr-note warn" }, queue.why),
        queue && queue.ready && queue.auto && ce("div", { className: "rpr-note warn rpr-auto" },
          "Auto-approve is on in Device Auth: reaped scenes are deleted immediately."),
        note && ce("div", { className: `rpr-note ${note.kind}`, role: "status" }, note.text, " ",
          note.link && ce("button", {
            className: "rpr-link", onClick: () => window.MRStashDeviceAuth.openActions(),
          }, "Open Pending Actions")),

        scan && ce(React.Fragment, null,
          ce("div", { className: "rpr-summary" },
            scan.scenes.length
              ? `${scenes(scan.scenes.length)} found, ${fmtSize(total)}. ${describe(scan.criteria, scale)}.`
              : `Nothing found. ${describe(scan.criteria, scale)}.`,
            stale && ce("em", null, " The filters have changed since this scan.")),
          list.length > 0 && ce("div", { className: "rpr-bar" },
            ce("label", { className: "rpr-check" },
              ce("input", {
                type: "checkbox", className: "rpr-all", checked: allPicked, disabled: !selectAllIds.length || !!busy,
                onChange: () => setPicked(allPicked ? new Set() : new Set(selectAllIds)),
              }),
              `Select all (${selectAllIds.length})`),
            ce("select", {
              value: sort, "aria-label": "Sort by",
              onChange: e => { setSort(e.target.value); lastRow.current = null; },
            }, Object.keys(SORTS).map(k => ce("option", { key: k, value: k }, SORTS[k][0]))),
            ce("span", { className: "rpr-grow" }),
            pickedScenes.length > 0 && ce("span", { className: "rpr-count" }, `${pickedScenes.length} selected, ${fmtSize(pickedSize)}`),
            ce("button", {
              className: "rpr-btn rpr-danger rpr-reap",
              disabled: !pickedScenes.length || !!busy || !queue || !queue.ready, onClick: reap,
            }, busy === "check" ? "Checking…" : busy === "reap" ? "Reaping…" : `Reap${pickedScenes.length ? ` (${pickedScenes.length})` : ""}`)),
          list.length > 0 && ce("div", { className: "rpr-list" },
            list.slice(0, limit).map(row),
            list.length > limit && ce("button", {
              className: "rpr-btn rpr-more", onClick: () => setLimit(limit + ROWS),
            }, `Show more (${list.length - limit} left)`))
        )
      )
    );
  }

  let modalRoot = null;

  function openModal() {
    if (!modalRoot) {
      modalRoot = document.createElement("div");
      modalRoot.id = "rpr-modal-root";
      document.body.appendChild(modalRoot);
    }
    ReactDOM.render(ce(ReaperModal, { onClose: closeModal }), modalRoot);
  }

  function closeModal() {
    if (modalRoot) ReactDOM.unmountComponentAtNode(modalRoot);
    const btn = document.getElementById("rpr-nav-btn") || document.getElementById("mrs-hub-btn");
    if (btn) btn.focus({ preventScroll: true });
  }

  // ── Navbar icon / MRStash Hub ──────────────────────────────────────────────
  // With MRStashHub installed this is an entry in the MRStash menu; without it
  // the plugin draws its own icon.

  const NAV_ICON = `<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8 22 15 3"/><path d="M15 3C9 2 4 5 2 11c4-3 8-4 11.500-3.500"/><path d="M9 13l4 1.500"/></svg>`;

  (window.MRStashHubQueue = window.MRStashHubQueue || []).push({
    id: "reaper", label: "Stash Reaper",
    description: "Send low-rated scenes to the delete queue",
    icon: NAV_ICON, open: openModal, navButtonId: "rpr-nav-btn", order: 45,
  });
  window.addEventListener("mrstash-hub-ready", () => {
    document.querySelectorAll("#rpr-nav-btn").forEach(el => el.remove());
  });

  function injectNavButton() {
    if (window.MRStashHub) return;
    const navbar = document.querySelector(".navbar") || document.querySelector("nav");
    if (!navbar) return;
    const target =
      navbar.querySelector(".navbar-buttons") ||
      navbar.querySelector(".ml-auto.navbar-nav") ||
      navbar.querySelector(".navbar-nav:last-child") ||
      navbar;
    if (target.querySelector("#rpr-nav-btn")) return;
    document.querySelectorAll("#rpr-nav-btn").forEach(el => el.remove());
    const btn = document.createElement("button");
    btn.id = "rpr-nav-btn";
    btn.type = "button";
    btn.title = "Stash Reaper";
    btn.setAttribute("aria-label", "Stash Reaper");
    btn.innerHTML = NAV_ICON;
    btn.addEventListener("click", openModal);
    target.prepend(btn);
  }

  setTimeout(injectNavButton, 800);
  if (PluginApi && PluginApi.Event) {
    PluginApi.Event.addEventListener("stash:location", () => setTimeout(injectNavButton, 300));
  }

  window.MRStashReaper = { open: openModal };
})();
