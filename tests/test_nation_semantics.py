"""Offline regression tests for country-pack semantic checks and cup leg rendering."""
from __future__ import annotations

import copy
import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import pyramid_compiler as pc  # noqa: E402


def pyramid_config() -> dict:
    return {
        "nation": 574,
        "season_start": "2026-08-15",
        "season_end": "2027-06-05",
        "tiers": [
            {
                "name": "Upper",
                "_dbid": 9001,
                "teams": 8,
                "promotion_places": 0,
                "relegation_places": 1,
                "league_end": "2027-05-08",
                "bottom_playoff": {
                    "places": 1,
                    "date_leg1": "2027-05-22",
                    "date_leg2": "2027-05-29",
                },
            },
            {
                "name": "Lower",
                "_dbid": 9002,
                "teams": 8,
                "promotion_places": 1,
                "relegation_places": 0,
                "league_end": "2027-05-08",
                "top_playoff": {"places": 1},
            },
        ],
        "cups": [],
    }


class TestCountryPackSemantics(unittest.TestCase):
    def verify(self, cfg: dict) -> dict:
        return pc.verify_semantics(
            cfg, cfg["tiers"], [], {}, int(cfg["nation"]), Path("/definitely/no/index.sqlite")
        )

    def test_spaced_two_leg_playoff_is_valid(self):
        result = self.verify(pyramid_config())
        self.assertEqual(result["errors"], [])
        self.assertTrue(result["ok"])

    def test_engine_blocked_nation_rejected(self):
        cfg = pyramid_config()
        cfg["nation"] = 215446
        result = self.verify(cfg)
        self.assertFalse(result["ok"])
        joined = "\n".join(result["errors"])
        self.assertIn("215446", joined)
        self.assertIn("engine-blocked", joined)
        self.assertIn("52024163", joined)

    def test_playoff_must_start_after_both_leagues_finish(self):
        cfg = pyramid_config()
        cfg["tiers"][1]["league_end"] = "2027-05-30"
        self.assertIn("both league_end", "\n".join(self.verify(cfg)["errors"]))

    def test_playoff_requires_both_legs_and_pair(self):
        cfg = pyramid_config()
        del cfg["tiers"][0]["bottom_playoff"]["date_leg2"]
        self.assertIn("date_leg1 and date_leg2", "\n".join(self.verify(cfg)["errors"]))
        cfg = pyramid_config()
        del cfg["tiers"][1]["top_playoff"]
        self.assertIn("unpaired flat playoff", "\n".join(self.verify(cfg)["errors"]))

    def test_named_move_out_counts_existing_division(self):
        cfg = pyramid_config()
        for tier in cfg["tiers"]:
            for key in ("bottom_playoff", "top_playoff", "league_end"):
                tier.pop(key, None)
            tier["promotion_places"] = tier["relegation_places"] = 0
        cfg["tiers"][0]["teams"] = 10
        base = [{"dbid": 432900 + i, "name": f"Club {i}"} for i in range(11)]
        base[-1] = {"dbid": 432913, "name": "FC Gaitcha"}
        entities = [{"table": "club", "mode": "update", "match": "FC Gaitcha",
                     "attrs": {"division": 9002}}]
        lookup_hit = {"dbid": 432913, "name": "FC Gaitcha", "short_name": "FC Gaitcha"}
        with (
            mock.patch.object(pc, "_index_divisions_known", return_value=True),
            mock.patch.object(pc.db_index, "get_division_clubs",
                              side_effect=lambda dbid, **kwargs: (
                                  base if dbid == 9001 else
                                  [{"dbid": 900200 + i, "name": f"Lower {i}"} for i in range(7)])),
            mock.patch.object(pc.db_index, "lookup", return_value=[lookup_hit]),
            mock.patch.object(pc.db_index, "get_by_dbid",
                              side_effect=lambda entity_type, dbid, **kwargs: {
                                  "dbid": dbid, "name": lookup_hit["name"], "gender": 0}),
        ):
            result = pc.verify_semantics(cfg, cfg["tiers"], entities, {}, 574, Path("."))
            self.assertEqual(result["division_counts"]["9001"]["effective"], 10)
            self.assertEqual(result["errors"], [])
            result = pc.verify_semantics(cfg, cfg["tiers"], [], {}, 574, Path("."))
            self.assertEqual(result["division_counts"]["9001"]["effective"], 11)
            self.assertIn("requires 10 teams, effective count is 11", result["errors"][0])

    def test_cup_second_leg_must_be_ordered_and_inside_season(self):
        cfg = pyramid_config()
        cfg["cups"] = [{
            "name": "Cup", "teams": 2,
            "team_sources": [{"id": "get_division_teams", "competition": 9001}],
            "rounds": [{"matches": 1, "extra_teams": 2,
                        "date": "2027-05-10", "date_2": "2027-05-09"}],
        }]
        self.assertIn("must precede date_2", "\n".join(self.verify(cfg)["errors"]))
        cfg["cups"][0]["rounds"][0]["date_2"] = "2027-06-06"
        self.assertIn("outside season", "\n".join(self.verify(cfg)["errors"]))


class TestCupLegRendering(unittest.TestCase):
    def test_only_semifinal_has_two_legs(self):
        cup = {
            "name": "CFU Cup", "teams": 8,
            "team_sources": [{"id": "get_division_teams", "competition": 9001}],
            "rounds": [
                {"matches": 4, "extra_teams": 8, "date": "2026-08-09"},
                {"matches": 2, "extra_teams": 0, "date": "2026-11-22", "date_2": "2026-11-26"},
                {"matches": 1, "extra_teams": 0, "date": "2026-11-30"},
            ],
        }
        xml = pc._render_cup(cup, 9003, 9001, lambda dbid: dbid, 3, 2000)
        root = ET.fromstring(f"<root>{xml}</root>")
        rounds = root.findall(".//list[@id='rounds']/record")
        self.assertEqual(len(rounds), 3)
        self.assertEqual(
            [int(r.find("integer[@id='number_legs']").get("value")) for r in rounds],
            [1, 2, 1],
        )
        semi = rounds[1]
        self.assertEqual(semi.find("record[@id='date']/integer[@id='day_of_month']").get("value"), "22")
        self.assertEqual(semi.find("record[@id='date_2']/integer[@id='day_of_month']").get("value"), "26")
        self.assertEqual(semi.find("record[@id='date_2']/string[@id='match_rules']").get("value"), "extra_time, pen")
        self.assertEqual(len(root.findall(".//record[@id='date_2']")), 1)


if __name__ == "__main__":
    unittest.main()
