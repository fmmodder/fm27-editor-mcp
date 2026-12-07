#!/usr/bin/env python3
"""Build the real FM27 authoring tree from live format.fmf and validate XML against it.

format.fmf is the editor's authoring schema. Every container the editor can create,
every field inside it, the field's type and range, its enum set (both inline and
cross-referenced via <flags/string id="enum_values">), defaults (including booleans),
and conditional dependencies.

Usage:
    python3 fmf_tree.py --stats
    python3 fmf_tree.py --container natn
    python3 fmf_tree.py --check path/to/rules.xml
    python3 fmf_tree.py --json probe/fmf_tree.json
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import db_schema  # noqa: E402
from fmf_extract import extract  # noqa: E402

_REPO_ROOT = str(Path(__file__).resolve().parents[1])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)
from fm27_editor_mcp import paths as _paths  # noqa: E402

EDITOR_ROOT = _paths.editor_dir()
FORMAT_FMF = _paths.format_fmf_path()
OUT_DIR = _paths.cache_dir()

# Document-level envelope elements written by Editor 27 on export.
ENVELOPE = (
    ("list", "verf", None),
    ("integer", "XSvC", "35"),
    ("string", "EdBr", "fm27-rel-04-update1"),
    ("date", "EdDt", None),
    ("integer", "version", "3756"),
    ("integer", "rule_group_version", "1687"),
    ("boolean", "beta", "false"),
    ("string", "orvs", "2700"),
    ("string", "svvs", "2700"),
    ("string", "description", ""),
    ("string", "author", ""),
    ("record", "rule_group", None),
    ("list", "files", None),
    ("integer", "EDvb", "1"),
    ("string", "EDfb", ""),
    ("list", "db_changes", None),
)

# Element ids legal inside <list id="db_changes"> records (editor DB patch format).
DB_CHANGE_IDS = {
    "database_table_type", "db_unique_id", "property", "new_value", "old_value",
    "odvl", "olvl", "version", "db_random_id", "is_client_field", "is_language_field",
    "DBCI", "DBID", "lsop", "valu", "id", "dcty", "Ttea", "Nnat", "city", "lang",
    "competition", "stad", "stgn",
}

_COMMENT = re.compile(r"\[COMMENT[^\]]*\]")

# XML element -> the schema field types that element can legally express.
TAG_TYPES = {
    "integer": {"integer", "cash", "id", "real", "time", "multiple_enum",
                "database_record_unique_id", "day_of_week", "month", "enum"},
    "unsigned": {"integer", "cash", "id", "database_record_unique_id"},
    "large": {"integer", "cash", "id", "database_record_unique_id"},
    "small": {"integer", "cash"},
    "boolean": {"boolean"},
    "string": {"string", "enum", "multiple_enum", "main_and_sub_stage_names",
               "day_of_week", "month", "file", "folder", "colour", "id"},
    "flags": {"enum", "multiple_enum", "id", "string", "day_of_week", "month"},
    "real": {"real", "integer", "cash"},
    "float": {"real", "integer", "cash"},
    "date": {"date", "date_fields", "fixture_date"},
    "list": {"list", "database_record_list"},
    "record": {"record", "date_fields", "fixture_date",
               "database_record_unique_id", "main_and_sub_stage_names",
               "cash", "list"},
}

DOC_IDS = {"verf", "version", "XSvC", "EdBr", "EdDt", "orvs", "svvs", "beta"}

DEP_LISTS = (
    ("dependencies", "deps"),
    ("or_dependencies", "or_deps"),
    ("hidden_dependencies", "hidden"),
    ("read_only_dependencies", "read_only"),
    ("disable_dependencies", "disable"),
)


def clean(value: str | None) -> str:
    """Strip the trailing [COMMENT: ...] block the translator appends."""
    return _COMMENT.sub("", value or "").strip()


def child_flag(node, name):
    for c in node:
        if c.tag == "flags" and c.get("id") == name:
            return c.get("value")
    return None


def child_str(node, name):
    for c in node:
        if c.tag == "string" and c.get("id") == name:
            return c.get("value")
    return None


def child_int(node, name):
    for c in node:
        if c.tag == "integer" and c.get("id") == name:
            try:
                return int(c.get("value"))
            except (TypeError, ValueError):
                return None
    return None


def child_bool(node, name):
    for c in node:
        if c.tag == "boolean" and c.get("id") == name:
            return c.get("value") == "true"
    return None


def label(node) -> str:
    for c in node:
        if c.tag == "translation" and c.get("id") == "name":
            return clean(c.get("value"))
    for c in node:
        if c.tag in ("string", "flags") and c.get("id") == "name":
            return clean(c.get("value"))
    return ""


def hint(node) -> str:
    for c in node:
        if c.tag == "translation" and c.get("id") == "hint":
            return clean(c.get("value"))
    return ""


def fields_list(node):
    for c in node:
        if c.tag == "list" and c.get("id") == "fields":
            return c
    return None


def fields_ref(rec):
    ref = rec.get("insert_fields")
    if ref:
        return ref
    for c in rec:
        if c.get("id") == "fields" and c.get("value"):
            return c.get("value")
    return None


def list_item(node):
    for c in node:
        if c.tag == "record" and c.get("id") == "list_item":
            return c
    return None


def enum_ref(node) -> str | None:
    """Return referenced enum container id from <flags/string id="enum_values" value="..."/>."""
    for c in node:
        if c.tag in ("flags", "string") and c.get("id") == "enum_values" and c.get("value"):
            return c.get("value")
    return None


def enum_values(node) -> dict:
    """enum label -> enum_id, from <list id="enum_values">."""
    out: dict[str, int] = {}
    for c in node:
        if c.tag != "list" or c.get("id") != "enum_values":
            continue
        for e in c:
            if e.tag != "record" or e.get("enum") is None:
                continue
            name = ""
            for ch in e:
                if ch.get("id") == "name" and ch.get("value"):
                    name = clean(ch.get("value"))
                    break
            key = name or e.get("enum")
            try:
                out[key] = int(e.get("enum_id"))
            except (TypeError, ValueError):
                try:
                    out[key] = int(e.get("enum"))
                except (TypeError, ValueError):
                    out[key] = -1
    return out


def enum_tokens(node) -> dict:
    """raw enum token -> enum_id, from <list id="enum_values">."""
    out: dict[str, int] = {}
    for c in node:
        if c.tag != "list" or c.get("id") != "enum_values":
            continue
        for e in c:
            if e.tag != "record" or e.get("enum") is None:
                continue
            try:
                out[e.get("enum")] = int(e.get("enum_id"))
            except (TypeError, ValueError):
                try:
                    out[e.get("enum")] = int(e.get("enum"))
                except (TypeError, ValueError):
                    out[e.get("enum")] = -1
    return out


def dependencies(node, list_id) -> list[dict]:
    out = []
    for c in node:
        if c.tag == "list" and c.get("id") == list_id:
            for d in c:
                if d.tag == "record":
                    out.append(dict(d.attrib))
    return out


def build_node(rec, name: str, path: tuple, positional: bool) -> dict:
    ftype = child_flag(rec, "type")
    node = {
        "name": name,
        "type": ftype,
        "label": label(rec),
        "hint": hint(rec),
        "path": list(path),
        "is_section": bool(child_bool(rec, "is_section")),
        "anonymous": positional,
        "optional": child_bool(rec, "is_optional"),
        "read_only": child_bool(rec, "is_read_only"),
        "debug_only": child_bool(rec, "debug_only"),
        "enabled_by_default": child_bool(rec, "enabled_by_default"),
        "stretch_to_fit": child_bool(rec, "stretch_to_fit_screen"),
        "allow_column_sorting": child_bool(rec, "allow_column_sorting"),
        "database_table_type": child_flag(rec, "database_table_type"),
        "min": child_int(rec, "min_value"),
        "max": child_int(rec, "max_value"),
        "default": child_int(rec, "default_value"),
        "default_flag": child_flag(rec, "default_value"),
        "default_str": child_str(rec, "default_value"),
        "default_bool": child_bool(rec, "default_value"),
        "enum": enum_values(rec),
        "enum_tokens": enum_tokens(rec),
        "children": [],
    }
    eref = enum_ref(rec)
    if eref:
        node["enum_ref"] = eref
    for list_id, key in DEP_LISTS:
        got = dependencies(rec, list_id)
        if got:
            node[key] = got
    fl = fields_list(rec)
    if fl is not None:
        node["children"] = walk_fields(fl, path)
    ref = fields_ref(rec)
    if ref:
        node["fields_ref"] = ref
    li = list_item(rec)
    if li is not None:
        li_fields = fields_list(li)
        if li_fields is not None:
            node["list_columns"] = walk_fields(li_fields, path + ("@columns",))
    return node


def walk_fields(fl, path: tuple) -> list[dict]:
    if fl is None:
        return []
    out = []
    for i, rec in enumerate(fl):
        if rec.tag != "record":
            continue
        fname = child_flag(rec, "field")
        if fname:
            out.append(build_node(rec, fname, path + (fname,), False))
            continue
        pos = f"#section{i}"
        out.append(build_node(rec, pos, path + (pos,), True))
    return out


_TREE_CACHE: dict | None = None


def load_tree(force: bool = False) -> dict:
    """Parse format.fmf into the full authoring tree with resolved enum refs."""
    global _TREE_CACHE
    if _TREE_CACHE is not None and not force:
        return _TREE_CACHE
    raw = FORMAT_FMF.read_bytes()
    root = ET.fromstring(
        "<root>" + extract(raw).decode("utf-8", errors="replace") + "</root>"
    )
    containers = []
    for rec in root:
        if rec.tag != "record":
            continue
        for inner in rec:
            if inner.tag != "record":
                continue
            cid = inner.get("id")
            if not cid:
                continue
            containers.append(build_node(inner, cid, (cid,), False))
    tree = {"containers": containers}
    _resolve_refs(tree)
    _resolve_enum_refs(tree)
    _TREE_CACHE = tree
    return tree


def _resolve_refs(tree: dict) -> None:
    by_name = {c["name"]: c for c in tree["containers"]}

    def walk(node):
        ref = node.get("fields_ref")
        if ref and not node["children"] and ref in by_name:
            node["children"] = by_name[ref]["children"]
            node["resolved_from"] = ref
        for c in node["children"]:
            walk(c)

    for c in tree["containers"]:
        walk(c)


def _resolve_enum_refs(tree: dict) -> None:
    """Resolve <flags/string id="enum_values" value="X"/> across format.fmf + editor.fmf."""
    # First collect enum containers already parsed inside format.fmf
    local_enums: dict[str, tuple[dict, dict]] = {}
    for c in tree["containers"]:
        if c.get("enum") or c.get("enum_tokens"):
            local_enums[c["name"]] = (c["enum"], c["enum_tokens"])

    # Pull editor.fmf named enums (e.g. format/db enums.xml) for cross-file refs
    try:
        ed_enums, ed_builtins = db_schema.load_all_named_enums()
    except Exception:
        ed_enums, ed_builtins = {}, set()

    seen: set[int] = set()

    def walk(node):
        if id(node) in seen:
            return
        seen.add(id(node))
        ref = node.get("enum_ref")
        if ref and not node["enum"] and not node["enum_tokens"]:
            if ref in local_enums:
                node["enum"] = dict(local_enums[ref][0])
                node["enum_tokens"] = dict(local_enums[ref][1])
                node["enum_resolved_from"] = ref
            elif ref in ed_enums:
                # ed_enums maps str(int_id) -> label; db enums.xml only carries numeric
                # enum IDs (not symbolic wire tokens like "all_comps_in_nation").
                id_to_label, _ = ed_enums[ref]
                node["enum"] = {lbl: int(k) for k, lbl in id_to_label.items()}
                node["enum_tokens"] = {str(k): int(k) for k in id_to_label}
                node["enum_resolved_from"] = f"editor:{ref}"
                node["enum_numeric_only"] = True
            elif ref in ed_builtins:
                node["enum_builtin"] = True
        for c in node["children"]:
            walk(c)
        for c in node.get("list_columns", []):
            walk(c)

    for c in tree["containers"]:
        walk(c)


def enum_value_index(tree: dict) -> dict[str, list[dict]]:
    """token -> [{enum_id, label, owner}] for every enum value in the schema."""
    out: dict[str, list[dict]] = {}
    seen: set[int] = set()
    for c in tree["containers"]:
        _collect_enum_values(c, out, [c["name"]], seen)
    return out


def _collect_enum_values(node, out, path, seen):
    if id(node) in seen:
        return
    seen.add(id(node))
    labels = node.get("enum", {})
    for tok, eid in node.get("enum_tokens", {}).items():
        lbl = next((l for l, i in labels.items() if i == eid), tok)
        out.setdefault(tok, []).append(
            {"enum_id": eid, "label": lbl, "owner": " > ".join(path)}
        )
    for c in node["children"]:
        _collect_enum_values(c, out, path + [c["label"] or c["name"]], seen)
    for c in node.get("list_columns", []):
        _collect_enum_values(c, out, path + ["(list item)"], seen)


def flatten(tree) -> dict:
    """field name -> list of nodes, across authoring fields AND list columns."""
    index: dict[str, list] = {}
    seen: set[int] = set()

    def rec(node):
        if id(node) in seen:
            return
        seen.add(id(node))
        index.setdefault(node["name"], []).append(node)
        for c in node["children"]:
            rec(c)
        for c in node.get("list_columns", []):
            rec(c)

    for c in tree["containers"]:
        rec(c)
    return index


def stats(tree) -> dict:
    containers = tree["containers"]

    def count(node):
        n = 1
        for c in node["children"]:
            n += count(c)
        return n

    leaves = 0
    sections = 0
    anon = 0
    depth = 0

    def walk(node, d):
        nonlocal leaves, sections, anon, depth
        depth = max(depth, d)
        if node["children"]:
            sections += 1
        else:
            leaves += 1
        if node["anonymous"]:
            anon += 1
        for c in node["children"]:
            walk(c, d + 1)

    for c in containers:
        walk(c, 1)
    return {
        "containers": len(containers),
        "nodes": sum(count(c) for c in containers),
        "leaves": leaves,
        "sections": sections,
        "anonymous_sections": anon,
        "max_depth": depth,
    }


def _valid_enum_values(nd: dict) -> set[str]:
    """All wire strings legal for a node's enum (raw tokens + stringified enum_ids)."""
    valid: set[str] = set()
    for tok, eid in (nd.get("enum_tokens") or {}).items():
        valid.add(str(tok))
        if eid is not None and eid >= 0:
            valid.add(str(eid))
    for eid in (nd.get("enum") or {}).values():
        if eid is not None and eid >= 0:
            valid.add(str(eid))
    return valid


