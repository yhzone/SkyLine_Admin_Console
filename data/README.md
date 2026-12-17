# 运行时数据目录说明

仓库里的 `data/` 只放**示例与模板**，真实运行数据不进版本库。

线上路径对应关系：

```text
仓库 data/server/*.example.json  →  /opt/xysky/data/server/<name>.json
```

## 哪些是我们维护的配置

| 文件 | 作用 | 缺失时行为 |
| --- | --- | --- |
| `admin_bridge.json` | 管理后台与插件的共享密钥 | 桥接全部 401，必须生成 |
| `wax_yield.json` | 烛火结算倍率 | 插件默认按 5 倍处理 |
| `behavior_rules.json` | 行为监测阈值与观测路由 | 使用插件内置默认值 |
| `chat_commands_event.json` | `/指令 货币` 使用的活动代币字段 | 回退默认字段 `event_candle` |
| `chat_commands_checkin.json` | 签到状态，插件自动写入 | 视为空状态，自动创建 |
| `motd.json` | 登录前公告 | 客户端无公告，管理页读取失败 |
| `build_version.json` | 客户端维护模式开关 | 维护模式页面 503 |
| `chat_mute.json` | 单人禁言与全服禁言状态，后台与插件自动维护 | 视为无禁言 |

## 哪些文件不要提交

以下文件由官方服务端或运行时产生，仓库只记录路径，不提供副本：

```text
data/db/sky.db                  玩家主库
data/clients/                   官方客户端目录与本地化
data/events/season.yaml         官方活动排期
data/server/currency_defs.json  官方静态数据
data/server/buff_defs.json
data/server/consumable_defs.json
data/server/quest_defs.json
data/server/map_defs.json
data/server/*.backup*           运行时备份
data/server/admin_bridge.json   含密钥
data/server/chat_mute.json      运行时禁言状态
```

`.gitignore` 已排除 `data/**`，仅保留 `data/README.md` 与 `data/server/*.example.json`。

## 初始化

```bash
sudo scripts/init_data_dir.py --root /opt/xysky/data --admin-state /opt/xysky-admin
```

脚本只会补齐缺失文件，不会覆盖已存在的配置；`admin_bridge.json` 会在首次创建时生成随机密钥。
