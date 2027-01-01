# MRStash plugin repository

A plugin source for [Stash](https://github.com/stashapp/stash). Add it once and you can install and update all the MRStash plugins from Stash's own plugin manager.

**Source URL:**

```
https://mrtoadx.github.io/MRStashRepository/main/index.yml
```

## Install the plugins

1. In Stash, open **Settings → Plugins** and find **Available Plugins**.
2. Click **Add source**. Give it a name (`MRStash`, for example), paste the source URL above and set a local path (`mrstash`, for example). The local path is the folder Stash keeps this source's plugins in.
3. Open the new source, tick the plugins you want and click **Install**.
4. Reload the page in your browser so the plugins' buttons appear.

If you install more than one, add **MRStashHub** as well: it puts them all behind a single button in the navbar.

To update or remove plugins, use **Installed Plugins** on the same page: **Check for updates**, then **Update** or **Uninstall**.

## Available plugins

| Plugin | What it does |
|---|---|
| [MRStashHub](https://github.com/mrtoadx/MRStashHub) | One MRStash logo button in the navbar, with a menu that opens the other plugins' windows. Optional: without it, each plugin shows its own icon. |
| [MRStashSanitize](https://github.com/mrtoadx/MRStashSanitize) | Finds tag-like words in filenames, removes them, renames the file and adds the matching Stash tags, after you review the changes. Its Organize tab moves scenes into one folder per studio or performer, with a plan first, disk space checks and undo. Can also tag everything in a library folder. |
| [MRStashSourcerer](https://github.com/mrtoadx/MRStashSourcerer) | Downloads your Civitai collections into library folders and fills in scene details from Civitai, with a preview first. Can also tag everything in a library folder. |
| [MRStashTranscode](https://github.com/mrtoadx/MRStashTranscode) | Converts H.264 scenes to H.265, one at a time or in a batch by tag. Adds a codec badge to scene pages. |
| [MRStashVRTagger](https://github.com/mrtoadx/MRStashVRTagger) | Finds scenes that are missing the "Virtual Reality" tag or shouldn't have it. |
| [MRStashDupManager](https://github.com/mrtoadx/MRStashDupManager) | Finds duplicate scenes by perceptual hash and shows them side by side, so you can keep the best copy. |
| [MRStashDeviceAuth](https://github.com/mrtoadx/MRStashDeviceAuth) | Pairs VR headsets with Stash using a short code, and streams to them without giving them your API key. |
| [MRStashReaper](https://github.com/mrtoadx/MRStashReaper) | Finds scenes rated under a threshold, optionally by tag, and sends the ones you pick to MRStashDeviceAuth's delete queue. |
| [MRStashColdStorage](https://github.com/mrtoadx/MRStashColdStorage) | Syncs a library folder with a NAS, compressed and encrypted, or with an encrypted ZFS dataset. |

### Extra setup

Every plugin except MRStashHub and MRStashReaper needs Python 3 where Stash runs. Some need a little more:

- **MRStashTranscode** needs `ffmpeg` and `ffprobe` on the PATH.
- **MRStashDupManager** compares perceptual hashes, so generate those first: **Settings → Tasks → Generate**, with perceptual hashes (phash) enabled.
- **MRStashDeviceAuth** needs the Python packages `flask`, `requests` and `pyyaml`, and port 9997 reachable from the headset. See its [install steps](https://github.com/mrtoadx/MRStashDeviceAuth#install) for Docker; skip the `git clone` step if you installed it from this source.
- **MRStashReaper** needs MRStashDeviceAuth 0.16.0 or newer, which keeps the delete queue.
- **MRStashColdStorage** asks for your NAS details in its window. The first save shows a recovery code once. Store it somewhere safe: a new Stash can't read the NAS without it.

## Maintaining this repository

Each plugin lives in its own repo. [plugins.txt](plugins.txt) lists those repos, and [plugins/](plugins) holds copies of them. Don't edit the copies: the next sync overwrites them.

### Add a plugin

1. In the plugin's repo, put `<name>.yml` at the top level, with single-line `name:` and `version:` values and a `description:`. The filename becomes the plugin ID. Keep other `.yml` files out of the synced files, because the build lists every one it finds as a plugin.
2. Push that repo to a URL that can be cloned without signing in.
3. Add a line to `plugins.txt`: `<name> <git url> [branch or tag]`.
4. Push to `main`. The workflow copies the plugin in and publishes it.

If a plugin depends on others from this source, list them in its `.yml` as a comment: `# requires: MRStashHub`. Separate several with commas.

To remove a plugin, delete both its line in `plugins.txt` and its `plugins/<name>` folder.

### Publish an update

Push the change to the plugin's own repo. The [deploy workflow](.github/workflows/deploy.yml) syncs every plugin, commits what changed, and publishes the index and plugin zips to GitHub Pages. It runs:

- daily at 06:00 UTC;
- when `plugins/`, `plugins.txt` or `sync_plugins.sh` changes on `main`;
- when you start it from the Actions tab;
- when a plugin repo sends a `plugin-updated` event.

To publish as soon as a plugin is pushed, add this to the plugin's repo as `.github/workflows/notify-repository.yml`. It needs a `REPOSITORY_TOKEN` secret there: a fine-grained personal access token with **Contents: read and write** on MRStashRepository.

```yaml
name: Notify plugin repository
on:
  push:
    branches: [main, master]
jobs:
  notify:
    runs-on: ubuntu-latest
    steps:
      - run: gh api repos/mrtoadx/MRStashRepository/dispatches -f event_type=plugin-updated
        env:
          GH_TOKEN: ${{ secrets.REPOSITORY_TOKEN }}
```

### Sync and build locally

```bash
./sync_plugins.sh                # copy the plugins from their repos
./sync_plugins.sh --local ~/dev  # or from checkouts in ~/dev/<name>
bash build_site.sh _site/main    # build index.yml and the zips (needs zip)
```

- Only committed files are copied.
- If a repo can't be cloned or has no commits yet, the sync prints a warning and keeps the last copy. A plugin that was never synced stays out of the index until its repo has a first push.
- `.idea`, `.github`, `.gitignore` and `.gitattributes` are left out. To leave out more, add `<path> export-ignore` to the plugin repo's `.gitattributes`.
- The build replaces its output folder. Don't commit `_site`.

## License

[AGPL-3.0](LICENCE)
