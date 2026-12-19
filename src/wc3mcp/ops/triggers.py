"""The Trigger Editor: war3map.wtg and war3map.wct as a tree, per-trigger JSON and text, and atomic edits."""
import re
from pathlib import Path

from ..errors import ToolError
from ..formats import wct, wtg
from ..formats.binary import FormatError
from ..formats.wtg import CATEGORY, COMMENT, ROOT, TRIGGER, VARIABLE, Category, Trigger, Variable, VariableElement
from ..gamedata.triggerdata import ACTION, CONDITION, EVENT
from .gui import Checker, Renderer, eca_json, ecas_from_json, literal_text, script_name
from .strings import load_strings

SECTIONS = (("events", EVENT), ("conditions", CONDITION), ("actions", ACTION))


def _read(project, name: str) -> bytes | None:
    try:
        return project.read(name)
    except ToolError as e:
        if e.code != "no_such_file":
            raise
        return None


def _triggers(tf) -> list[Trigger]:
    return [e for e in tf.elements if isinstance(e, Trigger) and e.kind == TRIGGER]


def _root(tf) -> Category:
    return next((e for e in tf.elements if isinstance(e, Category) and e.kind == ROOT), Category(ROOT, 0, ""))


def _category_names(tf) -> dict[int, str]:
    return {e.id: e.name for e in tf.elements if isinstance(e, Category) and e.kind != ROOT}


def _load(project, td) -> tuple[wtg.TriggerFile, wct.CustomText]:
    data = _read(project, "war3map.wtg")
    if data is None:
        raise ToolError("no_triggers", "this map has no war3map.wtg (protected or script-only map)",
                        hint="map_file_read war3map.j or war3map.lua shows its script")
    text = _read(project, "war3map.wct")
    try:
        tf = wtg.parse(data, td.arg_count)
        ct = wct.parse(text) if text is not None else wct.CustomText(legacy=bool(getattr(tf, "legacy", False)))
    except FormatError as e:
        raise ToolError("bad_file", f"trigger data: {e}") from e
    count = len(_triggers(tf))
    if text is None:
        ct.texts = [None] * count
    elif len(ct.texts) != count:
        raise ToolError("bad_file", f"war3map.wct has {len(ct.texts)} trigger texts for {count} triggers")
    return tf, ct


def _type(t: Trigger) -> str:
    if t.kind == COMMENT or t.is_comment:
        return "comment"
    return "text" if t.custom_text else "gui"


def _find_trigger(tf, name) -> Trigger:
    t = next((e for e in tf.elements if isinstance(e, Trigger) and e.name == name), None)
    if t is None:
        raise ToolError("not_found", f"no trigger named {name!r}", hint="triggers_tree lists triggers")
    return t


def triggers_tree(project, catalog) -> dict:
    tf, ct = _load(project, catalog.trigger_data)
    names = _category_names(tf)
    categories, triggers = [], []
    for e in tf.elements:
        if isinstance(e, Category) and e.kind != ROOT:
            categories.append({"id": e.id, "name": e.name, "parent": names.get(e.parent), "comment": bool(e.is_comment)})
        elif isinstance(e, Trigger):
            triggers.append({"id": e.id, "name": e.name, "category": names.get(e.parent), "type": _type(e),
                             "enabled": bool(e.enabled), "initially_on": not e.initially_off,
                             "run_on_init": bool(e.run_on_init), "functions": len(e.ecas)})
    variables = []
    for v in tf.variables:
        item = {"name": v.name, "type": v.type, "category": names.get(v.parent)}
        if v.is_array:
            item["array_size"] = v.array_size
        if v.initialized:
            item["initial"] = v.initial
        variables.append(item)
    return {"map": _root(tf).name, "comment": ct.comment, "has_custom_script": bool(ct.header),
            "categories": categories, "triggers": triggers, "variables": variables}


FUNCTION_RE = re.compile(r"(?m)^[ \t]*(?:constant[ \t]+)?function[ \t]+(\w+)[ \t]+takes[ \t]+([^\n]*?)[ \t]+returns"
                         r"[ \t]+(\w+)[^\n]*\n(?:.*\n)*?[ \t]*endfunction[^\n]*")


def function_span(text: str, name: str) -> tuple[int, int] | None:
    """(start, end) of one JASS function in a script text, from its `function` line through `endfunction`."""
    return next((m.span() for m in FUNCTION_RE.finditer(text) if m[1] == name), None)


