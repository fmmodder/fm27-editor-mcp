#!/usr/bin/env python3
"""Parse an FM27 .fmf container (afe. or fmf. v8) and report header + TOC members.

Delegates to tools/fmf_codec.py for exact 26-byte header parsing, recursive TOC
decoding, inline-keyed AES-128-CTR decryption, and cbd. v6 / details.aom v4
inspection.

Usage:
    python3 tools/fmf_parse.py <file.fmf> [--out DIR] [--json]
"""
from __future__ import annotations

import argparse
import json
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fmf_codec  # noqa: E402


def parse(path: Path) -> dict:
    raw = path.read_bytes()
    info: dict = {"path": str(path), "size": len(raw)}
    try:
        arch = fmf_codec.read_fmf(raw)
    except ValueError as exc:
        info["error"] = str(exc)
        return info

    ver, pad, toc_rel, data_rel, comp_flag = struct.unpack_from("<HBQQB", raw, 6)
    info.update({
        "magic": arch.magic.decode("latin-1"),
        "version": ver,
        "toc_hdr_offset": 9 + toc_rel,
        "zstd_start": 18 + toc_rel,
        "data_offset": 9 + data_rel,
        "comp_flag": comp_flag,
        "root_name": arch.root_name,
        "toc": [
            {
                "path": rel,
                "name": meta.name,
                "ext": meta.ext,
                "offset": meta.offset,
                "stored_len": meta.stored_len,
                "orig_len": meta.orig_len,
                "mtime1": meta.mtime1,
                "mtime2": meta.mtime2,
            }
            for rel, meta, _ in arch.members
        ],
    })
    return info


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("fmf")
    ap.add_argument("--out")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    p = Path(a.fmf)
    info = parse(p)
    if a.json:
        print(json.dumps(info, indent=2))
        return 0

    if "error" in info:
        print(f"{p.name}: {info['error']}")
        return 1

    print(f"{p.name}  {info['size']} bytes")
    print(f"  magic={info['magic']!r} v{info['version']} comp_flag={info['comp_flag']} "
          f"data_off={info['data_offset']} toc_hdr_off={info['toc_hdr_offset']} "
          f"zstd_start={info['zstd_start']}")
    print(f"  TOC members ({len(info['toc'])}):")
    for m in info["toc"]:
        print(f"    {m['path']:32s} off={m['offset']:<8d} stored={m['stored_len']:<8d} "
              f"orig={m['orig_len']}")

    if a.out:
        d = Path(a.out)
        d.mkdir(parents=True, exist_ok=True)
        (d / (p.name + ".toc.json")).write_text(json.dumps(info, indent=2))
        print(f"  wrote {d / (p.name + '.toc.json')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
