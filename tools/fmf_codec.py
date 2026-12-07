#!/usr/bin/env python3
"""Read, modify, and write FM27 .fmf (afe./fmf. v8), details.aom v4, and cbd. v6 files.

Binary layout (verified against 176 FM27 editor-data .fmf files):

  1. Container header (26 bytes):
       0..5    6B   magic: b"\\x02\\x01afe." (inline-keyed AES-128-CTR)
                        or b"\\x02\\x01fmf." (plain archive)
       6..7    u16  version = 8
       8       u8   pad = 0
       9..16   u64  toc_rel  (byte offset from byte 9 to the 9-byte TOC marker)
       17..24  u64  data_rel = 17 (member payloads start at byte 9 + 17 = 26)
       25      u8   comp_flag (0 = raw members, 3 = zstd-compressed members)

  2. Member payloads (at byte 26 + entry.offset):
       If comp_flag == 3, member bytes are zstd-compressed first.
       If magic == afe., the stored blob is wrapped in a 40-byte envelope:
         u32(16) | u32(16) | key[16] | iv[16] | AES-128-CTR(member_bytes)

  3. Trailing TOC (at byte 9 + toc_rel):
       9B   b"\\x02\\x01fmf.\\x08\\x00\\x00"
       N B  zstd frame holding a recursive directory tree:
            str dir_name, u32 nfiles,
            nfiles * (str name, str ext, u64 off, u64 stored_len, u64 orig_len,
                      u64 mtime1, u64 mtime2),
            u32 ndirs, ndirs * <subdir>

  4. Inner members of an editor-data .fmf:
       <name>.dbc          b"\\x03\\x01cbd.\\x06\\x00\\x00" + zstd(TLV stream)
                           TLV stream = header_rec | meta_rec | u32 count | db_rec[count]
       _data/details.aom   b"\\x03\\x01moa.\\x04\\x00" metadata (handler, title,
                           description, author, optional Steam64 ID)

Usage:
    python3 tools/fmf_codec.py inspect <file.fmf>
    python3 tools/fmf_codec.py unpack <file.fmf> <outdir>
    python3 tools/fmf_codec.py roundtrip <in.fmf> <out.fmf>
    python3 tools/fmf_codec.py make-l4-test <in.fmf> <out.fmf>
"""

from __future__ import annotations

import argparse
import dataclasses
import os
import struct
import subprocess
import sys
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

AFE_MAGIC = b"\x02\x01afe."
FMF_MAGIC = b"\x02\x01fmf."
FMF_TOC_HDR = b"\x02\x01fmf.\x08\x00\x00"
CBD_V6_HDR = b"\x03\x01cbd.\x06\x00\x00"
AOM_MAGIC = b"\x03\x01moa."
AOM_MID = b"\x00" * 6 + b"\xff" * 16
AOM_NO_PLATFORM_TAIL = b"\x00\x00\x01\x00"


# ---------------------------------------------------------------------------
# Low-level primitives: zstd, AES-128-CTR, length-prefixed strings
# ---------------------------------------------------------------------------

try:
    from compression import zstd as _stdlib_zstd  # Python 3.14+
except ImportError:
    _stdlib_zstd = None

try:
    import zstandard as _zstandard  # PyPI wheel (Windows / macOS / Linux)
except ImportError:
    _zstandard = None


def zstd_decompress(data: bytes) -> bytes:
    if _stdlib_zstd is not None:
        try:
            return _stdlib_zstd.decompress(data)
        except Exception as exc:
            raise ValueError(f"zstd decompress failed: {exc}") from exc
    if _zstandard is not None:
        try:
            dctx = _zstandard.ZstdDecompressor()
            with dctx.stream_reader(data) as reader:
                return reader.read()
        except Exception as exc:
            raise ValueError(f"zstd decompress failed: {exc}") from exc
    proc = subprocess.run(["zstd", "-d", "-c"], input=data, capture_output=True)
    if proc.returncode != 0:
        raise ValueError(f"zstd decompress failed: {proc.stderr.decode('utf-8', 'replace').strip()}")
    return proc.stdout


