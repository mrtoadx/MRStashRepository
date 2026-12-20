(function () {
  "use strict";

  // MRStash Hub: one MRStash logo button in Stash's navbar. Its menu lists every
  // MRStash plugin that registered with it, and each entry opens that plugin's
  // own modal. Plugins that register hide their own navbar icon while the hub
  // is loaded, and keep it when the hub isn't installed.
  //
  // Registering (from any plugin, in any load order):
  //
  //   (window.MRStashHubQueue = window.MRStashHubQueue || []).push({
  //     id: "sanitize",              // unique, stable
  //     label: "Filename Sanitizer", // menu text
  //     description: "...",          // optional second line
  //     icon: "<svg ...>",           // optional inline SVG, drawn at 20px
  //     open: () => openModal(),     // required
  //     navButtonId: "ss-nav-btn",   // optional: the plugin's own icon, hidden while the hub runs
  //     order: 10,                   // optional sort key (lower first, then label)
  //     badge: 3,                    // optional count; also summed on the logo
  //     status: { color: "#4ade80", text: "online" }, // optional dot + tooltip
  //   });
  //   window.MRStashHub && window.MRStashHub.update("sanitize", { badge: 0 });
  //
  // Before the hub loads, MRStashHubQueue is a plain array; the hub drains it and
  // swaps in an object whose push() registers immediately. A plugin skips its own
  // icon when window.MRStashHub is set; the hub also hides each registered
  // navButtonId with CSS in case the plugin drew its icon before the hub loaded.

  const VERSION = "1.0.1";
  const LOG = (...a) => console.log("[MRStashHub]", ...a);
  const BTN_ID = "mrs-hub-btn";
  const MENU_ID = "mrs-hub-menu";
  const HIDE_STYLE_ID = "mrs-hub-hide";

  if (window.MRStashHub && window.MRStashHub.version) return; // loaded twice

  // Small drawing of the MRStash logo: 3D glasses, nose and moustache.
  const LOGO_SVG = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 26" width="30" height="24" aria-hidden="true">
    <path d="M3.5 6 L1.2 10 M28.5 6 L30.8 10" stroke="#000" stroke-width="2.8" stroke-linecap="round" fill="none"/>
    <path d="M3.5 6 L1.2 10 M28.5 6 L30.8 10" stroke="#2c3e63" stroke-width="1.4" stroke-linecap="round" fill="none"/>
    <rect x="3" y="3.5" width="26" height="10.5" rx="2.2" fill="#1e2b45" stroke="#000" stroke-width=".8"/>
    <rect x="5.2" y="5.6" width="8.6" height="6.4" rx="1.4" fill="#d6312f"/>
    <rect x="18.2" y="5.6" width="8.6" height="6.4" rx="1.4" fill="#3585c5"/>
    <path d="M16 6.5 C15 8.5 14.6 10.5 14.2 12.3 C12.6 12.9 12.6 15.9 14.6 16.3 C15.3 16.7 16.7 16.7 17.4 16.3 C19.4 15.9 19.4 12.9 17.8 12.3 C17.4 10.5 17 8.5 16 6.5Z" fill="#f6a96b" stroke="#000" stroke-width=".8"/>
    <path d="M16 15.9 C13.6 15 10.2 15.1 7.7 16.9 C5.7 18.4 4.3 20.6 1.8 21.3 C4.9 23.6 9.6 23.2 12.2 21.1 C13.9 19.7 15 18.8 16 18.6 C17 18.8 18.1 19.7 19.8 21.1 C22.4 23.2 27.1 23.6 30.2 21.3 C27.7 20.6 26.3 18.4 24.3 16.9 C21.8 15.1 18.4 15 16 15.9Z" fill="#7a4220" stroke="#000" stroke-width=".8"/>
  </svg>`;

  const DEFAULT_ICON = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="3"/></svg>`;

  // Plugins that expose an open() global but don't register themselves yet.
  // A real registration with the same id replaces the adapter.
  const ADAPTERS = [
    {
      id: "sourcerer", global: "MRStashSourcerer", navButtonId: "src-nav-btn",
      label: "Sourcerer", description: "Civitai Info and Folder Tags", order: 50,
      icon: `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 4V2"/><path d="M15 16v-2"/><path d="M8 9h2"/><path d="M20 9h2"/><path d="M17.8 11.8 19 13"/><path d="M15 9h.01"/><path d="M17.8 6.2 19 5"/><path d="m3 21 9-9"/><path d="M12.2 6.2 11 5"/></svg>`,
    },
  ];

  const entries = new Map();   // id -> entry
  let btn = null;
  let menu = null;
  let activeIndex = -1;

  // ── Registry ──────────────────────────────────────────────────────────────

  function normalise(e) {
    return {
      id: String(e.id),
      label: e.label || String(e.id),
      description: e.description || "",
      icon: e.icon || DEFAULT_ICON,
      open: e.open,
      navButtonId: e.navButtonId || "",
      order: typeof e.order === "number" ? e.order : 100,
      badge: Number(e.badge) || 0,
      status: e.status || null,
      adapter: !!e.adapter,
    };
  }

  function register(e) {
    if (!e || !e.id || typeof e.open !== "function") {
      LOG("Ignoring registration without id/open:", e);
      return false;
    }
    const prev = entries.get(String(e.id));
    if (prev && !prev.adapter && e.adapter) return false;
    entries.set(String(e.id), normalise(e));
    hideNavButtons();
    render();
    LOG("Registered", e.id);
    return true;
  }

  function update(id, patch) {
    const cur = entries.get(String(id));
    if (!cur || !patch) return false;
    const next = normalise(Object.assign({}, cur, patch, { id: cur.id }));
    entries.set(cur.id, next);
    if (patch.navButtonId !== undefined) hideNavButtons();
    render();
    return true;
  }

  function unregister(id) {
    const had = entries.delete(String(id));
    if (had) { hideNavButtons(); render(); }
    return had;
  }

  function sorted() {
    return [...entries.values()].sort((a, b) =>
      a.order - b.order || a.label.localeCompare(b.label));
  }

  // Registered plugins' own icons are redundant while the hub is here. CSS
  // covers icons drawn before the hub loaded or re-added by a plugin's observer.
  function hideNavButtons() {
    const ids = sorted().map(e => e.navButtonId).filter(Boolean);
    let style = document.getElementById(HIDE_STYLE_ID);
    if (!style) {
      style = document.createElement("style");
      style.id = HIDE_STYLE_ID;
      (document.head || document.documentElement).appendChild(style);
    }
    const css = ids.length
      ? ids.map(id => `#${cssEscape(id)}`).join(",") + "{display:none !important}"
      : "";
    if (style.textContent !== css) style.textContent = css;
  }

  function cssEscape(s) {
    return (window.CSS && CSS.escape) ? CSS.escape(s) : String(s).replace(/[^\w-]/g, "\\$&");
  }

  function checkAdapters() {
    for (const a of ADAPTERS) {
      if (entries.has(a.id)) continue;
      const g = window[a.global];
      if (!g || typeof g.open !== "function") continue;
      register(Object.assign({}, a, { adapter: true, open: () => window[a.global].open() }));
    }
  }

  // ── Navbar button ─────────────────────────────────────────────────────────

  function totalBadge() {
    let n = 0;
    for (const e of entries.values()) n += e.badge > 0 ? e.badge : 0;
    return n;
  }

  function badgeText(n) { return n > 99 ? "99+" : String(n); }

  function render() {
    if (btn) {
      const n = totalBadge();
      let badge = btn.querySelector(".mrs-hub-badge");
      if (n > 0) {
        if (!badge) {
          badge = document.createElement("span");
          badge.className = "mrs-hub-badge";
          btn.appendChild(badge);
        }
        if (badge.textContent !== badgeText(n)) badge.textContent = badgeText(n);
      } else if (badge) {
        badge.remove();
      }
      const title = n > 0 ? `MRStash tools (${n} need attention)` : "MRStash tools";
      if (btn.title !== title) { btn.title = title; btn.setAttribute("aria-label", title); }
    }
    if (menu) fillMenu();
  }

  function injectButton() {
    if (btn && btn.isConnected) return;
    const navbar = document.querySelector(".navbar") || document.querySelector("nav");
    if (!navbar) return;
    const target =
      navbar.querySelector(".navbar-buttons") ||
      navbar.querySelector(".ml-auto.navbar-nav") ||
      navbar.querySelector(".navbar-nav:last-child") ||
      navbar;
    document.querySelectorAll("#" + BTN_ID).forEach(el => el.remove());
    btn = document.createElement("button");
    btn.id = BTN_ID;
    btn.type = "button";
    btn.className = "mrs-hub-btn";
    btn.setAttribute("aria-haspopup", "menu");
    btn.setAttribute("aria-expanded", "false");
    btn.innerHTML = LOGO_SVG;
    btn.addEventListener("click", (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      if (menu) closeMenu(); else openMenu();
    });
    btn.addEventListener("keydown", (ev) => {
      if (ev.key === "ArrowDown" && !menu) { ev.preventDefault(); openMenu(); }
    });
    target.insertBefore(btn, target.firstChild);
    render();
    LOG("Nav button injected");
  }

  // ── Menu ──────────────────────────────────────────────────────────────────

  function openMenu() {
    checkAdapters();
    if (!btn) return;
    menu = document.createElement("div");
    menu.id = MENU_ID;
    menu.className = "mrs-hub-menu";
    menu.setAttribute("role", "menu");
    menu.addEventListener("keydown", onMenuKey);
    document.body.appendChild(menu);
    fillMenu();
    position();
    btn.setAttribute("aria-expanded", "true");
    document.addEventListener("mousedown", onOutside, true);
    window.addEventListener("resize", position);
    window.addEventListener("scroll", position, true);
    focusItem(0);
  }

  function closeMenu(refocus) {
    if (!menu) return;
    menu.remove();
    menu = null;
    activeIndex = -1;
    document.removeEventListener("mousedown", onOutside, true);
    window.removeEventListener("resize", position);
    window.removeEventListener("scroll", position, true);
    if (btn) {
      btn.setAttribute("aria-expanded", "false");
      if (refocus) btn.focus({ preventScroll: true });
    }
  }

  // Below the logo, or above it when there's more room there: on phones in
  // portrait (< 576px wide) Stash fixes its navbar to the bottom of the screen,
  // and a menu opened downwards from there is entirely off-screen. The menu is
  // capped to the room on the side it opens and scrolls inside that.
  const GAP = 6;
  const EDGE = 8;

  function position() {
    if (!menu || !btn) return;
    const r = btn.getBoundingClientRect();
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const w = menu.offsetWidth || 280;
    const left = Math.max(EDGE, Math.min(r.right - w, vw - w - EDGE));
    const below = vh - r.bottom - GAP - EDGE;
    const above = r.top - GAP - EDGE;
    menu.style.maxHeight = "";
    const h = menu.scrollHeight || menu.offsetHeight || 0;
    const up = h > below && above > below;
    menu.style.maxHeight = `${Math.max(0, Math.floor(up ? above : below))}px`;
    if (up) {
      menu.style.top = "auto";
      menu.style.bottom = `${Math.round(vh - r.top + GAP)}px`;
    } else {
      menu.style.top = `${Math.round(r.bottom + GAP)}px`;
      menu.style.bottom = "auto";
    }
    menu.style.left = `${Math.round(left)}px`;
    menu.dataset.placement = up ? "above" : "below";
  }

  function fillMenu() {
    const list = sorted();
    const focusedId = document.activeElement && menu.contains(document.activeElement)
      ? document.activeElement.dataset.id : null;
    menu.textContent = "";
    const head = document.createElement("div");
    head.className = "mrs-hub-head";
    head.textContent = "MRStash";
    menu.appendChild(head);
    if (!list.length) {
      const empty = document.createElement("div");
      empty.className = "mrs-hub-empty";
      empty.textContent = "No MRStash plugins have registered. Install or enable one (Settings > Plugins).";
      menu.appendChild(empty);
      return;
    }
    list.forEach((e) => {
      const item = document.createElement("button");
      item.type = "button";
      item.className = "mrs-hub-item";
      item.setAttribute("role", "menuitem");
      item.dataset.id = e.id;
      item.tabIndex = -1;
      const icon = document.createElement("span");
      icon.className = "mrs-hub-icon";
      icon.innerHTML = e.icon;
      const text = document.createElement("span");
      text.className = "mrs-hub-text";
      const label = document.createElement("span");
      label.className = "mrs-hub-label";
      label.textContent = e.label;
      text.appendChild(label);
      if (e.description) {
        const desc = document.createElement("span");
        desc.className = "mrs-hub-desc";
        desc.textContent = e.description;
        text.appendChild(desc);
      }
      item.appendChild(icon);
      item.appendChild(text);
      if (e.status && e.status.color) {
        const dot = document.createElement("span");
        dot.className = "mrs-hub-dot";
        dot.style.background = e.status.color;
        if (e.status.text) dot.title = e.status.text;
        item.appendChild(dot);
      }
      if (e.badge > 0) {
        const b = document.createElement("span");
        b.className = "mrs-hub-item-badge";
        b.textContent = badgeText(e.badge);
        item.appendChild(b);
      }
      item.title = [e.label, e.status && e.status.text].filter(Boolean).join(" · ");
      item.addEventListener("click", () => choose(e.id));
      item.addEventListener("mouseenter", () => focusItem(list.indexOf(e)));
      menu.appendChild(item);
    });
    if (focusedId) {
      const i = list.findIndex(e => e.id === focusedId);
      if (i >= 0) focusItem(i);
    }
  }

  function items() { return menu ? [...menu.querySelectorAll(".mrs-hub-item")] : []; }

  function focusItem(i) {
    const all = items();
    if (!all.length) return;
    activeIndex = (i + all.length) % all.length;
    all[activeIndex].focus({ preventScroll: true });
  }

  function onMenuKey(ev) {
    if (ev.key === "ArrowDown") { ev.preventDefault(); focusItem(activeIndex + 1); }
    else if (ev.key === "ArrowUp") { ev.preventDefault(); focusItem(activeIndex - 1); }
    else if (ev.key === "Home") { ev.preventDefault(); focusItem(0); }
    else if (ev.key === "End") { ev.preventDefault(); focusItem(-1); }
    else if (ev.key === "Escape") { ev.preventDefault(); closeMenu(true); }
    else if (ev.key === "Tab") { closeMenu(false); }
  }

  function onOutside(ev) {
    if (menu && !menu.contains(ev.target) && !(btn && btn.contains(ev.target))) closeMenu(false);
  }

  function choose(id) {
    const e = entries.get(id);
    closeMenu(false);
    if (!e) return;
    try { e.open(); } catch (err) { console.error("[MRStashHub] open failed for", id, err); }
  }

  // ── Public API + queue ────────────────────────────────────────────────────

  window.MRStashHub = {
    version: VERSION,
    register, update, unregister,
    entries: () => sorted().map(e => Object.assign({}, e)),
    open: (id) => choose(String(id)),
    openMenu, closeMenu,
  };

  const queued = Array.isArray(window.MRStashHubQueue) ? window.MRStashHubQueue : [];
  window.MRStashHubQueue = {
    push(...es) { es.forEach(register); return entries.size; },
  };
  queued.forEach(register);
  hideNavButtons();

  // Let plugins already loaded take their icon down now rather than on their
  // next navbar check.
  try { window.dispatchEvent(new CustomEvent("mrstash-hub-ready")); } catch (_) {}

  setTimeout(() => { injectButton(); checkAdapters(); }, 500);
  setTimeout(checkAdapters, 2500);
  if (window.PluginApi && PluginApi.Event && PluginApi.Event.addEventListener) {
    PluginApi.Event.addEventListener("stash:location", () => {
      closeMenu(false);
      setTimeout(() => { injectButton(); checkAdapters(); }, 300);
    });
  }
  // Stash occasionally rebuilds the navbar; put the button back when it does.
  if (window.MutationObserver) {
    new MutationObserver(() => {
      if (btn && !btn.isConnected && document.querySelector(".navbar, nav")) injectButton();
    }).observe(document.body, { childList: true, subtree: true });
  }
  LOG("Loaded", VERSION);
})();
