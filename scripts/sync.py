#!/usr/bin/env python3
"""CLI: sync .fmf to game folder. Usage: python3 scripts/sync.py NAME.fmf [--overwrite]"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fm27_editor_mcp import fm_tools

name = sys.argv[1]
overwrite = "--overwrite" in sys.argv
print(json.dumps(fm_tools.sync_to_game(name, overwrite=overwrite), indent=2))
