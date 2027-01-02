"""Organize: the part that talks to Stash. Loads the library, runs the tasks and answers the Organize tab.

Tasks (runPluginTask): Organize: Suggest With Local Model, Organize: Find Similar Folders, Organize: Plan, Organize: Apply, Organize: Undo Last Run, Organize: Remove Empty Folders.
Operations (runPluginOperation, args.mode): organize_info, organize_prepare, organize_prepare_undo, organize_results,
organize_cancel, organize_empty_folders, organize_backup, organize_suggest, organize_model_info, organize_model_save,
organize_model_groups, organize_model_forget.

State is in <Stash config folder>/mrstash-sanitize/, so a plugin update can't wipe the journal:
  library.json      what the last plan was made from     options.json   the last options
  jobs/<run>.json   a checked list of moves              runs/<run>.jsonl   its journal
  placed.json       scenes put somewhere by hand         suggestions.json   suggestions from other tools
  local_model.key   the model server's key (0600) model.json         the model server: on or off, address, model
  model_cache.jsonl what the model answered      model_groups.json  folders that may be one studio
  model_answers.json  which scenes it was asked about, the guesses it turned down, and how the last time went
The tab reads assets/organize_plan.json and assets/organize_status.json.
"""

import json
import os
import re
import time
import urllib.error
import urllib.request

import local_model as lm
import organize_ai as ai
import organize_apply as oa
import organize_plan as op

PLUGIN_ID = "MRStashSanitize"
RULE_PLUGINS = ("MRStashSanitize", "MRStashSourcerer")
RULES_SETTING = "folder_tag_rules"
MODEL_TASKS = {"Organize: Suggest With Local Model": "model", "Organize: Find Similar Folders": "groups"}
TASKS = (*MODEL_TASKS, "Organize: Plan", "Organize: Apply", "Organize: Undo Last Run", "Organize: Remove Empty Folders")
PAGE = 500
MODEL_TIME, MODEL_WAIT = 600, 30    # seconds: how long Make plan asks the local model, and waits for one that is busy

SCENE_FIELDS = """id title studio { id } performers { id }
  files { id path size zip_file { id } fingerprints { type value } }"""


class UserError(Exception):
    """Shown to the user as is."""


def _log(level, text):
    import sys
    print(f"\x01{level}\x02{str(text).replace(chr(10), ' ')}", file=sys.stderr, flush=True)


def write_json(path, data):
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


# ── Stash ─────────────────────────────────────────────────────────────────────

class Stash:
    def __init__(self, url, headers):
        self.url, self.headers = url, {"Content-Type": "application/json", **headers}

    def call(self, query, variables=None):
        req = urllib.request.Request(self.url, json.dumps({"query": query, "variables": variables or {}}).encode(),
                                     self.headers, method="POST")
        try:
            with urllib.request.urlopen(req) as r:
                res = json.loads(r.read())
        except urllib.error.HTTPError as e:
            try:
                res = json.loads(e.read())
            except ValueError:
                raise oa.StashGone(f"Stash answered HTTP {e.code}")
            if not isinstance(res, dict) or not res.get("errors"):
                raise oa.StashGone(f"Stash answered HTTP {e.code}")
        except (OSError, ValueError) as e:
            raise oa.StashGone(f"Stash doesn't answer: {e}")
        if res.get("errors"):
            raise oa.MoveError("Stash: " + str(res["errors"][0].get("message")))
        return res.get("data") or {}

    def move_file(self, file_id, folder, name):
        d = self.call("mutation M($i: MoveFilesInput!) { moveFiles(input: $i) }",
                      {"i": {"ids": [file_id], "destination_folder": folder, "destination_basename": name}})
        if not d.get("moveFiles"):
            raise oa.MoveError("Stash didn't move the file")

    def file_path(self, file_id):
        try:
            d = self.call("query F($id: ID) { findFile(id: $id) { path } }", {"id": file_id})
        except oa.MoveError:
            return None
        return (d.get("findFile") or {}).get("path")

    def file_id(self, path):
        """Id of Stash's record for a path (an image next to a video can have one), or None."""
        try:
            d = self.call("query F($p: String) { findFile(path: $p) { id } }", {"p": path})
        except oa.MoveError:
            return None
        return (d.get("findFile") or {}).get("id")

    def scene(self, scene_id):
        return self.call(f"query S($id: ID) {{ findScene(id: $id) {{ {SCENE_FIELDS} }} }}", {"id": scene_id}).get("findScene")

    def pages(self, field, item, fields, filter_type=None, filter_arg=None, flt=None, progress=None):
        page, got = 1, 0
        extra = f", $x: {filter_type}" if flt else ""
        arg = f", {filter_arg}: $x" if flt else ""
        while True:
            d = self.call(f"query P($f: FindFilterType{extra}) {{ {field}(filter: $f{arg}) {{ count {item} {{ {fields} }} }} }}",
                          {"f": {"page": page, "per_page": PAGE, "sort": "id", "direction": "ASC"}, **({"x": flt} if flt else {})})[field]
            yield from d[item]
            got += len(d[item])
            if progress:
                progress(got, d["count"])
            if got >= d["count"] or not d[item]:
                return
            page += 1

    def config(self):
        return self.call("query { configuration { general { stashes { path excludeVideo excludeImage } excludes } plugins } }")["configuration"]


def _scene(s):
    return {"id": s["id"], "title": s.get("title") or "", "studio_id": (s.get("studio") or {}).get("id"),
            "performer_ids": [p["id"] for p in s.get("performers") or []],
            "files": [{"id": f["id"], "path": f["path"], "size": f["size"], "zip": bool(f.get("zip_file")),
                       "fingerprints": {x["type"]: x["value"] for x in f.get("fingerprints") or []}} for f in s["files"]]}


def load_rules(plugins):
    out = []
    for pid in RULE_PLUGINS:
        try:
            rules = json.loads((plugins.get(pid) or {}).get(RULES_SETTING) or "[]")
        except ValueError:
            continue
        out += [{**r, "plugin": pid} for r in rules if isinstance(r, dict) and r.get("folder_path")] if isinstance(rules, list) else []
    return out


