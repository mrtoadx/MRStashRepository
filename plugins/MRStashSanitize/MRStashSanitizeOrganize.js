// The Organize tab. MRStashSanitize.js calls window.MRStashSanitizeOrganize(shared helpers) once and gets the component.
// The plan is made by the "Organize: Plan" task; this file only shows it, collects decisions and starts tasks.
(function () {
  "use strict";

  window.MRStashSanitizeOrganize = function (lib) {
    const { React, gqlQuery, fetchAssetJSON, useConfirm, basename, dirname, isUnder, sortFolders, fetchFolderByPath, PLUGIN_ID } = lib;
    const { useState, useEffect, useRef, useMemo } = React;
    const ce = React.createElement;
    const ROWS = 60, GROUPS = 80;

    // ── Stash calls ───────────────────────────────────────────────────────────

    async function op(mode, args) {
      const d = await gqlQuery(`mutation O($id: ID!, $a: Map) { runPluginOperation(plugin_id: $id, args: $a) }`,
        { id: PLUGIN_ID, a: { mode, ...(args || {}) } });
      const r = d.runPluginOperation;
      if (!r) throw new Error("The plugin gave no answer. See Stash's log.");
      if (r.error) throw new Error(r.error);
      return r;
    }

    async function startTask(name, args) {
      const d = await gqlQuery(`mutation T($id: ID!, $n: String!, $a: Map) { runPluginTask(plugin_id: $id, task_name: $n, args_map: $a) }`,
        { id: PLUGIN_ID, n: name, a: { mode: name, ...(args || {}) } });
      return d.runPluginTask;
    }

    async function jobState(id) {
      const d = await gqlQuery(`query J($i: FindJobInput!) { findJob(input: $i) { status } }`, { i: { id } });
      return d.findJob ? d.findJob.status : "GONE";
    }

    // ── Helpers ───────────────────────────────────────────────────────────────

    function size(n) {
      const u = ["B", "KB", "MB", "GB", "TB"];
      let i = 0, v = Math.abs(n);
      while (v >= 1024 && i < 4) { v /= 1024; i++; }
      return (n < 0 ? "-" : "") + (i && v < 10 ? v.toFixed(1) : Math.round(v)) + " " + u[i];
    }
    const num = (n, one, many) => `${n.toLocaleString()} ${n === 1 ? one : many || one + "s"}`;
    const rowSize = r => r.files.reduce((s, f) => s + f.size, 0);
    const decided = d => !!d && (d.studio || d.performer || d.folder || d.accept || d.stem);
    const store = {
      load: id => { try { return JSON.parse(localStorage.getItem("mrs-organize") || "{}")[id] || {}; } catch (_) { return {}; } },
      save: (id, v) => { try { localStorage.setItem("mrs-organize", JSON.stringify({ [id]: v })); } catch (_) {} },
    };

    // Where a row would go, with the user's decision taken into account.
    function destOf(row, dec) {
      if (dec && dec.folder) return dec.folder;
      const s = dec && (dec.studio || dec.performer) && (row.suggestions || []).find(x => x.id === (dec.studio || dec.performer));
      return s ? s.folder : row.dest_folder;
    }

    function Check({ on, half, onClick, label }) {
      return ce("div", {
        className: `ss-checkbox ${on ? "ss-checkbox-on" : ""} ${half ? "og-half" : ""}`, role: "checkbox", tabIndex: 0,
        "aria-checked": half ? "mixed" : !!on, "aria-label": label,
        onClick: e => { e.stopPropagation(); onClick(); },
        onKeyDown: e => { if (e.key === " " || e.key === "Enter") { e.preventDefault(); e.stopPropagation(); onClick(); } },
      }, on ? ce(lib.IconCheck) : half ? "–" : null);
    }

    // ── Options ───────────────────────────────────────────────────────────────

    function Setup({ info, opts, setOpts, busy, onPlan }) {
      const [subs, setSubs] = useState({});
      const set = (k, v) => setOpts({ ...opts, [k]: v });
      const good = info.roots.filter(r => !r.missing && !r.excludeVideo);

      const included = p => {
        const best = list => Math.max(-1, ...list.filter(x => isUnder(p, x)).map(x => x.length));
        return best(opts.include) > best(opts.exclude);
      };
      function toggle(p, isRoot) {
        const on = included(p), below = x => x !== p && isUnder(x, p);
        const include = opts.include.filter(x => x !== p && !below(x)), exclude = opts.exclude.filter(x => x !== p && !below(x));
        const next = { ...opts, include, exclude };
        const covered = list => list.some(x => isUnder(p, x));
        if (on) { if (!isRoot && covered(include)) exclude.push(p); }
        else if (isRoot || !covered(include)) include.push(p);
        setOpts(next);
      }
      async function open(p) {
        if (subs[p]) { const n = { ...subs }; delete n[p]; setSubs(n); return; }
        const f = await fetchFolderByPath(p).catch(() => null);
        setSubs({ ...subs, [p]: sortFolders(f && f.sub_folders) });
      }
      const text = (k, label, ph) => ce("label", { className: "og-field" }, ce("span", null, label),
        ce("input", { type: "text", className: "ss-search", value: opts[k] || "", placeholder: ph, disabled: busy, onChange: e => set(k, e.target.value) }));
      const pick = (k, label, items) => ce("label", { className: "og-field" }, ce("span", null, label),
        ce("select", { className: "ss-search", value: opts[k], disabled: busy, onChange: e => set(k, e.target.value) },
          items.map(([v, l]) => ce("option", { key: v, value: v }, l))));
      const tick = (k, label) => ce("label", { className: "og-tick" },
        ce("input", { type: "checkbox", checked: !!opts[k], disabled: busy, onChange: () => set(k, !opts[k]) }), ce("span", null, label));

      return ce("div", { className: "og-setup" },
        ce("div", { className: "og-cols" },
          ce("div", null,
            ce("div", { className: "ft-label" }, "Move everything into"),
            ce("select", { className: "ss-search og-dest", "aria-label": "Destination", value: opts.dest_root, disabled: busy, onChange: e => set("dest_root", e.target.value) },
              ce("option", { value: "" }, "Pick a library folder…"),
              info.roots.map(r => ce("option", { key: r.path, value: r.path, disabled: !good.includes(r) },
                r.path + (r.missing ? " (not there; drive not mounted?)" : r.excludeVideo ? " (Stash ignores videos here)" : `, ${size(r.free)} free of ${size(r.total)}`)))),
            ce("div", { className: "ft-label" }, "Take scenes from"),
            ce("div", { className: "og-sources" }, info.roots.map(r => ce(React.Fragment, { key: r.path },
              ce("div", { className: "og-source" },
                ce(Check, { on: included(r.path), onClick: () => !busy && toggle(r.path, true), label: r.path }),
                ce("span", null, r.path),
                ce("button", { className: "og-link", onClick: () => open(r.path) }, subs[r.path] ? "Hide folders" : "Folders")),
              (subs[r.path] || []).map(f => ce("div", { key: f.id, className: "og-source og-sub" },
                ce(Check, { on: included(f.path), onClick: () => !busy && toggle(f.path), label: f.basename }), ce("span", null, f.basename)))
            )))
          ),
          ce("div", null,
            ce("div", { className: "ft-label" }, "Rules"),
            ce("p", { className: "og-rule" }, "One folder per studio; scenes without a studio go to their performer's folder. Scenes with neither stay where they are until you decide."),
            pick("multi_performer", "No studio, several performers", [["review", "Ask me"], ["first", "First in the alphabet"], ["favorite", "My favorite, else ask me"]]),
            pick("filenames", "File names", [["keep", "Keep as they are"], ["clean", "Clean: valid on Windows and network drives"]]),
            pick("collision", "Name already taken", [["review", "Ask me"], ["suffix", "Add (2), unless it looks like a duplicate"]]),
            tick("nest_parents", "Put studios inside their parent studio's folder"),
            ce("details", { className: "og-more" }, ce("summary", null, "More options"),
              text("studio_parent", "Folder around all studios", "none"),
              text("performer_parent", "Folder around all performers", "none"),
              text("unsorted", "Folder for scenes with no match", "none: leave them in place"),
              ce("label", { className: "og-field" }, ce("span", null, "Space to keep free (GB)"),
                ce("input", { type: "number", min: 0, className: "ss-search", placeholder: "10 GB or 5%, the larger", disabled: busy,
                  value: opts.reserve_bytes === null || opts.reserve_bytes === undefined ? "" : opts.reserve_bytes / 1024 ** 3,
                  onChange: e => set("reserve_bytes", e.target.value === "" ? null : Math.round(Number(e.target.value) * 1024 ** 3)) })),
              tick("include_gallery_folders", "Also take scenes out of gallery and image set folders (the images stay)"),
              tick("keep_placed", "Leave scenes alone that I placed by hand before"))
          )
        ),
        ce("div", { className: "og-actions" },
          ce("button", { className: "ss-btn ss-btn-primary", disabled: busy || !opts.dest_root || !opts.include.length, onClick: onPlan }, ce(lib.IconScan), " Make plan"),
          ce("span", { className: "ft-muted" }, "Nothing moves until you apply. Only scenes and the files next to them move; images and galleries stay."))
      );
    }

    // ── Rows ──────────────────────────────────────────────────────────────────

    function Row({ row, root, dec, on, toggle, decide }) {
      const [edit, setEdit] = useState(null);
      const dest = destOf(row, dec), f = row.files[0], out = dec && dec.action === "exclude";
      const open = row.status === "review" && !decided(dec);
      const canPick = row.status !== "blocked" && !open && !out;
      const own = dec && (dec.folder || dec.studio || dec.performer);
      const target = own ? `${root}/${dest}/${basename(f.new || f.old)}` : f.new;
      const soft = row.codes.some(c => ["collision", "gallery_folder", "image_set", "outside_scope"].includes(c));
      return ce("div", { className: `ss-row og-row ${on ? "ss-row-selected" : ""} ${out ? "og-out" : ""}`, "data-scene": row.id },
        ce("div", { className: "ss-row-check" }, canPick && ce(Check, { on, onClick: toggle, label: `Scene ${row.id}` })),
        ce("div", { className: "ss-row-body" },
          ce("div", { className: "ss-scene-title" }, ce("span", { className: "ss-scene-id" }, `#${row.id}`), " ", row.title || basename(f.old),
            ce("span", { className: "og-size" }, size(rowSize(row))), row.files.some(x => x.copy) && ce("span", { className: "og-badge" }, "other drive")),
          row.files.map((x, i) => ce("div", { key: x.old, className: "og-paths" },
            ce("code", { className: "og-old" }, x.old),
            (i === 0 ? target : x.new) && !out && ce("code", { className: "og-new" }, "→ " + (x.new === x.old && !own ? "stays" : i === 0 ? target : x.new)),
            x.sidecars.length > 0 && ce("div", { className: "og-note" }, "With it: " + x.sidecars.map(s => basename(s.old)).join(", ")),
            x.left.map(l => ce("div", { key: l.path, className: "og-note" }, `Stays: ${basename(l.path)} (${l.reason})`)))),
          ce("div", { className: "og-reason" }, out ? "Left out by you" : row.reason),
          row.last_error && ce("div", { className: "ss-row-err" }, "Not moved: " + row.last_error),
          row.notes.map((n, i) => ce("div", { key: i, className: "og-note og-warn" }, n)),
          row.duplicates.map(d => ce("div", { key: d.scene_id + d.path, className: "og-note og-warn" },
            "Possible duplicate of ", ce("a", { href: `/scenes/${d.scene_id}`, target: "_blank", rel: "noreferrer" }, `scene ${d.scene_id}`), `: ${d.match}`)),
          !out && row.suggestions.length > 0 && ce("div", { className: "og-suggest" }, row.suggestions.map(s => {
            const mine = dec && (s.kind === "folder" ? dec.folder === s.id : dec[s.kind] === s.id);
            return ce("button", { key: s.kind + s.id, className: `og-chip ${mine ? "og-chip-on" : ""}`, title: `${s.reason} (from ${s.source})`,
              onClick: () => decide(mine ? null : { [s.kind]: s.id }) },
              mine && ce(lib.IconCheck), ` ${s.name} `, ce("small", null, `${s.kind}, ${Math.round(s.confidence * 100)}%: ${s.reason}`));
          })),
          edit !== null && ce("form", { className: "og-edit", onSubmit: e => { e.preventDefault(); if (edit.trim()) decide({ folder: edit.trim() }); setEdit(null); } },
            ce("span", null, root + "/"),
            ce("input", { className: "ss-search", autoFocus: true, value: edit, "aria-label": "Folder", placeholder: "Folder", onChange: e => setEdit(e.target.value) }),
            ce("button", { className: "ss-btn ss-btn-secondary", type: "submit" }, "Use"))
        ),
        ce("div", { className: "ss-row-actions og-row-actions" },
          soft && row.status === "review" && !out && ce("button", { className: "og-link", onClick: () => decide(dec && dec.accept ? null : { accept: true }) }, dec && dec.accept ? "Undo accept" : "Move anyway"),
          row.status !== "blocked" && !out && ce("button", { className: "og-link", onClick: () => setEdit(edit === null ? dest || "" : null) }, "Other folder"),
          dec && ce("button", { className: "og-link", onClick: () => decide(null) }, "Reset"),
          !out && row.status !== "blocked" && ce("button", { className: "og-link", onClick: () => decide({ action: "exclude" }) }, "Leave out")));
    }

    function Group({ name, rows, root, decisions, selected, setMany, toggle, decide, startOpen }) {
      const [open, setOpen] = useState(startOpen);
      const [shown, setShown] = useState(ROWS);
      const [edit, setEdit] = useState(null);
      const usable = rows.filter(r => r.status === "move" ? !(decisions[r.id] && decisions[r.id].action) : decided(decisions[r.id]));
      const on = usable.filter(r => selected.has(r.id)).length;
      const hinted = rows.filter(r => r.status === "review" && !decisions[r.id] && r.suggestions.length);
      return ce("div", { className: "og-group" },
        ce("div", { className: "og-group-head", onClick: () => setOpen(!open) },
          usable.length > 0 ? ce(Check, { on: on === usable.length, half: on > 0 && on < usable.length, label: name,
            onClick: () => setMany(usable.map(r => r.id), on !== usable.length) }) : ce("span", { className: "og-pad" }),
          ce("button", { className: "og-caret", "aria-expanded": open, "aria-label": `Show ${name}` }, open ? "▾" : "▸"),
          ce("code", null, name),
          ce("span", { className: "og-count" }, `${num(rows.length, "scene")}, ${size(rows.reduce((s, r) => s + rowSize(r), 0))}`),
          ce("span", { className: "og-group-actions", onClick: e => e.stopPropagation() },
            hinted.length > 0 && ce("button", { className: "og-link", title: "Take the first suggestion of every scene here",
              onClick: () => decide(Object.fromEntries(hinted.map(r => [r.id, { [r.suggestions[0].kind]: r.suggestions[0].id }]))) }, `Accept ${num(hinted.length, "suggestion")}`),
            rows.some(r => r.status !== "blocked") && ce("button", { className: "og-link", onClick: () => setEdit(edit === null ? "" : null) }, "All to one folder"))),
        edit !== null && ce("form", { className: "og-edit", onSubmit: e => {
          e.preventDefault();
          if (edit.trim()) decide(Object.fromEntries(rows.filter(r => r.status !== "blocked").map(r => [r.id, { folder: edit.trim() }])));
          setEdit(null);
        } }, ce("span", null, root + "/"), ce("input", { className: "ss-search", autoFocus: true, value: edit, "aria-label": "Folder for all", onChange: e => setEdit(e.target.value) }),
          ce("button", { className: "ss-btn ss-btn-secondary", type: "submit" }, "Use")),
        open && rows.slice(0, shown).map(r => ce(Row, { key: r.id, row: r, root, dec: decisions[r.id], on: selected.has(r.id),
          toggle: () => toggle(r.id), decide: d => decide({ [r.id]: d }) })),
        open && rows.length > shown && ce("button", { className: "og-link og-showmore", onClick: () => setShown(shown + 200) }, `Show more (${rows.length - shown} left)`));
    }

    // ── Checking and applying ─────────────────────────────────────────────────

    function Drives({ space }) {
      if (!space.drives.length) return null;
      return ce("table", { className: "og-table" },
        ce("thead", null, ce("tr", null, ["Destination drive", "To copy", "Free now", "Free after", "Keep free", ""].map(h => ce("th", { key: h }, h)))),
        ce("tbody", null, space.drives.map(d => ce("tr", { key: d.path, className: d.fits ? "" : "og-bad" },
          ce("td", null, ce("code", null, d.path)),
          ce("td", null, d.copy_bytes ? size(d.copy_bytes) : d.copies ? "0 B, room for one file meanwhile" : "nothing (same drive)"),
          ce("td", null, size(d.free)), ce("td", null, size(d.free_after)), ce("td", null, size(d.reserve)),
          ce("td", null, d.fits ? "Fits" : "Doesn't fit")))));
    }

    function CheckSheet({ check, onBack, onApply, onFit, onBackup, backup }) {
      const [rules, setRules] = useState({});
      const key = r => r.plugin + "|" + r.folder_path;
      return ce("div", { className: "og-sheet" },
        ce("h3", null, check.run ? `Move ${num(check.rows, "scene")} (${size(check.bytes)})?` : check.rows ? "This doesn't fit" : "Nothing to move"),
        check.rows > 0 && ce("p", { className: "og-reason" }, `${num(check.files, "video file")}` + (check.sidecars ? ` and ${num(check.sidecars, "sidecar file")}` : "")
          + `. Folders at the top of the library: ${check.folders.before} now, ${check.folders.after} after, ${check.folders.after_cleanup} once empty ones are removed.`
          + (check.assign ? ` ${num(check.assign, "scene")} also get${check.assign === 1 ? "s" : ""} the suggested studio or performer.` : "")),
        ce(Drives, { space: check.space }),
        !check.space.fits && ce("div", { className: "ss-error-bar" }, `The selection needs more room than the drive has above the space to keep free. ${num(check.space.fitting.length, "scene")} would fit. `,
          ce("button", { className: "og-link", onClick: onFit }, "Select what fits")),
        check.warnings.map((w, i) => ce("div", { key: i, className: "og-note og-warn" }, w)),
        check.undecided.length > 0 && ce("details", { className: "og-more" },
          ce("summary", null, `${num(check.undecided.length, "selected scene")} won't move yet`),
          check.undecided.slice(0, 50).map(u => ce("div", { key: u.id, className: "og-note" }, `#${u.id}: ${u.reason}`))),
        check.rules.length > 0 && ce("div", { className: "og-rules" }, ce("div", { className: "ft-label" }, "Folder Tags rules for folders that lose files"),
          check.rules.map(r => ce("label", { key: key(r), className: "og-tick" },
            r.suggested ? ce("input", { type: "checkbox", checked: !!rules[key(r)], onChange: () => setRules({ ...rules, [key(r)]: !rules[key(r)] }) }) : ce("span", { className: "og-pad" }),
            ce("span", null, ce("code", null, r.folder_path), ` (${r.tags.join(", ")}): ${r.moving} go, ${r.staying} stay. `,
              r.suggested ? ce(React.Fragment, null, r.staying ? "Also tag new files in " : "Point the rule at ", ce("code", null, r.suggested))
                : `They go to ${r.folders} folders, so the rule stays as it is. New files there won't get its tags.`)))),
        check.run && ce("div", { className: "og-backup" }, ce(lib.IconWarning), ce("span", null, check.first_run
          ? "This is the first run. Back up Stash's database first; Undo covers the files, a backup covers everything else." : "A database backup before a big run is a good idea."),
          ce("button", { className: "ss-btn ss-btn-secondary", disabled: backup === "busy", onClick: onBackup },
            backup === "busy" ? "Backing up…" : backup === "done" ? "Backed up ✓" : "Back up database")),
        ce("div", { className: "og-actions" },
          check.run && ce("button", { className: "ss-btn ss-btn-primary og-apply", onClick: () => onApply(check.rules.filter(r => rules[key(r)]).map(r => ({ plugin: r.plugin, old: r.folder_path }))) },
            ce(lib.IconPlay), ` Move ${num(check.rows, "scene")}`),
          ce("button", { className: "ss-btn ss-btn-secondary", onClick: onBack }, "Back to the plan")));
    }

    function Results({ results }) {
      const bad = results.rows.filter(r => r.status !== "done" || r.notes.length);
      const moved = results.rows.filter(r => r.status === "done");
      return ce("div", { className: "og-results" },
        results.stuck.map((s, i) => ce("div", { key: i, className: "ss-error-bar" }, `#${s.id}: ${s.error}`)),
        bad.map(r => ce("div", { key: r.id, className: "og-note og-warn" }, `#${r.id}: ${r.status === "done" ? "" : r.status + ". "}${[r.error, ...r.notes].filter(Boolean).join(" ")}`)),
        ce("details", { className: "og-more" }, ce("summary", null, num(moved.reduce((n, r) => n + r.files.length, 0), "file") + " moved"),
          moved.slice(0, 500).map(r => r.files.map(f => ce("div", { key: f.new, className: "og-paths" },
            ce("code", { className: "og-old" }, f.old), ce("code", { className: "og-new" }, "→ " + f.new))))));
    }

    // ── The tab ───────────────────────────────────────────────────────────────

    return function OrganizeModal({ onClose, hidden, viewTabs }) {
      const [info, setInfo] = useState(null);
      const [opts, setOpts] = useState(null);
      const [plan, setPlan] = useState(null);
      const [decisions, setDecisions] = useState({});
      const [selected, setSelected] = useState(new Set());
      const [assign, setAssign] = useState(false);
      const [view, setView] = useState("move");
      const [by, setBy] = useState("from");
      const [search, setSearch] = useState("");
      const [shown, setShown] = useState(GROUPS);
      const [task, setTask] = useState(null);       // {name, job, run} while one runs
      const [status, setStatus] = useState(null);
      const [check, setCheck] = useState(null);
      const [results, setResults] = useState(null);
      const [empty, setEmpty] = useState(null);     // [{path, on}]
      const [backup, setBackup] = useState("");
      const [busy, setBusy] = useState("");
      const [error, setError] = useState("");
      const [message, setMessage] = useState("");
      const [ask, confirmDialog] = useConfirm();
      const alive = useRef(true), press = useRef(false);

      async function loadInfo(first) {
        const i = await op("organize_info");
        if (!alive.current) return;
        setInfo(i);
        if (first) {
          const o = { ...i.defaults, ...(i.options || {}) }, have = i.roots.map(r => r.path);
          if (!have.includes(o.dest_root)) o.dest_root = "";
          o.include = (o.include || []).filter(p => have.some(r => isUnder(p, r)));
          if (!o.include.length) o.include = have;
          setOpts(o);
        }
      }

      async function loadPlan() {
        const p = await fetchAssetJSON("organize_plan.json").catch(() => null);
        if (!alive.current || !p || !p.plan_id) return;
        const kept = store.load(p.plan_id), ids = new Set(p.rows.map(r => r.id));
        setPlan(p);
        setDecisions(Object.fromEntries(Object.entries(kept.decisions || {}).filter(([k]) => ids.has(k))));
        setSelected(new Set(kept.selected ? kept.selected.filter(i => ids.has(i)) : p.rows.filter(r => r.status === "move").map(r => r.id)));
        setView(p.rows.some(r => r.status === "move") ? "move" : p.rows.some(r => r.status === "review") ? "review" : "move");
      }

      useEffect(() => {
        alive.current = true;
        loadInfo(true).catch(e => setError(e.message));
        loadPlan();
        // A task started before the window was closed may still be running.
        gqlQuery(`query { jobQueue { id status description } }`).then(d => {
          const j = (d.jobQueue || []).find(x => /Organize: /.test(x.description) && /RUNNING|READY|STOPPING/.test(x.status));
          if (j && alive.current) setTask({ job: j.id, name: "", run: "" });
        }).catch(() => {});
        return () => { alive.current = false; };
      }, []);

      useEffect(() => { if (plan) store.save(plan.plan_id, { decisions, selected: [...selected] }); }, [plan, decisions, selected]);

      // Follow the running task.
      useEffect(() => {
        if (!task) return undefined;
        let stop = false;
        (async () => {
          let end = null;
          while (!stop && !end) {
            await new Promise(r => setTimeout(r, 600));
            try {
              const js = await jobState(task.job);
              if (!/READY|RUNNING|STOPPING/.test(js)) end = js;
              const s = await fetchAssetJSON("organize_status.json");
              if (s && !stop && (!task.run || s.run_id === task.run)) setStatus(s);
            } catch (_) {}
          }
          if (stop) return;
          const s = await fetchAssetJSON("organize_status.json").catch(() => null);
          // Up to date before the buttons come back, so none of them refers to the state before this task.
          const mine = s && (!task.run || s.run_id === task.run) ? s : null;
          if (!mine) setError("The task ended without a result. See Stash's log.");
          else if (mine.status === "error") setError(mine.message);
          else if (mine.status === "running") setError("The task was stopped. Resume sorts out the file it was working on and goes on with the rest.");
          else setMessage(mine.message);
          if (mine && (mine.task === "apply" || mine.task === "undo")) op("organize_results", { run: mine.run_id }).then(setResults).catch(() => {});
          if (mine && mine.task === "undo" && mine.status === "done") setPlan(null); else await loadPlan();
          await loadInfo(false).catch(() => {});
          setTask(null); setStatus(null);
        })();
        return () => { stop = true; };
      }, [task]);

      async function guard(label, fn) {
        setBusy(label); setError(""); setMessage("");
        try { await fn(); } catch (e) { setError(e.message); } finally { if (alive.current) setBusy(""); }
      }
      const begin = (name, args, run) => guard("Starting…", async () => {
        setCheck(null); setResults(null); setEmpty(null);
        const job = await startTask(name, args);
        setTask({ job, name, run });
      });
      const makePlan = () => { const run = "p" + Date.now(); return begin("Organize: Plan", { options: JSON.stringify(opts), run_id: run }, run); };

      const prepare = ids => guard("Checking names and space…", async () => {
        const list = [...(ids || selected)], dec = {};
        for (const id of list) if (decisions[id]) dec[id] = { ...decisions[id], assign: assign && !!(decisions[id].studio || decisions[id].performer) };
        setCheck(await op("organize_prepare", { plan_id: plan.plan_id, selected: JSON.stringify(list), decisions: JSON.stringify(dec) }));
      });

      const undo = run => guard("Checking…", async () => {
        const u = await op("organize_prepare_undo", { run });
        if (!u.run) { setError("The files don't fit back on their old drive. Free some space there first."); return; }
        const copy = u.space.drives.reduce((s, d) => s + d.copy_bytes, 0);
        if (!await ask(`Move the files of ${num(u.rows, "scene")} back to where they were?` + (copy ? `\n${size(copy)} will be copied to another drive.` : ""),
          { title: "Undo this run?", okLabel: "Undo" })) return;
        await begin("Organize: Undo Last Run", { run: u.run }, u.run);
      });

      const findEmpty = () => guard("Looking for empty folders…", async () => {
        setEmpty((await op("organize_empty_folders")).folders.map(path => ({ path, on: true })));
      });

      // {scene id: decision, or null to take it back}
      function decide(changes) {
        const dec = { ...decisions }, sel = new Set(selected);
        for (const [id, d] of Object.entries(changes)) {
          const row = plan.rows.find(r => r.id === id);
          if (d) dec[id] = d; else delete dec[id];
          if (d ? decided(d) : row && row.status === "move") sel.add(id); else sel.delete(id);
        }
        setDecisions(dec); setSelected(sel);
      }

      const rows = (plan && plan.rows) || [];
      const count = s => rows.filter(r => r.status === s).length;
      const groups = useMemo(() => {
        const q = search.trim().toLowerCase(), map = new Map();
        for (const r of rows) {
          if (r.status !== view) continue;
          if (q && !(r.title + " " + r.files.map(f => f.old + " " + (f.new || "")).join(" ") + " " + r.reason).toLowerCase().includes(q)) continue;
          const to = destOf(r, decisions[r.id]);
          const k = by === "from" ? dirname(r.files[0].old) : to ? `${plan.options.dest_root}/${to}` : "No destination yet";
          if (!map.has(k)) map.set(k, []);
          map.get(k).push(r);
        }
        return [...map.entries()].sort((a, b) => a[0].localeCompare(b[0], undefined, { numeric: true, sensitivity: "base" }));
      }, [plan, view, by, search, by === "to" ? decisions : null]);
      const selBytes = rows.reduce((s, r) => s + (selected.has(r.id) ? rowSize(r) : 0), 0);
      const runs = (info && info.runs) || [], last = runs[runs.length - 1];
      const undoable = [...runs].reverse().find(r => r.undoable), resumable = last && !last.finished && !last.undone ? last : null;
      const working = !!task || !!busy;

      const body = task
        ? ce("div", { className: "og-running" },
            ce("div", { className: "ss-applying-msg" }, ce(lib.IconSpinner), ` ${(status && status.message) || "Waiting for Stash to start the task…"}`),
            ce("div", { className: "ss-progress-track" }, ce("div", { className: "ss-progress-fill", style: { width: `${(status && status.progress) || 1}%` } })),
            status && status.total !== undefined && ce("div", { className: "ft-muted" }, `${status.done + status.failed + status.skipped} of ${status.total} scenes, ${status.failed} failed`
              + (status.bytes_total ? `, ${size(status.bytes_done)} of ${size(status.bytes_total)} copied` : "")),
            (!status || status.task !== "plan") && /Apply|Undo|^$/.test(task.name) && ce("button", { className: "ss-btn ss-btn-secondary og-stop", onClick: () => op("organize_cancel").catch(e => setError(e.message)) }, "Stop after this file"),
            ce("p", { className: "ft-muted" }, "You can close this window; the task goes on in Stash."))
        : check ? ce(CheckSheet, { check, backup, onBack: () => setCheck(null),
            onFit: () => { const s = new Set(check.space.fitting); setSelected(s); prepare(s); },
            onApply: rules => begin("Organize: Apply", { run: check.run, rules: JSON.stringify(rules) }, check.run),
            onBackup: async () => { setBackup("busy"); try { await op("organize_backup"); setBackup("done"); } catch (e) { setBackup(""); setError("Backup failed: " + e.message); } } })
        : empty ? ce("div", { className: "og-sheet og-empty" },
            ce("h3", null, empty.length ? `Remove ${num(empty.filter(e => e.on).length, "empty folder")}?` : "No empty folders"),
            ce("p", { className: "og-reason" }, "Folders that files were moved out of and that hold nothing at all, not even hidden files. Library folders are never removed."),
            empty.map((e, i) => ce("label", { key: e.path, className: "og-tick" }, ce("input", { type: "checkbox", checked: e.on,
              onChange: () => setEmpty(empty.map((x, j) => (j === i ? { ...x, on: !x.on } : x))) }), ce("code", null, e.path))),
            ce("div", { className: "og-actions" },
              empty.some(e => e.on) && ce("button", { className: "ss-btn ss-btn-primary", onClick: () => { const run = "c" + Date.now(); begin("Organize: Remove Empty Folders", { folders: JSON.stringify(empty.filter(e => e.on).map(e => e.path)), run_id: run }, run); } }, "Remove"),
              ce("button", { className: "ss-btn ss-btn-secondary", onClick: () => setEmpty(null) }, "Back")))
        : ce(React.Fragment, null,
            results && ce(Results, { results }),
            (undoable || resumable) && ce("div", { className: "og-after" },
              resumable && ce("button", { className: "ss-btn ss-btn-primary", disabled: working, onClick: () => begin("Organize: Apply", { run: resumable.id }, resumable.id) }, "Resume the interrupted run"),
              undoable && ce("button", { className: "ss-btn ss-btn-secondary", disabled: working, onClick: () => undo(undoable.id) }, `Undo the run of ${new Date(undoable.started * 1000).toLocaleString()} (${num(undoable.moved, "file")})`),
              runs.length > 0 && ce("button", { className: "ss-btn ss-btn-secondary", disabled: working, onClick: findEmpty }, "Empty folders…")),
            info && opts ? ce("details", { className: "og-setup-wrap", open: !plan || undefined, key: plan ? "has" : "none" },
              ce("summary", null, plan ? "Destination, sources and rules" : "Set up"), ce(Setup, { info, opts, setOpts, busy: working, onPlan: makePlan }))
              : !error && ce("div", { className: "ft-muted og-sheet" }, ce(lib.IconSpinner), " Loading…"),
            plan && ce(React.Fragment, null,
              ce("div", { className: "og-summary" },
                ce("span", null, ce("strong", null, num(plan.counts.in_place, "scene")), " already in place"),
                ce("span", null, "Top folders: ", ce("strong", null, plan.folders.before), " now, ", ce("strong", null, plan.folders.after_cleanup), " after moving and removing empty ones"),
                ce("span", { className: "ft-muted" }, `Plan from ${new Date(plan.generated_at * 1000).toLocaleString()}`)),
              plan.warnings.map((w, i) => ce("div", { key: i, className: "og-note og-warn" }, w)),
              ce(Drives, { space: plan.space }),
              ce("div", { className: "ss-toolbar" },
                ce("div", { className: "ss-filter-group" }, [["move", "To move"], ["review", "Needs review"], ["blocked", "Can't move"]].map(([k, l]) =>
                  ce("button", { key: k, className: `ss-filter-btn ${view === k ? "ss-filter-active" : ""}`, onClick: () => { setView(k); setShown(GROUPS); } }, `${l} (${count(k)})`))),
                ce("select", { className: "ss-search og-by", "aria-label": "Group by", value: by, onChange: e => setBy(e.target.value) },
                  ce("option", { value: "from" }, "By current folder"), ce("option", { value: "to" }, "By destination")),
                ce("input", { className: "ss-search", type: "text", placeholder: "Search…", value: search, onChange: e => setSearch(e.target.value) })),
              ce("div", { className: "og-list" },
                groups.length === 0 && ce("div", { className: "ss-empty-list" }, rows.length ? "Nothing here." : "✓ Everything is in place."),
                groups.slice(0, shown).map(([name, list]) => ce(Group, { key: view + by + name, name, rows: list, root: plan.options.dest_root, decisions, selected, decide, startOpen: groups.length <= 8,
                  toggle: id => setSelected(s => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; }),
                  setMany: (ids, on) => setSelected(s => { const n = new Set(s); ids.forEach(i => (on ? n.add(i) : n.delete(i))); return n; }) })),
                groups.length > shown && ce("button", { className: "og-link og-showmore", onClick: () => setShown(shown + GROUPS) }, `Show more folders (${groups.length - shown} left)`))),
            plan && rows.length > 0 && ce("div", { className: "ss-action-bar" },
              ce("button", { className: "ss-btn ss-btn-primary og-check", disabled: working || !selected.size, onClick: () => prepare() },
                busy ? ce(lib.IconSpinner) : ce(lib.IconCheck), ` ${busy || `Check ${num(selected.size, "scene")} (${size(selBytes)})…`}`),
              ce("label", { className: "og-tick", title: "Off: the files move, the scenes themselves don't change." },
                ce("input", { type: "checkbox", checked: assign, onChange: () => setAssign(!assign) }), ce("span", null, "Also set accepted studios and performers on the scenes"))));

      return ce("div", {
        className: "ss-overlay", style: hidden ? { display: "none" } : undefined,
        onMouseDown: e => { press.current = e.target === e.currentTarget; },
        onClick: e => { const p = press.current; press.current = false; if (p && e.target === e.currentTarget) onClose(); },
      },
        confirmDialog,
        ce("div", { className: "ss-modal og-modal" },
          ce("div", { className: "ss-modal-header" },
            ce("div", { className: "ss-header-left" }, viewTabs, ce("h2", null, "Organize"),
              ce("p", { className: "ss-subtitle" }, "Bring your library folders together under one, with a folder per studio or performer. Using Cold Storage? Organize first, then preview it there.")),
            ce("button", { className: "ss-close-btn", "aria-label": "Close", onClick: onClose }, ce(lib.IconX))),
          error && ce("div", { className: "ss-error-bar" }, error),
          message && ce("div", { className: "ss-success-bar" }, message),
          ce("div", { className: "og-body" }, body)));
    };
  };
})();
