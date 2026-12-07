#!/usr/bin/env python3
"""The contract, tested.

One test per contract clause (plan-before-apply, preconditions, revert). These fail
loudly if a mutator ever starts writing on its own, if a plan can be applied
twice, or if an unanswered precondition stops meaning refusal.

Run: python3 -m unittest tests.test_plan -v
"""
import hashlib
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1] / "tools"
PACKAGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(PACKAGE))

import plan  # noqa: E402

# Real field ids from format.fmf: number_rounds is integer 0..20, is_league is
# boolean. chairperson_title appears nowhere in the authoring schema, which is
# the point of it.
XML = """<record id="rule_group">
  <integer id="nation" value="129"/>
  <list id="league_comps">
    <record>
      <integer id="number_rounds" value="2"/>
      <boolean id="is_league" value="true"/>
    </record>
  </list>
</record>
"""

BASE = "./record[@id='rule_group']/list[@id='league_comps']/record[0]"
ROUNDS = BASE + "/integer[@id='number_rounds']"


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@unittest.skipUnless(
    __import__("fm27_editor_mcp.paths", fromlist=["format_fmf_path"]).format_fmf_path().is_file(),
    "FM27 Editor format.fmf not installed",
)
class ContractCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.file = self.dir / "rules.xml"
        self.file.write_text(XML, encoding="utf-8")
        self._saved = (plan._editor_state, plan._run_tests)
        self._plans_dir = plan.PLANS_DIR
        plan.PLANS_DIR = self.dir / "plans"
        plan.configure(editor_state=lambda: {"editor_running": False,
                                             "test_mode_armed": "yes",
                                             "editor_exe_present": "yes",
                                             "data_dirs_present": "yes"})

    def tearDown(self):
        plan._editor_state, plan._run_tests = self._saved
        plan.PLANS_DIR = self._plans_dir
        self.tmp.cleanup()

    def _plan(self, ops, path=None):
        return plan.create_plan("rules", {"type": "path", "path": str(path or self.file)}, ops)

    # C1 ---------------------------------------------------------------
    def test_c1_making_a_plan_writes_nothing(self):
        before = _sha(self.file.read_text(encoding="utf-8"))
        made = self._plan([{"action": "set", "xpath": ROUNDS,
                            "field": "number_rounds", "value": "5"}])
        self.assertEqual(_sha(self.file.read_text(encoding="utf-8")), before)
        self.assertTrue(made["mutations"][0]["from"] == "2")
        self.assertTrue(made["mutations"][0]["to"] == "5")

    # C2 ---------------------------------------------------------------
    def test_c2_apply_refuses_when_the_source_moved(self):
        made = self._plan([{"action": "set", "xpath": ROUNDS,
                            "field": "number_rounds", "value": "5"}])
        self.file.write_text(XML.replace('value="2"', 'value="3"'),
                             encoding="utf-8")
        result = plan.apply_plan(made["plan_id"])
        self.assertFalse(result["applied"])
        self.assertIn("source changed", result["refused"])
        self.assertIn('value="3"', self.file.read_text(encoding="utf-8"))

    def test_c2_apply_refuses_a_second_time(self):
        made = self._plan([{"action": "set", "xpath": ROUNDS,
                            "field": "number_rounds", "value": "5"}])
        self.assertTrue(plan.apply_plan(made["plan_id"])["applied"])
        again = plan.apply_plan(made["plan_id"])
        self.assertFalse(again["applied"])

    def test_c2_a_plan_names_the_field_it_edits(self):
        with self.assertRaises(ValueError) as caught:
            self._plan([{"action": "set", "xpath": ROUNDS,
                         "field": "is_league", "value": "5"}])
        self.assertIn("refusing to edit one field while calling it another",
                      str(caught.exception))

    # C3 ---------------------------------------------------------------
    def test_c3_an_unanswered_probe_refuses(self):
        plan.configure(editor_state=lambda: {"editor_running": None,
                                             "test_mode_armed": "unknown"})
        pre = plan.preconditions("test")
        self.assertFalse(pre["ok"])
        self.assertTrue(any("cannot tell" in reason for reason in pre["refused"]))

    def test_c3_a_running_editor_refuses_a_test_run(self):
        plan.configure(editor_state=lambda: {"editor_running": True,
                                             "test_mode_armed": "yes",
                                             "editor_exe_present": "yes",
                                             "data_dirs_present": "yes"})
        pre = plan.preconditions("test")
        self.assertFalse(pre["ok"])
        self.assertIn("already holds the database", " ".join(pre["refused"]))

    def test_c3_unarmed_test_mode_refuses_a_test_run(self):
        plan.configure(editor_state=lambda: {"editor_running": False,
                                             "test_mode_armed": "no",
                                             "editor_exe_present": "yes",
                                             "data_dirs_present": "yes"})
        pre = plan.preconditions("test")
        self.assertFalse(pre["ok"])
        self.assertIn("not armed", " ".join(pre["refused"]))

    # C4 ---------------------------------------------------------------
    def test_c4_the_lock_admits_one_holder(self):
        held = threading.Event()
        release = threading.Event()

        def hold():
            with plan.editor_lock():
                held.set()
                release.wait(5)

        worker = threading.Thread(target=hold, daemon=True)
        worker.start()
        self.assertTrue(held.wait(5))
        try:
            with self.assertRaises(TimeoutError):
                with plan.editor_lock(timeout=0.3):
                    pass
        finally:
            release.set()
            worker.join(5)

    # C7 ---------------------------------------------------------------
    def test_c7_a_plan_says_what_gate_one_certifies(self):
        made = self._plan([{"action": "set", "xpath": ROUNDS,
                            "field": "number_rounds", "value": "5"}])
        verdict = plan.verify_plan(made["plan_id"], gates=[1])
        gate = verdict["gates"][1]
        self.assertTrue(gate["ran"])
        self.assertTrue(gate["certifies"])
        self.assertIn("that the game does what the value meant",
                      gate["does_not_certify"])

    def test_c7_an_out_of_range_value_is_refused(self):
        made = self._plan([{"action": "set", "xpath": ROUNDS,
                            "field": "number_rounds", "value": "99"}])
        self.assertTrue(any("maximum" in w for w in made["warnings"]))
        result = plan.apply_plan(made["plan_id"])
        self.assertFalse(result["applied"])
        self.assertIn("introduces schema faults", result["refused"])

    def test_c7_an_invented_field_is_warned_about(self):
        made = self._plan([{"action": "insert", "xpath": BASE,
                            "field": "chairperson_title", "value": "Kim"}])
        self.assertTrue(any("not a field in the authoring schema" in w
                            for w in made["warnings"]))

    # surgical edits ---------------------------------------------------
    def test_only_the_mutated_bytes_change(self):
        made = self._plan([{"action": "set", "xpath": ROUNDS,
                            "field": "number_rounds", "value": "7"}])
        self.assertTrue(plan.apply_plan(made["plan_id"])["applied"])
        after = self.file.read_text(encoding="utf-8")
        self.assertEqual(after, XML.replace('value="2"', 'value="7"'))
        self.assertEqual(after.count("number_rounds"), XML.count("number_rounds"))

    def test_insert_adds_one_child(self):
        made = self._plan([{"action": "insert", "xpath": BASE,
                            "field": "number_rounds", "value": "4"}])
        self.assertTrue(plan.apply_plan(made["plan_id"])["applied"])
        after = self.file.read_text(encoding="utf-8")
        self.assertEqual(after.count('id="number_rounds"'), 2)

    def test_delete_removes_one_child(self):
        made = self._plan([{"action": "delete", "xpath": ROUNDS,
                            "field": "number_rounds"}])
        self.assertTrue(plan.apply_plan(made["plan_id"])["applied"])
        self.assertNotIn("number_rounds", self.file.read_text(encoding="utf-8"))

    def test_a_missing_target_says_how_to_create_it(self):
        with self.assertRaises(ValueError) as caught:
            self._plan([{"action": "set",
                         "xpath": "./record[@id='rule_group']/list[@id='no_such_list']/record[0]",
                         "field": "number_rounds", "value": "1"}])
        self.assertIn("action='insert'", str(caught.exception))