def zstd_compress(data: bytes, level: int = 3) -> bytes:
    if _stdlib_zstd is not None:
        return _stdlib_zstd.compress(data, level=level)
    if _zstandard is not None:
        return _zstandard.ZstdCompressor(level=level).compress(data)
    proc = subprocess.run(["zstd", f"-{level}", "-c"], input=data, capture_output=True)
    if proc.returncode != 0:
        raise ValueError(f"zstd compress failed: {proc.stderr.decode('utf-8', 'replace').strip()}")
    return proc.stdout


def aes128_ctr(key: bytes, iv: bytes, data: bytes) -> bytes:
    cipher = Cipher(algorithms.AES(key), modes.CTR(iv))
    enc = cipher.encryptor()
    return enc.update(data) + enc.finalize()


def _read_str(buf: bytes, off: int) -> tuple[str, int]:
    (n,) = struct.unpack_from("<I", buf, off)
    end = off + 4 + n
    if end > len(buf):
        raise ValueError(f"truncated string at {off}: need {n} bytes")
    return buf[off + 4:end].decode("utf-8", "replace"), end


def _write_str(s: str) -> bytes:
    raw = s.encode("utf-8")
    return struct.pack("<I", len(raw)) + raw


# ---------------------------------------------------------------------------
# Container: afe. v8 and fmf. v8
# ---------------------------------------------------------------------------

@dataclasses.dataclass
class TocFile:
    name: str
    ext: str
    offset: int
    stored_len: int
    orig_len: int
    mtime1: int = 0
    mtime2: int = 0


@dataclasses.dataclass
class TocDir:
    name: str
    files: list[TocFile] = dataclasses.field(default_factory=list)
    dirs: list[TocDir] = dataclasses.field(default_factory=list)


@dataclasses.dataclass
class FmfArchive:
    magic: bytes
    version: int
    comp_flag: int
    root_name: str
    # Ordered list of (rel_path, meta, plain_bytes)
    members: list[tuple[str, TocFile, bytes]]
    toc_tree: TocDir

    def get(self, rel_path: str) -> bytes:
        for path, _, data in self.members:
            if path == rel_path:
                return data
        raise KeyError(rel_path)

    def find_ext(self, ext: str) -> tuple[str, bytes]:
        for path, meta, data in self.members:
            if meta.ext == ext:
                return path, data
        raise KeyError(f"no member with extension {ext!r}")

    def replace(self, rel_path: str, new_bytes: bytes, *, new_rel_path: str | None = None) -> None:
        for i, (path, meta, _) in enumerate(self.members):
            if path == rel_path:
                target = new_rel_path or rel_path
                p = Path(target)
                meta = dataclasses.replace(meta, name=p.stem, ext=p.suffix, orig_len=len(new_bytes))
                self.members[i] = (target, meta, new_bytes)
                return
        raise KeyError(rel_path)


def _parse_toc_dir(buf: bytes, off: int) -> tuple[TocDir, int]:
    name, off = _read_str(buf, off)
    (nfiles,) = struct.unpack_from("<I", buf, off)
    off += 4
    files: list[TocFile] = []
    for _ in range(nfiles):
        fname, off = _read_str(buf, off)
        ext, off = _read_str(buf, off)
        foff, slen, olen, t1, t2 = struct.unpack_from("<QQQQQ", buf, off)
        off += 40
        files.append(TocFile(fname, ext, foff, slen, olen, t1, t2))
    (ndirs,) = struct.unpack_from("<I", buf, off)
    off += 4
    dirs: list[TocDir] = []
    for _ in range(ndirs):
        sub, off = _parse_toc_dir(buf, off)
        dirs.append(sub)
    return TocDir(name=name, files=files, dirs=dirs), off


def _serialize_toc_dir(node: TocDir) -> bytes:
    parts = [_write_str(node.name), struct.pack("<I", len(node.files))]
    for f in node.files:
        parts.append(_write_str(f.name))
        parts.append(_write_str(f.ext))
        parts.append(struct.pack("<QQQQQ", f.offset, f.stored_len, f.orig_len, f.mtime1, f.mtime2))
    parts.append(struct.pack("<I", len(node.dirs)))
    for d in node.dirs:
        parts.append(_serialize_toc_dir(d))
    return b"".join(parts)


