#!/usr/bin/env python3
"""Index FM27 base database entities from lang_db.dat + client_db.dat into SQLite.

Reads directly from the installed 2700_fm database (never guessed IDs):
  - nation (9)        from lang_db:8_9
  - city (2)          from lang_db:8_2 + client_db:table_2 (nation, lat, lon, rdui)
  - stadium (21)      from lang_db:8_21 + client_db:table_21 (city -> nation, lat, lon, rdui)
  - club (3)          from lang_db:8_3 (name, short, gender, nation)
  - comp (25)         from lang_db:8_25 + client_db:table_25 (nation, rdui)
  - local_region (47) from lang_db:8_47

Stores probe/db_index.sqlite with fast lookup indexes and per-table ID bounds
so new entities can allocate collision-free DBIDs strictly above SI's max 2000xxxxxx ID.

Usage:
    python3 tools/db_index.py build
    python3 tools/db_index.py verify
    python3 tools/db_index.py lookup club "Arsenal"
    python3 tools/db_index.py free-ids comp 5
"""
from __future__ import annotations

import csv
import json
import os
import sqlite3
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
_REPO_ROOT = str(Path(__file__).resolve().parents[1])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)
from fm27_editor_mcp import paths as _paths  # noqa: E402
from fmf_extract import extract  # noqa: E402

ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"

TABLE_TYPE_MAP = {
    "city": 2,
    "club": 3,
    "nation": 9,
    "stadium": 21,
    "comp": 25,
    "local_region": 47,
}

ENGINE_BLOCKED_NATIONS: dict[int, str] = {
    215446: (
        "Crimea (hardcoded team.cpp block 'Crimea should not be playing any matches' + 88 code checks)"
    ),
    145174: "Great Britain (56 hardcoded code checks)",
}
CLEAN_EXTINCT_NATION_SLOTS: dict[int, str] = {
    52024163: "Ireland (Pre-1922)",
    29118470: "United Arab Republic",
    82082540: "Netherlands Antilles",
    208996: "South Yemen",
    13116454: "Upper Volta",
    103277: "Zaire",
    574: "C.I.S.",
}

_CONTINENT_LANG_NAMES = (
    "Africa",
    "Asia",
    "Europe",
    "North America",
    "Oceania",
    "South America",
    "World",
)
_DEFAULT_CONTINENT_DBIDS = (1, 2, 3, 4, 5, 6, 7)


def _read_toc(raw: bytes) -> dict[str, tuple[int, int, int]]:
    toc = extract(raw[raw.rfind(ZSTD_MAGIC) :])
    entries: dict[str, tuple[int, int, int]] = {}
    pos = 0
    while True:
        idx = toc.find(b"\x04\x00\x00\x00.dat", pos)
        if idx < 0:
            break
        for back in range(1, 32):
            if idx - 4 - back >= 0:
                (ln,) = struct.unpack_from("<I", toc, idx - 4 - back)
                if ln == back:
                    name = toc[idx - back : idx].decode("utf-8", "replace")
                    offset, clen, ulen = struct.unpack_from("<QQQ", toc, idx + 8)
                    entries[name] = (offset, clen, ulen)
                    break
        pos = idx + 8
    return entries


def _read_member(raw: bytes, data_base: int, toc: dict[str, tuple[int, int, int]], name: str) -> bytes:
    offset, clen, ulen = toc[name]
    chunk = raw[data_base + offset : data_base + offset + clen]
    return extract(chunk)[:ulen]


def _rd_str(buf: bytes, off: int) -> tuple[str, int]:
    (n,) = struct.unpack_from("<I", buf, off)
    off += 4
    return buf[off : off + n].decode("utf-8", "replace"), off + n


