"""后台调度：定时刷新上游频道、回看统计、EPG 缓存与台标。

由入口（run.py）启动一个守护线程，所有耗时请求都在后台执行，
管理页只读缓存，不再因上游慢而阻塞。
"""

import logging
import threading
import time

from . import cache, channels as chm, store

log = logging.getLogger(__name__)

_started = False
_lock = threading.Lock()
_TICK = 30

_last_ch = 0.0
_last_rp = 0.0
_last_epg = 0.0
_last_logo = 0.0
_logo_ready = False


def start() -> bool:
    """启动后台线程；已启动时返回 False。"""
    global _started
    with _lock:
        if _started:
            return False
        _started = True
    threading.Thread(target=_loop, daemon=True, name="cache-scheduler").start()
    return True


def _tick() -> None:
    global _last_ch, _last_rp, _last_epg, _last_logo, _logo_ready
    now = time.time()

    if now - _last_ch >= 900:                       # 上游源增量刷新，15 分钟
        try:
            _ = chm.refresh_upstream()
        except Exception as e:
            log.warning("刷新上游频道失败：%s", e)
        _last_ch = now

    chm.ensure_seeded()
    sts = chm.stations()
    if not sts:
        return
    pub = chm.publish()
    codes = [c["code"] for c in pub]
    if not codes:
        return

    if now - _last_rp >= 600:                       # 回看比例统计
        try:
            _ = chm.replay_availability(codes, refresh=True)
        except Exception as e:
            log.warning("刷新回看统计失败：%s", e)
        _last_rp = now

    if now - _last_epg >= 300:                      # 前后 N 天节目单（按订阅最大天数）
        try:
            try:
                wanted = [s["epg_days"] for s in store.sub_list()
                          if s["enabled"] and s["enable_epg"]]
            except Exception:
                wanted = []
            radius = max(1, min(max(wanted, default=2), 7))
            dates = [time.strftime("%Y%m%d", time.localtime(now + i * 86400))
                     for i in range(-radius, radius + 1)]
            _ = cache.prefetch(codes, dates, limit=120)
            _ = cache.prune(8)
        except Exception as e:
            log.warning("预取 EPG 失败：%s", e)
        _last_epg = now

    if not _logo_ready or now - _last_logo >= 1800:  # 首轮下全量，之后每 30 分钟复查
        try:
            _ = cache.sync_logos((c["logo"] for c in pub), limit=0, workers=8)
            _logo_ready = True
        except Exception as e:
            log.warning("同步台标失败：%s", e)
        _last_logo = now


def _loop() -> None:
    time.sleep(3)
    while True:
        try:
            _tick()
        except Exception as e:
            log.warning("后台调度异常：%s", e)
        time.sleep(_TICK)
