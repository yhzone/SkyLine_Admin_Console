# Changelog

All notable changes to Skyline Admin Console are documented here. The format follows Keep a Changelog and the project uses Semantic Versioning.

## [2.18.0Preview] - 2026-12-20

### Added

- 玩家中心新增在线时长统计：今日、近 7 天、近 30 天、累计在线时长、人均在线时长、玩家明细、近 14 天在线时长趋势、在线人数趋势和近 7 天时段分布。
- 节点管理新增 QWD 分配策略：默认自动分配、仅主服务器 UDP 房间、仅子服务器 UDP 房间；切换到单一服务器时迁移其他服务器在线玩家到目标房间。
- QWD 分配策略支持主/子服务器房间与玩家数量摘要、策略状态持久化、迁移重试和节点管理页面反馈。

### Changed

- README、插件文档与发布说明更新为 XYSky `v1.1.5-rc15`，同步客户端 `0.35.6.0.1.6`。
- `friend-soft-delete.js` 升级到 1.3.0：确认 rc15 仍未实现 `set_friend_soft_delete` 原生端点，保留兼容处理器并通过官方 `friendshipRepository` 双向软删除/恢复好友。
- XYSky rc15 QWD API Token 适配：XYSky `udp.apiToken` 与 QWD `http.api_token` 使用同一 Bearer Token；无 token 的 allocator 请求被拒绝。
- XYSky rc15 新增的好友关注接口交由原生账号服务处理，不由管理插件接管。

### Fixed

- 修复在线时长统计首次历史回填、重连和服务重启边界导致的异常长会话；回填覆盖历史连接日志并避免重叠连接重复计时。
- 修复在线时长页面玩家明细标题对齐与图表渲染；图表改为 SVG 折线图并补充在线人数趋势。
- 修复节点管理 QWD 分配摘要在窄屏下超出边框的问题。
- 修复 rc15 升级后 QWD Token 配置实际读取路径不一致的问题，统一写入 QWD 生效配置和 XYSky `module.yml`。

### Compatibility

- 官方 rc15 发布说明：同步 XYSKY `0.35.6.0.1.6`；调整 UDP 配置并新增 QWD API Token。
- 生产升级前应备份 XYSky 二进制、签名文件、配置、插件、数据库、QWD 配置和 systemd 单元。

## [2.16.0] - 2026-12-18

### Added

- 海象预警系统（仅主管理员）：社交与审核新增海象预警；可配置统计窗口、辱骂阈值、首次禁言与递增禁言时长、递增累计周期及提醒/处罚邮件模板；每次识别到新辱骂消息发送提醒邮件，达到阈值自动发送处罚通知并按递增时长禁言；支持查看统计、辱骂排行、触发记录、禁言中用户并一键解除禁言。
- 海象断句检测：同一玩家同频道短时间内连续发送的消息拼接后匹配现有词库（如「傻」+「逼」合计一次违规），仅在海象预警内生效，不写入消息审核。
- 聊天归档独立权限：`chat_archive` 可单独分配给子账号；未授权子账号隐藏聊天归档入口与举报页聊天上下文，无法访问归档页或相关接口。
- 子账号身份脱敏：举报处理、消息审核、行为审核、封禁申请中的玩家名称/ID、发送者/接收者与消息内 UUID 统一显示为「违规用户」/「已隐藏」；主管理员保持真实信息；按角色动态生效，后续新增子账号自动适用。

### Changed

- 界面视觉刷新：新增 `skyline.css` / `skyline-dusk.svg`，调整总览、节点、监控、登录页与移动端导航样式及交互。
- 社交审核标签按权限动态显示；禁言页聊天归档查询需独立权限；补充染料发放页模板与赛季投票页备案页脚。
- README 增加 XYSky v1.1.5-rc12 适配说明。

### Fixed

- 修复举报处理、消息审核、行为审核等页面对子账号暴露其他玩家 UUID 的问题。
- 修复海象预警警告邮件请求号格式导致的消息 ID 异常、单封邮件未正常显示；统一为 UUID 请求号（与全服邮件一致）。
- 修复禁言页社交导航宏缺少上下文导致的导航标签渲染异常。

## [2.15.0] - 2026-12-17

### Added

