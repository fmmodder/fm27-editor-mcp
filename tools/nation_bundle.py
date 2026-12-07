#!/usr/bin/env python3
"""Compose European competition add-on packs from domestic nation .fmf inputs.

Usage:
    python3 tools/nation_bundle.py europe OUT.fmf A.fmf [B.fmf] [--force]
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))
ROOT = TOOLS.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import fmf_codec as fc  # noqa: E402
import pack_preflight  # noqa: E402
from fm27_editor_mcp import paths  # noqa: E402

UCL = 1301394
UECL = 31051584
EURO_QUALIFIERS = 100109
STOCK_EURO_REGISTERED = 53
STOCK_EURO_LIMIT = 55

_NATC_TABLE = 9
_CLUB_TABLE = 3
_UEFA_COEFF_PROPS = tuple(f"Neu{i}" for i in range(1, 6))


def _load(path: Path) -> tuple[fc.FmfArchive, fc.CbdDocument]:
    archive = fc.read_fmf(path.read_bytes())
    return archive, fc.parse_cbd(archive.find_ext(".dbc")[1])


def _comp_dbid(record: fc.TlvRecord) -> int | None:
    field = record.get("comp")
    if field is None:
        return None
    value = field.value
    if isinstance(value, int):
        return value
    if isinstance(value, fc.TlvRecord):
        dbid = value.get("DBID")
        if dbid is not None:
            return int(dbid.value)
        nested = value.get("comp")
        if nested is not None:
            raw = nested.value
            return int(raw[0] if isinstance(raw, tuple) else raw)
    return None


def _load_sicomps_member(name: str) -> fc.TlvRecord:
    raw: bytes | None = None
    for base in (paths.game_dir(), paths.editor_dir()):
        candidate = base / "shared" / "data" / "sicomps" / "comps.dbc"
        if candidate.is_file():
            raw = candidate.read_bytes()
            break
    if raw is None:
        raise FileNotFoundError("sicomps/comps.dbc not found under game_dir or editor_dir")
    archive = fc.read_fmf(raw[raw.find(b"\x02\x01fmf."):])
    data = next(member[2] for member in archive.members if member[0] == name)
    for offset in range(0, 64):
        try:
            record, end = fc._decode_record(data, offset)
        except Exception:
            continue
        if end == len(data) and len(record.fields) > 0:
            return record
    raise ValueError(f"could not decode sicomps member {name!r}")


def _pair_from_comp(record: fc.TlvRecord) -> tuple[int, int]:
    field = record.get("comp")
    if field is None:
        raise ValueError("record has no comp field")
    value = field.value
    if isinstance(value, int):
        return (value, value)
    if isinstance(value, fc.TlvRecord):
        nested = value.get("comp")
        if nested is not None:
            raw = nested.value
            if isinstance(raw, tuple):
                return (int(raw[0]), int(raw[1]))
            return (int(raw), int(raw))
        dbid = value.get("DBID")
        if dbid is not None:
            db = int(dbid.value)
            return (db, db)
    raise ValueError("invalid comp reference")


def _extract_pack_entry(path: Path) -> dict:
    _, doc = _load(path)
    nation = _nation_id(doc)
    nation_file = next(
        item.value for item in doc.meta.get("fles").value if item.value.get("nati") is not None
    )
    levels = nation_file.get("dvlv")
    if levels is None or not levels.value:
        raise ValueError(f"nation {nation} has no division_levels")
    top_dbid = _comp_dbid(levels.value[0].value)
    if top_dbid is None:
        raise ValueError(f"nation {nation} has an invalid top division reference")
    league_pair: tuple[int, int] | None = None
    cup_candidates: list[tuple[int, int]] = []
    for item in doc.meta.get("fles").value:
        record = item.value
        comp_dbid = _comp_dbid(record)
        type_field = record.get("type")
        if comp_dbid == top_dbid and record.get("stgs") is not None:
            league_pair = _pair_from_comp(record)
        if (
            comp_dbid is not None
            and type_field
            and type_field.value == 4
            and record.get("stgs") is not None
        ):
            cup_candidates.append(_pair_from_comp(record))
    if league_pair is None:
        league_pair = _pair_from_comp(levels.value[0].value)
    if len(cup_candidates) != 1:
        raise ValueError(f"nation {nation}: expected one domestic cup, got {cup_candidates}")
    cup_pair = cup_candidates[0]
    return {"nation": nation, "league": league_pair, "cup": cup_pair, "path": str(path)}


def _make_comp_ref(pair: tuple[int, int]) -> fc.TlvRecord:
    return fc.TlvRecord(
        [
            fc.TlvField("id  ", fc.WT_FLAGS, "comp"),
            fc.TlvField("comp", fc.WT_PAIR32, pair),
            fc.TlvField("DBID", fc.WT_INT32, pair[0]),
        ]
    )


def _set_int(record: fc.TlvRecord, tag: str, value: int) -> None:
    if -128 <= value <= 127:
        wtype = fc.WT_INT8
    elif -32768 <= value <= 32767:
        wtype = fc.WT_INT16
    else:
        wtype = fc.WT_INT32
    record.set_field(tag, wtype, value)


def _nation_id(doc: fc.CbdDocument) -> int:
    nations = [
        item.value.get("nati").value
        for item in doc.meta.get("fles").value
        if item.value.get("nati") is not None
    ]
    if len(nations) != 1:
        raise ValueError(f"each input must contain exactly one nation-rule record, got {nations}")
    return int(nations[0])


def _change_table(rec: fc.TlvRecord) -> int | None:
    dtty = rec.get("dtty")
    if dtty is None:
        return None
    try:
        return int(dtty.value)
    except (TypeError, ValueError):
        return None


def _change_prop(rec: fc.TlvRecord) -> str | None:
    prty = rec.get("prty")
    if prty is None:
        return None
    val = prty.value
    if isinstance(val, str) and len(val) == 4:
        return val
    return None


def _change_bool_true(rec: fc.TlvRecord) -> bool:
    nwvl = rec.get("nwvl")
    if nwvl is None:
        return False
    val = nwvl.value
    if val is True:
        return True
    if isinstance(val, int) and val != 0:
        return True
    if isinstance(val, str) and val.strip().lower() in ("true", "1", "yes"):
        return True
    return False


def _domestic_pack_warnings(path: Path) -> list[str]:
    """Non-fatal checks for UEFA coefficient / federation / continental-cup nation edits."""
    _, doc = _load(path)
    nation = _nation_id(doc)
    has_neu = False
    has_nffm = False
    has_cccn = False
    for rec in doc.db_changes:
        table = _change_table(rec)
        prop = _change_prop(rec)
        if table is None or prop is None:
            continue
        if table == _NATC_TABLE:
            if prop in _UEFA_COEFF_PROPS:
                has_neu = True
            if prop == "Nffm" and _change_bool_true(rec):
                has_nffm = True
        if table == _CLUB_TABLE and prop == "Cccn":
            has_cccn = True

    warnings: list[str] = []
    label = f"nation {nation} ({path.name})"
    if not has_neu:
        warnings.append(f"{label}: no Neu1..Neu5 UEFA coefficient edits on natc (table 9)")
    if not has_nffm:
        warnings.append(f"{label}: no Nffm=True edit on natc (table 9)")
    if not has_cccn:
        warnings.append(f"{label}: no Cccn (Continental Cup Nation) edit on any club (table 3)")
    return warnings


def add_euro_registrations(doc: fc.CbdDocument, nations: list[int], stock_record: fc.TlvRecord) -> dict:
    record = copy.deepcopy(stock_record)
    registrations = record.get("crgt")
    if registrations is None or not registrations.value:
        raise ValueError("Euro control has no registrations")
    existing = []
    for item in registrations.value:
        team = item.value.get("Ttea")
        if team and isinstance(team.value, fc.TlvRecord):
            nested = team.value.get("Ttea")
            if nested is not None:
                existing.append(int(nested.value))
    additions = [nation for nation in nations if nation not in existing]
    if len(existing) != STOCK_EURO_REGISTERED:
        raise ValueError(f"Euro control expected {STOCK_EURO_REGISTERED} registrations, got {len(existing)}")
    if len(existing) + len(additions) > STOCK_EURO_LIMIT:
        raise ValueError("Euro additions exceed the stock 55-team bound")
    template = next(
        (
            item.value
            for item in reversed(registrations.value)
            if item.value.get("info") and item.value.get("info").value == 9
        ),
        registrations.value[-1].value,
    )
    for nation in additions:
        row = copy.deepcopy(template)
        team = row.get("Ttea")
        if team is None or not isinstance(team.value, fc.TlvRecord) or team.value.get("Ttea") is None:
            raise ValueError("Euro registration team layout changed")
        team.value.set_field(
            "Ttea", fc.WT_INT16 if -32768 <= nation <= 32767 else fc.WT_INT32, nation
        )
        registrations.value.append(fc.TlvValue(fc.WT_RECORD, row))
    doc.meta.get("fles").value.append(fc.TlvValue(fc.WT_RECORD, record))
    return {
        "competition": EURO_QUALIFIERS,
        "stock_registrations_preserved": existing,
        "added": additions,
        "final_registration_count": len(registrations.value),
    }


def _write_document(
    archive: fc.FmfArchive,
    doc: fc.CbdDocument,
    output: Path,
    description: str,
) -> None:
    title = output.stem
    for record in (doc.header, doc.meta):
        record.set_field("desc", fc.WT_STRING, description)
        record.set_field("auth", fc.WT_STRING, "fm27-personal-mods")
    dchc = doc.header.get("dchc")
    doc.header.set_field("dchc", dchc.wtype if dchc else fc.WT_UINT64, len(doc.db_changes))
    dbc_rel, _ = archive.find_ext(".dbc")
    archive.root_name = title
    archive.replace(dbc_rel, fc.serialize_cbd(doc), new_rel_path=f"{title}.dbc")
    aom_rel, aom_bytes = archive.find_ext(".aom")
    aom = fc.DetailsAom.parse(aom_bytes)
    aom.title = title
    aom.description = description
    aom.author = "fm27-personal-mods"
    aom.steam_id = None
    archive.replace(aom_rel, aom.serialize())
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(fc.write_fmf(archive))


# ponytail: K in (1, 2) only — extend sicomps bracket math before wiring europe for K >= 3.
def build_europe_pack(
    inputs: list[Path],
    output: Path,
    *,
    stock: dict[str, fc.TlvRecord] | None = None,
    force: bool = False,
) -> dict:
    if len(inputs) not in (1, 2):
        raise ValueError("europe pack accepts 1 or 2 domestic .fmf inputs")
    if output.exists() and not force:
        raise FileExistsError(f"refusing to overwrite {output}; pass --force")
    if len(inputs) > 1:
        preflight = pack_preflight.packs_report(inputs)
        if not preflight["ok"]:
            raise ValueError("input packs collide: " + json.dumps(preflight, default=str)[:3000])

    warnings: list[str] = []
    for path in inputs:
        warnings.extend(_domestic_pack_warnings(path))

    entries = [_extract_pack_entry(path) for path in inputs]
    nations = [entry["nation"] for entry in entries]
    if len(set(nations)) != len(nations):
        raise ValueError(f"duplicate nations in europe pack: {nations}")
    k = len(entries)

    archive, doc = _load(inputs[0])
    doc.meta.get("fles").value.clear()
    doc.db_changes.clear()

    def stock_record(key: str, filename: str) -> fc.TlvRecord:
        if stock is not None and key in stock:
            return copy.deepcopy(stock[key])
        return copy.deepcopy(_load_sicomps_member(filename))

    inter_rules = stock_record("inter_rules", "international_inter_rules_1.dbc")
    doc.meta.get("fles").value.append(fc.TlvValue(fc.WT_RECORD, inter_rules))

    nations_league = stock_record("nations_league", "comp_inter_uefa_nations_league_1441.dbc")
    crgt = nations_league.get("crgt")
    if crgt is None or len(crgt.value) != 54:
        raise ValueError("Nations League stock crgt must have 54 entries before extensions")
    template = next(
        item.value
        for item in reversed(crgt.value)
        if item.value.get("info") and item.value.get("info").value == 93
    )
    for entry in entries:
        row = copy.deepcopy(template)
        team = row.get("Ttea")
        if team is None or not isinstance(team.value, fc.TlvRecord) or team.value.get("Ttea") is None:
            raise ValueError("Nations League registration team layout changed")
        nation = entry["nation"]
        team.value.set_field(
            "Ttea",
            fc.WT_INT16 if -32768 <= nation <= 32767 else fc.WT_INT32,
            nation,
        )
        crgt.value.append(fc.TlvValue(fc.WT_RECORD, row))
    _set_int(nations_league, "ntms", 54 + k)
    rkli_top = nations_league.get("rkli").value[0].value
    _set_int(rkli_top, "ntms", max(55, 54 + k))
    stg_d = nations_league.get("stgs").value[3].value
    _set_int(stg_d, "ntms", 6 + k)
    _set_int(stg_d, "ngrt", 4)
    stg_d.get("rank").value.append(
        fc.TlvValue(
            fc.WT_RECORD,
            fc.TlvRecord(
                [
                    fc.TlvField("team", fc.WT_INT8, 3),
                    fc.TlvField("crk ", fc.WT_INT8, 3),
                ]
            ),
        )
    )
    stg_d.get("rkli").value.append(
        fc.TlvValue(
            fc.WT_RECORD,
            fc.TlvRecord(
                [
                    fc.TlvField("ntms", fc.WT_INT8, k),
                    fc.TlvField("type", fc.WT_INT8, 12),
                    fc.TlvField("levl", fc.WT_INT8, 3),
                ]
            ),
        )
    )
    gptm = stg_d.get("gptm")
    for idx, entry in enumerate(entries):
        nation = entry["nation"]
        gptm.value.append(
            fc.TlvValue(
                fc.WT_RECORD,
                fc.TlvRecord(
                    [
                        fc.TlvField("gpid", fc.WT_INT8, idx),
                        fc.TlvField("year", fc.WT_INT16, 2026),
                        fc.TlvField(
                            "team",
                            fc.WT_RECORD,
                            fc.TlvRecord(
                                [
                                    fc.TlvField("id  ", fc.WT_FLAGS, "team"),
                                    fc.TlvField(
                                        "Ttea",
                                        fc.WT_INT16 if -32768 <= nation <= 32767 else fc.WT_INT32,
                                        nation,
                                    ),
                                ]
                            ),
                        ),
                    ]
                ),
            )
        )
    doc.meta.get("fles").value.append(fc.TlvValue(fc.WT_RECORD, nations_league))
    nations_league_teams = len(crgt.value)

    euro_2028 = stock_record("euro_2028", "comp_inter_euro_champ_qual_2028_1440.dbc")
    euro_2028_report = add_euro_registrations(doc, nations, euro_2028)
    euro_2028_stg = doc.meta.get("fles").value[-1].value.get("stgs")
    if euro_2028_stg is not None and euro_2028_stg.value:
        s0 = euro_2028_stg.value[0].value
        if s0.get("mxtm") is not None:
            _set_int(s0, "mxtm", 60)
    euro_2030 = stock_record("euro_2030", "comp_inter_euro_champ_qual_1440.dbc")
    euro_2030_report = add_euro_registrations(doc, nations, euro_2030)
    euro_2030_stg = doc.meta.get("fles").value[-1].value.get("stgs")
    if euro_2030_stg is not None and euro_2030_stg.value:
        s0 = euro_2030_stg.value[0].value
        if s0.get("mxtm") is not None:
            _set_int(s0, "mxtm", 60)

    ucl = stock_record("ucl", "comp_eur_champions_cup_2024_1454.dbc")
    ucl_tems = ucl.get("tems").value
    s0 = ucl.get("stgs").value[0].value
    s0_tems = s0.get("tems").value
    for entry in entries:
        team_src = fc.TlvRecord(
            [
                fc.TlvField("id  ", fc.WT_INT8, 4),
                fc.TlvField("comp", fc.WT_RECORD, _make_comp_ref(entry["league"])),
                fc.TlvField("mxtm", fc.WT_INT8, 1),
                fc.TlvField("semt", fc.WT_INT8, 0),
                fc.TlvField("seed", fc.WT_INT8, 8),
            ]
        )
        ucl_tems.append(fc.TlvValue(fc.WT_RECORD, copy.deepcopy(team_src)))
        s0_tems.append(fc.TlvValue(fc.WT_RECORD, copy.deepcopy(team_src)))
    _set_int(s0, "mxtm", 44 + k)
    _set_int(ucl.get("hlps").value[0].value.get("nmxs").value[0].value, "nqut", 29 + k)
    rnds = s0.get("rnds").value
    bytm = s0.get("ByTm").value
    if k == 1:
        _set_int(rnds[0].value, "nmxt", 4)
        _set_int(rnds[0].value, "ntms", 4)
        _set_int(rnds[0].value, "nmmt", 2)
        _set_int(rnds[1].value, "nmxt", 2)
        _set_int(rnds[1].value, "ntms", 4)
        _set_int(rnds[1].value, "nmmt", 2)
        _set_int(bytm[1].value, "seed", 8)
        _set_int(rnds[2].value, "nmxt", 24)
        _set_int(rnds[2].value, "ntms", 26)
        _set_int(rnds[2].value, "nmmt", 13)
        ucl_prelim_total = rnds[0].value.get("ntms").value
    else:
        _set_int(rnds[0].value, "nmxt", 6)
        _set_int(rnds[0].value, "ntms", 6)
        _set_int(rnds[0].value, "nmmt", 3)
        _set_int(rnds[1].value, "nmxt", 1)
        _set_int(rnds[1].value, "ntms", 4)
        _set_int(rnds[1].value, "nmmt", 2)
        _set_int(bytm[1].value, "seed", 7)
        _set_int(rnds[2].value, "nmxt", 24)
        _set_int(rnds[2].value, "ntms", 26)
        _set_int(rnds[2].value, "nmmt", 13)
        ucl_prelim_total = rnds[0].value.get("ntms").value
    doc.meta.get("fles").value.append(fc.TlvValue(fc.WT_RECORD, ucl))

    uecl = stock_record("uecl", "comp_eur_conference_cup_2024_1454.dbc")
    uecl_tems = uecl.get("tems").value
    for entry in entries:
        cup_src = fc.TlvRecord(
            [
                fc.TlvField("id  ", fc.WT_INT8, 9),
                fc.TlvField("comp", fc.WT_RECORD, _make_comp_ref(entry["cup"])),
                fc.TlvField("mxtm", fc.WT_INT8, 1),
                fc.TlvField("semt", fc.WT_INT8, 0),
                fc.TlvField("seed", fc.WT_INT8, 0),
            ]
        )
        uecl_tems.append(fc.TlvValue(fc.WT_RECORD, cup_src))
    _set_int(uecl.get("hlps").value[0].value.get("nmxs").value[3].value, "nqut", 52 + k)
    uecl_rnds = uecl.get("stgs").value[0].value.get("rnds").value
    if k == 1:
        _set_int(uecl_rnds[0].value, "nmxt", 76)
        _set_int(uecl_rnds[0].value, "ntms", 76)
        _set_int(uecl_rnds[0].value, "nmmt", 38)
        _set_int(uecl_rnds[1].value, "nmxt", 32)
        _set_int(uecl_rnds[1].value, "ntms", 70)
        _set_int(uecl_rnds[1].value, "nmmt", 35)
    else:
        _set_int(uecl_rnds[0].value, "nmxt", 78)
        _set_int(uecl_rnds[0].value, "ntms", 78)
        _set_int(uecl_rnds[0].value, "nmmt", 39)
        _set_int(uecl_rnds[1].value, "nmxt", 31)
        _set_int(uecl_rnds[1].value, "ntms", 70)
        _set_int(uecl_rnds[1].value, "nmmt", 35)
    uecl_q1_teams = uecl_rnds[0].value.get("ntms").value
    doc.meta.get("fles").value.append(fc.TlvValue(fc.WT_RECORD, uecl))

    wc_europe = stock_record("wc_europe", "comp_wc_europe_2026_1441.dbc")
    wc_stgs = wc_europe.get("stgs")
    if wc_stgs is not None and wc_stgs.value:
        wc_s0 = wc_stgs.value[0].value
        if wc_s0.get("mxtm") is not None:
            _set_int(wc_s0, "mxtm", 60)
    doc.meta.get("fles").value.append(fc.TlvValue(fc.WT_RECORD, wc_europe))

    doc.header.fields = [field for field in doc.header.fields if field.tag not in ("rlgr", "PLgn")]
    verified = [fc.TlvValue(fc.WT_STRING, "27.0.0")]
    doc.header.set_field("verf", fc.WT_LIST, verified)
    doc.meta.set_field("verf", fc.WT_LIST, list(verified))

    description = (
        "European club and international competition add-on; no domestic rules or database changes. "
        "Candidate pending runtime verification."
    )
    _write_document(archive, doc, output, description)

    _, check = _load(output)
    assert not check.db_changes
    assert len(check.meta.get("fles").value) == 7
    assert check.header.get("rlgr") is None
    assert check.header.get("PLgn") is None
    assert check.header.get("verf") is not None

    return {
        "ok": True,
        "output": str(output),
        "sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
        "entries": entries,
        "warnings": warnings,
        "nations_league_teams": nations_league_teams,
        "euro_2028_teams": euro_2028_report["final_registration_count"],
        "euro_2030_teams": euro_2030_report["final_registration_count"],
        "ucl_prelim_total": ucl_prelim_total,
        "uecl_q1_teams": uecl_q1_teams,
        "wc_europe_max_teams": 60,
        "file_records": len(check.meta.get("fles").value),
        "domestic_db_changes_preserved": 0,
        "runtime_verified": False,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="nation_bundle")
    sub = parser.add_subparsers(dest="command", required=True)
    europe = sub.add_parser("europe")
    europe.add_argument("output", type=Path)
    europe.add_argument("inputs", type=Path, nargs="+")
    europe.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    report = build_europe_pack(args.inputs, args.output, force=args.force)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())