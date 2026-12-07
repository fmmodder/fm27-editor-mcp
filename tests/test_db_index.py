"""Tests for tools/db_index.py (base DB extraction, division indexing, & free-ID resolution)."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT))

import db_index  # noqa: E402
from fm27_editor_mcp import paths, registry  # noqa: E402

HAS_BASE_DB = (paths.base_db_dir() / "lang_db.dat").is_file()


class TestDbIndex(unittest.TestCase):
    def test_default_index_is_bound_to_selected_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, marker in (("a", b"11"), ("b", b"22")):
                base = root / name
                base.mkdir()
                (base / "lang_db.dat").write_bytes(marker)
                (base / "client_db.dat").write_bytes(b"fixture")

            parsers = {name: Mock(return_value=[]) for name in (
                "_parse_nations", "_parse_cities", "_parse_stadiums", "_parse_comps", "_parse_local_regions",
            )}
            parsers.update(
                _read_toc=Mock(return_value={}),
                _read_member=Mock(side_effect=lambda raw, *_: raw),
                _parse_clubs=Mock(side_effect=lambda raw, _: [{"dbid": 7, "rdui": int(raw), "name": "Atlas"}]),
            )
            with patch.multiple(db_index, **parsers), patch.dict(os.environ, {
                "FM27_CACHE_DIR": str(root / "cache"), "FM27_BASE_DB_DIR": str(root / "a"),
            }):
                index = db_index.build()
                self.assertEqual(db_index.get_by_dbid("club", 7)["uid"], (11 << 32) | 7)
                self.assertEqual(db_index.build(), index)
                self.assertEqual(parsers["_parse_clubs"].call_count, 1)

                os.environ["FM27_BASE_DB_DIR"] = str(root / "b")
                with self.assertRaisesRegex(ValueError, "rerun fm27-editor-mcp init"):
                    db_index.get_by_dbid("club", 7)
                with self.assertRaisesRegex(ValueError, "rerun fm27-editor-mcp init"):
                    registry.pack_preflight_country("Atlas")
                self.assertEqual(db_index.build(), index)
                self.assertEqual(db_index.get_by_dbid("club", 7)["uid"], (22 << 32) | 7)

    @unittest.skipUnless(HAS_BASE_DB, "FM27 base database not installed")
    def test_verify_base_db_and_divisions(self):
        res = db_index.verify()
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["premier_league_club_count"], 20)
        self.assertEqual(res["ncl_super_ligue_club_count"], 10)
        self.assertEqual(res["checks"]["england"], "England")
        self.assertEqual(res["checks"]["new_caledonia"], "New Caledonia")
        self.assertEqual(res["checks"]["arsenal"], "Arsenal")

    @unittest.skipUnless(HAS_BASE_DB, "FM27 base database not installed")
    def test_lookup_by_division_dbid(self):
        ncl_clubs = db_index.lookup("club", "", division_dbid=8457145, limit=50)
        self.assertEqual(len(ncl_clubs), 10)
        dbids = {c["dbid"] for c in ncl_clubs}
        self.assertIn(432913, dbids)     # FC Gaitcha
        self.assertIn(85103152, dbids)   # AS Lossi
        self.assertTrue(all(c["division_dbid"] == 8457145 for c in ncl_clubs))

    @unittest.skipUnless(HAS_BASE_DB, "FM27 base database not installed")
    def test_lookup_distinguishes_men_and_women_clubs(self):
        men = db_index.lookup("club", "Arsenal", nation_dbid=765, gender=0)
        women = db_index.lookup("club", "Arsenal", nation_dbid=765, gender=1)
        self.assertTrue(men and all(c["gender"] == 0 for c in men))
        self.assertTrue(women and all(c["gender"] == 1 for c in women))

    @unittest.skipUnless(HAS_BASE_DB, "FM27 base database not installed")
    def test_free_ids_are_strictly_unclaimed(self):
        for etype in ("city", "club", "stadium", "comp", "local_region"):
            ids = db_index.allocate_free_dbids(etype, 3)
            self.assertEqual(len(ids), 3)
            self.assertEqual(len(set(ids)), 3)
            for dbid in ids:
                self.assertIsNone(db_index.get_by_dbid(etype, dbid))
                self.assertGreater(dbid, 2000000000)

    def test_mcp_tools_registered(self):
        names = {t["name"] for t in registry.get_all_tools()}
        self.assertTrue(
            {"db_lookup", "db_free_ids", "db_compile_changes", "pyramid_compile", "compile_fmf", "fmf_inspect"} <= names
        )
        db_lookup_schema = next(t for t in registry.get_all_tools() if t["name"] == "db_lookup")
        self.assertIn("division_dbid", db_lookup_schema["inputSchema"]["properties"])


if __name__ == "__main__":
    unittest.main()
