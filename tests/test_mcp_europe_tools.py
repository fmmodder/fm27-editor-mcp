"""MCP JSON-RPC tests for pack preflight, europe_bundle, and enriched fmf_inspect."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tools"))

import fmf_codec  # noqa: E402
import plan  # noqa: E402
from fm27_editor_mcp.server import handle  # noqa: E402


def _write_inspect_fmf(path: Path) -> None:
    comp_rec = fmf_codec.TlvValue(
        fmf_codec.WT_RECORD,
        fmf_codec.TlvRecord(
            [
                fmf_codec.TlvField("ftye", fmf_codec.WT_INT8, 2),
                fmf_codec.TlvField(
                    "comp",
                    fmf_codec.WT_RECORD,
                    fmf_codec.TlvRecord(
                        [fmf_codec.TlvField("DBID", fmf_codec.WT_INT32, 8457145)]
                    ),
                ),
                fmf_codec.TlvField("PLgn", fmf_codec.WT_INT8, 0),
            ]
        ),
    )
    doc = fmf_codec.CbdDocument(
        header=fmf_codec.TlvRecord(
            [
                fmf_codec.TlvField("dchc", fmf_codec.WT_UINT64, 0),
                fmf_codec.TlvField("desc", fmf_codec.WT_STRING, "inspect"),
                fmf_codec.TlvField("vers", fmf_codec.WT_INT16, 3756),
                fmf_codec.TlvField("PLgn", fmf_codec.WT_INT8, 3),
                fmf_codec.TlvField(
                    "rlgr",
                    fmf_codec.WT_RECORD,
                    fmf_codec.TlvRecord(
                        [fmf_codec.TlvField("nati", fmf_codec.WT_INT32, 129532)]
                    ),
                ),
                fmf_codec.TlvField(
                    "verf",
                    fmf_codec.WT_LIST,
                    [fmf_codec.TlvValue(fmf_codec.WT_STRING, "27.0.0")],
                ),
            ]
        ),
        meta=fmf_codec.TlvRecord(
            [
                fmf_codec.TlvField("svvs", fmf_codec.WT_STRING, "2700"),
                fmf_codec.TlvField(
                    "verf",
                    fmf_codec.WT_LIST,
                    [fmf_codec.TlvValue(fmf_codec.WT_STRING, "27.0.0")],
                ),
                fmf_codec.TlvField("fles", fmf_codec.WT_LIST, [comp_rec]),
            ]
        ),
        db_changes=[],
    )
    dbc = fmf_codec.serialize_cbd(doc)
    aom = fmf_codec.DetailsAom(
        version=4,
        handler="LEAGUE_DATA_UPDATE_TYPE_HANDLER",
        title="inspect",
        description="",
        author="test",
        steam_id=None,
    ).serialize()
    dbc_meta = fmf_codec.TocFile("pack", ".dbc", 0, 0, len(dbc))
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
            ("pack.dbc", dbc_meta, dbc),
            ("_data/details.aom", aom_meta, aom),
        ],
    )
    path.write_bytes(fmf_codec.write_fmf(arch))


def _write_rlgr_fmf(path: Path, nation: int) -> None:
    doc = fmf_codec.CbdDocument(
        header=fmf_codec.TlvRecord(
            [
                fmf_codec.TlvField("dchc", fmf_codec.WT_UINT64, 0),
                fmf_codec.TlvField("desc", fmf_codec.WT_STRING, path.stem),
                fmf_codec.TlvField("vers", fmf_codec.WT_INT16, 3756),
                fmf_codec.TlvField(
                    "rlgr",
                    fmf_codec.WT_RECORD,
                    fmf_codec.TlvRecord(
                        [fmf_codec.TlvField("nati", fmf_codec.WT_INT32, nation)]
                    ),
                ),
            ]
        ),
        meta=fmf_codec.TlvRecord(
            [fmf_codec.TlvField("svvs", fmf_codec.WT_STRING, "2700")]
        ),
        db_changes=[],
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


def _call(name: str, arguments: dict) -> dict:
    resp = handle({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    })
    return json.loads(resp["result"]["content"][0]["text"])


class TestMcpEuropeTools(unittest.TestCase):
    def test_tools_list_includes_preflight_and_europe(self) -> None:
        resp = handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
        names = {t["name"] for t in resp["result"]["tools"]}
        self.assertTrue(
            {"pack_preflight_country", "pack_preflight_packs", "europe_bundle"} <= names
        )

    def test_fmf_inspect_enriched_cbd_fields(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            fmf_p = Path(td) / "inspect.fmf"
            _write_inspect_fmf(fmf_p)
            res = _call("fmf_inspect", {"path": str(fmf_p)})
        self.assertTrue(res["ok"], res)
        cbd = res["cbd"]
        self.assertEqual(cbd["rlgr"], {"nati": 129532})
        self.assertEqual(cbd["PLgn"], 3)
        self.assertEqual(cbd["meta_verf"], ["27.0.0"])
        self.assertEqual(cbd["fles_count"], 1)
        self.assertEqual(cbd["fles_comps"], [8457145])

    def test_pack_preflight_packs_rlgr_collision(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            a = td_path / "a.fmf"
            b = td_path / "b.fmf"
            _write_rlgr_fmf(a, 574)
            _write_rlgr_fmf(b, 574)
            res = _call("pack_preflight_packs", {"paths": [str(a), str(b)]})
        self.assertFalse(res["ok"])
        self.assertEqual(len(res["header_rlgr_collisions"]), 1)
        self.assertEqual(res["header_rlgr_collisions"][0]["header_rlgr"], 574)

    def test_europe_bundle_refuses_missing_and_overwrite(self) -> None:
        saved = (plan._editor_state, plan._run_tests)
        plan.configure(editor_state=lambda: {
            "editor_running": False,
            "test_mode_armed": "no",
            "editor_exe_present": "yes",
            "data_dirs_present": "yes",
        })
        try:
            with tempfile.TemporaryDirectory() as td:
                td_path = Path(td)
                out_p = td_path / "europe.fmf"
                missing = _call(
                    "europe_bundle",
                    {"inputs": [str(td_path / "nope.fmf")], "out_path": str(out_p)},
                )
                self.assertFalse(missing["ok"])
                self.assertIn("not found", missing["error"])

                dom = td_path / "domestic.fmf"
                _write_rlgr_fmf(dom, 765)
                out_p.write_bytes(b"\x00")
                dup = _call(
                    "europe_bundle",
                    {"inputs": [str(dom)], "out_path": str(out_p)},
                )
                self.assertFalse(dup["ok"])
                self.assertIn("overwrite=True", dup["error"])
        finally:
            plan._editor_state, plan._run_tests = saved


if __name__ == "__main__":
    unittest.main()