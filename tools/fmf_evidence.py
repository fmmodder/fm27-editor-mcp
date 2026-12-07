#!/usr/bin/env python3
"""Verify an operator evidence receipt against a readable .fmf.

Gates 2–4 in plan.py refuse to auto-pass on stock CLI / digest / verf. This
tool is the separate path: an operator records what they observed, and this CLI
checks that the receipt binds that observation to an exact FMF bytes hash and
base database version. It never certifies a test from digest or verf alone.

Usage:
    python3 tools/fmf_evidence.py verify receipt.json --base-database-version 2700
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import fmf_codec  # noqa: E402

GATES = (
    "rules_test",
    "test_competitions",
    "season_sim",
    "club_entry",
    "international_entry",
    "graphics",
)

OUTCOME_KIND = "operator-observed"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def _require_str(obj: dict[str, Any], key: str) -> str:
    val = obj.get(key)
    if not isinstance(val, str) or not val.strip():
        raise ValueError(f"receipt.{key} must be a non-empty string")
    return val.strip()


def _load_receipt(path: Path) -> dict[str, Any]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("receipt must be a JSON object")
    return raw


def verify_receipt(
    receipt: dict[str, Any],
    *,
    base_database_version: str,
    receipt_dir: Path | None = None,
) -> dict[str, Any]:
    """Validate a receipt. Outcome is always labeled operator-observed."""
    errors: list[str] = []
    base = (base_database_version or "").strip()
    if not base:
        raise ValueError("--base-database-version is required")

    # Never treat digest/verf as certification inputs.
    for banned in ("digest", "verf"):
        if banned in receipt:
            errors.append(
                f"receipt must not use {banned!r}; "
                "digest/verf never certify a test"
            )

    gate = receipt.get("gate")
    if gate not in GATES:
        errors.append(
            "receipt.gate must be one of: " + ", ".join(GATES)
        )

    claimed_base = receipt.get("base_database_version")
    if not isinstance(claimed_base, str) or not claimed_base.strip():
        errors.append("receipt.base_database_version must be a non-empty string")
    elif claimed_base.strip() != base:
        errors.append(
            "base_database_version mismatch: receipt=%r explicit=%r"
            % (claimed_base.strip(), base)
        )

    fmf_path_s = receipt.get("fmf_path")
    claimed_fmf_sha = receipt.get("fmf_sha256")
    fmf_ok = False
    fmf_sha = None
    if not isinstance(fmf_path_s, str) or not fmf_path_s.strip():
        errors.append("receipt.fmf_path must be a non-empty string")
        fmf_path = None
    else:
        fmf_path = Path(fmf_path_s.strip())
        if not fmf_path.is_absolute() and receipt_dir is not None:
            fmf_path = (receipt_dir / fmf_path).resolve()
        if not fmf_path.is_file():
            errors.append("fmf_path not found: %s" % fmf_path)
        else:
            fmf_bytes = fmf_path.read_bytes()
            fmf_sha = sha256_bytes(fmf_bytes)
            if not isinstance(claimed_fmf_sha, str) or not claimed_fmf_sha.strip():
                errors.append("receipt.fmf_sha256 must be a non-empty string")
            elif fmf_sha != claimed_fmf_sha.strip().lower():
                errors.append(
                    "fmf_sha256 mismatch: file=%s receipt=%s"
                    % (fmf_sha, claimed_fmf_sha.strip().lower())
                )
            else:
                try:
                    fmf_codec.read_fmf(fmf_bytes)
                    fmf_ok = True
                except Exception as exc:
                    errors.append("fmf not readable via codec: %s" % exc)

    evidence = receipt.get("evidence")
    if not isinstance(evidence, dict):
        errors.append("receipt.evidence must be an object")
        evidence = {}
    ev_path_s = evidence.get("path")
    ev_sha = evidence.get("sha256")
    observation = evidence.get("observation")
    if not isinstance(ev_path_s, str) or not ev_path_s.strip():
        errors.append("receipt.evidence.path must be a non-empty string")
    else:
        ev_path = Path(ev_path_s.strip())
        if not ev_path.is_absolute() and receipt_dir is not None:
            ev_path = (receipt_dir / ev_path).resolve()
        if not ev_path.is_file():
            errors.append("evidence.path not found: %s" % ev_path)
        else:
            actual_ev = sha256_file(ev_path)
            if not isinstance(ev_sha, str) or not ev_sha.strip():
                errors.append("receipt.evidence.sha256 must be a non-empty string")
            elif actual_ev != ev_sha.strip().lower():
                errors.append(
                    "evidence.sha256 mismatch: file=%s receipt=%s"
                    % (actual_ev, ev_sha.strip().lower())
                )
    if not isinstance(observation, str) or not observation.strip():
        errors.append("receipt.evidence.observation must be a non-empty string")

    if gate == "season_sim":
        tiers = receipt.get("active_tiers")
        if not isinstance(tiers, list) or not tiers:
            errors.append("season_sim requires non-empty receipt.active_tiers")
        elif not all(isinstance(t, int) and not isinstance(t, bool) for t in tiers):
            errors.append("receipt.active_tiers must be a list of integers")
        end = receipt.get("sim_end_date")
        if not isinstance(end, str) or not end.strip():
            errors.append("season_sim requires receipt.sim_end_date")

    outcome = receipt.get("outcome")
    if outcome not in ("pass", "fail"):
        errors.append("receipt.outcome must be 'pass' or 'fail'")

    ok = not errors
    return {
        "ok": ok,
        "outcome_kind": OUTCOME_KIND,
        "gate": gate if gate in GATES else None,
        "outcome": outcome if outcome in ("pass", "fail") else None,
        "base_database_version": base,
        "fmf_readable": fmf_ok,
        "fmf_sha256": fmf_sha,
        "errors": errors,
        "certifies": [],
        "does_not_certify": [
            "automatic pass from digest",
            "automatic pass from verf",
            "editor stock CLI base-DB runs",
        ],
        "note": (
            "reported outcome is operator-observed; "
            "this tool verifies receipt binding only"
        ),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Verify an operator evidence receipt for an FMF artifact"
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_v = sub.add_parser("verify", help="verify a receipt JSON against an FMF")
    p_v.add_argument("receipt", type=Path)
    p_v.add_argument(
        "--base-database-version",
        required=True,
        help="exact base database version the operator used (e.g. 2700)",
    )

    args = ap.parse_args(argv)
    if args.cmd == "verify":
        receipt_path = args.receipt.resolve()
        receipt = _load_receipt(receipt_path)
        result = verify_receipt(
            receipt,
            base_database_version=args.base_database_version,
            receipt_dir=receipt_path.parent,
        )
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0 if result["ok"] else 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
