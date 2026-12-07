"""Schema coverage tests.

The bug this guards: the extractor walked <record> blocks looking only for
<flags id="field">, so every enum value was missed. Real ids
(max_years_for_playing_contract, set_team_placing) then looked invented, and
genuinely invented ids looked equally fine.

An id is legal if it is a field record OR an enum value OR a document-header id.
Nothing else is.
"""
import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import schema_cache  # noqa: E402
from fm27_editor_mcp import paths  # noqa: E402

HAS_EDITOR = paths.format_fmf_path().is_file() and paths.editor_fmf_path().is_file()


@unittest.skipUnless(HAS_EDITOR, "FM27 Editor not installed")
class TestEnumIndexing(unittest.TestCase):
    def test_enum_values_are_indexed(self):
        """Enum values are legal id= values and must be in the cache."""
        enums = schema_cache.build().get("xml_enums") or {}
        self.assertIn("max_years_for_playing_contract", enums)
        self.assertIn("set_team_placing", enums)

    def test_enum_value_passes_check(self):
        r = schema_cache.check_xml(
            '<record><record id="rule_group"><string id="type" '
            'value="max_years_for_playing_contract"/></record></record>')
        self.assertEqual(r["unknown_ids"], [])

    def test_document_header_is_legal(self):
        r = schema_cache.check_xml(
            '<record><string id="orvs" value="2700"/>'
            '<integer id="rule_group_version" value="1"/></record>')
        self.assertEqual(r["unknown_ids"], [])


@unittest.skipUnless(HAS_EDITOR, "FM27 Editor not installed")
class TestCheckXml(unittest.TestCase):
    def test_invented_leaf_is_flagged(self):
        r = schema_cache.check_xml('<record><integer id="max_years" value="3"/></record>')
        self.assertIn("max_years", r["unknown_ids"])
        self.assertFalse(r["ok"])

    def test_invented_container_is_flagged_separately(self):
        """A bad container is structural and reported apart from leaf ids."""
        r = schema_cache.check_xml(
            '<record><list id="rivalries"><record/></list></record>')
        self.assertIn("rivalries", r["unknown_containers"])
        self.assertFalse(r["ok"])

    def test_real_container_is_clean(self):
        r = schema_cache.check_xml('<record><list id="league_comps"/></record>')
        self.assertEqual(r["unknown_containers"], [])
        self.assertTrue(r["ok"])

    def test_counts_are_reported(self):
        r = schema_cache.check_xml('<record><unsigned id="nation" value="129"/></record>')
        self.assertEqual(r["checked_ids"], 1)


@unittest.skipUnless(HAS_EDITOR, "FM27 Editor not installed")
class TestMixedRulesFixture(unittest.TestCase):
    """Pin real vs invented ID detection on a self-contained rules XML fixture."""

    def test_mixed_fixture_separates_real_and_invented(self):
        xml = """<record>
          <string id="orvs" value="2700"/>
          <string id="svvs" value="2700"/>
          <record id="rule_group">
            <unsigned id="nation" value="129532"/>
            <list id="league_comps"/>
            <list id="cup_comps"/>
            <record id="national_service"/>
            <integer id="invented_leaf_a" value="1"/>
            <integer id="invented_leaf_b" value="2"/>
            <list id="invented_container_a"><record/></list>
          </record>
        </record>"""
        r = schema_cache.check_xml(xml)
        self.assertEqual(
            sorted(r["unknown_ids"]),
            ["invented_container_a", "invented_leaf_a", "invented_leaf_b"],
        )
        self.assertEqual(r["unknown_containers"], ["invented_container_a"])
        for real in ("league_comps", "cup_comps", "national_service", "nation"):
            self.assertNotIn(real, r["unknown_ids"])


if __name__ == "__main__":
    unittest.main()
