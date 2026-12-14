"""Flask 路由：对外播放接口 + 管理界面。"""

import ipaddress
import os
import re
import secrets
import time
from datetime import timedelta
from typing import cast

from flask import (Flask, Response, abort, flash, jsonify, redirect,
                   render_template, request, send_file, session, url_for)
from flask.typing import ResponseReturnValue
from markupsafe import Markup
from werkzeug.middleware.proxy_fix import ProxyFix

from . import auth
from . import cache
from . import channels as chm
from . import config, iptv, jobs, settings, store, token_store

app = Flask(__name__)
# 反向代理时让清单/回看 URL 使用外部主机名
app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1)

store.init()        # 保证 data/iptv.db 与表结构在启动/导入时就存在（WSGI 部署同样生效）

# 会话密钥：环境变量优先，否则持久化到库里，重启后登录态不丢
_sk = os.environ.get("SECRET_KEY") or store.get_setting("secret_key")
if not _sk:
    _sk = secrets.token_hex(32)
    store.put_setting("secret_key", _sk)
app.secret_key = _sk
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = os.environ.get("COOKIE_SECURE", "").lower() in ("1", "true", "on")
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(hours=12)

AUTH_ENABLED = auth.auth_enabled()
if AUTH_ENABLED:
    _ = auth.ensure_initialized()

START_AT = time.time()


def _chn_list() -> list[chm.PublishedChannel]:
    """对外发布清单：每个台一条，已应用名称规则/排序/发布开关。"""
    chm.ensure_seeded()
    return chm.publish()


def _chn_list_safe() -> tuple[list[chm.PublishedChannel], str]:
    """拉取发布清单；上游/DNS 不可达时返回空列表和错误文本，保证页面仍能打开。"""
    try:
        return _chn_list(), ""
    except Exception as e:
        app.logger.warning("拉取频道列表失败：%s", e)
        return [], "%s: %s" % (type(e).__name__, e)


@app.route("/")
def index() -> str:
    base = request.url_root.rstrip("/")
    chans, load_error = _chn_list_safe()
    return render_template("index.html", base=base, channels=len(chans),
                           subscriptions=len(store.sub_list()),
                           load_error=load_error,
                           uptime=int(time.time() - START_AT),
                           token=token_store.status())


# ---------------- 对外订阅（所有对外接口必须带订阅 token） ----------------

def _sub_base() -> str:
    return request.url_root.rstrip("/")


def _publish_for_sub() -> list[chm.PublishedChannel]:
    try:
        return _chn_list()
    except Exception as e:
        app.logger.warning("订阅取发布清单失败，用内存快照：%s", e)
        return chm.publish_cached()


def _sub_publish(row: store.SubRow) -> list[chm.PublishedChannel]:
    """订阅勾选的频道（台）∩ 当前发布清单；输出这些频道已发布的所有源。"""
    pub = _publish_for_sub()
    by_code = {c["code"]: c["group"] for c in pub}
    names = {by_code.get(v, v) for v in store.sub_selected(row)}
    return [c for c in pub if c["group"] in names]


def _station_options(pub: list[chm.PublishedChannel]) -> list[tuple[str, int]]:
    """发布清单按台聚合：(台名, 已发布源数)，保持发布顺序。"""
    counts: dict[str, int] = {}
    order: list[str] = []
    for c in pub:
        name = c["group"]
        if name not in counts:
            counts[name] = 0
            order.append(name)
        counts[name] += 1
    return [(name, counts[name]) for name in order]


def _selected_stations(row: store.SubRow | None,
                       pub: list[chm.PublishedChannel]) -> set[str]:
    """订阅已选台名；兼容旧版保存的源 code。"""
    if row is None:
        return {c["group"] for c in pub}
    by_code = {c["code"]: c["group"] for c in pub}
    return {by_code.get(v, v) for v in store.sub_selected(row)}


def _cidr_allowed(cidrs: str, ip: str) -> bool:
    """CIDR 白名单；空 / 0.0.0.0 / 0.0.0.0/0 / ::/0 表示允许所有来源。"""
    items = [x.strip() for x in cidrs.replace(",", "\n").splitlines() if x.strip()]
    if not items:
        return True
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    for item in items:
        if item in ("0.0.0.0", "0.0.0.0/0", "::/0"):
            return True
        try:
            net = ipaddress.ip_network(item, strict=False)
        except ValueError:
            continue
        if addr.version == net.version and addr in net:
            return True
    return False


