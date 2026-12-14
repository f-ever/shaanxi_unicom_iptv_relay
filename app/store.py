"""SQLite 存储层：设置项 + authToken 缓存。

只依赖标准库；连接按需创建（WAL 模式，多线程安全）。
数据库路径可用环境变量 `IPTV_DB` 覆盖，默认 `server/data/iptv.db`。
"""

import json
import os
import sqlite3
import sys
import time
from collections.abc import Iterable, Mapping
from typing import TypedDict, cast


def _runtime_base() -> str:
    """源码运行时为 `server/`；PyInstaller 打包后为可执行文件所在目录。"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


_BASE = _runtime_base()
DB_PATH = os.environ.get("IPTV_DB") or os.path.join(_BASE, "data", "iptv.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL DEFAULT '',
    updated_at INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS token (
    id         INTEGER PRIMARY KEY CHECK (id = 1),
    token      TEXT NOT NULL DEFAULT '',
    issued     INTEGER NOT NULL DEFAULT 0,
    source     TEXT NOT NULL DEFAULT '',
    updated_at INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS channels (
    code       TEXT PRIMARY KEY,
    name       TEXT NOT NULL DEFAULT '',
    sort       INTEGER NOT NULL DEFAULT 0,
    enabled    INTEGER NOT NULL DEFAULT 1,
    is_primary INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS auth (
    id          INTEGER PRIMARY KEY CHECK (id = 1),
    username    TEXT NOT NULL DEFAULT 'admin',
    pass_hash   TEXT NOT NULL DEFAULT '',
    version     INTEGER NOT NULL DEFAULT 1,
    must_change INTEGER NOT NULL DEFAULT 0,
    updated_at  INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS name_rules (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    pattern    TEXT NOT NULL,
    replacement TEXT NOT NULL DEFAULT '',
    enabled    INTEGER NOT NULL DEFAULT 1,
    sort       INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS epg_cache (
    chn        TEXT NOT NULL,
    date       TEXT NOT NULL,
    payload    TEXT NOT NULL,
    updated_at INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (chn, date)
);
CREATE TABLE IF NOT EXISTS logos (
    key        TEXT PRIMARY KEY,
    url        TEXT NOT NULL,
    path       TEXT NOT NULL DEFAULT '',
    sha        TEXT NOT NULL DEFAULT '',
    etag       TEXT NOT NULL DEFAULT '',
    modified   TEXT NOT NULL DEFAULT '',
    updated_at INTEGER NOT NULL DEFAULT 0,
    ok         INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS subscriptions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL DEFAULT '',
    token       TEXT NOT NULL UNIQUE,
    cidrs       TEXT NOT NULL DEFAULT '',
    enable_m3u  INTEGER NOT NULL DEFAULT 1,
    enable_epg  INTEGER NOT NULL DEFAULT 1,
    epg_days    INTEGER NOT NULL DEFAULT 2,
    channels    TEXT NOT NULL DEFAULT '[]',
    enabled     INTEGER NOT NULL DEFAULT 1,
    updated_at  INTEGER NOT NULL DEFAULT 0
);
"""


class TokenRow(TypedDict):
    token: str
    issued: int
    source: str
    updated_at: int


class ChannelPref(TypedDict):
    name: str
    sort: int
    enabled: int
    primary: int


class NameRule(TypedDict):
    id: int
    pattern: str
    replacement: str
    enabled: int
    sort: int


class AuthRow(TypedDict):
    username: str
    pass_hash: str
    version: int
    must_change: int


class EpgRow(TypedDict):
    payload: str
    updated_at: int


class LogoRow(TypedDict):
    key: str
    url: str
    path: str
    sha: str
    etag: str
    modified: str
    updated_at: int
    ok: int


class SubRow(TypedDict):
    id: int
    name: str
    token: str
    cidrs: str
    enable_m3u: int
    enable_epg: int
    epg_days: int
    channels: str
    enabled: int
    updated_at: int


def _as_str(v: object, default: str = "") -> str:
    return default if v is None else str(v)


