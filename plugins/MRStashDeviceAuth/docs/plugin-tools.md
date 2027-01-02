# MR Stash plugin tools (headset)

The MR Stash button in the headset's Stash Browser opens tools for the other
MRStash plugins: Filename Sanitizer (MRStashSanitize, with its Folder Tags),
VR Tagger (MRStashVRTagger), Duplicate Manager, Transcode and Sourcerer
(MRStashSourcerer; the phone apps use it). The headset
doesn't do the work itself. It asks the sidecar to start the plugin's own task
(`runPluginTask`) and reads the report the task writes to the plugin's
`assets/` folder, as the plugin's page in Stash does. Install the plugins in
Stash as usual.

This is **off by default**. Turn on **Device Auth → Settings → Plugin tools
for headsets** in Stash. While it is on:

- `/plugins/run` starts only the tasks listed in `PLUGIN_TOOLS` in
  `MRStashDeviceAuth_sidecar.py`, with only the listed arguments. The headset
  always transcodes to a new file (`copy_to_new` is forced on); it never
  overwrites an original. Transcode Scene also takes `container=mp4`
  (MRStashTranscode 1.5.0+), which the iPhone app sends to turn a file iOS
  can't play into an iOS-compatible `.mp4`.
- `/graphql` also accepts `tagCreate`, `bulkSceneUpdate`, `bulkImageUpdate` and
  `bulkGalleryUpdate` from paired devices (`PLUGIN_TOOL_MUTATIONS`). The
  plugins' own UIs use these to create tags and tag everything under a folder.
- Applying the Filename Sanitizer renames and moves files on disk.
- **Organize (MRStashSanitize 1.6.0+, sidecar 0.17.0, task #1882):** the phone
  apps plan, check, move, resume, undo and remove empty folders with the
  plugin's own tasks, and `POST /plugins/MRStashSanitize/operation` runs the
  plugin operations its Organize tab uses (`organize_info`, `organize_prepare`,
  …; the list with argument types is in `PLUGIN_TOOLS`). A device can't name a
  path to move: *Organize: Apply* only carries out a list the plugin checked and
  saved on the server. It can back up Stash's database, and set up the local
  model server with the plugin's own rules (only on the local network, confirmed
  per address). The model server's API key goes in once and never comes back,
  and the sidecar logs no argument values. `organize_suggest` is left out: it is
  for other tools on the server. How the apps call it all is in MRStashiOS
  `Shared/organize.md`.
- **Cold Storage (MRStashColdStorage 1.5.0+, sidecar 0.18.0, task #1899):** the
  phone apps list the folders it backs up with their sync status, change that
  list, and browse folder names on the server to pick one. Not the storage's
  login or key, and no tasks. Routes and examples are in
  [cold-storage.md](cold-storage.md).
- **Sourcerer (MRStashSourcerer 2.4.0+, sidecar 0.12.0):** Civitai Info
  (preview/apply), its Folder Tags rules, *Look up Civitai metadata* and the
  Civitai collection sync (list the account's collections, add/remove/re-check
  one with its folder and limit, sync once, start/stop the keeps-running sync,
  status) are allowlisted with their report files. *Import from Civitai
  Collection Sync* is not: it reads arbitrary server paths, so it stays in
  Sourcerer's window in Stash. A collection's folder must be inside a Stash
  library folder; Sourcerer refuses any other.
- **LewdGen reads Sourcerer's recipes (MRStashSourcerer 2.7.0+, sidecar
  0.12.1, task #692):** `GET /plugins/MRStashSourcerer/assets/civitai_recipes.json`
  passes on the generation recipes (prompt, checkpoint, LoRAs and weights,
  settings) Sourcerer exports from its Civitai sidecars. LewdGen, paired like a
  headset, imports them as known-good recipes. It needs **Plugin tools for
  headsets** on, like every `/plugins/` path, and only reads: it runs no task.
- **The Civitai API key is write-only for devices.** The phone apps save it with
  `POST /plugins/MRStashSourcerer/civitai-key` (merged into Sourcerer's
  settings) and only ever get `{saved: true|false}` back. The sidecar doesn't log
  it. Every `/graphql` answer has secret plugin settings (`SECRET_PLUGIN_SETTINGS`,
  for now Sourcerer's `civitai_api_key`) replaced by `********`, so a paired
  device reading `configuration { plugins }` sees only that a key is set. Anyone
  logged in to Stash's own web UI can still read it there (Sourcerer's README
  says so).

---

Back to the [README](../README.md).
