# MRStash Sourcerer

A Stash plugin that fills your library in from where the files came from. It adds a **wand button** to Stash's navbar. The button opens a modal with two tabs:

1. **Civitai Info.** [Civitai Collection Sync](../CivitaiCollectionSync) writes a `.json` sidecar next to every file it downloads (`48213380.mp4` → `48213380.json`). For every scene whose file has one, Sourcerer fills in:
   - **title**: the post title, or the uploaded filename if it says something (`ComfyUI_00042_` doesn't);
   - **details**: the post description as text, the prompt, the creator and the links;
   - **date** (published, else created) and **code** (the Civitai image id);
   - **URLs**: image page, post page, model page and creator profile;
   - **creator**: a studio named after the Civitai username, with its profile URL, avatar and the parent studio "Civitai". It can be a performer instead, both, or neither;
   - **tags**: the post's tags, then the image's Civitai tags.

   **Preview** lists every scene that would change and what would change: the new title, date, studio, URLs and each tag. New tags and studios are marked *(new)*. Nothing is written until you **apply**, either everything selected or one row at a time. By default only empty fields are filled, and URLs and tags are only ever added, so a second run changes nothing. **Options** holds the settings below. They're saved as the plugin's settings, so the scan hook uses them too.

2. **Folder Tags.** Pick a library folder in the tree, then add tags to (or remove them from) every scene, image and gallery in it and its sub-folders. With *save as a rule* on, new files that a scan finds under that folder get the same tags automatically. The rules list shows every saved rule. You can delete rules there, re-apply all of them to what's already in their folders, and **import** the rules the Filename Sanitizer (MRStashSanitize) has saved.

A new scene found by a scan gets both automatically: first the tags from matching folder rules, then the Civitai info if its file has a sidecar. Images and galleries get folder rule tags only.

The modal stays open while a task runs (only **Esc**, the ✕ or a click on the backdrop closes it, and none of them work while something is running). Switching tabs keeps each tab's work.

Confirmations (adding or removing tags on a folder, deleting a rule, importing Sanitize's rules) open in an in-page dialog rather than the browser's `confirm()` box, which embedded browsers such as the headset's web view don't show. **Enter** or the confirm button goes ahead; **Esc**, *Cancel* or a click outside cancels. **Tab** stays inside the dialog, and focus goes back where it was when it closes.

## Install

From the MRStash plugin index (once it's listed there; see *Status*), or by hand: copy this folder (`MRStashSourcerer.yml`, `.py`, `.js`, `.css`, `assets/`) into Stash's `plugins/` directory, then **Settings → Plugins → Reload plugins**. Reload the page, and the wand appears in the navbar. The plugin runs `python3` with only the standard library, so the stock Stash container needs nothing extra.

The Civitai sidecars have to be readable by Stash at the same paths it sees the media. That's the case when Civitai Collection Sync writes into a folder that's in your Stash library.

## Settings

Edit these in the Civitai Info tab's **Options**, or under Settings → Plugins → MRStashSourcerer.

| Setting | Default | What it does |
|---|---|---|
| `civitai_creator_as` | `studio` | `studio`, `performer`, `both` or `none` |
| `civitai_parent_studio` | `Civitai` | parent of the creator studios; `-` for none |
| `civitai_tag_mode` | `all` | `all` (creates missing tags), `existing` (only tags Stash already has), `none` |
| `civitai_max_tags` | `0` | at most this many Civitai tags per scene; 0 = all |
| `civitai_extra_tags` | | comma-separated tags added to every matched scene, e.g. `Civitai` |
| `civitai_overwrite` | off | replace title, details, date, code and studio that are already set (URLs and tags are never removed) |
| `civitai_skip_prompt` | off | leave the prompt out of the details |
| `civitai_path_filter` | | comma-separated; Preview/Apply only look at scenes whose path contains one of these. The hook ignores it |
| `civitai_disable_hook` | off | don't fill new scenes on scan (folder rules still run) |
| `folder_tag_rules` | `[]` | JSON, managed by the Folder Tags tab: `[{"folder_path": "/data/Inbox", "tags": [{"id": "12", "name": "Inbox"}], "kinds": ["scenes", "images", "galleries"]}]` |

## Tasks

These are also under Settings → Tasks → Plugin Tasks, and the headset could run them. The modal uses them too.

| Task | `mode` | Does |
|---|---|---|
| Preview Civitai Info | `civitai_preview` | Dry run over the library. Writes `assets/civitai_report.json` |
| Apply Civitai Info | `civitai_apply` | Applies `scene_ids` (`all` = everything in the last preview, or comma-separated ids). Each scene is planned again from its current state before it's written |
| Apply Folder Tag Rules | `folder_rules_apply` | Adds every rule's tags to everything already in its folder |

While a task runs, it writes its progress to `assets/civitai_status.json`. The status includes the `run_id` the modal passed in, so the modal can't mistake an earlier run's "done" for its own. The hook (`Scene/Image/Gallery.Create.Post`) runs the folder rules and, for new scenes, the Civitai info.

### From a shell

The Civitai part also runs against any Stash server without the UI:

```
python3 MRStashSourcerer.py --stash http://stash:9999 --api-key-file key.txt \
    --map /data/civitai=/srv/civitai-collections --dry-run
```

`--map STASH_PATH=LOCAL_PATH` says where this machine sees the files Stash sees, and also limits the run to scenes under STASH_PATH. `--help` lists the rest (`--scene`, `--path-filter`, `--overwrite`, `--creator-as`, `--tags`, `--max-tags`, `--add-tag`, `--no-prompt`).

## Tests

```
python3 -m unittest discover -s tests                         # the Python side
NODE_PATH=~/dev/cloudcli/node_modules node tests/ui_test.js   # the UI in jsdom (needs jsdom, react, react-dom)
```

The Python tests use a fake Stash. They cover the sidecar → scene values, dry runs that write nothing, a preview followed by applying a selection, idempotence, overwrite and tag modes, settings parsing, folder rule matching, and the hook doing both jobs. The UI test fakes GraphQL and the asset files. It covers the navbar button, opening the modal, Preview starting the task and ignoring a stale status, the report rows, the selection and *Apply N selected* sending only those ids, saving options without losing the rules, the folder tree, importing Sanitize's rules, the confirm dialog (focus, Tab, Esc cancels without closing the modal, Enter confirms, Cancel and confirm on rule delete, no native dialogs), a tab switch keeping state, and Esc. `tests/` is `export-ignore`d, so it isn't shipped in the plugin zip.

## Where things came from

- **Civitai Info** is a port of `CivitaiCollectionSync/stash-plugin/CivitaiSceneInfo` (`civitai_scene_info.py`) with the same rules and output. Its settings are prefixed `civitai_` here, and its filename-index fallback (`--dir`) was left out. Don't run both plugins' hooks on the same library. They'd each fill the same scenes, which does no harm, but it's twice the work.
- **Folder Tags** is MRStashSanitize's Folder Tags tab and hook (task #305), with the same rule format. Sourcerer keeps its own `folder_tag_rules`. If both plugins have a rule for the same folder, both tag new files there, which does no harm because tags are only ever added.

## Status

- Not yet tested against a live Stash. Both test suites pass on fakes. Before relying on it, run a Preview on a real library and apply a handful of rows.
- Not in MRStashRepository's `plugins.txt` yet. Add `MRStashSourcerer https://github.com/mrtoadx/MRStashSourcerer.git` there once this is pushed.

## History

- **2026-12-19 (task #436):** the three `window.confirm()` prompts in Folder Tags became an in-page dialog (2.0.1), since embedded browsers don't show native dialogs.
- **2026-12-19 (task #384):** became this Stash plugin (2.0.0). The Tampermonkey userscript that used to be here (select text → search Stash, send links to JDownloader) moved to MRStashDocs as `userscripts/mrstash-sourcerer/`, with its tests and docs (install, iOS, rule format). Its history in this repo goes up to `f95af6c`.
- **2026-12-18 (task #290):** the Firefox extension "Scenes Toolkit" was rewritten as that userscript. The extension is in the history up to `924008e`.
- **`4498e61` (2026-09-07):** initial import of the Firefox extension.
