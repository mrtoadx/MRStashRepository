# MRStashHub

One MRStash logo button in Stash's navbar instead of one icon per MRStash plugin. Click it (or
focus it and press ↓) for a menu of the MRStash plugins you have installed. Each entry opens
that plugin's own window, exactly as its icon used to.

| Entry | Plugin | Extra |
|---|---|---|
| Filename Sanitizer | MRStashSanitize | |
| Batch Transcode | MRStashTranscode | the codec badge on scene pages is unchanged |
| VR Tag Audit | MRStashVRTagger | badge: scenes needing the VR tag added or removed |
| Duplicate Manager | MRStashDupManager | |
| Stash Reaper | MRStashReaper | needs MRStashDeviceAuth 0.16.0+ for its delete queue |
| Sourcerer | MRStashSourcerer | listed through its `window.MRStashSourcerer` global until it registers itself |
| Device Auth | MRStashDeviceAuth | dot: sidecar online (green), starting (yellow), offline (red); badge: pending pairings and actions |
| Cold Storage | MRStashColdStorage | |

The logo shows the sum of the entries' badges. Plugins that aren't installed simply aren't
listed. Remove MRStashHub and every plugin goes back to its own navbar icon.

On a phone held upright (narrower than 576px) Stash moves its navbar to the bottom of the
screen; the menu then opens upwards from the logo. Elsewhere it opens below it. Either way it
is capped to the room on that side and scrolls if it has more entries than fit (since 1.0.1;
1.0.0 always opened downwards, off the bottom of a phone screen).

## Install

Add the MRStash source index (`https://mrtoadx.github.io/MRStashRepository/main/index.yml`)
under Settings → Plugins → Available, install **MRStashHub**, then reload the page. It has no
settings or tasks; it's UI only.

## Why a separate plugin

Choosing a host plugin, Sanitize say, would make everyone who wants a tidy navbar install
Sanitize, and tie a navbar feature to a filename tool's releases. A small plugin of its own:

- is optional: the other plugins don't depend on it and behave as before without it;
- depends on none of them: any subset can be installed, and the menu lists what's there;
- has no Python, tasks or settings, so it can't break a plugin's tasks or hooks;
- keeps the registry in one place, so a fix to the menu ships once rather than in every plugin.

## Registering a plugin

Plugins load in no fixed order, so registration goes through a queue that works whether or not
the hub has loaded yet (or is installed at all):

```js
const NAV_ICON = `<svg ...>`;   // the same icon the plugin draws in the navbar

(window.MRStashHubQueue = window.MRStashHubQueue || []).push({
  id: "myplugin",                    // unique and stable
  label: "My Plugin",                // menu text
  description: "What it does",       // optional second line
  icon: NAV_ICON,                    // optional inline SVG, drawn at 20px in currentColor
  open: openModal,                   // required: opens the plugin's modal
  navButtonId: "mp-nav-btn",         // optional: the plugin's own navbar icon
  order: 70,                         // optional: lower first, then by label (defaults to 100)
  badge: 0,                          // optional count
  status: { color: "#4ade80", text: "online" }, // optional dot with a tooltip
});

// The hub fires this when it loads; drop an icon drawn before it arrived.
window.addEventListener("mrstash-hub-ready", () => {
  document.getElementById("mp-nav-btn")?.remove();
});

function injectNavButton() {
  if (window.MRStashHub) return;     // listed in the MRStash menu instead
  // ...draw the standalone icon as before
}
```

To change a badge or status later:
`window.MRStashHub && window.MRStashHub.update("myplugin", { badge: n })`. If the hub may not
have loaded yet, also set the field on the queued object (the hub reads it when it drains the
queue). See VRTagger and DeviceAuth for both.

Before the hub loads, `window.MRStashHubQueue` is a plain array. The hub registers everything
in it and replaces it with an object whose `push()` registers at once. It also hides each
registered `navButtonId` with a CSS rule, so an icon drawn before the hub loaded, or re-added
by a plugin's own navbar watcher, never shows.

`window.MRStashHub` also has `register(entry)`, `unregister(id)`, `entries()`, `open(id)`,
`openMenu()`, `closeMenu()` and `version`.

## Tests

```bash
NODE_PATH=~/dev/cloudcli/node_modules node tests/hub_test.js
```

Needs jsdom, react and react-dom 17/18. It checks the registry and menu (order, badges, status
dots, keyboard, outside click, navbar rebuilds, the Sourcerer adapter), then loads the real
plugins from the sibling checkouts (`../MRStashSanitize/MRStashSanitize.js` and so on) with the
hub absent, loaded first, loaded last and loaded after the plugins drew their icons. It also
checks where the menu opens: below a top navbar, above Stash's bottom navbar on phones. Every line
should print PASS. `tests/` is left out of the plugin zip.

jsdom has no layout, so placement there runs on stubbed rects. `tests/browser_test.js` checks it
in headless Chromium against a running Stash with the hub installed (a throwaway `stash-demo:local`
container; steps in the file's header):

```bash
NODE_PATH=<dir with playwright-core>/node_modules node tests/browser_test.js http://localhost:29999
```

It opens the menu at 390x844 and 320x480 (portrait phones, navbar at the bottom: menu above the
logo), 844x390 (landscape phone) and 1280x800 (desktop), both below. It checks that the whole menu
is on screen and that the last entry can be reached. 1.0.0 fails the phone sizes because its menu
starts below the bottom of the screen.
