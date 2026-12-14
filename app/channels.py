"""频道治理：名称规则、分组、排序、对外发布清单。"""

import re
import threading
import time
from collections.abc import Iterable, Mapping
from typing import TypedDict

from . import cache
from . import iptv
from . import settings
from . import store

# 码率排序（数字越大越清晰）
RATE_RANK: dict[str, int] = {"8M": 3, "4M": 2, "2M": 1, "default": 1, "": 0}

# 预排序用的卫视顺序（未列出的按名称排在后面）
SATELLITE: list[str] = [
    "北京卫视", "天津卫视", "东方卫视", "江苏卫视", "浙江卫视", "湖南卫视",
    "安徽卫视", "山东卫视", "湖北卫视", "河南卫视", "江西卫视", "福建东南",
    "广东卫视", "广西卫视", "四川卫视", "重庆卫视", "贵州卫视", "云南卫视",
    "陕西卫视", "甘肃卫视", "宁夏卫视", "青海卫视", "新疆卫视", "西藏卫视",
    "内蒙古卫视", "黑龙江卫视", "吉林卫视", "辽宁卫视", "河北卫视", "山西卫视",
    "海南卫视", "深圳卫视", "厦门卫视", "兵团卫视", "三沙卫视", "延边卫视",
]

DEFAULT_RULES: list[dict[str, object]] = [
    {"pattern": r"\s*(高清|超清|标清)\s*$", "replacement": "", "enabled": 1},
]


class SourceRow(TypedDict):
    code: str
    raw: str
    name: str
    station: str
    quality: str
    rates: list[str]
    rank: int
    priority: int
    definition: str
    logo: str
    playurl: str
    replay: bool
    enabled: int
    primary: int
    sort: int


class StationRow(TypedDict):
    name: str
    sources: list[SourceRow]
    best: SourceRow | None
    order: int
    enabled: bool


class PublishedChannel(TypedDict):
    code: str
    name: str
    logo: str
    quality: str
    rates: list[str]
    group: str


_seeded = False
_seed_lock = threading.Lock()

_snap_items: list[StationRow] | None = None
_snap_ts = 0.0
_SNAP_TTL = 5.0


def invalidate() -> None:
    global _snap_items, _snap_ts
    _snap_ts = 0.0
    _snap_items = None


def apply_rules(name: str, rules: Iterable[Mapping[str, object]]) -> str:
    out = (name or "").strip()
    for r in rules:
        if not int(str(r.get("enabled", 1)) or 0):
            continue
        try:
            out = re.sub(str(r["pattern"]), str(r.get("replacement") or ""), out)
        except re.error:
            continue
    return re.sub(r"\s+", " ", out).strip()


def priority_tokens() -> list[str]:
    raw = settings.get("source_priority") or "4K,HQ,CQ"
    return [t.strip().upper() for t in raw.split(",") if t.strip()]


def tag_rank(text: str) -> int:
    """按 source_priority 顺序给台名/编号打分，越靠前越高。"""
    up = (text or "").upper()
    toks = priority_tokens()
    for i, t in enumerate(toks):
        if t and t in up:
            return len(toks) - i
    return 0


def _quality(group: iptv.ChannelGroup) -> tuple[str, list[str], int]:
    rates: set[str] = set()
    defs: list[str] = []
    for c in group.get("chns"):
        r = (c.get("codeRate") or "").strip()
        if r:
            rates.add(r)
        d = (c.get("definition") or "").strip()
        if d and d not in defs:
            defs.append(d)
    best = max((RATE_RANK.get(r, 0) for r in rates), default=0)
    label = next((d for d in defs if d in ("超清", "高清")), "") or ("清晰度自适应" if rates else "")
    return label, sorted(rates), best


def sources() -> list[SourceRow]:
    """上游源 + 本地规则/偏好，逐条列出。"""
    prefs = store.channel_prefs()
    rules = store.rules()
    out: list[SourceRow] = []
    for g in iptv.channels():
        code = (g.get("chnCode") or "").strip()
        if not code:
            continue
        raw = (g.get("chnName") or code).strip()
        name = apply_rules(raw, rules)
        p = prefs.get(code, {"name": "", "sort": 0, "enabled": 1, "primary": 0})
        label, rates, rank = _quality(g)
        play = ""
        for c in g.get("chns"):
            if c.get("playUrl"):
                play = c.get("playUrl")
                break
        out.append({
            "code": code,
            "raw": raw,
            "name": (p.get("name") or name).strip() or code,
            "station": (p.get("name") or name).strip() or code,
            "quality": label,
            "rates": rates,
            "rank": rank,
            "priority": tag_rank(raw + " " + code),
            "definition": g.get("chnDefinition"),
            "logo": g.get("guideIcon") or g.get("chnIcon") or "",
            "playurl": play,
            "replay": g.get("forbidReplay") != "1",
            "enabled": int(p.get("enabled", 1)),
            "primary": int(p.get("primary", 0)),
            "sort": int(p.get("sort", 0)),
        })
    return out