- 影院管理：主厅大屏片单与播放列表（添加、上移/下移、移除、循环开关）；支持上传视频转码 HLS 并实时显示进度，也可登记链接片源；官方影片显示中文名称；一键恢复官方片库。
- 禁言管理：单人禁言/解禁、全服禁言开关与聊天归档查询；`chat-mute` 插件拦截发言并只向本人回发提示（全服禁言提示「发送失败，管理员已开启全服禁言」）。
- 账号绑定管理：按 UUID / 外部账号查询 Steam 与华为绑定，支持解绑、改绑到新 UUID 与补绑；通过官方 `userBindRepository` 读写。
- 染料发放：单人/全服染料（`color_*`）发放与全服清零，支持 WebSocket 实时到账；染料锻造页在 rc13 原生支持后保留只读说明入口。
- 在线聊天公告：以「【管理员】」前缀逐人在线投递，支持预览、确认试发/群发与发送记录。
- 新玩家初始化：AP25 彩染季自动初始化、指定玩家/老玩家批量补齐与失败重试；默认停用，需配置上线时间。
- 异常历史：只读查看账号服务退出记录、致命错误日志与重启就绪时间。
- 总览、节点管理、服务监控新增按 UDP 服务器聚合的跨服务器状态、房间与玩家统计。
- 新插件：`chat-mute.js` 1.1.0、`online-notice.js` 1.0.0、`friend-soft-delete.js` 1.1.0、`new-player-cairan.js` 2.1.0；`admin-bridge.js` 升级到 2.4.0，新增 `mute-set`/`mute-clear`/`mute-list`/`mute-global-set`、`binds-read`/`binds-all`、`bind-unbind`/`bind-move`/`bind-attach`、`dye-zero-all`、`season-ids` 动作；`behavior-watch.js` 升级到 1.1.0。
- 举报处理：工单式卡片布局、封禁原因与时长必填；处理结果通过站内信通知举报人。

### Changed

- 影院媒体存储目录、公开播放地址与官方片库备份路径改为 `XYSKY_CINEMA_MEDIA_ROOT` / `XYSKY_CINEMA_MEDIA_BASE` / `XYSKY_CINEMA_OFFICIAL_BACKUP` 可配置。
- 行为监测改用后台状态 API 写入行为库；`observeRoutes` 默认为空，不再接管 `/account/set_friends`、`/account/set_friend_statues`、`/account/send_message` 等官方路由。
- 社交与审核页面导入导航宏时携带上下文，修复部分页面导航标签渲染异常。
- 全服邮件与公告：`message-broadcast` 可省略请求 ID，自动生成批次号；全服邮件表单只保留标题、正文与有效期。
- 季节投票一键排期：选择季节时规范窗口并同步 `seasons.json` 的当前/上一赛季 ID。

### Fixed

- 修复好友送礼等场景客户端提示「非法请求」：`behavior-watch` 不再通过 `observeRoutes` 接管 `/account/send_message` 等内置账号路由。
- 修复举报处理页「标记已处理 / 驳回」被同一表单内封禁原因与时长必填校验阻断的问题（按钮加 `formnovalidate`）。
- 修复社交与审核各页面导入 `_social_nav.html` 缺少上下文导致部分页面导航标签渲染异常。
- 修复 `behavior-watch` 直接打开行为库 SQLite 的写入方式，改为通过后台状态 API 落库。

## [2.14.1] - 2026-12-08

### Fixed

- `account-link` 升级到 1.1.0：接管 `POST /account/link_external` 的 Steam 绑定。客户端上报 `player_id / signature`，插件校验 JWT 结构（`sub_type=Steam`、`sub=player_id`、未过期）后写入官方 `userBindRepository`；已绑定返回 `already`，被其他账号占用返回 `mismatch`。
- 修复非华为绑定回落到内置路由时返回 `Missing user_id`、客户端提示「非法请求」的问题。

> Steam 部分没有官方签发方公钥，只做结构校验；仅适用于可信社区环境。

## [2.14.0] - 2026-12-07

### Added

