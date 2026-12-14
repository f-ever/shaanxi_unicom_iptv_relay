"""缓存层：EPG 持久化（SQLite）与台标本地缓存（下载 / 比对 / 替换）。"""

import hashlib
import json
import os
import time
from collections.abc import Iterable
from typing import cast

import requests

from . import iptv, store

_PROG_TTL = 1800            # 节目单缓存有效期（秒）
_LOGO_TTL = 86400           # 台标正常复查周期（秒）
_LOGO_RETRY = 3600          # 台标失败重试间隔（秒）
_LOGO_MAX = 4 * 1024 * 1024
_LOGO_DIR = os.path.join(os.path.dirname(store.DB_PATH), "logos")
_IMAGE_EXT = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/svg+xml": ".svg",
}
_ALLOWED_EXT = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg")


# ---------------- EPG（节目单） ----------------

def _load(payload: str) -> list[iptv.Program]:
    try:
        parsed = cast(object, json.loads(payload))
    except ValueError:
        return []
    if not isinstance(parsed, list):
        return []
    return cast("list[iptv.Program]", parsed)


def programs(chn: str, date: str, refresh: bool = False) -> list[iptv.Program]:
    """取某频道某天的节目：优先用 SQLite 缓存，过期或强制时才访问上游。"""
    now = int(time.time())
    row = store.epg_get(chn, date)
    if row and not refresh and now - row["updated_at"] < _PROG_TTL:
        return _load(row["payload"])
    try:
        progs = iptv.programs(chn, date)
    except Exception:
        return _load(row["payload"]) if row else []
    store.epg_put(chn, date, json.dumps(progs, ensure_ascii=False), now)
    return progs


def prefetch(codes: Iterable[str], dates: Iterable[str],
             limit: int = 60, workers: int = 8) -> int:
    """后台补缓存：只抓缺失/过期的 (频道, 日期)，单次最多 limit 个请求。"""
    from concurrent.futures import ThreadPoolExecutor

    now = time.time()
    pairs: list[tuple[str, str]] = []
    for chn in codes:
        for day in dates:
            row = store.epg_get(chn, day)
            if row is None or now - row["updated_at"] >= _PROG_TTL:
                pairs.append((chn, day))
    if limit > 0:
        pairs = pairs[:limit]
    if not pairs:
        return 0

    def one(pair: tuple[str, str]) -> None:
        _ = programs(pair[0], pair[1], refresh=True)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        _ = list(pool.map(one, pairs))
    return len(pairs)


def prune(days: int = 8) -> int:
    before = time.strftime("%Y%m%d", time.localtime(time.time() - days * 86400))
    return store.epg_prune(before)


# ---------------- 台标 ----------------

def _key(url: str) -> str:
    return hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]


def _ext(url: str, ctype: str) -> str:
    ctype = (ctype or "").split(";")[0].strip().lower()
    if ctype in _IMAGE_EXT:
        return _IMAGE_EXT[ctype]
    ext = os.path.splitext(url.split("?")[0])[1].lower()
    return ext if ext in _ALLOWED_EXT else ".img"


def _file(name: str) -> str:
    return os.path.join(_LOGO_DIR, name)


def logo_local(url: str, base: str) -> str:
    """统一输出本地台标地址；未缓存时路由会按需抓取并回退上游。

    URL 带内容指纹 `?v=sha前8位`，内容更新后自动换 URL 绕过客户端缓存。
    """
    if not url:
        return ""
    key = _key(url)
    row = store.logo_get(key)
    if row is None:                    # 先登记 URL -> key，供 /logo/<key> 反查
        store.logo_put({"key": key, "url": url, "path": "", "sha": "", "etag": "",
                        "modified": "", "updated_at": 0, "ok": 0})
    ver = row["sha"][:8] if row and row["sha"] else ""
    return "%s/logo/%s%s" % (base.rstrip("/"), key, ("?v=" + ver) if ver else "")


