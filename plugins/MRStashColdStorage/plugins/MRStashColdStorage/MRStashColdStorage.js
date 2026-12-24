(function () {
  "use strict";

  // MRStash Cold Storage: one window with the NAS form (the same fields and buttons as GenHub's Cold storage
  // card), the task buttons and the last run's status. The work happens in the plugin's Python: the form talks to
  // it through runPluginOperation (settings, save, test, restore_key), the buttons start its tasks, and the status
  // is /plugin/MRStashColdStorage/assets/coldstorage_status.json.

  const PLUGIN_ID = "MRStashColdStorage";
  const PluginApi = window.PluginApi;
  const LOG = (...a) => console.log("[MRStashColdStorage]", ...a);

  const ACTIONS = [
    { task: "Sync with storage", label: "Sync now", primary: true,
      help: "Upload new and changed files, download files new or newer in the storage." },
    { task: "Preview sync", label: "Preview", help: "What a sync would do, without changing anything." },
    { task: "Download from storage", label: "Restore all", help: "Brings back every stored file missing here, then scans." },
    { task: "Upload to storage", label: "Upload only", more: true, help: "Never changes local files." },
    { task: "Check storage", label: "Check", more: true, help: "Connection, key, manifest, free space." },
    { task: "Verify stored files", label: "Verify", more: true, help: "Reads back every stored file. Slow." },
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
      ["Folder", s.local_dir],
      ...(s.storage ? [["Storage", s.storage]] : []),
      ["In storage", `${s.stored_files} files, ${bytes(s.stored_bytes)} → ${bytes(s.stored_compressed_bytes)} compressed`],
    ];
    if (s.upload != null) rows.push(["Plan", `${s.upload} to upload (${bytes(s.upload_bytes)}), ${s.download} to download (${bytes(s.download_bytes)}), ${s.same} in sync, ${s.kept_cold} kept in storage only, ${s.skipped} skipped`]);
    if (s.uploaded != null) rows.push(["Done", `${s.uploaded} uploaded, ${s.downloaded} downloaded${s.scan_started ? ", Stash scan started" : ""}`]);
    if (s.orphans != null) rows.push(["Unreferenced objects", String(s.orphans)]);
    if (s.storage_free_bytes != null) rows.push(["Free in storage", bytes(s.storage_free_bytes)]);
    if (s.damaged) rows.push(["Damaged", s.damaged.length ? s.damaged.join(", ") : "none"]);
    box.append(el("table", { className: "mcs-table" }, rows.map(([k, v]) => el("tr", null, el("th", null, k), el("td", null, v)))));
    const add = (...lists) => box.append(...lists.filter(Boolean));
    if (s.mode === "preview" && s.pending) {
      add(list("Would upload", s.pending.upload), list("Would download", s.pending.download));
    }
    add(list("Downloaded", s.downloaded_paths), list("Skipped", s.skipped_detail), list("Errors", s.errors));
  }

  // ── The form ───────────────────────────────────────────────────────────────
  // onReady(bool): is there a saved setup the tasks can run with?

  function buildForm(onReady) {
    const input = (attrs) => el("input", { autocomplete: "off", spellcheck: "false", ...attrs });
    const field = (label, control, chip) => el("label", { className: "mcs-field" },
      el("span", null, label, chip ? " " : null, chip), control);
    const check = (label, control) => el("label", { className: "mcs-check" }, control, " ", label);
    const box = () => el("input", { type: "checkbox" });

    const f = {
      nas_path: input({ placeholder: "\\\\192.168.1.20\\stash-cold" }),
      nas_user: input({ placeholder: "stash" }),
      local_dir: input({ placeholder: "/data/archive", list: "mcs-folders" }),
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
    const folders = el("datalist", { id: "mcs-folders" });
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
        field("Network path", f.nas_path), field("Folder to store", f.local_dir),
        field("User", f.nas_user), field("Password", password, pwChip)),
      folders,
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
      onReady(!!(s.local_dir && (s.nas_path ? d.password_set : s.zfs_dataset || s.storage_path)));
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
      folders.replaceChildren(...(await libraryFolders()).map(p => el("option", { value: p })));
    }

    // a recovery code still on screen, or typed settings, shouldn't vanish with a stray click
    return { root, load, keep: () => !recovery.hidden || dirty };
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
    let ready = false, running = false;
    const form = buildForm(ok => { ready = ok; enable(); });
    const enable = () => buttons.forEach(b => { b.disabled = running || !ready; });
    const statusBox = el("div", { className: "mcs-status" }, "Loading…");
    const note = el("p", { className: "mcs-muted" });
    const buttons = ACTIONS.map(a => el("button", {
      className: `mcs-btn${a.primary ? " mcs-btn-primary" : ""}`, title: a.help,
      onclick: async () => {
        try {
          await runTask(a.task);
          note.textContent = `${a.label} started. Progress also shows in Stash's task queue.`;
          setTimeout(refresh, 1000);
        } catch (e) {
          note.textContent = `Couldn't start ${a.label}: ${e.message}`;
        }
      },
    }, a.label));
    const pick = more => buttons.filter((_, i) => !!ACTIONS[i].more === more);

    async function refresh() {
      const st = await fetchStatus();
      if (!modal) return;
      renderStatus(statusBox, st);
      running = !!st && st.state === "running" && Date.now() / 1000 - (st.updated_at || 0) < 600;
      enable();
    }

    modal = el("div", { className: "mcs-overlay", onclick: e => { if (e.target === modal && !form.keep()) closeModal(); } },
      el("div", { className: "mcs-modal", role: "dialog", "aria-label": "Cold Storage" },
        el("div", { className: "mcs-header" },
          el("h3", null, "Cold Storage"),
          el("button", { className: "mcs-close", "aria-label": "Close", onclick: closeModal }, "×")),
        form.root,
        el("div", { className: "mcs-actions mcs-tasks" }, pick(false),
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
    description: "Keep a library folder on your NAS, encrypted",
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
          React.createElement("h3", null, "NAS, user, password and folder"),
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
