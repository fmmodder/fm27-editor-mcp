"""Tests for cross-platform paths, CLI subcommands, and L2.5 semantic verification."""
from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT))

import pyramid_compiler  # noqa: E402
from fm27_editor_mcp import paths, server  # noqa: E402

HAS_BASE_DB = (paths.base_db_dir() / "lang_db.dat").is_file()
EXAMPLE_NC = ROOT / "examples" / "new_caledonia" / "pyramid.json"


class TestCrossPlatformPaths(unittest.TestCase):
    def test_env_overrides_all_paths(self):
        env = {
            "FM27_STEAM_DIR": "/tmp/fake-steam",
            "FM27_GAME_DIR": "/tmp/fake-game",
            "FM27_EDITOR_DIR": "/tmp/fake-editor",
            "FM27_GAME_DATA_DIR": "/tmp/fake-game-data",
            "FM27_EDITOR_DATA_DIR": "/tmp/fake-editor-data",
            "FM27_CACHE_DIR": "/tmp/fake-cache",
        }
        with mock.patch.dict(os.environ, env, clear=False):
            self.assertEqual(paths.steam_dir(), Path("/tmp/fake-steam"))
            self.assertEqual(paths.game_dir(), Path("/tmp/fake-game"))
            self.assertEqual(paths.editor_dir(), Path("/tmp/fake-editor"))
            self.assertEqual(paths.game_data_dir(), Path("/tmp/fake-game-data"))
            self.assertEqual(paths.editor_data_dir(), Path("/tmp/fake-editor-data"))
            self.assertEqual(paths.cache_dir(), Path("/tmp/fake-cache"))
            self.assertEqual(paths.db_index_path(), Path("/tmp/fake-cache/db_index.sqlite"))
            self.assertEqual(paths.plans_dir(), Path("/tmp/fake-cache/plans"))

    def test_cli_status_returns_zero(self):
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = server.main(["status"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertIn("caches", data)


@unittest.skipUnless(HAS_BASE_DB and EXAMPLE_NC.exists(), "FM27 base database or example missing")
class TestSemanticVerificationL25(unittest.TestCase):
    def _load_example(self) -> dict:
        return json.loads(EXAMPLE_NC.read_text(encoding="utf-8"))

    def test_example_new_caledonia_passes_and_resolves_named_cup_source(self):
        res = pyramid_compiler.compile_bundle(EXAMPLE_NC)
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["semantic_check"]["ok"], res["semantic_check"])
        self.assertEqual(res["semantic_check"]["division_counts"]["8457145"]["effective"], 10)
        # Named tier 2 comp in cup team_sources resolved to minted DBID
        self.assertIn("New Caledonia Ligue 2 [MCP]", res["xml"])

    def test_catches_base_db_division_overflow_11_vs_10(self):
        cfg = self._load_example()
        # Drop the move-out of FC Gaitcha (432913) -> Super Ligue has 11 clubs instead of 10!
        cfg["entities"] = [e for e in cfg["entities"] if e.get("dbid") != 432913]
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "overflow.json"
            p.write_text(json.dumps(cfg), encoding="utf-8")
            with self.assertRaises(ValueError) as ctx:
                pyramid_compiler.compile_bundle(p)
            msg = str(ctx.exception)
            self.assertIn("requires 10 teams, effective count is 11", msg)
            self.assertIn("432913", msg)

    def test_catches_under_supplied_cup_team_sources(self):
        cfg = self._load_example()
        # Remove team_sources -> defaults to 16 teams from 10-team Tier 1!
        cfg["cups"][0].pop("team_sources", None)
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "bad_cup.json"
            p.write_text(json.dumps(cfg), encoding="utf-8")
            with self.assertRaises(ValueError) as ctx:
                pyramid_compiler.compile_bundle(p)
            self.assertIn("requires 16 teams", str(ctx.exception))
            self.assertIn("at most 10", str(ctx.exception))

    def test_catches_pro_rel_mismatch(self):
        cfg = self._load_example()
        cfg["tiers"][0]["relegation_places"] = 3  # lower tier has promotion_places = 2
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "bad_prorel.json"
            p.write_text(json.dumps(cfg), encoding="utf-8")
            with self.assertRaises(ValueError) as ctx:
                pyramid_compiler.compile_bundle(p)
            self.assertIn("pro/rel", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
