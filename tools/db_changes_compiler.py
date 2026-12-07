#!/usr/bin/env python3
"""Compile multi-table entity specs (CSV/JSON) into FM27 <list id="db_changes"> XML.

Driven strictly by:
  - db_schema.json (parsed from editor.fmf by tools/db_schema.py into user cache)
  - db_index.sqlite (parsed from lang_db.dat + client_db.dat + server_db.dat by tools/db_index.py)
  - Verified Editor 27 XML value wrappers

Supports creating new rows (via table-55 ADDR records) and updating existing rows
across city (2), club (3), nation (9), stadium (21), comp (25), and local_region (47).
Within one compile batch, later entities (e.g. clubs) can reference newly-created
entities from earlier in the same batch (e.g. cities, stadiums, comps) by name or dbid.

Usage:
    python3 tools/db_changes_compiler.py compile spec.json -o db_changes.xml
"""
from __future__ import annotations

import argparse
import csv
import json
import random
import re
import sys
from pathlib import Path
from xml.sax.saxutils import quoteattr

sys.path.insert(0, str(Path(__file__).resolve().parent))
import db_index  # noqa: E402
import db_schema  # noqa: E402

VERSION = 3754
ADDR_TABLE = 55
ADDR_PROPERTY = db_schema.pack_property("ADDR")

# Canonical schema table keys inside db_schema.json -> integer database_table_type
ENTITY_TO_SCHEMA: dict[str, str] = {
    "city": "city",
    "club": "club",
    "nation": "nati",
    "nati": "nati",
    "natc": "natc",
    "national_team": "natc",
    "national_team_container": "natc",
    "stadium": "stad",
    "stad": "stad",
    "comp": "comp",
    "competition": "comp",
    "local_region": "lcrg",
    "lreg": "lcrg",
    "lcrg": "lcrg",
}

ENTITY_TO_INDEX: dict[str, str] = {
    "city": "city",
    "club": "club",
    "nation": "nation",
    "nati": "nation",
    "natc": "nation",
    "national_team": "nation",
    "national_team_container": "nation",
    "stadium": "stadium",
    "stad": "stadium",
    "comp": "comp",
    "competition": "comp",
    "local_region": "local_region",
    "lreg": "local_region",
    "lcrg": "local_region",
}

ENTITY_TYPE_ID: dict[str, int] = {
    "city": 2,
    "club": 3,
    "nation": 10,
    "nati": 10,
    "natc": 9,
    "national_team": 9,
    "national_team_container": 9,
    "stadium": 21,
    "stad": 21,
    "comp": 25,
    "competition": 25,
    "local_region": 47,
    "lreg": 47,
    "lcrg": 47,
}

CONTINENT_IDS: dict[str, int] = {
    "africa": 1,
    "afr": 1,
    "asia": 2,
    "asi": 2,
    "europe": 3,
    "eur": 3,
    "uefa": 3,
    "north america": 4,
    "nam": 4,
    "oceania": 5,
    "oce": 5,
    "south america": 6,
    "sam": 6,
    "world": 7,
    "fifa": 7,
}

# Target table name (from editor.fmf <flags id="database_table_type">) ->
# (db_index entity_type, XML <large id="..."> tag inside <record id="new_value">)
FK_TARGET: dict[str, tuple[str, str]] = {
    "city": ("city", "city"),
    "nation": ("nation", "Nnat"),
    "continent": ("continent", "cont"),
    "language": ("lang", "lang"),
    "competition": ("comp", "competition"),
    "stadium": ("stadium", "stad"),
    "club": ("club", "Ttea"),
    "team": ("club", "Ttea"),
    "stage_name": ("stgn", "stgn"),
}

