# 陕西联通 IPTV 中转服务（直播 + 回看）

把官方 GITV（银河）直播/回看链路封装成标准 m3u / m3u8，供 Emby、Jellyfin、Kodi、tvheadend 等播放器直接订阅，
自带 Web 管理界面与 SQLite 配置存储。

> 仅供学习交流，禁止商业用途。必须使用官方 IPTV 账号，鉴权全部走官方接口，不破解会员、不绕过授权。

## 快速开始

```bash
python -m venv .venv
.venv/Scripts/pip install -r requirements.txt     # Linux/macOS 用 .venv/bin/pip
.venv/Scripts/python run.py                       # 0.0.0.0:23456
```

打开 `http://<主机>:23456/` 看概览，`/admin` 改设置，播放器订阅 `http://<主机>:23456/playlist.m3u`。

环境变量（均可选）：

| 变量 | 作用 |
| --- | --- |
| `PORT` | 监听端口，默认 23456 |
| `ADMIN_USER` | 首次初始化时的管理账号，默认 `admin` |
| `ADMIN_PASSWORD` | 首次初始化时的管理密码，默认 `admin`；仅首次生效，之后以库里为准 |
| `IPTV_NO_AUTH` | 设为 `1` 关闭管理登录校验（仅限反代已鉴权的内网，不建议公网） |
| `COOKIE_SECURE` | 设为 `1` 时会话 Cookie 带 `Secure`（HTTPS 部署时开） |
| `SECRET_KEY` | 会话签名密钥；不设则持久化在库里，重启后登录态不丢 |
| `IPTV_DB` | SQLite 路径，默认 `data/iptv.db`；二进制模式下默认是**可执行文件同级**的 `data/iptv.db` |

首次使用：仓库里的账号与设备字段**默认留空**，启动后打开 `/admin` 填写自己的
OTT 账号、STBID、机型、ROM、MAC 再保存；不填无法播放。真实值只存在本机 `data/iptv.db`。

## 编译为独立二进制

不装 Python 也能运行：`build.py` 用 PyInstaller 把解释器、依赖与模板一起打进产物。

```bash
pip install -r requirements-build.txt      # 仅构建机需要
python build.py                            # 目录模式（默认）→ dist/iptv-relay/
python build.py --onefile                  # 单文件 → dist/iptv-relay(.exe)
```

- 目录模式启动快、适合容器与长期运行；单文件便于分发，启动时先解压到临时目录。
- 产物自包含 CPython 运行时，目标机只需同类系统的 glibc；Windows 产物为 `.exe`。
- 数据库默认落在**可执行文件同级**的 `data/iptv.db`（源码模式仍是 `server/data/iptv.db`），
  可用 `IPTV_DB` 覆盖；监听端口等仍由环境变量控制：

```bash
PORT=23456 IPTV_DB=/srv/iptv/iptv.db ./dist/iptv-relay/iptv-relay
```

- PyInstaller 不支持交叉编译：要 Linux 二进制就在 Linux 上构建（或直接用下面的 Docker 构建）。

## 打包源码

`pack.sh` / `pack.ps1` 把整个项目源码打成可分发压缩包（版本号取 git tag），
自动排除 `.venv/`、`data/`（含账号库）、`dist/`、`build/`、`.git/`、`__pycache__`、`*.pyc`、`.env`，
并输出 SHA256。

```bash
# Linux / macOS / Git Bash
bash pack.sh                  # → dist/iptv-relay-v1.0.0-src.tar.gz
bash pack.sh -o /tmp/release  # 指定输出目录
```

```powershell
# Windows PowerShell
.\pack.ps1                    # → dist\iptv-relay-v1.0.0-src.zip
.\pack.ps1 -Output D:\release # 指定输出目录
```

压缩包内是 `iptv-relay-v1.0.0-src/` 目录，包含 `app/`、`tools/`、`Dockerfile`、`Dockerfile.cn`、
`docker-compose.yml`、`build.py`、`requirements*.txt`、`README.md` 等；不含任何运行数据。

## Docker 部署

两阶段构建：先用 PyInstaller 打出自带运行时的二进制，再复制进精简的
`debian:bookworm-slim` 运行层，**容器里不需要 Python**。`docker-compose.yml` 已配好端口、
数据卷与健康检查，默认使用官方源的 `Dockerfile`。

国内网络若在 `apt-get update` 阶段报 `Temporary failure resolving 'deb.debian.org'`
（或 pip 访问 PyPI 超时），改用 `Dockerfile.cn`：apt 走清华镜像、pip 走清华 PyPI 镜像。
它不是默认，按需指定：

