import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fm27_editor_mcp import scenario


def valid(**over):
    s = scenario.build(129, "male", 1, "fp")
    s.update(over)
    return s


class TestScenario(unittest.TestCase):
    def test_minimal_is_clean(self):
        self.assertEqual(scenario.validate(valid()), [])

    def test_root_must_be_object(self):
        self.assertEqual(scenario.validate([]), ["scenario file root must be a JSON object"])

    def test_version_required_and_positive(self):
        s = valid()
        del s["version"]
        self.assertIn("version: required integer is missing or not a number", scenario.validate(s))
        self.assertIn("version: must be a positive integer", scenario.validate(valid(version=0)))

    def test_version_too_new(self):
        errs = scenario.validate(valid(version=99), supported_version=1)
        self.assertTrue(any("supports up to version 1" in e for e in errs))

    def test_fingerprint_must_be_string(self):
        self.assertIn("format_fingerprint: must be a string", scenario.validate(valid(format_fingerprint=5)))

    def test_test_scope_required(self):
        s = valid()
        del s["test_scope"]
        self.assertIn("test_scope: required section is missing or not an object", scenario.validate(s))

    def test_nations_required(self):
        self.assertIn("test_scope.nations: at least one nation is required",
                      scenario.validate(valid(test_scope={"nations": []})))

    def test_uid_accepts_nation_129(self):
        self.assertEqual(scenario.validate(valid(test_scope={"nations": [{"uid": 129, "gender": "male"}]})), [])

    def test_stage_range(self):
        s = valid(forced_positions=[{"team": 1, "competition": 3, "stage": 200, "finishing_position": 3}])
        self.assertIn("forced_positions[0].stage: must be between 0 and 127", scenario.validate(s))

    def test_gender_enum(self):
        self.assertIn("test_scope.nations gender: must be male or female",
                      scenario.validate(valid(test_scope={"nations": [{"uid": 129, "gender": "x"}]})))

    def test_run_seasons_floor(self):
        self.assertIn("run_seasons: must be at least 1", scenario.validate(valid(run_seasons=0)))

    def test_forced_result_enums(self):
        s = valid(forced_results=[{"team": 1, "opponent": 2, "competition": 3,
                                   "result_type": "thrashing", "team_type": "u99"}])
        errs = scenario.validate(s)
        self.assertIn("forced_results[0].result_type: must be one of win, draw, loss", errs)
        self.assertIn("forced_results[0].team_type: must be one of first_team, reserve, b_team, u23, u21, u19, u18", errs)

    def test_forced_result_needs_type(self):
        s = valid(forced_results=[{"team": 1, "opponent": 2, "competition": 3}])
        self.assertIn("forced_results[0].result_type: required; must be one of win, draw, loss",
                      scenario.validate(s))

    def test_forced_position_range_and_stage(self):
        s = valid(forced_positions=[{"team": 1, "competition": 3, "finishing_position": 200}])
        errs = scenario.validate(s)
        self.assertIn("forced_positions[0].finishing_position: must be between 1 and 127", errs)
        self.assertTrue(any("must name the competition stage" in e for e in errs))

    def test_coefficient_years(self):
        s = valid(club_coefficients=[{"team": 1, "years": []}],
                  nation_coefficients=[{"uid": 129, "years": [-1]}])
        errs = scenario.validate(s)
        self.assertIn("club_coefficients[0].years: must hold at least one per-year coefficient value", errs)
        self.assertIn("nation_coefficients[0].years[0]: must be zero or greater", errs)

    def test_write_refuses_invalid(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(scenario.ScenarioError):
                scenario.write(valid(run_seasons=0), Path(d) / "x.scn")

    def test_round_trip(self):
        with tempfile.TemporaryDirectory() as d:
            p = scenario.write(valid(), Path(d) / "x.scn")
            self.assertEqual(scenario.read(p)["test_scope"]["nations"][0]["uid"], 129)


if __name__ == "__main__":
    unittest.main()
