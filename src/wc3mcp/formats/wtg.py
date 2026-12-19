"""Trigger structure: war3map.wtg. Two layouts exist:

* 1.31+ editor: marker 0x80000004 then version 7 (modern format, with ids/counters and UTF-8 text);
* 1.27 / TFT editor (and YDWE): version 7 right after the magic (classic format, no ids, strings in the ANSI code
  page — GBK on Chinese systems — or UTF-8 when the editor wrote it so).  serialize() writes back whichever
  layout and text encoding were parsed.

Parameter lists have no stored length, so parsing needs each GUI function's parameter count from TriggerData."""
from collections.abc import Callable
from dataclasses import dataclass, field

from .binary import FormatError, Reader, Writer

MAGIC = b"WTG!"
FORMAT_MARKER = 0x80000004
PRESET, VARIABLE, FUNCTION, STRING, INVALID = 0, 1, 2, 3, -1
ROOT, LIBRARY, CATEGORY, TRIGGER, COMMENT, SCRIPT, VARIABLE_ELEMENT = 1, 2, 4, 8, 16, 32, 64
ID_PREFIX = {CATEGORY: 2, TRIGGER: 3, COMMENT: 4, VARIABLE_ELEMENT: 6}   # high byte of element ids

ArgCount = Callable[[int, str], "int | None"]


@dataclass
class Call:
    kind: int                                   # 0 event, 1 condition, 2 action, 3 call
    name: str
    params: list["Param"] | None = field(default_factory=list)   # None: the file stores no parameter list
    unknown: int = 0
    enabled: int = 1                            # classic layout only (call argument's enable flag)
    children: list["ECA"] = field(default_factory=list)          # classic layout only


@dataclass
class Param:
    type: int                                   # PRESET, VARIABLE, FUNCTION, STRING or INVALID
    value: str
    call: Call | None = None
    index: "Param | None" = None                # array index of a variable


@dataclass
class ECA:
    kind: int                                   # 0 event, 1 condition, 2 action
    name: str
    enabled: int = 1
    params: list[Param] = field(default_factory=list)
    children: list["ECA"] = field(default_factory=list)
    group: int = 0                              # block inside the parent (children only)


@dataclass
class Variable:
    name: str
    type: str
    unknown: int = 1
    is_array: int = 0
    array_size: int = 1
    initialized: int = 0
    initial: str = ""
    id: int = 0
    parent: int = 0


@dataclass
class Category:
    kind: int                                   # ROOT, LIBRARY or CATEGORY
    id: int
    name: str
    is_comment: int = 0
    expanded: int = 0
    parent: int = -1


@dataclass
class Trigger:
    kind: int                                   # TRIGGER, COMMENT or SCRIPT
    name: str
    description: str = ""
    is_comment: int = 0
    id: int = 0
    enabled: int = 1
    custom_text: int = 0
    initially_off: int = 0
    run_on_init: int = 0
    parent: int = 0
    ecas: list[ECA] = field(default_factory=list)


@dataclass
class VariableElement:
    id: int
    name: str
    parent: int = 0


@dataclass
class TriggerFile:
    version: int = 7
    counters: list[tuple[int, list[int]]] = field(default_factory=lambda: [(0, []) for _ in range(8)])
    definition_version: int = 2
    variables: list[Variable] = field(default_factory=list)
    elements: list = field(default_factory=list)   # Category | Trigger | VariableElement, parents first
    trailing: bytes = b""
    legacy: bool = False                           # classic (pre-1.31 / YDWE) layout
    codec: str = "utf-8"                           # classic layout string encoding ("utf-8" or "gbk")


def _count(count: ArgCount, kind: int, name: str) -> int:
    n = count(kind, name)
    if n is None:
        raise FormatError(f"unknown GUI function {name!r} (kind {kind}); the map may use a custom TriggerData")
    return n


def _param(r: Reader, count: ArgCount) -> Param:
    p = Param(r.i32(), r.cstr())
    if r.u32():
        call = Call(r.i32(), r.cstr())
        call.params = [_param(r, count) for _ in range(_count(count, call.kind, call.name))] if r.u32() else None
        call.unknown = r.u32()
        p.call = call
    if r.u32():
        p.index = _param(r, count)
    return p