def _invalid_cidrs(cidrs: str) -> list[str]:
    bad: list[str] = []
    for raw in cidrs.replace(",", "\n").splitlines():
        item = raw.strip()
        if not item or item in ("0.0.0.0", "0.0.0.0/0", "::/0"):
            continue
        try:
            _ = ipaddress.ip_network(item, strict=False)
        except ValueError:
            bad.append(item)
    return bad


def _sub_load(token: str, feature: str = "") -> tuple[store.SubRow | None, Response | None]:
    row = store.sub_by_token(token)
    if not row or not row["enabled"]:
        return None, Response("subscription not found", status=404)
    if feature == "m3u" and not row["enable_m3u"]:
        return None, Response("m3u disabled", status=404)
    if feature == "epg" and not row["enable_epg"]:
        return None, Response("epg disabled", status=404)
    if not _cidr_allowed(row["cidrs"], request.remote_addr or ""):
        return None, Response("ip not allowed", status=403)
    return row, None


# Web 界面来源限制：健康检查、静态资源、台标与订阅接口不受影响
_WEB_OPEN_PATHS = ("/healthz",)
_WEB_OPEN_PREFIXES = ("/sub/", "/static/", "/logo/")


@app.before_request
def _guard_web_cidr() -> Response | None:
    path = request.path
    if path in _WEB_OPEN_PATHS or path.startswith(_WEB_OPEN_PREFIXES):
        return None
    cidrs = settings.get("web_allow_cidrs")
    if _cidr_allowed(cidrs, request.remote_addr or ""):
        return None
    return Response("Web 访问来源受限（请检查设置里的 Web 访问白名单）", status=403)



def _sub_playlist(row: store.SubRow) -> ResponseReturnValue:
    base = _sub_base()
    sbase = base + "/sub/" + row["token"]
    mode = (request.args.get("catchup") or "emby").lower()
    try:
        chans = _sub_publish(row)
    except Exception as e:
        app.logger.warning("生成订阅清单失败：%s", e)
        return Response("upstream unavailable", status=502)
    lines = ['#EXTM3U url-tvg="%s/epg.xml" x-tvg-url="%s/epg.xml"' % (sbase, sbase)]
    for ch in chans:
        extra = ""
        if mode != "none":
            # catchup-source 里的 ${(b)...} 是 Kodi/TVBox 的时间模板，Emby 会忽略
            extra = (' catchup="default" catchup-days="6" catchup-source="%s/replay/%s.m3u8?start=${(b)yyyyMMddHHmmss}&end=${(e)yyyyMMddHHmmss}"'
                     % (sbase, ch["code"]))
        lines.append('#EXTINF:-1 tvg-id="%s" tvg-name="%s" tvg-logo="%s" group-title="%s"%s,%s'
                     % (ch["code"], ch["name"], cache.logo_local(ch["logo"], base),
                        ch["group"], extra, ch["name"]))
        lines.append("%s/live/%s.m3u8" % (sbase, ch["code"]))
    return Response("\n".join(lines) + "\n", mimetype="application/vnd.apple.mpegurl")


@app.route("/sub/<token>/playlist.m3u")
def sub_playlist(token: str) -> ResponseReturnValue:
    row, deny = _sub_load(token, "m3u")
    if deny is not None:
        return deny
    if row is None:
        return Response(status=404)
    return _sub_playlist(row)


@app.route("/sub/<token>/live/<chn>.m3u8")
def sub_live(token: str, chn: str) -> ResponseReturnValue:
    row, deny = _sub_load(token, "m3u")
    if deny is not None:
        return deny
    if row is None:
        return Response(status=404)
    if chn not in {c["code"] for c in _sub_publish(row)}:
        return Response("channel not subscribed", status=404)
    chm.ensure_seeded()
    if not chm.allowed(chn):
        return Response("channel disabled", status=404)
    m = iptv.live_m3u8(chn)
    if not m:
        return Response("upstream error", status=502)
    return Response(m, mimetype="application/vnd.apple.mpegurl")