def load_library(stash, progress=lambda done, total: None):
    cfg = stash.config()
    lib = {"stashes": cfg["general"]["stashes"], "excludes": cfg["general"]["excludes"], "rules": load_rules(cfg.get("plugins") or {})}
    lib["studios"] = {s["id"]: {"name": s["name"], "aliases": s["aliases"], "parent_id": (s.get("parent_studio") or {}).get("id")}
                      for s in stash.pages("findStudios", "studios", "id name aliases parent_studio { id }")}
    lib["performers"] = {p["id"]: {"name": p["name"], "disambiguation": p.get("disambiguation") or "",
                                   "aliases": p["alias_list"], "favorite": p["favorite"]}
                         for p in stash.pages("findPerformers", "performers", "id name disambiguation alias_list favorite")}
    lib["tags"] = [t["name"] for t in stash.pages("findTags", "tags", "id name")]
    lib["gallery_folders"] = {g["folder"]["path"]: g["id"] for g in stash.pages("findGalleries", "galleries", "id folder { path }")
                              if g.get("folder")}
    lib["scenes"] = [_scene(s) for s in stash.pages("findScenes", "scenes", SCENE_FIELDS, progress=progress) if s["files"]]
    return lib


# ── State ─────────────────────────────────────────────────────────────────────

class State:
    def __init__(self, config_dir, assets_dir):
        self.dir, self.assets = os.path.join(config_dir, "mrstash-sanitize"), assets_dir
        for d in (os.path.join(self.dir, "jobs"), os.path.join(self.dir, "runs"), assets_dir):
            os.makedirs(d, exist_ok=True)
        try:
            os.chmod(self.dir, 0o700)
        except OSError:
            pass
        self._last = 0

    def path(self, *parts):
        return os.path.join(self.dir, *parts)

    def journal(self, run):
        if not re.fullmatch(r"[0-9A-Za-z_-]+", run or ""):
            raise UserError("Unknown run")
        return oa.Journal(self.path("runs", run + ".jsonl"))

    def job(self, run):
        if not re.fullmatch(r"[0-9A-Za-z_-]+", run or ""):
            raise UserError("Unknown run")
        job = read_json(self.path("jobs", run + ".json"))
        if not job:
            raise UserError("That list of moves is gone. Check the selection again.")
        return job

    def status(self, force=True, **data):
        now = time.time()
        if not force and now - self._last < 0.5:
            return
        self._last = now
        write_json(os.path.join(self.assets, "organize_status.json"), {"updated_at": int(now), **data})

    def runs(self):
        """Runs that got as far as starting, oldest first."""
        out = []
        for name in sorted(os.listdir(self.path("runs"))):
            if not name.endswith(".jsonl"):
                continue
            ev = oa.Journal(self.path("runs", name)).read()
            head = next((e for e in ev if e["ev"] == "run"), None)
            if not head:
                continue
            end = next((e for e in reversed(ev) if e["ev"] in ("end", "run")), None)
            moved = oa.net_moves(ev)
            out.append({"id": name[:-6], "kind": head["kind"], "of": head.get("of"), "started": int(head["t"]), "rows": head["rows"],
                        "finished": bool(end and end["ev"] == "end" and not end.get("cancelled")),
                        "moved": len(moved), "done": sum(r["status"] == "done" for r in oa.row_results(ev).values()),
                        "undoable": head["kind"] == "apply" and bool(moved)})
        undone = {r["of"] for r in out if r["kind"] == "undo" and r["finished"]}
        for r in out:
            r["undone"] = r["id"] in undone
            r["undoable"] = r["undoable"] and not r["undone"]
        return out

    def lock(self):
        """Only one Organize task at a time, also if Stash was restarted and an old one still runs."""
        f = open(self.path("lock"), "w")
        try:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except ImportError:
            pass
        except OSError:
            raise UserError("Another Organize task is still running.")
        return f


def read_suggestions(state, lib):
    """{scene_id: [suggestion]} from suggestions.json; unusable entries are left out."""
    out = {}
    for raw in (read_json(state.path("suggestions.json")) or {}).get("suggestions", []):
        try:
            sid, s = op.normalize_suggestion(raw, lib["studios"], lib["performers"])
        except ValueError:
            continue
        if s["source"] == ai.SOURCE and raw.get("sure") is True and not s["kind"].startswith("new_"):
            s["sure"] = True
        out.setdefault(sid, []).append(s)
    for v in out.values():
        v.sort(key=lambda s: -s["confidence"])
    return out


# ── Plan ──────────────────────────────────────────────────────────────────────

def _build(state, lib, options, model=True, **kw):
    """The plan with everything that is known besides the library. model=False: as if the local model had never been asked."""
    found = read_suggestions(state, lib)
    if not model:
        found = {k: [x for x in v if x["source"] != ai.SOURCE] for k, v in found.items()}
    vols = oa.Volumes()
    plan = op.build_plan(lib, options, op.Disk(), vols, suggestions=found, placed=read_json(state.path("placed.json"), {}),
                         answers=_answers(state).get("scenes") if model else None, **kw)
    plan["space"] = op.space_check([r for r in plan["rows"] if r["status"] == "move"], vols, plan["options"]["reserve_bytes"])
    return plan


def task_plan(stash, state, args, local=None, sleep=time.sleep):
    options = args.get("options")
    options = json.loads(options) if isinstance(options, str) and options else options or read_json(state.path("options.json"))
    if not options:
        raise UserError("Open the Organize tab first: pick a destination and press Make plan.")
    run, cancel, local = str(args.get("run_id") or ""), state.path("cancel"), local or _local(state)
    if os.path.exists(cancel):
        os.unlink(cancel)
    st = {"status": "running", "task": "plan", "run_id": run}
    state.status(**st, message="Reading the library…", progress=1)

    def reading(got, total):
        state.status(force=False, **st, message=f"Reading scenes {got}/{total}…", progress=2 + int(48 * got / max(total, 1)))
        _log("p", 0.5 * got / max(total, 1))
    lib = load_library(stash, reading)

    def planning(n, total):
        state.status(force=False, **st, message=f"Planning {n}/{total}…", progress=50 + int(45 * n / max(total, 1)))
        _log("p", 0.5 + 0.45 * n / max(total, 1))
    plan = _build(state, lib, options, progress=planning)
    plan["generated_at"] = int(time.time())
    plan["plan_id"] = f"{int(time.time() * 1000)}"
    saved, path = {"plan_id": plan["plan_id"], "library": lib}, os.path.join(state.assets, "organize_plan.json")
    asks = local.settings["enabled"] and plan["options"]["ask_model"]
    _save_run(state, {"state": "not_asked" if local.settings["enabled"] else "off"})
    _tell_model(state, plan)
    write_json(state.path("library.json"), saved)
    write_json(state.path("options.json"), plan["options"])
    write_json(path, plan)                          # complete without the model, whatever happens to that
    if asks:
        # The plan is there from here on, so this part looks like the model's own task: it can be stopped.
        now, until = {"done": 0, "failed": 0, "skipped": 0, "total": 0, "progress": 1}, time.monotonic() + MODEL_TIME
        _ask(state, {**st, "task": "model"}, now, local, sleep, lib, plan["options"], lambda: time.monotonic() > until, MODEL_WAIT, "The plan is made. ")
        plan = _rebuild(state, path, plan, saved)
    c = plan["counts"]
    msg = f"{c['move']} scenes to move, {c['review']} need a decision, {c['in_place']} already in place." + (" " + plan["model"]["message"] if asks else "")
    state.status(**{**st, "status": "done"}, message=msg, progress=100)
    _log("i", "Organize plan: " + msg)


