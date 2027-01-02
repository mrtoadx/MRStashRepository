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
    const KINDS = ["studio", "performer", "new_studio", "new_performer"];        // what a decision can name
    const LOCAL = "local model";
    const decided = d => !!d && (KINDS.some(k => d[k]) || d.folder || d.accept || d.stem);
    const isNew = k => k.startsWith("new_");
    const kindText = k => (isNew(k) ? `new ${k.slice(4)}, not in Stash yet` : k);
    const picked = d => !!d && (KINDS.some(k => d[k]) || !!d.folder);
    const byModel = r => r.basis === "model";
    const byFolder = r => r.basis === "path", isSingle = r => r.basis === "single";
    // The local model had a hand in this row: placed it, suggested something, found performers or turned a guess down.
    const touched = r => !!r.model && (["placed", "suggested", "details"].includes(r.model.result) || r.model.rejected.length > 0);
    const same = (d, x) => !!d && (x.kind === "folder" ? d.folder === x.id : d[x.kind] === x.id);
    const store = {
      load: id => { try { return JSON.parse(localStorage.getItem("mrs-organize") || "{}")[id] || {}; } catch (_) { return {}; } },
      save: (id, v) => { try { localStorage.setItem("mrs-organize", JSON.stringify({ [id]: v })); } catch (_) {} },
    };

    // Where a row would go, with the user's decision taken into account.
    function destOf(row, dec) {
      if (dec && dec.folder) return dec.folder;
      const s = dec && [...(row.suggestions || []), ...((row.model && row.model.rejected) || [])].find(x => same(dec, x));
      if (s) return s.folder;
      return (dec && dec.to) || row.dest_folder;
    }

    // The title suggested along with what the row goes by: the user's pick, or the local model's.
    function titleOf(row, dec) {
      const s = row.suggestions.find(x => x.title && (picked(dec) ? same(dec, x) : byModel(row) && row.basis_id === `${x.kind}:${x.id}`));
      return s && s.title;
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
            tick("consolidate", "Fewer folders at the top: group folders that start with the same name, and give a single scene no folder of its own"),
            opts.consolidate && text("singles", "Folder for single scenes", "none: leave them in their own folders"),
            pick("multi_performer", "No studio, several performers", [["review", "Ask me"], ["first", "First in the alphabet"], ["favorite", "My favorite, else ask me"]]),
            pick("filenames", "File names", [["keep", "Keep as they are"], ["clean", "Clean: valid on Windows and network drives"]]),
            tick("ask_model", "Make plan also asks the local model, when one is connected"),
            tick("model_places", "Let the local model place scenes it is sure of (off: it only suggests)"),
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
          ce("span", { className: "ft-muted" }, "Nothing moves until you apply. Scenes move with the files that belong to them; galleries stay."))
      );
    }

    // ── Rows ──────────────────────────────────────────────────────────────────

    function Row({ row, root, dec, on, toggle, decide }) {
      const [edit, setEdit] = useState(null);
      const dest = destOf(row, dec), f = row.files[0], out = dec && dec.action === "exclude";
      const open = row.status === "review" && !decided(dec);
      const canPick = row.status !== "blocked" && !open && !out;
      const own = dec && (dec.folder || KINDS.some(k => dec[k]));
      const target = own ? `${root}/${dest}/${basename(f.new || f.old)}` : f.new;
      const soft = row.codes.some(c => ["collision", "gallery_folder", "image_set", "outside_scope", "companions"].includes(c));
      const details = row.details || [], no = (row.model && row.model.rejected) || [];
      const shown = [byModel(row) && row.basis_id, ...details.map(s => `${s.kind}:${s.id}`)], chips = row.suggestions.filter(s => !shown.includes(`${s.kind}:${s.id}`));
      const chip = (s, rejected) => {
        const mine = same(dec, s);
        return ce("button", { key: s.kind + s.id, className: `og-chip ${mine ? "og-chip-on" : ""} ${rejected ? "og-chip-no" : ""}`, title: `${s.reason} (from ${s.source})`,
          "aria-pressed": !!mine,
          onClick: () => decide(mine ? null : { [s.kind]: s.id }) },
          mine && ce(lib.IconCheck), ` ${s.name} `, s.source === LOCAL && ce("span", { className: "og-badge og-ai" }, "local model"),
          ce("small", null, rejected ? ` ${kindText(s.kind)}, turned down by the local model. Use it anyway` : ` ${kindText(s.kind)}, ${Math.round(s.confidence * 100)}%: ${s.reason}` + (s.title ? `. Title: ${s.title}` : "")));
      };
      return ce("div", { className: `ss-row og-row ${on ? "ss-row-selected" : ""} ${out ? "og-out" : ""}`, "data-scene": row.id },
        ce("div", { className: "ss-row-check" }, canPick && ce(Check, { on, onClick: toggle, label: `Scene ${row.id}` })),
        ce("div", { className: "ss-row-body" },
          ce("div", { className: "ss-scene-title" }, ce("span", { className: "ss-scene-id" }, `#${row.id}`), " ", row.title || basename(f.old),
            ce("span", { className: "og-size" }, size(rowSize(row))), row.files.some(x => x.copy) && ce("span", { className: "og-badge" }, "other drive"),
            byModel(row) && !picked(dec) && !out && ce("span", { className: "og-badge og-ai og-placed" }, "placed by local model"),
            (byFolder(row) || isSingle(row)) && !picked(dec) && !out && ce("span", { className: "og-badge og-by-folder" }, byFolder(row) ? "by folder name" : "single scene")),
          row.files.map((x, i) => ce("div", { key: x.old, className: "og-paths" },
            ce("code", { className: "og-old" }, x.old),
            (i === 0 ? target : x.new) && !out && ce("code", { className: "og-new" }, "→ " + (x.new === x.old && !own ? "stays" : i === 0 ? target : x.new)),
            x.sidecars.length > 0 && ce("div", { className: "og-note" }, "With it: " + x.sidecars.slice(0, 12).map(s => basename(s.old)).join(", ") + (x.sidecars.length > 12 ? ` and ${x.sidecars.length - 12} more files` : "")),
            x.left.map(l => ce("div", { key: l.path, className: "og-note" }, `Stays: ${basename(l.path)} (${l.reason})`)))),
          ce("div", { className: "og-reason" }, out ? "Left out by you" : picked(dec) ? "Picked by you" : row.reason),
          !out && row.model && ce("div", { className: "og-note og-model-say" }, row.model.say),
          row.last_error && ce("div", { className: "ss-row-err" }, "Not moved: " + row.last_error),
          row.notes.map((n, i) => ce("div", { key: i, className: "og-note og-warn" }, n)),
          row.duplicates.map(d => ce("div", { key: d.scene_id + d.path, className: "og-note og-warn" },
            "Possible duplicate of ", ce("a", { href: `/scenes/${d.scene_id}`, target: "_blank", rel: "noreferrer" }, `scene ${d.scene_id}`), `: ${d.match}`)),
          !out && !picked(dec) && details.length > 0 && ce("label", { className: "og-tick og-details" },
            ce("input", { type: "checkbox", checked: !(dec && dec.details === false), onChange: () => {
              const { details: off, ...rest } = dec || {}, next = off === false ? rest : { ...rest, details: false };
              decide(Object.keys(next).length ? next : null);
            } }),
            ce("span", null, `Found ${details.length === 1 ? "performer" : "performers"}: ${details.map(s => s.name).join(", ")} `, ce("span", { className: "og-badge og-ai" }, "local model"),
              ce("small", null, " saved on the scene if you tick that box below"))),
          !out && chips.length + no.length > 0 && ce("div", { className: "og-suggest" }, chips.map(s => chip(s)), no.map(s => chip(s, true))),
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
      // One decision for the folder: what the local model said about most of its open scenes.
      const votes = {};
      for (const r of hinted) { const x = r.suggestions.find(y => y.source === LOCAL); if (x) (votes[x.kind + "|" + x.id] = votes[x.kind + "|" + x.id] || { s: x, ids: [] }).ids.push(r.id); }
      const wide = Object.values(votes).sort((a, b) => b.ids.length - a.ids.length)[0];
      return ce("div", { className: "og-group" },
        ce("div", { className: "og-group-head", onClick: () => setOpen(!open) },
          usable.length > 0 ? ce(Check, { on: on === usable.length, half: on > 0 && on < usable.length, label: name,
            onClick: () => setMany(usable.map(r => r.id), on !== usable.length) }) : ce("span", { className: "og-pad" }),
          ce("button", { className: "og-caret", "aria-expanded": open, "aria-label": `Show ${name}` }, open ? "▾" : "▸"),
          ce("code", null, name),
          ce("span", { className: "og-count" }, `${num(rows.length, "scene")}, ${size(rows.reduce((s, r) => s + rowSize(r), 0))}`),
          ce("span", { className: "og-group-actions", onClick: e => e.stopPropagation() },
            wide && wide.ids.length > 1 && ce("button", { className: "og-link og-wide", title: `Local model: ${kindText(wide.s.kind)}. Takes this answer for the scenes it was given for.`,
              onClick: () => decide(Object.fromEntries(wide.ids.map(id => [id, { [wide.s.kind]: wide.s.id }]))) }, `Local model: ${wide.s.name} for ${num(wide.ids.length, "scene")}`),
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
          + (check.assign ? ` ${num(check.assign, "scene")} also get${check.assign === 1 ? "s" : ""} its studio or performer saved.` : "")
          + (check.details ? ` ${num(check.details, "scene")} without performers get${check.details === 1 ? "s" : ""} those the local model found.` : "")
          + (check.model ? ` The local model placed ${check.model} of them.` : "")
          + (check.create.length ? ` ${num(check.create.length, "name")} not in Stash yet will be created and set on ${num(check.create_scenes, "scene")}: ${check.create.slice(0, 20).join(", ")}${check.create.length > 20 ? "…" : ""}.` : "")
          + (check.titles ? ` ${num(check.titles, "blank title")} will be filled in.` : "")),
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

    // ── Local model ───────────────────────────────────────────────────────────

    function ModelSheet({ onBack, onSaved, onForgotten }) {
      const [m, setM] = useState(null);
      const [form, setForm] = useState({ address: "", key: "", ca: "" });
      const [busy, setBusy] = useState("");
      const [error, setError] = useState("");
      const [note, setNote] = useState("");
      const set = (k) => (e) => setForm({ ...form, [k]: e.target.value });
      const show = (x) => { setM(x); setForm({ address: x.address, key: "", ca: "" }); };
      const run = (label, fn) => { setBusy(label); setError(""); setNote(""); return fn().catch(e => setError(e.message)).finally(() => setBusy("")); };
      const save = (args, said) => run("Saving…", async () => { const x = await op("organize_model_save", args); show(x); setNote(said || "Saved"); onSaved(x); });
      const connect = (e) => { e.preventDefault(); save({ address: form.address, ...(form.key.trim() ? { key: form.key } : {}), ...(form.ca.trim() ? { ca: form.ca } : {}) }); };
      useEffect(() => { run("Looking for the local model server…", async () => show(await op("organize_model_info"))); }, []);
      const moved = m && m.address && form.address.trim() !== m.address;
      return ce("div", { className: "og-sheet og-model" },
        ce("h3", null, "Suggestions from a local model"),
        ce("p", { className: "og-reason" }, "A model on your own local model server (Ollama, LM Studio, llama.cpp or another with an OpenAI-style API) reads the folder and file names of scenes under Needs review and suggests a studio or performer. "
          + "It gets those names, existing titles and a short list of your studios and performers; no pictures, no videos, no paths. "
          + "They go only to the address you enter here, which has to be on your own network. There is no fallback to another. "
          + "What it is sure of is placed under To move, marked as its work; the rest waits under Needs review. Nothing moves before you check and press Move."),
        error && ce("div", { className: "ss-error-bar" }, error),
        m && ce(React.Fragment, null,
          ce("label", { className: "og-tick" }, ce("input", { type: "checkbox", className: "og-model-on", checked: m.enabled, disabled: !!busy, onChange: () => save({ enabled: !m.enabled }) }),
            ce("span", null, "Use a local model for suggestions")),
          ce("div", { className: "ft-label" }, "Local model server"),
          ce("form", { className: "og-model-form", onSubmit: connect },
            ce("label", { className: "og-field" }, ce("span", null, "Address"),
              ce("input", { type: "text", className: "ss-search og-model-address", autoComplete: "off", spellCheck: false, placeholder: "http://192.168.1.20:11434", value: form.address, onChange: set("address") })),
            ce("label", { className: "og-field" }, ce("span", null, "API key (if it needs one)"),
              ce("input", { type: "password", className: "ss-search og-model-key", autoComplete: "new-password", placeholder: m.key && !moved ? "Saved. Enter a new one to replace it" : "", value: form.key, onChange: set("key") })),
            /^https:/i.test(form.address.trim()) && ce("label", { className: "og-field" }, ce("span", null, "CA certificate (only if it has its own)"),
              ce("textarea", { className: "ss-search og-model-ca", rows: 3, spellCheck: false, placeholder: m.ca && !moved ? "Saved. Paste a new one to replace it" : "-----BEGIN CERTIFICATE-----", value: form.ca, onChange: set("ca") })),
            moved && m.key && ce("p", { className: "og-note" }, "The saved API key belongs to the old address. Enter it again if the new one needs it."),
            ce("div", { className: "og-actions" },
              ce("button", { className: "ss-btn ss-btn-secondary", type: "submit", disabled: !!busy || !form.address.trim() }, "Save and test"),
              m.address && ce("button", { className: "og-link", type: "button", disabled: !!busy, onClick: () => save({ forget: true }, "Removed") }, "Remove this server"))),
          m.address && ce("p", { className: "og-reason og-model-state" },
            m.confirm ? ce("span", { className: "og-warn" }, m.trust === "declared" ? "This server said before that it keeps requests local, and no longer does. Nothing is sent to it. "
                : "The server answers, but doesn't say whether it keeps requests local. The plugin can't tell if it passes your names to the internet, as it would for a cloud model. ")
              : m.problem ? ce("span", { className: "og-warn" }, m.problem)
              : m.local_only ? "Ready. The server says that it keeps requests local." : "Ready. You confirmed this server; it doesn't say itself whether it keeps requests local."),
          m.confirm && ce("button", { className: "ss-btn ss-btn-secondary og-model-confirm", disabled: !!busy || moved, onClick: () => save({ confirm: m.address }, "Confirmed") }, `Allow sending names to ${m.address}`),
          ce("label", { className: "og-field" }, ce("span", null, "Model"),
            ce("select", { className: "ss-search", value: m.model, disabled: !!busy || !m.address, onChange: e => save({ model: e.target.value }) },
              ce("option", { value: "" }, m.auto ? `Automatic (${m.auto})` : "Automatic"),
              [...new Set([...(m.model ? [m.model] : []), ...m.models])].map(x => ce("option", { key: x, value: x }, x))))),
        ce("div", { className: "og-actions" },
          ce("button", { className: "ss-btn ss-btn-secondary", onClick: onBack }, "Back"),
          ce("button", { className: "og-link", disabled: !!busy, title: "Removes its suggestions and the answers kept for a next run", onClick: () => run("Removing…", async () => { await op("organize_model_forget"); setNote("Removed"); onForgotten(); }) }, "Remove all its answers"),
          ce("span", { className: "ft-muted" }, busy || note)));
    }

    // Folders that may be one studio. Nothing is ticked; ticked folders become ordinary decisions for their scenes.
    function GroupsSheet({ groups, rows, options, onBack, onUse }) {
      const [on, setOn] = useState({});
      const open = new Set(rows.filter(r => r.status === "review" || isSingle(r)).map(r => r.id));
      const key = (g, f) => g + "|" + f.path;
      const picked = {};
      groups.forEach((g, i) => g.folders.forEach(f => { if (on[key(i, f)]) f.scenes.forEach(id => { if (open.has(id)) picked[id] = g; }); }));
      const n = Object.keys(picked).length;
      const around = g => (options[g.kind === "new_performer" ? "performer_parent" : "studio_parent"] || "");
      return ce("div", { className: "og-sheet og-groups" },
        ce("h3", null, groups.length ? "Folders that may be one studio" : "No similar folders"),
        groups.length > 0 && ce("p", { className: "og-reason" }, "Suggested by the local model. Tick the folders that belong together: their scenes then go to one folder, after Check and Move like everything else."),
        groups.map((g, i) => ce("div", { key: i, className: "og-merge" },
          ce("label", { className: "og-tick" }, ce("input", { type: "checkbox", checked: g.folders.every(f => on[key(i, f)]),
            onChange: e => setOn({ ...on, ...Object.fromEntries(g.folders.map(f => [key(i, f), e.target.checked])) }) }),
            ce("span", null, ce("strong", null, g.name), " ", ce("span", { className: "og-badge og-ai" }, "local model"), ce("small", null, ` ${kindText(g.kind)}, ${Math.round(g.confidence * 100)}%: ${g.reason}`))),
          g.folders.map(f => ce("label", { key: f.path, className: "og-tick og-sub" }, ce("input", { type: "checkbox", checked: !!on[key(i, f)], onChange: () => setOn({ ...on, [key(i, f)]: !on[key(i, f)] }) }),
            ce("span", null, ce("code", null, f.path), ` ${num(f.scenes.filter(id => open.has(id)).length, "scene")}`))))),
        ce("div", { className: "og-actions" },
          n > 0 && ce("button", { className: "ss-btn ss-btn-primary", onClick: () => onUse(Object.fromEntries(Object.entries(picked).map(([id, g]) =>
            [id, { [g.kind]: g.id, to: (around(g) ? around(g) + "/" : "") + g.name }]))) }, `Use for ${num(n, "scene")}`),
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
      const [create, setCreate] = useState(false);
      const [titles, setTitles] = useState(false);
      const [model, setModel] = useState(null);     // {enabled}; null until asked
      const [sheet, setSheet] = useState("");       // "model" | "groups"
      const [merges, setMerges] = useState([]);
      const [view, setView] = useState("move");
      const [by, setBy] = useState("from");
      const [who, setWho] = useState("all");        // all | model | rules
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

      async function loadPlan(keep) {
        const p = await fetchAssetJSON("organize_plan.json").catch(() => null);
        if (!alive.current || !p || !p.plan_id) return;
        const kept = store.load(p.plan_id), ids = new Set(p.rows.map(r => r.id));
        setPlan(p);
        setDecisions(Object.fromEntries(Object.entries(kept.decisions || {}).filter(([k]) => ids.has(k))));
        // What came to To move since the choices were kept, because the local model placed it, is chosen like the rest was.
        const going = p.rows.filter(r => r.status === "move"), known = kept.known && new Set(kept.known), go = new Set(going.map(r => r.id));
        setSelected(new Set(kept.selected ? [...kept.selected.filter(i => ids.has(i) && (go.has(i) || decided((kept.decisions || {})[i]))),
          ...going.filter(r => (known ? !known.has(r.id) : byModel(r)) && !(kept.decisions || {})[r.id]).map(r => r.id)] : going.map(r => r.id)));
        setView(v => keep ? v : p.rows.some(r => r.status === "move") ? "move" : p.rows.some(r => r.status === "review") ? "review" : "move");
      }

      useEffect(() => {
        alive.current = true;
        loadInfo(true).catch(e => setError(e.message));
        loadPlan();
        op("organize_model_groups").then(g => alive.current && setMerges(g.groups)).catch(() => {});
        // A task started before the window was closed may still be running.
        gqlQuery(`query { jobQueue { id status description } }`).then(d => {
          const j = (d.jobQueue || []).find(x => /Organize: /.test(x.description) && /RUNNING|READY|STOPPING/.test(x.status));
          if (j && alive.current) setTask({ job: j.id, name: "", run: "" });
        }).catch(() => {});
        return () => { alive.current = false; };
      }, []);

      useEffect(() => { if (plan) store.save(plan.plan_id, { decisions, selected: [...selected], known: plan.rows.filter(r => r.status === "move").map(r => r.id) }); }, [plan, decisions, selected]);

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
          else if (mine.status === "running" && /model|groups/.test(mine.task)) setError("The task was stopped. Start it again to go on; answers so far are kept.");
          else if (mine.status === "running") setError("The task was stopped. Resume sorts out the file it was working on and goes on with the rest.");
          else setMessage(mine.message);
          if (mine && (mine.task === "apply" || mine.task === "undo")) op("organize_results", { run: mine.run_id }).then(setResults).catch(() => {});
          if (mine && mine.task === "groups" && mine.status === "done") {
            const g = await op("organize_model_groups").catch(() => null);
            if (g) { setMerges(g.groups); if (g.groups.length) setSheet("groups"); }
          }
          if (mine && mine.task === "model") setView("review");
          if (mine && mine.task === "plan") setMerges([]);
          if (mine && mine.task === "undo" && mine.status === "done") setPlan(null); else await loadPlan(!!mine && /model|groups/.test(mine.task));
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
      const askModel = (name) => { const run = "m" + Date.now(); return begin(name, { run_id: run }, run); };
      const makePlan = () => { const run = "p" + Date.now(); return begin("Organize: Plan", { options: JSON.stringify(opts), run_id: run }, run); };

      const prepare = ids => guard("Checking names and space…", async () => {
        const list = [...(ids || selected)], dec = {};
        const byId = new Map(plan.rows.map(r => [r.id, r]));
        for (const id of list) {
          const d = decisions[id] || {}, row = byId.get(id), auto = !!row && !picked(d) && (byModel(row) || (isSingle(row) && !!row.basis_id) || (row.details || []).length > 0);
          if (!decisions[id] && !auto) continue;
          dec[id] = { ...d, assign: assign && (auto || !!(d.studio || d.performer)), create: create && !!(d.new_studio || d.new_performer), title: (titles && row && titleOf(row, d)) || "" };
        }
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
          if (decided(d) || (row && row.status === "move" && !(d && d.action))) sel.add(id); else sel.delete(id);
        }
        setDecisions(dec); setSelected(sel);
      }

      const rows = (plan && plan.rows) || [];
      const count = s => rows.filter(r => r.status === s).length;
      const groups = useMemo(() => {
        const q = search.trim().toLowerCase(), map = new Map();
        for (const r of rows) {
          if (r.status !== view || (who !== "all" && touched(r) !== (who === "model"))) continue;
          if (q && !(r.title + " " + r.files.map(f => f.old + " " + (f.new || "")).join(" ") + " " + r.reason + " " + ((r.model && r.model.say) || "")).toLowerCase().includes(q)) continue;
          const to = destOf(r, decisions[r.id]);
          const k = by === "from" ? dirname(r.files[0].old) : to ? `${plan.options.dest_root}/${to}` : "No destination yet";
          if (!map.has(k)) map.set(k, []);
          map.get(k).push(r);
        }
        return [...map.entries()].sort((a, b) => a[0].localeCompare(b[0], undefined, { numeric: true, sensitivity: "base" }));
      }, [plan, view, by, who, search, by === "to" ? decisions : null]);
      const selBytes = rows.reduce((s, r) => s + (selected.has(r.id) ? rowSize(r) : 0), 0);
      const runs = (info && info.runs) || [], last = runs[runs.length - 1];
      const undoable = [...runs].reverse().find(r => r.undoable), resumable = last && !last.finished && !last.undone ? last : null;
      const working = !!task || !!busy;
      const taken = Object.entries(decisions), hasNew = taken.some(([, d]) => d.new_studio || d.new_performer);
      const hasTitle = rows.some(r => (decisions[r.id] || byModel(r)) && titleOf(r, decisions[r.id]));
      const modelOn = !!(model || (info && info.model) || {}).enabled;

      const body = task
        ? ce("div", { className: "og-running" },
            ce("div", { className: "ss-applying-msg" }, ce(lib.IconSpinner), ` ${(status && status.message) || "Waiting for Stash to start the task…"}`),
            ce("div", { className: "ss-progress-track" }, ce("div", { className: "ss-progress-fill", style: { width: `${(status && status.progress) || 1}%` } })),
            status && status.total !== undefined && ce("div", { className: "ft-muted" }, `${status.done + status.failed + status.skipped} of ${status.total} scenes, ${status.failed} failed`
              + (status.bytes_total ? `, ${size(status.bytes_done)} of ${size(status.bytes_total)} copied` : "")),
            (!status || status.task !== "plan") && (/Apply|Undo|Local Model|Similar|^$/.test(task.name) || (status && status.task === "model")) && ce("button", { className: "ss-btn ss-btn-secondary og-stop", onClick: () => op("organize_cancel").catch(e => setError(e.message)) }, /Local Model|Similar/.test(task.name) || (status && /model|groups/.test(status.task)) ? "Stop" : "Stop after this file"),
            ce("p", { className: "ft-muted" }, "You can close this window; the task goes on in Stash."))
        : check ? ce(CheckSheet, { check, backup, onBack: () => setCheck(null),
            onFit: () => { const s = new Set(check.space.fitting); setSelected(s); prepare(s); },
            onApply: rules => begin("Organize: Apply", { run: check.run, rules: JSON.stringify(rules) }, check.run),
            onBackup: async () => { setBackup("busy"); try { await op("organize_backup"); setBackup("done"); } catch (e) { setBackup(""); setError("Backup failed: " + e.message); } } })
        : sheet === "model" ? ce(ModelSheet, { onBack: () => setSheet(""), onSaved: setModel, onForgotten: () => { setMerges([]); loadPlan(true); } })
        : sheet === "groups" && plan ? ce(GroupsSheet, { groups: merges, rows, options: plan.options, onBack: () => setSheet(""), onUse: d => { decide(d); setSheet(""); setView("review"); } })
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
            info && ce("div", { className: "og-model-entry" },
              ce("button", { className: "ss-btn ss-btn-secondary og-model-open", disabled: working, onClick: () => setSheet("model") }, modelOn ? "Local model…" : "Connect a local model…"),
              ce("span", { className: "ft-muted" }, modelOn ? (opts && opts.ask_model === false ? "On. Ask it under Needs review." : "On. Make plan asks it too.")
                : "Optional. It finds the studio or performers of scenes that the rules can't place.")),
            plan && ce(React.Fragment, null,
              ce("div", { className: "og-summary" },
                ce("span", null, ce("strong", null, num(plan.counts.in_place, "scene")), " already in place"),
                ce("span", null, "Top folders: ", ce("strong", null, plan.folders.before), " now, ", ce("strong", null, plan.folders.after_cleanup), " after moving and removing empty ones"),
                rows.some(r => byFolder(r) || isSingle(r)) && ce("span", { className: "og-fewer" }, `${num(rows.filter(r => byFolder(r) && r.status === "move").length, "scene")} grouped by folder name, ${num(rows.filter(r => isSingle(r) && r.status === "move").length, "single scene")} to ${plan.options.singles}`),
                ce("span", { className: "ft-muted" }, `Plan from ${new Date(plan.generated_at * 1000).toLocaleString()}`)),
              plan.model && ce("div", { className: `og-model-note ${plan.model.state === "error" ? "og-model-bad" : ""}` },
                ce("span", { className: "og-badge og-ai" }, "local model"), " ", plan.model.message, " ",
                plan.model.share !== "none" && ce("button", { className: "og-link og-only", onClick: () => {
                  setWho(who === "model" ? "all" : "model");
                  if (who !== "model" && !rows.some(r => r.status === view && touched(r))) setView((rows.find(touched) || { status: view }).status);
                } }, who === "model" ? "Show all" : "Show only its work")),
              plan.warnings.map((w, i) => ce("div", { key: i, className: "og-note og-warn" }, w)),
              ce(Drives, { space: plan.space }),
              ce("div", { className: "ss-toolbar" },
                ce("div", { className: "ss-filter-group" }, [["move", "To move"], ["review", "Needs review"], ["blocked", "Can't move"]].map(([k, l]) =>
                  ce("button", { key: k, className: `ss-filter-btn ${view === k ? "ss-filter-active" : ""}`, onClick: () => { setView(k); setShown(GROUPS); } }, `${l} (${count(k)})`))),
                ce("select", { className: "ss-search og-by", "aria-label": "Group by", value: by, onChange: e => setBy(e.target.value) },
                  ce("option", { value: "from" }, "By current folder"), ce("option", { value: "to" }, "By destination")),
                plan.model && plan.model.share !== "none" && ce("select", { className: "ss-search og-who", "aria-label": "Made by", value: who, onChange: e => setWho(e.target.value) },
                  ce("option", { value: "all" }, "By anyone"), ce("option", { value: "model" }, "Local model's work"), ce("option", { value: "rules" }, "Rules only")),
                ce("input", { className: "ss-search", type: "text", placeholder: "Search…", value: search, onChange: e => setSearch(e.target.value) })),
              view === "review" && modelOn && ce("div", { className: "og-model-bar" },
                count("review") > 0 && ce("button", { className: "ss-btn ss-btn-secondary", disabled: working, title: "Your local model server reads the folder and file names of these scenes. Changes nothing.",
                  onClick: () => askModel("Organize: Suggest With Local Model") }, "Ask the local model"),
                count("review") > 0 && ce("button", { className: "ss-btn ss-btn-secondary", disabled: working, title: "Looks for badly named folders that belong to one studio. Changes nothing.",
                  onClick: () => askModel("Organize: Find Similar Folders") }, "Find similar folders"),
                merges.length > 0 && ce("button", { className: "og-link", onClick: () => setSheet("groups") }, `${num(merges.length, "group")} of similar folders`)),
              ce("div", { className: "og-list" },
                groups.length === 0 && ce("div", { className: "ss-empty-list" }, rows.length ? "Nothing here." : "✓ Everything is in place."),
                groups.slice(0, shown).map(([name, list]) => ce(Group, { key: view + by + who + name, name, rows: list, root: plan.options.dest_root, decisions, selected, decide, startOpen: groups.length <= 8,
                  toggle: id => setSelected(s => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; }),
                  setMany: (ids, on) => setSelected(s => { const n = new Set(s); ids.forEach(i => (on ? n.add(i) : n.delete(i))); return n; }) })),
                groups.length > shown && ce("button", { className: "og-link og-showmore", onClick: () => setShown(shown + GROUPS) }, `Show more folders (${groups.length - shown} left)`))),
            plan && rows.length > 0 && ce("div", { className: "ss-action-bar" },
              ce("button", { className: "ss-btn ss-btn-primary og-check", disabled: working || !selected.size, onClick: () => prepare() },
                busy ? ce(lib.IconSpinner) : ce(lib.IconCheck), ` ${busy || `Check ${num(selected.size, "scene")} (${size(selBytes)})…`}`),
              ce("label", { className: "og-tick", title: "Off: the files move, the scenes themselves don't change." },
                ce("input", { type: "checkbox", checked: assign, onChange: () => setAssign(!assign) }), ce("span", null, "Also save studios and performers on the scenes: those you accepted and those the local model found")),
              hasNew && ce("label", { className: "og-tick og-create", title: "Off: the files go to a folder with that name; Stash gets no new studio or performer." },
                ce("input", { type: "checkbox", checked: create, onChange: () => setCreate(!create) }), ce("span", null, "Also create new studios and performers in Stash")),
              hasTitle && ce("label", { className: "og-tick og-titles", title: "Only for scenes without a title, from what the local model read." },
                ce("input", { type: "checkbox", checked: titles, onChange: () => setTitles(!titles) }), ce("span", null, "Also fill in blank titles"))));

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