@unittest.skipUnless(
    __import__("fm27_editor_mcp.paths", fromlist=["format_fmf_path"]).format_fmf_path().is_file(),
    "FM27 Editor format.fmf not installed",
)
class ApplyGuards(unittest.TestCase):
    """The destinations and switches apply must refuse to take."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.file = self.dir / "rules.xml"
        self.file.write_text(XML, encoding="utf-8")
        self._saved = (plan._editor_state, plan._run_tests)
        self._plans_dir = plan.PLANS_DIR
        plan.PLANS_DIR = self.dir / "plans"
        plan.configure(editor_state=lambda: {"editor_running": False,
                                             "test_mode_armed": "yes",
                                             "editor_exe_present": "yes",
                                             "data_dirs_present": "yes"})
        self.made = plan.create_plan(
            "rules", {"type": "path", "path": str(self.file)},
            [{"action": "set", "xpath": ROUNDS,
              "field": "number_rounds", "value": "5"}])

    def tearDown(self):
        plan._editor_state, plan._run_tests = self._saved
        plan.PLANS_DIR = self._plans_dir
        self.tmp.cleanup()

    def test_force_never_bypasses_a_precondition(self):
        plan.configure(editor_state=lambda: {"editor_running": None,
                                            "test_mode_armed": "unknown"})
        # A rules write needs no editor, so make it a test-kind plan instead.
        made = plan.create_plan(
            "test", {"type": "path", "path": str(self.file)},
            [{"action": "set", "xpath": ROUNDS,
              "field": "number_rounds", "value": "5"}])
        result = plan.apply_plan(made["plan_id"], force=True)
        self.assertFalse(result["applied"])
        self.assertIn("precondition will not answer", result["refused"])

    def test_a_plan_cannot_land_on_an_unrelated_file(self):
        other = self.dir / "someone_elses.xml"
        other.write_text("<record id=\"rule_group\"/>\n", encoding="utf-8")
        result = plan.apply_plan(self.made["plan_id"], out_path=str(other))
        self.assertFalse(result["applied"])
        self.assertIn("already holds a different document", result["refused"])
        self.assertEqual(other.read_text(encoding="utf-8"),
                         "<record id=\"rule_group\"/>\n")

    def test_a_plan_may_write_a_path_that_does_not_exist(self):
        fresh = self.dir / "copy.xml"
        result = plan.apply_plan(self.made["plan_id"], out_path=str(fresh))
        self.assertTrue(result["applied"])
        self.assertEqual(fresh.read_text(encoding="utf-8"),
                         XML.replace('value="2"', 'value="5"'))

    def test_a_plan_may_copy_over_its_own_same_content(self):
        twin = self.dir / "twin.xml"
        twin.write_text(XML, encoding="utf-8")
        result = plan.apply_plan(self.made["plan_id"], out_path=str(twin))
        self.assertTrue(result["applied"])

    def test_a_lock_timeout_is_a_refusal_not_a_crash(self):
        saved = plan.editor_lock

        def timeout():
            raise TimeoutError("another editor request holds the lock")

        plan.editor_lock = timeout
        try:
            result = plan.apply_plan(self.made["plan_id"])
        finally:
            plan.editor_lock = saved
        self.assertFalse(result["applied"])
        self.assertIn("holds the lock", result["refused"])
        self.assertEqual(self.file.read_text(encoding="utf-8"), XML)

    def test_a_source_that_moves_mid_write_is_refused(self):
        prints = iter([(1, 1, 1), (2, 2, 2)])
        saved = plan._fingerprint
        plan._fingerprint = lambda _p: next(prints, (2, 2, 2))
        try:
            result = plan.apply_plan(self.made["plan_id"])
        finally:
            plan._fingerprint = saved
        self.assertFalse(result["applied"])
        self.assertIn("changed while the edit was being written", result["refused"])

    def test_a_compiled_fmf_is_refused_not_mangled(self):
        binary = self.dir / "pack.fmf"
        binary.write_bytes(b"\x02\x01afe." + bytes(range(256)))
        from plan import _read_source
        with self.assertRaises(ValueError) as caught:
            _read_source({"type": "path", "path": str(binary)})
        self.assertIn("compiled .fmf container", str(caught.exception))

    def test_a_non_utf8_source_is_refused(self):
        binary = self.dir / "latin1.xml"
        binary.write_bytes(b"<record id='x' value='\xff\xfe\x81'/>")
        from plan import _read_source
        with self.assertRaises(ValueError) as caught:
            _read_source({"type": "path", "path": str(binary)})
        self.assertIn("not UTF-8", str(caught.exception))

    def test_force_does_relax_the_schema_regression_gate(self):
        made = plan.create_plan(
            "rules", {"type": "path", "path": str(self.file)},
            [{"action": "set", "xpath": ROUNDS,
              "field": "number_rounds", "value": "99"}])
        self.assertFalse(plan.apply_plan(made["plan_id"])["applied"])
        forced = plan.apply_plan(made["plan_id"], force=True)
        self.assertTrue(forced["applied"])


@unittest.skipUnless(
    __import__("fm27_editor_mcp.paths", fromlist=["format_fmf_path"]).format_fmf_path().is_file(),
    "FM27 Editor format.fmf not installed",
)
class Undo(unittest.TestCase):
    """An apply must be reversible, and the journal must account for it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.file = self.dir / "rules.xml"
        self.file.write_text(XML, encoding="utf-8")
        self._saved = (plan._editor_state, plan._run_tests)
        self._paths = (plan.BACKUPS_DIR, plan.JOURNAL, plan.PLANS_DIR)
        plan.BACKUPS_DIR = self.dir / "backups"
        plan.JOURNAL = self.dir / "applied.jsonl"
        plan.PLANS_DIR = self.dir / "plans"
        plan.configure(editor_state=lambda: {"editor_running": False,
                                             "test_mode_armed": "yes",
                                             "editor_exe_present": "yes",
                                             "data_dirs_present": "yes"})
        self.made = plan.create_plan(
            "rules", {"type": "path", "path": str(self.file)},
            [{"action": "set", "xpath": ROUNDS,
              "field": "number_rounds", "value": "5"}])

    def tearDown(self):
        plan._editor_state, plan._run_tests = self._saved
        plan.BACKUPS_DIR, plan.JOURNAL, plan.PLANS_DIR = self._paths
        self.tmp.cleanup()

    def test_an_apply_keeps_what_it_replaced(self):
        result = plan.apply_plan(self.made["plan_id"])
        self.assertTrue(result["applied"])
        self.assertEqual(result["revert_with"], self.made["plan_id"])
        pre = plan.BACKUPS_DIR / (self.made["plan_id"] + ".pre")
        self.assertTrue(pre.exists())
        self.assertEqual(pre.read_text(encoding="utf-8"), XML)

    def test_revert_puts_the_bytes_back(self):
        plan.apply_plan(self.made["plan_id"])
        self.assertNotEqual(self.file.read_text(encoding="utf-8"), XML)
        undone = plan.revert_plan(self.made["plan_id"])
        self.assertTrue(undone["reverted"])
        self.assertEqual(self.file.read_text(encoding="utf-8"), XML)

    def test_revert_refuses_after_someone_else_edits(self):
        plan.apply_plan(self.made["plan_id"])
        self.file.write_text(
            self.file.read_text(encoding="utf-8").replace('value="5"',
                                                         'value="6"'),
            encoding="utf-8")
        undone = plan.revert_plan(self.made["plan_id"])
        self.assertFalse(undone["reverted"])
        self.assertIn("changed after this plan was applied", undone["refused"])
        self.assertIn('value="6"', self.file.read_text(encoding="utf-8"))

    def test_revert_of_an_unapplied_plan_refuses(self):
        undone = plan.revert_plan(self.made["plan_id"])
        self.assertFalse(undone["reverted"])
        self.assertIn("nothing to undo", undone["refused"])

    def test_a_plan_cannot_land_on_a_second_destination(self):
        # Verbatim from a review: apply to copy1, apply to copy2, both succeed,
        # the record keeps only copy2, so copy1's write has no revert path.
        copy1 = self.dir / "copy1.xml"
        copy2 = self.dir / "copy2.xml"
        first = plan.apply_plan(self.made["plan_id"], out_path=str(copy1))
        self.assertTrue(first["applied"])
        second = plan.apply_plan(self.made["plan_id"], out_path=str(copy2))
        self.assertFalse(second["applied"])
        self.assertIn("already landed on", second["refused"])
        self.assertIn("binds to one document", second["refused"])
        self.assertFalse(copy2.exists())
        # And the first write is still the one that can be reverted.
        self.assertTrue(plan.revert_plan(self.made["plan_id"])["reverted"])
        self.assertEqual(copy1.read_text(encoding="utf-8"), XML)

    def test_a_plan_may_be_reapplied_to_the_same_destination(self):
        # Same destination is not a second document; the normal guards decide.
        copy = self.dir / "copy.xml"
        self.assertTrue(plan.apply_plan(self.made["plan_id"],
                                        out_path=str(copy))["applied"])
        again = plan.apply_plan(self.made["plan_id"], out_path=str(copy))
        self.assertFalse(again["applied"])
        self.assertNotIn("already landed on", again["refused"])

    def test_two_files_with_the_same_bytes_are_two_plans(self):
        # Caught in an end-to-end run: the plan id hashed content only, so a
        # record from one copy blocked an unrelated file holding the same bytes.
        twin = self.dir / "twin.xml"
        twin.write_text(XML, encoding="utf-8")
        made_twin = plan.create_plan(
            "rules", {"type": "path", "path": str(twin)},
            [{"action": "set", "xpath": ROUNDS,
              "field": "number_rounds", "value": "5"}])
        self.assertNotEqual(made_twin["plan_id"], self.made["plan_id"])
        self.assertTrue(plan.apply_plan(self.made["plan_id"])["applied"])
        landed = plan.apply_plan(made_twin["plan_id"])
        self.assertTrue(landed["applied"], landed.get("refused"))

    def test_the_same_plan_on_the_same_source_keeps_one_id(self):
        again = plan.create_plan(
            "rules", {"type": "path", "path": str(self.file)},
            [{"action": "set", "xpath": ROUNDS,
              "field": "number_rounds", "value": "5"}])
        self.assertEqual(again["plan_id"], self.made["plan_id"])

    def test_a_crash_before_the_replace_leaves_a_recoverable_record(self):
        # Simulate the write-ahead record surviving without the replace.
        plan.apply_plan(self.made["plan_id"])
        record_path = plan._applied_record_path(self.made["plan_id"])
        record = json.loads(record_path.read_text(encoding="utf-8"))
        record["state"] = "pending"
        plan._write_record(record)
        # Put the file back to its pre-apply state, as a crash before the
        # replace would have left it.
        self.file.write_text(XML, encoding="utf-8")
        undone = plan.revert_plan(self.made["plan_id"])
        self.assertFalse(undone["reverted"])
        self.assertIn("never landed", undone["refused"])

    def test_a_crash_after_the_replace_is_still_revertable(self):
        plan.apply_plan(self.made["plan_id"])
        record_path = plan._applied_record_path(self.made["plan_id"])
        record = json.loads(record_path.read_text(encoding="utf-8"))
        record["state"] = "pending"          # commit record never got written
        plan._write_record(record)
        undone = plan.revert_plan(self.made["plan_id"])
        self.assertTrue(undone["reverted"])
        self.assertEqual(self.file.read_text(encoding="utf-8"), XML)

    def test_the_record_is_committed_after_a_normal_apply(self):
        plan.apply_plan(self.made["plan_id"])
        record = json.loads(plan._applied_record_path(
            self.made["plan_id"]).read_text(encoding="utf-8"))
        self.assertEqual(record["state"], "committed")

    def test_the_journal_records_what_landed(self):
        plan.apply_plan(self.made["plan_id"])
        entries = plan.applied_plans()
        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertEqual(entry["plan_id"], self.made["plan_id"])
        self.assertEqual(entry["pre_sha256"], self.made["source_sha256"])
        self.assertEqual(entry["mutations"], 1)
        self.assertEqual(entry["written"], str(self.file))

    def test_a_refusal_writes_nothing_to_the_journal(self):
        self.file.write_text(XML.replace('value="2"', 'value="3"'),
                             encoding="utf-8")
        self.assertFalse(plan.apply_plan(self.made["plan_id"])["applied"])
        self.assertEqual(plan.applied_plans(), [])

    def test_a_no_op_plan_does_not_touch_the_file(self):
        made = plan.create_plan(
            "rules", {"type": "path", "path": str(self.file)},
            [{"action": "set", "xpath": ROUNDS,
              "field": "number_rounds", "value": "2"}])
        before = plan._fingerprint(self.file)
        result = plan.apply_plan(made["plan_id"])
        self.assertTrue(result["applied"])
        self.assertFalse(result["changed"])
        self.assertIsNone(result["written"])
        self.assertEqual(plan._fingerprint(self.file), before)
        self.assertEqual(plan.applied_plans(), [])

    def test_an_unreadable_plan_refuses_instead_of_raising(self):
        bad = plan._plans_dir() / "p-broken.json"
        bad.write_text("{not json", encoding="utf-8")
        result = plan.apply_plan("p-broken")
        self.assertFalse(result["applied"])
        self.assertIn("unreadable", result["refused"])

    def test_a_plan_missing_its_keys_refuses(self):
        shaped = plan._plans_dir() / "p-shallow.json"
        shaped.write_text('{"plan_id": "p-shallow"}', encoding="utf-8")
        result = plan.apply_plan("p-shallow")
        self.assertFalse(result["applied"])
        self.assertIn("not a plan", result["refused"])


