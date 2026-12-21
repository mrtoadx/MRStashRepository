# MRStash Sourcerer

A Stash plugin that fills your library in from where the files came from. It can also **download your Civitai collections into the library over time** (see [Civitai collection sync](#civitai-collection-sync)). It adds a **wand button** to Stash's navbar. The button opens a modal with three tabs:

1. **Civitai Info.** Sourcerer's own [collection sync](#civitai-collection-sync), or the separate [Civitai Collection Sync](../CivitaiCollectionSync) service, writes a `.json` sidecar next to every file it downloads (`48213380.mp4` → `48213380.json`). For every scene whose file has one, Sourcerer fills in:
   - **title**: the post title, or the uploaded filename if it says something (`ComfyUI_00042_` doesn't);
   - **details**: the post description as text, the prompt, the creator and the links;
   - **date** (published, else created) and **code** (the Civitai image id);
   - **URLs**: image page, post page, model page and creator profile;
   - **creator**: a studio named after the Civitai username, with its profile URL, avatar and the parent studio "Civitai". It can be a performer instead, both, or neither;
   - **tags**: the post's tags, then the image's Civitai tags.

   **Look up on Civitai** does the same for files named after a Civitai image id (`48213380.mp4`, `48213380_name.png`) that have no sidecar, such as files from another downloader: it asks Civitai for the image's metadata, writes the sidecar and fills the scene. See [Looking up metadata on Civitai](#looking-up-metadata-on-civitai).

   Each previewed scene also says **who made it and its tags, as links that open in a new tab**: the creator's scenes in Stash and their videos on Civitai, and each tag's scene list in Stash. See [Opening the creator and tags in new tabs](#opening-the-creator-and-tags-in-new-tabs).

   **Preview** lists every scene that would change and what would change: the new title, date, studio, URLs and each tag. New tags and studios are marked *(new)*. Nothing is written until you **apply**, either everything selected or one row at a time. By default only empty fields are filled, and URLs and tags are only ever added, so a second run changes nothing. **Options** holds the settings below. They're saved as the plugin's settings, so the scan hook uses them too.

2. **Folder Tags.** Pick a library folder in the tree, then add tags to (or remove them from) every scene, image and gallery in it and its sub-folders. With *save as a rule* on, new files that a scan finds under that folder get the same tags automatically. The rules list shows every saved rule. You can delete rules there, re-apply all of them to what's already in their folders, and **import** the rules the Filename Sanitizer (MRStashSanitize) has saved.

3. **Collections.** Sets up and watches the [Civitai collection sync](#civitai-collection-sync): your API key, which collections go into which library folder, how far each one has got, and the pacing. See [The Collections tab](#the-collections-tab).

A new scene found by a scan gets both automatically: first the tags from matching folder rules, then the Civitai info if its file has a sidecar. Images and galleries get folder rule tags only.

The modal stays open while a task runs (only **Esc**, the ✕ or a click on the backdrop closes it, and none of them work while something is running). Switching tabs keeps each tab's work.

Confirmations (adding or removing tags on a folder, deleting a rule, importing Sanitize's rules, and in Collections clearing the key, removing or re-checking a collection, changing its folder and pausing the sync) open in an in-page dialog rather than the browser's `confirm()` box, which embedded browsers such as the headset's web view don't show. **Enter** or the confirm button goes ahead; **Esc**, *Cancel* or a click outside cancels. **Tab** stays inside the dialog, and focus goes back where it was when it closes.

## Install

From the MRStash plugin index (once it's listed there; see *Status*), or by hand: copy this folder (`MRStashSourcerer.yml`, `.py`, `.js`, `.css`, `civitai_sync.py`, `assets/`) into Stash's `plugins/` directory, then **Settings → Plugins → Reload plugins**. Reload the page, and the wand appears in the navbar. The plugin runs `python3` with only the standard library, so the stock Stash container needs nothing extra.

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
| `civitai_lookup_max` | `100` | *Look up Civitai metadata*: at most this many files per run; 0 = no cap |
| `civitai_recipes_max` | `2000` | *Export recipes for LewdGen*: the newest this many sidecars with a prompt go into `assets/civitai_recipes.json`; 0 = no export (the file is removed). See [Recipes for LewdGen](#recipes-for-lewdgen) |
| `folder_tag_rules` | `[]` | JSON, managed by the Folder Tags tab: `[{"folder_path": "/data/Inbox", "tags": [{"id": "12", "name": "Inbox"}], "kinds": ["scenes", "images", "galleries"]}]` |

## Tasks

These are also under Settings → Tasks → Plugin Tasks, and the headset could run them. The modal uses them too.

| Task | `mode` | Does |
|---|---|---|
| Preview Civitai Info | `civitai_preview` | Dry run over the library. Writes `assets/civitai_report.json` |
| Apply Civitai Info | `civitai_apply` | Applies `scene_ids` (`all` = everything in the last preview, or comma-separated ids). Each scene is planned again from its current state before it's written |
| Apply Folder Tag Rules | `folder_rules_apply` | Adds every rule's tags to everything already in its folder |
| Look up Civitai metadata | `civitai_lookup` | `scene_ids` (`all`, or comma-separated ids), `max`, `dry_run`. For scenes whose file is named after a Civitai id but has no sidecar: asks Civitai, writes the sidecar, fills the scene. Writes `assets/civitai_lookup.json` |
| Export recipes for LewdGen | `civitai_recipes` | Writes `assets/civitai_recipes.json` from the library's sidecars (see [Recipes for LewdGen](#recipes-for-lewdgen)). Also runs after each sync round and after a look-up that wrote sidecars |

While a task runs, it writes its progress to `assets/civitai_status.json`. The status includes the `run_id` the modal passed in, so the modal can't mistake an earlier run's "done" for its own. The hook (`Scene/Image/Gallery.Create.Post`) runs the folder rules and, for new scenes, the Civitai info.

### From a shell

The Civitai part also runs against any Stash server without the UI:

```
python3 MRStashSourcerer.py --stash http://stash:9999 --api-key-file key.txt \
    --map /data/civitai=/srv/civitai-collections --dry-run
```

`--map STASH_PATH=LOCAL_PATH` says where this machine sees the files Stash sees, and also limits the run to scenes under STASH_PATH. `--help` lists the rest (`--scene`, `--path-filter`, `--overwrite`, `--creator-as`, `--tags`, `--max-tags`, `--add-tag`, `--no-prompt`).

## Civitai collection sync

Sourcerer can do what the [Civitai Collection Sync](../CivitaiCollectionSync) Docker service does, inside Stash: copy your Civitai image and video collections into library folders, slowly, and keep them up to date as you add to them. Stash then scans each new file, so the scan hook adds folder rule tags and the Civitai info straight away.

It behaves like Civitai Collection Sync:

- **Sees your collections.** *List my Civitai collections* lists every collection on the account, private ones included. It uses Civitai's internal tRPC API (`collection.getAllUser`) and decodes its packed answers. You can also add a collection by pasting its link.
- **Works like rsync, but never deletes.** Each collection syncs into its own folder inside the Stash library. A run fetches only the files it doesn't have yet: it checks a per-collection download archive and whether the file exists. Files removed from the collection on Civitai stay on disk. A file you delete locally isn't downloaded again; *Re-check* brings it back.
- **Throttled and resumable.** It sleeps before every file (4–10 s) and between API calls (2–5 s), caps bandwidth (2 MB/s per download) and takes at most 300 new files per collection per round. Partial downloads stay as `<id>.<ext>.part` and continue (HTTP `Range`) on the next try or run.
- **Backs off on 429s.** Inside a run, a 429 waits 120 s (random up to 3×, or longer if Civitai says so) and retries 4 times. After a run that saw a 429, the collection rests for 30 min, then 1 h, 2 h and so on up to 24 h, and the round stops so the other collections aren't hit. A clean run resets the backoff.
- **Videos** come from `image.civitai.com` at full quality (`transcode=true,original=true,quality=100`) first. The `image-b2` media cache, which answers 404 for collection videos, is only the fallback (task #303).
- **Metadata next to every file.** Each file gets the same sidecar Civitai Collection Sync writes (`48213380.mp4` → `48213380.json`, schema `civitai-collection-sync/1`): title, tags, prompt, author, rating, dates and Civitai's raw answers. Since 2.7.0 it also has the generation recipe at the top level: `negative_prompt`, `generation` (steps, sampler, CFG, seed, size, clip skip, model name and hash, scheduler), `resources` (checkpoint and LoRAs with version ids and strengths), `hashes` (`model`, `lora:<name>`) and `civitai_resources` (version ids and weights), so [LewdGen](#recipes-for-lewdgen) can start from it. It costs up to three extra API calls per file (`tag.getVotableTags`, `image.getGenerationData`, `post.get`). The sidecar is written before the file is moved into place, so Stash's scan always finds both. Files already on disk without a sidecar get one, up to 200 per collection per round, and Sourcerer then fills in their scene, since the scan hook only sees new scenes. Images that carry a ComfyUI graph also get `<id>.workflow.json` (and `<id>.prompt.json`), the same as `collsync/comfy.py`.
- Files are named `<image id>.<ext>`. A file already in the folder whose name starts with the image id (`48213377.jpeg`, `48213377_old name.png`) counts as had too, whatever its extension, so files from another tool or another filename pattern aren't downloaded again.
- Collections of type **Image** (images and videos) and **Post** are synced. **Model collections (pose packs and ComfyUI workflows, with their `.zip` files unpacked next to themselves, task #329) are not**: they're listed but can't be added, and the Docker service keeps doing them. See [When to keep the Docker service](#when-to-keep-the-docker-service).

### The Collections tab

![The Collections tab while the scheduled sync runs](docs/screenshots/collections-desktop.png)

From top to bottom:

- **Status.** Whether the scheduled sync is actually running, read from Stash's job queue and the sync's heartbeat. It says *running* (with what it's doing now and how far the round has got), *queued* (behind other Stash tasks), *stepping aside* (it let another task go first and queues itself again after it), *syncing one round*, *paused*, or *should be running but isn't* (Stash restarted or the task was cancelled; it says how to start it again). **Sync now** runs one round over every collection that's on. **Pause scheduled sync** runs *Stop Civitai sync* (after asking), and **Resume scheduled sync** starts the keeps-running task. **Refresh** recounts files on disk. A running sync steps aside for a moment to let that happen.
- **Civitai API key.** Paste the key and **Save key** (or press Enter). It goes into the `civitai_api_key` plugin setting, and the field empties. From then on the page only says **A key is saved** or **No key saved**. It never puts the saved key back into the page. Paste a new key to replace it, or **Clear** it (after asking).
- **Synced collections.** One card per collection:
  - its name (linked to Civitai) and type, and an **On/Off** switch that leaves it out of the rounds;
  - its folder, with **Change** to pick another one in the library tree;
  - a progress bar with *N of M on disk · K left* (the collection size comes from the last sync that listed it);
  - while it syncs, this run's *checked / new / already had*;
  - the last run (*done*, *stopped at the per-round cap*, *rate-limited* or *error*, its counts and when);
  - after a 429, **resting until** a time (*Sync now* overrides it);
  - the last error;
  - a red warning when the Docker service is still syncing the same folder (or an orange one when it still has the collection switched on but hasn't run lately; see [the overlap warning](#the-overlap-warning));
  - **Max new files / round**: this collection's own cap. Blank uses the global one, and 0 means no cap;
  - **Sync now** (just this collection, now), **Re-check all** and **Remove**. Remove leaves the files where they are.
- **Move over from Civitai Collection Sync (Docker).** Takes over the Docker service's collections, folders and download archives. See [Moving over from Civitai Collection Sync](#moving-over-from-civitai-collection-sync).
- **Add collections.** **Load my collections from Civitai** lists the account's collections, private ones too. Ones already synced are marked, and Model collections say why they can't be added. **Add** opens the folder picker. Or **paste a collection link**, choose a folder (or leave it to the default folder) and press **Add**. A pasted link is looked up on Civitai first, through the *Add Civitai collection* task.
- **Pacing and settings.** Hours between rounds, max new files per collection per round, seconds before each file and between API calls (a number or a range like `4-10`), bandwidth cap (`2M`, `500k`, `0` = none), the 429 wait, the pause between collections, metadata backfills, PG only, workflows, scanning, and the **default folder** for new collections. Blank fields use the default shown in them, and invalid values are marked red and can't be saved. A running sync picks the new values up the next time it steps aside or hands over (within 40 minutes).

The **folder picker** is an in-page dialog showing the Stash library tree (the same one Folder Tags uses), so only folders inside the library can be picked. By default the collection goes into a new sub-folder named after it (*In a new sub-folder named …*), and with a default folder set, **Use the default folder** skips the tree. Esc or *Cancel* closes the picker but leaves the modal open.

<p><img src="docs/screenshots/collections-phone.png" width="260" alt="The Collections tab on a phone"> <img src="docs/screenshots/collections-folder-picker-phone.png" width="260" alt="The folder picker on a phone"></p>

![Adding collections](docs/screenshots/collections-add.png)

On a phone the modal fills the screen. Buttons and fields get bigger, and the fields use 16 px text so iOS doesn't zoom into them. While the tab is showing, it re-reads the status every 10 s, or every 4 s while something runs. It keeps everything, including the list from Civitai and unsaved pacing edits, when you switch tabs. Turning a collection on or off, changing its folder or limit, removing it, and adding one from the list are written straight into the `civitai_sync_collections` setting. They don't wait for the sync to step aside, and a running sync picks them up the next time it hands over. (The screenshots are from a mock-up harness with made-up data, not a live Stash.)

### The API key

Paste your Civitai API key (civitai.com → avatar → *Account settings* → *API Keys*) into the Collections tab's **Civitai API key** field, or into **Settings → Plugins → MRStashSourcerer → Civitai sync: API key** (`civitai_api_key`). It is sent only to the Civitai API, as a header that isn't forwarded on redirects. It never goes to the image CDN. Sourcerer never writes it to a log, a status file or anything under `assets/`. Every message is checked and the key is replaced with `***` if it ever turns up.

**Anyone who can use this Stash can read the key.** Stash keeps plugin settings in its `config.yml` and returns them to any logged-in browser (Settings → Plugins shows them, and so does the `configuration` GraphQL query). Only use it on a Stash you trust everyone with, and set a Stash password if it's reachable by others.

**From the phone apps.** MR Stash for iPhone (MR Stash tools → *Sourcerer: Civitai sync*) and for Android (Home ⚙ → *Civitai sync (Sourcerer)*) have the same key field. They save it through the MRStashDeviceAuth sidecar (0.12.0+, `POST /plugins/MRStashSourcerer/civitai-key`), which merges it into `civitai_api_key`. The phone sends it once and doesn't store it. The sidecar only ever answers whether a key is saved, and it masks the key in every GraphQL answer it passes to a paired device, so a phone can't read it back through `configuration { plugins }` either. The same screens list your collections, add them with a folder, switch them on and off, change their folder or limit, re-check or remove them, run *Sync now* and start or pause the scheduled sync. They use the tasks below through the sidecar's plugin tools, which must be on (Stash → Device Auth → Settings → *Plugin tools for headsets*). The import from the Docker service and the pacing settings stay in this tab.

### Setting it up

In the Collections tab: paste the key, optionally choose a default folder under *Pacing and settings*, press **Load my collections from Civitai** and **Add** the ones you want, then press **Resume scheduled sync**. Without the UI:

1. Paste the API key as above. Optionally set **Civitai sync: default folder** (`civitai_sync_root`), a library folder such as `/data/civitai`.
2. Run **List my Civitai collections** (Settings → Tasks → Plugin Tasks). It writes `assets/civitai_collections.json`.
3. Add collections with the **Add Civitai collection** task (`mode: collections_add`). It takes `collection`, which is the id or a link like `https://civitai.com/collections/123456`, `folder`, which defaults to `<default folder>/<collection name>`, and optionally `max_files`. Through GraphQL:
   ```
   mutation { runPluginTask(plugin_id: "MRStashSourcerer", task_name: "Add Civitai collection",
     args: [{key: "collection", value: {str: "https://civitai.com/collections/123456"}},
            {key: "folder", value: {str: "/data/civitai/faves"}}]) }
   ```
   Or edit **Civitai sync: collections** (`civitai_sync_collections`) yourself: `[{"id": "123456", "name": "Faves", "type": "Image", "folder": "/data/civitai/faves", "enabled": true}]`. An optional `"max_files": 50` caps that collection's new files per round instead of `civitai_sync_max_files` (0 = no cap). The folder is the path as **Stash** sees it, and it must be inside one of Stash's library folders. Stash needs write access there (a library mounted `:ro` won't work). Changing a collection's folder starts it afresh there. The old folder keeps its files.
4. Run **Sync Civitai collections (keeps running)**.

### Moving over from Civitai Collection Sync

If the [Civitai Collection Sync](../CivitaiCollectionSync) Docker service already fills your library, Sourcerer can take its collections over without downloading anything again. The import reads the service's own files and changes nothing there:

- **its collections** from `state.json`: id, name, type, on/off and target folder. Each folder (`/media/<target>` inside the container) is turned into the path Stash sees through a **path mapping** you give, such as `/media=/data/civitai`. It is then checked: it must be inside a Stash library folder, and a folder that doesn't exist although the service downloaded files for it is reported as a likely wrong mapping, and that collection isn't imported.
- **its download archives** (`archives/<collection>-<hash>.sqlite3`, gallery-dl's SQLite archive). gallery-dl keys them by the file's uuid on Civitai's CDN, not the image id. Sourcerer copies the uuids to `civitai_sync_archives/<collection>-<hash>.uuids.txt` and checks every listed item against them, as well as against its own id archive. So a file the Docker service downloaded and you **deleted** afterwards stays deleted, the same as before. *Re-check all* forgets these too.
- **the files on disk.** Every file in the folder whose name starts with a Civitai image id goes into the id archive. That covers files the archive doesn't know about (a restored backup, a reset archive) and files saved with another extension than Sourcerer would pick.
- **the collection size**, so the card's bar shows straight away, and the service's download count.

Not imported: the API key (paste it into the Collections tab), the pacing settings (the defaults are the same; set yours under *Pacing and settings* if you changed them there), the filename pattern (new files are `<id>.<ext>`), and Model collections (they stay with the Docker service).

**Steps.**

1. Give Stash the Docker service's files. The media folder (`MEDIA_DIR`, e.g. `/srv/civitai-collections`) must be inside a Stash library and writable by Stash. Mount the state folder (`STATE_DIR`, e.g. `/srv/civitai-collection-sync/state`) into the Stash container too. Read-only is fine. In Stash's compose file:
   ```yaml
       volumes:
         - /srv/civitai-collections:/data/civitai                                   # a library folder in Stash
         - /srv/civitai-collection-sync/state:/civitai-collection-sync/state:ro    # only for the import and the overlap check
   ```
   Add `/data/civitai` as a library in Stash (*Settings → Library*) if it isn't one yet. The Docker service writes its files as `PUID:PGID` (1000 by default) and Stash usually runs as root. Root can write into those folders, but new files will be owned by root.
2. Collections tab → **Move over from Civitai Collection Sync (Docker)** → **Browse…**. The file browser shows every folder and file Stash can see. Open folders until you reach the one holding `state.json` (shown in green) and `archives/`. It then says how many collections and download archives that folder holds, and **Use this folder** turns on. Sourcerer guesses the path mapping by looking for the collections' folders in and under your library folders, fills it in and runs **Preview** straight away. If the guess is wrong, **Choose library folder** picks the folder that holds the collection folders (where Stash sees the Docker service's `/media`), or you can edit the mapping by hand (`/media=/data/civitai`). Each collection shows `/media/<target> → <Stash folder>`, how many downloads its archive holds and how many files were recognised on disk, and what will happen: *will be added*, *will merge* (already set up for the same folder), *stays in Docker* (Model collections), *left as is* (already synced by Sourcerer into another folder), or *problem* (with the reason). Fix the mapping until every row looks right. Several mappings go on one line, separated by `;`. Leave it empty if the Docker service and Stash see the files at the same paths.
3. Stop the Docker service syncing what Sourcerer takes over. In its web UI, switch off (or *Remove*) each Image and Post collection, or stop the container if you have no Model collections. If a sync is running there, press *Stop* or wait for it to end.
4. Press **Import** and confirm. The collections appear as cards with their on/off state from the Docker service. The state folder and mapping are saved as `civitai_sync_import_state` and `civitai_sync_import_map`.
5. Press **Sync now** (or *Resume scheduled sync*). The first round lists each collection and should report mostly *already had*, with only items added since the Docker service's last run as *new*. Files without a `.json` sidecar get one, up to 200 per collection per round.

Without the UI, run the **Import from Civitai Collection Sync** task (`mode: collections_import`) with `source` (the state folder), `map` and `dry_run` (`true` for the preview). It writes the report to `assets/civitai_import.json`. Running the import again is harmless: archives are merged, and collections that are already set up aren't added twice.

#### The overlap warning

While `civitai_sync_import_state` is set, Sourcerer reads the Docker service's `state.json` whenever it refreshes its view and before it syncs a collection. If a collection that is switched on there writes into the same folder as a Sourcerer collection that is switched on (or into a folder above or below it), Sourcerer warns:

- **red**, on the card, in the sync's log and in the import report, when the Docker collection is running or ran within two of its sync intervals (13 h with the default 6 h). Both would download into the folder. They'd mostly skip each other's files, but they'd double the requests to Civitai, and two downloads of the same file could collide on its `.part`.
- **orange** when it is still switched on there but hasn't run lately (say the container is stopped). Turn it off or remove it in the Docker UI if the container could start again.

The warning goes away once the collection is switched off or removed in the Docker service. Clear the state folder setting to stop the check altogether. Sourcerer can only see the Docker service through that state folder, so without it there is no warning.

#### When to keep the Docker service

- **Model collections**: pose packs and ComfyUI workflows, with their `.zip` packs unpacked next to themselves, preview images and the model `.json` (task #329), and the *Model types to sync* setting. Sourcerer doesn't sync these. Keep the Docker service for them alone: switch its Image and Post collections off and leave the Model collections on. They live in their own folders, so the two don't overlap.
- Folders that aren't in a Stash library, or that Stash shouldn't scan. Sourcerer only syncs into library folders and asks Stash to scan every new file.
- A filename pattern other than `<id>.<ext>`.
- When Stash isn't always running, or when a long-running task in Stash's queue is unwelcome. Sourcerer's sync steps aside for other jobs, but it only runs while Stash does.
- When Civitai changes its internal API. The Docker service rides on gallery-dl, which is usually fixed quickly upstream, and Sourcerer's port has to be fixed by hand.

Moving back is as easy: switch the collections off in Sourcerer and on again in the Docker service. The Docker service checks whether each file exists, so files Sourcerer downloaded aren't fetched again (as long as their names match its filename pattern). Files you deleted while Sourcerer synced may come back, since its archive doesn't know about them.

### Keeping it going: how "over time" works

Stash plugins have no background service, and **Stash runs one job at a time**. A plugin task that loops forever would hold up every scan, generate and auto-tag behind it. Re-triggering a short task on a timer needs something outside Stash, like cron or an open browser. So the sync is a long-running task that **steps aside**:

- **Sync Civitai collections (keeps running)** runs a round (every enabled collection in turn), waits until the next round is due (`civitai_sync_interval_hours`, 6 by default) and runs it, and so on.
- Before every file, and every 30 s while waiting, it looks at Stash's job queue. If another job is waiting (a scan you started, or the scan it just asked for itself), it first asks Stash to scan the new files, then queues itself again and ends. Those jobs run first, then the sync carries on where it stopped. The round's progress, including where it was in each collection's listing, is kept in the state file. A collection's listing is cached for the rest of the round, so carrying on doesn't list it again.
- It also hands over to a fresh copy of itself every 40 minutes. A plugin task's session cookie stops working after Stash's session max age when Stash has a password, and the fresh copy gets a new one.
- Stopping:
  - **Stop Civitai sync** ends it at its next step, along with the round in progress.
  - **Cancel** in Stash's task list kills it at once (the state is saved after every file, and a half-done download resumes). Stash restarts kill it too. While the sync is still meant to be running, the scan hook queues it again on the next scan that adds a file, once it has gone 15 minutes without a heartbeat. So to stop it for good, use *Stop Civitai sync*.
- **Sync Civitai collections once** runs one round now (or finishes the round in progress) and ends. With `collection` it syncs just that collection now, ignoring its backoff (collsync's *Sync now*).

This relies on Stash's job descriptions reading `Running plugin task: <task name>`, which is how it tells its own queued copies from other jobs. If a future Stash changes that, the worst case is that two copies keep handing over to each other. Run *Stop Civitai sync* and start it again.

### Tasks

| Task | `mode` | Does |
|---|---|---|
| Sync Civitai collections (keeps running) | `collections_sync` | the loop above |
| Sync Civitai collections once | `collections_sync_once` | one round; `collection` = just that one, now, ignoring backoff |
| Stop Civitai sync | `collections_stop` | ends the loop and the round in progress |
| List my Civitai collections | `collections_list` | writes `assets/civitai_collections.json` |
| Civitai sync status | `collections_status` | refreshes `assets/civitai_sync.json` (files on disk, files left, files with metadata) |
| Add Civitai collection | `collections_add` | `collection`, `folder`, `enabled`, `max_files`; adding one that's there changes its folder, on/off or limit |
| Remove Civitai collection | `collections_remove` | `collection`; stops syncing it, its files stay |
| Re-check Civitai collection | `collections_recheck` | `collection`; forgets what was downloaded, so the next run looks at every item again (deleted files come back) |
| Import from Civitai Collection Sync | `collections_import` | `source` (the Docker service's state folder), `map` (`/media=/data/civitai`), `dry_run`; see [Moving over](#moving-over-from-civitai-collection-sync). Writes `assets/civitai_import.json` |

Every mode accepts `run_id`, which is echoed in the status file, so a UI can tell its run from an earlier one.

### Files the UI reads (all in `assets/`, no secrets)

| File | What |
|---|---|
| `civitai_sync_status.json` | the running task: `status` (`running`, `done`, `error`), `message`, `progress`, `run_id`, `current` (collection, checked / total, new, skipped) |
| `civitai_sync.json` | every configured collection: folder, on/off, its own `max_files`, `total` (collection size), `on_disk`, `left`, `with_metadata` (files on disk with a Civitai `.json` sidecar), `backoff_level` / `backoff_until` / `backing_off`, `last_result` (`ok`, `capped`, `rate_limited`, `error`), `last_error`, last run's counts; plus the loop (`wanted`, `alive`, `state`), `next_round_at`, the round in progress and the pacing settings |
| `civitai_import.json` | the last import or preview from Civitai Collection Sync: per collection its Docker and Stash folders, archive entries, files recognised on disk, `action` (`added`, `merged`, `kept`, `skipped`, `error`) and a note |
| `civitai_lookup.json` | the last *Look up Civitai metadata*: candidates, counts (`written`, `filled`, `not_found`, `failed`, `left`), why it stopped, and per file the scene, path, Civitai id and result |
| `civitai_recipes.json` | the generation recipes for LewdGen (see [Recipes for LewdGen](#recipes-for-lewdgen)) |
| `civitai_collections.json` | the account's collections from the last *List*: id, name, type, private or public, `syncable` (with a reason if not), whether it's set up and where, a suggested folder |

The state itself (`civitai_sync_state.json`: per-collection status, backoff, the round in progress, the loop's heartbeat; `civitai_sync_archives/<collection>-<folder hash>.txt`: downloaded image ids, and `….uuids.txt`: the file uuids imported from the Docker service's archive; `civitai_sync_listings/`: the current round's listings) is in `assets/` too, unless you set **Civitai sync: state folder** (`civitai_sync_state_dir`). Set it to a folder outside the plugin (e.g. `/root/.stash/sourcerer-state`) to keep the state when the plugin is reinstalled or updated from the index. Losing the state is harmless for files already on disk (they're skipped), but files you deleted locally would come back, and the backoff starts over.

### Sync settings

| Setting | Default | |
|---|---|---|
| `civitai_api_key` | | your Civitai API key |
| `civitai_sync_collections` | `[]` | JSON, managed by the Collections tab (or the Add/Remove tasks); each entry may have its own `max_files` |
| `civitai_sync_root` | | default parent folder for new collections |
| `civitai_sync_interval_hours` | 6 | a round starts this long after the previous one ended (at least 0.25) |
| `civitai_sync_max_files` | 300 | new files per collection per round; 0 = no cap. A collection's own `max_files` overrides it |
| `civitai_sync_file_sleep` | `4-10` | seconds before each file (random in the range) |
| `civitai_sync_api_sleep` | `2-5` | seconds between API calls |
| `civitai_sync_rate` | `2M` | bandwidth cap per download (`500k`, `1.5M`); `0` = none |
| `civitai_sync_sleep_429` | 120 | seconds to wait after a 429 inside a run (random up to 3×) |
| `civitai_sync_pause_between` | 30 | seconds between collections |
| `civitai_sync_max_backfill` | 200 | sidecars for files already on disk, per collection per round |
| `civitai_sync_pg_only` | off | off = every rating (browsing level 31) |
| `civitai_sync_no_workflows` | off | don't write `.workflow.json` / `.prompt.json` |
| `civitai_sync_no_scan` | off | don't ask Stash to scan new files |
| `civitai_sync_site` | `https://civitai.red` | API site (civitai.com hides adult content from the API) |
| `civitai_sync_state_dir` | `assets/` | where the state and archives live |
| `civitai_sync_import_state` | | the Docker service's state folder as Stash sees it; used by the import and the [overlap warning](#the-overlap-warning) |
| `civitai_sync_import_map` | | Docker path `=` Stash path, e.g. `/media=/data/civitai`; several separated by `;`; empty = same paths |

With the defaults, a 3,000-file collection fills in about 10 rounds (2–3 days), the same as Civitai Collection Sync.

### Looking up metadata on Civitai

The collection sync writes a sidecar for everything it downloads, and for files already in a synced folder. **Look up on Civitai** (Civitai Info tab, or the *Look up Civitai metadata* task) covers the rest of the library: every scene whose file name starts with a Civitai image id (`48213380.mp4`, `48213380_old name.png`, the same rule the sync uses to recognise files) and has no sidecar next to it. For each one it

1. asks Civitai for the image (`image.get`), its tags, its generation data and its post (up to four API calls), paced like the sync (`civitai_sync_api_sleep`, 2–5 s between calls; a 429 waits and retries);
2. writes the same sidecar the sync writes (schema `civitai-collection-sync/1`), plus the ComfyUI workflow files when the image has one;
3. fills the scene from it with the Civitai Info options (only empty fields unless *overwrite* is on).

It looks up at most `civitai_lookup_max` (100) files per run; the rest are left for the next run, which skips everything that has a sidecar now. It stops at once on a persistent 429 or a refused key, and after three errors in a row. An id Civitai doesn't know (or that the key can't see) is counted as *not on Civitai* and asked again next run. `dry_run=true` only counts the candidates and calls nothing. It uses the Civitai API key from the Collections tab; without one, only public safe-for-work images can be found. The file's folder must be writable by Stash. `civitai_path_filter` limits it like Preview. The result is in `assets/civitai_lookup.json` (per file: scene, path, id, `filled`/`written`/`not_found`/`rate_limited`/`error`).

### Recipes for LewdGen

[LewdGen](../LewdGen) can start an option of a run from a **known-good recipe**: the checkpoint, LoRAs and weights, prompt, negative prompt and settings of a picture you liked on Civitai. The sidecars hold exactly that, but they live next to the media on the Stash host, and LewdGen runs on another machine and never contacts Civitai itself. So Sourcerer collects them into one file that LewdGen reads through Stash:

- **`assets/civitai_recipes.json`** (schema `mrstash-sourcerer-recipes/1`): `{schema, updated_at, max, count, truncated, counts {sidecars, read, no_prompt, not_sidecar, unreadable, duplicates}, recipes: [...]}`. Each recipe is a trimmed sidecar (schema `civitai-collection-sync/1`), so LewdGen reads it like a sidecar file: `id`, `type`, `title`, `base_model`, `width`, `height`, `rating`, `nsfw_level`, `page_url`, `prompt`, `negative_prompt`, `generation`, `resources`, `hashes`, `civitai_resources`, `stats`, `synced_at`. It holds no file paths, no author and none of the raw answers.
- **Which sidecars:** every `.json` under the Stash library folders whose name starts with a Civitai image id (`48213380.json`, `48213380_name.json`; not `.workflow.json` / `.prompt.json`, not hidden folders), newest first, one per image id, only those with a prompt (Civitai hides the generation data of some posts), at most `civitai_recipes_max` (2000). That covers Sourcerer's collection sync, its look-up and the Docker service's sidecars. Sidecars from before 2.7.0 or from the Docker service have their hashes and `civitaiResources` only in the raw answer; the export lifts them out.
- **When:** after every sync round, after a *Look up Civitai metadata* that wrote sidecars, and with the **Export recipes for LewdGen** task. A failed export is a warning and never stops the round.
- **How LewdGen gets it:** Stash serves it at `/plugin/MRStashSourcerer/assets/civitai_recipes.json`, and the MRStashDeviceAuth sidecar (0.12.1+) passes it to a paired device at `/plugins/MRStashSourcerer/assets/civitai_recipes.json` (with **Plugin tools for headsets** on). LewdGen's Known-good page has **Read from Sourcerer**, which uses the same `STASH_URL` and device token as its style matching. LewdGen only reads the file and runs no task.
- Anyone who can open this Stash can read the file, as they can read the prompts in the scene details already.

### Opening the creator and tags in new tabs

Under each scene in the Civitai Info preview:

- **By *username*: their scenes** opens the studio named after the Civitai user (`/studios/<id>/scenes`), or the performer when creators are recorded as performers, so you see everything of theirs you already have. **videos on Civitai** opens `civitai.com/user/<name>/videos`. A creator with no studio or performer in Stash yet says *not in Stash yet*: apply, then preview again.
- **Open tag:** each of the sidecar's tags (post tags first) opens that tag's scene list (`/tags/<id>/scenes`), where Stash's own filter bar narrows it further. A tag Stash doesn't have yet is shown greyed, without a link.

They are ordinary links, so middle-click, Ctrl/Cmd-click, long-press and *Open in new tab* all work, and each tab is a normal Stash page whose filters live in its own address. Why links and not tabs inside the modal: Stash already has these list pages with paging, sorting and filters in the URL, and browser tabs come with back/forward, bookmarks and side-by-side windows; tabs inside a modal would have none of that and would have to fetch and draw scene lists themselves.

Performance, and the limits chosen:

- **Nothing loads until you open it.** The links are worked out during Preview from what it mostly loads anyway: Stash's tag list (once per preview), the studio/performer looked up once per creator name (cached for the run, shared with the lookups the preview already makes). Opening a link costs one normal Stash page load; nothing asks Civitai.
- **One tab per creator, tag and scene.** A plain click opens a tab named after it (`mrstash-tag-21`, `mrstash-studio-5`, `mrstash-scene-7`), so clicking the same tag again, from any row, goes back to the tab already showing it instead of opening another. The browser reloads that tab at the link's address, so filters you added there are reset. Middle-click and Ctrl-click always open a fresh tab (that's the browser's call). Civitai links open in a plain new tab with `noreferrer`, so civitai.com can't reach back into Stash; they aren't de-duplicated.
- **Caps.** The report keeps at most 40 tags per scene (`LINK_TAGS` in `MRStashSourcerer.py`), and a row shows 12 before **+N more**. Rows are still drawn 200 at a time. The links are only worked out for Preview, not by the scan hook or Apply.
- **No polling in background tabs.** The opened tabs don't run Sourcerer's modal, so they don't poll at all. And when the tab with the modal is in the background, its status poll and the Collections tab's refresh pause (they skip while `document.hidden`) and catch up when you come back.

### Tag filters on those pages: green, red and "(any of)"

The pages these links open use Stash's own filter sidebar. How it combines tags (checked in Stash v0.32, task #597):

- **Green tags must all be on a scene** ("includes all", AND). Adding another green tag never shows more scenes.
- **A red tag isn't switched off. It excludes**: it hides every scene that has it. To drop a tag from the filter, click it again; it disappears from the list.
- **(any of)** (offered at the top of the tag list once a tag is green) switches the green tags to OR. Then each extra tag *does* show more scenes.

So "A green, B red" means *A and not B*. If every one of a creator's A videos also has B, that shows nothing, while "A and B both green" shows them. It looks as if a narrower filter found more, but it's a different filter. To make this visible, Sourcerer's stylesheet (loaded on every Stash page) puts a red **not** before each red item and *Hides anything with:* above the red list, in the sidebar and in Edit Filter. How the filter works is unchanged: red items still let you try combinations.

![A green, B red: "not B", 0 scenes](docs/screenshots/filter-excluded-not.png)

On a tag's own page (`/tags/<id>/scenes`, what **Open tag** opens), Stash quietly adds that page's tag as a green one that the sidebar doesn't show, and switches a picked *(any of)* back to *includes all*.

### Why not gallery-dl

The stock Stash container has `python3` but no pip packages, and Sourcerer only uses the standard library. So the parts of gallery-dl that Civitai Collection Sync used are ported to `urllib` in `civitai_sync.py`: the tRPC calls (`collection.getAllUser` / `getById`, `image.getInfinite`, `post.getInfinite`, `post.get`, `tag.getVotableTags`, `image.getGenerationData`) with the same headers and cursor paging; the packed-answer decoding; the media URL rules; resumable `.part` downloads; the rate cap; and the 429 handling. Civitai's internal API is undocumented and can change. If listing or syncing starts failing with "answered in an unexpected shape", compare `civitai_sync.py` with gallery-dl's `extractor/civitai.py`.

## Tests

```
python3 -m unittest discover -s tests                         # the Python side (no network)
NODE_PATH=~/dev/cloudcli/node_modules node tests/ui_test.js   # the UI in jsdom (needs jsdom, react, react-dom)
SOURCERER_TEST_STASH=http://127.0.0.1:19897 python3 -m unittest tests.test_tag_filter_semantics   # throwaway Stash only: it adds data
```

The Python tests use a fake Stash. They cover the sidecar → scene values, dry runs that write nothing, a preview followed by applying a selection, idempotence, overwrite and tag modes, settings parsing, folder rule matching, and the hook doing both jobs. The UI test fakes GraphQL and the asset files. It covers the navbar button, opening the modal, Preview starting the task and ignoring a stale status, the report rows, the selection and *Apply N selected* sending only those ids, saving options without losing the rules, the folder tree, importing Sanitize's rules, the confirm dialog (focus, Tab, Esc cancels without closing the modal, Enter confirms, Cancel and confirm on rule delete, no native dialogs), a tab switch keeping state, and Esc. For the Collections tab it covers the cards (size, on disk, left, the bar, backoff, last run and error), the API key (saved trimmed and merged, then only "a key is saved"; never in the page or any field; Clear asks first and removes only the key; nothing runs without a key), loading the account's collections, adding one with the default folder or one picked in the library tree (with and without the name sub-folder), Esc closing only the picker, on/off, the per-collection limit (and blank going back to the global one), changing the folder, remove and re-check (each asking first), a pasted link running the Add task, Sync now for all or one collection, Resume and Pause, the running state and live progress from the job queue and status file, the stalled, stepping-aside, queued and one-round states, range and rate validation, saving the pacing settings, and the tab keeping its state across switches. `tests/test_civitai_sync.py` runs the collection sync against a fake Civitai (packed tRPC answers, paged listings, Range requests, scripted 429s and 404s) and a fake Stash (library folders, job queue, scans, plugin settings), with a fake clock. It covers listing private collections, downloading only what's new, files on disk kept and given a sidecar, never deleting (files removed on Civitai or deleted locally), re-check, the sleep before each file and between API calls, the per-round cap, the bandwidth cap, resuming a `.part` and a broken-off download, the video CDN-then-media-cache order, 429s (waiting inside the run, then 30 min / 1 h / 2 h rest, the round stopping, a clean run resetting it, a persistent 429 on a download), *sync now* ignoring the backoff, folders outside the library being refused, Post collections, stepping aside for queued jobs and carrying on mid-collection without listing again, waiting for and running the next round, the 40-minute handover, a second queued copy taking over, stop, the hook restarting a quiet loop, a collection's own `max_files` overriding the global cap, add/remove keeping the other settings, and that the API key goes only to the API and never into a file, log line, Stash call or error. `tests/test_takeover.py` covers moving over from the Docker service: path mapping (longest prefix, no mapping, malformed pairs), reading a real gallery-dl SQLite archive (image uuids and model keys, a corrupt file), recognising ids in file names, an import followed by a sync that downloads only what the Docker service never got (deleted files stay deleted, a file saved with another extension isn't fetched again, files on disk without an archive entry are skipped and get a sidecar, the next round downloads nothing), a dry run that writes nothing, importing twice, a wrong mapping, a folder outside the library or not mapped, a collection already synced elsewhere, off staying off, a missing state folder, re-check forgetting the imported archive, the plugin task, and the overlap warning (active, quiet, a parent folder, gone once turned off, other folders, an unreadable state). The UI test covers the import panel's preview, the confirm before importing and the warning on a card. `tests/test_lookup.py` covers *Look up Civitai metadata* against the same fake Civitai and Stash: which file names count (and which don't: `.json`, `.part`, hidden files, names without a leading id), a sidecar written with the sync's schema and the scene filled, the four API calls and the pause between them, a second run doing nothing, a dry run calling nothing, the per-run cap and an id Civitai doesn't have, selected scene ids only, a 429 stopping the run with everything else left, a refused key stopping at once, and the key never reaching a file or message. The UI test covers the *Look up on Civitai* button (the task, `scene_ids=all`, the run id and the message). `tests/test_recipes.py` covers the recipe fields in a new sidecar (and none when the generation data is hidden, the listing's meta when the generation call failed), the trimmed recipe (no raw answers, author or paths; hashes lifted out of older sidecars; the prompt from the raw answer), the export (newest first, one per image id, nested and `_name` sidecars, workflow, prompt, hidden and non-sidecar files left out, the cap), the setting, a sync round writing it (and not with the export off) and the plugin task; `tests/test_lookup.py` checks that a look-up refreshes it. `tests/` is `export-ignore`d, so it isn't shipped in the plugin zip.

## Where things came from

- **Civitai Info** is a port of `CivitaiCollectionSync/stash-plugin/CivitaiSceneInfo` (`civitai_scene_info.py`) with the same rules and output. Its settings are prefixed `civitai_` here, and its filename-index fallback (`--dir`) was left out; *Look up Civitai metadata* (task #567) fills that gap by asking Civitai for files named after an image id. Don't run both plugins' hooks on the same library. They'd each fill the same scenes, which does no harm, but it's twice the work.
- **Civitai collection sync** is a port of `CivitaiCollectionSync/collsync` (`civitai.py`, `runner.py`, `scheduler.py`, `state.py`, `sidecar.py`, `comfy.py`) and of the parts of gallery-dl's Civitai extractor it relied on, with the same defaults and the same sidecar format. Not ported: Model collections (with unpacking .zip packs) and the filename pattern setting. The web UI became the Collections tab (task #444). The import from the Docker service (task #445) reads its `state.json` and gallery-dl archives (`collsync/state.py`, gallery-dl's `archive.py`).
- **Folder Tags** is MRStashSanitize's Folder Tags tab and hook (task #305), with the same rule format. Sourcerer keeps its own `folder_tag_rules`. If both plugins have a rule for the same folder, both tag new files there, which does no harm because tags are only ever added.

## Status

- *Look up Civitai metadata* (task #567) uses Civitai's `image.get` tRPC call, which hasn't been tried against the real Civitai yet. Run it with `dry_run` first, then on a handful of scenes (`scene_ids`), and check the sidecars and the filled scenes.
- Not yet tested against a live Stash. Both test suites pass on fakes. The Collections tab hasn't been opened in a real Stash or on a real phone either. Check that the job queue's descriptions read `Running plugin task: …` (the running/paused state depends on it), and that the folder picker and the cards fit on a phone. The collection sync hasn't talked to the real Civitai yet either: before leaving it running, add one small collection, run *Sync Civitai collections once* and check the files, their `.json` and that Stash scanned them. Then check that a scan you start while the loop runs isn't held up for more than about 30 s. Before relying on it, run a Preview on a real library and apply a handful of rows.
- The import hasn't run against a real Civitai Collection Sync state folder. Mount it read-only, run **Preview** and check that each row's folder and counts look right before **Import**. Then check that the first *Sync now* reports almost everything as *already had*.
- Not in MRStashRepository's `plugins.txt` yet. Add `MRStashSourcerer https://github.com/mrtoadx/MRStashSourcerer.git` there once this is pushed.

## History

- **2026-12-20 (task #692):** recipes for LewdGen (2.7.0). Sidecars carry `hashes` and `civitai_resources` at the top level, and `generation` gains the model hash and schedule type. `assets/civitai_recipes.json` collects the generation recipes of the library's sidecars (after every sync round and look-up, or the *Export recipes for LewdGen* task, `civitai_recipes_max`), which LewdGen imports as known-good recipes through Stash or the MRStashDeviceAuth sidecar (0.12.1). See [Recipes for LewdGen](#recipes-for-lewdgen).
- **2026-12-20:** a Move over preview now says it's only a preview (2.6.1). The automatic preview after **Browse…** looked like a finished import, with every row saying *will be added*, so it was easy to stop there with no collections set up. The report now starts with "Preview only: nothing is set up yet" and an **Import N** button.
- **2026-12-20:** `with_metadata` in `civitai_sync.json` (2.6.1): per collection, how many of the files on disk have a Civitai `.json` metadata sidecar, so MR Stash iOS can show it next to the download progress (task #641).
- **2026-12-20:** file browser for the Move over panel (2.6.0). **Browse…** opens the filesystem Stash sees, files included, and only enables **Use this folder** on a folder holding Civitai Collection Sync's `state.json`. It shows that folder's collections, guesses the `/media` path mapping from the library folders and previews at once. **Choose library folder** sets the mapping from the library tree. Backed by a new read-only plugin operation, `mode: browse` (`runPluginOperation`, no job in the task queue). Tested live against the demo Stash.
- **2026-12-20 (task #597):** why a creator's scenes with tag A showed nothing but A + B showed some (2.5.1): a red tag in Stash's filter excludes, it isn't switched off, so "A, not B" can be empty when "A and B" isn't. Stash's backend is AND for green tags and never widens. The stylesheet now labels red filter items "not" with *Hides anything with:* above them. Tests: a CSS check in `ui_test.js` and `tests/test_tag_filter_semantics.py` against a throwaway Stash. See [Tag filters on those pages](#tag-filters-on-those-pages-green-red-and-any-of).
- **2026-12-20 (task #591):** open the creator and tags in new tabs (2.5.0). Each Civitai Info preview row links the creator (their studio or performer's scenes in Stash, their videos on Civitai) and up to 40 tags (each tag's scene list), as real links with one named tab per creator/tag/scene; the preview report gains `links`. Status polls pause while the page is in the background. See [Opening the creator and tags in new tabs](#opening-the-creator-and-tags-in-new-tabs).

- **2026-12-20 (task #589):** Civitai Info no longer slows down the longer it stays open (2.4.1). The status poll redrew every scene row every 0.7 s while a task ran, ran on `setInterval` so a slow Stash stacked overlapping requests, and gave each poll a new `?t=` address (a new cached response every time); the whole report was drawn at once, and every row got new callbacks on every render. Now polls run one at a time with `cache: "no-store"`, only a changed status redraws, rows are memoised and drawn 200 at a time (**Show more**), and the Collections tab's poll only redraws when something changed (plus once a minute for the "last heard" times).

- **2026-12-20 (task #567):** metadata look-up and the phone apps (2.4.0). *Look up Civitai metadata* (`civitai_lookup`, **Look up on Civitai** in Civitai Info) writes the sidecar for files named after a Civitai image id that don't have one and fills their scene, paced, capped per run (`civitai_lookup_max`). MRStashDeviceAuth 0.12.0 allowlists Sourcerer's tasks for paired devices and adds a write-only endpoint for the Civitai API key, so MR Stash for iPhone and Android can set the key and run the collection sync (their *Civitai sync* screens). Investigation for this task: the collection sync itself (listing, per-collection folders, slow resumable downloads, 429 backoff, keeping up to date, sidecars) was already here from tasks #443–#445; what was missing was a way to use it, and to enter the key, from the phone apps, plus a metadata query for files the sync didn't download.

- **2026-12-19 (task #445):** taking over from Civitai Collection Sync (2.3.0). The *Import from Civitai Collection Sync* task and the Collections tab's *Move over* panel import the Docker service's collections, folders (with an editable path mapping) and gallery-dl download archives, with a preview. Files on disk are recognised by the Civitai id at the start of their name, whatever the extension. There's a warning when both sync the same folder. Model collections stay with the Docker service (documented).

- **2026-12-19 (task #444):** the Collections tab (2.2.0). It covers the API key (save, *a key is saved*, clear; the key is never shown), loading your collections or pasting a link, a folder picker limited to the library, on/off, folder and a per-collection limit (new in the engine: `max_files` per collection), progress per collection, whether the scheduled sync is really running, Sync now, Pause/Resume, and the pacing settings. It uses the in-page dialogs only.

- **2026-12-19 (task #443):** the Civitai collection download moved into Sourcerer (2.1.0): `civitai_sync.py`, a standard-library port of Civitai Collection Sync's listing, downloading, pacing, backoff, archives, sidecars and ComfyUI workflows. It runs as plugin tasks that step aside for other Stash jobs, and asks Stash to scan the new files. A later task adds its UI.
- **2026-12-19 (task #436):** the three `window.confirm()` prompts in Folder Tags became an in-page dialog (2.0.1), since embedded browsers don't show native dialogs.
- **2026-12-19 (task #384):** became this Stash plugin (2.0.0). The Tampermonkey userscript that used to be here (select text → search Stash, send links to JDownloader) moved to MRStashDocs as `userscripts/mrstash-sourcerer/`, with its tests and docs (install, iOS, rule format). Since task #607 (2026-12-20) it lives in its own repo, `~/dev/userscripts/mrstash-sourcerer/`. Its history in this repo goes up to `f95af6c`.
- **2026-12-18 (task #290):** the Firefox extension "Scenes Toolkit" was rewritten as that userscript. The extension is in the history up to `924008e`.
- **`4498e61` (2026-09-07):** initial import of the Firefox extension.
