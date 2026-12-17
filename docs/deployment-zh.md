# 部署流程（中文）

本文按“账号服务已存在、Admin 与插件需要上线”的场景编写。路径可按实际环境调整；示例默认：

```text
XYSKY_DIR=/opt/xysky
ADMIN_DIR=/opt/skyline-admin
ADMIN_USER=skyline
ADMIN_PORT=8443
BRIDGE_PORT=18080
```

如果现有生产使用 `/opt/xysky-admin`，把 `ADMIN_DIR` 和 systemd 单元中的路径同步替换即可。

后续命令默认使用以下变量：

```bash
export XYSKY_DIR="${XYSKY_DIR:-/opt/xysky}"
export ADMIN_DIR="${ADMIN_DIR:-/opt/skyline-admin}"
export ADMIN_USER="${ADMIN_USER:-skyline}"
```

## 1. 部署前检查

```bash
python3 --version
node --version
systemctl status sky-xysky --no-pager
ss -ltnp | grep -E ':(8443|18080)\b' || true
```

要求：

- Python 3.12
- Node.js 22（XYSky 插件运行环境）
- `sky-xysky` 正常运行
- `8443` 只供管理后台或反向代理使用
- `18080` 只监听回环地址，绝不能暴露公网

先做备份：

```bash
STAMP=$(date +%Y%m%d-%H%M%S)
sudo mkdir -p /opt/xysky/backups/deploy-$STAMP
sudo cp -a "$ADMIN_DIR" "/opt/xysky/backups/deploy-$STAMP/admin" 2>/dev/null || true
sudo cp -a "$XYSKY_DIR/plugins" "/opt/xysky/backups/deploy-$STAMP/plugins" 2>/dev/null || true
sudo cp -a "$XYSKY_DIR/data/db/sky.db" "/opt/xysky/backups/deploy-$STAMP/sky.db" 2>/dev/null || true
```

## 2. 创建运行用户和目录

```bash
sudo useradd --system --home "$ADMIN_DIR" --shell /usr/sbin/nologin "$ADMIN_USER" 2>/dev/null || true
sudo install -d -m 750 -o "$ADMIN_USER" -g "$ADMIN_USER" "$ADMIN_DIR"
sudo install -d -m 700 -o "$ADMIN_USER" -g "$ADMIN_USER" "$ADMIN_DIR/state"
sudo install -d -m 755 -o root -g root "$XYSKY_DIR/plugins"
```

XYSky 运行用户必须能读取插件和桥接密钥。若 XYSky 不是 root，把插件属组改为其运行组，或使用 ACL。

## 3. 安装 Admin

从仓库根目录：

```bash
sudo rsync -a --delete \
  --exclude .git --exclude venv --exclude .venv \
  --exclude state --exclude tls --exclude settings.json \
  ./ "$ADMIN_DIR/"
sudo python3 -m venv "$ADMIN_DIR/venv"
sudo "$ADMIN_DIR/venv/bin/pip" install -r "$ADMIN_DIR/requirements.txt"
```

生成管理员认证配置：

```bash
sudo "$ADMIN_DIR/venv/bin/python" "$ADMIN_DIR/scripts/bootstrap_settings.py" \
  --output "$ADMIN_DIR/settings.json"
sudo chown root:"$ADMIN_USER" "$ADMIN_DIR/settings.json"
sudo chmod 640 "$ADMIN_DIR/settings.json"
```

不要把 `settings.json` 提交到 git。

## 4. 安装插件

仓库的 `plugins/` 是所有自制插件的统一入口。推荐一键安装：

```bash
sudo ./plugins/install.sh
```

脚本会：

- 备份现有同名插件到 `/opt/xysky/backups/plugins/<时间>`
- 安装 `plugins/*.js` 到 `$XYSKY_DIR/plugins`
- 重启 `sky-xysky`
- 输出插件加载日志

只安装、不重启：

```bash
sudo SKIP_RESTART=1 ./plugins/install.sh
```

如果 XYSky 运行用户不是 root，先设置属组：

```bash
sudo PLUGIN_OWNER=root PLUGIN_GROUP=<xysky-group> ./plugins/install.sh
```

至少需要：

```text
plugins/admin-bridge.js
```

聊天指令、动作修复等按需安装：

```text
plugins/chat-commands.js
plugins/new-player-emotes.js
plugins/collectible-level-12.js
plugins/wax-yield.js
```

插件清单和依赖见 [../plugins/README.md](../plugins/README.md)。

## 5. 配置桥接密钥

```bash
sudo install -d -m 700 -o root -g "$ADMIN_USER" "$XYSKY_DIR/data/server"
sudo "$ADMIN_DIR/venv/bin/python" "$ADMIN_DIR/scripts/init_bridge_secret.py" \
  --output "$XYSKY_DIR/data/server/admin_bridge.json"
sudo chown root:"$ADMIN_USER" "$XYSKY_DIR/data/server/admin_bridge.json"
sudo chmod 640 "$XYSKY_DIR/data/server/admin_bridge.json"
```

