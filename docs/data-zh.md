# 运行时数据目录

管理后台与账号服务插件都会读写 `/opt/xysky/data`。仓库只保存示例模板，真实数据由运维在部署机生成。

## 目录对照

```text
仓库 data/server/<name>.example.json   →   /opt/xysky/data/server/<name>.json
仓库 data/README.md                     →   说明与禁用清单
```

## 由我们维护的文件

| 文件 | 作用 | 缺失时行为 |
| --- | --- | --- |
| `admin_bridge.json` | 后台与插件共享密钥 | 桥接请求全部 401 |
| `wax_yield.json` | 烛火结算倍率 | 插件按 5 倍兜底 |
| `behavior_rules.json` | 行为监测阈值与观测路由 | 使用插件内置默认值 |
| `chat_commands_event.json` | `/指令 货币` 的活动代币字段 | 回退 `event_candle` |
| `chat_commands_checkin.json` | 签到状态，插件自动写回 | 视为空状态 |
| `motd.json` | 登录前公告 | 客户端无公告 |
| `build_version.json` | 维护模式开关与提示 | 维护模式页面 503 |
| `chat_mute.json` | 单人禁言与全服禁言状态，后台与插件自动维护 | 视为无禁言 |

## 不要提交的文件

```text
data/db/sky.db                  玩家主库
data/clients/                   官方客户端资源与本地化
data/events/season.yaml         官方活动排期
data/server/currency_defs.json  官方静态数据
data/server/buff_defs.json
data/server/consumable_defs.json
data/server/quest_defs.json
data/server/map_defs.json
data/server/admin_bridge.json   含共享密钥
data/server/chat_mute.json      运行时禁言状态
data/server/*.backup*           运行时备份
```

`.gitignore` 已排除 `data/**`，只放行 `data/README.md` 与 `data/server/*.example.json`。

## 初始化

```bash
sudo scripts/init_data_dir.py --root /opt/xysky/data --admin-state /opt/xysky-admin
```

参数：

```text
--root          账号服务数据目录，默认 /opt/xysky/data
--admin-state   后台状态目录，默认 /opt/xysky-admin/state
--templates     模板目录，默认仓库 data/server
--owner/--group 文件属主，默认 root:skyline
--dry-run       只打印将执行的操作
```

行为特征：

- 只补齐缺失文件，不覆盖已有配置
- `admin_bridge.json` 首次创建时生成 32 字节随机密钥
- 文件权限 640、目录 750，状态目录 700
- 重复执行安全

## 与插件的关系

| 插件 | 使用的文件 |
| --- | --- |
| `admin-bridge.js` | `admin_bridge.json`（密钥） |
| `chat-mute.js` | `chat_mute.json`（禁言与全服禁言状态） |
| `wax-yield.js` | `wax_yield.json` |
| `behavior-watch.js` | `behavior_rules.json`（可选） |
| `chat-commands.js` | `chat_commands_checkin.json`、`chat_commands_event.json`、`map_defs.json` |
| `motd-manager.js` | 由官方静态数据缓存读取 `motd.json` |
| `app.py` | `motd.json`、`build_version.json`、`currency_defs.json` 等 |

官方静态数据（`currency_defs.json`、`map_defs.json`、`clients/*`、`events/*`）由账号服务自身提供，初始化脚本不会生成。
