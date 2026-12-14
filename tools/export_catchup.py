"""把已播节目导出成 .strm 点播库，供 Emby / Jellyfin 当普通媒体库扫描。

Emby 与 Jellyfin 的 Live TV 都不支持 M3U catchup（Emby 开发者 2026-01 明确回复待实现），
回看走"点播库"这条最稳的路：每个节目一个 .strm（内容是订阅回看
/sub/<token>/replay/<chn>.m3u8 地址）+ 同名 .nfo。

两种布局：
  --layout series（默认）一个频道 = 一部剧集，Season 01 下按时间排 episode，适合「电视节目」库
  --layout movie        每个节目一个独立条目，适合「电影/其他视频」库

用法（--base 必须是带 token 的订阅基址）：
  python tools/export_catchup.py --out D:/media/回看 --days 2 \
    --base http://192.168.1.10:23456/sub/<TOKEN>
"""

import argparse
import json
import os
import re
import sys
import time
import xml.sax.saxutils as sx
from typing import cast

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import channels, iptv  # noqa: E402  # pyright: ignore[reportImplicitRelativeImport]

BAD = re.compile(r'[\\/:*?"<>|\r\n\t]+')
INDEX = ".export_index.json"


def safe(s: str, limit: int = 60) -> str:
    s = BAD.sub(" ", (s or "").strip())
    s = re.sub(r"\s+", " ", s).strip(" .")
    return (s or "未命名")[:limit]


def url_of(base: str, code: str, prog: iptv.Program) -> str:
    return "%s/replay/%s.m3u8?start=%d&end=%d" % (
        base.rstrip("/"), code, prog["start"], prog["end"])


def period(prog: iptv.Program) -> str:
    return "%s %s ~ %s" % (
        time.strftime("%Y-%m-%d", time.localtime(prog["start"])),
        time.strftime("%H:%M", time.localtime(prog["start"])),
        time.strftime("%H:%M", time.localtime(prog["end"])))


def write_movie(out: str, base: str, ch: channels.PublishedChannel,
                prog: iptv.Program) -> bool:
    folder = os.path.join(out, time.strftime("%Y-%m-%d", time.localtime(prog["start"])),
                          safe(ch["name"]))
    os.makedirs(folder, exist_ok=True)
    name = "%s-%s" % (time.strftime("%H%M", time.localtime(prog["start"])), safe(prog["title"]))
    strm = os.path.join(folder, name + ".strm")
    if os.path.exists(strm):
        return False
    with open(strm, "w", encoding="utf-8") as f:
        _ = f.write(url_of(base, ch["code"], prog) + "\n")
    nfo = ('<?xml version="1.0" encoding="utf-8"?>\n<movie>\n'
           + "  <title>%s</title>\n  <plot>%s\n%s</plot>\n"
           + "  <premiered>%s</premiered>\n  <genre>回看</genre>\n</movie>\n") % (
        sx.escape("%s %s" % (ch["name"], prog["title"])),
        sx.escape(ch["name"]), sx.escape(period(prog)),
        time.strftime("%Y-%m-%d", time.localtime(prog["start"])))
    with open(os.path.join(folder, name + ".nfo"), "w", encoding="utf-8") as f:
        _ = f.write(nfo)
    return True