def _as_int(v: object, default: int = 0) -> int:
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        return int(v)
    if isinstance(v, str):
        s = v.strip()
        if s.lstrip("-").isdigit():
            return int(s)
    return default


def _obj(row: sqlite3.Row) -> dict[str, object]:
    """Row -> 普通 dict，值统一为 object，避免 Any 向下游扩散。"""
    return cast("dict[str, object]", dict(row))


def _cell(row: sqlite3.Row, index: int) -> object:
    return cast(object, row[index])


def _rows(cur: sqlite3.Cursor) -> list[sqlite3.Row]:
    return cast("list[sqlite3.Row]", cur.fetchall())


def _fetchone(cur: sqlite3.Cursor) -> sqlite3.Row | None:
    return cast("sqlite3.Row | None", cur.fetchone())


def _connect() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    _ = conn.execute("PRAGMA journal_mode=WAL")
    _ = conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def init() -> None:
    with _connect() as conn:
        _ = conn.executescript(SCHEMA)
        # 兼容旧库：channels 表后来加了 primary 列
        cols = {_as_str(_obj(r)["name"]) for r in _rows(conn.execute("PRAGMA table_info(channels)"))}
        if "is_primary" not in cols:
            _ = conn.execute("ALTER TABLE channels ADD COLUMN is_primary INTEGER NOT NULL DEFAULT 0")


def get_all() -> dict[str, str]:
    init()
    with _connect() as conn:
        rows = _rows(conn.execute("SELECT key, value FROM settings"))
    return {_as_str(_obj(r)["key"]): _as_str(_obj(r)["value"]) for r in rows}


def put_many(items: Mapping[str, str]) -> None:
    now = int(time.time())
    init()
    with _connect() as conn:
        _ = conn.executemany(
            "INSERT INTO settings(key, value, updated_at) VALUES(?,?,?) "
            + "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            [(k, str(v), now) for k, v in items.items()],
        )


def get_token() -> TokenRow:
    init()
    with _connect() as conn:
        row = _fetchone(conn.execute(
            "SELECT token, issued, source, updated_at FROM token WHERE id=1"))
    if not row:
        return {"token": "", "issued": 0, "source": "", "updated_at": 0}
    d = _obj(row)
    return {
        "token": _as_str(d["token"]),
        "issued": _as_int(d["issued"]),
        "source": _as_str(d["source"]),
        "updated_at": _as_int(d["updated_at"]),
    }


def put_token(token: str, issued: int = 0, source: str = "") -> None:
    init()
    with _connect() as conn:
        _ = conn.execute(
            "INSERT INTO token(id, token, issued, source, updated_at) VALUES(1,?,?,?,?) "
            + "ON CONFLICT(id) DO UPDATE SET token=excluded.token, issued=excluded.issued, "
            + "source=excluded.source, updated_at=excluded.updated_at",
            (token, int(issued or 0), source or "", int(time.time())),
        )


def stats() -> dict[str, object]:
    """返回 {settings: n, token_issued: ts, db: path}，供管理页展示。"""
    init()
    with _connect() as conn:
        n_row = _fetchone(conn.execute("SELECT COUNT(*) FROM settings"))
        ch_row = _fetchone(conn.execute("SELECT COUNT(*) FROM channels"))
    tok = get_token()
    return {
        "settings": _as_int(_cell(n_row, 0) if n_row else 0),
        "channels": _as_int(_cell(ch_row, 0) if ch_row else 0),
        "token_issued": tok.get("issued", 0),
        "db": DB_PATH,
    }


# ---------------- 频道偏好 ----------------

def channel_prefs() -> dict[str, ChannelPref]:
    init()
    with _connect() as conn:
        rows = _rows(conn.execute(
            "SELECT code, name, sort, enabled, is_primary FROM channels"))
    out: dict[str, ChannelPref] = {}
    for r in rows:
        d = _obj(r)
        out[_as_str(d["code"])] = {
            "name": _as_str(d["name"]),
            "sort": _as_int(d["sort"]),
            "enabled": _as_int(d["enabled"], 1),
            "primary": _as_int(d["is_primary"]),
        }
    return out