# Friendly field aliases per table (maps readable CSV/JSON keys -> 4-char field codes)
COMMON_ALIASES: dict[str, dict[str, str]] = {
    "city": {
        "name": "Cnam",
        "city_name": "Cnam",
        "nation": "Cnti",
        "local_region": "Clri",
        "language": "Clgi",
        "attraction": "Catt",
        "inhabitants": "Cinh",
        "inhabitants_range": "Cinh",
        "latitude": "Clat",
        "lat": "Clat",
        "longitude": "Clon",
        "lon": "Clon",
        "altitude": "Calt",
    },
    "stad": {
        "name": "Snam",
        "continental_name": "Scnm",
        "city": "Scti",
        "nation": "Snti",
        "owner": "Sowi",
        "owner_type": "Soty",
        "seat_colour": "Sscl",
        "is_training_ground": "Sitg",
        "capacity": "Scpy",
        "seating_capacity": "Sscy",
        "expansion_capacity": "Secy",
        "used_capacity": "Sucy",
        "pitch_type": "Spty",
        "length": "Spln",
        "width": "Spwd",
        "pitch_condition": "Sptc",
        "build_date": "Sbld",
        "latitude": "Slat",
        "lat": "Slat",
        "longitude": "Slon",
        "lon": "Slon",
        "covered": "Scov",
        "retractable_roof": "Srrf",
        "undersoil_heating": "Sush",
        "extinct": "Sext",
    },
    "comp": {
        "name": "cnam",
        "short_name": "csnm",
        "three_letter_name": "c3ln",
        "fg_colour": "cfcl",
        "bg_colour": "cbcl",
        "trim_colour": "ctcl",
        "nation": "cnti",
        "continent": "ccti",
        "parent_comp": "cpcm",
        "reputation": "crep",
        "gender": "PLgn",
        "level": "levl",
        "extinct": "cext",
        "history": "chst",
    },
    "club": {
        "name": "Cnam",
        "short_name": "Csnm",
        "six_letter_name": "Csxn",
        "three_letter_name": "Cl3n",
        "alt_three_letter_name": "Ca3n",
        "league_table_name": "CLTn",
        "nickname": "TCnn",
        "nation": "Cnti",
        "based_nation": "Cbni",
        "continental_cup_nation": "Cccn",
        "city": "Ccty",
        "local_region": "Clri",
        "division": "Cdvi",
        "next_division": "Cndi",
        "year_founded": "Cyfn",
        "status": "Cprs",
        "reputation": "Crep",
        "morale": "Cmle",
        "min_age": "Cnag",
        "max_age": "Cmag",
        "owner_type": "Cown",
        "chairperson_title": "Chti",
        "stop_outside_takeovers": "Csot",
        "stadium": "Csti",
        "training_ground": "Ctsi",
        "attendance_avg": "Catd",
        "attendance_min": "Cmna",
        "attendance_max": "Cmxa",
        "training": "Ctlv",
        "youth_coaching": "Cytv",
        "youth_facilities": "Cyfb",
        "youth_recruitment": "Crcb",
        "youth_importance": "Cyim",
        "corporate_facilities": "CcfE",
        "balance_gbp": "Ccba",
        "balance": "Ccba",
        "remaining_wage_budget": "Crmb",
        "debts_gbp": "Chdb",
        "rich_benefactor": "Chsd",
        "benefactor": "Chsd",
        "benefactor_starting_finances": "Chaf",
        "stadium_rental_gbp": "Csry",
        "stadium_rental": "Csry",
        "ticket_price_gbp": "Cmtp",
        "season_ticket_price_gbp": "Casp",
        "season_ticket_price": "Casp",
        "season_ticket_holders": "Csth",
        "crowd_tendencies": "TCct",
        "supp_loyalty": "Csly",
        "supp_passion": "Csps",
        "supp_patience": "Cspt",
        "supp_affluence": "Csaf",
        "supp_temperament": "Cste",
        "supp_expectations": "Cspe",
        "shirt_fg": "1scl",
        "shirt_bg": "1sbc",
        "away_shirt_fg": "2scl",
        "away_shirt_bg": "2sbc",
        "title_fg": "ttcl",
        "title_bg": "tbcl",
        "fg_colour": "ttcl",
        "bg_colour": "tbcl",
        "affiliations": "Cafl",
        "league_history": "Clhs",
        "cup_history": "Tchl",
        "extinct": "Cext",
        "gender": "PLgn",
    },
}

NAMED_COLOURS: dict[str, tuple[int, int, int, int]] = {
    "red": (246, 0, 0, 255),
    "white": (255, 255, 255, 255),
    "navy": (0, 32, 91, 255),
    "royal": (0, 87, 184, 255),
    "blue": (0, 87, 184, 255),
    "green": (0, 128, 0, 255),
    "yellow": (255, 255, 0, 255),
    "black": (0, 0, 0, 255),
}


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(s).lower()).strip("_")


