# 插件清单

这些插件运行在 XYSky 账号服务进程内。将需要的 `.js` 文件放到 `/opt/xysky/plugins/`，重启 `sky-xysky` 后由插件宿主加载。

插件没有沙箱。只安装审核过的代码；不要把桥接密钥、管理员密码或玩家隐私写入插件文件。

## 文件说明

| 文件 | 版本 | 说明 |
| --- | --- | --- |
| `admin-bridge.js` | 2.4.0 | Admin 官方 API 桥接层，必须与 Flask Admin 配合；归档玩家聊天与审核命中，提供行为库读写、禁言、染料、账号绑定、影院、赛季 ID 等官方动作 |
| `account-link.js` | 1.1.0 | 游戏内华为 + Steam 账号绑定：接管官方未实现的 `POST /account/link_external`，华为验签、Steam 校验 JWT 结构后经官方 `userBindRepository` 写入 |
| `chat-commands.js` | 1.8.6 | `/指令` 聊天命令集，含在线、公告、时间、资料、签到、货币领取、活动代币、身高、光翼 |
| `new-player-emotes.js` | 2.0.0 | 表情满级：按官方 staticData 表情目录补齐基础表情与全部等级解锁，存量玩家一次全量、新号上线自动 |
| `collectible-level-12.js` | 1.0.0 | 一次性维护插件，把已有的 `level=6/permanent_level=12` 收集品写成 12/12 |
| `wax-yield.js` | 4.0.0 | 烛火倍率配置和结算 |
| `motd-manager.js` | 1.0.0 | MOTD 文件管理 |
| `chat-filter.js` | 1.0.0 | 聊天过滤 |
| `spam-scorer.js` | 1.0.0 | 垃圾消息评分 |
| `spam-blocker.js` | 1.0.0 | 垃圾消息拦截 |
| `connection-logger.js` | 1.0.0 | 连接日志 |
| `behavior-watch.js` | 1.1.0 | 玩家行为监测：近 7 天聊天刷屏、重复内容、连接抖动；通过后台状态 API 写入独立库 `behavior_watch.db`，默认不接管 `/account/*` 路由 |
| `chat-mute.js` | 1.1.0 | 单人禁言与全服禁言拦截：读取 `chat_mute.json`，取消发言并只向本人回发提示 |
| `online-notice.js` | 1.0.0 | 在线聊天公告本机控制面：`/run/skyline-online-notice` 逐人在线投递，离线不补发 |
| `new-player-cairan.js` | 2.1.0 | AP25 彩染季新玩家初始化（自动补齐/存量补齐）；默认 `since: 0` 停用，需按上线时间配置 |
| `friend-soft-delete.js` | 1.3.0 | 兼容 XYSky rc15 未实现的 `POST /service/relationship/api/v1/set_friend_soft_delete`，通过官方 `friendshipRepository` 双向软删除/恢复好友 |

## 一键安装

`install.sh` 会把当前目录下的全部 `.js` 备份后安装到 `/opt/xysky/plugins`，再重启账号服务：

```bash
sudo ./plugins/install.sh
```

如需只安装到其他目录或跳过重启：

```bash
sudo PLUGIN_DIR=/opt/xysky/plugins SKIP_RESTART=1 ./plugins/install.sh
```

可用变量：`PLUGIN_DIR`、`PLUGIN_OWNER`、`PLUGIN_GROUP`、`PLUGIN_MODE`、`XYSKY_SERVICE`、`PLUGIN_BACKUP_DIR`。

## 手动安装

```bash
sudo install -m 640 -o root -g skyline plugins/admin-bridge.js /opt/xysky/plugins/admin-bridge.js
sudo install -m 640 -o root -g skyline plugins/chat-commands.js /opt/xysky/plugins/chat-commands.js
sudo install -m 640 -o root -g skyline plugins/new-player-emotes.js /opt/xysky/plugins/new-player-emotes.js
```

其他插件按需安装。安装后：

```bash
sudo systemctl restart sky-xysky
journalctl -u sky-xysky -n 100 --no-pager | grep -E "Load [0-9]+ Plugins|Plugin:"
```

## 依赖文件

| 插件 | 依赖 |
| --- | --- |
| `admin-bridge.js` | `/opt/xysky/data/server/admin_bridge.json` 共享密钥、`/opt/xysky-admin/state/chat_archive.db` 聊天归档、`/opt/xysky-admin/moderation_terms.json` 审核词表 |
| `chat-commands.js` | `/opt/xysky/data/server/chat_commands_checkin.json` 签到状态、`motd.json`、`chat_commands_event.json` 活动代币配置 |
| `new-player-emotes.js` | `/opt/xysky/data/db/sky.db`、`/opt/xysky/data/clients/CollectibleDefs.json` |
| `collectible-level-12.js` | `/opt/xysky/data/db/sky.db`、`/opt/xysky/backups/` |
| `wax-yield.js` | `/opt/xysky/data/server/wax_yield.json` |
| `behavior-watch.js` | `/opt/xysky-admin/state/behavior_watch.db`、`/opt/xysky/data/server/behavior_rules.json`（可选阈值） |

## 光翼指令

`/指令 光翼` 查询当前光翼数量，`/指令 光翼 <数量>` 设置数量。

- 基础光翼 128 个
- 永久光翼上限 128 个
- 总上限 256 个
- 超过现有可激活数量时，会按需生成新的随机永久翼名称（`s_xxxx`）

## 货币领取

`chat-commands` 提供以下格式：

```text
/指令 货币
/指令 货币 爱心
/指令 货币 爱心 500
/指令 货币 活动代币 100
```

- 只发送 `/指令 货币`：返回精简帮助，固定展示季节蜡烛格式
- 季节蜡烛支持 `季节蜡烛`、`奇妙之旅限定蜡烛` 和 `season_candle` 三种输入
- 发送 `/指令 货币 全部`：查看完整 78 项货币列表
- 只指定货币：显示当前数量和完整格式
- 指定数量和货币：通过官方 `currencyRepository` 增加对应货币
- 写入后通过官方 `api.ws.sendToUser` 推送 `inbox_attachment.update_currency`，在线玩家实时到账
- 只使用现有官方 WS 消息类型，不新增或修改 WS 接口

单次数量必须是 1 到 99999 的整数。写入前和写入后都会校验；如果当前余额已经超过 99999，或本次增加后会超过 99999，统一提示：

```text
你已经非常富有了，下辈子都花不完了宝贝儿
```

## 使用注意

- `admin-bridge` 默认只应通过 `127.0.0.1:18080` 被 Admin 调用，不要暴露公网。
- `chat-commands` 的回复通过 `api.ws.sendChat` 以玩家身份发回本人；不能用 payload 改聊天颜色。
- `new-player-emotes` 只处理 `new_player_bundle_grants` 中的玩家，且使用官方 `saveUserdataIfNewer` 写入。
- `collectible-level-12` 是一次性维护插件；没有匹配行时不会重复修改，但会保留在插件列表中。不需要时移除文件并重启账号服务。
- `wax-yield` 修改倍率后只影响后续普通烛火拾取。
- 所有插件升级前先备份 `/opt/xysky/plugins/`，低峰期重启，确认 `Load N Plugins` 和健康状态。
- 完整部署步骤见 [docs/deployment-zh.md](../docs/deployment-zh.md)，桥接说明见 [docs/bridge.md](../docs/bridge.md)。
