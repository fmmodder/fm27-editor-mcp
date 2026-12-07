#!/usr/bin/env python3
"""Focused offline tests for tools/pack_preflight.py.

Fixtures are synthetic sqlite + fmf_codec FMFs only — never device home caches.
"""
from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
TOOLS = REPO / "tools"
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(REPO))

import fmf_codec  # noqa: E402
import pack_preflight as pp  # noqa: E402


def _cli(*args: str | Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", str(TOOLS / "pack_preflight.py"), *map(str, args)],
        capture_output=True,
        text=True,
        cwd=str(REPO),
    )


def _write_index(path: Path) -> None:
    conn = sqlite3.connect(str(path))
    conn.executescript(
        """
        CREATE TABLE entities (
            entity_type TEXT NOT NULL,
            table_type_id INTEGER NOT NULL,
            dbid INTEGER NOT NULL,
            rdui INTEGER NOT NULL,
            uid INTEGER NOT NULL,
            name TEXT NOT NULL,
            short_name TEXT,
            code TEXT,
            gender INTEGER DEFAULT 0,
            nation_dbid INTEGER,
            nation_name TEXT,
            city_dbid INTEGER,
            lat REAL,
            lon REAL,
            division_dbid INTEGER,
            last_division_dbid INTEGER,
            PRIMARY KEY (entity_type, dbid)
        );
        """
    )
    rows = [
        ("nation", 9, 129532, 129532, 129532, "New Caledonia", "New Caledonia", "NCL", 0, 129532, "New Caledonia", None, None, None, None, None),
        ("club", 3, 1001, 1001, 1001, "Club A", "A", None, 0, 129532, "New Caledonia", None, None, None, 8457145, None),
        ("club", 3, 1002, 1002, 1002, "Club B", "B", None, 0, 129532, "New Caledonia", None, None, None, 8457145, None),
        ("club", 3, 1003, 1003, 1003, "Club C", "C", None, 0, 129532, "New Caledonia", None, None, None, 2000590541, None),
        ("city", 2, 2001, 2001, 2001, "City A", "City A", None, 0, 129532, "New Caledonia", None, None, None, None, None),
        ("stadium", 21, 3001, 3001, 3001, "Stad A", "Stad A", None, 0, 129532, "New Caledonia", 2001, None, None, None, None),
        ("comp", 25, 8457145, 8457145, 8457145, "Super Ligue", "SL", None, 0, 129532, "New Caledonia", None, None, None, None, None),
        ("comp", 25, 2000590541, 1373158607, (1373158607 << 32) | 2000590541, "Ligue 2", "L2", None, 0, 129532, "New Caledonia", None, None, None, None, None),
        ("nation", 9, 765, 765, 765, "England", "England", "ENG", 0, 765, "England", None, None, None, None, None),
        ("club", 3, 602, 602, 602, "Arsenal", "Arsenal", None, 0, 765, "England", None, None, None, 11, None),
    ]
    conn.executemany(
        "INSERT INTO entities VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        rows,
    )
    conn.commit()
    conn.close()


def _addr_xml(table: int, uid: int) -> str:
    return f"""\t\t<record>
\t\t\t<integer id="database_table_type" value="55"/>
\t\t\t<large id="db_unique_id" value="4294967297"/>
\t\t\t<unsigned id="property" value="{pp.ADDR_PROPERTY}"/>
\t\t\t<record id="new_value">
\t\t\t\t<integer id="database_table_type" value="{table}"/>
\t\t\t\t<integer id="dcty" value="0"/>
\t\t\t\t<large id="db_unique_id" value="{uid}"/>
\t\t\t</record>
\t\t</record>"""


def _scalar_xml(table: int, uid: int, prop: int, value: str, kind: str = "string") -> str:
    if kind == "string":
        nv = f'<string id="new_value" value="{value}"/>'
    elif kind == "integer":
        nv = f'<integer id="new_value" value="{value}"/>'
    else:
        raise ValueError(kind)
    return f"""\t\t<record>
\t\t\t<integer id="database_table_type" value="{table}"/>
\t\t\t<large id="db_unique_id" value="{uid}"/>
\t\t\t<unsigned id="property" value="{prop}"/>
\t\t\t{nv}
\t\t</record>"""