def _check_db_changes_list(list_el: ET.Element) -> list[dict]:
    """Validate <list id="db_changes"> records against db_schema.json."""
    errors: list[dict] = []
    try:
        schema = db_schema.build()
    except Exception:
        return errors

    id_to_tables: dict[int, list[str]] = {}
    for tname, tid in (schema.get("table_type_ids") or {}).items():
        if tname in schema.get("tables", {}):
            id_to_tables.setdefault(int(tid), []).append(tname)

    for i, rec in enumerate(list_el):
        if rec.tag != "record":
            continue
        dtty_el = rec.find("integer[@id='database_table_type']")
        prop_el = rec.find("unsigned[@id='property']")
        if prop_el is None:
            prop_el = rec.find("integer[@id='property']")
        if dtty_el is None or prop_el is None:
            continue
        try:
            dtty = int(dtty_el.get("value", ""))
            prop_int = int(prop_el.get("value", ""))
        except ValueError:
            continue
        # Table 55 is ADDR (create row); skip column lookup
        if dtty == 55:
            continue
        try:
            code = prop_int.to_bytes(4, "big").decode("ascii")
        except (OverflowError, UnicodeDecodeError):
            continue
        tnames = id_to_tables.get(dtty, [])
        if not tnames:
            continue
        fmeta = None
        for tn in tnames:
            fmeta = schema["tables"].get(tn, {}).get(code)
            if fmeta:
                break
        if fmeta is None:
            # Skip unknown codes only if no table match; could be historical/subclass property
            continue
        nv = rec.find("*[@id='new_value']")
        if nv is not None and nv.get("value") is not None:
            lo, hi = fmeta.get("min"), fmeta.get("max")
            if lo is not None or hi is not None:
                try:
                    num = float(nv.get("value"))
                    if (lo is not None and num < lo) or (hi is not None and num > hi):
                        errors.append({
                            "index": i, "table": tnames[0], "field": code,
                            "value": num, "min": lo, "max": hi,
                        })
                except ValueError:
                    pass
    return errors