@app.route("/sub/<token>/replay/<chn>.m3u8")
def sub_replay(token: str, chn: str) -> ResponseReturnValue:
    row, deny = _sub_load(token, "m3u")
    if deny is not None:
        return deny
    if row is None:
        return Response(status=404)
    if chn not in {c["code"] for c in _sub_publish(row)}:
        return Response("channel not subscribed", status=404)
    chm.ensure_seeded()
    if not chm.allowed(chn):
        return Response("channel disabled", status=404)
    m = iptv.replay_m3u8(chn, request.args.get("start", ""), request.args.get("end", ""))
    if not m:
        return Response("bad or unavailable: start/end 需为 Unix 秒或 yyyyMMddHHmmss",
                        status=502 if request.args.get("start") else 400)
    return Response(m, mimetype="application/vnd.apple.mpegurl")


@app.route("/sub/<token>/epg/<chn>")
def sub_epg(token: str, chn: str) -> ResponseReturnValue:
    row, deny = _sub_load(token, "epg")
    if deny is not None:
        return deny
    if row is None:
        return Response(status=404)
    if chn not in {c["code"] for c in _sub_publish(row)}:
        return Response("channel not subscribed", status=404)
    day = (request.args.get("date", "") or "").strip() or time.strftime("%Y%m%d")
    try:
        progs = cache.programs(chn, day)
    except Exception as e:
        app.logger.warning("拉取 EPG 失败（%s）：%s", chn, e)
        return jsonify({"error": "upstream unavailable", "detail": str(e)}), 502
    return jsonify({"code": "A000000", "date": day, "programs": progs})


@app.route("/sub/<token>/epg.xml")
def sub_epg_xml(token: str) -> ResponseReturnValue:
    row, deny = _sub_load(token, "epg")
    if deny is not None:
        return deny
    if row is None:
        return Response(status=404)
    days = max(1, min(int(row["epg_days"] or 2), 7))
    try:
        codes = [c["code"] for c in _sub_publish(row)]
        xml = chm.xmltv("", days, _sub_base(), codes=codes)
    except Exception as e:
        app.logger.warning("生成订阅 XMLTV 失败：%s", e)
        return Response("upstream unavailable", status=502)
    return Response(xml, mimetype="application/xml")


@app.route("/logo/<name>")
def logo(name: str) -> ResponseReturnValue:
    """本地台标：缺文件时按需抓取；仍失败才回退上游地址。"""
    key = name.split("-", 1)[0].split(".", 1)[0]
    row = store.logo_get(key)
    if not row:
        return Response(status=404)
    if not cache.logo_file(key) and row["url"]:
        _ = cache.ensure_logo(row["url"])
    got = cache.logo_file(key)
    if not got:
        return redirect(row["url"]) if row["url"] else Response(status=404)
    path, sha = got
    return send_file(path, conditional=True, etag=sha[:16], max_age=3600)


@app.route("/healthz")
def healthz() -> ResponseReturnValue:
    """进程级存活检查：只读本地状态，不访问上游，避免上游/DNS 异常时健康检查失败。"""
    t = token_store.status()
    return jsonify({
        "ok": True,
        "token_age": t["age"],
        "uptime": int(time.time() - START_AT),
    })


# ---------------- 后台单源 m3u 预览 ----------------

@app.route("/admin/stream/<chn>.m3u8")
def admin_play_stream(chn: str) -> ResponseReturnValue:
    if not chm.known(chn):
        return Response("channel not found", status=404)
    m3u = iptv.live_m3u8(chn)
    if not m3u:
        return Response("upstream error", status=502)
    return Response(m3u, mimetype="application/vnd.apple.mpegurl")


# ---------------- 管理界面 ----------------

def _sess(key: str) -> object:
    return cast(object, session.get(key))


def _csrf() -> str:
    tok = _sess("csrf")
    if not isinstance(tok, str) or not tok:
        tok = secrets.token_hex(16)
        session["csrf"] = tok
    return tok


def _authed() -> bool:
    if not AUTH_ENABLED:
        return True
    if not _sess("admin"):
        return False
    return _sess("sv") == store.get_auth()["version"]


@app.before_request
def _guard_admin() -> ResponseReturnValue | None:
    if not request.path.startswith("/admin"):
        return None
    if request.method == "POST":
        tok = _sess("csrf")
        if not tok or request.form.get("_csrf") != tok:
            return Response("CSRF 校验失败，请刷新页面后重试", status=400)
    if not AUTH_ENABLED:
        return None
    if request.path in ("/admin/login", "/admin/logout"):
        return None
    if not _authed():
        return redirect(url_for("login", next=request.path))
    return None