- 全新 Apple HIG 风格界面：系统字体栈、语义色令牌、深色模式、毛玻璃侧栏与顶栏、胶囊分段标签、粘性表头表格，桌面与移动端统一。
- 页面排版重构：筛选区改为紧凑工具条，表格面板通栏，审核队列改为「信息左、操作右」行式布局，详情页侧栏吸顶。
- `new-player-emotes` 升级到 2.0.0：从官方 `staticData` 表情目录生成清单，用官方仓库接口补齐基础表情与全部等级解锁，覆盖存量玩家并自动处理新号。
- `admin-bridge` 升级到 2.2.0：新增 `unlock-ack` 动作，封装官方 `ackItemUnlock`。
- `deploy/motd-proxy/proxy.js`：HTTP/WebSocket 透传代理，可对指定接口做响应裁剪。

### Changed

- 清理全站说明性文案，移除面向实现者的操作提示与历史变更描述。
- 统一侧边栏图标、面包屑层级与页面标题，顶栏不再重复页面标题。

### Fixed

- 赛季结束提示重复弹出：代理层过滤 `/account/season_finalize` 响应中的 `result` 列表，避免上游重复下发。
- 页面入场动画改为只位移不改透明度，避免部分 WebView 停在首帧导致内容不可见。

## [Unreleased]

### Changed

- 消息中心：站内消息与全服邮件的过期时间改为按「天」填写（1-365 天），提交时自动换算为秒级时间戳，不再要求手工输入时间戳。
- 消息审核：主管理员直接封禁、子账号提交封禁申请都会立即结案（子账号案件记为 `ban_requested`），领取到期后不再重复出现在队列。
- 同一玩家只允许一条待审批封禁申请，重复提交会被拒绝并提示已有申请编号。
- 封禁申请被驳回时，来源案件自动重新打开并清空领取状态，便于重新处理。

## [Unreleased]

### Changed

- XYSky 服务端升级到 1.1.5-rc6（同步客户端 0.35.6.0.0.8），保留现有插件、数据与配置。
- `account-link.js` 仅接管 Huawei 绑定；rc6 新增的 Steam 登录/绑定请求交回官方路由。

## [2.13.1] - 2026-12-06

### Fixed

- 修复消息审核、行为审核、举报处理等页面 500：`current_admin()` 误写成自调用导致 RecursionError，现回退到配置中的主管理员用户名。
- 修复审计写入空 `user_id` 触发 NOT NULL 约束、导致子账号创建、封禁审批、季节投票排期返回「数据库不可用」的问题。

## [2.13.0] - 2026-12-06

### Changed

- 子账号所有封禁入口改为提交封禁申请：玩家资料页、举报处理、消息审核、违规处罚创建。
- 主管理员在「封禁申请」页面批准后才会下发登录封禁；批准举报来源会同时标记举报已处理，消息审核来源会同时结束对应案件。
- 子账号可查看自己提交的申请与结果，审批接口仅主管理员可用，直接调用返回 403。

### Added

- 数据表 `ban_requests` 与后台页面「封禁申请」；申请、批准、驳回均写入审计。
- `docs/admin-accounts-zh.md` 补充封禁审批流程。

## [2.12.0] - 2026-12-06

### Added

- 子账号管理：主管理员可创建子账号并分配模块权限，支持禁用、重置密码、删除。
- 服务端权限强制校验：按路径映射模块，未映射的 `/admin` 请求一律 403；子账号权限每请求从库重新读取，改权限立即生效，禁用即失效。
- 子账号数据表 `admin_accounts`（role/permissions/enabled/审计字段），密码使用 scrypt 哈希。
- `docs/admin-accounts-zh.md` 说明权限模型与验证方式。

## [Unreleased]

### Added

- 消息审核详情页新增「发送邮件警告」：领取案件后可向该玩家游戏内收件箱发送警告，支持标题、正文与有效期，记录审计。

### Changed

- 社交与审核全部页面改用紧凑布局：收紧面板内边距、卡片间距、指标卡与筛选行高。

## [2.11.0] - 2026-12-06

### Added

- 季节返场投票：公开页 `/vote`，玩家填写完整游戏 ID 选择季节，ID 不存在直接拒绝。
- 投票限制：同一 ID 每天一票、同一 IP 每天一票、单 IP 每分钟最多 6 次提交。
- 独立投票库 `season_vote.db`，IP 仅保存 HMAC 哈希，日期按北京时间。
- 后台「任务与活动 → 季节投票」：今日票数、明日候选、累计票数、今日排行、最近 7/14/30 天按日统计。
- 一键排期：把今日最高票季节排到次日 00:00 起 24 小时，复用季节编辑器，写入前备份、重载校验、失败回滚，并记录审计。
- `docs/season-vote-zh.md` 与 nginx `/vote` 反代示例。
- `scripts/backup_state_dbs.py` 与 `xysky-state-backup.timer`：每两小时备份投票库、聊天归档、行为库与管理库。

