"""wc3-mcp MCP server. Phase 1: map working copies and game data."""
import base64
import functools
import inspect
import io
import json
import logging
import os
import re
import shutil
import time
from pathlib import Path
from typing import Literal

from mcp.server.fastmcp import FastMCP, Image
from mcp.server.fastmcp.exceptions import ToolError as McpToolError

from . import __version__, config
from .casc.storage import open_storage
from .mpq.classic import is_classic_install, open_classic_storage
from .mpq.reader import Archive as MpqArchive
from .desktop import editor as desktop_editor
from .desktop import game as desktop_game
from .errors import ToolError
from . import help as help_pages
from .gamedata.catalog import COMPACT_NOTE, Catalog
from .gamedata.catalog import compact as catalog_compact
from .ops import ai as ai_ops
from .ops import assets as assets_ops
from .ops import audio as audio_ops
from .ops import balance as balance_ops
from .ops import campaign as campaign_ops
from .ops import constants as constants_ops
from .ops import elements as elements_ops
from .ops import imports as imports_ops
from .ops import flow as flow_ops
from .ops import heightmap as heightmap_ops
from .ops import info as info_ops
from .ops import layout as layout_ops
from .ops import newmap as newmap_ops
from .ops import objdata as objdata_ops
from .ops import placed as placed_ops
from .ops import probe as probe_ops
from .ops import protect as protect_ops
from .ops import recipes as recipe_ops
from .ops import replay as replay_ops
from .ops import script as script_ops
from .ops import terrain as terrain_ops
from .ops import text as text_ops
from .ops import triggers as triggers_ops
from .ops import ui as ui_ops
from .project.workspace import MapProject, project_id

log = logging.getLogger("wc3mcp")
mcp = FastMCP("wc3", instructions=(
    "Warcraft III map making. map_open copies a map into a private working copy; change files there; map_save "
    "backs up the original and replaces it atomically. The game install is read-only. Look up units, abilities, "
    "items, buffs, upgrades, doodads, destructibles, terrain, sounds and assets with data_search / data_get."))

Kind = Literal["unit", "item", "ability", "buff", "upgrade", "destructible", "doodad", "tile", "cliff", "water",
               "weather", "sound", "model", "icon", "file", "trigger_function", "trigger_type", "trigger_preset",
               "native", "order"]
ObjectKind = Literal["unit", "item", "destructible", "doodad", "ability", "buff", "upgrade"]
MAX_READ = 1024 * 1024
MAX_BATCH = 20
# tools that answer with a picture, which a batch result cannot carry
IMAGE_TOOLS = ("terrain_render", "editor_screenshot", "asset_preview", "image_crop", "image_sheet", "image_diff")
TOOLS: dict[str, object] = {}       # tool name -> the plain function behind it, for wc3_batch
_projects: dict[str, MapProject] = {}
_catalogs: dict[tuple, Catalog] = {}
_storage = None


def _brief(kwargs: dict) -> str:
    return json.dumps({k: (v[:80] + "..." if isinstance(v, str) and len(v) > 80 else v) for k, v in kwargs.items()},
                      default=str)


STARTED = time.time()
PICTURE_TOKENS = 1500   # a picture's cost does not follow its bytes: counted as a typical screenshot part


def _answer_size(result) -> int:
    """Characters of text the answer puts into the conversation, a picture counted as PICTURE_TOKENS * 4."""
    parts = result if isinstance(result, list) else [result]
    return sum(PICTURE_TOKENS * 4 if isinstance(p, Image) else len(p) if isinstance(p, str)
               else len(json.dumps(p, default=str)) for p in parts)


def _note_usage(tool: str, size: int, kwargs: dict) -> None:
    """One line per answer in <home>/usage.jsonl: wc3_usage reads it to show where a session's tokens went."""
    try:
        with open(config.home() / "usage.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"t": round(time.time(), 1), "tool": tool, "chars": size, "tokens": size // 4,
                                "args": _brief(kwargs)[:200]}) + "\n")
    except OSError:
        pass   # a log that cannot be written never fails a tool


def _tool(fn):
    """Register `fn` as a tool; log each call; expose ToolError as structured MCP error text."""
    TOOLS[fn.__name__] = fn   # the plain function, for wc3_batch

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        start = time.perf_counter()
        ms = lambda: (time.perf_counter() - start) * 1000  # noqa: E731
        try:
            result = fn(*args, **kwargs)
        except ToolError as e:
            log.info("%s error %s %.0fms %s", fn.__name__, e.code, ms(), _brief(kwargs))
            raise McpToolError(json.dumps(e.to_dict())) from e
        except Exception:
            log.exception("%s crashed %.0fms %s", fn.__name__, ms(), _brief(kwargs))
            raise
        # result bytes: what the answer costs the conversation, so a later session can see where the tokens go
        size = _answer_size(result)
        log.info("%s ok %.0fms %dB %s", fn.__name__, ms(), size, _brief(kwargs))
        _note_usage(fn.__name__, size, kwargs)
        return result
    return mcp.tool()(wrapper) if _exposed(fn.__name__) else wrapper


def _exposed(name: str) -> bool:
    """WC3MCP_TOOLS="map_,objdata_,triggers_" exposes only tools starting with one of those prefixes, for clients
    that cap how many tools a server may offer. wc3_help and wc3_batch always stay; batch still reaches every tool."""
    wanted = [p.strip() for p in os.environ.get("WC3MCP_TOOLS", "").split(",") if p.strip()]
    return not wanted or name in ("wc3_help", "wc3_batch") or name.startswith(tuple(wanted))


def _key(path: str) -> str:
    return str(Path(path).resolve()).lower()


def _project(path: str) -> MapProject:
    p = _projects.get(_key(path))
    if p is None:
        # the working copy outlives the server process: resume it instead of losing the session on a restart
        resolved = Path(path).resolve() if Path(path).exists() else None
        if resolved and (config.home() / "work" / project_id(resolved) / "manifest.json").is_file():
            p = _projects[_key(path)] = MapProject.open(resolved)
            log.info("resumed the working copy of %s", resolved)
        else:
            raise ToolError("not_open", f"map is not open: {path}", hint="call map_open first")
    return p


def _ops(ops: list | None, ops_file: str | None) -> list:
    """Inline ops, or the same JSON array from a local file (large generated batches stay out of the conversation)."""
    if (ops is None) == (ops_file is None):
        raise ToolError("bad_value", "pass either ops or ops_file", path="ops")
    if ops_file is None:
        return ops
    try:
        loaded = json.loads(triggers_ops.read_text_file(ops_file, "ops_file"))
    except json.JSONDecodeError as e:
        raise ToolError("bad_value", f"ops_file {ops_file} is not JSON: {e}", path="ops_file") from e
    if isinstance(loaded, dict) and isinstance(loaded.get("ops"), list):
        loaded = loaded["ops"]
    if not isinstance(loaded, list):
        raise ToolError("bad_value", f"ops_file {ops_file} must hold a JSON array of ops", path="ops_file")
    return loaded


MAX_IDS = 50


def _pick(rows: list[dict], fields: list[str] | None, path: str = "fields") -> list[dict]:
    """Only these keys of each row (a compact answer for loops that read one or two of them)."""
    if not fields:
        return rows
    known = set().union(*rows) if rows else set(fields)
    unknown = [f for f in fields if f not in known]
    if unknown:
        raise ToolError("bad_value", f"{path}: no such key {', '.join(unknown)}", path=path,
                        hint=f"the rows carry {', '.join(sorted(known))}")
    return [{k: row[k] for k in fields if k in row} for row in rows]



def _many(kind: str, id, get, verbose: bool) -> dict:
    """One id or a list of them through `get`, verbose or compact (data_get / objdata_get share this)."""
    ids = [id] if isinstance(id, str) else id
    if not isinstance(ids, list) or not ids or not all(isinstance(i, str) and i for i in ids):
        raise ToolError("bad_value", "id must be an id or a list of ids", path="id")
    if len(ids) > MAX_IDS:
        raise ToolError("bad_value", f"{len(ids)} ids at once; the limit is {MAX_IDS}", path="id")
    docs = [get(one) for one in ids]
    if not verbose:
        docs = [catalog_compact(doc) for doc in docs]
    # the note only fits documents that have object fields (trigger data and asset paths pass through as they are)
    note = {} if verbose or not any("fields" in doc for doc in docs) else {"note": COMPACT_NOTE}
    if isinstance(id, str):
        return {**docs[0], **note}
    return {"kind": kind, "count": len(docs), "objects": docs, **note}


OBJECT_KINDS = ("unit", "item", "destructible", "doodad", "ability", "buff", "upgrade")


def _object_files(path) -> dict[str, bytes]:
    """The object data files (war3map.w3? and war3mapSkin.w3?) of a map file or folder on disk, read now."""
    source = Path(path)
    names = [f"{p}.{e}" for p in ("war3map", "war3mapSkin") for e in objdata_ops.EXTENSIONS.values()]
    if source.is_dir():
        return {n: (source / n).read_bytes() for n in names if (source / n).is_file()}
    if not source.is_file():
        return {}
    archive = MpqArchive.open(source)
    return {n: archive.read(n) for n in names if archive.find(n) is not None}


def _editor_dropped(before: dict, after: dict, catalog) -> list[dict]:
    """Fields an object had before an editor save and lacks after it. A field whose value equals the base object's
    is left out: the editor drops those and nothing is lost."""
    out = []
    stock: dict[tuple, dict] = {}

    def same_as_base(kind: str, base: str, field: str, level: int, was) -> bool:
        if (kind, base) not in stock:
            try:
                stock[kind, base] = catalog.get(kind, base)["fields"]
            except ToolError:
                stock[kind, base] = {}
        entry = stock[kind, base].get(field)
        if entry is None:
            return False
        values = entry["values"] if "values" in entry else [entry["value"]]
        if not 0 <= max(level, 1) - 1 < len(values):
            return False
        default = objdata_ops._typed(entry["type"], values[max(level, 1) - 1])
        if isinstance(default, (int, float)) and isinstance(was, (int, float)):
            return abs(default - was) < 1e-4
        return str(default or "") == str(was or "")

    for kind in OBJECT_KINDS:
        old, new = objdata_ops._side(before.get, kind, catalog), objdata_ops._side(after.get, kind, catalog)
        for oid, fields in sorted(old.items()):
            kept = new.get(oid, {})
            for (field, level), was in sorted((k, v) for k, v in fields.items() if isinstance(k, tuple)):
                if (field, level) not in kept and not same_as_base(kind, fields.get("base", oid), field, level, was):
                    out.append({"kind": kind, "id": oid, "field": field, "level": level, "was": was})
    return out


def _version_reader(project, against: str):
    """A read(name) -> bytes | None over another version of the map: the file on disk, or a snapshot."""
    if against == "source":
        source = Path(project.m["source"])
        if source.is_dir():
            return lambda name: (source / name.replace("\\", "/")).read_bytes()                 if (source / name.replace("\\", "/")).is_file() else None
        if not source.is_file():
            raise ToolError("not_found", f"the map file {source} is gone, so there is nothing to compare with",
                            hint="map_snapshot create makes a version to compare with instead")
        archive = MpqArchive.open(source)
        return lambda name: archive.read(name) if archive.find(name) is not None else None
    folder = config.home() / "snapshots" / project.work.name / against / "files"
    if not folder.is_dir():
        raise ToolError("no_such_snapshot", f"snapshot {against!r} does not exist",
                        hint='map_snapshot action=list, or against="source" for the map file')
    files = json.loads((folder.parent / "manifest.json").read_text("utf-8"))["files"]
    paths = {entry["name"].upper(): folder / entry["path"] for entry in files.values()}

    def read(name: str):
        found = paths.get(name.upper())
        return found.read_bytes() if found and found.is_file() else None

    return read


def _catalog(locale: str, balance: str | None, hd: bool) -> Catalog:
    global _storage
    if _storage is None:
        root = config.install_root()
        if (root / ".build.info").is_file():
            _storage = open_storage(root)
        elif is_classic_install(root):
            _storage = open_classic_storage(root)
        else:
            raise ToolError("no_install", f"Warcraft III install not found at {root}", hint="set WC3MCP_INSTALL")
    key = (locale, balance, hd)
    if key not in _catalogs:
        _catalogs[key] = Catalog(_storage, locale=locale, balance=balance, hd=hd)
    return _catalogs[key]


