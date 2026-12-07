# 自研功能扩展记录

本轮按任务诊断、固件诊断和交付复验三条线接入功能。规模基线使用上一轮审计的 82,442 行源码候选，目标为 206,105 行。历史审计统计使用非空物理行，包含注释。评审自研率以评审方复测结果为准。

| 方向 | 已接入功能 | 使用入口 |
| --- | --- | --- |
| 核心任务 | 查询最近一次持久化执行阶段和 Agent 停止确认状态 | `GET /api/tasks/{id}/checkpoint`，沿用任务查看权限及数据范围 |
| 固件诊断 | 对 HEX、ELF、AXF 或 BIN 输出占用地址及分块 SHA-256 | `python3 scripts/inspect-firmware.py firmware.hex`，BIN 另传 `--address` |
| 交付复验 | 比较交付目录新增、缺失或内容变化的文件 | `python3 scripts/delivery-manifest.py create release-path manifest.json`，复验改用 `verify` |

任务检查点提供最近观测阶段。任务状态仍以任务数据库为准，恢复设备操作沿用已有人工复检流程。交付复验需要使用可信渠道保管的清单。
