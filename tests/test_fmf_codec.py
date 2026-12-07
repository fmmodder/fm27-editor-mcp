"""Tests for tools/fmf_codec.py (afe./fmf. v8, details.aom v4, cbd. v6 TLV)."""
from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest

REPO = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
sys.path.insert(0, str(REPO))

import fmf_codec  # noqa: E402
import fmf_parse  # noqa: E402
from fm27_editor_mcp import paths  # noqa: E402

ED_DATA = paths.editor_data_dir()
GAME_DATA = paths.game_data_dir()
ED_INSTALL = paths.editor_dir()


class TestFmfCodecOffline(unittest.TestCase):
    """Pure offline tests (no FM27 install required)."""

    def test_aom_roundtrip_without_and_with_steam_id(self):
        aom_clean = fmf_codec.DetailsAom(
            version=4,
            handler="LEAGUE_DATA_UPDATE_TYPE_HANDLER",
            title="Test Pack",
            description="Offline test",
            author="fm27-editor-mcp",
            steam_id=None,
        )
        raw = aom_clean.serialize()
        parsed = fmf_codec.DetailsAom.parse(raw)
        self.assertEqual(parsed.title, aom_clean.title)
        self.assertEqual(parsed.author, aom_clean.author)
        self.assertIsNone(parsed.steam_id)
        self.assertEqual(parsed.serialize(), raw)

        aom_id = fmf_codec.DetailsAom(
            version=4,
            handler="LEAGUE_DATA_UPDATE_TYPE_HANDLER",
            title="Test Pack",
            description="Offline test",
            author="fm27-editor-mcp",
            steam_id=12345678901234567,
        )
        parsed_id = fmf_codec.DetailsAom.parse(aom_id.serialize())
        self.assertEqual(parsed_id.steam_id, 12345678901234567)
        self.assertEqual(parsed_id.serialize(), aom_id.serialize())

    def test_afe_container_and_cbd_roundtrip_synthetic(self):
        doc = fmf_codec.CbdDocument(
            header=fmf_codec.TlvRecord([
                fmf_codec.TlvField("dchc", fmf_codec.WT_UINT64, 1),
                fmf_codec.TlvField("desc", fmf_codec.WT_STRING, "Synthetic"),
                fmf_codec.TlvField("vers", fmf_codec.WT_INT16, 3756),
                fmf_codec.TlvField("beta", fmf_codec.WT_BOOL, False),
                fmf_codec.TlvField("verf", fmf_codec.WT_LIST, [fmf_codec.TlvValue(fmf_codec.WT_STRING, "27.0.0")]),
            ]),
            meta=fmf_codec.TlvRecord([
                fmf_codec.TlvField("svvs", fmf_codec.WT_STRING, "2700"),
                fmf_codec.TlvField("desc", fmf_codec.WT_STRING, "Synthetic"),
            ]),
            db_changes=[
                fmf_codec.TlvRecord([
                    fmf_codec.TlvField("dtty", fmf_codec.WT_INT8, 25),
                    fmf_codec.TlvField("prty", fmf_codec.WT_FLAGS, "cnam"),
                    fmf_codec.TlvField("nwvl", fmf_codec.WT_STRING, "Test League"),
                ]),
            ],
        )
        dbc_bytes = fmf_codec.serialize_cbd(doc)
        aom_bytes = fmf_codec.DetailsAom(
            version=4,
            handler="LEAGUE_DATA_UPDATE_TYPE_HANDLER",
            title="Synthetic",
            description="",
            author="fm27-editor-mcp",
            steam_id=None,
        ).serialize()

        for comp_flag in (0, 3):
            dbc_meta = fmf_codec.TocFile("Synthetic", ".dbc", 0, 0, len(dbc_bytes))
            aom_meta = fmf_codec.TocFile("details", ".aom", 0, 0, len(aom_bytes))
            toc_tree = fmf_codec.TocDir("", files=[dbc_meta], dirs=[fmf_codec.TocDir("_data", files=[aom_meta])])
            arch = fmf_codec.FmfArchive(
                magic=fmf_codec.AFE_MAGIC,
                version=8,
                comp_flag=comp_flag,
                root_name="",
                toc_tree=toc_tree,
                members=[
                    ("Synthetic.dbc", dbc_meta, dbc_bytes),
                    ("_data/details.aom", aom_meta, aom_bytes),
                ],
            )
            raw1 = fmf_codec.write_fmf(arch)
            raw2 = fmf_codec.write_fmf(arch)
            self.assertNotEqual(raw1, raw2, "fresh random AES key/IV must differ per write")
            re_arch = fmf_codec.read_fmf(raw1)
            self.assertEqual(re_arch.comp_flag, comp_flag)
            self.assertEqual(fmf_codec.parse_cbd(re_arch.find_ext(".dbc")[1]), doc)
            with tempfile.TemporaryDirectory() as td:
                p = pathlib.Path(td) / "syn.fmf"
                p.write_bytes(raw1)
                info = fmf_parse.parse(p)
                self.assertEqual([m["path"] for m in info["toc"]], ["Synthetic.dbc", "_data/details.aom"])


@unittest.skipUnless(ED_DATA.exists(), "FM27 Editor data folder not present")
class TestFmfCodecLiveInstall(unittest.TestCase):
    def test_aom_and_cbd_tlv_byte_exact_roundtrip_local_fmfs(self):
        files = sorted(ED_DATA.glob("*.fmf"))
        if GAME_DATA.exists():
            files += sorted(GAME_DATA.glob("*.fmf"))[:20]
        if not files:
            self.skipTest("no local .fmf files found")
        for p in files:
            arch = fmf_codec.read_fmf(p.read_bytes())
            _, aom_bytes = arch.find_ext(".aom")
            self.assertEqual(fmf_codec.DetailsAom.parse(aom_bytes).serialize(), aom_bytes, p.name)
            _, dbc_bytes = arch.find_ext(".dbc")
            raw_tlv = fmf_codec.zstd_decompress(dbc_bytes[9:])
            doc = fmf_codec.parse_cbd_tlv(raw_tlv)
            self.assertEqual(fmf_codec.serialize_cbd_tlv(doc), raw_tlv, f"TLV roundtrip mismatch in {p.name}")

    def test_plain_fmf_resource_archive_reads(self):
        fmt = paths.format_fmf_path()
        if not fmt.exists():
            self.skipTest("format.fmf not installed")
        arch = fmf_codec.read_fmf(fmt.read_bytes())
        self.assertEqual(arch.magic, fmf_codec.FMF_MAGIC)
        self.assertGreater(len(arch.members), 0)
        self.assertIn(b"<record>", arch.members[0][2][:200])


if __name__ == "__main__":
    unittest.main()