# ── Checking a selection ──────────────────────────────────────────────────────

def _job_rows(rows):
    return [{"id": r["id"], "title": r["title"], "basis": r["basis"], "basis_id": r["basis_id"], "manual": r["manual"],
             "assign": r["assign"], "create": r["create"], "save_details": r["save_details"], "set_title": r["set_title"], "dest_folder": r["dest_folder"], "had": r.get("had"),
             "files": [{k: f[k] for k in ("id", "old", "new", "size", "sidecars")} for f in r["files"]]} for r in rows]


def op_prepare(stash, state, args):
    saved = read_json(state.path("library.json"))
    options = read_json(state.path("options.json"))
    if not saved or not options or str(args.get("plan_id")) != saved["plan_id"]:
        raise UserError("This plan is out of date. Make a new one.")
    lib, decisions = saved["library"], json.loads(args.get("decisions") or "{}")
    selected = [str(s) for s in json.loads(args.get("selected") or "[]")]
    if not selected:
        raise UserError("Nothing is selected.")
    vols = oa.Volumes()
    plan = op.build_plan(lib, options, op.Disk(), vols, decisions=decisions, selected=selected, placed=read_json(state.path("placed.json"), {}),
                         suggestions=read_suggestions(state, lib), answers=_answers(state).get("scenes"))
    rows = [r for r in plan["rows"] if r["status"] == "move"]
    space = op.space_check(rows, vols, plan["options"]["reserve_bytes"])
    run = time.strftime("%Y%m%d-%H%M%S") + f"-{os.getpid() % 1000:03d}"
    job = {"run": run, "kind": "apply", "plan_id": saved["plan_id"], "options": plan["options"], "rows": _job_rows(rows),
           "rules": plan["rules"]}
    if rows and space["fits"]:
        write_json(state.path("jobs", run + ".json"), job)
    return {"run": run if rows and space["fits"] else None, "rows": len(rows), "files": sum(len(op.moves_of(r)) for r in rows),
            "sidecars": sum(len(f["sidecars"]) for r in rows for f in r["files"]), "assign": sum(r["assign"] for r in rows), "details": sum(bool(r["save_details"]) for r in rows), "model": sum(r["basis"] == "model" for r in rows),
            "create": sorted({r["basis_id"].split(":", 1)[1] for r in rows if r["create"]}, key=str.casefold),
            "create_scenes": sum(r["create"] for r in rows), "titles": sum(bool(r["set_title"]) for r in rows),
            "bytes": sum(f["size"] for r in rows for f in op.moves_of(r)),
            "space": space, "folders": plan["folders"], "rules": plan["rules"], "warnings": plan["warnings"] + space["warnings"],
            "undecided": [{"id": r["id"], "reason": "; ".join([r["reason"]] + r["notes"]), "files": r["files"],
                           "status": r["status"], "duplicates": r["duplicates"]}
                          for r in plan["rows"] if r["status"] != "move"],
            "first_run": not any(r["kind"] == "apply" for r in state.runs())}


def op_prepare_undo(stash, state, args):
    runs = state.runs()
    of = args.get("run") or next((r["id"] for r in reversed(runs) if r["undoable"]), None)
    if not of or not any(r["id"] == of and r["undoable"] for r in runs):
        raise UserError("There is no run to undo.")
    later = [r["id"] for r in runs if r["id"] > of and r["undoable"]]
    if later:
        raise UserError("Undo the newer runs first.")
    events = state.journal(of).read()
    byrow = {}
    for m in oa.net_moves(events):
        byrow.setdefault(m["row"], []).append(m)
    vols, rows = oa.Volumes(), []
    for rid, moves in byrow.items():
        files = [{"id": m["file_id"], "old": m["new"], "new": m["old"], "size": oa._size(m["new"]) or 0, "sidecars": []}
                 for m in moves if m["kind"] == "video"]
        side = [{"old": m["new"], "new": m["old"], "size": oa._size(m["new"]) or 0} for m in moves if m["kind"] != "video"]
        if not files:
            files = [{"id": None, "old": None, "new": None, "size": 0, "sidecars": []}]
        files[0]["sidecars"] = side
        rows.append({"id": rid, "title": "", "basis": None, "basis_id": None, "manual": False, "assign": False,
                     "dest_folder": None, "files": files})
    # Nothing is kept free here: the files only go back to where they already were.
    space = op.space_check([{**r, "files": [f for f in r["files"] if f["new"]]} for r in rows], vols, 0)
    run = time.strftime("%Y%m%d-%H%M%S") + f"-{os.getpid() % 1000:03d}u"
    if space["fits"]:
        write_json(state.path("jobs", run + ".json"), {"run": run, "kind": "undo", "of": of, "rows": rows, "rules": [],
                                                       "options": {"reserve_bytes": 0}})
    return {"run": run if space["fits"] else None, "of": of, "rows": len(rows), "space": space}


# ── Apply and undo ────────────────────────────────────────────────────────────

def _check_row(row, scene, kind):
    """Why this row can't go ahead as planned any more, or None."""
    if not scene:
        return "The scene is gone from Stash."
    paths = {str(f["id"]): f["path"] for f in scene["files"]}
    for f in row["files"]:
        if f["id"] and paths.get(str(f["id"])) not in (f["old"], f["new"]):
            return "The file was moved or replaced since the plan. Make a new plan."
    if kind == "undo":
        return None
    if len(paths) != len(row["files"]):
        return "The scene has other files now. Make a new plan."
    if row.get("had"):
        now = {"studio": (scene.get("studio") or {}).get("id"), "performers": sorted(p["id"] for p in scene["performers"])}
        return None if now == row["had"] else "The scene's studio or performers changed since the plan. Make a new plan."
    if row["basis"] == "studio" and (scene.get("studio") or {}).get("id") != row["basis_id"]:
        return "The scene's studio changed since the plan. Make a new plan."
    if row["basis"] in ("performer", "unsorted", "model") and scene.get("studio") and f'studio:{scene["studio"]["id"]}' != row["basis_id"]:
        return "The scene has a studio now. Make a new plan."
    if row["basis"] == "performer" and row["basis_id"] not in [p["id"] for p in scene["performers"]]:
        return "The scene's performers changed since the plan. Make a new plan."
    return None


