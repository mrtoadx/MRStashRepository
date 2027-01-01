(function () {
  "use strict";

  const PluginApi = window.PluginApi;
  const React = window.React || PluginApi.React;
  const ReactDOM = window.ReactDOM || PluginApi.ReactDOM;
  const { useState, useEffect, useRef, useCallback } = React;
  const ce = React.createElement;

  const LOG  = (...a) => console.log("[MRStashSanitize]",  ...a);
  const WARN = (...a) => console.warn("[MRStashSanitize]", ...a);

  LOG("Plugin loaded");

  // ── GraphQL ──────────────────────────────────────────────────────────────────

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
    await gqlQuery(
      `mutation RunPluginTask($plugin_id: ID!, $task_name: String!, $args: [PluginArgInput!]) {
        runPluginTask(plugin_id: $plugin_id, task_name: $task_name, args: $args)
      }`,
      { plugin_id: PLUGIN_ID, task_name: taskName, args: args || [] }
    );
  }

  async function createTag(name) {
    const data = await gqlQuery(`
      mutation TagCreate($input: TagCreateInput!) {
        tagCreate(input: $input) { id name }
      }
    `, { input: { name } });
    return data.tagCreate;
  }

  // ── Asset polling ─────────────────────────────────────────────────────────────

  async function fetchAssetJSON(filename) {
    const res = await fetch(`/plugin/MRStashSanitize/assets/${filename}?t=${Date.now()}`);
    if (!res.ok) return null;
    return res.json();
  }

  function pollUntilDone(filename, onUpdate, onDone, onError, intervalMs, maxMs) {
    const start = Date.now();
    const limit = maxMs || 300_000;
    const iv = setInterval(async () => {
      if (Date.now() - start > limit) {
        clearInterval(iv);
        onError("Timed out waiting for task.");
        return;
      }
      try {
        const data = await fetchAssetJSON(filename);
        if (!data) return;
        onUpdate(data);
        if (data.status === "done" || data.status === "error") {
          clearInterval(iv);
          if (data.status === "done") onDone(data);
          else onError(data.message || "Task failed.");
        }
      } catch (_) {}
    }, intervalMs || 600);
    return () => clearInterval(iv);
  }

  // ── Helpers ───────────────────────────────────────────────────────────────────

  function basename(p) { return p.split(/[\\/]/).pop(); }
  function dirname(p)  { const parts = p.split(/[\\/]/); parts.pop(); return parts.join("/"); }

  function isUnder(path, folder) {
    const f = folder.replace(/[\\/]+$/, "");
    return path === folder || path === f || (path.startsWith(f) && /[\\/]/.test(path.charAt(f.length)));
  }

  // The most specific library folder containing path, or null.
  function libraryRootOf(path, roots) {
    const hits = roots.map(r => r.replace(/[\\/]+$/, "")).filter(r => isUnder(path, r));
    return hits.length ? hits.reduce((a, b) => (b.length > a.length ? b : a)) : null;
  }

  // Same rule as studio_dest_dir in MRStashSanitize.py: the studio folder next to the
  // file's folder, but never outside the library folder the file is in.
  function studioDestDir(fileDir, studioFolder, root) {
    if (root === null) return fileDir;
    const grandparent = dirname(fileDir);
    return (isUnder(grandparent, root) ? grandparent : root) + "/" + studioFolder;
  }

  function fileExt(path) {
    const b = basename(path);
    return b.lastIndexOf(".") > 0 ? b.slice(b.lastIndexOf(".")) : "";
  }

  function stripFileExt(title, path) {
    const ext = fileExt(path);
    return ext && title.toLowerCase().endsWith(ext.toLowerCase()) ? title.slice(0, -ext.length).trimEnd() : title;
  }

  function titleToStem(title) {
    return title
      .replace(/[/\\:*?"<>|]/g, "")
      .replace(/\s+/g, " ")
      .trim();
  }

  // The title to write, or null to leave it alone (new_title_for in MRStashSanitize.py).
  function newTitleFor(item, currentTitle, newStem, fillBlank) {
    const current = currentTitle || "";
    if (!current) return fillBlank ? (stripFileExt(newStem, item.original_path) || null) : null;
    if (item.rename_source === "metadata") return null;
    if (current !== (item.title !== undefined ? item.title : item.scene_title)) return null;
    let t = current.replace(/\[[^\[\]]*\]/g, " ");
    const toks = [...(item.matched_tokens || []), ...(item.stripped_unmatched ? item.unmatched_tokens || [] : [])];
    for (const tok of toks) t = t.replace(new RegExp(tok.raw.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "gi"), "");
    t = stripFileExt(t.replace(/\s+/g, " ").trim().replace(/^[_\-#\s]+|[_\-#\s]+$/g, ""), item.original_path);
    return t && t !== current ? t : null;
  }

  // ── dir_class helpers ─────────────────────────────────────────────────────────

  const DIR_CLASS_LABELS = {
    ok:           null,
    wrong_studio: { label: "Wrong Studio Folder", color: "#9575cd" },
    self_titled:  { label: "Self-Titled Folder",  color: "#ff8a65" },
    shallow:      { label: "Shallow / Root Dir",  color: "#ff7043" },
  };

  function DirClassBadge({ dirClass }) {
    const info = DIR_CLASS_LABELS[dirClass];
    if (!info) return null;
    return ce("span", {
      className: "ss-dir-class-badge",
      style: { borderColor: info.color + "55", color: info.color, background: info.color + "12" },
      title: `Directory issue: ${info.label}`,
    }, info.label);
  }

  // ── Icons ─────────────────────────────────────────────────────────────────────

  const IconScan  = () => ce("svg",{xmlns:"http://www.w3.org/2000/svg",viewBox:"0 0 24 24",width:16,height:16,fill:"none",stroke:"currentColor",strokeWidth:2,strokeLinecap:"round",strokeLinejoin:"round"},ce("circle",{cx:11,cy:11,r:8}),ce("line",{x1:21,y1:21,x2:16.65,y2:16.65}));
  const IconCheck = () => ce("svg",{xmlns:"http://www.w3.org/2000/svg",viewBox:"0 0 24 24",width:14,height:14,fill:"none",stroke:"currentColor",strokeWidth:2.5,strokeLinecap:"round",strokeLinejoin:"round"},ce("polyline",{points:"20 6 9 17 4 12"}));
  const IconX     = () => ce("svg",{xmlns:"http://www.w3.org/2000/svg",viewBox:"0 0 24 24",width:14,height:14,fill:"none",stroke:"currentColor",strokeWidth:2.5,strokeLinecap:"round",strokeLinejoin:"round"},ce("line",{x1:18,y1:6,x2:6,y2:18}),ce("line",{x1:6,y1:6,x2:18,y2:18}));
  const IconTag   = () => ce("svg",{xmlns:"http://www.w3.org/2000/svg",viewBox:"0 0 24 24",width:12,height:12,fill:"none",stroke:"currentColor",strokeWidth:2,strokeLinecap:"round",strokeLinejoin:"round"},ce("path",{d:"M20.59 13.41l-7.17 7.17a2 2 0 0 1-2.83 0L2 12V2h10l8.59 8.59a2 2 0 0 1 0 2.82z"}),ce("line",{x1:7,y1:7,x2:"7.01",y2:7}));
  const IconPlay  = () => ce("svg",{xmlns:"http://www.w3.org/2000/svg",viewBox:"0 0 24 24",width:14,height:14,fill:"none",stroke:"currentColor",strokeWidth:2,strokeLinecap:"round",strokeLinejoin:"round"},ce("polygon",{points:"5 3 19 12 5 21 5 3"}));
  const IconEdit  = () => ce("svg",{xmlns:"http://www.w3.org/2000/svg",viewBox:"0 0 24 24",width:13,height:13,fill:"none",stroke:"currentColor",strokeWidth:2,strokeLinecap:"round",strokeLinejoin:"round"},ce("path",{d:"M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"}),ce("path",{d:"M18.5 2.5a2.121 2.121 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z"}));
  const IconPlus  = () => ce("svg",{xmlns:"http://www.w3.org/2000/svg",viewBox:"0 0 24 24",width:11,height:11,fill:"none",stroke:"currentColor",strokeWidth:2.5,strokeLinecap:"round",strokeLinejoin:"round"},ce("line",{x1:12,y1:5,x2:12,y2:19}),ce("line",{x1:5,y1:12,x2:19,y2:12}));
  const IconSpinner = () => ce("div", { className: "ss-spinner" });

  const IconTitleFile = () => ce("svg",{xmlns:"http://www.w3.org/2000/svg",viewBox:"0 0 24 24",width:12,height:12,fill:"none",stroke:"currentColor",strokeWidth:2,strokeLinecap:"round",strokeLinejoin:"round"},
    ce("path",{d:"M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"}),
    ce("polyline",{points:"14 2 14 8 20 8"}),
    ce("line",{x1:9,y1:15,x2:15,y2:15})
  );

  const IconFolder = () => ce("svg",{xmlns:"http://www.w3.org/2000/svg",viewBox:"0 0 24 24",width:12,height:12,fill:"none",stroke:"currentColor",strokeWidth:2,strokeLinecap:"round",strokeLinejoin:"round"},
    ce("path",{d:"M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"})
  );

  const IconWarning = () => ce("svg",{xmlns:"http://www.w3.org/2000/svg",viewBox:"0 0 24 24",width:12,height:12,fill:"none",stroke:"currentColor",strokeWidth:2,strokeLinecap:"round",strokeLinejoin:"round"},
    ce("path",{d:"M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"}),
    ce("line",{x1:12,y1:9,x2:12,y2:13}),
    ce("line",{x1:12,y1:17,x2:"12.01",y2:17})
  );

  // ── Tag chip ──────────────────────────────────────────────────────────────────

  function TagChip({ name, isNew, isMissingStudio }) {
    if (isMissingStudio) {
      return ce("span", {
        className: "ss-tag-chip ss-tag-missing-studio",
        title: "This scene has no studio assigned — MissingStudio tag will be added so you can find and fix it later",
      }, ce(IconWarning), " MissingStudio");
    }
    return ce("span", {
      className: `ss-tag-chip ${isNew ? "ss-tag-new" : "ss-tag-existing"}`,
      title: isNew ? "Will be added" : "Already on scene",
    },
      ce(IconTag), " ", name
    );
  }

  // ── Junk chip ─────────────────────────────────────────────────────────────────

  function JunkChip({ raw, phrase, onPromote, promoting }) {
    return ce("span", {
      className: `ss-tag-chip ss-tag-junk ${promoting ? "ss-tag-junk-promoting" : ""}`,
      title: promoting
        ? "Creating tag…"
        : `Sigil token with no matching tag — click + to create "${phrase}" as a Stash tag`,
    },
      ce("svg",{xmlns:"http://www.w3.org/2000/svg",viewBox:"0 0 24 24",width:11,height:11,fill:"none",stroke:"currentColor",strokeWidth:2.5,strokeLinecap:"round",strokeLinejoin:"round"},
        ce("polyline",{points:"3 6 5 6 21 6"}),
        ce("path",{d:"M19 6l-1 14H6L5 6"}),
        ce("path",{d:"M10 11v6M14 11v6"}),
        ce("path",{d:"M9 6V4h6v2"})
      ),
      " ", raw,
      " ",
      ce("button", {
        className: "ss-junk-promote-btn",
        title: `Create "${phrase}" tag and add to scene`,
        disabled: promoting,
        onClick: e => { e.stopPropagation(); onPromote(raw, phrase); },
      },
        promoting
          ? ce("div", { className: "ss-spinner ss-spinner-xs" })
          : ce(IconPlus)
      )
    );
  }

  // ── Inline filename editor ────────────────────────────────────────────────────

  function FilenameEditor({ item, overrideStem, onChangeStem }) {
    const origBase = basename(item.original_path);
    const ext      = origBase.includes(".") ? origBase.slice(origBase.lastIndexOf(".")) : "";
    const displayStem = overrideStem !== undefined ? overrideStem : item.new_stem;

    function handleUseTitle() {
      const stem = titleToStem(stripFileExt(item.scene_title || "", item.original_path));
      if (stem) onChangeStem(stem);
    }

    return ce("div", { className: "ss-filename-change" },
      ce("div", { className: "ss-filename-row" },
        ce("span", { className: "ss-fname-label" }, "FROM"),
        ce("code", { className: "ss-fname ss-fname-old" }, origBase)
      ),
      ce("div", { className: "ss-filename-row" },
        ce("span", { className: "ss-fname-label" }, "TO"),
        ce("div", { className: "ss-fname-edit-wrap" },
          ce("input", {
            className: "ss-fname-input",
            type: "text",
            value: displayStem,
            onChange: e => onChangeStem(e.target.value),
            spellCheck: false,
          }),
          ce("code", { className: "ss-fname-ext" }, ext)
        ),
        item.scene_title && ce("button", {
          className: "ss-title-file-btn",
          title: `Use scene title as filename: "${item.scene_title}"`,
          onClick: handleUseTitle,
        },
          ce(IconTitleFile), " Use Title"
        )
      )
    );
  }

  // ── Studio folder badge ───────────────────────────────────────────────────────

  function StudioFolderBadge({ studioFolder, enabled, onToggle, currentPath, dirClass }) {
    const currentParent = basename(dirname(currentPath));
    const alreadyThere  = currentParent === studioFolder;

    if (alreadyThere) {
      return ce("div", { className: "ss-studio-badge ss-studio-badge-ok" },
        ce(IconFolder), " Already in studio folder: ", ce("code", null, studioFolder)
      );
    }

    // Pick a contextual reason label
    let reasonLabel = "Move to studio folder";
    if (dirClass === "self_titled") reasonLabel = "Self-titled folder → move to studio";
    else if (dirClass === "shallow") reasonLabel = "Shallow root dir → move to studio";

    return ce("div", { className: `ss-studio-badge ${enabled ? "ss-studio-badge-on" : "ss-studio-badge-off"}` },
      ce("button", {
        className: `ss-studio-toggle ${enabled ? "ss-studio-toggle-on" : ""}`,
        onClick: onToggle,
        title: enabled ? "Disable studio folder move" : "Enable studio folder move",
      },
        enabled ? ce(IconCheck) : ce(IconFolder)
      ),
      ce("span", null,
        ce(IconFolder), ` ${reasonLabel}: `,
        ce("code", null, studioFolder),
        ce("span", { className: "ss-studio-from" },
          ` (currently in: ${currentParent})`
        )
      )
    );
  }

  // ── No-studio dir badge (shown when dir is bad but no studio is assigned) ─────

  function NoStudioDirBadge({ dirClass, currentPath }) {
    const currentParent = basename(dirname(currentPath));
    const msgs = {
      self_titled: `This file is in a self-titled folder (${currentParent}/) — assign a studio to enable automatic relocation.`,
      shallow:     `This file is in a shallow/root directory — assign a studio to enable automatic relocation.`,
    };
    const msg = msgs[dirClass];
    if (!msg) return null;
    return ce("div", { className: "ss-no-studio-dir-badge" },
      ce(IconWarning), " ", msg
    );
  }

  // ── Single scene row ──────────────────────────────────────────────────────────

  function SceneRow({ item, selected, onToggle, onApplyOne, overrideStem, onChangeStem, studioEnabled, onToggleStudio, error }) {
    const [applying, setApplying]         = useState(false);
    const [applyDone, setApplyDone]       = useState(false);
    const [applyErr, setApplyErr]         = useState("");
    const [junkTokens, setJunkTokens]     = useState(item.unmatched_tokens || []);
    const [promotedTags, setPromotedTags] = useState([]);
    const [promoting, setPromoting]       = useState(null);

    const newTags      = item.tags_to_add || [];
    const existingTags = item.tags_already_on_scene || [];
    const strippedJunk = item.stripped_unmatched;
    const studioFolder = item.studio_folder || null;
    const dirClass     = item.dir_class || "ok";
    const needsDirFix  = item.needs_dir_fix;
    const needsMissingStudio = item.needs_missing_studio;

    async function handlePromote(raw, phrase) {
      setPromoting(raw);
      try {
        const tag = await createTag(phrase);
        setJunkTokens(prev => prev.filter(t => t.raw !== raw));
        setPromotedTags(prev => [...prev, { tag_id: tag.id, tag_name: tag.name }]);
        onApplyOne && onApplyOne(item.scene_id, "add_tag", { tag_id: tag.id, tag_name: tag.name });
      } catch (e) {
        WARN("Promote failed:", e);
      } finally {
        setPromoting(null);
      }
    }

    async function handleApplyThis() {
      setApplying(true);
      setApplyErr("");
      try {
        await onApplyOne(item.scene_id, "apply", { overrideStem, studioEnabled });
        setApplyDone(true);
      } catch (e) {
        setApplyErr(e.message || "Apply failed");
      } finally {
        setApplying(false);
      }
    }

    if (applyDone) {
      return ce("div", { className: "ss-row ss-row-done" },
        ce("div", { className: "ss-row-done-msg" },
          ce(IconCheck), " Applied — ", ce("code", null, basename(item.original_path))
        )
      );
    }

    // Determine row accent class
    let rowAccent = "";
    if (needsMissingStudio) rowAccent = "ss-row-missing-studio";
    else if (needsDirFix && !studioFolder) rowAccent = "ss-row-dir-warn";

    return ce("div", { className: `ss-row ${selected ? "ss-row-selected" : ""} ${rowAccent}` },
      // Checkbox
      ce("div", { className: "ss-row-check", onClick: onToggle },
        ce("div", { className: `ss-checkbox ${selected ? "ss-checkbox-on" : ""}` },
          selected ? ce(IconCheck) : null
        )
      ),

      // Body
      ce("div", { className: "ss-row-body" },
        // Title + dir-class badge
        ce("div", { className: "ss-scene-title" },
          ce("span", { className: "ss-scene-id" }, `#${item.scene_id}`),
          " ",
          item.scene_title,
          " ",
          dirClass !== "ok" && ce(DirClassBadge, { dirClass })
        ),

        item.filename_changes
          ? ce(FilenameEditor, { item, overrideStem, onChangeStem })
          : ce("div", { className: "ss-no-rename" }, "Filename unchanged — directory/tag changes only"),

        // Studio folder move row
        studioFolder
          ? ce(StudioFolderBadge, {
              studioFolder,
              enabled: studioEnabled,
              onToggle: onToggleStudio,
              currentPath: item.original_path,
              dirClass,
            })
          : needsDirFix && ce(NoStudioDirBadge, { dirClass, currentPath: item.original_path }),

        // Tags
        (newTags.length > 0 || existingTags.length > 0 || junkTokens.length > 0
          || promotedTags.length > 0 || needsMissingStudio) &&
          ce("div", { className: "ss-tags-row" },
            needsMissingStudio && ce(TagChip, { isMissingStudio: true }),
            newTags.map(t => ce(TagChip, { key: t.tag_id, name: t.tag_name, isNew: true })),
            promotedTags.map(t => ce(TagChip, { key: t.tag_id, name: t.tag_name, isNew: true })),
            existingTags.map(t => ce(TagChip, { key: t.tag_id, name: t.tag_name, isNew: false })),
            strippedJunk && junkTokens.map(t =>
              ce(JunkChip, {
                key: t.raw,
                raw: t.raw,
                phrase: t.phrase,
                onPromote: handlePromote,
                promoting: promoting === t.raw,
              })
            )
          ),

        (applyErr || error) && ce("div", { className: "ss-row-err" }, "Not applied: " + (applyErr || error))
      ),

      // Per-row actions
      ce("div", { className: "ss-row-actions" },
        ce("button", {
          className: "ss-icon-btn ss-icon-btn-apply",
          title: "Apply this scene only",
          disabled: applying,
          onClick: handleApplyThis,
        },
          applying ? ce(IconSpinner) : ce(IconPlay)
        ),
        ce("button", {
          className: `ss-icon-btn ${selected ? "ss-icon-btn-active" : ""}`,
          onClick: onToggle,
          title: selected ? "Deselect" : "Select for bulk apply",
        }, selected ? ce(IconX) : ce(IconCheck))
      )
    );
  }

  // ── Main Modal ────────────────────────────────────────────────────────────────

  function SanitizeModal({ onClose, hidden, viewTabs }) {
    const [phase, setPhase]               = useState("idle");
    const [scanStatus, setScanStatus]     = useState(null);
    const [report, setReport]             = useState(null);
    const [stemOverrides, setStemOverrides] = useState({});
    const [extraTags, setExtraTags]       = useState({});
    const [selected, setSelected]         = useState(new Set());
    const [studioEnabled, setStudioEnabled] = useState({});
    const [applyMsg, setApplyMsg]         = useState("");
    const [errorMsg, setErrorMsg]         = useState("");
    const [filter, setFilter]             = useState("all");
    const [search, setSearch]             = useState("");
    const [appliedIds, setAppliedIds]     = useState(new Set());
    const [rowErrors, setRowErrors]       = useState({});
    const [fillBlank, setFillBlank]       = useState(false);
    const cancelRef = useRef(null);
    // Set once the user starts a scan, so a slow initial report load can't
    // overwrite the scan in progress (or a newer report) with stale data.
    const scanStartedRef = useRef(false);
    // Where the current mouse press began; a click only closes the modal if
    // the press also began on the backdrop. Otherwise dragging a text
    // selection out of an input onto the backdrop would close the modal and
    // throw away every edit and selection.
    const pressOnBackdropRef = useRef(false);

    useEffect(() => {
      document.body.style.overflow = "hidden";
      loadPluginConfig().then(cfg => setFillBlank(/^(true|1|yes|on)$/i.test(String(cfg.fill_blank_titles)))).catch(() => {});
      fetchAssetJSON("sanitize_report.json").then(data => {
        if (scanStartedRef.current) return;
        if (data && data.status === "done" && data.pending && data.pending.length > 0) {
          setReport(data);
          setSelected(new Set(data.pending.map(p => p.scene_id)));
          initStudioEnabled(data.pending);
          setPhase("review");
        }
      }).catch(() => {});
      return () => {
        document.body.style.overflow = "";
        if (cancelRef.current) cancelRef.current();
      };
    }, []);

    function initStudioEnabled(pending) {
      const map = {};
      for (const p of pending) {
        if (p.studio_folder) {
          const currentParent = basename(dirname(p.original_path));
          map[p.scene_id] = currentParent !== p.studio_folder;
        }
      }
      setStudioEnabled(map);
    }

    // ── Scan ──────────────────────────────────────────────────────────────────

    async function handleScan() {
      if (cancelRef.current) cancelRef.current();
      scanStartedRef.current = true;
      setPhase("scanning");
      setScanStatus({ status: "running", message: "Starting scan…", progress: 0 });
      setReport(null);
      setSelected(new Set());
      setStemOverrides({});
      setExtraTags({});
      setStudioEnabled({});
      setAppliedIds(new Set());
      setRowErrors({});
      setErrorMsg("");
      setApplyMsg("");

      try {
        await runPluginTask("Scan for Dirty Filenames", []);
      } catch (e) {
        setPhase("error");
        setErrorMsg("Failed to start scan: " + e.message);
        return;
      }

      cancelRef.current = pollUntilDone(
        "sanitize_status.json",
        (data) => setScanStatus(data),
        async (_data) => {
          const r = await fetchAssetJSON("sanitize_report.json");
          if (r) {
            setReport(r);
            setSelected(new Set(r.pending.map(p => p.scene_id)));
            initStudioEnabled(r.pending);
          }
          setPhase("review");
        },
        (err) => { setPhase("error"); setErrorMsg(err); },
        600, 300_000
      );
    }

    // ── Per-row callback ──────────────────────────────────────────────────────

    async function handleRowAction(sceneId, mode, payload) {
      if (mode === "add_tag") {
        setExtraTags(prev => ({
          ...prev,
          [sceneId]: [...(prev[sceneId] || []), payload.tag_id],
        }));
        return;
      }

      if (mode === "apply") {
        const item = (report.pending || []).find(p => p.scene_id === sceneId);
        if (!item) return;

        await applySingleScene(item, payload.overrideStem, payload.studioEnabled, await libraryRoots());
        setAppliedIds(prev => new Set([...prev, sceneId]));
        setReport(prev => ({
          ...prev,
          pending: (prev.pending || []).filter(p => p.scene_id !== sceneId),
        }));
        setSelected(prev => { const n = new Set(prev); n.delete(sceneId); return n; });
      }
    }

    async function libraryRoots() {
      const d = await gqlQuery(`query { configuration { general { stashes { path } } } }`);
      return d.configuration.general.stashes.map(x => x.path);
    }

    // Applies one row. Throws, before title and tags are touched, if the file didn't move.
    async function applySingleScene(item, overrideStem, useStudio, roots) {
      const stem = overrideStem !== undefined ? overrideStem.trim() : item.new_stem;
      if (!stem || /[\\/]/.test(stem) || stem === "." || stem === "..") throw new Error("That file name can't be used.");
      const origDir = dirname(item.original_path);
      const destDir = useStudio && item.studio_folder && (item.dir_class || "ok") !== "ok"
        ? studioDestDir(origDir, item.studio_folder, libraryRootOf(item.original_path, roots))
        : origDir;
      const newPath = destDir + "/" + stem + fileExt(item.original_path);

      // What the scene looks like now, not at the time of the scan.
      const scene = (await gqlQuery(
        `query S($id: ID) { findScene(id: $id) { title studio { id } files { id path } } }`, { id: item.scene_id })).findScene;
      if (!scene) throw new Error("The scene is gone from Stash.");
      const file = scene.files.find(f => f.id === item.file_id);
      if (!file || file.path !== newPath) {       // equal: an earlier try moved it, only title and tags are left
        if (!file || file.path !== item.original_path) throw new Error("The file was moved or replaced since the scan. Scan again.");
        const d = await gqlQuery(`
          mutation MoveFiles($input: MoveFilesInput!) {
            moveFiles(input: $input)
          }
        `, { input: { ids: [item.file_id], destination_folder: destDir, destination_basename: basename(newPath) } });
        if (!d.moveFiles) throw new Error("Stash didn't move the file.");
      }

      const title = newTitleFor(item, scene.title, stem, fillBlank);
      if (title) {
        await gqlQuery(`
          mutation SceneUpdate($input: SceneUpdateInput!) {
            sceneUpdate(input: $input) { id }
          }
        `, { input: { id: item.scene_id, title } });
      }
      // Added to the scene's tags, so tags given since the scan stay.
      const tagIds = (item.tags_to_add || []).map(t => t.tag_id).concat(extraTags[item.scene_id] || []);
      if (item.needs_missing_studio && item.missing_studio_tag_id && !scene.studio) tagIds.push(item.missing_studio_tag_id);
      if (tagIds.length) await bulkSetTags(KINDS[0], [item.scene_id], [...new Set(tagIds)], "ADD");
    }

    // ── Bulk apply ────────────────────────────────────────────────────────────

    async function handleApply() {
      if (!report || selected.size === 0) return;
      setPhase("applying");
      setApplyMsg("Applying changes…");
      setErrorMsg("");

      const toApply = (report.pending || []).filter(p => selected.has(p.scene_id));
      const done = new Set(), errors = {};
      let roots;
      try { roots = await libraryRoots(); }
      catch (e) { setPhase("review"); setApplyMsg(""); setErrorMsg("Couldn't read the library folders: " + e.message); return; }

      for (const item of toApply) {
        try {
          await applySingleScene(item, stemOverrides[item.scene_id], studioEnabled[item.scene_id], roots);
          done.add(item.scene_id);
        } catch (e) {
          WARN("Apply error for scene", item.scene_id, e);
          errors[item.scene_id] = e.message || "Apply failed";
        }
      }

      const failed = Object.keys(errors).length;
      setRowErrors(errors);
      setReport(prev => ({ ...prev, pending: (prev.pending || []).filter(p => !done.has(p.scene_id)) }));
      setSelected(new Set(Object.keys(errors)));
      setApplyMsg(`Applied ${done.size} change${done.size !== 1 ? "s" : ""}.`);
      if (failed) setErrorMsg(`${failed} ${failed !== 1 ? "scenes weren't" : "scene wasn't"} changed and ${failed !== 1 ? "stay" : "stays"} in the list with the reason.`);
      setPhase("review");
    }

    // ── Selection helpers ─────────────────────────────────────────────────────

    function toggleAll(val) {
      if (!report) return;
      setSelected(val ? new Set(filtered.map(p => p.scene_id)) : new Set());
    }

    function toggleOne(id) {
      setSelected(prev => {
        const next = new Set(prev);
        next.has(id) ? next.delete(id) : next.add(id);
        return next;
      });
    }

    function toggleStudio(id) {
      setStudioEnabled(prev => ({ ...prev, [id]: !prev[id] }));
    }

    // ── Derived data ──────────────────────────────────────────────────────────

    const pending  = (report && report.pending) || [];

    // A scene qualifies for "Tags Only" when it has tags PARSED FROM THE
    // FILENAME (bracket [TagA, TagB] or sigil _Tag/#Tag) to add, and no
    // filename change. MissingStudio is deliberately excluded here — it's not a
    // parsed tag and has its own "No Studio" tab.
    const hasParsedTags = p => p.tags_to_add && p.tags_to_add.length > 0;

    // Compute summary counts for filter tabs
    const filenameCount     = pending.filter(p => p.filename_changes).length;
    const tagsOnlyCount     = pending.filter(p => !p.filename_changes && hasParsedTags(p)).length;
    const studioCount       = pending.filter(p => p.studio_folder && p.dir_class !== "ok").length;
    const dirIssueCount     = pending.filter(p => p.needs_dir_fix).length;
    const missingStudioCount = pending.filter(p => p.needs_missing_studio).length;

    const filtered = pending.filter(p => {
      if (filter === "filename"  && !p.filename_changes)  return false;
      if (filter === "tagsonly"  && (p.filename_changes || !hasParsedTags(p))) return false;
      if (filter === "studio"    && (!p.studio_folder || p.dir_class === "ok")) return false;
      if (filter === "dirissue"  && !p.needs_dir_fix)     return false;
      if (filter === "nostudio"  && !p.needs_missing_studio) return false;
      if (search) {
        const q = search.toLowerCase();
        if (!(p.scene_title + p.original_path).toLowerCase().includes(q)) return false;
      }
      return true;
    });

    const allFilteredSelected = filtered.length > 0 && filtered.every(p => selected.has(p.scene_id));

    // ── Filter tab definitions ────────────────────────────────────────────────
    const filterTabs = [
      { key: "all",       label: "All" },
      { key: "filename",  label: `Rename (${filenameCount})` },
      { key: "tagsonly",  label: `Tags Only (${tagsOnlyCount})` },
      { key: "studio",    label: `Studio Move (${studioCount})` },
      { key: "dirissue",  label: `Dir Issues (${dirIssueCount})` },
      { key: "nostudio",  label: `No Studio (${missingStudioCount})` },
    ].filter(t => {
      // Hide zero-count contextual tabs to keep UI tidy
      if (t.key === "tagsonly" && tagsOnlyCount === 0)      return false;
      if (t.key === "studio"   && studioCount === 0)        return false;
      if (t.key === "dirissue" && dirIssueCount === 0)      return false;
      if (t.key === "nostudio" && missingStudioCount === 0) return false;
      return true;
    });

    // ── Render ────────────────────────────────────────────────────────────────

    return ce("div", {
      className: "ss-overlay",
      style: hidden ? { display: "none" } : undefined,
      onMouseDown: e => { pressOnBackdropRef.current = e.target === e.currentTarget; },
      onClick: e => {
        const pressOnBackdrop = pressOnBackdropRef.current;
        pressOnBackdropRef.current = false;
        if (pressOnBackdrop && e.target === e.currentTarget) onClose();
      },
    },
      ce("div", { className: "ss-modal" },

        // Header
        ce("div", { className: "ss-modal-header" },
          ce("div", { className: "ss-header-left" },
            viewTabs,
            ce("h2", null, "Filename Sanitizer"),
            ce("p", { className: "ss-subtitle" },
              "Detect tag-like tokens, fix filenames, move scenes to studio folders, and tag scenes missing studio assignments."
            )
          ),
          ce("button", { className: "ss-close-btn", onClick: onClose }, ce(IconX))
        ),

        // Scan bar
        ce("div", { className: "ss-scan-bar" },
          ce("button", {
            className: "ss-btn ss-btn-primary",
            onClick: handleScan,
            disabled: phase === "scanning" || phase === "applying",
          }, ce(IconScan), " ", phase === "scanning" ? "Scanning…" : "Scan Library"),

          scanStatus && phase === "scanning" && ce("div", { className: "ss-scan-progress" },
            ce("div", { className: "ss-progress-track" },
              ce("div", { className: "ss-progress-fill", style: { width: (scanStatus.progress || 2) + "%" } })
            ),
            ce("span", { className: "ss-scan-msg" }, scanStatus.message)
          ),

          report && phase !== "scanning" && ce("div", { className: "ss-scan-summary" },
            ce("span", { className: "ss-stat" },
              ce("strong", null, pending.length), " scenes to sanitize"
            ),
            report.total_scanned && ce("span", { className: "ss-stat-muted" },
              ` of ${report.total_scanned} scanned`
            ),
            studioCount > 0 && ce("span", { className: "ss-stat-studio" },
              ce(IconFolder), ` ${studioCount} studio moves`
            ),
            dirIssueCount > 0 && ce("span", { className: "ss-stat-dirissue" },
              ce(IconWarning), ` ${dirIssueCount} dir issues`
            ),
            missingStudioCount > 0 && ce("span", { className: "ss-stat-nostudio" },
              ce(IconWarning), ` ${missingStudioCount} missing studio`
            )
          )
        ),

        errorMsg && ce("div", { className: "ss-error-bar" }, errorMsg),
        phase === "review" && applyMsg && ce("div", { className: "ss-success-bar" }, applyMsg),

        // Review table
        (phase === "review" || phase === "applying" || phase === "done") && pending.length > 0 && ce("div", { className: "ss-review-section" },

          // Toolbar
          ce("div", { className: "ss-toolbar" },
            ce("label", { className: "ss-select-all" },
              ce("div", {
                className: `ss-checkbox ${allFilteredSelected ? "ss-checkbox-on" : ""}`,
                onClick: () => toggleAll(!allFilteredSelected),
              }, allFilteredSelected ? ce(IconCheck) : null),
              ce("span", null, `${selected.size} selected`)
            ),

            ce("div", { className: "ss-filter-group" },
              filterTabs.map(f =>
                ce("button", {
                  key: f.key,
                  className: `ss-filter-btn ${filter === f.key ? "ss-filter-active" : ""}`,
                  onClick: () => setFilter(f.key),
                }, f.label)
              )
            ),

            ce("input", {
              className: "ss-search",
              type: "text",
              placeholder: "Search…",
              value: search,
              onChange: e => setSearch(e.target.value),
            })
          ),

          // List
          ce("div", { className: "ss-list" },
            filtered.length === 0
              ? ce("div", { className: "ss-empty-list" }, "No scenes match the current filter.")
              : filtered.map(item =>
                  ce(SceneRow, {
                    key: item.scene_id,
                    item,
                    selected: selected.has(item.scene_id),
                    onToggle: () => toggleOne(item.scene_id),
                    onApplyOne: handleRowAction,
                    overrideStem: stemOverrides[item.scene_id],
                    onChangeStem: val => setStemOverrides(prev => ({ ...prev, [item.scene_id]: val })),
                    studioEnabled: studioEnabled[item.scene_id] || false,
                    onToggleStudio: () => toggleStudio(item.scene_id),
                    error: rowErrors[item.scene_id] || item.last_error,
                  })
                )
          )
        ),

        pending.length === 0 && (phase === "review" || phase === "done") && ce("div", { className: "ss-empty-state" },
          "✓ No scenes need sanitization."
        ),

        // Action bar
        (phase === "review" || phase === "applying" || phase === "done") && pending.length > 0 &&
          ce("div", { className: "ss-action-bar" },
            phase === "applying"
              ? ce("div", { className: "ss-applying-msg" },
                  ce(IconSpinner),
                  applyMsg || "Applying changes…"
                )
              : ce("button", {
                  className: "ss-btn ss-btn-primary",
                  onClick: handleApply,
                  disabled: selected.size === 0 || phase !== "review",
                }, `Apply ${selected.size} Selected`),

            ce("label", { className: "ss-select-all", title: "Off: scenes without a title stay without one." },
              ce("input", { type: "checkbox", checked: fillBlank, onChange: () => setFillBlank(!fillBlank) }),
              ce("span", null, "Fill blank titles from the file name")
            ),

            ce("button", {
              className: "ss-btn ss-btn-secondary",
              onClick: () => toggleAll(false),
              disabled: selected.size === 0,
            }, "Deselect All"),

            ce("button", {
              className: "ss-btn ss-btn-secondary",
              onClick: () => toggleAll(true),
              disabled: filtered.every(p => selected.has(p.scene_id)),
            }, "Select All")
          )
      )
    );
  }

  // ── Folder Tags ───────────────────────────────────────────────────────────────
  //
  // Tag everything under a library folder: pick a folder from the library tree,
  // pick tags, and bulk-add them to every scene, image and gallery whose file
  // (or gallery folder) is in that folder or any folder below it. A folder +
  // tags pair can be saved as a rule; the plugin's Create.Post hooks
  // (MRStashSanitize.py) then tag new files in that folder as they're scanned.

  const PLUGIN_ID     = "MRStashSanitize";
  const RULES_SETTING = "folder_tag_rules";
  const BULK_CHUNK    = 500;

  const KINDS = [
    { key: "scenes",    label: "Scenes",    find: "findScenes",    filterArg: "scene_filter",   filterType: "SceneFilterType",   list: "scenes",    bulk: "bulkSceneUpdate",   bulkInput: "BulkSceneUpdateInput" },
    { key: "images",    label: "Images",    find: "findImages",    filterArg: "image_filter",   filterType: "ImageFilterType",   list: "images",    bulk: "bulkImageUpdate",   bulkInput: "BulkImageUpdateInput" },
    { key: "galleries", label: "Galleries", find: "findGalleries", filterArg: "gallery_filter", filterType: "GalleryFilterType", list: "galleries", bulk: "bulkGalleryUpdate", bulkInput: "BulkGalleryUpdateInput" },
  ];
  const ALL_KIND_KEYS = KINDS.map(k => k.key);

  async function loadPluginConfig() {
    const d = await gqlQuery(`query { configuration { plugins } }`);
    return ((d.configuration || {}).plugins || {})[PLUGIN_ID] || {};
  }

  function parseRules(cfg) {
    try {
      const r = JSON.parse(cfg[RULES_SETTING] || "[]");
      return Array.isArray(r) ? r.filter(x => x && x.folder_path && Array.isArray(x.tags)) : [];
    } catch (_) {
      WARN("folder_tag_rules setting is not valid JSON; ignoring it");
      return [];
    }
  }

  async function saveRules(rules) {
    // configurePlugin replaces the plugin's whole settings map, so merge.
    const cfg = await loadPluginConfig();
    await gqlQuery(
      `mutation ConfigurePlugin($id: ID!, $input: Map!) { configurePlugin(plugin_id: $id, input: $input) }`,
      { id: PLUGIN_ID, input: { ...cfg, [RULES_SETTING]: JSON.stringify(rules) } }
    );
  }

  async function fetchAllTags() {
    const d = await gqlQuery(`query { allTags { id name aliases } }`);
    return d.allTags || [];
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

  // Filter matching everything in `folder` or below. Scene/image files match on
  // their parent folder (depth -1 = all descendants, the folder itself included).
  // A folder-based gallery's parent_folder is the folder *above* it, so the
  // gallery of the picked folder itself is OR'd in by path.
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
      { f: kindFilter(kind.key, folder) }
    );
    return d[kind.find].count;
  }

  async function idsOfKind(kind, folder) {
    const d = await gqlQuery(
      `query I($f: ${kind.filterType}) { ${kind.find}(${kind.filterArg}: $f, filter: { per_page: -1 }) { ${kind.list} { id } } }`,
      { f: kindFilter(kind.key, folder) }
    );
    return d[kind.find][kind.list].map(x => x.id);
  }

  async function bulkSetTags(kind, ids, tagIds, mode, onChunk) {
    for (let i = 0; i < ids.length; i += BULK_CHUNK) {
      const chunk = ids.slice(i, i + BULK_CHUNK);
      await gqlQuery(
        `mutation B($input: ${kind.bulkInput}!) { ${kind.bulk}(input: $input) { id } }`,
        { input: { ids: chunk, tag_ids: { ids: tagIds, mode } } }
      );
      if (onChunk) onChunk(Math.min(i + BULK_CHUNK, ids.length), ids.length);
    }
  }

  // Add (mode "ADD") or remove ("REMOVE") tagIds on every item of the chosen
  // kinds under folder. Returns { scenes: n, images: n, galleries: n }.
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
    const parts = KINDS.filter(k => done[k.key] !== undefined).map(k => `${done[k.key]} ${k.label.toLowerCase()}`);
    return parts.join(", ") || "nothing";
  }

  function findTagByName(allTags, name) {
    const n = name.trim().toLowerCase();
    return allTags.find(t => t.name.toLowerCase() === n) ||
           allTags.find(t => (t.aliases || []).some(a => a.toLowerCase() === n)) || null;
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
      // Capture on window so Esc/Enter reach this dialog before any other key handler
      // (e.g. Stash's hotkeys); every key stays inside the dialog while it's open.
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
      className: "ss-confirm-overlay",
      onMouseDown: e => { pressRef.current = e.target === e.currentTarget; },
      onClick: e => { const out = pressRef.current && e.target === e.currentTarget; pressRef.current = false; if (out) answer(false); },
    },
      ce("div", { className: "ss-confirm", role: "alertdialog", "aria-modal": "true",
        "aria-labelledby": "ss-confirm-title", "aria-describedby": "ss-confirm-msg" },
        ce("h3", { id: "ss-confirm-title", className: "ss-confirm-title" }, title || "Are you sure?"),
        ce("div", { id: "ss-confirm-msg", className: "ss-confirm-msg" },
          lines.map((l, i) => ce("p", { key: i, className: i ? "ss-confirm-note" : undefined }, l))),
        ce("div", { className: "ss-confirm-actions" },
          ce("button", { ref: cancelRef, type: "button", className: "ss-btn ss-btn-secondary ss-confirm-cancel",
            onClick: () => answer(false) }, "Cancel"),
          ce("button", { ref: okRef, type: "button", className: `ss-btn ${danger ? "ss-btn-danger" : "ss-btn-primary"} ss-confirm-ok`,
            onClick: () => answer(true) }, okLabel || "OK"))
      )
    );
    return ReactDOM.createPortal ? ReactDOM.createPortal(el, document.body) : el;
  }

  function FolderNode({ node, depth, selectedId, onSelect, expanded, onToggle, childrenById }) {
    const isOpen = expanded.has(node.id);
    const children = childrenById[node.id] || node.sub_folders;
    const hasKids = !children || children.length > 0;
    return ce(React.Fragment, null,
      ce("div", {
        className: `ft-node ${selectedId === node.id ? "ft-node-selected" : ""} ${node.missing ? "ft-node-missing" : ""}`,
        style: { paddingLeft: 8 + depth * 16 },
        title: node.missing ? "Not in the Stash database yet; run a scan first." : node.path,
        onClick: () => { if (!node.missing) onSelect(node); },
      },
        ce("span", {
          className: "ft-caret",
          onClick: e => { e.stopPropagation(); if (hasKids && !node.missing) onToggle(node); },
        }, node.missing || !hasKids ? "" : (isOpen ? "▾" : "▸")),
        ce(IconFolder), " ",
        ce("span", { className: "ft-node-name" }, depth === 0 ? node.path : node.basename)
      ),
      isOpen && (children || []).map(c =>
        ce(FolderNode, { key: c.id, node: c, depth: depth + 1, selectedId, onSelect, expanded, onToggle, childrenById })
      )
    );
  }

  function FolderTagModal({ onClose, hidden, viewTabs }) {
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
    const [busy, setBusy]                 = useState(false);
    const [progress, setProgress]         = useState("");
    const [message, setMessage]           = useState("");
    const [errorMsg, setErrorMsg]         = useState("");
    const pressOnBackdropRef = useRef(false);
    const countReqRef        = useRef(0);
    const [askConfirm, confirmDialog] = useConfirm();

    useEffect(() => {
      fetchLibraryRoots().then(r => {
        setRoots(r);
        setExpanded(new Set(r.filter(x => x.id).map(x => x.id)));
      }).catch(e => setErrorMsg("Couldn't load library folders: " + e.message));
      fetchAllTags().then(setAllTags).catch(() => {});
      loadPluginConfig().then(cfg => setRules(parseRules(cfg))).catch(() => {});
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
      setSelected(folder);
      setMessage("");
      setErrorMsg("");
      refreshCounts(folder);
    }

    function addTagFromInput(nameArg) {
      const name = (nameArg !== undefined ? nameArg : tagInput).trim();
      if (!name) return;
      const existing = findTagByName(allTags, name);
      const entry = existing ? { id: existing.id, name: existing.name } : { id: null, name };
      if (!pickedTags.some(t => t.name.toLowerCase() === entry.name.toLowerCase())) {
        setPickedTags([...pickedTags, entry]);
      }
      setTagInput("");
    }

    // Create any picked tags that don't exist yet; returns the resolved list.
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
        const tagIds = tags.map(t => t.id);
        const done = await tagFolder(selected, tagIds, kindKeys, mode, setProgress);
        let msg = `${mode === "ADD" ? "Tagged" : "Untagged"} ${describeCounts(done)} under ${selected.path}.`;
        if (mode === "ADD" && saveRule) {
          const next = [...rules];
          const existing = next.find(r => r.folder_path === selected.path);
          if (existing) {
            for (const t of tags) if (!existing.tags.some(x => x.id === t.id)) existing.tags.push(t);
            existing.kinds = ALL_KIND_KEYS.filter(k => (existing.kinds || []).includes(k) || kindKeys.includes(k));
          } else {
            next.push({ folder_path: selected.path, tags, kinds: kindKeys });
          }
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
          const done = await tagFolder(folder, tagIds, r.kinds || ALL_KIND_KEYS, "ADD",
            p => setProgress(`${r.folder_path}: ${p}`));
          lines.push(`${r.folder_path}: ${describeCounts(done)}`);
        }
        setMessage("Applied all rules. " + lines.join(" · "));
      } catch (e) {
        setErrorMsg("Applying rules failed: " + e.message);
      } finally {
        setBusy(false); setProgress("");
      }
    }

    function tagLabel(t) {
      const live = allTags.find(x => x.id === t.id);
      return live ? live.name : `${t.name} (deleted)`;
    }

    const folderBase = selected ? (selected.basename || basename(selected.path)) : "";
    const canRun = selected && pickedTags.length > 0 && kinds.size > 0 && !busy;
    const tagListId = "ft-tag-options";

    return ce("div", {
      className: "ss-overlay",
      style: hidden ? { display: "none" } : undefined,
      onMouseDown: e => { pressOnBackdropRef.current = e.target === e.currentTarget; },
      onClick: e => {
        const pressOnBackdrop = pressOnBackdropRef.current;
        pressOnBackdropRef.current = false;
        if (pressOnBackdrop && e.target === e.currentTarget && !busy) onClose();
      },
    },
      confirmDialog,
      ce("div", { className: "ss-modal" },
        ce("div", { className: "ss-modal-header" },
          ce("div", { className: "ss-header-left" },
            viewTabs,
            ce("h2", null, "Folder Tags"),
            ce("p", { className: "ss-subtitle" },
              "Pick a library folder and add tags to every scene, image and gallery in it and in all its sub-folders."
            )
          ),
          ce("button", { className: "ss-close-btn", onClick: onClose, disabled: busy }, ce(IconX))
        ),

        errorMsg && ce("div", { className: "ss-error-bar" }, errorMsg),
        message && ce("div", { className: "ss-success-bar" }, message),

        ce("div", { className: "ft-body" },
          // Folder tree
          ce("div", { className: "ft-tree" },
            roots === null
              ? ce("div", { className: "ft-muted" }, ce(IconSpinner), " Loading folders…")
              : roots.length === 0
                ? ce("div", { className: "ft-muted" }, "No library paths configured.")
                : roots.map(r => ce(FolderNode, {
                    key: r.id || r.path, node: r, depth: 0, selectedId: selected && selected.id,
                    onSelect: selectFolder, expanded, onToggle: toggleNode, childrenById,
                  }))
          ),

          // Action panel
          ce("div", { className: "ft-panel" },
            !selected
              ? ce("div", { className: "ft-muted" }, "Select a folder on the left.")
              : ce(React.Fragment, null,
                  ce("div", { className: "ft-label" }, "Folder"),
                  ce("code", { className: "ft-path" }, selected.path),

                  ce("div", { className: "ft-label" }, "Include"),
                  ce("div", { className: "ft-kinds" },
                    KINDS.map(k => ce("label", { key: k.key, className: "ft-kind" },
                      ce("input", {
                        type: "checkbox", checked: kinds.has(k.key), disabled: busy,
                        onChange: () => {
                          const next = new Set(kinds);
                          if (next.has(k.key)) next.delete(k.key); else next.add(k.key);
                          setKinds(next);
                        },
                      }),
                      ` ${k.label} `,
                      ce("span", { className: "ft-count" }, counts ? `(${counts[k.key]})` : "(…)")
                    ))
                  ),

                  ce("div", { className: "ft-label" }, "Tags"),
                  ce("div", { className: "ss-tags-row" },
                    pickedTags.length === 0 && ce("span", { className: "ft-muted" }, "No tags picked yet."),
                    pickedTags.map(t => ce("span", {
                      key: t.name, className: `ss-tag-chip ${t.id ? "ss-tag-existing" : "ss-tag-new"}`,
                      title: t.id ? "Existing tag" : "New tag; created when you apply",
                    },
                      ce(IconTag), " ", t.name, t.id ? "" : " (new)",
                      ce("button", {
                        className: "ft-chip-x", disabled: busy, title: "Remove",
                        onClick: () => setPickedTags(pickedTags.filter(x => x !== t)),
                      }, "×")
                    ))
                  ),
                  ce("div", { className: "ft-tag-input-row" },
                    ce("input", {
                      className: "ss-search ft-tag-input", type: "text", list: tagListId,
                      placeholder: "Type a tag name, Enter to add", value: tagInput, disabled: busy,
                      onChange: e => setTagInput(e.target.value),
                      onKeyDown: e => { if (e.key === "Enter") { e.preventDefault(); addTagFromInput(); } },
                    }),
                    ce("datalist", { id: tagListId },
                      allTags.map(t => ce("option", { key: t.id, value: t.name }))
                    ),
                    ce("button", { className: "ss-btn ss-btn-secondary", onClick: () => addTagFromInput(), disabled: busy || !tagInput.trim() },
                      ce(IconPlus), " Add"),
                    ce("button", {
                      className: "ss-btn ss-btn-secondary", disabled: busy,
                      title: "Add a tag named after this folder",
                      onClick: () => addTagFromInput(folderBase),
                    }, ce(IconFolder), ` "${folderBase}"`)
                  ),

                  ce("label", { className: "ft-save-rule" },
                    ce("input", { type: "checkbox", checked: saveRule, disabled: busy, onChange: () => setSaveRule(!saveRule) }),
                    " Also tag new files added to this folder later (save as a rule)"
                  ),

                  ce("div", { className: "ft-actions" },
                    ce("button", { className: "ss-btn ss-btn-primary", disabled: !canRun, onClick: () => run("ADD") },
                      ce(IconTag), " Add tags"),
                    ce("button", { className: "ss-btn ss-btn-secondary", disabled: !canRun, onClick: () => run("REMOVE"),
                      title: "Remove these tags from everything in the folder" }, "Remove tags"),
                    busy && ce("span", { className: "ss-applying-msg" }, ce(IconSpinner), " ", progress || "Working…")
                  )
                )
          )
        ),

        // Rules
        ce("div", { className: "ft-rules" },
          ce("div", { className: "ft-rules-head" },
            ce("span", { className: "ft-label" }, `Rules (${rules.length})`),
            ce("span", { className: "ft-muted" }, "New files found by a scan under these folders get the rule's tags."),
            ce("button", { className: "ss-btn ss-btn-secondary", disabled: busy || rules.length === 0, onClick: applyAllRules,
              title: "Re-apply every rule to everything already in its folder" }, "Apply all rules now")
          ),
          rules.map((r, i) => ce("div", { key: r.folder_path, className: "ft-rule" },
            ce("code", { className: "ft-path ft-rule-path", title: r.folder_path,
              onClick: async () => { const f = await fetchFolderByPath(r.folder_path).catch(() => null); if (f) selectFolder(f); } },
              r.folder_path),
            ce("span", { className: "ss-tags-row" },
              r.tags.map(t => ce("span", { key: t.id, className: "ss-tag-chip ss-tag-existing" }, ce(IconTag), " ", tagLabel(t)))
            ),
            ce("span", { className: "ft-muted" }, (r.kinds || ALL_KIND_KEYS).join(", ")),
            ce("button", { className: "ss-icon-btn", title: "Delete rule", disabled: busy, onClick: () => deleteRule(i) }, ce(IconX))
          ))
        )
      )
    );
  }

  // Tab strip shared by both modals; both stay mounted so switching keeps work.
  function ViewTabs({ view, onSwitch }) {
    return ce("div", { className: "ft-view-tabs" },
      [["sanitize", "Filename Sanitizer"], ["organize", "Organize"], ["folders", "Folder Tags"]].map(([key, label]) =>
        ce("button", {
          key, className: `ss-filter-btn ${view === key ? "ss-filter-active" : ""}`,
          onClick: () => onSwitch(key),
        }, label)
      )
    );
  }

  // The Organize tab is in MRStashSanitizeOrganize.js, which may load before or after this file.
  let _organizeModal = null;
  function organizeModal() {
    if (!_organizeModal && window.MRStashSanitizeOrganize) {
      _organizeModal = window.MRStashSanitizeOrganize({
        React, gqlQuery, runPluginTask, fetchAssetJSON, useConfirm, basename, dirname, isUnder, sortFolders, fetchFolderByPath,
        PLUGIN_ID, IconX, IconCheck, IconFolder, IconWarning, IconSpinner, IconScan, IconPlay,
      });
    }
    return _organizeModal;
  }

  function RootModal({ onClose }) {
    const [view, setView] = useState("sanitize");
    const [mounted, setMounted] = useState({ sanitize: true });
    function switchView(v) { setMounted(m => ({ ...m, [v]: true })); setView(v); }
    const tabs = ce(ViewTabs, { view, onSwitch: switchView });
    return ce(React.Fragment, null,
      mounted.sanitize && ce(SanitizeModal, { onClose, hidden: view !== "sanitize", viewTabs: tabs }),
      mounted.organize && organizeModal() && ce(organizeModal(), { onClose, hidden: view !== "organize", viewTabs: tabs }),
      mounted.folders  && ce(FolderTagModal, { onClose, hidden: view !== "folders", viewTabs: tabs })
    );
  }

  // ── Mount / unmount ───────────────────────────────────────────────────────────

  let _modalRoot = null;

  function openModal() {
    if (!_modalRoot) {
      _modalRoot = document.createElement("div");
      _modalRoot.id = "ss-modal-root";
      document.body.appendChild(_modalRoot);
    }
    ReactDOM.render(ce(RootModal, { onClose: closeModal }), _modalRoot);
  }

  function closeModal() {
    if (_modalRoot) ReactDOM.unmountComponentAtNode(_modalRoot);
  }

  // ── Nav button injection ──────────────────────────────────────────────────────

  const NAV_ICON = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
      <path d="M12 20h9"/><path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z"/>
    </svg>`;

  // ── MRStash Hub ───────────────────────────────────────────────────────────────
  // With the MRStashHub plugin installed, Sanitize is an entry in the MRStash logo
  // menu and draws no navbar icon of its own. Without it, the icon below is used.
  (window.MRStashHubQueue = window.MRStashHubQueue || []).push({
    id: "sanitize", label: "Filename Sanitizer",
    description: "Clean up file names, organize folders, Folder Tags",
    icon: NAV_ICON, open: openModal, navButtonId: "ss-nav-btn", order: 10,
  });
  window.addEventListener("mrstash-hub-ready", () => {
    const b = document.getElementById("ss-nav-btn");
    if (b) b.remove();
  });

  function injectNavButton() {
    if (window.MRStashHub) return; // listed in the MRStash menu instead
    if (document.getElementById("ss-nav-btn")) return;
    const navbar = document.querySelector(".navbar") || document.querySelector("nav");
    if (!navbar) return;
    const target =
      navbar.querySelector(".navbar-buttons") ||
      navbar.querySelector(".ml-auto.navbar-nav") ||
      navbar.querySelector(".navbar-nav:last-child") ||
      navbar;

    const btn = document.createElement("button");
    btn.id = "ss-nav-btn";
    btn.title = "Filename Sanitizer / Organize / Folder Tags";
    btn.innerHTML = NAV_ICON;
    btn.style.cssText = [
      "background:transparent","border:none","color:#aaa","cursor:pointer",
      "padding:6px","display:inline-flex","align-items:center",
      "justify-content:center","border-radius:4px","line-height:1",
    ].join(";");
    btn.addEventListener("click", openModal);
    btn.addEventListener("mouseenter", () => { btn.style.color = "#4fc3f7"; });
    btn.addEventListener("mouseleave", () => { btn.style.color = "#aaa"; });
    target.insertBefore(btn, target.firstChild);
    LOG("Nav button injected");
  }

  setTimeout(injectNavButton, 800);
  PluginApi.Event.addEventListener("stash:location", () => setTimeout(injectNavButton, 300));

})();