def put_channel_prefs(items: Iterable[Mapping[str, object]]) -> None:
    """items: [{code, name?, sort?, enabled?, primary?}]，只更新给出的字段。"""
    now = int(time.time())
    init()
    with _connect() as conn:
        for it in items:
            code = it.get("code")
            if not isinstance(code, str) or not code:
                continue
            row = _fetchone(conn.execute(
                "SELECT name, sort, enabled, is_primary FROM channels WHERE code=?",
                (code,)))
            cur: dict[str, object] = _obj(row) if row else {}
            name = it.get("name", _as_str(cur.get("name")))
            sort = _as_int(it.get("sort"), _as_int(cur.get("sort")))
            enabled = _as_int(it.get("enabled"), _as_int(cur.get("enabled"), 1))
            primary = _as_int(it.get("primary"), _as_int(cur.get("is_primary")))
            _ = conn.execute(
                "INSERT INTO channels(code, name, sort, enabled, is_primary, updated_at) "
                + "VALUES(?,?,?,?,?,?) "
                + "ON CONFLICT(code) DO UPDATE SET name=excluded.name, sort=excluded.sort, "
                + "enabled=excluded.enabled, is_primary=excluded.is_primary, "
                + "updated_at=excluded.updated_at",
                (code, _as_str(name), sort, enabled, primary, now),
            )


# ---------------- 名称替换规则 ----------------

def rules() -> list[NameRule]:
    init()
    with _connect() as conn:
        rows = _rows(conn.execute(
            "SELECT id, pattern, replacement, enabled, sort FROM name_rules "
            + "ORDER BY sort, id"))
    out: list[NameRule] = []
    for r in rows:
        d = _obj(r)
        out.append({
            "id": _as_int(d["id"]),
            "pattern": _as_str(d["pattern"]),
            "replacement": _as_str(d["replacement"]),
            "enabled": _as_int(d["enabled"], 1),
            "sort": _as_int(d["sort"]),
        })
    return out


def replace_rules(rows: Iterable[Mapping[str, object]]) -> None:
    """整表替换：rows=[{pattern, replacement, enabled}]。"""
    init()
    with _connect() as conn:
        _ = conn.execute("DELETE FROM name_rules")
        for i, r in enumerate(rows):
            _ = conn.execute(
                "INSERT INTO name_rules(pattern, replacement, enabled, sort) VALUES(?,?,?,?)",
                (_as_str(r.get("pattern", "")), _as_str(r.get("replacement", "")),
                 _as_int(r.get("enabled"), 1), _as_int(r.get("sort"), 0) or i),
            )


# ---------------- 管理登录（单用户） ----------------

def get_auth() -> AuthRow:
    init()
    with _connect() as conn:
        row = _fetchone(conn.execute(
            "SELECT username, pass_hash, version, must_change FROM auth WHERE id=1"))
    if not row:
        return {"username": "admin", "pass_hash": "", "version": 1, "must_change": 0}
    d = _obj(row)
    return {
        "username": _as_str(d["username"], "admin"),
        "pass_hash": _as_str(d["pass_hash"]),
        "version": _as_int(d["version"], 1),
        "must_change": _as_int(d["must_change"]),
    }


def put_auth(username: str | None = None, pass_hash: str | None = None,
             must_change: int | None = None, bump: bool = False) -> None:
    init()
    cur = get_auth()
    with _connect() as conn:
        _ = conn.execute(
            "INSERT INTO auth(id, username, pass_hash, version, must_change, updated_at) "
            + "VALUES(1,?,?,?,?,?) "
            + "ON CONFLICT(id) DO UPDATE SET username=excluded.username, "
            + "pass_hash=excluded.pass_hash, version=excluded.version, "
            + "must_change=excluded.must_change, updated_at=excluded.updated_at",
            (username if username is not None else cur["username"],
             pass_hash if pass_hash is not None else cur["pass_hash"],
             int(cur["version"]) + (1 if bump else 0),
             int(must_change if must_change is not None else cur["must_change"]),
             int(time.time())),
        )


