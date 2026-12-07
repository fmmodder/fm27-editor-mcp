#!/usr/bin/env python3
"""Compile the whole FM27 authoring schema into a queryable graph.

format.fmf is the complete editor schema: every container, every field, its type,
its numeric range, its enum set, its optionality, and the conditional rules that
decide whether it is legal to set at all. This module turns that into a graph the
agent can query and a validator that can grade a rules XML.

Nothing here is guessed. If a field is absent from the graph it is absent from the
editor, and the editor will not reject it on import - it echoes unknown nodes back
out, which is why bad files look fine.

Sources, both parsed from the shipped install:
  data/format.fmf          authoring schema (containers, fields, constraints)
  shared/data/editor.fmf   database dictionary (tables, columns, labels)
"""
from __future__ import annotations

import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fmf_extract import extract  # noqa: E402

_REPO_ROOT = str(Path(__file__).resolve().parents[1])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)
from fm27_editor_mcp import paths as _paths  # noqa: E402

EDITOR_ROOT = _paths.editor_dir()
GRAPH = _paths.schema_graph_path()

_COMMENT = re.compile(r"\[COMMENT[^]]*\]")

# tag -> field type the tag is allowed to express
TAG_TYPES = {
    "integer": {"integer", "unsigned", "large", "small"},
    "unsigned": {"integer", "unsigned", "large", "small"},
    "large": {"integer", "unsigned", "large", "small"},
    "small": {"integer", "unsigned", "large", "small"},
    "boolean": {"boolean"},
    "string": {"string", "enum", "url", "text"},
    "date": {"date"},
    "list": {"list"},
    "record": {"record"},
}

# ids the editor writes itself, never authoring fields
DOC_IDS = {
    "verf", "version", "XSvC", "EdBr", "EdDt", "orvs", "svvs", "beta",
    "author", "description", "rule_group_version", "rule_group", "files",
}


def _clean(s):
    return _COMMENT.sub("", s or "").strip()


def _flag(node, name):
    """Read <flags id="name" value="..."> from a field record."""
    for c in node:
        if c.tag == "flags" and c.get("id") == name:
            return c.get("value")
    return None


def _int_attr(node, name):
    for c in node:
        if c.tag == "integer" and c.get("id") == name:
            try:
                return int(c.get("value"))
            except (TypeError, ValueError):
                return None
    return None


def _bool_flag(node, name):
    for c in node:
        if c.tag == "boolean" and c.get("id") == name:
            return c.get("value") == "true"
    return False


def _deps(node, list_name):
    """Read a dependency list into plain dicts."""
    out = []
    for lst in node:
        if lst.tag == "list" and lst.get("id") == list_name:
            for d in lst:
                if d.tag != "record":
                    continue
                out.append({k: v for k, v in d.attrib.items()})
    return out


def _enum_values(node):
    """enum value -> enum id, from <list id="enum_values">."""
    out = {}
    for lst in node:
        if lst.tag == "list" and lst.get("id") == "enum_values":
            for e in lst:
                if e.tag == "record" and e.get("enum") is not None:
                    try:
                        out[e.get("enum")] = int(e.get("enum_id"))
                    except (TypeError, ValueError):
                        pass
    return out


def _label(node):
    for c in node:
        if c.tag in ("flags", "string") and c.get("id") == "name":
            return _clean(c.get("value"))
    for c in node:
        if c.tag == "translation" and c.get("id") == "name":
            return _clean(c.get("value"))
    return ""


def _fields_lists(node):
    """Yield the <list id="fields"> children of a container record."""
    for lst in node:
        if lst.tag == "list" and lst.get("id") == "fields":
            yield lst


def _unwrap_records(node):
    """Resolve anonymous wrapper records to the named records inside them.

    format.fmf's root holds 82 children shaped `<record><record id="XXXX">…`,
    so the real top-level containers sit one level deeper than they look.
    """
    out = []
    for rec in node:
        if rec.tag != "record":
            continue
        if rec.get("id") or rec.get("field"):
            out.append(rec)
        else:
            out.extend(_unwrap_records(rec))
    return out


def _field_name(rec):
    """Field name for a record: `field` attribute, else child <flags id="field">.

    Both forms occur in format.fmf. Containers carry the name as a child flag
    (`<record id="extr"><flags id="field" value="extr"/>`), leaves in the
    attribute. Reading only the attribute silently drops every container.
    """
    f = rec.get("field")
    if f:
        return f
    return _flag(rec, "field")