def _find_or_create(stash, kind, name):
    """(id, whether it was made) of the studio or performer with this name."""
    many, q = ("studios", "findStudios(studio_filter: $x)") if kind == "studio" else ("performers", "findPerformers(performer_filter: $x)")
    type_ = "StudioFilterType" if kind == "studio" else "PerformerFilterType"
    d = stash.call(f"query N($x: {type_}) {{ {q} {{ {many} {{ id name }} }} }}", {"x": {"name": {"value": name, "modifier": "EQUALS"}}})
    hits = next(iter(d.values()), {}).get(many) or []
    if len(hits) > 1:
        raise oa.MoveError(f"Stash has {len(hits)} {many} with that name by now")
    if hits:
        return hits[0]["id"], False
    Kind = kind.capitalize()
    d = stash.call(f"mutation N($i: {Kind}CreateInput!) {{ {kind}Create(input: $i) {{ id }} }}", {"i": {"name": name}})
    return d[kind + "Create"]["id"], True


def _assign(stash, row, scene, journal):
    kind, _, id_ = str(row["basis_id"]).partition(":")
    if kind.startswith("new_"):
        kind = kind[4:]
        if kind == "studio" and (scene.get("studio") or {}).get("id"):
            return None
        name = id_
        id_, made = _find_or_create(stash, kind, name)
        if made:
            journal.add("created", row=row["id"], kind=kind, id=id_, name=name)
    if kind == "studio":
        if (scene.get("studio") or {}).get("id"):
            return None
        stash.call("mutation U($i: SceneUpdateInput!) { sceneUpdate(input: $i) { id } }", {"i": {"id": row["id"], "studio_id": id_}})
    else:
        if id_ in [p["id"] for p in scene["performers"]]:
            return None
        stash.call("mutation B($i: BulkSceneUpdateInput!) { bulkSceneUpdate(input: $i) { id } }",
                   {"i": {"ids": [row["id"]], "performer_ids": {"ids": [id_], "mode": "ADD"}}})
    return {"kind": kind, "id": id_}


def _set_title(stash, rid, title):
    stash.call("mutation U($i: SceneUpdateInput!) { sceneUpdate(input: $i) { id } }", {"i": {"id": rid, "title": title}})


def _unassign(stash, rid, a, scene):
    if a["kind"] == "studio" and (scene.get("studio") or {}).get("id") == a["id"]:
        stash.call("mutation U($i: SceneUpdateInput!) { sceneUpdate(input: $i) { id } }", {"i": {"id": rid, "studio_id": None}})
    elif a["kind"] == "performer":
        stash.call("mutation B($i: BulkSceneUpdateInput!) { bulkSceneUpdate(input: $i) { id } }",
                   {"i": {"ids": [rid], "performer_ids": {"ids": [a["id"]], "mode": "REMOVE"}}})


def update_rules(stash, changes):
    """changes: [{plugin, old, new, keep_old}]. Points Folder Tags rules at the new folders; returns what was done."""
    plugins, done = stash.config().get("plugins") or {}, []
    for pid in {c["plugin"] for c in changes if c["plugin"] in RULE_PLUGINS}:
        cfg = plugins.get(pid) or {}
        try:
            rules = json.loads(cfg.get(RULES_SETTING) or "[]")
        except ValueError:
            continue
        for c in [c for c in changes if c["plugin"] == pid]:
            rule = next((r for r in rules if r.get("folder_path") == c["old"]), None)
            if not rule:
                continue
            there = next((r for r in rules if r.get("folder_path") == c["new"]), None)
            added = there is None
            if added:
                rules.append({**rule, "folder_path": c["new"]})
            if not c.get("keep_old"):
                rules.remove(rule)
            done.append({**c, "rule": rule, "added": added})
        # configurePlugin replaces the whole map, so everything else goes back in
        stash.call("mutation C($id: ID!, $i: Map!) { configurePlugin(plugin_id: $id, input: $i) }",
                   {"id": pid, "i": {**cfg, RULES_SETTING: json.dumps(rules)}})
    return done


def restore_rules(stash, done):
    plugins = stash.config().get("plugins") or {}
    for pid in {d["plugin"] for d in done}:
        cfg = plugins.get(pid) or {}
        rules = json.loads(cfg.get(RULES_SETTING) or "[]")
        for d in [d for d in done if d["plugin"] == pid]:
            if d["added"]:
                rules = [r for r in rules if r.get("folder_path") != d["new"]]
            if not any(r.get("folder_path") == d["old"] for r in rules):
                rules.append({k: v for k, v in d["rule"].items() if k != "plugin"})
        stash.call("mutation C($id: ID!, $i: Map!) { configurePlugin(plugin_id: $id, input: $i) }",
                   {"id": pid, "i": {**cfg, RULES_SETTING: json.dumps(rules)}})