def check_file(path: Path, tree: dict) -> dict:
    """Grade an FM27 rules/db_changes XML against the live schema.

    Reports distinct failure classes:
      unknown_ids       not a schema field and not an envelope member
      enum_used_as_id   an enum value misused as an element id
      wrong_tag         real field expressed with an incompatible XML element
      range_errors      numeric value outside declared min/max
      enum_errors       enum value not in any declaration's legal token/id set
      dep_errors        mutually exclusive sibling fields in the same <record>
      db_change_errors  bounds violations inside <list id="db_changes">
    """
    idx = flatten(tree)
    evs = enum_value_index(tree)
    envelope = {e[1] for e in ENVELOPE}
    root = ET.fromstring("<root>" + path.read_text(errors="replace") + "</root>")

    unknown, wrong_tag, range_errors, enum_as_id = [], [], [], []
    enum_errors, dep_errors, db_change_errors = [], [], []

    def walk(el: ET.Element, in_db_changes: bool = False) -> None:
        fid = el.get("id")

        # Handle <list id="db_changes"> separately with db_schema instead of rules tree
        if el.tag == "list" and fid == "db_changes":
            db_change_errors.extend(_check_db_changes_list(el))
            return

        if not in_db_changes and fid and fid not in envelope:
            nodes = idx.get(fid)
            if not nodes:
                if fid in evs:
                    enum_as_id.append({
                        "id": fid,
                        "labels": sorted({e["label"] for e in evs[fid]})[:3],
                    })
                else:
                    unknown.append(fid)
            else:
                ok_tags = TAG_TYPES.get(el.tag)
                val = el.get("value")
                try:
                    n = int(float(val)) if val is not None else None
                except ValueError:
                    n = None

                type_ok = False
                range_ok = False
                matching_nodes = []
                for nd in nodes:
                    ftype = nd.get("type")
                    if ok_tags and ftype and ftype not in ok_tags:
                        continue
                    type_ok = True
                    matching_nodes.append(nd)
                    lo, hi = nd.get("min"), nd.get("max")
                    if n is None or (lo is None and hi is None):
                        range_ok = True
                    elif (lo is None or n >= lo) and (hi is None or n <= hi):
                        range_ok = True

                if not type_ok:
                    wrong_tag.append({
                        "id": fid,
                        "tag": el.tag,
                        "types": sorted({nd.get("type") for nd in nodes if nd.get("type")}),
                    })
                elif not range_ok:
                    lows = [nd.get("min") for nd in matching_nodes if nd.get("min") is not None]
                    highs = [nd.get("max") for nd in matching_nodes if nd.get("max") is not None]
                    range_errors.append({
                        "id": fid, "value": n,
                        "min": min(lows) if lows else None,
                        "max": max(highs) if highs else None,
                    })
                elif val is not None and el.tag in ("string", "flags"):
                    # Enforce enum membership when EVERY matching declaration is an enum
                    # with a resolved non-builtin value set.
                    enum_decls = [
                        nd for nd in matching_nodes
                        if nd.get("type") == "enum"
                    ]
                    if (
                        enum_decls
                        and len(enum_decls) == len(matching_nodes)
                        and not any(
                            nd.get("enum_builtin")
                            or nd.get("enum_numeric_only")
                            or not _valid_enum_values(nd)
                            for nd in enum_decls
                        )
                    ):
                        allowed = set().union(*(_valid_enum_values(nd) for nd in enum_decls))
                        if val != "" and val not in allowed:
                            enum_errors.append({
                                "id": fid,
                                "value": val,
                                "sample": sorted(allowed)[:8],
                            })

        # Check sibling mutual-exclusion dependencies inside a <record>
        if not in_db_changes and el.tag == "record":
            sibling_ids = {c.get("id"): c for c in el if c.get("id")}
            for child_id, child_el in sibling_ids.items():
                nodes = idx.get(child_id)
                if not nodes:
                    continue
                # Only flag a conflict if ALL declarations of child_id forbid the same sibling
                forbidden_sets = []
                for nd in nodes:
                    forb = set()
                    for dep in nd.get("deps") or []:
                        df = dep.get("field")
                        if df and dep.get("exists") == "false":
                            forb.add(df)
                    forbidden_sets.append(forb)
                if forbidden_sets:
                    always_forbidden = set.intersection(*forbidden_sets)
                    for bad_sib in sorted(always_forbidden & set(sibling_ids)):
                        # A boolean sibling explicitly set to false does not violate exists=false
                        sib_el = sibling_ids[bad_sib]
                        if sib_el.tag == "boolean" and sib_el.get("value") == "false":
                            continue
                        dep_errors.append({
                            "id": child_id,
                            "conflicts_with": bad_sib,
                        })

        for c in el:
            walk(c, in_db_changes=in_db_changes)

    walk(root)

    return {
        "file": str(path),
        "unknown_ids": sorted(set(unknown)),
        "enum_used_as_id": enum_as_id,
        "wrong_tag": wrong_tag,
        "range_errors": range_errors,
        "enum_errors": enum_errors,
        "dep_errors": dep_errors,
        "db_change_errors": db_change_errors,
        "ok": (
            not unknown
            and not wrong_tag
            and not range_errors
            and not enum_as_id
            and not enum_errors
            and not dep_errors
            and not db_change_errors
        ),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stats", action="store_true")
    ap.add_argument("--container")
    ap.add_argument("--check")
    ap.add_argument("--json")
    ap.add_argument("--depth", type=int, default=3)
    a = ap.parse_args()

    tree = load_tree()
    if a.check:
        print(json.dumps(check_file(Path(a.check), tree), indent=2))
        return 0
    if a.stats or not (a.container or a.json):
        s = stats(tree)
        print(json.dumps(s, indent=2))
        if not a.container and not a.json:
            print("\ncontainers:", ", ".join(c["name"] for c in tree["containers"]))
    if a.container:
        for c in tree["containers"]:
            if c["name"] == a.container:
                print(json.dumps(c, indent=2)[:20000])
    if a.json:
        p = Path(a.json)
        p.write_text(json.dumps(tree, indent=2, ensure_ascii=False))
        print(f"wrote {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