@unittest.skipUnless(
    __import__("fm27_editor_mcp.paths", fromlist=["format_fmf_path"]).format_fmf_path().is_file(),
    "FM27 Editor format.fmf not installed",
)
class DestinationProbes(unittest.TestCase):
    """The probe set follows the destination, not a label the caller picks."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.editor_data = self.dir / "Editor 27" / "editor data"
        self.editor_data.mkdir(parents=True)
        self.outside = self.dir / "work"
        self.outside.mkdir()
        self._saved = (plan._editor_state, plan._run_tests, plan.PLANS_DIR,
                       plan.BACKUPS_DIR, plan.JOURNAL)
        plan.PLANS_DIR = self.dir / "plans"
        plan.BACKUPS_DIR = self.dir / "backups"
        plan.JOURNAL = self.dir / "applied.jsonl"

        self.inside_file = self.editor_data / "rules.xml"
        self.inside_file.write_text(XML, encoding="utf-8")
        self.outside_file = self.outside / "rules.xml"
        self.outside_file.write_text(XML, encoding="utf-8")

    def tearDown(self):
        (plan._editor_state, plan._run_tests, plan.PLANS_DIR,
         plan.BACKUPS_DIR, plan.JOURNAL) = self._saved
        self.tmp.cleanup()

    def _state(self, running):
        return lambda: {"editor_running": running,
                        "test_mode_armed": "yes",
                        "editor_exe_present": "yes",
                        "data_dirs_present": "yes",
                        "paths": {"editor_data": str(self.editor_data),
                                  "game_data": str(self.dir / "FM27" / "editor data")}}

    def _plan_for(self, target):
        return plan.create_plan(
            "rules", {"type": "path", "path": str(target)},
            [{"action": "set", "xpath": ROUNDS,
              "field": "number_rounds", "value": "5"}])

    def test_the_editor_data_folder_is_recognised(self):
        state = self._state(False)()
        self.assertTrue(plan._in_editor_data(self.inside_file, state))
        self.assertFalse(plan._in_editor_data(self.outside_file, state))

    def test_a_write_into_a_running_editors_folder_is_refused(self):
        plan.configure(editor_state=self._state(True))
        made = self._plan_for(self.inside_file)
        result = plan.apply_plan(made["plan_id"])
        self.assertFalse(result["applied"])
        self.assertIn("inside its data folder", result["refused"])
        self.assertEqual(self.inside_file.read_text(encoding="utf-8"), XML)

    def test_a_write_into_the_folder_is_refused_when_the_editor_is_unknown(self):
        plan.configure(editor_state=self._state(None))
        made = self._plan_for(self.inside_file)
        result = plan.apply_plan(made["plan_id"])
        self.assertFalse(result["applied"])
        self.assertIn("cannot be told whether the editor is running",
                      result["refused"])

    def test_an_unknown_editor_does_not_block_a_scratch_file(self):
        plan.configure(editor_state=self._state(None))
        made = self._plan_for(self.outside_file)
        result = plan.apply_plan(made["plan_id"])
        self.assertTrue(result["applied"], result.get("refused"))
        self.assertIn('value="5"', self.outside_file.read_text(encoding="utf-8"))

    def test_a_running_editor_does_not_block_a_scratch_file(self):
        plan.configure(editor_state=self._state(True))
        made = self._plan_for(self.outside_file)
        result = plan.apply_plan(made["plan_id"])
        self.assertTrue(result["applied"], result.get("refused"))

    def test_the_kind_label_cannot_dodge_the_destination_probe(self):
        # kind="rules" is what every ordinary edit uses; it must not be a way
        # past the folder check.
        plan.configure(editor_state=self._state(True))
        made = plan.create_plan(
            "rules", {"type": "path", "path": str(self.inside_file)},
            [{"action": "set", "xpath": ROUNDS,
              "field": "number_rounds", "value": "5"}])
        self.assertFalse(plan.apply_plan(made["plan_id"], force=True)["applied"])

    def test_no_kind_label_dodges_the_destination_probe(self):
        # Every kind, because the destination branch is not an elif.
        plan.configure(editor_state=self._state(True))
        for kind in ("rules", "sync", "test", "compile", "anything"):
            with self.subTest(kind=kind):
                self.inside_file.write_text(XML, encoding="utf-8")
                made = plan.create_plan(
                    kind, {"type": "path", "path": str(self.inside_file)},
                    [{"action": "set", "xpath": ROUNDS,
                      "field": "number_rounds", "value": "5"}])
                result = plan.apply_plan(made["plan_id"], force=True)
                self.assertFalse(result["applied"])
                self.assertIn("inside its data folder", result["refused"])
                self.assertEqual(self.inside_file.read_text(encoding="utf-8"),
                                 XML)

    def test_kind_still_adds_its_own_reasons(self):
        # Additive, not exclusive: a sync plan on a scratch file still checks
        # the data folders exist for the operation itself.
        plan.configure(editor_state=lambda: {"editor_running": False,
                                             "test_mode_armed": "yes",
                                             "editor_exe_present": "yes",
                                             "data_dirs_present": "no",
                                             "paths": {}})
        pre = plan.preconditions("sync", destination=self.outside_file)
        self.assertFalse(pre["ok"])
        self.assertIn("game's editor-data folder is missing",
                      " ".join(pre["refused"]))


class ErrorChannel(unittest.TestCase):
    """C6: a failure must be content the model reads."""

    def test_c6_errors_are_content_with_iserror(self):
        from fm27_editor_mcp.server import handle
        resp = handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": "no_such_tool", "arguments": {}}})
        self.assertNotIn("error", resp)
        self.assertTrue(resp["result"]["isError"])
        self.assertIn("unknown tool",
                      json.loads(resp["result"]["content"][0]["text"])["error"])

    def test_c6_a_raising_tool_reports_its_own_message(self):
        from fm27_editor_mcp import registry, server
        registry._TOOLS["_boom"] = {
            "name": "_boom", "description": "probe", "inputSchema": {},
            "handler": lambda: (_ for _ in ()).throw(RuntimeError("bad thing")),
        }
        try:
            resp = server.handle({"jsonrpc": "2.0", "id": 1,
                                  "method": "tools/call",
                                  "params": {"name": "_boom", "arguments": {}}})
        finally:
            registry._TOOLS.pop("_boom", None)
        self.assertTrue(resp["result"]["isError"])
        body = json.loads(resp["result"]["content"][0]["text"])
        self.assertIn("bad thing", body["error"])


if __name__ == "__main__":
    unittest.main()
