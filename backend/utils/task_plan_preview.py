"""Describe an execution plan using only validated configuration and metadata."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


Source = Literal["auto", "local", "server", "codearts"]
StepStatus = Literal["ready", "pending", "blocked", "skipped"]


@dataclass(frozen=True)
class ArtifactAvailability:
    local: bool
    server: bool
    codearts: bool

    def available_for(self, source: Source) -> bool:
        return {
            "local": self.local, "server": self.server, "codearts": self.codearts,
            "auto": self.local or self.server or self.codearts,
        }[source]

    def to_dict(self) -> dict[str, bool]:
        return {"local": self.local, "server": self.server, "codearts": self.codearts}


@dataclass(frozen=True)
class PreviewStage:
    code: str
    status: StepStatus
    description: str

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "status": self.status, "description": self.description}


@dataclass(frozen=True)
class PlanMetadata:
    task_type: str
    transport: str
    source: Source
    availability: ArtifactAvailability
    storage_mode: str
    retain_artifact: bool
    verify_integrity: bool
    verify_version: bool
    write_verify: bool
    baseline_available: bool
    firmware_policy: bool
    timeout_seconds: int
    retries: int


SOURCE_LABELS = {"auto": "自动选择", "local": "本地离线副本", "server": "服务端副本", "codearts": "CodeArts"}


def installation_transport(task_type: str, transport: str, os_type: str) -> str:
    if task_type != "os":
        return transport
    return {"harmony": "hdc", "yinghui": "ftp"}.get(os_type, transport)


def _artifact_stage(plan: PlanMetadata) -> PreviewStage:
    if not plan.availability.available_for(plan.source):
        return PreviewStage("artifact", "blocked", f"没有可用于{SOURCE_LABELS[plan.source]}的制品记录。")
    if plan.source == "local" or (plan.source == "auto" and plan.availability.local):
        return PreviewStage("artifact", "ready", "制品存在可用的本地副本。正式预检会读取文件内容。")
    return PreviewStage("artifact", "pending", f"计划使用{SOURCE_LABELS[plan.source]}。正式预检会确认文件可访问。")


def _version_stage(plan: PlanMetadata) -> PreviewStage:
    if not plan.verify_version:
        return PreviewStage("version", "skipped", "未开启版本一致性校验。")
    if not plan.baseline_available:
        return PreviewStage("version", "blocked", "当前制品没有可用于比对的历史成功版本。")
    return PreviewStage("version", "pending", "正式预检将与最近一次成功任务的版本基线比对。")


def _execution_stages(plan: PlanMetadata) -> tuple[PreviewStage, ...]:
    if plan.transport == "hybrid":
        return (
            PreviewStage("prepare_transport", "pending", "准备 TFTP 文件并检查串口配置。"),
            PreviewStage("execute", "pending", "通过 TFTP 下发文件，并由串口推进协同脚本。"),
        )
    if plan.task_type == "os":
        instructions = {
            "ssh": ("检查目标系统的 SSH 登录方式及安装目录。", "通过 SSH 下发制品并执行安装。"),
            "ftp": ("检查翼辉目标的 FTP 登录及目标目录。", "通过 FTP 下发翼辉安装包。"),
            "hdc": ("检查已选择的鸿蒙 HDC 目标。", "通过 HDC 将应用安装到选定设备。"),
        }
        prepare, execute = instructions.get(plan.transport, instructions["ssh"])
        return PreviewStage("prepare_transport", "pending", prepare), PreviewStage("execute", "pending", execute)
    instructions = {
        "agent": ("在 Agent 所在节点复检烧录器和执行环境。", "由 Agent 调用绑定的烧录脚本。"),
        "offline": ("检查离线烧录目标和文件输出位置。", "通过离线烧录适配器执行。"),
        "local": ("复检本机烧录设备及运行环境。", "在本机调用绑定的烧录脚本。"),
    }
    prepare, execute = instructions.get(plan.transport, instructions["local"])
    return PreviewStage("prepare_transport", "pending", prepare), PreviewStage("execute", "pending", execute)


def describe_task_plan(plan: PlanMetadata) -> dict:
    stages = [_artifact_stage(plan)]
    stages.append(PreviewStage(
        "integrity", "pending" if plan.verify_integrity else "skipped",
        "正式预检将对制品明文计算摘要并比对登记值。" if plan.verify_integrity else "未开启制品完整性校验。",
    ))
    stages.append(_version_stage(plan))
    if plan.task_type == "board":
        stages.append(PreviewStage(
            "firmware_address", "pending" if plan.firmware_policy else "skipped",
            "提交和执行前将按板卡规则检查固件占用区间。" if plan.firmware_policy else "板卡尚未配置固件地址规则。",
        ))
    stages.extend(_execution_stages(plan))
    if plan.task_type == "board":
        stages.append(PreviewStage(
            "write_verify", "pending" if plan.write_verify else "skipped",
            "按所选烧录脚本的能力进行写入后校验。" if plan.write_verify else "未开启写入后校验。",
        ))
    cleanup_text = (
        "本次下载的制品副本按任务配置留存，执行工作文件在收尾时清理。" if plan.retain_artifact
        else "收尾时清理本次临时下载的副本和执行工作文件。"
    )
    stages.append(PreviewStage("record", "pending", "记录执行结果和履历。"))
    stages.append(PreviewStage("cleanup", "pending", cleanup_text))
    return {
        "task_type": plan.task_type,
        "transport": plan.transport,
        "source": plan.source,
        "availability": plan.availability.to_dict(),
        "storage_mode": plan.storage_mode,
        "retain_artifact": plan.retain_artifact,
        "timeout_seconds": plan.timeout_seconds,
        "retries": plan.retries,
        "blocked_count": sum(stage.status == "blocked" for stage in stages),
        "stages": [stage.to_dict() for stage in stages],
    }