def read_fmf(raw: bytes) -> FmfArchive:
    if len(raw) < 26:
        raise ValueError(f"file too short ({len(raw)} B)")
    magic = raw[:6]
    if magic not in (AFE_MAGIC, FMF_MAGIC):
        raise ValueError(f"unsupported magic {magic!r}")
    ver, pad, toc_rel, data_rel, comp_flag = struct.unpack_from("<HBQQB", raw, 6)
    if ver != 8 or pad != 0:
        raise ValueError(f"unsupported container version={ver} pad={pad}")
    toc_hdr_off = 9 + toc_rel
    if raw[toc_hdr_off:toc_hdr_off + 9] != FMF_TOC_HDR:
        raise ValueError(f"missing TOC header at {toc_hdr_off}: got {raw[toc_hdr_off:toc_hdr_off+9]!r}")
    toc_bytes = zstd_decompress(raw[toc_hdr_off + 9:])
    tree, end = _parse_toc_dir(toc_bytes, 0)
    if end != len(toc_bytes):
        raise ValueError(f"trailing TOC bytes: parsed {end} of {len(toc_bytes)}")

    data_base = 9 + data_rel
    members: list[tuple[str, TocFile, bytes]] = []

    def walk(node: TocDir, prefix: str = "") -> None:
        for f in node.files:
            rel = f"{prefix}/{f.name}{f.ext}" if prefix else f"{f.name}{f.ext}"
            blob = raw[data_base + f.offset:data_base + f.offset + f.stored_len]
            if len(blob) != f.stored_len:
                raise ValueError(f"truncated member {rel}: got {len(blob)} of {f.stored_len}")
            if magic == AFE_MAGIC:
                kl, il = struct.unpack_from("<II", blob, 0)
                if kl != 16 or il != 16:
                    raise ValueError(f"unexpected key/iv lengths ({kl}, {il}) in {rel}")
                key = blob[8:24]
                iv = blob[24:40]
                pt = aes128_ctr(key, iv, blob[40:])
            else:
                pt = blob
            if comp_flag == 3:
                pt = zstd_decompress(pt)
            elif comp_flag != 0:
                raise ValueError(f"unsupported comp_flag={comp_flag}")
            if len(pt) != f.orig_len:
                raise ValueError(f"size mismatch in {rel}: got {len(pt)} expected {f.orig_len}")
            members.append((rel, f, pt))
        for d in node.dirs:
            walk(d, f"{prefix}/{d.name}" if prefix else d.name)

    walk(tree)
    return FmfArchive(
        magic=magic,
        version=ver,
        comp_flag=comp_flag,
        root_name=tree.name,
        members=members,
        toc_tree=tree,
    )


def write_fmf(archive: FmfArchive, *, zstd_level: int = 3) -> bytes:
    """Serialize an FmfArchive to bytes with fresh random AES-128-CTR keys/IVs."""
    root = TocDir(name=archive.root_name)
    dir_map: dict[str, TocDir] = {"": root}

    def ensure_dir(rel_dir: str) -> TocDir:
        if rel_dir in dir_map:
            return dir_map[rel_dir]
        parent_str, _, leaf = rel_dir.rpartition("/")
        parent = ensure_dir(parent_str)
        node = TocDir(name=leaf)
        parent.dirs.append(node)
        dir_map[rel_dir] = node
        return node

    body_parts: list[bytes] = []
    cur_off = 0
    for rel_path, meta, plain in archive.members:
        rel_dir, _, filename = rel_path.rpartition("/")
        p = Path(filename)
        payload = zstd_compress(plain, level=zstd_level) if archive.comp_flag == 3 else plain
        if archive.magic == AFE_MAGIC:
            key = os.urandom(16)
            iv = os.urandom(16)
            stored = struct.pack("<II", 16, 16) + key + iv + aes128_ctr(key, iv, payload)
        else:
            stored = payload
        entry = TocFile(
            name=p.stem,
            ext=p.suffix,
            offset=cur_off,
            stored_len=len(stored),
            orig_len=len(plain),
            mtime1=meta.mtime1,
            mtime2=meta.mtime2,
        )
        ensure_dir(rel_dir).files.append(entry)
        body_parts.append(stored)
        cur_off += len(stored)

    body = b"".join(body_parts)
    data_rel = 17  # byte 26 - byte 9
    toc_rel = data_rel + len(body)
    header = archive.magic + struct.pack("<HBQQB", 8, 0, toc_rel, data_rel, archive.comp_flag)
    toc_raw = _serialize_toc_dir(root)
    toc_frame = FMF_TOC_HDR + zstd_compress(toc_raw, level=zstd_level)
    return header + body + toc_frame


