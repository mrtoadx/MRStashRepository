# MRStashReaper

A Stash plugin that finds low-rated scenes and sends the ones you pick to the delete queue of
[MRStashDeviceAuth](https://github.com/mrtoadx/MRStashDeviceAuth).

1. Open **Stash Reaper** from the MRStash menu (or its own navbar icon without MRStashHub).
2. Set **Rating under**, and optionally tags. "Under 2 stars" doesn't include 2-star scenes. Child tags count.
   Unrated scenes are left out unless you tick **Include unrated scenes**.
3. **Scan**, then tick scenes, shift-click a range, or **Select all** (every scene found, not only the rows shown).
4. **Reap**. The scenes appear in **Device Auth → Pending Actions**, where you approve or deny them.

**If "Auto-approve delete requests" is on in Device Auth, reaped scenes are deleted immediately.** The Reaper asks
"Are you sure?" first and says whether the video files go too. Turning auto-approve off stops what hasn't been
deleted yet.

Scenes already in the queue can't be picked again. Scenes whose deletion you denied in the last 30 days are marked
"Denied before", and Select all skips them. Ratings and tags are checked again when you press Reap.

## Install

From the MRStash plugin source (see [MRStashRepository](https://github.com/mrtoadx/MRStashRepository)). It needs
MRStashDeviceAuth 0.16.0 or newer with its sidecar running. Without it you can scan but not reap. There are no
settings or tasks.

## Development

The plugin is JavaScript and CSS only and has no delete call of its own: everything goes through
`window.MRStashDeviceAuth.requestDeletes()`. The reasons behind it are in [docs/design.md](docs/design.md).

```bash
NODE_PATH=~/dev/cloudcli/node_modules node tests/reaper_test.js   # the window, in jsdom
python3 tests/e2e.py [screenshot folder]                          # everything, in a throwaway Stash container
```
