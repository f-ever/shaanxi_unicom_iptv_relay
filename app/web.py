"""Flask 路由：对外播放接口 + 管理界面。"""

import os
import secrets
import time
from datetime import timedelta
from typing import cast

from flask import (Flask, Response, flash, jsonify, redirect, render_template,
                   request, send_file, session, url_for)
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


# ---------------- 对外接口 ----------------

@app.route("/")
def index() -> str:
    base = request.url_root.rstrip("/")
    chans, load_error = _chn_list_safe()
    return render_template("index.html", base=base, channels=len(chans),
                           load_error=load_error,
                           uptime=int(time.time() - START_AT),
                           token=token_store.status())


@app.route("/playlist.m3u")
def playlist() -> ResponseReturnValue:
    base = request.url_root.rstrip("/")
    mode = (request.args.get("catchup") or "emby").lower()
    try:
        chans = _chn_list()
    except Exception as e:
        app.logger.warning("生成清单失败：%s", e)
        return Response("upstream unavailable", status=502)
    # url-tvg 与 x-tvg-url 两种写法都给，兼容不同播放器
    lines = ['#EXTM3U url-tvg="%s/epg.xml" x-tvg-url="%s/epg.xml"' % (base, base)]
    for ch in chans:
        extra = ""
        if mode != "none":
            # Kodi/TVBox 等客户端用；Emby/Jellyfin 会忽略该标签
            extra = (' catchup="default" catchup-days="6" catchup-source="%s/replay/%s.m3u8?start=${(b)yyyyMMddHHmmss}&end=${(e)yyyyMMddHHmmss}"'
                     % (base, ch["code"]))
        lines.append('#EXTINF:-1 tvg-id="%s" tvg-name="%s" tvg-logo="%s" group-title="%s"%s,%s'
                     % (ch["code"], ch["name"], cache.logo_local(ch["logo"], base),
                        ch["group"], extra, ch["name"]))
        lines.append("%s/live/%s.m3u8" % (base, ch["code"]))
    return Response("\n".join(lines) + "\n", mimetype="application/vnd.apple.mpegurl")


@app.route("/live/<chn>.m3u8")
def live(chn: str) -> ResponseReturnValue:
    chm.ensure_seeded()
    if not chm.allowed(chn):
        return Response("channel disabled", status=404)
    m = iptv.live_m3u8(chn)
    if not m:
        return Response("upstream error", status=502)
    return Response(m, mimetype="application/vnd.apple.mpegurl")


@app.route("/replay/<chn>.m3u8")
def replay(chn: str) -> ResponseReturnValue:
    chm.ensure_seeded()
    if not chm.allowed(chn):
        return Response("channel disabled", status=404)
    m = iptv.replay_m3u8(chn, request.args.get("start", ""), request.args.get("end", ""))
    if not m:
        return Response("bad or unavailable: start/end 需为 Unix 秒或 yyyyMMddHHmmss",
                        status=502 if request.args.get("start") else 400)
    return Response(m, mimetype="application/vnd.apple.mpegurl")


@app.route("/epg/<chn>")
def epg(chn: str) -> ResponseReturnValue:
    """单频道日节目单：走 SQLite 缓存，缺省今天，字段为归一化后的节目列表。"""
    day = (request.args.get("date", "") or "").strip() or time.strftime("%Y%m%d")
    try:
        progs = cache.programs(chn, day)
    except Exception as e:
        app.logger.warning("拉取 EPG 失败（%s）：%s", chn, e)
        return jsonify({"error": "upstream unavailable", "detail": str(e)}), 502
    return jsonify({"code": "A000000", "date": day, "programs": progs})


@app.route("/epg.xml")
def epg_xml() -> ResponseReturnValue:
    try:
        xml = chm.xmltv(request.args.get("date", ""), request.args.get("days", "1"),
                        request.url_root.rstrip("/"))
    except Exception as e:
        app.logger.warning("生成 XMLTV 失败：%s", e)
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


@app.route("/channels.json")
def channels_json() -> ResponseReturnValue:
    try:
        return jsonify(_chn_list())
    except Exception as e:
        app.logger.warning("导出频道 JSON 失败：%s", e)
        return jsonify({"error": "upstream unavailable", "detail": str(e)}), 502


