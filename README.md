# 陕西联通 IPTV 中转服务（直播 + 回看）

把官方 GITV（银河）直播/回看链路封装成标准 m3u / m3u8，供 Emby、Jellyfin、Kodi、tvheadend 等播放器通过**订阅地址**使用；
自带现代 Web 管理界面、订阅 token / 来源 IP 白名单与 SQLite 配置存储。

> 仅供学习交流，禁止商业用途。必须使用官方 IPTV 账号，鉴权全部走官方接口，不破解会员、不绕过授权。

## v1.0.3 变更与升级提醒

- 管理界面改为本地 Pico CSS 仪表盘：概览 / 频道 / 订阅 / 设置 / 账号，支持明暗主题与移动端。
- **所有对外播放与 EPG 接口改为订阅制**：必须先在 `/admin/subscriptions` 创建订阅，复制带 token 的地址。
- 旧的 `/playlist.m3u`、`/live/...`、`/replay/...`、`/epg...`、`/channels.json` **已全部下线并返回 404**；
  已在播放器里配置旧地址的，需要换成新订阅地址。
- 频道排序改为「排序规则」，手动排序号 / 上移下移 / 预排序已移除。
- 上游刷新改为增量刷新，带进度条，刷新期间禁止修改操作。
- EPG 天数语义改为「当前时间前后各 N 天」，窗口内**包含已经结束的节目**。
- Web 管理界面自身支持来源 CIDR 白名单（设置页「Web 访问控制」）。

## 快速开始

```bash
python -m venv .venv
.venv/Scripts/pip install -r requirements.txt     # Linux/macOS 用 .venv/bin/pip
.venv/Scripts/python run.py                       # 0.0.0.0:23456
```

打开：

- `http://<主机>:23456/`：概览（只显示状态，不暴露公开播放地址）
- `http://<主机>:23456/admin`：设置
- `http://<主机>:23456/admin/channels`：频道、源发布与排序
- `http://<主机>:23456/admin/subscriptions`：新建/复制对外订阅地址

首次使用：仓库里的账号与设备字段**默认留空**，启动后到 `/admin` 填写自己的
OTT 账号、STBID、机型、ROM、MAC 并保存；不填无法播放。真实值只存在本机 `data/iptv.db`。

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

## 编译为独立二进制

不装 Python 也能运行：`build.py` 用 PyInstaller 把解释器、依赖、模板与 `app/static/` 一起打进产物。

```bash
pip install -r requirements-build.txt      # 仅构建机需要
python build.py                            # 目录模式（默认）→ dist/iptv-relay/
python build.py --onefile                  # 单文件 → dist/iptv-relay(.exe)
```

- 目录模式启动快、适合容器与长期运行；单文件便于分发，启动时先解压到临时目录。
- 产物自包含 CPython 运行时，目标机只需同类系统的 glibc；Windows 产物为 `.exe`。
- 数据库默认落在**可执行文件同级**的 `data/iptv.db`（源码模式仍是 `server/data/iptv.db`），
  可用 `IPTV_DB` 覆盖：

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
bash pack.sh                  # → dist/iptv-relay-<tag>-src.tar.gz
bash pack.sh -o /tmp/release  # 指定输出目录
```

```powershell
# Windows PowerShell
.\pack.ps1                    # → dist\iptv-relay-<tag>-src.zip
.\pack.ps1 -Output D:\release # 指定输出目录
```

压缩包内是 `iptv-relay-<tag>-src/` 目录，包含 `app/`、`tools/`、`Dockerfile`、`Dockerfile.cn`、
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
- 容器健康检查走 `/healthz`，该路径不受 Web 来源白名单与登录影响。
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
  `Cache-Control: no-store` 与 CSP
- 忘了密码：停服后删除 `data/iptv.db` 里的 `auth` 表行（或整库重置），重启即回到 `admin/admin`

## Web 访问来源限制

在 `/admin` →「Web 访问控制 → Web 访问来源（CIDR）」配置：

- 每行一个 CIDR，或用逗号分隔；支持 IPv4 / IPv6
- 留空、`0.0.0.0`、`0.0.0.0/0`、`::/0` 表示允许所有来源
- 不在名单内的 Web 请求返回 **403**；限制作用于首页与管理页面
- `/healthz`、`/static/...`、`/logo/...` 与 `/sub/...` 订阅接口**不受 Web 白名单影响**，避免把播放器与健康检查一起挡住
- 保存时会校验 CIDR；若新名单不包含**当前访问 IP**，会拒绝保存，防止把自己锁在后台之外
- 反向代理部署时请正确传递客户端地址（应用已启用 ProxyFix）；否则白名单看到的是代理 IP

## 对外订阅

播放清单、直播/回看、单频道 EPG 与 XMLTV 都只能通过订阅地址访问，不再有全公开接口。

创建流程：`/admin/subscriptions/new` → 填名称、token、来源白名单、功能开关、勾选频道 → 保存 →
回到列表复制 M3U / EPG 地址填进播放器。

| 字段 | 说明 |
| --- | --- |
| 名称 | 仅后台识别，可随意命名 |
| Token | 4–64 位 `字母 / 数字 / _ / -`；留空自动生成 16 位十六进制；可随时改或点「随机生成」 |
| 来源 IP 白名单 | CIDR，空 / `0.0.0.0/0` / `::/0` 允许所有；名单外返回 403 |
| 启用 M3U 清单 / 直播 / 回看 | 关闭后 `/sub/{TOKEN}/playlist.m3u`、`live/...`、`replay/...` 均 404 |
| 启用 EPG XML | 关闭后 `/sub/{TOKEN}/epg.xml` 与 `/epg/<chn>` 均 404 |
| EPG 前后天数 | `N=1–7`，取当前时间前后各 N 天，含今天；详情见下方 EPG 一节 |
| 订阅启用 | 关闭后整个订阅的所有地址立即失效 |
| 频道范围 | 勾选要对外提供的**频道（台）**；不按源勾选 |

频道与源的边界：

- 订阅里只选择「台」；具体该台发布哪些源，统一在 `/admin/channels` 设置
- 订阅输出所选台下**当前已勾选发布的所有源**
- 频道范围可全选 / 取消全选 / 反选；新订阅默认全选当前发布清单里的台
- 修改 token 或停用订阅后，旧地址立即失效

### 地址

设 `BASE=http://<主机>:23456`，`TOKEN` 为订阅 token：

