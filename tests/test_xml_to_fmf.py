"""Tests for tools/xml_binary_map.py, tools/xml_to_fmf.py, and MCP compile_fmf / fmf_inspect."""
from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

REPO = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
sys.path.insert(0, str(REPO))

import fmf_codec  # noqa: E402
import plan  # noqa: E402
import pyramid_compiler  # noqa: E402
import xml_binary_map  # noqa: E402
import xml_to_fmf  # noqa: E402
from fm27_editor_mcp import paths, server  # noqa: E402

ED_DATA = paths.editor_data_dir()
HAS_EDITOR = paths.editor_exe().is_file() and paths.format_fmf_path().is_file()
HAS_BASE_DB = (paths.base_db_dir() / "lang_db.dat").is_file()
EXAMPLE_NC = REPO / "examples" / "new_caledonia" / "pyramid.json"


@unittest.skipUnless(HAS_EDITOR, "FM27 Editor install not present")
class TestXmlToFmfCompiler(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bmap = xml_binary_map.build()
        cls.compiler = xml_to_fmf.XmlToFmfCompiler(cls.bmap)

    def test_binary_map_coverage(self):
        self.assertGreater(len(self.bmap["xml_to_4cc"]), 2500)
        self.assertEqual(self.bmap["xml_to_4cc"]["accumulative_method"], "accm")
        self.assertEqual(self.bmap["xml_to_4cc"]["rule_group_version"], "RGvs")
        self.assertEqual(self.bmap["xml_to_4cc"]["database_table_type"], "dtty")
        self.assertEqual(self.bmap["scoped_enums"]["stages:type"]["league"], 1)
        self.assertEqual(self.bmap["scoped_enums"]["ranking_level_info:type"]["promotion"], 3)
        self.assertEqual(self.bmap["scoped_enums"]["fate_actions:type"]["set_league_fate"], 52)
        self.assertEqual(self.bmap["scoped_enums"]["new_fate"]["champions"], -1)

    @unittest.skipUnless(
        (ED_DATA / "AFC North Korea.fmf").exists() and (ED_DATA / "AFC_North_Korea_XML _export.xml").exists(),
        "local Rosetta pair missing",
    )
    def test_exact_zero_diff_parity_rosetta(self):
        xr = ET.fromstring((ED_DATA / "AFC_North_Korea_XML _export.xml").read_text(encoding="utf-8-sig"))
        got = self.compiler.compile_xml_tree(xr)
        ref_arch = fmf_codec.read_fmf((ED_DATA / "AFC North Korea.fmf").read_bytes())
        exp = fmf_codec.parse_cbd(ref_arch.find_ext(".dbc")[1])

        report = xml_to_fmf.diff_documents(got, exp)
        self.assertTrue(report["exact_semantic_match"], report["real_diffs"])
        self.assertEqual(report["total_diffs"], 0)
        self.assertEqual(fmf_codec.serialize_cbd_tlv(got), fmf_codec.serialize_cbd_tlv(exp))

    @unittest.skipUnless(HAS_BASE_DB and EXAMPLE_NC.exists(), "base DB or New Caledonia example missing")
    def test_compile_example_new_caledonia_end_to_end(self):
        with tempfile.TemporaryDirectory() as td:
            xml_out = pathlib.Path(td) / "nc.xml"
            fmf_out = pathlib.Path(td) / "A_test_New_Caledonia.fmf"

            pres = pyramid_compiler.compile_bundle(EXAMPLE_NC, xml_out)
            self.assertTrue(pres["ok"], pres)
            self.assertTrue(pres["semantic_check"]["ok"], pres["semantic_check"])

            fres = self.compiler.compile_file(
                xml_out, fmf_out,
                title="A_test_New_Caledonia",
                author="fm27-editor-mcp",
                verify_version="27.0.0",
            )
            self.assertTrue(fres["ok"], fres)
            self.assertEqual(fres["db_changes"], fres["dchc"])
            self.assertEqual(fres["verf"], ["27.0.0"])
            self.assertIsNone(fres["steam_id"])

            arch = fmf_codec.read_fmf(fmf_out.read_bytes())
            doc = fmf_codec.parse_cbd(arch.find_ext(".dbc")[1])
            dvlv = doc.meta.get("fles").value[0].value.get("dvlv").value
            self.assertEqual(len(dvlv), 2)
            for item in dvlv:
                self.assertEqual([v.value for v in item.value.get("verf").value], ["27.0.0"])
            # Every ISCF=True db_change must carry a deterministic DBCI int32 stamp
            iscf_recs = [r for r in doc.db_changes if r.get("ISCF") and r.get("ISCF").value is True]
            self.assertGreater(len(iscf_recs), 0)
            for r in iscf_recs:
                dbci = r.get("DBCI")
                self.assertIsNotNone(dbci)
                self.assertEqual(dbci.wtype, fmf_codec.WT_INT32)
                self.assertGreater(dbci.value, 0)

    def test_verify_version_stamps_unverified_division_levels(self):
        xml = """<record>
          <string id="description" value="Synthetic"/>
          <list id="files">
            <record>
              <integer id="version" value="999"/>
              <string id="file_type" value="nation"/>
              <large id="nation" value="129532"/>
              <list id="division_levels">
                <record><large id="competition" value="8457145"/></record>
              </list>
            </record>
          </list>
          <string id="svvs" value="2700"/>
          <integer id="version" value="3756"/>
          <boolean id="beta" value="false"/>
          <list id="verf"/>
          <list id="db_changes"/>
        </record>"""
        doc = self.compiler.compile_xml_tree(ET.fromstring(xml), verify_version="27.0.0")
        self.assertEqual([v.value for v in doc.header.get("verf").value], ["27.0.0"])
        self.assertEqual([v.value for v in doc.meta.get("verf").value], ["27.0.0"])
        div0 = doc.meta.get("fles").value[0].value.get("dvlv").value[0].value
        self.assertEqual([v.value for v in div0.get("verf").value], ["27.0.0"])

    def test_mcp_compile_fmf_and_fmf_inspect_end_to_end(self):
        xml = """<record>
          <string id="description" value="MCP Smoke Pack"/>
          <string id="author" value="fm27-editor-mcp"/>
          <string id="svvs" value="2700"/>
          <integer id="version" value="3756"/>
          <boolean id="beta" value="false"/>
          <list id="verf"><string value="27.0.0"/></list>
          <list id="db_changes">
            <record>
              <integer id="database_table_type" value="25"/>
              <large id="db_unique_id" value="36323161200987065"/>
              <unsigned id="property" value="1668178285"/>
              <string id="new_value" value="MCP Test League"/>
              <integer id="version" value="3756"/>
              <integer id="db_random_id" value="123456"/>
              <boolean id="is_client_field" value="true"/>
            </record>
          </list>
        </record>"""
        saved = (plan._editor_state, plan._run_tests)
        plan.configure(editor_state=lambda: {
            "editor_running": False,
            "test_mode_armed": "no",
            "editor_exe_present": "yes",
            "data_dirs_present": "yes",
        })
        try:
            with tempfile.TemporaryDirectory() as td:
                xml_p = pathlib.Path(td) / "smoke.xml"
                fmf_p = pathlib.Path(td) / "smoke.fmf"
                xml_p.write_text(xml, encoding="utf-8")

                resp = server.handle({
                    "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                    "params": {"name": "compile_fmf", "arguments": {
                        "xml_path": str(xml_p),
                        "out_path": str(fmf_p),
                        "verify_version": "27.0.0",
                    }},
                })
                res = json.loads(resp["result"]["content"][0]["text"])
                self.assertTrue(res["ok"], res)
                self.assertEqual(res["db_changes"], 1)
                self.assertIsNone(res["steam_id"])
                self.assertTrue(any("multi-season" in s for s in res["does_not_certify"]))

                resp2 = server.handle({
                    "jsonrpc": "2.0", "id": 2, "method": "tools/call",
                    "params": {"name": "compile_fmf", "arguments": {
                        "xml_path": str(xml_p),
                        "out_path": str(fmf_p),
                    }},
                })
                res2 = json.loads(resp2["result"]["content"][0]["text"])
                self.assertFalse(res2["ok"])
                self.assertIn("overwrite=True", res2["error"])

                resp3 = server.handle({
                    "jsonrpc": "2.0", "id": 3, "method": "tools/call",
                    "params": {"name": "fmf_inspect", "arguments": {"path": str(fmf_p)}},
                })
                res3 = json.loads(resp3["result"]["content"][0]["text"])
                self.assertTrue(res3["ok"], res3)
                self.assertEqual(res3["details_aom"]["title"], "MCP Smoke Pack")
                self.assertEqual(res3["details_aom"]["author"], "fm27-editor-mcp")
                self.assertIsNone(res3["details_aom"]["steam_id"])
                self.assertEqual(res3["cbd"]["db_changes"], 1)
                self.assertEqual(res3["cbd"]["verf"], ["27.0.0"])
        finally:
            plan._editor_state, plan._run_tests = saved


if __name__ == "__main__":
    unittest.main()
