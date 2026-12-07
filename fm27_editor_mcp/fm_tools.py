"""FM27 pre-game editor file tools.

Single point of knowledge for paths, headers, and version stamps.
No other module should hardcode compatdata paths or the afe magic.
"""

import os
import re
import shutil
import subprocess
from pathlib import Path

from . import paths as _paths

# --- paths resolved cross-platform via fm27_editor_mcp.paths (env-overridable) ---
EDITOR_EXE = _paths.editor_exe()
EDITOR_DATA_DIR = _paths.editor_data_dir()
GAME_DATA_DIR = _paths.game_data_dir()
DB_VERSIONS_DIR = _paths.db_versions_dir()

AFE_MAGIC = b"\x02\x01afe."
FMF_MAGIC = b"\x02\x01fmf."
TARGET_DB_VERSION = "2700"
TARGET_GAME_VERSION = "27.0.0"


def list_editor_data(which="both"):
    """List .fmf files in editor-data folder(s). which: editor|game|both."""
    dirs = []
    if which in ("editor", "both"):
        dirs.append(("editor", EDITOR_DATA_DIR))
    if which in ("game", "both"):
        dirs.append(("game", GAME_DATA_DIR))
    out = []
    for label, d in dirs:
        if not d.exists():
            out.append({"folder": label, "path": str(d), "exists": False, "files": []})
            continue
        files = sorted(d.glob("*.fmf"))
        out.append({
            "folder": label,
            "path": str(d),
            "exists": True,
            "count": len(files),
            "files": [
                {"name": f.name, "size": f.stat().st_size} for f in files
            ],
        })
    return out


def check_header(path):
    """Verify afe magic on a .fmf path. Returns dict with kind."""
    p = Path(path)
    if not p.exists():
        return {"path": str(p), "exists": False, "kind": "missing"}
    head = p.read_bytes()[:6]
    if head == AFE_MAGIC:
        kind = "editor-data"
    elif head == FMF_MAGIC:
        kind = "game-archive"
    else:
        kind = "unknown"
    return {"path": str(p), "exists": True, "kind": kind,
            "magic_hex": head.hex(), "size": p.stat().st_size}


def check_version(xml_path=None, xml_text=None):
    """Report DB versions present; optionally parse orvs/svvs from XML."""
    result = {"db_versions": [], "target": TARGET_DB_VERSION}
    if DB_VERSIONS_DIR.exists():
        result["db_versions"] = sorted(
            d.name for d in DB_VERSIONS_DIR.iterdir() if d.is_dir()
        )
    text = xml_text
    if text is None and xml_path is not None:
        text = Path(xml_path).read_text(errors="replace")
    if text:
        result["orvs"] = _find_stamp(text, "orvs")
        result["svvs"] = _find_stamp(text, "svvs")
        result["verf"] = _find_verf(text)
    return result


def _find_stamp(text, key):
    m = re.search(r'<string id="%s" value="([^"]+)"/>' % key, text)
    return m.group(1) if m else None


def _find_verf(text):
    m = re.search(r'<list id="verf">\s*<string value="([^"]+)"\s*/>', text)
    return m.group(1) if m else None


def rebase_xml(xml_text, target_db=TARGET_DB_VERSION,
               target_game=TARGET_GAME_VERSION):
    """Rebase rules XML stamps to FM27. Pure text transform."""
    def _rewrite_verf_block(m):
        return re.sub(
            r'(<string value=")[^"]+("\s*/>)',
            r"\g<1>%s\g<2>" % target_game,
            m.group(0),
        )

    out = xml_text
    out = re.sub(r'<list id="verf">.*?</list>', _rewrite_verf_block, out, flags=re.S)
    out = re.sub(r'(<string id="orvs" value=")[^"]+(")',
                 r"\g<1>%s\g<2>" % target_db, out)
    out = re.sub(r'(<string id="svvs" value=")[^"]+(")',
                 r"\g<1>%s\g<2>" % target_db, out)
    return out


def sync_to_game(filename, overwrite=False, src_dir=None):
    """Copy a .fmf from Editor 27/editor data to the game folder."""
    src = Path(src_dir) if src_dir else EDITOR_DATA_DIR / filename
    dst = GAME_DATA_DIR / filename
    if not src.exists():
        return {"ok": False, "error": "source not found: %s" % src}
    if dst.exists() and not overwrite:
        return {"ok": False,
                "error": "destination exists (pass overwrite=True): %s" % dst}
    GAME_DATA_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    return {"ok": True, "src": str(src), "dst": str(dst),
            "size": dst.stat().st_size}


PREFS_DIR = _paths.editor_prefs_dir()
LOG_DIR = _paths.editor_logs_dir()

