#!/usr/bin/env python3
"""Cache and query the FM27 editor schema straight out of the shipped game files.

Two sources, parsed with ElementTree (not regex) from live post-patch archives:

  data/format.fmf        the XML authoring schema (every field id, all declared
                         types, integer ranges, resolved enums, labels).
  shared/data/editor.fmf the database dictionary (table and column codes + labels).

Nothing here is guessed. If a field is absent from the cache, it is absent from the editor.
"""
from __future__ import annotations

import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import db_schema  # noqa: E402
import fmf_codec  # noqa: E402

_REPO_ROOT = str(Path(__file__).resolve().parents[1])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)
from fm27_editor_mcp import paths as _paths  # noqa: E402

EDITOR_ROOT = _paths.editor_dir()
CACHE = _paths.schema_cache_path()

_COMMENT = re.compile(r"\[COMMENT[^\]]*\]")


def _clean(s: str | None) -> str:
    return _COMMENT.sub("", s or "").strip()


def _parse_num(raw: str | None) -> int | float | None:
    if raw is None:
        return None
    try:
        return int(raw)
    except ValueError:
        try:
            f = float(raw)
            return int(f) if f.is_integer() else f
        except ValueError:
            return None


def _parse_format_xml(arch: fmf_codec.FmfArchive) -> tuple[dict[str, dict], dict[str, str]]:
    """Walk every XML member of format.fmf with ElementTree.

    Captures all field declarations (merging multi-type declarations into `types`
    while keeping `type` for backward compatibility) and every enum token.
    """
    fields: dict[str, dict] = {}
    enums: dict[str, str] = {}

    for rel, _, data in arch.members:
        if not rel.endswith(".xml"):
            continue
        text = data.decode("utf-8-sig", "replace")
        try:
            root = ET.fromstring(text)
        except ET.ParseError:
            try:
                root = ET.fromstring(f"<root>{text}</root>")
            except ET.ParseError:
                continue

        for rec in root.iter("record"):
            # Enum token entry: <record enum="..." enum_id="...">
            ev_tok = rec.get("enum")
            if ev_tok is not None and ev_tok not in enums:
                nm = rec.find("translation[@id='name']")
                if nm is None:
                    nm = rec.find("string[@id='name']")
                enums[ev_tok] = _clean(nm.get("value") if nm is not None else "")

            # Field declaration: <record><flags id="field" value="..."/>...
            fld_el = rec.find("flags[@id='field']")
            if fld_el is None:
                continue
            name = fld_el.get("value", "")
            if not name:
                continue
            typ_el = rec.find("flags[@id='type']")
            ftype = typ_el.get("value") if typ_el is not None else None
            nm_el = rec.find("translation[@id='name']")
            if nm_el is None:
                nm_el = rec.find("string[@id='name']")
            label = _clean(nm_el.get("value") if nm_el is not None else "")

            lo_el = rec.find("integer[@id='min_value']")
            hi_el = rec.find("integer[@id='max_value']")
            lo = _parse_num(lo_el.get("value")) if lo_el is not None else None
            hi = _parse_num(hi_el.get("value")) if hi_el is not None else None

            ev_map: dict[str, int] = {}
            ev_list = rec.find("list[@id='enum_values']")
            if ev_list is not None:
                for ev in ev_list.findall("record"):
                    tok = ev.get("enum")
                    eid = ev.get("enum_id")
                    if tok is not None and eid is not None:
                        try:
                            ev_map[tok] = int(eid)
                        except ValueError:
                            pass

            if name not in fields:
                entry: dict = {"type": ftype, "label": label}
                if ftype:
                    entry["types"] = [ftype]
                if lo is not None:
                    entry["min"] = lo
                if hi is not None:
                    entry["max"] = hi
                if ev_map:
                    entry["enum"] = ev_map
                fields[name] = entry
            else:
                cur = fields[name]
                if not cur.get("type") and ftype:
                    cur["type"] = ftype
                if ftype:
                    tlist = cur.setdefault("types", [cur["type"]] if cur.get("type") else [])
                    if ftype not in tlist:
                        tlist.append(ftype)
                if not cur.get("label") and label:
                    cur["label"] = label
                if lo is not None:
                    cur["min"] = min(cur["min"], lo) if "min" in cur else lo
                if hi is not None:
                    cur["max"] = max(cur["max"], hi) if "max" in cur else hi
                if ev_map:
                    cur.setdefault("enum", {}).update(ev_map)

    return fields, enums