def _parse_nations(b9: bytes) -> list[dict]:
    (cnt,) = struct.unpack_from("<I", b9, 8)
    o = 12
    out: list[dict] = []
    for _ in range(cnt):
        (dbid,) = struct.unpack_from("<I", b9, o)
        o += 4
        name, o = _rd_str(b9, o)
        o += 1
        short, o = _rd_str(b9, o)
        o += 1
        code, o = _rd_str(b9, o)
        _nat, o = _rd_str(b9, o)
        o += 1
        out.append({"dbid": dbid, "rdui": dbid, "name": name, "short_name": short, "code": code})
    return out


def _parse_cities(b2: bytes, c2: bytes, nations: list[dict]) -> list[dict]:
    (cnt,) = struct.unpack_from("<I", b2, 8)
    (c_cnt,) = struct.unpack_from("<I", c2, 8)
    if cnt != c_cnt:
        raise ValueError(f"city count mismatch: lang={cnt} client={c_cnt}")
    o = 12
    out: list[dict] = []
    for idx in range(cnt):
        (dbid,) = struct.unpack_from("<I", b2, o)
        o += 4
        name, o = _rd_str(b2, o)
        o += 2
        rec_off = 13 + idx * 43
        lat, lon = struct.unpack_from("<ff", c2, rec_off + 2)
        (nat_idx,) = struct.unpack_from("<i", c2, rec_off + 11)
        c_dbid, c_rdui = struct.unpack_from("<II", c2, rec_off + 35)
        if c_dbid != dbid:
            raise ValueError(f"city idx={idx} dbid mismatch: lang={dbid} client={c_dbid}")
        nat = nations[nat_idx] if 0 <= nat_idx < len(nations) else None
        out.append(
            {
                "dbid": dbid,
                "rdui": c_rdui,
                "name": name,
                "short_name": name,
                "nation_dbid": nat["dbid"] if nat else None,
                "lat": lat,
                "lon": lon,
            }
        )
    return out


def _parse_stadiums(b21: bytes, c21: bytes, cities: list[dict]) -> list[dict]:
    (cnt,) = struct.unpack_from("<I", b21, 8)
    (c_cnt,) = struct.unpack_from("<I", c21, 8)
    if cnt != c_cnt:
        raise ValueError(f"stadium count mismatch: lang={cnt} client={c_cnt}")
    o = 12
    out: list[dict] = []
    for idx in range(cnt):
        (dbid,) = struct.unpack_from("<I", b21, o)
        o += 4
        name, o = _rd_str(b21, o)
        alt, o = _rd_str(b21, o)
        o += 3
        rec_off = 13 + idx * 38
        (city_idx,) = struct.unpack_from("<i", c21, rec_off + 4)
        lat, lon = struct.unpack_from("<ff", c21, rec_off + 16)
        c_dbid, c_rdui = struct.unpack_from("<II", c21, rec_off + 30)
        if c_dbid != dbid:
            raise ValueError(f"stadium idx={idx} dbid mismatch: lang={dbid} client={c_dbid}")
        city = cities[city_idx] if 0 <= city_idx < len(cities) else None
        out.append(
            {
                "dbid": dbid,
                "rdui": c_rdui,
                "name": name,
                "short_name": alt or name,
                "city_dbid": city["dbid"] if city else None,
                "nation_dbid": city["nation_dbid"] if city else None,
                "lat": lat,
                "lon": lon,
            }
        )
    return out


def _parse_clubs(b3: bytes, nations: list[dict]) -> list[dict]:
    (cnt,) = struct.unpack_from("<I", b3, 8)
    o = 12
    out: list[dict] = []
    for _ in range(cnt):
        (dbid,) = struct.unpack_from("<I", b3, o)
        o += 4
        name, o = _rd_str(b3, o)
        o += 1
        short, o = _rd_str(b3, o)
        o += 1
        _s6, o = _rd_str(b3, o)
        _s3, o = _rd_str(b3, o)
        _a3, o = _rd_str(b3, o)
        o += 1
        _nick, o = _rd_str(b3, o)
        f1, f2 = struct.unpack_from("<HH", b3, o)
        o += 4
        _ltn, o = _rd_str(b3, o)
        gender = 1 if (f1 & 0x0100) else 0
        nat = nations[f2] if 0 <= f2 < len(nations) else None
        out.append(
            {
                "dbid": dbid,
                "rdui": dbid,
                "name": name,
                "short_name": short,
                "gender": gender,
                "nation_dbid": nat["dbid"] if nat else None,
            }
        )
    return out


