"""Inspect saved script bindings without acquiring devices or evaluating script text."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import json
from typing import Iterable

from backend.utils.script_binding import (
    ScriptBindingError,
    association_token_matches,
    evaluate_script_binding,
    runtime_association_tokens,
)


DEFAULT_CONFIG_REVIEW_LIMIT = 64 * 1024
SCRIPT_LANGUAGES = frozenset({"python", "shell", "powershell", "tcl", "nodejs", "bat"})
SCRIPT_TASK_TYPES = frozenset({"board", "os", "hybrid"})
BINDING_MESSAGES = {
    "unregistered_burner_model": "绑定包含设备目录未登记的型号。",
    "unsupported_config_fields": "默认参数包含关联设备型号不支持的字段。",
    "invalid_option_list": "默认参数的可选项需要使用数组。",
    "empty_option_list": "默认参数的可选项数组为空。",
    "default_not_scalar": "有关联选项的默认参数需要使用单个值。",
    "default_outside_options": "有关联选项的默认值超出可选范围。",
}


@dataclass(frozen=True)
class ScriptReviewInput:
    id: int
    name: str
    language: str
    content: str
    task_type: str
    is_system: bool
    status: int
    associated_board: str | None
    associated_burner: str | None
    ide: str | None
    default_config: str | None


@dataclass(frozen=True)
class ReviewIssue:
    code: str
    severity: str
    field: str
    message: str
    binding: str | None = None

    def to_dict(self) -> dict:
        return {"code": self.code, "severity": self.severity, "field": self.field,
                "message": self.message, "binding": self.binding}


@dataclass(frozen=True)
class BurnerReviewEntry:
    identifiers: tuple[str | None, ...]
    enabled: bool


@dataclass
class ScriptReviewCatalog:
    boards: tuple[tuple[str | None, ...], ...] | None
    burners: tuple[BurnerReviewEntry, ...] | None
    ide_names: frozenset[str]
    board_matches: dict[str, int] = field(default_factory=dict, init=False)
    burner_matches: dict[str, tuple[int, int]] = field(default_factory=dict, init=False)

    def count_boards(self, token: str) -> int | None:
        if self.boards is None:
            return None
        if token not in self.board_matches:
            self.board_matches[token] = sum(association_token_matches(token, board) for board in self.boards)
        return self.board_matches[token]

    def count_burners(self, token: str) -> tuple[int, int] | None:
        if self.burners is None:
            return None
        if token not in self.burner_matches:
            matched = [burner for burner in self.burners if association_token_matches(token, burner.identifiers)]
            self.burner_matches[token] = len(matched), sum(burner.enabled for burner in matched)
        return self.burner_matches[token]


def _inspect_association_tokens(
    raw: str | None,
    field_name: str,
    is_system: bool,
    issues: list[ReviewIssue],
) -> tuple[str, ...]:
    tokens = runtime_association_tokens(raw)
    if not tokens:
        issues.append(ReviewIssue("missing_binding", "warning" if is_system else "error", field_name, "此板卡烧录脚本未维护关联项。"))
        return ()
    unique = {}
    for token in tokens:
        key = token.casefold()
        if key in unique:
            issues.append(ReviewIssue("duplicate_binding", "warning", field_name, "同一关联项重复登记。", token))
        else:
            unique[key] = token
    return tuple(unique.values())


def _inspect_board_bindings(script: ScriptReviewInput, catalog: ScriptReviewCatalog, issues: list[ReviewIssue]) -> list[dict]:
    rows = []
    for token in _inspect_association_tokens(script.associated_board, "associated_board", script.is_system, issues):
        count = catalog.count_boards(token)
        if count == 0:
            issues.append(ReviewIssue("board_not_found", "error", "associated_board", "未找到符合该绑定的已登记板卡。", token))
        rows.append({"binding": token, "matched": count})
    return rows


def _inspect_burner_bindings(script: ScriptReviewInput, catalog: ScriptReviewCatalog, issues: list[ReviewIssue]) -> list[dict]:
    rows = []
    for token in _inspect_association_tokens(script.associated_burner, "associated_burner", script.is_system, issues):
        counts = catalog.count_burners(token)
        matched, enabled = counts if counts is not None else (None, None)
        if matched == 0:
            issues.append(ReviewIssue("burner_not_registered", "warning", "associated_burner", "当前设备台账没有匹配的实例。", token))
        elif matched is not None and enabled == 0:
            issues.append(ReviewIssue("burners_all_disabled", "warning", "associated_burner", "匹配的设备实例均处于禁用状态。", token))
        rows.append({"binding": token, "matched": matched, "enabled": enabled})
    return rows


def _read_default_config(raw: str | None, issues: list[ReviewIssue]) -> tuple[dict | None, str]:
    if raw is None or raw == "":
        return None, "missing"
    if len(raw) > DEFAULT_CONFIG_REVIEW_LIMIT:
        issues.append(ReviewIssue("config_review_limit", "warning", "default_config_json", "参数内容较长，本次跳过 JSON 复核。"))
        return None, "skipped"

    duplicate_total = 0

    def load_object(pairs):
        nonlocal duplicate_total
        result = dict(pairs)
        duplicate_total += len(pairs) - len(result)
        return result

    def reject_constant(_value):
        raise ValueError("non-JSON number")

    try:
        resolved = json.loads(raw, object_pairs_hook=load_object, parse_constant=reject_constant)
    except (ValueError, RecursionError):
        issues.append(ReviewIssue("invalid_config_json", "error", "default_config_json", "默认参数不是有效的 JSON。"))
        return None, "invalid"
    if not isinstance(resolved, dict):
        issues.append(ReviewIssue("config_not_object", "error", "default_config_json", "默认参数顶层需要使用 JSON 对象。"))
        return None, "invalid"
    if duplicate_total:
        issues.append(ReviewIssue("config_duplicate_keys", "warning", "default_config_json", f"默认参数存在 {duplicate_total} 处重复的键。"))
    return resolved, "valid"


def inspect_saved_script(script: ScriptReviewInput, catalog: ScriptReviewCatalog) -> dict:
    issues: list[ReviewIssue] = []
    if not script.content.strip():
        issues.append(ReviewIssue("empty_script", "error", "content", "脚本正文为空。"))
    if script.language not in SCRIPT_LANGUAGES:
        issues.append(ReviewIssue("unrecognized_language", "warning", "type", "脚本类型不在现有编辑器的语言列表中。"))
    if script.task_type not in SCRIPT_TASK_TYPES:
        issues.append(ReviewIssue("unrecognized_task_type", "error", "task_type", "任务用途超出板卡烧录、操作系统安装和混合协同。"))
    if script.status == 2:
        issues.append(ReviewIssue("script_disabled", "warning", "status", "脚本已禁用。"))

    ide = (script.ide or "").strip()
    if ide and ide.casefold() not in catalog.ide_names:
        issues.append(ReviewIssue("ide_not_registered", "warning", "associated_ide", "关联 IDE 在现有目录中未找到。", ide))

    boards = []
    burners = []
    config, config_state = _read_default_config(script.default_config, issues)
    if script.task_type == "board":
        boards = _inspect_board_bindings(script, catalog, issues)
        burners = _inspect_burner_bindings(script, catalog, issues)
        try:
            evaluate_script_binding(script.task_type, script.associated_burner, config)
        except ScriptBindingError as exc:
            field_name = "associated_burner" if exc.code == "unregistered_burner_model" else "default_config_json"
            issues.append(ReviewIssue(exc.code, "error", field_name, BINDING_MESSAGES[exc.code]))

    counts = Counter(issue.severity for issue in issues)
    needs_catalog = script.task_type == "board" and (catalog.boards is None or catalog.burners is None)
    status = "issues" if counts["error"] else "review" if counts["warning"] or needs_catalog else "clear"
    return {
        "id": script.id,
        "name": script.name,
        "task_type": script.task_type,
        "script_source": "system" if script.is_system else "custom",
        "status": status,
        "config_state": config_state,
        "boards": boards,
        "burners": burners,
        "error_count": counts["error"],
        "warning_count": counts["warning"],
        "issues": [issue.to_dict() for issue in issues],
    }


def summarize_script_reviews(rows: Iterable[dict]) -> dict[str, int]:
    counts = Counter(row["status"] for row in rows)
    return {status: counts[status] for status in ("clear", "review", "issues")}