def _encode(data: bytes, encoding: str, offset: int, length: int) -> dict:
    chunk = data[max(offset, 0):max(offset, 0) + max(0, min(length, MAX_READ))]
    if encoding == "text":
        content = chunk.decode("utf-8", "replace")
    elif encoding == "base64":
        content = base64.b64encode(chunk).decode("ascii")
    else:
        content = chunk.hex()
    return {"size": len(data), "offset": offset, "length": len(chunk), "encoding": encoding, "content": content,
            "truncated": max(offset, 0) + len(chunk) < len(data)}


@_tool
def wc3_help(topic: str | None = None) -> dict:
    """The full reference of one tool: every op shape, field list and pitfall, which the tool descriptions leave out
    so a session does not pay for all of it up front. Without a topic it lists them. Topics: placed_edit,
    triggers_edit, terrain_edit, terrain_get, game_test, data_search, map_save, map_validate, asset_edit,
    campaign_edit, ui_edit, constants_edit."""
    return help_pages.help_text(topic)


@_tool
def wc3_usage(scope: Literal["session", "all"] = "session", top: int = 10) -> dict:
    """Where the tokens went: per tool the number of answers and their estimated tokens (characters / 4, a picture
    counted as 1500), and the `top` largest answers with their arguments. scope="session" counts since this server
    started, "all" the whole log (<home>/usage.jsonl). Call it at the end of a session to see which calls to make
    smaller next time (brief results, fields, outline, crops)."""
    rows = []
    try:
        with open(config.home() / "usage.jsonl", encoding="utf-8") as f:
            for line in f:
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if scope == "all" or row.get("t", 0) >= STARTED:
                    rows.append(row)
    except OSError:
        pass
    tools: dict[str, dict] = {}
    for row in rows:
        entry = tools.setdefault(row["tool"], {"tool": row["tool"], "calls": 0, "tokens": 0, "largest": 0})
        entry["calls"] += 1
        entry["tokens"] += row["tokens"]
        entry["largest"] = max(entry["largest"], row["tokens"])
    return {"scope": scope, "calls": len(rows), "tokens": sum(r["tokens"] for r in rows),
            "by_tool": sorted(tools.values(), key=lambda e: -e["tokens"]),
            "largest": [{"tool": r["tool"], "tokens": r["tokens"], "args": r["args"]}
                        for r in sorted(rows, key=lambda r: -r["tokens"])[:max(0, top)]],
            "note": "estimates; an answer is paid again on every later turn until the context is compacted"}


@_tool
def wc3_batch(calls: list[dict], stop_on_error: bool = True, summary: bool = False) -> dict:
    """Run several of these tools in one round trip: [{"tool": "objdata_edit", "args": {...}}, {"tool": "script_build",
    "args": {"path": "..."}}, {"tool": "map_validate", "args": {"path": "..."}}]. Each call answers as it would on its
    own, under results[i].result, or with its error under results[i].error; stop_on_error=false runs the rest anyway.
    Use it for the chains that always go together (edit, rebuild, check) instead of one call each. A call that leaves
    out path gets the path of the batch's last call that gave one, or the only open map. At most 20 calls, no nesting,
    and the tools that answer with a picture (terrain_render, editor_screenshot, asset_preview) have to be called on
    their own. summary=true shortens every step that worked to its verdict (changed, ok, counts of warnings and
    errors with the first of each): use it for edit, build, validate, save chains. A failed step keeps its error."""
    if not isinstance(calls, list) or not calls:
        raise ToolError("bad_value", "calls is a list of {\"tool\", \"args\"}", path="calls")
    if len(calls) > MAX_BATCH:
        raise ToolError("bad_value", f"{len(calls)} calls; the limit is {MAX_BATCH}", path="calls")
    plan = []
    for i, call in enumerate(calls):
        name = call.get("tool") if isinstance(call, dict) else None
        args = call.get("args", {}) if isinstance(call, dict) else None
        if name not in TOOLS or name == "wc3_batch":
            raise ToolError("not_found", f"calls[{i}]: no tool {name!r}" if name != "wc3_batch" else
                            f"calls[{i}]: a batch cannot hold another batch", path=f"calls[{i}].tool")
        if name in IMAGE_TOOLS:
            raise ToolError("bad_value", f"calls[{i}]: {name} answers with a picture, so call it on its own",
                            path=f"calls[{i}].tool")
        if not isinstance(args, dict):
            raise ToolError("bad_value", f"calls[{i}]: args is an object of the tool's parameters",
                            path=f"calls[{i}].args")
        plan.append((name, args))
    results, failed, last_path = [], 0, None
    for i, (name, args) in enumerate(plan):
        if "path" in args:
            last_path = args["path"]
        elif "path" in inspect.signature(TOOLS[name]).parameters:
            only = [p.source for p in _projects.values()] if len(_projects) == 1 else []
            default = last_path or (str(only[0]) if only else None)
            if default is not None:
                args = {**args, "path": default}
        try:
            results.append({"tool": name, "ok": True, "result": TOOLS[name](**args)})
        except ToolError as e:
            failed += 1
            results.append({"tool": name, "ok": False, "error": e.to_dict()})
            if stop_on_error:
                break
        except TypeError as e:   # wrong parameters for that tool: the same mistake as a bad_value, not a crash
            failed += 1
            results.append({"tool": name, "ok": False,
                            "error": {"code": "bad_value", "message": f"{name}: {e}"}})
            if stop_on_error:
                break
    if summary:
        for step in results:
            if step["ok"] and step["tool"] not in ("game_test", "game_status", "game_close"):
                step["result"] = _step_summary(step["result"])
    return {"count": len(results), "failed": failed, "ran": len(results), "of": len(plan), "results": results}


def _step_summary(result) -> dict:
    """A batch step that worked, as its verdict: short values as they are, lists as a count and their first entry."""
    if not isinstance(result, dict) or len(json.dumps(result, default=str)) <= 300:
        return result
    out = {}
    for key, value in result.items():
        if isinstance(value, (bool, int, float)) or value is None or (isinstance(value, str) and len(value) <= 120):
            out[key] = value
        elif isinstance(value, list) and key in ("warnings", "errors", "lint", "created", "missing"):
            out[key] = {"count": len(value), **({"first": value[0]} if value else {})}
    out["summarised"] = True
    return out


@_tool
def map_open(path: str, merge_external: bool = False) -> dict:
    """Open a Warcraft III map (.w3x/.w3m archive or map folder) or campaign (.w3n) into a private working copy.
    Re-opening resumes unsaved edits, and so does any tool call after the server restarts (the working copy lives on
    disk). When the map file changed meanwhile (a World Editor save) and the working copy has edits, merge_external=true
    keeps the changed files of the working copy and takes every other file from the map. Returns the map status.
    Campaigns work with campaign_get / campaign_edit, objdata_* and imports_edit (their war3campaign.* files);
    map_save, map_status and map_validate take them too."""
    p = MapProject.open(path, merge_external=merge_external)
    _projects[_key(path)] = p
    return p.status()


@_tool
def map_new(path: str, width: int = 64, height: int = 64, tileset: str = "L", name: str = "Just another Warcraft III map",
            author: str = "Unknown", players: int = 2, script_language: Literal["jass", "lua"] = "jass",
            format: Literal["mpq", "folder"] = "mpq", fill_tile: str | None = None) -> dict:
    """Create a new map at path (it must not exist) and open it: width/height in tiles (32-480, steps of 32, the
    playable area is 12 tiles narrower and shorter), tileset letter (data_search kind=tile, tileset=<letter>),
    players 1-24 with start locations, one force, flat terrain, the default Melee Initialization trigger and a
    generated war3map.j, or war3map.lua for script_language=lua. The terrain is filled with fill_tile, or with the
    tileset's first tile, which is not always the obvious one (Lordaeron Summer starts at Ldrt, dirt, so a road
    painted with Ldrt would be invisible). The result names it in fill_tile."""
    project = newmap_ops.new_map(path, _catalog("enUS", "Custom_V1", True), width, height, tileset, name, author, players,
                                 script_language, format, fill_tile)
    _projects[_key(path)] = project
    return {**project.status(), "fill_tile": newmap_ops.fill_tile_of(project)}


@_tool
def campaign_new(path: str, name: str | None = None, author: str | None = None,
                 format: Literal["mpq", "folder"] = "mpq") -> dict:
    """Create an empty campaign (.w3n, it must not exist) as the Campaign Editor does and open it. Add maps and
    campaign screen buttons with campaign_edit."""
    project = campaign_ops.new_campaign(path, _catalog("enUS", "Custom_V1", True), name, author, format)
    _projects[_key(path)] = project
    return project.status()


@_tool
def campaign_get(path: str) -> dict:
    """An open campaign as the Campaign Editor shows it: name, difficulty, author, description, variable difficulty,
    minimap image, loading screen (background, background version, ambient sound, cursor, custom fog), campaign
    screen buttons (chapter, title, map, visible, cinematic), the maps inside, import and object data counts."""
    return campaign_ops.campaign_get(_project(path), _catalog("enUS", "Custom_V1", True))


@_tool
def campaign_edit(path: str, ops: list[dict]) -> dict:
    """Change an open campaign (.w3n) with an all-or-nothing batch applied to the campaign_get document:
    set/append/remove on its name, minimap, loading screen, fog and buttons, plus add_map, replace_map, remove_map and
    extract_map for the maps inside it (edit one with map_open, put it back with replace_map).
    wc3_help("campaign_edit") has the op shapes."""
    return campaign_ops.campaign_edit(_project(path), _catalog("enUS", "Custom_V1", True), ops)


@_tool
def map_close(path: str, discard: bool = False) -> dict:
    """Close an open map. Refuses while there are unsaved edits unless discard=true."""
    result = _project(path).close(discard)
    del _projects[_key(path)]
    return result


SCRIPT_SOURCES = {"war3map.wtg", "war3map.wct", "war3map.w3r", "war3map.w3c", "war3map.w3s", "war3map.doo",
                  "war3mapunits.doo", "war3map.w3i"}
SCRIPT_FILES = {"war3map.j", "war3map.lua", "scripts\\war3map.j", "scripts\\war3map.lua"}


def _refresh_minimap(project, catalog, dirty: set, warnings: list) -> str | None:
    """Like the World Editor on save: war3mapMap.blp follows the terrain unless the map imports its own. The game
    quits right after login on a map without one."""
    files = {f["name"].lower() for f in project.list_files()}
    if "war3map.w3e" not in files:
        return None
    try:
        if "war3mapmap.blp" not in files:
            state = "added"
        elif "war3map.w3e" in dirty and not any(i["path"].replace("\\", "/").lower() == "war3mapmap.blp"
                                                 for i in imports_ops.imports_list(project)):
            state = "rebuilt"
        else:
            return None
        project.write("war3mapMap.blp", terrain_ops.minimap(project, catalog))
        return state
    except ToolError as e:
        warnings.append(f"war3mapMap.blp (minimap) not refreshed: {e}")
        return None