def _eca(r: Reader, count: ArgCount, child: bool) -> ECA:
    e = ECA(r.i32(), "")
    if child:
        e.group = r.i32()
    e.name = r.cstr()
    e.enabled = r.u32()
    e.params = [_param(r, count) for _ in range(_count(count, e.kind, e.name))]
    e.children = [_eca(r, count, True) for _ in range(r.count(item_size=17))]
    return e


def parse(data: bytes, count: ArgCount) -> TriggerFile:
    r = Reader(data)
    if r.raw(4) != MAGIC:
        raise FormatError("not a trigger file (no WTG! header)")
    marker = r.u32()
    if marker == 7:
        return _parse_legacy(r, count)
    if marker != FORMAT_MARKER:
        raise FormatError(f"trigger format {marker:#x} is not supported (maps saved by editor 1.31+ only)")
    tf = TriggerFile(r.i32())
    if tf.version != 7:
        raise FormatError(f"trigger version {tf.version} is not supported")
    tf.counters = []
    for _ in range(8):
        n = r.i32()
        tf.counters.append((n, [r.i32() for _ in range(r.count(item_size=4))]))
    tf.definition_version = r.i32()
    for _ in range(r.count(item_size=27)):
        tf.variables.append(Variable(r.cstr(), r.cstr(), r.u32(), r.u32(), r.u32(), r.u32(), r.cstr(), r.i32(),
                                     r.i32()))
    for _ in range(r.count(item_size=13)):
        kind = r.u32()
        if kind in (ROOT, LIBRARY, CATEGORY):
            tf.elements.append(Category(kind, r.i32(), r.cstr(), r.u32(), r.u32(), r.i32()))
        elif kind in (TRIGGER, COMMENT, SCRIPT):
            t = Trigger(kind, r.cstr(), r.cstr(), r.u32(), r.i32(), r.u32(), r.u32(), r.u32(), r.u32(), r.i32())
            t.ecas = [_eca(r, count, False) for _ in range(r.count(item_size=13))]
            tf.elements.append(t)
        elif kind == VARIABLE_ELEMENT:
            tf.elements.append(VariableElement(r.i32(), r.cstr(), r.i32()))
        else:
            raise FormatError(f"unknown trigger element type {kind} at offset {r.pos - 4}")
    tf.trailing = r.rest()
    return tf


# ---- classic (pre-1.31 / YDWE) layout: WTG! + i32 7 -------------------------------------------------------------
LEGACY_ROOT_ID = -1


def _legacy_str(r: Reader) -> str:
    """NUL-terminated string of a classic map; decode with the codec the file turned out to use."""
    end = r.data.find(b"\0", r.pos)
    if end < 0:
        raise FormatError(f"unterminated string at offset {r.pos}")
    raw = r.data[r.pos:end]
    r.pos = end + 1
    if getattr(r, "force_gbk", False):
        return raw.decode("gbk", "surrogateescape")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        r.saw_ansi = True
        return raw.decode("gbk", "surrogateescape")


def _legacy_out(s: str, codec: str = "gbk") -> bytes:
    try:
        return s.encode(codec, "surrogateescape")
    except UnicodeEncodeError as e:
        raise FormatError(f"text {s!r} cannot be stored in a classic ({codec}) trigger file: {e}") from e


def _legacy_param(r: Reader, count: ArgCount) -> Param:
    p = Param(r.i32(), _legacy_str(r))
    if r.i32():
        call = Call(r.i32(), _legacy_str(r))
        call.enabled = r.i32()
        call.params = [_legacy_param(r, count) for _ in range(_count(count, call.kind, call.name))]
        call.unknown = 0
        call.children = [_legacy_eca(r, count, True) for _ in range(r.i32())]
        p.call = call
    if r.i32():
        p.index = _legacy_param(r, count)
    return p


def _legacy_eca(r: Reader, count: ArgCount, child: bool) -> ECA:
    e = ECA(r.i32(), "")
    if child:
        e.group = r.i32()
    e.name = _legacy_str(r)
    e.enabled = r.i32()
    e.params = [_legacy_param(r, count) for _ in range(_count(count, e.kind, e.name))]
    e.children = [_legacy_eca(r, count, True) for _ in range(r.i32())]
    return e


