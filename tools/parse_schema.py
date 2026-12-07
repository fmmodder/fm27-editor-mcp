#!/usr/bin/env python3
"""Parse extracted FM27 editor format.fmf schema: list UI sections + their fields."""
import sys, re, json
import xml.etree.ElementTree as ET
from pathlib import Path


def load(path):
    raw = Path(path).read_bytes().decode("utf-8-sig", errors="replace")
    raw = raw.replace("\r\n", "\n")
    # concatenated <record> roots -> wrap
    return ET.fromstring("<root>" + raw + "</root>")


def norm(t):
    return re.sub(r"\[COMMENT[^\]]*\]", "", (t or "")).strip()


def walk(rec, path=""):
    """Yield every field defined anywhere under rec (incl. list_items)."""
    out = []
    for child in rec.iter("record"):
        if child is rec:
            continue
        fld = child.find("flags[@id='field']")
        if fld is None:
            continue
        name_el = child.find("translation[@id='name']")
        typ = child.find("flags[@id='type']")
        out.append({
            "field": fld.get("value"),
            "type": typ.get("value") if typ is not None else None,
            "label": norm(name_el.get("value")) if name_el is not None else "",
            "optional": child.find("boolean[@id='is_optional']") is not None,
        })
    return out


def main(path, want):
    root = load(path)
    sections = []
    for rec in root:
        if rec.tag != "record":
            continue
        name_el = rec.find("translation[@id='name']")
        label = norm(name_el.get("value")) if name_el is not None else "(unnamed)"
        # collect file_type gates anywhere inside
        gates = {r.get("equals") for r in rec.iter("record") if r.get("field") == "file_type"}
        if want and want not in gates:
            continue
        fields = walk(rec)
        sections.append({"name": label, "gates": sorted(g for g in gates if g), "n_fields": len(fields), "fields": fields})
    return sections


if __name__ == "__main__":
    path, want = sys.argv[1], (sys.argv[2] if len(sys.argv) > 2 else None)
    secs = main(path, want)
    allf = {}
    for s in secs:
        for f in s["fields"]:
            allf.setdefault(f["field"], f)
    print(f"sections matching {want!r}: {len(secs)}")
    print(f"distinct fields: {len(allf)}")
    out_path = Path(sys.argv[3]) if len(sys.argv) > 3 else Path("schema.json")
    out_path.write_text(
        json.dumps({"sections": secs, "fields": allf}, indent=1))
    print(f"wrote {out_path}")
