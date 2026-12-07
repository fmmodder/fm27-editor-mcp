#!/usr/bin/env python3
"""Parse full database table schemas and enum ladders from live FM27 editor.fmf.

Reads directly from shared/data/editor.fmf (via tools/fmf_codec.py) instead of any
stale flat dump:
  - format/database/*.xml   the 33 authoritative database table schemas (no UI
                            filters, no fake merged list_item table)
  - format/db enums.xml     named database enum ladders (plus engine-builtin stubs)
  - data/format.fmf         cross-referenced named enums shared with rules XML

Resolves BOTH <flags id="enum_values"> and <string id="enum_values"> references.

Usage:
    python3 tools/db_schema.py build
    python3 tools/db_schema.py table club
    python3 tools/db_schema.py field club Cown
"""
from __future__ import annotations

import json
import re
import struct
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

_REPO_ROOT = str(Path(__file__).resolve().parents[1])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)
from fm27_editor_mcp import paths as _paths  # noqa: E402

EDITOR_ROOT = _paths.editor_dir()
EDITOR_FMF = _paths.editor_fmf_path()
FORMAT_FMF = _paths.format_fmf_path()
CACHE = _paths.db_schema_path()
_NAMED_ENUMS_CACHE: tuple[dict[str, tuple[dict[str, str], dict[str, int]]], set[str]] | None = None

_COMMENT = re.compile(r"\[COMMENT[^\]]*\]")

# Authoritative database_table_type IDs from format/db enums.xml (record id="dbts")
# and real FM27 exports. Both 4-char table ids and human names are mapped.
TABLE_TYPE_IDS: dict[str, int] = {
    "awar": 0,
    "awrd": 0,
    "award": 0,
    "pers": 1,
    "person": 1,
    "play": 1,
    "nnpl": 1,
    "offc": 1,
    "agen": 1,
    "jour": 1,
    "city": 2,
    "club": 3,
    "cont": 5,
    "continent": 5,
    "inju": 6,
    "injury": 6,
    "mdso": 7,
    "media_source": 7,
    "lang": 8,
    "language": 8,
    "nati": 9,
    "natc": 9,
    "nation": 9,
    "drbr": 18,
    "derb": 18,
    "derby": 18,
    "regi": 19,
    "region": 19,
    "stad": 21,
    "stadium": 21,
    "stgn": 23,
    "stage_name": 23,
    "team": 24,
    "comp": 25,
    "competition": 25,
    "weat": 27,
    "weather": 27,
    "dscr": 35,
    "description": 35,
    "curr": 41,
    "currency": 41,
    "lcrg": 47,
    "lreg": 47,
    "local_region": 47,
    "addr": 55,
    "agrm": 56,
    "agreement": 56,
}

# Foreign-key wrapper tag inside <record id="new_value"><large id="TAG" .../>
FK_WRAPPER_TAGS: dict[str, str] = {
    "city": "city",
    "nation": "Nnat",
    "nati": "Nnat",
    "language": "lang",
    "lang": "lang",
    "competition": "competition",
    "comp": "competition",
    "stadium": "stad",
    "stad": "stad",
    "club": "Ttea",
    "team": "Ttea",
    "stage_name": "stgn",
    "stgn": "stgn",
}


def _clean(s: str | None) -> str:
    return _COMMENT.sub("", s or "").strip()


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")


def pack_property(code: str) -> int:
    if len(code) != 4:
        raise ValueError(f"property code must be 4 ASCII chars, got {code!r}")
    return struct.unpack(">I", code.encode("ascii"))[0]


def _parse_xml_member(data: bytes) -> ET.Element | None:
    text = data.decode("utf-8-sig", "replace").replace("\r\n", "\n")
    nul = text.find("\x00")
    if nul != -1:
        text = text[:nul]
    text = text.strip()
    if not text:
        return None
    try:
        return ET.fromstring(text)
    except ET.ParseError:
        end = text.rfind("</record>")
        if end != -1:
            try:
                return ET.fromstring(f"<root>{text[:end + len('</record>')]}</root>")
            except ET.ParseError:
                return None
        return None


def _parse_enum_list(ev_list: ET.Element) -> tuple[dict[str, str], dict[str, int]]:
    enums: dict[str, str] = {}
    slugs: dict[str, int] = {}
    for ev in ev_list.findall("record"):
        raw_id = ev.get("enum_id") or ev.get("enum")
        if raw_id is None:
            continue
        try:
            int_id = int(raw_id)
        except ValueError:
            continue
        ev_name_el = ev.find("translation[@id='name']")
        if ev_name_el is None:
            ev_name_el = ev.find("string[@id='name']")
        ev_label = _clean(ev_name_el.get("value") if ev_name_el is not None else str(int_id))
        enums[str(int_id)] = ev_label
        s = _slug(ev_label)
        if s and s not in slugs:
            slugs[s] = int_id
    return enums, slugs


