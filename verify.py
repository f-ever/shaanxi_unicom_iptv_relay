"""部署自检：存储 / 管理页 / 频道 / 直播 / 回看 / EPG。"""

import os
import time

_ = os.environ.setdefault("IPTV_NO_AUTH", "1")   # 自检不需要登录，避免依赖管理员口令

import requests
import urllib3

from app import channels, iptv, settings, store, token_store  # pyright: ignore[reportImplicitRelativeImport]
from app.web import _chn_list, app  # pyright: ignore[reportImplicitRelativeImport, reportPrivateUsage]

urllib3.disable_warnings()


def first_seg(m3u8: str) -> str | None:
    for ln in m3u8.splitlines():
        if ln.strip() and not ln.startswith("#"):
            return ln.strip()
    return None


def check_storage() -> None:
    store.init()
    settings.invalidate()
    print("数据库:", store.stats()["db"], "| 设置项:", store.stats()["settings"])
    errors, changed = settings.save({"account": settings.get("account")})
    print("设置写入:", "OK" if not errors else errors, "| 变更:", changed)


def check_admin() -> None:
    client = app.test_client()
    for path in ("/", "/admin", "/admin/subscriptions", "/healthz"):
        r = client.get(path)
        print("GET %-20s %s" % (path, r.status_code))
    r = client.get("/playlist.m3u")                  # 旧公开地址现在应 404
    print("GET %-20s %s（公开地址应为 404）" % ("/playlist.m3u", r.status_code))
    subs = store.sub_list()
    if subs:
        token = subs[0]["token"]
        r = client.get("/sub/%s/playlist.m3u" % token)
        print("GET %-20s %s" % ("/sub/<token>/playlist.m3u", r.status_code))
    else:
        print("尚无订阅：到 /admin/subscriptions 新建后可用订阅地址")
    r = client.post("/admin/save", data={"account": settings.get("account")})
    print("POST /admin/save  %s -> %s" % (r.status_code, r.headers.get("Location", "")))


def main() -> None:
    missing = [k for k in ("account", "sn", "mac") if not settings.get(k)]
    if missing:
        print("未配置账号/设备（缺少 %s）。" % ", ".join(missing))
        print("请先启动服务，在 /admin 填写 OTT 账号、STBID、机型/ROM、MAC 后再运行自检。")
        return

    check_storage()
    check_admin()

    ch = iptv.channels()
    print("chnInfos 频道组:", len(ch), "| 播放清单条目:", len(_chn_list()))
    tok = token_store.ensure()
    print("authToken:", (tok[:32] + "...") if tok else "无")

    for code in ("G_CCTV-1-HQ", "G_NVXINGSS", "G_SHANXI-CQ"):
        m = iptv.live_m3u8(code)
        seg = first_seg(m) if m else None
        extra = ""
        if seg:
            r = requests.get(seg, timeout=20, verify=False)
            extra = " TS %s %d bytes" % (r.status_code, len(r.content))
        print("直播 %-12s %s 行%s" % (code, len(m.splitlines()) if m else 0, extra))

    now = int(time.time())
    rm = iptv.replay_m3u8("G_CCTV-1-HQ", now - 3600, now - 3300)
    seg = first_seg(rm) if rm else None
    if seg and rm:
        r = requests.get(seg, timeout=20, verify=False)
        print("回看 G_CCTV-1-HQ %d 行 TS %s %d bytes"
              % (len(rm.splitlines()), r.status_code, len(r.content)))
    else:
        print("回看 G_CCTV-1-HQ 失败")

    e = iptv.epg("G_CCTV-1-HQ", time.strftime("%Y%m%d"))
    print("EPG:", e.get("code") or e.get("message"))

    t0 = time.time()
    xml = channels.xmltv()
    print("XMLTV: %d 频道, %.0fKB, %.1fs"
          % (xml.count("<channel "), len(xml) / 1024, time.time() - t0))


if __name__ == "__main__":
    main()