def write_series(out: str, base: str, ch: channels.PublishedChannel,
                 prog: iptv.Program, index: dict[str, dict[str, int]]) -> bool:
    series = safe(ch["name"])
    sdir = os.path.join(out, series)
    season_dir = os.path.join(sdir, "Season 01")
    os.makedirs(season_dir, exist_ok=True)

    show_nfo = os.path.join(sdir, "tvshow.nfo")
    if not os.path.exists(show_nfo):
        show_xml = ('<?xml version="1.0" encoding="utf-8"?>\n<tvshow>\n'
                    + "  <title>%s</title>\n  <plot>%s 回看（%s）</plot>\n"
                    + "  <genre>回看</genre>\n</tvshow>\n") % (
            sx.escape(series), sx.escape(series), sx.escape(ch["code"]))
        with open(show_nfo, "w", encoding="utf-8") as f:
            _ = f.write(show_xml)
    key = "%s|%d" % (ch["code"], prog["start"])
    eps = index.setdefault(series, {})
    ep = eps.get(key)
    if ep is None:
        ep = (max(eps.values()) + 1) if eps else 1
    base_name = "%s S01E%04d - %s %s" % (
        series, ep, time.strftime("%m%d %H%M", time.localtime(prog["start"])), safe(prog["title"]))
    strm = os.path.join(season_dir, base_name + ".strm")
    if os.path.exists(strm):
        eps[key] = ep
        return False

    with open(strm, "w", encoding="utf-8") as f:
        _ = f.write(url_of(base, ch["code"], prog) + "\n")
    nfo = ('<?xml version="1.0" encoding="utf-8"?>\n<episodedetails>\n'
           + "  <title>%s</title>\n  <season>1</season>\n  <episode>%d</episode>\n"
           + "  <aired>%s</aired>\n  <plot>%s\n%s</plot>\n</episodedetails>\n") % (
        sx.escape(prog["title"]), ep,
        time.strftime("%Y-%m-%d", time.localtime(prog["start"])),
        sx.escape(series), sx.escape(period(prog)))
    with open(os.path.join(season_dir, base_name + ".nfo"), "w", encoding="utf-8") as f:
        _ = f.write(nfo)
    eps[key] = ep
    index[series] = dict(sorted(eps.items(), key=lambda kv: kv[1]))
    return True


def main() -> None:
    ap = argparse.ArgumentParser()
    _ = ap.add_argument("--out", required=True, help="媒体库目录（Emby/Jellyfin 里添加为媒体库）")
    _ = ap.add_argument("--base", default="http://127.0.0.1:23456",
                        help="订阅基址，形如 http://<主机>:23456/sub/<TOKEN>（旧公开地址已失效）")
    _ = ap.add_argument("--days", type=int, default=2, help="导出最近几天（1-6）")
    _ = ap.add_argument("--min", type=int, default=300, help="最短节目时长（秒），过滤短节目")
    _ = ap.add_argument("--channels", default="", help="只导这些 chnCode，逗号分隔")
    _ = ap.add_argument("--layout", choices=("series", "movie"), default="series",
                    help="series=按频道组成剧集（电视节目库），movie=一条一个（电影库）")
    args = ap.parse_args()

    out_dir = cast(str, args.out)
    base = cast(str, args.base)
    days_arg = cast(int, args.days)
    min_len = cast(int, args.min)
    only = cast(str, args.channels)
    layout = cast(str, args.layout)

    os.makedirs(out_dir, exist_ok=True)
    idx_path = os.path.join(out_dir, INDEX)
    index: dict[str, dict[str, int]] = {}
    try:
        with open(idx_path, encoding="utf-8") as f:
            index = cast("dict[str, dict[str, int]]", json.load(f))
    except Exception:
        index = {}

    days = max(1, min(days_arg, 6))
    keep = {c.strip() for c in only.split(",") if c.strip()}
    now = time.time()
    made = skipped = 0
    # 同一台可能发布了多个源（清单按优先级排序）：默认按台去重取第一个；
    # 显式用 --channels 指定时按指定清单导出。
    chans: list[channels.PublishedChannel] = []
    seen_groups: set[str] = set()
    for ch in channels.publish():
        if keep:
            if ch["code"] in keep:
                chans.append(ch)
            continue
        if ch["group"] in seen_groups:
            continue
        seen_groups.add(ch["group"])
        chans.append(ch)
    for i in range(days - 1, -1, -1):
        date = time.strftime("%Y%m%d", time.localtime(now - i * 86400))
        for ch in chans:
            try:
                progs = iptv.programs(ch["code"], date)
            except Exception as e:
                print("  跳过 %s %s: %s" % (ch["code"], date, e))
                continue
            for p in progs:
                if p["end"] > now - 60:            # 还没播完
                    continue
                if p["end"] - p["start"] < min_len:
                    continue
                if layout == "series":
                    ok = write_series(out_dir, base, ch, p, index)
                else:
                    ok = write_movie(out_dir, base, ch, p)
                made += ok
                skipped += (not ok)
        with open(idx_path, "w", encoding="utf-8") as f:
            json.dump(index, f, ensure_ascii=False, indent=1)
        print("%s 完成，累计新增 %d，已存在 %d" % (date, made, skipped), flush=True)

    print("总计：新增 %d 个节目，跳过 %d 个（布局 %s，目录 %s）"
          % (made, skipped, layout, os.path.abspath(out_dir)))


if __name__ == "__main__":
    main()