def _parse_colour(val) -> tuple[int, int, int, int]:
    if isinstance(val, (list, tuple)) and len(val) in (3, 4):
        r, g, b = int(val[0]), int(val[1]), int(val[2])
        a = int(val[3]) if len(val) == 4 else 255
        return r, g, b, a
    if isinstance(val, str):
        s = val.strip().lower()
        if s in NAMED_COLOURS:
            return NAMED_COLOURS[s]
        if s.startswith("#") and len(s) in (7, 9):
            r = int(s[1:3], 16)
            g = int(s[3:5], 16)
            b = int(s[5:7], 16)
            a = int(s[7:9], 16) if len(s) == 9 else 255
            return r, g, b, a
    raise ValueError(f"invalid colour value: {val!r}")


def _parse_bool(val) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    s = str(val).strip().lower()
    if s in ("true", "1", "yes", "y"):
        return "true"
    if s in ("false", "0", "no", "n"):
        return "false"
    raise ValueError(f"invalid boolean value: {val!r}")


def _parse_date(val) -> tuple[int, int, int]:
    if isinstance(val, dict):
        return int(val["day"]), int(val["month"]), int(val["year"])
    s = str(val).strip()
    if s.isdigit() and len(s) == 4:
        return 1, 1, int(s)
    m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})$", s)
    if m:
        return int(m.group(3)), int(m.group(2)), int(m.group(1))
    raise ValueError(f"invalid date value: {val!r}")


def _parse_multi_enum(fmeta: dict, val) -> int:
    if isinstance(val, int):
        return val
    s = str(val).strip()
    if s.isdigit():
        return int(s)
    slugs = fmeta.get("enum_slugs") or {}
    tokens = val if isinstance(val, (list, tuple)) else [t.strip() for t in s.split(",") if t.strip()]
    mask = 0
    for tok in tokens:
        if isinstance(tok, int) or (isinstance(tok, str) and tok.isdigit()):
            mask |= int(tok)
            continue
        k = _slug(str(tok))
        if k not in slugs:
            raise ValueError(f"{fmeta['field']} multiple_enum token {tok!r} invalid; allowed: {sorted(slugs.keys())}")
        mask |= slugs[k]
    return mask


