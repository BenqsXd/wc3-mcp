"""Classic (pre-Reforged) Warcraft III installs: the game data lives in MPQ archives, not in CASC.

1.26/1.27 installs ship War3.mpq, War3x.mpq, War3xlocal.mpq and War3Patch.mpq (layered in that order, later
archives overriding earlier ones); some setups add a patch.mpq on top.  They have no .build.info, so the
CASC reader cannot open them.  This module presents the same small Storage surface the Catalog uses
(norm/names/list/read/is_local/layers/resolve), with paths shaped like "War3.w3mod:Units/UnitData.slk"
so the existing layer grouping keeps working.

Reads go through StormLib when a StormLib.dll is available (handles every MPQ compression the shipped
archives use, including PKWARE implode).  Without it the pure-Python reader still serves uncompressed,
zlib and bzip2 entries, which is enough for most game data files.
"""
from __future__ import annotations  # Storage.list() would shadow builtin list in later annotations

import ctypes
import fnmatch
import os
import threading
from pathlib import Path

from .reader import Archive, MpqError

LAYER = "War3.w3mod:"
# low to high priority: later archives override earlier ones
ARCHIVE_NAMES = ("war3.mpq", "War3x.mpq", "War3xlocal.mpq", "War3Patch.mpq", "patch.mpq")

MPQ_OPEN_READ_ONLY = 0x00000100
SFILE_OPEN_FROM_MPQ = 0


def _archive_files(root) -> list[Path]:
    """Existing classic archives in load order (low to high priority)."""
    root = Path(root)
    by_lower = {p.name.lower(): p for p in root.glob("*.mpq")} if root.is_dir() else {}
    return [by_lower[n.lower()] for n in ARCHIVE_NAMES if n.lower() in by_lower]


def is_classic_install(root) -> bool:
    """A pre-Reforged install: no .build.info and at least one of the classic game archives."""
    return not (Path(root) / ".build.info").is_file() and bool(_archive_files(root))


def find_stormlib(root=None) -> str | None:
    """Where StormLib.dll may live. WC3MCP_STORMLIB_DLL or STORMLIB_DLL override; then the install folder."""
    for env in ("WC3MCP_STORMLIB_DLL", "STORMLIB_DLL"):
        p = os.environ.get(env)
        if p and os.path.isfile(p):
            return p
    candidates = []
    if root is not None:
        r = Path(root)
        candidates += [r / "StormLib.dll", r / "bin" / "StormLib.dll"]
    here = Path(__file__).resolve().parent
    candidates += [here / "StormLib.dll", here.parent / "StormLib.dll", here.parent.parent / "StormLib.dll"]
    for c in candidates:
        if c.is_file():
            return str(c)
    return None


_STORM = None
_STORM_LOCK = threading.Lock()


def _stormlib(dll_path: str):
    """The StormLib CDLL with every prototype we call set once (shared for all archives)."""
    global _STORM
    if _STORM is None:
        with _STORM_LOCK:
            if _STORM is None:
                lib = ctypes.CDLL(dll_path)
                H, D, B = ctypes.c_void_p, ctypes.c_uint32, ctypes.c_bool
                lib.SFileOpenArchive.argtypes = [ctypes.c_wchar_p, D, D, ctypes.POINTER(H)]
                lib.SFileOpenArchive.restype = B
                lib.SFileCloseArchive.argtypes = [H]
                lib.SFileCloseArchive.restype = B
                lib.SFileOpenFileEx.argtypes = [H, ctypes.c_char_p, D, ctypes.POINTER(H)]
                lib.SFileOpenFileEx.restype = B
                lib.SFileGetFileSize.argtypes = [H, ctypes.POINTER(D)]
                lib.SFileGetFileSize.restype = D
                lib.SFileReadFile.argtypes = [H, ctypes.c_void_p, D, ctypes.POINTER(D), ctypes.c_void_p]
                lib.SFileReadFile.restype = B
                lib.SFileCloseFile.argtypes = [H]
                lib.SFileCloseFile.restype = B
                _STORM = lib
    return _STORM


class _StormMpq:
    """One archive through StormLib (read-only)."""

    def __init__(self, dll_path: str, path: Path):
        self.path = path
        self.lib = _stormlib(dll_path)
        self.lock = threading.Lock()
        self.handle = ctypes.c_void_p()
        if not self.lib.SFileOpenArchive(str(path), 0, MPQ_OPEN_READ_ONLY, ctypes.byref(self.handle)):
            raise OSError(f"StormLib could not open {path}")

    def _open(self, name: str):
        hf = ctypes.c_void_p()
        raw = name.replace("/", "\\").encode("utf-8", "replace")
        if not self.lib.SFileOpenFileEx(self.handle, raw, SFILE_OPEN_FROM_MPQ, ctypes.byref(hf)):
            return None
        return hf

    def has(self, name: str) -> bool:
        with self.lock:
            hf = self._open(name)
            if hf is None:
                return False
            self.lib.SFileCloseFile(hf)
            return True

    def read(self, name: str) -> bytes | None:
        with self.lock:
            hf = self._open(name)
            if hf is None:
                return None
            try:
                high = ctypes.c_uint32(0)
                low = int(self.lib.SFileGetFileSize(hf, ctypes.byref(high)))
                if low == 0xFFFFFFFF:
                    return None
                total = low | (int(high.value) << 32)
                if total == 0:
                    return b""
                buf = ctypes.create_string_buffer(total)
                got = ctypes.c_uint32(0)
                ok = self.lib.SFileReadFile(hf, buf, ctypes.c_uint32(total), ctypes.byref(got), None)
                if not ok and got.value != total:
                    return None
                return buf.raw[:got.value]
            finally:
                self.lib.SFileCloseFile(hf)

    def listfile(self) -> list[str]:
        raw = self.read("(listfile)") or b""
        return [n.strip() for n in raw.decode("utf-8", "replace").replace(";", "\n").splitlines() if n.strip()]