def run_job(stash, state, job, args, volumes=None):
    """Carry out a job, or go on with one that was interrupted. Returns the counts."""
    run, kind, journal = job["run"], job["kind"], state.journal(job["run"])
    vols = volumes or oa.Volumes()
    roots = [s["path"] for s in stash.config()["general"]["stashes"]]
    cancel = state.path("cancel")
    if args.get("rules"):               # kept with the job, so a resumed run still does it
        job["rule_choice"] = json.loads(args["rules"])
        write_json(state.path("jobs", run + ".json"), job)
    total_bytes = [0, 0]
    counts = {"done": 0, "failed": 0, "skipped": 0}
    st = {"status": "running", "task": kind, "run_id": run, "total": len(job["rows"])}
    note = [""]

    def report(force=False, **kw):
        n = sum(counts.values())
        frac = total_bytes[0] / total_bytes[1] if total_bytes[1] else n / max(len(job["rows"]), 1)
        state.status(force=force, **{**st, **counts, "message": note[0], "progress": int(100 * min(frac, 1)),
                                     "bytes_done": total_bytes[0], "bytes_total": total_bytes[1], **kw})
        if force or time.time() - report.last > 1:
            report.last = time.time()
            _log("p", min(frac, 1))
    report.last = 0

    def tick(n):
        total_bytes[0] += n
        if os.path.exists(cancel):
            raise oa.Cancelled()
        report()

    mover = oa.Mover(stash, vols, journal, roots, (job.get("options") or {}).get("reserve_bytes"), tick)
    for e in oa.open_moves(journal.read()):
        _log("i", f"Sorting out an interrupted move: {mover.recover(e)}")
    before = journal.read()
    finished = {k: r for k, r in oa.row_results(before).items() if r["status"] == "done"}
    here = {m["new"]: m["old"] for m in oa.net_moves(before)}       # moved by an earlier part of this run
    was = state.journal(job["of"]).read() if kind == "undo" else []
    titled, assigned = {e["row"]: e for e in was if e["ev"] == "titled"}, {}
    for e in was:
        if e["ev"] == "assigned":
            assigned.setdefault(e["row"], []).append(e)
    journal.add("run", kind=kind, rows=len(job["rows"]), of=job.get("of"))
    for r in job["rows"]:
        if r["id"] not in finished:
            for f in r["files"]:
                if f["new"] and f["new"] != f["old"] and os.path.isdir(os.path.dirname(f["old"])) \
                        and vols.needs_copy(os.path.dirname(f["old"]), os.path.dirname(f["new"])):
                    total_bytes[1] += f["size"]
    placed = read_json(state.path("placed.json"), {})

    def place(row):
        if kind == "undo":
            placed.pop(row["id"], None)
        elif row.get("manual"):
            placed[row["id"]] = os.path.dirname(row["files"][0]["new"])
    captions, cancelled = {}, False            # captions: {video: [its renamed subtitles]}
    report(force=True)

    for row in job["rows"]:
        if row["id"] in finished:
            place(row)                  # a killed run didn't get to save this
            counts["done"] += 1
            continue
        note[0] = f"Scene {row['id']}"
        report()
        problems, moved = [], []
        try:
            if os.path.exists(cancel):
                raise oa.Cancelled()
            scene = stash.scene(row["id"])
            why = _check_row(row, scene, kind)
            if why:
                journal.add("row", row=row["id"], status="skipped", error=why)
                counts["skipped"] += 1
                continue
            paths = {str(f["id"]): f["path"] for f in scene["files"]}
            for f in row["files"]:
                if f["new"] and f["new"] != f["old"] and paths.get(str(f["id"])) == f["old"]:
                    mover.move(f["old"], f["new"], row["id"], f["id"])
                    moved.append(f)
            for f in row["files"]:
                for s in f["sidecars"]:
                    if s["new"] in here or not os.path.lexists(s["old"]):
                        continue
                    try:
                        fid = None if os.path.splitext(s["old"])[1].lower() in op.NO_RECORD_EXTS else stash.file_id(s["old"])
                        mover.move(s["old"], s["new"], row["id"], fid, "sidecar")
                        if os.path.splitext(s["new"])[1].lower() in op.CAPTION_EXTS \
                                and os.path.basename(s["new"]) != os.path.basename(s["old"]):
                            captions.setdefault(f["new"], []).append(s["new"])
                    except oa.MoveError as e:
                        problems.append(f"{os.path.basename(s['old'])} stayed behind: {e}")
            if row.get("assign") or row.get("create"):
                try:
                    a = _assign(stash, row, scene, journal)
                    if a:
                        journal.add("assigned", row=row["id"], **{"kind": a["kind"], "id": a["id"]})
                except oa.MoveError as e:
                    problems.append(f"Moved, but the suggestion wasn't saved on the scene: {e}")
            if row.get("save_details") and not scene["performers"]:
                try:
                    for pid in row["save_details"]:
                        a = _assign(stash, {"id": row["id"], "basis_id": f"performer:{pid}"}, scene, journal)
                        journal.add("assigned", row=row["id"], **{"kind": a["kind"], "id": a["id"]})
                except oa.MoveError as e:
                    problems.append(f"Moved, but a performer wasn't saved on the scene: {e}")
            if row.get("set_title") and not scene.get("title"):
                try:
                    _set_title(stash, row["id"], row["set_title"])
                    journal.add("titled", row=row["id"], title=row["set_title"])
                except oa.MoveError as e:
                    problems.append(f"Moved, but the title wasn't saved: {e}")
            if kind == "undo" and row["id"] in titled and scene.get("title") == titled[row["id"]]["title"]:
                _set_title(stash, row["id"], "")
            for a in assigned.get(row["id"], ()):
                _unassign(stash, row["id"], a, scene)
            place(row)
            journal.add("row", row=row["id"], status="done", notes=problems)
            counts["done"] += 1
        except oa.Cancelled:
            cancelled = True
            _take_back(mover, row, moved)
            break
        except oa.MoveError as e:
            back = _take_back(mover, row, moved)
            journal.add("row", row=row["id"], status="failed", error=str(e) + (" " + back if back else ""))
            counts["failed"] += 1
            _log("w", f"Organize: scene {row['id']} wasn't moved: {e}")
        vols._info.clear()

    write_json(state.path("placed.json"), placed)
    extra = []
    if not cancelled and kind == "apply" and job.get("rule_choice"):
        want = {(c["plugin"], c["old"]) for c in job["rule_choice"]}
        changes = [{"plugin": r["plugin"], "old": r["folder_path"], "new": r["suggested"],
                    "keep_old": bool(r["staying"] or counts["failed"] or counts["skipped"])}
                   for r in job["rules"] if r["suggested"] and (r["plugin"], r["folder_path"]) in want]
        try:
            done = update_rules(stash, changes) if changes and counts["done"] else []
            if done:
                journal.add("rules", changes=done)
                extra.append(f"{len(done)} Folder Tags rules updated")
        except oa.MoveError as e:
            extra.append(f"Folder Tags rules weren't updated: {e}")
    if kind == "undo" and not cancelled and not counts["failed"] and not counts["skipped"]:
        old = [c for e in state.journal(job["of"]).read() if e["ev"] == "rules" for c in e["changes"]]
        if old:
            restore_rules(stash, old)
    if captions:
        # Stash remembers a subtitle by file name. Rescanning the video drops the old name, scanning the subtitle then
        # links the new one. Both scans cover just these files and are queued behind this task.
        try:
            for i in ({"paths": sorted(p for p in captions if p), "rescan": True}, {"paths": sorted(p for v in captions.values() for p in v)}):
                if i["paths"]:
                    stash.call("mutation S($i: ScanMetadataInput!) { metadataScan(input: $i) }", {"i": i})
            extra.append("Stash is scanning the renamed subtitles")
        except oa.MoveError as e:
            extra.append(f"scan for renamed subtitles didn't start: {e}")
    journal.add("end", cancelled=cancelled, **counts)
    _refresh_plan(state, journal.read())
    if os.path.exists(cancel):
        os.unlink(cancel)
    word = "moved back" if kind == "undo" else "moved"
    msg = f"{counts['done']} {word}, {counts['failed']} failed, {counts['skipped']} skipped" \
        + (". Stopped; Resume goes on with the rest" if cancelled else "") + ("; " + "; ".join(extra) if extra else "") + "."
    note[0] = msg
    report(force=True, status="cancelled" if cancelled else "done", **({} if cancelled else {"progress": 100}))
    _log("i", "Organize: " + msg)
    return counts