确认 `admin-bridge.js` 和 Admin 使用同一路径：

```text
$XYSKY_DIR/data/server/admin_bridge.json
```

## 6. 配置 Admin 环境变量

```bash
sudo install -d -m 750 /etc/skyline-admin
sudo cp .env.example /etc/skyline-admin/admin.env
sudo chown root:"$ADMIN_USER" /etc/skyline-admin/admin.env
sudo chmod 640 /etc/skyline-admin/admin.env
```

按实际路径修改：

```dotenv
XYSKY_ADMIN_CONFIG=/opt/skyline-admin/settings.json
XYSKY_DATABASE=/opt/xysky/data/db/sky.db
XYSKY_PLUGIN_DIR=/opt/xysky/plugins
ADMIN_BRIDGE_SECRET_FILE=/opt/xysky/data/server/admin_bridge.json
ADMIN_BRIDGE_HOST=127.0.0.1
ADMIN_BRIDGE_PORT=18080
SESSION_COOKIE_SECURE=true
```

如果使用外部 `settings.json`，确保 `SECRET_KEY`、`ADMIN_USER`、`PASSWORD_HASH` 都存在。

影院管理默认将 HLS 输出到 `/var/www/skyline-home/assets/media`，公开播放地址默认 `https://media.example.com/assets/media`。部署时按实际域名与目录覆盖：

```dotenv
XYSKY_CINEMA_MEDIA_ROOT=/var/www/skyline-home/assets/media
XYSKY_CINEMA_MEDIA_BASE=https://cdn.example.com/assets/media
XYSKY_CINEMA_OFFICIAL_BACKUP=/opt/xysky-admin/state/cinema_official_video_defs.json
```

也可以在 `settings.json` 里使用同名键（`CINEMA_MEDIA_ROOT`、`CINEMA_MEDIA_BASE`、`CINEMA_OFFICIAL_BACKUP`）覆盖；`settings.json` 的优先级高于环境变量。

## 7. 启动 systemd

仓库提供 `deploy/xysky-admin.service`。如果路径不同，先修改 `WorkingDirectory`、`User`、`Group`、`ExecStart` 和 `ReadWritePaths`，再安装：

```bash
sudo cp deploy/xysky-admin.service /etc/systemd/system/xysky-admin.service
sudo systemctl daemon-reload
sudo systemctl enable --now xysky-admin
sudo systemctl status xysky-admin --no-pager
```

Gunicorn 建议保持：

```text
--workers 1 --threads 4 --timeout 30
```

批量任务和预览状态保存在进程内，多 worker 会导致状态不一致。

## 8. 配置反向代理

Admin 的 `8443` 不建议直接公网暴露。参考 `deploy/nginx.conf.example`：

```nginx
server {
    listen 443 ssl http2;
    server_name admin.example.com;
    ssl_certificate     /etc/letsencrypt/live/admin.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/admin.example.com/privkey.pem;

    location / {
        proxy_pass http://127.0.0.1:8443;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

```bash
sudo nginx -t
sudo systemctl reload nginx
```

防火墙只开放 HTTPS；`18080` 和 `8443` 不应直接对外开放。

## 9. 验证

### 服务状态

```bash
sudo systemctl is-active sky-xysky xysky-admin
sudo journalctl -u sky-xysky -n 80 --no-pager | grep -E "Load [0-9]+ Plugins|admin-bridge"
sudo journalctl -u xysky-admin -n 80 --no-pager
```

### 桥接健康检查

```bash
export ADMIN_BRIDGE_SECRET="$(sudo python3 -c \
  'import json; print(json.load(open("/opt/xysky/data/server/admin_bridge.json"))["secret"])')"
curl -sS -X POST \
  -H "X-Admin-Bridge-Secret: $ADMIN_BRIDGE_SECRET" \
  http://127.0.0.1:18080/plugin/admin-bridge/health
