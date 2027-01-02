(function () {
  "use strict";

  // MRStash Cold Storage: one window with the NAS form (the same fields and buttons as GenHub's Cold storage
  // card), the list of folders to store, the task buttons and the last run's status. The work happens in the plugin's Python: the form talks to
  // it through runPluginOperation (settings, save, test, restore_key, folders, folder), the buttons start its tasks, and the status
  // is /plugin/MRStashColdStorage/assets/coldstorage_status.json. The Compare view pages through the last comparison
  // with the operations compare_rows and compare_prepare.

  const PLUGIN_ID = "MRStashColdStorage";
  const PluginApi = window.PluginApi;
  const LOG = (...a) => console.log("[MRStashColdStorage]", ...a);

  const ACTIONS = [
    { task: "Sync with storage", label: "Sync now", primary: true,
      help: "For every ticked folder: upload new and changed files, follow moved ones, download files new or newer in the storage." },
    { task: "Preview sync", label: "Preview", help: "What a sync of the ticked folders would do, without changing anything." },
    { task: "Download from storage", label: "Restore all", help: "Brings back every stored file missing in the ticked folders, then scans.",
      ask: "Bring back every stored file that's missing in the ticked folders, also those you keep in the storage only?" },
    { task: "Upload to storage", label: "Back up all", help: "Uploads what's new or changed in the ticked folders. Never changes local files." },
    { task: "Check storage", label: "Check", more: true, store: true, help: "Connection, key, manifest, free space." },
    { task: "Verify stored files", label: "Verify", more: true, store: true, help: "Reads back every stored file. Slow." },
  ];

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

  function runTask(taskName) {
    return gql(
      `mutation RunPluginTask($plugin_id: ID!, $task_name: String!) {
        runPluginTask(plugin_id: $plugin_id, task_name: $task_name)
      }`,
      { plugin_id: PLUGIN_ID, task_name: taskName }
    );
  }

  // A task with arguments (some folders, or a selection from the Compare view): not one of Stash's Tasks page.
  function runWith(description, args) {
    return gql(
      `mutation RunPluginTask($plugin_id: ID!, $description: String, $args_map: Map) {
        runPluginTask(plugin_id: $plugin_id, description: $description, args_map: $args_map)
      }`,
      { plugin_id: PLUGIN_ID, description, args_map: args }
    );
  }

  // Answered at once, not a job in Stash's task queue.
  async function operation(mode, args) {
    const d = await gql(
      `mutation RunPluginOperation($plugin_id: ID!, $args: Map) { runPluginOperation(plugin_id: $plugin_id, args: $args) }`,
      { plugin_id: PLUGIN_ID, args: { mode, ...args } });
    const out = d.runPluginOperation;
    if (!out || typeof out !== "object") throw new Error("the plugin didn't answer (see Stash's log)");
    if (out.error) throw new Error(out.error);
    return out;
  }

  async function libraryFolders() {
    try {
      return (await gql("query { configuration { general { stashes { path } } } }")).configuration.general.stashes.map(s => s.path);
    } catch (_) {
      return [];
    }
  }

  async function fetchStatus() {
    try {
      const res = await fetch(`/plugin/${PLUGIN_ID}/assets/coldstorage_status.json?t=${Date.now()}`);
      return res.ok ? await res.json() : null;
    } catch (_) {
      return null;
    }
  }

  function bytes(n) {
    if (!n) return "0 B";
    const u = ["B", "KB", "MB", "GB", "TB"];
    const i = Math.min(Math.floor(Math.log(n) / Math.log(1024)), u.length - 1);
    return `${(n / Math.pow(1024, i)).toFixed(i ? 1 : 0)} ${u[i]}`;
  }

  function el(tag, attrs, ...children) {
    const e = document.createElement(tag);
    Object.entries(attrs || {}).forEach(([k, v]) => {
      if (k === "onclick") e.addEventListener("click", v);
      else if (k === "className") e.className = v;
      else e.setAttribute(k, v);
    });
    children.flat().forEach(c => c != null && e.append(c.nodeType ? c : String(c)));
    return e;
  }

  function list(title, items) {
    if (!items || !items.length) return null;
    return el("details", { className: "mcs-list" },
      el("summary", null, `${title} (${items.length}${items.length >= 500 ? "+" : ""})`),
      el("ul", null, items.map(i => el("li", null, Array.isArray(i) ? `${i[0]}: ${i[1]}` : i))));
  }

  function renderStatus(box, st) {
    box.replaceChildren();
    if (!st) {
      box.append(el("p", { className: "mcs-muted" },
        "No sync yet."));
      return;
    }
    const when = new Date((st.finished_at || st.updated_at || st.started_at) * 1000).toLocaleString();
    const state = { running: "Running", done: "Done", done_with_errors: "Done with errors", error: "Failed" }[st.state] || st.state;
    box.append(el("p", { className: `mcs-state mcs-${st.state}` }, `${state}: ${st.mode} · ${when}`));
    if (st.state === "running") {
      const pct = st.total ? Math.round(100 * st.done / st.total) : 0;
      box.append(el("div", { className: "mcs-bar" }, el("div", { style: `width:${pct}%` })),
                 el("p", { className: "mcs-muted" }, `${st.done}/${st.total} · ${st.message || ""}`));
      return;
    }
    if (st.error) box.append(el("p", { className: "mcs-error" }, st.error));
    const s = st.summary;
    if (!s) return;
    const rows = [
      ...((s.folders || []).length ? [[s.folders.length > 1 ? "Folders" : "Folder", s.folders.map(f => f.path).join(", ")]] : []),
      ...(s.storage ? [["Storage", s.storage]] : []),
      ["In storage", `${s.stored_files} files, ${bytes(s.stored_bytes)} → ${bytes(s.stored_compressed_bytes)} compressed`],
    ];
    if (s.upload != null) rows.push(["Plan", `${s.upload} to upload (${bytes(s.upload_bytes)}), ${s.download} to download (${bytes(s.download_bytes)}), ${s.moved ? `${s.moved} moved, ` : ""}${s.touched ? `${s.touched} with only a new date, ` : ""}${s.same} in sync, ${s.kept_cold} kept in storage only, ${s.skipped} skipped`]);
    if (s.uploaded != null) rows.push(["Done", `${s.uploaded} uploaded, ${s.downloaded} downloaded${s.scan_started ? ", Stash scan started" : ""}`]);
    if (s.action_files != null) rows.push(["Done", selectionResult(s)]);
    if (s.counts) rows.push(["Compared", `${Object.values(s.counts).reduce((n, c) => n + c.files, 0)} files`]);
    if (s.missing_objects) rows.push(["Objects gone", `${s.missing_objects} files in the list have no stored data`]);
    if (s.orphans != null) rows.push(["Unreferenced objects", String(s.orphans)]);
    if (s.storage_free_bytes != null) rows.push(["Free in storage", bytes(s.storage_free_bytes)]);
    if (s.damaged) rows.push(["Damaged", s.damaged.length ? s.damaged.join(", ") : "none"]);
    box.append(el("table", { className: "mcs-table" }, rows.map(([k, v]) => el("tr", null, el("th", null, k), el("td", null, v)))));
    if (s.offline_folders) box.append(el("p", { className: "mcs-warn" }, `Not there, so left alone: ${s.offline_folders.join(", ")}. Is a drive not mounted?`));
    if (s.empty_folders) box.append(el("p", { className: "mcs-warn" }, `Empty, though files are stored from there, so left alone: ${s.empty_folders.join(", ")}. Is a drive not mounted? To bring the files back, use the folder's Restore.`));
    if (s.unfinished) box.append(el("p", { className: "mcs-muted" }, `${s.unfinished} unfinished downloads (.part) aren't stored.`));
    if (s.drive_warning) box.append(el("p", { className: "mcs-warn" }, "Many files stored from here are missing. If that's unexpected, check that every drive is mounted. Compare shows which."));
    if (s.linked_folders) box.append(el("p", { className: "mcs-warn" }, `Linked folders (symlinks) aren't followed, so their files aren't stored: ${s.linked_folders.join(", ")}`));
    if (s.unreadable_folders) box.append(el("p", { className: "mcs-warn" }, `Folders that can't be read were left alone: ${s.unreadable_folders.join(", ")}`));
    const add = (...lists) => box.append(...lists.filter(Boolean));
    add(list(s.mode === "preview" ? "Moved here (old -> new)" : "Followed moves (old -> new)", s.moves));
    if (s.mode === "preview" && s.pending) {
      add(list("Would upload", s.pending.upload), list("Would download", s.pending.download));
    }
    add(list("Downloaded", s.downloaded_paths), list("Skipped", s.skipped_detail), list("Errors", s.errors));
  }

  // ── The folder browser ─────────────────────────────────────────────────────
  // Lists folders on the machine Stash runs on (the plugin's `folders` operation), on top of the window.
  // onPick(path) gets the chosen folder.

  function browseFolders(start, library, onPick, title) {
    let current = null, asked = 0;
    const under = modal;
    const back = document.activeElement;
    const path = el("input", { "aria-label": "Folder path", autocomplete: "off", spellcheck: "false", placeholder: "/data/archive" });
    const note = el("p", { className: "mcs-pick-note", role: "status" });
    const rows = el("div", { className: "mcs-pick-list", tabindex: "-1" });
    const useBtn = el("button", { className: "mcs-btn mcs-btn-primary", onclick: use }, "Use this folder");
    const row = (label, to, icon) => el("button", { className: "mcs-pick-row", title: to, onclick: () => go(to) },
      el("span", { "aria-hidden": "true" }, icon), el("span", null, label));

    // true when `to` itself was opened, not a folder above it
    async function go(to) {
      const mine = ++asked;
      rows.setAttribute("aria-busy", "true");
      try {
        const d = await operation("folders", { path: to });
        if (mine !== asked) return false;
        current = d.path;
        path.value = d.path;
        note.textContent = d.note || "";
        rows.replaceChildren(
          ...(d.parent ? [row("Up one folder", d.parent, "↑")] : []),
          ...d.folders.map(f => row(f.name, f.path, "📁")),
          ...(d.folders.length ? [] : [el("p", { className: "mcs-muted" }, "No folders in here.")]),
          ...(d.more ? [el("p", { className: "mcs-muted" }, `${d.more} more not shown: type the path instead.`)] : []));
        rows.scrollTop = 0;
        return !d.note;
      } catch (e) {
        if (mine === asked) note.textContent = `Couldn't list the folders: ${e.message}`;
        return false;
      } finally {
        if (mine === asked) rows.removeAttribute("aria-busy");
      }
    }

    // a path typed here but not opened yet is opened first, so only a real folder is picked
    async function use() {
      if ((path.value.trim() !== current || rows.hasAttribute("aria-busy")) && !await go(path.value.trim())) return;
      if (!overlay.isConnected) return;
      close();
      onPick(current);
    }

    function close() {
      asked++;
      document.removeEventListener("keydown", keys, true);
      overlay.remove();
      if (under) under.inert = false;
      if (back && back.isConnected) back.focus();
    }

    function keys(e) {
      if (e.key !== "Escape") return;
      e.stopImmediatePropagation();      // closes this, not the window below
      close();
    }

    path.addEventListener("keydown", e => {
      if (e.key === "Enter") go(path.value.trim());
    });
    const overlay = el("div", { className: "mcs-overlay", onclick: e => { if (e.target === overlay) close(); } },
      el("div", { className: "mcs-modal mcs-pick", role: "dialog", "aria-modal": "true", "aria-label": title },
        el("div", { className: "mcs-header" },
          el("h3", null, title),
          el("button", { className: "mcs-close", "aria-label": "Close", onclick: close }, "×")),
        library.length ? el("div", { className: "mcs-pick-library" }, el("span", { className: "mcs-muted" }, "Library folders:"),
          library.map(p => el("button", { className: "mcs-btn", onclick: () => go(p) }, p))) : null,
        el("div", { className: "mcs-pick-path" }, path,
          el("button", { className: "mcs-btn", onclick: () => go(path.value.trim()) }, "Open")),
        note, rows,
        el("div", { className: "mcs-actions mcs-pick-end" }, useBtn, el("button", { className: "mcs-btn", onclick: close }, "Cancel"))));
    document.addEventListener("keydown", keys, true);
    document.body.append(overlay);
    if (under) under.inert = true;
    rows.focus();        // not the path field: a phone would open its keyboard over the list
    go(start || library[0] || "");
  }

  // ── The folders to store ───────────────────────────────────────────────────
  // Every change is saved at once. start(mode, name, label) starts a task for one folder; onChange(list) hears of the list.

  function buildFolders(start, onChange) {
    const rows = el("div", { className: "mcs-folders" });
    const note = el("p", { className: "mcs-result", role: "status" });
    const addBtn = el("button", { className: "mcs-btn", onclick: () => pick("", "Choose a folder to back up", path => edit({ do: "add", path })) }, "Add folder…");
    let locked = true, data = null;

    async function pick(from, title, then) {
      const library = await libraryFolders();
      if (root.isConnected) browseFolders(from, library, then, title);
    }

    async function edit(change) {
      try {
        const d = await operation("folder", change);
        note.textContent = "";
        show(d);
        return d;
      } catch (e) {
        note.className = "mcs-result mcs-error";
        note.textContent = `✗ ${e.message}`;
        draw();
      }
    }

    const amount = f => f.files ? `${f.files.toLocaleString()} file${f.files === 1 ? "" : "s"}, ${bytes(f.bytes)} in the storage` :
      f.files === 0 ? "nothing stored yet" : "";

    function row(f) {
      const on = el("input", { type: "checkbox", "aria-label": `Include ${f.name} in Sync, Back up all and Restore all` });
      on.checked = f.on;
      on.addEventListener("change", () => edit({ do: "switch", name: f.name, on: on.checked }));
      const btn = (label, title, act, task) => {
        const b = el("button", { className: "mcs-btn", title, "aria-label": `${label} ${f.name}`, onclick: act }, label);
        b.disabled = !!task && (locked || !f.here);
        return b;
      };
      return el("div", { className: "mcs-folder", "data-folder": f.name }, on,
        el("div", { className: "mcs-folder-what" }, el("b", null, f.name), el("span", null, f.path),
          el("span", { className: f.here ? "mcs-muted" : "mcs-warn" },
            [f.here ? "" : "not there now: is a drive not mounted?", amount(f)].filter(Boolean).join(" · "))),
        el("div", { className: "mcs-folder-do" },
          btn("Back up", "Uploads what's new or changed. Never changes local files.", () => start("upload", f.name, `Back up ${f.name}`), true),
          btn("Restore", "Brings back every stored file that's missing here, then scans.", () => {
            if (window.confirm(`Bring back every stored file that's missing in ${f.path}? Also those you keep in the storage only. For single files, use Compare.`)) start("download", f.name, `Restore ${f.name}`);
          }, true),
          btn("Move…", "The folder is somewhere else now: same files, new path.", () => pick(f.path, `Where is ${f.name} now?`, path => edit({ do: "path", name: f.name, path }))),
          btn("Remove", "Takes it off this list. Its files stay, here and in the storage.", () => {
            if (window.confirm(`Stop backing up ${f.path}? Its files stay, here and in the storage.`)) edit({ do: "remove", name: f.name });
          })));
    }

    function other(f) {
      return el("div", { className: "mcs-folder", "data-stored": f.name },
        el("div", { className: "mcs-folder-what" }, el("b", null, f.name || "The folder of an earlier version"),
          el("span", { className: "mcs-muted" }, `${amount(f)}${f.path ? ` · was ${f.path}` : ""}`)),
        el("div", { className: "mcs-folder-do" }, el("button", { className: "mcs-btn",
          title: "Choose where its files are, or where they should go. Then use Restore.",
          onclick: () => pick(f.path || "", `Folder for ${f.name || "the stored files"}`, path => edit({ do: "add", name: f.name, path })) }, "Put in the list…")));
    }

    function draw() {
      if (!data) return;
      rows.replaceChildren(...data.folders.map(row),
        ...(data.folders.length ? [] : [el("p", { className: "mcs-muted" }, "No folders yet. Add each folder you want backed up; they all go into the one network path.")]),
        ...(data.others.length ? [el("h4", null, "In the storage, but not in this list"), ...data.others.map(other)] : []));
    }

    function show(d) {
      data = d;
      draw();
      onChange(d.folders);
    }

    const root = el("div", { className: "mcs-group mcs-folder-group" },
      el("h4", null, "Folders to back up"),
      el("p", { className: "mcs-muted" }, "Ticked folders are part of Sync now, Preview, Back up all and Restore all."),
      rows, note, el("div", { className: "mcs-actions" }, addBtn));
    return { root, show, lock: v => { if (v !== locked) { locked = v; draw(); } } };
  }

  // ── The form ───────────────────────────────────────────────────────────────
  // onReady(bool): is there a saved setup the tasks can run with? folderList: from buildFolders

  function buildForm(onReady, folderList) {
    const input = (attrs) => el("input", { autocomplete: "off", spellcheck: "false", ...attrs });
    const field = (label, control, chip) => el("label", { className: "mcs-field" },
      el("span", null, label, chip ? " " : null, chip), control);
    const check = (label, control) => el("label", { className: "mcs-check" }, control, " ", label);
    const box = () => el("input", { type: "checkbox" });

    const f = {
      nas_path: input({ placeholder: "\\\\192.168.1.20\\stash-cold" }),
      nas_user: input({ placeholder: "stash" }),
      zfs_dataset: input({ placeholder: "tank/stash-cold" }),
      storage_path: input({ placeholder: "the dataset's mountpoint" }),
      key_file: input({ placeholder: "/root/keys/stash-cold.key" }),
      zfs_command: input({ placeholder: "zfs" }),
      zfs_manage: box(), zfs_keep_unlocked: box(),
      compression: el("select", null, ["gzip", "xz", "zstd"].map(c => el("option", { value: c }, c))),
      compression_level: input({ placeholder: "default", inputmode: "numeric" }),
      skip_verify: box(), no_scan_after_download: box(),
    };
    const password = el("input", { type: "password", autocomplete: "new-password" });
    const pwChip = el("span", { className: "mcs-chip" });
    const keyChip = el("span", { className: "mcs-chip" });
    const result = el("div", { className: "mcs-result", "aria-live": "polite" });
    const recovery = el("div", { className: "mcs-recovery", role: "alert", hidden: "" });
    const saveBtn = el("button", { className: "mcs-btn mcs-btn-primary", onclick: () => submit(false) }, "Save");
    const testBtn = el("button", { className: "mcs-btn", onclick: () => submit(true) }, "Test connection");
    const code = input({ placeholder: "ABCD-EFGH-…", "aria-label": "Recovery code" });
    const restoreBtn = el("button", { className: "mcs-btn", onclick: restore }, "Restore key");

    const zfs = el("div", { className: "mcs-group" },
      el("h4", null, "Encrypted ZFS dataset instead of a NAS"),
      el("p", { className: "mcs-muted" }, "Only when Stash runs on the machine with the ZFS pool. Used while Network path is empty."),
      el("div", { className: "mcs-form" },
        field("ZFS dataset", f.zfs_dataset), field("Storage folder", f.storage_path),
        field("Key file", f.key_file), field("ZFS command", f.zfs_command)),
      check("Unlock the dataset for a task, lock it again after", f.zfs_manage),
      check("Keep it unlocked afterwards", f.zfs_keep_unlocked));
    const advanced = el("details", { className: "mcs-advanced" }, el("summary", null, "Advanced"),
      el("div", { className: "mcs-form" },
        field("Compression", f.compression), field("Compression level", f.compression_level)),
      check("Skip the read-back check of uploads (faster, less safe)", f.skip_verify),
      check("Don't scan in Stash after a restore", f.no_scan_after_download),
      el("div", { className: "mcs-group" },
        el("h4", null, "Restore the NAS key"),
        el("p", { className: "mcs-muted" }, "For a new Stash, or one that lost its key: the recovery code shown when the key was made."),
        el("div", { className: "mcs-row" }, code, restoreBtn)),
      zfs);

    const root = el("div", { className: "mcs-setup" },
      el("div", { className: "mcs-form" },
        field("Network path", f.nas_path), field("User", f.nas_user), field("Password", password, pwChip)),
      el("div", { className: "mcs-actions" }, saveBtn, testBtn),
      result, recovery,
      el("div", { className: "mcs-key" }, "Encryption key ", keyChip),
      advanced);

    let dirty = false, busy = false, saved = null;

    function say(text, kind) {
      result.className = `mcs-result${kind ? ` mcs-${kind}` : ""}`;
      result.textContent = text;
    }

    function buttons() {
      const nas = !!f.nas_path.value.trim();
      testBtn.textContent = dirty ? "Save and test" : "Test connection";
      testBtn.disabled = busy || !nas;
      testBtn.title = nas ? "Logs in, writes, reads back and deletes a file on the NAS" : "Enter the network path first";
      saveBtn.disabled = busy;
      restoreBtn.disabled = busy;
    }

    function show(d) {
      saved = d;
      const s = d.settings;
      for (const [k, e] of Object.entries(f)) {
        if (e.type === "checkbox") e.checked = !!s[k];
        else e.value = k === "zfs_command" && s[k] === "zfs" ? "" : s[k] || "";
      }
      password.value = "";
      password.placeholder = d.password_set ? "unchanged" : "";
      pwChip.textContent = d.password_set ? "set" : "not set";
      pwChip.classList.toggle("mcs-ok", d.password_set);
      const key = d.own_key_file ? "your key file (Advanced)" : d.key_set ? "set" : "made when you save";
      keyChip.textContent = key;
      keyChip.classList.toggle("mcs-ok", d.own_key_file || d.key_set);
      dirty = false;
      buttons();
      folderList.show(d);
      onReady(!!(s.nas_path ? d.password_set : s.zfs_dataset || s.storage_path));
    }

    function showRecovery(text) {
      const codeBox = el("code", null, text);
      recovery.replaceChildren(
        el("b", null, "Store this recovery code in your password manager now."),
        " Files on the NAS are encrypted: without this code a new Stash can't read them. It's shown only this once.",
        codeBox,
        el("div", { className: "mcs-row" },
          el("button", { className: "mcs-btn", onclick: e => {
            const done = t => { e.target.textContent = t; };
            if (navigator.clipboard) navigator.clipboard.writeText(text).then(() => done("Copied"), () => done("Select and copy it"));
            else { getSelection().selectAllChildren(codeBox); done("Press Ctrl+C"); }
          } }, "Copy"),
          el("button", { className: "mcs-btn mcs-btn-primary", onclick: () => { recovery.replaceChildren(); recovery.hidden = true; } }, "I stored it")));
      recovery.hidden = false;
    }

    async function save() {
      const settings = {};
      for (const [k, e] of Object.entries(f)) settings[k] = e.type === "checkbox" ? e.checked : e.value.trim();
      const args = { settings };
      if (password.value) args.password = password.value;
      const d = await operation("save", args);
      if (d.recovery_code) showRecovery(d.recovery_code);
      show(d);
    }

    async function submit(test) {
      busy = true;
      buttons();
      let step = test && !dirty ? "Test" : "Save";
      try {
        if (!test || dirty) await save();
        if (!test) return say("Saved.", "ok");
        step = "Test";
        say("Testing the NAS…");
        const t = await operation("test");
        folderList.show(t);
        say(`✓ Connected to ${t.path} · ${bytes(t.free_bytes)} free${t.stored_files ? ` · ${t.stored_files} files stored` : ""}`, "ok");
      } catch (e) {
        say(`✗ ${step === "Save" ? "Not saved" : "Test failed"}: ${e.message}`, "error");
      } finally {
        busy = false;
        buttons();
      }
    }

    async function restore() {
      if (!code.value.trim()) return say("Enter the recovery code.", "error");
      try {
        let d = await operation("restore_key", { recovery_code: code.value });
        if (d.confirm) {
          if (!window.confirm(d.confirm)) return;
          d = await operation("restore_key", { recovery_code: code.value, replace: true });
        }
        code.value = "";
        saved = { ...saved, key_set: d.key_set };
        keyChip.textContent = d.own_key_file ? "your key file (Advanced)" : "set";
        keyChip.classList.add("mcs-ok");
        say("Key restored.", "ok");
      } catch (e) {
        say(`✗ Key not restored: ${e.message}`, "error");
      }
    }

    root.addEventListener("input", e => {
      if (e.target === code) return;
      dirty = true;
      buttons();
    });
    buttons();

    async function load() {
      try {
        show(await operation("settings"));
        // an existing ZFS or mounted-folder setup: show where its settings are
        advanced.open = !f.nas_path.value && !!(f.zfs_dataset.value || f.storage_path.value);
      } catch (e) {
        say(`Couldn't load the settings: ${e.message}`, "error");
        saveBtn.disabled = testBtn.disabled = true;
      }
    }

    // a recovery code still on screen, or typed settings, shouldn't vanish with a stray click
    // what the storage holds may have changed: after a run
    const reload = async () => {
      try { folderList.show(await operation("settings")); } catch (_) { /* the list stays as it is */ }
    };
    return { root, load, reload, keep: () => !recovery.hidden || dirty };
  }

  // ── The Compare view ───────────────────────────────────────────────────────
  // One page at a time of the last comparison (a private file on the server). Nothing here deletes by itself: a
  // selection goes to compare_prepare, which answers what to confirm, and then runs as a task that checks every file again.

  const STATES = [
    ["deleted", "Deleted here", "Was in sync on this machine, gone now. Still in the storage."],
    ["moved", "Moved here", "Moved or renamed here. The next sync moves it in the storage too, without uploading it again."],
    ["new_here", "New here", "Not in the storage yet."],
    ["changed_here", "Changed here", "Newer here than in the storage."],
    ["newer_there", "Newer in storage", "A sync downloads it."],
    ["conflict", "Conflict", "Both sides differ and it isn't clear which one is right. Left alone."],
    ["kept", "Storage only (kept)", "You chose to keep these in the storage only."],
    ["storage_new", "Storage only, never here", "Stored by another machine. A sync downloads it."],
    ["unknown", "Storage only, history unknown", "There's no record of whether it was ever on this machine. A sync downloads it."],
    ["moved_there", "Moved in storage", "Another machine moved it in the storage."],
    ["blocked", "Can't check", "Behind a linked folder or in one that can't be read. Left alone."],
    ["unlisted", "Folder not in the list", "Stored from a folder that isn't in your list: another machine's, or one you removed. Left alone."],
    ["in_sync", "In sync", "The same on both sides."],
  ];
  const STATE_LABEL = Object.fromEntries(STATES.map(([k, label]) => [k, label]));
  const DIFFERENCES = STATES.map(([k]) => k).filter(k => k !== "in_sync" && k !== "unlisted");
  const PAGE = 100;

  const count = (n, what) => `${n.toLocaleString()} ${what}${n === 1 ? "" : "s"}`;
  const date = t => t ? new Date(t * 1000).toLocaleDateString(undefined, { dateStyle: "medium" }) : "";

  function selectionResult(s) {
    const what = { delete: "deleted from the storage", keep: "kept in the storage only", restore: "restored" }[s.mode];
    return `${count(s.action_files, "file")} ${what}${s.not_done ? `, ${s.not_done} skipped` : ""}` +
      `${s.errors && s.errors.length ? `, ${s.errors.length} failed` : ""}${s.scan_started ? ", Stash scan started" : ""}` +
      `${s.left_objects ? `. ${s.left_objects} objects couldn't be deleted: run Clean up storage` : ""}`;
  }

  function driveWarning(warnings) {
    if (!warnings.length) return null;
    const lines = warnings.map(w =>
      w.kind === "folder" ? `Everything stored from the folder "${w.folder}" is missing (${count(w.files, "file")}).` :
      w.kind === "all" ? `All ${count(w.files, "stored file")}${w.root ? ` of ${w.root}` : ""} are missing here.` :
      `${w.files.toLocaleString()} of ${w.of.toLocaleString()} stored files${w.root ? ` of ${w.root}` : ""} are missing here.`);
    return el("div", { className: "mcs-alert", role: "alert" },
      el("b", null, "Is a drive not mounted?"),
      el("ul", null, lines.map(l => el("li", null, l))),
      "An unmounted drive looks just like deleted files. Check that before you delete anything from the storage.");
  }

  function openCompare() {
    const under = modal, back = document.activeElement;
    let states = null, folder = null, search = "", sort = "path", desc = false, page = 0;   // states null: all differences
    let data = null, asked = 0, timer = null, busy = false, closed = false;
    // all: everything the filter matches except `ids`; otherwise just `ids`
    let all = false, ids = new Set();

    const head = el("p", { className: "mcs-muted mcs-cmp-head", role: "status" });
    const warn = el("div");
    const chips = el("div", { className: "mcs-cmp-chips", role: "group", "aria-label": "Filter by state" });
    const searchBox = el("input", { type: "search", "aria-label": "Search paths", placeholder: "Search paths", autocomplete: "off", spellcheck: "false" });
    const folderBox = el("select", { "aria-label": "Folder" });
    const sortBox = el("select", { "aria-label": "Sort" }, [
      ["path", "Path"], ["size-desc", "Largest first"], ["size", "Smallest first"], ["date-desc", "Newest first"], ["date", "Oldest first"],
    ].map(([v, l]) => el("option", { value: v }, l)));
    const selected = el("span", { className: "mcs-cmp-selected", "aria-live": "polite" });
    const allBtn = el("button", { className: "mcs-btn", onclick: selectAll }, "Select all");
    const act = (action, label, title, cls) => el("button", { className: `mcs-btn ${cls || ""}`, title, onclick: () => prepare(action) }, label);
    const actions = [
      act("keep", "Keep in storage only", "Marks files as reviewed: they leave Deleted here and stay in the storage"),
      act("restore", "Restore selected", "Downloads just these files, then scans"),
      act("delete", "Delete from storage…", "Only files that aren't here any more", "mcs-btn-danger"),
    ];
    const ask = el("div", { className: "mcs-cmp-ask", role: "alertdialog", "aria-label": "Confirm", hidden: "" });
    const note = el("p", { className: "mcs-result", "aria-live": "polite" });
    const rows = el("div", { className: "mcs-cmp-rows" });
    const prev = el("button", { className: "mcs-btn", onclick: () => turn(-1) }, "‹ Previous");
    const next = el("button", { className: "mcs-btn", onclick: () => turn(1) }, "Next ›");
    const where = el("span", { className: "mcs-muted" });
    const refreshBtn = el("button", { className: "mcs-btn mcs-btn-primary", onclick: compare }, "Compare now");

    const filter = () => ({ states: states ? [states] : DIFFERENCES, search, folder });
    const picked = () => !data ? 0 : all ? data.total - ids.size : ids.size;
    const has = id => all !== ids.has(id);

    function clear() {
      all = false;
      ids = new Set();
      ask.hidden = true;
      ask.replaceChildren();
    }

    function say(text, kind) {
      note.className = `mcs-result${kind ? ` mcs-${kind}` : ""}`;
      note.textContent = text;
    }

    async function load() {
      const mine = ++asked;
      try {
        const d = await operation("compare_rows", { ...filter(), sort, desc, page, page_size: PAGE });
        if (mine !== asked || closed) return;
        if (!data || data.report !== d.report) clear();       // row numbers belong to one comparison
        data = d.report ? d : null;
        folderBox.hidden = !data || data.folders.length < 2;
        if (data) folderBox.replaceChildren(el("option", { value: "" }, "All folders"), ...data.folders.map(n => el("option", { value: n }, n)));
        folderBox.value = folder || "";
        if (data) page = d.page;
        draw();
      } catch (e) {
        if (mine === asked) say(`Couldn't read the comparison: ${e.message}`, "error");
      }
    }

    function draw() {
      head.textContent = data ? `Compared ${new Date(data.at * 1000).toLocaleString()} · ${data.folders.join(", ")}` :
        "No comparison yet. Comparing changes nothing, here or in the storage.";
      warn.replaceChildren(...(data ? [
        driveWarning(data.warnings),
        data.linked.length ? el("p", { className: "mcs-warn" }, `Linked folders (symlinks) aren't followed, so their files aren't stored: ${data.linked.join(", ")}`) : null,
        data.unreadable.length ? el("p", { className: "mcs-warn" }, `These folders can't be read: ${data.unreadable.join(", ")}`) : null,
        data.history_known ? null : el("p", { className: "mcs-warn" }, "There's no record of earlier syncs in at least one folder, so nothing can be called deleted there. A sync downloads every file that's only in the storage."),
      ].filter(Boolean) : []));
      const counts = data ? data.counts : {};
      const sum = keys => keys.reduce((n, k) => n + (counts[k] ? counts[k].files : 0), 0);
      const chip = (key, label, n, title) => el("button", {
        className: "mcs-cmp-chip", "aria-pressed": String(states === key), title, "data-state": key || "differences",
        onclick: () => { states = key; page = 0; clear(); say(""); load(); },
      }, label, " ", el("b", null, n.toLocaleString()));
      chips.replaceChildren(...(data ? [chip(null, "All differences", sum(DIFFERENCES), "Everything that isn't in sync"),
        ...STATES.filter(([k]) => counts[k] || states === k || k === "deleted").map(([k, label, title]) =>
          chip(k, label, sum([k]), `${title}${counts[k] ? ` ${bytes(counts[k].bytes)}.` : ""}`))] : []));
      rows.replaceChildren(...(data ? data.rows.map(row) : []));
      if (data && !data.rows.length) rows.append(el("p", { className: "mcs-muted" }, search ? "Nothing matches." : "Nothing here."));
      const pages = data ? Math.max(1, Math.ceil(data.total / data.page_size)) : 1;
      where.textContent = data ? `Page ${page + 1} of ${pages} · ${count(data.total, "file")}, ${bytes(data.total_bytes)}` : "";
      prev.disabled = !data || page === 0;
      next.disabled = !data || page + 1 >= pages;
      bar();
    }

    function row(r) {
      const box = el("input", { type: "checkbox", "aria-label": `Select ${r.path}` });
      box.checked = has(r.id);
      box.addEventListener("change", () => {
        if (has(r.id) !== box.checked) ids.has(r.id) ? ids.delete(r.id) : ids.add(r.id);
        ask.hidden = true;
        bar();
      });
      const more = [bytes(r.size) + (r.stored_size != null ? ` (${bytes(r.stored_size)} in the storage)` : ""), date(r.mtime),
        r.since && r.state === "deleted" ? `missing since ${date(r.since)}` : "", r.why || ""].filter(Boolean).join(" · ");
      return el("label", { className: "mcs-cmp-row" }, box,
        el("span", { className: "mcs-cmp-path" }, r.from ? [el("span", { className: "mcs-muted" }, r.from), " → "] : null, r.path,
          el("span", { className: "mcs-cmp-more" }, more)),
        el("span", { className: `mcs-chip mcs-cmp-${r.state}` }, STATE_LABEL[r.state] || r.state));
    }

    function bar() {
      const n = picked();
      selected.textContent = n ? `${count(n, "file")} selected` : "Nothing selected";
      allBtn.textContent = n ? "Select none" : data && data.total ? `Select all ${data.total.toLocaleString()}` : "Select all";
      allBtn.disabled = busy || !data || !data.total;
      actions.forEach(b => { b.disabled = busy || !n; });
      refreshBtn.disabled = busy;
    }

    function selectAll() {
      const none = picked() > 0;
      clear();
      all = !none;
      draw();
    }

    function turn(by) {
      page += by;
      load().then(() => { rows.scrollTop = 0; });
    }

    // Start something and wait until its status file says it's done: another task of ours may run before it.
    async function run(modes, start, waiting) {
      busy = true;
      bar();
      say(waiting);
      const key = st => st ? `${st.started_at}-${st.run}` : "";
      const before = key(await fetchStatus());
      try {
        await start();
      } catch (e) {
        busy = false;
        bar();
        say(`Couldn't start: ${e.message}`, "error");
        return;
      }
      clearInterval(timer);
      timer = setInterval(async () => {
        const st = await fetchStatus();
        if (closed || !busy || !st || key(st) === before || !modes.includes(st.mode)) return;
        if (st.state === "running") return say(`${waiting} ${st.total ? `${st.done}/${st.total} ` : ""}${st.message || ""}`);
        clearInterval(timer);
        busy = false;
        const s = st.summary;
        if (st.error) say(`✗ ${st.error}`, "error");
        else if (s && s.action_files != null) {
          say(`✓ ${selectionResult(s)}.`, st.state === "done" ? "ok" : "error");
          const details = [list("Skipped", s.skipped_detail), list("Errors", s.errors)].filter(Boolean);
          note.append(...details);
        } else say("");
        clear();
        load();
      }, 1000);
    }

    function compare() {
      run(["compare"], () => runTask("Compare with storage"), "Comparing…");
    }

    async function prepare(action) {
      let d;
      try {
        d = await operation("compare_prepare", { report: data.report, action,
          ...(all ? { all: true, except: [...ids], ...filter() } : { ids: [...ids] }) });
      } catch (e) {
        return say(`✗ ${e.message}`, "error");
      }
      const not = { keep: "kept in the storage only: they're here, or kept already", restore: "restored: they're here already",
        delete: "deleted from the storage: only files that aren't here any more can be" }[action];
      const ignored = d.ignored ? `${count(d.ignored, "selected file")} can't be ${not}.` : "";
      if (!d.files) return say(ignored, "error");
      const go = args => {
        ask.hidden = true;
        const what = { keep: "Keeping files in storage only", restore: "Restoring files", delete: "Deleting files from storage" }[action];
        run([action, "apply_selection"], () => runWith(`Cold Storage: ${what.toLowerCase()}`, { mode: "apply_selection", token: d.token, ...args }), `${what}…`);
      };
      if (action === "keep" && !ignored) return go({});
      confirm(action, d, ignored, go);
    }

    function confirm(action, d, ignored, go) {
      say("");
      const amount = `${count(d.files, "file")} (${bytes(d.bytes)})`;
      const title = { keep: `Keep ${amount} in the storage only?`, restore: `Restore ${amount} to this machine?`,
        delete: `Delete ${amount} from the storage?` }[action];
      const checks = [];
      const check = text => {
        const box = el("input", { type: "checkbox" });
        box.addEventListener("change", () => { yes.disabled = checks.some(c => !c.checked); });
        checks.push(box);
        return el("label", { className: "mcs-check" }, box, " ", text);
      };
      const yes = el("button", { className: `mcs-btn ${action === "delete" ? "mcs-btn-danger" : "mcs-btn-primary"}`,
        onclick: () => { yes.disabled = true; go(action === "delete" ? { confirmed: true, drive_ok: d.warnings.length > 0 } : {}); } },
        { keep: "Keep", restore: "Restore", delete: `Delete ${count(d.files, "file")} for good` }[action]);
      ask.replaceChildren(...[
        el("b", null, title),
        ignored ? el("p", null, ignored) : null,
        action === "delete" ? el("p", null, "These files aren't in the local folder. The storage may hold the ONLY copy, and deleting it can't be undone.") : null,
        action === "delete" && d.unknown ? el("p", null, `${d.unknown.toLocaleString()} of them ${d.unknown === 1 ? "was" : "were"} never seen on this machine, or there's no record of it.`) : null,
        action === "delete" ? driveWarning(d.warnings) : null,
        action === "delete" ? check("Delete the only copy of these files") : null,
        action === "delete" && d.warnings.length ? check("Every drive is mounted: the missing files are really gone") : null,
        el("div", { className: "mcs-row" }, yes, el("button", { className: "mcs-btn", onclick: () => { ask.hidden = true; } }, "Cancel")),
      ].filter(Boolean));
      yes.disabled = checks.length > 0;
      ask.hidden = false;
      ask.scrollIntoView({ block: "nearest" });
      (checks[0] || yes).focus();
    }

    let typing = null;
    searchBox.addEventListener("input", () => {
      clearTimeout(typing);
      typing = setTimeout(() => { search = searchBox.value.trim(); page = 0; clear(); load(); }, 300);
    });
    folderBox.addEventListener("change", () => { folder = folderBox.value || null; page = 0; clear(); load(); });
    sortBox.addEventListener("change", () => {
      [sort, desc] = [sortBox.value.split("-")[0], sortBox.value.endsWith("-desc")];
      page = 0;
      load();
    });

    function close() {
      closed = true;
      clearInterval(timer);
      clearTimeout(typing);
      document.removeEventListener("keydown", keys, true);
      overlay.remove();
      if (under) under.inert = false;
      if (back && back.isConnected) back.focus();
    }

    function keys(e) {
      if (e.key !== "Escape") return;
      e.stopImmediatePropagation();      // closes this, not the window below
      if (ask.hidden) close();
      else ask.hidden = true;
    }

    const overlay = el("div", { className: "mcs-overlay", onclick: e => { if (e.target === overlay && ask.hidden) close(); } },
      el("div", { className: "mcs-modal mcs-cmp", role: "dialog", "aria-modal": "true", "aria-label": "Compare with storage" },
        el("div", { className: "mcs-header" },
          el("h3", null, "Compare with storage"),
          el("button", { className: "mcs-close", "aria-label": "Close", onclick: close }, "×")),
        el("div", { className: "mcs-cmp-top" }, refreshBtn, head),
        warn, chips,
        el("div", { className: "mcs-cmp-tools" }, searchBox, folderBox, sortBox),
        el("div", { className: "mcs-actions mcs-cmp-bar" }, allBtn, selected, actions),
        ask, note, rows,
        el("div", { className: "mcs-actions mcs-cmp-pages" }, prev, next, where)));
    document.addEventListener("keydown", keys, true);
    document.body.append(overlay);
    if (under) under.inert = true;
    draw();
    refreshBtn.focus();
    load().then(() => { if (!closed && !data && !note.textContent) compare(); });
  }

  let modal = null;
  let pollTimer = null;

  function closeModal() {
    clearInterval(pollTimer);
    pollTimer = null;
    if (modal) modal.remove();
    modal = null;
  }

  async function openModal() {
    if (modal) return;
    let ready = false, running = false, list = [], last = null;
    const launch = async (start, label) => {
      try {
        await start();
        note.textContent = `${label} started. Progress also shows in Stash's task queue.`;
        setTimeout(refresh, 1000);
      } catch (e) {
        note.textContent = `Couldn't start ${label}: ${e.message}`;
      }
    };
    const folderList = buildFolders((mode, name, label) => launch(() => runWith(`Cold Storage: ${label}`, { mode, folders: [name] }), label),
      l => { list = l; enable(); });
    const form = buildForm(ok => { ready = ok; enable(); }, folderList);
    const enable = () => {
      buttons.forEach((b, i) => { b.disabled = running || !ready || !ACTIONS[i].store && !list.some(f => f.on); });
      compareBtn.disabled = !ready || !list.length;
      folderList.lock(running || !ready);
    };
    const compareBtn = el("button", { className: "mcs-btn", title: "What differs between your folders and the storage, file by file", onclick: openCompare }, "Compare");
    const statusBox = el("div", { className: "mcs-status" }, "Loading…");
    const note = el("p", { className: "mcs-muted" });
    const buttons = ACTIONS.map(a => el("button", {
      className: `mcs-btn${a.primary ? " mcs-btn-primary" : ""}`, title: a.help,
      onclick: () => { if (!a.ask || window.confirm(a.ask)) launch(() => runTask(a.task), a.label); },
    }, a.label));
    const pick = more => buttons.filter((_, i) => !!ACTIONS[i].more === more);

    async function refresh() {
      const st = await fetchStatus();
      if (!modal) return;
      renderStatus(statusBox, st);
      running = !!st && st.state === "running" && Date.now() / 1000 - (st.updated_at || 0) < 600;
      enable();
      const now = st && `${st.run}-${st.state}`;
      if (last !== null && now !== last && !running) form.reload();
      last = now || "";
    }

    modal = el("div", { className: "mcs-overlay", onclick: e => { if (e.target === modal && !form.keep()) closeModal(); } },
      el("div", { className: "mcs-modal", role: "dialog", "aria-label": "Cold Storage" },
        el("div", { className: "mcs-header" },
          el("h3", null, "Cold Storage"),
          el("button", { className: "mcs-close", "aria-label": "Close", onclick: closeModal }, "×")),
        form.root, folderList.root,
        el("div", { className: "mcs-actions mcs-tasks" }, pick(false), compareBtn,
          el("details", { className: "mcs-more" }, el("summary", null, "More"), el("div", { className: "mcs-row" }, pick(true)))),
        note, statusBox));
    const opened = modal;
    document.addEventListener("keydown", function esc(e) {
      if (modal !== opened) document.removeEventListener("keydown", esc);
      else if (e.key === "Escape" && !form.keep()) closeModal();
    });
    document.body.append(modal);
    enable();
    form.load();
    await refresh();
    pollTimer = setInterval(refresh, 2000);
  }

  const NAV_ICON = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
    <path d="M12 2v6M9 5l3 3 3-3"></path>
    <path d="M5 11l7 3 7-3"></path>
    <path d="M5 11v7l7 3 7-3v-7"></path>
    <path d="M12 14v7"></path>
  </svg>`;

  // ── MRStash Hub ────────────────────────────────────────────────────────────
  // With MRStashHub installed this is an entry in the MRStash logo menu and no
  // navbar icon is drawn; without it the icon below opens the window.
  const HUB_ENTRY = {
    id: "coldstorage", label: "Cold Storage",
    description: "Keep library folders on your NAS, encrypted",
    icon: NAV_ICON, open: openModal, navButtonId: "mcs-nav-btn", order: 70,
  };
  (window.MRStashHubQueue = window.MRStashHubQueue || []).push(HUB_ENTRY);
  window.addEventListener("mrstash-hub-ready", () => {
    document.querySelectorAll("#mcs-nav-btn").forEach(e => e.remove());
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
    if (target.querySelector("#mcs-nav-btn")) return;
    document.querySelectorAll("#mcs-nav-btn").forEach(e => e.remove());
    const btn = document.createElement("button");
    btn.id = "mcs-nav-btn";
    btn.className = "mcs-nav-btn";
    btn.title = "Cold Storage";
    btn.innerHTML = NAV_ICON;
    btn.addEventListener("click", openModal);
    try {
      target.prepend(btn);
    } catch (e) {
      LOG("Nav button inject failed:", e);
    }
  }

  // Settings → Plugins: a button to the window instead of a list of settings.
  if (PluginApi && PluginApi.patch) {
    PluginApi.patch.instead("PluginSettings", function (props, ...rest) {
      const Original = rest[rest.length - 1];
      const React = PluginApi.React;
      if (props.pluginID !== PLUGIN_ID) return React.createElement(Original, props);
      return React.createElement("div", { className: "setting" },
        React.createElement("div", null,
          React.createElement("h3", null, "NAS, user, password and folders"),
          React.createElement("div", { className: "sub-heading" }, "Set up in the Cold Storage window.")),
        React.createElement("div", null,
          React.createElement("button", { type: "button", className: "btn btn-primary mcs-setup-btn", onClick: openModal }, "Set up Cold Storage")));
    });
  }

  setTimeout(injectNavButton, 800);
  if (PluginApi && PluginApi.Event) {
    PluginApi.Event.addEventListener("stash:location", () => setTimeout(injectNavButton, 300));
  }

  window.MRStashColdStorage = { open: openModal };
})();