def _narrow(doc: dict, function: str | None, outline: bool) -> dict:
    """A script trigger's text cut to one function, or replaced by its outline (globals, functions with line
    ranges): a large trigger is patched without reading it whole."""
    if "script" not in doc or (function is None and not outline):
        return doc
    text = doc.pop("script").replace("\r\n", "\n")
    line = lambda offset: text.count("\n", 0, offset) + 1   # noqa: E731
    if function is not None:
        found = function_span(text, function)
        if found is None:
            raise ToolError("not_found", f"no function {function!r} in this script",
                            hint="trigger_get outline=true lists the functions")
        return {**doc, "function": function, "lines": [line(found[0]), line(found[1])],
                "script": text[found[0]:found[1]]}
    block = re.search(r"(?ms)^[ \t]*globals\b(.*?)^[ \t]*endglobals", text)
    return {**doc, "lines": text.count("\n") + 1, "characters": len(text),
            "globals": [g.strip() for g in block[1].splitlines() if g.strip() and not g.strip().startswith("//")]
            if block else [],
            "functions": [{"name": m[1], "takes": m[2], "returns": m[3], "lines": [line(m.start()), line(m.end())]}
                          for m in FUNCTION_RE.finditer(text)]}


def trigger_get(project, catalog, name: str | None = None, function: str | None = None,
                outline: bool = False) -> dict:
    td = catalog.trigger_data
    tf, ct = _load(project, td)
    if name is None:
        return _narrow({"type": "map", "name": _root(tf).name, "comment": ct.comment, "script": ct.header or ""},
                       function, outline)
    t = _find_trigger(tf, name)
    doc = {"id": t.id, "name": t.name, "category": _category_names(tf).get(t.parent), "description": t.description,
           "type": _type(t), "enabled": bool(t.enabled), "initially_on": not t.initially_off,
           "run_on_init": bool(t.run_on_init)}
    if doc["type"] == "text":
        doc["script"] = ct.texts[next(i for i, x in enumerate(_triggers(tf)) if x is t)] or ""
    elif doc["type"] == "gui":
        for key, kind in SECTIONS:
            doc[key] = [eca_json(e) for e in t.ecas if e.kind == kind]
        variables = {v.name: v for v in tf.variables}
        doc["text"] = "\n".join(Renderer(td, catalog, variables, load_strings(project)).lines(t.ecas))
    return _narrow(doc, function, outline)


# ---- edits -----------------------------------------------------------------------------------------------------
COUNTER = {CATEGORY: 2, TRIGGER: 3, COMMENT: 4, wtg.VARIABLE_ELEMENT: 6}   # index into TriggerFile.counters
NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
ALLOWED = {
    "category": {"name", "new_name", "parent", "comment"},
    "variable": {"name", "new_name", "type", "array_size", "initial", "category", "existing_ok"},
    "trigger": {"name", "new_name", "category", "description", "enabled", "initially_on", "run_on_init", "events",
                "conditions", "actions", "script", "after", "index"},
    "delete": {"what", "name"},
    "header": {"script", "comment"},
    "script_replace": {"name", "header", "old", "new", "function"},
}
SCRIPT_WARNING = "the map script is not regenerated yet: map_save (or script_build) rebuilds war3map.j or war3map.lua"
# variable types callers ask for by their JASS or GUI-menu name; the editor's own name is the value
VARIABLE_ALIAS = {
    "region": 'the GUI type of a region variable is "rect"',
    "unitgroup": 'the GUI type of a unit group variable is "group"',
    "point": 'the GUI type of a point variable is "location"',
    "itempool": "the editor has no item pool global: keep the handle in a local, or ChooseRandomItemEx picks a random "
                "item by class and level without a pool",
    "unitpool": "the editor has no unit pool global: keep the handle in a local",
    "boolexpr": "the editor has no boolexpr or code global: pass the filter or callback as a local",
    "code": "the editor has no code global: pass the callback as a local (and code is a JASS type name, so it cannot "
            "be a variable name either)",
    "widget": 'widget has no global; store the unit, destructable or item itself',
}
VARIABLE_TYPE_HINT = ("data_search kind=trigger_type lists the types; the handle types that work as globals include "
                      "unit, group, rect, location, item, force, player, trigger, timer, hashtable, fogmodifier, weathereffect, "
                      "effect, lightning, texttag, quest, sound, destructable, image, camerasetup and handle")
_HINT = ('ops: {"op": "category", "name": "Spawns"}, {"op": "variable", "name": "Count", "type": "integer"}, '
         '{"op": "trigger", "name": "Spawn", "events": [...], "actions": [...]} or {..., "script": "..."}, '
         '{"op": "delete", "what": "trigger", "name": "Spawn"}, {"op": "header", "script": "..."}, '
         '{"op": "script_replace", "name": "Spawn" (or "header": true), "old": "2900.0, -500.0", "new": "2900.0, -250.0"}')