unset ADMIN_BRIDGE_SECRET
```

### Admin 页面

打开：

```text
https://admin.example.com/
```

检查：

- `/admin/` 返回 `200`
- `/admin/tasks/daily` 可以加载每日任务编辑器
- `/admin/tasks/preview` 显示北京时间选择器
- `/admin/tasks/progress` 的玩家搜索可用
- `/admin/plugins` 显示当前插件
- 写入一条低风险测试数据后，账号服务日志有对应 audit 记录

### 新手礼包触发器

Admin 启动时会重建 `new_player_bundle_after_user_insert`。用只读方式确认：

```bash
sudo python3 - <<'PY'
import sqlite3
db = sqlite3.connect('file:/opt/xysky/data/db/sky.db?mode=ro', uri=True)
print('quick_check', db.execute('pragma quick_check').fetchone()[0][:80])
print('enabled', db.execute('select enabled from new_player_bundle_settings where id=1').fetchone())
print('trigger', db.execute("select name from sqlite_master where type='trigger' and name='new_player_bundle_after_user_insert'").fetchone())
PY
```

## 10. 数据库加固

`scripts/db_maintenance.py` 只使用 Python 标准库和 SQLite Backup API，不需要安装 `sqlite3` 命令行。

安装脚本和 systemd 单元：

```bash
sudo install -d -m 750 -o root -g root "$ADMIN_DIR/scripts"
sudo install -m 755 scripts/db_maintenance.py "$ADMIN_DIR/scripts/db_maintenance.py"
sudo cp deploy/xysky-db-*.service deploy/xysky-db-*.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now xysky-db-backup.timer xysky-db-check.timer xysky-db-integrity.timer
```

立即执行一次备份和检查：

```bash
sudo systemctl start xysky-db-backup.service
sudo systemctl start xysky-db-check.service
sudo journalctl -u xysky-db-backup.service -n 30 --no-pager
sudo journalctl -u xysky-db-check.service -n 30 --no-pager
```

默认行为：

| 单元 | 周期 | 作用 |
| --- | --- | --- |
| `xysky-db-backup.timer` | 每 6 小时 | 一致性备份到 `/opt/xysky/backups/auto`，保留 14 份 |
| `xysky-db-check.timer` | 每天 04:30 | `quick_check` 和磁盘空间检查 |
| `xysky-db-integrity.timer` | 每周日 04:45 | `integrity_check` 和 `foreign_key_check` |

手动检查：

```bash
sudo python3 "$ADMIN_DIR/scripts/db_maintenance.py" --db /opt/xysky/data/db/sky.db check
sudo python3 "$ADMIN_DIR/scripts/db_maintenance.py" --db /opt/xysky/data/db/sky.db check --full
```

备份不使用运行中的 `cp sky.db`，而是通过 SQLite Backup API 生成一致快照。恢复时仍应先停止账号服务，避免运行中的进程继续写入旧库。

当前生产库已确认 `journal_mode=wal`、`synchronous=FULL`，不建议在服务运行时手工改这两个参数；它们由 XYSky 的数据库连接控制。数据库加固不能替代“所有业务写入走官方 API”的约束，Admin 和插件中的直连写入仍应逐步收敛。

## 11. 升级与回滚

升级前备份 Admin、插件和数据库：

```bash
STAMP=$(date +%Y%m%d-%H%M%S)
sudo cp -a "$ADMIN_DIR" "/opt/xysky/backups/upgrade-$STAMP-admin"
sudo cp -a "$XYSKY_DIR/plugins" "/opt/xysky/backups/upgrade-$STAMP-plugins"
sudo cp -a "$XYSKY_DIR/data/db/sky.db" "/opt/xysky/backups/upgrade-$STAMP-sky.db"
```

升级顺序：

1. 低峰期停止 `xysky-admin`。
2. 更新 Admin 源码（保留 `settings.json`、`state`、`tls`）。
3. 安装插件。
4. 重启 `sky-xysky`。
5. 启动 `xysky-admin`。
6. 执行上面的验证。

回滚时把备份目录中的 Admin 和插件恢复，重启两个服务。数据库回滚需要同时恢复 WAL/SHM 并确认没有服务占用，建议由有经验的人员执行。

## 12. 常见问题

| 现象 | 处理 |
| --- | --- |
| `官方接口不可用` | 检查 `sky-xysky`、`admin-bridge` 加载、`18080` 和密钥文件 |
| 插件页不显示某插件 | 确认 `.js` 已放入插件目录并重启账号服务；Admin 插件页白名单可能仍需更新 |
| 登录后立即退出 | `SESSION_COOKIE_SECURE=true` 时必须使用 HTTPS；本机 HTTP 调试设为 `false` |
| 新手礼包不生效 | 检查 `new_player_bundle_settings.enabled`，且只对开启后新注册账号生效 |
| 新号没有动作等级 | 检查 `new-player-emotes` 是否加载，以及 `new_player_bundle_grants` 是否有该玩家 |
| 批量操作 503 | 查看 Admin 日志和可用内存；降低批次或低峰期执行 |
| `database disk image is malformed` | 停止写入，先备份数据库，再做完整性检查和恢复；不要在服务运行时反复写坏库 |

## 13. 部署检查清单

- [ ] 已备份 Admin、插件、数据库
- [ ] Python 3.12 与 Node.js 22 可用
- [ ] `sky-xysky` 正常
- [ ] `admin-bridge` 已安装并加载
- [ ] 桥接密钥权限正确
- [ ] `18080` 仅本机监听
- [ ] Admin 的 `settings.json` 未进入 git
- [ ] HTTPS 正常，Session Cookie 为 Secure
- [ ] `/admin/` 和任务页面返回 200
- [ ] `health` 返回正常
- [ ] 新手礼包触发器和开关符合预期
- [ ] `xysky-db-backup.timer` 已启用，存在最近一份 `quick_check=ok` 备份
- [ ] `xysky-db-check.timer` 和 `xysky-db-integrity.timer` 已启用
- [ ] 插件清单与版本已记录
