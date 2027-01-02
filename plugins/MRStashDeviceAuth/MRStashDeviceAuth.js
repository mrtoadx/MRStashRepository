/**
 * MRStashDeviceAuth — MRStashDeviceAuth.js  v0.18.0
 *
 * Changelog v0.18.0
 * -----------------
 * - Sidecar only: MRStashColdStorage's folder list and sync status in the plugin tools, for the phone apps.
 *   The "Plugin tools for headsets" description says so.
 *
 * Changelog v0.17.0
 * -----------------
 * - Sidecar only: MRStashSanitize's Organize in the plugin tools, for the phone apps.
 *   The "Plugin tools for headsets" description says so.
 *
 * Changelog v0.16.0
 * -----------------
 * - window.MRStashDeviceAuth: lets another MRStash plugin in the page
 *   (MRStashReaper) add scenes to the delete queue and open Pending Actions.
 *
 * Changelog v0.12.0
 * -----------------
 * - Sidecar only: MRStashSourcerer in the plugin tools (Civitai Info, Folder
 *   Tags rules, metadata look-up, collection sync) and a write-only endpoint for
 *   its Civitai API key, so the phone apps can set it; /graphql answers mask the
 *   key. No change in this window.
 *
 * Changelog v0.11.1
 * -----------------
 * - The window fits a phone screen (Stash opened from MR Stash for iPhone to
 *   approve a code): cards wrap so the code and the Approve / Deny / Revoke
 *   buttons drop onto their own line instead of being pushed out of the window
 *   (on a 320px screen Deny was cut off), tabs wrap, tighter padding below 576px.
 *   The MRStash menu showing no entries on phones was MRStashHub 1.0.0,
 *   which opened the menu below Stash's bottom navbar; fixed in MRStashHub 1.0.1.
 *
 * Changelog v0.11.0
 * -----------------
 * - Devices tab: a "Can approve pairings" switch per paired device (off by
 *   default). With it on, that device (the iPhone app) may approve or deny
 *   pairing requests itself, after a notification. Devices approved that way
 *   say who approved them; pending requests show when and from where.
 *
 * Changelog v0.10.1
 * -----------------
 * - Plugin tools: Transcode Scene accepts the "container" argument
 *   (MRStashTranscode 1.5.0+), so the iPhone app can convert a scene iOS
 *   can't play into an iOS-compatible .mp4.
 *
 * Changelog v0.10.0
 * -----------------
 * - Registers with MRStashHub: when that plugin is installed, DeviceAuth is
 *   an entry in the MRStash logo menu (sidecar status dot, pending badge)
 *   instead of having its own navbar icon.
 *
 * Changelog v0.9.0
 * ----------------
 * - Settings tab: "Plugin tools for headsets" (plugin_tools), which lets the
 *   headset's MR Stash button run the MRStash plugins through the sidecar.
 *
 * Changelog v0.8.0
 * ----------------
 * - Settings tab: share library storage with headsets, auto-approve delete
 *   requests (optionally deleting files when the headset didn't choose),
 *   auto-approve metadata edits. Stored by the sidecar in settings.json.
 *   Shows the library drives' used/free space as headsets would see it.
 * - Recently Resolved marks auto-approved actions.
 *
 * Changelog v0.7.0
 * ----------------
 * - Navbar icon shows a red count badge for pending pairing requests plus
 *   pending headset actions (polled from /summary every 5s).
 * - Modal gains a "Pending Actions" tab: review headset delete requests,
 *   select some/all, approve or deny, optionally deleting files from disk.
 *
 * Injected into Stash's web UI by the plugin system.
 *
 * Changelog v0.6.0
 * ----------------
 * - Device management UI is now an in-SPA React modal rather than an
 *   external HTML page on port 9997. All admin calls ride on a shared
 *   secret (X-Admin-Secret) that is only retrievable via an authenticated
 *   Stash session (/plugin/MRStashDeviceAuth/assets/admin_secret.json).
 * - The navbar icon is now a <button> that opens the modal. No more
 *   target="_blank" to the sidecar's own port.
 * - Self-healing health-check and "Start Sidecar" task triggering are
 *   unchanged.
 */