class DbChangesCompiler:
    def __init__(
        self,
        schema: dict | None = None,
        index_path: Path | None = None,
        rng: random.Random | None = None,
        version: int = VERSION,
    ):
        self.schema = schema or db_schema.build()
        self.index_path = index_path
        self.rng = rng or random.Random()
        self.version = version
        # Batch registry: (index_entity_type, gender, lower_name) -> (dbid, uid).
        # Gender is part of the key so a men's club and its women's counterpart can share a bare name.
        self.batch_by_name: dict[tuple[str, int, str], tuple[int, int]] = {}
        self.batch_by_dbid: dict[tuple[str, int], int] = {}
        self.next_dbid_cursor: dict[str, int] = {}

    def _batch_key(self, index_type: str, name: str, gender: int | None) -> tuple[str, int, str]:
        g = int(gender or 0) if index_type in ("club", "comp") else 0
        return (index_type, g, str(name).strip().lower())

    def _next_id(self, index_type: str, explicit_dbid: int | None = None, explicit_rdui: int | None = None) -> tuple[int, int, int]:
        if explicit_dbid is not None:
            dbid = int(explicit_dbid)
        else:
            start_after = self.next_dbid_cursor.get(index_type)
            dbid = db_index.allocate_free_dbids(
                index_type, 1, start_after=start_after, index_path=self.index_path
            )[0]
            self.next_dbid_cursor[index_type] = dbid
        rdui = int(explicit_rdui) if explicit_rdui is not None else self.rng.randint(1, 2**31 - 1)
        uid = (rdui << 32) | dbid
        return dbid, rdui, uid

    def _resolve_entity(
        self,
        index_type: str,
        ref,
        nation_dbid: int | None = None,
        gender: int | None = 0,
    ) -> tuple[int, int]:
        """Resolve an entity reference to (dbid, uid), checking batch-created rows first."""
        if index_type == "continent":
            if isinstance(ref, int) or (isinstance(ref, str) and ref.strip().isdigit()):
                cid = int(str(ref).strip())
                return cid, (cid << 32) | cid
            cid = CONTINENT_IDS.get(str(ref).strip().lower())
            if cid is not None:
                return cid, (cid << 32) | cid
            raise ValueError(f"unknown continent reference: {ref!r}")
        if isinstance(ref, dict) and "dbid" in ref and "uid" in ref:
            return int(ref["dbid"]), int(ref["uid"])
        if isinstance(ref, int) or (isinstance(ref, str) and ref.strip().isdigit()):
            dbid = int(str(ref).strip())
            key = (index_type, dbid)
            if key in self.batch_by_dbid:
                return dbid, self.batch_by_dbid[key]
            hit = db_index.get_by_dbid(index_type, dbid, index_path=self.index_path)
            if hit:
                return hit["dbid"], hit["uid"]
            # Allow unresolved numeric ID only if it's clearly synthetic (>=2000000000)
            if dbid >= 2000000000:
                return dbid, (dbid << 32) | dbid
            raise ValueError(f"{index_type} DBID {dbid} not found in db_index")

        name = str(ref).strip()
        g = int(gender or 0) if index_type in ("club", "comp") else 0
        bkey = self._batch_key(index_type, name, g)
        if bkey in self.batch_by_name:
            return self.batch_by_name[bkey]

        hits = db_index.lookup(
            index_type,
            name,
            nation_dbid=nation_dbid,
            gender=g if index_type in ("club", "comp") else None,
            limit=5,
            index_path=self.index_path,
        )
        # Prefer exact match on name or short_name
        exact = [
            h
            for h in hits
            if h["name"].lower() == name.lower() or (h.get("short_name") or "").lower() == name.lower()
        ]
        pick = exact[0] if exact else (hits[0] if len(hits) == 1 else None)
        if not pick and nation_dbid is not None:
            # Relax the nation filter, never the gender of a club or competition.
            hits2 = db_index.lookup(
                index_type, name, gender=g if index_type in ("club", "comp") else None,
                limit=5, index_path=self.index_path,
            )
            exact2 = [
                h
                for h in hits2
                if h["name"].lower() == name.lower() or (h.get("short_name") or "").lower() == name.lower()
            ]
            if len(exact2) == 1:
                pick = exact2[0]
        if not pick:
            raise ValueError(
                f"could not uniquely resolve {index_type}={name!r} (nation={nation_dbid}): {len(hits)} candidates"
            )
        return int(pick["dbid"]), int(pick["uid"])

    def _resolve_field(self, schema_table: str, key: str) -> dict:
        fields = self.schema["tables"].get(schema_table)
        if not fields:
            raise ValueError(f"unknown schema table {schema_table!r}")
        if key in fields:
            return fields[key]
        alias_map = COMMON_ALIASES.get(schema_table, {})
        if key in alias_map and alias_map[key] in fields:
            return fields[alias_map[key]]
        # Match by slugified label
        kslug = _slug(key)
        for fmeta in fields.values():
            if _slug(fmeta.get("label", "")) == kslug:
                return fmeta
        raise ValueError(f"unknown field {key!r} on table {schema_table!r}")

    def _render_value_xml(
        self,
        fmeta: dict,
        val,
        nation_dbid: int | None = None,
        tag_name: str = "new_value",
        indent: str = "\t\t\t",
    ) -> str:
        if val is None or (isinstance(val, str) and val.strip().lower() in ("null", "<null>")):
            return f'{indent}<null id="{tag_name}"/>'

        ftype = fmeta.get("type")
        code = fmeta["field"]

        if ftype in ("string",):
            s = str(val)
            max_len = fmeta.get("max_length")
            if max_len is not None and len(s) > max_len:
                raise ValueError(f"{code} value {s!r} exceeds max_length {max_len}")
            return f'{indent}<string id="{tag_name}" value={quoteattr(s)}/>'

        if ftype == "boolean":
            b = _parse_bool(val)
            return f'{indent}<boolean id="{tag_name}" value="{b}"/>'

        if ftype in ("integer", "cash"):
            iv = int(float(val))
            lo = fmeta.get("min")
            hi = fmeta.get("max")
            if lo is not None and iv < lo:
                raise ValueError(f"{code} value {iv} < min {lo}")
            if hi is not None and iv > hi:
                raise ValueError(f"{code} value {iv} > max {hi}")
            return f'{indent}<integer id="{tag_name}" value="{iv}"/>'

        if ftype in ("float", "real"):
            fv = float(val)
            return f'{indent}<real id="{tag_name}" value="{fv:.6f}"/>'

        if ftype == "date":
            d, m, y = _parse_date(val)
            return f'{indent}<date id="{tag_name}" day="{d}" month="{m}" year="{y}" time="0"/>'

        if ftype == "multiple_enum":
            mask = _parse_multi_enum(fmeta, val)
            return f'{indent}<unsigned id="{tag_name}" value="{mask}"/>'

        if ftype == "enum":
            enums = fmeta.get("enum_values") or {}
            slugs = fmeta.get("enum_slugs") or {}
            if isinstance(val, int) or (isinstance(val, str) and val.strip().lstrip("-").isdigit()):
                iv = int(str(val).strip())
                if enums and str(iv) not in enums:
                    raise ValueError(f"{code} enum integer {iv} not in allowed {sorted(enums.keys())}")
                return f'{indent}<integer id="{tag_name}" value="{iv}"/>'
            sv = _slug(str(val))
            if sv not in slugs:
                raise ValueError(
                    f"{code} enum value {val!r} invalid; allowed: {sorted(slugs.keys())}"
                )
            return f'{indent}<integer id="{tag_name}" value="{slugs[sv]}"/>'

        if ftype == "colour":
            r, g, b, a = _parse_colour(val)
            return f'{indent}<colour id="{tag_name}" red="{r}" green="{g}" blue="{b}" alpha="{a}"/>'

        if ftype == "database_record_unique_id":
            target = fmeta.get("target_table")
            if target not in FK_TARGET:
                raise ValueError(f"{code}: unsupported FK target table {target!r}")
            idx_type, xml_tag = FK_TARGET[target]
            fk_dbid, fk_uid = self._resolve_entity(idx_type, val, nation_dbid=nation_dbid)
            return (
                f'{indent}<record id="{tag_name}">\n'
                f'{indent}\t<large id="{xml_tag}" value="{fk_uid}"/>\n'
                f'{indent}\t<integer id="DBID" value="{fk_dbid}"/>\n'
                f'{indent}</record>'
            )

        raise ValueError(f"unsupported field type {ftype!r} for {code}")

    def _render_olvl_field(self, col_meta: dict, val, nation_dbid: int | None) -> str:
        cfield = col_meta["field"]
        ctype = col_meta.get("type")
        if val is None:
            return f'\t\t\t\t\t<null id="{cfield}"/>'
        if ctype == "database_record_unique_id":
            target = col_meta.get("target_table")
            idx_type, xml_tag = FK_TARGET[target]
            _, fk_uid = self._resolve_entity(idx_type, val, nation_dbid=nation_dbid)
            return f'\t\t\t\t\t<record id="{cfield}">\n\t\t\t\t\t\t<large id="{xml_tag}" value="{fk_uid}"/>\n\t\t\t\t\t</record>'
        return self._render_value_xml(col_meta, val, nation_dbid=nation_dbid, tag_name=cfield, indent="\t\t\t\t\t")

    def _emit_list_records(
        self,
        table_type_id: int,
        uid: int,
        fmeta: dict,
        items: list[dict],
        nation_dbid: int | None = None,
    ) -> list[str]:
        """Emit Editor 27 list-add records: lsop=0 (append blank) then lsop=1 per field."""
        if isinstance(items, str):
            items = json.loads(items)
        if not isinstance(items, list):
            raise ValueError(f"list field {fmeta['field']} expects list of dicts, got {type(items).__name__}")
        col_defs = fmeta.get("list_fields") or {}
        if not col_defs:
            raise ValueError(f"list field {fmeta['field']} has no list_fields metadata in db_schema.json")
        prop = fmeta.get("property") or db_schema.pack_property(fmeta["field"])
        out: list[str] = []
        for item in items:
            if not isinstance(item, dict):
                raise ValueError(f"list item for {fmeta['field']} must be dict")
            # Step 1: lsop=0 appends a new blank row
            rid0 = self.rng.randint(1, 2**31 - 1)
            out.append(
                "\n".join(
                    [
                        "\t\t<record>",
                        f'\t\t\t<integer id="database_table_type" value="{table_type_id}"/>',
                        f'\t\t\t<large id="db_unique_id" value="{uid}"/>',
                        f'\t\t\t<unsigned id="property" value="{prop}"/>',
                        '\t\t\t<record id="new_value">',
                        '\t\t\t\t<integer id="lsop" value="0"/>',
                        "\t\t\t</record>",
                        f'\t\t\t<integer id="version" value="{self.version}"/>',
                        f'\t\t\t<integer id="db_random_id" value="{rid0}"/>',
                        "\t\t</record>",
                    ]
                )
            )
            # Step 2: lsop=1 sets each column while carrying running olvl state
            olvl_state: dict[str, object] = {}
            for ck, cval in item.items():
                if cval is None or (isinstance(cval, str) and cval.strip() == ""):
                    continue
                if ck in col_defs:
                    cmeta = col_defs[ck]
                else:
                    cslug = _slug(ck)
                    matches = [cm for cm in col_defs.values() if _slug(cm.get("label", "")) == cslug]
                    if not matches:
                        raise ValueError(f"unknown list column {ck!r} on {fmeta['field']}")
                    cmeta = matches[0]
                ccode = cmeta["field"]
                cprop = cmeta.get("property") or db_schema.pack_property(ccode)
                val_xml = self._render_value_xml(
                    cmeta, cval, nation_dbid=nation_dbid, tag_name="value", indent="\t\t\t\t"
                )
                olvl_lines = [
                    self._render_olvl_field(col_defs[k], v, nation_dbid)
                    for k, v in olvl_state.items()
                ]
                rid1 = self.rng.randint(1, 2**31 - 1)
                rec_lines = [
                    "\t\t<record>",
                    f'\t\t\t<integer id="database_table_type" value="{table_type_id}"/>',
                    f'\t\t\t<large id="db_unique_id" value="{uid}"/>',
                    f'\t\t\t<unsigned id="property" value="{prop}"/>',
                    '\t\t\t<record id="new_value">',
                    f'\t\t\t\t<unsigned id="id" value="{cprop}"/>',
                    val_xml,
                    '\t\t\t\t<integer id="lsop" value="1"/>',
                    '\t\t\t\t<record id="olvl">' if olvl_lines else '\t\t\t\t<record id="olvl"/>',
                ]
                if olvl_lines:
                    rec_lines.extend(olvl_lines)
                    rec_lines.append("\t\t\t\t</record>")
                rec_lines.extend(
                    [
                        "\t\t\t</record>",
                        f'\t\t\t<integer id="version" value="{self.version}"/>',
                        f'\t\t\t<integer id="db_random_id" value="{rid1}"/>',
                        "\t\t</record>",
                    ]
                )
                out.append("\n".join(rec_lines))
                olvl_state[ccode] = cval
        return out

    def _emit_addr_create(self, table_type_id: int, uid: int, dcty: int = 0) -> str:
        rid = self.rng.randint(1, 2**31 - 1)
        return "\n".join(
            [
                "\t\t<record>",
                f'\t\t\t<integer id="database_table_type" value="{ADDR_TABLE}"/>',
                '\t\t\t<large id="db_unique_id" value="4294967297"/>',
                f'\t\t\t<unsigned id="property" value="{ADDR_PROPERTY}"/>',
                '\t\t\t<record id="new_value">',
                f'\t\t\t\t<integer id="database_table_type" value="{table_type_id}"/>',
                f'\t\t\t\t<integer id="dcty" value="{dcty}"/>',
                f'\t\t\t\t<large id="db_unique_id" value="{uid}"/>',
                "\t\t\t</record>",
                f'\t\t\t<integer id="version" value="{self.version}"/>',
                f'\t\t\t<integer id="db_random_id" value="{rid}"/>',
                '\t\t\t<boolean id="is_client_field" value="true"/>',
                "\t\t</record>",
            ]
        )

    def _emit_field_change(
        self,
        table_type_id: int,
        uid: int,
        fmeta: dict,
        val,
        nation_dbid: int | None = None,
    ) -> str:
        if fmeta.get("is_read_only") and fmeta.get("field") not in {"Ncti"}:
            raise ValueError(f"field {fmeta['field']} ({fmeta.get('label')}) is read-only")
        prop = fmeta.get("property") or db_schema.pack_property(fmeta["field"])
        val_xml = self._render_value_xml(fmeta, val, nation_dbid=nation_dbid)
        rid = self.rng.randint(1, 2**31 - 1)
        lines = [
            "\t\t<record>",
            f'\t\t\t<integer id="database_table_type" value="{table_type_id}"/>',
            f'\t\t\t<large id="db_unique_id" value="{uid}"/>',
            f'\t\t\t<unsigned id="property" value="{prop}"/>',
            val_xml,
            f'\t\t\t<integer id="version" value="{self.version}"/>',
            f'\t\t\t<integer id="db_random_id" value="{rid}"/>',
        ]
        if fmeta.get("is_client_field"):
            lines.append('\t\t\t<boolean id="is_client_field" value="true"/>')
        if fmeta.get("is_language_field"):
            lines.append('\t\t\t<boolean id="is_language_field" value="true"/>')
        lines.append("\t\t</record>")
        return "\n".join(lines)

    def compile_entities(self, entities: list[dict]) -> tuple[list[str], dict[str, dict[str, tuple[int, int]]]]:
        """Compile a list of entity specs into db_changes <record> strings.

        Each item in `entities` has:
          - table: "city" | "stadium" | "comp" | "club" | "nation" | "local_region"
          - mode: "create" | "update" (default "update" if dbid/match exists unless mode="create")
          - match / dbid / name: target identification for update, or name for batch lookup
          - nation: optional nation DBID or name to scope lookups
          - attrs: dict of field_code_or_alias -> value
        """
        records: list[str] = []
        created_or_updated: dict[str, dict[str, tuple[int, int]]] = {}

        for item in entities:
            raw_table = str(item.get("table") or item.get("type") or "").strip().lower()
            if raw_table not in ENTITY_TO_SCHEMA:
                raise ValueError(f"unsupported table {raw_table!r}")
            schema_table = ENTITY_TO_SCHEMA[raw_table]
            index_type = ENTITY_TO_INDEX[raw_table]
            ttype_id = ENTITY_TYPE_ID[raw_table]

            raw_attrs = item.get("attrs") or item.get("columns") or {}
            nation_dbid = None
            if item.get("nation") is not None:
                nation_dbid, _ = self._resolve_entity("nation", item["nation"])
            elif raw_attrs.get("nation") is not None:
                nation_dbid, _ = self._resolve_entity("nation", raw_attrs["nation"])

            mode = str(item.get("mode") or item.get("action") or "update").lower()
            attrs: dict = dict(raw_attrs)
            # Allow flat entity dicts too (keys outside reserved metadata)
            reserved = {"table", "type", "mode", "action", "match", "dbid", "uid", "rdui",
                        "dcty", "nation", "gender", "attrs", "columns"}
            for k, v in item.items():
                if k not in reserved and k not in attrs:
                    attrs[k] = v
            gender = int(item.get("gender") or 0)
            # Women's creates and updates must write PLgn=1. Gender 0 stays the table default
            # so men's rows do not gain a redundant gender write.
            if gender == 1 and "gender" not in attrs and "PLgn" not in attrs:
                attrs["gender"] = 1

            if mode == "create" and schema_table in ("nati", "natc"):
                slots = ", ".join(str(k) for k in db_index.CLEAN_EXTINCT_NATION_SLOTS)
                raise ValueError(
                    "FM27 Editor (editor.fmf) sets allow_add=false on nation (nati) and "
                    "national_team_container (natc); new nation / national-team rows cannot be "
                    f"minted via ADDR db_changes — reuse a clean extinct nation slot instead "
                    f"({slots})"
                )

            if mode == "create":
                dbid, _rdui, uid = self._next_id(
                    index_type,
                    explicit_dbid=item.get("dbid"),
                    explicit_rdui=item.get("rdui"),
                )
                records.append(self._emit_addr_create(ttype_id, uid, dcty=int(item.get("dcty", 0))))
                label = attrs.get("name") or attrs.get("Cnam") or attrs.get("Snam") or attrs.get("cnam") or item.get("match")
                if label:
                    self.batch_by_name[self._batch_key(index_type, str(label), gender)] = (dbid, uid)
                self.batch_by_dbid[(index_type, dbid)] = uid
            elif mode == "update":
                if item.get("uid") is not None and item.get("dbid") is not None:
                    dbid, uid = int(item["dbid"]), int(item["uid"])
                else:
                    target = item.get("dbid") or item.get("match") or attrs.get("name") or attrs.get("Cnam")
                    if target is None:
                        raise ValueError("update mode requires dbid, match, or name")
                    dbid, uid = self._resolve_entity(
                        index_type,
                        target,
                        nation_dbid=nation_dbid,
                        gender=gender,
                    )
                label = item.get("match") or attrs.get("name") or str(dbid)
                # A renamed record is still found by its new name later in this file.
                if label and not str(label).strip().isdigit():
                    self.batch_by_name.setdefault(self._batch_key(index_type, str(label), gender), (dbid, uid))
            else:
                raise ValueError(f"invalid mode {mode!r}; expected 'create' or 'update'")

            bucket = created_or_updated.setdefault(index_type, {})
            store_key = str(label)
            if store_key in bucket and bucket[store_key][0] != dbid:
                store_key = f"{label} [{gender}]"
            bucket[store_key] = (dbid, uid)

            for key, val in attrs.items():
                if val is None or (isinstance(val, str) and val.strip() == ""):
                    continue
                fmeta = self._resolve_field(schema_table, key)
                if fmeta.get("type") == "list":
                    records.extend(
                        self._emit_list_records(ttype_id, uid, fmeta, val, nation_dbid=nation_dbid)
                    )
                else:
                    records.append(
                        self._emit_field_change(ttype_id, uid, fmeta, val, nation_dbid=nation_dbid)
                    )

        return records, created_or_updated

    def compile_xml(self, entities: list[dict]) -> tuple[str, dict[str, dict[str, tuple[int, int]]]]:
        recs, mapping = self.compile_entities(entities)
        inner = "\n".join(recs)
        xml = f'\t<list id="db_changes">\n{inner}\n\t</list>\n' if recs else '\t<list id="db_changes"/>\n'
        return xml, mapping