# ---------------------------------------------------------------------------
# _data/details.aom v4
# ---------------------------------------------------------------------------

@dataclasses.dataclass
class DetailsAom:
    version: int
    handler: str
    title: str
    description: str
    author: str
    steam_id: int | None = None
    raw_tail: bytes | None = None

    @classmethod
    def parse(cls, data: bytes) -> DetailsAom:
        if data[:6] != AOM_MAGIC:
            raise ValueError(f"bad AOM magic {data[:6]!r}")
        (ver,) = struct.unpack_from("<H", data, 6)
        if ver != 4:
            raise ValueError(f"unsupported AOM version {ver}")
        off = 8
        handler, off = _read_str(data, off)
        title, off = _read_str(data, off)
        desc, off = _read_str(data, off)
        if data[off:off + 22] != AOM_MID:
            raise ValueError(f"unexpected AOM mid block: {data[off:off+22].hex()}")
        off += 22
        author, off = _read_str(data, off)
        tail = data[off:]
        steam_id = None
        if len(tail) == 13 and tail[:5] == b"\x01\x00\x01\x00\x02":
            (steam_id,) = struct.unpack_from("<Q", tail, 5)
        return cls(
            version=ver,
            handler=handler,
            title=title,
            description=desc,
            author=author,
            steam_id=steam_id,
            raw_tail=tail,
        )

    def serialize(self) -> bytes:
        if self.steam_id is not None:
            tail = b"\x01\x00\x01\x00\x02" + struct.pack("<Q", self.steam_id)
        elif self.raw_tail is not None:
            tail = self.raw_tail
        else:
            tail = AOM_NO_PLATFORM_TAIL
        return (
            AOM_MAGIC
            + struct.pack("<H", self.version)
            + _write_str(self.handler)
            + _write_str(self.title)
            + _write_str(self.description)
            + AOM_MID
            + _write_str(self.author)
            + tail
        )


# ---------------------------------------------------------------------------
# cbd. v6 binary TLV codec
# ---------------------------------------------------------------------------

# Wire types empirically verified across all 176 FM27 editor-data .fmf files.
WT_NULL = 0x00       # 0 B (empty/null)
WT_INT32 = 0x01      # <i (4 B)
WT_FLAGS = 0x02      # 4B reversed FourCC
WT_BOOL = 0x03       # <B (1 B)
WT_FLOAT32_ALT = 0x04  # <f (4 B, defensive)
WT_FLOAT64 = 0x05    # <d (8 B)
WT_RECORD = 0x0A     # u32 nfields + fields
WT_LIST = 0x0B       # u32 nitems + (0x01, wt, val)*
WT_BYTES = 0x0C      # u32 len + raw bytes (defensive)
WT_PAIR32 = 0x0F     # <II (8 B: dbid, random_id)
WT_INT8 = 0x11       # <b (1 B)
WT_INT16 = 0x12      # <h (2 B)
WT_UINT8 = 0x13      # <B (1 B)
WT_UINT16 = 0x14     # <H (2 B)
WT_UINT32 = 0x15     # <I (4 B)
WT_UINT64 = 0x18     # <Q (8 B)
WT_FLOAT32 = 0x19    # <f (4 B)
WT_STRING = 0x1A     # u32 len + UTF-8 bytes
WT_DATE = 0x20       # 4 B packed date (raw bytes)

_SCALAR_STRUCT = {
    WT_INT32: "<i",
    WT_FLOAT32_ALT: "<f",
    WT_FLOAT64: "<d",
    WT_INT8: "<b",
    WT_INT16: "<h",
    WT_UINT8: "<B",
    WT_UINT16: "<H",
    WT_UINT32: "<I",
    WT_UINT64: "<Q",
    WT_FLOAT32: "<f",
}


@dataclasses.dataclass
class TlvValue:
    wtype: int
    value: Any


@dataclasses.dataclass
class TlvField:
    tag: str          # forward 4-char tag (e.g. "dchc", "desc", "nati", "id  ")
    wtype: int
    value: Any