def _extract_named_enums_from_root(
    root: ET.Element,
    named: dict[str, tuple[dict[str, str], dict[str, int]]],
    builtins: set[str],
    *,
    collect_empty_as_builtin: bool = False,
) -> None:
    for rec in root.iter("record"):
        rid = rec.get("id")
        if not rid:
            continue
        ev_list = rec.find("list[@id='enum_values']")
        if ev_list is not None:
            enums, slugs = _parse_enum_list(ev_list)
            if enums and rid not in named:
                named[rid] = (enums, slugs)
        elif collect_empty_as_builtin and len(list(rec)) == 0:
            builtins.add(rid)


def load_all_named_enums(force: bool = False) -> tuple[dict[str, tuple[dict[str, str], dict[str, int]]], set[str]]:
    """Collect named enum ladders across editor.fmf and format.fmf (cached)."""
    global _NAMED_ENUMS_CACHE
    if _NAMED_ENUMS_CACHE is not None and not force:
        return _NAMED_ENUMS_CACHE
    import fmf_codec

    named: dict[str, tuple[dict[str, str], dict[str, int]]] = {}
    builtins: set[str] = set()

    if EDITOR_FMF.exists():
        arch = fmf_codec.read_fmf(EDITOR_FMF.read_bytes())
        # Parse format/db enums.xml first so engine-populated empty stubs are captured
        for rel, _, data in arch.members:
            if not rel.endswith(".xml"):
                continue
            root = _parse_xml_member(data)
            if root is None:
                continue
            _extract_named_enums_from_root(
                root, named, builtins,
                collect_empty_as_builtin=(rel == "format/db enums.xml"),
            )

    if FORMAT_FMF.exists():
        farch = fmf_codec.read_fmf(FORMAT_FMF.read_bytes())
        for rel, _, data in farch.members:
            if not rel.endswith(".xml"):
                continue
            root = _parse_xml_member(data)
            if root is None:
                continue
            _extract_named_enums_from_root(root, named, builtins)

    builtins -= set(named)
    _NAMED_ENUMS_CACHE = (named, builtins)
    return _NAMED_ENUMS_CACHE


def _extract_field(rec: ET.Element, table: str) -> dict | None:
    fld_el = rec.find("flags[@id='field']")
    if fld_el is None:
        return None
    code = fld_el.get("value", "")
    if not code:
        return None

    name_el = rec.find("translation[@id='name']")
    if name_el is None:
        name_el = rec.find("string[@id='name']")
    if name_el is None:
        name_el = rec.find("flags[@id='name']")
    hint_el = rec.find("translation[@id='hint']")
    typ_el = rec.find("flags[@id='type']")
    target_el = rec.find("flags[@id='database_table_type']")

    entry: dict = {
        "field": code,
        "type": typ_el.get("value") if typ_el is not None else None,
        "label": _clean(name_el.get("value") if name_el is not None else ""),
    }
    if len(code) == 4 and code.isascii():
        entry["property"] = pack_property(code)
    if hint_el is not None:
        h = _clean(hint_el.get("value"))
        if h:
            entry["hint"] = h
    if target_el is not None:
        entry["target_table"] = target_el.get("value")

    for tag, key, cast in (
        ("integer[@id='min_value']", "min", int),
        ("integer[@id='max_value']", "max", int),
        ("integer[@id='max_length']", "max_length", int),
        ("flags[@id='default_value']", "default", str),
        ("integer[@id='default_value']", "default", int),
        ("boolean[@id='default_value']", "default", lambda v: v == "true"),
    ):
        el = rec.find(tag)
        if el is not None and el.get("value") is not None:
            try:
                entry[key] = cast(el.get("value"))
            except ValueError:
                pass

    for flag in ("is_client_field", "is_language_field", "is_read_only", "is_optional"):
        el = rec.find(f"boolean[@id='{flag}']")
        if el is not None and el.get("value") == "true":
            entry[flag] = True

    ev_list = rec.find("list[@id='enum_values']")
    if ev_list is not None:
        enums, slugs = _parse_enum_list(ev_list)
        if enums:
            entry["enum_values"] = enums
            entry["enum_slugs"] = slugs
    else:
        ev_ref = rec.find("flags[@id='enum_values']")
        if ev_ref is None:
            ev_ref = rec.find("string[@id='enum_values']")
        if ev_ref is not None and ev_ref.get("value"):
            entry["enum_ref"] = ev_ref.get("value")

    if entry.get("type") == "list":
        li_fields = rec.find("./record[@id='list_item']/list[@id='fields']")
        if li_fields is not None:
            cols: dict[str, dict] = {}
            for col_rec in li_fields.findall("record"):
                col = _extract_field(col_rec, table)
                if col is not None:
                    cols[col["field"]] = col
            if cols:
                entry["list_fields"] = cols

    return entry