def _all_params(ecas, enabled_only: bool = False):
    for e in ecas:
        if enabled_only and not e.enabled:
            continue
        stack = list(e.params)
        while stack:
            p = stack.pop()
            yield p
            if p.index is not None:
                stack.append(p.index)
            if p.call is not None:
                stack.extend(p.call.params or [])
        yield from _all_params(e.children, enabled_only)


def _is_lua(project) -> bool:
    from .script import language   # ops.script imports this module, so keep the import local

    try:
        return language(project) == "lua"
    except ToolError:
        return False


def wrap_script(name: str, text: str, lua: bool) -> tuple[str, str | None, int]:
    """A custom text trigger runs only through the editor's InitTrig_<script name> function. Add it when the script
    does not define it, so a caller can supply the actions alone. Returns (script, what was added, how many lines it
    gained above the script that was sent)."""
    ident = script_name(name)
    if re.search(rf"^\s*function\s+InitTrig_{re.escape(ident)}\b", text, re.M):
        return text, None, 0
    functions = re.findall(r"^\s*function\s+([A-Za-z_]\w*)", text, re.M)
    actions, above = f"Trig_{ident}_Actions", 0
    if not functions:
        body = "".join(f"    {line}\n" if line.strip() else "\n" for line in text.splitlines())
        text = (f"function {actions}()\n{body}end\n" if lua else
                f"function {actions} takes nothing returns nothing\n{body}endfunction\n")
        note, above = f"wrapped the script in {actions} and added InitTrig_{ident}", 1
    else:
        free = (re.findall(r"^\s*function\s+([A-Za-z_][\w.]*)\s*\(\s*\)", text, re.M) if lua else
                re.findall(r"^\s*function\s+([A-Za-z_]\w*)\s+takes\s+nothing\b", text, re.M))
        if actions not in free:   # registering a function that takes parameters fails pjass
            actions = free[0] if free else None
        note = (f"added InitTrig_{ident}, which registers {actions}" if actions else
                f"added InitTrig_{ident}, which registers nothing: the script defines no function that takes "
                f"nothing (a library), so define Trig_{ident}_Actions to run code")
    if actions is None:
        init = (f"\nfunction InitTrig_{ident}()\n    gg_trg_{ident} = CreateTrigger()\nend\n") if lua else (
            f"\nfunction InitTrig_{ident} takes nothing returns nothing\n"
            f"    set gg_trg_{ident} = CreateTrigger(  )\nendfunction\n")
        return text.rstrip("\n") + "\n" + init, note, above
    init = (f"\nfunction InitTrig_{ident}()\n    gg_trg_{ident} = CreateTrigger()\n"
            f"    TriggerAddAction(gg_trg_{ident}, {actions})\nend\n") if lua else (
        f"\nfunction InitTrig_{ident} takes nothing returns nothing\n    set gg_trg_{ident} = CreateTrigger(  )\n"
        f"    call TriggerAddAction( gg_trg_{ident}, function {actions} )\nendfunction\n")
    return text.rstrip("\n") + "\n" + init, note, above


def _editor_lines(text) -> str:
    """Custom script text with the Trigger Editor's CRLF line ends (the editor copies it into war3map.j verbatim)."""
    if not isinstance(text, str):
        raise ToolError("bad_value", "script must be text", hint=_HINT)
    return text.replace("\r\n", "\n").replace("\n", "\r\n")


def script_users(tf, ct, script: str) -> list[str]:
    """Triggers whose GUI parameters or custom script text use the global `script` ("map header" for the header)."""
    gui = [t.name for t in _triggers(tf) if any(p.type == VARIABLE and p.value == script for p in _all_params(t.ecas))]
    mention = re.compile(rf"\b{re.escape(script)}\b")
    texts = [(t.name, text) for t, text in zip(_triggers(tf), ct.texts) if text] + [("map header", ct.header or "")]
    return gui + [name for name, text in texts if mention.search(text)]