def logo_file(key: str) -> tuple[str, str] | None:
    """返回 (本地文件路径, 内容 sha)，用于 /logo/ 路由。"""
    row = store.logo_get(key)
    if not row or not row["ok"] or not row["path"]:
        return None
    path = _file(row["path"])
    if not os.path.exists(path):
        return None
    return path, row["sha"]


def _put_failure(url: str, key: str, row: store.LogoRow | None, now: int) -> bool:
    if row:
        store.logo_touch(key, now)          # 保留旧文件，稍后重试
        return row["ok"] == 1
    store.logo_put({"key": key, "url": url, "path": "", "sha": "", "etag": "",
                    "modified": "", "updated_at": now, "ok": 0})
    return False


def ensure_logo(url: str, force: bool = False) -> bool:
    """确保台标已缓存；内容变化时写入新文件并换新文件名（URL 带内容指纹）。"""
    if not url:
        return False
    key = _key(url)
    row = store.logo_get(key)
    now = int(time.time())
    if row and not force:
        ttl = _LOGO_TTL if row["ok"] else _LOGO_RETRY
        if now - row["updated_at"] < ttl:
            return row["ok"] == 1

    headers: dict[str, str] = {}
    if row and row["etag"]:
        headers["If-None-Match"] = row["etag"]
    if row and row["modified"]:
        headers["If-Modified-Since"] = row["modified"]
    try:
        r = requests.get(url, headers=headers, timeout=15, verify=False)
    except Exception:
        return _put_failure(url, key, row, now)

    if r.status_code == 304:
        store.logo_touch(key, now)
        return bool(row and row["ok"] == 1)

    ctype = r.headers.get("Content-Type", "")
    suffix = os.path.splitext(url.split("?")[0])[1].lower()
    looks_image = ctype.lower().startswith("image/") or suffix in _ALLOWED_EXT
    if r.status_code != 200 or not r.content or len(r.content) > _LOGO_MAX or not looks_image:
        return _put_failure(url, key, row, now)

    data = r.content
    sha = hashlib.sha256(data).hexdigest()
    if row and row["sha"] == sha and row["path"] and os.path.exists(_file(row["path"])):
        row["etag"] = r.headers.get("ETag", row["etag"])
        row["modified"] = r.headers.get("Last-Modified", row["modified"])
        row["updated_at"] = now
        row["ok"] = 1
        store.logo_put(row)
        return True

    name = "%s-%s%s" % (key, sha[:16], _ext(url, ctype))
    os.makedirs(_LOGO_DIR, exist_ok=True)
    tmp = _file(name + ".tmp")
    with open(tmp, "wb") as f:
        _ = f.write(data)
    os.replace(tmp, _file(name))
    old = row["path"] if row else ""
    store.logo_put({
        "key": key, "url": url, "path": name, "sha": sha,
        "etag": r.headers.get("ETag", ""), "modified": r.headers.get("Last-Modified", ""),
        "updated_at": now, "ok": 1,
    })
    if old and old != name:
        try:
            os.remove(_file(old))
        except OSError:
            pass
    return True


def sync_logos(urls: Iterable[str], limit: int = 0, workers: int = 8) -> int:
    """并发检查/下载台标；limit=0 表示处理全部不同 URL。"""
    from concurrent.futures import ThreadPoolExecutor

    uniq: list[str] = []
    seen: set[str] = set()
    for url in urls:
        if not url or url in seen:
            continue
        seen.add(url)
        uniq.append(url)
    if limit > 0:
        uniq = uniq[:limit]
    if not uniq:
        return 0

    def one(url: str) -> None:
        _ = ensure_logo(url)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        _ = list(pool.map(one, uniq))
    return len(uniq)


def logo_stats() -> tuple[int, int]:
    rows = store.logo_list()
    good = sum(1 for r in rows if r["ok"])
    return good, len(rows)
