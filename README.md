<div align="center">
  <h1>SkyLine Admin Console</h1>
  <p><strong>面向 XYSky 兼容服务端的独立运营后台与官方 API 桥接层</strong></p>
  <p>
    <a href="https://github.com/yhzone/SkyLine_Admin_Console/releases/tag/admin-console-v2.18.0Preview"><img src="https://img.shields.io/badge/Release-2.18.0Preview-276dba?style=flat-square" alt="Release 2.18.0Preview"></a>
    <a href="https://github.com/Thexiaoyuqaq/that-sky-xysky-public/releases/tag/v1.1.5-rc15"><img src="https://img.shields.io/badge/XYSky-v1.1.5--rc15-16816c?style=flat-square" alt="XYSky v1.1.5-rc15"></a>
    <a href="#xysky-rc15-适配"><img src="https://img.shields.io/badge/Client-0.35.6.0.1.6-8061a5?style=flat-square" alt="Client 0.35.6.0.1.6"></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-AGPL--3.0-58636b?style=flat-square" alt="License AGPL-3.0"></a>
  </p>
  <p>
    <a href="#主要功能">功能概览</a> ·
    <a href="#快速开始">快速开始</a> ·
    <a href="#xysky-rc15-适配">rc15 适配</a> ·
    <a href="#插件">插件</a> ·
    <a href="#安全模型">安全模型</a> ·
    <a href="https://github.com/yhzone/SkyLine_Admin_Console/releases">更新日志</a>
  </p>
</div>

---