@_tool
def map_save(path: str, dest: str | None = None, format: Literal["mpq", "folder"] | None = None,
             force: bool = False, rebuild_script: Literal["auto", "always", "never"] = "auto",
             validate: bool = True, merge_external: bool = False) -> dict:
    """Save the working copy: back up the original and replace it atomically, or write a copy elsewhere with
    dest/format (an mpq archive or a map folder). It regenerates the map script when its sources changed
    (rebuild_script auto/always/never), redraws the minimap, runs map_validate and compiles the script, and refuses
    to save on errors. A map file that changed on disk since it was opened (a World Editor save) needs
    merge_external=true, which keeps this copy's changes and takes everything else from the file.
    wc3_help("map_save") has the whole round trip with the editor."""
    project = _project(path)
    merged = project.merge_source() if merge_external and project.source_changed() else None
    catalog = _catalog("enUS", script_ops.balance(project), True)
    warnings = []
    if dest is None:  # take turns with the World Editor on the same file
        seen = desktop_editor.EDITOR.status()
        if seen["running"] and seen["map"] and _key(seen["map"]) == _key(str(project.source)):
            if seen["dirty"]:
                raise ToolError("open_in_editor", f"{project.source.name} has unsaved changes in the World Editor",
                                hint="ask the user, or save or close it there (editor_map save / close) first")
            warnings.append("the map is open in the World Editor; editor_map reload shows the saved version there")
    script = None
    dirty = {name.lower() for name in project.status()["dirty"]}
    if rebuild_script == "always" or (rebuild_script == "auto" and dirty & SCRIPT_SOURCES):
        try:
            script = script_ops.script_build(project, catalog)
        except ToolError as e:
            if rebuild_script == "always" or e.code not in ("no_triggers", "no_script",
                                                             "not_editor_script"):
                raise
            script = {"changed": False, "skipped": str(e)}
    minimap = _refresh_minimap(project, catalog, dirty, warnings)
    validation = script_ops.map_validate(project, catalog) if validate else None
    if validation and validation["errors"]:
        first = validation["errors"][0]
        raise ToolError("validation_failed", f"{len(validation['errors'])} map validation error(s); first: "
                        f"{first['file']}: {first['message']}", hint="fix them, or save with validate=false",
                        errors=validation["errors"][:20])
    compiled = None
    if validate and ((script or {}).get("changed") or dirty & SCRIPT_FILES):   # a new or edited script is compiled
        compiled = script_ops.script_validate(project, catalog)
        if not compiled["ok"]:
            first = compiled["errors"][0]
            raise ToolError("validation_failed", f"the map script does not compile: {len(compiled['errors'])} "
                            f"error(s); first: line {first.get('line')}: {first['message']}",
                            hint=(f"fix trigger {first['trigger']!r} (trigger_get, triggers_edit script_replace)"
                                  if first.get("trigger") else f"fix {compiled['file']} (script_validate)")
                            + ", or save with validate=false",
                            errors=compiled["errors"][:20])
    try:
        result = project.save(dest=dest, format=format, force=force)
    except ToolError as e:
        seen = desktop_editor.EDITOR.status()
        if (e.code == "file_in_use" and dest is None and seen["running"] and seen["map"]
                and _key(seen["map"]) == _key(str(project.source))):
            raise ToolError("editor_holds_map", f"the World Editor has {project.source.name} open and holds the file",
                            hint="editor_map action=close (the edits stay in the working copy), then map_save again",
                            path=str(project.source)) from e
        if e.code == "file_in_use" and desktop_game.GAME.status()["running"]:
            e.hint = "a game started by game_test may hold the map: game_close, then map_save again"
        raise
    result["warnings"] = warnings
    if merged is not None:
        result["merged"] = merged
    if script is not None:
        result["script"] = script
    if minimap:
        result["minimap"] = minimap
    if validation is not None:
        result["validation"] = {"errors": [], "warning_count": len(validation["warnings"]),
                                "warnings": validation["warnings"][:20]}
        if compiled is not None:
            result["validation"]["script"] = {k: compiled[k] for k in ("ok", "file", "tool", "seconds") if k in compiled}
    return result


@_tool
def map_protect(path: str, dest: str | None = None) -> dict:
    """Write a protected copy of a saved map file (.w3x/.w3m) that plays in the game but that the World Editor refuses
    to open: the editor-only files (GUI triggers, trigger text, placed units, regions, cameras, sounds, import list)
    and the listfile are left out, war3map.w3i ends after the forces, and the map script is obfuscated (every JASS
    function, global, local and parameter gets a random name; comments and layout go; Lua maps get their own global
    functions and udg_/gg_/Trig_ names renamed). The original is not changed; the copy goes to dest or
    <name>_protected.w3x beside it. The original is also kept in this server's vault, keyed by the protected file's
    hash, for map_unprotect. Game-read data (terrain, object data, imports, strings) must stay readable for the game,
    so it can still be extracted with MPQ tools: the protection removes the editable sources, it cannot hide assets."""
    for p in _projects.values():
        if _key(str(p.source)) == _key(path) and (p.m["dirty"] or p.m["deleted"]):
            raise ToolError("unsaved_changes", f"{Path(path).name} has unsaved edits in its working copy",
                            hint="map_save first: map_protect reads the map file")
    return protect_ops.protect(path, _catalog("enUS", "Custom_V1", True), dest)


@_tool
def map_unprotect(path: str, dest: str | None = None) -> dict:
    """Restore the original of a map that map_protect protected on this machine, byte for byte, to dest or beside
    the protected file under the original's name (an existing file there is backed up first). It restores from the
    vault kept at protection time, identified by the protected file's hash: it does not reverse the protection, and
    maps protected elsewhere (or changed since) are refused with not_ours."""
    return protect_ops.unprotect(path, dest)


@_tool
def map_status(path: str, include_files: bool = True) -> dict:
    """Status of an open map: format, protection, dirty/deleted files, whether the original changed on disk, the file
    list with sizes, the total size and the saved map's size, and custom/modified object counts per kind (object data
    grows a map fastest)."""
    p = _project(path)
    status = p.status()
    files = p.list_files()
    source = Path(status["source"])
    status["size"] = {"files": sum(f["size"] for f in files),
                      "map_file": source.stat().st_size if source.is_file() else None}
    status["objects"] = objdata_ops.object_counts(p)
    if include_files:
        status["files"] = files
    return status


@_tool
def map_file_read(path: str, name: str, encoding: Literal["text", "base64", "hex"] = "text", offset: int = 0,
                  length: int = 65536) -> dict:
    """Read a file inside an open map (e.g. war3map.j, war3map.wts). Page large files with offset/length."""
    return {"name": name, **_encode(_project(path).read(name), encoding, offset, length)}


@_tool
def map_file_write(path: str, name: str, content: str = "", encoding: Literal["text", "base64"] = "text",
                   delete: bool = False) -> dict:
    """Create, replace or delete (delete=true) a file in an open map's working copy. Raw escape hatch: prefer typed
    tools when they exist. Changes reach the map file on map_save."""
    p = _project(path)
    if delete:
        p.delete(name)
        return {"deleted": name}
    try:
        data = content.encode("utf-8") if encoding == "text" else base64.b64decode(content, validate=True)
    except ValueError as e:
        raise ToolError("bad_content", f"content is not valid {encoding}: {e}") from e
    p.write(name, data)
    return {"written": name, "size": len(data)}


@_tool
def map_snapshot(path: str, action: Literal["create", "restore", "list", "diff"], label: str | None = None) -> dict:
    """Named checkpoints of an open map's working copy: create, restore, list, or diff against the current state.
    The name goes in label (letters, digits, '-', '_', '.')."""
    return _project(path).snapshot(action, label)


@_tool
def data_search(kind: Kind, query: str = "", limit: int = 50, offset: int = 0, locale: str = "enUS",
                balance: str | None = "Custom_V1", hd: bool = True, tileset: str | None = None,
                fields: list[str] | None = None) -> dict:
    """Search the game data of the installed build: objects (unit, item, ability, buff, upgrade, doodad,
    destructible) by id, name or editor suffix; terrain and sound rows; files (model, icon, file) by path or glob;
    the World Editor's own tables (trigger_function, trigger_type, trigger_preset); and kind=native, the script API
    (common.j, Blizzard.j, common.ai) with real signatures, and kind=order, every order string with its targeting
    and the abilities that use it. tileset scopes tiles, cliffs, doodads and destructibles
    to one tileset. balance picks the gameplay data set: Custom_V1 (current), Custom_V0, Melee_V0 or null for the
    base files. count is every match, returned the ones in this page (limit, at most 500; capped says it was cut);
    fields keeps only those keys per result. wc3_help("data_search") explains each kind and what its results carry."""
    catalog = _catalog(locale, balance, hd)
    hits = catalog.search(kind, query, limit=10**9, offset=0, tileset=tileset)
    results = _pick(hits[offset:offset + min(limit, 500)], fields)
    return {"kind": kind, "query": query, "offset": offset, "count": len(hits), "returned": len(results),
            **({"capped": True} if limit > 500 else {}), "results": results,
            **({"tilesets": catalog.tilesets()} if kind in ("tile", "cliff") and not results else {})}


@_tool
def data_get(kind: Kind, id: str | list[str], fields: list[str] | None = None, verbose: bool = False,
             locale: str = "enUS", balance: str | None = "Custom_V1", hd: bool = True) -> dict:
    """Base data for one object, or for a list of up to 50 ids in one call (objects, in the order asked). fields filters by
    raw code (e.g. uhpm), field name, or display-name substring. verbose=true adds each field's name, category and
    type around its value, which is about ten times the size. Doodads, destructibles and units also list their model
    files and the ones the installed game cannot load in HD or classic graphics (model.missing). An ability carries
    orders: its own order fields (data) and the World Editor's presets for it with their targeting (editor); for a few
    abilities they disagree and only one of them works. An icon says classic / hd (which graphics draw it) and its
    storage layers; one only in HD draws as a green square in classic graphics."""
    catalog = _catalog(locale, balance, hd)
    return _many(kind, id, lambda one: catalog.get(kind, one, fields), verbose)


@_tool
def data_file(path: str, encoding: Literal["text", "base64", "hex"] = "text", offset: int = 0,
              length: int = 65536) -> dict:
    """Read a raw file from the game's CASC storage, e.g. War3.w3mod:Scripts/common.j or UI/TriggerData.txt. Paths
    without a 'War3.w3mod:' prefix resolve through the enUS locale and base layers."""
    storage = _catalog("enUS", None, False).storage
    full = path if ":" in path else storage.resolve(path)
    data = storage.read(full) if full else None
    if data is None:
        raise ToolError("not_found", f"no game data file {path!r}", hint="data_search kind=file finds paths")
    return {"path": full, **_encode(data, encoding, offset, length)}


@_tool
def constants_get(path: str, keys: list[str] | None = None, modified_only: bool = False,
                  query: str | None = None) -> dict:
    """Gameplay constants of an open map (the World Editor's Gameplay Constants, stored as war3mapMisc.txt): the
    game's own values from Units/MiscGame.txt and Units/MiscData.txt with the map's own ones over them. Each entry
    carries value, modified, the game's default and the file it comes from. Without keys it lists every constant
    there is (MaxHeroLevel, NeedHeroXP, HeroAbilityLevelSkip, revive costs, illusion and aura rules, ...);
    modified_only shows just what the map changes, query searches keys and display names. Keys that are not
    constants come back under unknown next to the ones that are."""
    return constants_ops.constants_get(_project(path), _catalog("enUS", None, False), keys, modified_only, query)


@_tool
def constants_edit(path: str, set: dict | None = None, reset: list[str] | None = None) -> dict:
    """Set or reset gameplay constants of an open map, e.g. {"MaxHeroLevel": 25, "MaxUnitLevel": 25,
    "HeroAbilityLevelSkip": 1, "NeedHeroXPFormulaA": 1}. Unknown keys are refused (constants_get lists them) and a
    value that is not a number where the game keeps one is refused too, because the game would read it as 0. reset
    takes keys back to the game's own value; war3map.j does not change, and an editor save keeps the file.
    wc3_help("constants_edit") lists the keys worth knowing."""
    return constants_ops.constants_edit(_project(path), _catalog("enUS", None, False), set, reset)


@_tool
def info_get(path: str) -> dict:
    """Map info (war3map.w3i) of an open map as JSON: name, author, description, loading screen, fog, weather,
    script language, camera zoom, map flags, players, forces, tech/upgrade availability and random tables. Text backed
    by the string table is shown resolved, with its TRIGSTR reference in a matching *_ref key."""
    return info_ops.info_get(_project(path))


@_tool
def info_edit(path: str, ops: list[dict] | None = None, ops_file: str | None = None) -> dict:
    """Edit map info with a batch of ops applied all-or-nothing to the info_get document, e.g.
    {"op": "set", "path": "players[0].race", "value": "orc"}, {"op": "append", "path": "forces", "value": {...}},
    {"op": "remove", "path": "tech[2]"}. Editing *_ref-backed text updates war3map.wts. Returns warnings, e.g. when the
    map script needs regenerating in the World Editor. ops_file takes the ops array from a local JSON file."""
    return info_ops.info_edit(_project(path), _ops(ops, ops_file))


@_tool
def strings_get(path: str, query: str | None = None, limit: int = 200, offset: int = 0,
                used_by: bool = False) -> dict:
    """The map's string table (war3map.wts): every piece of text a player reads that is not hardcoded in the script -
    unit names, tooltips, quest text, the map's own name. query filters by substring; used_by adds the files that
    point at each entry and marks the ones nothing refers to any more (the editor leaves those behind)."""
    return text_ops.strings_get(_project(path), query, limit, offset, used_by)


