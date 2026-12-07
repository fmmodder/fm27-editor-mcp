#!/usr/bin/env python3
"""Extract FM27's XML-id -> 4CC and static enum token tables into probe/xml_binary_map.json.

Reads directly (read-only) from the local FM27 Editor binary and live format.fmf:
  1. XML-id -> 4CC dictionary (~2,918 entries): discovered dynamically by locating
     the static registration function called for ("accumulative_method", 'accm'),
     so no hardcoded virtual addresses are required across patches.
  2. Static enum token tables (~318 tables, ~2,560 tokens) from .shared, plus
     signature-identified container-scoped tables (stages, fate_actions,
     league_fate_actions, ranking_level_info, new_fate, compare_type, etc.).
  3. Bitflag (WT_FLAGS / 0x02) 4CC tag set confirmed from format.fmf + local .fmf
     empirical census.

Usage:
    python3 tools/xml_binary_map.py build
"""
from __future__ import annotations

import json
import os
import re
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fmf_tree  # noqa: E402

_REPO_ROOT = str(Path(__file__).resolve().parents[1])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)
from fm27_editor_mcp import paths as _paths  # noqa: E402

EDITOR_ROOT = _paths.editor_dir()
EDITOR_EXE = _paths.editor_exe()
CACHE = Path(os.environ["FM27_XML_BINARY_MAP"]).expanduser() if os.environ.get("FM27_XML_BINARY_MAP") else _paths.xml_binary_map_path()

_VALID_TOK = re.compile(rb"^[a-zA-Z0-9_%+\-./' ]{1,80}$")

# Confirmed bitflag (WT_FLAGS / 0x02) 4CC tags from format.fmf multiple_enum + 177-FMF census
BITFLAG_4CC = sorted({
    "ACfl", "Pjle", "PrSt", "Prjr", "ddlf", "drrl", "dtfl", "expd", "expt",
    "grrl", "lgrl", "mtrl", "plyf", "sdnf", "snfl", "snrf", "sseg", "stfl",
})

# Static enum table signatures -> logical context name for container-scoped disambiguation.
# Each signature is a tuple of (token, expected_val) pairs that uniquely identifies the C++ table.
SCOPED_SIGNATURES: dict[str, tuple[tuple[str, int], ...]] = {
    "stages:type": (("league", 1), ("cup", 0), ("group", 2)),
    "stage_basic:type": (("league", 0), ("groups", 1), ("league_with_split", 2)),
    "ranking_level_info:type": (("winner", 0), ("promotion", 3), ("relegation", 5), ("winner_and_promotion", 14)),
    "fate_actions:type": (("set_league_fate", 52), ("qualification", 51), ("set_continental_cup", 54)),
    "league_fate_actions:type": (("set_league_fate", 6), ("comp_qualification", 11), ("set_continental_cup", 8)),
    "stage_finished_actions:type": (("send_teams_to_cont_cup_seedings", 1), ("add_history_record", 2)),
    "qualification_rules:type": (("promotion", 0), ("top_playoff", 1), ("bottom_playoff", 2), ("relegation", 3)),
    "new_fate": (("promoted", 1), ("top_playoff", 2), ("bottom_playoff", 3), ("relegated", 4)),
    "compare_type": (("less_than", 255), ("equals", 0), ("more_than", 1)),
    "comp_type": (("division", 1), ("main_cup", 2), ("reserve_division", 8)),
    "fixture_rules:subs_rules": (("five_from_nine_max_three_stoppages", 58),),
    "squad_selection_rules:type": (("all_foreign_players_in_match_squad", 4), ("max_squad_size", 9)),
}


def _parse_pe_sections(raw: bytes) -> tuple[int, list[tuple[str, int, int, int, int]]]:
    pe_off = struct.unpack_from("<I", raw, 0x3C)[0]
    n_sec = struct.unpack_from("<H", raw, pe_off + 6)[0]
    opt_sz = struct.unpack_from("<H", raw, pe_off + 20)[0]
    image_base = struct.unpack_from("<Q", raw, pe_off + 24 + 24)[0]
    sec_off = pe_off + 24 + opt_sz
    sections = []
    for i in range(n_sec):
        o = sec_off + i * 40
        name = raw[o:o + 8].rstrip(b"\x00").decode("ascii", "replace")
        vsize, vaddr, rsize, rptr = struct.unpack_from("<IIII", raw, o + 8)
        sections.append((name, vaddr, vsize, rptr, rsize))
    return image_base, sections