@dataclasses.dataclass
class TlvRecord:
    fields: list[TlvField] = dataclasses.field(default_factory=list)

    def get(self, tag: str) -> TlvField | None:
        for f in self.fields:
            if f.tag == tag:
                return f
        return None

    def set_field(self, tag: str, wtype: int, value: Any) -> None:
        for f in self.fields:
            if f.tag == tag:
                f.wtype = wtype
                f.value = value
                return
        self.fields.append(TlvField(tag, wtype, value))


@dataclasses.dataclass
class CbdDocument:
    header: TlvRecord
    meta: TlvRecord
    db_changes: list[TlvRecord]


def _decode_val(buf: bytes, off: int, wt: int) -> tuple[Any, int]:
    if wt == WT_NULL:
        return None, off
    if wt == WT_BOOL:
        return bool(buf[off]), off + 1
    if wt == WT_FLAGS:
        return buf[off:off + 4][::-1].decode("latin-1"), off + 4
    if wt == WT_PAIR32:
        return struct.unpack_from("<II", buf, off), off + 8
    if wt == WT_DATE:
        return buf[off:off + 4], off + 4
    if wt == WT_STRING:
        return _read_str(buf, off)
    if wt == WT_BYTES:
        (n,) = struct.unpack_from("<I", buf, off)
        return buf[off + 4:off + 4 + n], off + 4 + n
    if wt == WT_RECORD:
        return _decode_record(buf, off)
    if wt == WT_LIST:
        (cnt,) = struct.unpack_from("<I", buf, off)
        off += 4
        items: list[TlvValue] = []
        for _ in range(cnt):
            vb = buf[off]
            iwt = buf[off + 1]
            off += 2
            if vb != 1:
                raise ValueError(f"unexpected list item version {vb} at {off - 2:#x}")
            v, off = _decode_val(buf, off, iwt)
            items.append(TlvValue(iwt, v))
        return items, off
    fmt = _SCALAR_STRUCT.get(wt)
    if fmt is not None:
        (v,) = struct.unpack_from(fmt, buf, off)
        return v, off + struct.calcsize(fmt)
    raise ValueError(f"unknown cbd wire type {wt:#x} at {off:#x}")


def _decode_record(buf: bytes, off: int) -> tuple[TlvRecord, int]:
    (nf,) = struct.unpack_from("<I", buf, off)
    off += 4
    fields: list[TlvField] = []
    for _ in range(nf):
        tag = buf[off:off + 4][::-1].decode("latin-1")
        vb = buf[off + 4]
        wt = buf[off + 5]
        off += 6
        if vb != 1:
            raise ValueError(f"unexpected field version {vb} on {tag!r} at {off - 6:#x}")
        val, off = _decode_val(buf, off, wt)
        fields.append(TlvField(tag, wt, val))
    return TlvRecord(fields), off


def _encode_val(wt: int, val: Any, out: bytearray) -> None:
    if wt == WT_NULL:
        return
    if wt == WT_BOOL:
        out.append(1 if val else 0)
        return
    if wt == WT_FLAGS:
        raw = val.encode("latin-1")
        if len(raw) != 4:
            raise ValueError(f"flags value must be 4 chars, got {val!r}")
        out += raw[::-1]
        return
    if wt == WT_PAIR32:
        out += struct.pack("<II", val[0], val[1])
        return
    if wt == WT_DATE:
        if len(val) != 4:
            raise ValueError(f"date value must be 4 bytes, got {len(val)}")
        out += val
        return
    if wt == WT_STRING:
        out += _write_str(val)
        return
    if wt == WT_BYTES:
        out += struct.pack("<I", len(val)) + val
        return
    if wt == WT_RECORD:
        _encode_record(val, out)
        return
    if wt == WT_LIST:
        out += struct.pack("<I", len(val))
        for item in val:
            out.append(1)
            out.append(item.wtype)
            _encode_val(item.wtype, item.value, out)
        return
    fmt = _SCALAR_STRUCT.get(wt)
    if fmt is not None:
        out += struct.pack(fmt, val)
        return
    raise ValueError(f"unknown cbd wire type {wt:#x}")


def _encode_record(rec: TlvRecord, out: bytearray) -> None:
    out += struct.pack("<I", len(rec.fields))
    for f in rec.fields:
        raw_tag = f.tag.encode("latin-1")
        if len(raw_tag) != 4:
            raise ValueError(f"field tag must be 4 chars, got {f.tag!r}")
        out += raw_tag[::-1]
        out.append(1)
        out.append(f.wtype)
        _encode_val(f.wtype, f.value, out)