@_tool
def strings_edit(path: str, ops: list[dict] | None = None, ops_file: str | None = None) -> dict:
    """Change the map's text, all-or-nothing: {"op": "set", "id": 3, "text": "Guard Tower"}, {"op": "add", "text":
    "New quest"} (answers with the new id), {"op": "remove", "id": 7}, {"op": "replace", "find": "Guard", "with":
    "Sentry", "regex": false, "ids": [3, 4]} over every entry (one name changed everywhere the map shows it), and
    {"op": "import", "entries": {"3": "Wachturm"}} for a translated table in one go. Object data, map info and GUI
    triggers point at these entries, so they all follow; the map script keeps its own copy, so map_save (or
    script_build) has to regenerate it afterwards. ops_file takes the ops array from a local JSON file.
    wc3_help("strings_edit") has the op shapes."""
    return text_ops.strings_edit(_project(path), _ops(ops, ops_file))


@_tool
def imports_edit(path: str, ops: list[dict] | None = None) -> dict:
    """List or change imported files of an open map (war3map.imp plus the files themselves). ops:
    {"op": "add", "path": "war3mapImported/icon.blp", "source": "C:/local/icon.blp"} (or "content_base64"),
    {"op": "remove", "path": "war3mapImported/icon.blp"}. Without ops it only lists. Batches apply all-or-nothing."""
    return imports_ops.imports_edit(_project(path), ops or [])


@_tool
def objdata_list(path: str, kind: ObjectKind, custom_only: bool = False, balance: str | None = "Custom_V1") -> dict:
    """Custom and modified objects of one kind in an open map (the Object Editor's left pane): id, base id,
    custom flag, number of modifications and display name."""
    return objdata_ops.objdata_list(_project(path), _catalog("enUS", balance, True), kind, custom_only)


@_tool
def objdata_get(path: str, kind: ObjectKind, id: str | list[str], fields: list[str] | None = None,
                verbose: bool = False, balance: str | None = "Custom_V1", modified_only: bool = False) -> dict:
    """One object as the Object Editor shows it, or a list of up to 50 ids in one call (objects): base game values merged with
    this map's modifications. modified lists the raw codes the map changes; verbose=true instead gives each field its
    name, type and which levels are modified, at about ten times the size. levels and the per-level lists follow the
    map's own level count (alev, glvl); values the map stores for levels beyond it are listed under unused_levels.
    fields filters by raw code, field name or display-name substring, and then only those fields come back (no
    orders, models or value_refs). modified_only=true answers with just the fields this map changes: a tenth of
    the size, and usually the question."""
    project, catalog = _project(path), _catalog("enUS", balance, True)

    def get(one: str) -> dict:
        if not modified_only or fields:
            return objdata_ops.objdata_get(project, catalog, kind, one, fields)
        doc = objdata_ops.objdata_get(project, catalog, kind, one, None)
        doc["fields"] = {code: entry for code, entry in doc["fields"].items() if entry.get("modified")}
        return {key: value for key, value in doc.items()
                if key not in ("orders", "model", "classic_defaults", "classic_note")}
    fields_given = fields or modified_only
    out = _many(kind, id, get, verbose)
    if fields_given and not verbose:
        for doc in out.get("objects", [out]):
            doc.pop("value_refs", None)
    return out


@_tool
def objdata_edit(path: str, kind: ObjectKind, ops: list[dict] | None = None, balance: str | None = "Custom_V1",
                 ops_file: str | None = None, quiet: list[str] | None = None,
                 previous_ops_file: str | None = None, apply: bool = True) -> dict:
    """Create and change objects in one all-or-nothing batch. Ops: {"op": "create", "base": "hfoo", "set":
    {"Name": "Guard", "HP": 500}} (id optional; a custom base copies it with all its changes), {"op": "set", "id":
    "h000", "set": {...}} (per-level fields take level keys), {"op": "reset", "id", "fields"}, {"op": "delete", "id"}
    (missing_ok), {"op": "upsert", "id", "base", "set"} (creates or sets; expect_new=true refuses a taken id).
    Fields: raw codes, field names or display names. A per-level field also takes a list, {"from", "step"} or
    {"from", "to"}; a text field takes {"template": "... {Htb1} ... {level} ..."}. ops_file reads the ops from a
    local JSON file. previous_ops_file (a generator's previous run) applies only what changed since, so fields
    later passes set in the map stay (result diff; apply=false returns the reduced ops instead).
    quiet=["extended_levels"] shortens that block. wc3_help("objdata_edit") has the details."""
    batch = _ops(ops, ops_file)
    if previous_ops_file is None:
        if not apply:
            raise ToolError("bad_value", "apply=false goes with previous_ops_file", path="apply")
        return objdata_ops.objdata_edit(_project(path), _catalog("enUS", balance, True), kind, batch, quiet)
    batch, diff = objdata_ops.changed_ops(batch, _ops(None, previous_ops_file))
    if not apply:
        return {"applied": False, "ops": batch, "diff": diff}
    out = objdata_ops.objdata_edit(_project(path), _catalog("enUS", balance, True), kind, batch, quiet) if batch \
        else {"changed": False, "created": [], "warnings": []}
    return {**out, "diff": diff}


@_tool
def ui_get(path: str, file: str | None = None) -> dict:
    """Custom user interface of an open map. Without file: the .fdf and .toc files it holds. With one: that layout
    file parsed into frames (type, name, parent, what it inherits) and its statements, plus the problems a check
    found. A file the map does not hold is read from the game data instead, so the stock UI can be studied
    (data_search kind=file query=*.fdf lists it)."""
    return ui_ops.ui_get(_project(path), _catalog("enUS", "Custom_V1", True), file)


@_tool
def ui_edit(path: str, file: str, statements: list[dict] | None = None, text: str | None = None,
            toc: str | None = None) -> dict:
    """Write a custom UI layout into an open map: an .fdf built from statements (the ui_get shape) or from ready
    FDF text, imported under war3mapImported and listed in a .toc beside it. The result carries the frames it defines,
    the problems a check found (unknown frame type, an anchor that is not a corner, a SetPoint to a frame the file
    never defines, a texture the map does not hold) and the script that loads it (BlzLoadTOCFile, then BlzCreateFrame
    or BlzGetFrameByName). wc3_help("ui_edit") has the statement shape and the anchors."""
    return ui_ops.ui_edit(_project(path), _catalog("enUS", "Custom_V1", True), file, statements, text, toc)


@_tool
def balance_report(path: str, kind: Literal["unit", "item", "ability", "shop"] = "unit", ids: list[str] | None = None,
                   compare: bool = True, balance: str | None = "Custom_V1") -> dict:
    """What the map's own objects are worth, computed from their fields: for a unit the damage per second of each
    enabled attack, the effective life its armour buys, and both per 100 gold; for an item the bonuses its abilities
    give per 100 gold; for an ability the per-level curve with damage per mana and per second of cooldown. compare
    puts the stock objects closest in price (and food) beside each one and flags a ratio far outside what they show.
    ids defaults to what the map created or modified. The result carries the formulas and the fields it read, so the
    numbers can be checked rather than believed. kind="shop" lists every entry of each shop's card (cost, stock,
    hotkey, cell, a sold unit's race and requirement) with what stops a player buying it. wc3_help("balance_report")
    has the formulas."""
    return balance_ops.balance_report(_project(path), _catalog("enUS", balance, True), kind, ids, compare)


@_tool
def objdata_diff(path: str, kind: ObjectKind, against: str = "source", balance: str | None = "Custom_V1") -> dict:
    """What this map's object data of one kind changed against the map file on disk ("source") or a snapshot (its
    label, from map_snapshot): objects added or deleted, and per object each field whose value differs, with the
    value before and after. Use it to review a batch before map_save, or to see what a World Editor session did."""
    project = _project(path)
    return objdata_ops.objdata_diff(project, _catalog("enUS", balance, True), kind,
                                    _version_reader(project, against))


@_tool
def triggers_tree(path: str) -> dict:
    """Trigger Editor overview of an open map: categories, triggers (type gui/text/comment, enabled, initially on,
    run on map init, function count) and global variables."""
    return triggers_ops.triggers_tree(_project(path), _catalog("enUS", "Custom_V1", True))


@_tool
def trigger_get(path: str, name: str | None = None, function: str | None = None, outline: bool = False) -> dict:
    """One trigger. GUI triggers come as events/conditions/actions JSON (the shape triggers_edit takes) plus the
    editor's text; text triggers as script. Without name: the map's custom script header and comment. For a large
    script trigger (JASS): outline=true answers with its globals and functions (name, takes, returns, line range)
    instead of the text, and function="Name" with that one function only. triggers_edit op script_replace with
    "function": "Name" then replaces that function by name, no old text to quote."""
    return triggers_ops.trigger_get(_project(path), _catalog("enUS", "Custom_V1", True), name, function, outline)


@_tool
def triggers_edit(path: str, ops: list[dict] | None = None, validate: bool = False, ops_file: str | None = None) -> dict:
    """Change the Trigger Editor's categories, GUI variables and triggers, all-or-nothing. Ops: category,
    variable, trigger (GUI events/conditions/actions, or "script"/"script_file" for JASS or Lua), delete, header and
    script_replace (one exact piece of a script). A replaced trigger keeps its place; "index" or "after" moves it.
    validate=true rebuilds the script and checks it at once, each error with its line in the script sent. ops_file
    reads the ops from a local JSON file. Variable types are the editor's own (integer, real, boolean, string and every
    handle type of the Variable Editor; data_search kind=trigger_type lists them). wc3_help("triggers_edit") has the
    op shapes and argument forms."""
    return triggers_ops.triggers_edit(_project(path), _catalog("enUS", "Custom_V1", True), _ops(ops, ops_file), validate)


@_tool
def sound_add(path: str, name: str, source: str | None = None, game_path: str | None = None,
              kind: Literal["sound", "sound3d", "ambient", "music"] = "sound", label: str | None = None,
              settings: dict | None = None) -> dict:
    """Sound and music in one call: import a local audio file (.wav, .mp3, .ogg, .flac) or point at one of the game's
    own (game_path, from data_search kind=file query=*.mp3), register it in war3map.w3s under name with the settings
    that kind of sound needs (sound, sound3d, ambient or music), and answer with the script that plays it
    (gg_snd_<name> once map_save or script_build has regenerated the script). settings overrides any sound field;
    label inherits a stock sound's settings by its game label (data_search kind=sound)."""
    project = _project(path)
    return audio_ops.sound_add(project, _catalog("enUS", "Custom_V1", True), name, source, game_path, kind, label,
                               settings)


@_tool
def elements_list(path: str, kind: Literal["region", "camera", "sound"]) -> dict:
    """Regions (war3map.w3r), cameras (war3map.w3c) or sounds (war3map.w3s) of an open map with their gg_rct_ /
    gg_cam_ / gg_snd_ script names. Sounds show flags, distances, label and dialogue text resolved from war3map.wts;
    unset values are null."""
    return elements_ops.elements_list(_project(path), kind)


@_tool
def elements_edit(path: str, kind: Literal["region", "camera", "sound"], ops: list[dict] | None = None,
                  ops_file: str | None = None) -> dict:
    """All-or-nothing region/camera/sound changes. {"op": "upsert", "name", ...fields} creates (regions need
    left/bottom/right/top, cameras x/y, sounds path) or changes the named element; "new_name" renames it and updates
    GUI trigger references. {"op": "delete", "name"} refuses while triggers, region ambient sounds or waygates use it;
    "missing_ok": true skips a name that is not there (result skipped).
    Fields match elements_list; weather ids come from data_search kind=weather, sound labels from kind=sound.
    ops_file takes the ops array from a local JSON file (dozens of regions stay out of the conversation)."""
    return elements_ops.elements_edit(_project(path), _catalog("enUS", "Custom_V1", True), kind, _ops(ops, ops_file))


@_tool
def placed_list(path: str, kind: Literal["unit", "item", "start_location", "doodad", "destructible"] | None = None,
                area: list[float] | None = None, owner: int | None = None, type_id: str | list[str] | None = None,
                limit: int = 200, offset: int = 0, type: str | list[str] | None = None,
                fields: list[str] | None = None) -> dict:
    """Placed objects of an open map: units, items and start locations (war3mapUnits.doo), doodads and destructibles
    (war3map.doo). Filters: kind, area [left, bottom, right, top], owner (player 0-23, 24 neutral hostile, 27 neutral
    passive), type_id (or type: one raw code or a list). Each object has a ref ("unit:12") for placed_edit, world
    position, angle in degrees and its
    kind's fields (owner, life %, mana, hero stats, inventory, abilities, item drops, random settings, waygate region,
    script_name gg_unit_/gg_item_/gg_dest_). bounds gives the playable area and the whole map. fields keeps only
    those keys per object (e.g. ["ref", "type", "x", "y"])."""
    if type_id is not None and type is not None:
        raise ToolError("bad_value", "give type or type_id, not both (they are the same filter)", path="type")
    out = placed_ops.placed_list(_project(path), _catalog("enUS", "Custom_V1", True), kind, area, owner,
                                 type_id if type_id is not None else type, limit, offset)
    out["items"] = _pick(out["items"], fields)
    return out