def get_setting(key: str, default: str = "") -> str:
    init()
    with _connect() as conn:
        row = _fetchone(conn.execute("SELECT value FROM settings WHERE key=?", (key,)))
    return _as_str(_obj(row)["value"], default) if row else default


def put_setting(key: str, value: str) -> None:
    put_many({key: value})


# ---------------- EPG 持久化缓存 ----------------

def epg_get(chn: str, date: str) -> EpgRow | None:
    init()
    with _connect() as conn:
        row = _fetchone(conn.execute(
            "SELECT payload, updated_at FROM epg_cache WHERE chn=? AND date=?", (chn, date)))
    if not row:
        return None
    d = _obj(row)
    return {"payload": _as_str(d["payload"]), "updated_at": _as_int(d["updated_at"])}


def epg_put(chn: str, date: str, payload: str, updated_at: int | None = None) -> None:
    init()
    with _connect() as conn:
        _ = conn.execute(
            "INSERT INTO epg_cache(chn, date, payload, updated_at) VALUES(?,?,?,?) "
            + "ON CONFLICT(chn, date) DO UPDATE SET payload=excluded.payload, "
            + "updated_at=excluded.updated_at",
            (chn, date, payload, int(updated_at if updated_at is not None else time.time())))


def epg_prune(before: str) -> int:
    """删除早于 yyyyMMdd 的节目缓存，返回删除行数。"""
    init()
    with _connect() as conn:
        cur = conn.execute("DELETE FROM epg_cache WHERE date < ?", (before,))
        return int(cur.rowcount)


# ---------------- 台标缓存 ----------------

def logo_get(key: str) -> LogoRow | None:
    init()
    with _connect() as conn:
        row = _fetchone(conn.execute(
            "SELECT key, url, path, sha, etag, modified, updated_at, ok FROM logos WHERE key=?",
            (key,)))
    if not row:
        return None
    d = _obj(row)
    return {
        "key": _as_str(d["key"]),
        "url": _as_str(d["url"]),
        "path": _as_str(d["path"]),
        "sha": _as_str(d["sha"]),
        "etag": _as_str(d["etag"]),
        "modified": _as_str(d["modified"]),
        "updated_at": _as_int(d["updated_at"]),
        "ok": _as_int(d["ok"]),
    }


def logo_put(row: LogoRow) -> None:
    init()
    with _connect() as conn:
        _ = conn.execute(
            "INSERT INTO logos(key, url, path, sha, etag, modified, updated_at, ok) "
            + "VALUES(?,?,?,?,?,?,?,?) "
            + "ON CONFLICT(key) DO UPDATE SET url=excluded.url, path=excluded.path, "
            + "sha=excluded.sha, etag=excluded.etag, modified=excluded.modified, "
            + "updated_at=excluded.updated_at, ok=excluded.ok",
            (row["key"], row["url"], row["path"], row["sha"], row["etag"],
             row["modified"], row["updated_at"], row["ok"]))


def logo_touch(key: str, updated_at: int | None = None) -> None:
    init()
    with _connect() as conn:
        _ = conn.execute("UPDATE logos SET updated_at=? WHERE key=?",
                         (int(updated_at if updated_at is not None else time.time()), key))


def logo_list() -> list[LogoRow]:
    init()
    with _connect() as conn:
        rows = _rows(conn.execute(
            "SELECT key, url, path, sha, etag, modified, updated_at, ok FROM logos"))
    out: list[LogoRow] = []
    for r in rows:
        d = _obj(r)
        out.append({
            "key": _as_str(d["key"]),
            "url": _as_str(d["url"]),
            "path": _as_str(d["path"]),
            "sha": _as_str(d["sha"]),
            "etag": _as_str(d["etag"]),
            "modified": _as_str(d["modified"]),
            "updated_at": _as_int(d["updated_at"]),
            "ok": _as_int(d["ok"]),
        })
    return out