def _take_back(mover, row, moved):
    """A scene's files stay together: if one can't go, the others come back."""
    tick, mover.tick = mover.tick, None
    try:
        for f in reversed(moved):
            mover.move(f["new"], f["old"], row["id"], f["id"])
        return "The scene's other files were put back." if moved else ""
    except oa.MoveError as e:
        return f"Its other files couldn't be put back: {e}"
    finally:
        mover.tick = tick


def _refresh_plan(state, events):
    """Take what was moved out of the saved plan; rows that failed stay, with the reason."""
    moved = {m["old"]: m["new"] for m in oa.net_moves(events) if m["kind"] == "video"}
    res = oa.row_results(events)
    path = os.path.join(state.assets, "organize_plan.json")
    plan, saved = read_json(path), read_json(state.path("library.json"))
    if plan:
        plan["rows"] = [r for r in plan["rows"] if res.get(r["id"], {}).get("status") != "done"]
        for r in plan["rows"]:
            if r["id"] in res:
                r["last_error"] = res[r["id"]].get("error", "")
        _tell_model(state, plan)
        write_json(path, plan)
    if saved and moved:
        for s in saved["library"]["scenes"]:
            for f in s["files"]:
                f["path"] = moved.get(f["path"], f["path"])
        write_json(state.path("library.json"), saved)


def task_apply(stash, state, args, kind="apply"):
    run = args.get("run")
    if not run:                         # started from Stash's Tasks page
        if kind == "undo":
            run = op_prepare_undo(stash, state, {}).get("run")
            if not run:
                raise UserError("Not enough free space to move the files back.")
        else:
            run = next((r["id"] for r in state.runs()[-1:] if not r["finished"] and not r["undone"]), None)
            if not run:
                raise UserError("There is no interrupted run to go on with. Start a run from the Organize tab.")
    job = state.job(run)
    if os.path.exists(state.path("cancel")):
        os.unlink(state.path("cancel"))
    for r in state.runs():              # first sort out moves that other runs left half done
        if r["id"] != run:
            j = state.journal(r["id"])
            for e in oa.open_moves(j.read()):
                oa.Mover(stash, oa.Volumes(), j, []).recover(e)
    run_job(stash, state, job, args)


# ── Empty folders ─────────────────────────────────────────────────────────────

def _emptied_from(state):
    """Folders that runs moved files out of, with their parents."""
    out = set()
    for r in state.runs():
        for e in state.journal(r["id"]).read():
            if e["ev"] == "done":
                out.add(os.path.dirname(e["old"]))
    return out


def op_empty_folders(stash, state, args):
    roots = [s["path"] for s in stash.config()["general"]["stashes"]]
    starts = set()
    for d in _emptied_from(state):
        root = op.root_of(d, [op.norm_path(r) for r in roots])
        if root and d != root:          # from the folder directly below the library folder down
            starts.add(os.path.join(root, os.path.relpath(d, root).split(os.sep)[0]))
    return {"folders": oa.empty_folders(starts, roots)}


def task_cleanup(stash, state, args):
    folders = json.loads(args.get("folders") or "[]")
    if not folders:
        raise UserError("Pick the folders to remove in the Organize tab.")
    offered = set(op_empty_folders(stash, state, {})["folders"])
    roots = [s["path"] for s in stash.config()["general"]["stashes"]]
    removed, kept = oa.remove_folders([f for f in folders if f in offered], roots)
    kept += [(f, "not empty any more") for f in folders if f not in offered]
    msg = f"{len(removed)} empty folders removed" + (f", {len(kept)} kept" if kept else "") + "."
    state.status(status="done", task="cleanup", run_id=str(args.get("run_id") or ""), message=msg, progress=100,
                 removed=removed, kept=kept)
    _log("i", "Organize: " + msg)


# ── Small operations ──────────────────────────────────────────────────────────

def op_info(stash, state, args):
    vols, roots = oa.Volumes(), []
    for s in stash.config()["general"]["stashes"]:
        p = op.norm_path(s["path"])
        r = {"path": p, "excludeVideo": s["excludeVideo"], "missing": not os.path.isdir(p)}
        if not r["missing"]:
            i = vols.info(p)
            r.update(free=i["free"], total=i["total"], dev=i["dev"], reserve=op.default_reserve(i["total"]))
        roots.append(r)
    return {"roots": roots, "options": read_json(state.path("options.json")), "runs": state.runs()[-20:], "defaults": op.DEFAULT_OPTIONS,
            "model": {"enabled": _local(state).settings["enabled"]}}


def op_results(stash, state, args):
    events = state.journal(args.get("run")).read()
    res = oa.row_results(events)
    files = {}
    for m in oa.net_moves(events):
        files.setdefault(m["row"], []).append({"old": m["old"], "new": m["new"], "kind": m["kind"]})
    stuck = [e for e in events if e["ev"] == "stuck"]
    return {"rows": [{"id": k, "status": r["status"], "error": r.get("error"), "notes": r.get("notes") or [], "files": files.get(k, [])}
                     for k, r in res.items()], "stuck": [{"id": e["row"], "error": e["error"]} for e in stuck]}


def op_cancel(stash, state, args):
    with open(state.path("cancel"), "w"):
        pass
    return {"ok": True}


def op_backup(stash, state, args):
    stash.call("mutation { backupDatabase(input: { download: false }) }")
    return {"ok": True}


def op_suggest(stash, state, args):
    """Add suggestions from another tool. Each one replaces that source's earlier ones for the same scene."""
    given = args.get("suggestions") or []
    given = json.loads(given) if isinstance(given, str) else given
    lib = {"studios": {s["id"]: {"name": s["name"], "aliases": s["aliases"]} for s in stash.pages("findStudios", "studios", "id name aliases")},
           "performers": {p["id"]: {"name": p["name"], "aliases": p["alias_list"]}
                          for p in stash.pages("findPerformers", "performers", "id name alias_list")}}
    good, bad = [], []
    for i, raw in enumerate(given):
        try:
            _, s = op.normalize_suggestion(raw, lib["studios"], lib["performers"])
            good.append({"scene_id": str(raw["scene_id"]), s["kind"]: s["id"],
                         **{k: s[k] for k in ("confidence", "reason", "source", "title") if k in s}})
        except ValueError as e:
            bad.append({"index": i, "error": str(e)})
    new = {(g["scene_id"], g["source"]) for g in good}
    have = (read_json(state.path("suggestions.json")) or {}).get("suggestions", [])
    have = [h for h in have if (str(h.get("scene_id")), h.get("source")) not in new]
    write_json(state.path("suggestions.json"), {"version": 1, "suggestions": have + good})
    return {"saved": len(good), "rejected": bad}