| 路径 | 说明 |
| --- | --- |
| `GET {BASE}/sub/{TOKEN}/playlist.m3u` | M3U 清单；默认带 catchup 标签，`?catchup=none` 可去掉 |
| `GET {BASE}/sub/{TOKEN}/live/{chn}.m3u8` | 直播 HLS |
| `GET {BASE}/sub/{TOKEN}/replay/{chn}.m3u8?start=<时间>&end=<时间>` | 回看 HLS，时间支持 Unix 秒 / 毫秒 / `yyyyMMddHHmmss` / ISO |
| `GET {BASE}/sub/{TOKEN}/epg/{chn}?date=yyyyMMdd` | 单频道日节目单 JSON |
| `GET {BASE}/sub/{TOKEN}/epg.xml` | XMLTV；天数取订阅配置 |

- 清单内的直播、回看与 EPG 地址都会自动带上同一 token
- 订阅列表可一键复制 M3U / EPG 地址；token 请当作密码保管，泄漏后更换 token 即可作废旧地址
- 播放器所在服务器的出口 IP 必须落在该订阅的 CIDR 白名单内（例如 Emby 容器 / NAS 的 IP）
- 旧接口 `/playlist.m3u`、`/live/...`、`/replay/...`、`/epg...`、`/channels.json` 已删除，访问返回 404

## 后台单源预览

`/admin/channels` 每个源后面有 **▶** 按钮，新标签打开：

```text
GET /admin/stream/<chn>.m3u8
```

- 受后台登录与 Web 来源白名单保护，不占用订阅 token
- 未勾选发布的源也能预览，方便调试
- 浏览器是否直接播放取决于其对 HLS 的支持（Safari/native、插件或下载后交给播放器）；Chrome/Edge 可能直接下载 m3u8

## 管理界面

导航顺序：**概览 → 频道 → 订阅 → 设置 → 账号**。

- **概览**：频道数、订阅数、authToken 状态、运行时长；不展示任何公开播放 URL
- **设置**（`/admin`）：账号/设备、CDN/域名、探针频道、备用 authToken、默认源优先级、Web 访问来源
  - 「刷新 authToken」：走官方 playauth 换新 token
  - 「测试直播」：用探针频道取 m3u8 + 首个 TS，验证整条链路
  - 「恢复默认」：回写 `app/config.py` 的 `DEFAULTS`
- **订阅**（`/admin/subscriptions`）：新建/编辑/删除、切换启用、复制 M3U/EPG 地址
- **账号**（`/admin/account`）：修改单用户账号/密码，保存后其他设备登录失效
- **登录**（`/admin/login`）、**退出**（`/admin/logout`）
- `/admin/tasks` 返回后台任务 JSON，频道页用它轮询刷新进度

设置项的默认值与说明集中在 `app/config.py`（`DEFAULTS` / `FIELDS` / `GROUPS`）。