# Preference keys that switch the editor into a headless test mode.
# Verified 2026-11-14: the editor logs "Checking for FM Test setting" and,
# when the preference is absent, boots the GUI and never exits. Creating
# run_fm_test.xml makes the same binary run the suite and exit rc=0.
TEST_MODE_PREFS = ("run_fm_test", "run_fmt_test", "run_fmm_test")


def _write_pref(key, kind, value):
    """Write one preference file in the editor's own format (CRLF)."""
    PREFS_DIR.mkdir(parents=True, exist_ok=True)
    path = PREFS_DIR / ("%s.xml" % key)
    body = '\r\n\t<%s id="value" value="%s"/>\r\n' % (kind, value)
    path.write_bytes(("<record>" + body + "</record>\r\n").encode("utf-8"))
    return path


def read_pref(key):
    """Read a preference file back as raw text, or None."""
    path = PREFS_DIR / ("%s.xml" % key)
    return path.read_text(errors="replace") if path.exists() else None


def set_test_mode(on=True, which="run_fm_test"):
    """Enable/disable headless test mode. This is the master switch.

    Without it the editor ignores every test flag and just opens the GUI.
    """
    if which not in TEST_MODE_PREFS:
        return {"ok": False, "error": "unknown test pref: %s" % which}
    path = _write_pref(which, "boolean", "true" if on else "false")
    return {"ok": True, "pref": which, "enabled": bool(on), "path": str(path)}


def test_mode_enabled(which="run_fm_test"):
    """Report whether headless test mode is currently armed."""
    text = read_pref(which)
    return {"pref": which, "exists": text is not None,
            "enabled": bool(text and 'value="true"' in text),
            "path": str(PREFS_DIR / ("%s.xml" % which))}


def _find_editor_pids():
    """Return (running: bool | None, pids: list[str]) cross-platform (Windows, macOS, Linux)."""
    import subprocess as _sp
    import sys as _sys_mod

    try:
        if _sys_mod.platform.startswith("win"):
            out = _sp.run(
                ["tasklist", "/FI", "IMAGENAME eq editor.exe", "/FO", "CSV", "/NH"],
                capture_output=True, text=True, timeout=5,
            )
            if out.returncode != 0:
                return None, []
            pids = []
            for line in (out.stdout or "").splitlines():
                if "editor.exe" in line.lower():
                    parts = [p.strip().strip('"') for p in line.split(",")]
                    if len(parts) >= 2 and parts[1].isdigit():
                        pids.append(parts[1])
            return bool(pids), pids
        if _sys_mod.platform == "darwin":
            out = _sp.run(
                ["pgrep", "-if", "Football Manager 27 Editor"],
                capture_output=True, text=True, timeout=5,
            )
            pids = [ln.strip() for ln in (out.stdout or "").splitlines() if ln.strip().isdigit()]
            return (out.returncode == 0 and bool(pids)), pids
        out = _sp.run(["pgrep", "-af", "editor.exe"], capture_output=True,
                      text=True, timeout=5)
        pids = [line.split()[0] for line in (out.stdout or "").splitlines() if line.strip()]
        return (out.returncode == 0 and bool(pids)), pids
    except (OSError, _sp.SubprocessError):
        return None, []                               # unknown, not False


def editor_state():
    """Everything a write needs to know before it acts.

    Returns values, not verdicts: plan.py decides what an unanswered probe
    means, and it treats unanswered as refusal.
    """
    running, pids = _find_editor_pids()
    armed = test_mode_enabled()
    return {
        "editor_running": running,
        "editor_pids": pids,
        "test_mode_armed": "yes" if armed["enabled"] else "no",
        "editor_exe_present": "yes" if EDITOR_EXE.exists() else "no",
        "data_dirs_present": ("yes" if EDITOR_DATA_DIR.is_dir()
                              and GAME_DATA_DIR.is_dir() else "no"),
        "paths": {"editor_exe": str(EDITOR_EXE),
                  "editor_data": str(EDITOR_DATA_DIR),
                  "game_data": str(GAME_DATA_DIR)},
    }


def read_editor_log(tail_chars=20000):
    """Return the editor session log (editor.txt), newest content last."""
    path = LOG_DIR / "editor.txt"
    if not path.exists():
        return {"exists": False, "path": str(path), "text": ""}
    text = path.read_text(errors="replace")
    return {"exists": True, "path": str(path), "size": len(text),
            "text": text[-tail_chars:]}


