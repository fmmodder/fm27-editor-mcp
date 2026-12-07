"""Basic tests for fm_tools. Run: python3 -m unittest discover -s tests -v"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fm27_editor_mcp import fm_tools  # noqa: E402

SAMPLE_XML = """<record>
  <list id="verf"><string value="24.0.0"/></list>
  <integer id="version" value="3569"/>
  <integer id="rule_group_version" value="1536"/>
  <string id="orvs" value="2400"/>
  <string id="svvs" value="2400"/>
</record>"""


class TestFmTools(unittest.TestCase):
    def test_rebase_xml_produces_2700(self):
        out = fm_tools.rebase_xml(SAMPLE_XML)
        self.assertIn('value="2700"', out)
        self.assertIn('value="27.0.0"', out)
        self.assertNotIn("2400", out)
        self.assertNotIn("24.0.0", out)

    def test_check_version_parses_stamps(self):
        v = fm_tools.check_version(xml_text=SAMPLE_XML)
        self.assertEqual(v["orvs"], "2400")
        self.assertEqual(v["svvs"], "2400")
        self.assertEqual(v["verf"], "24.0.0")
        if fm_tools.DB_VERSIONS_DIR.exists():
            self.assertIn("2700", v["db_versions"])

    def test_check_header_missing(self):
        r = fm_tools.check_header("/nonexistent/path.fmf")
        self.assertEqual(r["kind"], "missing")

    def test_check_header_afe(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.fmf"
            p.write_bytes(b"\x02\x01afe." + b"\x00" * 10)
            r = fm_tools.check_header(str(p))
            self.assertEqual(r["kind"], "editor-data")

    def test_sync_refuses_missing_source(self):
        r = fm_tools.sync_to_game("nope.fmf", src_dir="/nonexistent/nope.fmf")
        self.assertFalse(r["ok"])
        self.assertIn("not found", r["error"])

    def test_registry_has_explicit_schemas(self):
        from fm27_editor_mcp.registry import get_all_tools, get_handler
        for spec in get_all_tools():
            self.assertEqual(spec["inputSchema"]["type"], "object", spec["name"])
            self.assertIn("properties", spec["inputSchema"], spec["name"])
            self.assertIsNotNone(get_handler(spec["name"]))

    def test_tools_list_serves_stored_schemas(self):
        from fm27_editor_mcp.registry import get_all_tools
        from fm27_editor_mcp.server import handle
        resp = handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list",
                       "params": {}})
        served = {t["name"]: t for t in resp["result"]["tools"]}
        for spec in get_all_tools():
            self.assertEqual(served[spec["name"]]["inputSchema"],
                             spec["inputSchema"], spec["name"])

    def test_tools_call_rebase(self):
        from fm27_editor_mcp.server import handle
        resp = handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                       "params": {"name": "rebase_xml",
                                  "arguments": {"xml_text": SAMPLE_XML}}})
        text = resp["result"]["content"][0]["text"]
        self.assertIn("2700", text)

    def test_tools_call_unknown(self):
        from fm27_editor_mcp.server import handle
        resp = handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                       "params": {"name": "nope", "arguments": {}}})
        # A failure the model can read: content with isError, not a protocol fault.
        self.assertNotIn("error", resp)
        self.assertTrue(resp["result"]["isError"])
        body = json.loads(resp["result"]["content"][0]["text"])
        self.assertIn("unknown tool", body["error"])

    _SAMPLE_RULES_XML = """<?xml version="1.0" encoding="UTF-8"?>
<record>
  <list id="verf"><string value="24.0.0"/></list>
  <string id="orvs" value="2400"/>
  <string id="svvs" value="2400"/>
  <record id="rule_group">
    <unsigned id="nation" value="129532"/>
    <list id="league_comps">
      <record><integer id="number_rounds" value="2"/></record>
    </list>
    <list id="cup_comps"/>
  </record>
</record>
"""

    def test_parse_rules_inline(self):
        s = fm_tools.parse_rules(self._SAMPLE_RULES_XML)
        self.assertEqual(s["nation"], "129532")
        self.assertEqual(len(s["league_comps"]), 1)
        self.assertGreaterEqual(s["record_count"], 2)

    def test_edit_field_and_rebase_inline(self):
        from plan import apply_ops
        out, mutations = apply_ops(
            self._SAMPLE_RULES_XML,
            [{"action": "set", "field": "nation",
              "xpath": "./record/record[@id='rule_group']/unsigned[@id='nation']",
              "value": "765"}],
        )
        self.assertEqual(mutations[0]["from"], "129532")
        self.assertIn('id="nation" value="765"', out)
        rebased = fm_tools.rebase_xml(out)
        self.assertIn('value="2700"', rebased)
        self.assertIn('value="27.0.0"', rebased)

    def test_add_league_comp(self):
        from plan import apply_ops
        before = fm_tools.parse_rules(self._SAMPLE_RULES_XML)
        out, _ = apply_ops(self._SAMPLE_RULES_XML, [{
            "action": "insert", "tag": "record",
            "xpath": "./record/record[@id='rule_group']/list[@id='league_comps']"}])
        after = fm_tools.parse_rules(out)
        self.assertEqual(len(after["league_comps"]),
                         len(before["league_comps"]) + 1)

    def test_list_rules_fields(self):
        from plan import _index, resolve
        _raw, root = _index(self._SAMPLE_RULES_XML)
        node = resolve(root, "./record/record[@id='rule_group']")
        ids = [c.attrs.get("id") for c in node.children]
        self.assertIn("nation", ids)

    def test_list_editor_data_shape(self):
        out = fm_tools.list_editor_data("both")
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0]["folder"], "editor")
        self.assertEqual(out[1]["folder"], "game")
        if fm_tools.GAME_DATA_DIR.exists():
            self.assertTrue(out[1]["exists"])


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(
    __import__("fm27_editor_mcp.paths", fromlist=["format_fmf_path"]).format_fmf_path().is_file(),
    "FM27 Editor format.fmf not installed",
)
class SchemaNodeMiss(unittest.TestCase):
    """A mistyped ref is a miss, not an empty node."""

    def test_unknown_ref_reports_not_found(self):
        from fm27_editor_mcp import registry
        got = registry.schema_node("no_such_field_zzz")
        self.assertIs(got["found"], False)
        self.assertEqual(got["kind"], "unknown")
        self.assertIn("miss", got["message"])

    def test_a_real_field_still_reports_found(self):
        from fm27_editor_mcp import registry
        got = registry.schema_node("number_rounds")
        self.assertTrue(got["found"])
        self.assertEqual(got["kind"], "field")

    def test_every_answer_carries_found(self):
        from fm27_editor_mcp import registry
        for ref in ("number_rounds", "natn", "city.Cnam", "not_a_thing_at_all"):
            with self.subTest(ref=ref):
                self.assertIn("found", registry.schema_node(ref))
