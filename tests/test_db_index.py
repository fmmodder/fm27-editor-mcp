"""Tests for tools/db_index.py (base DB extraction, division indexing, & free-ID resolution)."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT))

import db_index  # noqa: E402
from fm27_editor_mcp import paths, registry  # noqa: E402

HAS_BASE_DB = (paths.base_db_dir() / "lang_db.dat").is_file()


class TestDbIndex(unittest.TestCase):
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