@_tool
def placed_edit(path: str, ops: list[dict] | None = None, ops_file: str | None = None, verbose: bool = False,
                clamp_scale: bool = False) -> dict:
    """Place, change and remove units, items, start locations, doodads and destructibles, all-or-nothing.
    Ops: add (one, or many through "columns"/"rows"), set, move, delete (a ref, or kind + area + types; missing_ok),
    scatter, the scenery generators forest, line, town, cluster and clear (seeded, off water, cliffs and the boundary),
    and mirror (onto the other side of an axis; owner_map swaps colours). Refs are "<kind>:<editor id>", angles
    degrees, positions world units; created comes back as ref ranges (verbose=true lists every ref); ops_file reads the
    ops from a local JSON file; clamp_scale=true clamps scales to the type's range. wc3_help("placed_edit") has every
    op and field; layout_check reports how the result reads."""
    return placed_ops.placed_edit(_project(path), _catalog("enUS", "Custom_V1", True), _ops(ops, ops_file), verbose,
                                  clamp_scale)


@_tool
def layout_check(path: str, area: list[float] | None = None, kinds: list[str] | None = None,
                 min_distance: float | None = None) -> dict:
    """Numbers that say whether placed scenery reads as placed: how many objects of which types stand in the area,
    their nearest-neighbour spacing (min, p10, median, mean and spread - the coefficient of variation, which is near 0
    for a grid stamp and 0.15-0.45 for hand-placed work), how many stand on water, on ground no unit can stand on or
    outside the playable area, which tiles they ended up on, and how much of the walkable map the start locations can
    still reach after the decoration went in. Pair it with terrain_render for the look; this catches what a top-down
    picture cannot show. kinds filters (doodad, destructible, unit, item), min_distance also counts the pairs closer
    than it."""
    return layout_ops.layout_check(_project(path), _catalog("enUS", "Custom_V1", True), area, kinds, min_distance)


@_tool
def map_flow(path: str, area: list[float] | None = None, origins: list | None = None,
             targets: list | None = None, fields: list[str] | None = None, min_gap: float | None = None,
             verbose: bool = False, areas: bool = False, min_cells: int = 16,
             grid_step: int | None = None, sight: list | None = None, open_near: list[float] | None = None) -> dict:
    """How a map plays in walking distances: per start location the way to its gold mine and nearest
    expansion, the room around it and the ground it reaches; per pair of starts the distance and narrowest choke; the
    walkable share and the pockets no start reaches. origins/targets ([x, y] points, region names or "start:N") ask
    whether a unit can walk there, how far and through what gap (sealed=true proves a wall closed; verbose, min_gap,
    fields shape the rows). areas=true labels every walkable area (min_cells, grid_step for a label grid).
    sight=[x1, y1, x2, y2] says whether one point sees another and what blocks it; open_near=[x, y, r(, n)] lists open,
    reachable ground in sight of a point. wc3_help("map_flow") explains the numbers."""
    if sight is not None or open_near is not None:
        return flow_ops.sight(_project(path), _catalog("enUS", "Custom_V1", True), sight, open_near)
    if areas:
        return flow_ops.areas(_project(path), _catalog("enUS", "Custom_V1", True), min_cells, grid_step)
    if (origins is None) != (targets is None):
        raise ToolError("bad_value", "give origins and targets together", path="origins" if origins is None else "targets")
    if origins is not None:
        out = flow_ops.connect(_project(path), _catalog("enUS", "Custom_V1", True), origins, targets)
        rows = out["targets"]
        if min_gap is not None:
            kept = [t for t in rows if not t["reachable"] or t.get("gap", 0) < min_gap]
            out["hidden"], rows = len(rows) - len(kept), kept
        if not verbose and "route" not in (fields or []):
            rows = [{k: v for k, v in t.items() if k != "route"} for t in rows]
        out["targets"] = _pick(rows, fields)
        return out
    return flow_ops.flow_report(_project(path), _catalog("enUS", "Custom_V1", True), area)


@_tool
def melee_check(path: str, sample: int = 40) -> dict:
    """Measure an open map the way the melee maps shipped with this install are measured, and report every metric
    against their range: gold mines per player, the walking distance between starts, the distance to a player's own
    mine, creep camps, playable area per player, the tile count, and doodad and unit density. Each metric comes back
    with the map's value, the shipped maps' p10, median and p90 for the same number of players, and a verdict
    (inside, below, above). The norms are mined from those maps once per install and cached, so nothing here is a
    rule of thumb; sample caps how many maps are read the first time."""
    return flow_ops.melee_check(_project(path), _catalog("enUS", "Custom_V1", True), sample)


@_tool
def terrain_get(path: str, area: list[float] | None = None,
                layers: list[Literal["height", "texture", "cliff_level", "water", "flags", "pathing"]] | None = None,
                step: int = 1, format: Literal["grid", "runs", "summary"] = "grid") -> dict:
    """Terrain corners of an open map, one every 128 units, as grids of rows running south to north inside
    area [left, bottom, right, top] (default the whole map), every step-th corner. layers: height, texture,
    cliff_level, water, flags and pathing, which comes from the editor's last save or, after terrain_edit, is derived
    from the current tiles, cliffs, water and blight (pathing_source says which). A narrow area snaps to the nearest
    corner line (window.snapped). Also the tile palette and the map bounds; at most 65536 corners per call.
    format="runs" packs each row into [value, count] pairs (terrain repeats, so it is a fraction of the size) and
    format="summary" answers with the range of the heights and the corner counts per tile and flag instead of the
    cells. wc3_help("terrain_get") explains each layer."""
    return terrain_ops.terrain_get(_project(path), area, layers, step, _catalog("enUS", "Custom_V1", True), format)


@_tool
def terrain_edit(path: str, ops: list[dict] | None = None, ops_file: str | None = None,
                 quiet: list[Literal["tile_pathing", "derived_files"]] | None = None, verbose: bool = False) -> dict:
    """Shape and paint terrain with all-or-nothing brushes, each {"op": <brush>, <area>, <settings>}; an area
    is a circle (x, y, radius), a "rect", a "path" with "width", or none for the whole map. Brushes: raise, lower,
    plateau, smooth, noise, paint, cliff, ramp, water, blight, boundary; landscape brushes river, coast, ridge, erosion,
    terrace, blend, stamp; mirror (half or quadrant onto the other side) and heightmap (a picture over an area). The
    result reports the tile palette, cliffs and water depths, and warns when a batch paints unbuildable or unwalkable
    tiles widely (quiet drops tile_pathing and derived_files). Neighbouring cliff levels stay at most 2 apart. Only a
    World Editor save recomputes pathing, shadows and minimap icons. wc3_help("terrain_edit") and
    wc3_help("terrain_landscape") have every brush and setting."""
    return terrain_ops.terrain_edit(_project(path), _catalog("enUS", "Custom_V1", True), _ops(ops, ops_file), quiet,
                                    verbose)


@_tool
def terrain_render(path: str, scale: int | None = None, objects: bool = True, doodads: bool = True,
                   pathing: bool = False, write_preview: bool = False, heightmap: str | None = None,
                   area: list[float] | None = None) -> Image:
    """Top-down PNG of the map's terrain, north up (scale pixels per tile; default fits 1024 px): tiles,
    height shading, cliffs, water, blight, boundary. objects adds regions, start locations, units and items (doodads:
    doodads, trees and destructibles too); pathing=true tints unbuildable ground red and unwalkable black.
    write_preview=true also writes it into the map as war3mapPreview.tga. heightmap="height"|"cliff"|"water" answers
    with a 16-bit grayscale picture of that layer instead (terrain_edit's heightmap brush reads it back). area [left,
    bottom, right, top] draws only that part."""
    project = _project(path)
    if heightmap is not None:
        terrain, _raw = terrain_ops._load(project)
        return [Image(data=heightmap_ops.export(terrain, area, scale, heightmap), format="png"),
                heightmap_ops.export_range(terrain, area, heightmap)]
    if write_preview:
        project.write("war3mapPreview.tga", terrain_ops.preview(project, _catalog("enUS", "Custom_V1", True)))
    return [Image(data=terrain_ops.terrain_render(project, _catalog("enUS", "Custom_V1", True), scale, objects,
                                                  objects and doodads, pathing, area), format="png"),
            terrain_ops.render_area(project, area)]


@_tool
def script_recipe(name: str | None = None, params: dict | None = None, path: str | None = None,
                  trigger: str | None = None, install: bool = False) -> dict:
    """Tested JASS systems every custom map needs, as the triggers_edit ops that install them: damage_detection (one
    function every damage event passes through), unit_indexer (a number on every unit plus a hashtable for per-unit
    data), respawn (units of one owner come back where they died), waves (timed waves walking from a spawn to a
    target, growing each round), scoreboard (a multiboard per player, refreshed on a timer), hero_tavern (a tavern
    that sells heroes and places the bought one), quest (an entry in the quest log) and camera (the camera every
    player starts with). Without a name it lists them with their parameters. install=true (with path) puts the ops
    into the open map, rebuilds the script and checks it with pjass; otherwise the ops come back for triggers_edit,
    so they can be edited first. wc3_help("script_recipe") lists every recipe with its parameters."""
    if name is None:
        return recipe_ops.recipe_list()
    doc = recipe_ops.recipe(name, params, trigger)
    if not install:
        return {**doc, "note": "pass these ops to triggers_edit, or call again with install=true and a path"}
    if path is None:
        raise ToolError("bad_value", "install=true needs the path of an open map", path="path")
    project = _project(path)
    catalog = _catalog("enUS", script_ops.balance(project), True)
    edit = triggers_ops.triggers_edit(project, catalog, doc["ops"], validate=True)
    return {**doc, "installed": True, "created": edit.get("created", []), "validation": edit.get("validation"),
            "warnings": edit.get("warnings", [])}


@_tool
def script_build(path: str) -> dict:
    """Regenerate the editor-generated parts of war3map.j exactly as the World Editor writes them (variable globals,
    InitGlobals, custom script code, trigger functions, regions, cameras, sounds, placed units, items and
    destructables, item tables, random groups, map info); the rest of the script is kept. Lua maps get their whole
    war3map.lua rebuilt the way the editor transpiles it; the map header, custom text triggers and Custom Script
    actions are Lua there. map_save does this automatically when those sources changed."""
    project = _project(path)
    return script_ops.script_build(project, _catalog("enUS", script_ops.balance(project), True))


@_tool
def script_validate(path: str, lint: bool = False) -> dict:
    """Check the map script: pjass (JassHelper for vJASS) for war3map.j, a Lua 5.3 syntax check for war3map.lua.
    Errors carry line, message, the script section and the trigger they are in. lint=true adds the runtime traps a
    compiler cannot see (JASS only), each with its line, function and trigger: leaked locations, groups, forces, rects
    and boolexprs, event data read after a TriggerSleepAction, a trigger with an action but no event, a loop without
    exitwhen or over the operation limit, a handle used after it was destroyed, a local or parameter named after a
    JASS type, game state changed inside a GetLocalPlayer() block (a multiplayer desync), real literals of 2^31 or
    more, R2I of a product without + 0.5, string escapes JASS does not know, and an effect destroyed at once whose
    model shows nothing that way. They are heuristics: each names what to check."""
    return script_ops.script_validate(_project(path), _catalog("enUS", "Custom_V1", True), lint=lint)


@_tool
def map_validate(path: str) -> dict:
    """Cross-file checks of an open map: script language against the script files, GUI trigger code against
    TriggerData and the map's variables, references to generated objects, TRIGSTR strings, object data, imports,
    placed objects without a loadable model, trigger function order, order strings, ability order clashes, command
    card clashes, inherited build lists, locked abilities, and ground a player cannot walk to. Errors break the map;
    warnings are defects that shipped maps also carry, each message saying what to check.
    wc3_help("map_validate") lists every check by name."""
    return script_ops.map_validate(_project(path), _catalog("enUS", "Custom_V1", True))