@app.after_request
def _security_headers(resp: Response) -> Response:
    _ = resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    _ = resp.headers.setdefault("X-Frame-Options", "DENY")
    _ = resp.headers.setdefault("Referrer-Policy", "same-origin")
    if request.path.startswith("/admin"):
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' http: https: data:; "
            "media-src 'self' blob: http: https:; "
            "connect-src 'self' http: https:; "
            "style-src 'self' 'unsafe-inline'; script-src 'unsafe-inline'")
    return resp


@app.context_processor
def _inject() -> dict[str, object]:
    return {
        "auth_enabled": AUTH_ENABLED,
        "authed": _authed(),
        "csrf_token": _csrf(),
        "csrf_field": lambda: Markup(
            '<input type="hidden" name="_csrf" value="%s">' % _csrf()),
    }


@app.template_global()
def logo_url(url: str) -> str:
    """模板里统一输出本地台标地址。"""
    return cache.logo_local(url, request.url_root.rstrip("/"))


def _ctx() -> dict[str, object]:
    return {
        "settings": settings.all(),
        "fields": config.FIELDS,
        "groups": config.GROUPS,
        "token": token_store.status(),
        "stats": store.stats(),
        "channels": len(chm.publish_cached()),
        "subscriptions": len(store.sub_list()),
        "uptime": int(time.time() - START_AT),
        "base": request.url_root.rstrip("/"),
        "account": store.get_auth(),
    }


@app.route("/admin")
def admin() -> str:
    return render_template("admin.html", **_ctx())


@app.route("/admin/save", methods=["POST"])
def admin_save() -> ResponseReturnValue:
    raw_cidrs = (request.form.get("web_allow_cidrs") or "").strip()
    bad = _invalid_cidrs(raw_cidrs)
    if bad:
        flash("未保存：Web 访问 CIDR 格式不正确：%s" % "、".join(bad), "error")
        return redirect(url_for("admin"))
    ip = request.remote_addr or ""
    if raw_cidrs and not _cidr_allowed(raw_cidrs, ip):
        flash(("未保存：当前 IP %s 不在新白名单内，保存后会立即失去后台访问；请先加入当前网段或留空允许所有" % ip),
              "error")
        return redirect(url_for("admin"))
    errors, changed = settings.save(request.form)
    if errors:
        for e in errors:
            flash(e, "error")
    else:
        flash("已保存 %d 项设置" % len(changed), "ok")
    return redirect(url_for("admin"))


@app.route("/admin/refresh", methods=["POST"])
def admin_refresh() -> ResponseReturnValue:
    tok = token_store.refresh()
    if tok:
        flash("authToken 已刷新：%s…" % tok[:24], "ok")
    else:
        flash("刷新失败，请检查 userToken / playauth 域名", "error")
    return redirect(url_for("admin"))


@app.route("/admin/test", methods=["POST"])
def admin_test() -> ResponseReturnValue:
    import requests
    import urllib3
    urllib3.disable_warnings()
    chn = settings.get("default_chn")
    m = iptv.live_m3u8(chn)
    if not m:
        flash("测试失败：%s 取不到 m3u8" % chn, "error")
        return redirect(url_for("admin"))
    seg = next((ln.strip() for ln in m.splitlines()
                if ln.strip() and not ln.startswith("#")), None)
    if not seg:
        flash("测试失败：m3u8 无切片", "error")
        return redirect(url_for("admin"))
    r = requests.get(seg, timeout=20, verify=False)
    flash("测试成功：%s m3u8 %d 行，首片 %s（%d 字节）"
          % (chn, len(m.splitlines()), r.status_code, len(r.content)),
          "ok" if r.status_code == 200 else "error")
    return redirect(url_for("admin"))


@app.route("/admin/reset", methods=["POST"])
def admin_reset() -> ResponseReturnValue:
    settings.reset()
    flash("已恢复默认设置", "ok")
    return redirect(url_for("admin"))


# ---------------- 频道治理 ----------------

