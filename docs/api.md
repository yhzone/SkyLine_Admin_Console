# Admin Bridge API

安装、认证、常用示例和扩展方法请先阅读 [bridge.md](bridge.md)。

## 1. 端点

```text
POST http://127.0.0.1:18080/plugin/admin-bridge/<action>
Content-Type: application/json
X-Admin-Bridge-Secret: <shared secret>
X-Admin-Actor: <operator name>
```

- 桥接只应监听回环地址。
- 密钥文件由 `ADMIN_BRIDGE_SECRET_FILE` 指定，内容为 `{"secret":"..."}`。
- 未通过认证返回 `401`。
- 未知动作返回 `404`。
- 业务校验失败返回 `400`，响应体包含 `error`。

## 2. 响应结构

成功：

```json
{
  "ok": true,
  "data": {}
}
```

失败：

```json
{
  "ok": false,
  "error": "error_code_or_message"
}
```

## 3. 动作分类

### 3.1 只读

| 动作 | 说明 |
| --- | --- |
| `health` | 插件版本、Repository 列表、静态文件白名单和事件钩子 |
| `users-all` | 玩家列表 |
| `users-search` | 分页搜索玩家，可返回货币摘要 |
| `user-detail` | 玩家、用户组、货币和在线状态 |
| `users-status` | 批量在线状态 |
| `currency-read` | 玩家货币 |
| `player-data` | Buff、存档、外观和检查点 |
| `reports` | 玩家举报与社交动态举报 |
| `chat-messages` | 官方聊天记录查询 |
| `social-feeds` | 社交动态列表 |
| `messages-status` | 玩家消息投递状态 |
| `catalog-currency` | 货币字段目录 |
| `catalog-spells` | 魔法目录 |
| `event` | 活动文档、元数据和日程 |
| `event-preview` | 校验并预览活动文档；`at` 为毫秒时间戳，省略时使用当前时间 |
| `static-read` | 读取白名单静态数据文件 |
| `daily-config` | 每日任务配置 |
| `behavior-player` | 玩家近 7 天行为事件、分类权重与案件状态 |
| `mute-list` | 单人禁言列表与全服禁言状态 |
| `binds-read` | 读取指定 UUID 的 Steam / 华为绑定 |
| `binds-all` | 所有玩家的 Steam / 华为绑定记录 |

### 3.2 写入

| 动作 | 说明 |
| --- | --- |
| `username` | 修改玩家名称 |
| `currency` | 修改货币 |
| `currency-zero-all` | 维护动作：通过官方 Repository 将全部玩家所有货币归零 |
| `dye-zero-all` | 维护动作：清空全部玩家 `color_*` 染料字段并保存备份，其他货币不变 |
| `unlock` | 发放解锁项 |
| `consumable` | 发放消耗品 |
| `buff` | 添加 Buff |
| `collectible-set` | 设置收集品等级，走 `collectibleRepository` |
| `wing-set` | 设置光翼数量，走 `wingBuffRepository` |
| `height-read` / `height-set` | 读取或设置身高 |
| `outfit-save` | 保存外观，使用官方 JSON 字符串参数 |
| `userdata-save` | 保存较新的玩家存档 |
| `friend-operation` | 屏蔽、解除屏蔽、移除或恢复好友 |
| `bind-unbind` | 解绑某个 UUID 上的 Steam / 华为账号 |
| `bind-move` | 把 Steam / 华为账号改绑到另一个 UUID（外部账号不变） |
| `bind-attach` | 把未绑定的 Steam / 华为账号绑定到指定 UUID |
| `infractions-summary` | 处罚统计、封禁中账号和明细 |
| `infraction-create` / `infraction-revoke` | 创建或撤销处罚 |
| `social-comments` | 切换动态评论 |
| `message-send` | 单条玩家消息 |
| `message-broadcast` | 全服消息 |
| `message-update` / `message-delete` | 更新或删除消息 |
| `mute-set` / `mute-clear` | 设置或解除单人禁言 |
| `mute-global-set` | 开启或关闭全服禁言 |
| `quest-update` | 修改任务进度；可同时传 `progress`、`status`、`userData` |
| `daily-config` / `daily-refresh` | 更新或刷新每日任务 |
| `season-ids` | 写入 `seasons.json` 的当前与上一赛季 ID |
| `behavior-flag` | 人工标记疑似异常行为，写入行为库并进入待审核队列 |
| `event-write` / `event-reload` | 写入或重载活动文档 |
| `static-write` | 写入白名单静态文件，要求 revision 指纹 |
| `ws-send` / `ws-broadcast` | WebSocket 实时通知 |
| `grant-currency-users` / `grant-spells-users` | 批量发放给指定玩家 |
| `grant-currency-all` / `grant-spells-all` | 分批发放给全服玩家 |

所有写入动作都会写入 XYSky 插件审计日志。批量发放按 `offset`/`limit` 分批执行，并校验可用内存。

## 4. 示例

健康检查：

```bash
curl -sS \
  -H "X-Admin-Bridge-Secret: $ADMIN_BRIDGE_SECRET" \
  http://127.0.0.1:18080/plugin/admin-bridge/health
```

玩家搜索：

```bash
curl -sS \
  -H "Content-Type: application/json" \
  -H "X-Admin-Bridge-Secret: $ADMIN_BRIDGE_SECRET" \
  -d '{"query":"player","limit":20,"offset":0}' \
  http://127.0.0.1:18080/plugin/admin-bridge/users-search
```

重载活动：

```bash
curl -sS \
  -X POST \
  -H "Content-Type: application/json" \
  -H "X-Admin-Bridge-Secret: $ADMIN_BRIDGE_SECRET" \
  -d '{}' \
  http://127.0.0.1:18080/plugin/admin-bridge/event-reload
```

## 5. 幂等与限制

- 单条消息使用 `requestId` 作为消息 ID；重复提交不会重复投递。
- 全服消息 `message-broadcast` 可省略 `requestId`，由桥接自动生成批次号。
- 同一外部账号（Steam / 华为）只能绑定一个 UUID；换绑时外部账号与其绑定时间保持不变。
- 静态数据写入必须携带当前 `revision`，避免覆盖并发修改。
- 批量动作单次最多处理 50 个玩家。
- 玩家 ID、消息文本、数组长度和数值范围均在插件侧校验。
- 插件不使用 `eval`，不执行外部命令，不读取请求指定的任意文件路径。
