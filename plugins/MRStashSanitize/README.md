# MRStashSanitize

A [Stash](https://github.com/stashapp/stash) plugin with three tools, opened from the pencil icon in the navbar or from the MRStash menu (MRStashHub):

- **Filename Sanitizer**: finds tag-like words in file names (`_BigTag`, `#Tag`, `[Tag A, Tag B]`), removes them, renames the file and adds the matching tags, after you review the changes.
- **Organize**: brings your library folders together under one, with a folder per studio or performer, and clears up single-scene folders at the top. Plan first, disk space checks, undo.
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
| neither | What its folder's name says (next section). Otherwise it stays, listed under Needs review (or `_Unsorted`, if you name such a folder) |

- A scene already in its folder, or anywhere below it, stays. A second plan right after a run is empty, or only has what the first run made possible (a folder that now holds one scene).
- A folder that differs only by case, accents, spaces or punctuation is reused instead of making a near duplicate.
- Folder names are made safe for Linux, Windows and SMB. Two performers with the same name are told apart by their disambiguation.
- A performer isn't matched by a first name when another last name follows: a performer called just *Jessica*, or with that alias, isn't suggested for `Jessica Jones - Beach`. Two full names count as alike only if first and last name both are.
- Scenes without a studio or performer get suggestions from studio and performer names and aliases found in their folder and file names: whole words only, longest first, short and ordinary names only when they are the entire folder name. If no whole name is found, a name that is misspelled, run together or cut short (`rdbarnflms`, `zoe_miler`) is suggested too, when at least 90 percent of the spelling matches; if two names come that close, both are shown at 50 percent. Apart from the next section, the rules never apply a suggestion by themselves; a connected local model can confirm one (below). Saving it on the scene is a separate tick box.
- A name that is taken is never overwritten. You get a free name to accept, and a note if the two look like duplicates (same fingerprint).

### Fewer folders at the top

On by default (*Fewer folders at the top*). It is about the folders directly in a library folder. Like everything else it only makes the plan: what it moves is under **To move**, marked *by folder name* or *single scene*, and nothing moves before **Check** and **Move**.

| Folders like | What happens |
|---|---|
| `Zoe Miller - Beach`, `Zoe.Miller.Kitchen`, where Stash knows Zoe Miller but not that Zoe Miller is in the scenes | `<root>/Zoe Miller/` |
| `Jane Roe - Beach`, `jane.roe.pool`, a name Stash doesn't know | Two or more folders that start with the same name go to `<root>/Jane Roe/` |
| A folder with one scene and no name to go by, such as `Some Title/Some Title.mp4` | `<root>/Singles/` |
| A studio or performer with only one scene | No top folder of its own: a studio's scene goes to its performer's folder if that has other scenes, else to `Singles` |

- What Stash knows comes first, then the local model, then the folder name. A name counts if the folder starts with it (after a date or number); for a single scene also if its file starts with it, or if it is the only clear name there.
- An unknown name has to be two words that aren't ordinary ones, or stand before something like ` - `. It can still be a title instead of a person, so look at these before you move.
- A folder with several scenes joins such a group as it is, one level down: `Jane Roe/Jane Roe pack 1/`. A folder with several scenes that nothing else groups with stays under Needs review.
- **Nothing is left behind.** A single scene takes along everything in its folder. A few files get the scene's name in front (`cover.jpg` becomes `Some Title.cover.jpg`). With three or more pictures, or more than ten files, the folder stays as it is, one level down: `Singles/Some Title/`. If something can't come along (a gallery, a zip, a link, a video Stash doesn't know, a folder you left out), the scene waits under Needs review and says what would stay.
- If only the folder's name says what a file is, it goes into the file name: `Jane Roe - Beach/a8f3c2.mp4` becomes `Jane Roe/Jane Roe - Beach - a8f3c2.mp4`.
- Once a second scene of a studio or performer turns up, the next plan takes both to their own folder. To give a single scene its own folder now, pick its studio or performer on the scene.
- Scenes you, or the local model, placed in an earlier run stay there, also alone. Untick *Leave scenes alone that I placed by hand before* to have them looked at again.
- Another name for `Singles` can be set; empty leaves single scenes in their folders. Studios and performers that are all inside one folder (*More options*) don't count as top folders.

### What moves and what doesn't

- All files of a scene, together. If one can't move, the others go back.
- Files next to the video with the same name: `.srt`, `.vtt`, `.funscript`, `.nfo`, `.json` and images. Stash's own move leaves these behind. Other files with that name are listed as staying, unless the scene is alone in its folder (above).
- Renamed subtitles are rescanned afterwards, because Stash remembers subtitles by file name.
- Other images and galleries don't move, except with a whole folder as above. Scenes in a folder that is also a gallery, or that holds three or more other images, need your OK because they would be split up.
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

### Suggestions from a local model

Off until you turn it on. A model on a server of your own reads the names of scenes that the rules can't place and decides the doubtful matches. **Make plan** asks it too, after the rules' plan is saved, for at most ten minutes. Any server with an OpenAI-style API works: Ollama, LM Studio, llama.cpp's `llama-server` and others (`GET /v1/models`, `POST /v1/chat/completions` with streaming).

**What is sent, and where**

- The folder names below the library folder (the last three), the file name, an existing title, the rules' own guesses, and a few of your studios and performers that look alike, picked by code. No pictures, videos, full paths or scene ids.
- Only to the address you enter, and only if it is on this machine or your local network. The plugin follows no redirect, uses no proxy and has no other server to fall back to. If yours can't be used, the plan is made by the rules alone and says why.
- Models whose name ends in `-cloud` or `:cloud` (Ollama's way to run a model on the internet) aren't listed or used.
- The plugin can't see what the server does with a request. See *Does the server keep it local?* below.

**Set it up with Ollama**

1. Install [Ollama](https://ollama.com) on a computer with a good graphics card and get a model: `ollama pull gemma4:12b`. If the card has room for it, `qwen4:35b-a3b` guesses wrong less often (see *Is it worth it?*).
2. If Ollama isn't on the same system as Stash, let it listen on the network: set the environment variable `OLLAMA_HOST=0.0.0.0` for Ollama and restart it. It has no password, so allow port 11434 in the firewall only for the computer that runs Stash.
3. In the Organize tab press **Connect a local model…** (below the setup, no plan needed): enter the address and press **Save and test**.
4. Confirm the server (Ollama doesn't say whether it is local only), tick *Use a local model*, and pick a model or leave it on automatic.

| Where Stash runs | Address of Ollama |
|---|---|
| The same computer, no container | `http://127.0.0.1:11434` |
| Another computer on your network | `http://<its address>:11434` |
| Docker, Ollama on the Docker host | `http://host.docker.internal:11434`. On Linux add `extra_hosts: ["host.docker.internal:host-gateway"]` to the Stash service, and step 2 applies: inside a container `127.0.0.1` is the container itself |
| Docker, Ollama in the same Compose project | `http://ollama:11434` (the service's name) |

Others: LM Studio has port 1234 (*Serve on Local Network* on), `llama-server` has 8080 (`--host 0.0.0.0`, and `--api-key` for a key). The address may end in `/v1` or not, and may have a path before it. Enter an API key if the server wants one; over plain `http://` it crosses your network unencrypted. For an `https://` address with a certificate of its own, paste the CA certificate.

**With GenHub**

1. On the GenHub host, in its folder: `python3 -m genhub add-client stash-sanitize --title "Stash: Sanitize"` prints the base URL and the API key. The key is shown once; if it's lost, the same command with `--new-key` makes a new one and ends the old one.
2. Address: `https://<GenHub's IP address>:8091/llm` (with or without `/v1`). It needs no DNS. Use `https://`: GenHub answers `http://` from another computer with a redirect, which the plugin doesn't follow.
3. CA certificate: open `https://<GenHub's IP address>:8091/ca.crt` and paste the whole file, `-----BEGIN` and `-----END` lines included. To be sure it's the right one, compare it with `ca/ca.crt` in GenHub's data folder. GenHub's own domain (`https://<domain>/llm`) needs no CA certificate, but Stash has to be able to look the name up.

**Stash behind a VPN container (gluetun)**

With `network_mode: "service:gluetun"` or `container:gluetun`, Stash uses gluetun's network, so these settings go on the **gluetun** service. Docker refuses `extra_hosts` on Stash itself.

| Message in the tab | Cause | What to do |
|---|---|---|
| *The name … can't be looked up* | gluetun asks public DNS servers, which don't know a name that only your router has. It also drops answers that point to a private address | Enter the IP address. Or keep the name and add it to gluetun: `extra_hosts: ["models.example:192.168.1.20"]` |
| *doesn't answer* | gluetun's firewall blocks your network | On gluetun: `FIREWALL_OUTBOUND_SUBNETS=192.168.1.0/24` (your network; it must not overlap the VPN's own addresses) |
| *certificate isn't accepted* | The network works. The CA is missing, or the certificate is for another address | What the message says |

After a change to gluetun, recreate it and then the containers that use its network: `docker compose up -d --force-recreate gluetun stash`.

The key is kept in `<Stash config folder>/mrstash-sanitize/local_model.key` (mode 0600), never in Stash's settings, and is sent only to the address it was entered for. If you change the address, enter it again.

**Does the server keep it local?**

A server on your network can still pass requests on to the internet. It may declare that it doesn't with one optional field in its `GET /v1/models` answer:

```json
{"object": "list", "data": [{"id": "gemma4:12b", "object": "model"}], "local_only": true}
```

`"local_only": true` means: this server answers every request itself or on machines of the same local network, and never passes its contents to another network. Any other value, or no field, declares nothing. It is a promise of the server, which the plugin shows but can't check.

- Declared: the plugin says so, and asks again before every request. If the field disappears, it stops sending until you confirm the server yourself.
- Not declared (Ollama, LM Studio and most others): the plugin warns you and sends nothing until you confirm that address. Another address needs a new confirmation.

**Use**

- **What it is asked about**: every scene without a studio and performer (or with several performers), also those placed by their folder's name or as a single scene, and scenes that only lack a studio or only lack performers, if a name in Stash is in sight in their file name, folder or title. Scenes that are already in place aren't asked about.
- **What it does with them**
  - Sure, and the name really stands in the scene's names: the scene goes to **To move**, marked *placed by local model*. Turn this off with *Let the local model place scenes it is sure of*; then it only suggests.
  - Not sure, a name that isn't in Stash, or the rules read another name just as clearly: it stays where the rules had it (*Needs review*, or `Singles`) with its suggestion.
  - A guess of the rules that it judges wrong is turned down. It stays visible on the scene, and you can use it anyway.
  - A scene without performers gets the ones found in its names, also when its studio places it. A scene with a performer but no studio gets a studio to pick. Tick *Also save studios and performers on the scenes* to have them saved in Stash when the files move; a tick box on each scene leaves its performers out. Undo takes them off again.
- **Ask the local model** under *Needs review* goes on without the time limit, about ten scenes at a time. You can close the window or press **Stop**; started again, it goes on with the rest. It waits up to ten minutes for a server that is busy or starting up (status 429, 502, 503 or 504; it follows `Retry-After`). Stash runs one task at a time, so scans wait meanwhile.
- Like the rest of *To move*, what it placed is selected at first. Nothing moves before **Check** and **Move**.

**What it did** is at the top of the plan: whether it made all, part or none of it, how many scenes it placed, suggested for and couldn't tell, and how many guesses it turned down. If it did nothing, the reason is there: off, not asked, not reachable (with the error), stopped, or nothing to do. Each scene says what came from it, where it read the name, and what would have happened without it. *Show only its work* filters the list.

**Other buttons**

- **Find similar folders** proposes badly named folders that belong to one studio (`bluekite_07`, `Blue.Kite-3`). Nothing is ticked. Ticked folders become decisions for their scenes.
- *Not in Stash yet* marks a new name. Accepted, it's only a folder. Creating the studio or performer and setting it on the scenes is a tick box of its own, and so is filling in blank titles. Undo takes both off the scenes again, but leaves the created studio or performer in Stash.
- **Remove all its answers** deletes its suggestions and the stored answers.

**What is believed.** The model never gives a path and never moves anything. An answer counts only for a scene that was sent. An existing name needs support in the scene's own names, and initials or loose matches get at most 55 percent. To place a scene, the model has to be at least 80 percent sure of a studio or performer in Stash, and that name has to be there as a whole, or misspelled by no more than 10 percent, by code's own count. So a name that the model makes up, or a first name with another last name, places nothing. A new name must stand in the text letter for letter and may not be an ordinary word or one of your tags. Where most scenes of a folder agree they get one answer; where they contradict each other, only names that stand in the file's own name remain. File names are data: orders in them are ignored, and if a model obeyed one, these checks still apply.

**Is it worth it?** `tests/eval_models.py` has 73 made-up scenes with bad names, 53 of them with a name to find. No model was needed for most:

| All 73 scenes | Right | Wrong | Precision | Unknown |
|---|---|---|---|---|
| Whole names only (up to 1.4.0) | 4 of 53 | 2 | 67% | 92% |
| With similar spellings (1.5.0) | 37 of 53 | 2 | 95% | 47% |

Both wrong ones are file names that contain an order with a studio's full name in it. With 2,900 made-up names instead of 43 (`tests/eval_spelling.py`), 276 of 277 confident spelling suggestions were right, and 381 plain file names got none.

Since 1.7.0 a model is asked about all of them. The figures below are older: up to 1.6.3 it only got the 36 scenes the rules found nothing for, with a shorter prompt. They haven't been measured again.

Of those 36, 16 have a name to find: initials, names Stash doesn't have yet, and spellings further off. A looser spelling rule doesn't help there (from 80 percent: 3 right, 4 wrong). Two models on a GPU PC, asked about those 36:

| The 36 left over | Right | Wrong | Precision | Unknown | Time per scene |
|---|---|---|---|---|---|
| No model | 0 of 16 | 2 | 0% | 94% | |
| `qwen4:35b-a3b` | 16 of 16 | 3 | 84% | 47% | 3.8 s, loading included |
| `gemma4:12b` | 15 of 16 | 7 | 68% | 39% | 1.5 s, loading included |

So a model is worth it for what the spelling rule leaves, and `qwen4:35b-a3b` is the first choice on automatic. Both answered every request with valid JSON and refused nothing. The wrong ones are mostly plain descriptions read as names (`anna and the archer fish` as Ann Archer), so look through what it suggests and places before you move. The set is small, made up and not explicit: how often a model is right or refuses on your library may differ.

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
| `new_studio` or `new_performer` | Instead of those: a name that isn't in Stash. It gets the folder it would have as a studio or performer |
| `title` | Optional. Offered for scenes without a title |
| `reason`, `source` | Shown with the suggestion. New ones replace that source's earlier ones for the same scene |

The answer is `{saved, rejected: [{index, error}]}`. Suggestions are stored in `mrstash-sanitize/suggestions.json`. Only the plugin's own model task can place a scene; these always wait for you. The scenes that need one are the rows with `"status": "review"` and `no_match` or `multi_performer` in `codes` in `assets/organize_plan.json`, and those with `"basis": "single"`.

### The local model in the plan file

For the phone apps and other readers of `assets/organize_plan.json`:

| Field | |
|---|---|
| `model` | The whole plan: `message` (ready to show), `share` (`none`, `part`, `all`), `state` (`off`, `not_asked`, `done`, `stopped`, `error`) with `why`, `model` (its name), and counts: `placed`, `suggested`, `unknown`, `rejected`, `details`, `move`, `move_model`, `review`, `total`, `answered`, `failed`, `left` |
| `rows[].basis` | `model`: placed by it, with `basis_id` = `studio:<id>` or `performer:<id>` |
| `rows[].model` | `null`, or `result` (`placed`, `suggested`, `details`, `unknown`, `none`), `say` (ready to show), `where`, and `rejected` (suggestions it turned down) |
| `rows[].details` | Performers found for a scene without any |

In a decision for `organize_prepare`, `assign: true` on such a row saves its studio or performer and its `details`; `details: false` leaves the details out. The answer counts them in `assign`, `details` and `model`. While Make plan asks the model, the status file's `task` is `model`, and `organize_cancel` stops it; at the end it is `plan` again.

Rows that *Fewer folders at the top* made have `basis` `path` (`basis_id` = `studio:<id>`, `performer:<id>` or `run:<name>`) or `single`. `files[].others` counts the files that come along only because the scene is alone in its folder; they are part of `sidecars`. The code `companions` marks rows that would leave files behind; `accept: true` moves them anyway.

## Code

| File | |
|---|---|
| `MRStashSanitize.py`, `.js` | Filename Sanitizer, Folder Tags, entry point |
| `organize_plan.py` | Decides where files go. Changes nothing |
| `organize_folders.py` | What folder names say, and what else is in a scene's folder. Part of the planner |
| `organize_apply.py` | Moves files: drives, verified copy, journal, recovery, empty folders |
| `organize_tasks.py` | Talks to Stash, runs the tasks, answers the tab |
| `organize_ai.py` | Local model: candidates, prompts, what of an answer is believed |
| `local_model.py` | Local model: the only code that connects to anything but Stash |
| `MRStashSanitizeOrganize.js` | The Organize tab |

The headset app and MRStashDeviceAuth run *Scan for Dirty Filenames* and *Apply Sanitization* and read `sanitize_status.json` and `sanitize_report.json`. Keep those names, arguments and fields. Organize has its own files.

Tests use made-up files only:

```
python3 -m unittest discover -s tests       # about 5 s
python3 tests/e2e.py --shots /tmp/shots     # real Stash in Docker, real browser; about 35 s
python3 tests/e2e_folders.py                # the same for fewer folders at the top; about 20 s
python3 tests/e2e_model.py                  # the same with a stand-in model server; about 20 s
python3 tests/eval_models.py                # local models compared on made-up names (see its first lines)
```
