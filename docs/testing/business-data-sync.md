# 业务数据同步与三节点模拟测试

## 同步拓扑

- 一台 PCIDS 中心服务器配置为 `server`，保存权威 revision。
- 两台或更多 Windows 下位机配置为 `client`。
- 下位机离线期间继续写本地 SQLite；恢复与中心服务器的网络连接后，后台协调器自动先上传再拉取。
- 并发修改同一实体时采用服务器 revision 优先，并在客户端记录 `resolved_server` 冲突。

## 同步范围

- 用户、角色、菜单、权限点、角色权限关系
- 项目成员和 CodeArts 项目连接配置
- 产品/板卡、烧录器配置、脚本
- 烧录和安装任务、履历记录
- GPIO、串口、CAN/CAN FD 等协议测试会话和通信日志

### 工作站履历和审计日志

每次新建的履历使用独立的同步 UUID。服务端在首次接收烧录履历时，将上传连接的对端 IP 写入原有的 `ip_address`。后续编辑备注时保留原地址。安装履历继续使用原有的目标地址或设备号。任务完成写入履历后会唤醒同步协调器，周期扫描负责补传。

登录日志和操作日志通过同一套节点认证单向上传到服务端的 `POST /api/business-sync/v1/audit`。客户端检测到服务端支持上传后，每类每轮最多发送 100 条，使用节点、日志类型、行号和事件时间生成稳定的事件 UUID。服务端在同一事务中写入日志和去重回执。客户端收到整批确认后将发送回执保存在已有的 `business_sync_receipts` 表。未确认的日志保留在原表中，确认前请勿清空日志。审计日志不会随业务拉取下发到其他客户端。应用运行文件和 Windows 事件日志不在范围内。

服务端在登录日志和操作日志原有的“登录地址”列显示上传连接的对端 IP。可用原有搜索框按 IP 检索。既有历史地址保持原值。排查时检查客户端后端日志中的 `business_sync.audit_upload_failed` 以及带有 `sent:` 前缀的发送回执。业务同步的版本号本身不能证明审计日志已送达。

回归测试位于 `backend/tests/test_business_data_sync.py`，覆盖相同用户和制品的两台工作站首次烧录、丢失回执后重传，以及审计日志不进入业务拉取流。

烧录器 `status` 是终端实时探测状态，不在节点之间复制。制品文件内容继续使用现有制品传输链路，业务同步只传业务记录和外键关系。

## Windows 配置

中心服务器的 `<安装目录>\data\repository_download.yaml`：

```yaml
repository_data_sync_enabled: true
repository_data_sync_role: server
repository_data_sync_scheme: https
server_port: 8000
repository_data_sync_interval_seconds: 30
repository_data_sync_batch_size: 100
```

下位机配置：

```yaml
repository_data_sync_enabled: true
repository_data_sync_role: client
repository_data_sync_scheme: https
server_ip: 192.168.1.10
server_port: 8000
repository_data_sync_interval_seconds: 30
repository_data_sync_batch_size: 100
```

所有节点必须在 `<安装目录>\data\agent.json` 中配置相同的高强度共享令牌：

```json
{
  "shared_token": "现场生成的随机令牌"
}
```

CodeArts 配置包含账号凭据。正式网络必须通过 HTTPS 或受保护的反向代理访问同步接口，不应在不可信网络使用明文 HTTP。

Windows 安装版默认在安装目录的 `data` 下读取 `repository_download.yaml` 和
`agent.json`。修改同步角色后重启应用。拟作为中心服务器的节点启动时，会检查配置地址及
`agent-discovery.yaml` 发现网段内可达的 PCIDS 服务。发现已有中心时，桌面会显示
「中心服务器配置冲突」及现有中心的地址，并停止本机启动。跨网段部署时通过
`server_ip` 和 `server_port` 指定中心地址。检查旧版中心也需要使用已配置的地址。

## 三节点模拟

在项目根目录运行：

```powershell
.venv\Scripts\python.exe scripts\simulate_business_sync.py --keep
```

模拟器启动三个独立后端：

- 中心服务器：`127.0.0.1:18100`
- 下位机 A：`127.0.0.1:18101`
- 下位机 B：`127.0.0.1:18102`

模拟器会显式设置 `PCIDS_LICENSE_ENFORCEMENT=0`。正式部署时，服务器与每台下位机都必须分别安装绑定本机的 License；授权状态本身不参与业务数据同步。

每个节点使用独立的数据目录和 SQLite。测试依次验证：

1. 完整业务图从 A 汇聚到服务器并下发到 B。
2. A 停机后修改产品、任务结果并新增 CAN 日志，重启后传播到服务器和 B。
3. A、B 同时离线修改同一脚本，A 先上传，B 的冲突按服务器版本解决并记录。

成功输出中的三个阶段均应为 `passed`：

```json
{
  "status": "passed",
  "phases": [
    {"name": "initial_full_graph", "status": "passed"},
    {"name": "offline_reconnect_propagation", "status": "passed"},
    {"name": "concurrent_server_wins_conflict", "status": "passed", "conflicts": 1}
  ]
}
```

不使用 `--keep` 时，成功后自动删除临时数据库；失败时始终保留数据库、日志和 `report.json` 供排查。

## 状态接口

- `GET /api/business-sync/status`：角色、服务器地址、待同步数、失败数、冲突数和 revision。
- `POST /api/business-sync/trigger`：立即执行一次同步。
- `/api/business-sync/v1/*`：节点间接口，只接受共享 Agent 令牌和同步节点头，不供前端直接调用。