def parse_cbd_tlv(tlv: bytes) -> CbdDocument:
    header, off = _decode_record(tlv, 0)
    meta, off = _decode_record(tlv, off)
    (cnt,) = struct.unpack_from("<I", tlv, off)
    off += 4
    changes: list[TlvRecord] = []
    for _ in range(cnt):
        rec, off = _decode_record(tlv, off)
        changes.append(rec)
    if off != len(tlv):
        raise ValueError(f"trailing TLV bytes: consumed {off} of {len(tlv)}")
    return CbdDocument(header=header, meta=meta, db_changes=changes)


def serialize_cbd_tlv(doc: CbdDocument) -> bytes:
    out = bytearray()
    _encode_record(doc.header, out)
    _encode_record(doc.meta, out)
    out += struct.pack("<I", len(doc.db_changes))
    for rec in doc.db_changes:
        _encode_record(rec, out)
    return bytes(out)


def parse_cbd(raw_dbc: bytes) -> CbdDocument:
    if raw_dbc[:9] != CBD_V6_HDR:
        raise ValueError(f"unsupported dbc header {raw_dbc[:9]!r}")
    return parse_cbd_tlv(zstd_decompress(raw_dbc[9:]))


def serialize_cbd(doc: CbdDocument, *, zstd_level: int = 3) -> bytes:
    return CBD_V6_HDR + zstd_compress(serialize_cbd_tlv(doc), level=zstd_level)


# ---------------------------------------------------------------------------
# L4 verification builder (minimal deterministic 1-field edit)
# ---------------------------------------------------------------------------

