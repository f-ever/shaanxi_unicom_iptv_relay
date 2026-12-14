"""默认配置 + Web 设置项元数据。

运行期的值存放在 SQLite（`data/iptv.db`），可在 `/admin` 修改；
这里的 DEFAULTS 只用于首次启动与“恢复默认”。
"""

# ---- 设置项默认值 ----
# 账号/设备类默认留空：首次启动请在 /admin 填写自己的信息后再使用，
# 仓库里不保存任何真实账号、STBID、MAC。
DEFAULTS: dict[str, str] = {
    # 账号与设备
    "account": "",
    "sn": "",
    "model": "",
    "rom": "",
    "mac": "",
    # 直播 / 回看
    "partner": "SN_CUCC",
    "cdn_live": "cucc-livod-new.tx-cdn.gitv.tv",
    "cdn_tvod": "cucc-tvod.tx-cdn.gitv.tv",
    "epg_host": "epg-cucc.live.gitv.tv",
    # 鉴权
    "playauth_host": "sncucc-live.playauth.gitv.tv",
    "user_token": "",
    "default_chn": "G_CCTV-1-HQ",
    "auth_token": "",
    "source_priority": "4K,HQ,CQ",
    # Web 访问控制
    "web_allow_cidrs": "",
}

# ---- 设置项展示（label / 说明）----
FIELDS: dict[str, tuple[str, str]] = {
    "account": ("OTT 账号", "电信/联通侧开户的 IPTV 账号"),
    "sn": ("STBID / CUEI", "机顶盒序列号，playauth 上送"),
    "model": ("机型", "机顶盒型号，例如 B860AV2.1"),
    "rom": ("ROM 版本", "机顶盒固件版本，例如 1.0.0"),
    "mac": ("MAC", "带冒号小写，例如 00:11:22:33:44:55"),
    "partner": ("partnerCode", "省份合作方，陕西为 SN_CUCC"),
    "cdn_live": ("直播 CDN", "形如 cucc-livod-new.tx-cdn.gitv.tv"),
    "cdn_tvod": ("回看 CDN", "形如 cucc-tvod.tx-cdn.gitv.tv"),
    "epg_host": ("EPG 域名", "频道/节目单域名"),
    "playauth_host": ("playauth 域名", "签发播放 authToken 的服务"),
    "user_token": ("userToken（可留空）",
                   "官方登录态的用户 UUID；实测 playauth 不校验，留空即用占位值"),
    "default_chn": ("探针频道", "刷新 authToken 时使用的频道"),
    "auth_token": ("备用 authToken", "留空即自动签发；应急时可手填"),
    "source_priority": ("默认源优先级",
                        "台名/编号里出现的关键字，靠前优先，逗号分隔；默认 4K,HQ,CQ"),
    "web_allow_cidrs": ("Web 访问来源（CIDR）",
                        "管理界面/首页的 IP 白名单，每行或逗号分隔；留空、0.0.0.0 或 0.0.0.0/0 允许所有。"
                        + "/healthz、/static、/logo 与 /sub 订阅接口不受影响"),
}

GROUPS: list[tuple[str, list[str]]] = [
    ("账号与设备", ["account", "sn", "model", "rom", "mac"]),
    ("直播 / 回看", ["partner", "cdn_live", "cdn_tvod", "epg_host"]),
    ("鉴权", ["playauth_host", "user_token", "default_chn", "auth_token"]),
    ("频道", ["source_priority"]),
    ("Web 访问控制", ["web_allow_cidrs"]),
]

KEYS: list[str] = list(DEFAULTS)
