"""运行期设置：默认值 + SQLite 覆盖，带归一化与校验。"""

import re
import threading
import time
from collections.abc import Mapping

from . import config
from . import store

_lock = threading.RLock()
_cache: dict[str, str] | None = None
_cache_ts = 0.0
_TTL = 5.0


def _normalize(key: str, value: object) -> str:
    v = ("" if value is None else str(value)).strip()
    if key == "mac":
        hexs = re.sub(r"[^0-9a-fA-F]", "", v).lower()
        if len(hexs) == 12:
            v = ":".join(hexs[i:i + 2] for i in range(0, 12, 2))
        else:
            v = v.lower()
    elif key in ("sn", "account", "partner", "default_chn"):
        v = v.upper() if key in ("sn", "partner") else v
    elif key in ("cdn_live", "cdn_tvod", "epg_host", "playauth_host"):
        v = re.sub(r"^https?://", "", v).strip("/")
    return v


def _merged() -> dict[str, str]:
    global _cache, _cache_ts
    with _lock:
        now = time.time()
        if _cache is not None and now - _cache_ts < _TTL:
            return _cache
        data = dict(config.DEFAULTS)
        data.update(store.get_all())
        _cache = data
        _cache_ts = now
        return data


def invalidate() -> None:
    global _cache, _cache_ts
    with _lock:
        _cache = None
        _cache_ts = 0.0


def get(key: str) -> str:
    return _merged().get(key, config.DEFAULTS.get(key, ""))


def all() -> dict[str, str]:
    return dict(_merged())


def save(form: Mapping[str, str]) -> tuple[list[str], list[str]]:
    """白名单写入；返回 (errors, changed_keys)。"""
    errors: list[str] = []
    items: dict[str, str] = {}
    for key in config.KEYS:
        if key not in form:
            continue
        items[key] = _normalize(key, form.get(key))

    if "mac" in items and not re.fullmatch(r"[0-9a-f]{2}(:[0-9a-f]{2}){5}", items["mac"]):
        errors.append("MAC 格式应为 00:11:22:33:44:55")
    if "account" in items and not items["account"]:
        errors.append("OTT 账号不能为空")
    if "sn" in items and not items["sn"]:
        errors.append("STBID 不能为空")

    if errors:
        return errors, []
    store.put_many(items)
    invalidate()
    return [], list(items)


def reset() -> None:
    store.put_many(dict(config.DEFAULTS))
    invalidate()