def _list_row_xml(table: int, uid: int, prop: int) -> str:
    return f"""\t\t<record>
\t\t\t<integer id="database_table_type" value="{table}"/>
\t\t\t<large id="db_unique_id" value="{uid}"/>
\t\t\t<unsigned id="property" value="{prop}"/>
\t\t\t<record id="new_value">
\t\t\t\t<unsigned id="id" value="1668246883"/>
\t\t\t\t<string id="new" value="row-a"/>
\t\t\t\t<integer id="lsop" value="1"/>
\t\t\t\t<record id="olvl"/>
\t\t\t</record>
\t\t</record>"""


def _nation_file_xml(nation: int, gender: str = "male", branch: int = 0) -> str:
    return f"""\t\t<record>
\t\t\t<string id="file_type" value="nation"/>
\t\t\t<large id="nation" value="{nation}"/>
\t\t\t<integer id="branch" value="{branch}"/>
\t\t\t<string id="PLgn" value="{gender}"/>
\t\t\t</record>"""


def _comp_file_xml(comp_dbid: int, gender: str = "male", branch: int = 0) -> str:
    return f"""\t\t<record>
\t\t\t<string id="file_type" value="comp"/>
\t\t\t<record id="competition">
\t\t\t\t<integer id="DBID" value="{comp_dbid}"/>
\t\t\t</record>
\t\t\t<integer id="branch" value="{branch}"/>
\t\t\t<string id="PLgn" value="{gender}"/>
\t\t\t</record>"""


def _pack_xml(path: Path, *, changes: list[str], files: list[str]) -> Path:
    body = (
        "<record>\n"
        '\t<list id="files">\n'
        + "\n".join(files)
        + "\n\t</list>\n"
        '\t<list id="db_changes">\n'
        + "\n".join(changes)
        + "\n\t</list>\n"
        "</record>\n"
    )
    path.write_text(body, encoding="utf-8")
    return path


def _uid(dbid: int, rdui: int) -> int:
    return (rdui << 32) | dbid