def _parse_comps(b25: bytes, c25: bytes, nations: list[dict]) -> list[dict]:
    (cnt,) = struct.unpack_from("<I", b25, 8)
    (c_cnt,) = struct.unpack_from("<I", c25, 8)
    if cnt != c_cnt:
        raise ValueError(f"comp count mismatch: lang={cnt} client={c_cnt}")
    o = 12
    out: list[dict] = []
    for idx in range(cnt):
        (dbid,) = struct.unpack_from("<I", b25, o)
        o += 4
        name, o = _rd_str(b25, o)
        o += 1
        short, o = _rd_str(b25, o)
        o += 1
        _code, o = _rd_str(b25, o)
        o += 1
        rec_off = 13 + idx * 127
        (nat_idx,) = struct.unpack_from("<i", c25, rec_off + 57)
        c_dbid, c_rdui = struct.unpack_from("<II", c25, rec_off + 119)
        if c_dbid != dbid:
            raise ValueError(f"comp idx={idx} dbid mismatch: lang={dbid} client={c_dbid}")
        nat = nations[nat_idx] if 0 <= nat_idx < len(nations) else None
        out.append(
            {
                "dbid": dbid,
                "rdui": c_rdui,
                "name": name,
                "short_name": short,
                "nation_dbid": nat["dbid"] if nat else None,
            }
        )
    return out


def _parse_local_regions(b47: bytes) -> list[dict]:
    (cnt,) = struct.unpack_from("<I", b47, 8)
    o = 12
    out: list[dict] = []
    for _ in range(cnt):
        (dbid,) = struct.unpack_from("<I", b47, o)
        o += 4
        name, o = _rd_str(b47, o)
        o += 1
        short, o = _rd_str(b47, o)
        o += 2
        out.append({"dbid": dbid, "rdui": dbid, "name": name, "short_name": short or name})
    return out


def _parse_nation_continents(b5: bytes, c10: bytes, nations: list[dict]) -> dict[int, int]:
    """Map nation DBID -> continent DBID from lang 8_5 + client table_10."""
    cont_dbids = list(_DEFAULT_CONTINENT_DBIDS)
    for ord_idx, name in enumerate(_CONTINENT_LANG_NAMES):
        pos = b5.find(name.encode("utf-8"))
        if pos >= 8:
            (dbid,) = struct.unpack_from("<I", b5, pos - 8)
            cont_dbids[ord_idx] = int(dbid)

    nation_dbids = {n["dbid"] for n in nations}
    ends: list[int] = []
    for off in range(12, len(c10) - 11):
        _a, b, c = struct.unpack_from("<III", c10, off)
        if b == c and b in nation_dbids:
            ends.append(off + 12)
    ends.sort()

    out: dict[int, int] = {}
    prev = 12
    for end in ends:
        row = c10[prev:end]
        if len(row) >= 6:
            _, dbid, _ = struct.unpack_from("<III", c10, end - 12)
            cont_ord = struct.unpack_from("<i", row, 2)[0]
            if 0 <= cont_ord < len(cont_dbids):
                out[int(dbid)] = cont_dbids[cont_ord]
            else:
                out[int(dbid)] = -1
        prev = end
    return out