# ---------------- 对外订阅 ----------------

def _sub_obj(row: sqlite3.Row) -> SubRow:
    d = _obj(row)
    return {
        "id": _as_int(d["id"]),
        "name": _as_str(d["name"]),
        "token": _as_str(d["token"]),
        "cidrs": _as_str(d["cidrs"]),
        "enable_m3u": _as_int(d["enable_m3u"], 1),
        "enable_epg": _as_int(d["enable_epg"], 1),
        "epg_days": _as_int(d["epg_days"], 2),
        "channels": _as_str(d["channels"], "[]"),
        "enabled": _as_int(d["enabled"], 1),
        "updated_at": _as_int(d["updated_at"]),
    }


_SUB_COLS = ("id, name, token, cidrs, enable_m3u, enable_epg, epg_days, "
             "channels, enabled, updated_at")


def sub_list() -> list[SubRow]:
    init()
    with _connect() as conn:
        rows = _rows(conn.execute(
            "SELECT " + _SUB_COLS + " FROM subscriptions ORDER BY id"))
    return [_sub_obj(r) for r in rows]


def sub_get(sid: int) -> SubRow | None:
    init()
    with _connect() as conn:
        row = _fetchone(conn.execute(
            "SELECT " + _SUB_COLS + " FROM subscriptions WHERE id=?", (sid,)))
    return _sub_obj(row) if row else None


def sub_by_token(token: str) -> SubRow | None:
    init()
    with _connect() as conn:
        row = _fetchone(conn.execute(
            "SELECT " + _SUB_COLS + " FROM subscriptions WHERE token=?", (token,)))
    return _sub_obj(row) if row else None


def sub_create(name: str, token: str, cidrs: str, enable_m3u: int,
               enable_epg: int, epg_days: int, selected: Iterable[str]) -> int:
    init()
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO subscriptions(name, token, cidrs, enable_m3u, enable_epg, "
            + "epg_days, channels, enabled, updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (name, token, cidrs, int(enable_m3u), int(enable_epg), int(epg_days),
             json.dumps(list(selected), ensure_ascii=False), 1, int(time.time())))
        last = cur.lastrowid
    return int(last or 0)


def sub_update(sid: int, name: str, cidrs: str, enable_m3u: int,
               enable_epg: int, epg_days: int, selected: Iterable[str],
               enabled: int) -> None:
    init()
    with _connect() as conn:
        _ = conn.execute(
            "UPDATE subscriptions SET name=?, cidrs=?, enable_m3u=?, enable_epg=?, "
            + "epg_days=?, channels=?, enabled=?, updated_at=? WHERE id=?",
            (name, cidrs, int(enable_m3u), int(enable_epg), int(epg_days),
             json.dumps(list(selected), ensure_ascii=False), int(enabled),
             int(time.time()), sid))


def sub_delete(sid: int) -> None:
    init()
    with _connect() as conn:
        _ = conn.execute("DELETE FROM subscriptions WHERE id=?", (sid,))


def sub_set_token(sid: int, token: str) -> None:
    init()
    with _connect() as conn:
        _ = conn.execute("UPDATE subscriptions SET token=?, updated_at=? WHERE id=?",
                         (token, int(time.time()), sid))


def sub_selected(row: SubRow) -> list[str]:
    """订阅勾选的频道名（兼容旧版按源 code 保存的数据）。"""
    try:
        parsed = cast(object, json.loads(row["channels"]))
    except ValueError:
        return []
    if not isinstance(parsed, list):
        return []
    return [x for x in cast("list[object]", parsed) if isinstance(x, str)]


def delete_channel_prefs(codes: Iterable[str]) -> int:
    """删除已从上游消失的源设置，返回删除行数。"""
    init()
    n = 0
    with _connect() as conn:
        for code in codes:
            cur = conn.execute("DELETE FROM channels WHERE code=?", (code,))
            n += int(cur.rowcount)
    return n
