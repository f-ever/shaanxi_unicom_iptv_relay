"""管理端登录：单用户、PBKDF2 口令、会话版本、失败限速。"""

import hashlib
import hmac
import os
import secrets
import threading
import time

from . import store

ITER = 200_000
_LOCK_WINDOW = 600          # 统计窗口（秒）
_LOCK_TIME = 300            # 触发后锁定时长（秒）
_MAX_FAILS = 5

_lock = threading.Lock()
_fails: dict[str, dict[str, float]] = {}   # ip -> {"n": 次数, "first": 时间, "until": 解锁时间}


def auth_enabled() -> bool:
    return os.environ.get("IPTV_NO_AUTH", "").lower() not in ("1", "true", "on", "yes")


def hash_password(pw: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), ITER)
    return "pbkdf2_sha256$%d$%s$%s" % (ITER, salt, dk.hex())


def verify_password(pw: str, stored: str | None) -> bool:
    try:
        alg, it, salt, hexd = (stored or "").split("$")
        if alg != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), int(it))
        return hmac.compare_digest(dk.hex(), hexd)
    except (ValueError, TypeError):
        return False


def ensure_initialized() -> str | None:
    """首次启动：写入初始账号口令（默认 admin / admin，可用环境变量覆盖）。"""
    cur = store.get_auth()
    if cur["pass_hash"]:
        return None
    user = os.environ.get("ADMIN_USER", "admin").strip() or "admin"
    env_pw = os.environ.get("ADMIN_PASSWORD", "")
    pw = env_pw or "admin"
    store.put_auth(username=user, pass_hash=hash_password(pw),
                   must_change=0 if env_pw else 1)
    if not env_pw:
        print("\n[admin] 初始管理账号：%s  密码：%s（首次登录后请立即修改）" % (user, pw))
        print("[admin] 可用 ADMIN_USER / ADMIN_PASSWORD 环境变量覆盖初始值。\n", flush=True)
    return pw


# ---------------- 登录失败限速 ----------------

def locked(ip: str) -> bool:
    now = time.time()
    with _lock:
        st = _fails.get(ip)
        return bool(st and st.get("until", 0) > now)


def note_fail(ip: str) -> None:
    now = time.time()
    with _lock:
        st = _fails.setdefault(ip, {"n": 0, "first": now, "until": 0})
        if now - st["first"] > _LOCK_WINDOW:
            st["n"], st["first"] = 0, now
        st["n"] += 1
        if st["n"] >= _MAX_FAILS:
            st["until"] = now + _LOCK_TIME
            st["n"], st["first"] = 0, now


def note_ok(ip: str) -> None:
    with _lock:
        _ = _fails.pop(ip, None)