```bash
cd server
DOCKERFILE=Dockerfile.cn docker compose up -d --build
docker compose logs -f
docker compose ps                   # 健康状态 healthy
```

也可以不走 compose：

```bash
docker build -f Dockerfile.cn -t shaanxi-iptv-relay:cn .
docker run -d --name iptv-relay -p 23456:23456 -v "$PWD/data:/data" shaanxi-iptv-relay:cn
```

镜像源可换（清华 → 阿里云等）：

```bash
DOCKERFILE=Dockerfile.cn docker compose build \
  --build-arg APT_MIRROR=https://mirrors.aliyun.com \
  --build-arg PIP_INDEX=https://mirrors.aliyun.com/pypi/simple/
```

海外网络直接用默认：

```bash
docker compose up -d --build
```

- 访问 `http://<主机>:23456/`，管理页 `/admin`；初始账号 `admin / admin`，
  可在 compose 里用 `ADMIN_USER` / `ADMIN_PASSWORD` 改首次初始化的值。
- 数据库持久化在宿主机 `./data`（容器内 `/data`），删容器不丢配置。
- 升级：`docker compose up -d --build`；只重启：`docker compose restart`。
- 反向代理 / HTTPS 时把 `COOKIE_SECURE=1` 加进 `environment`。
- 若连 Docker Hub 拉基础镜像都慢，需要给 Docker 配置 registry mirror（这一步在 Docker
  守护进程配置里，Dockerfile 无法代劳）。

## 管理登录

单用户模式，默认账号密码都是 **`admin` / `admin`**（`ADMIN_USER` / `ADMIN_PASSWORD` 可改初始值）。

- 首次启动自动写入 `auth` 表，登录后顶部会提示「仍在使用初始密码」，到 `/admin/account` 改账号/密码
- 密码用 PBKDF2-SHA256（20 万次 + 随机盐）存储，从不落明文
- 会话走 Flask 签名 Cookie：`HttpOnly` + `SameSite=Lax`，有效期 12 小时；
  密钥持久化在库里，进程重启后登录态仍在（`SECRET_KEY` 可覆盖）
- 改账号或密码会递增会话版本号，**其他设备上的登录立即失效**，当前会话自动续上
- 所有管理 POST 表单带 CSRF token，缺失/不匹配直接 400
- 同一 IP 连续 5 次密码错误 → 锁定 5 分钟（429）
- 管理响应统一加 `X-Frame-Options: DENY`、`X-Content-Type-Options: nosniff`、
  `Cache-Control: no-store` 与基础 CSP
- 忘了密码：停服后删除 `data/iptv.db` 里的 `auth` 表行（或整库重置），重启即回到 `admin/admin`

## 获取 STBID / CUEI / MAC

STBID 是**出厂写死**的设备标识（Amlogic unifykey 里的 `usid`，U-Boot 带到 bootargs 的
`ProductID`），客户端只读取、不会计算；`CUEI == STBID == Build.SERIAL`。
所以它不能由 MAC 推导，只能从盒子上读出来（或看机身背面 32 位条码）。

盒子已开 adb 时直接取：

```bash
adb connect <盒子IP>:5555
adb shell getprop ro.boot.serialno        # STBID / CUEI，32 位十六进制
adb shell getprop ro.cm.stb.STBID         # ZTE 定制属性，同值
adb shell getprop ro.cm.stb.MAC           # MAC（大写带冒号）
adb shell getprop ro.cm.stb.type          # 机型
adb shell getprop ro.cm.stb.RomVersion    # ROM 版本
adb shell cat /proc/cmdline | tr ' ' '\n' | grep -E 'ProductID|mac='
```

把前两项任意一个填进 `/admin` 的「STBID / CUEI」，MAC 填成 `xx:xx:xx:xx:xx:xx` 形式。

> 32 位结构的末 12 位就是 MAC，前面是运营商/厂商/型号/批次与校验位（行业标准
> `AA BBBB CCCCCC DDD E FFFF GGGGGGGGGGGG`），属生产分配值。克隆设备时要连
> unifykey 的 `usid` 一起写，只改 MAC 会导致两者不一致。

## 链路

```text
EPG(chnInfos) → 离线签 playAuthToken → 官方 playauth 换 CDN authToken
              → CDN m3u8（重写 TS 为绝对地址）→ TS 切片
```

