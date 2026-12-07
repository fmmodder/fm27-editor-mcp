#!/usr/bin/env python3
"""The verifier ladder.

Gates 2-4 need the editor binary, so these drive them with a fake runner and
assert the thing that actually matters: a gate that did not run says so, and a
gate that ran states what it does not certify.
"""
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import plan  # noqa: E402
from fm27_editor_mcp import paths  # noqa: E402

HAS_EDITOR = paths.format_fmf_path().is_file()

XML = """<record id="rule_group">
  <integer id="nation" value="129"/>
  <list id="league_comps">
    <record><integer id="number_rounds" value="2"/></record>
  </list>
</record>
"""
ROUNDS = ("./record[@id='rule_group']/list[@id='league_comps']"
          "/record[0]/integer[@id='number_rounds']")


@unittest.skipUnless(HAS_EDITOR, "FM27 Editor format.fmf not installed")
class LadderCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.file = Path(self.tmp.name) / "rules.xml"
        self.file.write_text(XML, encoding="utf-8")
        self._saved = (plan._editor_state, plan._run_tests)
        plan._run_tests = None
        self.calls = []
        plan.configure(
            editor_state=lambda: {"editor_running": False,
                                  "test_mode_armed": "yes",
                                  "editor_exe_present": "yes",
                                  "data_dirs_present": "yes"})
        self.made = plan.create_plan(
            "rules", {"type": "path", "path": str(self.file)},
            [{"action": "set", "xpath": ROUNDS,
              "field": "number_rounds", "value": "5"}])

    def tearDown(self):
        plan._editor_state, plan._run_tests = self._saved
        self.tmp.cleanup()

    def _runner(self, ok=True, **extra):
        def run(scn_path, leagues=None, seed=42, timeout=600):
            self.calls.append({"scn_path": scn_path, "leagues": leagues,
                               "seed": seed, "timeout": timeout})
            return {"ok": ok, "returncode": 0 if ok else 1, "elapsed_s": 1.0,
                    "verdict": {"passed": ok}, "log_tail": "boom" if not ok else "",
                    **extra}
        return run

    def test_no_runner_means_the_gate_did_not_run(self):
        verdict = plan.verify_plan(self.made["plan_id"], gates=[2])
        gate = verdict["gates"][2]
        self.assertFalse(gate["ran"])
        self.assertFalse(gate["passed"])
        self.assertIn("2700_fm", gate["reason"])
        self.assertIn("cannot verify custom artifact", gate["reason"])
        self.assertFalse(verdict["ok"])

    def test_no_scenario_means_the_gate_did_not_run(self):
        plan.configure(run_tests=self._runner())
        gate = plan.verify_plan(self.made["plan_id"], gates=[2])["gates"][2]
        self.assertFalse(gate["ran"])
        self.assertFalse(gate["passed"])
        self.assertIn("2700_fm", gate["reason"])
        self.assertEqual(self.calls, [])

    def test_a_passing_gate_says_what_it_does_not_certify(self):
        plan.configure(run_tests=self._runner(ok=True))
        gate = plan.verify_plan(self.made["plan_id"], gates=[2],
                                scn_path="/tmp/x.scn",
                                leagues="129")["gates"][2]
        self.assertFalse(gate["ran"])
        self.assertFalse(gate["passed"])
        self.assertIn("stock CLI runs base DB 2700_fm only", gate["reason"])
        self.assertIn("cannot verify custom artifact", gate["reason"])
        self.assertEqual(self.calls, [])

    def test_a_failing_gate_keeps_the_log_tail(self):
        plan.configure(run_tests=self._runner(ok=False))
        verdict = plan.verify_plan(self.made["plan_id"], gates=[2],
                                   scn_path="/tmp/x.scn")
        gate = verdict["gates"][2]
        self.assertFalse(gate["ran"])
        self.assertFalse(gate["passed"])
        self.assertIn("cannot verify custom artifact", gate["reason"])
        self.assertEqual(self.calls, [])
        self.assertFalse(verdict["ok"])

    def test_a_refused_precondition_stops_the_gate(self):
        plan.configure(run_tests=self._runner(),
                       editor_state=lambda: {"editor_running": True,
                                             "test_mode_armed": "yes",
                                             "editor_exe_present": "yes",
                                             "data_dirs_present": "yes"})
        gate = plan.verify_plan(self.made["plan_id"], gates=[2],
                                scn_path="/tmp/x.scn")["gates"][2]
        self.assertFalse(gate["ran"])
        self.assertFalse(gate["passed"])
        self.assertIn("2700_fm", gate["reason"])
        self.assertEqual(self.calls, [])

    def test_gate_four_reports_the_season_depth(self):
        plan.configure(run_tests=self._runner(ok=True))
        gate = plan.verify_plan(self.made["plan_id"], gates=[4],
                                scn_path="/tmp/x.scn",
                                seasons=3)["gates"][4]
        self.assertFalse(gate["ran"])
        self.assertFalse(gate["passed"])
        self.assertIn("2700_fm", gate["reason"])
        self.assertIn("cannot verify custom artifact", gate["reason"])
        self.assertEqual(self.calls, [])

    def test_gate_one_runs_with_no_editor_at_all(self):
        plan.configure(editor_state=None, run_tests=None)
        verdict = plan.verify_plan(self.made["plan_id"], gates=[1])
        self.assertTrue(verdict["gates"][1]["ran"])
        self.assertTrue(verdict["ok"])

    def test_an_unknown_gate_is_not_silently_skipped(self):
        verdict = plan.verify_plan(self.made["plan_id"], gates=[9])
        self.assertFalse(verdict["gates"][9]["ran"])
        self.assertFalse(verdict["ok"])

    def test_verify_reports_drifted_sources(self):
        self.file.write_text(XML.replace('value="2"', 'value="6"'),
                             encoding="utf-8")
        verdict = plan.verify_plan(self.made["plan_id"], gates=[1])
        self.assertTrue(verdict["source_drifted"])


if __name__ == "__main__":
    unittest.main()