def _parse_extinct_national_teams(s24: bytes, nation_dbids: set[int]) -> dict[int, int]:
    """Map nation DBID -> extinct_national_team flag from server table_24 national-team rows (0x0B)."""
    (total_recs,) = struct.unpack_from("<I", s24, 8)
    off = 13
    out: dict[int, int] = {}
    for _ in range(total_recs):
        if off >= len(s24):
            break
        tag = s24[off]
        if tag == 0x0A:
            (n_players,) = struct.unpack_from("<H", s24, off + 34)
            p = off + 36 + n_players * 4
            p = _skip_str1(s24, p + 28)
            p = _skip_str1(s24, p)
            off = p + 12
        elif tag == 0x0B:
            b55 = s24[off + 55]
            (n_players,) = struct.unpack_from("<H", s24, off + 88)
            p = off + 90 + n_players * 4
            p = _skip_str1(s24, p + 28)
            p = _skip_str1(s24, p)
            _tidx, dbid, _rdui = struct.unpack_from("<III", s24, p)
            if dbid in nation_dbids:
                out[int(dbid)] = 1 if b55 != 0 else 0
            off = p + 12
        else:
            break
    return out


def _skip_str1(buf: bytes, off: int) -> int:
    (n,) = struct.unpack_from("<I", buf, off)
    return off + 4 + n + 1


def _parse_team_divisions(
    s24: bytes, clubs: list[dict], comps: list[dict]
) -> dict[int, tuple[int | None, int | None]]:
    """Parse server_db.dat table_24 (teams) to map club_dbid -> (division_dbid, last_division_dbid)."""
    (total_recs,) = struct.unpack_from("<I", s24, 8)
    off = 13
    n_clubs = len(clubs)
    n_comps = len(comps)
    out: dict[int, tuple[int | None, int | None]] = {}
    for _ in range(total_recs):
        if off >= len(s24):
            break
        tag = s24[off]
        if tag == 0x0A:
            div_idx, last_div_idx = struct.unpack_from("<ii", s24, off + 5)
            (n_players,) = struct.unpack_from("<H", s24, off + 34)
            p = off + 36 + n_players * 4
            (cidx,) = struct.unpack_from("<i", s24, p + 24)
            p = _skip_str1(s24, p + 28)
            p = _skip_str1(s24, p)
            _tidx, dbid, _rdui = struct.unpack_from("<III", s24, p)
            if 0 <= cidx < n_clubs and dbid == clubs[cidx]["dbid"]:
                div_dbid = comps[div_idx]["dbid"] if 0 <= div_idx < n_comps else None
                last_dbid = comps[last_div_idx]["dbid"] if 0 <= last_div_idx < n_comps else None
                out[dbid] = (div_dbid, last_dbid)
            off = p + 12
        elif tag == 0x0B:
            (n_players,) = struct.unpack_from("<H", s24, off + 88)
            p = off + 90 + n_players * 4
            p = _skip_str1(s24, p + 28)
            p = _skip_str1(s24, p)
            off = p + 12
        else:
            break
    return out


def _source_identity(base: Path) -> str:
    files = {}
    for name in ("lang_db.dat", "client_db.dat", "server_db.dat"):
        path = base / name
        try:
            stat = path.stat()
        except FileNotFoundError:
            if name != "server_db.dat":
                raise
            files[name] = None
        else:
            files[name] = [str(path.resolve()), stat.st_dev, stat.st_ino, stat.st_size,
                           stat.st_mtime_ns, stat.st_ctime_ns]
    return json.dumps(files, sort_keys=True)


def _index_matches(conn: sqlite3.Connection, source: str) -> bool:
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='index_source'").fetchone():
        return False
    row = conn.execute("SELECT identity FROM index_source").fetchone()
    return row is not None and row[0] == source


