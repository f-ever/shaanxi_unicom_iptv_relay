"""频道治理：名称规则、分组、排序、对外发布清单。"""

import re
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from typing import TypedDict

from . import cache
from . import iptv
from . import settings
from . import store

# 码率排序（数字越大越清晰）
RATE_RANK: dict[str, int] = {"8M": 3, "4M": 2, "2M": 1, "default": 1, "": 0}

# 排序规则：每行一条正则，按行号分组，组内按自然语言（数字大小）排序
DEFAULT_SORT_RULES = "CCTV\n卫视\nCGTN"


def sort_rules_text() -> str:
    # 直接读库，保存后下一轮排序立即生效（不走 settings 的 5 秒缓存）
    return store.get_setting("sort_rules", DEFAULT_SORT_RULES)


def _sort_patterns() -> list[re.Pattern[str]]:
    pats: list[re.Pattern[str]] = []
    for raw in sort_rules_text().splitlines():
        line = raw.strip()
        if not line:
            continue
        try:
            pats.append(re.compile(line))
        except re.error:
            continue
    return pats


def natural_key(name: str) -> tuple[tuple[int, object], ...]:
    """自然排序键：连续数字按数值比较，文本按不区分大小写比较。"""
    key: list[tuple[int, object]] = []
    for part in re.split(r"(\d+)", name.strip()):
        if not part:
            continue
        key.append((0, int(part)) if part.isdigit() else (1, part.casefold()))
    return tuple(key)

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


class StationRow(TypedDict):
    name: str
    raw: str
    sources: list[SourceRow]
    best: SourceRow | None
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
    return _sources_from(iptv.channels())


def _sources_from(groups: Iterable[iptv.ChannelGroup]) -> list[SourceRow]:
    prefs = store.channel_prefs()
    rules = store.rules()
    out: list[SourceRow] = []
    for g in groups:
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


def _rule_bucket(name: str, pats: list[re.Pattern[str]]) -> int:
    for idx, pat in enumerate(pats):
        if pat.search(name):
            return idx
    return len(pats)


def _stations_from(rows: Iterable[SourceRow]) -> list[StationRow]:
    """按（规则后的）台名分组；组内按清晰度降序，台顺序由排序规则决定。"""
    groups: dict[str, list[SourceRow]] = {}
    for s in rows:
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
            "raw": items[0]["raw"] if items else name,
            "sources": items,
            "best": best,
            "enabled": best is not None,
        })

    pats = _sort_patterns()
    # 排序规则始终生效：按上游原始台名分组，组内自然排序
    out.sort(key=lambda st: (_rule_bucket(st["raw"], pats), natural_key(st["raw"])))
    return out


def stations() -> list[StationRow]:
    """从上游（本地缓存）重建并缓存站列表。"""
    global _snap_items, _snap_ts
    now = time.time()
    if _snap_items is not None and now - _snap_ts < _SNAP_TTL:
        return _snap_items
    out = _stations_from(sources())
    _snap_items = out
    _snap_ts = now
    return out


def _apply_prefs_to_rows(rows: list[SourceRow]) -> None:
    prefs = store.channel_prefs()
    rules = store.rules()
    for s in rows:
        base = apply_rules(s["raw"], rules)
        p = prefs.get(s["code"], {"name": "", "enabled": 1, "primary": 0})
        custom = str(p.get("name") or "").strip()
        s["name"] = custom or base or s["code"]
        s["station"] = s["name"]
        s["enabled"] = int(p.get("enabled", 1) or 0)
        s["primary"] = int(p.get("primary", 0) or 0)


def rebuild_cached() -> int:
    """用当前内存快照重建名称/发布与排序，不访问上游。"""
    global _snap_items, _snap_ts
    if _snap_items is None:
        rows = sources()             # 无快照时才读上游缓存（通常已缓存 30 分钟）
    else:
        rows = [s for st in _snap_items for s in st["sources"]]
        _apply_prefs_to_rows(rows)
    _snap_items = _stations_from(rows)
    _snap_ts = time.time()
    return len(_snap_items)


def reorder_snapshot() -> int:
    """只按当前排序规则重排内存快照，不访问上游、不重新分组。"""
    global _snap_items, _snap_ts
    if _snap_items is None:
        return 0
    rows = [s for st in _snap_items for s in st["sources"]]
    _snap_items = _stations_from(rows)
    _snap_ts = time.time()
    return len(_snap_items)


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


def known(code: str) -> bool:
    """该源是否存在于当前清单（不要求已发布，供后台预览）。"""
    sts = stations_fast()
    if not sts:
        sts = stations()
    return any(s["code"] == code for st in sts for s in st["sources"])


def allowed(code: str) -> bool:
    """该源是否被勾选发布（同台其它源的勾选状态不影响它）。"""
    for st in stations():
        if any(s["code"] == code for s in st["sources"]):
            return any(s["code"] == code and s["enabled"] for s in st["sources"])
    return False


# ---------------- 增量刷新上游 ----------------

_refresh_lock = threading.Lock()


