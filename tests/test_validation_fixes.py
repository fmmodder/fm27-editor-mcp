"""Regression tests for Step 2 schema and validation fixes."""

from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest

REPO = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
sys.path.insert(0, str(REPO))

import db_changes_compiler as dcc  # noqa: E402
import db_schema  # noqa: E402
import field_inventory  # noqa: E402
import fmf_tree  # noqa: E402
import plan  # noqa: E402
import schema_cache  # noqa: E402
from fm27_editor_mcp import fm_tools  # noqa: E402


class TestStep2SchemaAndValidation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not fmf_tree.FORMAT_FMF.exists():
            raise unittest.SkipTest("format.fmf not present")
        cls.tree = fmf_tree.load_tree()
        cls.db = db_schema.build()

    def test_no_fake_list_item_table(self):
        self.assertNotIn("list_item", self.db["tables"])
        self.assertEqual(len(self.db["tables"]), 33)
        for real in ("awar", "drbr", "lcrg", "cont", "regi", "pers", "city", "club", "comp"):
            self.assertIn(real, self.db["tables"])
            self.assertIn(real, self.db["table_type_ids"])

    def test_schema_cache_elementtree_captures_previously_missed_fields(self):
        c = schema_cache.build()
        self.assertGreaterEqual(len(c["xml_fields"]), 1940)
        for fid in ("contract_durations", "final_rankings_level", "condition_kind"):
            self.assertIn(fid, c["xml_fields"])
        self.assertEqual(c["xml_fields"]["transfer_windows"]["type"], "list")
        self.assertEqual(c["xml_fields"]["description"]["type"], "string")

    def test_fmf_tree_resolves_flags_enum_refs_and_bool_defaults(self):
        idx = fmf_tree.flatten(self.tree)
        # fate references a named enum via <flags id="enum_values">
        fate_decls = [n for n in idx.get("fate", []) if n.get("enum_tokens")]
        self.assertTrue(fate_decls, "fate enum_values ref was not resolved")
        # boolean default_value is captured
        has_bool_default = any(
            nd.get("default_bool") is not None
            for decls in idx.values()
            for nd in decls
        )
        self.assertTrue(has_bool_default)

    def test_field_inventory_keeps_rules_bounds_enums_and_deps(self):
        inv = field_inventory.build(self.db, self.tree)
        nr = inv["xml_fields"]["number_rounds"]
        self.assertEqual(nr["min"], 0)
        self.assertEqual(nr["max"], 40)
        self.assertTrue(nr.get("has_dependencies"))
        self.assertGreater(inv["totals"]["xml_with_enum"], 100)
        self.assertNotIn("list_item", inv["tables"])

    def test_gate1_catches_invalid_enum_and_accepts_wire_token(self):
        with tempfile.TemporaryDirectory() as td:
            p = pathlib.Path(td) / "t.xml"
            p.write_text('<record><string id="window_type" value="TOTAL_GARBAGE"/></record>')
            bad = fmf_tree.check_file(p, self.tree)
            self.assertFalse(bad["ok"])
            self.assertTrue(bad["enum_errors"])

            p.write_text('<record><string id="window_type" value="domestic_players_only"/></record>')
            good = fmf_tree.check_file(p, self.tree)
            self.assertTrue(good["ok"], good)

    def test_gate1_catches_mutually_exclusive_siblings(self):
        with tempfile.TemporaryDirectory() as td:
            p = pathlib.Path(td) / "dep.xml"
            p.write_text(
                '<record>'
                '<integer id="number_rounds" value="2"/>'
                '<boolean id="calculated_number_rounds_from_matches" value="true"/>'
                '</record>'
            )
            r = fmf_tree.check_file(p, self.tree)
            self.assertFalse(r["ok"])
            self.assertTrue(r["dep_errors"])

    def test_gate1_accepts_valid_db_changes_without_false_unknown_ids(self):
        with tempfile.TemporaryDirectory() as td:
            p = pathlib.Path(td) / "dbc.xml"
            p.write_text(
                '<record><list id="db_changes"><record>'
                '<integer id="database_table_type" value="2"/>'
                '<large id="db_unique_id" value="12345"/>'
                '<unsigned id="property" value="1130460276"/>'
                '<integer id="new_value" value="15"/>'
                '<integer id="version" value="3756"/>'
                '<integer id="db_random_id" value="999"/>'
                '</record></list></record>'
            )
            r = fmf_tree.check_file(p, self.tree)
            self.assertEqual(r["unknown_ids"], [])
            self.assertTrue(r["ok"], r)

    def test_gate1_delta_not_bypassed_by_20_preexisting_unknowns(self):
        pre = "".join(f'<string id="aaa_bad_{i:02d}" value="x"/>' for i in range(25))
        before = f"<record>{pre}</record>"
        after = f'<record>{pre}<string id="zzz_new_bad_field" value="y"/></record>'
        delta = plan._gate1_delta(plan._gate1(before), plan._gate1(after))
        self.assertFalse(delta["ok"])
        self.assertIn(("zzz_new_bad_field",), delta["unknown_ids"])

    def test_plan_validate_value_accepts_wire_enum_tokens_across_decls(self):
        # window_type has multiple container declarations; domestic_players_only is legal
        made = plan.create_plan(
            "rules",
            {"type": "text", "text": '<record><string id="window_type" value="all_transfers"/></record>'},
            [{"action": "set", "xpath": "./record/string[@id='window_type']",
              "field": "window_type", "value": "domestic_players_only"}],
        )
        self.assertEqual(made["warnings"], [])

    def test_db_changes_compiler_local_region_and_registry_aliases(self):
        compiler = dcc.DbChangesCompiler()
        # Registry alias keys {type, action, columns} + local_region (lcrg)
        xml, mapping = compiler.compile_xml([
            {"type": "local_region", "action": "create", "dbid": 2000999001,
             "columns": {"Lnam": "Test Region"}},
        ])
        self.assertIn('<integer id="database_table_type" value="47"/>', xml)
        self.assertIn("Test Region", xml)
        self.assertIn("local_region", mapping)

    def test_rebase_xml_handles_multiline_and_multi_entry_verf(self):
        sample = (
            '<record>\n'
            '\t<list id="verf">\n'
            '\t\t<string value="24.0.0" />\n'
            '\t\t<string value="24.3.0" />\n'
            '\t</list>\n'
            '\t<string id="orvs" value="2400"/>\n'
            '\t<string id="svvs" value="2400"/>\n'
            '</record>\n'
        )
        self.assertEqual(fm_tools._find_verf(sample), "24.0.0")
        out = fm_tools.rebase_xml(sample, target_db="2700", target_game="27.0.0")
        self.assertNotIn("24.0.0", out)
        self.assertNotIn("24.3.0", out)
        self.assertEqual(out.count('value="27.0.0"'), 2)


if __name__ == "__main__":
    unittest.main()