class _PyMpq:
    """One archive through the pure-Python reader, loaded lazily (whole file in memory)."""

    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.Lock()
        self._archive = None

    def _archive_obj(self) -> Archive:
        if self._archive is None:
            self._archive = Archive.open(self.path)
        return self._archive

    def has(self, name: str) -> bool:
        with self.lock:
            try:
                return self._archive_obj().find(name) is not None
            except Exception:  # noqa: BLE001 - a corrupt archive must not break lookup of the others
                return False

    def read(self, name: str) -> bytes | None:
        with self.lock:
            try:
                return self._archive_obj().read(name)
            except (MpqError, Exception):  # noqa: BLE001 - unsupported compression falls through to lower layers
                return None

    def listfile(self) -> list[str]:
        with self.lock:
            try:
                return self._archive_obj().listfile_names()
            except Exception:  # noqa: BLE001 - e.g. PKWARE implode listfile
                return []


class ClassicStorage:
    """Storage-compatible view over classic MPQ archives (paths under the War3.w3mod: layer)."""

    def __init__(self, root, dll_path=None):
        self.root = os.fspath(root)
        files = _archive_files(root)
        if not files:
            raise FileNotFoundError(f"no classic Warcraft III MPQ archives in {self.root}")
        if dll_path is None:
            dll_path = find_stormlib(root)
        self.stormlib = None
        if dll_path:
            try:
                self._backends = [_StormMpq(dll_path, p) for p in reversed(files)]  # high to low priority
                self.stormlib = dll_path
            except OSError:
                self._backends = []
        if not self._backends:
            self._backends = [_PyMpq(p) for p in reversed(files)]
        self._names = None
        self._load_names()

    @property
    def build_name(self) -> str:
        return "Classic"

    # layers are all folded into the single War3.w3mod: prefix
    @staticmethod
    def norm(path: str) -> str:
        return str(path).replace("\\", "/").lower()

    @staticmethod
    def _rel(path: str) -> str:
        """Archive-relative path from a storage path (the War3.w3mod: layer prefix is optional)."""
        p = str(path).replace("\\", "/")
        pre = LAYER.lower()
        if p.lower().startswith(pre):
            p = p[len(pre):]
        return p.lstrip("/")

    def _load_names(self) -> None:
        names: dict[str, tuple[str, list]] = {}
        for be in reversed(self._backends):  # low priority first so higher layers win the original casing
            for rel in be.listfile():
                rel = rel.replace("\\", "/").lstrip("/")
                if not rel:
                    continue
                full = LAYER + rel
                names[self.norm(full)] = (full, [])
                # classic maps sit at the archive root; CASC keeps them under maps/
                if rel.lower().endswith((".w3m", ".w3x")) and "/" not in rel:
                    alias = LAYER + "maps/" + rel
                    names[self.norm(alias)] = (alias, [])
        self._names = names

    def names(self) -> dict[str, tuple[str, list]]:
        return self._names

    def list(self, pattern: str = "") -> list[str]:
        names, pat = self.names(), self.norm(pattern)
        if any(c in pat for c in "*?["):
            return sorted(v[0] for k, v in names.items() if fnmatch.fnmatchcase(k, pat))
        return sorted(v[0] for k, v in names.items() if pat in k)

    def is_local(self, path: str) -> bool:
        rel = self._rel(path)
        return any(be.has(rel) for be in self._backends)

    def read(self, path: str) -> bytes | None:
        rel = self._rel(path)
        if not rel:
            return None
        for be in self._backends:
            data = be.read(rel)
            if data is not None:
                return data
        if rel.lower().startswith("maps/"):  # classic maps live at the archive root
            root_rel = rel.split("/", 1)[1]
            for be in self._backends:
                data = be.read(root_rel)
                if data is not None:
                    return data
        return None

    def layers(self, hd: bool = False, teen: bool = False, locale: str = "enUS", tileset: str | None = None,
               balance: str | None = None) -> list[str]:
        """Classic installs have no HD / locale / balance layers; everything is the base layer."""
        return [LAYER]

    def resolve(self, relpath: str, **layer_kwargs) -> str | None:
        rel = self._rel(relpath)
        if not rel:
            return None
        key = self.norm(LAYER + rel)
        hit = self.names().get(key)
        if hit is not None and self.is_local(hit[0]):
            return hit[0]
        for be in self._backends:
            if be.has(rel):
                full = LAYER + rel
                self._names.setdefault(key, (full, []))
                return full
        if rel.lower().startswith("maps/"):
            root_rel = rel.split("/", 1)[1]
            for be in self._backends:
                if be.has(root_rel):
                    full = LAYER + rel
                    self._names.setdefault(key, (full, []))
                    return full
        return None


def open_classic_storage(root, dll_path=None) -> ClassicStorage:
    return ClassicStorage(root, dll_path)