## 频道管理（`/admin/channels`）

页面按台分组展示源，支持名称规则、排序规则、发布勾选与增量刷新。

### 名称替换规则

按顺序执行的正则替换，默认一条 `\s*(高清|超清|标清)\s*$ → 空`，保存即作用于所有台名；
每个源还可以单独填「显示名」，优先于规则。

### 排序规则

排序规则始终生效，不再有手动排序号、上移/下移或预排序。

- 每行一条正则表达式，从上到下即优先级
- 按**上游原始台名**匹配，命中第一条即归入该组；自定义显示名不会影响分组
- 同一条规则内按自然语言排序（数字按数值）：如 `CCTV-2` 排在 `CCTV-10` 前
- 未命中任何规则的频道排在所有规则之后，同样按自然语言排序
- 保存时校验正则；非法表达式会拒绝保存并保留旧规则
- 保存后立即重排内存快照，不访问上游、不触发刷新

默认规则：

```text
CCTV
卫视
CGTN
```

### 发布

- 每个台一组复选框，**可以同时勾选多个源**；勾中的源都会进入订阅清单
- 全不勾即该台不发布，该台从所有订阅清单消失，对应播放地址返回 404
- 首次运行或升级时每台默认只发布一个源（按 `source_priority` 关键字 + 码率/优先级挑选），
  之后完全以页面勾选状态为准，不再自动改动
- 同台多源共用台名，用 `tvg-id`（源编号）区分，不额外加清晰度后缀
- 台标显示为灰底容器内自动等比缩放，不裁切、不放大出框

### 增量刷新上游

`刷新上游` 与后台 15 分钟调度使用同一套增量逻辑：

1. 拉取上游频道列表，逐条与当前源清单比对
2. 保留本地自定义名称、发布勾选、主源标记等设置
3. 新增源默认**不发布**；如果是全新出现的台，则默认发布其最佳源
4. 上游已消失的源删除其本地设置
5. 进程重启、内存快照为空时，用已持久化偏好作为旧清单，避免把已有源误判为新增而重置发布选择

刷新期间：

- 频道页顶部显示进度条、百分比与当前阶段
- 页面禁用保存、名称规则、排序规则与刷新按钮
- 服务端也会拒绝这些操作，防止绕过页面提交
- 完成后页面自动刷新

### 回看列

上游 `forbidReplay` 恒为 `1`，与实际能否回看无关；页面按当日节目级 `canReplay` 统计，
显示「是（可回看节目/总节目）」，带 2 分钟缓存。

## EPG

- 订阅的 `EPG 前后天数 = N` 表示**当前时间前后各 N 天**（含今天，共 `2N+1` 个自然日），范围 1–7
- 只输出落在时间窗口内的节目；跨窗口边界的节目会裁剪 `start / stop`
- 窗口内**已经结束的节目会保留**；窗口外的过去/未来节目剔除
- 例：`N=2` 返回当前时间前后 2 天，而不是旧版的「过去 1 天 + 今天」
- 后台调度按启用订阅中的最大 N 预取 `-N…+N` 天节目单（上限 7 天，每 5 分钟最多补 120 个请求）
- 首次冷缓存或刚改大 N 时，可能需要等待预取逐步完成；N 越大生成越慢

XMLTV 内频道顺序与订阅所选频道、频道页发布顺序一致。

## 存储

`data/iptv.db`（SQLite，WAL）：

| 表 | 内容 |
| --- | --- |
| `settings` | 运行期设置，覆盖 `DEFAULTS` |
| `token` | CDN authToken 缓存 |
| `auth` | 管理账号、密码哈希、会话版本 |
| `channels` | 每个源的自定义名称、发布开关、旧排序/主源字段（排序已不参与排序） |
| `name_rules` | 名称替换规则 |
| `epg_cache` | 按频道 + 日期的节目单缓存 |
| `logos` | 台标 URL、本地文件与 ETag 缓存 |
| `subscriptions` | 订阅：token、CIDR、功能开关、EPG 天数、频道范围、启用状态 |

- 首次启动自动建库建表，设置缺省时用 `config.DEFAULTS`，不会写死任何状态。
- 读取带 5 秒内存缓存，保存后立即失效；`data/` 已加入 `.gitignore`。
- `token_store` 复用 30 分钟内的 token，过期或取流失败时自动重签。

## 链路

```text
EPG(chnInfos) → 离线签 playAuthToken → 官方 playauth 换 CDN authToken
              → CDN m3u8（重写 TS 为绝对地址）→ TS 切片
```

