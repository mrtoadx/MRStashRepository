# MRStashSanitize

A [Stash](https://github.com/stashapp/stash) plugin with three tools, opened from the pencil icon in the navbar or from the MRStash menu (MRStashHub):

- **Filename Sanitizer**: finds tag-like words in file names (`_BigTag`, `#Tag`, `[Tag A, Tag B]`), removes them, renames the file and adds the matching tags, after you review the changes.
- **Organize**: brings your library folders together under one, with a folder per studio or performer. Plan first, disk space checks, undo.
- **Folder Tags**: tags everything below a library folder, and new files there as they are scanned.

Needs Python 3 where Stash runs (standard library only). Tested with Stash 0.32.0 and 0.32.1.

## Filename Sanitizer

**Scan Library** lists the changes; nothing happens until **Apply**. What Apply does to a scene:

- Tags are added. Tags you gave the scene since the scan stay.
- A title is left alone when the file name came from it. A blank title stays blank unless you tick **Fill blank titles from the file name** (or the plugin setting *Fill Blank Titles*, which the headset app uses too). An extension never ends up in a title.
- If Stash can't move the file, title and tags aren't touched and the row stays in the list with the reason.
- The studio folder is created next to the file's current folder, but never outside the library folder the file is in.

## Organize

1. Pick the library folder everything should go into, and which folders to take scenes from.
2. **Make plan**. Nothing moves yet.
3. Go through **To move** and **Needs review**, by current folder or by destination. Accept suggestions, pick another folder, or leave scenes out.
4. **Check** shows the exact numbers: files, bytes to copy, free space before and after, Folder Tags rules that are affected. Back up the database here before your first run.
5. **Move**. You can close the window. Afterwards: **Undo the run**, or **Empty folders…** to remove what was emptied.

If you use MRStashColdStorage, organize first and then preview it there.

### Rules

| The scene has | It goes to |
|---|---|
| a studio | `<root>/<Studio>/`, or `<root>/<Parent>/<Studio>/` with the parent option |
| no studio, one performer | `<root>/<Performer>/` |
| no studio, several performers | Needs review (or the first in the alphabet, or your favorite) |
| neither | Stays, listed under Needs review (or `_Unsorted`, if you name such a folder) |

- A scene already in its folder, or anywhere below it, stays. A second plan right after a run is empty.
- A folder that differs only by case, accents, spaces or punctuation is reused instead of making a near duplicate.
- Folder names are made safe for Linux, Windows and SMB. Two performers with the same name are told apart by their disambiguation.
- Scenes without a studio or performer get suggestions from studio and performer names and aliases found in their folder and file names: whole words only, longest first, short and ordinary names only when they are the entire folder name. A suggestion is never applied by itself. Saving it on the scene is a separate tick box.
- A name that is taken is never overwritten. You get a free name to accept, and a note if the two look like duplicates (same fingerprint).

### What moves and what doesn't

- All files of a scene, together. If one can't move, the others go back.
- Files next to the video with the same name: `.srt`, `.vtt`, `.funscript`, `.nfo`, `.json` and images. Stash's own move leaves these behind. Other files with that name are listed as staying.
- Renamed subtitles are rescanned afterwards, because Stash remembers subtitles by file name.
- Images and galleries don't move. Scenes in a folder that is also a gallery, or that holds three or more other images, need your OK because they would be split up.
- Files inside zips can't be moved one by one.

### Disk space and drives

A move on one drive is a rename and needs no space. A move to another drive is a copy, and Docker bind mounts count as different drives even when they're on the same disk. A plan that would leave less than the space to keep free (10 GB or 5 percent of the drive, the larger, unless you set it) is refused, with an offer to select what fits. Space is checked again before each file.

Stash can move files between drives itself, but without a checksum or a flush to disk, leaving half a file if it fails and blocking its database during the copy. So Organize copies the file, reads the copy back and compares SHA-256, then has Stash move an empty placeholder to update the scene's record, puts the copy in its place, and only then deletes the original. During that moment the original is called `.mrstash-keep-<id>`.

### When something goes wrong

- **Stop after this file** stops cleanly. Stopping the task in Stash's queue kills it; both can be resumed from the tab or by running the task *Organize: Apply*.
- Each move is written to a journal before and after it happens. Resume first finishes or takes back the file that was being moved.
- Every scene is checked again right before its move. One that changed since the plan is skipped with the reason.
- **Undo** moves the files back, newest run first, also saved suggestions and changed Folder Tags rules. It never overwrites and skips files that moved on.
- Organize never runs Stash's Clean.

State is kept in `<Stash config folder>/mrstash-sanitize/` (journals in `runs/`), so updating the plugin doesn't lose it.

### Suggestion interface

Other tools can add suggestions for scenes under Needs review. They show up next to the plugin's own, highest confidence first, and always need your OK. Run the operation `organize_suggest`, then make a new plan:

```graphql
mutation { runPluginOperation(plugin_id: "MRStashSanitize", args: { mode: "organize_suggest", suggestions: [
  { scene_id: "12", studio: "Red Barn Films", confidence: 0.8, reason: "logo in the first seconds", source: "my-model" }
] }) }
```

| Field | |
|---|---|
| `scene_id` | Stash's scene id |
| `studio`, `performer` or `folder` | One of them. A studio or performer that exists in Stash, by id, name or alias; or a folder below the destination. With both a name and a folder, the folder is used if the name is unknown |
| `confidence` | 0 to 1 (default 0.5) |
| `reason`, `source` | Shown with the suggestion. New ones replace that source's earlier ones for the same scene |

The answer is `{saved, rejected: [{index, error}]}`. Suggestions are stored in `mrstash-sanitize/suggestions.json`. The scenes that need one are the rows with `"status": "review"` and `no_match` or `multi_performer` in `codes` in `assets/organize_plan.json`.

## Code

| File | |
|---|---|
| `MRStashSanitize.py`, `.js` | Filename Sanitizer, Folder Tags, entry point |
| `organize_plan.py` | Decides where files go. Changes nothing |
| `organize_apply.py` | Moves files: drives, verified copy, journal, recovery, empty folders |
| `organize_tasks.py` | Talks to Stash, runs the tasks, answers the tab |
| `MRStashSanitizeOrganize.js` | The Organize tab |

The headset app and MRStashDeviceAuth run *Scan for Dirty Filenames* and *Apply Sanitization* and read `sanitize_status.json` and `sanitize_report.json`. Keep those names, arguments and fields. Organize has its own files.

Tests use made-up files only:

```
python3 -m unittest discover -s tests       # under a second
python3 tests/e2e.py --shots /tmp/shots     # real Stash in Docker, real browser; about 35 s
```