@app.route("/admin/channels")
def admin_channels() -> str:
    # 只读内存快照；上游刷新交给后台任务，页面不再阻塞
    sts = chm.stations_fast()
    codes = [s["code"] for st in sts for s in st["sources"]]
    return render_template("channels.html", stations=sts, rules=store.rules(),
                           sort_rules=chm.sort_rules_text(),
                           replay=chm.replay_availability(codes),
                           total=sum(len(s["sources"]) for s in sts),
                           live=sum(1 for s in sts if s["enabled"]),
                           loading=not sts,
                           job=jobs.get("refresh-upstream"))


def _refresh_active() -> bool:
    job = jobs.get("refresh-upstream")
    return bool(job and job["state"] == "running")


@app.route("/admin/tasks")
def admin_tasks() -> ResponseReturnValue:
    return jsonify({"jobs": jobs.listing()})


# ---------------- 订阅管理 ----------------

def _sub_days(value: str, default: int = 2) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return default
    return max(1, min(n, 7))


def _new_token() -> str:
    while True:
        token = secrets.token_hex(8)
        if store.sub_by_token(token) is None:
            return token


_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")


def _pick_token(raw: str) -> tuple[str, str]:
    """空 → 随机 token；否则校验自定义 token，返回 (token, 错误信息)。"""
    token = (raw or "").strip()
    if not token:
        return _new_token(), ""
    if not _TOKEN_RE.match(token):
        return "", "Token 只能包含字母、数字、_ 和 -，长度 4–64"
    return token, ""


@app.route("/admin/subscriptions")
def admin_subscriptions() -> str:
    base = request.url_root.rstrip("/")
    pub = chm.publish_cached()
    views: list[dict[str, object]] = []
    for s in store.sub_list():
        token = s["token"]
        names = _selected_stations(s, pub)
        count = len({c["group"] for c in pub if c["group"] in names})
        views.append({
            "id": s["id"], "name": s["name"], "token": token,
            "cidrs": s["cidrs"], "enable_m3u": s["enable_m3u"],
            "enable_epg": s["enable_epg"], "epg_days": s["epg_days"],
            "enabled": s["enabled"], "count": count,
            "m3u_url": "%s/sub/%s/playlist.m3u" % (base, token),
            "epg_url": "%s/sub/%s/epg.xml" % (base, token),
        })
    return render_template("subscriptions.html", subs=views,
                           ready=bool(pub),
                           channels=len(_station_options(pub)))


@app.route("/admin/subscriptions/new", methods=["GET", "POST"])
def admin_subscription_new() -> ResponseReturnValue:
    if request.method == "POST":
        cidrs = (request.form.get("cidrs") or "").strip()
        bad = _invalid_cidrs(cidrs)
        if bad:
            flash("CIDR 格式不正确：%s" % "、".join(bad), "error")
            return redirect(url_for("admin_subscription_new"))
        stations = request.form.getlist("station")
        token, terr = _pick_token(request.form.get("token") or "")
        if terr:
            flash(terr, "error")
            return redirect(url_for("admin_subscription_new"))
        if store.sub_by_token(token):
            flash("Token 已被占用，请换一个", "error")
            return redirect(url_for("admin_subscription_new"))
        _ = store.sub_create(
            (request.form.get("name") or "").strip() or "未命名订阅",
            token, cidrs,
            1 if request.form.get("enable_m3u") else 0,
            1 if request.form.get("enable_epg") else 0,
            _sub_days(request.form.get("epg_days") or "2"),
            stations)
        flash("订阅已创建，到列表复制地址即可使用" if stations else
              "订阅已创建，但没有选择任何频道，清单会为空", "ok")
        return redirect(url_for("admin_subscriptions"))

    pub = chm.publish_cached()
    return render_template("subscription.html", sub=None, token=_new_token(),
                           selected=_selected_stations(None, pub),
                           channel_options=_station_options(pub),
                           base=request.url_root.rstrip("/"))