| 当前版本 | 适配服务端 | 同步客户端 | 运行环境 |
| :--- | :--- | :--- | :--- |
| [`2.18.0Preview`](https://github.com/yhzone/SkyLine_Admin_Console/releases/tag/admin-console-v2.18.0Preview) | XYSky `v1.1.5-rc15` | `0.35.6.0.1.6` | Python 3.12 · Node.js 22 |

管理后台不直接暴露 XYSky 账号服务，也不直接写入 XYSky 主数据库。浏览器只访问 Flask 管理后台；后台通过本机 `admin-bridge` 插件调用官方 Repository、`staticData`、`dailyQuest`、`eventEngine` 与 WebSocket API。敏感写入会记录审计。

> **预览版本**：`2.18.0Preview` 已发布为 GitHub Prerelease，不会显示在正式版的 Latest 入口。版本变更与升级注意事项请查看 [2.18.0Preview Release](https://github.com/yhzone/SkyLine_Admin_Console/releases/tag/admin-console-v2.18.0Preview)。历史记录保留在 [CHANGELOG.md](CHANGELOG.md)。

## 目录

- [项目定位](#项目定位) · [免责声明](#免责声明) · [主要功能](#主要功能)
- [XYSky rc15 适配](#xysky-rc15-适配) · [插件与自动化](#插件与自动化) · [后台页面](#后台页面)
- [环境条件](#环境条件) · [快速开始](#快速开始) · [运行时数据目录](#运行时数据目录)
- [桥接层](#桥接层) · [插件](#插件) · [MOTD 代理](#motd-代理)
- [安全模型](#安全模型) · [运维](#运维) · [故障排查](#故障排查) · [文档](#文档)

---

## 项目定位

SkyLine Admin Console 为自建 XYSky 服务提供玩家运营、内容审核、活动管理、服务器监控和官方 API 操作入口。项目独立于 thatgamecompany，适用于拥有合法授权的私服或测试环境。

- 上游项目：https://github.com/Thexiaoyuqaq/that-sky-xysky-public
- 当前版本：`2.18.0Preview`
- 适配版本：XYSky `v1.1.5-rc15`
- 同步客户端：`0.35.6.0.1.6`
- 技术栈：Python 3.12、Flask 3、Gunicorn、SQLite、Node.js 22
- 桥接插件：`admin-bridge` v2.4.0
- XYSky 插件 API：1.1.x
- 许可证：AGPL-3.0

## 免责声明

本项目是独立的私服运营工具，与 thatgamecompany 无关联、未获其背书或赞助。Sky: Children of the Light 是 thatgamecompany 的商标。

请仅在拥有合法授权的环境中部署和使用。运营者需自行确保服务部署、数据处理、内容审核和玩家管理符合所在地法律法规及游戏服务条款。

本项目使用 AGPL-3.0。将修改后的版本作为网络服务运行时，需要向该服务的用户提供对应源代码。

## 主要功能

| 玩家运营 | 任务与活动 | 社交与审核 | 服务运维 |
| :--- | :--- | :--- | :--- |
| 玩家资料、在线时长、货币与物品 | 每日任务、季节排期、活动预览 | 聊天归档、举报处理、海象预警 | QWD 节点、影院管理、监控与公告 |

### 玩家与资源

- 玩家搜索、玩家资料、在线状态、在线时长、好友关系
- 在线时长统计：今日、近 7 天、近 30 天、累计在线时长
- 在线时长趋势图、在线人数趋势图、时段分布图与人均在线时长
- 货币、物品、Buff、消耗品、光翼、收集品与进度编辑
- 外观、身高体型、存档写入（走官方 Repository）
- 染料发放：按颜色字段发放染料、全服清零，支持 WebSocket 实时到账
- 账号绑定管理：按 UUID / 外部账号查询 Steam 与华为绑定，解绑、改绑 UUID 或补绑

### 任务与活动

- 每日任务阵容与完成率看板，一键重新生成
- 任务进度查询，按玩家重置或清理
- 季节排期：结构化编辑 `season.yaml`，保存后热重载并校验，失败回滚
- 活动日程与预览，按北京时间查看生效、即将开始与已结束活动
- 季节返场投票：玩家按游戏 ID 每日一票，后台按日统计并可一键排到次日 24 小时
- 静态数据白名单读写，写入前校验 revision 指纹

### 社交与审核

- 内容审核：社交动态隐藏与恢复，支持批量
- 举报处理：工单式队列、聊天上下文、近 7 天异常行为摘要、登录限制、处理结果站内信通知举报人
- 聊天归档：关键词搜索，保留 30 天
- 消息审核：违禁词命中队列，领取、处理、封禁
- 行为审核：玩家近 7 天可观测异常行为，自动分级进入队列
- 违规 / 处罚：处罚统计、封禁名单、警告与解除
- 禁言管理：单人禁言/解禁、全服禁言开关与聊天归档查询
- 海象预警：辱骂统计、逐条提醒邮件、阈值禁言、递增处罚、断句检测与预警记录
- 聊天归档独立权限：`chat_archive` 可单独分配给子账号
- 子账号隐私脱敏：违规用户在举报、消息审核、行为审核和封禁申请中按角色隐藏 UUID 与敏感文本

### 消息与运维

- 单人消息、全服邮件、消息投递状态、MOTD
- WebSocket 单人通知与全服广播
- 在线聊天公告：以「【管理员】」前缀逐人在线投递，支持预览确认与发送记录
- 服务监控、趋势报表、节点管理
- 跨服务器状态：总览、节点管理、服务监控按 UDP 服务器聚合节点、房间与玩家
- QWD 分配策略：默认自动、仅主服务器 UDP 房间、仅子服务器 UDP 房间
- QWD 单服务器切换：将其他服务器在线玩家迁移至目标服务器房间
- 异常历史：只读查看账号服务退出记录、致命日志与重启就绪时间
- 影院管理：主厅大屏片单与播放列表、上传转码/链接片源、官方影片中文名、恢复官方片库
- 新玩家初始化：AP25 彩染季自动补齐与存量玩家批量补齐
- 插件状态与官方操作面板
- 子账号管理：按模块分配权限，服务端逐请求强制校验

## XYSky rc15 适配

SkyLine Admin Console `2.18.0Preview` 适配 XYSky `v1.1.5-rc15`，同步客户端 `0.35.6.0.1.6`。

本版本重点处理以下兼容内容：

- XYSky rc15 官方发布说明：同步客户端 `0.35.6.0.1.6`
- rc15 调整 UDP 配置，QWD allocator 支持 API Token
- XYSky `config/module.yml` 的 `udp.apiToken` 与 QWD HTTP API Token 配置相匹配
- QWD `/allocate` 请求使用 `Authorization: Bearer <token>`
- 好友关注相关官方接口交由 rc15 原生处理，包括 `check_follow`、`get_all_followed_creators`、`get_followed_creators_count`、`get_friend_statue` 与 `set_follow_name`
- rc15 仍未提供客户端 `set_friend_soft_delete` 原生处理器，因此 `friend-soft-delete` 1.3.0 继续作为兼容插件存在
- 好友软删除兼容插件校验会话后，调用官方 `friendshipRepository` 双向软删除或恢复好友，不绕过 Repository 直接写数据库
- 染料锻造由 rc13 之后的 XYSky 原生机制处理，后台保留只读说明入口，避免重复扣除或重复发放

## 插件与自动化

- 表情满级（`new-player-emotes` 2.0.0）：按官方 `staticData` 表情目录补齐基础表情与全部等级解锁；存量玩家一次全量，新号上线自动补齐
- 禁言拦截（`chat-mute` 1.1.0）：单人禁言与全服禁言，取消发言并只向本人回发提示
- 新玩家初始化（`new-player-cairan` 2.1.0）：AP25 彩染季自动补齐与存量补齐；默认停用，需配置上线时间与模式
- 在线聊天公告（`online-notice` 1.0.0）：本机控制面逐人在线投递管理员公告
- 好友软删除（`friend-soft-delete` 1.3.0）：兼容 XYSky rc15 未实现的 `set_friend_soft_delete`，通过官方 `friendshipRepository` 双向软删除/恢复好友
- 赛季结束提示（`deploy/motd-proxy`）：代理层过滤上游重复下发的赛季结算列表，避免每次进入遇境重复弹窗

### 行为审核

`plugins/behavior-watch.js` 记录玩家近 7 天可观测信号，通过后台状态 API 写入独立库 `behavior_watch.db`：

```text
聊天刷屏 / 重复内容      onPlayerChat
连接抖动                 onPlayerConnect（仅记录，不进队列）
人工标记                 后台「行为审核 → 人工标记」
```

`observeRoutes` 默认为空：插件不接管 `/account/set_friends`、`/account/set_friend_statues`、`/account/send_message` 等官方路由，避免遮蔽内置接口；这些信号可由官方审计与举报/人工标记补充。

风险分累计后分级：≥50 P0、≥25 P1、≥12 P2，进入待审核队列；被举报每次额外计 12 分。

> 服务端看不到移动、飞行、加速等客户端行为，行为库记录的是协议层可观测信号与人工标记，不等同于作弊结论。

## 界面

- 基于 Apple HIG 的设计系统：系统字体栈、语义色令牌、8pt 栅格，深浅色随系统切换
- 毛玻璃侧边栏与顶栏、胶囊分段标签、粘性表头与斑马纹表格、行式审核队列
- 桌面、平板与手机统一：移动端抽屉导航、44px 触控目标、宽表横向滚动
- 侧栏图标、面包屑与页面标题各自只出现一次，顶栏显示「总览 › 所属分组」

## 后台页面

```text
总览            实时状态、在线人数、趋势、服务器状态
玩家中心        玩家搜索、资料、身高体型、在线状态、在线时长、货币、染料发放、账号绑定、物品、Buff
任务与活动      每日任务、任务进度、季节排期、活动日程、活动预览、静态数据
社交与审核      内容审核、举报处理、聊天归档、消息审核、行为审核、违规/处罚、好友关系、海象预警
禁言管理        单人禁言/解禁、全服禁言、聊天归档查询
消息中心        单人消息、全服邮件、消息状态、MOTD
实时通知        单人 WebSocket、全服广播、在线聊天公告
视频            影院管理
官方插件        插件状态与官方操作
新玩家初始化    AP25 彩染季自动补齐与存量补齐
服务监控        systemd 服务、资源占用、日志
异常历史        退出记录、致命日志与重启就绪
节点管理        QWD 节点与玩家、跨服务器节点、QWD 分配策略
趋势报表        玩家与货币趋势
```

## 桥接层

请求格式：

```http
POST http://127.0.0.1:18080/plugin/admin-bridge/<action>
Content-Type: application/json
X-Admin-Bridge-Secret: <shared secret>
X-Admin-Actor: <operator>
```

```bash
curl -sS \
  -H "X-Admin-Bridge-Secret: $ADMIN_BRIDGE_SECRET" \
  -X POST \
  http://127.0.0.1:18080/plugin/admin-bridge/health
```

动作清单见 [docs/api.md](docs/api.md)，安装与扩展方式见 [docs/bridge.md](docs/bridge.md)。

写入动作会记录审计；批量操作单次最多 50 个玩家；静态文件写入需携带 revision 指纹。

## 仓库结构

```text
app.py                  Flask 管理后台
official_client.py      桥接客户端
cinema_job.py           影院视频转码任务（后台调用）
season_editor.py        季节排期编辑器
trend_sampler.py        趋势采样
incidents_source.py     异常历史数据源
*_console.py            扩展页面模块（新玩家初始化 / 在线公告 / 异常历史 / 染料说明）
plugins/                账号服务插件
templates/              页面模板
static/                 样式与脚本
config/                 配置示例
data/                   运行时数据模板（仅示例）
deploy/                 systemd、Nginx 与 MOTD 代理
docker/                 Docker 部署文件
docs/                   文档
scripts/                初始化与维护脚本
tools/                  离线工具
```

## 环境条件

```text
Python 3.12
Flask 3.1、Gunicorn 27
SQLite 3
Node.js 22（账号服务插件运行时）
XYSky v1.1.5-rc15
XYSky 插件 API 1.1.x
客户端 0.35.6.0.1.6
```

## 快速开始

本地开发：

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
python3 scripts/bootstrap_settings.py --output settings.json
.venv/bin/flask --app app run --debug
```

生产部署（详细步骤见 [docs/deployment-zh.md](docs/deployment-zh.md)）：

```bash
sudo scripts/init_data_dir.py --root /opt/xysky/data --admin-state /opt/xysky-admin
sudo install -m 640 plugins/admin-bridge.js /opt/xysky/plugins/admin-bridge.js
sudo install -m 644 deploy/*.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now sky-xysky xysky-admin
```

> 安装依赖请用 `venv/bin/python -m pip`，不要直接调用 `venv/bin/pip`（shebang 可能指向旧路径）。

Docker 部署见 [docs/docker-zh.md](docs/docker-zh.md)。

## 运行时数据目录

管理后台与插件读写 `/opt/xysky/data`，仓库只提供模板：

```bash
sudo scripts/init_data_dir.py --root /opt/xysky/data --admin-state /opt/xysky-admin
```

脚本只创建缺失文件，首次生成桥接密钥，支持 `--dry-run`。文件清单、禁止提交项与插件对应关系见 [docs/data-zh.md](docs/data-zh.md)。

## 插件

所有插件位于 [plugins/](plugins/)，安装脚本会备份后复制到 `/opt/xysky/plugins` 并重启账号服务：

```bash
sudo ./plugins/install.sh
```

| 插件 | 版本 | 作用 |
| --- | --- | --- |
| `admin-bridge.js` | 2.4.0 | 官方 API 桥接层；聊天归档与审核命中，行为库读写，禁言、染料、账号绑定、影院、赛季 ID 等官方动作 |
| `account-link.js` | 1.1.0 | 游戏内华为 + Steam 账号绑定（官方未实现的 `/account/link_external`；Steam 校验客户端 JWT 结构与 player_id 一致性） |
| `behavior-watch.js` | 1.1.0 | 玩家行为监测，通过后台状态 API 写入 `behavior_watch.db`，不接管 `/account/*` 路由 |
| `chat-mute.js` | 1.1.0 | 单人禁言与全服禁言拦截，只向本人回发提示 |
| `chat-commands.js` | 1.8.6 | `/指令` 聊天命令集 |
| `chat-filter.js` | 1.0.0 | 聊天过滤 |
| `spam-scorer.js` | 1.0.0 | 垃圾消息评分 |
| `spam-blocker.js` | 1.0.0 | 垃圾消息拦截 |
| `connection-logger.js` | 1.0.0 | 连接日志 |
| `new-player-emotes.js` | 2.0.0 | 表情满级：基础表情与全部等级解锁，存量全量、新号自动 |
| `new-player-cairan.js` | 2.1.0 | AP25 彩染季新玩家初始化（默认停用，需配置上线时间与模式） |
| `online-notice.js` | 1.0.0 | 在线聊天公告本机控制面，逐人在线投递、离线不补发 |
| `friend-soft-delete.js` | 1.3.0 | 兼容 XYSky rc15 未实现的 `set_friend_soft_delete`，通过官方 `friendshipRepository` 双向软删除/恢复 |
| `collectible-level-12.js` | 1.0.0 | 一次性维护：收集品等级修正 |
| `wax-yield.js` | 4.0.0 | 烛火倍率结算 |
| `motd-manager.js` | 1.0.0 | MOTD 文件管理 |

用途、依赖与安全边界见 [plugins/README.md](plugins/README.md)。

## MOTD 代理

`deploy/motd-proxy/proxy.js` 是账号服务前的 HTTP/WebSocket 透传代理，用于在不能改上游服务端时修正个别响应。当前内置一条规则：`POST /account/season_finalize` 的响应把 `result` 列表清空，其余字段原样透传，用于消除重复的赛季结束提示。

```bash
UPSTREAM_PORT=18080 LISTEN_PORT=80 LEGACY_LISTEN_PORT=25565 \
  node deploy/motd-proxy/proxy.js
```

- 只监听本机入口，交由 Nginx 转发；不要把它当作公网网关使用。
- 如需去掉过滤，恢复为直通转发即可；代理本身不写数据库、不改客户端。
- 修改后重启代理进程即可生效，账号服务无需重启。

## 安全模型

- 管理后台仅通过本机回环 `127.0.0.1:18080` 调用桥接，不暴露公网
- 浏览器侧只有 HTTPS 入口、登录会话、CSRF 与 CSP
- 数据库只读连接用于查询，业务写入优先走官方 API
- 仓库不包含玩家数据、数据库、日志、TLS 私钥与生产凭据
- 桥接密钥文件权限 640，属主 root、属组账号服务运行组
- QWD 房间分配接口使用独立 Bearer API Token
- 生产配置中的 API Token、桥接密钥和管理员密码不得提交到仓库

## 运维

```bash
systemctl status sky-xysky xysky-admin xysky-qwd
journalctl -u sky-xysky -n 100 --no-pager
journalctl -u xysky-admin -n 100 --no-pager
journalctl -u xysky-qwd -n 100 --no-pager
```

- 数据库维护：`scripts/db_maintenance.py`
- 备份与恢复：`deploy/xysky-db-backup.service`
- 升级：替换插件与后台文件 → `systemctl restart sky-xysky xysky-admin` → `health` 校验
- XYSky 升级：先备份二进制、配置、插件、数据库与 QWD 配置，再替换官方发行包，校验迁移日志、插件加载和 QWD 分配
- 回滚：恢复上一版插件与后台文件后重启；季节配置有备份文件可回退

## 故障排查

| 现象 | 检查 |
| --- | --- |
| 后台 503 / 官方接口不可用 | 账号服务是否运行、`admin_bridge.json` 是否存在、桥接密钥是否一致 |
| 插件动作报「文件不在白名单」 | `admin-bridge.js` 的静态文件白名单 |
| 页面样式未更新 | 模板中的 `style.css` 版本号是否随发布更新 |
| 重复赛季提示 | `deploy/motd-proxy` 是否运行、过滤规则是否生效 |
| QWD 分配返回 401 | XYSky `module.yml` 的 `udp.apiToken` 是否与 QWD `http.api_token` 完全一致 |
| 升级后房间分配超时 | 检查 QWD API Token、`udp.uri` 是否为 QWD `/allocate` 地址，以及 QWD WebSocket 节点是否健康 |
| 好友软删除/恢复失败 | rc15 没有原生 `set_friend_soft_delete`，确认 `friend-soft-delete.js` 1.3.0 已加载 |

## 文档

- [部署](docs/deployment-zh.md) · [Docker](docs/docker-zh.md) · [数据目录](docs/data-zh.md)
- [架构](docs/architecture.md) · [桥接层](docs/bridge.md) · [API 动作](docs/api.md)
- [新手指引与礼包](docs/new-player-bundle-zh.md) · [子账号](docs/admin-accounts-zh.md)
- [华为登录](docs/huawei-login-zh.md) · [安卓客户端](docs/android-client-zh.md)
- [更新日志](CHANGELOG.md)

## 许可证

AGPL-3.0，详见 [LICENSE](LICENSE)。
