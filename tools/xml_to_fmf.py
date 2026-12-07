#!/usr/bin/env python3
"""Compile FM27 Editor XML directly into a loadable afe. v8 (.fmf) file.

Replaces the manual Editor 27 Import -> Save step:

    Editor XML (<record>)
      -> cbd. v6 binary TLV (header + meta/rules + db_changes)
      -> zstd-compressed <name>.dbc
      -> _data/details.aom v4 (clean metadata; steam_id=None by default)
      -> afe. v8 archive with fresh random AES-128-CTR keys/IVs + fmf. v8 TOC

Uses probe/xml_binary_map.json (built by tools/xml_binary_map.py from live
editor.exe + format.fmf) for exact XML-id -> 4CC and container-scoped enum
resolution.

Usage:
    python3 tools/xml_to_fmf.py compile <in.xml> <out.fmf> [--title ...] [--author ...] [--verify 27.0.0]
    python3 tools/xml_to_fmf.py verify-pair <in.xml> <ref.fmf>
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import struct
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fmf_codec  # noqa: E402
import xml_binary_map  # noqa: E402

DAYS = {"sun": 1, "mon": 2, "tue": 3, "wed": 4, "thu": 5, "fri": 6, "sat": 7}
MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}
FILE_TYPES = {"comp": 1, "continent": 2, "international": 3, "nation": 4}
GENDERS = {"male": 0, "female": 1}

# Fields whose <string> values are genuine text (never enum tokens)
ALWAYS_STRING_IDS = frozenset({
    "description", "author", "EdBr", "svvs", "orvs", "EDfb", "name",
    "short_name", "three_letter_name", "six_letter_name", "new_value",
    "old_value", "verf", "Cnam", "Csnm", "C3ln", "C6ln", "cnam", "csnm",
    "c3ln", "Snam", "Lnam", "Nnam", "Nsnm", "Nnat", "Pfnm", "Psnm", "Pcnm",
    "custom_name", "stage_name_string", "alternative_name",
})

# Fields whose <string> values are enum tokens even if format.fmf doesn't declare them as enum
KNOWN_ENUM_IDS = frozenset({
    "PLgn", "file_type", "day_of_week", "new_day_of_week", "month",
    "start_month", "end_month", "main_contract_end_month", "ban_scope",
    "subs_rules", "u19_team_type", "u20_team_type", "u21_team_type",
    "reserve_teams", "sort_rules", "squad_selection_eligibility_new",
    "compare_type", "new_fate", "fate", "stage_finished_actions",
})

# Parent container XML id -> scoped_enums context key for field `type`
PARENT_TYPE_SCOPE = {
    "files": "comp_type",
    "stages": "stages:type",
    "fate_actions": "fate_actions:type",
    "league_fate_actions": "league_fate_actions:type",
    "ranking_level_info": "ranking_level_info:type",
    "qualification_rules": "qualification_rules:type",
    "stage_finished_actions": "stage_finished_actions:type",
    "squad_selection_rules": "squad_selection_rules:type",
}

# Named sub-record 4CC tags inside rules XML (outside db_changes) that SI's
# editor.exe prepends with ('id  ', WT_FLAGS, fourcc) when importing XML.
# Verified across 176 real FM27 .fmf files.
TYPED_SUBRECORD_4CC = frozenset({
    "accm", "agdt", "apmn", "appe", "atpm", "audt", "avpt", "BsNt", "btfo",
    "btpr", "cash", "CfOD", "city", "Cmp2", "Cmp3", "CnRl", "COdf", "comp",
    "dat2", "dat3", "date", "drdt", "drpz", "dsbi", "dsrl", "dtrn", "edfd",
    "endt", "fnlc", "fsff", "fxds", "fycl", "jcom", "lcrl", "lrnk", "lsdv",
    "lsff", "lspz", "LtRO", "mnsn", "mtdy", "nati", "ncmp", "NFfe", "nfxd", "nmsn",
    "Nnat", "nthl", "NtSr", "nwdt", "Nxdv", "ofxd", "oldt", "OPpr", "poff",
    "prcm", "prmr", "pvrn", "rdci", "relr", "rgdv", "RLtm", "sbsn", "SCsn",
    "sdfd", "SLdt", "SlPy", "snda", "snrp", "spst", "srci", "sred", "srnd",
    "srsd", "stad", "stdt", "sthl", "stnm", "sudt", "tppr", "trrl", "TrSt",
    "Ttea", "updy", "VscA", "wkpm", "wnpz", "wopm", "wrnk",
})


class XmlToFmfCompiler:
    def __init__(self, binary_map: dict | None = None):
        self.bmap = binary_map if binary_map is not None else xml_binary_map.build()
        self.xml_to_4cc: dict[str, str] = self.bmap["xml_to_4cc"]
        self.bitflag_4cc: set[str] = set(self.bmap["bitflag_4cc"])
        self.scoped_enums: dict[str, dict[str, int]] = self.bmap["scoped_enums"]
        self.field_enums: dict[str, dict[str, int]] = self.bmap["field_enums"]
        self.field_types: dict[str, list[str]] = self.bmap["field_types"]
        self.global_tokens: dict[str, list[int]] = self.bmap["global_tokens"]

    def resolve_4cc(self, xml_id: str) -> str:
        if xml_id in self.xml_to_4cc:
            return self.xml_to_4cc[xml_id]
        if len(xml_id) == 4 and xml_id.isascii():
            return xml_id
        if 0 < len(xml_id) < 4 and xml_id.isascii():
            return xml_id.ljust(4)
        raise KeyError(f"no 4CC mapping for XML id {xml_id!r}")

    @staticmethod
    def compact_signed(v: int) -> tuple[int, int]:
        if -128 <= v <= 127:
            return fmf_codec.WT_INT8, v
        if -32768 <= v <= 32767:
            return fmf_codec.WT_INT16, v
        return fmf_codec.WT_INT32, v

    @staticmethod
    def compact_large(v: int) -> tuple[int, Any]:
        if -128 <= v <= 127:
            return fmf_codec.WT_UINT8, v & 0xFF
        if -32768 <= v <= 32767:
            return fmf_codec.WT_UINT16, v & 0xFFFF
        if -(1 << 31) <= v <= (1 << 31) - 1:
            return fmf_codec.WT_UINT32, v & 0xFFFFFFFF
        return fmf_codec.WT_PAIR32, (v & 0xFFFFFFFF, (v >> 32) & 0xFFFFFFFF)

    @staticmethod
    def pack_date(el: ET.Element) -> bytes:
        yr = int(el.get("year", "0") or 0)
        mo = int(el.get("month", "1") or 1)
        dy = int(el.get("day", "1") or 1)
        tm = int(el.get("time", "0") or 0)
        doy = datetime.date(yr, mo, dy).timetuple().tm_yday if yr > 0 else 0
        if tm > 0:
            hh, mm = divmod(tm, 100)
            slot = max(0, (hh - 6) * 4 + (mm // 15) + 1)
        else:
            slot = 0
        u32 = ((yr & 0x7FFF) << 17) | ((doy & 0x1FF) << 8) | (slot & 0xFF)
        return struct.pack("<I", u32)

    def resolve_enum_token(
        self,
        fid: str,
        tok: str,
        *,
        parent_id: str = "",
        in_list_id: str = "",
    ) -> int | None:
        if tok in DAYS and ("day" in fid or fid in ("day_of_week", "new_day_of_week")):
            return DAYS[tok]
        if tok in MONTHS and ("month" in fid or fid in ("month", "start_month", "end_month", "main_contract_end_month")):
            return MONTHS[tok]
        if fid == "PLgn" and tok in GENDERS:
            return GENDERS[tok]
        if fid == "file_type" and tok in FILE_TYPES:
            return FILE_TYPES[tok]
        if fid == "reserve_teams" and tok in ("u19", "u21"):
            return 1 if tok == "u19" else 2

        # 1. Explicit container-scoped enum tables (disambiguates `type`, `new_fate`, `compare_type`)
        if fid in ("new_fate", "compare_type"):
            tbl = self.scoped_enums.get(fid)
            if tbl and tok in tbl:
                return tbl[tok]
        if fid == "subs_rules":
            tbl = self.scoped_enums.get("fixture_rules:subs_rules")
            if tbl and tok in tbl:
                return tbl[tok]
        if fid == "type":
            ctx = parent_id or in_list_id
            scope_key = PARENT_TYPE_SCOPE.get(ctx)
            if scope_key:
                tbl = self.scoped_enums.get(scope_key)
                if tbl and tok in tbl:
                    return tbl[tok]

        # 2. Unambiguous per-field enum from format.fmf
        fe = self.field_enums.get(fid)
        if fe and tok in fe:
            v = fe[tok]
            if fid == "compare_type" and v == 255:
                return -1
            return v

        # 3. Unambiguous global token from editor.exe static enum tables + format.fmf
        gvals = self.global_tokens.get(tok)
        if gvals:
            if len(gvals) == 1:
                return gvals[0]
            # Fallback: prefer first non-negative value
            return gvals[0]

        return None

    def encode_value(
        self,
        el: ET.Element,
        *,
        fid: str = "",
        parent_id: str = "",
        in_list_id: str = "",
        in_db_changes: bool = False,
        minted_uids: dict[int, tuple[int, int]] | None = None,
    ) -> tuple[int, Any]:
        tag = el.tag
        if tag == "null":
            return fmf_codec.WT_NULL, None
        if tag == "boolean":
            return fmf_codec.WT_BOOL, (el.get("value", "").lower() == "true")
        if tag == "date":
            return fmf_codec.WT_DATE, self.pack_date(el)
        if tag == "integer":
            return self.compact_signed(int(el.get("value", "0")))
        if tag == "large":
            v = int(el.get("value", "0"))
            # Promote 32-bit DBIDs of ADDR-minted competitions to full 64-bit UIDs,
            # matching editor.exe's XML import normalization.
            if (
                not in_db_changes
                and minted_uids
                and fid == "competition"
                and v in minted_uids
            ):
                pair = minted_uids[v]
                if parent_id == "division_levels":
                    return fmf_codec.WT_RECORD, fmf_codec.TlvRecord([
                        fmf_codec.TlvField("id  ", fmf_codec.WT_FLAGS, "comp"),
                        fmf_codec.TlvField("comp", fmf_codec.WT_PAIR32, pair),
                        fmf_codec.TlvField("DBID", fmf_codec.WT_INT32, pair[0]),
                    ])
                return fmf_codec.WT_PAIR32, pair
            return self.compact_large(v)
        if tag == "unsigned":
            u = int(el.get("value", "0"))
            return fmf_codec.WT_FLAGS, struct.pack(">I", u & 0xFFFFFFFF).decode("latin-1")
        if tag in ("real", "float"):
            return fmf_codec.WT_FLOAT64, float(el.get("value", "0"))
        if tag == "record":
            rec = self.encode_record(
                el,
                parent_id=fid or in_list_id,
                in_db_changes=in_db_changes,
                minted_uids=minted_uids,
            )
            if not in_db_changes and fid:
                fourcc = self.resolve_4cc(fid)
                if fourcc in TYPED_SUBRECORD_4CC:
                    if not rec.fields or rec.fields[0].tag != "id  ":
                        rec.fields.insert(0, fmf_codec.TlvField("id  ", fmf_codec.WT_FLAGS, fourcc))
            return fmf_codec.WT_RECORD, rec
        if tag == "list":
            items = []
            for ch in el:
                wt, val = self.encode_value(
                    ch,
                    fid="",
                    parent_id=parent_id,
                    in_list_id=fid,
                    in_db_changes=in_db_changes,
                    minted_uids=minted_uids,
                )
                items.append(fmf_codec.TlvValue(wt, val))
            return fmf_codec.WT_LIST, items

        if tag in ("string", "flags"):
            val = el.get("value", "")
            eff_id = fid or in_list_id
            fourcc = self.resolve_4cc(eff_id) if eff_id else ""

            # Special wire quirk: EDvb is serialized as int8 in cbd. v6 even if emitted as <string>
            if eff_id == "EDvb" and val.lstrip("-").isdigit():
                return self.compact_signed(int(val))

            # Special wire quirk verified against SI exports: inside accumulative_method,
            # decision_date (decd) and ban_scope (bnsc) are serialized as literal strings.
            if parent_id == "accumulative_method" and eff_id in ("decision_date", "ban_scope"):
                return fmf_codec.WT_STRING, val

            # Bitflag fields (multiple_enum -> WT_FLAGS 0x02)
            is_bitflag = (fourcc in self.bitflag_4cc) or (
                eff_id == "reserve_teams" and (val == "" or "create_" in val)
            )
            if is_bitflag:
                if not val.strip():
                    return fmf_codec.WT_FLAGS, "\x00\x00\x00\x00"
                mask = 0
                for part in (p.strip() for p in val.split(",") if p.strip()):
                    ev = self.resolve_enum_token(eff_id, part, parent_id=parent_id, in_list_id=in_list_id)
                    if ev is None:
                        raise ValueError(f"unresolved bitflag token {eff_id}={part!r}")
                    mask |= int(ev)
                return fmf_codec.WT_FLAGS, struct.pack(">I", mask & 0xFFFFFFFF).decode("latin-1")

            if val == "":
                if eff_id in ("new_value", "old_value"):
                    return fmf_codec.WT_STRING, ""
                return fmf_codec.WT_NULL, None

            if eff_id in ALWAYS_STRING_IDS and tag == "string":
                return fmf_codec.WT_STRING, val

            # 4CC stage / action identifier (e.g. id="leag"/"grps"/"ko", stage="regs")
            if eff_id in ("id", "stage") and len(val) <= 4 and val.isascii():
                if self.resolve_enum_token(eff_id, val, parent_id=parent_id) is None:
                    return fmf_codec.WT_INT32, struct.unpack(">i", val.ljust(4).encode("ascii"))[0]

            ftypes = set(self.field_types.get(eff_id) or ())
            is_enum_field = (
                tag == "flags"
                or eff_id in KNOWN_ENUM_IDS
                or (bool(ftypes) and "string" not in ftypes and bool(ftypes & {"enum", "day_of_week", "month", "id"}))
                or (eff_id == "id" and self.resolve_enum_token(eff_id, val, parent_id=parent_id) is not None)
            )
            if is_enum_field:
                ev = self.resolve_enum_token(eff_id, val, parent_id=parent_id, in_list_id=in_list_id)
                if ev is not None:
                    return self.compact_signed(int(ev))

            return fmf_codec.WT_STRING, val

        raise ValueError(f"unsupported XML element <{tag}> under {parent_id!r}")

    def encode_record(
        self,
        el: ET.Element,
        *,
        parent_id: str = "",
        skip_db_changes: bool = False,
        in_db_changes: bool = False,
        minted_uids: dict[int, tuple[int, int]] | None = None,
    ) -> fmf_codec.TlvRecord:
        fields: list[fmf_codec.TlvField] = []
        for ch in el:
            cid = ch.get("id")
            if skip_db_changes and cid == "db_changes":
                continue
            # SI's editor.exe omits bare <colour> elements when serializing db_changes to cbd. v6.
            if ch.tag == "colour":
                continue
            if not cid:
                raise ValueError(f"child <{ch.tag}> missing id attribute under {parent_id!r}")
            fourcc = self.resolve_4cc(cid)
            wt, val = self.encode_value(
                ch,
                fid=cid,
                parent_id=parent_id,
                in_db_changes=in_db_changes,
                minted_uids=minted_uids,
            )
            fields.append(fmf_codec.TlvField(fourcc, wt, val))
        if in_db_changes and parent_id == "db_changes":
            has_iscf = any(f.tag == "ISCF" and bool(f.value) for f in fields)
            has_dbci = any(f.tag == "DBCI" for f in fields)
            if has_iscf and not has_dbci:
                sig = "|".join(
                    f"{f.tag}={f.value!r}"
                    for f in fields
                    if f.tag in ("dtty", "duni", "prty", "rdui")
                ).encode("utf-8")
                dbci_val = (int(hashlib.blake2b(sig, digest_size=4).hexdigest(), 16) % 9_999_999) + 1
                fields.append(fmf_codec.TlvField("DBCI", fmf_codec.WT_INT32, dbci_val))
        return fmf_codec.TlvRecord(fields)

    def _build_header(
        self,
        meta: fmf_codec.TlvRecord,
        db_change_count: int,
        *,
        title: str = "",
        author: str = "",
        verify_version: str = "",
    ) -> fmf_codec.TlvRecord:
        """Synthesize CBD Record 0 (summary header) from Record 1 (meta) + db_changes count."""
        fields: list[fmf_codec.TlvField] = [
            fmf_codec.TlvField("dchc", fmf_codec.WT_UINT64, db_change_count),
        ]

        # Infer rlgr (nation/continent/comp) and PLgn from files[0] if present
        fles = meta.get("fles")
        nation_id = None
        gender_val = 0
        if fles and isinstance(fles.value, list) and fles.value:
            first_file = fles.value[0].value
            if isinstance(first_file, fmf_codec.TlvRecord):
                nf = first_file.get("nati")
                if nf is not None and isinstance(nf.value, int):
                    nation_id = nf.value
                gf = first_file.get("PLgn")
                if gf is not None and isinstance(gf.value, int):
                    gender_val = gf.value

        if nation_id is not None:
            nwt, nval = self.compact_signed(nation_id)
            fields.append(fmf_codec.TlvField("rlgr", fmf_codec.WT_RECORD, fmf_codec.TlvRecord([
                fmf_codec.TlvField("nati", nwt, nval),
            ])))
            fields.append(fmf_codec.TlvField("PLgn", fmf_codec.WT_INT8, gender_val))

        desc_f = meta.get("desc")
        desc = title or (desc_f.value if desc_f and isinstance(desc_f.value, str) else "")
        if desc:
            fields.append(fmf_codec.TlvField("desc", fmf_codec.WT_STRING, desc))
        else:
            fields.append(fmf_codec.TlvField("desc", fmf_codec.WT_NULL, None))

        auth_f = meta.get("auth")
        auth = author or (auth_f.value if auth_f and isinstance(auth_f.value, str) else "")
        if auth:
            fields.append(fmf_codec.TlvField("auth", fmf_codec.WT_STRING, auth))
        else:
            fields.append(fmf_codec.TlvField("auth", fmf_codec.WT_NULL, None))

        vers_f = meta.get("vers")
        vers = vers_f.value if vers_f and isinstance(vers_f.value, int) else 3754
        vwt, vval = self.compact_signed(vers)
        fields.append(fmf_codec.TlvField("vers", vwt, vval))

        beta_f = meta.get("beta")
        beta = bool(beta_f.value) if beta_f else False
        fields.append(fmf_codec.TlvField("beta", fmf_codec.WT_BOOL, beta))

        if verify_version:
            verf_items = [fmf_codec.TlvValue(fmf_codec.WT_STRING, verify_version)]
        else:
            verf_f = meta.get("verf")
            verf_items = list(verf_f.value) if verf_f and isinstance(verf_f.value, list) else []
        fields.append(fmf_codec.TlvField("verf", fmf_codec.WT_LIST, verf_items))
        return fmf_codec.TlvRecord(fields)

    @staticmethod
    def _collect_minted_uids(root: ET.Element) -> dict[int, tuple[int, int]]:
        """Extract dbid -> (dbid, random_id) for all table-55 ADDR creations in db_changes."""
        out: dict[int, tuple[int, int]] = {}
        dbc_el = root.find("list[@id='db_changes']")
        if dbc_el is None:
            return out
        for rec_el in dbc_el:
            if rec_el.tag != "record":
                continue
            dtty_el = rec_el.find("integer[@id='database_table_type']")
            if dtty_el is None or dtty_el.get("value") != "55":
                continue
            nv = rec_el.find("record[@id='new_value']")
            if nv is None:
                continue
            du = nv.find("large[@id='db_unique_id']")
            if du is None or not du.get("value"):
                continue
            try:
                uid = int(du.get("value"))
            except ValueError:
                continue
            lo = uid & 0xFFFFFFFF
            hi = (uid >> 32) & 0xFFFFFFFF
            if hi != 0 and hi != lo:
                out[lo] = (lo, hi)
        return out

    def compile_xml_tree(
        self,
        root: ET.Element,
        *,
        title: str = "",
        author: str = "",
        verify_version: str = "",
    ) -> fmf_codec.CbdDocument:
        minted_uids = self._collect_minted_uids(root)
        meta = self.encode_record(
            root,
            parent_id="",
            skip_db_changes=True,
            in_db_changes=False,
            minted_uids=minted_uids,
        )
        if title:
            meta.set_field("desc", fmf_codec.WT_STRING, title)
        if author:
            meta.set_field("auth", fmf_codec.WT_STRING, author)
        if verify_version:
            verf_items = [fmf_codec.TlvValue(fmf_codec.WT_STRING, verify_version)]
            meta.set_field("verf", fmf_codec.WT_LIST, verf_items)
            # Also stamp per-division verf inside files[i].dvlv[j]
            fles = meta.get("fles")
            if fles and isinstance(fles.value, list):
                for file_item in fles.value:
                    if isinstance(file_item.value, fmf_codec.TlvRecord):
                        dvlv = file_item.value.get("dvlv")
                        if dvlv and isinstance(dvlv.value, list):
                            for div_item in dvlv.value:
                                if isinstance(div_item.value, fmf_codec.TlvRecord):
                                    div_item.value.set_field(
                                        "verf",
                                        fmf_codec.WT_LIST,
                                        [fmf_codec.TlvValue(fmf_codec.WT_STRING, verify_version)],
                                    )

        dbc_el = root.find("list[@id='db_changes']")
        db_changes: list[fmf_codec.TlvRecord] = []
        if dbc_el is not None:
            for rec_el in dbc_el:
                if rec_el.tag == "record":
                    db_changes.append(
                        self.encode_record(
                            rec_el,
                            parent_id="db_changes",
                            in_db_changes=True,
                        )
                    )

        header = self._build_header(
            meta, len(db_changes),
            title=title, author=author, verify_version=verify_version,
        )
        return fmf_codec.CbdDocument(header=header, meta=meta, db_changes=db_changes)

    def compile_file(
        self,
        xml_path: Path,
        out_fmf: Path,
        *,
        title: str = "",
        description: str = "",
        author: str = "",
        verify_version: str = "",
        comp_flag: int = 0,
        steam_id: int | None = None,
        zstd_level: int = 3,
    ) -> dict[str, Any]:
        raw_xml = xml_path.read_text(encoding="utf-8-sig", errors="replace")
        root = ET.fromstring(raw_xml)
        doc = self.compile_xml_tree(
            root, title=title, author=author, verify_version=verify_version,
        )

        dbc_bytes = fmf_codec.serialize_cbd(doc, zstd_level=zstd_level)

        eff_title = title or (doc.header.get("desc").value if doc.header.get("desc") and doc.header.get("desc").value else out_fmf.stem)
        eff_author = author or (doc.header.get("auth").value if doc.header.get("auth") and doc.header.get("auth").value else "fm27-editor-mcp")
        aom = fmf_codec.DetailsAom(
            version=4,
            handler="LEAGUE_DATA_UPDATE_TYPE_HANDLER",
            title=str(eff_title),
            description=description,
            author=str(eff_author),
            steam_id=steam_id,
            raw_tail=fmf_codec.AOM_NO_PLATFORM_TAIL if steam_id is None else None,
        )
        aom_bytes = aom.serialize()

        now_ts = int(time.time())
        dbc_name = f"{out_fmf.stem}.dbc"
        members = [
            (dbc_name, fmf_codec.TocFile(out_fmf.stem, ".dbc", 0, 0, len(dbc_bytes), now_ts, now_ts), dbc_bytes),
            ("_data/details.aom", fmf_codec.TocFile("details", ".aom", 0, 0, len(aom_bytes), now_ts, now_ts), aom_bytes),
        ]
        arch = fmf_codec.FmfArchive(
            magic=fmf_codec.AFE_MAGIC,
            version=8,
            comp_flag=comp_flag,
            root_name=out_fmf.stem,
            members=members,
            toc_tree=fmf_codec.TocDir(out_fmf.stem),
        )
        fmf_bytes = fmf_codec.write_fmf(arch, zstd_level=zstd_level)

        out_fmf.parent.mkdir(parents=True, exist_ok=True)
        out_fmf.write_bytes(fmf_bytes)

        # Read back immediately to verify container + CBD TLV + AOM integrity
        check_arch = fmf_codec.read_fmf(out_fmf.read_bytes())
        check_doc = fmf_codec.parse_cbd(check_arch.find_ext(".dbc")[1])
        check_aom = fmf_codec.DetailsAom.parse(check_arch.find_ext(".aom")[1])
        verf_f = check_doc.header.get("verf")

        return {
            "ok": True,
            "xml_path": str(xml_path),
            "out_path": str(out_fmf),
            "bytes": len(fmf_bytes),
            "sha256": hashlib.sha256(fmf_bytes).hexdigest(),
            "comp_flag": check_arch.comp_flag,
            "members": [p for p, _, _ in check_arch.members],
            "title": check_aom.title,
            "author": check_aom.author,
            "steam_id": check_aom.steam_id,
            "dchc": check_doc.header.get("dchc").value,
            "db_changes": len(check_doc.db_changes),
            "verf": [v.value for v in verf_f.value] if verf_f and isinstance(verf_f.value, list) else [],
        }


def diff_documents(got: fmf_codec.CbdDocument, exp: fmf_codec.CbdDocument) -> dict[str, Any]:
    """Compare two CbdDocuments field-by-field; separates real diffs from harmless int-width/DBCI diffs."""
    diffs: list[tuple] = []

    def _walk(rg: fmf_codec.TlvRecord, re_: fmf_codec.TlvRecord, path: str) -> None:
        if len(rg.fields) != len(re_.fields):
            diffs.append((path, "len", len(rg.fields), len(re_.fields)))
            return
        for fg, fe in zip(rg.fields, re_.fields):
            p = f"{path}/{fe.tag}"
            if fg.tag != fe.tag:
                diffs.append((p, "tag", fg.tag, fe.tag))
                continue
            if fg.wtype != fe.wtype or (
                not isinstance(fg.value, (fmf_codec.TlvRecord, list)) and fg.value != fe.value
            ):
                diffs.append((p, "wt/val", (hex(fg.wtype), fg.value), (hex(fe.wtype), fe.value)))
            elif fg.wtype == fmf_codec.WT_RECORD:
                _walk(fg.value, fe.value, p)
            elif fg.wtype == fmf_codec.WT_LIST:
                if len(fg.value) != len(fe.value):
                    diffs.append((p, "list_len", len(fg.value), len(fe.value)))
                else:
                    for i, (ig, ie) in enumerate(zip(fg.value, fe.value)):
                        if ig.wtype != ie.wtype or (
                            not isinstance(ig.value, (fmf_codec.TlvRecord, list)) and ig.value != ie.value
                        ):
                            diffs.append((f"{p}[{i}]", "item", (hex(ig.wtype), ig.value), (hex(ie.wtype), ie.value)))
                        elif ig.wtype == fmf_codec.WT_RECORD:
                            _walk(ig.value, ie.value, f"{p}[{i}]")

    _walk(got.meta, exp.meta, "meta")
    if len(got.db_changes) != len(exp.db_changes):
        diffs.append(("db_changes", "len", len(got.db_changes), len(exp.db_changes)))
    else:
        for i, (g, e) in enumerate(zip(got.db_changes, exp.db_changes)):
            _walk(g, e, f"db[{i}]")

    int_width = []
    dbci_only = []
    real = []
    for d in diffs:
        if d[1] == "wt/val" and d[2][1] == d[3][1] and {d[2][0], d[3][0]} <= {"0x1", "0x11", "0x12"}:
            int_width.append(d)
        elif d[0].endswith("/DBCI"):
            dbci_only.append(d)
        else:
            real.append(d)
    return {
        "total_diffs": len(diffs),
        "int_width_only": len(int_width),
        "dbci_only": len(dbci_only),
        "real_diffs": real,
        "exact_semantic_match": len(real) == 0,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Compile FM27 Editor XML directly to .fmf")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_cmp = sub.add_parser("compile", help="compile XML into an afe. v8 .fmf")
    p_cmp.add_argument("xml", type=Path)
    p_cmp.add_argument("out", type=Path)
    p_cmp.add_argument("--title", default="")
    p_cmp.add_argument("--description", default="")
    p_cmp.add_argument("--author", default="")
    p_cmp.add_argument("--verify", default="", help="override verf list (e.g. 27.0.0)")
    p_cmp.add_argument("--comp-flag", type=int, choices=(0, 3), default=0)

    p_vp = sub.add_parser("verify-pair", help="compile XML and diff against a reference .fmf")
    p_vp.add_argument("xml", type=Path)
    p_vp.add_argument("ref_fmf", type=Path)

    args = ap.parse_args()
    compiler = XmlToFmfCompiler()

    if args.cmd == "compile":
        res = compiler.compile_file(
            args.xml, args.out,
            title=args.title,
            description=args.description,
            author=args.author,
            verify_version=args.verify,
            comp_flag=args.comp_flag,
        )
        print(json.dumps(res, indent=2))
        return 0

    if args.cmd == "verify-pair":
        xr = ET.fromstring(args.xml.read_text(encoding="utf-8-sig", errors="replace"))
        got = compiler.compile_xml_tree(xr)
        ref_arch = fmf_codec.read_fmf(args.ref_fmf.read_bytes())
        exp = fmf_codec.parse_cbd(ref_arch.find_ext(".dbc")[1])
        report = diff_documents(got, exp)
        print(f"{args.xml.name} vs {args.ref_fmf.name}:")
        print(f"  exact_semantic_match={report['exact_semantic_match']} "
              f"(real_diffs={len(report['real_diffs'])}, int_width_only={report['int_width_only']}, "
              f"dbci_only={report['dbci_only']})")
        for d in report["real_diffs"][:20]:
            print("  DIFF:", d)
        return 0 if report["exact_semantic_match"] else 1

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
