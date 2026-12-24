(function () {
  "use strict";

  // MRStash Cold Storage: a small window with the task buttons and the last run's status.
  // The work happens in the plugin's Python tasks; this only starts them and reads
  // /plugin/MRStashColdStorage/assets/coldstorage_status.json.

  const PLUGIN_ID = "MRStashColdStorage";
  const PluginApi = window.PluginApi;
  const LOG = (...a) => console.log("[MRStashColdStorage]", ...a);

  const ACTIONS = [
    { task: "Sync with storage", label: "Sync with storage", primary: true,
      help: "Upload new and changed files, download files new or newer in the storage." },
    { task: "Upload to storage", label: "Upload only", help: "Never changes local files." },
    { task: "Download from storage", label: "Download / restore", help: "Restores everything missing here, then scans." },
    { task: "Preview sync", label: "Preview", help: "What a sync would do, without changing anything." },
    { task: "Check storage", label: "Check", help: "Key file, dataset, manifest." },
    { task: "Verify stored files", label: "Verify", help: "Reads back every stored file. Slow." },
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
        "No run yet. Set Local folder, ZFS dataset and Key file under Settings → Plugins → MRStashColdStorage, then Check."));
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
      ["Local folder", s.local_dir],
      ["In storage", `${s.stored_files} files, ${bytes(s.stored_bytes)} → ${bytes(s.stored_compressed_bytes)} compressed`],
    ];
    if (s.upload != null) rows.push(["Plan", `${s.upload} to upload (${bytes(s.upload_bytes)}), ${s.download} to download (${bytes(s.download_bytes)}), ${s.same} in sync, ${s.kept_cold} kept in storage only, ${s.skipped} skipped`]);
    if (s.uploaded != null) rows.push(["Done", `${s.uploaded} uploaded, ${s.downloaded} downloaded${s.scan_started ? ", Stash scan started" : ""}`]);
    if (s.orphans != null) rows.push(["Unreferenced objects", String(s.orphans)]);
    if (s.storage_free_bytes != null) rows.push(["Free in storage", bytes(s.storage_free_bytes)]);
    if (s.damaged) rows.push(["Damaged", s.damaged.length ? s.damaged.join(", ") : "none"]);
    box.append(el("table", { className: "mcs-table" }, rows.map(([k, v]) => el("tr", null, el("th", null, k), el("td", null, v)))));
    if (s.mode === "preview" && s.pending) {
      box.append(list("Would upload", s.pending.upload), list("Would download", s.pending.download));
    }
    box.append(list("Downloaded", s.downloaded_paths), list("Skipped", s.skipped_detail), list("Errors", s.errors));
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

    async function refresh() {
      const st = await fetchStatus();
      if (!modal) return;
      renderStatus(statusBox, st);
      const running = st && st.state === "running" && Date.now() / 1000 - (st.updated_at || 0) < 600;
      buttons.forEach(b => { b.disabled = !!running; });
    }

    modal = el("div", { className: "mcs-overlay", onclick: e => { if (e.target === modal) closeModal(); } },
      el("div", { className: "mcs-modal", role: "dialog", "aria-label": "Cold Storage" },
        el("div", { className: "mcs-header" },
          el("h3", null, "Cold Storage"),
          el("button", { className: "mcs-close", "aria-label": "Close", onclick: closeModal }, "×")),
        el("div", { className: "mcs-actions" }, buttons),
        note, statusBox));
    document.addEventListener("keydown", function esc(e) {
      if (e.key === "Escape") { document.removeEventListener("keydown", esc); closeModal(); }
    });
    document.body.append(modal);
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
    description: "Sync a library folder with the encrypted ZFS cold store",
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

  setTimeout(injectNavButton, 800);
  if (PluginApi && PluginApi.Event) {
    PluginApi.Event.addEventListener("stash:location", () => setTimeout(injectNavButton, 300));
  }

  window.MRStashColdStorage = { open: openModal };
})();
