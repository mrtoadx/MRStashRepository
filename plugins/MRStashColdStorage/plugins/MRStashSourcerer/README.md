# MRStash Sourcerer

A Stash plugin that fills your library in from where the files came from. It can also **download your Civitai collections into the library over time** (see [Civitai collection sync](docs/collection-sync.md)). It adds a **wand button** to Stash's navbar. The button opens a modal with three tabs:

1. **Civitai Info.** Sourcerer's own [collection sync](docs/collection-sync.md), or the separate [Civitai Collection Sync](../CivitaiCollectionSync) service, writes a `.json` sidecar next to every file it downloads (`48213380.mp4` → `48213380.json`). For every scene whose file has one, Sourcerer fills in:
   - **title**: the post title, or the uploaded filename if it says something (`ComfyUI_00042_` doesn't);
   - **details**: the post description as text, the prompt, the creator and the links;
   - **date** (published, else created) and **code** (the Civitai image id);
   - **URLs**: image page, post page, model page and creator profile;
   - **creator**: a studio named after the Civitai username, with its profile URL, avatar and the parent studio "Civitai". It can be a performer instead, both, or neither;
   - **tags**: the post's tags, then the image's Civitai tags.

   **Look up on Civitai** does the same for files named after a Civitai image id (`48213380.mp4`, `48213380_name.png`) that have no sidecar, such as files from another downloader: it asks Civitai for the image's metadata, writes the sidecar and fills the scene. See [Looking up metadata on Civitai](docs/metadata-lookup.md).

   Each previewed scene also says **who made it and its tags, as links that open in a new tab**: the creator's scenes in Stash and their videos on Civitai, and each tag's scene list in Stash. See [Opening the creator and tags in new tabs](docs/preview-links.md).

   **Preview** lists every scene that would change and what would change: the new title, date, studio, URLs and each tag. New tags and studios are marked *(new)*. Nothing is written until you **apply**, either everything selected or one row at a time. By default only empty fields are filled, and URLs and tags are only ever added, so a second run changes nothing. **Options** holds the settings below. They're saved as the plugin's settings, so the scan hook uses them too.

2. **Folder Tags.** Pick a library folder in the tree, then add tags to (or remove them from) every scene, image and gallery in it and its sub-folders. With *save as a rule* on, new files that a scan finds under that folder get the same tags automatically. The rules list shows every saved rule. You can delete rules there, re-apply all of them to what's already in their folders, and **import** the rules the Filename Sanitizer (MRStashSanitize) has saved.

3. **Collections.** Sets up and watches the [Civitai collection sync](docs/collection-sync.md): your API key, which collections go into which library folder, how far each one has got, and the pacing. See [The Collections tab](docs/collection-sync.md#the-collections-tab).

A new scene found by a scan gets both automatically: first the tags from matching folder rules, then the Civitai info if its file has a sidecar. Images and galleries get folder rule tags only.

The modal stays open while a task runs (only **Esc**, the ✕ or a click on the backdrop closes it, and none of them work while something is running). Switching tabs keeps each tab's work.

Confirmations (adding or removing tags on a folder, deleting a rule, importing Sanitize's rules, and in Collections clearing the key, removing or re-checking a collection, changing its folder and pausing the sync) open in an in-page dialog rather than the browser's `confirm()` box, which embedded browsers such as the headset's web view don't show. **Enter** or the confirm button goes ahead; **Esc**, *Cancel* or a click outside cancels. **Tab** stays inside the dialog, and focus goes back where it was when it closes.

## Install

From the MRStash plugin index (once it's listed there; see *Status*), or by hand: copy this folder (`MRStashSourcerer.yml`, `.py`, `.js`, `.css`, `civitai_sync.py`, `assets/`) into Stash's `plugins/` directory, then **Settings → Plugins → Reload plugins**. Reload the page, and the wand appears in the navbar. The plugin runs `python3` with only the standard library, so the stock Stash container needs nothing extra.

The Civitai sidecars have to be readable by Stash at the same paths it sees the media. That's the case when Civitai Collection Sync writes into a folder that's in your Stash library.

## Documentation

- [Settings and tasks](docs/settings-and-tasks.md): every Civitai Info and Folder Tags setting, the plugin tasks, running from a shell
- [Civitai collection sync](docs/collection-sync.md): how the sync behaves, [the Collections tab](docs/collection-sync.md#the-collections-tab), [the API key](docs/collection-sync.md#the-api-key), [setting it up](docs/collection-sync.md#setting-it-up), [how "over time" works](docs/collection-sync.md#keeping-it-going-how-over-time-works), its tasks, files and settings, why not gallery-dl
- [Moving over from Civitai Collection Sync](docs/moving-over.md): importing the Docker service's collections and archives, [the overlap warning](docs/moving-over.md#the-overlap-warning), [when to keep the Docker service](docs/moving-over.md#when-to-keep-the-docker-service)
- [Looking up metadata on Civitai](docs/metadata-lookup.md): sidecars for files the sync didn't download
- [Recipes for LewdGen](docs/recipes.md): `assets/civitai_recipes.json`
- [Opening the creator and tags in new tabs](docs/preview-links.md), and [tag filters: green, red and "(any of)"](docs/preview-links.md#tag-filters-on-those-pages-green-red-and-any-of)
- [Tests](docs/testing.md): how to run them and what they cover
- [Origins and history](docs/history.md): where things came from, and the changelog

## Status

- *Look up Civitai metadata* (task #567) uses Civitai's `image.get` tRPC call, which hasn't been tried against the real Civitai yet. Run it with `dry_run` first, then on a handful of scenes (`scene_ids`), and check the sidecars and the filled scenes.
- Not yet tested against a live Stash. Both test suites pass on fakes. The Collections tab hasn't been opened in a real Stash or on a real phone either. Check that the job queue's descriptions read `Running plugin task: …` (the running/paused state depends on it), and that the folder picker and the cards fit on a phone. The collection sync hasn't talked to the real Civitai yet either: before leaving it running, add one small collection, run *Sync Civitai collections once* and check the files, their `.json` and that Stash scanned them. Then check that a scan you start while the loop runs isn't held up for more than about 30 s. Before relying on it, run a Preview on a real library and apply a handful of rows.
- The import hasn't run against a real Civitai Collection Sync state folder. Mount it read-only, run **Preview** and check that each row's folder and counts look right before **Import**. Then check that the first *Sync now* reports almost everything as *already had*.
- Not in MRStashRepository's `plugins.txt` yet. Add `MRStashSourcerer https://github.com/mrtoadx/MRStashSourcerer.git` there once this is pushed.