def make_l4_test(
    src_path: Path,
    dst_path: Path,
    *,
    title: str = "Roundtrip Smoke Test",
    author: str = "fm27-editor-mcp",
    comp_id: int = 8457145,
    comp_name: str = "Test League [Smoke]",
) -> dict[str, Any]:
    """Unpack a verified .fmf, apply one visible db_change + clean metadata, repack."""
    arch = read_fmf(src_path.read_bytes())
    dbc_rel, dbc_bytes = arch.find_ext(".dbc")
    doc = parse_cbd(dbc_bytes)

    doc.header.set_field("desc", WT_STRING, title)
    doc.header.set_field("auth", WT_STRING, author)
    doc.meta.set_field("desc", WT_STRING, title)
    doc.meta.set_field("auth", WT_STRING, author)

    vers_field = doc.header.get("vers")
    db_vers = vers_field.value if vers_field is not None else 3754

    change = TlvRecord([
        TlvField("dtty", WT_INT8, 25),
        TlvField("duni", WT_PAIR32, (comp_id, comp_id)),
        TlvField("prty", WT_FLAGS, "cnam"),
        TlvField("nwvl", WT_STRING, comp_name),
        TlvField("vers", WT_INT16, db_vers),
        TlvField("rdui", WT_INT32, 2109794901),
        TlvField("ISCF", WT_BOOL, True),
        TlvField("ISLF", WT_BOOL, True),
        TlvField("DBCI", WT_INT32, 9999001),
    ])
    doc.db_changes.append(change)

    dchc_field = doc.header.get("dchc")
    dchc_wt = dchc_field.wtype if dchc_field is not None else WT_UINT64
    doc.header.set_field("dchc", dchc_wt, len(doc.db_changes))

    new_dbc_name = f"{dst_path.stem}.dbc"
    arch.root_name = dst_path.stem
    arch.replace(dbc_rel, serialize_cbd(doc), new_rel_path=new_dbc_name)

    aom_rel, aom_bytes = arch.find_ext(".aom")
    aom = DetailsAom.parse(aom_bytes)
    aom.title = title
    aom.description = f"Standalone afe+cbd v6 repack test ({comp_id} -> {comp_name})"
    aom.author = author
    aom.steam_id = None
    aom.raw_tail = AOM_NO_PLATFORM_TAIL
    arch.replace(aom_rel, aom.serialize())

    out_bytes = write_fmf(arch)
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    dst_path.write_bytes(out_bytes)

    # Read back immediately to prove self-consistency
    check = read_fmf(dst_path.read_bytes())
    _, check_dbc = check.find_ext(".dbc")
    check_doc = parse_cbd(check_dbc)
    verf = check_doc.header.get("verf")
    return {
        "source": str(src_path),
        "output": str(dst_path),
        "bytes": len(out_bytes),
        "comp_flag": check.comp_flag,
        "members": [p for p, _, _ in check.members],
        "dchc": check_doc.header.get("dchc").value,
        "db_changes": len(check_doc.db_changes),
        "verf": [v.value for v in verf.value] if verf else [],
        "comp_id": comp_id,
        "comp_name": comp_name,
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(description="FM27 afe./fmf. v8 + cbd. v6 codec")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_ins = sub.add_parser("inspect", help="show header, members, AOM, and cbd summary")
    p_ins.add_argument("fmf", type=Path)

    p_unp = sub.add_parser("unpack", help="unpack all members (plus decoded .tlv) to outdir")
    p_unp.add_argument("fmf", type=Path)
    p_unp.add_argument("outdir", type=Path)

    p_rt = sub.add_parser("roundtrip", help="decode and re-encode an .fmf with fresh random keys")
    p_rt.add_argument("src", type=Path)
    p_rt.add_argument("dst", type=Path)

    p_l4 = sub.add_parser("make-l4-test", help="create a minimal 1-edit .fmf for in-game L4 test")
    p_l4.add_argument("src", type=Path)
    p_l4.add_argument("dst", type=Path)
    p_l4.add_argument("--title", default="Roundtrip Smoke Test")
    p_l4.add_argument("--comp-id", type=int, default=8457145)
    p_l4.add_argument("--comp-name", default="Test League [Smoke]")

    args = ap.parse_args()

    if args.cmd == "inspect":
        arch = read_fmf(args.fmf.read_bytes())
        print(f"{args.fmf.name}: magic={arch.magic!r} v{arch.version} comp_flag={arch.comp_flag} root={arch.root_name!r}")
        for rel, meta, data in arch.members:
            print(f"  {rel:32s} off={meta.offset:<8d} stored={meta.stored_len:<8d} orig={meta.orig_len}")
            if meta.ext == ".aom":
                aom = DetailsAom.parse(data)
                print(f"    AOM v{aom.version}: title={aom.title!r} author={aom.author!r} steam_id={aom.steam_id}")
            elif meta.ext == ".dbc" and data[:9] == CBD_V6_HDR:
                doc = parse_cbd(data)
                hdr = {f.tag: f.value for f in doc.header.fields}
                verf = [v.value for v in hdr["verf"]] if "verf" in hdr else []
                print(f"    CBD v6: desc={hdr.get('desc')!r} auth={hdr.get('auth')!r} vers={hdr.get('vers')} "
                      f"dchc={hdr.get('dchc')} db_changes={len(doc.db_changes)} verf={verf}")
        return 0

    if args.cmd == "unpack":
        arch = read_fmf(args.fmf.read_bytes())
        for rel, meta, data in arch.members:
            dest = args.outdir / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            print(f"  wrote {dest} ({len(data)} B)")
            if meta.ext == ".dbc" and data[:9] == CBD_V6_HDR:
                tlv = zstd_decompress(data[9:])
                tlv_dest = dest.with_suffix(".tlv")
                tlv_dest.write_bytes(tlv)
                print(f"  wrote {tlv_dest} ({len(tlv)} B)")
        return 0

    if args.cmd == "roundtrip":
        arch = read_fmf(args.src.read_bytes())
        for rel, meta, data in list(arch.members):
            if meta.ext == ".dbc" and data[:9] == CBD_V6_HDR:
                doc = parse_cbd(data)
                arch.replace(rel, serialize_cbd(doc))
            elif meta.ext == ".aom":
                arch.replace(rel, DetailsAom.parse(data).serialize())
        out = write_fmf(arch)
        args.dst.parent.mkdir(parents=True, exist_ok=True)
        args.dst.write_bytes(out)
        # verify
        re_arch = read_fmf(out)
        assert len(re_arch.members) == len(arch.members)
        print(f"roundtripped {args.src.name} -> {args.dst} ({len(out)} B, {len(re_arch.members)} members)")
        return 0

    if args.cmd == "make-l4-test":
        info = make_l4_test(
            args.src, args.dst,
            title=args.title,
            comp_id=args.comp_id,
            comp_name=args.comp_name,
        )
        for k, v in info.items():
            print(f"  {k}: {v}")
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