_rp_date = ""
_rp_ts = 0.0
_rp_data: dict[str, tuple[int, int]] = {}


def replay_availability(codes: Iterable[str], date: str = "",
                        refresh: bool = False) -> dict[str, tuple[int, int]]:
    """按当日节目统计可回看比例：{code: (可回看数, 节目数)}。

    上游 forbidReplay 恒为 "1"（对 83 个组都一样，和实际能否回看无关），
    真正的开关在节目级 canReplay。
    refresh=False 时只返回内存里已有的统计，供管理页即时渲染；
    后台调度线程用 refresh=True 定时拉取。
    """
    from concurrent.futures import ThreadPoolExecutor

    global _rp_date, _rp_ts
    want = list(codes)
    day = (date or "").strip() or time.strftime("%Y%m%d")
    now = time.time()

    if _rp_date != day:
        _rp_data.clear()
        _rp_date = day

    if not refresh:
        return {c: _rp_data[c] for c in want if c in _rp_data}

    def one(code: str) -> tuple[str, int, int]:
        try:
            ps = cache.programs(code, day, refresh=True)
            return code, sum(1 for p in ps if p["can_replay"]), len(ps)
        except Exception:
            return code, 0, 0

    out: dict[str, tuple[int, int]] = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        for code, ok, total in pool.map(one, want):
            out[code] = (ok, total)
    _rp_data.update(out)
    _rp_ts = now
    return out


def stations() -> list[StationRow]:
    """按（规则后的）台名分组；组内按清晰度降序。"""
    global _snap_items, _snap_ts
    now = time.time()
    if _snap_items is not None and now - _snap_ts < _SNAP_TTL:
        return _snap_items

    groups: dict[str, list[SourceRow]] = {}
    for s in sources():
        groups.setdefault(s["station"], []).append(s)
    out: list[StationRow] = []
    for name, items in groups.items():
        items.sort(key=lambda x: (-x["priority"], -x["rank"], x["code"]))
        # 每个台只发布一个源：只有一条被启用；旧库若还留着「主源」标记，
        # 就沿用它作为该台的发布源，保证升级后默认选择不变。
        prim = next((x for x in items if x["primary"] and x["enabled"]), None)
        best = prim or next((x for x in items if x["enabled"]), None)
        out.append({
            "name": name,
            "sources": items,
            "best": best,
            "order": min(x["sort"] for x in items) if items else 0,
            "enabled": best is not None,
        })
    out.sort(key=lambda st: (st["order"], st["name"]))
    _snap_items = out
    _snap_ts = now
    return out


def stations_fast() -> list[StationRow]:
    """只读内存快照，绝不触发上游请求（管理页/首页用）。"""
    return list(_snap_items) if _snap_items is not None else []


def publish() -> list[PublishedChannel]:
    """对外发布：每个台发布所有勾选的源，同台按优先级/码率排序。"""
    return _publish(stations())


def publish_cached() -> list[PublishedChannel]:
    """基于内存快照发布（非阻塞）。"""
    return _publish(stations_fast())


def _publish(sts: Iterable[StationRow]) -> list[PublishedChannel]:
    out: list[PublishedChannel] = []
    for st in sts:
        srcs = [s for s in st["sources"] if s["enabled"]]
        if not srcs:
            continue
        best = st["best"]
        best_code = best["code"] if best else ""
        srcs.sort(key=lambda s: (0 if s["code"] == best_code else 1,
                                 -s["priority"], -s["rank"], s["code"]))
        for s in srcs:
            out.append({
                "code": s["code"],
                "name": st["name"],          # 台名不做后缀修饰，同名多源由 tvg-id 区分
                "logo": s["logo"],
                "quality": s["quality"],
                "rates": s["rates"],
                "group": st["name"],
            })
    return out


def allowed(code: str) -> bool:
    """该源是否被勾选发布（同台其它源的勾选状态不影响它）。"""
    for st in stations():
        if any(s["code"] == code for s in st["sources"]):
            return any(s["code"] == code and s["enabled"] for s in st["sources"])
    return False


# ---------------- 预排序 ----------------

def _rank_of(name: str) -> int:
    n = name.strip()
    m = re.match(r"^CCTV[- ]?(\d+)\s*(\+)?", n, re.I)
    if m:
        return 1000 + int(m.group(1)) * 10 + (5 if m.group(2) else 0)
    if re.match(r"^CCTV[- ]?4K", n, re.I):
        return 1090
    if re.match(r"^CCTV[- ]?8K", n, re.I):
        return 1091
    if n in SATELLITE:
        return 2000 + SATELLITE.index(n) * 10
    if n.endswith("卫视"):
        return 2500
    if n.startswith("CGTN"):
        return 2600
    return 3000