def _db_fields(arch: fmf_codec.FmfArchive) -> dict[str, dict[str, str]]:
    """table -> column -> label from both format/database/*.xml and column comments."""
    out: dict[str, dict[str, str]] = {}
    # Start from authoritative db_schema tables
    schema = db_schema.build(force=True)
    for tname, cols in schema["tables"].items():
        out[tname] = {code: (meta.get("label") or "") for code, meta in cols.items()}

    # Supplement with db_field comments from format/columns/*.xml
    for rel, _, data in arch.members:
        if not rel.endswith(".xml"):
            continue
        text = data.decode("utf-8-sig", "replace")
        for m in re.finditer(
            r'<record db_field="([a-z_]+),([A-Za-z_0-9]+)"[^>]*/>\s*(?:<!--\s*([^>]*?)\s*-->)?',
            text,
        ):
            table, col, label = m.group(1), m.group(2), _clean(m.group(3))
            out.setdefault(table, {})
            if col not in out[table] or (label and not out[table][col]):
                out[table][col] = label
    return out


def build(force: bool = False) -> dict:
    if CACHE.exists() and not force:
        return json.loads(CACHE.read_text(encoding="utf-8"))
    fmt_arch = fmf_codec.read_fmf((EDITOR_ROOT / "data" / "format.fmf").read_bytes())
    edt_arch = fmf_codec.read_fmf((EDITOR_ROOT / "shared" / "data" / "editor.fmf").read_bytes())
    xml_fields, xml_enums = _parse_format_xml(fmt_arch)
    cache = {
        "xml_fields": xml_fields,
        "xml_enums": xml_enums,
        "db_tables": _db_fields(edt_arch),
    }
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    CACHE.write_text(json.dumps(cache), encoding="utf-8")
    return cache


# Document-header ids the editor itself writes but which are not authoring
# fields (they appear in every file the editor saves).
DOC_IDS = {
    "verf", "version", "XSvC", "EdBr", "EdDt", "orvs", "svvs", "beta",
    "author", "description", "rule_group_version", "rule_group", "files",
    "EDvb", "EDfb", "db_changes",
}


def check_xml(xml_text: str) -> dict:
    """Validate the ids in a rules XML against the shipped schema."""
    c = build()
    known = set(c["xml_fields"]) | set(c.get("xml_enums") or {}) | DOC_IDS
    used = set(re.findall(r'id="([^"]+)"', xml_text))
    containers = set(re.findall(r'<(?:list|record) id="([^"]+)"', xml_text))
    return {
        "checked_ids": len(used),
        "unknown_containers": sorted(containers - known),
        "unknown_ids": sorted(used - known),
        "ok": not (containers - known) and not (used - known),
    }


def tables() -> dict:
    return {t: len(c) for t, c in build()["db_tables"].items()}


def describe(term: str) -> dict:
    """Look a field up by id, table.column or label fragment."""
    c = build()
    hits: dict[str, dict] = {}
    if term in c["xml_fields"]:
        hits[f"xml:{term}"] = c["xml_fields"][term]
    if term in (c.get("xml_enums") or {}):
        hits[f"enum:{term}"] = {"label": c["xml_enums"][term]}
    if "." in term:
        t, col = term.split(".", 1)
        if t in c["db_tables"]:
            hits[f"db:{t}.{col}"] = {"label": c["db_tables"][t].get(col, "")}
    return hits


def search(term: str, limit: int = 40) -> list[dict]:
    """Substring search over ids, labels and table names. Case insensitive."""
    c = build()
    low = term.lower()
    out: list[dict] = []
    for name, rec in c["xml_fields"].items():
        if low in name.lower() or low in rec["label"].lower():
            out.append({"field": name, "source": "xml", **rec})
            if len(out) >= limit:
                return out
    for name, label in (c.get("xml_enums") or {}).items():
        if low in name.lower() or low in label.lower():
            out.append({"field": name, "source": "enum", "label": label})
            if len(out) >= limit:
                return out
    for table, cols in c["db_tables"].items():
        for col, label in cols.items():
            if low in col.lower() or low in label.lower() or low in table:
                out.append({"field": f"{table}.{col}", "source": "db", "label": label})
                if len(out) >= limit:
                    return out
    return out


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "build"
    if cmd == "build":
        c = build(force=True)
        print(f"cached {len(c['xml_fields'])} xml fields, "
              f"{len(c.get('xml_enums') or {})} enum values, "
              f"{len(c['db_tables'])} tables")
    elif cmd == "check":
        r = check_xml(Path(sys.argv[2]).read_text())
        print(json.dumps(r, indent=1))
    elif cmd == "tables":
        for t, n in sorted(tables().items()):
            print(f"{t:8s} {n}")
    elif cmd == "describe":
        print(json.dumps(describe(sys.argv[2]), indent=1))
    elif cmd == "search":
        for h in search(sys.argv[2]):
            print(f"{h['source']:4s} {h['field']:42s} {h.get('label', '')} [{h.get('type', '')}]")
    else:
        print("usage: schema_cache.py [build|check <xml>|tables|describe <x>|search <x>]")
