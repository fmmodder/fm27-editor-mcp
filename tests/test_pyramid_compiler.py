"""Tests for tools/pyramid_compiler.py."""
from __future__ import annotations

import json
import re
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import fmf_tree  # noqa: E402
import pyramid_compiler as pc  # noqa: E402


def _dprk_sample_config() -> dict:
    return {
        "nation": "North Korea",
        "author": "fm27-editor-mcp",
        "description": "Compiled DPRK test pyramid",
        "season_start": "2026-12-01",
        "season_end": "2027-10-31",
        "season_update_day": {"day": 20, "month": "nov"},
        "tiers": [
            {
                "name": "DPR Premier Football League",
                "dbid": 23100525,
                "teams": 12,
                "rounds": 2,
                "promotion_places": 0,
                "relegation_places": 1,
                "match_day": "sun",
                "kickoff": 1500,
                "initial_tv_money": 12000,
                "prize_money": [60000, 45000, 35000],
            },
            {
                "name": "DPR Korea Football League 2",
                "dbid": 2000099746,
                "teams": 14,
                "rounds": 2,
                "promotion_places": 1,
                "relegation_places": 2,
                "match_day": "sat",
                "kickoff": 1500,
                "initial_tv_money": 6000,
            },
            {
                "name": "DPR Korea Football League 3",
                "dbid": 2000099747,
                "teams": 16,
                "rounds": 2,
                "promotion_places": 2,
                "relegation_places": 2,
                "match_day": "sat",
                "kickoff": 1400,
                "initial_tv_money": 3000,
            },
            {
                "name": "DPR Korea Regional League",
                "create": True,
                "teams": 28,
                "rounds": 2,
                "promotion_places": 0,
                "relegation_places": 0,
                "match_day": "sat",
                "kickoff": 1400,
                "top_playoff": {"number_places": 8, "promotion_places": 2, "number_legs": 2},
                "children": [
                    {"name": "DPR Korea Regional North", "create": True, "teams": 7},
                    {"name": "DPR Korea Regional Northwest", "create": True, "teams": 7},
                    {"name": "DPR Korea Regional Central", "create": True, "teams": 7},
                    {"name": "DPR Korea Regional SouthEast", "create": True, "teams": 7},
                ],
            },
        ],
        "cups": [
            {
                "name": "Hwaebul Cup",
                "teams": 12,
                "rounds": [
                    {"matches": 4, "extra_teams": 8, "date": "2027-08-01"},
                    {"matches": 4, "extra_teams": 4, "date": "2027-08-12"},
                    {"matches": 2, "extra_teams": 0, "date": "2027-08-20"},
                    {"matches": 1, "extra_teams": 0, "date": "2027-08-28"},
                ],
            }
        ],
    }