def build(force: bool = False, db_dir: Path | None = None, out_path: Path | None = None) -> Path:
    dest = out_path or _paths.db_index_path()
    base = db_dir or _paths.base_db_dir()
    source = _source_identity(base)
    if dest.exists() and not force:
        conn = sqlite3.connect(dest.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            if _index_matches(conn, source):
                return dest
        finally:
            conn.close()
    lang_raw = (base / "lang_db.dat").read_bytes()
    client_raw = (base / "client_db.dat").read_bytes()
    lang_base = lang_raw.find(ZSTD_MAGIC)
    client_base = client_raw.find(ZSTD_MAGIC)
    lang_toc = _read_toc(lang_raw)
    client_toc = _read_toc(client_raw)

    nations = _parse_nations(_read_member(lang_raw, lang_base, lang_toc, "8_9"))
    cities = _parse_cities(
        _read_member(lang_raw, lang_base, lang_toc, "8_2"),
        _read_member(client_raw, client_base, client_toc, "table_2"),
        nations,
    )
    stadiums = _parse_stadiums(
        _read_member(lang_raw, lang_base, lang_toc, "8_21"),
        _read_member(client_raw, client_base, client_toc, "table_21"),
        cities,
    )
    clubs = _parse_clubs(_read_member(lang_raw, lang_base, lang_toc, "8_3"), nations)
    comps = _parse_comps(
        _read_member(lang_raw, lang_base, lang_toc, "8_25"),
        _read_member(client_raw, client_base, client_toc, "table_25"),
        nations,
    )
    local_regions = _parse_local_regions(_read_member(lang_raw, lang_base, lang_toc, "8_47"))

    nation_continents: dict[int, int] | None = None
    if "8_5" in lang_toc and "table_10" in client_toc:
        b5 = _read_member(lang_raw, lang_base, lang_toc, "8_5")
        c10 = _read_member(client_raw, client_base, client_toc, "table_10")
        nation_continents = _parse_nation_continents(b5, c10, nations)

    nation_dbid_set = {n["dbid"] for n in nations}
    extinct_national: dict[int, int] | None = None

    server_path = base / "server_db.dat"
    if server_path.is_file():
        server_raw = server_path.read_bytes()
        server_base = server_raw.find(ZSTD_MAGIC)
        server_toc = _read_toc(server_raw)
        if "table_24" in server_toc:
            s24 = _read_member(server_raw, server_base, server_toc, "table_24")
            club_divs = _parse_team_divisions(s24, clubs, comps)
            for cl in clubs:
                div_pair = club_divs.get(cl["dbid"])
                if div_pair is not None:
                    cl["division_dbid"], cl["last_division_dbid"] = div_pair
            extinct_national = _parse_extinct_national_teams(s24, nation_dbid_set)

    nat_name = {n["dbid"]: n["name"] for n in nations}

    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".sqlite.tmp")
    if tmp.exists():
        tmp.unlink()
    conn = sqlite3.connect(str(tmp))
    try:
        conn.executescript(
            """
            CREATE TABLE index_source (identity TEXT NOT NULL);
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
                continent_dbid INTEGER,
                extinct_national_team INTEGER,
                PRIMARY KEY (entity_type, dbid)
            );
            CREATE TABLE table_bounds (
                entity_type TEXT PRIMARY KEY,
                table_type_id INTEGER NOT NULL,
                row_count INTEGER NOT NULL,
                max_dbid INTEGER NOT NULL,
                max_2000_dbid INTEGER NOT NULL,
                next_free_dbid INTEGER NOT NULL
            );
            """
        )

        groups = {
            "nation": nations,
            "city": cities,
            "stadium": stadiums,
            "club": clubs,
            "comp": comps,
            "local_region": local_regions,
        }
        for etype, rows in groups.items():
            ttype = TABLE_TYPE_MAP[etype]
            db_rows = []
            max_dbid = 0
            max_2000 = 2000000000
            for r in rows:
                dbid = r["dbid"]
                rdui = r["rdui"]
                uid = (rdui << 32) | dbid
                ndbid = dbid if etype == "nation" else r.get("nation_dbid")
                nname = nat_name.get(ndbid) if ndbid is not None else None
                cont_dbid: int | None = None
                extinct_nt: int | None = None
                if etype == "nation":
                    if nation_continents is not None:
                        cont_dbid = nation_continents.get(dbid)
                    if extinct_national is not None:
                        extinct_nt = extinct_national.get(dbid)
                db_rows.append(
                    (
                        etype,
                        ttype,
                        dbid,
                        rdui,
                        uid,
                        r["name"],
                        r.get("short_name"),
                        r.get("code"),
                        r.get("gender", 0),
                        ndbid,
                        nname,
                        r.get("city_dbid"),
                        r.get("lat"),
                        r.get("lon"),
                        r.get("division_dbid"),
                        r.get("last_division_dbid"),
                        cont_dbid,
                        extinct_nt,
                    )
                )
                if dbid > max_dbid:
                    max_dbid = dbid
                if 2000000000 <= dbid < 2147483647 and dbid > max_2000:
                    max_2000 = dbid
            conn.executemany(
                "INSERT OR IGNORE INTO entities VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                db_rows,
            )
            conn.execute(
                "INSERT INTO table_bounds VALUES (?,?,?,?,?,?)",
                (etype, ttype, len(rows), max_dbid, max_2000, max_2000 + 1),
            )

        conn.executescript(
            """
            CREATE INDEX idx_entities_name ON entities(entity_type, lower(name));
            CREATE INDEX idx_entities_short ON entities(entity_type, lower(short_name));
            CREATE INDEX idx_entities_nation ON entities(entity_type, nation_dbid);
            CREATE INDEX idx_entities_division ON entities(entity_type, division_dbid);
            """
        )
        conn.execute("INSERT INTO index_source VALUES (?)", (source,))
        conn.commit()
    finally:
        conn.close()
    if _source_identity(base) != source:
        tmp.unlink()
        raise ValueError("FM27 base database changed during indexing; rerun fm27-editor-mcp init")
    tmp.replace(dest)
    return dest


