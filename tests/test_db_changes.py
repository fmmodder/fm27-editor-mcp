"""Tests for tools/db_schema.py and tools/db_changes_compiler.py."""
from __future__ import annotations

import random
import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

sys.path.insert(0, str(ROOT))
import db_changes_compiler as dcc  # noqa: E402
import db_schema  # noqa: E402
from fm27_editor_mcp import paths  # noqa: E402

HAS_FM27 = paths.editor_fmf_path().is_file() and (paths.base_db_dir() / "lang_db.dat").is_file()


@unittest.skipUnless(paths.editor_fmf_path().is_file(), "FM27 editor.fmf not installed")
class TestDbSchema(unittest.TestCase):
    def test_editor_fmf_enums_parsed(self):
        club = db_schema.get_table("club")
        self.assertEqual(club["Cprs"]["enum_slugs"]["professional"], 1)
        self.assertEqual(club["Cprs"]["enum_slugs"]["semi_professional"], 2)
        self.assertEqual(club["Cprs"]["enum_slugs"]["amateur"], 3)
        self.assertEqual(club["Cown"]["enum_slugs"]["member_owned_no_elections_ltd"], 4)
        self.assertEqual(club["Chti"]["enum_slugs"]["chairperson"], 1)

        stad = db_schema.get_table("stad")
        self.assertEqual(stad["Spty"]["enum_slugs"]["grass"], 1)
        self.assertEqual(stad["Soty"]["enum_slugs"]["club"], 1)


@unittest.skipUnless(HAS_FM27, "FM27 base DB / editor.fmf not installed")
class TestDbChangesCompiler(unittest.TestCase):
    def test_create_chain_city_stadium_comp_club(self):
        compiler = dcc.DbChangesCompiler(rng=random.Random(7))
        xml, mapping = compiler.compile_xml(
            [
                {
                    "table": "city",
                    "mode": "create",
                    "nation": "North Korea",
                    "attrs": {
                        "name": "Test City X",
                        "nation": "North Korea",
                        "latitude": 39.01,
                        "longitude": 125.75,
                    },
                },
                {
                    "table": "stadium",
                    "mode": "create",
                    "nation": "North Korea",
                    "attrs": {
                        "name": "Test Ground X",
                        "city": "Test City X",
                        "capacity": 12000,
                        "pitch_type": "grass",
                    },
                },
                {
                    "table": "comp",
                    "mode": "create",
                    "nation": "North Korea",
                    "attrs": {
                        "name": "Test Regional North",
                        "nation": "North Korea",
                        "level": 4,
                    },
                },
                {
                    "table": "club",
                    "mode": "create",
                    "nation": "North Korea",
                    "attrs": {
                        "name": "Test Club X",
                        "short_name": "Club X",
                        "nation": "North Korea",
                        "city": "Test City X",
                        "stadium": "Test Ground X",
                        "division": "Test Regional North",
                        "status": "professional",
                        "owner_type": "member_owned_no_elections_ltd",
                        "chairperson_title": "chairperson",
                        "reputation": 2500,
                        "balance_gbp": 150000,
                        "shirt_fg": "navy",
                        "shirt_bg": "#FFFFFF",
                        "stop_outside_takeovers": True,
                    },
                },
            ]
        )
        root = ET.fromstring(xml)
        recs = root.findall("record")
        # 4 ADDR create records + 4 city + 4 stadium + 3 comp + 14 club attrs = 29 records
        self.assertEqual(len(recs), 29)

        # Verify ADDR creation records + cross-batch FK resolution
        city_dbid, city_uid = mapping["city"]["Test City X"]
        stad_dbid, stad_uid = mapping["stadium"]["Test Ground X"]
        comp_dbid, comp_uid = mapping["comp"]["Test Regional North"]
        club_dbid, club_uid = mapping["club"]["Test Club X"]

        # Verify uid = (rdui << 32) | dbid and DBID != rdui for new rows
        self.assertEqual(club_uid & 0xFFFFFFFF, club_dbid)
        self.assertNotEqual(club_uid >> 32, club_dbid)

        # Verify FK wrappers match proven tags
        city_refs = root.findall(".//large[@id='city']")
        stad_refs = root.findall(".//large[@id='stad']")
        comp_refs = root.findall(".//large[@id='competition']")
        self.assertEqual(len(city_refs), 2)  # stadium.Scti + club.Ccty
        self.assertTrue(all(r.get("value") == str(city_uid) for r in city_refs))
        self.assertEqual(stad_refs[0].get("value"), str(stad_uid))
        self.assertEqual(comp_refs[0].get("value"), str(comp_uid))

    def test_update_shipped_club_resolves_from_index(self):
        compiler = dcc.DbChangesCompiler(rng=random.Random(1))
        xml, mapping = compiler.compile_xml(
            [
                {
                    "table": "club",
                    "mode": "update",
                    "match": "April 25 Sports Group",
                    "nation": 129,
                    "attrs": {"reputation": 4000, "status": "professional"},
                }
            ]
        )
        self.assertEqual(mapping["club"]["April 25 Sports Group"][0], 5621797)
        root = ET.fromstring(xml)
        self.assertEqual(len(root.findall("record")), 2)

    def test_rejects_unknown_field_and_bad_enum_and_out_of_bounds(self):
        compiler = dcc.DbChangesCompiler()
        with self.assertRaises(ValueError):
            compiler.compile_xml([{"table": "club", "mode": "update", "dbid": 5621797, "attrs": {"fake_field": 1}}])
        with self.assertRaises(ValueError):
            compiler.compile_xml([{"table": "club", "mode": "update", "dbid": 5621797, "attrs": {"status": "bogus"}}])
        with self.assertRaises(ValueError):
            compiler.compile_xml([{"table": "club", "mode": "update", "dbid": 5621797, "attrs": {"reputation": 99999}}])

    def test_refuses_create_nation_and_natc(self):
        compiler = dcc.DbChangesCompiler()
        for table in ("nation", "natc", "national_team_container"):
            with self.subTest(table=table):
                with self.assertRaisesRegex(ValueError, "allow_add=false"):
                    compiler.compile_xml(
                        [{"table": table, "mode": "create", "attrs": {"name": "Testland"}}]
                    )


if __name__ == "__main__":
    unittest.main()
