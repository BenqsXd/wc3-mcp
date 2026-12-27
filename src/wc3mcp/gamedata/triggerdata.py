"""UI/TriggerData.txt: GUI trigger categories, variable types, preset values and function signatures."""
from dataclasses import dataclass
from pathlib import Path

from .profile import split_list

EVENT, CONDITION, ACTION, CALL = 0, 1, 2, 3
KIND_NAMES = ("event", "condition", "action", "call")
_SECTIONS = {"TriggerEvents": EVENT, "TriggerConditions": CONDITION, "TriggerActions": ACTION, "TriggerCalls": CALL}


@dataclass(frozen=True)
class TriggerType:
    name: str
    global_ok: bool     # usable as a global variable type
    comparable: bool
    display: str
    base: str           # underlying type (unitcode -> integer); the name itself when it has none


@dataclass(frozen=True)
class Preset:
    name: str
    type: str
    code: str
    display: str


@dataclass(frozen=True)
class Function:
    kind: int
    name: str
    args: tuple[str, ...]
    returns: str | None = None      # calls only
    display: str = ""
    layout: tuple[str, ...] = ()    # editor text pieces; "~Name" pieces are parameters
    defaults: tuple[str, ...] = ()
    category: str = ""
    script_name: str | None = None


def _text(value: str) -> str:
    return value.strip().strip('"')


class TriggerData:
    def __init__(self):
        self.categories: dict[str, tuple[str, bool]] = {}   # code -> (display name, shown before function text)
        self.types: dict[str, TriggerType] = {}
        self.type_defaults: dict[str, str] = {}              # variable type -> script text of its default value
        self.presets: dict[str, Preset] = {}
        self.functions: tuple[dict[str, Function], ...] = ({}, {}, {}, {})

    @classmethod
    def parse(cls, data: bytes, westring=lambda s: s) -> "TriggerData":
        rows: dict[str, dict[str, str]] = {}
        section = None
        for line in data.decode("utf-8-sig", "replace").splitlines():
            s = line.strip()
            if not s or s.startswith("//"):
                continue
            if s.startswith("[") and "]" in s:
                section = rows.setdefault(s[1:s.index("]")], {})
            elif section is not None and "=" in s:
                key, value = s.split("=", 1)
                section[key.strip()] = value.strip()
        td = cls()
        for code, value in rows.get("TriggerCategories", {}).items():
            v = split_list(value) + ["", "", ""]
            td.categories[code] = (westring(v[0]), v[2].strip() != "1")
        for name, value in rows.get("TriggerTypes", {}).items():
            v = split_list(value) + [""] * 7
            td.types[name] = TriggerType(name, v[1] == "1", v[2] == "1", westring(v[3]), v[4] or name)
        for name, value in rows.get("TriggerTypeDefaults", {}).items():
            td.type_defaults[name] = split_list(value)[0].strip()
        for name, value in rows.get("TriggerParams", {}).items():
            v = split_list(value) + [""] * 4
            td.presets[name] = Preset(name, v[1], v[2], westring(_text(v[3])))
        for section_name, kind in _SECTIONS.items():
            entries = rows.get(section_name, {})
            for name, value in entries.items():
                if name.startswith("_"):
                    continue
                v = [x.strip() for x in split_list(value)]
                layout, defaults = entries.get(f"_{name}_Parameters"), entries.get(f"_{name}_Defaults")
                td.functions[kind][name] = Function(
                    kind, name, tuple(a for a in v[3 if kind == CALL else 1:] if a and a != "nothing"),
                    v[2] if kind == CALL and len(v) > 2 else None,
                    _text(entries.get(f"_{name}_DisplayName", name)),
                    tuple(split_list(layout)) if layout else (),
                    tuple(split_list(defaults)) if defaults else (),
                    entries.get(f"_{name}_Category") or entries.get(f"_{name}_CATEGORY", ""),
                    entries.get(f"_{name}_ScriptName"))
        return td

    def function(self, kind: int, name: str) -> Function | None:
        return self.functions[kind].get(name) if 0 <= kind < 4 else None

    def arg_count(self, kind: int, name: str) -> int | None:
        fn = self.function(kind, name)
        return None if fn is None else len(fn.args)

    def base(self, type_name: str) -> str:
        t = self.types.get(type_name)
        return t.base if t else type_name

    def compatible(self, expected: str, actual: str) -> bool:
        """Whether a value of type `actual` fits a parameter of type `expected`. These rules accept every enabled GUI
        function call in the 556 local Blizzard and ladder maps."""
        if actual == expected or expected == "AnyGlobal" or self.base(actual) == self.base(expected):
            return True
        if expected == "boolcall":
            return actual == "boolexpr"
        if expected.startswith("VarAsString_"):
            return actual == expected[len("VarAsString_"):].lower()
        if expected == "handle":
            return self.base(actual) not in ("integer", "real", "boolean", "string", "code")
        return expected == "musicfile" and actual == "sound"

    # ---- YDWE --------------------------------------------------------------------------------------------------
    def load_ydwe(self, directory) -> int:
        """Add YDWE's GUI functions (event/condition/action/call .txt INI files, at YDWE's install layout) as
        fallbacks for maps built with the YDWE World Editor (1.27 / TFT classic).  Stock TriggerData always wins.
        Returns the number of functions added."""
        added = 0
        for kind, filename in YDWE_FILES:
            path = Path(directory) / filename
            if not path.is_file():
                continue
            for name, props, args in _parse_ydwe_ini(path.read_text(encoding="utf-8-sig", errors="replace")):
                if not name or name in self.functions[kind]:
                    continue
                arg_types = tuple(a.get("type", "").strip() for a in args)
                arg_types = tuple(t for t in arg_types if t and t != "nothing")
                types = [arg_types]
                if kind == CALL:
                    returns = props.get("returns", "").strip() or None
                    if returns:
                        types.append((returns,))
                for group in types:
                    for t in group:
                        if t not in self.types:
                            self.types[t] = TriggerType(t, False, False, t, t)
                display = props.get("title", "").strip().strip('"')
                layout = tuple(split_list(props.get("description", ""))) if props.get("description") else ()
                defaults = tuple(a.get("default", "").strip().strip('"') for a in args if a.get("type") != "nothing")
                self.functions[kind][name] = Function(
                    kind, name, arg_types,
                    props.get("returns", "").strip() or None if kind == CALL else None,
                    display, layout, defaults, props.get("category", ""), name)
                added += 1
        return added


YDWE_FILES = ((EVENT, "event.txt"), (CONDITION, "condition.txt"), (ACTION, "action.txt"), (CALL, "call.txt"))


def _parse_ydwe_ini(text: str):
    """YDWE's TriggerData files: `[FunctionName]` sections with key = value properties and `[[.args]]` blocks
    (each holding that parameter's type/default/min/...).  Yields (name, props, args)."""
    name = None
    props: dict[str, str] = {}
    args: list[dict[str, str]] = []
    current_arg: dict[str, str] | None = None
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("//") or s.startswith(";"):
            continue
        if s.startswith("[["):
            if name is not None:
                current_arg = {}
                args.append(current_arg)
            continue
        if s.startswith("[") and "]" in s:
            if name is not None:
                yield name, props, args
            name = s[1:s.rindex("]")].strip().strip('"')
            props, args, current_arg = {}, [], None
            continue
        if name is not None and "=" in s:
            key, value = s.split("=", 1)
            (current_arg if current_arg is not None else props)[key.strip()] = value.strip()
    if name is not None:
        yield name, props, args