# ── Local model ───────────────────────────────────────────────────────────────

def _local(state):
    return lm.LocalModel(state.dir)


def _answers(state):
    return read_json(state.path("model_answers.json")) or {}


def _save_run(state, run, scenes=None):
    """How asking went this time, and what was asked so far. `state`: off | not_asked | done | stopped | error, `why` for an error."""
    lm.write_private(state.path("model_answers.json"), {"run": {"at": int(time.time()), **run}, "scenes": _answers(state).get("scenes") or {} if scenes is None else scenes})


def _tell_model(state, plan):
    """plan["model"]: what the local model did for this plan as a whole, in numbers and in words, and if nothing, why."""
    run, c = _answers(state).get("run") or {"state": "not_asked"}, op.model_counts(plan["rows"])
    n = lambda k, one, many=None: f"{k} {one if k == 1 else many or one + 's'}"
    for r in plan["rows"]:
        if r["status"] == "review" and not r.get("model") and r["basis"] is None and run["state"] in ("done", "stopped", "error"):
            r["model"] = {"result": "none", "say": "The local model hasn't given an answer for this scene.", "rejected": [], "where": ""}
    did = bool(c["placed"] or c["suggested"] or c["rejected"] or c["details"])
    share = "none" if not did else "all" if c["move"] and c["move_model"] == c["move"] else "part"
    say, total = [], run.get("total", 0)
    if share == "all":
        say.append(f"The local model placed all {n(c['move'], 'scene')} to move." if c["move"] > 1 else "The local model placed the one scene to move.")
    elif did:
        say.append(f"The local model made part of this plan. Of {n(c['move'], 'scene')} to move it placed {c['move_model']}; the rules placed the rest.")
    else:
        say.append("The local model did nothing for this plan; the rules made all of it.")
    more = [t for k, t in ((c["placed"] - c["move_model"], f"placed {n(c['placed'] - c['move_model'], 'scene')} that still {'needs' if c['placed'] - c['move_model'] == 1 else 'need'} your OK"),
                           (c["suggested"], f"made a suggestion for {n(c['suggested'], 'scene')} under Needs review"),
                           (c["rejected"], f"turned down {n(c['rejected'], 'wrong guess', 'wrong guesses')} of the rules"),
                           (c["details"], f"found performers for {n(c['details'], 'scene')} that had none"),
                           (did and c["unknown"], f"couldn't tell for {n(c['unknown'], 'scene')}")) if k]
    if more:
        say.append("It " + op._list(more) + ".")
    if run["state"] == "off":
        say.append("It is switched off" + ("; these are its earlier answers." if did else ", or none is connected."))
    elif run["state"] == "not_asked":
        say.append("It wasn't asked this time" + ("; these are its earlier answers." if did else "."))
    elif run["state"] == "error":
        say.append(("Then it stopped working: " if run.get("answered") else "It couldn't be asked: ") + run.get("why", ""))
    elif not total and not did:
        say.append("There was nothing for it to do: no scene is open, and no name in Stash is in sight for the scenes that lack a studio or performers.")
    elif not did:
        say.append(f"It looked at {n(run.get('answered', 0), 'scene')} and was sure of no studio or performer in the names.")
    if run.get("failed"):
        say.append(f"{n(run['failed'], 'scene')} got no usable answer.")
    if run.get("left") and run["state"] != "error":
        say.append(("It was stopped. " if run["state"] == "stopped" else "") + f"{n(run['left'], 'scene')} {'is' if run['left'] == 1 else 'are'} still to be asked about; Ask the local model goes on with them.")
    elif run["state"] == "stopped":
        say.append("It was stopped.")
    plan["model"] = {**run, **c, "share": share, "message": " ".join(say)}


def _ask(state, st, now, local, sleep, lib, options, enough, wait, lead=""):
    """Ask about the scenes that need it and keep the answers. Returns (state, error text, counts, {scenes with an answer})."""
    cancel = state.path("cancel")

    def report(done, failed, total, message="Asking the local model…"):
        now.update(done=done, failed=failed, total=total, progress=max(1, int(100 * (done + failed) / max(total, 1))))
        state.status(**st, **now, message=lead + message)
        _log("p", (done + failed) / max(total, 1))
    asker = ai.Asker(local, lambda: os.path.exists(cancel), lambda text: state.status(**st, **now, message=lead + text), sleep, wait)
    state.status(**st, **now, message=lead + "Looking for the local model…")
    end, error = "done", ""
    try:
        found, asked, counts = ai.run(asker, ai.Cache(state.path("model_cache.jsonl")), _build(state, lib, options, model=False), lib, report, enough)
    except (lm.Stopped, lm.LocalError) as e:
        found, asked, counts = e.partial
        end, error = ("stopped", "") if isinstance(e, lm.Stopped) else ("error", str(e))
    whole = end == "done" and not counts["left"]
    old = (read_json(state.path("suggestions.json")) or {}).get("suggestions", [])
    kept = [s for s in old if s.get("source") != ai.SOURCE or (not whole and str(s.get("scene_id")) not in asked)]
    lm.write_private(state.path("suggestions.json"), {"version": 1, "suggestions": kept + found})
    _save_run(state, {"state": end, "why": error, "model": getattr(counts, "model", ""), "answered": len(asked),
                      **{k: counts[k] for k in ("total", "failed", "refused", "left")}},
              {**({} if whole else _answers(state).get("scenes") or {}), **asked})
    return end, error, counts, asked


