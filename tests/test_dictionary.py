#!/usr/bin/env python3
"""The field dictionary explains fields, and must not confuse the two namespaces.

The failure this guards against is subtle and expensive: an invented id and a real
enum value look identical, so a resolver that searches only field names reports a
real token as invented, and the "fix" is to invent a replacement for something that
already existed. Every assertion here is about telling those apart.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import field_dictionary as fd  # noqa: E402
import fmf_tree  # noqa: E402


class TestDictionary(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not fmf_tree.FORMAT_FMF.exists():
            raise unittest.SkipTest("format.fmf not present")
        cls.tree = fmf_tree.load_tree()

    def test_most_fields_are_labelled(self):
        """A label is the UI name. Below 90% the dictionary stops being useful."""
        cov = fd.coverage(self.tree)
        self.assertGreater(cov["with_label"] / cov["declarations"], 0.9)

    def test_a_third_carry_a_tooltip(self):
        """Tooltips are the only prose that says what a field does."""
        cov = fd.coverage(self.tree)
        self.assertGreater(cov["with_hint"] / cov["declarations"], 0.3)

    def test_enum_values_are_not_reported_as_fields(self):
        """set_team_placing is an enum value. It must be tagged, not offered
        as an id an author could write."""
        hits = fd.resolve("set_team_placing", self.tree)
        self.assertTrue(hits)
        self.assertEqual(hits[0]["kind"], "enum_value")
        self.assertEqual(hits[0]["enum_id"], 57)

    def test_a_field_is_tagged_as_a_field(self):
        hits = fd.resolve("regional_division", self.tree)
        self.assertTrue(hits)
        self.assertEqual(hits[0]["kind"], "field")

    def test_invented_ids_resolve_to_nothing(self):
        """These have no equivalent at all. A hit here means the resolver is
        matching on substrings and would send an author down a wrong path."""
        for term in ("ownership", "chairperson_title", "competes_in", "defunct_comps"):
            exact = [h for h in fd.resolve(term, self.tree) if h["field"] == term]
            self.assertEqual(exact, [], f"{term} should not resolve exactly")

    def test_container_listing_is_readable(self):
        """A listing must resolve internal ids to readable names where the
        schema has them, rather than echoing `#section7` at the reader."""
        d = fd.container_dictionary("natn", self.tree)
        sections = [f["section"] for f in d["fields"] if "section" in f]
        self.assertIn("National Service", sections)
        self.assertIn("Transfer Rules", sections)
        labels = {f.get("label") for f in d["fields"] if "field" in f}
        self.assertIn("Transfer Windows", labels)
        # a handful of sections carry no label at all; most must be named
        unnamed = [s for s in sections if s.startswith("#section")]
        self.assertLess(len(unnamed), len(sections) / 3)

    def test_resolved_sections_expose_their_fields(self):
        """transfer_rules is reached through a fields_ref, so its 52 children
        only appear if the ref was resolved."""
        d = fd.container_dictionary("natn", self.tree)
        self.assertIn("Transfer Rules", [f.get("section") for f in d["fields"]])
        idx = fmf_tree.flatten(self.tree)
        self.assertGreater(len(idx["transfer_rules"][0]["children"]), 40)

    def test_describe_carries_domain_not_just_name(self):
        """A dictionary entry without type/range/enum is just a name list."""
        idx = fmf_tree.flatten(self.tree)
        d = fd.describe(idx["number_rounds"][0])
        self.assertEqual(d["min"], 0)
        self.assertEqual(d["max"], 20)
        self.assertTrue(d["label"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