def load_csv_entities(table: str, csv_path: Path, mode: str = "create", nation: str | int | None = None) -> list[dict]:
    entities: list[dict] = []
    with open(csv_path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            row_mode = (row.get("mode") or "").strip().lower()
            if not row_mode:
                row_mode = "update" if (row.get("dbid") or "").strip() else mode
            ent: dict = {"table": table, "mode": row_mode}
            if (row.get("dbid") or "").strip():
                ent["dbid"] = int(row["dbid"].strip())
            if (row.get("match") or "").strip():
                ent["match"] = row["match"].strip()
            if (row.get("gender") or "").strip():
                ent["gender"] = int(row["gender"].strip())
            if nation is not None:
                ent["nation"] = nation
            skip = {"mode", "dbid", "match", "gender"}
            attrs = {k: v for k, v in row.items() if k not in skip and v is not None and v.strip() != ""}
            ent["attrs"] = attrs
            entities.append(ent)
    return entities


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_comp = sub.add_parser("compile", help="Compile JSON spec -> <list id='db_changes'> XML")
    p_comp.add_argument("spec", type=Path)
    p_comp.add_argument("-o", "--output", type=Path, required=True)
    p_comp.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    spec = json.loads(args.spec.read_text(encoding="utf-8"))
    items = spec["entities"] if isinstance(spec, dict) else spec
    compiler = DbChangesCompiler(rng=random.Random(args.seed))
    xml, mapping = compiler.compile_xml(items)
    args.output.write_text(xml, encoding="utf-8")
    total_ents = sum(len(v) for v in mapping.values())
    print(f"wrote {args.output}: {total_ents} entities, {xml.count('<record>') - sum(1 for i in items if i.get('mode') == 'create')} changes")