def _parse_legacy(r: Reader, count: ArgCount) -> TriggerFile:
    start = r.pos
    tf = _parse_legacy_body(r, count)
    if getattr(r, "saw_ansi", False):   # some string was not UTF-8: the whole file is GBK, re-read it as such
        r2 = Reader(r.data)
        r2.pos = start
        r2.force_gbk = True
        tf = _parse_legacy_body(r2, count)
        tf.codec = "gbk"
    return tf


def _parse_legacy_body(r: Reader, count: ArgCount) -> TriggerFile:
    tf = TriggerFile(7, legacy=True)
    cats = []
    for _ in range(r.count(item_size=8)):
        cats.append((r.i32(), _legacy_str(r), r.i32()))
    # the synthetic root gets -1 so a classic category may keep its own id (often 0)
    tf.elements.append(Category(ROOT, LEGACY_ROOT_ID, "", parent=-1))
    known = {cid for cid, _, _ in cats}
    for cid, cname, comment in cats:
        tf.elements.append(Category(CATEGORY, cid, cname, is_comment=comment, expanded=1,
                                    parent=LEGACY_ROOT_ID))
    if r.i32() != 2:
        raise FormatError("classic trigger file: unexpected variable header")
    for _ in range(r.count(item_size=10)):
        name, vtype, unknown = _legacy_str(r), _legacy_str(r), r.i32()
        if unknown != 1:
            raise FormatError(f"classic trigger file: unexpected variable field {unknown}")
        v = Variable(name, vtype, 1, r.i32(), r.i32(), r.i32(), _legacy_str(r), parent=LEGACY_ROOT_ID)
        v.id = (VARIABLE_ELEMENT << 24) | (len(tf.variables) + 1)
        tf.variables.append(v)
        tf.elements.append(VariableElement(v.id, v.name, LEGACY_ROOT_ID))
    for i in range(r.count(item_size=8)):
        name, desc = _legacy_str(r), _legacy_str(r)
        typ, enabled, wct, close, run, cat = (r.i32() for _ in range(6))
        t = Trigger(TRIGGER, name, desc, typ, ((COMMENT if typ == 1 else TRIGGER) << 24) | (i + 1),
                    enabled, wct, close, run, cat if cat in known else LEGACY_ROOT_ID)
        t.ecas = [_legacy_eca(r, count, False) for _ in range(r.i32())]
        tf.elements.append(t)
    tf.trailing = r.rest()
    return tf


def _write_param(w: Writer, p: Param) -> None:
    w.i32(p.type)
    w.cstr(p.value)
    w.u32(p.call is not None)
    if p.call is not None:
        w.i32(p.call.kind)
        w.cstr(p.call.name)
        w.u32(p.call.params is not None)
        for sub in p.call.params or []:
            _write_param(w, sub)
        w.u32(p.call.unknown)
    w.u32(p.index is not None)
    if p.index is not None:
        _write_param(w, p.index)


def _write_eca(w: Writer, e: ECA, child: bool) -> None:
    w.i32(e.kind)
    if child:
        w.i32(e.group)
    w.cstr(e.name)
    w.u32(e.enabled)
    for p in e.params:
        _write_param(w, p)
    w.i32(len(e.children))
    for c in e.children:
        _write_eca(w, c, True)


def _legacy_write_str(w: Writer, s: str, codec: str) -> None:
    w.raw(_legacy_out(s, codec))
    w.raw(b"\0")


def _legacy_write_param(w: Writer, p: Param, codec: str) -> None:
    w.i32(p.type)
    _legacy_write_str(w, p.value, codec)
    w.i32(1 if p.call is not None else 0)
    if p.call is not None:
        c = p.call
        w.i32(c.kind)
        _legacy_write_str(w, c.name, codec)
        w.i32(c.enabled)
        for sub in c.params or []:
            _legacy_write_param(w, sub, codec)
        w.i32(len(c.children))
        for ch in c.children:
            _legacy_write_eca(w, ch, True, codec)
    w.i32(1 if p.index is not None else 0)
    if p.index is not None:
        _legacy_write_param(w, p.index, codec)