@app.route("/healthz")
def healthz() -> ResponseReturnValue:
    """进程级存活检查：只读本地状态，不访问上游，避免上游/DNS 异常时健康检查失败。"""
    t = token_store.status()
    return jsonify({
        "ok": True,
        "token_age": t["age"],
        "uptime": int(time.time() - START_AT),
    })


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
            "default-src 'self'; img-src 'self' http: https: data:; style-src 'self' 'unsafe-inline'; script-src 'unsafe-inline'")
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
        "uptime": int(time.time() - START_AT),
        "base": request.url_root.rstrip("/"),
        "account": store.get_auth(),
    }


@app.route("/admin")
def admin() -> str:
    return render_template("admin.html", **_ctx())


@app.route("/admin/save", methods=["POST"])
def admin_save() -> ResponseReturnValue:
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
                           replay=chm.replay_availability(codes),
                           total=sum(len(s["sources"]) for s in sts),
                           live=sum(1 for s in sts if s["enabled"]),
                           loading=not sts,
                           job=jobs.get("refresh-upstream"))


@app.route("/admin/tasks")
def admin_tasks() -> ResponseReturnValue:
    return jsonify({"jobs": jobs.listing()})


@app.route("/admin/channels/save", methods=["POST"])
def channels_save() -> ResponseReturnValue:
    full = request.form.get("form_full") == "1"
    items: list[dict[str, object]] = []
    orders: list[dict[str, object]] = []
    station_count = 0
    sts = chm.stations_fast()
    if not sts:
        flash("频道列表尚未就绪，稍后刷新页面再保存", "error")
        return redirect(url_for("admin_channels"))
    for i, st in enumerate(sts):
        station_count = i + 1
        codes = [s["code"] for s in st["sources"]]
        try:
            order = int(request.form.get("order_%d" % i, st["order"]) or 0)
        except ValueError:
            order = st["order"]
        orders.extend({"code": c, "sort": order} for c in codes)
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
    store.put_channel_prefs(orders)
    store.put_channel_prefs(items)
    chm.invalidate()
    flash("已保存 %d 个台 / %d 个源" % (station_count, len(items)), "ok")
    return redirect(url_for("admin_channels"))


@app.route("/admin/channels/move", methods=["POST"])
def channels_move() -> ResponseReturnValue:
    sts = chm.stations_fast()
    if not sts:
        flash("频道列表尚未就绪，稍后刷新页面再操作", "error")
        return redirect(url_for("admin_channels"))
    try:
        i = int(request.form.get("i", "-1"))
    except ValueError:
        i = -1
    j = i - 1 if request.form.get("dir") == "up" else i + 1
    if 0 <= i < len(sts) and 0 <= j < len(sts):
        sts[i], sts[j] = sts[j], sts[i]
        for n, st in enumerate(sts):
            chm.set_order([s["code"] for s in st["sources"]], (n + 1) * 10)
        flash("已调整「%s」的顺序" % sts[j]["name"], "ok")
    return redirect(url_for("admin_channels"))


@app.route("/admin/channels/presort", methods=["POST"])
def channels_presort() -> ResponseReturnValue:
    sts = chm.stations_fast()
    if not sts:
        flash("频道列表尚未就绪，稍后刷新页面再操作", "error")
        return redirect(url_for("admin_channels"))
    n = chm.presort(sts)
    flash("已按 CCTV → 卫视 → 其他 预排序（%d 个源）" % n, "ok")
    return redirect(url_for("admin_channels"))


@app.route("/admin/channels/refresh", methods=["POST"])
def channels_refresh() -> ResponseReturnValue:
    """后台刷新上游频道，立即返回；页面轮询任务状态后自动刷新。"""
    def work() -> str:
        _ = iptv.channels(force=True)
        chm.invalidate()
        n = chm.presort()
        return "已从上游刷新并重新预排序（%d 个源）" % n

    _ = jobs.start("refresh-upstream", work)
    flash("已在后台刷新上游频道，完成后页面会自动更新", "ok")
    return redirect(url_for("admin_channels"))


@app.route("/admin/rules/save", methods=["POST"])
def rules_save() -> ResponseReturnValue:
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
    chm.invalidate()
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
