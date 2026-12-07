#!/usr/bin/env python3
"""Field dictionary: what each editor field is, and what setting it does.

Semantics come from the editor's own metadata in `data/format.fmf`:

  <translation id="name">   the label shown in the UI
  <translation id="hint">   the tooltip explaining the field to an author
  <list id="enum_values">   every permitted value, each with its own label

That makes this dictionary developer-written rather than inferred. Nothing here
is guessed from the field id, which is a four-case code with no meaning on its own.

Three things it gives you:

  1. A per-container listing. Every field in a container, in schema order, with
     its label, tooltip, type, range, enum values and the rules that gate it.
  2. A resolver. Give it a fuzzy term and it searches labels and tooltips for
     the real field, which is how an invented id gets replaced with a real one.
  3. An undocumented list. Fields with neither label nor tooltip are the ones
     nothing explains: suspects for inert or vestigial.

Usage:
    python3 field_dictionary.py --container natn
    python3 field_dictionary.py --resolve chairperson
    python3 field_dictionary.py --undocumented
    python3 field_dictionary.py --markdown ../../probe/field_dictionary.md
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fmf_tree  # noqa: E402


def describe(node: dict) -> dict:
    """One field with its semantics, without the tree plumbing."""
    return {
        "field": node["name"],
        "label": node["label"],
        "hint": node["hint"],
        "type": node["type"],
        "min": node["min"],
        "max": node["max"],
        "default": node["default"] if node["default"] is not None else node["default_flag"] or node["default_str"],
        "optional": node["optional"],
        "read_only": node["read_only"],
        "debug_only": node["debug_only"],
        "enum": {k: v for k, v in sorted(node["enum"].items(), key=lambda kv: kv[1])},
        "database_table_type": node["database_table_type"],
        "path": node["path"],
        "deps": node.get("deps", []),
        "or_deps": node.get("or_deps", []),
        "hidden": node.get("hidden", []),
        "read_only_deps": node.get("read_only", []),
    }


def container_dictionary(name: str, tree: dict) -> dict | None:
    """Every field in one container, in schema order."""
    for c in tree["containers"]:
        if c["name"] != name:
            continue
        out = []

        def walk(node, prefix):
            for ch in node["children"]:
                if ch["children"] or ch["anonymous"]:
                    name = ch["label"] or ch["name"]
                    out.append({"section": name, "anonymous": ch["anonymous"],
                                "prefix": prefix})
                    walk(ch, prefix + [name])
                else:
                    d = describe(ch)
                    d["section_path"] = prefix
                    out.append(d)
                    # a list's real content is its row layout, so the columns
                    # belong in the listing rather than being left implicit
                    for col in ch.get("list_columns", []):
                        c = describe(col)
                        c["section_path"] = prefix
                        c["list_column_of"] = ch["name"]
                        out.append(c)

        walk(c, [])
        return {"container": name, "label": c["label"], "hint": c["hint"], "fields": out}
    return None


def resolve(term: str, tree: dict, limit: int = 25) -> list[dict]:
    """Find fields whose label or hint matches a term, best matches first.

    Each result is tagged `kind`: `field` for an authoring field or list column,
    `enum_value` for a permitted value of an enum. The two are different things
    and only the first may appear as an `id=`.
    """
    t = term.lower()
    idx = fmf_tree.flatten(tree)
    evs = fmf_tree.enum_value_index(tree)
    scored = []
    for name, nodes in idx.items():
        for n in nodes:
            score = 0
            low_label = n["label"].lower()
            low_hint = n["hint"].lower()
            if t == name.lower():
                score += 100
            if t == low_label:
                score += 90
            if t in low_label:
                score += 60 if low_label.startswith(t) else 30
            if t in low_hint:
                score += 15
            if t in name.lower():
                score += 10
            if score:
                d = describe(n)
                d["kind"] = "enum_value" if n["type"] == "enum" and name in evs else "field"
                scored.append((score, d))
    for name, entries in evs.items():
        low = name.lower()
        if t == low:
            score = 95
        elif t in low:
            score = 55 if low.startswith(t) else 25
        else:
            continue
        for e in entries:
            scored.append((score, {
                "field": name, "label": e["label"], "type": "enum_value",
                "hint": f"permitted value {e['enum_id']} of the enum owned by {e['owner']}",
                "min": None, "max": None, "default": None, "optional": None,
                "read_only": None, "debug_only": None, "enum": {}, "database_table_type": None,
                "path": [e["owner"]], "deps": [], "or_deps": [], "hidden": [], "read_only_deps": [],
                "kind": "enum_value", "enum_id": e["enum_id"],
            }))
    scored.sort(key=lambda s: (-s[0], s[1]["field"]))
    return [s[1] for s in scored[:limit]]


def undocumented(tree: dict) -> list[dict]:
    """Fields with neither a label nor a hint: nothing describes them."""
    idx = fmf_tree.flatten(tree)
    out = []
    for nodes in idx.values():
        for n in nodes:
            if n["anonymous"]:
                continue
            if not n["label"] and not n["hint"]:
                out.append({"field": n["name"], "type": n["type"], "path": n["path"]})
    return out


def coverage(tree: dict) -> dict:
    idx = fmf_tree.flatten(tree)
    all_d = [n for ns in idx.values() for n in ns if not n["anonymous"]]
    return {
        "declarations": len(all_d),
        "with_label": sum(1 for n in all_d if n["label"]),
        "with_hint": sum(1 for n in all_d if n["hint"]),
        "with_enum": sum(1 for n in all_d if n["enum"]),
        "bare": sum(1 for n in all_d if not n["label"] and not n["hint"]),
    }


def to_markdown(tree: dict) -> str:
    """Full dictionary as markdown, one section per container."""
    lines = ["# FM27 editor field dictionary", ""]
    cov = coverage(tree)
    lines += [
        "Semantics taken from the editor's own labels and tooltips in `format.fmf`.",
        "",
        "| | |",
        "|---|---|",
        f"| field declarations | {cov['declarations']} |",
        f"| with a label | {cov['with_label']} |",
        f"| with a tooltip | {cov['with_hint']} |",
        f"| with an enum | {cov['with_enum']} |",
        f"| undocumented | {cov['bare']} |",
        "",
        "Field ids are internal codes. The label is the name shown in the editor and",
        "the tooltip is the editor's own explanation. Types, ranges and gates come from",
        "the schema and are enforced by `tools/fmf_tree.py --check`.",
        "",
    ]
    for c in tree["containers"]:
        d = container_dictionary(c["name"], tree)
        lines.append(f"## {c['name']} — {c['label'] or '(no label)'}")
        if c["hint"]:
            lines.append(f"> {c['hint']}")
        lines.append("")
        section = None
        for f in d["fields"]:
            if "section" in f:
                section = f
                lines.append(f"### {f['section']}")
                lines.append("")
                continue
            bits = [f"`{f['field']}` — **{f['label'] or '(no label)'}**"]
            if f.get("list_column_of"):
                bits.insert(0, "  ·")
            meta = []
            if f["type"]:
                meta.append(f["type"])
            if f["min"] is not None or f["max"] is not None:
                meta.append(f"range {f['min']}..{f['max']}")
            if f["default"] is not None:
                meta.append(f"default {f['default']}")
            if f["optional"]:
                meta.append("optional")
            if f["read_only"]:
                meta.append("read-only")
            if f["database_table_type"]:
                meta.append(f"FK->{f['database_table_type']}")
            if meta:
                bits.append(f"— _({', '.join(meta)})_")
            lines.append(" ".join(bits))
            if f["hint"]:
                lines.append(f"  > {f['hint']}")
            if f["enum"]:
                vals = ", ".join(f"`{k}`={v}" for k, v in f["enum"].items())
                lines.append(f"  values: {vals}")
            for dep in f["deps"]:
                lines.append(f"  gate: {json.dumps(dep)}")
            for dep in f["or_deps"]:
                lines.append(f"  gate(any): {json.dumps(dep)}")
            lines.append("")
        if section:
            pass
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--container")
    ap.add_argument("--resolve")
    ap.add_argument("--undocumented", action="store_true")
    ap.add_argument("--coverage", action="store_true")
    ap.add_argument("--markdown")
    a = ap.parse_args()

    tree = fmf_tree.load_tree()
    if a.container:
        print(json.dumps(container_dictionary(a.container, tree), indent=2))
    if a.resolve:
        print(json.dumps(resolve(a.resolve, tree), indent=2))
    if a.undocumented:
        u = undocumented(tree)
        print(json.dumps(u[:200], indent=2))
        print(f"\n{len(u)} undocumented declarations", file=sys.stderr)
    if a.coverage:
        print(json.dumps(coverage(tree), indent=2))
    if a.markdown:
        p = Path(a.markdown)
        p.write_text(to_markdown(tree), encoding="utf-8")
        print(f"wrote {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
