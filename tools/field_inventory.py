#!/usr/bin/env python3
"""Build the complete FM27 field inventory from the game's live schemas.

Two authoritative sources, both parsed from the shipped FM27 archives (no stale
dumps, no regex over nested XML):

  shared/data/editor.fmf  33 real database tables (via tools/db_schema.py):
                          field types, integer bounds, resolved enums, engine-
                          builtin enum flags, foreign-key target tables, nested
                          list_fields, read-only/optional flags, packed u32 IDs.
  data/format.fmf         authoring tree (via tools/fmf_tree.py): every rules
                          XML field id with all declared types, container paths,
                          bounds, defaults, resolved enum tokens/labels, and
                          dependencies.

Writes probe/field_inventory.json (machine) and probe/FIELD_INVENTORY.md (human).

    python3 tools/field_inventory.py
    python3 tools/field_inventory.py --table city
    python3 tools/field_inventory.py --rule number_rounds
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import db_schema  # noqa: E402
import fmf_tree  # noqa: E402

_REPO_ROOT = str(Path(__file__).resolve().parents[1])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)
from fm27_editor_mcp import paths as _paths  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
PROBE = _paths.cache_dir()

REFERENCE_TYPES = {
    "database_record_unique_id",
    "database_record_list",
}

NUMERIC_TYPES = {"integer", "cash", "real", "attribute", "unsigned", "float"}


def load() -> tuple[dict, dict]:
    db = db_schema.build()
    tree = fmf_tree.load_tree()
    return db, tree


def _build_xml_fields(tree: dict) -> dict[str, dict]:
    """Aggregate every field declaration in the live format.fmf authoring tree."""
    flat = fmf_tree.flatten(tree)
    out: dict[str, dict] = {}
    for name, nodes in sorted(flat.items()):
        if name.startswith("#section"):
            continue
        types: list[str] = []
        containers: list[str] = []
        labels: list[str] = []
        target_tables: list[str] = []
        lows: list[int] = []
        highs: list[int] = []
        enum_tokens: dict[str, int] = {}
        enum_labels: dict[str, int] = {}
        enum_builtin = False
        has_deps = False
        defaults: list = []

        for nd in nodes:
            if nd.get("type") and nd["type"] not in types:
                types.append(nd["type"])
            if nd.get("path") and nd["path"][0] not in containers:
                containers.append(nd["path"][0])
            if nd.get("label") and nd["label"] not in labels:
                labels.append(nd["label"])
            if nd.get("database_table_type") and nd["database_table_type"] not in target_tables:
                target_tables.append(nd["database_table_type"])
            if nd.get("min") is not None:
                lows.append(nd["min"])
            if nd.get("max") is not None:
                highs.append(nd["max"])
            if nd.get("enum_tokens"):
                enum_tokens.update(nd["enum_tokens"])
            if nd.get("enum"):
                enum_labels.update(nd["enum"])
            if nd.get("enum_builtin"):
                enum_builtin = True
            if nd.get("deps") or nd.get("or_deps") or nd.get("hidden") or nd.get("read_only"):
                has_deps = True
            for dk in ("default", "default_flag", "default_str", "default_bool"):
                if nd.get(dk) is not None and nd[dk] not in defaults:
                    defaults.append(nd[dk])

        rec: dict = {
            "type": types[0] if types else "",
            "types": types,
            "label": labels[0] if labels else "",
            "containers": containers,
            "declarations": len(nodes),
        }
        if lows or highs:
            rec["min"] = min(lows) if lows else None
            rec["max"] = max(highs) if highs else None
        if defaults:
            rec["default"] = defaults[0]
        if enum_tokens or enum_labels:
            rec["enum_tokens"] = enum_tokens
            rec["enum"] = enum_labels
        elif enum_builtin:
            rec["enum_builtin"] = True
        if target_tables:
            rec["references"] = target_tables[0] if len(target_tables) == 1 else target_tables
        if has_deps:
            rec["has_dependencies"] = True
        out[name] = rec
    return out


def build(db: dict, tree: dict) -> dict:
    tables_out: dict[str, dict] = {}
    type_ids = db.get("table_type_ids") or {}

    for table, spec in db.get("tables", {}).items():
        if table == "list_item":
            continue
        fields_out: dict[str, dict] = {}
        for name, definition in spec.items():
            if not isinstance(definition, dict):
                continue
            rec: dict = {
                "field": name,
                "label": definition.get("label") or "",
                "type": definition.get("type") or "",
                "property": definition.get("property"),
                "optional": bool(definition.get("is_optional")),
                "read_only": bool(definition.get("is_read_only")),
                "client_only": bool(definition.get("is_client_field")),
                "language_field": bool(definition.get("is_language_field")),
            }
            if definition.get("min") is not None or definition.get("max") is not None:
                rec["min"] = definition.get("min")
                rec["max"] = definition.get("max")
            if definition.get("default") is not None:
                rec["default"] = definition["default"]
            if definition.get("enum_values"):
                rec["enum"] = {
                    "values": definition["enum_values"],
                    "slugs": definition.get("enum_slugs") or {},
                }
            elif definition.get("enum_builtin"):
                rec["enum_builtin"] = True
            if definition.get("target_table"):
                rec["references"] = definition["target_table"]
            if definition.get("list_fields"):
                rec["list_fields"] = list(definition["list_fields"])
            fields_out[name] = rec

        tables_out[table] = {
            "field_count": len(fields_out),
            "table_type_id": type_ids.get(table),
            "fields": fields_out,
        }

    xml_fields = _build_xml_fields(tree)
    xml_enums = fmf_tree.enum_value_index(tree)

    return {
        "sources": {
            "database": "shared/data/editor.fmf (format/database/*.xml) -> probe/db_schema.json",
            "rules": "data/format.fmf -> tools/fmf_tree.py",
        },
        "tables": tables_out,
        "xml_fields": xml_fields,
        "xml_enum_tokens": len(xml_enums),
        "totals": _totals(tables_out, xml_fields),
    }


def _totals(tables: dict, xml_fields: dict) -> dict:
    out: dict = {
        "tables": len(tables),
        "tables_with_type_id": sum(1 for s in tables.values() if s["table_type_id"] is not None),
        "db_fields": 0,
        "with_label": 0,
        "with_bounds": 0,
        "with_enum": 0,
        "with_enum_builtin": 0,
        "with_reference": 0,
        "optional": 0,
        "read_only": 0,
        "numeric": 0,
        "xml_fields": len(xml_fields),
        "xml_with_bounds": sum(1 for f in xml_fields.values() if "min" in f or "max" in f),
        "xml_with_enum": sum(1 for f in xml_fields.values() if "enum_tokens" in f),
        "xml_with_dependencies": sum(1 for f in xml_fields.values() if f.get("has_dependencies")),
    }
    types: dict[str, int] = {}
    for spec in tables.values():
        for rec in spec["fields"].values():
            out["db_fields"] += 1
            if rec["label"]:
                out["with_label"] += 1
            if "min" in rec or "max" in rec:
                out["with_bounds"] += 1
            if "enum" in rec:
                out["with_enum"] += 1
            if rec.get("enum_builtin"):
                out["with_enum_builtin"] += 1
            if "references" in rec:
                out["with_reference"] += 1
            if rec["optional"]:
                out["optional"] += 1
            if rec["read_only"]:
                out["read_only"] += 1
            if rec["type"] in NUMERIC_TYPES:
                out["numeric"] += 1
            types[rec["type"]] = types.get(rec["type"], 0) + 1
    out["by_type"] = dict(sorted(types.items(), key=lambda kv: -kv[1]))
    return out


def markdown(inv: dict) -> str:
    t = inv["totals"]
    lines = [
        "# FM27 field inventory",
        "",
        "Generated by `tools/field_inventory.py` from live `editor.fmf` and `format.fmf`. "
        "Do not hand-edit: rerun the tool.",
        "",
        "## Sources",
        "",
        "- database fields: `shared/data/editor.fmf` (`format/database/*.xml` + `format/db enums.xml`)",
        "- rules authoring schema: `data/format.fmf` via `tools/fmf_tree.py`",
        "",
        "## Totals",
        "",
        "| measure | count |",
        "|---|---|",
        f"| database tables (real, excluding UI/list_item) | {t['tables']} |",
        f"| database tables with table_type_id | {t['tables_with_type_id']} |",
        f"| database fields | {t['db_fields']} |",
        f"| DB fields with a human label | {t['with_label']} |",
        f"| DB fields with integer bounds | {t['with_bounds']} |",
        f"| DB fields with resolved enum ladder | {t['with_enum']} |",
        f"| DB fields with engine-builtin enum | {t['with_enum_builtin']} |",
        f"| DB fields referencing another record | {t['with_reference']} |",
        f"| rules XML field ids | {t['xml_fields']} |",
        f"| rules XML fields with bounds | {t['xml_with_bounds']} |",
        f"| rules XML fields with resolved enums | {t['xml_with_enum']} |",
        f"| rules XML fields with dependencies | {t['xml_with_dependencies']} |",
        "",
        "## Tables",
        "",
        "| table | type id | fields | bounds | enums | builtin enums | references |",
        "|---|---|---|---|---|---|---|",
    ]
    rows = sorted(inv["tables"].items(), key=lambda kv: -kv[1]["field_count"])
    for name, spec in rows:
        fields = spec["fields"].values()
        lines.append("| %s | %s | %d | %d | %d | %d | %d |" % (
            name,
            "" if spec["table_type_id"] is None else spec["table_type_id"],
            spec["field_count"],
            sum(1 for f in fields if "min" in f or "max" in f),
            sum(1 for f in fields if "enum" in f),
            sum(1 for f in fields if f.get("enum_builtin")),
            sum(1 for f in fields if "references" in f),
        ))
    lines += [
        "",
        "## What this does not tell you",
        "",
        "It says a field exists, what type it is, what values are legal, and which",
        "siblings gate it. It says nothing about what a field does to the match or",
        "season simulation. Semantics come from experiment and live in",
        "`probe/field_semantics.md`.",
        "",
    ]
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--table", default="", help="print one DB table's fields")
    ap.add_argument("--rule", default="", help="print one rules XML field")
    args = ap.parse_args()

    db, tree = load()
    inv = build(db, tree)
    t = inv["totals"]

    assert t["db_fields"] > 2000, t
    assert t["tables"] >= 30, t
    assert "list_item" not in inv["tables"]

    (PROBE / "field_inventory.json").write_text(
        json.dumps(inv, indent=1), encoding="utf-8")
    (PROBE / "FIELD_INVENTORY.md").write_text(markdown(inv), encoding="utf-8")

    if args.table:
        spec = inv["tables"].get(args.table)
        if not spec:
            sys.exit("no table %r; have: %s" % (args.table, ", ".join(sorted(inv["tables"]))))
        print("%s: %d fields (type id %s)" % (args.table, spec["field_count"], spec["table_type_id"]))
        for name, f in spec["fields"].items():
            bits = [f["type"]]
            if "min" in f or "max" in f:
                bits.append("range %s..%s" % (f.get("min"), f.get("max")))
            if "enum" in f:
                bits.append("%d enum values" % len(f["enum"]["values"]))
            elif f.get("enum_builtin"):
                bits.append("engine-builtin enum")
            if "references" in f:
                bits.append("-> %s" % f["references"])
            if f["read_only"]:
                bits.append("read-only")
            print("  %-6s %-34s %s" % (name, f["label"][:34], ", ".join(bits)))
        return 0

    if args.rule:
        spec = inv["xml_fields"].get(args.rule)
        if not spec:
            sys.exit("no rules field %r" % args.rule)
        print(json.dumps(spec, indent=2))
        return 0

    print("tables: %d   database fields: %d (enums: %d resolved, %d builtin)   rules fields: %d (bounds: %d, enums: %d, deps: %d)"
          % (t["tables"], t["db_fields"], t["with_enum"], t["with_enum_builtin"],
             t["xml_fields"], t["xml_with_bounds"], t["xml_with_enum"],
             t["xml_with_dependencies"]))
    print("wrote probe/field_inventory.json and probe/FIELD_INVENTORY.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