### Fixed

- 进度条与表列宽失效：CSP `style-src 'self'` 会拦截内联 `style` 属性，总览仪表条、监控/节点表列宽、投票进度条改为 `data-width` / `data-col-width` + `admin.js` 应用。

## [2.10.1] - 2026-12-06

### Added

- `data/server/*.example.json`：插件与后台依赖的运行时配置模板（桥接密钥、烛火倍率、行为阈值、签到状态、活动代币、公告、维护模式）。
- `scripts/init_data_dir.py`：按模板补齐 `/opt/xysky/data`，仅创建缺失文件，首次生成桥接密钥，支持 dry-run。
- `docs/data-zh.md`：数据目录说明、禁用清单与初始化步骤。
- `.gitignore` 排除 `data/*` 与 `data/server/*`，仅保留说明与示例。

### Changed

- README 重构：更新到 2.10.1 状态，插件表补齐 12 个插件，删除启动器与旧发布说明引用，部署步骤改为链接详情文档。
- Android 客户端接入与新手大礼包说明移出 README，归档到 `docs/android-client-zh.md` 与 `docs/new-player-bundle-zh.md`。
- 监控页网络流量表按内容分配列宽，速率右对齐；新增 `human_rate` 过滤器修复「不可用/s」文案。

## [2.10.0] - 2026-12-06

### Added

- `plugins/behavior-watch.js`: 记录玩家近 7 天可观测异常行为（聊天刷屏、重复内容、社交骚扰、消息轰炸、连接抖动），独立库 `behavior_watch.db`，按风险分分级进入审核队列。
- 后台「行为审核」页面：队列筛选、领取、处理/驳回，案件详情展示 7 天事件时间线与相关举报。
- 举报处理页与玩家资料页新增近 7 天异常行为摘要；支持人工标记疑似开挂。
- 桥接动作 `behavior-player`、`behavior-flag`。
- 后台样式补充移动端断点：收紧边距、表单单列、按钮触控尺寸、长文本与宽表格溢出处理。
- 社交与审核页面统一布局：共享页签组件、筛选网格、指标卡与分页结构，移动端单列与触控尺寸适配。
- 举报卡片内的聊天与行为证据改为可折叠区块，缩短列表长度。


## [2.8.0] - 2026-12-06

### Added

