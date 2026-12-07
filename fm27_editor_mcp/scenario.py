#!/usr/bin/env python3
"""Build and validate FM27 editor test scenarios (.scn JSON).

Schema recovered from editor.exe (see docs/scenario_schema.md). Validation mirrors the
editor's own checks so an authoring loop fails locally with the same wording the
editor would use, before a slow sim is spent.
"""
from __future__ import annotations

import json
from pathlib import Path

GENDERS = {"male", "female"}
RESULT_TYPES = {"win", "draw", "loss"}
TEAM_TYPES = {"first_team", "reserve", "b_team", "u23", "u21", "u19", "u18"}
RESULT_PRIORITIES = {"both", "opponent"}


class ScenarioError(ValueError):
    """Raised with the editor's own message shape."""

    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__("; ".join(errors))


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _uid(v, where: str, errors: list[str], maximum: int | None = None) -> None:
    if not _is_int(v):
        errors.append(f"{where}: required integer is missing or not a number")
    elif maximum is not None and not 0 <= v <= maximum:
        errors.append(f"{where}: must be between 0 and {maximum}")


def validate(scn: dict, supported_version: int = 1) -> list[str]:
    """Return a list of problems. Empty list means the editor should accept it."""
    errors: list[str] = []
    if not isinstance(scn, dict):
        return ["scenario file root must be a JSON object"]

    v = scn.get("version")
    if not _is_int(v):
        errors.append("version: required integer is missing or not a number")
    elif v < 1:
        errors.append("version: must be a positive integer")
    elif v > supported_version:
        errors.append(f"version: scenario file is version {v} but this editor supports up to version {supported_version}")

    if not isinstance(scn.get("format_fingerprint"), str):
        errors.append("format_fingerprint: must be a string")

    scope = scn.get("test_scope")
    if not isinstance(scope, dict):
        errors.append("test_scope: required section is missing or not an object")
        scope = {}

    nations = scope.get("nations")
    if nations is None:
        errors.append("test_scope.nations: at least one nation is required")
    elif not isinstance(nations, list):
        errors.append("test_scope.nations: must be an array")
    elif not nations:
        errors.append("test_scope.nations: at least one nation is required")
    else:
        for n in nations:
            if not isinstance(n, dict):
                errors.append("test_scope.nations: must be an object")
                continue
            _uid(n.get("uid"), "test_scope.nations uid", errors)
            g = n.get("gender")
            if g is None:
                errors.append("test_scope.nations gender: is required; must be male or female")
            elif g not in GENDERS:
                errors.append("test_scope.nations gender: must be male or female")

    rs = scn.get("run_seasons")
    if rs is None:
        errors.append("run_seasons: required integer is missing or not a number")
    elif not _is_int(rs):
        errors.append("run_seasons: must be an integer")
    elif rs < 1:
        errors.append("run_seasons: must be at least 1")

    for i, r in enumerate(scn.get("forced_results") or []):
        p = f"forced_results[{i}]"
        if not isinstance(r, dict):
            errors.append(f"{p}: must be an object")
            continue
        _uid(r.get("team"), f"{p}.team", errors)
        _uid(r.get("opponent"), f"{p}.opponent", errors)
        _uid(r.get("competition"), f"{p}.competition", errors)
        rt = r.get("result_type")
        if rt is None:
            errors.append(f"{p}.result_type: required; must be one of win, draw, loss")
        elif rt not in RESULT_TYPES:
            errors.append(f"{p}.result_type: must be one of win, draw, loss")
        tt = r.get("team_type")
        if tt is not None and tt not in TEAM_TYPES:
            errors.append(f"{p}.team_type: must be one of first_team, reserve, b_team, u23, u21, u19, u18")
        rp = r.get("result_priority")
        if rp is not None and rp not in RESULT_PRIORITIES:
            errors.append(f"{p}.result_priority: must be one of both, opponent")

    for i, f in enumerate(scn.get("forced_positions") or []):
        p = f"forced_positions[{i}]"
        if not isinstance(f, dict):
            errors.append(f"{p}: must be an object")
            continue
        _uid(f.get("team"), f"{p}.team", errors)
        _uid(f.get("competition"), f"{p}.competition", errors)
        if f.get("stage") is None:
            errors.append(f"{p}.stage: required; a forced position must name the competition stage it applies to (0 for a single-stage league)")
        else:
            _uid(f.get("stage"), f"{p}.stage", errors, maximum=127)
        fp = f.get("finishing_position")
        if fp is None:
            errors.append(f"{p}.finishing_position: required integer is missing or not a number")
        elif not _is_int(fp):
            errors.append(f"{p}.finishing_position: must be an integer")
        elif not 1 <= fp <= 127:
            errors.append(f"{p}.finishing_position: must be between 1 and 127")

    for i, c in enumerate(scn.get("club_coefficients") or []):
        p = f"club_coefficients[{i}]"
        if not isinstance(c, dict):
            errors.append(f"{p}: must be an object")
            continue
        _uid(c.get("team"), f"{p}.team", errors)
        _years(c.get("years"), f"{p}.years", errors)

    for i, c in enumerate(scn.get("nation_coefficients") or []):
        p = f"nation_coefficients[{i}]"
        if not isinstance(c, dict):
            errors.append(f"{p}: must be an object")
            continue
        _uid(c.get("uid"), f"{p}.uid", errors)
        _years(c.get("years"), f"{p}.years", errors)

    return errors


def _years(years, where: str, errors: list[str]) -> None:
    if not isinstance(years, list):
        errors.append(f"{where}: required; must be an array of one or more per-year coefficient values")
        return
    if not years:
        errors.append(f"{where}: must hold at least one per-year coefficient value")
    for j, y in enumerate(years):
        if not isinstance(y, (int, float)) or isinstance(y, bool):
            errors.append(f"{where}[{j}]: must be a number")
        elif y < 0:
            errors.append(f"{where}[{j}]: must be zero or greater")


def build(nation_uid: int, gender: str = "male", run_seasons: int = 1,
          fingerprint: str = "", version: int = 1) -> dict:
    """Minimal valid scenario. Forced results and positions get added per test case."""
    return {
        "version": version,
        "test_scope": {"nations": [{"uid": nation_uid, "gender": gender}]},
        "run_seasons": run_seasons,
        "format_fingerprint": fingerprint,
    }


def write(scn: dict, path: str | Path, supported_version: int = 1) -> Path:
    errors = validate(scn, supported_version)
    if errors:
        raise ScenarioError(errors)
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(scn, indent=1), encoding="utf-8")
    return p


def read(path: str | Path, supported_version: int = 1) -> dict:
    scn = json.loads(Path(path).read_text(encoding="utf-8"))
    errors = validate(scn, supported_version)
    if errors:
        raise ScenarioError(errors)
    return scn


if __name__ == "__main__":
    import sys

    if len(sys.argv) < 3:
        print("usage: scenario.py <nation_uid> <out.scn> [seasons] [gender]")
        raise SystemExit(2)
    seasons = int(sys.argv[3]) if len(sys.argv) > 3 else 1
    gender = sys.argv[4] if len(sys.argv) > 4 else "male"
    print(write(build(int(sys.argv[1]), gender, seasons, "cli"), sys.argv[2]))