# ---- assets ----------------------------------------------------------------------------------------------------
def _storage_for_assets():
    return _catalog("enUS", None, True).storage


@_tool
def asset_info(source: dict, detail: Literal["summary", "tracks"] = "summary") -> dict:
    """Facts about a texture (BLP1, DDS, TGA, PNG, JPEG: format, size, mip levels, compression, alpha) or a model (MDX,
    MDL: sequences with intervals, textures, geosets, bones, attachments, emitters, extent; drawn_by says how each
    part blends, with a note when the model is additive only and so barely shows on snow). detail="tracks" adds, per
    sequence in milliseconds from its start, the event object times, when emitters and geosets turn visible, and
    which nodes move with the moment each is lowest (an impact). source is {"file": path}, {"map": open map path,
    "name": file in the map} or {"game": game data path} (.mdl finds the .mdx, .blp the .dds; either slash)."""
    return assets_ops.asset_info(source, _project, _storage_for_assets(), detail)


@_tool
def asset_convert(source: dict, dest: dict,
                  format: Literal["blp", "dds", "tga", "png", "jpg", "mdx", "mdl"] | None = None,
                  compression: str | None = None, quality: int = 90, mipmaps: bool = True) -> dict:
    """Convert a texture, or a model between MDX and MDL (byte-exact both ways). dest is {"file": path} or {"map": open
    map path, "name": import path} (imported through imports_edit). format defaults to the destination extension;
    compression: blp jpeg | palette (JPEG like the game's icons by default), dds dxt1 | dxt5 | uncompressed, tga rle."""
    return assets_ops.asset_convert(source, dest, _project, _storage_for_assets(), format, compression, quality, mipmaps)


@_tool
def asset_edit(source: dict, dest: dict, ops: list[dict],
               format: Literal["blp", "dds", "tga", "png", "jpg", "mdx", "mdl"] | None = None,
               compression: str | None = None, quality: int = 90, mipmaps: bool = True) -> dict:
    """Edit a texture or a model and write the result (source and dest as in asset_convert). Texture ops:
    resize, crop, grayscale, brightness, tint, overlay and icon (the game's 64x64 BTN, DISBTN, PASBTN and DISPASBTN
    styles). Model ops: retexture, scale, rename_sequence, remove_sequence, team_color and add_attachment.
    wc3_help("asset_edit") has every op with its arguments."""
    return assets_ops.asset_edit(source, dest, ops, _project, _storage_for_assets(), format, compression, quality,
                                 mipmaps)


@_tool
def asset_preview(source: dict, size: int = 256) -> Image:
    """PNG preview of a texture (fits size pixels, checkerboard behind transparency) or of a model (its level-of-detail
    0 geosets drawn from the front left as they stand, textured when the textures are found)."""
    return Image(data=assets_ops.asset_preview(source, _project, _storage_for_assets(), size), format="png")


@_tool
def image_crop(path: str, rect: list[int], scale: int = 4) -> list:
    """Look closely at part of a picture on disk (a game_test screenshot, a render): rect [x, y, width, height] in
    its pixels, enlarged scale times without smoothing. The crop is saved beside the source as
    <name>_crop_<x>_<y>.png; the text after the picture names that file."""
    from PIL import Image as PILImage

    source = Path(path)
    if not source.is_file():
        raise ToolError("not_found", f"no file {path}", path="path")
    if not (isinstance(rect, list) and len(rect) == 4 and all(isinstance(v, int) for v in rect)) or min(rect[2:]) < 1:
        raise ToolError("bad_value", "rect must be [x, y, width, height] in whole pixels", path="rect")
    if not 1 <= scale <= 16:
        raise ToolError("bad_value", "scale must be 1 to 16", path="scale")
    x, y, w, h = rect
    with PILImage.open(source) as im:
        crop = im.crop((x, y, x + w, y + h)).resize((w * scale, h * scale), PILImage.NEAREST)
    target = source.with_name(f"{source.stem}_crop_{x}_{y}.png")
    crop.save(target)
    return [Image(data=target.read_bytes(), format="png"), f"saved {target}"]


def _natural(path: Path) -> list:
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", path.name)]