def refresh_upstream(report: Callable[[int, str], None] | None = None) -> dict[str, int]:
    """从上游增量刷新源清单。

    - 保留本地自定义名称、发布勾选等设置
    - 新增源默认不发布；若是全新出现的台，则默认发布其最佳源
    - 上游已消失的源删除其本地设置
    """
    def say(pct: int, stage: str) -> None:
        if report is not None:
            report(pct, stage)

    with _refresh_lock:
        old_sts = stations_fast()
        old_sources = [s for st in old_sts for s in st["sources"]]
        # 进程刚启动、内存快照为空时，用已持久化的偏好作为“旧清单”，
        # 避免把已有源当成新增而重置发布勾选。
        old_codes = ({s["code"] for s in old_sources}
                     or set(store.channel_prefs()))
        old_stations = {st["name"] for st in old_sts}

        say(10, "拉取上游频道列表")
        groups = iptv.channels(force=True)
        say(35, "解析并比对源清单")
        rows = _sources_from(groups)
        by_code = {r["code"]: r for r in rows}
        new_codes = set(by_code)
        added = sorted(new_codes - old_codes)
        removed = sorted(old_codes - new_codes)
        if not old_stations:
            old_stations = {r["station"] for r in rows if r["code"] in old_codes}

        # 全新出现的台：默认发布优先级最高的源；已有台的新增源保持未发布
        new_stations = {r["station"] for r in rows if r["code"] in added} - old_stations
        best: dict[str, str] = {}
        for code in added:
            row = by_code[code]
            if row["station"] not in new_stations:
                continue
            cur = best.get(row["station"])
            if cur is None or (-row["priority"], -row["rank"], code) < (
                    -by_code[cur]["priority"], -by_code[cur]["rank"], cur):
                best[row["station"]] = code
        enabled = set(best.values())

        say(70, "增量写入设置")
        if added:
            store.put_channel_prefs([
                {"code": code, "enabled": 1 if code in enabled else 0}
                for code in added])
        if removed:
            _ = store.delete_channel_prefs(removed)

        invalidate()
        say(85, "重建频道与发布清单")
        sts = stations()
        pub = publish()
        return {
            "added": len(added),
            "removed": len(removed),
            "kept": len(old_codes & new_codes),
            "stations": len(sts),
            "channels": len(pub),
        }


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
    _ = rebuild_cached()               # 首轮也直接生成快照，页面无需等待
    return True


def ensure_seeded() -> None:
    """首次/升级：默认去后缀规则 + 排序规则生效 + 每台一个默认发布源。"""
    global _seeded
    if _seeded:
        return
    with _seed_lock:
        if _seeded:
            return
        if not store.rules():
            store.replace_rules(DEFAULT_RULES)
        if (not store.channel_prefs()
                or store.get_setting("channels_publish_version") != _PUBLISH_VERSION):
            if _apply_default_publish():
                store.put_setting("channels_publish_version", _PUBLISH_VERSION)
        _seeded = True


# ---------------- XMLTV（按发布清单，节目走持久化缓存） ----------------

def xmltv(date: str = "", days: int | str = 1, base: str = "",
          concurrency: int = 8, codes: Iterable[str] | None = None) -> str:
    """生成 XMLTV。节目单来自 SQLite 缓存，缺失/过期才访问上游。

    days 表示「当前时间前后各 N 天」（含今天，共 2N+1 个自然日）；
    输出只保留落在该时间窗口内的节目，已结束但在窗口内的节目会保留。
    codes 不为 None 时只输出订阅选中的源（仍以发布清单顺序为准）。
    """
    ensure_seeded()
    span = max(1, min(int(days or 1), 7))
    now = time.time()
    center = now
    anchor = (date or "").strip()
    if anchor:
        try:
            center = time.mktime(time.strptime(anchor, "%Y%m%d")) + now % 86400
        except ValueError:
            center = now
    win_start = center - span * 86400
    win_end = center + span * 86400

    cursor = time.mktime(time.strptime(
        time.strftime("%Y%m%d", time.localtime(win_start)), "%Y%m%d"))
    last_day = time.strftime("%Y%m%d", time.localtime(win_end))
    dates: list[str] = []
    while True:
        day = time.strftime("%Y%m%d", time.localtime(cursor))
        dates.append(day)
        if day >= last_day:
            break
        cursor += 86400

    from concurrent.futures import ThreadPoolExecutor
    from xml.sax.saxutils import escape

    chans = publish()
    if codes is not None:
        allow = set(codes)
        chans = [c for c in chans if c["code"] in allow]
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
        seen: set[tuple[int, int, str]] = set()
        for p in sorted(day_of.get(ch["code"], []), key=lambda x: x["start"]):
            if p["end"] <= win_start or p["start"] >= win_end:
                continue
            key = (p["start"], p["end"], p["title"])
            if key in seen:
                continue
            seen.add(key)
            start = max(p["start"], int(win_start))
            end = min(p["end"], int(win_end))
            lines.append('  <programme channel="%s" start="%s" stop="%s">'
                         % (escape(ch["code"]), fmt(start), fmt(end)))
            lines.append("    <title>%s</title>" % escape(p["title"]))
            lines.append("  </programme>")
    lines.append("</tv>")
    return "\n".join(lines) + "\n"
