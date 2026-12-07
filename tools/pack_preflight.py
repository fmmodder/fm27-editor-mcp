#!/usr/bin/env python3
"""Read-only preflight for country base-DB inventory and multi-pack collisions.

Usage:
    python3 tools/pack_preflight.py country --index db_index.sqlite IDENTITY
    python3 tools/pack_preflight.py packs FILE [FILE ...]
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import struct
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import db_index  # noqa: E402
import fmf_codec  # noqa: E402

ADDR_TABLE = 55
ADDR_PROPERTY = struct.unpack(">I", b"ADDR")[0]
FTYE_COMP = 1
FTYE_NATION = 4

COUNTRY_CHECKED = (
    "country_identity",
    "entity_counts",
    "division_membership",
    "national_linkage",
)
PACKS_CHECKED = (
    "addr_full_uid",
    "addr_table_dbid",
    "scalar_edits",
    "domestic_rule_scopes",
    "header_rlgr",
    "comp_overrides",
)


def _json_out(obj: dict[str, Any], ok: bool) -> int:
    print(json.dumps(obj, indent=2, sort_keys=True))
    return 0 if ok else 1


def _open_index_ro(index_path: Path) -> sqlite3.Connection:
    path = index_path.resolve()
    if not path.is_file():
        raise FileNotFoundError(f"index not found: {path}")
    uri = path.as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _exact_nation(conn: sqlite3.Connection, identity: str) -> dict[str, Any] | None:
    raw = identity.strip()
    if not raw:
        return None
    params: list[Any] = []
    clauses: list[str] = []
    if raw.isdigit():
        clauses.append("dbid = ?")
        params.append(int(raw))
    q = raw.lower()
    clauses.extend(
        [
            "lower(name) = ?",
            "lower(COALESCE(short_name, '')) = ?",
            "lower(COALESCE(code, '')) = ?",
        ]
    )
    params.extend([q, q, q])
    sql = (
        "SELECT dbid, name, short_name, code FROM entities "
        f"WHERE entity_type = 'nation' AND ({' OR '.join(clauses)}) "
        "ORDER BY dbid LIMIT 2"
    )
    rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
    if len(rows) != 1:
        return None
    return rows[0]


def country_report(index_path: Path, identity: str) -> dict[str, Any]:
    """Inventory existing base-DB entities for one nation. Never builds/migrates."""
    checked = list(COUNTRY_CHECKED)
    conn = _open_index_ro(index_path)
    try:
        nation = _exact_nation(conn, identity)
        if nation is None:
            return {
                "ok": False,
                "error": f"country not found: {identity!r}",
                "checked": checked,
            }
        ndbid = int(nation["dbid"])
        counts: dict[str, int] = {}
        for etype in ("club", "city", "stadium", "comp"):
            counts[etype] = int(
                conn.execute(
                    "SELECT COUNT(*) FROM entities WHERE entity_type = ? AND nation_dbid = ?",
                    (etype, ndbid),
                ).fetchone()[0]
            )

        cols = {r[1] for r in conn.execute("PRAGMA table_info(entities)").fetchall()}
        membership: list[dict[str, Any]] = []
        if "division_dbid" in cols:
            div_rows = conn.execute(
                """
                SELECT division_dbid, COUNT(*) AS club_count
                FROM entities
                WHERE entity_type = 'club'
                  AND nation_dbid = ?
                  AND division_dbid IS NOT NULL
                GROUP BY division_dbid
                ORDER BY division_dbid
                """,
                (ndbid,),
            ).fetchall()
            for drow in div_rows:
                ddbid = int(drow["division_dbid"])
                clubs = [
                    {"dbid": int(c["dbid"]), "name": c["name"]}
                    for c in conn.execute(
                        """
                        SELECT dbid, name FROM entities
                        WHERE entity_type = 'club'
                          AND nation_dbid = ?
                          AND division_dbid = ?
                        ORDER BY dbid
                        """,
                        (ndbid, ddbid),
                    ).fetchall()
                ]
                membership.append(
                    {
                        "division_dbid": ddbid,
                        "club_count": int(drow["club_count"]),
                        "clubs": clubs,
                    }
                )

        # Index has no national-team / continental federation tables.
        national_linkage = {
            "national_team": "unknown",
            "continental": "unknown",
        }
        row = conn.execute(
            "SELECT * FROM entities WHERE entity_type = 'nation' AND dbid = ?",
            (ndbid,),
        ).fetchone()
        nation_row = dict(row) if row else None
        nation_info: dict[str, Any] = {
            "dbid": ndbid,
            "name": nation["name"],
            "short_name": nation["short_name"],
            "code": nation["code"],
        }
        if "continent_dbid" in cols and nation_row is not None:
            if nation_row.get("continent_dbid") is not None:
                nation_info["continent_dbid"] = int(nation_row["continent_dbid"])
            if nation_row.get("extinct_national_team") is not None:
                nation_info["extinct_national_team"] = int(nation_row["extinct_national_team"])

        blocked_reason = db_index.ENGINE_BLOCKED_NATIONS.get(ndbid)
        if blocked_reason:
            engine_blocked: dict[str, Any] = {
                "blocked": True,
                "reason": blocked_reason,
                "suggested_extinct_slots": dict(db_index.CLEAN_EXTINCT_NATION_SLOTS),
            }
        else:
            engine_blocked = {"blocked": False}

        return {
            "ok": True,
            "country": {
                "dbid": ndbid,
                "name": nation["name"],
                "short_name": nation["short_name"],
                "code": nation["code"],
            },
            "nation": nation_info,
            "engine_blocked": engine_blocked,
            "counts": counts,
            "division_membership": membership,
            "national_linkage": national_linkage,
            "checked": checked,
        }
    finally:
        conn.close()


def _fourcc(value: Any) -> str | None:
    if isinstance(value, str) and len(value) == 4:
        return value
    if isinstance(value, int):
        try:
            return struct.pack(">I", value & 0xFFFFFFFF).decode("ascii")
        except (OverflowError, UnicodeDecodeError, struct.error):
            return None
    return None


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value.strip())
    return None


def _uid_parts(value: Any) -> tuple[int, int] | None:
    """Normalize db_unique_id to (dbid_low32, rdui)."""
    if isinstance(value, tuple) and len(value) == 2:
        return int(value[0]) & 0xFFFFFFFF, int(value[1]) & 0xFFFFFFFF
    n = _as_int(value)
    if n is None:
        return None
    return n & 0xFFFFFFFF, (n >> 32) & 0xFFFFFFFF


def _full_uid(parts: tuple[int, int]) -> int:
    dbid, rdui = parts
    return (rdui << 32) | dbid


def _xml_child(rec: ET.Element, eid: str) -> ET.Element | None:
    for child in rec:
        if child.get("id") == eid:
            return child
    return None


def _xml_value(el: ET.Element | None) -> Any:
    if el is None:
        return None
    if "value" in el.attrib:
        raw = el.attrib["value"]
        if el.tag in ("integer", "large", "unsigned"):
            try:
                return int(raw)
            except ValueError:
                return raw
        if el.tag == "boolean":
            return raw.lower() == "true"
        return raw
    if el.tag == "record":
        return {c.get("id"): _xml_value(c) for c in el if c.get("id")}
    if el.tag == "list":
        return [_xml_value(c) for c in el]
    return None


def _normalize_scalar(value: Any) -> Any:
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value
    if isinstance(value, str):
        return value
    return None


def _is_list_row_xml(nv: ET.Element | None) -> bool:
    if nv is None or nv.tag != "record":
        return False
    return any(c.get("id") == "lsop" for c in nv)


def _is_list_row_tlv(nwvl: fmf_codec.TlvField | None) -> bool:
    if nwvl is None or nwvl.wtype != fmf_codec.WT_RECORD:
        return False
    rec = nwvl.value
    if not isinstance(rec, fmf_codec.TlvRecord):
        return False
    return any(f.tag == "lsop" for f in rec.fields)


def _comp_overrides_from_xml_files(root: ET.Element) -> list[tuple[int, str]]:
    out: list[tuple[int, str]] = []
    for frec in root.findall("./list[@id='files']/record"):
        ft = _xml_value(_xml_child(frec, "file_type"))
        if ft != "comp":
            continue
        crec = _xml_child(frec, "competition")
        dbid = None
        if crec is not None:
            dbid = _as_int(_xml_value(_xml_child(crec, "DBID")))
            if dbid is None:
                dbid = _as_int(_xml_value(_xml_child(crec, "competition")))
                if dbid is not None:
                    dbid &= 0xFFFFFFFF
        if dbid is not None:
            out.append((int(dbid), "comp"))
    return out


def _header_rlgr_from_fmf(doc: fmf_codec.CbdDocument) -> int | None:
    rlgr = doc.header.get("rlgr")
    if rlgr is None or not isinstance(rlgr.value, fmf_codec.TlvRecord):
        return None
    nati = rlgr.value.get("nati")
    if nati is None:
        return None
    return _as_int(nati.value)


def _comp_overrides_from_fmf_fles(doc: fmf_codec.CbdDocument) -> list[tuple[int, str]]:
    out: list[tuple[int, str]] = []
    fles = doc.meta.get("fles")
    if fles is None or not isinstance(fles.value, list):
        return out
    for item in fles.value:
        frec = item.value if isinstance(item, fmf_codec.TlvValue) else item
        if not isinstance(frec, fmf_codec.TlvRecord):
            continue
        dbid = _comp_dbid_from_tlv(frec)
        if dbid is not None:
            out.append((int(dbid), "comp"))
    return out


def _parse_xml_pack(path: Path, root: ET.Element) -> dict[str, Any]:
    addrs: list[dict[str, Any]] = []
    scalars: dict[tuple[Any, ...], Any] = {}
    scopes: list[dict[str, Any]] = []
    header_rlgr: int | None = None
    comp_overrides = _comp_overrides_from_xml_files(root)

    for rec in root.findall("./list[@id='db_changes']/record"):
        dtty_el = _xml_child(rec, "database_table_type")
        duni_el = _xml_child(rec, "db_unique_id")
        prop_el = _xml_child(rec, "property")
        nv = _xml_child(rec, "new_value")
        dtty = _as_int(_xml_value(dtty_el))
        parts = _uid_parts(_xml_value(duni_el))
        prop = _fourcc(_xml_value(prop_el))
        if dtty is None or parts is None or prop is None:
            continue
        if dtty == ADDR_TABLE and prop == "ADDR":
            if nv is None or nv.tag != "record":
                continue
            inner_dtty = _as_int(_xml_value(_xml_child(nv, "database_table_type")))
            inner_parts = _uid_parts(_xml_value(_xml_child(nv, "db_unique_id")))
            if inner_dtty is None or inner_parts is None:
                continue
            addrs.append(
                {
                    "table": inner_dtty,
                    "dbid": inner_parts[0],
                    "uid": _full_uid(inner_parts),
                    "source": str(path),
                }
            )
            continue
        if _is_list_row_xml(nv):
            continue
        scalar = _normalize_scalar(_xml_value(nv))
        if scalar is None:
            continue
        key = (dtty, _full_uid(parts), prop)
        scalars[key] = scalar

    for frec in root.findall("./list[@id='files']/record"):
        ft = _xml_value(_xml_child(frec, "file_type"))
        if ft not in ("nation", "comp"):
            continue
        branch = _as_int(_xml_value(_xml_child(frec, "branch"))) or 0
        plgn = _xml_value(_xml_child(frec, "PLgn"))
        gender = "female" if plgn in ("female", 1) else "male"
        if ft == "nation":
            nation = _as_int(_xml_value(_xml_child(frec, "nation")))
            if nation is None:
                continue
            scopes.append(
                {
                    "kind": "nation",
                    "nation_dbid": nation,
                    "gender": gender,
                    "branch": branch,
                    "source": str(path),
                }
            )
        else:
            crec = _xml_child(frec, "competition")
            dbid = None
            if crec is not None:
                dbid = _as_int(_xml_value(_xml_child(crec, "DBID")))
                if dbid is None:
                    dbid = _as_int(_xml_value(_xml_child(crec, "competition")))
                    if dbid is not None:
                        dbid &= 0xFFFFFFFF
            if dbid is None:
                continue
            scopes.append(
                {
                    "kind": "comp",
                    "competition_dbid": dbid,
                    "gender": gender,
                    "branch": branch,
                    "source": str(path),
                }
            )

    return {
        "path": str(path),
        "addrs": addrs,
        "scalars": scalars,
        "scopes": scopes,
        "header_rlgr": header_rlgr,
        "comp_overrides": comp_overrides,
    }


def _tlv_gender(rec: fmf_codec.TlvRecord) -> str:
    plgn = rec.get("PLgn")
    if plgn is None:
        return "male"
    if plgn.value in (1, "female", True):
        return "female"
    return "male"


def _comp_dbid_from_tlv(rec: fmf_codec.TlvRecord) -> int | None:
    comp = rec.get("comp")
    if comp is None:
        return None
    if isinstance(comp.value, int):
        return int(comp.value) & 0xFFFFFFFF
    if not isinstance(comp.value, fmf_codec.TlvRecord):
        return None
    dbid_f = comp.value.get("DBID")
    if dbid_f is not None:
        n = _as_int(dbid_f.value)
        if n is not None:
            return n & 0xFFFFFFFF
    inner = comp.value.get("comp")
    if inner is not None:
        parts = _uid_parts(inner.value)
        if parts is not None:
            return parts[0]
    return None


def _parse_fmf_pack(path: Path, raw: bytes) -> dict[str, Any]:
    arch = fmf_codec.read_fmf(raw)
    dbc = arch.find_ext(".dbc")[1]
    doc = fmf_codec.parse_cbd(dbc)
    addrs: list[dict[str, Any]] = []
    scalars: dict[tuple[Any, ...], Any] = {}
    scopes: list[dict[str, Any]] = []

    for rec in doc.db_changes:
        dtty_f = rec.get("dtty")
        duni_f = rec.get("duni")
        prty_f = rec.get("prty")
        nwvl = rec.get("nwvl")
        if dtty_f is None or duni_f is None or prty_f is None:
            continue
        dtty = _as_int(dtty_f.value)
        parts = _uid_parts(duni_f.value)
        prop = _fourcc(prty_f.value)
        if dtty is None or parts is None or prop is None:
            continue
        if dtty == ADDR_TABLE and prop == "ADDR":
            if nwvl is None or not isinstance(nwvl.value, fmf_codec.TlvRecord):
                continue
            inner = nwvl.value
            inner_dtty_f = inner.get("dtty")
            inner_duni_f = inner.get("duni")
            if inner_dtty_f is None or inner_duni_f is None:
                continue
            inner_dtty = _as_int(inner_dtty_f.value)
            inner_parts = _uid_parts(inner_duni_f.value)
            if inner_dtty is None or inner_parts is None:
                continue
            addrs.append(
                {
                    "table": inner_dtty,
                    "dbid": inner_parts[0],
                    "uid": _full_uid(inner_parts),
                    "source": str(path),
                }
            )
            continue
        if _is_list_row_tlv(nwvl):
            continue
        if nwvl is None:
            continue
        scalar = _normalize_scalar(nwvl.value)
        if scalar is None:
            continue
        key = (dtty, _full_uid(parts), prop)
        scalars[key] = scalar

    fles = doc.meta.get("fles")
    if fles is not None and isinstance(fles.value, list):
        for item in fles.value:
            frec = item.value if isinstance(item, fmf_codec.TlvValue) else item
            if not isinstance(frec, fmf_codec.TlvRecord):
                continue
            ftye_f = frec.get("ftye")
            ftye = _as_int(ftye_f.value) if ftye_f is not None else None
            if ftye not in (FTYE_NATION, FTYE_COMP):
                continue
            bran_f = frec.get("Bran")
            branch = _as_int(bran_f.value) if bran_f is not None else 0
            if branch is None:
                branch = 0
            gender = _tlv_gender(frec)
            if ftye == FTYE_NATION:
                nati_f = frec.get("nati")
                if nati_f is None:
                    continue
                nation = _as_int(nati_f.value)
                if nation is None:
                    parts_n = _uid_parts(nati_f.value)
                    nation = parts_n[0] if parts_n else None
                if nation is None:
                    continue
                scopes.append(
                    {
                        "kind": "nation",
                        "nation_dbid": nation,
                        "gender": gender,
                        "branch": branch,
                        "source": str(path),
                    }
                )
            else:
                dbid = _comp_dbid_from_tlv(frec)
                if dbid is None:
                    continue
                scopes.append(
                    {
                        "kind": "comp",
                        "competition_dbid": dbid,
                        "gender": gender,
                        "branch": branch,
                        "source": str(path),
                    }
                )

    return {
        "path": str(path),
        "addrs": addrs,
        "scalars": scalars,
        "scopes": scopes,
        "header_rlgr": _header_rlgr_from_fmf(doc),
        "comp_overrides": _comp_overrides_from_fmf_fles(doc),
    }


def load_pack(path: Path) -> dict[str, Any]:
    raw = path.read_bytes()
    if raw[:6] in (fmf_codec.AFE_MAGIC, fmf_codec.FMF_MAGIC):
        return _parse_fmf_pack(path, raw)
    text = raw.decode("utf-8-sig")
    root = ET.fromstring(text)
    return _parse_xml_pack(path, root)


def _scope_key(scope: dict[str, Any]) -> tuple[Any, ...]:
    if scope["kind"] == "nation":
        return ("nation", scope["nation_dbid"], scope["gender"], scope["branch"])
    return ("comp", scope["competition_dbid"], scope["gender"], scope["branch"])


def packs_report(paths: list[Path]) -> dict[str, Any]:
    checked = list(PACKS_CHECKED)
    errors: list[str] = []
    packs: list[dict[str, Any]] = []
    for path in paths:
        try:
            packs.append(load_pack(path))
        except Exception as exc:  # noqa: BLE001 — boundary: report parser errors
            errors.append(f"{path}: {exc}")

    addr_full: list[dict[str, Any]] = []
    addr_table: list[dict[str, Any]] = []
    scalar_conflicts: list[dict[str, Any]] = []
    dup_scopes: list[dict[str, Any]] = []

    for i in range(len(packs)):
        for j in range(i + 1, len(packs)):
            a, b = packs[i], packs[j]
            a_by_uid = {x["uid"]: x for x in a["addrs"]}
            b_by_uid = {x["uid"]: x for x in b["addrs"]}
            for uid in sorted(set(a_by_uid) & set(b_by_uid)):
                left, right = a_by_uid[uid], b_by_uid[uid]
                addr_full.append(
                    {
                        "uid": uid,
                        "table": left["table"],
                        "dbid": left["dbid"],
                        "packs": [left["source"], right["source"]],
                    }
                )

            a_by_td = {(x["table"], x["dbid"]): x for x in a["addrs"]}
            b_by_td = {(x["table"], x["dbid"]): x for x in b["addrs"]}
            for key in sorted(set(a_by_td) & set(b_by_td)):
                left, right = a_by_td[key], b_by_td[key]
                # Full-UID hit already covered; still report table+dbid when UIDs differ.
                if left["uid"] == right["uid"]:
                    continue
                addr_table.append(
                    {
                        "table": key[0],
                        "dbid": key[1],
                        "uids": [left["uid"], right["uid"]],
                        "packs": [left["source"], right["source"]],
                    }
                )

            for key in sorted(set(a["scalars"]) & set(b["scalars"]), key=lambda k: (k[0], k[1], k[2])):
                if a["scalars"][key] == b["scalars"][key]:
                    continue
                scalar_conflicts.append(
                    {
                        "table": key[0],
                        "uid": key[1],
                        "property": key[2],
                        "values": [a["scalars"][key], b["scalars"][key]],
                        "packs": [a["path"], b["path"]],
                    }
                )

            a_scopes = {_scope_key(s): s for s in a["scopes"]}
            b_scopes = {_scope_key(s): s for s in b["scopes"]}
            for key in sorted(set(a_scopes) & set(b_scopes)):
                left, right = a_scopes[key], b_scopes[key]
                dup_scopes.append(
                    {
                        "scope": {
                            "kind": left["kind"],
                            "gender": left["gender"],
                            "branch": left["branch"],
                            **(
                                {"nation_dbid": left["nation_dbid"]}
                                if left["kind"] == "nation"
                                else {"competition_dbid": left["competition_dbid"]}
                            ),
                        },
                        "packs": [left["source"], right["source"]],
                    }
                )

    header_rlgr_collisions: list[dict[str, Any]] = []
    comp_override_collisions: list[dict[str, Any]] = []

    for i in range(len(packs)):
        for j in range(i + 1, len(packs)):
            a, b = packs[i], packs[j]
            ar, br = a.get("header_rlgr"), b.get("header_rlgr")
            if ar is not None and br is not None and ar == br:
                header_rlgr_collisions.append(
                    {
                        "header_rlgr": ar,
                        "packs": [a["path"], b["path"]],
                    }
                )

            a_comp = {c[0] for c in a.get("comp_overrides") or []}
            b_comp = {c[0] for c in b.get("comp_overrides") or []}
            for comp_dbid in sorted(a_comp & b_comp):
                comp_override_collisions.append(
                    {
                        "competition_dbid": comp_dbid,
                        "packs": [a["path"], b["path"]],
                    }
                )

    ok = (
        not errors
        and not addr_full
        and not addr_table
        and not scalar_conflicts
        and not dup_scopes
        and not header_rlgr_collisions
        and not comp_override_collisions
    )
    return {
        "ok": ok,
        "packs": [str(p) for p in paths],
        "checked": checked,
        "addr_full_uid_collisions": addr_full,
        "addr_table_dbid_collisions": addr_table,
        "scalar_conflicts": scalar_conflicts,
        "duplicate_domestic_rule_scopes": dup_scopes,
        "header_rlgr_collisions": header_rlgr_collisions,
        "comp_override_collisions": comp_override_collisions,
        "errors": errors,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pack_preflight")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_country = sub.add_parser("country", help="existing nation inventory from db_index.sqlite")
    p_country.add_argument("--index", type=Path, required=True, help="path to db_index.sqlite")
    p_country.add_argument("identity", help="nation DBID or exact name/code")

    p_packs = sub.add_parser("packs", help="pairwise ADDR/scalar/rule-scope collisions")
    p_packs.add_argument("files", nargs="+", type=Path, help="XML and/or .fmf packs")

    args = parser.parse_args(argv)
    if args.cmd == "country":
        try:
            report = country_report(args.index, args.identity)
        except Exception as exc:  # noqa: BLE001
            return _json_out({"ok": False, "error": str(exc), "checked": list(COUNTRY_CHECKED)}, False)
        return _json_out(report, bool(report.get("ok")))

    try:
        report = packs_report(list(args.files))
    except Exception as exc:  # noqa: BLE001
        return _json_out({"ok": False, "error": str(exc), "checked": list(PACKS_CHECKED)}, False)
    return _json_out(report, bool(report.get("ok")))


if __name__ == "__main__":
    raise SystemExit(main())