def _extract_from_exe(exe_path: Path) -> tuple[dict[str, str], list[list[list]], dict[str, dict[str, int]]]:
    raw = exe_path.read_bytes()
    if raw[:2] != b"MZ":
        raise RuntimeError(
            f"{exe_path} is not a Windows x64 PE editor.exe (got magic {raw[:4]!r}). "
            "On macOS, XML/schema/base-DB tools work natively, while standalone .fmf binary "
            "map extraction requires a Windows/Linux x64 PE editor.exe (set FM27_EDITOR_EXE) "
            "or a pre-built map (set FM27_XML_BINARY_MAP)."
        )
    image_base, sections = _parse_pe_sections(raw)

    def va_to_foff(va: int) -> int | None:
        rva = va - image_base
        for _, vaddr, _, rptr, rsize in sections:
            if vaddr <= rva < vaddr + rsize:
                return rptr + (rva - vaddr)
        return None

    # Locate primary code section (.data1 or .text) and read-only string section (.shared or .rdata)
    code_sec = next((s for s in sections if s[0] in (".data1", ".text")), sections[0])
    sh_sec = next((s for s in sections if s[0] in (".shared", ".rdata")), sections[1])

    _, c_vaddr, _, c_rptr, c_rsize = code_sec
    code = raw[c_rptr:c_rptr + c_rsize]
    base_va = image_base + c_vaddr

    # 1. Dynamically locate the XML-name -> 4CC registration function using anchor ("accumulative_method", b"accm")
    anchor_tag_le = b"mcca"  # reversed "accm"
    target_fn = None
    pos = 0
    while True:
        k = code.find(anchor_tag_le, pos)
        if k < 0:
            break
        pos = k + 1
        # Expect `41 b8 6d 63 63 61` (mov r8d, 'accm') preceded by `48 8d 15` (lea rdx, [rip+...])
        if k < 20 or code[k - 2:k] != b"\x41\xb8":
            continue
        win_start = max(0, k - 24)
        lea_rel = code.find(b"\x48\x8d\x15", win_start, k - 2)
        if lea_rel < 0:
            continue
        str_disp = struct.unpack_from("<i", code, lea_rel + 3)[0]
        str_foff = va_to_foff(base_va + lea_rel + 7 + str_disp)
        if not str_foff or raw[str_foff:str_foff + 20] != b"accumulative_method\x00":
            continue
        c_off = code.find(b"\xe8", k + 4, k + 16)
        if c_off >= 0:
            call_disp = struct.unpack_from("<i", code, c_off + 1)[0]
            target_fn = base_va + c_off + 5 + call_disp
            break

    if target_fn is None:
        raise RuntimeError("could not locate XML-name -> 4CC registration function in editor.exe")

    # Scan all calls to target_fn
    xml_to_4cc: dict[str, str] = {}
    pos = 0
    while True:
        j = code.find(b"\x48\x8d\x15", pos)
        if j < 0:
            break
        pos = j + 1
        win = code[j:j + 48]
        if len(win) < 28:
            continue
        k = win.find(b"\x41\xb8", 7, 26)
        if k < 0:
            continue
        c_off = win.find(b"\xe8", k + 6, min(k + 16, len(win) - 5))
        if c_off < 0:
            continue
        call_disp = struct.unpack_from("<i", win, c_off + 1)[0]
        if base_va + j + c_off + 5 + call_disp != target_fn:
            continue
        str_disp = struct.unpack_from("<i", win, 3)[0]
        str_foff = va_to_foff(base_va + j + 7 + str_disp)
        if not str_foff:
            continue
        end0 = raw.find(b"\x00", str_foff, str_foff + 160)
        if end0 <= str_foff:
            continue
        name = raw[str_foff:end0].decode("ascii", "replace")
        tag = win[k + 2:k + 6][::-1].decode("latin-1")
        xml_to_4cc[name] = tag

    # 2. Extract static { const char* tok; int64_t val; } enum tables from .shared
    _, s_vaddr, _, s_rptr, s_rsize = sh_sec
    sh_start, sh_end = s_rptr, s_rptr + s_rsize
    sh_va_lo, sh_va_hi = image_base + s_vaddr, image_base + s_vaddr + s_rsize

    enum_tables: list[list[list]] = []
    off = sh_start
    while off + 16 <= sh_end:
        ptr, val = struct.unpack_from("<Qq", raw, off)
        if sh_va_lo <= ptr < sh_va_hi and -100 <= val <= 0x10000000:
            sfoff = va_to_foff(ptr)
            end0 = raw.find(b"\x00", sfoff, sfoff + 96) if sfoff else -1
            if end0 > sfoff and _VALID_TOK.match(raw[sfoff:end0]):
                run: list[list] = []
                cur = off
                while cur + 16 <= sh_end:
                    p2, v2 = struct.unpack_from("<Qq", raw, cur)
                    if not (sh_va_lo <= p2 < sh_va_hi and -100 <= v2 <= 0x10000000):
                        break
                    sf2 = va_to_foff(p2)
                    e2 = raw.find(b"\x00", sf2, sf2 + 96) if sf2 else -1
                    if not (e2 > sf2 and _VALID_TOK.match(raw[sf2:e2])):
                        break
                    run.append([raw[sf2:e2].decode("ascii"), v2])
                    cur += 16
                if len(run) >= 2:
                    snake = sum(1 for t, _ in run if re.match(r"^[a-z0-9_%\-+]+$", t))
                    if snake >= max(2, int(len(run) * 0.5)):
                        enum_tables.append(run)
                off = cur + 8
                continue
        off += 8

    # Identify named scoped tables by signature
    scoped: dict[str, dict[str, int]] = {}
    for run in enum_tables:
        pair_set = {(t, v) for t, v in run}
        tmap: dict[str, int] = {}
        for t, v in run:
            tmap.setdefault(t, v)
        for scope_name, sig in SCOPED_SIGNATURES.items():
            if all((tok, exp) in pair_set for tok, exp in sig):
                # Keep the largest matching table if multiple match
                if scope_name not in scoped or len(tmap) > len(scoped[scope_name]):
                    # Normalize unsigned 255 -> signed -1 for signed-byte sentinels (champions, less_than)
                    norm = {t: (-1 if (v == 255 and scope_name in ("new_fate", "compare_type")) else v)
                            for t, v in tmap.items()}
                    scoped[scope_name] = norm

    return xml_to_4cc, enum_tables, scoped