class _Edit:
    def __init__(self, project, catalog):
        self.project, self.catalog, self.td = project, catalog, catalog.trigger_data
        self.tf, self.ct = _load(project, self.td)
        self.before = (wtg.serialize(self.tf), wct.serialize(self.ct))
        self.text = {t.id: s for t, s in zip(_triggers(self.tf), self.ct.texts)}
        self.created: list[str] = []
        self.existing: list[dict] = []   # variables an op declared with existing_ok that were there already
        self.warnings: list[str] = []
        self.touched_scripts: set = set()   # text triggers this batch wrote
        self.scripts: dict[str, str] = {}   # scripts submitted in this batch, for validate=true
        self.lua = _is_lua(project)

    # lookups
    def _category(self, name, path: str) -> Category:
        found = [e for e in self.tf.elements if isinstance(e, Category) and e.kind == CATEGORY and e.name == name]
        if not found:
            raise ToolError("not_found", f"{path}: no category named {name!r}", hint="triggers_tree lists categories")
        if len(found) > 1:
            raise ToolError("ambiguous", f"{path}: {len(found)} categories are named {name!r}", hint="rename one first")
        return found[0]

    def _first_category(self, path: str) -> Category:
        c = next((e for e in self.tf.elements if isinstance(e, Category) and e.kind == CATEGORY), None)
        if c is None:
            raise ToolError("bad_op", f"{path}: the map has no trigger category yet; create one first", hint=_HINT)
        return c

    def _variable(self, name) -> Variable | None:
        return next((v for v in self.tf.variables if v.name == name), None)

    def _variable_element(self, v: Variable) -> VariableElement | None:
        return next((e for e in self.tf.elements if isinstance(e, VariableElement) and e.id == v.id), None)

    def _trigger(self, name) -> Trigger | None:
        return next((e for e in _triggers(self.tf) if e.name == name), None)

    def _existing_variable(self, v, op: dict, path: str) -> None:
        """A variable op on a name the map already has: two parts of a map sharing one global by accident overwrite
        each other at run time, so refuse a different type and say who uses it otherwise."""
        wanted_type = op.get("type")
        wanted_array = bool(op["array_size"]) if "array_size" in op else None
        shape = f"{v.type}{' array' if v.is_array else ''}"
        users = sorted(set(self._users(v.name)) | set(script_users(self.tf, self.ct, f"udg_{v.name}")))
        if (wanted_type is not None and wanted_type != v.type) or (wanted_array is not None
                                                                   and wanted_array != bool(v.is_array)):
            raise ToolError("name_taken", f"{path}: variable {v.name!r} exists as {shape}"
                            + (f", used by {', '.join(users[:5])}" if users else ""),
                            hint="pick another name; to really change it, delete it first or rename it (new_name)")
        if "type" in op and op.get("existing_ok"):   # said out loud all the same: a clash is silent otherwise
            self.existing.append({"name": v.name, "type": shape, **({"used_by": users[:5]} if users else {})})
        if "type" in op and not op.get("existing_ok"):   # a declaration, not a change to the variable
            self.warnings.append(f"{path}: variable {v.name} already exists ({shape})"
                                 + (f", used by {', '.join(users[:5])}" if users else "")
                                 + '; if this op meant a new variable, pick another name ("existing_ok": true '
                                   "silences this for a generator that re-declares its own)")

    def _users(self, variable_name: str, skip=None) -> list[str]:
        return [t.name for t in _triggers(self.tf) if t is not skip
                and any(p.type == VARIABLE and p.value == variable_name for p in _all_params(t.ecas))]

    def _rename_references(self, old: str, new: str) -> None:
        for t in _triggers(self.tf):
            for p in _all_params(t.ecas):
                if p.type == VARIABLE and p.value == old:
                    p.value = new
        if any(old in (s or "") for s in [self.ct.header, *self.text.values()]):
            self.warnings.append(f"custom script text still mentions {old}; update it by hand")

    # element order and ids
    def _new_id(self, kind: int) -> int:
        i, prefix = COUNTER[kind], wtg.ID_PREFIX[kind]
        n, deleted = self.tf.counters[i]
        used = [e.id & 0xFFFFFF for e in [*self.tf.elements, *self.tf.variables] if (e.id >> 24) == prefix]
        low = max([n] + [u + 1 for u in used])
        self.tf.counters[i] = (low + 1, deleted)
        return (prefix << 24) | low

    def _remove(self, element, kind: int) -> None:
        self.tf.elements = [e for e in self.tf.elements if e is not element]
        n, deleted = self.tf.counters[COUNTER[kind]]
        self.tf.counters[COUNTER[kind]] = (n, deleted + [element.id & 0xFFFFFF])

    def _subtree(self, element_id: int) -> set[int]:
        ids = {element_id}
        for e in self.tf.elements:  # parents precede children
            if e.parent in ids:
                ids.add(e.id)
        return ids

    def _place(self, elements: list, parent_id: int) -> None:
        block = self._subtree(parent_id)
        at = max((i for i, e in enumerate(self.tf.elements) if e.id in block), default=len(self.tf.elements) - 1) + 1
        self.tf.elements[at:at] = elements

    def _move(self, element, parent_id: int, path: str) -> None:
        moving_ids = self._subtree(element.id)
        if parent_id in moving_ids:
            raise ToolError("bad_op", f"{path}: a category cannot move into itself", hint=_HINT)
        moving = [e for e in self.tf.elements if e.id in moving_ids]
        self.tf.elements = [e for e in self.tf.elements if e.id not in moving_ids]
        element.parent = parent_id
        self._place(moving, parent_id)

    def _reorder(self, element, op: dict, path: str) -> None:
        """Place a trigger at a position inside its category: index (0-based) or after a sibling (null: first)."""
        block = [e for e in self.tf.elements if e.parent == element.parent and e is not element]
        if "index" in op:
            at = op["index"]
            if not isinstance(at, int) or isinstance(at, bool) or not 0 <= at <= len(block):
                raise ToolError("bad_value", f"{path}: index must be 0..{len(block)}, a position in the category",
                                path=f"{path}.index")
        elif op["after"] is None:
            at = 0
        else:
            other = self._trigger(op["after"])
            if other is None or other.parent != element.parent or other is element:
                raise ToolError("bad_value", f"{path}: after must name another trigger of the same category (or null "
                                "for the first position)", path=f"{path}.after")
            at = block.index(other) + 1
        self.tf.elements.remove(element)
        if at < len(block):
            self.tf.elements.insert(self.tf.elements.index(block[at]), element)
        else:
            self._place([element], element.parent)

    # ops
    def op_category(self, op: dict, path: str) -> None:
        name = op.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ToolError("bad_op", f"{path}: name is required", hint=_HINT)
        exists = any(isinstance(e, Category) and e.kind == CATEGORY and e.name == name for e in self.tf.elements)
        parent_id = _root(self.tf).id
        if op.get("parent") is not None:
            parent_id = self._category(op["parent"], f"{path}.parent").id
        if exists:
            c = self._category(name, path)
            if "parent" in op and c.parent != parent_id:
                self._move(c, parent_id, path)
        else:
            c = Category(CATEGORY, self._new_id(CATEGORY), name, parent=parent_id)
            self._place([c], parent_id)
            self.created.append(name)
        if "comment" in op:
            c.is_comment = int(bool(op["comment"]))
        if "new_name" in op:
            new = op["new_name"]
            if not isinstance(new, str) or not new.strip():
                raise ToolError("bad_value", f"{path}: new_name must be a non-empty name", path=f"{path}.new_name")
            c.name = new

    def op_variable(self, op: dict, path: str) -> None:
        name = op.get("name")
        if not isinstance(name, str) or not NAME_RE.match(name):
            raise ToolError("bad_value", f"{path}: variable names start with a letter and use letters, digits and _",
                            path=f"{path}.name")
        v = self._variable(name)
        if v is None:
            if "type" not in op:
                raise ToolError("bad_op", f"{path}: type is required for a new variable", hint=_HINT)
            category = self._category(op["category"], f"{path}.category") if "category" in op else self._first_category(path)
            v = Variable(name, "", id=self._new_id(wtg.VARIABLE_ELEMENT), parent=category.id)
            self.tf.variables.append(v)
            self._place([VariableElement(v.id, name, category.id)], category.id)
            self.created.append(name)
        else:
            self._existing_variable(v, op, path)
            if "category" in op:
                category = self._category(op["category"], f"{path}.category")
                v.parent = category.id
                element = self._variable_element(v)
                if element is not None:
                    self._move(element, category.id, path)
        if "type" in op:
            t = self.td.types.get(op["type"]) if isinstance(op["type"], str) else None
            if t is None or not t.global_ok:
                alias = VARIABLE_ALIAS.get(op["type"] if isinstance(op["type"], str) else "")
                raise ToolError("bad_value", f"{path}: {op['type']!r} is not a variable type" + (
                    "" if t is None else " the World Editor offers as a global (only as a local in a script)"),
                    hint=alias or VARIABLE_TYPE_HINT, path=f"{path}.type")
            v.type = t.name
        if "array_size" in op:
            size = op["array_size"]
            if size is not None and (not isinstance(size, int) or isinstance(size, bool) or not 1 <= size <= 32768):
                raise ToolError("bad_value", f"{path}: array_size must be 1-32768 or null", path=f"{path}.array_size")
            v.is_array, v.array_size = (1, size) if size else (0, 1)
        if "initial" in op:
            text = "" if op["initial"] is None else literal_text(op["initial"])
            if text is None:
                raise ToolError("bad_value", f"{path}: initial must be a literal", path=f"{path}.initial")
            v.initial, v.initialized = text, int(text != "")
        if v.initialized:
            checker = Checker(self.td, {}, set())
            checker.literal(v.initial, v.type, f"{path}.initial")
            if checker.errors:
                raise ToolError("bad_value", checker.errors[0], path=f"{path}.initial")
        if "new_name" in op:
            new = op["new_name"]
            if not isinstance(new, str) or not NAME_RE.match(new):
                raise ToolError("bad_value", f"{path}: new_name is not a valid variable name", path=f"{path}.new_name")
            if self._variable(new) is not None:
                raise ToolError("name_taken", f"{path}: a variable named {new!r} already exists")
            self._rename_references(v.name, new)
            element = self._variable_element(v)
            if element is not None:
                element.name = new
            v.name = new

    def _check_trigger_name(self, name, current, path: str) -> None:
        if not isinstance(name, str) or not name.strip():
            raise ToolError("bad_value", f"{path}: trigger names must be non-empty text", path=path)
        if any(t is not current and script_name(t.name) == script_name(name) for t in _triggers(self.tf)):
            raise ToolError("name_taken", f"{path}: trigger {name!r} clashes with an existing trigger name",
                            hint="names that differ only in spaces or punctuation share one script name")

    def op_trigger(self, op: dict, path: str) -> None:
        name = op.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ToolError("bad_op", f"{path}: name is required", hint=_HINT)
        sections = [key for key, _ in SECTIONS if key in op]
        if "script" in op and sections:
            raise ToolError("bad_op", f"{path}: give either script or events/conditions/actions", hint=_HINT)
        t = self._trigger(name)
        if t is None:
            self._check_trigger_name(name, None, path)
            category = self._category(op["category"], f"{path}.category") if "category" in op else self._first_category(path)
            t = Trigger(TRIGGER, name, id=self._new_id(TRIGGER), parent=category.id)
            self._place([t], category.id)
            self.text[t.id] = None
            self.created.append(name)
        elif "category" in op:
            # a replacement keeps its place in the category (the editor does too): the script emits trigger
            # functions in tree order, so moving one breaks calls from the triggers that followed it
            target = self._category(op["category"], f"{path}.category").id
            if target != t.parent:
                self._move(t, target, path)
        if "after" in op or "index" in op:
            self._reorder(t, op, path)
        if "description" in op:
            if not isinstance(op["description"], str):
                raise ToolError("bad_value", f"{path}: description must be text", path=f"{path}.description")
            t.description = op["description"]
        for key, attr, invert in (("enabled", "enabled", False), ("initially_on", "initially_off", True),
                                  ("run_on_init", "run_on_init", False)):
            if key in op:
                if not isinstance(op[key], bool):
                    raise ToolError("bad_value", f"{path}: {key} must be true or false", path=f"{path}.{key}")
                setattr(t, attr, int(op[key] != invert))
        if "script" in op:
            if not isinstance(op["script"], str):
                raise ToolError("bad_value", f"{path}: script must be text", path=f"{path}.script")
            text, added, above = wrap_script(name, op["script"], self.lua)
            if added:
                self.warnings.append(f"{name}: {added}")
            other = [m for m in re.findall(r"^\s*function\s+InitTrig_(\w+)", text, re.M) if m != script_name(name)]
            if other:
                self.warnings.append(f"{name}: the script also defines InitTrig_{other[0]}, which the editor never "
                                     f"calls (it calls InitTrig_{script_name(name)})")
            t.custom_text, t.ecas, self.text[t.id] = 1, [], _editor_lines(text)
            self.touched_scripts.add(t.id)
            self.scripts[name] = (text, above)
        elif sections:
            variables = {v.name: v for v in self.tf.variables}
            current = {key: ([] if t.custom_text else [e for e in t.ecas if e.kind == kind]) for key, kind in SECTIONS}
            for key, kind in SECTIONS:
                if key in op:
                    current[key] = ecas_from_json(op[key], kind, self.td, variables, f"{path}.{key}")
            checker = Checker(self.td, variables, {script_name(x.name) for x in _triggers(self.tf)})
            for key, _ in SECTIONS:
                checker.ecas(current[key], f"{path}.{key}")
            if checker.errors:
                raise ToolError("invalid_trigger", f"{path}: {len(checker.errors)} problem(s), first: {checker.errors[0]}",
                                hint="data_get kind=trigger_function shows argument types", errors=checker.errors[:20])
            self.warnings += checker.warnings
            t.ecas = current["events"] + current["conditions"] + current["actions"]
            t.custom_text, self.text[t.id] = 0, None
        if op.get("run_on_init") and not t.custom_text:
            raise ToolError("bad_value", f"{path}: run_on_init applies to custom text triggers only; the World Editor "
                            "ignores it on GUI triggers", path=f"{path}.run_on_init",
                            hint='give the trigger the event {"fn": "MapInitializationEvent"}')
        if "new_name" in op:
            self._check_trigger_name(op["new_name"], t, f"{path}.new_name")
            self._rename_references("gg_trg_" + script_name(t.name), "gg_trg_" + script_name(op["new_name"]))
            t.name = op["new_name"]

    def op_delete(self, op: dict, path: str) -> None:
        what, name = op.get("what"), op.get("name")
        if what == "variable":
            v = self._variable(name)
            if v is None:
                raise ToolError("not_found", f"{path}: no variable named {name!r}", hint="triggers_tree lists variables")
            users = self._users(v.name)
            if users:
                raise ToolError("in_use", f"{path}: variable {name!r} is used by {len(users)} trigger(s)",
                                hint="change those triggers first", triggers=users[:20])
            self.tf.variables = [x for x in self.tf.variables if x is not v]
            element = self._variable_element(v)
            if element is not None:
                self._remove(element, wtg.VARIABLE_ELEMENT)
        elif what == "trigger":
            t = self._trigger(name)
            if t is None:
                raise ToolError("not_found", f"{path}: no trigger named {name!r}", hint="triggers_tree lists triggers")
            users = self._users("gg_trg_" + script_name(t.name), skip=t)
            if users:
                raise ToolError("in_use", f"{path}: trigger {name!r} is used by {len(users)} trigger(s)",
                                hint="change those triggers first", triggers=users[:20])
            self._remove(t, TRIGGER)
            self.text.pop(t.id, None)
            if not _triggers(self.tf):
                self.warnings.append("no trigger left: the World Editor then writes war3map.j without its Triggers "
                                     "section; these tools put it back, but a map without gameplay can keep one "
                                     "placeholder script trigger (a comment) to stay editor-shaped")
        elif what == "category":
            c = self._category(name, path)
            children = [e for e in self.tf.elements if e.parent == c.id]
            if children:
                raise ToolError("not_empty", f"{path}: category {name!r} still holds {len(children)} item(s)",
                                hint="move or delete them first")
            self._remove(c, CATEGORY)
        else:
            raise ToolError("bad_op", f'{path}: what must be "trigger", "category" or "variable"', hint=_HINT)

    def op_header(self, op: dict, path: str) -> None:
        for key in ("script", "comment"):
            if key in op and not isinstance(op[key], str):
                raise ToolError("bad_value", f"{path}: {key} must be text", path=f"{path}.{key}")
        if "script" in op:
            self.ct.header = _editor_lines(op["script"]) if op["script"] else None
        if "comment" in op:
            self.ct.comment = op["comment"]

    def op_script_replace(self, op: dict, path: str) -> None:
        """Replace one exact, unique piece of a script trigger's text or of the map header."""
        old, new, function = op.get("old"), op.get("new"), op.get("function")
        if function is not None and old is not None:
            raise ToolError("bad_op", f"{path}: give old or function, not both", hint=_HINT)
        if (function is None and (not isinstance(old, str) or not old)) or not isinstance(new, str):
            raise ToolError("bad_op", f"{path}: old (non-empty text) or function (a name), and new (text) are "
                            "required", hint=_HINT)
        t = None
        if op.get("header"):
            if "name" in op:
                raise ToolError("bad_op", f"{path}: give name or header, not both", hint=_HINT)
            where, current = "the map header", self.ct.header or ""
        else:
            t = self._trigger(op.get("name"))
            if t is None:
                raise ToolError("not_found", f"{path}: no trigger named {op.get('name')!r}",
                                hint='triggers_tree lists triggers; "header": true edits the map header')
            if not t.custom_text:
                raise ToolError("bad_op", f"{path}: {t.name!r} is a GUI trigger; script_replace edits script text",
                                hint="send its events, conditions and actions with a trigger op")
            where, current = f"trigger {t.name!r}", self.text.get(t.id) or ""
        if function is not None:   # the whole function, found by name: no old text to quote
            current = current.replace("\r\n", "\n")
            found = function_span(current, function)
            if found is None:
                raise ToolError("not_found", f"{path}: no function {function!r} in {where}",
                                hint="trigger_get outline=true lists the functions")
            old = current[found[0]:found[1]]
        current, old, new = (x.replace("\r\n", "\n") for x in (current, old, new))
        count = current.count(old)
        if count != 1:
            raise ToolError("bad_value", f"{path}: old occurs {count} times in {where}; it must occur exactly once",
                            path=f"{path}.old", hint="include more of the surrounding text (trigger_get shows the script)"
                            if count else "trigger_get shows the script as stored")
        text = current.replace(old, new, 1)
        if t is None:
            self.ct.header = _editor_lines(text) if text else None
        else:
            self.text[t.id] = _editor_lines(text)
            self.scripts[t.name] = (text, 0)

    def finish(self) -> dict:
        self.ct.texts = [self.text.get(t.id) for t in _triggers(self.tf)]
        if not self.lua:   # an unknown escape passes the write and fails the next script build
            from ..script.lint import bad_escapes

            for t in _triggers(self.tf):
                text = self.text.get(t.id)
                found = bad_escapes(text.replace("\r\n", "\n")) if text and t.id in self.touched_scripts else []
                if found:
                    self.warnings.append(f"trigger {t.name}: line {found[0][0]} has the string escape {found[0][1]}, "
                                         "which JASS does not know (a path needs doubled backslashes); the script "
                                         "will not compile")
        data, text = wtg.serialize(self.tf), wct.serialize(self.ct)
        if data != self.before[0]:
            self.project.write("war3map.wtg", data)
        if text != self.before[1]:
            self.project.write("war3map.wct", text)
        changed = (data, text) != self.before
        if changed:
            self.warnings.append(SCRIPT_WARNING)
        out = {"changed": changed, "created": self.created, "warnings": self.warnings}
        if self.existing:
            out["existing"] = self.existing
            out["existing_note"] = ("these variables were there already and were left as they are (existing_ok): a "
                                    "name meant to be new here is shared with whatever uses it")
        return out


