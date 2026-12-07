#!/usr/bin/env python3
"""Tests for the authoring tree built from format.fmf.

These assert the structural facts the tree depends on. If SI reshapes
format.fmf, these fail loudly instead of the tree silently losing half the
schema, which is how the previous walker broke.
"""
import sys
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))

import fmf_tree  # noqa: E402


class TestTreeShape(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not fmf_tree.FORMAT_FMF.exists():
            raise unittest.SkipTest("format.fmf not present")
        cls.tree = fmf_tree.load_tree()
        cls.idx = fmf_tree.flatten(cls.tree)

    def test_container_count(self):
        self.assertEqual(len(self.tree["containers"]), 142)

    def test_known_containers_present(self):
        names = {c["name"] for c in self.tree["containers"]}
        for want in ("natn", "leag", "stag", "acmp", "cmps"):
            self.assertIn(want, names)

    def test_leaf_count(self):
        def leaves(n):
            if not n["children"]:
                return [n]
            return [x for c in n["children"] for x in leaves(c)]
        got = sum(len(leaves(c)) for c in self.tree["containers"])
        # 4081 after resolving shared field sets; was 1903 before, because a
        # section pointing at a container via fields_ref looked empty.
        # 4090 since the 17 Nov 2026 Editor 27 update (buildid 26618900): 9 new leaves.
        self.assertEqual(got, 4090)

    def test_anonymous_sections_are_kept(self):
        """Mid-tree sections often carry no name. Dropping them loses fields."""
        def walk(n, acc):
            if n["anonymous"]:
                acc.append(n)
            for c in n["children"]:
                walk(c, acc)
            return acc
        anon = []
        for c in self.tree["containers"]:
            walk(c, anon)
        self.assertEqual(len(anon), 291)

    def test_fields_ref_is_resolved(self):
        """A section with <flags id="fields" value="X"/> is container X.

        Without this the section has no children and every field beneath it is
        missing from the index, which is how 52 transfer fields went unseen.
        """
        tr = self.idx["transfer_rules"][0]
        self.assertEqual(tr["resolved_from"], "trrl")
        self.assertGreater(len(tr["children"]), 40)

    def test_enum_tokens_are_indexed_separately(self):
        """Enum values are a different namespace from field names.

        set_team_placing is a value of the competition-fate enum, not a field.
        Confusing the two is what makes a real token look invented.
        """
        ev = fmf_tree.enum_value_index(self.tree)
        self.assertEqual(ev["set_team_placing"][0]["enum_id"], 57)
        self.assertEqual(ev["max_years_for_playing_contract"][0]["enum_id"], 0)
        self.assertNotIn("set_team_placing", self.idx)

    def test_leaf_names_are_flags_not_id_attr(self):
        """A leaf is named by <flags id="field">, a container by id=."""
        idx = self.idx
        self.assertIn("nation", idx)
        self.assertEqual(idx["nation"][0]["type"], "database_record_unique_id")
        self.assertEqual(idx["nation"][0]["database_table_type"], "nation")

    def test_labels_come_from_translation(self):
        """Labels live in <translation id="name">, and the trailing
        [COMMENT: ...] block is stripped."""
        self.assertEqual(self.idx["nation"][0]["label"], "Nation")
        self.assertNotIn("[COMMENT", self.idx["nation"][0]["label"])

    def test_list_columns_are_separate_from_children(self):
        """list_item columns are display-only and must not become fields."""
        cols = []
        def walk(n):
            cols.extend(n.get("list_columns", []))
            for c in n["children"]:
                walk(c)
        for c in self.tree["containers"]:
            walk(c)
        self.assertGreater(len(cols), 2000)

    def test_column_only_fields_are_indexed(self):
        """comp_inactive is declared only as a column, but is a legal field."""
        self.assertIn("comp_inactive", self.idx)
        self.assertIn("player_type", self.idx)

    def test_ranges_are_captured(self):
        nr = self.idx["number_rounds"][0]
        self.assertEqual(nr["min"], 0)
        self.assertEqual(nr["max"], 20)

    def test_enums_are_captured(self):
        """PLgn is a gender enum in the containers that author it. The same id
        is also reused as a boolean column elsewhere, so pick the nation copy.

        Keys are the display labels, because a label is what an author can
        search for; the raw tokens are indexed alongside under `enum_tokens`.
        """
        natn = [n for n in self.idx["PLgn"] if n["path"][0] == "natn"]
        self.assertEqual(len(natn), 1)
        self.assertEqual(natn[0]["enum"], {"Male": 0, "Female": 1})
        self.assertEqual(natn[0]["enum_tokens"], {"male": 0, "female": 1})

    def test_a_field_can_have_many_declarations(self):
        """number_rounds is declared in many containers, with different rules."""
        self.assertGreaterEqual(len(self.idx["number_rounds"]), 14)

    def test_dependencies_are_captured(self):
        """Dependency rules are per-declaration: the leag copy gates on two
        sibling fields being absent."""
        leag = [n for n in self.idx["number_rounds"]
                if n["path"] == ["leag", "number_rounds"]]
        self.assertEqual(len(leag), 1)
        deps = leag[0]["deps"]
        self.assertEqual(deps[0]["field"], "calculated_number_rounds_from_matches")
        self.assertEqual(deps[0]["exists"], "false")

    def test_or_dependencies_are_captured(self):
        """or_dependencies means any one condition suffices."""
        natn = [n for n in self.idx["nation"] if n["path"][:1] == ["natn"]]
        self.assertTrue(natn)
        self.assertEqual(len(natn[0]["or_deps"]), 5)

    def test_type_count_matches_schema(self):
        types = {n["type"] for ns in self.idx.values() for n in ns if n["type"]}
        self.assertGreaterEqual(len(types), 24)


class TestChecker(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not fmf_tree.FORMAT_FMF.exists():
            raise unittest.SkipTest("format.fmf not present")
        cls.tree = fmf_tree.load_tree()
        cls.tmp = Path(__file__).resolve().parent / "_check_tmp.xml"

    def _check(self, xml):
        self.tmp.write_text(xml)
        try:
            return fmf_tree.check_file(self.tmp, self.tree)
        finally:
            self.tmp.unlink(missing_ok=True)

    def test_invented_id_is_flagged(self):
        r = self._check('<record><string id="chairperson_title" value="x"/></record>')
        self.assertIn("chairperson_title", r["unknown_ids"])
        self.assertFalse(r["ok"])

    def test_envelope_ids_are_not_flagged(self):
        r = self._check('<record><string id="orvs" value="2700"/>'
                        '<integer id="version" value="3754"/></record>')
        self.assertEqual(r["unknown_ids"], [])

    def test_wrong_tag_is_flagged(self):
        r = self._check('<record><string id="number_rounds" value="2"/></record>')
        self.assertTrue(r["wrong_tag"])

    def test_range_violation_is_flagged(self):
        r = self._check('<record><integer id="number_rounds" value="99"/></record>')
        self.assertTrue(r["range_errors"])

    def test_enum_value_as_id_is_flagged_separately(self):
        """A real enum value written as an id is a rename, not an invention.
        set_team_placing is the value, so it belongs in value= not id=."""
        r = self._check('<record><string id="set_team_placing" value="x"/></record>')
        self.assertEqual([e["id"] for e in r["enum_used_as_id"]], ["set_team_placing"])
        self.assertEqual(r["unknown_ids"], [])

    def test_valid_fragment_passes(self):
        r = self._check('<record><integer id="number_rounds" value="2"/></record>')
        self.assertTrue(r["ok"], r)


if __name__ == "__main__":
    unittest.main(verbosity=2)