- **频道/台标**：`http://epg-cucc.live.gitv.tv/chnInfos/SN_CUCC/0.json`（按台分组，缓存 5 分钟）
- **直播**：`cucc-livod-new.tx-cdn.gitv.tv/gitv_live/{chn}/{chn}.m3u8`
- **回看**：`cucc-tvod.tx-cdn.gitv.tv/gitv_live/{chn}/history.m3u8?start=<秒>&end=<秒>`
- **EPG**：`http://epg-cucc.live.gitv.tv/chnDayEpg/SN_CUCC/{Base64(chn)}/{yyyyMMdd}.json`
- 直播与回看共用同一枚 `authToken`（`64hex_64hex_<签发秒>_64hex`，跨频道通用）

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

可直接播回看的客户端：Kodi（PVR IPTV Simple）、TVBox 类。订阅清单里已带：

```text
catchup="default" catchup-days="6"
catchup-source="{BASE}/sub/{TOKEN}/replay/{chn}.m3u8?start=${(b)yyyyMMddHHmmss}&end=${(e)yyyyMMddHHmmss}"
```

不需要标签时用 `{BASE}/sub/{TOKEN}/playlist.m3u?catchup=none`（Kodi 若插件不认 `${(b)…}`，可把“查询格式字符串”
设为 `&start={Y}{m}{d}{H}{M}{S}`）。

### Emby / Jellyfin：导出成 .strm 点播库

`tools/export_catchup.py` 把已播节目写成 `.strm` + `.nfo`，内容是指向订阅回看地址的 m3u8。

**必须把 `--base` 设成带 token 的订阅基址**，否则会得到 404：

```bash
# 剧集布局（默认）：一个频道 = 一部剧集，Season 01 下按时间排集
.venv/Scripts/python tools/export_catchup.py \
  --out D:/media/回看 --days 2 \
  --base http://192.168.1.10:23456/sub/<TOKEN>

# 电影布局：一个节目一条
.venv/Scripts/python tools/export_catchup.py --layout movie --out D:/media/回看电影 \
  --base http://192.168.1.10:23456/sub/<TOKEN>
```

| 参数 | 说明 |
| --- | --- |
| `--out` | 输出目录（给 Emby/Jellyfin 加库用） |
| `--base` | 订阅基址，形如 `http://<主机>:23456/sub/<TOKEN>`；写入 `.strm` |
| `--days` | 导出最近几天，1–6（服务端回看窗口实测 7 天） |
| `--min` | 最短节目时长，默认 300 秒 |
| `--channels` | 只导指定 chnCode，逗号分隔 |
| `--layout` | `series`（默认）或 `movie` |

- Emby/Jellyfin 所在机器的出口 IP 必须在该订阅 CIDR 内
- token 会写进 `.strm` 文件，注意媒体库目录的访问权限，别把 token 公开
- 剧集布局按导出顺序递增集号，存在 `.export_index.json`，重复运行不会重排、不会重复
- 每次运行只追加新节目，建议每天跑一次（Windows 任务计划 / cron）

Emby 里加库：媒体库 → 内容类型「电视节目」→ 目录选 `--out`；Jellyfin 同理选「节目」。
元数据读取器把本地 `.nfo` 打开并优先，扫描后每个频道是一部剧，按日期时间排列。

> Live TV 本身仍按订阅 M3U + XMLTV 配置；Emby 的 Live TV 与 DVR（含"剧集录制"）需要 Premiere，
> 且只能录未来的节目。

## 自检

```bash
.venv/Scripts/python verify.py
```

检查数据库读写、管理页、订阅页与各订阅路由，再抽样验证频道数、直播/回看 m3u8 与首个 TS 切片。
旧公开地址应返回 404。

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

## 目录

```text
run.py                 启动入口
verify.py              部署自检
requirements.txt       依赖（requests / flask）
app/config.py          默认配置 + 设置项元数据
app/settings.py        设置读写（归一化/校验/缓存）
app/store.py           SQLite 存储层（设置、频道、订阅、EPG、台标）
app/sign.py            离线签名 playAuthToken
app/playauth.py        官方 playauth 换 authToken
app/token_store.py     authToken 缓存与自动续签
app/iptv.py            频道、直播/回看 m3u8、EPG
app/channels.py        名称/排序规则、发布清单、增量刷新
app/jobs.py            后台任务与进度
app/scheduler.py       后台调度（刷新、EPG 预取、台标）
app/web.py             Flask 路由（订阅接口 + 管理界面）
app/templates/         概览 / 设置 / 频道 / 订阅 / 登录页
app/static/            本地 Pico CSS 与仪表盘主题
tools/export_catchup.py 导出 .strm 回看点播库（使用订阅基址）
```