- **频道/台标**：`http://epg-cucc.live.gitv.tv/chnInfos/SN_CUCC/0.json`（83 组，按台分组后 78 个台，缓存 5 分钟）
- **直播**：`cucc-livod-new.tx-cdn.gitv.tv/gitv_live/{chn}/{chn}.m3u8`
- **回看**：`cucc-tvod.tx-cdn.gitv.tv/gitv_live/{chn}/history.m3u8?start=<秒>&end=<秒>`
- **EPG**：`http://epg-cucc.live.gitv.tv/chnDayEpg/SN_CUCC/{Base64(chn)}/{yyyyMMdd}.json`
- 直播与回看共用同一枚 `authToken`（`64hex_64hex_<签发秒>_64hex`，跨频道通用）

## 接口

| 路径 | 说明 |
| --- | --- |
| `GET /` | 概览页 |
| `GET /playlist.m3u` | m3u 清单：`group-title` 为台名；默认每台一个源，可在频道管理里勾选同台多个源 |
| `GET /playlist.m3u?catchup=none` | 不带 catchup 标签的纯净清单 |
| `GET /live/{chn}.m3u8` | 直播 m3u8 |
| `GET /replay/{chn}.m3u8?start=<时间>&end=<时间>` | 回看 m3u8，时间支持 Unix 秒 / 毫秒 / `yyyyMMddHHmmss` / ISO |
| `GET /epg/{chn}?date=yyyyMMdd` | 日节目单 JSON |
| `GET /epg.xml?days=7` | 全频道 XMLTV（`days` 1–7，默认 1；7 天约 3MB/9s，缓存 10 分钟） |
| `GET /channels.json` | 发布清单（JSON） |
| `GET /healthz` | 健康检查 |
| `GET /admin` | 设置页 |
| `GET /admin/channels` | 频道管理页（源列表、规则、排序、发布） |

## 管理界面

`/admin` 可维护全部运行期参数（账号、STBID、机型/ROM、MAC、partnerCode、CDN、EPG/playauth 域名、
userToken、探针频道、备用 authToken），保存即生效，无需重启；页面上另有：

- **刷新 authToken**：立刻走官方 playauth 换新 token
- **测试直播**：用探针频道取 m3u8 + 首个 TS，验证整条链路
- **恢复默认**：回写 `app/config.py` 的 `DEFAULTS`
- **账号**（`/admin/account`）：修改单用户账号与密码，保存后其他设备登录失效

设置项的默认值与说明集中在 `app/config.py`（`DEFAULTS` / `FIELDS` / `GROUPS`）。

## 频道管理（`/admin/channels`）

上游 83 个源、去重前按台名分 78 组，页面按台分组展示：

- **名称替换规则**：按顺序执行的正则替换，默认一条 `\s*(高清|超清|标清)\s*$ → 空`，
  保存即作用于所有台名；每个源还可以单独填“显示名”，优先于规则。
- **排序**：每个台一个排序号，`上移/下移` 会相邻交换并重写序号；`预排序` 按
  CCTV（按频道号）→ 卫视（按常见顺序）→ 其他 重新编号。
- **发布**：每个台一组复选框，**可以同时勾选多个源**；勾中的源都会进清单，全不勾即该台不发布，
  该台从清单消失且 `/live`、`/replay` 直接 404。首次运行或从旧版本升级时，每台只会勾选一个默认源
  （按台名/编号关键字 **4K > HQ > CQ**，优先级高于码率，可用设置项 `source_priority` 改成任意关键字列表），
  之后复选框状态就是发布集合，页面保存什么就发布什么，不再自动改动。
  同台多源在清单里共用台名，用 `tvg-id` 区分，不加清晰度后缀。
- `刷新上游` 重新拉 chnInfos 并重排。
- **回看列**：上游 `forbidReplay` 对全部 83 个组恒为 `1`，与实际能否回看无关；页面改按当日节目级
  `canReplay` 统计，显示「是（可回看节目/总节目）」，带 2 分钟缓存。

发布策略：默认每台一个源（当前 78 条），可在页面勾选同台的更多源；台名不做任何后缀修饰。

## 存储

`data/iptv.db`（SQLite，WAL）：

| 表 | 内容 |
| --- | --- |
| `settings(key, value, updated_at)` | 运行期设置，覆盖 `DEFAULTS` |
| `token(id=1, token, issued, source, updated_at)` | CDN authToken 缓存 |

- 首次启动自动建库建表，设置缺省时用 `config.DEFAULTS`，不会写死任何状态。
- 读取带 5 秒内存缓存，保存后立即失效；`data/` 已加入 `.gitignore`。
- `token_store` 复用 30 分钟内的 token，过期或取流失败时自动重签。

