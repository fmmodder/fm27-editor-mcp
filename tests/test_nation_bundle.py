"""Offline tests for exact domestic-pack composition and UEFA entry candidates."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import fmf_codec as fc  # noqa: E402
import nation_bundle as nb  # noqa: E402


def comp_ref(dbid: int, rdui: int | None = None) -> fc.TlvRecord:
    pair = (dbid, dbid if rdui is None else rdui)
    return fc.TlvRecord([
        fc.TlvField("id  ", fc.WT_FLAGS, "comp"),
        fc.TlvField("comp", fc.WT_PAIR32, pair),
        fc.TlvField("DBID", fc.WT_INT32, dbid),
    ])


def stage() -> fc.TlvValue:
    return fc.TlvValue(fc.WT_RECORD, fc.TlvRecord([
        fc.TlvField("indx", fc.WT_INT8, 0),
        fc.TlvField("ftac", fc.WT_LIST, []),
    ]))


def make_doc(
    nation: int,
    top: int,
    cup: int,
    *,
    top_rdui: int | None = None,
    cup_rdui: int | None = None,
    db_changes: list[fc.TlvRecord] | None = None,
) -> fc.CbdDocument:
    nati_type = fc.WT_INT16 if -32768 <= nation <= 32767 else fc.WT_INT32
    nation_file = fc.TlvValue(fc.WT_RECORD, fc.TlvRecord([
        fc.TlvField("ftye", fc.WT_INT8, 4),
        fc.TlvField("nati", fc.WT_INT32, nation),
        fc.TlvField("dvlv", fc.WT_LIST, [fc.TlvValue(fc.WT_RECORD, fc.TlvRecord([
            fc.TlvField("comp", fc.WT_RECORD, comp_ref(top, top_rdui)),
        ]))]),
    ]))
    league = fc.TlvValue(fc.WT_RECORD, fc.TlvRecord([
        fc.TlvField("type", fc.WT_INT8, 1),
        fc.TlvField("ftye", fc.WT_INT8, 1),
        fc.TlvField("comp", fc.WT_RECORD, comp_ref(top, top_rdui)),
        fc.TlvField("stgs", fc.WT_LIST, [stage()]),
    ]))
    cup_file = fc.TlvValue(fc.WT_RECORD, fc.TlvRecord([
        fc.TlvField("type", fc.WT_INT8, 4),
        fc.TlvField("ftye", fc.WT_INT8, 1),
        fc.TlvField("comp", fc.WT_RECORD, comp_ref(cup, cup_rdui)),
        fc.TlvField("stgs", fc.WT_LIST, [stage()]),
    ]))
    return fc.CbdDocument(
        fc.TlvRecord([
            fc.TlvField("dchc", fc.WT_UINT64, 0),
            fc.TlvField("rlgr", fc.WT_RECORD, fc.TlvRecord([
                fc.TlvField("nati", nati_type, nation),
            ])),
            fc.TlvField("PLgn", fc.WT_INT8, 0),
            fc.TlvField("desc", fc.WT_STRING, str(nation)),
            fc.TlvField("auth", fc.WT_STRING, "test"),
            fc.TlvField("verf", fc.WT_LIST, [fc.TlvValue(fc.WT_STRING, "27.0.0")]),
        ]),
        fc.TlvRecord([
            fc.TlvField("orvs", fc.WT_STRING, "2700"),
            fc.TlvField("svvs", fc.WT_STRING, "2700"),
            fc.TlvField("fles", fc.WT_LIST, [nation_file, league, cup_file]),
        ]),
        list(db_changes or []),
    )


def euro_control() -> fc.TlvRecord:
    rows = []
    for index in range(53):
        rows.append(fc.TlvValue(fc.WT_RECORD, fc.TlvRecord([
            fc.TlvField("info", fc.WT_INT8, 9),
            fc.TlvField("year", fc.WT_INT16, 2022),
            fc.TlvField("Ttea", fc.WT_RECORD, fc.TlvRecord([
                fc.TlvField("id  ", fc.WT_FLAGS, "Ttea"),
                fc.TlvField("Ttea", fc.WT_INT16, 1000 + index),
            ])),
        ])))
    return fc.TlvRecord([
        fc.TlvField("comp", fc.WT_INT32, nb.EURO_QUALIFIERS),
        fc.TlvField("crgt", fc.WT_LIST, rows),
        fc.TlvField("stgs", fc.WT_LIST, [fc.TlvValue(fc.WT_RECORD, fc.TlvRecord([
            fc.TlvField("mxtm", fc.WT_INT8, 55),
        ]))]),
    ])


def write_pack(path: Path, doc: fc.CbdDocument) -> None:
    dbc = fc.serialize_cbd(doc)
    aom = fc.DetailsAom(4, "fm-editor-data", path.stem, "test", "test").serialize()
    archive = fc.FmfArchive(
        fc.AFE_MAGIC, 8, 0, path.stem,
        [
            (f"{path.stem}.dbc", fc.TocFile(path.stem, ".dbc", 0, len(dbc), len(dbc)), dbc),
            ("_data/details.aom", fc.TocFile("details", ".aom", 0, len(aom), len(aom)), aom),
        ],
        fc.TocDir(path.stem),
    )
    path.write_bytes(fc.write_fmf(archive))


def inter_rules_stock() -> fc.TlvRecord:
    return fc.TlvRecord([
        fc.TlvField("ftye", fc.WT_INT8, 17),
        fc.TlvField("PLgn", fc.WT_INT8, 0),
    ])


def nations_league_stock() -> fc.TlvRecord:
    crgt = [
        fc.TlvValue(fc.WT_RECORD, fc.TlvRecord([
            fc.TlvField("info", fc.WT_INT8, 1),
            fc.TlvField("Ttea", fc.WT_RECORD, fc.TlvRecord([
                fc.TlvField("id  ", fc.WT_FLAGS, "Ttea"),
                fc.TlvField("Ttea", fc.WT_INT16, 1000 + index),
            ])),
        ]))
        for index in range(53)
    ]
    crgt.append(fc.TlvValue(fc.WT_RECORD, fc.TlvRecord([
        fc.TlvField("info", fc.WT_INT8, 93),
        fc.TlvField("Ttea", fc.WT_RECORD, fc.TlvRecord([
            fc.TlvField("id  ", fc.WT_FLAGS, "Ttea"),
            fc.TlvField("Ttea", fc.WT_INT16, 1993),
        ])),
    ])))
    league_d = fc.TlvRecord([
        fc.TlvField("ntms", fc.WT_INT8, 6),
        fc.TlvField("ngrt", fc.WT_INT8, 0),
        fc.TlvField("rank", fc.WT_LIST, []),
        fc.TlvField("rkli", fc.WT_LIST, []),
        fc.TlvField("gptm", fc.WT_LIST, []),
    ])
    return fc.TlvRecord([
        fc.TlvField("ntms", fc.WT_INT8, 54),
        fc.TlvField("rkli", fc.WT_LIST, [fc.TlvValue(fc.WT_RECORD, fc.TlvRecord([
            fc.TlvField("ntms", fc.WT_INT8, 54),
        ]))]),
        fc.TlvField("crgt", fc.WT_LIST, crgt),
        fc.TlvField("stgs", fc.WT_LIST, [
            fc.TlvValue(fc.WT_RECORD, fc.TlvRecord([])),
            fc.TlvValue(fc.WT_RECORD, fc.TlvRecord([])),
            fc.TlvValue(fc.WT_RECORD, fc.TlvRecord([])),
            fc.TlvValue(fc.WT_RECORD, league_d),
        ]),
    ])


def ucl_round(nmxt: int, ntms: int, nmmt: int) -> fc.TlvValue:
    return fc.TlvValue(fc.WT_RECORD, fc.TlvRecord([
        fc.TlvField("nmxt", fc.WT_INT8, nmxt),
        fc.TlvField("ntms", fc.WT_INT8, ntms),
        fc.TlvField("nmmt", fc.WT_INT8, nmmt),
    ]))


def ucl_stock() -> fc.TlvRecord:
    stage0 = fc.TlvRecord([
        fc.TlvField("mxtm", fc.WT_INT8, 44),
        fc.TlvField("tems", fc.WT_LIST, []),
        fc.TlvField("rnds", fc.WT_LIST, [ucl_round(0, 0, 0), ucl_round(0, 0, 0), ucl_round(0, 0, 0)]),
        fc.TlvField("ByTm", fc.WT_LIST, [
            fc.TlvValue(fc.WT_RECORD, fc.TlvRecord([fc.TlvField("seed", fc.WT_INT8, 0)])),
            fc.TlvValue(fc.WT_RECORD, fc.TlvRecord([fc.TlvField("seed", fc.WT_INT8, 0)])),
        ]),
    ])
    return fc.TlvRecord([
        fc.TlvField("tems", fc.WT_LIST, []),
        fc.TlvField("stgs", fc.WT_LIST, [fc.TlvValue(fc.WT_RECORD, stage0)]),
        fc.TlvField("hlps", fc.WT_LIST, [fc.TlvValue(fc.WT_RECORD, fc.TlvRecord([
            fc.TlvField("nmxs", fc.WT_LIST, [
                fc.TlvValue(fc.WT_RECORD, fc.TlvRecord([fc.TlvField("nqut", fc.WT_INT8, 29)])),
            ]),
        ]))]),
    ])


def uecl_stock() -> fc.TlvRecord:
    stage0 = fc.TlvRecord([
        fc.TlvField("rnds", fc.WT_LIST, [ucl_round(0, 0, 0), ucl_round(0, 0, 0)]),
    ])
    return fc.TlvRecord([
        fc.TlvField("tems", fc.WT_LIST, []),
        fc.TlvField("stgs", fc.WT_LIST, [fc.TlvValue(fc.WT_RECORD, stage0)]),
        fc.TlvField("hlps", fc.WT_LIST, [fc.TlvValue(fc.WT_RECORD, fc.TlvRecord([
            fc.TlvField("nmxs", fc.WT_LIST, [
                fc.TlvValue(fc.WT_RECORD, fc.TlvRecord([fc.TlvField("nqut", fc.WT_INT8, 0)])),
                fc.TlvValue(fc.WT_RECORD, fc.TlvRecord([fc.TlvField("nqut", fc.WT_INT8, 0)])),
                fc.TlvValue(fc.WT_RECORD, fc.TlvRecord([fc.TlvField("nqut", fc.WT_INT8, 0)])),
                fc.TlvValue(fc.WT_RECORD, fc.TlvRecord([fc.TlvField("nqut", fc.WT_INT8, 52)])),
            ]),
        ]))]),
    ])


def wc_europe_stock() -> fc.TlvRecord:
    return fc.TlvRecord([
        fc.TlvField("comp", fc.WT_INT32, 100105),
        fc.TlvField("stgs", fc.WT_LIST, [fc.TlvValue(fc.WT_RECORD, fc.TlvRecord([
            fc.TlvField("ngps", fc.WT_INT8, 12),
            fc.TlvField("mntm", fc.WT_INT8, 52),
            fc.TlvField("mxtm", fc.WT_INT8, 56),
        ]))]),
    ])


def europe_stock() -> dict[str, fc.TlvRecord]:
    return {
        "inter_rules": inter_rules_stock(),
        "nations_league": nations_league_stock(),
        "euro_2028": euro_control(),
        "euro_2030": euro_control(),
        "ucl": ucl_stock(),
        "uecl": uecl_stock(),
        "wc_europe": wc_europe_stock(),
    }


def tem_comp_pairs(comp: fc.TlvRecord) -> list[tuple[int, int]]:
    tems = comp.get("tems")
    if tems is None:
        return []
    pairs: list[tuple[int, int]] = []
    for item in tems.value:
        ref = item.value.get("comp").value.get("comp").value
        pairs.append((int(ref[0]), int(ref[1])))
    return pairs


def header_verf(doc: fc.CbdDocument) -> str | None:
    verf = doc.header.get("verf")
    if verf is None or not verf.value:
        return None
    return str(verf.value[0].value)


def full_uefa_db_changes(nation_uid: int) -> list[fc.TlvRecord]:
    return [
        fc.TlvRecord([
            fc.TlvField("dtty", fc.WT_INT8, 9),
            fc.TlvField("duni", fc.WT_PAIR32, (nation_uid, nation_uid)),
            fc.TlvField("prty", fc.WT_FLAGS, "Neu1"),
            fc.TlvField("nwvl", fc.WT_INT8, 5),
        ]),
        fc.TlvRecord([
            fc.TlvField("dtty", fc.WT_INT8, 9),
            fc.TlvField("duni", fc.WT_PAIR32, (nation_uid, nation_uid)),
            fc.TlvField("prty", fc.WT_FLAGS, "Nffm"),
            fc.TlvField("nwvl", fc.WT_BOOL, True),
        ]),
        fc.TlvRecord([
            fc.TlvField("dtty", fc.WT_INT8, 3),
            fc.TlvField("duni", fc.WT_PAIR32, (1001, 1001)),
            fc.TlvField("prty", fc.WT_FLAGS, "Cccn"),
            fc.TlvField("nwvl", fc.WT_INT16, 574),
        ]),
    ]


class EuroBoundTests(unittest.TestCase):
    def test_euro_bound_is_enforced(self):
        doc = make_doc(574, 2001, 2002)
        with self.assertRaisesRegex(ValueError, "55-team bound"):
            nb.add_euro_registrations(doc, [574, 215446, 999999], euro_control())


class EuropePackTests(unittest.TestCase):
    def _build(self, inputs: list[Path], out: Path) -> fc.CbdDocument:
        report = nb.build_europe_pack(inputs, out, stock=europe_stock())
        self.assertTrue(report["ok"])
        self.assertEqual(report["wc_europe_max_teams"], 60)
        return fc.parse_cbd(fc.read_fmf(out.read_bytes()).find_ext(".dbc")[1])

    def test_domestic_pack_warnings_present_and_clear(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bare, full, out = root / "bare.fmf", root / "full.fmf", root / "europe.fmf"
            write_pack(bare, make_doc(574, 2001, 2002))
            write_pack(
                full,
                make_doc(574, 2001, 2002, db_changes=full_uefa_db_changes(574)),
            )
            bare_report = nb.build_europe_pack([bare], out, stock=europe_stock())
            self.assertEqual(len(bare_report["warnings"]), 3)
            full_report = nb.build_europe_pack([full], root / "europe2.fmf", stock=europe_stock())
            self.assertEqual(full_report["warnings"], [])

    def test_europe_pack_k1(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src, out = root / "a.fmf", root / "europe.fmf"
            write_pack(src, make_doc(574, 2001, 2002, top_rdui=2001, cup_rdui=2002))
            doc = self._build([src], out)
            fles = doc.meta.get("fles").value
            self.assertEqual(len(fles), 7)
            self.assertFalse(doc.db_changes)
            self.assertIsNone(doc.header.get("rlgr"))
            self.assertIsNone(doc.header.get("PLgn"))
            self.assertEqual(header_verf(doc), "27.0.0")

            nl = fles[1].value
            self.assertEqual(nl.get("ntms").value, 55)
            self.assertEqual(nl.get("rkli").value[0].value.get("ntms").value, 55)
            self.assertEqual(len(nl.get("crgt").value), 55)
            league_d = nl.get("stgs").value[3].value
            self.assertEqual(league_d.get("ntms").value, 7)
            self.assertEqual(league_d.get("ngrt").value, 4)
            self.assertEqual(len(league_d.get("gptm").value), 1)
            gptm_team = league_d.get("gptm").value[0].value.get("team").value.get("Ttea")
            self.assertEqual(gptm_team.wtype, fc.WT_INT16)
            self.assertEqual(gptm_team.value, 574)

            self.assertEqual(len(fles[2].value.get("crgt").value), 54)
            self.assertEqual(len(fles[3].value.get("crgt").value), 54)
            self.assertEqual(fles[2].value.get("stgs").value[0].value.get("mxtm").value, 60)
            self.assertEqual(fles[3].value.get("stgs").value[0].value.get("mxtm").value, 60)
            self.assertEqual(fles[6].value.get("stgs").value[0].value.get("mxtm").value, 60)

            ucl = fles[4].value
            s0 = ucl.get("stgs").value[0].value
            rnds = s0.get("rnds").value
            self.assertEqual(rnds[0].value.get("ntms").value, 4)
            self.assertEqual(rnds[1].value.get("ntms").value, 4)
            self.assertEqual(rnds[2].value.get("ntms").value, 26)
            self.assertEqual(tem_comp_pairs(ucl), [(2001, 2001)])

            uecl = fles[5].value
            uecl_rnds = uecl.get("stgs").value[0].value.get("rnds").value
            self.assertEqual(uecl_rnds[0].value.get("ntms").value, 76)
            self.assertEqual(uecl_rnds[1].value.get("ntms").value, 70)
            self.assertEqual(tem_comp_pairs(uecl), [(2002, 2002)])

    def test_europe_pack_k2_large_nation_id(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            a, b, out = root / "a.fmf", root / "b.fmf", root / "europe.fmf"
            write_pack(a, make_doc(574, 2001, 2002, top_rdui=2001, cup_rdui=2002))
            write_pack(b, make_doc(52024163, 4001, 4002, top_rdui=4101, cup_rdui=4102))
            doc = self._build([a, b], out)
            fles = doc.meta.get("fles").value
            self.assertEqual(len(fles), 7)
            self.assertFalse(doc.db_changes)
            self.assertIsNone(doc.header.get("rlgr"))
            self.assertIsNone(doc.header.get("PLgn"))
            self.assertEqual(header_verf(doc), "27.0.0")

            nl = fles[1].value
            self.assertEqual(nl.get("ntms").value, 56)
            self.assertEqual(nl.get("rkli").value[0].value.get("ntms").value, 56)
            self.assertEqual(len(nl.get("crgt").value), 56)
            league_d = nl.get("stgs").value[3].value
            self.assertEqual(league_d.get("ntms").value, 8)
            self.assertEqual(len(league_d.get("gptm").value), 2)
            large_team = nl.get("crgt").value[-1].value.get("Ttea").value.get("Ttea")
            self.assertEqual(large_team.wtype, fc.WT_INT32)
            self.assertEqual(large_team.value, 52024163)

            self.assertEqual(len(fles[2].value.get("crgt").value), 55)
            self.assertEqual(len(fles[3].value.get("crgt").value), 55)
            self.assertEqual(fles[2].value.get("stgs").value[0].value.get("mxtm").value, 60)
            self.assertEqual(fles[3].value.get("stgs").value[0].value.get("mxtm").value, 60)
            self.assertEqual(fles[6].value.get("stgs").value[0].value.get("mxtm").value, 60)

            ucl = fles[4].value
            rnds = ucl.get("stgs").value[0].value.get("rnds").value
            self.assertEqual(rnds[0].value.get("ntms").value, 6)
            self.assertEqual(rnds[1].value.get("ntms").value, 4)
            self.assertEqual(rnds[2].value.get("ntms").value, 26)
            self.assertEqual(tem_comp_pairs(ucl), [(2001, 2001), (4001, 4101)])

            uecl = fles[5].value
            uecl_rnds = uecl.get("stgs").value[0].value.get("rnds").value
            self.assertEqual(uecl_rnds[0].value.get("ntms").value, 78)
            self.assertEqual(uecl_rnds[1].value.get("ntms").value, 70)
            self.assertEqual(tem_comp_pairs(uecl), [(2002, 2002), (4002, 4102)])


if __name__ == "__main__":
    unittest.main()