@app.route("/admin/subscriptions/<int:sid>", methods=["GET", "POST"])
def admin_subscription_edit(sid: int) -> ResponseReturnValue:
    sub = store.sub_get(sid)
    if not sub:
        abort(404)
    if request.method == "POST":
        cidrs = (request.form.get("cidrs") or "").strip()
        bad = _invalid_cidrs(cidrs)
        if bad:
            flash("CIDR 格式不正确：%s" % "、".join(bad), "error")
            return redirect(url_for("admin_subscription_edit", sid=sid))
        raw_token = request.form.get("token")
        if raw_token is None:                 # 局部提交未带 token 时保持原值
            token, terr = sub["token"], ""
        else:
            token, terr = _pick_token(raw_token)
        if terr:
            flash(terr, "error")
            return redirect(url_for("admin_subscription_edit", sid=sid))
        clash = store.sub_by_token(token)
        if clash and clash["id"] != sid:
            flash("Token 已被其它订阅占用，请换一个", "error")
            return redirect(url_for("admin_subscription_edit", sid=sid))
        store.sub_update(
            sid,
            (request.form.get("name") or "").strip() or "未命名订阅",
            cidrs,
            1 if request.form.get("enable_m3u") else 0,
            1 if request.form.get("enable_epg") else 0,
            _sub_days(request.form.get("epg_days") or "2"),
            request.form.getlist("station"),
            1 if request.form.get("enabled") else 0)
        if token != sub["token"]:
            store.sub_set_token(sid, token)
        flash("订阅已保存", "ok")
        return redirect(url_for("admin_subscriptions"))

    pub = chm.publish_cached()
    return render_template("subscription.html", sub=sub, token=sub["token"],
                           selected=_selected_stations(sub, pub),
                           channel_options=_station_options(pub),
                           base=request.url_root.rstrip("/"))


@app.route("/admin/subscriptions/<int:sid>/delete", methods=["POST"])
def admin_subscription_delete(sid: int) -> ResponseReturnValue:
    if not store.sub_get(sid):
        abort(404)
    store.sub_delete(sid)
    flash("订阅已删除", "ok")
    return redirect(url_for("admin_subscriptions"))


@app.route("/admin/subscriptions/<int:sid>/token", methods=["POST"])
def admin_subscription_token(sid: int) -> ResponseReturnValue:
    if not store.sub_get(sid):
        abort(404)
    store.sub_set_token(sid, _new_token())
    flash("已更换 token，旧地址立即失效", "ok")
    return redirect(url_for("admin_subscription_edit", sid=sid))


@app.route("/admin/channels/save", methods=["POST"])
def channels_save() -> ResponseReturnValue:
    if _refresh_active():
        flash("上游刷新进行中，暂时不能修改频道，请等刷新结束", "error")
        return redirect(url_for("admin_channels"))
    full = request.form.get("form_full") == "1"
    items: list[dict[str, object]] = []
    station_count = 0
    sts = chm.stations_fast()
    if not sts:
        flash("频道列表尚未就绪，稍后刷新页面再保存", "error")
        return redirect(url_for("admin_channels"))
    for i, st in enumerate(sts):
        station_count = i + 1
        codes = [s["code"] for s in st["sources"]]
        # 每台一组「发布」复选框，可多选；不勾任何一项表示该台不发布。
        picks = {p.strip() for p in request.form.getlist("pub_%d" % i) if p.strip() in codes}
        for s in st["sources"]:
            c = s["code"]
            item: dict[str, object] = {"code": c,
                                       "name": (request.form.get("nm_%s" % c) or "").strip()}
            if full:                       # 完整表单时才改发布状态，避免局部提交误停用
                item["enabled"] = 1 if c in picks else 0
                item["primary"] = 0        # 主源概念已移除，顺手清掉旧标记
            items.append(item)
    if items:
        store.put_channel_prefs(items)
    _ = chm.rebuild_cached()            # 用快照重建，不刷新上游
    flash("已保存 %d 个台 / %d 个源，排序规则实时生效" % (station_count, len(items)), "ok")
    return redirect(url_for("admin_channels"))


@app.route("/admin/channels/sort-save", methods=["POST"])
def channels_sort_save() -> ResponseReturnValue:
    if _refresh_active():
        flash("上游刷新进行中，暂时不能修改排序规则", "error")
        return redirect(url_for("admin_channels"))
    raw = request.form.get("sort_rules") or ""
    bad: list[str] = []
    for line in raw.splitlines():
        pattern = line.strip()
        if not pattern:
            continue
        try:
            _ = re.compile(pattern)
        except re.error as e:
            bad.append("%s（%s）" % (pattern, e))
    if bad:
        flash("排序规则有误，未保存：%s" % "；".join(bad), "error")
        return redirect(url_for("admin_channels"))
    store.put_setting("sort_rules", raw.strip())
    _ = chm.reorder_snapshot()          # 只重排内存，不刷新上游
    flash("排序规则已保存，立即生效", "ok")
    return redirect(url_for("admin_channels"))