def task_model(stash, state, args, kind="model", local=None, sleep=time.sleep):
    """Ask the local model about Needs review (kind "model") or about folder names that look alike ("groups")."""
    local = local or _local(state)
    run, cancel = str(args.get("run_id") or ""), state.path("cancel")
    if not local.settings["enabled"]:
        raise UserError("Suggestions from a local model are off. Turn them on under Local model in the Organize tab.")
    path = os.path.join(state.assets, "organize_plan.json")
    plan, saved = read_json(path), read_json(state.path("library.json"))
    if not plan or not saved or plan.get("plan_id") != saved["plan_id"]:
        raise UserError("Make a plan first.")
    if os.path.exists(cancel):
        os.unlink(cancel)
    lib, st = saved["library"], {"status": "running", "task": kind, "run_id": run}
    now = {"done": 0, "failed": 0, "skipped": 0, "total": 0, "progress": 1}
    if kind == "groups":
        return _task_groups(state, st, now, local, sleep, plan, lib)
    end, error, counts, asked = _ask(state, st, now, local, sleep, lib, plan["options"], lambda: False, ai.WAIT)
    plan = _rebuild(state, path, plan, saved)
    if error and not asked:
        raise UserError(error)
    msg = f"{counts['suggested']} scenes got a suggestion, {counts['unknown']} stay unknown" \
        + (f", {counts['failed']} got no usable answer" if counts["failed"] else "") \
        + (f", {counts['refused']} requests were refused by the model" if counts["refused"] else "") + "." \
        + (f" It placed {plan['model']['placed']} under To move." if plan["model"]["placed"] else "")
    if end == "stopped":
        msg = "Stopped. " + msg + " Start it again to go on with the rest."
    elif error:
        msg = error + " So far: " + msg
    _model_end(state, st, now, {"stopped": "cancelled"}.get(end, end), msg)


def _task_groups(state, st, now, local, sleep, plan, lib):
    def report(done, failed, total):
        now.update(done=done, failed=failed, total=total, progress=max(1, int(100 * (done + failed) / max(total, 1))))
        state.status(**st, **now, message="Asking the local model…")
        _log("p", (done + failed) / max(total, 1))
    asker = ai.Asker(local, lambda: os.path.exists(state.path("cancel")), lambda text: state.status(**st, **now, message=text), sleep)
    state.status(**st, **now, message="Looking for the local model…")
    try:
        groups, _ = ai.run_groups(asker, plan, lib, report)
    except lm.Stopped:
        return _model_end(state, st, now, "cancelled", "Stopped. Nothing was changed.")
    except lm.LocalError as e:
        raise UserError(str(e))
    lm.write_private(state.path("model_groups.json"), {"plan_id": plan["plan_id"], "groups": groups})
    n = len(groups)
    msg = f"{n} group{'' if n == 1 else 's'} of folders that may be one studio." if groups else "No folder names that clearly belong together."
    return _model_end(state, st, now, "done", msg)


def _model_end(state, st, now, status, msg):
    state.status(**{**st, **now, "status": status, "message": msg, "progress": 100})
    _log("e" if status == "error" else "i", "Organize: " + msg)


def _rebuild(state, path, plan, saved):
    """Work the shown plan out again with what the local model has said by now, without reading the library again. It keeps its id,
    so the user's decisions stay with it."""
    fresh = _build(state, saved["library"], plan["options"])
    errors = {r["id"]: r["last_error"] for r in plan["rows"] if r.get("last_error")}
    for r in fresh["rows"]:
        if r["id"] in errors:
            r["last_error"] = errors[r["id"]]
    fresh.update({k: plan[k] for k in ("plan_id", "generated_at") if k in plan})
    _tell_model(state, fresh)
    write_json(path, fresh)
    return fresh


def _model(fn):
    """An operation whose problems are shown to the user as they are."""
    def op_(stash, state, args):
        try:
            return fn(state, args)
        except lm.LocalError as e:
            raise UserError(str(e))
    return op_


def op_model_info(state, args):
    return _local(state).overview()


def op_model_save(state, args):
    local = _local(state)
    local.save(**{k: args.get(k) for k in ("enabled", "model", "address", "key", "ca", "confirm")}, forget=bool(args.get("forget")))
    return local.overview()


def op_model_groups(state, args):
    d, saved = read_json(state.path("model_groups.json")) or {}, read_json(state.path("library.json"))
    return {"groups": d.get("groups") or [] if saved and d.get("plan_id") == saved["plan_id"] else []}


def op_model_forget(state, args):
    """Remove everything the model said: its suggestions, the groups and the answers kept for a next run."""
    with state.lock():
        old = (read_json(state.path("suggestions.json")) or {}).get("suggestions", [])
        lm.write_private(state.path("suggestions.json"), {"version": 1, "suggestions": [s for s in old if s.get("source") != ai.SOURCE]})
        for name in ("model_cache.jsonl", "model_groups.json", "model_answers.json"):
            if os.path.exists(state.path(name)):
                os.unlink(state.path(name))
        path = os.path.join(state.assets, "organize_plan.json")
        plan, saved = read_json(path), read_json(state.path("library.json"))
        if plan and saved and plan.get("plan_id") == saved["plan_id"]:
            _rebuild(state, path, plan, saved)
    return {"ok": True}


OPERATIONS = {"organize_model_info": _model(op_model_info), "organize_model_save": _model(op_model_save),
              "organize_model_groups": _model(op_model_groups), "organize_model_forget": _model(op_model_forget),
              "organize_info": op_info, "organize_prepare": op_prepare, "organize_prepare_undo": op_prepare_undo,
              "organize_results": op_results, "organize_cancel": op_cancel, "organize_empty_folders": op_empty_folders,
              "organize_backup": op_backup, "organize_suggest": op_suggest}


def handles(mode):
    return mode in TASKS or mode in OPERATIONS


def main(mode, url, headers, config_dir, assets_dir, args):
    """Run a task or an operation. Returns the process's exit code; operations answer as JSON on stdout."""
    stash, state = Stash(url, headers), State(config_dir, assets_dir)
    if mode in OPERATIONS:
        try:
            print(json.dumps({"output": OPERATIONS[mode](stash, state, args)}), flush=True)
        except (UserError, op.PlanError, oa.MoveError, oa.StashGone) as e:
            print(json.dumps({"output": {"error": str(e)}}), flush=True)
        return 0
    task = {"Organize: Plan": "plan", "Organize: Apply": "apply", "Organize: Undo Last Run": "undo", **MODEL_TASKS}.get(mode, "cleanup")
    try:
        with state.lock():
            if task == "plan":
                task_plan(stash, state, args)
            elif task in ("model", "groups"):
                task_model(stash, state, args, task)
            elif task == "cleanup":
                task_cleanup(stash, state, args)
            else:
                task_apply(stash, state, args, task)
        return 0
    except (UserError, op.PlanError, oa.MoveError, oa.StashGone) as e:
        msg = str(e)
    except Exception as e:
        import traceback
        traceback.print_exc()
        msg = f"Unexpected problem ({type(e).__name__}: {e}). See Stash's log."
    if isinstance(msg, str):
        state.status(status="error", task=task, run_id=str(args.get("run") or args.get("run_id") or ""), message=msg, progress=0)
        _log("e", f"Organize: {msg}")
    return 1