def parse_test_log(text):
    """Turn an editor.txt session log into a pass/fail verdict.

    Signals come from the editor's own strings:
      "Testing league requirements... / All Ok"
      "All Ok after fixing up broken leagues"
      "Starting FM test (...)"
      "Operations finished in ..."
      "ERROR: ..." lines that are not the known benign pre-parse noise
    """
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    benign = (
        "ERROR: no leagues specified for test",
        "ERROR: invalid end date:",
        "ERROR: could not find the starting save to load",
    )
    errors, starts, ok_checks, finished = [], [], 0, None
    for ln in lines:
        if ln.startswith("ERROR:"):
            if not any(ln.startswith(b) for b in benign):
                errors.append(ln)
        if "Starting FM test" in ln or "Starting FMT test" in ln \
                or "Starting FMM test" in ln:
            starts.append(ln)
        if ln.endswith("All Ok") or ln.endswith("All Ok after fixing up broken leagues"):
            ok_checks += 1
        if "Operations finished in" in ln:
            finished = ln
    return {
        "test_passes": len(starts),
        "league_requirement_checks_ok": ok_checks,
        "completed": finished is not None,
        "finished_line": finished,
        "hard_errors": errors,
        "passed": bool(starts) and not errors and finished is not None,
        "benign_noise": [ln for ln in lines
                         if any(ln.startswith(b) for b in benign)],
    }


def run_tests(scn_path, leagues=None, seed=42, timeout=600,
              use_fmf_format=None, extra_flags=None, wait_for_exit=True):
    """Run the FM27 editor test harness headlessly and report the verdict.

    Verified 2026-11-14 against editor build 27.0.1+2****34.

    Two things must both be true or nothing happens:
      1. The `run_fm_test` preference must exist and be true (set_test_mode).
         Without it the editor opens the GUI and never exits.
      2. Flags must be SINGLE-DASH and must PRECEDE the scenario path.
         The binary contains no "--double-dash" strings at all, so
         --random_seed / --save_tests are unknown tokens and are dropped.

    With both satisfied the editor runs 8 FM test passes, logs "All Ok" on
    league requirements, prints "Operations finished in ...", and exits 0
    in roughly 30 seconds.

    Args:
      scn_path:     scenario .scn to feed the importer (positional arg).
      leagues:      accepted but inert. See the note on this below: the editor has
                    no leagues option, so this selects nothing.
      seed:         -random_seed value (whole number >= 1).
      timeout:      hard cap in seconds.
      use_fmf_format: if set, writes the use_fmf_format preference.
      extra_flags:  extra single-dash flags, e.g. ["-single_test"].
      wait_for_exit: if False, launch and return immediately (GUI mode).
    """
    import pathlib
    import time

    scn = pathlib.Path(scn_path).resolve()
    if not scn.exists():
        return {"ok": False, "error": "scenario not found: %s" % scn}

    armed = test_mode_enabled()
    if not armed["enabled"]:
        set_test_mode(True)

    if use_fmf_format is not None:
        _write_pref("use_fmf_format", "boolean",
                    "true" if use_fmf_format else "false")

    env = dict(os.environ)
    if _sys.platform.startswith("linux"):
        env.update({
            "XDG_RUNTIME_DIR": env.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"),
            "DISPLAY": env.get("DISPLAY", ":0"),
            "SteamAppId": _paths.EDITOR_APP_ID,
            "SteamGameId": _paths.EDITOR_APP_ID,
            "STEAM_COMPAT_DATA_PATH": str(_paths.editor_compat_data_dir()),
            "STEAM_COMPAT_CLIENT_INSTALL_PATH": str(STEAM),
        })

    flags = ["-save_tests", "-random_seed", str(int(seed))]
    # No -leagues flag is emitted: there is no `leagues` property in the editor's
    # option registry, so the token is dropped and the editor activates ALL. The
    # parameter is kept because callers pass it, but it selects nothing.
    if extra_flags:
        flags += [str(f) for f in extra_flags]

    # Scenario path last: it is the positional argument. Flags after it are lost.
    if _sys.platform.startswith("linux"):
        cmd = [str(ENTRY), "--verb=waitforexitandrun", "--", str(PROTON),
               "waitforexitandrun", "./editor.exe"] + flags + ["Z:%s" % scn]
    else:
        cmd = [str(EDITOR_EXE)] + flags + [str(scn)]

    log_before = read_editor_log()["text"]
    t0 = time.time()
    timed_out = False
    try:
        proc = subprocess.run(cmd, cwd=str(pathlib.Path(EDITOR_EXE).parent),
                              env=env, timeout=timeout,
                              capture_output=True, text=True)
        rc = proc.returncode
        out, err = proc.stdout, proc.stderr
    except subprocess.TimeoutExpired as exc:
        rc, timed_out = 124, True
        out = (exc.stdout or b"")
        err = (exc.stderr or b"")
        if isinstance(out, bytes):
            out = out.decode("utf-8", "replace")
        if isinstance(err, bytes):
            err = err.decode("utf-8", "replace")

    elapsed = round(time.time() - t0, 1)
    log_after = read_editor_log()["text"]
    new_log = log_after[len(log_before):] if log_after.startswith(log_before) \
        else log_after
    verdict = parse_test_log(new_log or log_after)

    return {
        "ok": verdict["passed"],
        "returncode": rc,
        "timed_out": timed_out,
        "elapsed_s": elapsed,
        "command": " ".join(cmd),
        "verdict": verdict,
        "log_tail": (new_log or log_after)[-6000:],
        "stdout": out[-2000:],
        "stderr": err[-2000:],
    }