@app.route("/admin/channels/refresh", methods=["POST"])
def channels_refresh() -> ResponseReturnValue:
    """后台增量刷新上游，带进度；完成后页面自动刷新。"""
    if _refresh_active():
        flash("刷新已在后台进行中，请稍候", "ok")
        return redirect(url_for("admin_channels"))

    def work(report: jobs.Progress) -> str:
        res = chm.refresh_upstream(report)
        return "刷新完成：新增 %(added)d，移除 %(removed)d，保留 %(kept)d，频道 %(channels)d 个" % res

    _ = jobs.start("refresh-upstream", work)
    flash("已在后台增量刷新上游，可在本页查看进度", "ok")
    return redirect(url_for("admin_channels"))


@app.route("/admin/rules/save", methods=["POST"])
def rules_save() -> ResponseReturnValue:
    if _refresh_active():
        flash("上游刷新进行中，暂时不能修改名称规则", "error")
        return redirect(url_for("admin_channels"))
    rows: list[dict[str, object]] = []
    for r in store.rules():
        rid = r["id"]
        if request.form.get("del_%d" % rid):
            continue
        pattern = (request.form.get("p_%d" % rid) or "").strip()
        if not pattern:
            continue
        rows.append({
            "pattern": pattern,
            "replacement": request.form.get("r_%d" % rid) or "",
            "enabled": 1 if request.form.get("on_%d" % rid) else 0,
        })
    new_p = (request.form.get("new_p") or "").strip()
    if new_p:
        rows.append({"pattern": new_p,
                     "replacement": request.form.get("new_r") or "",
                     "enabled": 1})
    store.replace_rules(rows)
    _ = chm.rebuild_cached()            # 用快照重建，不刷新上游
    flash("已保存 %d 条名称规则" % len(rows), "ok")
    return redirect(url_for("admin_channels"))


@app.route("/admin/account", methods=["GET", "POST"])
def account() -> ResponseReturnValue:
    cur = store.get_auth()
    if request.method == "POST":
        current = request.form.get("current") or ""
        username = (request.form.get("username") or "").strip()
        pw1 = request.form.get("password") or ""
        pw2 = request.form.get("confirm") or ""
        if not auth.verify_password(current, cur["pass_hash"]):
            flash("当前密码不正确", "error")
        elif not username:
            flash("账号不能为空", "error")
        elif pw1 and (len(pw1) < 8 or pw1 != pw2):
            flash("新密码至少 8 位，且两次输入一致", "error")
        else:
            store.put_auth(username=username,
                           pass_hash=auth.hash_password(pw1) if pw1 else None,
                           must_change=0 if pw1 else cur["must_change"],
                           bump=True)
            now = store.get_auth()
            session["admin"] = now["username"]
            session["sv"] = now["version"]
            flash("已更新，其他设备上的登录已失效", "ok")
            return redirect(url_for("admin"))
    return render_template("account.html", username=cur["username"],
                           must_change=cur["must_change"])


@app.route("/admin/login", methods=["GET", "POST"])
def login() -> ResponseReturnValue:
    if not AUTH_ENABLED:
        return redirect(url_for("admin"))
    if _authed():
        return redirect(url_for("admin"))
    ip = request.remote_addr or "-"
    if request.method == "POST":
        if auth.locked(ip):
            flash("尝试过于频繁，请 5 分钟后再试", "error")
            return render_template("login.html", username=store.get_auth()["username"]), 429
        cur = store.get_auth()
        user = (request.form.get("username") or "").strip()
        pw = request.form.get("password") or ""
        if user == cur["username"] and auth.verify_password(pw, cur["pass_hash"]):
            auth.note_ok(ip)
            session.clear()
            session["admin"] = cur["username"]
            session["sv"] = cur["version"]
            session["csrf"] = secrets.token_hex(16)
            session.permanent = True
            nxt = request.args.get("next") or ""
            return redirect(nxt if nxt.startswith("/admin") else url_for("admin"))
        auth.note_fail(ip)
        flash("账号或密码错误", "error")
    return render_template("login.html", username=store.get_auth()["username"])


@app.route("/admin/logout")
def logout() -> ResponseReturnValue:
    session.clear()
    return redirect(url_for("login"))
