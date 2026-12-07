#!/usr/bin/env python3
"""Operator evidence receipt binding for readable FMFs.

Run: python3 -m unittest tests.test_fmf_evidence -v
"""
from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
TOOLS = REPO / "tools"
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(REPO))

import fmf_codec  # noqa: E402
import fmf_evidence  # noqa: E402


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _synthetic_fmf() -> bytes:
    doc = fmf_codec.CbdDocument(
        header=fmf_codec.TlvRecord([
            fmf_codec.TlvField("dchc", fmf_codec.WT_UINT64, 0),
            fmf_codec.TlvField("desc", fmf_codec.WT_STRING, "Evidence"),
            fmf_codec.TlvField("vers", fmf_codec.WT_INT16, 3756),
            fmf_codec.TlvField(
                "verf",
                fmf_codec.WT_LIST,
                [fmf_codec.TlvValue(fmf_codec.WT_STRING, "27.0.0")],
            ),
        ]),
        meta=fmf_codec.TlvRecord([
            fmf_codec.TlvField("svvs", fmf_codec.WT_STRING, "2700"),
            fmf_codec.TlvField("desc", fmf_codec.WT_STRING, "Evidence"),
        ]),
        db_changes=[],
    )
    dbc = fmf_codec.serialize_cbd(doc)
    aom = fmf_codec.DetailsAom(
        version=4,
        handler="LEAGUE_DATA_UPDATE_TYPE_HANDLER",
        title="Evidence",
        description="",
        author="test",
        steam_id=None,
    ).serialize()
    dbc_meta = fmf_codec.TocFile("Evidence", ".dbc", 0, 0, len(dbc))
    aom_meta = fmf_codec.TocFile("details", ".aom", 0, 0, len(aom))
    arch = fmf_codec.FmfArchive(
        magic=fmf_codec.AFE_MAGIC,
        version=8,
        comp_flag=0,
        root_name="",
        toc_tree=fmf_codec.TocDir(
            "",
            files=[dbc_meta],
            dirs=[fmf_codec.TocDir("_data", files=[aom_meta])],
        ),
        members=[
            ("Evidence.dbc", dbc_meta, dbc),
            ("_data/details.aom", aom_meta, aom),
        ],
    )
    return fmf_codec.write_fmf(arch)


class EvidenceCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.fmf = self.dir / "pack.fmf"
        self.fmf.write_bytes(_synthetic_fmf())
        self.fmf_sha = _sha(self.fmf.read_bytes())
        self.shot = self.dir / "obs.txt"
        self.shot.write_text("season finished green\n", encoding="utf-8")
        self.shot_sha = _sha(self.shot.read_bytes())

    def tearDown(self):
        self.tmp.cleanup()

    def _receipt(self, **overrides):
        body = {
            "fmf_path": str(self.fmf),
            "fmf_sha256": self.fmf_sha,
            "base_database_version": "2700",
            "gate": "rules_test",
            "outcome": "pass",
            "evidence": {
                "path": str(self.shot),
                "sha256": self.shot_sha,
                "observation": "rules test panel all green",
            },
        }
        body.update(overrides)
        if "evidence" in overrides and isinstance(overrides["evidence"], dict):
            ev = {
                "path": str(self.shot),
                "sha256": self.shot_sha,
                "observation": "rules test panel all green",
            }
            ev.update(overrides["evidence"])
            body["evidence"] = ev
        return body

    def test_valid_receipt_is_operator_observed(self):
        result = fmf_evidence.verify_receipt(
            self._receipt(), base_database_version="2700"
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["outcome_kind"], "operator-observed")
        self.assertEqual(result["outcome"], "pass")
        self.assertTrue(result["fmf_readable"])
        self.assertEqual(result["certifies"], [])
        self.assertIn("automatic pass from digest", result["does_not_certify"])
        self.assertIn("automatic pass from verf", result["does_not_certify"])

    def test_season_sim_requires_tiers_and_end_date(self):
        bare = self._receipt(gate="season_sim")
        bad = fmf_evidence.verify_receipt(bare, base_database_version="2700")
        self.assertFalse(bad["ok"])
        self.assertTrue(any("active_tiers" in e for e in bad["errors"]))
        self.assertTrue(any("sim_end_date" in e for e in bad["errors"]))

        good = fmf_evidence.verify_receipt(
            self._receipt(
                gate="season_sim",
                active_tiers=[1, 2],
                sim_end_date="2030-06-01",
                evidence={"observation": "sim reached June 2030"},
            ),
            base_database_version="2700",
        )
        self.assertTrue(good["ok"])
        self.assertEqual(good["gate"], "season_sim")

    def test_rejects_unknown_gate(self):
        result = fmf_evidence.verify_receipt(
            self._receipt(gate="editor_stock_cli"),
            base_database_version="2700",
        )
        self.assertFalse(result["ok"])
        self.assertTrue(any("gate" in e for e in result["errors"]))

    def test_rejects_base_database_mismatch(self):
        result = fmf_evidence.verify_receipt(
            self._receipt(base_database_version="2700"),
            base_database_version="2600",
        )
        self.assertFalse(result["ok"])
        self.assertTrue(any("base_database_version" in e for e in result["errors"]))

    def test_rejects_fmf_hash_mismatch(self):
        result = fmf_evidence.verify_receipt(
            self._receipt(fmf_sha256="0" * 64),
            base_database_version="2700",
        )
        self.assertFalse(result["ok"])
        self.assertTrue(any("fmf_sha256" in e for e in result["errors"]))

    def test_rejects_unreadable_fmf(self):
        junk = self.dir / "junk.fmf"
        junk.write_bytes(b"not-an-fmf")
        result = fmf_evidence.verify_receipt(
            self._receipt(fmf_path=str(junk), fmf_sha256=_sha(b"not-an-fmf")),
            base_database_version="2700",
        )
        self.assertFalse(result["ok"])
        self.assertFalse(result["fmf_readable"])
        self.assertTrue(any("readable" in e for e in result["errors"]))

    def test_rejects_missing_observation_and_evidence_file(self):
        result = fmf_evidence.verify_receipt(
            self._receipt(
                evidence={
                    "path": str(self.dir / "missing.png"),
                    "sha256": "a" * 64,
                    "observation": "",
                }
            ),
            base_database_version="2700",
        )
        self.assertFalse(result["ok"])
        self.assertTrue(any("evidence.path" in e or "not found" in e for e in result["errors"]))
        self.assertTrue(any("observation" in e for e in result["errors"]))

    def test_rejects_digest_or_verf_as_certification(self):
        for banned in ("digest", "verf"):
            result = fmf_evidence.verify_receipt(
                self._receipt(**{banned: ["27.0.0"]}),
                base_database_version="2700",
            )
            self.assertFalse(result["ok"])
            self.assertTrue(any(banned in e for e in result["errors"]))

    def test_cli_verify_exit_codes(self):
        receipt_path = self.dir / "receipt.json"
        receipt_path.write_text(
            json.dumps(self._receipt()), encoding="utf-8"
        )
        self.assertEqual(
            fmf_evidence.main(
                [
                    "verify",
                    str(receipt_path),
                    "--base-database-version",
                    "2700",
                ]
            ),
            0,
        )
        bad_path = self.dir / "bad.json"
        bad_path.write_text(
            json.dumps(self._receipt(gate="nope")), encoding="utf-8"
        )
        self.assertEqual(
            fmf_evidence.main(
                [
                    "verify",
                    str(bad_path),
                    "--base-database-version",
                    "2700",
                ]
            ),
            1,
        )

    def test_all_approved_gates_accepted(self):
        for gate in fmf_evidence.GATES:
            extra = {}
            if gate == "season_sim":
                extra = {"active_tiers": [0], "sim_end_date": "2028-05-01"}
            result = fmf_evidence.verify_receipt(
                self._receipt(gate=gate, **extra),
                base_database_version="2700",
            )
            self.assertTrue(result["ok"], gate)


if __name__ == "__main__":
    unittest.main()
