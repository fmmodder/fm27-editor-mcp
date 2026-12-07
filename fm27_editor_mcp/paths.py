"""Cross-platform path discovery for FM27, Editor 27, and local caches.

Single source of truth for install directories, user editor-data folders, and
generated cache files. Every path can be overridden via environment variables;
nothing hardcodes a username or machine-specific mount point.
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

GAME_APP_ID = "4530370"
EDITOR_APP_ID = "4530470"
GAME_FOLDER_NAME = "Football Manager 27"
EDITOR_FOLDER_NAME = "Football Manager 27 Editor"
EDITOR_DATA_SUBDIR = "editor data"
DEFAULT_DB_VERSION = "2700"
DEFAULT_DB_SUBDIR = "2700_fm"

_VDF_PATH_RE = re.compile(r'"path"\s+"([^"]+)"')


def _platform() -> str:
    if sys.platform.startswith("win"):
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return "linux"


def _default_steam_roots() -> list[Path]:
    env_steam = os.environ.get("FM27_STEAM_DIR")
    if env_steam:
        return [Path(env_steam).expanduser()]
    home = Path.home()
    plat = _platform()
    if plat == "windows":
        candidates = []
        for env_key in ("ProgramFiles(x86)", "ProgramFiles"):
            base = os.environ.get(env_key)
            if base:
                candidates.append(Path(base) / "Steam")
        candidates.extend([Path("C:/Program Files (x86)/Steam"), Path("C:/Program Files/Steam")])
        return candidates
    if plat == "macos":
        return [home / "Library" / "Application Support" / "Steam"]
    return [
        home / ".local" / "share" / "Steam",
        home / ".steam" / "steam",
        home / ".var" / "app" / "com.valvesoftware.Steam" / ".local" / "share" / "Steam",
        home / "snap" / "steam" / "common" / ".local" / "share" / "Steam",
    ]


def steam_dir() -> Path:
    """Return the active Steam install root (existing if found, else default)."""
    roots = _default_steam_roots()
    for r in roots:
        if r.exists():
            return r
    return roots[0]


def steam_library_roots() -> list[Path]:
    """Return all Steam library roots discovered from libraryfolders.vdf."""
    seen: set[str] = set()
    libs: list[Path] = []

    def _add(p: Path) -> None:
        key = str(p)
        if key not in seen:
            seen.add(key)
            libs.append(p)

    for root in _default_steam_roots():
        if root.exists():
            _add(root)
            vdf = root / "steamapps" / "libraryfolders.vdf"
            if vdf.is_file():
                text = vdf.read_text(encoding="utf-8", errors="replace")
                for m in _VDF_PATH_RE.finditer(text):
                    raw = m.group(1).replace("\\\\", "\\")
                    _add(Path(raw))
    if not libs:
        _add(steam_dir())
    return libs


def _find_in_steam_common(folder_name: str) -> Path:
    libs = steam_library_roots()
    for lib in libs:
        cand = lib / "steamapps" / "common" / folder_name
        if cand.exists():
            return cand
    return libs[0] / "steamapps" / "common" / folder_name


def _find_compatdata(app_id: str) -> Path:
    libs = steam_library_roots()
    for lib in libs:
        cand = lib / "steamapps" / "compatdata" / app_id
        if cand.exists():
            return cand
    return libs[0] / "steamapps" / "compatdata" / app_id


def game_dir() -> Path:
    env = os.environ.get("FM27_GAME_DIR")
    if env:
        return Path(env).expanduser()
    return _find_in_steam_common(GAME_FOLDER_NAME)


def editor_dir() -> Path:
    env = os.environ.get("FM27_EDITOR_DIR")
    if env:
        return Path(env).expanduser()
    return _find_in_steam_common(EDITOR_FOLDER_NAME)


def editor_exe() -> Path:
    env = os.environ.get("FM27_EDITOR_EXE")
    if env:
        return Path(env).expanduser()
    ed = editor_dir()
    if _platform() == "macos":
        for rel in (
            "Editor.app/Contents/MacOS/Editor",
            "editor.app/Contents/MacOS/editor",
            "Football Manager 27 Editor.app/Contents/MacOS/Editor",
        ):
            cand = ed / rel
            if cand.exists():
                return cand
    return ed / "editor.exe"


def _si_user_root(app_id: str, product_name: str, appdata: bool = False) -> Path:
    plat = _platform()
    home = Path.home()
    if plat == "windows":
        if appdata:
            local = Path(os.environ.get("LOCALAPPDATA", str(home / "AppData" / "Local")))
            return local / "Sports Interactive" / product_name
        return home / "Documents" / "Sports Interactive" / product_name
    if plat == "macos":
        return home / "Library" / "Application Support" / "Sports Interactive" / product_name
    pfx_user = _find_compatdata(app_id) / "pfx" / "drive_c" / "users" / "steamuser"
    if appdata:
        return pfx_user / "AppData" / "Local" / "Sports Interactive" / product_name
    return pfx_user / "Documents" / "Sports Interactive" / product_name


def game_data_dir() -> Path:
    env = os.environ.get("FM27_GAME_DATA_DIR")
    if env:
        return Path(env).expanduser()
    return _si_user_root(GAME_APP_ID, "Football Manager 27") / EDITOR_DATA_SUBDIR


def editor_data_dir() -> Path:
    env = os.environ.get("FM27_EDITOR_DATA_DIR")
    if env:
        return Path(env).expanduser()
    return _si_user_root(EDITOR_APP_ID, "Editor 27") / EDITOR_DATA_SUBDIR


def editor_prefs_dir() -> Path:
    env = os.environ.get("FM27_PREFS_DIR")
    if env:
        return Path(env).expanduser()
    return _si_user_root(EDITOR_APP_ID, "Editor 27", appdata=True) / "Preferences" / "version 2"


def editor_logs_dir() -> Path:
    env = os.environ.get("FM27_LOG_DIR")
    if env:
        return Path(env).expanduser()
    return _si_user_root(EDITOR_APP_ID, "Editor 27", appdata=True) / "Logs"


def editor_compat_data_dir() -> Path:
    return _find_compatdata(EDITOR_APP_ID)


def proton_binary() -> Path:
    env = os.environ.get("FM27_PROTON")
    if env:
        return Path(env).expanduser()
    return _find_in_steam_common("Proton - Experimental") / "proton"


def steam_runtime_entry() -> Path:
    env = os.environ.get("FM27_STEAM_RUNTIME")
    if env:
        return Path(env).expanduser()
    return _find_in_steam_common("SteamLinuxRuntime_4") / "_v2-entry-point"


def db_versions_dir() -> Path:
    env = os.environ.get("FM27_DB_VERSIONS_DIR")
    if env:
        return Path(env).expanduser()
    return game_dir() / "shared" / "data" / "database" / "db"


def base_db_dir() -> Path:
    env = os.environ.get("FM27_BASE_DB_DIR")
    if env:
        return Path(env).expanduser()
    return db_versions_dir() / DEFAULT_DB_VERSION / DEFAULT_DB_SUBDIR


def editor_fmf_path() -> Path:
    ed = editor_dir()
    for rel in (
        Path("shared") / "data" / "editor.fmf",
        Path("Editor.app") / "Contents" / "Resources" / "shared" / "data" / "editor.fmf",
        Path("editor.app") / "Contents" / "Resources" / "shared" / "data" / "editor.fmf",
    ):
        cand = ed / rel
        if cand.exists():
            return cand
    return ed / "shared" / "data" / "editor.fmf"


def format_fmf_path() -> Path:
    ed = editor_dir()
    for rel in (
        Path("data") / "format.fmf",
        Path("Editor.app") / "Contents" / "Resources" / "data" / "format.fmf",
        Path("editor.app") / "Contents" / "Resources" / "data" / "format.fmf",
    ):
        cand = ed / rel
        if cand.exists():
            return cand
    return ed / "data" / "format.fmf"


def cache_dir() -> Path:
    """User-local directory for generated schema/DB caches and plan journals."""
    env = os.environ.get("FM27_CACHE_DIR")
    if env:
        return Path(env).expanduser()
    plat = _platform()
    home = Path.home()
    if plat == "windows":
        base = Path(os.environ.get("LOCALAPPDATA", str(home / "AppData" / "Local")))
        return base / "fm27-editor-mcp"
    if plat == "macos":
        return home / "Library" / "Caches" / "fm27-editor-mcp"
    xdg = os.environ.get("XDG_CACHE_HOME")
    base = Path(xdg).expanduser() if xdg else (home / ".cache")
    return base / "fm27-editor-mcp"


def cache_file(name: str) -> Path:
    return cache_dir() / name


def db_index_path() -> Path:
    return cache_file("db_index.sqlite")


def schema_cache_path() -> Path:
    return cache_file("schema_cache.json")


def db_schema_path() -> Path:
    return cache_file("db_schema.json")


def xml_binary_map_path() -> Path:
    return cache_file("xml_binary_map.json")


def fmf_tree_path() -> Path:
    return cache_file("fmf_tree.json")


def field_inventory_path() -> Path:
    return cache_file("field_inventory.json")


def schema_graph_path() -> Path:
    return cache_file("schema_graph.json")


def plans_dir() -> Path:
    return cache_dir() / "plans"


def backups_dir() -> Path:
    return cache_dir() / "backups"


def journal_path() -> Path:
    return cache_dir() / "applied.jsonl"


def lock_path() -> Path:
    return cache_dir() / ".editor.lock"