def _entity_columns(conn: sqlite3.Connection) -> set[str]:
    return {r[1] for r in conn.execute("PRAGMA table_info(entities)").fetchall()}


def _has_division_column(conn: sqlite3.Connection) -> bool:
    return "division_dbid" in _entity_columns(conn)


def _connect(index_path: Path | None = None, *, read_only: bool = False) -> sqlite3.Connection:
    default = _paths.db_index_path().resolve()
    path = index_path.resolve() if index_path is not None else default
    uri = path.as_uri() + "?mode=ro"
    if not path.exists() and not read_only:
        build(out_path=path)
    conn = sqlite3.connect(uri, uri=True)
    if path == default:
        try:
            source = _source_identity(_paths.base_db_dir())
            if not _index_matches(conn, source):
                raise ValueError("FM27 entity index does not match the selected database; rerun fm27-editor-mcp init")
        except BaseException:
            conn.close()
            raise
    conn.row_factory = sqlite3.Row
    return conn


def lookup(
    entity_type: str,
    query: str = "",
    nation_dbid: int | None = None,
    gender: int | None = None,
    division_dbid: int | None = None,
    limit: int = 20,
    index_path: Path | None = None,
) -> list[dict]:
    conn = _connect(index_path)
    try:
        q = (query or "").strip().lower()
        sql = "SELECT * FROM entities WHERE entity_type = ?"
        params: list = [entity_type]
        if q:
            sql += " AND (lower(name) = ? OR lower(short_name) = ? OR lower(name) LIKE ? OR lower(short_name) LIKE ?)"
            params.extend([q, q, f"%{q}%", f"%{q}%"])
        if nation_dbid is not None:
            sql += " AND nation_dbid = ?"
            params.append(nation_dbid)
        if gender is not None:
            sql += " AND gender = ?"
            params.append(gender)
        if division_dbid is not None:
            if not _has_division_column(conn):
                return []
            sql += " AND division_dbid = ?"
            params.append(division_dbid)
        if q:
            sql += " ORDER BY (CASE WHEN lower(name)=? THEN 0 WHEN lower(short_name)=? THEN 1 ELSE 2 END), dbid LIMIT ?"
            params.extend([q, q, limit])
        else:
            sql += " ORDER BY dbid LIMIT ?"
            params.append(limit)
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