@_tool
def image_sheet(paths: list[str] | None = None, glob: str | None = None, columns: int = 4, scale: float = 0.25,
                every: int = 1) -> list:
    """Many pictures as one: a contact sheet of a screenshot series, each frame shrunk by scale and numbered with its
    index in the list. Give paths, or glob (".../screenshots/game-1234-*.png", sorted by frame number; a brief
    game_test result gives dir and prefix); every=N keeps each Nth frame. Find the frame that shows what you look
    for here, then read only that one (image_crop for a part of it). At most 64 frames a sheet."""
    from PIL import Image as PILImage
    from PIL import ImageDraw

    if (paths is None) == (glob is None):
        raise ToolError("bad_value", "give paths or glob", path="paths")
    if glob is not None:
        base = Path(glob)
        files = sorted(base.parent.glob(base.name), key=_natural)
    else:
        files = [Path(p) for p in paths]
    files = [(i, f) for i, f in enumerate(files)][::max(1, every)]
    missing = [str(f) for _, f in files if not f.is_file()]
    if missing or not files:
        raise ToolError("not_found", f"no picture at {missing[0]}" if missing else "no pictures match", path="paths")
    if len(files) > 64:
        raise ToolError("bad_value", f"{len(files)} frames; a sheet holds 64 (use every=N)", path="every")
    if not 0.05 <= scale <= 1 or not 1 <= columns <= 16:
        raise ToolError("bad_value", "scale is 0.05 to 1, columns 1 to 16", path="scale")
    thumbs = []
    for index, f in files:
        with PILImage.open(f) as im:
            thumb = im.convert("RGB").resize((max(1, round(im.width * scale)), max(1, round(im.height * scale))),
                                             PILImage.LANCZOS)
        draw = ImageDraw.Draw(thumb)
        draw.rectangle((0, 0, 8 + 7 * len(str(index)), 13), fill=(0, 0, 0))
        draw.text((3, 1), str(index), fill=(255, 255, 0))
        thumbs.append(thumb)
    w, h = max(t.width for t in thumbs), max(t.height for t in thumbs)
    rows = (len(thumbs) + columns - 1) // columns
    sheet = PILImage.new("RGB", (min(columns, len(thumbs)) * w, rows * h), (30, 30, 30))
    for n, thumb in enumerate(thumbs):
        sheet.paste(thumb, (n % columns * w, n // columns * h))
    out = io.BytesIO()
    sheet.save(out, "PNG")
    return [Image(data=out.getvalue(), format="png"),
            json.dumps({"frames": {index: str(f) for index, f in files}})]


@_tool
def image_diff(a: str, b: str, threshold: int = 24) -> list:
    """What changed between two pictures of the same size (two screenshots of one camera spot): the share of pixels
    that differ by more than threshold (0-255), the box [x, y, width, height] that holds them, and that box cut
    from b. An unchanged pair answers in text only, so "did the look change at all" costs no picture."""
    from PIL import Image as PILImage
    from PIL import ImageChops

    for name, path in (("a", a), ("b", b)):
        if not Path(path).is_file():
            raise ToolError("not_found", f"no file {path}", path=name)
    with PILImage.open(a) as first, PILImage.open(b) as second:
        first, second = first.convert("RGB"), second.convert("RGB")
        if first.size != second.size:
            raise ToolError("bad_value", f"sizes differ: {first.size} and {second.size}", path="b")
        changed = ImageChops.difference(first, second).convert("L").point(lambda v: 255 if v > threshold else 0)
        box = changed.getbbox()
        if box is None:
            return [json.dumps({"changed": False, "share": 0.0})]
        share = round(changed.histogram()[255] / (first.width * first.height), 4)
        crop = io.BytesIO()
        second.crop(box).save(crop, "PNG")
    facts = {"changed": True, "share": share, "box": [box[0], box[1], box[2] - box[0], box[3] - box[1]]}
    if (box[2] - box[0]) * (box[3] - box[1]) > 800 * 600:   # most of the screen moved: the crop would be the picture
        return [json.dumps({**facts, "note": "the changed box is larger than 800x600: no crop returned, use image_crop"})]
    return [Image(data=crop.getvalue(), format="png"), json.dumps(facts)]


# ---- AI Editor -------------------------------------------------------------------------------------------------
def _ai_source(path: str):
    """An open map (its war3map.wai) or a .wai file."""
    project = _projects.get(_key(path))
    if project is not None:
        return project
    if Path(path).suffix.lower() != ".wai":
        raise ToolError("bad_value", f"{path} is neither an open map nor a .wai file", hint="map_open the map first",
                        path="path")
    return Path(path).resolve()


@_tool
def ai_get(path: str) -> dict:
    """AI Editor data of a .wai file or an open map (war3map.wai): name, race, options, workers, named conditions
    (GUI condition JSON as in triggers_edit), heroes with skills per hero order, hero order percentages, build /
    harvest / target priorities, attack groups, attack waves, test game settings."""
    return ai_ops.ai_get(_ai_source(path), _catalog("enUS", "Custom_V1", True))


@_tool
def ai_edit(path: str, ops: list[dict]) -> dict:
    """All-or-nothing AI Editor changes on the ai_get document ({"op": "set" | "append" | "remove", "path", "value"}).
    A missing .wai file is created from a new-AI starting point; an existing one is backed up and replaced atomically;
    for an open map war3map.wai changes in the working copy. Conditions are referenced by name, or
    {"custom": <condition>}; towns are "any", "main", "expansion<n>", "mine<n>"; group units use hero1-hero3 for
    the heroes and "all" quantities."""
    return ai_ops.ai_edit(_ai_source(path), _catalog("enUS", "Custom_V1", True), ops)


@_tool
def ai_export(path: str, dest: str | None = None, map_path: str | None = None, player: int | None = None,
              import_path: str | None = None) -> dict:
    """Export the AI script (.ai) exactly as the AI Editor's File > Export Script does, checked with pjass. Writes
    dest (default: next to the .wai), or with map_path (an open map) imports it as war3mapImported\\<name>.ai and,
    with player (0 = Player 1), adds a map-initialization trigger that starts it (StartMeleeAI for melee AI, else
    StartCampaignAI)."""
    project = _project(map_path) if map_path else None
    return ai_ops.ai_export(_ai_source(path), _catalog("enUS", "Custom_V1", True), dest, project, player, import_path)


# ---- World Editor ----------------------------------------------------------------------------------------------
@_tool
def editor_launch(map_path: str | None = None) -> dict:
    """Start the World Editor on the user's desktop, optionally opening a map file. Refuses when an editor is already
    running (use editor_map open to switch maps)."""
    return desktop_editor.EDITOR.launch(map_path)


@_tool
def editor_status() -> dict:
    """Whether the World Editor runs, the map it shows, unsaved changes, busy state, open dialogs and module windows.
    Check this before touching a map the user may be editing."""
    return desktop_editor.EDITOR.status()


@_tool
def editor_map(action: Literal["open", "save", "close", "reload", "compile", "quit", "save_campaign"],
               map_path: str | None = None, discard: bool = False, force: bool = False,
               quit_after: bool = False) -> dict:
    """Map actions in the World Editor: open (map_path; a .w3n opens in the Campaign Editor; reports
    previous_instance reused/relaunched/none), save, compile (script errors per trigger), save_campaign, close, reload
    (reopen from disk after map_save), quit. Anything that would drop unsaved editor changes refuses with
    unsaved_changes unless discard=true: ask the user first. quit force=true kills an editor that does not exit.
    quit_after=true (save, compile, close) quits the editor afterwards. A plain save recomputes pathing and minimap
    icons in a second; File/Calculate Shadows can take an hour on a big map."""
    editor = desktop_editor.EDITOR
    if action == "open":
        if not map_path:
            raise ToolError("bad_value", "open needs map_path")
        return editor.open(map_path, discard=discard)
    if action in ("save", "compile"):
        try:
            target = editor.status().get("map")
        except ToolError:
            target = None
        before = _object_files(target) if target else {}
        saved = editor.save()
        if before and saved.get("saved"):
            dropped = _editor_dropped(before, _object_files(target), _catalog("enUS", None, False))
            if dropped:
                saved["editor_dropped"] = dropped[:100]
                saved["editor_dropped_note"] = ("object data fields the map had before this save and the World Editor "
                                                "left out when it saved (seen: destructible bmis/bmas); set them again "
                                                "with objdata_edit after the last editor save")
        shown = _projects.get(_key(saved.get("map") or ""))
        if saved.get("saved") and shown is not None:   # the editor recomputed pathing, shadows and the minimap
            shown.note("terrain_edited", False)
            shown.note("objects_edited", False)
        if quit_after and saved.get("saved"):
            saved["quit"] = editor.quit(discard=False)
        return saved
    if action == "save_campaign":
        return editor.save_campaign()
    if action == "close":
        try:
            closed = editor.close(discard=discard)
        except ToolError as e:
            if e.code != "editor_not_running":
                raise
            return {"closed": False, "running": False}   # nothing to close is not a failure
        if quit_after:
            closed = {**closed, "quit": editor.quit(discard=discard)}
        return closed
    if action == "reload":
        return editor.reload(discard=discard)
    return editor.quit(discard=discard, force=force)


@_tool
def editor_menu(path: str | None = None, window: str | None = None) -> dict:
    """Without path: the menu tree of the main window or of a module window (window="Trigger Editor"). With path:
    invoke that command, e.g. "Module/Object Editor" or "Scenario/Map Options...". Labels omit & and shortcuts."""
    if path is None:
        return {"window": window or "main", "menus": desktop_editor.EDITOR.menu(window)}
    return {"invoked": path, "status": desktop_editor.EDITOR.invoke(path, window)}


@_tool
def editor_screenshot(target: str = "main", region: list[int] | None = None) -> Image:
    """Screenshot of the editor main window, a module window or a dialog (by title); region [x, y, width, height]
    relative to that window. The window is brought to the front briefly."""
    return Image(data=desktop_editor.EDITOR.screenshot(target, region), format="png")


@_tool
def editor_dialogs(include_palettes: bool = False) -> dict:
    """Open editor dialogs with their visible controls (class, id, text, enabled, checked, list items)."""
    return {"dialogs": desktop_editor.EDITOR.dialogs(include_palettes)}


@_tool
def editor_dialog_act(dialog: str, actions: list[dict]) -> dict:
    """Operate a dialog by title. actions: [{"control": 14, "set_text": "My Map"}, {"control": "OK", "click": true},
    {"control": "Hide minimap", "check": true}, {"control": 17, "select": "Warcraft III Scenario"}]; controls by id
    or text. Returns the dialog's controls, or closed=true."""
    return desktop_editor.EDITOR.dialog_act(dialog, actions)


@_tool
def editor_input(actions: list[dict], window: str = "main") -> dict:
    """Real mouse and keyboard input into an editor window (brought to the front, focus restored afterwards); points
    are client coordinates. actions: {"click": [x, y], "button"?, "double"?}, {"drag": [[x1, y1], [x2, y2]]},
    {"keys": "ctrl+z"}, {"text": "..."}, {"wait": seconds}. Prefer editor_menu and editor_dialog_act when possible."""
    return desktop_editor.EDITOR.input(window, actions)


@_tool
def editor_log(lines: int = 200) -> dict:
    """The World Editor log: its tail, the messages the editor showed in its viewport (missing_files it could not load,
    other messages, a count of known-benign shipped-data lines) and the newest crash report folders. The editor writes
    this file only when it quits, so while it runs the log is its previous session (note says so); map_validate
    reports placed objects without a model without the editor."""
    return desktop_editor.EDITOR.log(lines)


# ---- game ------------------------------------------------------------------------------------------------------
@_tool
def game_test(path: str, timeout: float = 240, results: list[str] | None = None, close: bool = True,
              screenshot: bool = False, probe: bool = False, probe_seconds: float = 10,
              probe_script: str | None = None, probe_script_file: str | None = None,
              probe_functions: str | None = None, wait: bool = True, screenshots: int = 0,
              screenshot_every: float = 3.0, login: Literal["auto", "battlenet", "wait", "stop"] = "auto",
              login_wait: float = 120, probe_init: str | None = None,
              probe_functions_file: str | None = None, loading_screenshot: bool = False,
              screenshots_from: float = 0, brief: bool = True, screenshot_scale: float = 1.0,
              screenshot_crop: list[int] | None = None, tail: int = 20) -> dict:
    """Run a map in Warcraft III (windowed) and collect what it reports. results: files the map writes with
    PreloadGenEnd; the run ends when all exist. probe=true runs a throwaway copy that reports the state at
    probe_seconds; probe_script / probe_functions / probe_init (at map init) with ProbeReport, ProbeExpect,
    ProbeScreenshot, ProbeCamera and ProbeSkipDialogs make it a test (*_file variants read local files). Protected maps
    can be probed too. screenshots=N / screenshot_every / screenshots_from take pictures once the map runs;
    screenshot_crop [x, y, width, height] and screenshot_scale (0.1-1) shrink every saved picture. wait=false runs
    in the background: game_status shows progress and the result. The answer is the short one; brief=false adds
    logs, messages and launch details; tail sets how many last report lines it keeps. login="auto" starts the game through the Battle.net app, so no login
    screen; "wait"/"stop" start it directly. wc3_help("game_test") has the helpers, login and pitfalls."""
    if not 0.1 <= screenshot_scale <= 1:
        raise ToolError("bad_value", "screenshot_scale must be 0.1 to 1", path="screenshot_scale")
    if screenshot_crop is not None and not (len(screenshot_crop) == 4 and all(isinstance(v, int) for v in screenshot_crop)
                                            and min(screenshot_crop[2:]) > 0):
        raise ToolError("bad_value", "screenshot_crop is [x, y, width, height] in pixels", path="screenshot_crop")
    shot = {"scale": screenshot_scale, "crop": screenshot_crop}
    if probe_functions is not None and probe_functions_file is not None:
        raise ToolError("bad_value", "give probe_functions or probe_functions_file, not both")
    if probe_functions is not None and "\n" not in probe_functions and probe_functions.strip().lower().endswith(
            (".j", ".lua", ".txt")) and Path(probe_functions.strip()).is_file():
        probe_functions_file, probe_functions = probe_functions.strip(), None   # a path, not JASS: read the file
    if probe_functions_file is not None:
        probe_functions = triggers_ops.read_text_file(probe_functions_file, "probe_functions_file")
    target, extra = path, {"server_version": __version__}
    if probe_script is not None and probe_script_file is not None:
        raise ToolError("bad_value", "give probe_script or probe_script_file, not both")
    if probe_script_file is not None:
        probe_script = triggers_ops.read_text_file(probe_script_file, "probe_script_file")
        # <probe>.functions.j beside the probe keeps its helpers with it between runs
        sibling = Path(probe_script_file).with_suffix(".functions" + Path(probe_script_file).suffix)
        if probe_functions is None and sibling.is_file():
            probe_functions = triggers_ops.read_text_file(str(sibling), "probe_functions_file")
            extra["probe_functions_file"] = str(sibling)
    probe = probe or probe_script is not None or probe_functions is not None or probe_init is not None
    if probe:
        catalog = _catalog("enUS", None, True)
        opened = _projects.get(_key(path))
        folder = config.home() / "probe"
        for old in folder.glob("*"):   # earlier runs; a game still open keeps its copy (the rmtree skips it)
            shutil.rmtree(old, ignore_errors=True)
        run = folder / str(time.time_ns()) / Path(path).name   # a new folder per run: never one a game still holds
        target = str(probe_ops.build(path, run, catalog, opened, probe_seconds, probe_script, probe_functions,
                                     probe_init))
        results = list(results or []) + [probe_ops.REPORT]
        desktop_game._result_path(probe_ops.PARTIAL).unlink(missing_ok=True)   # never merge an earlier run's lines
        extra["probe_map"] = target
    result = desktop_game.GAME.test(target, timeout=timeout, results=results, close=close, screenshot=screenshot,
                                    wait=wait, meta={"probe": probe, "extra": extra, "shot": shot},
                                    shots=screenshots,
                                    shot_every=screenshot_every, login=login, login_wait=login_wait,
                                    started_file=probe_ops.STARTED if probe else None,
                                    dialog_file=probe_ops.DIALOG if probe else None,
                                    loading_shot=loading_screenshot, shots_from=screenshots_from,
                                    shot_file=probe_ops.SHOT if probe else None)
    if wait and desktop_game.GAME.run is not None:
        desktop_game.GAME.run["finished"] = True   # game_status must not finish this result a second time
    out = {**(_finish_test(result, probe, shot) if wait else result), **extra}
    return _brief_result(out, tail, None) if brief and wait else out


@_tool
def game_regress(map: str, suite: str, stop_on_fail: bool = False) -> dict:
    """Run a folder of probe files (each a probe_script, <name>.functions.j beside it for helpers) on a map, one game
    after another, and say which checks passed. Every run is saved to <suite>/results/<timestamp>.json;
    changed lists the checks whose verdict differs from the previous file there, which is how a game patch that
    broke a technique shows. skills/wc3-map-making/regress/ is a starter suite. wc3_help("game_regress")."""
    folder = Path(suite)
    files = sorted(p for p in folder.glob("*.j") if not p.name.lower().endswith(".functions.j"))
    if not files:
        raise ToolError("bad_value", f"no probe .j files in {suite}", path="suite")
    rows, failed_run = [], False
    for f in files:
        start = time.time()
        row = {"file": f.name, "errors": []}
        try:
            r = TOOLS["game_test"](map, probe=True, probe_script_file=str(f), brief=False)
        except ToolError as e:   # a probe that does not compile ends only its own file
            r = {}
            row["errors"].append(f"{e.code}: {e}")
        probe = r.get("probe") or {}
        row.update(checks=probe.get("checks", {}), checks_passed=probe.get("checks_passed", 0),
                   checks_failed=probe.get("checks_failed", []))
        if r and not probe:
            row["errors"].append(r.get("hint") or "no probe report")
        row["seconds"] = round(time.time() - start, 1)
        rows.append(row)
        if r.get("login_required") or r.get("stuck_at"):   # every later launch would meet the same wall
            row["errors"].append(f"stopped: {'login_required' if r.get('login_required') else r.get('stuck_at')}")
            break
        if stop_on_fail and (row["errors"] or row["checks_failed"]):
            break
    out = {"map": map, "suite": str(folder), "game_version": ".".join(str(n) for n in newmap_ops._game_version()),
           "server_version": __version__, "files": rows}
    results = folder / "results"
    before = sorted(results.glob("*.json"))
    previous = json.loads(before[-1].read_text("utf-8")) if before else None
    changed = []
    if previous:
        for row in rows:
            was = (previous.get("files") or {}).get(row["file"], {}).get("checks", {})
            for name, ok in was.items():
                if row["checks"].get(name) != ok:   # None: the check did not report this time
                    changed.append({"file": row["file"], "check": name, "was": ok, "now": row["checks"].get(name)})
        out["previous"] = {"results": before[-1].name, "game_version": previous.get("game_version")}
    out["changed"] = changed
    out["summary"] = {"files": len(rows), "checks_passed": sum(r["checks_passed"] for r in rows),
                      "checks_failed": sum(len(r["checks_failed"]) for r in rows),
                      "files_with_errors": sum(1 for r in rows if r["errors"]), "changed": len(changed)}
    results.mkdir(exist_ok=True)
    saved = results / (time.strftime("%Y%m%d-%H%M%S") + ".json")
    saved.write_text(json.dumps({**out, "files": {r["file"]: r for r in rows}}, indent=1), "utf-8")
    out["saved"] = str(saved)
    return out


def _picture(data: bytes, shot: dict | None) -> bytes:
    """A captured PNG cut to screenshot_crop and shrunk by screenshot_scale: a smaller file is a cheaper read."""
    if not shot or (shot.get("crop") is None and shot.get("scale", 1) == 1):
        return data
    from PIL import Image as PILImage

    with PILImage.open(io.BytesIO(data)) as im:
        if shot.get("crop"):
            x, y, w, h = shot["crop"]
            im = im.crop((x, y, min(x + w, im.width), min(y + h, im.height)))
        if shot.get("scale", 1) != 1:
            im = im.resize((max(1, round(im.width * shot["scale"])), max(1, round(im.height * shot["scale"]))),
                           PILImage.LANCZOS)
        out = io.BytesIO()
        im.save(out, "PNG")
    return out.getvalue()


def _finish_test(result: dict, probe: bool, shot_options: dict | None = None) -> dict:
    """The parts of a run's result that need the server: the screenshot files and the probe report."""
    series = result.get("screenshots")
    if series and not all(isinstance(shot, str) for shot in series):
        folder = config.home() / "screenshots"
        folder.mkdir(parents=True, exist_ok=True)
        result["screenshots"] = []
        for i, image in enumerate(series):
            shot = folder / f"game-{result['pid']}-{i}.png"
            shot.write_bytes(_picture(image, shot_options))
            result["screenshots"].append(str(shot))
    if result.get("screenshot"):
        shot = config.home() / "screenshots" / f"game-{result['pid']}.png"
        shot.parent.mkdir(parents=True, exist_ok=True)
        shot.write_bytes(_picture(result.pop("screenshot"), shot_options))
        result["screenshot"] = str(shot)
    elif "screenshot" in result:
        result["screenshot"] = None
    if result.get("last_screen"):
        shot = config.home() / "screenshots" / f"game-{result['pid']}-last.png"
        shot.parent.mkdir(parents=True, exist_ok=True)
        shot.write_bytes(result["last_screen"])
        result["last_screen"] = str(shot)
    if result.get("loading_screenshot"):
        shot = config.home() / "screenshots" / f"game-{result['pid']}-loading.png"
        shot.parent.mkdir(parents=True, exist_ok=True)
        shot.write_bytes(result["loading_screenshot"])
        result["loading_screenshot"] = str(shot)
    for i, shot in enumerate(result.get("named_screenshots") or []):   # asked for by ProbeScreenshot(name)
        if "image" in shot:
            name = re.sub(r"[^A-Za-z0-9_.-]+", "_", shot["name"])[:40] or "shot"
            file = config.home() / "screenshots" / f"game-{result['pid']}-{i}-{name}.png"
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(_picture(shot.pop("image"), shot_options))
            shot["file"] = str(file)
    if probe:
        lines = result["results"].pop(probe_ops.REPORT, None)
        result["probe"] = probe_ops.parse(lines) if lines is not None else None
        # lines reported after the report was written (the run went on for its own result files), or the only lines
        # there are (the run ended before probe_seconds), are in the partial file
        partial = desktop_game._result_path(probe_ops.PARTIAL)
        if partial.is_file():
            late = probe_ops.parse(desktop_game.parse_preload(partial.read_text("utf-8", "replace")))
            if result["probe"] is None:
                result["probe"] = {**late, "partial": True}
                result["probe_note"] = ("the report was never written (the run ended before probe_seconds or "
                                        "ProbeFinish()): this is the partial file, up to 30 s of game time behind")
            else:
                for key in ("reports", "messages", "message_to"):
                    if len(late.get(key) or []) > len(result["probe"].get(key) or []):
                        result["probe"][key] = late[key]
                        result["probe"]["merged_from_partial"] = True
        _place_marks(result)
        reports = (result["probe"] or {}).get("reports") or []
        if len(reports) > RESULTS_HEAD:   # the whole report on disk: a short answer keeps only its ends
            file = config.home() / "reports" / f"game-{result.get('pid', 0)}.txt"
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(chr(10).join(reports), "utf-8")
            result["probe"]["report_file"] = str(file)
        if result["probe"] is None and not result.get("login_required") and not result.get("stuck_at"):
            result["hint"] = ("the probed copy never reported: the game did not reach the map, it ended before "
                              f"probe_seconds, or {desktop_game.PAUSE_NOTE}")
    return result


def _place_marks(result: dict) -> None:
    """Each ProbeMark gets the picture that shows it: the one ProbeScreenshot asked for under that name, else the
    nearest of the series (times of the series are real seconds, a mark's are game seconds: they drift apart)."""
    marks = (result.get("probe") or {}).get("marks") or []
    asked = {shot["name"]: shot["file"] for shot in result.get("named_screenshots") or [] if "file" in shot}
    series, times = result.get("screenshots") or [], result.get("screenshot_times") or []
    for mark in marks:
        if mark["name"] in asked:
            mark["screenshot"] = asked[mark["name"]]
        elif times and len(series) == len(times):
            i = min(range(len(times)), key=lambda k: abs(times[k] - mark["time"]))
            mark["nearest_screenshot"], mark["off_by"] = series[i], round(times[i] - mark["time"], 1)


BRIEF_KEYS = ("seconds", "pid", "results", "missing", "exited_early", "crash", "cancelled", "ended", "hint",
              "login_required", "stuck_at", "dialog_shown", "map_started_after", "closed", "truncated", "screenshot",
              "loading_screenshot", "named_screenshots", "screenshots_failed", "probe_note", "other_games", "probe_map",
              "server_version", "probe_functions_file", "last_screen")


RESULTS_HEAD = 20
BRIEF_LIST = 10


def _brief_result(result: dict, tail: int, grep: str | None) -> dict:
    """What a caller polls for: the result files, the verdict and where the pictures are - no logs, no message
    log, no path per picture."""
    out = {k: result[k] for k in BRIEF_KEYS if k in result}
    # a long result file goes back as its path and first lines: Read or Grep the file for the rest
    out["results"] = {name: lines if len(lines) <= RESULTS_HEAD else
                      {"path": str(desktop_game._result_path(name)), "lines": len(lines), "head": lines[:RESULTS_HEAD]}
                      for name, lines in (result.get("results") or {}).items()}
    shots = result.get("screenshots")
    if shots:
        first = Path(shots[0])
        out["screenshots"] = {"dir": str(first.parent), "prefix": first.name.rsplit("-", 1)[0] + "-",
                              "count": len(shots), "times": result.get("screenshot_times")}
    if result.get("probe"):
        probe = {k: v for k, v in result["probe"].items()
                 if k not in ("messages", "message_to") and not k.startswith("player")}
        if "checks" in probe:   # the verdict: how many passed, and the names of the ones that did not
            probe.pop("checks")
        for key in ("camera", "marks"):   # one entry a second or a call: a long run has hundreds
            if len(probe.get(key) or []) > BRIEF_LIST:
                probe[key] = {"count": len(probe[key]), "last": probe[key][-3:]}
        out["probe"] = _trim_partial(probe, tail, grep)
    named = out.get("named_screenshots") or []
    if len(named) > BRIEF_LIST:
        files = [shot["file"] for shot in named if "file" in shot]
        out["named_screenshots"] = {"count": len(named), "dir": str(Path(files[0]).parent) if files else None,
                                    "first": named[0], "last": named[-1],
                                    "note": "files are game-<pid>-<index>-<name>.png in dir; image_sheet shows many"}
    out["brief"] = True
    return out


REPORT_HEAD = 5


def _trim_partial(partial: dict, tail: int, grep: str | None) -> dict:
    """A long probe reports thousands of lines: keep the first REPORT_HEAD and the last `tail` report lines (with
    grep: the last `tail` that match) and the last `tail` messages, and say how many were left out."""
    try:
        match = re.compile(grep).search if grep else (lambda text: True)
    except re.error as e:
        raise ToolError("bad_value", f"grep: {e}", path="grep")
    left_out = {}
    for key, paired in (("reports", None), ("messages", "message_to")):
        rows = partial.get(key) or []
        hits = [i for i, text in enumerate(rows) if match(text)]
        keep = hits[-tail:] if tail > 0 else []
        if key == "reports" and tail > 0 and not grep:   # the opening lines are the set-up checks: keep them too
            keep = sorted(set(hits[:REPORT_HEAD]) | set(keep))
        if len(keep) < len(rows):
            left_out[key] = len(rows) - len(keep)
            partial[key] = [rows[i] for i in keep]
            if paired in partial:   # message_to[i] names who saw messages[i]
                partial[paired] = [partial[paired][i] for i in keep if i < len(partial[paired])]
    if left_out:
        partial["left_out"] = left_out
    return partial


def _finish_run() -> dict | None:
    """Turn the last run's raw result (pictures as bytes, unparsed probe lines) into the tool result, once."""
    job = desktop_game.GAME.run
    if job is not None and job["result"] is not None and not job.get("finished"):
        job["result"] = _finish_test(job["result"], job["meta"].get("probe", False), job["meta"].get("shot"))
        job["result"].update(job["meta"].get("extra") or {})
        job["finished"] = True
    return job


@_tool
def game_status(tail: int = 20, grep: str | None = None, wait: float = 0, brief: bool = True) -> dict:
    """Game processes (and which this server launched), their windows and the useful War3Log.txt lines. A game_test
    run started with wait=false is reported under run: while it goes, how long it has taken and which result files
    it has; when it ends, its whole result (probe reports included) under run.result. launcher says what a Play in
    the Battle.net app would start today. A running probe's report so far (run.partial) keeps its last `tail`
    report lines and messages, only those matching the regex `grep` when given. wait=N answers when the run ends or
    after N seconds (300 at most), whichever is first: a poll without a sleep of your own. The answer is the short
    one (brief=true): the run's state, result files (a long one as its path and first lines), failed checks, the
    last `tail` report lines (matching grep) and where the screenshots are. brief=false adds processes, windows,
    logs, the launcher and the message log."""
    end = time.time() + min(max(wait, 0), 300)
    while time.time() < end and (run := desktop_game.GAME.run) and run["thread"] is not None and run["thread"].is_alive():
        time.sleep(1)
    job = _finish_run()
    status = desktop_game.GAME.status()
    run = status.get("run")
    if run and run["state"] == "running" and job["meta"].get("probe"):
        partial = desktop_game._result_path(probe_ops.PARTIAL)
        if partial.is_file() and partial.stat().st_mtime >= job["started"]:
            lines = desktop_game.parse_preload(partial.read_text("utf-8", "replace"))
            run["partial"] = _trim_partial(probe_ops.parse(lines), tail, grep)
            run["partial_note"] = ("what the probe reported so far (rewritten every 30 s of game time; JASS maps); "
                                   "game_close ends the run early when this already answers")
    if brief:
        if run and "partial" in run:
            if len(run["partial"].get("camera") or []) > BRIEF_LIST:
                run["partial"]["camera"] = {"count": len(run["partial"]["camera"]), "last": run["partial"]["camera"][-3:]}
            run["partial"]["file"] = str(desktop_game._result_path(probe_ops.PARTIAL))
            run["partial"].pop("messages", None)
            run["partial"].pop("message_to", None)
            run.pop("partial_note", None)
        if run and isinstance(run.get("result"), dict):
            run["result"] = _brief_result(run["result"], tail, grep)
        return {"running": status.get("running", False), **({"run": run} if run else {})}
    return status


@_tool
def game_close(tail: int = 20, grep: str | None = None, brief: bool = True) -> dict:
    """Close game processes launched by game_test (never other game sessions), and put the Battle.net app's launch
    options back when a run left them pointing at a test map (result: launcher). A background run it ends is
    answered under run, short as in game_status (tail, grep); brief=false gives the whole result."""
    out = desktop_game.GAME.close()
    if _finish_run() is not None:   # a run it ended holds screenshots as bytes until finished: not JSON
        out["run"] = desktop_game.GAME.run_status()
        if brief and isinstance(out["run"].get("result"), dict):
            out["run"]["result"] = _brief_result(out["run"]["result"], tail, grep)
    return out


# ---- replays ---------------------------------------------------------------------------------------------------
@_tool
def replay_read(path: str, player: str | int | None = None, kinds: list[str] | None = None, limit: int = 100,
                offset: int = 0) -> dict:
    """A .w3g replay: header, game, players (slot, per-action counts), chat, leaves, how far parsing got, and the
    actions of kinds (default: orders; order ids named, ability ids as FourCC) for one player (id or name) or all,
    limit/offset. kinds=["cast", "learn"] pairs each button press with the order it led to and lists learned
    abilities; a replay never shows whether a cast took effect. A relative path is looked up under
    Documents\\Warcraft III. wc3_help("replays") has the kinds."""
    return replay_ops.replay_read(path, player, kinds, limit, offset)


@_tool
def desync_read(paths: list[str], limit: int = 20) -> dict:
    """Desync reports (Logs\\*_Desync.log, Errors\\<date>\\Desync.txt): checksummed sections by FourCC name per turn,
    and, given several players' files of one game, the sections that differ with the first differing value.
    wc3_help("replays")."""
    return replay_ops.desync_read(paths, limit)


def setup_logging() -> Path:
    """Tool-call log file. FastMCP() already installed a root handler, so logging.basicConfig would be a no-op."""
    path = config.home() / "logs" / "wc3mcp.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    if not any(isinstance(h, logging.FileHandler) and Path(h.baseFilename) == path for h in log.handlers):
        handler = logging.FileHandler(path, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(handler)
    log.setLevel(logging.INFO)
    return path


def main() -> None:
    setup_logging()
    mcp.run()


if __name__ == "__main__":
    main()