def _legacy_write_eca(w: Writer, e: ECA, child: bool, codec: str) -> None:
    w.i32(e.kind)
    if child:
        w.i32(e.group)
    _legacy_write_str(w, e.name, codec)
    w.i32(e.enabled)
    for p in e.params:
        _legacy_write_param(w, p, codec)
    w.i32(len(e.children))
    for c in e.children:
        _legacy_write_eca(w, c, True, codec)


def _serialize_legacy(tf: TriggerFile) -> bytes:
    """Classic layout: categories (flat, ids 0..n-1), variables, triggers; ANSI strings."""
    w = Writer()
    codec = tf.codec
    w.raw(MAGIC)
    w.i32(7)
    cats = [e for e in tf.elements if isinstance(e, Category) and e.kind != ROOT]
    ids = [c.id for c in cats]
    if sorted(ids) == list(range(len(cats))):
        number = {id(c): c.id for c in cats}
    else:   # new categories carry editor-style big ids (or the tree order changed): renumber in element order
        number = {id(c): i for i, c in enumerate(cats)}
    by_id = {}
    for c in cats:
        by_id.setdefault(c.id, number[id(c)])
    w.i32(len(cats))
    for c in cats:
        w.i32(number[id(c)])
        _legacy_write_str(w, c.name, codec)
        w.i32(c.is_comment)
    w.i32(2)
    w.i32(len(tf.variables))
    for v in tf.variables:
        _legacy_write_str(w, v.name, codec)
        _legacy_write_str(w, v.type, codec)
        w.i32(1)
        w.i32(v.is_array)
        w.i32(v.array_size)
        w.i32(v.initialized)
        _legacy_write_str(w, v.initial, codec)
    trigs = [e for e in tf.elements if isinstance(e, Trigger)]
    w.i32(len(trigs))
    for t in trigs:
        _legacy_write_str(w, t.name, codec)
        _legacy_write_str(w, t.description, codec)
        w.i32(1 if t.is_comment else 0)
        w.i32(t.enabled)
        w.i32(t.custom_text)
        w.i32(t.initially_off)
        w.i32(t.run_on_init)
        w.i32(by_id.get(t.parent, LEGACY_ROOT_ID))
        w.i32(len(t.ecas))
        for x in t.ecas:
            _legacy_write_eca(w, x, False, codec)
    w.raw(tf.trailing)
    return w.getvalue()


def serialize(tf: TriggerFile) -> bytes:
    if tf.legacy:
        return _serialize_legacy(tf)
    w = Writer()
    w.raw(MAGIC)
    w.u32(FORMAT_MARKER)
    w.i32(tf.version)
    for n, deleted in tf.counters:
        w.i32(n)
        w.i32(len(deleted))
        for d in deleted:
            w.i32(d)
    w.i32(tf.definition_version)
    w.i32(len(tf.variables))
    for v in tf.variables:
        w.cstr(v.name)
        w.cstr(v.type)
        for x in (v.unknown, v.is_array, v.array_size, v.initialized):
            w.u32(x)
        w.cstr(v.initial)
        w.i32(v.id)
        w.i32(v.parent)
    w.i32(len(tf.elements))
    for e in tf.elements:
        if isinstance(e, Category):
            w.u32(e.kind)
            w.i32(e.id)
            w.cstr(e.name)
            w.u32(e.is_comment)
            w.u32(e.expanded)
            w.i32(e.parent)
        elif isinstance(e, Trigger):
            w.u32(e.kind)
            w.cstr(e.name)
            w.cstr(e.description)
            w.u32(e.is_comment)
            w.i32(e.id)
            for x in (e.enabled, e.custom_text, e.initially_off, e.run_on_init):
                w.u32(x)
            w.i32(e.parent)
            w.i32(len(e.ecas))
            for x in e.ecas:
                _write_eca(w, x, False)
        else:
            w.u32(VARIABLE_ELEMENT)
            w.i32(e.id)
            w.cstr(e.name)
            w.i32(e.parent)
    w.raw(tf.trailing)
    return w.getvalue()
