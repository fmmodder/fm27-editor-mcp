"""Same bare club name, two genders, two dbids."""
from __future__ import annotations

import random
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

sys.path.insert(0, str(ROOT))
import db_changes_compiler as dcc  # noqa: E402
from fm27_editor_mcp import paths  # noqa: E402

HAS_FM27 = paths.editor_fmf_path().is_file() and (paths.base_db_dir() / "lang_db.dat").is_file()


def _club(gender: int, dbid: int) -> dict:
    return {
        "table": "club",
        "mode": "create",
        "dbid": dbid,
        "gender": gender,
        "nation": 129,
        "attrs": {
            "name": "April 25",
            "short_name": "A25",
            "nation": 129,
            "status": "professional",
            "owner_type": "member_owned_no_elections_ltd",
            "chairperson_title": "chairperson",
        },
    }


class TestGenderScopedFallback(unittest.TestCase):
    def test_womens_update_never_falls_back_to_mens_uid(self):
        schema = {"tables": {"club": {
            "reputation": {"field": "Crep", "type": "integer"},
            "gender": {"field": "PLgn", "type": "integer"},
        }}}
        rows = [{"dbid": 11, "uid": (17 << 32) | 11, "name": "Atlas", "gender": 0}]

        def lookup(entity_type, name, *, gender=None, nation_dbid=None, **kwargs):
            self.assertEqual((entity_type, name), ("club", "Atlas"))
            return [row for row in rows if gender is None or row["gender"] == gender]

        update = {"table": "club", "mode": "update", "match": "Atlas", "gender": 1,
                  "nation": 42, "attrs": {"reputation": 1000}}
        with patch.object(dcc.db_index, "lookup", side_effect=lookup), patch.object(
            dcc.db_index, "get_by_dbid", return_value={"dbid": 42, "uid": 42}
        ):
            with self.assertRaisesRegex(ValueError, "could not uniquely resolve club='Atlas'"):
                dcc.DbChangesCompiler(schema=schema).compile_xml([update])

            female_uid = (18 << 32) | 12
            rows.append({"dbid": 12, "uid": female_uid, "name": "Atlas", "gender": 1})
            xml, _ = dcc.DbChangesCompiler(schema=schema).compile_xml([update])
            uids = ET.fromstring(xml).findall("record/large[@id='db_unique_id']")
            self.assertEqual([int(item.get("value")) for item in uids], [female_uid, female_uid])


@unittest.skipUnless(HAS_FM27, "FM27 base DB / editor.fmf not installed")
class TestGenderNameKey(unittest.TestCase):
    def test_identical_names_keep_distinct_dbids(self):
        compiler = dcc.DbChangesCompiler(rng=random.Random(3))
        xml, _mapping = compiler.compile_xml([
            _club(0, 2000600101),
            _club(1, 2000600102),
            {
                "table": "club", "mode": "update", "match": "April 25", "gender": 1, "nation": 129,
                "attrs": {"reputation": 1000},
            },
        ])
        male = compiler.batch_by_name[("club", 0, "april 25")]
        female = compiler.batch_by_name[("club", 1, "april 25")]
        self.assertEqual(male[0], 2000600101)
        self.assertEqual(female[0], 2000600102)
        self.assertNotEqual(male[1], female[1])
        root = ET.fromstring(xml)
        hit = [
            rec.find("large[@id='db_unique_id']").get("value")
            for rec in root.findall("record")
            if rec.find("integer[@id='new_value']") is not None
            and rec.find("integer[@id='new_value']").get("value") == "1000"
        ]
        self.assertEqual(hit, [str(female[1])])

    def test_csv_gender_reaches_the_name_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "clubs.csv"
            path.write_text(
                "mode,name,short_name,gender,nation,dbid,status,owner_type,chairperson_title\n"
                "create,April 25,A25,0,129,2000600201,professional,member_owned_no_elections_ltd,chairperson\n"
                "create,April 25,A25,1,129,2000600202,professional,member_owned_no_elections_ltd,chairperson\n",
                encoding="utf-8",
            )
            compiler = dcc.DbChangesCompiler(rng=random.Random(4))
            compiler.compile_entities(dcc.load_csv_entities("club", path, nation=129))
        self.assertEqual(compiler.batch_by_name[("club", 0, "april 25")][0], 2000600201)
        self.assertEqual(compiler.batch_by_name[("club", 1, "april 25")][0], 2000600202)


if __name__ == "__main__":
    unittest.main()