def presort(sts: Iterable[StationRow] | None = None) -> int:
    """按 CCTV → 卫视 → 其他 给每个台排号，写回其所有源。

    传入快照时不触发上游请求（管理页用）；不传则按需拉取。
    """
    ranked: list[tuple[int, str, StationRow]] = []
    for st in (sts if sts is not None else stations()):
        ranked.append((_rank_of(st["name"]), st["name"], st))
    ranked.sort(key=lambda x: (x[0], x[1]))
    items: list[dict[str, object]] = []
    for i, (_, _, st) in enumerate(ranked):
        for s in st["sources"]:
            items.append({"code": s["code"], "sort": (i + 1) * 10})
    store.put_channel_prefs(items)
    invalidate()
    return len(items)


def set_order(codes: Iterable[str], order: int) -> None:
    store.put_channel_prefs([{"code": c, "sort": order} for c in codes])
    invalidate()


# 发布默认值版本：升级后对老库做一次「每台保留默认源」的收敛，
# 之后复选框完全由用户勾选状态决定，不再自动改动。
_PUBLISH_VERSION = "1"


def _apply_default_publish() -> bool:
    """把每个台的发布状态收敛为只勾默认源（优先级/码率最高的那个）。

    首次运行与升级老库时各执行一次；之后用户在页面上勾选的多源状态不受影响。
    返回是否写入成功（拿不到频道列表时不落库，下次启动再试）。
    """
    items: list[dict[str, object]] = []
    for st in stations():
        best = st["best"]
        for s in st["sources"]:
            items.append({
                "code": s["code"],
                "enabled": 1 if best is not None and s["code"] == best["code"] else 0,
            })
    if not items:
        return False
    store.put_channel_prefs(items)
    invalidate()
    return True


def ensure_seeded() -> None:
    """首次/升级：默认去后缀规则 + 预排序 + 每台收敛到一个默认发布源。"""
    global _seeded
    if _seeded:
        return
    with _seed_lock:
        if _seeded:
            return
        if not store.rules():
            store.replace_rules(DEFAULT_RULES)
        if not store.channel_prefs():
            _ = presort()
        if store.get_setting("channels_publish_version") != _PUBLISH_VERSION:
            if _apply_default_publish():
                store.put_setting("channels_publish_version", _PUBLISH_VERSION)
        _seeded = True


# ---------------- XMLTV（按发布清单，节目走持久化缓存） ----------------

def xmltv(date: str = "", days: int | str = 1, base: str = "",
          concurrency: int = 8) -> str:
    """生成 XMLTV。节目单来自 SQLite 缓存，缺失/过期才访问上游。"""
    ensure_seeded()
    span = max(1, min(int(days or 1), 7))
    anchor = (date or "").strip() or time.strftime("%Y%m%d")
    try:
        t0 = time.mktime(time.strptime(anchor, "%Y%m%d"))
    except ValueError:
        t0 = time.time()
    dates = [time.strftime("%Y%m%d", time.localtime(t0 - i * 86400))
             for i in range(span - 1, -1, -1)]

    from concurrent.futures import ThreadPoolExecutor
    from xml.sax.saxutils import escape

    chans = publish()
    tz = time.strftime("%z") or "+0800"

    def fmt(ts: int) -> str:
        return time.strftime("%Y%m%d%H%M%S ", time.localtime(ts)) + tz

    def grab(pair: tuple[PublishedChannel, str]) -> tuple[str, list[iptv.Program]]:
        chn, day = pair
        try:
            return chn["code"], cache.programs(chn["code"], day)
        except Exception:
            return chn["code"], []

    day_of: dict[str, list[iptv.Program]] = {}
    pairs = [(c, d) for c in chans for d in dates]
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        for code, progs in pool.map(grab, pairs):
            day_of.setdefault(code, []).extend(progs)

    lines = ['<?xml version="1.0" encoding="UTF-8"?>',
             '<tv generator-info-name="shaanxi-unicom-iptv-relay">']
    for ch in chans:
        lines.append('  <channel id="%s"><display-name>%s</display-name>'
                     % (escape(ch["code"]), escape(ch["name"])))
        logo = cache.logo_local(ch["logo"], base) if base else ch["logo"]
        if logo:
            lines.append('    <icon src="%s"/>' % escape(logo))
        lines.append("  </channel>")
    for ch in chans:
        for p in sorted(day_of.get(ch["code"], []), key=lambda x: x["start"]):
            lines.append('  <programme channel="%s" start="%s" stop="%s">'
                         % (escape(ch["code"]), fmt(p["start"]), fmt(p["end"])))
            lines.append("    <title>%s</title>" % escape(p["title"]))
            lines.append("  </programme>")
    lines.append("</tv>")
    return "\n".join(lines) + "\n"