def get_division_clubs(comp_dbid: int, index_path: Path | None = None) -> list[dict]:
    """Return every base-DB club currently assigned to competition `comp_dbid`."""
    conn = _connect(index_path)
    try:
        if not _has_division_column(conn):
            return []
        rows = conn.execute(
            "SELECT * FROM entities WHERE entity_type = 'club' AND division_dbid = ? ORDER BY dbid",
            (int(comp_dbid),),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_by_dbid(entity_type: str, dbid: int, index_path: Path | None = None) -> dict | None:
    conn = _connect(index_path)
    try:
        row = conn.execute(
            "SELECT * FROM entities WHERE entity_type = ? AND dbid = ?",
            (entity_type, dbid),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def bounds(index_path: Path | None = None) -> list[dict]:
    conn = _connect(index_path)
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM table_bounds ORDER BY table_type_id").fetchall()]
    finally:
        conn.close()


def allocate_free_dbids(
    entity_type: str, count: int, start_after: int | None = None, index_path: Path | None = None
) -> list[int]:
    """Return `count` guaranteed-unclaimed 2000xxxxxx DBIDs for `entity_type`."""
    conn = _connect(index_path)
    try:
        row = conn.execute(
            "SELECT next_free_dbid FROM table_bounds WHERE entity_type = ?",
            (entity_type,),
        ).fetchone()
        if not row:
            raise ValueError(f"unknown entity_type: {entity_type!r}")
        cand = max(int(row["next_free_dbid"]), (start_after + 1) if start_after else 0)
        taken = {
            r[0]
            for r in conn.execute(
                "SELECT dbid FROM entities WHERE entity_type = ? AND dbid >= ?",
                (entity_type, cand),
            ).fetchall()
        }
        out: list[int] = []
        while len(out) < count:
            if cand not in taken:
                out.append(cand)
            cand += 1
        return out
    finally:
        conn.close()


def verify(index_path: Path | None = None) -> dict:
    conn = _connect(index_path)
    try:
        checks = {
            "england": get_by_dbid("nation", 765, index_path),
            "new_caledonia": get_by_dbid("nation", 129532, index_path),
            "premier_league": get_by_dbid("comp", 11, index_path),
            "ncl_super_ligue": get_by_dbid("comp", 8457145, index_path),
            "arsenal": get_by_dbid("club", 602, index_path),
        }
        epl_clubs = get_division_clubs(11, index_path)
        ncl_clubs = get_division_clubs(8457145, index_path)
        ok = (
            all(v is not None for v in checks.values())
            and len(epl_clubs) == 20
            and len(ncl_clubs) == 10
        )
        return {
            "ok": ok,
            "premier_league_club_count": len(epl_clubs),
            "ncl_super_ligue_club_count": len(ncl_clubs),
            "bounds": bounds(index_path),
            "checks": {k: (v["name"] if v else None) for k, v in checks.items()},
        }
    finally:
        conn.close()


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "build"
    if cmd == "build":
        p = build(force=True)
        for b in bounds(p):
            print(
                f"{b['entity_type']:13s} (table {b['table_type_id']:2d}): "
                f"{b['row_count']:6d} rows | max_2000={b['max_2000_dbid']} | next_free={b['next_free_dbid']}"
            )
    elif cmd == "verify":
        import json
        res = verify()
        print(json.dumps(res, indent=2))
        sys.exit(0 if res["ok"] else 1)
    elif cmd == "lookup":
        import json
        et, q = sys.argv[2], sys.argv[3]
        nat = int(sys.argv[4]) if len(sys.argv) > 4 else None
        print(json.dumps(lookup(et, q, nation_dbid=nat), indent=2))
    elif cmd == "free-ids":
        et, n = sys.argv[2], int(sys.argv[3])
        print(allocate_free_dbids(et, n))
    else:
        print("usage: db_index.py [build|verify|lookup <type> <query> [nation_dbid]|free-ids <type> <count>]")