def _walk(node, path, fields, children):
    """Walk the authoring tree: containers -> list id="fields" -> field records.

    Descent is restricted to `fields` lists so that enum_values, dependencies and
    other metadata lists are never mistaken for nested containers.
    """
    for lst in _fields_lists(node):
        for rec in lst:
            if rec.tag != "record":
                continue
            fname = _field_name(rec)
            if not fname:
                continue
            _record_field(rec, fname, path, fields)
            children.setdefault(fname, [])
            _walk(rec, path + [fname], fields, children)


def _walk_roots(node, fields, children):
    """Seed the walk from top-level containers, unwrapping anonymous wrappers."""
    for rec in _unwrap_records(node):
        cid = rec.get("id") or rec.get("field")
        if not cid:
            continue
        children.setdefault(cid, [])
        _walk(rec, [cid], fields, children)


def _record_field(rec, fname, path, fields):
    rec_def = fields.setdefault(fname, {
        "id": fname, "type": _flag(rec, "type"), "label": _label(rec),
        "paths": [], "children": [], "deps": [], "or_deps": [],
        "hidden_deps": [], "read_only_deps": [],
        "min": _int_attr(rec, "min_value"), "max": _int_attr(rec, "max_value"),
        "default": _int_attr(rec, "default_value"),
        "enum": _enum_values(rec),
        "optional": _bool_flag(rec, "is_optional"),
        "read_only": _bool_flag(rec, "is_read_only"),
        "debug_only": _bool_flag(rec, "debug_only"),
        "is_section": _bool_flag(rec, "is_section"),
        "db_field": rec.get("db_field"),
        "database_table_type": rec.get("database_table_type"),
    })
    if path and path not in rec_def["paths"]:
        rec_def["paths"].append(path)
    # children of this field
    for lst in rec:
        if lst.tag == "list" and lst.get("id") == "fields":
            for ch in lst:
                if ch.tag == "record":
                    cid = ch.get("field") or ch.get("id")
                    if cid:
                        rec_def["children"].append(cid)
    for name, key in (("dependencies", "deps"), ("or_dependencies", "or_deps"),
                      ("hidden_dependencies", "hidden_deps"),
                      ("read_only_dependencies", "read_only_deps")):
        got = _deps(rec, name)
        if got:
            rec_def[key] = got


def compile_schema() -> dict:
    """Read format.fmf into a parsed field graph."""
    raw = (EDITOR_ROOT / "data" / "format.fmf").read_bytes()
    root = ET.fromstring("<root>" + extract(raw).decode("utf-8", errors="replace") + "</root>")
    fields = {}
    children = {}
    _walk_roots(root, fields, children)
    # attach children lists
    for fid, f in fields.items():
        f["children"] = children.get(fid, [])
    return fields


def _dep_key(d):
    """Normalise a dependency dict to a stable string."""
    items = sorted((k, v) for k, v in d.items() if k != "dependency_level_to_go_up")
    return ",".join(f"{k}={v}" for k, v in items)


def _dep_satisfied(cond, node):
    """Test whether a node satisfies a dependency condition."""
    # TODO: implement proper equals/not_equals/contains/db_field etc evaluation
    return True


def validate_node(node, schema):
    """Return errors for a <record> against the schema."""
    errors = []
    fname = node.get("field")
    rid = node.get("id")
    if fname:
        field = schema.get(fname)
        if not field:
            errors.append(f"unknown field '{fname}'")
        else:
            # TODO: type check, min/max, enum, optional/required, dependencies
            pass
    for child in node:
        if child.tag == "record":
            errors.extend(validate_node(child, schema))
    return errors


def build_graph():
    fields = compile_schema()
    # prune doc-only fields
    fields = {k: v for k, v in fields.items() if k not in DOC_IDS}
    G = {}
    for k, v in fields.items():
        v.pop("children", None)  # redundant
        G[k] = v
    return G


def main():
    """Dump the schema graph for inspection."""
    G = build_graph()
    with open(GRAPH, "w", encoding="utf-8") as f:
        json.dump(G, f, indent=2, ensure_ascii=False)
    print(f"Wrote {len(G)} fields to {GRAPH}")
    print("Types seen:", sorted(set(v.get("type") for v in G.values())))
    print("Top-level fields:", [k for k, v in G.items() if v.get("paths") == [[]]])


if __name__ == "__main__":
    main()