- `plugins/account-link.js`: game-side Huawei account binding on `POST /account/link_external`, a route the upstream server does not implement. Validates the player session through `sessionRepository`, verifies the Huawei `id_token` against JWKS (RS256, `iss`, `aud`, `exp`), rejects conflicting binds, and writes through `userBindRepository`.
- Bridge actions for daily quest operations: `daily-stats`, `daily-schedule`, `player-tasks-reset`, `player-tasks-expire`, `quest-detail`, `quest-completions`, `quest-reset`, `quest-collect`, `quest-expire`, `quest-fail-dailies`.
- Bridge actions for event operations: `event-schedule-at`, `event-preview-schedule`, plus `season-progress`.
- Chat archive keyword search on `/admin/chat-messages` (`q`), with escaping for `\`, `%` and `_` and keyword preservation across pages.
- `docs/huawei-login-zh.md` covering official Huawei login flows, the binding contract, validation chain and troubleshooting.

### Changed

- Daily quest page shows the current lineup with per-task active/completed/claimed/failed counts and a regenerate button.
- Quest progress page shows quest names, type, status, completion requirements and expiry, and exposes one-click reset/expire buttons instead of raw forms.
- Event schedule and event preview pages became operational views: choose a Beijing time and read active / upcoming / ended events.
- Season schedule now follows the upstream format: `anchors` with `anchor` + `offset` + `duration` in minutes, every `season_apXX` collection stays enabled, and saving only touches the target season's anchor, main window and shop event.
- Season save reloads the event engine and rolls the file back when the engine rejects the result, instead of restarting the account service.

### Fixed

- Operation results no longer stay on every page: the result panel consumes the session value once.
- Season reload verification compares `anchor`/`offset`/`duration` snapshots instead of requiring `at`.
- `event-write` now fails with an explicit message, since multi-file event config cannot be saved as one document.

### Removed

- The `season_finalize` response rewrite experiment, which made clients reject requests as illegal.

## [2.7.0] - 2026-12-05

### Added

- Docker deployment for the Admin dashboard, QWD (Hermes room manager) and the ColorSky Rust UDP nodes: multi-stage images, a single `docker-compose.yml` orchestrating the three services on host networking, and a `docs/docker-zh.md` guide.
- GitHub Actions `docker` workflow that builds and pushes the three images to GHCR on tag push or manual dispatch.
- ColorSky container runs multiple room processes via supervisord (one process per room, ports `19133-19162` by default).
- Admin container forwards host systemd over the D-Bus socket so it can keep monitoring and managing host services.

### Changed

- Player report resolve/dismiss decisions now persist to the independent `report_decisions` table in `ADMIN_STATE_DB` instead of writing the main database; report bans still use the official `infraction-create` API.
- Admin copy no longer exposes implementation or official API internals in the UI.

## [2.6.0] - 2026-12-05

### Security

- Eliminated the WAL split-brain root cause: `chat-commands`, `new-player-emotes` and `collectible-level-12` no longer open the main `sky.db` with a second `node:sqlite` runtime. Wing names load from `map_defs.json`, bundle grants are detected through the official `playerDataRepository`, and the one-off level-12 migration plugin is now a no-op. The WAL/SHM unlink interception shim is no longer required.

### Changed

- Admin player writes migrated to official bridge actions: progress edits (`progress-operation`), one-click unlock (`unlock-batch`), revoke all sessions (`session-revoke-all`), magic mails (`magic-send`), global mail (`message-broadcast`) and social feed state (`social-state`).
- Admin audit events moved to the independent `ADMIN_STATE_DB` (`/opt/xysky-admin/state/admin.db`) instead of the main database.
- Admin main-database connections open read-only (`mode=ro`) and skip schema/trigger initialization while XYSky is running.
- Overview “有效在线” now reads the official `admin-bridge` `online` action (official WebSocket connections) instead of the SQLite `player_status` window; if the official read fails, the metric shows `—` instead of a stale database value.
- Social content moderation now uses the official `socialFeedRepository.updateFeedState` state (`normal`/`deleted`) instead of the private `is_poisoned` flag.

### Removed

- Single-session revoke, report-state write-back and the new-player bundle toggle no longer write the main database while XYSky is running; they now require a maintenance window until upstream exposes equivalent APIs.

## [2.5.0] - 2026-12-05

### Added

- Operational infraction dashboard: violation and punishment statistics, active-ban account counts and details, one-click unban through the official bridge, preset punishment types/reasons, and hour/day duration choices instead of raw timestamps.

## [2.4.0] - 2026-12-05

### Added

- Admin message moderation queue built on the independent chat archive: seeded 270-term list across politics, sexual, minor, crime, abuse and self-harm categories; normalized homophone/variant matching; all hits enter a review queue without automatically hiding messages; P0/P1/P2 filters; claim/release lease; player-level history and official `infraction-create` bans.

### Security

- Moderation evidence is retained for 30 days, claim actions are CSRF-protected, and ban actions use the official admin-bridge API with an audit event.

## [2.3.0] - 2026-12-05

### Added

- QWD node management at `/admin/nodes` with node/room/player visibility, capacity and heartbeat status, same-level merge recommendations, and a CSRF-protected force merge through QWD `/debug/move` without opening or writing the main database.
- QWD debug-token support through `QWD_DEBUG_TOKEN` (plus `QWD_MONITOR_HOST` and `QWD_MONITOR_PORT`) for both monitor sampling and node management.
- Admin monitoring now covers the 30 ColorSky UDP rooms on ports `19133-19162` and maps their systemd unit names correctly.
- Chat archive moved to the admin bridge layer: `onPlayerChat` writes to the independent `/opt/xysky-admin/state/chat_archive.db`, keeps a rolling 30-day window, and no longer writes the main `sky.db` archive table.
- Report handling reads the new archive, shows the reported player's recent messages as sender or recipient, highlights the report message by ID or text, and links to the player's full 30-day chat history.
- `admin-bridge` `metrics` action using official repositories and WebSocket online IDs for aggregate trend samples.
- Social moderation workspace: content KPI overview, state/author/keyword/pool filters, sorting, pagination, bulk hide/restore and direct links to the matching report queue; report queue adds KPI counts, reporter/social-feed/keyword filters, open-first ordering and pagination.
- Admin navigation now links directly to content moderation, report handling and chat archive; moderation pages cross-link to each other and keep filter state in pagination.
- `chat-commands` v1.8.6 supports `/指令 货币 活动代币 <数量>` as an alias for the configured current event currency, with the existing official repository write and `inbox_attachment.update_currency` WebSocket delivery.
- `chat-commands` v1.8.4 raises the permanent-wing cap from 13 to 128 and the total wing limit from 141 to 256; `/指令 光翼` validates and generates additional `s_xxxx` permanent wings as needed.
- `chat-commands` v1.8.3 currency claim commands: `/指令 货币`, `/指令 货币 <货币名>` and `/指令 货币 <货币名> <数量>`, with a concise help menu that explicitly lists the season-candle format, `/指令 货币 全部` full list and a 99,999 balance cap. `季节蜡烛`, `奇妙之旅限定蜡烛` and `season_candle` resolve to the same currency.
- Currency claims push the official `inbox_attachment.update_currency` WebSocket message after the repository write, so online clients update immediately without changing any WS interface.
- `admin-bridge` maintenance action `currency-zero-all` for zeroing every currency field through the official repository.

### Fixed

- Chat archive defaults to the last 30 days instead of 24 hours, shows the latest archived message time, and links to the 30-day view when the selected range is empty; archived messages older than 24 hours no longer make the timeline appear unavailable.
- Reports now use the independent chat archive and preserve the report-quoted message through both ID and message text matching.
- Trend samples now read aggregate metrics from the official `metrics` bridge action instead of opening `sky.db`; failed official reads skip the sample rather than writing a misleading zero.

### Changed

- SQLite quick checks run every 15 minutes instead of daily; consistent backups run every two hours and retain 48 files instead of 14.
- Trend samples are stored in `/opt/xysky-admin/state/trends.db` through the `xysky-admin-trends` timer, keeping the main database out of the sampling path.
- The admin chat page filters by player ID across both sender and recipient IDs.
- Android client repack documentation and the bootloader patch helper are included for operators who need to point a client at their own service endpoint.

## [2.1.1] - 2026-12-04

### Added

- Chinese deployment runbook in `docs/deployment-zh.md`, covering Admin, bridge, plugins, systemd, Nginx, verification and rollback.
- Consistent SQLite backups through the Python Backup API, with a six-hour systemd timer and 14-file retention.
- Daily `quick_check` monitoring and weekly full `integrity_check`/`foreign_key_check` timers.
- Plugin README guidance for the one-command `plugins/install.sh` installer.

### Changed

- README now documents the new-player bundle implementation, the standalone plugin directory and the database hardening workflow.
- Repository version marker updated to `2.1.1`.

## [2.1.0] - 2026-12-04

### Added

- Visual daily quest editor with selectable difficulty and multi-select quest lists for today and tomorrow.
- Searchable player pickers, quest pickers and progress input in task administration forms.
- Natural Beijing time picker for event preview; the backend converts it to the official millisecond timestamp.
- Complete production Admin source, templates, static assets, tests, trend sampler and unlock preset in the repository.
- All self-hosted XYSky plugins, including `admin-bridge`, `chat-commands`, `new-player-emotes`, `collectible-level-12`, wax yield, MOTD, chat filter, spam scoring/blocking and connection logging.
- Plugin inventory and operational notes in `plugins/README.md`.
- One-command plugin installer in `plugins/install.sh` with backups and service restart.
- Consistent SQLite backup via the Python Backup API, with six-hour systemd timer and 14-file retention.
- Daily `quick_check` and weekly full `integrity_check`/`foreign_key_check` systemd timers.
- README section documenting the new-player bundle tables, SQLite triggers, whitebird outfit, random permanent wing and the direct-to-Home data path.
- Full Chinese deployment runbook in `docs/deployment-zh.md`.
- Dedicated Admin Bridge guide in `docs/bridge.md` with installation, authentication, action examples, extension steps and troubleshooting.
- Chinese release notes in `docs/release-2.1.0-zh.md`.

### Changed

- Admin read connections now open the SQLite file with `mode=rw` plus `PRAGMA query_only=ON`, allowing SQLite to maintain WAL shared memory while still rejecting business writes.
- Admin player height, scale, outfit, wing, currency, friend, ban/unban and single-mail actions now call the official bridge instead of writing the XYSky SQLite database directly.
- `admin-bridge` height/outfit writes use the official JSON-string contract and no longer fall back to direct SQLite writes.
- Added official `collectible-set` and `wing-set` bridge actions.
- The new-player bundle trigger is rebuilt on application startup so updated trigger definitions take effect.
- New players receive one additional random permanent wing (`s_xxxx`).
- Quest updates can set progress without requiring a raw user-data JSON payload.
- Event preview accepts an operator-friendly local date/time instead of a raw epoch value.
- Admin retains `.env` path, bridge host/port and session configuration while matching the production feature set.

### Fixed

- Daily quest administration no longer requires editing raw configuration JSON for common changes.
- Task progress player lookup no longer requires manually pasting a UUID.
- Event preview no longer requires manually calculating milliseconds.
- New-player emote repair retries after connect and disconnect to handle late userdata writes.

### Security

- Bridge documentation explicitly covers loopback-only deployment, shared-secret handling, audit logging, batch limits and the absence of plugin sandboxing.
- Repository ignores production settings, bridge secrets, TLS material, databases, logs, backups and runtime state.

## [2.0.0] - 2026-12-04

### Added

- Independent Flask administration console with grouped navigation for players, tasks and events, social moderation, messages, notifications and platform operations.
- Live overview dashboard with KPI cards, host metrics, recent players, quick actions and service status.
- Player management for search, profiles, online state, height presets, body scale, currency, items, consumables, buffs, saves, outfits, wings, devices and sessions.
- Season scheduling board with active, upcoming, scheduled and unplaced states.
- Season editor with start/end time presets, task collection switching, shop event alignment and YAML diff preview.
- Event reload workflow that verifies the loaded event document and falls back to an account service restart when verification fails.
- Social moderation for friends, feeds, comments, official chat records, player reports, social reports and infractions.
- Single-player messages, global mail, delivery status, MOTD management, WebSocket notifications and broadcasts.
- Service monitoring, trend sampling, plugin management, maintenance mode, build version and wax multiplier controls.
- `admin-bridge` v2.0.0 plugin with action-based access to XYSky repositories, static data, daily quests, event engine, messages, currency, consumables and WebSocket APIs.
- Shared-secret bridge authentication with constant-time comparison and write-action audit logging.
- Static data revision fingerprints, atomic writes and automatic backups.
- Batch currency and spell grants with pagination, memory guard and per-item failure details.
- Bootstrap script for administrator password hash and Flask session key.
- Bootstrap script for the bridge shared secret.
- systemd and Nginx deployment templates.
- Architecture, API, security, contribution and changelog documentation.

### Changed

- Season saves now prefer hot reload over account service restart.
- Overview and monitor pages poll live data without full-page reloads.
- Height and body editing use selectable presets instead of free-form numeric input.
- Legacy season routes redirect to the task and event navigation structure.
- Official bridge calls are isolated behind `OfficialClient` and configurable host/port settings.
- Runtime paths, bridge endpoint and session settings are configurable through environment variables.
- Admin configuration is loaded from an external `settings.json` outside the repository.

### Fixed

- Monitor requests were blocked by a Content-Security-Policy that lacked `connect-src`.
- Monitor error counts included warnings and duplicated file/journal entries.
- Overview could briefly show placeholder values before the first polling cycle.
- Season schedule ordering placed the oldest ended season first.
- Season preview lacked an operator-readable summary before the YAML diff.
- Hot reload state could leave a stale “configuration not loaded” warning after a verified reload.
- Static data and season writes now create backups before replacing files.
- Message delivery uses request IDs to avoid duplicate sends.

### Security

- Removed production credentials, password hashes, session keys, TLS material, databases, logs and player data from the distribution.
- Added `.gitignore` rules for settings, bridge secrets, databases, logs, backups and TLS files.
- Added explicit trust boundaries and deployment hardening guidance.
- Bridge plugin rejects unauthenticated requests and limits batch sizes and input ranges.
- Added CSRF protection, secure session cookies and restrictive security headers to the admin application.