def _build_fmf(
    path: Path,
    *,
    addrs: list[tuple[int, int, int]],
    scalars: list[tuple[int, int, int, str, str]],
    nation_scopes: list[tuple[int, int, int]] | None = None,
    comp_scopes: list[tuple[int, int, int]] | None = None,
    header_rlgr: int | None = None,
) -> Path:
    """addrs: (table, dbid, rdui); scalars: (table, dbid, rdui, prop, value)."""
    changes: list[fmf_codec.TlvRecord] = []
    for table, dbid, rdui in addrs:
        changes.append(
            fmf_codec.TlvRecord(
                [
                    fmf_codec.TlvField("dtty", fmf_codec.WT_INT8, 55),
                    fmf_codec.TlvField("duni", fmf_codec.WT_PAIR32, (1, 1)),
                    fmf_codec.TlvField("prty", fmf_codec.WT_FLAGS, "ADDR"),
                    fmf_codec.TlvField(
                        "nwvl",
                        fmf_codec.WT_RECORD,
                        fmf_codec.TlvRecord(
                            [
                                fmf_codec.TlvField("dtty", fmf_codec.WT_INT8, table),
                                fmf_codec.TlvField("dcty", fmf_codec.WT_INT8, 0),
                                fmf_codec.TlvField("duni", fmf_codec.WT_PAIR32, (dbid, rdui)),
                            ]
                        ),
                    ),
                ]
            )
        )
    for table, dbid, rdui, prop, value in scalars:
        changes.append(
            fmf_codec.TlvRecord(
                [
                    fmf_codec.TlvField("dtty", fmf_codec.WT_INT8, table),
                    fmf_codec.TlvField("duni", fmf_codec.WT_PAIR32, (dbid, rdui)),
                    fmf_codec.TlvField("prty", fmf_codec.WT_FLAGS, prop),
                    fmf_codec.TlvField("nwvl", fmf_codec.WT_STRING, value),
                ]
            )
        )

    file_recs: list[fmf_codec.TlvValue] = []
    for nation, gender_i, branch in nation_scopes or []:
        file_recs.append(
            fmf_codec.TlvValue(
                fmf_codec.WT_RECORD,
                fmf_codec.TlvRecord(
                    [
                        fmf_codec.TlvField("ftye", fmf_codec.WT_INT8, pp.FTYE_NATION),
                        fmf_codec.TlvField("nati", fmf_codec.WT_INT32, nation),
                        fmf_codec.TlvField("Bran", fmf_codec.WT_INT8, branch),
                        fmf_codec.TlvField("PLgn", fmf_codec.WT_INT8, gender_i),
                    ]
                ),
            )
        )
    for comp, gender_i, branch in comp_scopes or []:
        file_recs.append(
            fmf_codec.TlvValue(
                fmf_codec.WT_RECORD,
                fmf_codec.TlvRecord(
                    [
                        fmf_codec.TlvField("ftye", fmf_codec.WT_INT8, pp.FTYE_COMP),
                        fmf_codec.TlvField(
                            "comp",
                            fmf_codec.WT_RECORD,
                            fmf_codec.TlvRecord(
                                [fmf_codec.TlvField("DBID", fmf_codec.WT_INT32, comp)]
                            ),
                        ),
                        fmf_codec.TlvField("Bran", fmf_codec.WT_INT8, branch),
                        fmf_codec.TlvField("PLgn", fmf_codec.WT_INT8, gender_i),
                    ]
                ),
            )
        )

    header_fields: list[fmf_codec.TlvField] = [
        fmf_codec.TlvField("dchc", fmf_codec.WT_UINT64, len(changes)),
        fmf_codec.TlvField("desc", fmf_codec.WT_STRING, path.stem),
        fmf_codec.TlvField("vers", fmf_codec.WT_INT16, 3756),
    ]
    if header_rlgr is not None:
        header_fields.append(
            fmf_codec.TlvField(
                "rlgr",
                fmf_codec.WT_RECORD,
                fmf_codec.TlvRecord(
                    [fmf_codec.TlvField("nati", fmf_codec.WT_INT32, header_rlgr)]
                ),
            )
        )
    doc = fmf_codec.CbdDocument(
        header=fmf_codec.TlvRecord(header_fields),
        meta=fmf_codec.TlvRecord(
            [
                fmf_codec.TlvField("svvs", fmf_codec.WT_STRING, "2700"),
                fmf_codec.TlvField("desc", fmf_codec.WT_STRING, path.stem),
                fmf_codec.TlvField("fles", fmf_codec.WT_LIST, file_recs),
            ]
        ),
        db_changes=changes,
    )
    dbc = fmf_codec.serialize_cbd(doc)
    aom = fmf_codec.DetailsAom(
        version=4,
        handler="LEAGUE_DATA_UPDATE_TYPE_HANDLER",
        title=path.stem,
        description="",
        author="test",
        steam_id=None,
    ).serialize()
    dbc_meta = fmf_codec.TocFile(path.stem, ".dbc", 0, 0, len(dbc))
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
            (f"{path.stem}.dbc", dbc_meta, dbc),
            ("_data/details.aom", aom_meta, aom),
        ],
    )
    path.write_bytes(fmf_codec.write_fmf(arch))
    return path


class CountryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.index = self.dir / "db_index.sqlite"
        _write_index(self.index)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_identity_by_code_and_counts(self) -> None:
        report = pp.country_report(self.index, "NCL")
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["country"]["dbid"], 129532)
        self.assertEqual(report["counts"], {"club": 3, "city": 1, "stadium": 1, "comp": 2})
        self.assertEqual(report["national_linkage"]["national_team"], "unknown")
        self.assertEqual(report["national_linkage"]["continental"], "unknown")
        self.assertEqual(report["checked"], list(pp.COUNTRY_CHECKED))
        by_div = {m["division_dbid"]: m["club_count"] for m in report["division_membership"]}
        self.assertEqual(by_div[8457145], 2)
        self.assertEqual(by_div[2000590541], 1)

    def test_identity_by_dbid_cli(self) -> None:
        proc = _cli("country", "--index", self.index, "129532")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data["country"]["code"], "NCL")

    def test_missing_country(self) -> None:
        proc = _cli("country", "--index", self.index, "Atlantis")
        self.assertEqual(proc.returncode, 1)
        data = json.loads(proc.stdout)
        self.assertFalse(data["ok"])

    def test_index_opened_read_only(self) -> None:
        before = self.index.read_bytes()
        pp.country_report(self.index, "New Caledonia")
        self.assertEqual(self.index.read_bytes(), before)

    def test_engine_blocked_crimea_inventory_ok(self) -> None:
        conn = sqlite3.connect(str(self.index))
        conn.execute(
            "INSERT INTO entities VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                "nation",
                9,
                215446,
                215446,
                215446,
                "Crimea",
                "Crimea",
                "CRI",
                0,
                215446,
                "Crimea",
                None,
                None,
                None,
                None,
                None,
            ),
        )
        conn.commit()
        conn.close()
        report = pp.country_report(self.index, "215446")
        self.assertTrue(report["ok"], report)
        self.assertTrue(report["engine_blocked"]["blocked"])
        self.assertIn("Crimea", report["engine_blocked"]["reason"])
        self.assertIn(52024163, report["engine_blocked"]["suggested_extinct_slots"])


class PacksTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_fmf_pair_addr_full_and_table_dbid(self) -> None:
        # Same full UID collision.
        a = _build_fmf(
            self.dir / "a.fmf",
            addrs=[(25, 2000590541, 1373158607)],
            scalars=[],
            nation_scopes=[(129532, 0, 0)],
        )
        b = _build_fmf(
            self.dir / "b.fmf",
            addrs=[(25, 2000590541, 1373158607)],
            scalars=[],
            nation_scopes=[(765, 0, 0)],
        )
        # Same table+dbid, different rdui.
        c = _build_fmf(
            self.dir / "c.fmf",
            addrs=[(25, 2000590541, 99)],
            scalars=[],
            nation_scopes=[(1, 0, 0)],
        )
        full = pp.packs_report([a, b])
        self.assertFalse(full["ok"])
        self.assertEqual(len(full["addr_full_uid_collisions"]), 1)
        self.assertEqual(full["addr_full_uid_collisions"][0]["dbid"], 2000590541)
        self.assertEqual(full["checked"], list(pp.PACKS_CHECKED))

        table = pp.packs_report([a, c])
        self.assertFalse(table["ok"])
        self.assertEqual(len(table["addr_full_uid_collisions"]), 0)
        self.assertEqual(len(table["addr_table_dbid_collisions"]), 1)
        self.assertEqual(table["addr_table_dbid_collisions"][0]["table"], 25)

    def test_scalar_conflict_and_list_rows_ignored(self) -> None:
        prop_cnam = __import__("struct").unpack(">I", b"cnam")[0]
        prop_list = __import__("struct").unpack(">I", b"Nnfr")[0]
        uid = _uid(8457145, 8457145)
        left = _pack_xml(
            self.dir / "left.xml",
            changes=[
                _scalar_xml(25, uid, prop_cnam, "Name A"),
                _list_row_xml(9, _uid(129532, 129532), prop_list),
            ],
            files=[_nation_file_xml(129532)],
        )
        right = _pack_xml(
            self.dir / "right.xml",
            changes=[
                _scalar_xml(25, uid, prop_cnam, "Name B"),
                _list_row_xml(9, _uid(129532, 129532), prop_list),
            ],
            files=[_nation_file_xml(129532, gender="female")],
        )
        # Same list-row property on both packs must not create a scalar conflict;
        # only the cnam scalar differs. Nation scopes differ by gender → no dup.
        report = pp.packs_report([left, right])
        self.assertFalse(report["ok"])
        self.assertEqual(len(report["scalar_conflicts"]), 1)
        self.assertEqual(report["scalar_conflicts"][0]["property"], "cnam")
        self.assertEqual(report["scalar_conflicts"][0]["values"], ["Name A", "Name B"])
        self.assertEqual(report["duplicate_domestic_rule_scopes"], [])

    def test_duplicate_domestic_rule_scope_fmf_xml(self) -> None:
        fmf = _build_fmf(
            self.dir / "rules.fmf",
            addrs=[],
            scalars=[],
            nation_scopes=[(129532, 0, 0)],
            comp_scopes=[(8457145, 0, 0)],
        )
        xml = _pack_xml(
            self.dir / "rules.xml",
            changes=[],
            files=[_nation_file_xml(129532), _comp_file_xml(8457145)],
        )
        report = pp.packs_report([fmf, xml])
        self.assertFalse(report["ok"])
        kinds = {d["scope"]["kind"] for d in report["duplicate_domestic_rule_scopes"]}
        self.assertEqual(kinds, {"nation", "comp"})

    def test_identical_scalars_across_formats_ok(self) -> None:
        prop = __import__("struct").unpack(">I", b"cnam")[0]
        uid = _uid(8457145, 8457145)
        xml = _pack_xml(
            self.dir / "same.xml",
            changes=[_scalar_xml(25, uid, prop, "Shared")],
            files=[_nation_file_xml(42)],
        )
        fmf = _build_fmf(
            self.dir / "same.fmf",
            addrs=[],
            scalars=[(25, 8457145, 8457145, "cnam", "Shared")],
            nation_scopes=[(99, 0, 0)],
        )
        report = pp.packs_report([xml, fmf])
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["scalar_conflicts"], [])

    def test_cli_packs_nonzero_on_conflict(self) -> None:
        a = _build_fmf(
            self.dir / "p1.fmf",
            addrs=[(3, 2000000001, 1)],
            scalars=[],
            nation_scopes=[(1, 0, 0)],
        )
        b = _build_fmf(
            self.dir / "p2.fmf",
            addrs=[(3, 2000000001, 1)],
            scalars=[],
            nation_scopes=[(2, 0, 0)],
        )
        proc = _cli("packs", a, b)
        self.assertEqual(proc.returncode, 1, proc.stdout)
        data = json.loads(proc.stdout)
        self.assertGreaterEqual(len(data["addr_full_uid_collisions"]), 1)

    def test_invalid_file_reported(self) -> None:
        bad = self.dir / "bad.fmf"
        bad.write_bytes(b"not-an-fmf")
        report = pp.packs_report([bad])
        self.assertFalse(report["ok"])
        self.assertTrue(report["errors"])

    def test_header_rlgr_collision(self) -> None:
        a = _build_fmf(
            self.dir / "a.fmf",
            addrs=[],
            scalars=[],
            nation_scopes=[(100, 0, 0)],
            header_rlgr=574,
        )
        b = _build_fmf(
            self.dir / "b.fmf",
            addrs=[],
            scalars=[],
            nation_scopes=[(101, 0, 0)],
            header_rlgr=574,
        )
        report = pp.packs_report([a, b])
        self.assertFalse(report["ok"])
        self.assertEqual(len(report["header_rlgr_collisions"]), 1)
        self.assertEqual(report["header_rlgr_collisions"][0]["header_rlgr"], 574)

    def test_comp_override_collision(self) -> None:
        a = _build_fmf(
            self.dir / "ca.fmf",
            addrs=[],
            scalars=[],
            nation_scopes=[(1, 0, 0)],
            comp_scopes=[(100109, 0, 0)],
        )
        b = _build_fmf(
            self.dir / "cb.fmf",
            addrs=[],
            scalars=[],
            nation_scopes=[(2, 0, 0)],
            comp_scopes=[(100109, 0, 0)],
        )
        report = pp.packs_report([a, b])
        self.assertFalse(report["ok"])
        self.assertEqual(len(report["comp_override_collisions"]), 1)
        self.assertEqual(report["comp_override_collisions"][0]["competition_dbid"], 100109)


if __name__ == "__main__":
    unittest.main()