## 鉴权

playAuthToken 由客户端内置表离线生成（`app/sign.py`）：

```text
index = time % 109                     # 109 = 128 - 20 + 1
key   = TABLE[index:index+20] + "120"
token = sha256_hex(key) + "_" + time + "_120"
```

- `app/playauth.py` 用该 token 调官方 playauth，换回带 `authToken` 的播放地址。
- `userToken` 可留空：实测 playauth 不校验该字段（空串 / 随机 UUID / 旧值都返回 `A000000`），
  留空时请求体使用占位 UUID。真正决定能否出流的是账号/STBID/MAC 绑定与上面的签名。

## 在 Emby / Jellyfin 里用回看

**两家都不支持 M3U 的 catchup 回看**：Emby 开发者在官方社区明确回复「Currently you can't.
We'd have to add support for it.」（2026-01），Jellyfin 的需求单 `features.jellyfin.org/posts/3712`
也还开着。所以用 Live TV 点历史节目不会回看，需要走下面的点播库方案。

可直接播回看的客户端：Kodi（PVR IPTV Simple）、TVBox 类。清单里已带

```text
catchup="default" catchup-days="6"
catchup-source="{base}/replay/{chn}.m3u8?start=${(b)yyyyMMddHHmmss}&end=${(e)yyyyMMddHHmmss}"
```

不需要标签时用 `/playlist.m3u?catchup=none`（Kodi 若插件不认 `${(b)…}`，可把“查询格式字符串”
设为 `&start={Y}{m}{d}{H}{M}{S}`）。

### Emby / Jellyfin：导出成 .strm 点播库

`tools/export_catchup.py` 把已播节目写成 `.strm` + `.nfo`，内容就是 `/replay` 的 m3u8 地址。

```bash
# 剧集布局（默认）：一个频道 = 一部剧集，Season 01 下按时间排集
.venv/Scripts/python tools/export_catchup.py \
  --out D:/media/回看 --days 2 --base http://192.168.1.10:23456

# 电影布局：一个节目一条
.venv/Scripts/python tools/export_catchup.py --layout movie --out D:/media/回看电影 ...
```

| 参数 | 说明 |
| --- | --- |
| `--out` | 输出目录（给 Emby/Jellyfin 加库用） |
| `--base` | 中转服务对外地址，写进 `.strm` |
| `--days` | 导出最近几天，1–6（服务端回看窗口实测 7 天） |
| `--min` | 最短节目时长，默认 300 秒 |
| `--channels` | 只导指定 chnCode，逗号分隔 |
| `--layout` | `series`（默认）或 `movie` |

剧集布局的目录：

```text
回看/CCTV-1高清/tvshow.nfo
回看/CCTV-1高清/Season 01/CCTV-1高清 S01E0001 - 1213 0105 生活圈.strm
回看/CCTV-1高清/Season 01/CCTV-1高清 S01E0001 - 1213 0105 生活圈.nfo
```

- 集号按导出顺序（时间升序）递增，存在 `.export_index.json`，重复运行不会重排、不会重复；
- 每次运行只追加新节目，建议每天跑一次（Windows 任务计划 / cron）。

Emby 里加库：媒体库 → 内容类型「电视节目」→ 目录选 `--out`；Jellyfin 同理选「节目」。
元数据读取器把本地 `.nfo` 打开并优先，扫描后每个频道是一部剧，按日期时间排列。

> Live TV 本身仍按 M3U + XMLTV（`/epg.xml?days=7`）配置；
> Emby 的 Live TV 与 DVR（含"剧集录制"）需要 Premiere，且只能录未来的节目。

## 自检

```bash
.venv/Scripts/python verify.py
```

检查数据库读写、管理页与各对外路由，再抽样验证频道数、直播/回看 m3u8 与首个 TS 切片。

## 目录

```text
run.py                启动入口
verify.py             部署自检
requirements.txt      依赖（requests / flask）
app/config.py         默认配置 + 设置项元数据
app/settings.py       设置读写（归一化/校验/缓存）
app/store.py          SQLite 存储层
app/sign.py           离线签名 playAuthToken
app/playauth.py       官方 playauth 换 authToken
app/token_store.py    authToken 缓存与自动续签
app/iptv.py           频道、直播/回看 m3u8、EPG
app/web.py            Flask 路由（接口 + 管理）
app/templates/        概览 / 管理 / 登录页
tools/export_catchup.py 导出 .strm 回看点播库
```
