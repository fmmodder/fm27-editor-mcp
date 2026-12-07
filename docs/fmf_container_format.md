# FM27 `.fmf` (`afe.` / `fmf.` v8), `details.aom` v4, and `cbd.` v6 Format

Verified directly against FM27 editor-data `.fmf` files plus shipped resource `.fmf`
archives (`format.fmf`, `editor.fmf`, `configs.fmf`), and cross-confirmed with
open-source FM27 codecs.

Reference implementation: `tools/fmf_codec.py` (read, modify, and write).
CLI inspector: `tools/fmf_codec.py inspect <file.fmf>` or `tools/fmf_parse.py <file.fmf>`.

## Retraction of Earlier Notes

Earlier versions of this file made three errors that are now corrected:
1. Header length was misread as 22 bytes (`u16@6, u32@8, ...`); the real header is **26 bytes**.
2. `tools/fmf_parse.py` misread the recursive TOC, missed members (`AFC Iran.fmf` has 3 members, not 1), and swapped `stored_len` / `orig_len`.
3. Earlier notes claimed the `.fmf` payload used a secret key hidden in `editor.exe` ("do not attempt"). In fact, **the 16-byte AES-128 key and 16-byte IV are stored in plaintext at bytes 8..40 of every member**, so there is no secret key and no DRM.
4. Earlier notes claimed small `.dbc` files are PCM/zlib; across all 64 `.dbc` files in the install, 0 are PCM (60/64 are `cbd.` v6 with the same 40-byte inline AES-128-CTR header, 2 are legacy v5 zlib-wrapped, 2 are `comps.dbc` v4 wrapping an `fmf.` v8 archive).

## 1. Container Header (26 bytes)

Identical for both `\x02\x01afe.` (editor data / user exports) and `\x02\x01fmf.` (plain game resources):

```text
Offset  Size  Type   Meaning
0..5      6   bytes  Magic: 02 01 61 66 65 2e ("afe.") or 02 01 66 6d 66 2e ("fmf.")
6..7      2   u16le  Version = 8
8         1   u8     Pad = 0
9..16     8   u64le  toc_rel: offset from byte 9 to the 9-byte TOC sub-header
17..24    8   u64le  data_rel = 17 (member payloads start at byte 9 + 17 = 26)
25        1   u8     comp_flag: 0 = raw members, 3 = zstd-compressed members
```

## 2. Member Payloads (at byte `26 + entry.offset`)

- If `comp_flag == 3`, each member is zstd-compressed before encryption.
- In `afe.` archives, every member is wrapped in a 40-byte inline-keyed AES-128-CTR envelope:

```text
0..3    u32le = 16   key length
4..7    u32le = 16   IV length
8..23   bytes[16]    plaintext AES-128 key
24..39  bytes[16]    plaintext 128-bit initial CTR counter / IV
40..    bytes[N]     AES-128-CTR(member_payload)
```

Because CTR is an unpadded stream mode, `stored_len == orig_len + 40` whenever `comp_flag == 0`
(verified across 501/501 uncompressed members).

## 3. Trailing Table of Contents (at byte `9 + toc_rel`)

- `9 + toc_rel .. 18 + toc_rel`: 9-byte marker `\x02\x01fmf.\x08\x00\x00`.
- `18 + toc_rel .. EOF`: unencrypted zstd frame holding a recursive directory tree:

```text
TocDir :=
    u32 len, utf8 dir_name
    u32 nfiles
    nfiles * (
        u32 len, utf8 stem
        u32 len, utf8 ext         # e.g. ".dbc", ".aom", ".jpg"
        u64 offset                # relative to byte 26
        u64 stored_len            # bytes stored in archive
        u64 orig_len              # original uncompressed/unencrypted bytes
        u64 mtime1
        u64 mtime2
    )
    u32 ndirs
    ndirs * TocDir
```

## 4. `_data/details.aom` v4

```text
0..5    6B   \x03\x01moa.
6..7    u16  version = 4
        str  handler       ("LEAGUE_DATA_UPDATE_TYPE_HANDLER")
        str  title
        str  description
        22B  6x 0x00 + 16x 0xFF
        str  author
        tail 4B  00 00 01 00                       (no platform ID)
          or 13B 01 00 01 00 02 + u64le steam64_id (Steamworks)
```

## 5. `<name>.dbc` (`cbd.` v6) Binary TLV Stream

- Outer framing: `\x03\x01cbd.\x06\x00\x00` (9 bytes) + single zstd frame.
- Inflated TLV layout (verified byte-exact round-trip on **176/176** local `.fmf` files):

```text
Document := header_record | meta_record | u32 db_changes_count | db_change_record[count]
Record   := u32 nfields | (tag_reversed[4], u8 0x01, u8 wire_type, value) * nfields
List     := u32 nitems  | (u8 0x01, u8 wire_type, value) * nitems
```

Observed wire types across all 176 files (~1.96M values):

| Byte | Meaning | Size |
|---|---|---|
| `0x00` | null / empty | 0 B |
| `0x01` | `int32` (`<i`) | 4 B |
| `0x02` | `flags` (reversed 4CC) | 4 B |
| `0x03` | `bool` (`<B`) | 1 B |
| `0x05` | `float64` (`<d`) | 8 B |
| `0x0A` | nested `Record` | variable |
| `0x0B` | `List` | variable |
| `0x0F` | `pair32` (`<II`, dbid + random_id) | 8 B |
| `0x11` | `int8` (`<b`) | 1 B |
| `0x12` | `int16` (`<h`) | 2 B |
| `0x13` | `uint8` (`<B`) | 1 B |
| `0x14` | `uint16` (`<H`) | 2 B |
| `0x15` | `uint32` (`<I`) | 4 B |
| `0x18` | `uint64` (`<Q`) | 8 B |
| `0x19` | `float32` (`<f`) | 4 B |
| `0x1A` | UTF-8 string (`u32 len` + bytes) | variable |
| `0x20` | packed date (`EdDt`, etc.) | 4 B |

## 6. Standalone In-Game Verification

Standalone compilation via `tools/pyramid_compiler.py` + `tools/xml_to_fmf.py` +
`tools/fmf_codec.py` (without opening `editor.exe`) has been verified end-to-end in FM27:

- Fresh random 16-byte AES-128-CTR keys/IVs per member
- Clean `_data/details.aom` v4 (`steam_id=None`)
- `cbd.` v6 binary TLV encoding Advanced Rules + `db_changes` (including newly minted
  competitions and clubs) with `verf=['27.0.0']`
- Result: loads unlocked at FM27 New Career without touching Editor 27 and simulates a full
  calendar year cleanly.

## 7. Editor Test Harness Notes

**The test harness runs headless and exits rc 0 in ~30s**, validating only the default
base database (`2700_fm`). Scenario `.scn` paths and `-leagues` are ignored, as noted in the README.

Two conditions are required for the harness:
1. Preference file `Preferences/version 2/run_fm_test.xml` with
   `<record><boolean id="value" value="true"/></record>` (CRLF).
2. Single-dash flags only, such as `-save_tests` and `-random_seed`.
