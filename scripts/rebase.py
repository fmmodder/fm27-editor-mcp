#!/usr/bin/env python3
"""CLI: rebase rules XML to FM27. Usage: python3 scripts/rebase.py in.xml [out.xml]"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fm27_editor_mcp import fm_tools

src = Path(sys.argv[1])
out = fm_tools.rebase_xml(src.read_text())
dst = Path(sys.argv[2]) if len(sys.argv) > 2 else src.with_suffix(".fm27.xml")
dst.write_text(out)
print("wrote", dst)
