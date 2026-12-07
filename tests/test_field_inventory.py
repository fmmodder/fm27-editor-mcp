"""The field inventory must cover the whole database and not silently lose rows."""

import json
import pathlib
import sys
import unittest

REPO = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))

sys.path.insert(0, str(REPO))
import field_inventory  # noqa: E402
from fm27_editor_mcp import paths  # noqa: E402


@unittest.skipUnless(paths.editor_fmf_path().is_file() and paths.format_fmf_path().is_file(), "FM27 Editor not installed")
class Inventory(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db_schema, cache = field_inventory.load()
        cls.inv = field_inventory.build(db_schema, cache)

    def test_every_table_carries_fields(self):
        self.assertGreater(len(self.inv["tables"]), 30)
        for name, spec in self.inv["tables"].items():
            self.assertGreater(spec["field_count"], 0, name)
            self.assertEqual(spec["field_count"], len(spec["fields"]), name)

    def test_totals_match_a_walk(self):
        walked = sum(s["field_count"] for s in self.inv["tables"].values())
        self.assertEqual(walked, self.inv["totals"]["db_fields"])
        self.assertGreater(walked, 2000)

    def test_a_known_field_keeps_its_bounds(self):
        catt = self.inv["tables"]["city"]["fields"]["Catt"]
        self.assertEqual(catt["type"], "integer")
        self.assertEqual(catt["min"], 0)
        self.assertEqual(catt["max"], 20)

    def test_a_known_reference_names_its_target(self):
        cnti = self.inv["tables"]["city"]["fields"]["Cnti"]
        self.assertEqual(cnti["references"], "nation")

    def test_a_known_enum_carries_its_ladder(self):
        cinh = self.inv["tables"]["city"]["fields"]["Cinh"]
        self.assertEqual(cinh["type"], "enum")
        self.assertGreater(len(cinh["enum"]["values"]), 2)

    def test_read_only_fields_are_marked(self):
        rdui = self.inv["tables"]["city"]["fields"]["rdui"]
        self.assertTrue(rdui["read_only"])

    def test_human_labels_are_merged_from_the_second_source(self):
        # editor.fmf itself does not label every field; schema_cache does
        labelled = self.inv["totals"]["with_label"]
        self.assertGreater(labelled, self.inv["totals"]["db_fields"] * 0.9)

    def test_markdown_states_what_it_cannot_answer(self):
        text = field_inventory.markdown(self.inv)
        self.assertIn("What this does not tell you", text)


if __name__ == "__main__":
    unittest.main()