(function () {
    "use strict";

    const PLUGIN_ID            = "MRStashDeviceAuth";
    const PLUGIN_NAME          = "MRStashDeviceAuth"; // for asset paths
    const DEFAULT_SIDECAR_PORT = 9997;
    let   SIDECAR_BASE         = `http://${window.location.hostname}:${DEFAULT_SIDECAR_PORT}`;
    const HEALTH_INTERVAL_MS   = 15_000;
    const TASK_NAME            = "Start Sidecar";
    const GQL_URL              = "/graphql";

    // React handles (match the pattern StashTranscode uses)
    const PluginApi = window.PluginApi;
    const React     = window.React   || (PluginApi && PluginApi.React);
    const ReactDOM  = window.ReactDOM || (PluginApi && PluginApi.ReactDOM);
    const ce        = React ? React.createElement : null;

    // -------------------------------------------------------------------------
    // Utilities
    // -------------------------------------------------------------------------

    async function gql(query, variables = {}) {
        const res = await fetch(GQL_URL, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ query, variables }),
        });
        if (!res.ok) throw new Error(`GraphQL HTTP ${res.status}`);
        return res.json();
    }

    const sidecar = (path, opts = {}) => fetch(`${SIDECAR_BASE}${path}`, opts);

    /** Read sidecar_port from Stash plugin settings and rebuild SIDECAR_BASE. */
    async function loadPort() {
        try {
            const data      = await gql(`query { configuration { plugins } }`);
            const pluginCfg = data?.data?.configuration?.plugins;
            const settings  = pluginCfg?.[PLUGIN_ID] || pluginCfg?.[PLUGIN_NAME] || {};
            const port      = parseInt(settings?.sidecar_port, 10);
            if (port && port > 0 && port < 65536) {
                SIDECAR_BASE = `http://${window.location.hostname}:${port}`;
                console.info(`[${PLUGIN_ID}] Sidecar base URL: ${SIDECAR_BASE}`);
            }
        } catch (err) {
            console.warn(`[${PLUGIN_ID}] Could not read port setting:`, err);
        }
    }

    // -------------------------------------------------------------------------
    // Admin secret — fetched from a plugin asset path that is gated by
    // Stash's own auth. Unauthenticated LAN users can't read it.
    // -------------------------------------------------------------------------

    let ADMIN_SECRET = null;

    async function loadAdminSecret() {
        try {
            const res = await fetch(
                `/plugin/${PLUGIN_NAME}/assets/admin_secret.json?t=${Date.now()}`
            );
            if (res.ok) {
                const data = await res.json();
                ADMIN_SECRET = data?.secret || null;
            } else {
                console.warn(`[${PLUGIN_ID}] admin_secret.json HTTP ${res.status}`);
            }
        } catch (err) {
            console.warn(`[${PLUGIN_ID}] Could not load admin secret:`, err);
        }
    }

    /**
     * Fetch against the sidecar with the admin secret attached.
     * If the sidecar returns 401, reload the secret once and retry — handles
     * the case where the secret file was regenerated.
     */
    async function sidecarAdmin(path, opts = {}) {
        const buildHeaders = () => {
            const h = { ...(opts.headers || {}) };
            h["X-Admin-Secret"] = ADMIN_SECRET || "";
            if (opts.body && !h["Content-Type"]) {
                h["Content-Type"] = "application/json";
            }
            return h;
        };

        let res = await fetch(`${SIDECAR_BASE}${path}`, { ...opts, headers: buildHeaders() });
        if (res.status === 401) {
            await loadAdminSecret();
            res = await fetch(`${SIDECAR_BASE}${path}`, { ...opts, headers: buildHeaders() });
        }
        return res;
    }

    // -------------------------------------------------------------------------
    // Self-healing health check
    // -------------------------------------------------------------------------

    let sidecarRunning      = false;
    let startInFlight       = false;
    let triggerBackoffUntil = 0;

    async function checkHealth() {
        try {
            const res = await sidecar("/health", { signal: AbortSignal.timeout(2000) });
            sidecarRunning = res.ok;
        } catch {
            sidecarRunning = false;
        }

        if (!sidecarRunning && !startInFlight && Date.now() > triggerBackoffUntil) {
            console.info(`[${PLUGIN_ID}] Sidecar offline — triggering "${TASK_NAME}"`);
            triggerSidecarTask();
        }

        // If sidecar came back, make sure we have a fresh secret
        if (sidecarRunning && !ADMIN_SECRET) {
            loadAdminSecret();
        }

        updateNavIcon();
    }

    async function triggerSidecarTask() {
        startInFlight = true;
        try {
            const data    = await gql(`query { plugins { id tasks { name } } }`);
            const plugins = data?.data?.plugins ?? [];
            const plugin  =
                plugins.find((p) => p.id === PLUGIN_ID) ||
                plugins.find((p) => p.name === PLUGIN_NAME);

            if (!plugin) {
                console.warn(`[${PLUGIN_ID}] Plugin not found.`);
                triggerBackoffUntil = Date.now() + 60_000;
                return;
            }
            if (!plugin.tasks?.some((t) => t.name === TASK_NAME)) {
                console.warn(`[${PLUGIN_ID}] Task "${TASK_NAME}" not found.`);
                triggerBackoffUntil = Date.now() + 60_000;
                return;
            }
            await gql(
                `mutation Run($pid: ID!, $task: String!) {
                   runPluginTask(plugin_id: $pid, task_name: $task)
                 }`,
                { pid: plugin.id, task: TASK_NAME }
            );
            console.info(`[${PLUGIN_ID}] "${TASK_NAME}" triggered.`);
            setTimeout(async () => {
                startInFlight = false;
                await checkHealth();
                await loadAdminSecret();
            }, 5000);
        } catch (err) {
            console.error(`[${PLUGIN_ID}] Failed to trigger task:`, err);
            triggerBackoffUntil = Date.now() + 30_000;
            startInFlight = false;
        }
    }

    // -------------------------------------------------------------------------
    // Navbar icon
    // -------------------------------------------------------------------------

    let navIcon = null;

    // Pending counts for the navbar badge (pairing requests + queued actions).
    const SUMMARY_INTERVAL_MS = 5_000;
    let pendingCounts = { pending_pairings: 0, pending_actions: 0 };

    async function pollSummary() {
        if (!sidecarRunning) return;
        try {
            if (!ADMIN_SECRET) await loadAdminSecret();
            const res = await sidecarAdmin("/summary", { signal: AbortSignal.timeout(2000) });
            if (res.ok) pendingCounts = await res.json();
        } catch { /* keep last known counts */ }
        updateNavIcon();
    }

    function _pendingTotal() {
        return (pendingCounts.pending_pairings || 0) + (pendingCounts.pending_actions || 0);
    }

    const ICON_SVG = `<svg xmlns="http://www.w3.org/2000/svg" width="18" height="18"
        viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
      <path d="M12 2 L21.66 7 L21.66 17 L12 22 L2.34 17 L2.34 7 Z"/>
    </svg>`;

    const BASE_STYLE = [
        "display:inline-flex", "align-items:center", "justify-content:center",
        "width:2rem", "height:2rem", "border-radius:50%", "border:none",
        "background:transparent", "cursor:pointer",
        "transition:color .2s,background .15s", "margin-left:.25rem", "flex-shrink:0",
        "padding:0", "position:relative",
    ].join(";");

    const BADGE_STYLE = [
        "position:absolute", "top:-2px", "right:-4px",
        "min-width:16px", "height:16px", "padding:0 4px", "border-radius:8px",
        "background:#ef4444", "color:#fff", "font:700 10px/16px system-ui,sans-serif",
        "text-align:center", "pointer-events:none", "box-shadow:0 0 0 2px #202b33",
    ].join(";");

    function _iconColor() {
        if (sidecarRunning) return "#4ade80";
        if (startInFlight)  return "#facc15";
        return "#f87171";
    }

    function _iconTitle() {
        const base = "DeviceAuth — click to manage devices";
        let state = sidecarRunning ? "online" : (startInFlight ? "starting…" : "offline");
        const parts = [];
        const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;
        if (pendingCounts.pending_pairings) parts.push(plural(pendingCounts.pending_pairings, "pairing"));
        if (pendingCounts.pending_actions)  parts.push(plural(pendingCounts.pending_actions, "action"));
        if (parts.length) state += ` · ${parts.join(", ")} pending`;
        return `${base} (${state})`;
    }

    function _applyState(el) {
        // Write only what changed: this runs on every DOM mutation in Stash, and
        // rewriting the style attribute wiped the hover background mid-hover.
        const bg    = el.dataset.hover ? "rgba(255,255,255,.08)" : "transparent";
        const style = `${BASE_STYLE};color:${_iconColor()};background:${bg}`;
        const title = _iconTitle();
        if (el.getAttribute("style") !== style)      el.setAttribute("style", style);
        if (el.getAttribute("title") !== title)      el.setAttribute("title", title);
        if (el.getAttribute("aria-label") !== title) el.setAttribute("aria-label", title);

        // Only touch the DOM when the value changes: watchNavbar's
        // MutationObserver (childList+subtree on body) calls back into here,
        // so an unconditional textContent write would loop forever.
        const badge = el.querySelector(".sda-nav-badge");
        if (badge) {
            const n    = sidecarRunning ? _pendingTotal() : 0;
            const text = n > 99 ? "99+" : String(n);
            const disp = n > 0 ? "inline-block" : "none";
            if (badge.textContent !== text)   badge.textContent   = text;
            if (badge.style.display !== disp) badge.style.display = disp;
        }
    }

    function createNavIcon() {
        const b     = document.createElement("button");
        b.id        = "sda-nav-icon";
        b.type      = "button";
        b.innerHTML = ICON_SVG +
            `<span class="sda-nav-badge" style="${BADGE_STYLE};display:none"></span>`;
        _applyState(b);

        b.addEventListener("click", (e) => {
            e.preventDefault();
            openDeviceAuthModal();
        });
        b.addEventListener("mouseenter", () => { b.dataset.hover = "1"; _applyState(b); });
        b.addEventListener("mouseleave", () => { delete b.dataset.hover; _applyState(b); });

        return b;
    }

    // -------------------------------------------------------------------------
    // MRStash Hub
    // -------------------------------------------------------------------------
    // With the MRStashHub plugin installed, DeviceAuth is an entry in the
    // MRStash logo menu (status dot + pending badge) and draws no navbar icon of
    // its own. Without it, the icon above is used.

    const HUB_ENTRY = {
        id: "deviceauth", label: "Device Auth",
        description: "Pair headsets, review headset requests",
        icon: ICON_SVG, open: openDeviceAuthModal, navButtonId: "sda-nav-icon", order: 60,
    };
    let hubSent = "";

    function _hubState() {
        const n = sidecarRunning ? _pendingTotal() : 0;
        const text = sidecarRunning ? "online" : (startInFlight ? "starting…" : "offline");
        return { badge: n, status: { color: _iconColor(), text: `Sidecar ${text}` } };
    }

    function syncHub() {
        const state = _hubState();
        Object.assign(HUB_ENTRY, state); // read at registration if the hub loads later
        const key = JSON.stringify(state);
        if (!window.MRStashHub || key === hubSent) return;
        hubSent = key;
        window.MRStashHub.update(HUB_ENTRY.id, state);
    }

    Object.assign(HUB_ENTRY, _hubState());
    (window.MRStashHubQueue = window.MRStashHubQueue || []).push(HUB_ENTRY);
    window.addEventListener("mrstash-hub-ready", () => {
        document.getElementById("sda-nav-icon")?.remove();
        navIcon = null;
        syncHub();
    });

    function updateNavIcon() {
        if (window.MRStashHub) { syncHub(); return; }
        if (navIcon && document.contains(navIcon)) {
            _applyState(navIcon);
        }
    }

    function ensureNavIcon() {
        if (window.MRStashHub) { syncHub(); return; } // listed in the MRStash menu instead
        if (navIcon && document.contains(navIcon)) {
            _applyState(navIcon);
            return;
        }

        const navButtons = document.querySelector(".navbar-buttons");
        if (!navButtons) return;

        document.getElementById("sda-nav-icon")?.remove();
        navIcon = createNavIcon();
        navButtons.prepend(navIcon);
    }

    function watchNavbar() {
        ensureNavIcon();
        new MutationObserver(ensureNavIcon).observe(document.body, {
            childList: true,
            subtree:   true,
        });
    }

    // -------------------------------------------------------------------------
    // Modal — styles injected once
    // -------------------------------------------------------------------------

    function injectStyles() {
        if (document.getElementById("sda-modal-styles")) return;
        const style = document.createElement("style");
        style.id = "sda-modal-styles";
        style.textContent = `
        .sda-modal-overlay {
            position: fixed; inset: 0;
            background: rgba(0,0,0,0.72);
            display: flex; align-items: center; justify-content: center;
            z-index: 10000;
            backdrop-filter: blur(3px);
        }
        .sda-modal-box {
            background: #18181f;
            border: 1px solid #2a2a38;
            border-radius: 10px;
            width: min(720px, 94vw);
            max-height: 88vh;
            max-height: 88dvh;
            overflow-y: auto;
            color: #d4d4d8;
            font-family: system-ui, -apple-system, sans-serif;
            padding: 1.5rem 1.75rem 1.75rem;
            box-shadow: 0 20px 60px rgba(0,0,0,0.5);
        }
        .sda-modal-header {
            display: flex; align-items: center; justify-content: space-between;
            margin-bottom: 0.25rem;
        }
        .sda-modal-header h2 {
            margin: 0; font-size: 1.25rem; font-weight: 700; color: #fff;
        }
        .sda-modal-close {
            background: transparent; border: none; color: #71717a;
            font-size: 1.25rem; cursor: pointer; padding: 0.25rem 0.5rem;
            line-height: 1; border-radius: 4px;
        }
        .sda-modal-close:hover { color: #fff; background: rgba(255,255,255,0.06); }
        .sda-subtitle {
            color: #71717a; font-size: 0.85rem; margin-bottom: 1.5rem;
        }
        .sda-section-label {
            font-size: 0.7rem; font-weight: 600; letter-spacing: 0.1em;
            text-transform: uppercase; color: #71717a;
            margin: 1.25rem 0 0.6rem;
        }
        .sda-card {
            background: #0e0e12;
            border: 1px solid #2a2a38;
            border-radius: 8px;
            padding: 0.75rem 1rem;
            margin-bottom: 0.5rem;
            display: flex; align-items: center; justify-content: space-between;
            flex-wrap: wrap; gap: 0.75rem;
        }
        .sda-card-info strong { color: #fff; font-size: 0.9rem; display: block; }
        .sda-card-info small { color: #71717a; font-size: 0.75rem; display: block; margin-top: 0.15rem; }
        .sda-code {
            font-family: 'Cascadia Code', 'Fira Mono', monospace;
            font-size: 1.35rem; font-weight: 700; letter-spacing: 0.2em;
            color: #7c6af7; background: #1e1b38;
            padding: 0.25rem 0.7rem; border-radius: 5px;
            flex-shrink: 0;
        }
        .sda-actions { display: flex; gap: 0.4rem; flex-shrink: 0; margin-left: auto; }
        .sda-btn {
            border: none; border-radius: 5px;
            padding: 0.4rem 0.85rem; font-size: 0.78rem; font-weight: 600;
            cursor: pointer; transition: opacity 0.15s;
        }
        .sda-btn:hover { opacity: 0.85; }
        .sda-btn:disabled { opacity: 0.4; cursor: not-allowed; }
        .sda-btn-approve { background: #7c6af7; color: #fff; }
        .sda-btn-deny { background: #2a2a38; color: #d4d4d8; }
        .sda-btn-revoke {
            background: #3b1a1a; color: #e06c75; border: 1px solid #5c2626;
        }
        .sda-empty {
            color: #52525b; font-size: 0.82rem; padding: 0.5rem 0 0.25rem;
            font-style: italic;
        }
        .sda-status-banner {
            padding: 0.6rem 0.85rem; border-radius: 6px;
            font-size: 0.8rem; margin-bottom: 1rem;
        }
        .sda-status-banner.error {
            background: rgba(224, 108, 117, 0.1);
            border: 1px solid rgba(224, 108, 117, 0.3);
            color: #e06c75;
        }
        .sda-status-banner.offline {
            background: rgba(250, 204, 21, 0.08);
            border: 1px solid rgba(250, 204, 21, 0.3);
            color: #facc15;
        }
        .sda-dot {
            width: 7px; height: 7px; border-radius: 50%;
            display: inline-block; margin-right: 0.4rem;
        }
        .sda-dot.online { background: #4ade80; animation: sdaPulse 2s infinite; }
        .sda-dot.offline { background: #f87171; }
        .sda-dot.starting { background: #facc15; animation: sdaPulse 1s infinite; }
        @keyframes sdaPulse { 0%,100% { opacity: 1; } 50% { opacity: 0.4; } }

        .sda-tabs { display: flex; flex-wrap: wrap; gap: 0.25rem; border-bottom: 1px solid #2a2a38; margin-bottom: 0.5rem; }
        .sda-tab {
            background: transparent; border: none; color: #a1a1aa;
            padding: 0.55rem 0.9rem; font-size: 0.85rem; font-weight: 600;
            cursor: pointer; border-bottom: 2px solid transparent; margin-bottom: -1px;
        }
        .sda-tab:hover { color: #fff; }
        .sda-tab.active { color: #fff; border-bottom-color: #7c6af7; }
        .sda-tab-count {
            display: inline-block; min-width: 18px; padding: 0 5px; margin-left: 0.4rem;
            border-radius: 9px; background: #ef4444; color: #fff;
            font-size: 0.7rem; line-height: 18px; text-align: center;
        }
        .sda-toolbar {
            display: flex; align-items: center; gap: 0.75rem; flex-wrap: wrap;
            padding: 0.6rem 0; margin-bottom: 0.25rem;
        }
        .sda-toolbar .sda-spacer { flex: 1; }
        .sda-check { display: inline-flex; align-items: center; gap: 0.4rem; font-size: 0.8rem; cursor: pointer; }
        .sda-check input { accent-color: #7c6af7; width: 15px; height: 15px; cursor: pointer; }
        .sda-check.danger { color: #e06c75; }
        .sda-card.selectable { cursor: pointer; justify-content: flex-start; }
        .sda-card.selected { border-color: #7c6af7; background: #15132a; }
        /* Grows to fill the row; below 12rem the code and buttons wrap onto
           the next line instead of being pushed out of the window. */
        .sda-card-info { flex: 1 1 12rem; min-width: 0; }
        .sda-card-info a { color: #fff; text-decoration: none; }
        .sda-card-info a:hover { text-decoration: underline; }
        .sda-path {
            font-family: 'Cascadia Code', 'Fira Mono', monospace; font-size: 0.7rem;
            color: #52525b; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
        }
        .sda-reason { color: #a1a1aa; font-size: 0.75rem; font-style: italic; margin-top: 0.2rem; }
        .sda-intent { font-size: 0.75rem; margin-top: 0.2rem; color: #d4d4d8; }
        .sda-intent .danger { color: #f87171; font-weight: 600; }
        .sda-warn { color: #fbbf24; font-size: 0.75rem; margin-top: 0.2rem; }
        .sda-btn-danger { background: #b91c1c; color: #fff; }
        .sda-pill {
            font-size: 0.68rem; font-weight: 700; text-transform: uppercase; letter-spacing: 0.05em;
            padding: 0.15rem 0.5rem; border-radius: 4px; flex-shrink: 0;
        }
        .sda-changes { margin: 6px 0 0; padding-left: 18px; font-size: 12px; opacity: .9; }
        .sda-changes li { margin: 1px 0; word-break: break-word; }
        .sda-confirm-overlay { z-index: 10001; }
        .sda-confirm-box { width: min(460px, 90vw); }
        .sda-confirm-box h3 { margin: 0 0 0.75rem; color: #fff; font-size: 1.05rem; }
        .sda-confirm-box p { margin: 0 0 0.5rem; font-size: 0.85rem; line-height: 1.45; }
        .sda-confirm-actions { justify-content: flex-end; margin-top: 1.25rem; }
        .sda-confirm-actions .sda-btn { padding: 0.55rem 1.1rem; font-size: 0.85rem; }
        .sda-pill.approved  { background: rgba(74,222,128,.12); color: #4ade80; }
        .sda-pill.denied, .sda-pill.cancelled { background: #2a2a38; color: #a1a1aa; }
        .sda-pill.failed    { background: rgba(224,108,117,.15); color: #e06c75; }
        .sda-pill.auto      { background: rgba(124,106,247,.15); color: #a99cff; margin-right: 0.35rem; }

        .sda-setting { cursor: pointer; justify-content: flex-start; align-items: flex-start; }
        .sda-setting.nested { margin-left: 1.75rem; }
        .sda-setting.disabled { opacity: 0.45; cursor: not-allowed; }
        .sda-setting .sda-card-info small { line-height: 1.4; }
        .sda-switch { position: relative; width: 36px; height: 20px; flex-shrink: 0; margin-top: 2px; }
        .sda-switch input { opacity: 0; width: 0; height: 0; position: absolute; }
        .sda-switch span {
            position: absolute; inset: 0; border-radius: 10px; background: #2a2a38;
            transition: background .15s;
        }
        .sda-switch span::before {
            content: ""; position: absolute; left: 3px; top: 3px; width: 14px; height: 14px;
            border-radius: 50%; background: #a1a1aa; transition: transform .15s, background .15s;
        }
        .sda-switch input:checked + span { background: #7c6af7; }
        .sda-switch input:checked + span::before { transform: translateX(16px); background: #fff; }
        .sda-switch.danger input:checked + span { background: #b91c1c; }
        .sda-drive { display: block; }
        .sda-drive-head { display: flex; justify-content: space-between; gap: 0.75rem; font-size: 0.85rem; }
        .sda-drive-head strong { color: #fff; }
        .sda-drive-head span { color: #a1a1aa; white-space: nowrap; }
        .sda-bar { height: 8px; border-radius: 4px; background: #2a2a38; overflow: hidden; margin: 0.45rem 0 0.3rem; }
        .sda-bar div { height: 100%; border-radius: 4px; background: #4ade80; }
        .sda-bar div.warn { background: #fbbf24; }
        .sda-bar div.full { background: #ef4444; }

        /* Phones (Stash opened from MR Stash for iPhone to approve a code). */
        @media (max-width: 575.98px) {
            .sda-modal-box { width: 96vw; max-height: 92vh; max-height: 92dvh; padding: 1rem 1rem 1.25rem; }
            .sda-subtitle { margin-bottom: 1rem; }
            .sda-tab { padding: 0.5rem 0.6rem; }
            .sda-card { padding: 0.65rem 0.75rem; }
            .sda-code { font-size: 1.2rem; letter-spacing: 0.15em; }
        }
        `;
        document.head.appendChild(style);
    }

    // -------------------------------------------------------------------------
    // Modal — React component
    // -------------------------------------------------------------------------

    function DeviceAuthModal({ onClose, initialTab }) {
        const { useState, useEffect, useRef } = React;
        const [pending, setPending]   = useState([]);
        const [devicesList, setDevs]  = useState([]);
        const [error, setError]       = useState(null);
        const [loading, setLoading]   = useState(true);
        const [online, setOnline]     = useState(sidecarRunning);
        const [tab, setTab]           = useState(initialTab || "devices");
        const [actionsList, setActs]  = useState([]);
        const [selected, setSelected] = useState(() => new Set());
        const [deleteFile, setDelFile] = useState(false);
        const [resolving, setResolving] = useState(false);
        const [cfg, setCfg]           = useState(null);   // GET /settings, null until loaded
        const [cfgMissing, setCfgMissing] = useState(false); // sidecar too old for /settings
        const cfgSeq = useRef(0);   // bumps on each save so a refresh in flight can't undo a toggle

        // In-page confirm instead of window.confirm(): embedded browsers (e.g. the
        // headset's Vuplex web view) don't show native dialogs, so confirm() there
        // silently returned false and Revoke/Approve did nothing.
        const [ask, setAsk] = useState(null);   // { title, lines, okLabel, danger, done }
        const askConfirm = (title, lines, okLabel, danger = false) =>
            new Promise((done) => setAsk({ title, lines, okLabel, danger, done }));
        const answer = (ok) => { if (ask) ask.done(ok); setAsk(null); };
        const busyRef = useRef(false);
        const rootRef = useRef(null);

        // True while the user has text selected inside the modal. The timer
        // poll skips then (refreshes after the user's own actions still run): React patches changed text in place, and a
        // rewritten text node (expiry countdown, "Last seen", drive free space)
        // collapses a selection that starts or ends in it. Updates resume on
        // the first poll after the selection is cleared.
        function selectingInModal() {
            const sel = window.getSelection && window.getSelection();
            if (!sel || sel.isCollapsed || !rootRef.current) return false;
            return rootRef.current.contains(sel.anchorNode) || rootRef.current.contains(sel.focusNode);
        }

        async function refresh() {
            if (busyRef.current) return;
            busyRef.current = true;
            try {
                // quick health ping so we can show an offline banner
                let healthy = false;
                try {
                    const h = await sidecar("/health", { signal: AbortSignal.timeout(2000) });
                    healthy = h.ok;
                } catch {}
                setOnline(healthy);
                if (!healthy) {
                    setError("Sidecar is offline. Self-healing will retry shortly.");
                    setLoading(false);
                    return;
                }

                if (!ADMIN_SECRET) await loadAdminSecret();

                const seq = cfgSeq.current;
                const [pRes, dRes, aRes, sRes] = await Promise.all([
                    sidecarAdmin("/pending"),
                    sidecarAdmin("/devices"),
                    sidecarAdmin("/actions?status=all"),
                    sidecarAdmin("/settings").catch(() => null),
                ]);
                if ([pRes, dRes, aRes].some((r) => r.status === 401)) {
                    setError("Admin auth failed. Try closing and reopening the modal.");
                    setLoading(false);
                    return;
                }
                if (!pRes.ok || !dRes.ok) {
                    setError(`Sidecar error (pending=${pRes.status}, devices=${dRes.status})`);
                    setLoading(false);
                    return;
                }
                const pendingJson = await pRes.json();
                setPending(pendingJson);
                setDevs(await dRes.json());

                // Older sidecars don't have /actions — treat as empty rather than erroring.
                const acts = aRes.ok ? ((await aRes.json()).actions || []) : [];
                if (sRes && sRes.ok) {
                    const sj = await sRes.json();
                    if (seq === cfgSeq.current) setCfg(sj);
                    setCfgMissing(false);
                } else if (sRes && sRes.status === 404) {
                    setCfgMissing(true);
                }
                setActs(acts);
                const stillPending = new Set(acts.filter((a) => a.status === "pending").map((a) => a.id));
                setSelected((prev) => new Set([...prev].filter((id) => stillPending.has(id))));

                pendingCounts = {
                    pending_pairings: pendingJson.length,
                    pending_actions:  stillPending.size,
                };
                updateNavIcon();
                setError(null);
            } catch (e) {
                setError(e.message || String(e));
            } finally {
                setLoading(false);
                busyRef.current = false;
            }
        }

        useEffect(() => {
            document.body.style.overflow = "hidden";
            refresh();
            const iv = setInterval(() => { if (!selectingInModal()) refresh(); }, 3000);
            return () => {
                clearInterval(iv);
                document.body.style.overflow = "";
            };
        }, []);

        async function approve(code) {
            try {
                const res = await sidecarAdmin("/pair/approve", {
                    method: "POST",
                    body: JSON.stringify({ code }),
                });
                if (!res.ok) {
                    const j = await res.json().catch(() => ({}));
                    setError(j.error || `Approve failed (${res.status})`);
                }
            } catch (e) { setError(e.message); }
            refresh();
        }

        async function deny(code) {
            try {
                await sidecarAdmin("/pair/deny", {
                    method: "POST",
                    body: JSON.stringify({ code }),
                });
            } catch (e) { setError(e.message); }
            refresh();
        }

        async function setApprover(d, value) {
            if (value && !(await askConfirm(
                `Let "${d.device_name}" approve pairing requests?`,
                ["It will be notified of new pairing requests and can approve them, which gives the new device the same access to your library.",
                 "Only turn this on for your own phone."],
                "Turn on", false))) return;
            setDevs((list) => list.map((x) => x.token_id === d.token_id ? { ...x, can_approve: value } : x));
            try {
                const res = await sidecarAdmin("/devices/approver", {
                    method: "POST",
                    body: JSON.stringify({ token_id: d.token_id, can_approve: value }),
                });
                if (!res.ok) {
                    const j = await res.json().catch(() => ({}));
                    setError(j.error || `Saving failed (${res.status}). Is the sidecar up to date?`);
                }
            } catch (e) { setError(e.message); }
            refresh();
        }

        async function revoke(tokenId, name) {
            if (!(await askConfirm(`Revoke "${name}"?`, ["It will need to pair again."], "Revoke", true))) return;
            try {
                await sidecarAdmin("/revoke", {
                    method: "POST",
                    body: JSON.stringify({ token_id: tokenId }),
                });
            } catch (e) { setError(e.message); }
            refresh();
        }

        // ── Pending actions ────────────────────────────────────────────────
        const pendingActions  = actionsList.filter((a) => a.status === "pending" || a.status === "processing");
        const resolvedActions = actionsList.filter((a) => !pendingActions.includes(a)).slice(0, 15);
        const selectable      = pendingActions.filter((a) => a.status === "pending");
        const allSelected     = selectable.length > 0 && selectable.every((a) => selected.has(a.id));

        function toggle(id) {
            setSelected((prev) => {
                const next = new Set(prev);
                next.has(id) ? next.delete(id) : next.add(id);
                return next;
            });
        }

        function toggleAll() {
            setSelected(allSelected ? new Set() : new Set(selectable.map((a) => a.id)));
        }

        // A request may carry the device's own choice (Duplicate Manager);
        // the toolbar checkbox only decides for requests that don't.
        const effectiveDeleteFile = (a) =>
            a.requested_delete_file === true || a.requested_delete_file === false
                ? a.requested_delete_file : deleteFile;

        async function resolve(ids, decision) {
            if (!ids.length) return;
            if (decision === "approve") {
                const chosen  = actionsList.filter((a) => ids.includes(a.id));
                const deletes = chosen.filter((a) => a.type !== "update_scene");
                const nDelete = deletes.filter(effectiveDeleteFile).length;
                const nRemove = deletes.length - nDelete;
                const nMerge  = deletes.filter((a) => a.merge_into).length;
                const nEdit   = chosen.length - deletes.length;
                const sc = (n) => `${n} scene${n === 1 ? "" : "s"}`;
                const lines = [];
                if (nDelete) lines.push(`• Delete ${sc(nDelete)} from Stash AND permanently delete the file(s) from disk. This cannot be undone.`);
                if (nRemove) lines.push(`• Remove ${sc(nRemove)} from the Stash library. Files stay on disk; a rescan will re-import them.`);
                if (nMerge)  lines.push(`• Merge tags/performers of ${sc(nMerge)} into the kept copy.`);
                if (nEdit)   lines.push(`• Apply ${nEdit} metadata edit${nEdit === 1 ? "" : "s"} (new studios/performers/groups/tags they name are created).`);
                if (!(await askConfirm("Approve?", lines, "Approve", nDelete > 0))) return;
            }
            setResolving(true);
            try {
                const res = await sidecarAdmin("/actions/resolve", {
                    method: "POST",
                    body: JSON.stringify({ ids, decision, delete_file: deleteFile }),
                });
                const j = await res.json().catch(() => ({}));
                if (!res.ok) {
                    setError(j.error || `Resolve failed (${res.status})`);
                } else {
                    const failed = (j.results || []).filter((r) => r.status === "failed");
                    // Still in the requesting device's undo window (sidecar 0.14.0): left pending.
                    const held = (j.results || []).filter((r) => r.status === "pending" && r.error);
                    if (failed.length) {
                        setError(`${failed.length} action(s) failed: ${failed.map((f) => f.error).join("; ")}`);
                    } else if (held.length) {
                        setError(`${held.length} request(s) not approved yet: ${held[0].error}`);
                    }
                }
            } catch (e) { setError(e.message); }
            setResolving(false);
            setSelected(new Set());
            refresh();
        }

        // ── Settings ───────────────────────────────────────────────────────
        async function saveSetting(key, value) {
            if (value && key === "auto_approve_delete" && !(await askConfirm(
                "Auto-approve delete requests?",
                ["Delete requests from paired headsets will run as soon as they arrive, without showing up here first.",
                 "A request that asks to delete the file from disk deletes it permanently."],
                "Turn on", true))) return;
            if (value && key === "auto_delete_files" && !(await askConfirm(
                "Delete files when the headset doesn't say?",
                ["Auto-approved deletes that don't state a preference will delete the video file from disk, not just remove the scene from Stash. This cannot be undone."],
                "Turn on", true))) return;
            cfgSeq.current++;
            setCfg((c) => c && { ...c, settings: { ...c.settings, [key]: value } });
            try {
                const res = await sidecarAdmin("/settings", {
                    method: "POST",
                    body: JSON.stringify({ [key]: value }),
                });
                const j = await res.json().catch(() => ({}));
                if (!res.ok) setError(j.error || `Saving setting failed (${res.status})`);
            } catch (e) { setError(e.message); }
            cfgSeq.current++;
            refresh();
        }

        function settingRow(key, title, detail, opts = {}) {
            const on = !!cfg?.settings?.[key];
            const disabled = !cfg || opts.disabled;
            return ce("label", {
                key, className: `sda-card sda-setting${opts.nested ? " nested" : ""}${disabled ? " disabled" : ""}`,
            },
                ce("span", { className: `sda-switch${opts.danger ? " danger" : ""}` },
                    ce("input", {
                        type: "checkbox", checked: on, disabled,
                        onChange: (e) => saveSetting(key, e.target.checked),
                    }),
                    ce("span")
                ),
                ce("div", { className: "sda-card-info" },
                    ce("strong", null, title),
                    ce("small", null, detail)
                )
            );
        }

        function driveCard(d, i) {
            if (d.error) {
                return ce("div", { key: i, className: "sda-card sda-drive" },
                    ce("div", { className: "sda-drive-head" }, ce("strong", null, d.label)),
                    ce("div", { className: "sda-warn" }, `⚠ ${d.error}`));
            }
            // Reserved blocks count as taken (used + free < total), so this matches "free of total" and df.
            const pct = d.total ? Math.round((1 - d.free / d.total) * 100) : 0;
            return ce("div", { key: i, className: "sda-card sda-drive" },
                ce("div", { className: "sda-drive-head" },
                    ce("strong", null, d.label),
                    ce("span", null, `${fmtSize(d.free)} free of ${fmtSize(d.total)} · ${pct}% used`)),
                ce("div", { className: "sda-bar" },
                    ce("div", { className: pct >= 90 ? "full" : pct >= 75 ? "warn" : "", style: { width: `${pct}%` } })),
                ce("div", { className: "sda-path", title: (d.paths || []).join("\n") },
                    `Library: ${(d.paths || []).join(", ")}`)
            );
        }

        function renderSettingsTab() {
            if (cfgMissing) {
                return ce("div", { className: "sda-empty" },
                    "This sidecar is too old for settings. Update the MRStashDeviceAuth plugin and reload.");
            }
            if (!cfg) return ce("div", { className: "sda-empty" }, "Loading…");
            const autoDel = !!cfg.settings?.auto_approve_delete;
            const drives = cfg.storage || [];
            return ce(React.Fragment, null,
                ce("div", { className: "sda-section-label" }, "📤 What headsets can see"),
                settingRow("share_storage", "Share library storage",
                    "Headsets can show how full the drives holding your Stash library folders are " +
                    "(drive, used and free space, library folder paths). Off: they get nothing."),
                settingRow("plugin_tools", "Plugin tools for headsets",
                    "The MR Stash button in the headset's Stash Browser can run the MRStash plugins: Filename " +
                    "Sanitizer (renames and moves files; its Organize moves scenes into other folders), Folder Tags, VR Tagger, Duplicate Manager scans and " +
                    "Transcode (writes new files next to the originals). They can also change which folders Cold Storage " +
                    "backs up, and browse the folder names on this server to pick one. Headsets can also create tags and " +
                    "change tags on many items at once.", { danger: true }),
                ce("div", { className: "sda-section-label" }, "⚡ Skip the approval queue"),
                settingRow("auto_approve_delete", "Auto-approve delete requests",
                    "Delete requests from paired headsets run as soon as they arrive. A request that " +
                    "asks to delete the file deletes it from disk.", { danger: true }),
                settingRow("auto_delete_files", "…and delete the file when the headset doesn't say",
                    "Off: auto-approved deletes without a preference only remove the scene from Stash and " +
                    "keep the file. On: the file is deleted from disk too.",
                    { nested: true, danger: true, disabled: !autoDel }),
                settingRow("auto_approve_edits", "Auto-approve metadata edits",
                    "Title, details, date, studio, performers, groups and tag edits from headsets apply at once. " +
                    "New studios, performers, groups and tags they name are created."),
                ce("div", { className: "sda-section-label" },
                    `💾 Library storage${cfg.settings?.share_storage ? "" : " (not shared with headsets)"}`),
                cfg.storage_error
                    ? ce("div", { className: "sda-status-banner error" }, `Couldn't read storage: ${cfg.storage_error}`)
                    : drives.length === 0
                        ? ce("div", { className: "sda-empty" }, "No library folders found in Stash's settings.")
                        : drives.map(driveCard)
            );
        }

        function fmtSize(bytes) {
            if (!bytes) return "";
            const u = ["B", "KB", "MB", "GB", "TB"];
            let i = 0, n = bytes;
            while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
            return `${n.toFixed(n >= 10 || i === 0 ? 0 : 1)} ${u[i]}`;
        }

        const fmtTime = (iso) => (iso || "").slice(0, 16).replace("T", " ");

        function actionCard(a) {
            const isSel = selected.has(a.id);
            const isEdit = a.type === "update_scene";
            const who   = (a.requesters || []).map((r) => r.device_name).join(", ") || "unknown";
            const reasons = (a.requesters || []).filter((r) => r.reason);
            return ce("div", {
                key: a.id,
                className: `sda-card selectable${isSel ? " selected" : ""}`,
                onClick: () => a.status === "pending" && toggle(a.id),
            },
                ce("label", { className: "sda-check", onClick: (e) => e.stopPropagation() },
                    ce("input", {
                        type: "checkbox", checked: isSel,
                        disabled: a.status !== "pending" || resolving,
                        onChange: () => toggle(a.id),
                    })
                ),
                ce("div", { className: "sda-card-info" },
                    ce("strong", null,
                        isEdit ? "✏️ " : "🗑 ",
                        ce("a", {
                            href: `/scenes/${a.scene_id}`, target: "_blank", rel: "noopener",
                            onClick: (e) => e.stopPropagation(),
                        }, a.scene_title || `Scene ${a.scene_id}`)
                    ),
                    ce("small", null,
                        [a.studio, fmtSize(a.size), a.file_count > 1 ? `${a.file_count} files` : null,
                         `Requested by ${who}`, fmtTime(a.requested_at)]
                            .filter(Boolean).join(" · ")
                    ),
                    a.path && ce("div", { className: "sda-path", title: a.path }, a.path),
                    isEdit && ce("ul", { className: "sda-changes" },
                        (a.changes || []).map((line, i) => ce("li", { key: i }, line))),
                    !isEdit && ce("div", { className: "sda-intent" },
                        a.requested_delete_file === true
                            ? ce("span", { className: "danger" }, "Requested: delete file from disk")
                        : a.requested_delete_file === false
                            ? "Requested: remove from library (keep file)"
                            : `No preference: ${deleteFile ? "file will be deleted" : "file kept"} (toolbar checkbox)`,
                        a.merge_into && [" · then merge tags/performers into ",
                            ce("a", {
                                key: "m", href: `/scenes/${a.merge_into}`, target: "_blank", rel: "noopener",
                                onClick: (e) => e.stopPropagation(),
                            }, a.merge_into_title || `Scene ${a.merge_into}`)]
                    ),
                    reasons.map((r, i) => ce("div", { key: i, className: "sda-reason" },
                        `“${r.reason}” — ${r.device_name}`))
                ),
                a.status === "processing"
                    ? ce("span", { className: "sda-pill" }, "Working…")
                    : ce("div", { className: "sda-actions", onClick: (e) => e.stopPropagation() },
                        ce("button", {
                            className: `sda-btn ${isEdit ? "sda-btn-approve" : "sda-btn-danger"}`, disabled: resolving,
                            onClick: () => resolve([a.id], "approve"),
                        }, "Approve"),
                        ce("button", {
                            className: "sda-btn sda-btn-deny", disabled: resolving,
                            onClick: () => resolve([a.id], "deny"),
                        }, "Deny")
                    )
            );
        }

        function resolvedCard(a) {
            const who = (a.requesters || []).map((r) => r.device_name).join(", ");
            const detail = a.status === "approved"
                ? (a.type === "update_scene" ? "Edit applied"
                   : a.delete_file ? "Scene + file deleted" : "Removed from library (file kept)")
                : a.status === "failed" ? `Error: ${a.error}` : null;
            return ce("div", { key: a.id, className: "sda-card" },
                ce("div", { className: "sda-card-info" },
                    ce("strong", null, a.scene_title || `Scene ${a.scene_id}`),
                    ce("small", null,
                        [detail, a.status === "approved" && a.merge_into &&
                            `merged into ${a.merge_into_title || `scene ${a.merge_into}`}`,
                         who && `from ${who}`, fmtTime(a.resolved_at)].filter(Boolean).join(" · ")),
                    a.warning && ce("div", { className: "sda-warn" }, `⚠ ${a.warning}`)
                ),
                a.auto_approved && ce("span", { className: "sda-pill auto", title: "Approved by a Settings toggle" }, "auto"),
                ce("span", { className: `sda-pill ${a.status}` }, a.status)
            );
        }

        function renderActionsTab() {
            const selIds = [...selected];
            return [
                ce("div", { key: "tb", className: "sda-toolbar" },
                    ce("label", { className: "sda-check" },
                        ce("input", {
                            type: "checkbox", checked: allSelected,
                            disabled: !selectable.length || resolving, onChange: toggleAll,
                        }),
                        "Select all"
                    ),
                    ce("label", {
                        className: "sda-check danger",
                        title: "Off: scene is removed from Stash but the video stays on disk. " +
                               "On: the video file is deleted permanently.",
                    },
                        ce("input", {
                            type: "checkbox", checked: deleteFile,
                            onChange: (e) => setDelFile(e.target.checked),
                        }),
                        "Also delete files from disk (requests that didn't choose)"
                    ),
                    ce("span", { className: "sda-spacer" }),
                    ce("button", {
                        className: "sda-btn sda-btn-danger",
                        disabled: !selIds.length || resolving,
                        onClick: () => resolve(selIds, "approve"),
                    }, `Approve${selIds.length ? ` (${selIds.length})` : ""}`),
                    ce("button", {
                        className: "sda-btn sda-btn-deny",
                        disabled: !selIds.length || resolving,
                        onClick: () => resolve(selIds, "deny"),
                    }, `Deny${selIds.length ? ` (${selIds.length})` : ""}`)
                ),
                ce("div", { key: "pl", className: "sda-section-label" },
                    `⏳ Requests${pendingActions.length ? ` (${pendingActions.length})` : ""}`),
                loading ? ce("div", { key: "ld", className: "sda-empty" }, "Loading…") :
                pendingActions.length === 0
                    ? ce("div", { key: "em", className: "sda-empty" }, "Nothing waiting for review.")
                    : ce("div", { key: "pa" }, pendingActions.map(actionCard)),
                resolvedActions.length > 0 &&
                    ce("div", { key: "rl", className: "sda-section-label" }, "🕘 Recently Resolved"),
                resolvedActions.length > 0 && ce("div", { key: "ra" }, resolvedActions.map(resolvedCard)),
            ];
        }

        const statusDotClass = online ? "online" : (startInFlight ? "starting" : "offline");
        const statusText = online ? "Sidecar online" : (startInFlight ? "Starting…" : "Offline");

        const tabBtn = (id, label, count) =>
            ce("button", {
                className: `sda-tab${tab === id ? " active" : ""}`,
                onClick: () => setTab(id),
            }, label, count > 0 && ce("span", { className: "sda-tab-count" }, count));

        const confirmBox = ask && ce("div", {
            className: "sda-modal-overlay sda-confirm-overlay",
            onClick: (e) => { if (e.target === e.currentTarget) answer(false); },
            onKeyDown: (e) => { if (e.key === "Escape") answer(false); },
        },
            ce("div", { className: "sda-modal-box sda-confirm-box", role: "dialog", "aria-modal": "true" },
                ce("h3", null, ask.title),
                ask.lines.map((l, i) => ce("p", { key: i }, l)),
                ce("div", { className: "sda-actions sda-confirm-actions" },
                    ce("button", { className: "sda-btn sda-btn-deny", onClick: () => answer(false) }, "Cancel"),
                    ce("button", {
                        className: `sda-btn ${ask.danger ? "sda-btn-danger" : "sda-btn-approve"}`,
                        onClick: () => answer(true),
                        autoFocus: true,
                    }, ask.okLabel)
                )
            )
        );

        return ce("div", {
            className: "sda-modal-overlay",
            ref: rootRef,
            onClick: (e) => { if (e.target === e.currentTarget && !ask) onClose(); },
        },
            confirmBox,
            ce("div", { className: "sda-modal-box" },
                ce("div", { className: "sda-modal-header" },
                    ce("h2", null, "Device Authentication"),
                    ce("button", { className: "sda-modal-close", onClick: onClose, "aria-label": "Close" }, "✕")
                ),
                ce("div", { className: "sda-subtitle" },
                    ce("span", { className: `sda-dot ${statusDotClass}` }),
                    statusText,
                    " · Approve pairing requests, manage devices, review headset requests, and choose what headsets may do."
                ),

                error && ce("div", { className: "sda-status-banner error" }, error),
                !online && !error && ce("div", { className: "sda-status-banner offline" },
                    "Sidecar is offline. The UI will reconnect automatically once it's back up."
                ),

                ce("div", { className: "sda-tabs" },
                    tabBtn("devices", "Devices", pending.length),
                    tabBtn("actions", "Pending Actions", selectable.length),
                    tabBtn("settings", "Settings", 0)
                ),

                tab === "actions" && renderActionsTab(),
                tab === "settings" && renderSettingsTab(),

                tab === "devices" && ce(React.Fragment, null,
                ce("div", { className: "sda-section-label" },
                    `⏳ Pending Pairing Requests${pending.length ? ` (${pending.length})` : ""}`
                ),
                loading ? ce("div", { className: "sda-empty" }, "Loading…") :
                pending.length === 0
                    ? ce("div", { className: "sda-empty" }, "No pending requests.")
                    : pending.map((p) =>
                        ce("div", { key: p.code, className: "sda-card" },
                            ce("div", { className: "sda-card-info" },
                                ce("strong", null, p.device_name || "Unknown device"),
                                ce("small", null,
                                    `Expires in ${p.expires_in}s` +
                                    (p.requested_at ? ` · Asked ${new Date(p.requested_at).toLocaleTimeString()}` : "") +
                                    (p.ip ? ` · From ${p.ip}` : "")
                                )
                            ),
                            ce("div", { className: "sda-code" }, p.code),
                            ce("div", { className: "sda-actions" },
                                ce("button", {
                                    className: "sda-btn sda-btn-approve",
                                    onClick: () => approve(p.code),
                                }, "Approve"),
                                ce("button", {
                                    className: "sda-btn sda-btn-deny",
                                    onClick: () => deny(p.code),
                                }, "Deny")
                            )
                        )
                    ),

                ce("div", { className: "sda-section-label" },
                    `✅ Paired Devices${devicesList.length ? ` (${devicesList.length})` : ""}`
                ),
                loading ? ce("div", { className: "sda-empty" }, "Loading…") :
                devicesList.length === 0
                    ? ce("div", { className: "sda-empty" }, "No paired devices yet.")
                    : devicesList.map((d) =>
                        ce("div", { key: d.token_id, className: "sda-card" },
                            ce("div", { className: "sda-card-info" },
                                ce("strong", null, d.device_name || "Unnamed device"),
                                ce("small", null,
                                    `Paired ${(d.paired_at || "").slice(0, 10)}` +
                                    (d.last_seen ? ` · Last seen ${d.last_seen.slice(0, 16).replace("T", " ")}` : "") +
                                    ` · Token ${d.token_hint}` +
                                    (d.approved_by ? ` · Approved by ${d.approved_by}` : "")
                                ),
                                ce("label", { className: "sda-check", style: { marginTop: "0.35rem" }, title: "Get notified of pairing requests on this device and approve or deny them there (MR Stash for iPhone)." },
                                    ce("input", {
                                        type: "checkbox", checked: !!d.can_approve,
                                        onChange: (e) => setApprover(d, e.target.checked),
                                    }),
                                    "Can approve pairings"
                                )
                            ),
                            ce("div", { className: "sda-actions" },
                                ce("button", {
                                    className: "sda-btn sda-btn-revoke",
                                    onClick: () => revoke(d.token_id, d.device_name),
                                }, "Revoke")
                            )
                        )
                    )
                )
            )
        );
    }

    // -------------------------------------------------------------------------
    // Modal mount/unmount
    // -------------------------------------------------------------------------

    let _modalRoot = null;

    function openDeviceAuthModal(tab) {
        if (!React || !ReactDOM) {
            console.error(`[${PLUGIN_ID}] React/ReactDOM not available — cannot render modal.`);
            return;
        }
        injectStyles();
        if (!_modalRoot) {
            _modalRoot = document.createElement("div");
            _modalRoot.id = "sda-modal-root";
            document.body.appendChild(_modalRoot);
        }
        ReactDOM.render(
            ce(DeviceAuthModal, {
                onClose: closeDeviceAuthModal,
                initialTab: typeof tab === "string" ? tab : undefined, // may be a click event
            }),
            _modalRoot
        );
    }

    function closeDeviceAuthModal() {
        if (_modalRoot && ReactDOM) {
            ReactDOM.unmountComponentAtNode(_modalRoot);
        }
    }

    // -------------------------------------------------------------------------
    // For other MRStash plugins in this page (MRStashReaper)
    // -------------------------------------------------------------------------

    async function adminJson(path, opts) {
        await portReady;
        if (!ADMIN_SECRET) await loadAdminSecret();
        const res  = await sidecarAdmin(path, opts);
        const json = await res.json().catch(() => ({}));
        if (!res.ok) {
            const err = new Error(json.error || `Device Auth sidecar answered ${res.status}`);
            Object.assign(err, { status: res.status, code: json.code, autoDeleteFiles: json.auto_delete_files });
            throw err;
        }
        return json;
    }

    window.MRStashDeviceAuth = {
        /** {online, canQueue, autoApprove, autoDeleteFiles}; canQueue is false for a sidecar before 0.16.0. */
        async status() {
            try {
                const s = await adminJson("/summary", { signal: AbortSignal.timeout(4000) });
                return { online: true, canQueue: typeof s.auto_approve_delete === "boolean",
                         autoApprove: !!s.auto_approve_delete, autoDeleteFiles: !!s.auto_delete_files };
            } catch (err) {
                return { online: !!err.status, canQueue: false, autoApprove: false, autoDeleteFiles: false,
                         error: err.message };
            }
        },
        /** Every request the sidecar still remembers, newest first. */
        async listRequests() { return (await adminJson("/actions?status=all")).actions || []; },
        /**
         * Queue up to 200 scenes for deletion: {results: [{scene_id, status}], auto}.
         * Throws with code "auto_approve_on" unless confirmAuto ({delete_files}) says the
         * user was told they are deleted right away.
         */
        async requestDeletes(sceneIds, { source, reason, confirmAuto } = {}) {
            const out = await adminJson("/actions/request-batch", {
                method: "POST",
                body: JSON.stringify({ scene_ids: sceneIds, source, reason, confirm_auto: confirmAuto }),
            });
            pollSummary();
            return out;
        },
        openActions() { closeDeviceAuthModal(); openDeviceAuthModal("actions"); },
    };

    // -------------------------------------------------------------------------
    // Boot
    // -------------------------------------------------------------------------

    const portReady = loadPort();

    async function boot() {
        await portReady;
        await loadAdminSecret();  // best-effort; will be retried on demand
        watchNavbar();
        await checkHealth();
        await pollSummary();
        setInterval(checkHealth, HEALTH_INTERVAL_MS);
        setInterval(pollSummary, SUMMARY_INTERVAL_MS);
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", boot);
    } else {
        boot();
    }
})();