def compile_runbook():
    """Return the GUI runbook for compiling XML into a .fmf."""
    return GUI_RUNBOOK


# --- advanced nation-rules editing (ElementTree, stdlib) ---

import xml.etree.ElementTree as ET


def parse_rules(xml_text):
    """Parse rules XML into a structured summary."""
    root = ET.fromstring(xml_text)
    rg = root.find("./record[@id='rule_group']")
    summary = {
        "verf": _find_verf(xml_text),
        "orvs": _find_stamp(xml_text, "orvs"),
        "svvs": _find_stamp(xml_text, "svvs"),
        "nation": None,
        "league_comps": [],
        "record_count": sum(1 for _ in root.iter("record")),
    }
    if rg is not None:
        nat = rg.find("./unsigned[@id='nation']")
        if nat is not None:
            summary["nation"] = nat.get("value")
        for comp in rg.findall("./list[@id='league_comps']/record"):
            summary["league_comps"].append({
                "competition": (comp.find("./unsigned[@id='competition']")
                                .get("value") if comp.find(
                                    "./unsigned[@id='competition']") is not None
                                else None),
                "type": (comp.find("./string[@id='type']")
                         .get("value") if comp.find("./string[@id='type']")
                         is not None else None),
                "min_teams": (comp.find("./integer[@id='minimum_number_teams']")
                              .get("value") if comp.find(
                                  "./integer[@id='minimum_number_teams']")
                              is not None else None),
                "max_teams": (comp.find("./integer[@id='maximum_number_teams']")
                              .get("value") if comp.find(
                                  "./integer[@id='maximum_number_teams']")
                              is not None else None),
            })
    return summary


GUI_RUNBOOK = """\
FM27 editor optional GUI verification runbook (use when you also want SI's in-editor Test Competitions):
1. Note: standalone compilation via compile_fmf already produces loadable .fmf files
   without launching Editor 27. Use this runbook only if you want SI's multi-season GUI rules test.
2. Launch Editor 27 and choose File > Load Database... (base 2700 database).
3. File > Load Editor Data... (select your compiled .fmf) or File > Import (select XML).
4. Rules > Test Rules / Test Competitions — confirm all division levels verify cleanly.
5. File > Save Editor Data As... — save into Editor 27/editor data/.
6. Copy the .fmf into Football Manager 27/editor data/ via sync_to_game
   (the game does NOT read the editor folder).
7. Verify in-game: New Career database setup lists the file with no lock.
8. Before syncing multi-pack setups, run pack_preflight_packs (catches UID, scalar,
   header rlgr, and competition-override collisions across packs).
9. For custom European nations, pair each domestic .fmf with one europe_bundle
   add-on .fmf matching the enabled nations (1 or 2 domestic inputs).
"""


# --- scenario (.scn) test loop ---

import subprocess
import sys as _sys

_tools_dir = str(__import__("pathlib").Path(__file__).resolve().parents[1] / "tools")
if _tools_dir not in _sys.path:
    _sys.path.insert(0, _tools_dir)
_pkg_dir = str(__import__("pathlib").Path(__file__).resolve().parent)
if _pkg_dir not in _sys.path:
    _sys.path.insert(0, _pkg_dir)

STEAM = str(_paths.steam_dir())
PROTON = str(_paths.proton_binary())
ENTRY = str(_paths.steam_runtime_entry())


def scenario_validate(scn_json):
    """Validate a scenario dict against the recovered editor schema."""
    import json as _json
    from scenario import validate

    scn = _json.loads(scn_json) if isinstance(scn_json, str) else scn_json
    errors = validate(scn)
    return {"valid": not errors, "errors": errors}


def scenario_build(nation_uid, gender="male", run_seasons=1, fingerprint="", dest=""):
    """Write a minimal scenario file the editor will accept."""
    from scenario import build, write

    scn = build(int(nation_uid), gender, int(run_seasons), fingerprint)
    if not dest:
        return {"scenario": scn}
    return {"scenario": scn, "path": str(write(scn, dest))}


def run_scenario(scn_path, leagues, rounds=1, seed=42, timeout=600):
    """Deprecated alias. Use run_tests(), which is the verified implementation.

    Kept so existing callers do not break; the flag spelling here was wrong
    (double-dash + flags after the path) and produced no test run at all.
    """
    return run_tests(scn_path, leagues=leagues, seed=seed, timeout=timeout)