def _walk_fields(container: ET.Element, table: str, out: dict[str, dict]) -> None:
    fields_list = container.find("list[@id='fields']")
    if fields_list is None:
        return
    for child in fields_list.findall("record"):
        fld = _extract_field(child, table)
        if fld is not None:
            code = fld["field"]
            if code not in out:
                out[code] = fld
            _walk_fields(child, table, out)
        else:
            _walk_fields(child, table, out)


def build(force: bool = False) -> dict:
    if CACHE.exists() and not force:
        return json.loads(CACHE.read_text(encoding="utf-8"))

    if not EDITOR_FMF.exists():
        raise FileNotFoundError(f"editor.fmf not found at {EDITOR_FMF}")

    import fmf_codec
    arch = fmf_codec.read_fmf(EDITOR_FMF.read_bytes())
    named_enums, builtin_enums = load_all_named_enums(force=force)

    tables: dict[str, dict[str, dict]] = {}
    for rel, _, data in arch.members:
        # Only parse authoritative database table schemas, never filters/columns/list_item
        if not (rel.startswith("format/database/") and rel.endswith(".xml")):
            continue
        root = _parse_xml_member(data)
        if root is None:
            continue
        for rec in root:
            if rec.tag != "record":
                continue
            tid = rec.get("id")
            if not tid or tid == "list_item":
                continue
            if rec.find("list[@id='fields']") is None:
                continue
            fdict: dict[str, dict] = {}
            _walk_fields(rec, tid, fdict)
            if fdict:
                tables.setdefault(tid, {}).update(fdict)

    def _attach_enums(fmeta: dict) -> None:
        ref = fmeta.get("enum_ref")
        if ref and "enum_values" not in fmeta:
            if ref in named_enums:
                fmeta["enum_values"], fmeta["enum_slugs"] = named_enums[ref]
            elif ref in builtin_enums:
                fmeta["enum_builtin"] = True
        for sub in (fmeta.get("list_fields") or {}).values():
            _attach_enums(sub)

    for cols in tables.values():
        for fmeta in cols.values():
            _attach_enums(fmeta)

    payload = {
        "source": str(EDITOR_FMF),
        "table_type_ids": TABLE_TYPE_IDS,
        "builtin_enums": sorted(builtin_enums),
        "tables": tables,
    }
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    CACHE.write_text(json.dumps(payload, indent=1), encoding="utf-8")
    return payload


def get_table(table: str) -> dict[str, dict]:
    data = build()
    return data["tables"].get(table, {})


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "build"
    if cmd == "build":
        d = build(force=True)
        total = sum(len(v) for v in d["tables"].values())
        enums_resolved = sum(
            1 for cols in d["tables"].values() for f in cols.values() if "enum_values" in f
        )
        enums_builtin = sum(
            1 for cols in d["tables"].values() for f in cols.values() if f.get("enum_builtin")
        )
        print(f"built {len(d['tables'])} real DB tables, {total} fields "
              f"({enums_resolved} resolved enums, {enums_builtin} engine-builtin enums)")
        for t in ("city", "club", "comp", "stad", "nati", "pers", "lcrg", "drbr", "awar", "lang"):
            cols = d["tables"].get(t, {})
            enums = sum(1 for v in cols.values() if "enum_values" in v)
            print(f"  {t:6s}: {len(cols):4d} fields ({enums} enums)")
    elif cmd == "table":
        t = sys.argv[2]
        cols = get_table(t)
        print(f"{t}: {len(cols)} fields")
        for k, v in list(cols.items())[:40]:
            print(f"  {k:6s} {str(v.get('type')):26s} {v.get('label')}")
    elif cmd == "field":
        t, f = sys.argv[2], sys.argv[3]
        print(json.dumps(get_table(t).get(f), indent=2))
    else:
        print("usage: db_schema.py [build|table <table>|field <table> <field>]")
