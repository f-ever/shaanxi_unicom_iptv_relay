"""频道 / 直播 / 回看 / EPG 的取流与重写。"""

import base64
import threading
import time
from typing import TypedDict, cast

import requests
import urllib3

from . import settings
from . import token_store

urllib3.disable_warnings()


class ChannelSource(TypedDict):
    chnCode: str
    codeRate: str
    definition: str
    playUrl: str


class ChannelGroup(TypedDict):
    chnCode: str
    chnName: str
    chnIcon: str
    guideIcon: str
    chnDefinition: str
    forbidReplay: str
    chns: list[ChannelSource]


class Program(TypedDict):
    title: str
    start: int
    end: int
    can_replay: bool


_ch_cache: list[ChannelGroup] | None = None
_ch_cache_ts = 0.0
_CH_TTL = 1800      # 频道列表缓存 30 分钟；后台调度每 15 分钟强制刷新
_ch_lock = threading.Lock()


def _get(url: str, timeout: int = 15) -> requests.Response:
    return requests.get(url, timeout=timeout, verify=False)


def _obj(v: object) -> dict[str, object]:
    return cast("dict[str, object]", v) if isinstance(v, dict) else {}


def _lst(v: object) -> list[object]:
    return cast("list[object]", v) if isinstance(v, list) else []


def _s(v: object, default: str = "") -> str:
    return default if v is None else str(v)


def _i(v: object, default: int = 0) -> int:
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


def _json(r: requests.Response) -> object:
    try:
        return cast(object, r.json())
    except ValueError:
        return None


def _source(v: object) -> ChannelSource:
    d = _obj(v)
    return {
        "chnCode": _s(d.get("chnCode")),
        "codeRate": _s(d.get("codeRate")),
        "definition": _s(d.get("definition")),
        "playUrl": _s(d.get("playUrl")),
    }


def _group(v: object) -> ChannelGroup:
    d = _obj(v)
    return {
        "chnCode": _s(d.get("chnCode")),
        "chnName": _s(d.get("chnName")),
        "chnIcon": _s(d.get("chnIcon")),
        "guideIcon": _s(d.get("guideIcon")),
        "chnDefinition": _s(d.get("chnDefinition")),
        "forbidReplay": _s(d.get("forbidReplay")),
        "chns": [_source(c) for c in _lst(d.get("chns"))],
    }


def channels(force: bool = False) -> list[ChannelGroup]:
    """GITV 频道列表（含 chnName / guideIcon 台标 / chnCode）。"""
    global _ch_cache, _ch_cache_ts
    now = time.time()
    with _ch_lock:
        if not force and _ch_cache is not None and now - _ch_cache_ts < _CH_TTL:
            return list(_ch_cache)
        r = _get("http://%s/chnInfos/%s/0.json"
                 % (settings.get("epg_host"), settings.get("partner")))
        payload = _obj(_json(r))
        data = [_group(g) for g in _lst(payload.get("data"))]
        _ch_cache = data
        _ch_cache_ts = now
        return list(data)


def _rewrite(text: str, cdn: str, chn: str) -> str:
    """把 m3u8 中相对 TS 路径重写为 CDN 绝对地址（携带 authToken）。"""
    out: list[str] = []
    for ln in text.splitlines():
        s = ln.strip()
        if not s or s.startswith("#"):
            out.append(ln)
        else:
            out.append("http://%s/gitv_live/%s/%s" % (cdn, chn, s))
    return "\n".join(out) + "\n"


def _has_segment(text: str) -> bool:
    """CDN 对不存在的 chnCode 也回 200，但 m3u8 里没有任何切片行。"""
    return any(ln.strip() and not ln.strip().startswith("#") for ln in text.splitlines())


def live_m3u8(chn: str) -> str | None:
    fmt = ("http://%s/gitv_live/%s/%s.m3u8?gMac=%s&partnerCode=%s&authToken=%s"
           % (settings.get("cdn_live"), chn, chn,
              settings.get("mac"), settings.get("partner"), "%s"))
    for i in range(2):
        token = token_store.ensure() if i == 0 else token_store.ensure(force=True)
        r = _get(fmt % token)
        if r.status_code == 200 and _has_segment(r.text):
            return _rewrite(r.text, settings.get("cdn_live"), chn)
    return None


def _to_epoch(v: object) -> int | None:
    """接受 Unix 秒/毫秒、yyyyMMddHHmmss、ISO 时间，统一转本地时区秒。"""
    s = _s(v).strip()
    if not s:
        return None
    if s.isdigit():
        if len(s) == 14:                      # 20261213160000
            try:
                return int(time.mktime(time.strptime(s, "%Y%m%d%H%M%S")))
            except ValueError:
                return None
        if len(s) >= 13:                      # 毫秒
            return int(s) // 1000
        return int(s)
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S",
                "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M"):
        try:
            return int(time.mktime(time.strptime(s, fmt)))
        except ValueError:
            continue
    return None


def replay_m3u8(chn: str, start: object, end: object) -> str | None:
    s, e = _to_epoch(start), _to_epoch(end)
    if s is None or e is None or e <= s:
        return None
    fmt = ("http://%s/gitv_live/%s/history.m3u8?gMac=%s&partnerCode=%s&start=%d&end=%d&authToken=%s"
           % (settings.get("cdn_tvod"), chn, settings.get("mac"),
              settings.get("partner"), s, e, "%s"))
    for i in range(2):
        token = token_store.ensure() if i == 0 else token_store.ensure(force=True)
        r = _get(fmt % token)
        if r.status_code == 200 and _has_segment(r.text):
            return _rewrite(r.text, settings.get("cdn_tvod"), chn)
    return None


def epg(chn: str, date: str = "") -> dict[str, object]:
    day = (date or "").strip() or time.strftime("%Y%m%d")
    b64 = base64.b64encode(chn.encode()).decode()
    url = ("http://%s/chnDayEpg/%s/%s/%s.json?gTimestamp=%d&gMac=%s&mac=%s"
           + "&partnerCode=%s&version=0.0.0.0&apkVersion=4.3.97&userId=%s&group=A04&platform=LIVE") % (
        settings.get("epg_host"), settings.get("partner"), b64, day,
        int(time.time() * 1000), settings.get("mac"), settings.get("mac"),
        settings.get("partner"), settings.get("account"))
    return _obj(_json(_get(url)))


def _epoch_ms(v: object) -> int | None:
    if isinstance(v, bool):
        return None
    try:
        if isinstance(v, (int, float)):
            return int(v) // 1000
        if isinstance(v, str) and v.strip():
            return int(v.strip()) // 1000
    except ValueError:
        return None
    return None


def programs(chn: str, date: str = "") -> list[Program]:
    """归一化节目单：[{title, start(秒), end(秒), can_replay}]。"""
    out: list[Program] = []
    for p in _lst(epg(chn, date).get("data")):
        d = _obj(p)
        start = _epoch_ms(d.get("startTime"))
        end = _epoch_ms(d.get("endTime"))
        if start is None or end is None:
            continue
        out.append({
            "title": _s(d.get("title") or d.get("packageName") or "").strip(),
            "start": start,
            "end": end,
            "can_replay": _i(d.get("canReplay")) == 1,
        })
    out.sort(key=lambda x: x["start"])
    return out
