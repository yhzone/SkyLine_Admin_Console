# SkyLine Admin Console 2.18.0Preview

## 发布定位

本预览版适配官方 XYSky `v1.1.5-rc15`，同步客户端 `0.35.6.0.1.6`。

## XYSky rc15 适配

- 适配 rc15 UDP 配置变化。
- 增加 QWD Bearer API Token 配置说明和运行时兼容处理。
- XYSky `udp.apiToken` 与 QWD `http.api_token` 使用同一 Token。
- 验证无 Token 的 `/allocate` 请求返回 401，带有效 Token 的请求正常分配房间。
- rc15 新增的好友关注接口交由 XYSky 原生账号服务处理。
- rc15 仍未提供客户端 `set_friend_soft_delete` 原生处理器，保留 `friend-soft-delete` 1.3.0 兼容插件；该插件通过官方 `friendshipRepository` 双向软删除/恢复好友。
- 数据库迁移验证通过，无待执行迁移。

## 后台新增与改进

- 玩家中心新增在线时长统计：今日、近 7 天、近 30 天、累计、人均在线时长。
- 在线时长页面新增近 14 天在线时长趋势、在线人数趋势、近 7 天时段分布和玩家明细。
- 在线时长统计支持历史连接日志回填、服务重启边界处理、重连会话合并和跨连接去重。
- 节点管理新增 QWD 分配策略：默认自动、仅主服务器、仅子服务器。
- 切换单一服务器时，QWD 将其他服务器在线玩家迁移到目标服务器房间，并显示迁移结果。
- 节点分配摘要改为响应式可换行布局。

## 兼容性与安全

- 业务写入继续优先走 XYSky 官方 Repository/API。
- 生产环境不提交数据库、玩家数据、桥接密钥、QWD Token、TLS 私钥或管理员密码。
- 升级前请备份 XYSky 二进制、签名文件、配置、插件、数据库、QWD 配置与 systemd 单元。

## 验证结果

- rc15 官方 Linux x64 包 SHA-256：`72afa030ce6c200de9d53d713a1c335ab6c568775411135fdf63f616dbdc9906`
- 包内二进制 SHA-256 与官方 `.sig` 文件一致。
- `sky-xysky`、`xysky-qwd`、`xysky-admin` 均正常运行。
- QWD 健康：40/40 节点。
- 管理后台页面、好友关系查询、在线时长统计、节点管理和任务活动页面验证通过。

## 已知事项

- `set_friend_soft_delete` 由兼容插件处理，因为 rc15 未提供该原生路由。
