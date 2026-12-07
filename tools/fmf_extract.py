#!/usr/bin/env python3
"""Extract zstd payloads from FM27 .fmf / .dat containers across Windows, macOS, and Linux."""
from __future__ import annotations

import ctypes
import ctypes.util
import io
import pathlib
import sys

MAGIC = b"\x28\xb5\x2f\xfd"

try:
    from compression import zstd as _stdlib_zstd  # Python 3.14+
except ImportError:
    _stdlib_zstd = None

try:
    import zstandard as _zstandard  # PyPI wheel (Windows / macOS / Linux)
except ImportError:
    _zstandard = None

_ctypes_lib = None


class _Buf(ctypes.Structure):
    _fields_ = [("dst", ctypes.c_void_p), ("size", ctypes.c_size_t), ("pos", ctypes.c_size_t)]


def _load_ctypes_lib():
    global _ctypes_lib
    if _ctypes_lib is not None:
        return _ctypes_lib
    candidates = [
        ctypes.util.find_library("zstd"),
        "libzstd.so.1",
        "libzstd.dylib",
        "/opt/homebrew/lib/libzstd.dylib",
        "/usr/local/lib/libzstd.dylib",
        "zstd.dll",
        "libzstd.dll",
    ]
    for cand in candidates:
        if not cand:
            continue
        try:
            lib = ctypes.CDLL(cand)
        except OSError:
            continue
        lib.ZSTD_createDCtx.restype = ctypes.c_void_p
        lib.ZSTD_freeDCtx.argtypes = [ctypes.c_void_p]
        lib.ZSTD_DStreamInSize.restype = ctypes.c_size_t
        lib.ZSTD_DStreamOutSize.restype = ctypes.c_size_t
        lib.ZSTD_decompressStream.argtypes = [ctypes.c_void_p, ctypes.POINTER(_Buf), ctypes.POINTER(_Buf)]
        lib.ZSTD_decompressStream.restype = ctypes.c_size_t
        lib.ZSTD_isError.argtypes = [ctypes.c_size_t]
        lib.ZSTD_isError.restype = ctypes.c_uint
        _ctypes_lib = lib
        return lib
    raise RuntimeError(
        "No zstd backend available. Install the Python wheel with `pip install zstandard` "
        "(or use Python 3.14+ / install system libzstd)."
    )


def _extract_ctypes(src: bytes) -> bytes:
    lib = _load_ctypes_lib()
    srcbuf = ctypes.create_string_buffer(src, len(src))
    dctx = lib.ZSTD_createDCtx()
    outsize = lib.ZSTD_DStreamOutSize()
    inb = _Buf(ctypes.cast(srcbuf, ctypes.c_void_p), len(src), 0)
    out = bytearray()
    outbuf = ctypes.create_string_buffer(outsize)
    try:
        while inb.pos < inb.size:
            outb = _Buf(ctypes.cast(outbuf, ctypes.c_void_p), outsize, 0)
            rc = lib.ZSTD_decompressStream(dctx, ctypes.byref(outb), ctypes.byref(inb))
            if lib.ZSTD_isError(rc):
                out += ctypes.string_at(outbuf, outb.pos)
                break
            out += ctypes.string_at(outbuf, outb.pos)
            if outb.pos == 0 and rc == 0:
                nxt = src.find(MAGIC, inb.pos)
                if nxt < 0:
                    break
                inb.pos = nxt
    finally:
        lib.ZSTD_freeDCtx(dctx)
    return bytes(out)


def _extract_stdlib(src: bytes) -> bytes:
    """Decompress contiguous concatenated zstd frames (stopping at non-zstd trailer) via stdlib."""
    out = bytearray()
    pos = 0
    mv = memoryview(src)
    while pos + 4 <= len(src) and src[pos:pos + 4] == MAGIC:
        dec = _stdlib_zstd.ZstdDecompressor()
        try:
            out += dec.decompress(mv[pos:])
        except _stdlib_zstd.ZstdError:
            break
        if dec.eof:
            consumed = len(src) - pos - len(dec.unused_data)
            if consumed <= 0:
                break
            pos += consumed
        else:
            break
    return bytes(out)


def _extract_zstandard(src: bytes) -> bytes:
    """Decompress contiguous concatenated zstd frames (stopping at non-zstd trailer) via python-zstandard."""
    dctx = _zstandard.ZstdDecompressor()
    out = bytearray()
    pos = 0
    while pos + 4 <= len(src) and src[pos:pos + 4] == MAGIC:
        try:
            with dctx.stream_reader(io.BytesIO(src[pos:]), read_across_frames=False) as reader:
                chunk = reader.read()
                consumed = reader.tell()
            out += chunk
            if consumed <= 0:
                break
            pos += consumed
        except _zstandard.ZstdError:
            break
    return bytes(out)


def extract(data: bytes) -> bytes:
    """Decompress concatenated zstd frames starting at the first frame magic."""
    start = data.find(MAGIC)
    if start < 0:
        raise ValueError("no zstd frame magic found")
    src = data[start:]
    if _stdlib_zstd is not None:
        return _extract_stdlib(src)
    if _zstandard is not None:
        return _extract_zstandard(src)
    return _extract_ctypes(src)


if __name__ == "__main__":
    for p in sys.argv[1:]:
        path = pathlib.Path(p)
        raw = path.read_bytes()
        try:
            out = extract(raw)
        except Exception as e:
            print(f"{path.name}: FAILED {e}")
            continue
        dest = path.with_suffix(path.suffix + ".out")
        dest.write_bytes(out)
        print(f"{path.name}: {len(raw)} -> {len(out)} bytes -> {dest}")
