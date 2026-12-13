"""CDN authToken 缓存与自动续签（SQLite 持久化）。"""

import threading
import time
from typing import TypedDict

from . import settings
from . import store

MAX_AGE = 1800  # 秒；CDN 侧实测数小时内仍可用，这里保守复用 30 分钟

_refresh_lock = threading.Lock()


class TokenStatus(TypedDict):
    token: str
    issued: int
    source: str
    age: int | None
    valid: bool


def _valid(token: str | None) -> bool:
    parts = (token or "").split("_")
    if len(parts) != 4 or len(parts[0]) != 64:
        return False
    try:
        _ = int(parts[2])
    except ValueError:
        return False
    return True


def _issued(token: str | None) -> int:
    try:
        return int((token or "").split("_")[2])
    except (IndexError, ValueError):
        return 0


def status() -> TokenStatus:
    """供管理页展示：当前 token、签发时间、来源、剩余可用秒数。"""
    row = store.get_token()
    tok = row.get("token") or settings.get("auth_token")
    issued = row.get("issued") or _issued(tok)
    return {
        "token": tok,
        "issued": issued,
        "source": row.get("source") or ("manual" if tok == settings.get("auth_token") else ""),
        "age": int(time.time()) - issued if issued else None,
        "valid": _valid(tok),
    }


def get() -> str:
    """当前 authToken：库内缓存优先，其次配置里的备用 token。"""
    row = store.get_token()
    tok = (row.get("token") or "").strip()
    if tok:
        return tok
    return settings.get("auth_token") or ""


def save(token: str, issued: int = 0, source: str = "") -> None:
    store.put_token(token, issued=issued or _issued(token), source=source)


def refresh() -> str:
    """走官方 playauth 换一枚新的 CDN authToken 并落库。"""
    new = ""
    try:
        from . import playauth
        tok, _ = playauth.fetch(settings.get("default_chn"))
        new = tok or ""
    except Exception:
        return ""
    if not _valid(new):
        return ""
    save(new, source="playauth")
    return new


def ensure(force: bool = False) -> str:
    """返回可用 authToken；缺失或过旧时自动 playauth 现签。"""
    tok = get()
    if not force and _valid(tok) and time.time() - _issued(tok) < MAX_AGE:
        return tok
    with _refresh_lock:
        tok = get()
        if not force and _valid(tok) and time.time() - _issued(tok) < MAX_AGE:
            return tok
        new = refresh()
        return new or tok


def reload() -> str:
    """兼容旧调用：等价于 ensure(force=True)。"""
    return ensure(force=True)