class TestPyramidCompiler(unittest.TestCase):
    @unittest.skipUnless(
        __import__("fm27_editor_mcp.paths", fromlist=["format_fmf_path"]).format_fmf_path().is_file()
        and (__import__("fm27_editor_mcp.paths", fromlist=["base_db_dir"]).base_db_dir() / "lang_db.dat").is_file(),
        "FM27 install not present",
    )
    def test_compile_dprk_bundle_schema_clean_and_mints_named_comps(self):
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            cfg_path = tdir / "pyramid.json"
            cfg_path.write_text(json.dumps(_dprk_sample_config()), encoding="utf-8")
            (tdir / "clubs.csv").write_text(
                "name,division,status,reputation\n"
                "April 25 Sports Group,DPR Premier Football League,professional,4000\n",
                encoding="utf-8",
            )
            out_path = tdir / "out.xml"
            # Shape fixture: underspecified dummy roster — syntax/render only.
            res = pc.compile_bundle(cfg_path, out_path, strict_semantics=False)

            self.assertTrue(res["tree_check"]["ok"], res["tree_check"])
            self.assertFalse(res["semantic_check"]["ok"], res["semantic_check"])
            self.assertEqual(res["nation_dbid"], 129)
            self.assertEqual(res["tiers"], 4)
            self.assertEqual(res["minted_comps"], 5)  # 1 regional parent + 4 regional children
            self.assertEqual(res["tree_check"]["unknown_ids"], [])
            self.assertEqual(res["tree_check"]["wrong_tag"], [])
            self.assertEqual(res["tree_check"]["range_errors"], [])
            self.assertEqual(res["tree_check"]["enum_used_as_id"], [])

            xml_text = out_path.read_text(encoding="utf-8")
            root = ET.fromstring(xml_text)
            self.assertEqual(len(root.findall("./record[@id='rule_group']/list[@id='league_comps']/record")), 4)
            self.assertEqual(len(root.findall("./list[@id='files']/record/list[@id='division_levels']/record")), 4)
            # Verify both season_update_day copies are set to 20 nov
            suds = root.findall(".//record[@id='season_update_day']")
            self.assertEqual(len(suds), 2)
            for s in suds:
                self.assertEqual(s.find("integer[@id='day_of_month']").get("value"), "20")
                self.assertEqual(s.find("string[@id='month']").get("value"), "nov")

    @unittest.skipUnless(
        __import__("fm27_editor_mcp.paths", fromlist=["format_fmf_path"]).format_fmf_path().is_file()
        and (__import__("fm27_editor_mcp.paths", fromlist=["base_db_dir"]).base_db_dir() / "lang_db.dat").is_file(),
        "FM27 install not present",
    )
    def test_rules_gender_branch_and_subf(self):
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            male = _dprk_sample_config()
            (tdir / "male.json").write_text(json.dumps(male), encoding="utf-8")
            male_out = tdir / "male.xml"
            # Shape fixture: underspecified dummy roster — syntax/render only.
            male_res = pc.compile_bundle(tdir / "male.json", male_out, strict_semantics=False)
            self.assertTrue(male_res["tree_check"]["ok"], male_res["tree_check"])
            male_xml = male_out.read_text(encoding="utf-8")
            self.assertIn('<string id="PLgn" value="male"/>', male_xml)
            self.assertIn('<integer id="branch" value="0"/>', male_xml)
            self.assertNotIn("SubF", male_xml)
            self.assertNotIn('value="female"', male_xml)

            female = _dprk_sample_config()
            female["rules_mode"] = "advanced"
            female["gender"] = "female"
            female["branch"] = 1
            female["SubF"] = "./asia/prk/women/"
            (tdir / "female.json").write_text(json.dumps(female), encoding="utf-8")
            female_out = tdir / "female.xml"
            res = pc.compile_bundle(tdir / "female.json", female_out, strict_semantics=False)
            self.assertTrue(res["tree_check"]["ok"], res["tree_check"])
            self.assertEqual(res["tree_check"]["unknown_ids"], [])
            self.assertEqual(res["tree_check"]["wrong_tag"], [])
            text = female_out.read_text(encoding="utf-8")
            self.assertIn('<string id="PLgn" value="female"/>', text)
            self.assertIn('<integer id="branch" value="1"/>', text)
            self.assertIn('<string id="SubF" value="./asia/prk/women/"/>', text)
            self.assertIn('<list id="required_teams">', text)
            req = text[text.index('<list id="required_teams">'):text.index('</list>', text.index('<list id="required_teams">'))]
            self.assertIn('<string id="PLgn" value="female"/>', req)
            self.assertNotIn("rule_group_female", text)

    def test_rejects_unbalanced_pro_rel_and_bad_update_day(self):
        bad = _dprk_sample_config()
        bad["tiers"][0]["relegation_places"] = 3  # T2 only promotes 1
        with self.assertRaises(ValueError):
            pc.validate_pyramid_config(bad)

        bad2 = _dprk_sample_config()
        bad2["season_update_day"] = {"day": 20, "month": "jun"}
        with self.assertRaises(ValueError):
            pc.validate_pyramid_config(bad2)

    @unittest.skipUnless(
        __import__("fm27_editor_mcp.paths", fromlist=["format_fmf_path"]).format_fmf_path().is_file()
        and (__import__("fm27_editor_mcp.paths", fromlist=["base_db_dir"]).base_db_dir() / "lang_db.dat").is_file(),
        "FM27 install not present",
    )
    def test_compile_advanced_mode_pure_acmp_and_lower_teams_for_promotion(self):
        cfg = _dprk_sample_config()
        cfg["rules_mode"] = "advanced"
        cfg["cups"][0]["dbid"] = 23446874  # an existing comp id, so the cup gets a rules file
        cfg["season_update_day"] = {"day": 1, "month": "nov"}
        cfg["season_start"] = "2026-12-06"
        cfg["season_end"] = "2027-10-25"
        cfg["reserve_rules"] = {
            "reserve_teams": ["create_reserves", "create_u21s"],
            "reserve_leagues": [
                {
                    "name": "DPR Korea Reserve League",
                    "reserve_teams": "reserves",
                    "type": "create_from_comp",
                    "competition": 23100525,
                    "number_teams": 12,
                }
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            cfg_path = tdir / "pyramid.json"
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
            out_path = tdir / "out_adv.xml"
            # Shape fixture: underspecified dummy roster — syntax/render only.
            res = pc.compile_bundle(cfg_path, out_path, strict_semantics=False)
            self.assertTrue(res["tree_check"]["ok"], res["tree_check"])
            root = ET.fromstring(out_path.read_text(encoding="utf-8"))
            self.assertIsNone(root.find("./record[@id='rule_group']"))
            nat = root.findall("./list[@id='files']/record")[0]
            sdrs = [r.find("string[@id='type']").get("value") for r in nat.findall("./list[@id='start_date_rules']/record")]
            self.assertEqual(sdrs, ["early_preseason", "late_preseason", "start_of_season"])
            self.assertIsNone(nat.find("./list[@id='generated_start_date_rules']"))
            self.assertEqual(len(nat.findall("./list[@id='reserve_leagues']/record")), 1)
            # Regional tier is ONE comp: a regs group stage owning the children, feeding a prom play-off.
            files = root.findall("./list[@id='files']/record")
            self.assertFalse([f for f in files if f.find("string[@id='file_type']") is not None
                              and f.find("string[@id='file_type']").get("value") == "parent_comp"])
            def _dbid(f):
                e = f.find("record[@id='competition']/integer[@id='DBID']")
                return e.get("value") if e is not None else None
            t4 = [f for f in files if f.find("./list[@id='stages']/record/string[@id='id']") is not None
                  and f.find("./list[@id='stages']/record/string[@id='id']").get("value") == "regs"][0]
            st = t4.find("./list[@id='stages']/record")
            self.assertEqual(st.find("string[@id='id']").get("value"), "regs")
            self.assertEqual(st.find("string[@id='type']").get("value"), "group")
            gd = st.findall("./list[@id='group_data']/record")
            self.assertGreaterEqual(len(gd), 2)
            self.assertEqual(int(st.find("integer[@id='number_groups']").get("value")), len(gd))
            self.assertEqual(sum(int(r.find("integer[@id='number_group_teams']").get("value")) for r in gd),
                             int(st.find("integer[@id='number_teams']").get("value")))
            prom = st.find("./record[@id='promotion']/record[@id='competition']/integer[@id='DBID']")
            self.assertIsNotNone(prom)
            t3 = [f for f in files if f.find("integer[@id='level']") is not None
                  and f.find("integer[@id='level']").get("value") == "2"
                  and f.find("string[@id='file_type']") is not None][0]
            self.assertEqual(prom.get("value"), _dbid(t3))
            child_ids = {r.find("record[@id='competition']/integer[@id='DBID']").get("value") for r in gd}
            self.assertFalse([f for f in files if _dbid(f) in child_ids])

            def _int(el, path):
                return int(el.find(path).get("value"))
            # Four regionals stay four groups: one ranking level row per position, not per team.
            self.assertEqual(len(gd), 4)
            self.assertEqual(len(st.findall("./list[@id='ranking_levels']/record")),
                             max(_int(r, "integer[@id='number_group_teams']") for r in gd))
            # The editor counts a regional tier through its children; a parent row disables the nation.
            req = {r.find("large[@id='competition']").get("value"): _int(r, "integer[@id='number_teams']")
                   for r in nat.findall("./list[@id='required_teams']/record")}
            self.assertNotIn(_dbid(t4), req)
            self.assertEqual({req[c] for c in child_ids}, {7})
            # The editor rejects the comp unless its ranking levels account for every team.
            info = t4.findall("./list[@id='ranking_level_info']/record")
            self.assertEqual(sum(_int(r, "integer[@id='number_teams']")
                                 * (_int(r, "integer[@id='bottom_level']") - _int(r, "integer[@id='top_level']") + 1)
                                 for r in info), 28)
            listed = {r.find("record[@id='competition']/integer[@id='DBID']").get("value")
                      for r in nat.findall("./list[@id='competitions']/record")}
            self.assertIn(_dbid(t4), listed)
            self.assertFalse(listed & child_ids)
            # Top two per group go to an eight-team, two-legged play-off inside the same comp.
            self.assertEqual(_int(st, "record[@id='top_playoff']/integer[@id='number_places']"), 2)
            self.assertEqual(_int(st, "record[@id='promotion']/integer[@id='min_places']"), 2)
            stages = t4.findall("./list[@id='stages']/record")
            self.assertEqual([s.find("string[@id='id']").get("value") for s in stages], ["regs", "prom"])
            self.assertEqual(_int(t4, "integer[@id='last_day_of_season_stage_index']"), 1)
            po = stages[1]
            self.assertEqual(_int(po, "integer[@id='number_teams']"), 8)
            src = po.find("./list[@id='teams']/record")
            self.assertEqual(src.find("string[@id='id']").get("value"), "get_qualified_teams")
            self.assertEqual(src.find("string[@id='stage']").get("value"), "regs")
            self.assertIsNone(src.find("record[@id='competition']"))  # never from a child comp
            self.assertEqual(po.find("./list[@id='requirements']/record/string[@id='stage']").get("value"), "regs")
            rounds = po.findall("./list[@id='rounds']/record")
            self.assertEqual([_int(r, "integer[@id='number_teams']") for r in rounds], [8, 4])
            for r in rounds:
                self.assertIsNotNone(r.find("record[@id='draw_date']"))
                self.assertEqual(_int(r, "integer[@id='number_legs']"), 2)
                self.assertIsNotNone(r.find("record[@id='date_2']"))
            fates = po.findall("./list[@id='fate_actions']/record")
            promoted = [f for f in fates if f.find("string[@id='new_fate']").get("value") == "promoted"]
            self.assertEqual(len(promoted), 1)
            self.assertEqual(promoted[0].find("record[@id='next_division']/integer[@id='DBID']").get("value"), _dbid(t3))
            self.assertEqual(_int(promoted[0], "record[@id='stage_name']/integer[@id='DBID']"), 18)
            # Calendar: groups finish before the first leg, the last leg lands inside the season.
            months = {m: i for i, m in pc.MONTH_TOKENS.items()}

            def _date(el):
                return (_int(el, "integer[@id='year']"), months[el.find("string[@id='month']").get("value")],
                        _int(el, "integer[@id='day_of_month']"))
            regs_end = _date(st.find("./list[@id='schedule']/record/record[@id='end_date']"))
            legs = [_date(r.find(f"record[@id='{k}']")) for r in rounds for k in ("date", "date_2")]
            self.assertEqual(legs, sorted(legs))
            self.assertLess(regs_end, legs[0])
            self.assertLessEqual(legs[-1], (2001, 10, 25))
            # Cups share the play-off's round shape: a draw_date on every round, later ones chained.
            cup = [f for f in files if f.find("string[@id='type']") is not None
                   and f.find("string[@id='type']").get("value") == "cup"][0]
            crounds = cup.findall("./list[@id='stages']/record/list[@id='rounds']/record")
            self.assertEqual(len(crounds), 4)
            self.assertIsNotNone(crounds[0].find("record[@id='draw_date']/boolean[@id='draw_date_to_stage_setup_day']"))
            for prev, r in zip(crounds, crounds[1:]):
                self.assertEqual(_int(r, "record[@id='draw_date']/record[@id='previous_round_name']/integer[@id='DBID']"),
                                 _int(prev, "record[@id='stage_name']/integer[@id='DBID']"))
            self.assertEqual(_int(crounds[-1], "record[@id='stage_name']/integer[@id='DBID']"), 20)
            self.assertIsNone(cup.find("./list[@id='stages']/record/record[@id='shared_round_data']/record[@id='draw_date']"))

    def test_regional_playoff_plan_rejects_impossible_brackets(self):
        tier = _dprk_sample_config()["tiers"][3]
        self.assertEqual(pc.regional_playoff_plan(tier)["round_teams"], [8, 4])
        tier["top_playoff"]["number_places"] = 6  # 6 teams do not split across 4 groups
        with self.assertRaises(ValueError):
            pc.regional_playoff_plan(tier)
        uneven = _dprk_sample_config()["tiers"][3]
        uneven["children"][3]["teams"] = 8
        with self.assertRaises(ValueError):
            pc.regional_playoff_plan(uneven)


if __name__ == "__main__":
    unittest.main()