def build(force: bool = False) -> dict:
    if CACHE.exists() and not force:
        return json.loads(CACHE.read_text(encoding="utf-8"))
    if not EDITOR_EXE.exists():
        raise FileNotFoundError(f"editor.exe not found at {EDITOR_EXE}")

    xml_to_4cc, enum_tables, scoped = _extract_from_exe(EDITOR_EXE)

    # Also build global token -> sorted distinct values from static tables + format.fmf
    global_tokens: dict[str, list[int]] = {}
    tok_sets: dict[str, set[int]] = {}
    for run in enum_tables:
        for tok, val in run:
            tok_sets.setdefault(tok, set()).add(val)

    # Merge format.fmf per-field enum tokens (and container-scoped lookup)
    tree = fmf_tree.load_tree()
    flat = fmf_tree.flatten(tree)
    field_enums: dict[str, dict[str, int]] = {}
    field_types: dict[str, list[str]] = {}
    for fid, nodes in flat.items():
        if fid.startswith("#section"):
            continue
        ftypes = sorted({nd["type"] for nd in nodes if nd.get("type")})
        if ftypes:
            field_types[fid] = ftypes
        etoks: dict[str, set[int]] = {}
        for nd in nodes:
            for tok, eid in (nd.get("enum_tokens") or {}).items():
                if eid is not None:
                    etoks.setdefault(tok, set()).add(eid)
                    tok_sets.setdefault(tok, set()).add(eid)
        # Only store unambiguous per-field entries
        unambig = {tok: next(iter(vals)) for tok, vals in etoks.items() if len(vals) == 1}
        if unambig:
            field_enums[fid] = unambig

    for tok, vals in sorted(tok_sets.items()):
        global_tokens[tok] = sorted(vals)

    payload = {
        "source": str(EDITOR_EXE),
        "xml_to_4cc": dict(sorted(xml_to_4cc.items())),
        "bitflag_4cc": BITFLAG_4CC,
        "scoped_enums": scoped,
        "field_enums": field_enums,
        "field_types": field_types,
        "global_tokens": global_tokens,
    }
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    CACHE.write_text(json.dumps(payload, indent=1), encoding="utf-8")
    return payload


if __name__ == "__main__":
    d = build(force=True)
    print(f"wrote {CACHE}")
    print(f"  xml_to_4cc: {len(d['xml_to_4cc'])} mappings")
    print(f"  scoped_enums: {len(d['scoped_enums'])} contexts ({', '.join(sorted(d['scoped_enums']))})")
    print(f"  field_enums: {len(d['field_enums'])} fields")
    print(f"  global_tokens: {len(d['global_tokens'])} tokens")
