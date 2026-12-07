"""FM27 Editor MCP — entry point and bootstrap CLI.

Run as MCP server (stdio JSON-RPC, no external SDK required):
    fm27-editor-mcp
    python3 -m fm27_editor_mcp.server

Build local schema and base-DB caches from your FM27 install:
    fm27-editor-mcp init [--force]
    fm27-editor-mcp status
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from . import paths as _paths
from .registry import env_status, get_all_tools, get_handler

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "fm27-editor", "version": "0.1.0"}


def handle(msg):
    """Handle one JSON-RPC message. Returns a response dict or None."""
    method = msg.get("method")
    msg_id = msg.get("id")
    params = msg.get("params") or {}
    if method == "initialize":
        return _result(msg_id, {
            "protocolVersion": params.get("protocolVersion", PROTOCOL_VERSION),
            "capabilities": {"tools": {}},
            "serverInfo": SERVER_INFO,
        })
    if method == "notifications/initialized":
        return None  # notification, no response
    if method == "ping":
        return _result(msg_id, {})
    if method == "tools/list":
        return _result(msg_id, {"tools": get_all_tools()})
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        handler = get_handler(name)
        if handler is None:
            return _content_error(msg_id, "unknown tool: %s" % name)
        try:
            out = handler(**args)
        except TypeError as exc:
            return _content_error(msg_id, "bad arguments: %s" % exc)
        except Exception as exc:  # noqa: BLE001 — report, do not crash
            return _content_error(msg_id, "%s: %s" % (type(exc).__name__, exc))
        text = out if isinstance(out, str) else json.dumps(out, indent=2)
        return _result(msg_id, {
            "content": [{"type": "text", "text": text}],
            "isError": False,
        })
    return _error(msg_id, -32601, "method not found: %s" % method)


def _content_error(msg_id, message, status=500):
    """A failure the model can read and correct from."""
    body = {"error": message, "status": status}
    return _result(msg_id, {
        "content": [{"type": "text", "text": json.dumps(body, indent=2)}],
        "isError": True,
    })


def _result(msg_id, result):
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _error(msg_id, code, message):
    return {"jsonrpc": "2.0", "id": msg_id,
            "error": {"code": code, "message": message}}


def run():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        resp = handle(msg)
        if resp is not None:
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()


def init_caches(force: bool = False) -> dict:
    """Build local schema, binary-map, and base-DB SQLite caches from the user's FM27 install."""
    tools_dir = str(Path(__file__).resolve().parents[1] / "tools")
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)

    import db_index
    import db_schema
    import schema_cache
    import xml_binary_map

    _paths.cache_dir().mkdir(parents=True, exist_ok=True)
    report: dict[str, object] = {
        "cache_dir": str(_paths.cache_dir()),
        "game_dir": str(_paths.game_dir()),
        "editor_dir": str(_paths.editor_dir()),
        "built": {},
        "errors": [],
    }
    built: dict[str, object] = report["built"]  # type: ignore[assignment]
    errors: list[str] = report["errors"]  # type: ignore[assignment]

    steps = [
        ("db_schema", lambda: (db_schema.build(force=force), str(_paths.db_schema_path()))[1]),
        ("schema_cache", lambda: (schema_cache.build(force=force), str(_paths.schema_cache_path()))[1]),
        ("xml_binary_map", lambda: (xml_binary_map.build(force=force), str(_paths.xml_binary_map_path()))[1]),
        ("db_index", lambda: str(db_index.build(force=force))),
    ]
    for name, fn in steps:
        try:
            built[name] = fn()
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{name}: {exc}")

    report["ok"] = not errors
    return report


def cache_status() -> dict:
    """Return environment paths plus local cache readiness."""
    status = env_status()
    caches = {
        "db_schema": _paths.db_schema_path(),
        "schema_cache": _paths.schema_cache_path(),
        "xml_binary_map": _paths.xml_binary_map_path(),
        "db_index": _paths.db_index_path(),
    }
    status["cache_dir"] = str(_paths.cache_dir())
    status["caches"] = {
        k: {"path": str(p), "exists": p.exists(), "size": p.stat().st_size if p.exists() else 0}
        for k, p in caches.items()
    }
    return status


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] == "serve":
        run()
        return 0
    cmd = args[0]
    if cmd == "init":
        force = "--force" in args[1:]
        res = init_caches(force=force)
        print(json.dumps(res, indent=2))
        return 0 if res["ok"] else 1
    if cmd == "status":
        print(json.dumps(cache_status(), indent=2))
        return 0
    if cmd in ("-h", "--help"):
        print("usage: fm27-editor-mcp [serve | init [--force] | status]")
        return 0
    print(f"unknown subcommand: {cmd!r} (expected serve, init, or status)", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
