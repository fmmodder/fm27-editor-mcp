#!/usr/bin/env python3
"""CLI: list editor data. Usage: python3 scripts/list.py [editor|game|both]"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fm27_editor_mcp import fm_tools

which = sys.argv[1] if len(sys.argv) > 1 else "both"
print(json.dumps(fm_tools.list_editor_data(which), indent=2))