def _validate(project, catalog, scripts: dict) -> dict:
    """Build the map script and check it; each error also carries its line inside the script the caller sent
    (scripts: trigger name -> (stored script, lines the InitTrig wrapper added above it))."""
    from . import script as script_ops   # ops.script imports this module

    script_ops.script_build(project, catalog)
    checked = script_ops.script_validate(project, catalog)
    built = project.read(checked["file"]).decode("utf-8", "surrogateescape").replace("\r\n", "\n")
    for error in checked["errors"]:
        text, above = scripts.get(error.get("trigger") or "", (None, 0))
        if error.get("line") and text:
            at = built.find(text.replace("\r\n", "\n"))
            if at >= 0:
                line = error["line"] - built[:at].count("\n") - above   # 1 = the first line the caller sent
                if 0 < line <= text.count("\n") + 1 - above:
                    error["script_line"] = line
    return checked


def read_text_file(name, path: str) -> str:
    """A caller's local file (scripts and ops too long to send inline)."""
    try:
        return Path(name).read_text("utf-8-sig")
    except (OSError, TypeError, ValueError) as e:
        raise ToolError("bad_value", f"{path}: cannot read {name!r}: {e}", path=path) from e


def triggers_edit(project, catalog, ops: list, validate: bool = False) -> dict:
    edit = _Edit(project, catalog)
    for i, op in enumerate(ops):
        path = f"ops[{i}]"
        try:
            action = op.get("op") if isinstance(op, dict) else None
            if action in ("trigger", "header") and "script_file" in op:
                if "script" in op:
                    raise ToolError("bad_op", f"{path}: give script or script_file", hint=_HINT)
                op = {**{k: v for k, v in op.items() if k != "script_file"}, "script": read_text_file(
                    op["script_file"], f"{path}.script_file")}
            if action not in ALLOWED:
                raise ToolError("bad_op", f"{path}: unknown op {action!r}", hint=_HINT)
            extra = set(op) - {"op"} - ALLOWED[action]
            if extra:
                raise ToolError("bad_op", f"{path}: unknown keys {sorted(extra)}", hint=_HINT)
            getattr(edit, f"op_{action}")(op, path)
        except ToolError as e:
            e.details.setdefault("op_index", i)
            raise
    result = edit.finish()
    if validate:
        result["validation"] = _validate(project, catalog, edit.scripts)
        result["warnings"] = [w for w in result["warnings"] if w != SCRIPT_WARNING]   # it was just regenerated
    return result
