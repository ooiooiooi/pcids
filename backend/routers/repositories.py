from __future__ import annotations

"""
制品仓库路由
"""
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Body, Query, Request
from fastapi import Response as FastAPIResponse
import asyncio
import ast
import base64
import errno
import html
import ntpath
import os
import shutil
import threading
import uuid
import hashlib
import json
import logging
import posixpath
import re
import shlex
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from sqlalchemy import and_, case, func, or_, text
from sqlalchemy.orm import Session
from typing import Literal, Optional, Sequence
from starlette.background import BackgroundTask
from starlette.responses import FileResponse, StreamingResponse
from backend.utils.db import SessionLocal, get_db, ensure_schema
from backend.utils.datetime_utils import database_time_to_local
from backend.models.user import User
from backend.models import (
    BusinessSyncCursor,
    Repository,
    RepositorySyncChange,
    RepositorySyncCursor,
    RepositorySyncInstance,
    RepositorySyncJob,
    RepositorySyncLease,
    RepositorySyncPeer,
    RepositorySyncReceipt,
    RepositorySyncState,
)
from backend.models.log import Record
from backend.models.repository import RepositoryProjectMember, RepositoryProjectSetting
from backend.models.task import BurningTask, TaskStatus
from backend.schemas import RepositoryCreate, RepositoryUpdate, Response
from backend.routers.auth import get_current_user
from backend.utils.permission import require_any_permission, require_catalog_permission, require_permission
from backend.utils.artifact_crypto import (
    ArtifactDecryptionError,
    ArtifactEncryptionError,
    ArtifactKeyValidationError,
    ArtifactPermissionDeniedError,
    ArtifactSecurityError,
    build_encrypted_artifact_path,
    compute_decrypted_artifact_hashes,
    iter_decrypted_artifact,
    store_encrypted_artifact,
)
from backend.utils.deployment_readiness import build_windows_deployment_readiness
from backend.utils.ssh_client import SSHClientSession, remote_shell_command
from backend.utils.text_normalization import normalize_text, normalize_text_payload
from backend.utils.app_paths import get_app_data_root, get_repository_download_root_path, get_upload_root
from backend.utils.license_manager import get_license_status
from backend.utils.repository_download_progress import (
    DownloadProgress,
    DownloadProgressAlreadyTracked,
    get_download_progress,
    track_download,
)
from backend.utils.repository_data_sync import (
    build_repository_sync_headers,
    get_repository_sync_node_id,
    get_repository_sync_server_epoch,
    normalize_repository_data_sync_config,
    require_repository_sync_request,
)
from backend.utils.repository_sync_identity import (
    generate_codearts_repository_sync_uuid,
    generate_repository_sync_uuid,
)

router = APIRouter()
logger = logging.getLogger(__name__)
_SENSITIVE_LOG_KEYS = {"password", "token", "server_password", "authorization", "download_password"}
_REPOSITORY_DOWNLOAD_CONFIG_PATH = Path(__file__).resolve().parents[1] / "config" / "repository_download.json"
_REPOSITORY_DOWNLOAD_INTRANET_CONFIG_PATH = _REPOSITORY_DOWNLOAD_CONFIG_PATH.with_name("repository_download.intranet.json")
_REPOSITORY_DOWNLOAD_YAML_ENV = "PCIDS_REPOSITORY_DOWNLOAD_CONFIG"
_DEFAULT_CODEARTS_PROJECT_LIST_PATHS = ["/devreposerver/v5/files/list", "/DevRepoServer/v5/files/list"]
_DEFAULT_CODEARTS_TREE_LIST_PATHS = ["/devreposerver/v5/files/list", "/DevRepoServer/v5/files/list"]
_DEFAULT_CODEARTS_VERSION_PATHS = [
    "/devreposerver/v5/{project_id}/files/version",
    "/DevRepoServer/v5/{project_id}/files/version",
]
_DEFAULT_CODEARTS_RELEASE_FILES_PATHS = [
    "/v2/{project_id}/release/files?{query}",
]
_DEFAULT_CODEARTS_RELEASE_FILE_PATHS = [
    "/v2/{project_id}/release/file?{query}",
]
_DEFAULT_CODEARTS_FILE_INFO_PATHS = [
    "/devreposerver/v5/files/info?{query}",
    "/DevRepoServer/v5/files/info?{query}",
]
_CODEARTS_REPOSITORY_MODE_RELEASE = "release"
_CODEARTS_REPOSITORY_MODE_PRIVATE = "private"
_CODEARTS_PRIVATE_SOURCE_WEB = "web"
_DEFAULT_CODEARTS_RELEASE_IAM_URL = "https://iam.{region}.myhuaweicloud.com/v3/auth/tokens"
_DEFAULT_CODEARTS_RELEASE_BASE_URL = "https://cloudartifacts-ext.{region}.myhuaweicloud.com"
_DEFAULT_CODEARTS_DEVOPS_URL = "https://devops.cn-cq-1.cqcloud.cwgy.com"

def _sanitize_log_url(value) -> str:
    text = str(value or "").strip()
    if not re.match(r"^https?://", text, re.I):
        return text
    try:
        parsed = urllib.parse.urlsplit(text)
        host = parsed.hostname or ""
        if parsed.port:
            host = f"{host}:{parsed.port}"
        return urllib.parse.urlunsplit((parsed.scheme, host, parsed.path, "", ""))
    except Exception:
        return re.sub(r"([?#]).*$", "", text)


def _sanitize_log_text(value: str) -> str:
    def replace_url(match: re.Match) -> str:
        raw = match.group(0)
        trailing = ""
        while raw and raw[-1] in ".,;)]}":
            trailing = raw[-1] + trailing
            raw = raw[:-1]
        return _sanitize_log_url(raw) + trailing

    return re.sub(r"https?://[^\s\"'<>]+", replace_url, str(value or ""), flags=re.I)


def _sanitize_log_data(value):
    if isinstance(value, dict):
        sanitized = {}
        for k, v in value.items():
            key = str(k).lower()
            if key in _SENSITIVE_LOG_KEYS:
                sanitized[k] = "***"
            elif isinstance(v, str) and (
                key in {"url", "uri", "download_uri", "requested_url", "final_url", "repository_url"}
                or key.endswith("_url")
                or key.endswith("_uri")
            ):
                sanitized[k] = _sanitize_log_url(v)
            else:
                sanitized[k] = _sanitize_log_data(v)
        return sanitized
    if isinstance(value, list):
        return [_sanitize_log_data(v) for v in value]
    if isinstance(value, tuple):
        return tuple(_sanitize_log_data(v) for v in value)
    if isinstance(value, str):
        return _sanitize_log_text(value)
    return value


def _report_codearts_debug_event(hypothesis_id: str, message: str, data: dict) -> None:
    # #region debug-point A:codearts-sync-report
    try:
        import urllib.request

        env_path = ".dbg/codearts-sync-500.env"
        debug_server_url = "http://127.0.0.1:7777/event"
        session_id = "codearts-sync-500"
        try:
            with open(env_path, "r", encoding="utf-8") as env_file:
                env_content = env_file.read()
            debug_server_url = next(
                (line.split("=", 1)[1] for line in env_content.split("\n") if line.startswith("DEBUG_SERVER_URL=")),
                debug_server_url,
            )
            session_id = next(
                (line.split("=", 1)[1] for line in env_content.split("\n") if line.startswith("DEBUG_SESSION_ID=")),
                session_id,
            )
        except Exception:
            pass

        payload = {
            "sessionId": session_id,
            "runId": "pre-fix",
            "hypothesisId": hypothesis_id,
            "location": "backend/routers/repositories.py:sync_codearts_project",
            "msg": message,
            "data": _sanitize_log_data(data),
            "ts": int(datetime.now().timestamp() * 1000),
        }
        request = urllib.request.Request(
            debug_server_url,
            data=json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        urllib.request.urlopen(request, timeout=1).read()
    except Exception:
        pass
    # #endregion


def _get_external_repository_config_path() -> Path:
    configured = str(os.environ.get(_REPOSITORY_DOWNLOAD_YAML_ENV) or "").strip()
    if configured:
        return Path(configured).expanduser()
    return get_app_data_root() / "repository_download.yaml"


def _strip_yaml_comment(text: str) -> str:
    in_single = False
    in_double = False
    escaped = False
    result: list[str] = []
    for char in text:
        if char == "\\" and not escaped:
            escaped = True
            result.append(char)
            continue
        if char == "'" and not in_double and not escaped:
            in_single = not in_single
        elif char == '"' and not in_single and not escaped:
            in_double = not in_double
        elif char == "#" and not in_single and not in_double:
            break
        result.append(char)
        escaped = False
    return "".join(result).rstrip()


def _parse_simple_yaml_scalar(raw_value: str):
    text = _strip_yaml_comment(str(raw_value or "").strip())
    if text == "":
        return ""
    lowered = text.lower()
    if lowered in {"true", "false"}:
        return lowered == "true"
    if lowered in {"null", "none", "~"}:
        return None
    if re.fullmatch(r"-?\d+", text):
        try:
            return int(text)
        except Exception:
            return text
    if re.fullmatch(r"-?\d+\.\d+", text):
        try:
            return float(text)
        except Exception:
            return text
    if (text.startswith('"') and text.endswith('"')) or (text.startswith("'") and text.endswith("'")):
        try:
            return ast.literal_eval(text)
        except Exception:
            return text[1:-1]
    return text


def _load_simple_yaml_config(text: str) -> dict:
    data: dict = {}
    current_list_key: Optional[str] = None
    for raw_line in str(text or "").splitlines():
        if not raw_line.strip():
            continue
        stripped = raw_line.lstrip()
        if stripped.startswith("#"):
            continue
        indent = len(raw_line) - len(stripped)
        if stripped.startswith("- "):
            if current_list_key:
                data.setdefault(current_list_key, []).append(_parse_simple_yaml_scalar(stripped[2:]))
            continue
        current_list_key = None
        if ":" not in stripped or indent != 0:
            continue
        key, value = stripped.split(":", 1)
        key = key.strip()
        if not key:
            continue
        if value.strip() == "":
            data[key] = []
            current_list_key = key
            continue
        data[key] = _parse_simple_yaml_scalar(value)
    return data


def _format_yaml_scalar(value) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value)
    if text == "":
        return '""'
    if re.fullmatch(r"[A-Za-z0-9_./:\\-]+", text):
        return text
    escaped = text.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _dump_simple_yaml_config(data: dict) -> str:
    lines = [
        "# PCIDS repository download config",
        "# 外置配置优先；修改此文件后重启后端生效",
    ]
    for key, value in data.items():
        if isinstance(value, list):
            lines.append(f"{key}:")
            for item in value:
                lines.append(f"  - {_format_yaml_scalar(item)}")
        else:
            lines.append(f"{key}: {_format_yaml_scalar(value)}")
    return "\n".join(lines) + "\n"


def _current_user_log_context(current_user: Optional[User]) -> dict:
    if not current_user:
        return {}
    return {
        "user_id": getattr(current_user, "id", None),
        "username": getattr(current_user, "username", None),
    }


def _log_event(event: str, level: str = "info", **kwargs) -> None:
    payload = _sanitize_log_data(kwargs)
    log_fn = getattr(logger, level, logger.info)
    log_fn("%s | %s", event, json.dumps(payload, ensure_ascii=False, default=str))


_SYNC_JOB_PENDING = "pending"
_SYNC_JOB_RUNNING = "running"
_SYNC_JOB_SUCCESS = "success"
_SYNC_JOB_FAILED = "failed"
_SYNC_CHANGE_PENDING = "pending"
_SYNC_CHANGE_SYNCED = "synced"
_SYNC_CHANGE_RESOLVED_SERVER = "resolved_server"
_SYNC_CHANGE_FAILED = "failed"
_SYNC_CHANGE_UPSERT = "upsert"
_SYNC_CHANGE_DELETE_SERVER = "delete_server"
_SYNC_PROJECT_DELETE_PENDING_FIELD = "_data_sync_project_delete_pending"
_CODEARTS_INITIAL_SYNC_CREATOR = "_initial_sync_creator"
_SYNC_RUNTIME_LOCK = threading.Lock()
_SYNC_RUNNING_PROJECTS: set[str] = set()
_SYNC_LAST_LAUNCH_MONOTONIC: dict[str, float] = {}
_SYNC_CODEARTS_ONLINE_PROJECTS: set[str] = set()
_SYNC_MONITOR_WAKE_EVENT: Optional[asyncio.Event] = None
_SYNC_MONITOR_ERROR_LOGGED_AT: dict[str, float] = {}
_SYNC_PROTOCOL_VERSION = 1
_SYNC_LEASE_SECONDS = 10 * 60


def _get_int_env(name: str, default: int, *, minimum: int = 0) -> int:
    try:
        return max(minimum, int(os.environ.get(name, str(default)) or default))
    except Exception:
        return default


_SYNC_AUTO_BATCH_LIMIT = _get_int_env("PCIDS_REPOSITORY_AUTO_SYNC_BATCH_LIMIT", 500, minimum=1)
_SYNC_AUTO_TRIGGER_COOLDOWN_SECONDS = _get_int_env("PCIDS_REPOSITORY_AUTO_SYNC_TRIGGER_COOLDOWN_SECONDS", 10, minimum=0)


def _is_repository_auto_sync_running(project_key: str) -> bool:
    with _SYNC_RUNTIME_LOCK:
        return project_key in _SYNC_RUNNING_PROJECTS


def _mark_repository_auto_sync_launched(project_key: str) -> None:
    with _SYNC_RUNTIME_LOCK:
        _SYNC_LAST_LAUNCH_MONOTONIC[project_key] = time.monotonic()


def _repository_auto_sync_recently_launched(project_key: str) -> bool:
    if _SYNC_AUTO_TRIGGER_COOLDOWN_SECONDS <= 0:
        return False
    with _SYNC_RUNTIME_LOCK:
        launched_at = _SYNC_LAST_LAUNCH_MONOTONIC.get(project_key)
    return launched_at is not None and time.monotonic() - launched_at < _SYNC_AUTO_TRIGGER_COOLDOWN_SECONDS


def _normalize_sync_datetime(value: Optional[datetime]) -> Optional[str]:
    if not value:
        return None
    return value.replace(microsecond=0).isoformat()


def _ensure_repository_sync_uuid(repo: Repository) -> str:
    current = str(getattr(repo, "sync_uuid", "") or "").strip()
    if current:
        return current
    project_key = str(getattr(repo, "project_key", "") or "").strip()
    download_uri = str(getattr(repo, "download_uri", "") or "").strip()
    display_path = str(getattr(repo, "display_path", "") or getattr(repo, "description", "") or "").strip()
    name = str(getattr(repo, "name", "") or "").strip()
    repo.sync_uuid = generate_repository_sync_uuid(
        project_key=project_key,
        display_path=display_path,
        download_uri=download_uri,
        name=name,
    )
    return str(repo.sync_uuid)


def _normalize_project_sync_key(project_key: Optional[str]) -> str:
    value = str(project_key or "").strip()
    if not value.startswith("proj_"):
        raise HTTPException(status_code=400, detail="当前未选择有效的仓库项目")
    return value


def _get_or_create_project_setting(db: Session, project_key: str) -> RepositoryProjectSetting:
    setting = db.query(RepositoryProjectSetting).filter(RepositoryProjectSetting.project_key == project_key).first()
    if setting:
        return setting
    setting = RepositoryProjectSetting(project_key=project_key)
    db.add(setting)
    db.flush()
    return setting


def _load_project_auto_sync_state(setting: Optional[RepositoryProjectSetting]) -> dict:
    state = _safe_json_loads(getattr(setting, "auto_sync_state_json", None)) if setting else {}
    entries = state.get("entries")
    if not isinstance(entries, dict):
        entries = {}
    revision = state.get("revision")
    try:
        revision_value = int(revision or 0)
    except Exception:
        revision_value = 0
    return {"revision": revision_value, "entries": entries}


def _save_project_auto_sync_state(setting: RepositoryProjectSetting, state: dict) -> None:
    normalized = {
        "revision": int(state.get("revision") or 0),
        "entries": state.get("entries") if isinstance(state.get("entries"), dict) else {},
    }
    setting.auto_sync_state_json = json.dumps(normalized, ensure_ascii=False)


def _sync_state_payload(state_row: Optional[RepositorySyncState]) -> dict:
    if not state_row:
        return {}
    raw_payload = _safe_json_loads(getattr(state_row, "payload_json", None))
    sync_uuid = str(getattr(state_row, "sync_uuid", "") or raw_payload.get("sync_uuid") or "").strip()
    project_key = str(getattr(state_row, "project_key", "") or raw_payload.get("project_key") or "").strip()
    # Legacy snapshots used to contain database-local user IDs.  Those IDs have
    # no meaning on another PCIDS instance and can violate its users FK.
    payload = _canonical_repository_sync_payload(
        raw_payload,
        project_key=project_key,
        sync_uuid=sync_uuid,
    )
    payload["deleted"] = bool(getattr(state_row, "deleted", False))
    return payload


def _parse_sync_state_source_updated_at(payload: dict, fallback: Optional[datetime] = None) -> Optional[datetime]:
    return _parse_sync_timestamp(payload.get("updated_at")) or fallback


def _get_project_sync_state_revision(db: Session, project_key: str) -> int:
    row = (
        db.query(RepositorySyncState.revision)
        .filter(RepositorySyncState.project_key == project_key)
        .order_by(RepositorySyncState.revision.desc())
        .first()
    )
    try:
        return int(row[0] or 0) if row else 0
    except Exception:
        return 0


def _migrate_legacy_auto_sync_state(db: Session, setting: Optional[RepositoryProjectSetting], project_key: str) -> int:
    legacy = _load_project_auto_sync_state(setting)
    entries = legacy.get("entries") if isinstance(legacy.get("entries"), dict) else {}
    if not entries:
        return 0
    existing_count = db.query(RepositorySyncState).filter(RepositorySyncState.project_key == project_key).count()
    if existing_count > 0:
        return 0
    revision = int(legacy.get("revision") or 0)
    migrated_count = 0
    valid_entries = [
        (sync_uuid, entry)
        for sync_uuid, entry in entries.items()
        if isinstance(entry, dict) and str(sync_uuid or entry.get("sync_uuid") or "").strip()
    ]
    next_revision = max(
        _get_project_sync_state_revision(db, project_key),
        max(revision - len(valid_entries), 0),
    )
    for sync_uuid, entry in valid_entries:
        normalized_uuid = str(sync_uuid or entry.get("sync_uuid") or "").strip()
        next_revision += 1
        payload = _canonical_repository_sync_payload(
            entry,
            project_key=project_key,
            sync_uuid=normalized_uuid,
        )
        payload["deleted"] = bool(entry.get("deleted"))
        state_row = RepositorySyncState(
            project_key=project_key,
            sync_uuid=normalized_uuid,
            revision=next_revision,
            deleted=bool(payload.get("deleted")),
            payload_json=json.dumps(payload, ensure_ascii=False),
            source_updated_at=_parse_sync_state_source_updated_at(payload),
        )
        db.add(state_row)
        migrated_count += 1
    if migrated_count:
        cursor = (
            db.query(RepositorySyncCursor)
            .filter(RepositorySyncCursor.project_key == project_key)
            .first()
        )
        if not cursor:
            cursor = RepositorySyncCursor(project_key=project_key, current_revision=next_revision)
        else:
            cursor.current_revision = max(int(cursor.current_revision or 0), next_revision)
        db.add(cursor)
    return migrated_count


def _upsert_repository_sync_state(
    db: Session,
    *,
    project_key: str,
    sync_uuid: str,
    payload: dict,
    deleted: bool,
    revision: int,
    source_updated_at: Optional[datetime],
    applied_change_id: Optional[int],
    updated_by_job_id: Optional[int],
) -> RepositorySyncState:
    state_row = (
        db.query(RepositorySyncState)
        .filter(
            RepositorySyncState.project_key == project_key,
            RepositorySyncState.sync_uuid == sync_uuid,
        )
        .first()
    )
    if not state_row:
        state_row = RepositorySyncState(project_key=project_key, sync_uuid=sync_uuid)
    normalized_payload = dict(payload or {})
    normalized_payload["sync_uuid"] = sync_uuid
    normalized_payload["project_key"] = project_key
    normalized_payload["deleted"] = bool(deleted)
    state_row.revision = revision
    state_row.deleted = bool(deleted)
    state_row.payload_json = json.dumps(normalized_payload, ensure_ascii=False)
    state_row.source_updated_at = source_updated_at
    state_row.applied_change_id = applied_change_id
    state_row.updated_by_job_id = updated_by_job_id
    db.add(state_row)
    return state_row


def _build_repository_sync_payload(repo: Repository) -> dict:
    file_detail = _safe_json_loads(getattr(repo, "file_detail_json", None))
    location_state = _get_repository_location_state(repo, file_detail)
    image_reference = (
        {"repository_reference_sha256": file_detail.get("repository_reference_sha256")}
        if str(repo.name or "").lower().endswith(".img") else {}
    )
    return {
        **image_reference,
        "sync_uuid": _ensure_repository_sync_uuid(repo),
        "project_key": str(getattr(repo, "project_key", "") or "").strip(),
        "name": str(getattr(repo, "name", "") or "").strip(),
        "repo_id": str(getattr(repo, "repo_id", "") or "").strip() or None,
        "tenant": str(getattr(repo, "tenant", "") or "").strip() or None,
        "description": str(getattr(repo, "description", "") or "").strip() or None,
        "version": str(getattr(repo, "version", "") or "").strip() or None,
        "size": getattr(repo, "size", None),
        "md5": str(getattr(repo, "md5", "") or "").strip() or None,
        "sha256": str(getattr(repo, "sha256", "") or "").strip() or None,
        "source_type": str(getattr(repo, "source_type", "") or "").strip() or None,
        "remote_repo_id": str(getattr(repo, "remote_repo_id", "") or "").strip() or None,
        "display_path": str(getattr(repo, "display_path", "") or "").strip() or None,
        "download_uri": str(getattr(repo, "download_uri", "") or "").strip() or None,
        "repo_detail": _safe_json_loads(getattr(repo, "repo_detail_json", None)),
        "server_exists": bool(location_state.get("server_exists")),
        "server_path": str(location_state.get("server_path") or "").strip() or None,
        "server_target": str(location_state.get("server_target") or "").strip() or None,
        "remote_downloadable": bool(location_state.get("remote_downloadable")),
        "created_by_user_id": getattr(repo, "created_by_user_id", None),
        "updated_at": _normalize_sync_datetime(getattr(repo, "updated_at", None) or getattr(repo, "created_at", None)),
    }


def _record_repository_sync_change(
    db: Session,
    *,
    project_key: Optional[str],
    repo_db_id: Optional[int],
    repo_sync_uuid: Optional[str],
    payload: Optional[dict],
    change_type: str,
    current_user: Optional[User],
    source: str = "local",
) -> Optional[RepositorySyncChange]:
    normalized_project_key = str(project_key or "").strip()
    normalized_sync_uuid = str(repo_sync_uuid or "").strip()
    if not normalized_project_key or not normalized_sync_uuid:
        return None
    state_row = (
        db.query(RepositorySyncState)
        .filter(
            RepositorySyncState.project_key == normalized_project_key,
            RepositorySyncState.sync_uuid == normalized_sync_uuid,
        )
        .first()
    )
    previous_change = (
        db.query(RepositorySyncChange.change_uuid)
        .filter(
            RepositorySyncChange.project_key == normalized_project_key,
            RepositorySyncChange.repo_sync_uuid == normalized_sync_uuid,
            RepositorySyncChange.change_uuid.isnot(None),
        )
        .order_by(RepositorySyncChange.id.desc())
        .first()
    )
    canonical_payload = _canonical_repository_sync_payload(
        payload,
        project_key=normalized_project_key,
        sync_uuid=normalized_sync_uuid,
    )
    canonical_payload["deleted"] = change_type == _SYNC_CHANGE_DELETE_SERVER
    if change_type == _SYNC_CHANGE_DELETE_SERVER:
        canonical_payload.update(
            {
                "download_uri": None,
                "server_exists": False,
                "server_path": None,
                "server_target": None,
                "remote_downloadable": False,
            }
        )
    change = RepositorySyncChange(
        change_uuid=uuid.uuid4().hex,
        parent_change_uuid=(
            str(previous_change[0]).strip()
            if previous_change and str(previous_change[0] or "").strip()
            else None
        ),
        project_key=normalized_project_key,
        repo_db_id=repo_db_id,
        repo_sync_uuid=normalized_sync_uuid,
        base_revision=int(getattr(state_row, "revision", 0) or 0),
        change_type=change_type,
        status=_SYNC_CHANGE_PENDING,
        source=source,
        payload_json=json.dumps(canonical_payload, ensure_ascii=False),
        payload_hash=_repository_sync_payload_hash(canonical_payload),
        origin_node_id=get_repository_sync_node_id(),
        created_by_user_id=getattr(current_user, "id", None),
    )
    db.add(change)
    # The caller owns the transaction.  The repository mutation and its outbox
    # row must either commit together or both roll back.
    db.flush()
    return change


def _record_repository_sync_change_for_repo(
    db: Session,
    repo: Repository,
    *,
    change_type: str,
    current_user: Optional[User],
    source: str = "local",
) -> Optional[RepositorySyncChange]:
    sync_uuid = _ensure_repository_sync_uuid(repo)
    db.add(repo)
    db.flush()
    return _record_repository_sync_change(
        db,
        project_key=getattr(repo, "project_key", None),
        repo_db_id=getattr(repo, "id", None),
        repo_sync_uuid=sync_uuid,
        payload=_build_repository_sync_payload(repo),
        change_type=change_type,
        current_user=current_user,
        source=source,
    )


def _sync_job_to_dict(job: Optional[RepositorySyncJob], pending_change_count: Optional[int] = None) -> Optional[dict]:
    if not job:
        return None
    effective_pending = pending_change_count
    if effective_pending is None:
        try:
            effective_pending = int(getattr(job, "pending_change_count", 0) or 0)
        except Exception:
            effective_pending = 0
    return {
        "id": getattr(job, "id", None),
        "project_key": str(getattr(job, "project_key", "") or "").strip(),
        "status": str(getattr(job, "status", "") or "").strip(),
        "trigger_source": str(getattr(job, "trigger_source", "") or "").strip() or None,
        "upload_count": int(getattr(job, "upload_count", 0) or 0),
        "download_count": int(getattr(job, "download_count", 0) or 0),
        "conflict_count": int(getattr(job, "conflict_count", 0) or 0),
        "total_synced_count": int(getattr(job, "total_synced_count", 0) or 0),
        "skipped_count": int(getattr(job, "skipped_count", 0) or 0),
        "pending_change_count": int(effective_pending or 0),
        "error_message": str(getattr(job, "error_message", "") or "").strip() or None,
        "started_at": database_time_to_local(getattr(job, "started_at", None)),
        "finished_at": database_time_to_local(getattr(job, "finished_at", None)),
    }


def repository_to_dict(r, allowed_roots: Optional[Sequence[str]] = None, *, db: Optional[Session] = None):
    owner = db.query(User).filter(User.username == str(r.tenant or "")).first() if db is not None and r.tenant else None
    file_detail = _safe_json_loads(getattr(r, "file_detail_json", None))
    location_state = _get_repository_location_state(
        r,
        file_detail,
        allowed_roots=allowed_roots,
    )
    return {
        "id": r.id,
        "sync_uuid": str(getattr(r, "sync_uuid", "") or "").strip() or None,
        "name": normalize_text(r.name),
        "repo_id": r.repo_id,
        "tenant": r.tenant,
        "responsible_user": {"id": owner.id, "username": owner.username, "display_name": owner.display_name, "avatar_url": owner.avatar_url} if owner else None,
        "description": normalize_text(r.description),
        "version": normalize_text(r.version),
        "file_url": normalize_text(r.file_url),
        "size": r.size,
        "md5": getattr(r, "md5", None),
        "sha256": getattr(r, "sha256", None),
        "download_count": getattr(r, "download_count", None),
        "last_download_time": getattr(r, "last_download_time", None),
        "project_key": getattr(r, "project_key", None),
        "source_type": normalize_text(getattr(r, "source_type", None)),
        "remote_repo_id": getattr(r, "remote_repo_id", None),
        "display_path": normalize_text(getattr(r, "display_path", None)),
        "download_uri": normalize_text(getattr(r, "download_uri", None)),
        "repo_detail": _safe_json_loads(getattr(r, "repo_detail_json", None)),
        "file_detail": file_detail,
        "storage_location": normalize_text(location_state.get("storage_location")),
        "storage_target": normalize_text(location_state.get("storage_target")),
        "storage_path": normalize_text(location_state.get("storage_path")),
        "local_exists": location_state.get("local_exists"),
        "local_path": normalize_text(location_state.get("local_path")),
        "server_exists": location_state.get("server_exists"),
        "server_path": normalize_text(location_state.get("server_path")),
        "server_target": normalize_text(location_state.get("server_target")),
        "available_locations": normalize_text_payload(location_state.get("available_locations")),
        "remote_downloadable": location_state.get("remote_downloadable"),
        "sync_deleted_on_server": bool(file_detail.get("sync_deleted_on_server")),
        "created_at": database_time_to_local(r.created_at),
        "updated_at": database_time_to_local(r.updated_at),
    }

def _compute_hashes(file_path: str):
    md5 = hashlib.md5()
    sha256 = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            md5.update(chunk)
            sha256.update(chunk)
    return md5.hexdigest(), sha256.hexdigest()


def _safe_json_loads(v: Optional[str]) -> dict:
    if not v:
        return {}
    try:
        return dict(normalize_text_payload(json.loads(v)))
    except Exception:
        return {}


def _resolve_codearts_endpoint(value: Optional[str], default: str) -> str:
    endpoint = str(value or "").strip()
    if endpoint and getattr(sys, "frozen", False):
        try:
            host = (urllib.parse.urlsplit(endpoint).hostname or "").rstrip(".")
        except ValueError:
            return default
        if host == "myhuaweicloud.com" or host.endswith(".myhuaweicloud.com"):
            return default
    return endpoint or default


def _get_repository_download_config() -> dict:
    default_config = {}
    if _REPOSITORY_DOWNLOAD_CONFIG_PATH.exists():
        try:
            default_config = _safe_json_loads(_REPOSITORY_DOWNLOAD_CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            default_config = {}
    intranet_defaults = (
        json.loads(_REPOSITORY_DOWNLOAD_INTRANET_CONFIG_PATH.read_text(encoding="utf-8"))
        if getattr(sys, "frozen", False)
        else {}
    )
    default_config.update(intranet_defaults)
    external_path = _get_external_repository_config_path()
    if not external_path.exists():
        try:
            external_path.parent.mkdir(parents=True, exist_ok=True)
            external_path.write_text(_dump_simple_yaml_config(default_config), encoding="utf-8")
        except Exception:
            pass
    if external_path.exists():
        try:
            external_config = _load_simple_yaml_config(external_path.read_text(encoding="utf-8"))
            if external_config:
                config = {**default_config, **external_config}
                for key, default in intranet_defaults.items():
                    config[key] = _resolve_codearts_endpoint(config.get(key), default)
                return config
        except Exception:
            logger.exception("repository.download_config.external_yaml_load_failed | %s", str(external_path))
    return default_config


def get_repository_download_config_summary() -> dict:
    external_path = _get_external_repository_config_path()
    cfg = _get_repository_download_config()
    external_exists = external_path.exists()
    transport = str(cfg.get("server_transport") or "http").strip().lower()
    raw_port = cfg.get("server_ssh_port") if transport == "ssh" else cfg.get("server_port")
    default_port = 22 if transport == "ssh" else 0
    try:
        effective_port = int(raw_port or default_port)
    except (TypeError, ValueError):
        effective_port = default_port
    server_os = _normalize_server_os(cfg.get("server_os"))
    default_download_root = get_repository_download_root_path()
    configured_download_root = str(cfg.get("server_download_root") or cfg.get("download_root") or "").strip()
    effective_download_root = str(Path(configured_download_root).expanduser() if configured_download_root else default_download_root)
    default_storage_root = "C:/pcids-artifacts" if server_os == "windows" else "/tmp/pcids-artifacts"
    effective_storage_root = str(cfg.get("server_storage_root") or default_storage_root).strip() or default_storage_root
    data_sync = normalize_repository_data_sync_config(cfg)
    return {
        "default_config_path": str(_REPOSITORY_DOWNLOAD_CONFIG_PATH),
        "external_config_path": str(external_path),
        "external_config_exists": external_exists,
        "effective_source": "external_yaml" if external_exists else "default_json",
        "server_transport": transport,
        "server_os": server_os,
        "server_host": str(cfg.get("server_ip") or "").strip() or None,
        "server_port": effective_port,
        "server_storage_root": effective_storage_root,
        "download_root": effective_download_root,
        "codearts_base_url": str(cfg.get("codearts_base_url") or "").strip() or None,
        "codearts_private_base_url": str(cfg.get("codearts_private_base_url") or "").strip() or None,
        "repository_data_sync_enabled": bool(data_sync.get("enabled")),
        "repository_data_sync_role": data_sync.get("role"),
        "repository_data_sync_server_url": data_sync.get("server_base_url") or None,
        "repository_data_sync_interval_seconds": data_sync.get("interval_seconds"),
    }


def _normalize_server_os(value: Optional[str]) -> str:
    text = str(value or "").strip().lower()
    if text in {"windows", "win", "powershell", "pwsh"}:
        return "windows"
    return "linux"


def _get_repository_download_root() -> str:
    default_root = get_repository_download_root_path()
    cfg = _get_repository_download_config()
    configured = str(cfg.get("server_download_root") or cfg.get("download_root") or "").strip()
    target = Path(configured).expanduser() if configured else default_root
    try:
        target.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(prefix=".pcids-write-check-", dir=str(target), delete=True):
            pass
    except Exception as exc:
        if target == default_root:
            raise
        _log_event(
            "repository.download_root.fallback",
            level="warning",
            configured_path=str(target),
            fallback_path=str(default_root),
            error=str(exc),
        )
        target = default_root
        target.mkdir(parents=True, exist_ok=True)
    _log_event(
        "repository.download_root.selected",
        configured=bool(configured),
        selected_path=str(target),
        external_config_path=str(_get_external_repository_config_path()),
    )
    return str(target)


def _get_repository_server_storage_root() -> str:
    cfg = _get_repository_download_config()
    server_os = _normalize_server_os(cfg.get("server_os"))
    default_root = "C:/pcids-artifacts" if server_os == "windows" else "/tmp/pcids-artifacts"
    return str(cfg.get("server_storage_root") or default_root).strip() or default_root


def _get_repository_codearts_service_config() -> dict:
    cfg = _get_repository_download_config()
    return {
        "iam_token_url": str(cfg.get("codearts_iam_token_url") or _DEFAULT_CODEARTS_RELEASE_IAM_URL).strip(),
        "base_url": str(cfg.get("codearts_base_url") or _DEFAULT_CODEARTS_RELEASE_BASE_URL).strip(),
        "private_iam_token_url": str(
            cfg.get("codearts_private_iam_token_url")
            or "https://iam-apigateway-proxy.cqcloud.cwgy.com/v3/auth/tokens"
        ).strip(),
        "private_base_url": str(
            cfg.get("codearts_private_base_url")
            or "https://codeartsartifact.{region}.cqcloud.cwgy.com"
        ).strip(),
        "devops_url": str(
            cfg.get("codearts_devops_url")
            or _DEFAULT_CODEARTS_DEVOPS_URL
        ).strip(),
    }


def _get_repository_server_transport_config() -> dict:
    cfg = _get_repository_download_config()
    transport = str(cfg.get("server_transport") or "http").strip().lower()
    if transport not in {"ssh", "http", "local"}:
        transport = "local"
    return {
        "transport": transport,
        "host": str(cfg.get("server_ip") or "").strip(),
        "port": int(cfg.get("server_ssh_port") or (22 if transport == "ssh" else cfg.get("server_port") or 0)),
        "username": str(cfg.get("server_username") or "").strip(),
        "password": str(cfg.get("server_password") or ""),
        "auth_type": str(cfg.get("server_auth_type") or "password").strip().lower(),
        "private_key_path": str(cfg.get("server_private_key_path") or "").strip(),
        "storage_root": _get_repository_server_storage_root(),
        "server_os": _normalize_server_os(cfg.get("server_os")),
    }


def _get_server_path_module(server_os: str):
    return ntpath if _normalize_server_os(server_os) == "windows" else posixpath


def _normalize_remote_server_path(path_value: str, server_os: str) -> str:
    path_module = _get_server_path_module(server_os)
    raw = str(path_value or "").strip()
    if not raw:
        return ""
    normalized = raw.replace("/", "\\") if _normalize_server_os(server_os) == "windows" else raw.replace("\\", "/")
    return path_module.normpath(normalized)


def _build_repository_server_saved_path(filename: str, server_os: str, storage_root: Optional[str] = None) -> str:
    root = _normalize_remote_server_path(storage_root or _get_repository_server_storage_root(), server_os)
    safe_name = posixpath.basename(str(filename or "").strip()) or "artifact.pcenc"
    if not safe_name.lower().endswith(".pcenc"):
        safe_name = f"{safe_name}.pcenc"
    return _get_server_path_module(server_os).join(root, safe_name)


def _to_sftp_path(path_value: str, server_os: str) -> str:
    normalized = _normalize_remote_server_path(path_value, server_os)
    if _normalize_server_os(server_os) != "windows":
        return normalized
    return normalized.replace("\\", "/")


def _is_local_server_host(host: str) -> bool:
    normalized_host = str(host or "").strip().lower()
    if normalized_host in {"", "local", "localhost", "127.0.0.1", "::1"}:
        return True
    local_names = {socket.gethostname().lower(), socket.getfqdn().lower()}
    local_addresses = {"127.0.0.1", "::1"}
    try:
        local_addresses.update(socket.gethostbyname_ex(socket.gethostname())[2])
    except Exception:
        pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            local_addresses.add(sock.getsockname()[0])
    except Exception:
        pass
    return normalized_host in local_names or normalized_host in local_addresses


def _get_repository_data_sync_config() -> dict:
    """Return the peer-sync configuration derived from repository_download.yaml.

    Database synchronization always uses ``server_ip`` + ``server_port``.  The
    artifact transport may independently use SSH and ``server_ssh_port``.
    """
    return normalize_repository_data_sync_config(_get_repository_download_config())


def _repository_peer_endpoint(config: dict, path: str) -> str:
    base_url = str(config.get("server_base_url") or "").rstrip("/")
    if not base_url:
        raise RuntimeError("未配置数据库同步服务器地址")
    return f"{base_url}{path if str(path).startswith('/') else '/' + str(path)}"


def _repository_peer_request_json(
    config: dict,
    path: str,
    *,
    payload: Optional[dict] = None,
    method: str = "POST",
    timeout_seconds: Optional[float] = None,
) -> dict:
    import urllib.error
    import urllib.request

    target_url = _repository_peer_endpoint(config, path)
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        **build_repository_sync_headers(),
    }
    request = urllib.request.Request(target_url, data=data, headers=headers, method=method)
    effective_timeout = max(
        float(
            timeout_seconds
            if timeout_seconds is not None
            else config.get("request_timeout_seconds") or 15
        ),
        0.5,
    )
    try:
        with urllib.request.urlopen(request, timeout=effective_timeout) as response:
            body = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
        try:
            parsed = json.loads(detail or "{}")
            detail = str(parsed.get("detail") or parsed.get("message") or detail)
        except Exception:
            pass
        raise RuntimeError(f"同步服务器 HTTP {exc.code}: {detail or exc.reason}") from exc
    except Exception as exc:
        raise RuntimeError(f"无法连接同步服务器 {target_url}: {exc}") from exc
    try:
        parsed = json.loads(body or "{}")
    except Exception as exc:
        raise RuntimeError("同步服务器返回了无效 JSON") from exc
    if not isinstance(parsed, dict):
        raise RuntimeError("同步服务器返回格式不正确")
    if parsed.get("code") not in {None, 0}:
        raise RuntimeError(str(parsed.get("message") or parsed.get("detail") or "同步服务器请求失败"))
    data_payload = parsed.get("data") if isinstance(parsed.get("data"), dict) else parsed
    return dict(data_payload or {})


def _repository_peer_health(config: dict) -> dict:
    data = _repository_peer_request_json(
        config,
        "/api/repositories/peer-sync/v1/health",
        method="GET",
        timeout_seconds=float(config.get("connect_timeout_seconds") or 3),
    )
    remote_node_id = str(data.get("node_id") or "").strip()
    if not remote_node_id:
        raise RuntimeError("同步服务器未返回节点标识")
    if remote_node_id == get_repository_sync_node_id():
        raise RuntimeError("同步服务器地址指向当前实例，已阻止循环同步")
    if int(data.get("protocol_version") or 0) != _SYNC_PROTOCOL_VERSION:
        raise RuntimeError("同步服务器协议版本不兼容")
    data["server_instance_id"] = str(data.get("server_instance_id") or remote_node_id)
    return data


class _RepositoryProbeNoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # pragma: no cover - urllib callback
        return None


def _probe_codearts_repository_domain(config: dict, timeout_seconds: float = 3) -> bool:
    """Silently test the trusted CodeArts origin without launching a browser."""
    import urllib.error
    import urllib.request

    effective = _build_effective_codearts_config(config)
    if _is_codearts_web_private_config(effective):
        target_url = _resolve_codearts_devops_url(effective)
    else:
        service_defaults = _get_repository_codearts_service_config()
        trusted_base_url = (
            service_defaults.get("private_base_url")
            if _normalize_codearts_repository_mode(effective.get("repository_mode")) == _CODEARTS_REPOSITORY_MODE_PRIVATE
            else service_defaults.get("base_url")
        )
        target_url = str(trusted_base_url or "").strip()
        region = str(effective.get("region") or "").strip()
        if region:
            _validate_codearts_region(region)
        target_url = _safe_format_path(target_url, region=region) if target_url else ""
    parsed = urllib.parse.urlsplit(target_url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return False
    # Probe only the configured, trusted origin. Project payloads cannot choose
    # an arbitrary target and therefore cannot turn this into an SSRF primitive.
    origin = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, "/", "", ""))
    opener = urllib.request.build_opener(_RepositoryProbeNoRedirect())
    headers = {"User-Agent": "PCIDS-CodeArts-Reachability/1.0", "Accept": "text/html,*/*"}
    effective_timeout = max(float(timeout_seconds or 3), 0.5)
    for method in ("HEAD", "GET"):
        request_headers = dict(headers)
        if method == "GET":
            request_headers["Range"] = "bytes=0-0"
        request = urllib.request.Request(origin, headers=request_headers, method=method)
        try:
            with opener.open(request, timeout=effective_timeout) as response:
                status = int(getattr(response, "status", 200) or 200)
            return 200 <= status < 500
        except urllib.error.HTTPError as exc:
            status = int(getattr(exc, "code", 0) or 0)
            if 200 <= status < 500:
                return True
            if method == "HEAD" and status in {405, 501}:
                continue
            return False
        except Exception:
            if method == "HEAD":
                continue
            return False
    return False


def _powershell_quote(value: str) -> str:
    return "'" + str(value or "").replace("'", "''") + "'"


def _ensure_remote_directory_via_ssh(session: SSHClientSession, remote_root: str, server_os: str) -> None:
    if _normalize_server_os(server_os) == "windows":
        # Do not nest single-quoted PowerShell fragments.  A Windows path is
        # quoted inside the command and used to break the outer -Command
        # argument (the server then reports a cryptic `Out-Null` error).
        # EncodedCommand preserves the complete script and works for paths
        # containing spaces or non-ASCII characters.
        script = f"New-Item -ItemType Directory -Force -Path {_powershell_quote(remote_root)} | Out-Null"
        encoded_script = base64.b64encode(script.encode("utf-16le")).decode("ascii")
        command = "powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand " + encoded_script
        result = session.run(command, timeout=30)
    else:
        result = session.run(remote_shell_command(f"mkdir -p -- {shlex.quote(remote_root)}"), timeout=30)
    if not result.success:
        raise RuntimeError(result.reason or "创建服务器制品目录失败")


def _verify_remote_artifact_via_sftp(session: SSHClientSession, remote_path: str) -> None:
    if not session.client:
        raise RuntimeError("SSH 连接尚未建立")
    with session.client.open_sftp() as sftp:
        stat_result = sftp.stat(remote_path)
        if not stat_result or int(getattr(stat_result, "st_size", 0) or 0) <= 0:
            raise RuntimeError("服务器制品加密上传验证失败")
        with sftp.open(remote_path, "rb") as remote_file:
            magic = remote_file.read(9)
        if magic != b"PCIDSENC1":
            raise RuntimeError("服务器制品加密上传验证失败")


def _remove_remote_artifact_via_sftp(session: SSHClientSession, remote_path: str, missing_ok: bool = True) -> None:
    if not session.client:
        raise RuntimeError("SSH 连接尚未建立")
    with session.client.open_sftp() as sftp:
        try:
            sftp.remove(remote_path)
        except FileNotFoundError:
            if not missing_ok:
                raise
        except OSError:
            if not missing_ok:
                raise


def _build_effective_codearts_config(raw_cfg: Optional[dict]) -> dict:
    merged = dict(raw_cfg or {})
    defaults = _get_repository_codearts_service_config()
    # Web-session navigation is deployment infrastructure, not project data.
    # Always override legacy database values with the trusted backend config.
    merged["devops_url"] = str(
        defaults.get("devops_url") or _DEFAULT_CODEARTS_DEVOPS_URL
    ).strip()
    merged["project_name"] = str(
        normalize_text(merged.get("project_name") or merged.get("project_id") or "")
    ).strip()
    merged["repository_mode"] = _normalize_codearts_repository_mode(merged.get("repository_mode"))
    if merged["repository_mode"] == _CODEARTS_REPOSITORY_MODE_PRIVATE:
        merged["iam_token_url"] = _resolve_codearts_endpoint(merged.get("private_iam_token_url"), defaults["private_iam_token_url"])
        merged["base_url"] = _resolve_codearts_endpoint(merged.get("private_base_url"), defaults["private_base_url"])
    else:
        merged["iam_token_url"] = _resolve_codearts_endpoint(merged.get("iam_token_url"), defaults["iam_token_url"])
        merged["base_url"] = _resolve_codearts_endpoint(merged.get("base_url"), defaults["base_url"])
    private_repo_id = str(merged.get("private_repo_id") or "").strip()
    if not private_repo_id and merged["repository_mode"] == _CODEARTS_REPOSITORY_MODE_PRIVATE:
        # Compatibility with private configurations saved before the private ID had its own field.
        legacy_repo_ids = [str(value).strip() for value in (merged.get("repo_ids") or []) if str(value).strip()]
        private_repo_id = legacy_repo_ids[0] if legacy_repo_ids else ""
    merged["private_repo_id"] = private_repo_id
    if private_repo_id and not str(merged.get("tenant_id") or "").strip():
        tenant_id = _codearts_tenant_id_from_repo_id(private_repo_id)
        if tenant_id:
            merged["tenant_id"] = tenant_id
    return merged


def _normalize_codearts_repository_mode(value: Optional[str]) -> str:
    return _CODEARTS_REPOSITORY_MODE_PRIVATE if str(value or "").strip().lower() == _CODEARTS_REPOSITORY_MODE_PRIVATE else _CODEARTS_REPOSITORY_MODE_RELEASE


def _parse_codearts_private_repository_url(value: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    raw = str(value or "").strip().rstrip("/")
    if not raw:
        return None, None
    parsed = urllib.parse.urlparse(raw)
    path_parts = [urllib.parse.unquote(part) for part in parsed.path.split("/") if part]
    repo_id = path_parts[-1] if path_parts else ""
    if "artgalaxy" in path_parts:
        index = path_parts.index("artgalaxy")
        repo_id = path_parts[index + 1] if len(path_parts) > index + 1 else ""
    tenant_id = _codearts_tenant_id_from_repo_id(repo_id)
    return (repo_id or None), tenant_id


def _codearts_tenant_id_from_repo_id(repo_id: Optional[str]) -> Optional[str]:
    match = re.match(r"^[^_]+_([0-9a-fA-F]{32})_", str(repo_id or "").strip())
    return match.group(1) if match else None


def _transfer_repository_artifact_via_ssh(encrypted_path: str, filename: str, config: dict) -> tuple[str, str]:
    if not config["host"] or not config["username"]:
        raise RuntimeError("服务器 SSH 下载配置缺少地址或用户名")
    if _is_local_server_host(config.get("host")):
        local_root = Path(str(config.get("storage_root") or _get_repository_server_storage_root())).expanduser()
        if not local_root.is_absolute():
            raise RuntimeError("本机服务器存储目录必须使用当前系统的绝对路径")
        local_root = local_root.resolve()
        local_root.mkdir(parents=True, exist_ok=True)
        safe_name = posixpath.basename(str(filename).replace("\\", "/")) or "artifact.pcenc"
        if not safe_name.lower().endswith(".pcenc"):
            safe_name += ".pcenc"
        local_path = (local_root / safe_name).resolve()
        if not _is_path_within_root(str(local_path), str(local_root)):
            raise RuntimeError("本机服务器制品路径超出存储目录")
        shutil.copy2(encrypted_path, local_path)
        with local_path.open("rb") as stored_file:
            if stored_file.read(9) != b"PCIDSENC1":
                raise RuntimeError("本机服务器制品写入校验失败")
        return str(local_path), f"{config['host']}:{config['port']}"
    server_os = _normalize_server_os(config.get("server_os"))
    remote_root = _normalize_remote_server_path(
        str(config.get("storage_root") or _get_repository_server_storage_root()),
        server_os,
    )
    remote_path = _build_repository_server_saved_path(filename, server_os, remote_root)
    legacy_plaintext_path = _build_repository_server_saved_path(posixpath.basename(filename), server_os, remote_root)
    sftp_remote_path = _to_sftp_path(remote_path, server_os)
    sftp_legacy_plaintext_path = _to_sftp_path(legacy_plaintext_path, server_os)
    with SSHClientSession(
        config["host"],
        config["port"],
        config["username"],
        password=config["password"],
        auth_type=config["auth_type"],
        private_key_path=config["private_key_path"],
        connect_timeout=15,
    ) as session:
        _ensure_remote_directory_via_ssh(session, remote_root, server_os)
        session.upload(encrypted_path, sftp_remote_path)
        _verify_remote_artifact_via_sftp(session, sftp_remote_path)
        if sftp_legacy_plaintext_path != sftp_remote_path:
            _remove_remote_artifact_via_sftp(session, sftp_legacy_plaintext_path, missing_ok=True)
    return remote_path, f"{config['host']}:{config['port']}"


def _retrieve_repository_artifact_via_ssh(remote_path: str, local_path: str, config: dict) -> str:
    server_os = _normalize_server_os(config.get("server_os"))
    normalized_remote_path = _normalize_remote_server_path(remote_path, server_os)
    sftp_remote_path = _to_sftp_path(normalized_remote_path, server_os)
    if _is_local_server_host(config.get("host")):
        source = Path(remote_path).expanduser()
        if not source.is_absolute():
            raise RuntimeError("本机服务器制品必须使用当前系统的绝对路径")
        shutil.copy2(source, local_path)
    else:
        with SSHClientSession(
            config["host"],
            config["port"],
            config["username"],
            password=config["password"],
            auth_type=config["auth_type"],
            private_key_path=config["private_key_path"],
            connect_timeout=15,
        ) as session:
            session.download(sftp_remote_path, local_path)
    with open(local_path, "rb") as downloaded:
        if downloaded.read(9) != b"PCIDSENC1":
            try:
                os.remove(local_path)
            except OSError:
                pass
            raise RuntimeError("服务器制品不是有效的 PCIDS 加密文件")
    return local_path


def _normalize_repository_file_url(file_path: str) -> str:
    return str(Path(file_path).expanduser().resolve())


def _is_path_within_root(file_path: str, root_path: str) -> bool:
    try:
        Path(file_path).resolve().relative_to(Path(root_path).resolve())
        return True
    except Exception:
        return False


def _resolve_repository_file_path(file_url: Optional[str]) -> Optional[str]:
    raw = str(file_url or "").strip()
    if not raw:
        return None

    if raw.startswith("/uploads/"):
        relative_path = raw[len("/uploads/") :].lstrip("/\\")
        candidate = get_upload_root() / relative_path
    else:
        candidate = Path(raw).expanduser()
        if not candidate.is_absolute():
            candidate = Path("/") / raw.lstrip("/")

    normalized = candidate.resolve()
    if normalized.exists():
        return str(normalized)

    raw_path = str(candidate)
    if raw_path.startswith("//"):
        fallback = Path(raw_path[1:]).resolve()
        if fallback.exists():
            return str(fallback)

    return str(normalized)


def _repository_allowed_roots() -> list[str]:
    project_repository_uploads = Path(__file__).resolve().parents[2] / "uploads" / "repositories"
    return [
        _get_repository_download_root(),
        str(get_repository_download_root_path()),
        str(project_repository_uploads),
    ]


def _normalize_storage_location(value: Optional[str]) -> str:
    text = str(value or "").strip().lower()
    if text in {"local", "server", "both"}:
        return text
    return ""


def _normalize_server_target_value(value: Optional[str], server_path: Optional[str] = None) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if text.lower() == "local" and not str(server_path or "").strip():
        return ""
    return text


def _get_repository_location_state(
    repo: Optional[Repository],
    file_detail: Optional[dict] = None,
    *,
    allowed_roots: Optional[Sequence[str]] = None,
) -> dict:
    detail = dict(file_detail or {})
    source_type = str(getattr(repo, "source_type", "") or "")
    storage_location = _normalize_storage_location(detail.get("storage_location"))
    local_path = str(detail.get("local_path") or "").strip()
    server_path = str(detail.get("server_path") or "").strip()
    server_target = _normalize_server_target_value(detail.get("server_target") or detail.get("storage_target"), server_path)

    repo_file_url = str(getattr(repo, "file_url", None) or "").strip() if repo else ""
    if not local_path and repo_file_url and storage_location != "server":
        local_path = repo_file_url
    if not server_path and storage_location == "server":
        server_path = str(detail.get("storage_path") or "").strip()

    local_exists = detail.get("local_exists") is True or detail.get("local_exists") == 1
    if local_exists and local_path:
        local_exists = os.path.exists(local_path) and os.path.isfile(local_path)
    elif local_exists and not local_path:
        local_exists = False

    server_exists = detail.get("server_exists") is True or detail.get("server_exists") == 1
    if server_exists and not (server_path or server_target):
        server_exists = False

    remote_downloadable = bool(
        (getattr(repo, "download_uri", None) if repo else None)
        or detail.get("download_url_with_id")
        or detail.get("download_url")
    )

    if local_exists and server_exists:
        normalized_location = "both"
    elif server_exists:
        normalized_location = "server"
    elif local_exists:
        normalized_location = "local"
    else:
        normalized_location = ""

    if normalized_location == "server":
        storage_path = server_path or server_target
        storage_target = server_target
    else:
        storage_path = local_path or (server_path if normalized_location == "both" else "")
        storage_target = "local" if local_exists else server_target

    available_locations = []
    if local_exists:
        available_locations.append("local")
    if server_exists:
        available_locations.append("server")

    return {
        "local_exists": local_exists,
        "local_path": local_path or None,
        "server_exists": server_exists,
        "server_path": server_path or None,
        "server_target": server_target or None,
        "available_locations": available_locations,
        "remote_downloadable": remote_downloadable,
        "storage_location": normalized_location or None,
        "storage_target": storage_target or None,
        "storage_path": storage_path or None,
    }


def _apply_repository_location_state(
    repo: Repository,
    file_detail: Optional[dict] = None,
    *,
    local_exists: Optional[bool] = None,
    local_path: Optional[str] = None,
    server_exists: Optional[bool] = None,
    server_path: Optional[str] = None,
    server_target: Optional[str] = None,
) -> dict:
    detail = dict(file_detail or {})
    current = _get_repository_location_state(repo, detail)

    next_local_exists = current["local_exists"] if local_exists is None else bool(local_exists)
    next_server_exists = current["server_exists"] if server_exists is None else bool(server_exists)

    next_local_path = current["local_path"] if local_path is None else str(local_path or "").strip() or None
    next_server_path = current["server_path"] if server_path is None else str(server_path or "").strip() or None
    next_server_target = current["server_target"] if server_target is None else str(server_target or "").strip() or None

    if not next_local_exists:
        next_local_path = None
    if not next_server_exists:
        next_server_path = None
        next_server_target = None

    detail["local_exists"] = next_local_exists
    detail["local_path"] = next_local_path
    detail["server_exists"] = next_server_exists
    detail["server_path"] = next_server_path
    detail["server_target"] = next_server_target

    if next_local_exists and next_server_exists:
        detail["storage_location"] = "both"
        detail["storage_path"] = next_local_path or next_server_path
        detail["storage_target"] = next_server_target or "local"
    elif next_server_exists:
        detail["storage_location"] = "server"
        detail["storage_path"] = next_server_path
        detail["storage_target"] = next_server_target
    elif next_local_exists:
        detail["storage_location"] = "local"
        detail["storage_path"] = next_local_path
        detail["storage_target"] = "local"
    else:
        detail.pop("storage_location", None)
        detail.pop("storage_path", None)
        detail.pop("storage_target", None)

    repo.file_url = next_local_path
    repo.file_detail_json = json.dumps(detail, ensure_ascii=False)
    return detail

def _extract_list(payload):
    if payload is None:
        return []
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        result = payload.get("result")
        if isinstance(result, list):
            return result
        if isinstance(result, dict):
            children = result.get("children")
            if isinstance(children, list):
                return children
            for k in ["data", "items", "projects", "packages", "versions", "results"]:
                v = result.get(k)
                if isinstance(v, list):
                    return v
        for k in ["data", "items", "projects", "packages", "versions", "results"]:
            v = payload.get(k)
            if isinstance(v, list):
                return v
    return []

def _guess_id(item: dict) -> Optional[str]:
    for k in ["id", "uuid", "key", "project_id", "package_id", "version_id", "name"]:
        v = item.get(k)
        if v is None:
            continue
        s = str(v).strip()
        if s:
            return s
    return None

def _guess_name(item: dict) -> str:
    for k in ["name", "display_name", "project_name", "package_name", "version", "tag"]:
        v = item.get(k)
        if v is None:
            continue
        s = str(v).strip()
        if s:
            return s
    iid = _guess_id(item)
    return iid or "-"


def _normalize_repository_version(value: object) -> Optional[str]:
    if isinstance(value, dict):
        for key in ("name", "value", "label", "version", "versionName", "version_name"):
            normalized = _normalize_repository_version(value.get(key))
            if normalized:
                return normalized
        return None
    if isinstance(value, (list, tuple, set)):
        for item in value:
            normalized = _normalize_repository_version(item)
            if normalized:
                return normalized
        return None
    text = str(value or "").strip()
    if not text:
        return None
    # "latest" is a valid release version shown by the CodeArts Software
    # Release Repository UI.  Only true empty/sentinel values are discarded.
    if text.lower() in {"null", "none", "-"}:
        return None
    return text


def _extract_repository_version(*sources: object) -> Optional[str]:
    # CodeArts webpage deployments use several response shapes.  In particular,
    # the file-info endpoint may return camelCase fields or place them under
    # metadata/data instead of at the result root.
    version_keys = {
        "version",
        "packageversion",
        "releaseversion",
        "artifactversion",
        "versionname",
        "versionlabel",
        "fileversion",
        "buildversion",
        "versionno",
        "versionnumber",
        "versionnum",
        "revision",
        "revisionname",
        "tag",
    }
    diagnostic_keys = {
        "websync",
        "requestrecords",
        "diagnostics",
        "summary",
        "errors",
        "logindiagnostics",
    }
    for source in sources:
        queue: list[object] = [source]
        visited = 0
        while queue and visited < 256:
            current = queue.pop(0)
            visited += 1
            if isinstance(current, dict):
                for key, value in current.items():
                    normalized_key = re.sub(r"[^a-z0-9]", "", str(key).lower())
                    if normalized_key in version_keys:
                        normalized = _normalize_repository_version(value)
                        if normalized:
                            return normalized
                queue.extend(
                    value
                    for key, value in current.items()
                    if re.sub(r"[^a-z0-9]", "", str(key).lower()) not in diagnostic_keys
                )
            elif isinstance(current, (list, tuple)):
                queue.extend(current)
    return None


def _extract_repository_metadata_value(keys: set[str], *sources: object) -> Optional[object]:
    diagnostic_keys = {
        "websync",
        "requestrecords",
        "diagnostics",
        "summary",
        "errors",
        "logindiagnostics",
    }
    for source in sources:
        queue: list[object] = [source]
        visited = 0
        while queue and visited < 256:
            current = queue.pop(0)
            visited += 1
            if isinstance(current, dict):
                for key, value in current.items():
                    normalized_key = re.sub(r"[^a-z0-9]", "", str(key).lower())
                    if (
                        normalized_key in keys
                        and value is not None
                        and not isinstance(value, (dict, list, tuple, set))
                        and str(value).strip()
                    ):
                        return value
                queue.extend(
                    value
                    for key, value in current.items()
                    if re.sub(r"[^a-z0-9]", "", str(key).lower()) not in diagnostic_keys
                )
            elif isinstance(current, (list, tuple)):
                queue.extend(current)
    return None


def _canonicalize_codearts_web_file_metadata(
    detail: dict,
    listing: Optional[dict] = None,
    item: Optional[dict] = None,
) -> dict:
    sources = (detail, listing or {}, item or {})
    resolved_version = _extract_repository_version(*sources)
    created_time = _extract_repository_metadata_value(
        {
            "created",
            "createdtime",
            "createtime",
            "creationtime",
            "createdat",
            "createddate",
            "creationdate",
            "createtimetostring",
        },
        *sources,
    )
    modified_time = _extract_repository_metadata_value(
        {
            "modified",
            "modifiedtime",
            "modifytime",
            "updatedtime",
            "updatetime",
            "updatedat",
            "lastmodified",
            "lastmodifiedtime",
            "modifiedtimetostring",
            "updatetimetostring",
        },
        *sources,
    )
    created_by = _extract_repository_metadata_value(
        {
            "createdusername",
            "createdby",
            "creatorname",
            "creator",
            "createusername",
        },
        *sources,
    )
    modified_by = _extract_repository_metadata_value(
        {
            "modifiedusername",
            "modifiedby",
            "modifiername",
            "modifier",
            "updatedby",
            "updateusername",
        },
        *sources,
    )
    if resolved_version:
        detail["version"] = resolved_version
    if created_time is not None:
        detail["created_time"] = created_time
    if modified_time is not None:
        detail["modified_time"] = modified_time
    if created_by is not None:
        detail["created_user_name"] = created_by
    if modified_by is not None:
        detail["modified_user_name"] = modified_by
    return detail


def _normalize_checksum(value: object, length: int) -> Optional[str]:
    text = str(value or "").strip().lower()
    if not text or text in {"-", "--", "null", "none"}:
        return None
    if re.fullmatch(rf"[a-f0-9]{{{length}}}", text):
        return text
    match = re.search(rf"(?<![a-f0-9])([a-f0-9]{{{length}}})(?![a-f0-9])", text)
    return match.group(1) if match else None


def _find_checksum_value(value: object, algorithm: str) -> Optional[str]:
    length = 64 if algorithm == "sha256" else 32
    if isinstance(value, dict):
        preferred_keys = [
            algorithm,
            algorithm.upper(),
            algorithm.replace("sha", "sha-"),
            algorithm.replace("sha", "SHA-"),
            f"{algorithm}_sum",
            f"{algorithm}_value",
            f"{algorithm}_checksum",
            f"{algorithm}_digest",
            f"file_{algorithm}",
            f"file{algorithm}",
            f"{algorithm}sum",
            "hash",
            "digest",
            "checksum",
            "check_sum",
        ]
        for key in preferred_keys:
            if key in value:
                found = _find_checksum_value(value.get(key), algorithm)
                if found:
                    return found
        for key, child in value.items():
            key_text = str(key or "").lower().replace("-", "").replace("_", "")
            if algorithm in key_text or ("sha256" in key_text and algorithm == "sha256") or ("md5" in key_text and algorithm == "md5"):
                found = _find_checksum_value(child, algorithm)
                if found:
                    return found
        container_keys = {"checksums", "checksum", "digest", "hash", "file_detail", "fileDetail", "result", "data"}
        for key, child in value.items():
            if str(key or "") in container_keys:
                found = _find_checksum_value(child, algorithm)
                if found:
                    return found
        return None
    if isinstance(value, list):
        for child in value:
            found = _find_checksum_value(child, algorithm)
            if found:
                return found
        return None
    return _normalize_checksum(value, length)


def _extract_checksums(*sources: object) -> tuple[Optional[str], Optional[str]]:
    md5_value = None
    sha256_value = None
    for source in sources:
        if md5_value and sha256_value:
            break
        if not md5_value:
            md5_value = _find_checksum_value(source, "md5")
        if not sha256_value:
            sha256_value = _find_checksum_value(source, "sha256")
    return md5_value, sha256_value


def _urlopen(req, timeout_seconds: int):
    import urllib.request

    # Respect the host's DNS and proxy settings so deployments work across networks.
    request_url = getattr(req, "full_url", None) or getattr(req, "get_full_url", lambda: "")()
    if _is_codearts_intranet_https_url(request_url):
        config = _get_repository_download_config()
        verify_tls = bool(config.get("codearts_tls_verify", False))
        if verify_tls:
            ca_bundle = _get_codearts_ca_bundle_path(request_url, config=config)
            context = ssl.create_default_context(cafile=str(ca_bundle) if ca_bundle else None)
        else:
            context = ssl._create_unverified_context()
        opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=context))
        return opener.open(req, timeout=timeout_seconds)
    return urllib.request.urlopen(req, timeout=timeout_seconds)


def _is_codearts_intranet_https_url(request_url: str) -> bool:
    try:
        parsed = urllib.parse.urlsplit(str(request_url or "").strip())
    except Exception:
        return False
    host = (parsed.hostname or "").lower()
    return parsed.scheme == "https" and (host.endswith(".cqcloud.cwgy.com") or host == "cqcloud.cwgy.com")


def _get_codearts_ca_bundle_path(request_url: str, config: Optional[dict] = None) -> Optional[Path]:
    if not _is_codearts_intranet_https_url(request_url):
        return None
    configured = str((config or _get_repository_download_config()).get("codearts_ca_bundle") or "").strip()
    if not configured:
        return None
    path = Path(configured).expanduser()
    if not path.is_absolute():
        path = _get_external_repository_config_path().parent / path
    if not path.is_file():
        raise RuntimeError(f"CodeArts CA 证书文件不存在：{path}")
    return path

def _http_get_json(url: str, token: Optional[str] = None, timeout_seconds: int = 10, retries: int = 3):
    import urllib.request
    import time
    headers = {"Accept": "application/json"}
    if token:
        headers["X-Auth-Token"] = token
    # CodeArts APIs require Content-Type: application/json for most GET requests as well
    headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, headers=headers, method="GET")
    last_err = None
    for attempt in range(retries):
        try:
            with _urlopen(req, timeout_seconds) as resp:
                body = resp.read().decode("utf-8", errors="ignore")
            return json.loads(body) if body else {}
        except Exception as e:
            last_err = e
            if attempt < retries - 1:
                time.sleep(1)
    if last_err:
        raise last_err
    return {}


def _http_post_json(url: str, payload: Optional[dict] = None, token: Optional[str] = None, timeout_seconds: int = 10, retries: int = 3):
    import urllib.request
    import time
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    if token:
        headers["X-Auth-Token"] = token
    data = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    last_err = None
    for attempt in range(retries):
        try:
            with _urlopen(req, timeout_seconds) as resp:
                body = resp.read().decode("utf-8", errors="ignore")
            return json.loads(body) if body else {}
        except Exception as e:
            last_err = e
            if attempt < retries - 1:
                time.sleep(1)
    if last_err:
        raise last_err
    return {}


def _http_download_file(url: str, dst_path: str, token: Optional[str] = None, username: Optional[str] = None, password: Optional[str] = None, timeout_seconds: int = 30, retries: int = 3) -> int:
    import urllib.request
    import base64
    import time
    headers = {}
    if username and password:
        auth_str = f"{username}:{password}"
        b64_auth = base64.b64encode(auth_str.encode("utf-8")).decode("utf-8")
        headers["Authorization"] = f"Basic {b64_auth}"
    elif token:
        headers["X-Auth-Token"] = token
    req = urllib.request.Request(url, headers=headers, method="GET")
    last_err = None
    for attempt in range(retries):
        try:
            with _urlopen(req, timeout_seconds) as resp:
                total = 0
                with open(dst_path, "wb") as f:
                    while True:
                        chunk = resp.read(1024 * 1024)
                        if not chunk:
                            break
                        f.write(chunk)
                        total += len(chunk)
            return total
        except Exception as e:
            last_err = e
            if attempt < retries - 1:
                time.sleep(1)
    if last_err:
        raise last_err
    return 0

def _get_iam_token(
    domain_name: str,
    username: str,
    password: str,
    region: str,
    iam_token_url: Optional[str] = None,
) -> str:
    import urllib.request
    url = _safe_format_path(
        str(iam_token_url or _DEFAULT_CODEARTS_RELEASE_IAM_URL).strip(),
        region=region,
    )
    payload = {
        "auth": {
            "identity": {
                "methods": ["password"],
                "password": {
                    "user": {
                        "domain": {"name": domain_name},
                        "name": username,
                        "password": password
                    }
                }
            },
            "scope": {"project": {"name": region}}
        }
    }
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
    with _urlopen(req, 30) as resp:
        return resp.headers.get("X-Subject-Token")


def _get_private_iam_token_context(
    domain_name: str,
    username: str,
    password: str,
    region: str,
    project_id: str,
    iam_token_url: Optional[str] = None,
) -> tuple[str, str]:
    import urllib.request

    url = _safe_format_path(
        str(iam_token_url or "https://iam-apigateway-proxy.cqcloud.cwgy.com/v3/auth/tokens").strip(),
        region=region,
    )
    payload = {
        "auth": {
            "identity": {
                "methods": ["password"],
                "password": {
                    "user": {
                        "domain": {"name": domain_name},
                        "name": username,
                        "password": password,
                    }
                },
            },
            "scope": {"project": {"id": project_id}},
        }
    }
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
    with _urlopen(req, 30) as resp:
        token = str(resp.headers.get("X-Subject-Token") or "").strip()
        response_body = json.loads(resp.read().decode("utf-8") or "{}")
    token_info = response_body.get("token") if isinstance(response_body.get("token"), dict) else {}
    project = token_info.get("project") if isinstance(token_info.get("project"), dict) else {}
    user = token_info.get("user") if isinstance(token_info.get("user"), dict) else {}
    project_domain = project.get("domain") if isinstance(project.get("domain"), dict) else {}
    user_domain = user.get("domain") if isinstance(user.get("domain"), dict) else {}
    tenant_id = str(project_domain.get("id") or user_domain.get("id") or "").strip()
    if not token:
        raise RuntimeError("IAM Token 响应头未返回 X-Subject-Token")
    if not tenant_id:
        raise RuntimeError("IAM Token 响应体未返回 token.project.domain.id 或 token.user.domain.id")
    return token, tenant_id


def _codearts_auth_error(exc: Exception, region: str) -> tuple[int, str]:
    import urllib.error

    if isinstance(exc, urllib.error.HTTPError):
        if exc.code == 401:
            return 400, "CodeArts IAM 认证失败：请检查租户名、IAM 用户名和密码"
        if exc.code == 403:
            return 403, "IAM认证成功，但当前用户没有访问该区域或项目的权限"
        return 502, f"IAM服务返回 HTTP {exc.code}，请检查区域和认证信息"

    reason = getattr(exc, "reason", None)
    if isinstance(reason, socket.gaierror) or isinstance(exc, socket.gaierror):
        return 502, f"无法解析区域 {region} 的华为云 IAM 域名，请检查区域是否存在，以及本机 DNS/网络连接"
    if isinstance(reason, TimeoutError) or isinstance(exc, TimeoutError):
        return 504, f"连接华为云 IAM 服务超时，请检查网络连接（区域：{region}）"
    network_error = reason if isinstance(reason, OSError) else exc
    unreachable_errors = {errno.ENETDOWN, errno.ENETUNREACH, errno.EHOSTUNREACH, 10050, 10051, 10065}
    if isinstance(network_error, OSError) and (
        network_error.errno in unreachable_errors or getattr(network_error, "winerror", None) in unreachable_errors
    ):
        return 502, "当前网络无法到达 CodeArts IAM 服务，请确认已连接内网后重试"
    return 502, f"连接华为云 IAM 服务失败：{str(exc)}"


def _describe_http_exception(exc: Exception) -> dict:
    import urllib.error

    detail = {
        "type": type(exc).__name__,
        "message": str(exc),
    }
    if isinstance(exc, urllib.error.HTTPError):
        response_text = ""
        try:
            response_text = exc.read().decode("utf-8", errors="ignore")
        except Exception:
            response_text = ""
        detail["http_status"] = exc.code
        detail["reason"] = str(exc.reason or "").strip() or None
        detail["response_excerpt"] = response_text[:500] or None
        return detail
    reason = getattr(exc, "reason", None)
    if reason is not None:
        detail["reason"] = str(reason)
    return detail


def _validate_codearts_region(region: str) -> None:
    if not re.fullmatch(r"[a-z]{2}-[a-z0-9-]+-\d+", region):
        raise HTTPException(
            status_code=400,
            detail=f"区域格式错误：{region}，请输入类似 cn-north-4 的区域标识",
        )


def _safe_format_path(template: str, **kwargs) -> str:
    out = str(template)
    for k, v in kwargs.items():
        out = out.replace("{" + k + "}", str(v))
    return out


def _merge_codearts_config(existing: dict, payload: dict) -> dict:
    merged = dict(existing or {})
    # devops_url is owned by repository_download.json / repository_download.yaml.
    # Drop legacy database values and ignore values sent by old clients.
    merged.pop("devops_url", None)
    if (
        _normalize_codearts_repository_mode(merged.get("repository_mode")) == _CODEARTS_REPOSITORY_MODE_PRIVATE
        and not str(merged.get("private_repo_id") or "").strip()
    ):
        legacy_repo_ids = [str(value).strip() for value in (merged.get("repo_ids") or []) if str(value).strip()]
        if legacy_repo_ids:
            merged["private_repo_id"] = legacy_repo_ids[0]
            merged["repo_ids"] = []
    merged.pop("download_username", None)
    merged.pop("download_password", None)
    for k in [
        "enabled",
        "repository_mode",
        "base_url",
        "iam_token_url",
        "private_repository_url",
        "private_repo_id",
        "private_base_url",
        "private_iam_token_url",
        "projects_path",
        "packages_path",
        "versions_path",
        "download_path",
        "domain_name",
        "username",
        "password",
        "region",
        "tenant_id",
        "project_id",
        "project_name",
        "private_source",
    ]:
        if k in payload:
            merged[k] = payload.get(k)
    if "token" in payload:
        token = str(payload.get("token") or "").strip()
        if token:
            merged["token"] = token
    if "repo_ids" in payload:
        repo_ids = payload.get("repo_ids")
        if isinstance(repo_ids, list):
            merged["repo_ids"] = [str(x).strip() for x in repo_ids if str(x).strip()]
    if "repository_mode" in payload:
        mode = _normalize_codearts_repository_mode(payload.get("repository_mode"))
        merged["repository_mode"] = mode
        if mode == _CODEARTS_REPOSITORY_MODE_RELEASE:
            merged["private_source"] = None
        elif str(payload.get("private_source") or "").strip().lower() != _CODEARTS_PRIVATE_SOURCE_WEB:
            # Explicitly leave webpage mode when a project is changed to the
            # normal private repository API.
            merged["private_source"] = "api"
    return merged


def _is_codearts_web_private_config(cfg: dict) -> bool:
    return (
        _normalize_codearts_repository_mode(cfg.get("repository_mode")) == _CODEARTS_REPOSITORY_MODE_PRIVATE
        and str(cfg.get("private_source") or "").strip().lower() == _CODEARTS_PRIVATE_SOURCE_WEB
    )


def _resolve_codearts_devops_url(cfg: dict) -> str:
    configured = str(cfg.get("devops_url") or _DEFAULT_CODEARTS_DEVOPS_URL).strip()
    if "{region}" in configured:
        region = str(cfg.get("region") or "cn-cq-1").strip() or "cn-cq-1"
        # A project-controlled region must never be able to alter the origin
        # selected by a trusted URL template.
        _validate_codearts_region(region)
        configured = configured.replace("{region}", region)
    configured = configured.rstrip("/")
    if not re.match(r"^https?://", configured, re.I):
        configured = "https://" + configured
    return configured


def _normalize_codearts_web_display_text(value: object) -> str:
    """Decode web-API display fields without altering signed download URLs."""
    text = html.unescape(str(value or "")).strip().strip("\ufeff")
    if not text:
        return ""
    # File/folder paths are sometimes returned URL-encoded by the webpage API.
    # Decode at most twice so nested percent encoding is handled predictably.
    for _ in range(2):
        decoded = urllib.parse.unquote(text)
        if decoded == text:
            break
        text = decoded
    return str(normalize_text(text)).strip()


def _normalize_codearts_web_download_url(value: object, base_url: Optional[str] = None) -> Optional[str]:
    text = html.unescape(str(value or "")).strip()
    if not text or text.lower() in {"null", "none", "undefined", "about:blank", "-"}:
        return None
    # A few deployments return the complete URL percent-encoded.  Do not
    # unquote normal signed URLs because doing so could change their signature.
    if not re.match(r"^https?://", text, re.I) and re.search(r"https?%3a", text, re.I):
        text = urllib.parse.unquote(text)
    if text.startswith("//"):
        base_scheme = urllib.parse.urlsplit(str(base_url or "")).scheme or "https"
        text = f"{base_scheme}:{text}"
    elif text.startswith("/") and base_url:
        text = urllib.parse.urljoin(str(base_url).rstrip("/") + "/", text)
    if not re.match(r"^https?://", text, re.I):
        return None
    return text


def _codearts_web_download_candidates(
    requested_uri: object,
    file_detail: Optional[dict],
    *,
    base_url: Optional[str] = None,
) -> list[str]:
    detail = file_detail or {}
    raw_candidates = [
        detail.get("download_url_with_id"),
        detail.get("downloadUrlWithId"),
        detail.get("download_url"),
        detail.get("downloadUrl"),
        requested_uri,
    ]
    candidates: list[str] = []
    for raw in raw_candidates:
        normalized = _normalize_codearts_web_download_url(raw, base_url)
        if normalized and normalized not in candidates:
            candidates.append(normalized)
    return candidates


def _codearts_web_click_target(
    repo: Optional[Repository],
    file_detail: Optional[dict],
    preferred_name: Optional[str] = None,
) -> dict:
    detail = dict(file_detail or {})
    listing = detail.get("_list") if isinstance(detail.get("_list"), dict) else {}
    artifact_name = _normalize_codearts_web_display_text(
        preferred_name
        or getattr(repo, "name", None)
        or detail.get("name")
        or listing.get("name")
    )
    listing_directory = _normalize_codearts_web_display_text(
        detail.get("_directory_path")
        or listing.get("_directory_path")
    )
    display_path = _normalize_codearts_web_display_text(
        getattr(repo, "display_path", None)
        or detail.get("repo_file_path")
        or detail.get("repoFilePath")
        or detail.get("path")
        or listing.get("repoFilePath")
        or listing.get("path")
        or (
            f"{listing_directory.rstrip('/')}/{artifact_name}"
            if listing_directory and artifact_name
            else ""
        )
        or artifact_name
    )
    path_parts = [
        part
        for part in display_path.replace("\\", "/").strip("/").split("/")
        if part
    ]
    if path_parts and artifact_name and path_parts[-1] == artifact_name:
        folder_segments = path_parts[:-1]
    else:
        folder_segments = path_parts
    artifact_id = str(
        detail.get("id")
        or detail.get("fileId")
        or detail.get("file_id")
        or listing.get("id")
        or listing.get("fileId")
        or ""
    ).strip()
    parent_id = str(
        detail.get("parentId")
        or detail.get("parent_id")
        or listing.get("parentId")
        or listing.get("parent_id")
        or ""
    ).strip()
    return {
        "artifactName": artifact_name,
        "displayPath": display_path,
        "folderSegments": folder_segments,
        "artifactId": artifact_id,
        "parentId": parent_id,
    }


def _sanitize_codearts_web_diagnostics(value):
    """Persist replay diagnostics without ever retaining browser credential values."""
    forbidden = {"cookie", "set-cookie", "cftk", "authorization", "password", "x-auth-token", "token"}
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            normalized_key = str(key).lower()
            if normalized_key in forbidden:
                result[str(key)] = "***"
            elif isinstance(item, str) and (
                normalized_key in {"url", "uri", "download_uri", "requested_url", "final_url", "repository_url"}
                or normalized_key.endswith("_url")
                or normalized_key.endswith("_uri")
            ):
                result[str(key)] = _sanitize_log_url(item)
            else:
                result[str(key)] = _sanitize_codearts_web_diagnostics(item)
        return result
    if isinstance(value, list):
        return [_sanitize_codearts_web_diagnostics(item) for item in value]
    if isinstance(value, tuple):
        return [_sanitize_codearts_web_diagnostics(item) for item in value]
    if isinstance(value, str):
        return _sanitize_log_text(value)
    return value


def _codearts_web_runtime_script() -> tuple[Path, Path, Path]:
    # Keep the proven browser implementation as a standalone runtime asset.  It owns
    # the persistent Chrome profile and never exposes cookies to the backend.
    configured = str(os.environ.get("PCIDS_CODEARTS_WEB_RUNTIME") or "").strip()
    root = Path(__file__).resolve().parents[2]
    runtime = Path(configured) if configured else root / "tools" / "codearts_release_debugger" / "browser_runtime"
    script = runtime / "codearts_web_session.js"
    bundled_node = runtime / "node_modules" / "node" / "bin" / ("node.exe" if os.name == "nt" else "node")
    configured_node_value = str(os.environ.get("PCIDS_NODE_BIN") or "").strip()
    configured_node = Path(configured_node_value) if configured_node_value else None
    # The desktop process exposes its Electron executable through
    # PCIDS_NODE_BIN. With ELECTRON_RUN_AS_NODE=1 this reuses Electron 22's
    # embedded Node runtime, which starts on Windows 7. The separately bundled
    # Node 16 executable rejects Windows 7 before this script can run.
    node = configured_node if configured_node and configured_node.is_file() else bundled_node
    if not script.is_file() or not node.is_file():
        raise RuntimeError(f"CodeArts 页面会话运行组件不完整：{runtime}")
    return node, script, runtime


def _codearts_web_child_env(runtime: Path) -> dict:
    child_env = dict(os.environ)
    child_env["NODE_PATH"] = str(runtime / "node_modules")
    # This only affects the bundled-Node fallback. Electron-as-Node ignores it.
    child_env.setdefault("NODE_SKIP_PLATFORM_CHECK", "1")
    return child_env


def _codearts_web_snapshot_status(sync_meta: Optional[dict]) -> tuple[bool, list[str]]:
    """Return whether a browser sync produced a complete, safe-to-apply snapshot."""
    source = sync_meta if isinstance(sync_meta, dict) else {}
    summary = source.get("summary") if isinstance(source.get("summary"), dict) else {}
    reasons: list[str] = []

    snapshot_complete = summary.get("snapshotComplete")
    if snapshot_complete is False:
        reasons.append("browser_runtime_marked_snapshot_incomplete")
    elif snapshot_complete is not True:
        # Compatibility with older workstation runtimes that predate the
        # explicit snapshotComplete flag. Accept only snapshots whose counters
        # prove every discovered file was expanded and whose error collections
        # are explicitly present and empty.
        file_count = summary.get("fileCount")
        detail_success_count = summary.get("detailSuccessCount")
        directory_errors_value = summary.get("directoryErrors")
        detail_errors_value = summary.get("detailErrors")
        has_legacy_completion_evidence = (
            isinstance(file_count, int)
            and file_count >= 0
            and isinstance(detail_success_count, int)
            and detail_success_count >= file_count
            and isinstance(directory_errors_value, list)
            and isinstance(detail_errors_value, list)
            and not directory_errors_value
            and not detail_errors_value
        )
        if not has_legacy_completion_evidence:
            reasons.append("browser_runtime_did_not_confirm_snapshot_complete")

    directory_errors = summary.get("directoryErrors")
    if isinstance(directory_errors, list) and directory_errors:
        reasons.append(f"directory_errors={len(directory_errors)}")

    detail_errors = summary.get("detailErrors")
    if isinstance(detail_errors, list) and detail_errors:
        reasons.append(f"detail_errors={len(detail_errors)}")

    return not reasons, reasons


def _list_codearts_web_private_files(cfg: dict) -> tuple[list[dict], dict]:
    trace_id = f"web-list-{uuid.uuid4().hex[:12]}"
    started_at = time.monotonic()
    project_id = str(cfg.get("project_id") or "").strip()
    devops_url = _resolve_codearts_devops_url(cfg)
    repository_url = f"{devops_url}/cloudartifact/project/{urllib.parse.quote(project_id, safe='')}/private/repoView/detail"
    _log_event(
        "repository.codearts_web.list.begin",
        trace_id=trace_id,
        project_id=project_id,
        repository_url=repository_url,
    )
    with tempfile.TemporaryDirectory(prefix="pcids_codearts_web_") as temp_dir:
        config_path = Path(temp_dir) / "config.json"
        result_path = Path(temp_dir) / "result.json"
        progress_path = Path(temp_dir) / "progress.json"
        config_path.write_text(json.dumps({
            "domain": str(cfg.get("domain_name") or ""), "username": str(cfg.get("username") or ""),
            "password": str(cfg.get("password") or ""), "projectId": project_id,
            "repositoryUrl": repository_url, "repositoryPrefix": f"{devops_url}/cloudartifact/project/{project_id}/",
            "apiUrl": f"{devops_url}/cloudartifact/v1/files/list", "payload": {"pageNo": 1, "pageSize": 50},
            "progressPath": str(progress_path),
        }, ensure_ascii=False), encoding="utf-8")
        node, script, runtime = _codearts_web_runtime_script()
        child_env = _codearts_web_child_env(runtime)
        _log_event(
            "repository.codearts_web.runtime.selected",
            trace_id=trace_id,
            project_id=project_id,
            node_path=str(node),
            node_source="desktop_electron" if str(os.environ.get("PCIDS_NODE_BIN") or "").strip() == str(node) else "bundled_node",
            script_path=str(script),
            node_path_exists=node.is_file(),
            node_modules_exists=(runtime / "node_modules").is_dir(),
            electron_run_as_node=child_env.get("ELECTRON_RUN_AS_NODE") == "1",
        )
        try:
            completed = subprocess.run(
                [str(node), str(script), str(config_path), str(result_path)],
                cwd=str(script.parent), env=child_env, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=1800,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        except Exception as exc:
            _log_event(
                "repository.codearts_web.runtime.launch_failed",
                level="error",
                trace_id=trace_id,
                project_id=project_id,
                node_path=str(node),
                script_path=str(script),
                error_type=type(exc).__name__,
                error=str(exc),
            )
            raise RuntimeError(f"CodeArts Web 同步运行组件启动失败：{exc}") from exc
        raw = normalize_text_payload(
            json.loads(result_path.read_text(encoding="utf-8-sig"))
        ) if result_path.exists() else {}
        progress = normalize_text_payload(
            json.loads(progress_path.read_text(encoding="utf-8-sig"))
        ) if progress_path.exists() else {}
    if completed.returncode or raw.get("error"):
        error_text = raw.get("error") or getattr(completed, "stderr", "")[-2000:] or "CodeArts 页面会话同步失败"
        _log_event(
            "repository.codearts_web.list.failed",
            level="error",
            trace_id=trace_id,
            project_id=project_id,
            exit_code=completed.returncode,
            elapsed_ms=round((time.monotonic() - started_at) * 1000),
            stdout_tail=getattr(completed, "stdout", "")[-2000:],
            stderr_tail=getattr(completed, "stderr", "")[-2000:],
            error=str(error_text),
            progress=progress,
            login_diagnostics=raw.get("loginDiagnostics") or [],
        )
        raise RuntimeError(error_text)
    response = raw.get("response") or {}
    body = response.get("body") or {}
    if not response.get("ok"):
        error_text = f"CodeArts 页面会话失效（HTTP {response.get('status')}）：{((body.get('error') or {}).get('message') or '')}"
        _log_event(
            "repository.codearts_web.list.session_failed",
            level="error",
            trace_id=trace_id,
            project_id=project_id,
            http_status=response.get("status"),
            elapsed_ms=round((time.monotonic() - started_at) * 1000),
            diagnostics=raw.get("summary") or {},
        )
        raise RuntimeError(error_text)
    entries = ((body.get("result") or {}).get("data") or [])
    remote_project = raw.get("project") if isinstance(raw.get("project"), dict) else {}
    remote_project_name = _normalize_codearts_web_display_text(
        remote_project.get("name")
        or (raw.get("summary") or {}).get("remoteProjectName")
        or (raw.get("summary") or {}).get("remote_project_name")
    )
    files, folders = [], []
    for item in entries:
        if not isinstance(item, dict):
            continue
        item_type = str(item.get("type") or (item.get("_list") or {}).get("type") or "").lower()
        if item_type in {"folder", "directory", "dir"}:
            folders.append(item)
            continue
        detail = dict(normalize_text_payload(item.get("_detail") or item))
        listing = dict(normalize_text_payload(item.get("_list") or {}))
        name = _normalize_codearts_web_display_text(
            detail.get("name") or listing.get("name") or "artifact.bin"
        ) or "artifact.bin"
        directory_path = _normalize_codearts_web_display_text(
            item.get("_directory_path")
            or listing.get("_directory_path")
        )
        display_path = _normalize_codearts_web_display_text(
            detail.get("repoFilePath")
            or detail.get("path")
            or listing.get("repoFilePath")
            or listing.get("path")
            or (
                f"{directory_path.rstrip('/')}/{name}"
                if directory_path
                else ""
            )
            or name
        )
        if not display_path.startswith("/"):
            display_path = "/" + display_path
        download_candidates = _codearts_web_download_candidates(
            None,
            detail,
            base_url=devops_url,
        )
        download_uri = download_candidates[0] if download_candidates else ""
        detail.update({
            "download_url": _normalize_codearts_web_download_url(detail.get("downloadUrl"), devops_url),
            "download_url_with_id": _normalize_codearts_web_download_url(detail.get("downloadUrlWithId"), devops_url),
            "download_candidates": download_candidates,
            "repo_file_path": display_path,
            "_list": listing,
        })
        _canonicalize_codearts_web_file_metadata(detail, listing, item)
        detail["web_click_target"] = _codearts_web_click_target(
            None,
            detail,
            preferred_name=name,
        )
        project_name = remote_project_name
        files.append({"project_id": project_id, "project_name": project_name, "remote_repo_id": "web-private",
            "name": name, "display_path": display_path, "display_size": detail.get("size"), "download_uri": download_uri,
            "repo_detail": {"name": project_name, "project_name": project_name, "repository_mode": "private", "private_source": "web", "web_url": repository_url},
            "file_detail": detail})
    # Empty folders are retained as metadata; the common tree builder receives the
    # same normalized files, while folder paths below are materialized by the sync.
    raw_summary = raw.get("summary") if isinstance(raw.get("summary"), dict) else {}
    snapshot_complete, snapshot_incomplete_reasons = _codearts_web_snapshot_status(
        {"summary": raw_summary}
    )
    diagnostics = _sanitize_codearts_web_diagnostics({
        "trace_id": trace_id,
        "summary": raw_summary,
        "snapshot_complete": snapshot_complete,
        "snapshot_incomplete_reasons": snapshot_incomplete_reasons,
        "request_records": raw.get("requestRecords") or [],
        "folders": folders,
        "remote_project": {
            "id": str(remote_project.get("id") or project_id).strip() or project_id,
            "name": remote_project_name,
            "source": str(remote_project.get("source") or "").strip() or None,
        },
    })
    _log_event(
        "repository.codearts_web.list.success",
        trace_id=trace_id,
        project_id=project_id,
        elapsed_ms=round((time.monotonic() - started_at) * 1000),
        file_count=len(files),
        folder_count=len(folders),
        remote_project_name=remote_project_name or None,
        files=[
            {
                "name": item.get("name"),
                "display_path": item.get("display_path"),
                "version": _extract_repository_version(item, item.get("file_detail")),
                "created_time": (item.get("file_detail") or {}).get("created_time"),
                "modified_time": (item.get("file_detail") or {}).get("modified_time"),
                "web_click_target": (item.get("file_detail") or {}).get("web_click_target"),
                "file_detail_keys": sorted(str(key) for key in (item.get("file_detail") or {}).keys()),
            }
            for item in files
        ],
        request_count=len(diagnostics.get("request_records") or []),
        browser_stdout_tail=getattr(completed, "stdout", "")[-2000:],
        progress=progress,
        snapshot_complete=snapshot_complete,
        snapshot_incomplete_reasons=snapshot_incomplete_reasons,
        login_diagnostics=(raw.get("summary") or {}).get("loginDiagnostics") or raw.get("loginDiagnostics") or [],
        interfaces=[
            str(item.get("interface") or "")
            for item in diagnostics.get("request_records") or []
            if isinstance(item, dict)
        ],
    )
    return files, diagnostics


def _run_codearts_web_download_to_path(
    *,
    cfg: dict,
    download_uri: str,
    output_path: str,
    click_target: Optional[dict] = None,
    trace_id: Optional[str] = None,
    download_progress: Optional[DownloadProgress] = None,
) -> list[dict]:
    """Download one webpage-only artifact through the authenticated browser session."""
    trace_id = trace_id or f"web-download-{uuid.uuid4().hex[:12]}"
    started_at = time.monotonic()
    project_id = str(cfg.get("project_id") or "").strip()
    base = _resolve_codearts_devops_url(cfg)
    normalized_download_uri = _normalize_codearts_web_download_url(download_uri, base)
    normalized_click_target = dict(click_target or {})
    artifact_name = _normalize_codearts_web_display_text(
        normalized_click_target.get("artifactName")
    )
    if not artifact_name:
        raise RuntimeError("网页制品缺少文件名称，无法在页面中定位下载行")
    raw_path = Path(output_path)
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    _log_event(
        "repository.codearts_web.download.begin",
        trace_id=trace_id,
        project_id=project_id,
        download_uri=normalized_download_uri or None,
        click_target=normalized_click_target,
        output_path=str(raw_path),
    )
    with tempfile.TemporaryDirectory(prefix="pcids_codearts_web_download_") as temp_dir:
        config_path = Path(temp_dir) / "config.json"
        result_path = Path(temp_dir) / "result.json"
        progress_path = Path(temp_dir) / "progress.json"
        browser_progress_config = {}
        if download_progress is not None:
            downloads_dir = Path(temp_dir) / "downloads"
            downloads_dir.mkdir()
            download_progress.watch_browser_download(downloads_dir)
            browser_progress_config["downloadProgressDir"] = str(downloads_dir)
        quoted_project_id = urllib.parse.quote(project_id, safe="")
        config_path.write_text(json.dumps({
            "domain": cfg.get("domain_name") or "",
            "username": cfg.get("username") or "",
            "password": cfg.get("password") or "",
            "projectId": project_id,
            "repositoryUrl": f"{base}/cloudartifact/project/{quoted_project_id}/private/repoView/detail",
            "repositoryPrefix": f"{base}/cloudartifact/project/{quoted_project_id}/",
            "payload": {"pageNo": 1, "pageSize": 50},
            "downloadUrl": normalized_download_uri or "",
            "downloadTarget": normalized_click_target,
            "downloadOutputPath": str(raw_path),
            "progressPath": str(progress_path),
            **browser_progress_config,
        }, ensure_ascii=False), encoding="utf-8")
        node, script, runtime = _codearts_web_runtime_script()
        env = _codearts_web_child_env(runtime)
        _log_event(
            "repository.codearts_web.download.runtime.selected",
            trace_id=trace_id,
            project_id=project_id,
            node_path=str(node),
            node_source="desktop_electron" if str(os.environ.get("PCIDS_NODE_BIN") or "").strip() == str(node) else "bundled_node",
            script_path=str(script),
            node_path_exists=node.is_file(),
            node_modules_exists=(runtime / "node_modules").is_dir(),
            electron_run_as_node=env.get("ELECTRON_RUN_AS_NODE") == "1",
        )
        try:
            result = subprocess.run(
                [str(node), str(script), str(config_path), str(result_path)],
                cwd=str(script.parent), env=env, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=1800,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        except Exception as exc:
            _log_event(
                "repository.codearts_web.download.runtime.launch_failed",
                level="error",
                trace_id=trace_id,
                project_id=project_id,
                node_path=str(node),
                script_path=str(script),
                error_type=type(exc).__name__,
                error=str(exc),
            )
            raise RuntimeError(f"CodeArts Web 下载运行组件启动失败：{exc}") from exc
        report = normalize_text_payload(
            json.loads(result_path.read_text(encoding="utf-8-sig"))
        ) if result_path.exists() else {}
        progress = normalize_text_payload(
            json.loads(progress_path.read_text(encoding="utf-8-sig"))
        ) if progress_path.exists() else {}
        raw_size = raw_path.stat().st_size if raw_path.is_file() else 0
        response_ok = bool((report.get("response") or {}).get("ok"))
        request_records = list(report.get("requestRecords") or [])
        if report.get("downloadDiagnostic") and not request_records:
            request_records.append(report["downloadDiagnostic"])
        if result.returncode or report.get("error") or not response_ok or raw_size <= 0:
            error_text = (
                report.get("error")
                or progress.get("message")
                or getattr(result, "stderr", "")[-2000:]
                or "页面会话下载失败"
            )
            _log_event(
                "repository.codearts_web.download.failed",
                level="error",
                trace_id=trace_id,
                project_id=project_id,
                exit_code=result.returncode,
                elapsed_ms=round((time.monotonic() - started_at) * 1000),
                stdout_tail=getattr(result, "stdout", "")[-2000:],
                stderr_tail=getattr(result, "stderr", "")[-2000:],
                error=str(error_text),
                progress=progress,
                raw_size=raw_size,
                response_ok=response_ok,
                diagnostics=request_records,
            )
            raise RuntimeError(error_text)
        _log_event(
            "repository.codearts_web.download.received",
            trace_id=trace_id,
            project_id=project_id,
            raw_size=raw_size,
            progress=progress,
            browser_stdout_tail=getattr(result, "stdout", "")[-2000:],
            diagnostics=request_records,
        )
    return _sanitize_codearts_web_diagnostics(request_records)


def _encrypt_codearts_web_download(
    *,
    cfg: dict,
    download_uri: str,
    destination_path: str,
    original_name: str,
    click_target: Optional[dict] = None,
    trace_id: Optional[str] = None,
    download_progress: Optional[DownloadProgress] = None,
):
    """Use the browser session for authenticated webpage downloads, then reuse storage encryption."""
    trace_id = trace_id or f"web-download-{uuid.uuid4().hex[:12]}"
    started_at = time.monotonic()
    project_id = str(cfg.get("project_id") or "").strip()
    with tempfile.TemporaryDirectory(prefix="pcids_codearts_web_encrypt_") as temp_dir:
        raw_path = Path(temp_dir) / "download.bin"
        diagnostics = _run_codearts_web_download_to_path(
            cfg=cfg,
            download_uri=download_uri,
            output_path=str(raw_path),
            click_target=click_target,
            trace_id=trace_id,
            **({"download_progress": download_progress} if download_progress is not None else {}),
        )
        if download_progress is not None:
            size = raw_path.stat().st_size
            download_progress.update("saving", size, size)
        with raw_path.open("rb") as source:
            stored = store_encrypted_artifact(source, destination_path, original_name=original_name)
    _log_event(
        "repository.codearts_web.download.encrypted",
        trace_id=trace_id,
        project_id=project_id,
        elapsed_ms=round((time.monotonic() - started_at) * 1000),
        plaintext_size=stored.plaintext_size,
        md5=stored.md5,
        sha256=stored.sha256,
        destination_path=destination_path,
    )
    return stored, diagnostics


def _get_project_codearts_sync_config(
    db: Session,
    project_id: str,
    current_user: User,
) -> dict:
    normalized_project_id = str(project_id or "").strip()
    if not normalized_project_id:
        raise HTTPException(status_code=400, detail="项目ID未配置完整")

    project_key = f"proj_{normalized_project_id}"
    stored = _get_project_codearts_config_raw(db, project_key, current_user)
    if not stored:
        raise HTTPException(status_code=400, detail="当前项目尚未保存 CodeArts 配置，请先完成项目配置")

    configured_project_id = str(stored.get("project_id") or "").strip()
    if configured_project_id != normalized_project_id:
        raise HTTPException(status_code=409, detail="当前项目与已保存的 CodeArts 配置不一致，请重新配置该项目")

    configured_region = str(stored.get("region") or "").strip()
    if not configured_region:
        raise HTTPException(status_code=400, detail="当前项目未配置 CodeArts 区域")
    _validate_codearts_region(configured_region)

    config = _build_effective_codearts_config(stored)
    # A project ID is a display fallback, not a user-supplied name.
    config["project_name"] = str(normalize_text(stored.get("project_name") or "")).strip()
    return config


def _normalize_relative_path(path_value: Optional[str], fallback_name: Optional[str] = None) -> str:
    path_text = str(path_value or "").strip()
    if not path_text or path_text == "/":
        safe_name = str(fallback_name or "").strip() or "unknown"
        return f"/{safe_name}"
    return re.sub(r"^/+", "/", path_text)


def _extract_result_dict(payload: dict) -> dict:
    result = payload.get("result")
    return result if isinstance(result, dict) else {}


def _parse_display_size_to_bytes(display_size: Optional[str]) -> Optional[int]:
    text = str(display_size or "").strip()
    if not text:
        return None
    match = re.search(r"([\d\.]+)\s*([KMG]?B)", text, re.I)
    if not match:
        return None
    number = float(match.group(1))
    unit = match.group(2).upper()
    if unit == "KB":
        return int(number * 1024)
    if unit == "MB":
        return int(number * 1024 * 1024)
    if unit == "GB":
        return int(number * 1024 * 1024 * 1024)
    return int(number)


def _raise_codearts_error(prefix: str, payload: dict, url: str) -> None:
    if payload.get("error"):
        err_obj = payload.get("error", {})
        raise Exception(f"{prefix}: {err_obj.get('reason', '未知错误')} (URL: {url})")
    if payload.get("status") == "error":
        reason = payload.get("message") or payload.get("error_msg") or payload.get("reason") or "未知错误"
        raise Exception(f"{prefix}: {reason} (URL: {url})")
    if payload.get("error_code") or payload.get("error_msg"):
        raise Exception(f"{prefix}: {payload.get('error_msg', '未知错误')} (URL: {url})")


def _compose_codearts_file_path(path_value: Optional[str], name: Optional[str]) -> str:
    base_path = str(path_value or "").strip()
    filename = str(name or "").strip()
    if not base_path:
        return _normalize_relative_path(filename or "/", filename)
    normalized = _normalize_relative_path(base_path, filename)
    if normalized.endswith("/"):
        normalized = normalized.rstrip("/")
    if filename:
        tail = normalized.rsplit("/", 1)[-1]
        if tail == filename:
            return normalized if normalized.startswith("/") else f"/{normalized}"
        if normalized in ("", "/"):
            return f"/{filename}"
        return f"{normalized}/{filename}"
    return normalized or "/"


def _compose_codearts_file_name(project_id: str, path_value: Optional[str], name: Optional[str]) -> str:
    relative = _compose_codearts_file_path(path_value, name)
    return f"{project_id}{relative}"


def _coerce_size_bytes(raw_size: Optional[object], display_size: Optional[str] = None) -> Optional[int]:
    if raw_size not in (None, ""):
        text = str(raw_size).strip()
        if text.isdigit():
            return int(text)
        parsed = _parse_display_size_to_bytes(text)
        if parsed is not None:
            return parsed
    return _parse_display_size_to_bytes(display_size)


def _sanitize_download_filename(filename: Optional[str]) -> str:
    raw = str(filename or "").strip() or "artifact.bin"
    sanitized = re.sub(r'[\\/:*?"<>|]+', "_", raw).strip(" .")
    return sanitized or f"artifact_{uuid.uuid4().hex}.bin"


def _guess_download_filename(download_uri: str, preferred_name: Optional[str] = None) -> str:
    import urllib.parse

    parsed = urllib.parse.urlparse(str(download_uri or "").strip())
    path_name = urllib.parse.unquote(Path(parsed.path).name or "")
    return _sanitize_download_filename(preferred_name or path_name or "artifact.bin")


def _unique_download_path(root_dir: str, filename: str) -> str:
    candidate = Path(root_dir) / filename
    if not candidate.exists():
        return str(candidate)
    stem = candidate.stem
    suffix = candidate.suffix
    return str(candidate.with_name(f"{stem}_{uuid.uuid4().hex[:8]}{suffix}"))


def _remove_temporary_download(path_value: str) -> None:
    try:
        Path(path_value).unlink(missing_ok=True)
    except TypeError:
        # Python 3.7 compatibility for older deployment helpers.
        try:
            if Path(path_value).exists():
                Path(path_value).unlink()
        except Exception:
            pass
    except Exception:
        pass


def _open_remote_download_stream(
    url: str,
    token: Optional[str] = None,
    username: Optional[str] = None,
    password: Optional[str] = None,
    timeout_seconds: int = 60,
):
    import urllib.request
    import urllib.error
    import base64

    headers = {}
    if username and password:
        encoded = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
        headers["Authorization"] = f"Basic {encoded}"
    elif token:
        headers["X-Auth-Token"] = token
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        return _urlopen(req, timeout_seconds)
    except urllib.error.HTTPError as exc:
        try:
            response_body = exc.read().decode("utf-8", errors="ignore").strip()
        except Exception:
            response_body = ""
        detail = response_body[:500] if response_body else str(exc.reason or "").strip()
        suffix = f"：{detail}" if detail else ""
        raise RuntimeError(f"CodeArts 下载接口返回 HTTP {exc.code}{suffix}") from exc


def _encrypt_remote_artifact_to_storage(
    *,
    download_uri: str,
    destination_path: str,
    original_name: Optional[str],
    token: Optional[str] = None,
    username: Optional[str] = None,
    password: Optional[str] = None,
    timeout_seconds: int = 60,
    download_progress: Optional[DownloadProgress] = None,
):
    upstream = _open_remote_download_stream(
        download_uri,
        token=token,
        username=username,
        password=password,
        timeout_seconds=timeout_seconds,
    )
    try:
        if download_progress is None:
            return store_encrypted_artifact(upstream, destination_path, original_name=original_name)
        try:
            total = max(0, int(upstream.headers.get("Content-Length", ""))) or None
        except (TypeError, ValueError):
            total = None
        download_progress.update("downloading", 0, total)
        return store_encrypted_artifact(
            upstream, destination_path, original_name=original_name,
            on_progress=lambda received: download_progress.update("downloading", received, total),
        )
    finally:
        try:
            upstream.close()
        except Exception:
            pass


def _get_project_codearts_config_raw(db: Optional[Session], project_key: Optional[str], current_user: User) -> dict:
    if db is not None and project_key:
        setting = db.query(RepositoryProjectSetting).filter(RepositoryProjectSetting.project_key == project_key).first()
        project_cfg = _safe_json_loads(getattr(setting, "codearts_config_json", None)) if setting else {}
        if project_cfg:
            return project_cfg
        legacy_cfg = _safe_json_loads(getattr(current_user, "codearts_config_json", None))
        legacy_project_id = str(legacy_cfg.get("project_id") or "").strip()
        if legacy_project_id and project_key == f"proj_{legacy_project_id}":
            return legacy_cfg
        return {}
    return {}


def _get_project_codearts_config(db: Optional[Session], project_key: Optional[str], current_user: User) -> dict:
    return _build_effective_codearts_config(_get_project_codearts_config_raw(db, project_key, current_user))


def _save_project_codearts_config(db: Session, project_key: str, config: dict, current_user: User) -> None:
    setting = db.query(RepositoryProjectSetting).filter(RepositoryProjectSetting.project_key == project_key).first()
    if not setting:
        setting = RepositoryProjectSetting(project_key=project_key)
    stored_config = dict(config or {})
    stored_config.pop("devops_url", None)
    setting.codearts_config_json = json.dumps(stored_config, ensure_ascii=False)
    setting.updated_by_user_id = current_user.id
    db.add(setting)


def _prepare_codearts_download_config(
    raw_cfg: Optional[dict],
    *,
    repository_mode: Optional[str] = None,
) -> dict:
    raw_cfg = dict(raw_cfg or {})
    effective_repository_mode = _normalize_codearts_repository_mode(repository_mode or raw_cfg.get("repository_mode"))
    if repository_mode is not None:
        raw_cfg = {**raw_cfg, "repository_mode": effective_repository_mode}
    cfg = _build_effective_codearts_config(raw_cfg)
    if _is_codearts_web_private_config(cfg):
        return cfg
    enabled = bool(cfg.get("enabled"))
    domain_name = str(cfg.get("domain_name") or "").strip()
    username = str(cfg.get("username") or "").strip()
    password = str(cfg.get("password") or "").strip()
    region = str(cfg.get("region") or "").strip()

    if not enabled:
        raise HTTPException(status_code=400, detail="CodeArts 未启用")
    if not domain_name or not username or not password:
        raise HTTPException(status_code=400, detail="IAM认证信息(账号名/用户名/密码)未配置完整")
    if not region:
        raise HTTPException(status_code=400, detail="当前项目未配置 CodeArts 区域")
    _validate_codearts_region(region)
    if effective_repository_mode == _CODEARTS_REPOSITORY_MODE_PRIVATE:
        project_id = str(cfg.get("project_id") or "").strip()
        if not project_id:
            raise HTTPException(status_code=400, detail="私有库项目 ID 未配置完整")
    return cfg


def _authenticate_codearts_download_config(cfg: dict) -> str:
    effective_repository_mode = _normalize_codearts_repository_mode(cfg.get("repository_mode"))
    domain_name = str(cfg.get("domain_name") or "").strip()
    username = str(cfg.get("username") or "").strip()
    password = str(cfg.get("password") or "").strip()
    region = str(cfg.get("region") or "").strip()
    if effective_repository_mode == _CODEARTS_REPOSITORY_MODE_PRIVATE:
        token, _ = _get_private_iam_token_context(
            domain_name,
            username,
            password,
            region,
            str(cfg.get("project_id") or "").strip(),
            iam_token_url=cfg.get("iam_token_url"),
        )
        return token
    return _get_iam_token(
        domain_name,
        username,
        password,
        region,
        iam_token_url=cfg.get("iam_token_url"),
    )


def _build_codearts_download_context(
    current_user: User,
    db: Optional[Session] = None,
    project_key: Optional[str] = None,
    *,
    repository_mode: Optional[str] = None,
) -> tuple[dict, str]:
    raw_cfg = _get_project_codearts_config_raw(db, project_key, current_user)
    cfg = _prepare_codearts_download_config(raw_cfg, repository_mode=repository_mode)
    if _is_codearts_web_private_config(cfg):
        return cfg, ""
    region = str(cfg.get("region") or "").strip()

    try:
        token = _authenticate_codearts_download_config(cfg)
    except HTTPException:
        raise
    except Exception as e:
        status_code, detail = _codearts_auth_error(e, region)
        raise HTTPException(status_code=status_code, detail=detail)
    return cfg, token


async def _build_codearts_download_context_async(
    current_user: User,
    db: Optional[Session] = None,
    project_key: Optional[str] = None,
    *,
    repository_mode: Optional[str] = None,
) -> tuple[dict, str]:
    # Keep all SQLAlchemy access on the request thread. Only remote IAM I/O is
    # delegated so a slow CodeArts endpoint cannot block the ASGI event loop.
    raw_cfg = _get_project_codearts_config_raw(db, project_key, current_user)
    cfg = _prepare_codearts_download_config(raw_cfg, repository_mode=repository_mode)
    if _is_codearts_web_private_config(cfg):
        return cfg, ""
    region = str(cfg.get("region") or "").strip()
    try:
        token = await asyncio.to_thread(_authenticate_codearts_download_config, cfg)
    except HTTPException:
        raise
    except Exception as e:
        status_code, detail = _codearts_auth_error(e, region)
        raise HTTPException(status_code=status_code, detail=detail)
    return cfg, token


def _get_codearts_project_list(base_url: str, token: str) -> list[dict]:
    last_error: Optional[Exception] = None
    tried_paths: list[str] = []
    for path in _DEFAULT_CODEARTS_PROJECT_LIST_PATHS:
        url = f"{base_url}{path}"
        tried_paths.append(url)
        try:
            resp = _http_post_json(
                url,
                payload={"search_type": "project", "page_no": 1, "page_size": 100},
                token=token,
            )
            _raise_codearts_error("获取项目信息失败", resp, url)
            return _extract_list(resp)
        except Exception as e:
            last_error = e
            if "404" in str(e):
                continue
            raise
    raise Exception(f"获取项目信息失败，已尝试: {', '.join(tried_paths)}；最后错误: {last_error}")


def _get_codearts_project_versions(base_url: str, token: str, project_id: str) -> list[dict]:
    last_error: Optional[Exception] = None
    tried_paths: list[str] = []
    for path_template in _DEFAULT_CODEARTS_VERSION_PATHS:
        path = _safe_format_path(path_template, project_id=project_id)
        url = f"{base_url}{path}"
        tried_paths.append(url)
        try:
            resp = _http_get_json(url, token=token)
            _raise_codearts_error("获取发布库文件失败", resp, url)
            return _extract_list(resp)
        except Exception as e:
            last_error = e
            if "404" in str(e):
                continue
            raise
    raise Exception(f"获取发布库文件失败，已尝试: {', '.join(tried_paths)}；最后错误: {last_error}")


def _normalize_codearts_release_parent_path(path_value: Optional[str]) -> str:
    path_text = str(path_value or "").strip().replace("\\", "/")
    if not path_text or path_text == "/":
        return "/"
    normalized = re.sub(r"/+", "/", f"/{path_text.strip('/')}")
    return normalized if normalized.endswith("/") else f"{normalized}/"


def _extract_codearts_release_filename(item: dict, normalized_download_url: Optional[str], project_id: str) -> str:
    explicit = str(item.get("name") or item.get("file_name") or "").strip()
    if explicit:
        return explicit
    download_text = str(normalized_download_url or "").strip()
    if download_text:
        parsed = urllib.parse.urlsplit(download_text)
        query = urllib.parse.parse_qs(parsed.query, keep_blank_values=False)
        for key in ("filename", "file_name"):
            values = query.get(key) or []
            for value in values:
                candidate = urllib.parse.unquote(str(value or "").strip())
                if not candidate:
                    continue
                normalized = candidate.replace("\\", "/").strip("/")
                project_prefix = str(project_id or "").strip().strip("/")
                if project_prefix and normalized.startswith(project_prefix + "/"):
                    normalized = normalized[len(project_prefix) + 1 :]
                basename = posixpath.basename(normalized)
                if basename:
                    return basename
    return "unknown"


def _list_codearts_release_files(
    base_url: str,
    token: str,
    project_id: str,
    *,
    file_name: Optional[str] = None,
) -> list[dict]:
    limit = 100
    query_name = str(file_name or "").strip()
    last_error: Optional[Exception] = None
    tried_paths: list[str] = []
    _log_event(
        "repository.codearts_release_files.begin",
        project_id=project_id,
        base_url=base_url,
        file_name=query_name or None,
        api_path_templates=list(_DEFAULT_CODEARTS_RELEASE_FILES_PATHS),
    )
    for path_template in _DEFAULT_CODEARTS_RELEASE_FILES_PATHS:
        items: list[dict] = []
        # Keep the initial offset assumption explicit in logs so intranet
        # validation can confirm the real paging contract from the PDF API.
        offset = 1
        while True:
            query_variants: list[dict] = []
            if query_name:
                query_variants.append({"file_name": query_name, "limit": limit, "offset": offset})
                query_variants.append({"file_name": query_name, "offset": offset})
                query_variants.append({"file_name": query_name, "limit": 10, "offset": offset})
                if offset == 1:
                    query_variants.append({"file_name": query_name})
            else:
                query_variants.append({"limit": limit, "offset": offset})
                query_variants.append({"offset": offset})
                query_variants.append({"limit": 10, "offset": offset})
                if offset == 1:
                    query_variants.append({})

            page_resp: Optional[dict] = None
            for attempt_index, query_payload in enumerate(query_variants, start=1):
                query = urllib.parse.urlencode(query_payload)
                path = _safe_format_path(path_template, project_id=project_id, query=query)
                if query:
                    url = f"{base_url}{path}"
                else:
                    url = f"{base_url}/v2/{project_id}/release/files"
                if url not in tried_paths:
                    tried_paths.append(url)
                _log_event(
                    "repository.codearts_release_files.attempt",
                    project_id=project_id,
                    offset=offset,
                    limit=limit,
                    attempt_index=attempt_index,
                    query_payload=query_payload,
                    requested_url=url,
                )
                try:
                    page_resp = _http_get_json(url, token=token)
                    _raise_codearts_error("获取发布库文件列表失败", page_resp, url)
                    _log_event(
                        "repository.codearts_release_files.attempt_success",
                        project_id=project_id,
                        offset=offset,
                        attempt_index=attempt_index,
                        query_payload=query_payload,
                        requested_url=url,
                        response_item_count=len(_extract_list(page_resp)),
                        response_keys=sorted(list(_extract_result_dict(page_resp).keys()))[:20],
                    )
                    break
                except Exception as e:
                    last_error = e
                    _log_event(
                        "repository.codearts_release_files.attempt_failed",
                        level="warning",
                        project_id=project_id,
                        offset=offset,
                        attempt_index=attempt_index,
                        query_payload=query_payload,
                        requested_url=url,
                        error=_describe_http_exception(e),
                    )
                    # Keep trying the same PDF endpoint with different optional
                    # parameter combinations before giving up. Different hosted
                    # deployments reject different subsets of the documented
                    # optional query arguments with HTTP 400.
                    if "404" in str(e):
                        page_resp = None
                        break
                    continue

            if page_resp is None:
                if "404" in str(last_error):
                    break
                _log_event(
                    "repository.codearts_release_files.failed",
                    level="warning",
                    project_id=project_id,
                    tried_urls=tried_paths[-len(query_variants):],
                    final_error=_describe_http_exception(last_error),
                )
                raise last_error

            page_items = _extract_list(page_resp)
            if page_items:
                items.extend(page_items)
            result = _extract_result_dict(page_resp)
            try:
                total_records = int(result.get("total_records") or 0)
            except Exception:
                total_records = 0
            _log_event(
                "repository.codearts_release_files.page_loaded",
                project_id=project_id,
                offset=offset,
                page_item_count=len(page_items),
                accumulated_count=len(items),
                total_records=total_records or None,
            )
            if not page_items:
                _log_event(
                    "repository.codearts_release_files.success",
                    project_id=project_id,
                    total_count=len(items),
                    pagination_assumption="offset_starts_at_1_pending_intranet_confirmation",
                )
                return items
            next_offset = offset + len(page_items)
            if total_records and next_offset > total_records:
                _log_event(
                    "repository.codearts_release_files.success",
                    project_id=project_id,
                    total_count=len(items),
                    pagination_assumption="offset_starts_at_1_pending_intranet_confirmation",
                )
                return items
            if len(page_items) < limit:
                _log_event(
                    "repository.codearts_release_files.success",
                    project_id=project_id,
                    total_count=len(items),
                    pagination_assumption="offset_starts_at_1_pending_intranet_confirmation",
                )
                return items
            offset = next_offset
        if items:
            _log_event(
                "repository.codearts_release_files.success",
                project_id=project_id,
                total_count=len(items),
                pagination_assumption="offset_starts_at_1_pending_intranet_confirmation",
            )
            return items
    _log_event(
        "repository.codearts_release_files.failed",
        level="warning",
        project_id=project_id,
        tried_urls=tried_paths,
        final_error=_describe_http_exception(last_error) if last_error else None,
    )
    raise Exception(f"获取发布库文件列表失败，已尝试: {', '.join(tried_paths)}；最后错误: {last_error}")


def _get_codearts_release_file(
    base_url: str,
    token: str,
    project_id: str,
    path_value: Optional[str],
    name: Optional[str],
) -> dict:
    import urllib.parse

    file_name = str(name or "").strip()
    if not file_name:
        return {}
    query = urllib.parse.urlencode(
        {
            "file_path": _normalize_codearts_release_parent_path(path_value),
            "file_name": file_name,
        }
    )
    last_error: Optional[Exception] = None
    tried_paths: list[str] = []
    for path_template in _DEFAULT_CODEARTS_RELEASE_FILE_PATHS:
        path = _safe_format_path(path_template, project_id=project_id, query=query)
        url = f"{base_url}{path}"
        tried_paths.append(url)
        try:
            resp = _http_get_json(url, token=token)
            _raise_codearts_error("获取发布库文件版本信息失败", resp, url)
            return _extract_result_dict(resp)
        except Exception as e:
            last_error = e
            if "404" in str(e):
                continue
            raise
    raise Exception(f"获取发布库文件版本信息失败，已尝试: {', '.join(tried_paths)}；最后错误: {last_error}")


def _list_codearts_tree_children(
    base_url: str,
    token: str,
    project_id: str,
    parent_id: Optional[str] = None,
) -> list[dict]:
    last_error: Optional[Exception] = None
    tried_paths: list[str] = []
    for path in _DEFAULT_CODEARTS_TREE_LIST_PATHS:
        url = f"{base_url}{path}"
        tried_paths.append(url)
        try:
            items: list[dict] = []
            page_no = 1
            while True:
                payload = {
                    "project_id": project_id,
                    "page_no": page_no,
                    "page_size": 100,
                    "order_by": "name",
                    "sort": "asc",
                }
                if parent_id:
                    payload["parent_id"] = parent_id
                resp = _http_post_json(url, payload=payload, token=token)
                _raise_codearts_error("获取仓库目录树失败", resp, url)
                page_items = _extract_list(resp)
                if page_items:
                    items.extend(page_items)
                result = _extract_result_dict(resp)
                total_pages_raw = result.get("total_pages")
                try:
                    total_pages = int(total_pages_raw or 1)
                except Exception:
                    total_pages = 1
                if page_no >= max(total_pages, 1):
                    break
                page_no += 1
            return items
        except Exception as e:
            last_error = e
            if "404" in str(e):
                continue
            raise
    raise Exception(f"获取仓库目录树失败，已尝试: {', '.join(tried_paths)}；最后错误: {last_error}")


def _get_codearts_file_info(base_url: str, token: str, project_id: str, path_value: Optional[str], name: Optional[str]) -> dict:
    import urllib.parse

    file_name = _compose_codearts_file_name(project_id, path_value, name)
    last_error: Optional[Exception] = None
    tried_paths: list[str] = []
    query = urllib.parse.urlencode({"file_name": file_name})
    for path_template in _DEFAULT_CODEARTS_FILE_INFO_PATHS:
        path = _safe_format_path(path_template, project_id=project_id, query=query, file_name=file_name)
        url = f"{base_url}{path}"
        tried_paths.append(url)
        try:
            resp = _http_get_json(url, token=token)
            _raise_codearts_error("获取文件详情失败", resp, url)
            return _extract_result_dict(resp)
        except Exception as e:
            last_error = e
            if "404" in str(e):
                continue
            raise
    raise Exception(f"获取文件详情失败，已尝试: {', '.join(tried_paths)}；最后错误: {last_error}")


def _enrich_codearts_file_detail(
    base_url: str,
    token: str,
    project_id: str,
    item: dict,
    current_user: Optional[User] = None,
    user_log_context: Optional[dict] = None,
) -> dict:
    file_detail = dict(item.get("file_detail") or {})
    checksums = file_detail.get("checksums") if isinstance(file_detail.get("checksums"), dict) else {}
    repo_detail = item.get("repo_detail") if isinstance(item.get("repo_detail"), dict) else {}
    if _normalize_codearts_repository_mode(repo_detail.get("repository_mode")) == _CODEARTS_REPOSITORY_MODE_PRIVATE:
        return file_detail

    try:
        remote_detail = _get_codearts_file_info(
            base_url,
            token,
            project_id,
            item.get("display_path"),
            item.get("name"),
        )
    except Exception as exc:
        _log_event(
            "repository.codearts_sync.file_detail_fetch_failed",
            level="warning",
            **(dict(user_log_context) if user_log_context is not None else _current_user_log_context(current_user)),
            project_key=f"proj_{project_id}",
            file_name=str(item.get("name") or "").strip() or None,
            display_path=str(item.get("display_path") or "").strip() or None,
            error=str(exc),
        )
        return file_detail

    merged_detail = dict(file_detail)
    for key, value in remote_detail.items():
        if value not in (None, "", [], {}):
            merged_detail[key] = value
    # A version can change without any change to the file or its checksum.
    # Normalize detail-response versions before consulting tree-list metadata.
    if remote_version := _extract_repository_version(remote_detail):
        merged_detail["version"] = remote_version

    remote_checksums = remote_detail.get("checksums")
    if isinstance(remote_checksums, dict):
        merged_checksums = dict(checksums)
        for key, value in remote_checksums.items():
            if value not in (None, ""):
                merged_checksums[key] = value
        if merged_checksums:
            merged_detail["checksums"] = merged_checksums

    md5_value, sha256_value = _extract_checksums(merged_detail, remote_detail, item)
    if md5_value:
        merged_detail["md5"] = md5_value
    if sha256_value:
        merged_detail["sha256"] = sha256_value
    merged_checksums = dict(merged_detail.get("checksums") or {})
    if md5_value:
        merged_checksums["md5"] = md5_value
    if sha256_value:
        merged_checksums["sha256"] = sha256_value
    if merged_checksums:
        merged_detail["checksums"] = merged_checksums

    return merged_detail


def _build_project_stats(items: list[dict]) -> dict[str, dict]:
    stats: dict[str, dict] = {}
    for item in items:
        project_id = str(item.get("project_id") or "").strip()
        if not project_id:
            continue
        size = _coerce_size_bytes((item.get("file_detail") or {}).get("size"), item.get("display_size"))
        row = stats.setdefault(project_id, {"artifact_count": 0, "total_size_bytes": 0})
        row["artifact_count"] += 1
        row["total_size_bytes"] += int(size or 0)
    for row in stats.values():
        row["total_size_mb"] = round(row["total_size_bytes"] / (1024 * 1024), 2)
    return stats


def _list_codearts_project_files(base_url: str, token: str, project_info: dict) -> list[dict]:
    project_id = str(project_info.get("project_id") or "").strip()
    if not project_id:
        return []
    repo_name = str(project_info.get("repo_name") or "").strip()
    web_url = str(project_info.get("web_url") or "").strip()
    archive_url = str(project_info.get("download_url_with_id") or "").strip()
    results: list[dict] = []
    visited_files: set[str] = set()

    # API 4.6.4: recursively list the complete repository tree.  API 4.6.5
    # is called later by _enrich_codearts_file_detail for the canonical file
    # metadata, checksum and download URL.  Do not use API 4.6.1 here because
    # its required file_name filter cannot enumerate a whole project.
    def walk(parent_id: Optional[str] = None) -> None:
        for item in _list_codearts_tree_children(base_url, token, project_id, parent_id=parent_id):
            item_type = str(item.get("type") or "").strip().lower()
            item_id = str(item.get("id") or "").strip()
            if item_type == "folder":
                if item_id:
                    walk(item_id)
                continue
            if item_type and item_type != "file":
                continue

            filename = str(item.get("name") or item.get("file_name") or "").strip() or "unknown"
            display_path = _compose_codearts_file_path(item.get("path"), filename)
            download_uri = str(item.get("download_url") or item.get("download_url_with_id") or "").strip() or None
            dedupe_key = download_uri or display_path
            if dedupe_key in visited_files:
                continue
            visited_files.add(dedupe_key)
            results.append(
                {
                    "project_id": project_id,
                    "project_name": str(project_info.get("name") or item.get("project_name") or "").strip() or project_id,
                    "remote_repo_id": str(item.get("repo_name") or repo_name or "").strip() or None,
                    "name": filename,
                    "display_path": display_path,
                    "display_size": item.get("size"),
                    "download_uri": download_uri,
                    "web_url": str(item.get("web_url") or web_url or "").strip() or None,
                    "archive_download_url": str(item.get("download_url_with_id") or archive_url or "").strip() or None,
                    "repo_detail": dict(project_info),
                    "file_detail": dict(item),
                }
            )

    walk()
    return results


def _codearts_private_is_folder(value: object) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"true", "1", "yes"}


def _codearts_private_relative_path(path_value: object, repo_id: str) -> str:
    path = str(path_value or "").strip().replace("\\", "/")
    without_leading = path.lstrip("/")
    prefix = str(repo_id or "").strip().strip("/")
    if without_leading == prefix:
        return "/"
    if prefix and without_leading.startswith(prefix + "/"):
        without_leading = without_leading[len(prefix):].lstrip("/")
    return f"/{without_leading}" if without_leading else "/"


def _build_codearts_private_download_url(private_repository_url: str, repo_id: str, file_path: str) -> str:
    configured = str(private_repository_url or "").strip().rstrip("/")
    relative_path = _codearts_private_relative_path(file_path, repo_id).lstrip("/")
    if not configured or not relative_path:
        return ""
    parsed = urllib.parse.urlparse(configured)
    parsed_repo_id, _ = _parse_codearts_private_repository_url(configured)
    if parsed_repo_id == repo_id and "/artgalaxy/" in parsed.path:
        repository_root = configured
    elif "/artgalaxy/" in parsed.path:
        repository_root = f"{parsed.scheme}://{parsed.netloc}/artgalaxy/{urllib.parse.quote(repo_id, safe='')}"
    else:
        repository_root = f"{configured}/artgalaxy/{urllib.parse.quote(repo_id, safe='')}"
    return f"{repository_root}/{urllib.parse.quote(relative_path, safe='/')}"


def _codearts_private_repository_url(repository_info: dict) -> str:
    for key in (
        "url",
        "repositoryUrl",
        "repository_url",
        "repoUrl",
        "repo_url",
        "repositoryAddress",
        "repository_address",
    ):
        value = str(repository_info.get(key) or "").strip()
        if value:
            return value
    return ""


def _get_codearts_private_repository_info(base_url: str, token: str, repo_id: str) -> dict:
    url = f"{base_url.rstrip('/')}/cloudartifact/v5/repositories/{urllib.parse.quote(repo_id, safe='')}"
    payload = _http_get_json(url, token=token, timeout_seconds=30)
    _raise_codearts_error("获取私有库仓库信息失败", payload, url)
    result = _extract_result_dict(payload)
    if not result:
        raise RuntimeError(f"获取私有库仓库信息失败：接口未返回 result (URL: {url})")
    return result


def _get_codearts_private_download_credentials(base_url: str, token: str) -> tuple[str, str]:
    url = f"{base_url.rstrip('/')}/cloudartifact/v5/repositories/user/info"
    payload = _http_get_json(url, token=token, timeout_seconds=30)
    _raise_codearts_error("获取私有库下载账号失败", payload, url)
    result = _extract_result_dict(payload)
    username = str(result.get("username") or "").strip()
    password = str(result.get("password") or "")
    if not username or not password:
        raise RuntimeError("私有库下载账号接口未返回完整用户名和密码")
    return username, password


def _resolve_codearts_download_auth(cfg: dict, base_url: str, token: str) -> dict:
    mode = _normalize_codearts_repository_mode(cfg.get("repository_mode"))
    if mode == _CODEARTS_REPOSITORY_MODE_PRIVATE:
        username, password = _get_codearts_private_download_credentials(base_url, token)
        return {"token": None, "username": username, "password": password, "mode": "basic"}
    return {"token": token, "username": None, "password": None, "mode": "token"}


def _repository_codearts_mode(repo: Optional[Repository]) -> Optional[str]:
    if not repo:
        return None
    repo_detail = _safe_json_loads(getattr(repo, "repo_detail_json", None))
    mode = str(repo_detail.get("repository_mode") or "").strip().lower()
    return mode if mode in {_CODEARTS_REPOSITORY_MODE_RELEASE, _CODEARTS_REPOSITORY_MODE_PRIVATE} else None


def _repository_codearts_private_source(repo: Optional[Repository]) -> str:
    repo_detail = _safe_json_loads(getattr(repo, "repo_detail_json", None)) if repo else {}
    return (
        _CODEARTS_PRIVATE_SOURCE_WEB
        if str(repo_detail.get("private_source") or "").strip().lower() == _CODEARTS_PRIVATE_SOURCE_WEB
        else "api"
    )


def _repository_codearts_sync_key(repo: Repository) -> str:
    remote_repo_id = str(getattr(repo, "remote_repo_id", "") or getattr(repo, "repo_id", "") or "").strip()
    display_path = _normalize_relative_path(
        getattr(repo, "display_path", None) or getattr(repo, "description", None),
        getattr(repo, "name", None),
    )
    return f"{remote_repo_id}|{display_path}".lower()


def _codearts_file_sync_key(item: dict) -> str:
    remote_repo_id = str(item.get("remote_repo_id") or "").strip()
    display_path = _normalize_relative_path(item.get("display_path"), item.get("name"))
    return f"{remote_repo_id}|{display_path}".lower()


def _filter_repositories_for_active_codearts_mode(
    repos: list[Repository],
    db: Session,
    current_user: User,
) -> list[Repository]:
    active_modes: dict[str, tuple[str, str]] = {}
    visible: list[Repository] = []
    for repo in repos:
        if str(getattr(repo, "source_type", "") or "") != "codearts_sync":
            visible.append(repo)
            continue
        project_key = str(getattr(repo, "project_key", "") or "").strip()
        if project_key not in active_modes:
            cfg = _get_project_codearts_config(db, project_key, current_user) if project_key else {}
            active_mode = _normalize_codearts_repository_mode(cfg.get("repository_mode"))
            active_source = (
                _CODEARTS_PRIVATE_SOURCE_WEB
                if active_mode == _CODEARTS_REPOSITORY_MODE_PRIVATE and _is_codearts_web_private_config(cfg)
                else "api"
            )
            active_modes[project_key] = (active_mode, active_source)
        row_mode = _repository_codearts_mode(repo)
        # Records synchronized by older PCIDS versions did not persist
        # repository_mode. They are valid artifacts, not implicitly release
        # repository records. Keep them visible in either active mode so a
        # configuration change cannot make an existing repository look empty.
        if row_mode is None:
            visible.append(repo)
            continue
        active_mode, active_source = active_modes[project_key]
        row_source = _repository_codearts_private_source(repo)
        if row_mode == active_mode and (
            row_mode != _CODEARTS_REPOSITORY_MODE_PRIVATE or row_source == active_source
        ):
            visible.append(repo)
    return visible


def _list_codearts_private_repository_files(
    *,
    base_url: str,
    private_repository_url: str,
    token: str,
    tenant_id: str,
    project_id: str,
    repo_id: str,
    max_files: int = 10000,
    repository_info: Optional[dict] = None,
) -> list[dict]:
    if repository_info is None:
        repository_info = _get_codearts_private_repository_info(base_url, token, repo_id)
    repository_project_id = str(repository_info.get("projectId") or "").strip()
    if not repository_project_id:
        raise RuntimeError("私有库仓库信息接口未返回 CodeArts 项目 ID(projectId)")

    repository_name = str(
        repository_info.get("repositoryName") or repository_info.get("displayName") or
        repository_info.get("name") or repo_id
    ).strip()
    resolved_repository_url = _codearts_private_repository_url(repository_info) or private_repository_url
    repo_format = str(repository_info.get("format") or "generic").strip() or "generic"
    queue = ["/"]
    visited_directories: set[str] = set()
    tree_files: list[dict] = []
    encoded_tenant = urllib.parse.quote(tenant_id, safe="")
    encoded_project = urllib.parse.quote(repository_project_id, safe="")
    encoded_repo = urllib.parse.quote(repo_id, safe="")

    while queue and len(tree_files) < max_files:
        current_path = queue.pop(0)
        if current_path in visited_directories:
            continue
        visited_directories.add(current_path)
        query = urllib.parse.urlencode({"path": current_path, "is_recycle_bin": "false"})
        url = f"{base_url.rstrip('/')}/cloudartifact/v5/{encoded_tenant}/{encoded_project}/{encoded_repo}/file-tree?{query}"
        payload = _http_get_json(url, token=token, timeout_seconds=30)
        _raise_codearts_error("获取私有库文件目录失败", payload, url)
        result = _extract_result_dict(payload)
        children = result.get("children") if isinstance(result.get("children"), list) else []
        for child in children:
            if not isinstance(child, dict):
                continue
            relative_path = _codearts_private_relative_path(child.get("path"), repo_id)
            normalized_child = {**child, "raw_path_from_file_tree": child.get("path"), "path": relative_path}
            if _codearts_private_is_folder(child.get("folder")):
                queue.append(relative_path)
            elif len(tree_files) < max_files:
                tree_files.append(normalized_child)

    results: list[dict] = []
    for tree_item in tree_files:
        file_path = str(tree_item.get("path") or "").strip()
        query = urllib.parse.urlencode({"path": file_path, "format": repo_format})
        url = f"{base_url.rstrip('/')}/cloudartifact/v5/{encoded_tenant}/{encoded_project}/{encoded_repo}/file-detail?{query}"
        payload = _http_get_json(url, token=token, timeout_seconds=30)
        _raise_codearts_error("获取私有库文件详情失败", payload, url)
        detail = _extract_result_dict(payload)
        if not detail:
            raise RuntimeError(f"获取私有库文件详情失败：接口未返回 result (URL: {url})")
        filename = str(detail.get("name") or tree_item.get("name") or "unknown").strip() or "unknown"
        display_path = _codearts_private_relative_path(detail.get("path") or file_path, repo_id)
        raw_download_uri = str(
            detail.get("downloadUri") or (detail.get("downloadInfo") or {}).get("uri") or detail.get("uri") or ""
        ).strip() or None
        download_uri = _build_codearts_private_download_url(resolved_repository_url, repo_id, display_path) or raw_download_uri
        file_detail = dict(detail)
        file_detail["_file_tree"] = tree_item
        file_detail["raw_download_uri_from_file_detail"] = raw_download_uri
        private_version = _extract_repository_version(detail, tree_item)
        if not private_version:
            private_version = _normalize_repository_version(
                detail.get("modified") or tree_item.get("modified") or detail.get("created") or tree_item.get("created")
            )
        if private_version:
            file_detail["version"] = private_version
        if download_uri:
            file_detail["download_url"] = download_uri
            file_detail["download_url_with_id"] = download_uri
        repo_detail = dict(repository_info)
        repo_detail.update({
            "source": "codearts_private_generic",
            "repository_mode": _CODEARTS_REPOSITORY_MODE_PRIVATE,
            "tenant_id": tenant_id,
            "project_id": repository_project_id,
            "iam_project_id": project_id,
            "repo_id": repo_id,
            "name": repository_name,
            "project_name": repository_name,
            "format": repo_format,
        })
        results.append({
            "project_id": project_id,
            "project_name": repository_name,
            "remote_repo_id": repo_id,
            "name": filename,
            "display_path": display_path,
            "display_size": detail.get("display_size") or tree_item.get("display_size") or detail.get("size"),
            "download_uri": download_uri,
            "web_url": detail.get("uri") or repository_info.get("url"),
            "archive_download_url": download_uri,
            "repo_detail": repo_detail,
            "file_detail": file_detail,
        })
    return results


def _remove_repository_local_file(repo: Repository) -> None:
    file_path = _resolve_repository_file_path(getattr(repo, "file_url", None))
    _remove_repository_file_by_path(file_path)


def _remove_repository_local_file_safely(
    repo: Repository,
    *,
    current_user: Optional[User] = None,
    project_key: Optional[str] = None,
    reason: Optional[str] = None,
) -> None:
    try:
        _remove_repository_local_file(repo)
    except Exception as exc:
        _log_event(
            "repository.local_file.cleanup_failed",
            level="warning",
            **_current_user_log_context(current_user),
            project_key=project_key,
            repo_db_id=getattr(repo, "id", None),
            repo_name=str(getattr(repo, "name", "") or "").strip() or None,
            file_url=str(getattr(repo, "file_url", "") or "").strip() or None,
            reason=str(reason or "").strip() or None,
            error=str(exc),
        )


def _detach_repository_references(
    db: Session,
    repo: Repository,
    *,
    project_key: Optional[str] = None,
) -> None:
    repo_id = getattr(repo, "id", None)
    if not repo_id:
        return

    db.query(BurningTask).filter(BurningTask.repository_id == repo_id).update(
        {BurningTask.repository_id: None},
        synchronize_session=False,
    )

    record_rows = db.query(Record).filter(Record.repository_id == repo_id).all()
    effective_project_key = str(project_key or getattr(repo, "project_key", "") or "").strip() or None
    for row in record_rows:
        if effective_project_key and not str(getattr(row, "project_key", "") or "").strip():
            row.project_key = effective_project_key
        row.repository_id = None
        db.add(row)


def _remove_repository_file_by_path(file_path: Optional[str]) -> None:
    if not file_path:
        return
    allowed_roots = _repository_allowed_roots()
    if (
        os.path.exists(file_path)
        and os.path.isfile(file_path)
        and any(_is_path_within_root(file_path, root) for root in allowed_roots)
    ):
        try:
            os.remove(file_path)
        except Exception:
            logger.exception(
                "repository.local_file.delete_failed | %s",
                json.dumps({"file_path": file_path}, ensure_ascii=False, default=str),
            )


def _remove_repository_server_artifact(server_path: Optional[str], server_target: Optional[str] = None) -> None:
    normalized_server_path = str(server_path or "").strip()
    if not normalized_server_path:
        return

    resolved_server_path = _resolve_repository_file_path(normalized_server_path)
    if resolved_server_path and any(_is_path_within_root(resolved_server_path, root) for root in _repository_allowed_roots()):
        _remove_repository_file_by_path(resolved_server_path)
        return

    transport_config = _get_repository_server_transport_config()
    if transport_config["transport"] == "ssh":
        with SSHClientSession(
            transport_config["host"],
            transport_config["port"],
            transport_config["username"],
            password=transport_config["password"],
            auth_type=transport_config["auth_type"],
            private_key_path=transport_config["private_key_path"],
            connect_timeout=15,
        ) as session:
            _remove_remote_artifact_via_sftp(
                session,
                _normalize_remote_server_path(normalized_server_path, transport_config.get("server_os")),
                missing_ok=False,
            )
        return

    cfg = _get_repository_download_config()
    server_ip = str(cfg.get("server_ip") or "").strip()
    server_port = cfg.get("server_port")
    delete_api_path = str(cfg.get("server_delete_api_path") or "/delete").strip()
    if not server_ip or not server_port or not delete_api_path:
        raise RuntimeError("未配置服务器删除接口，无法删除服务器制品")

    import urllib.request

    payload = json.dumps(
        {
            "path": normalized_server_path,
            "target": str(server_target or "").strip() or None,
        },
        ensure_ascii=False,
    ).encode("utf-8")
    target_url = f"http://{server_ip}:{server_port}{delete_api_path}"
    req = urllib.request.Request(
        target_url,
        data=payload,
        method="POST",
        headers={"Content-Type": "application/json", "Content-Length": str(len(payload))},
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        if getattr(resp, "status", 200) >= 400:
            raise RuntimeError(f"HTTP {resp.status}")


def _build_local_tree(
    repos: list[Repository],
    mode: str = "online",
    project_configs: Optional[list[dict]] = None,
) -> list[dict]:
    def new_branch(title: str, key: str, **kwargs):
        node = {"title": title, "key": key, "children": [], "_children_index": {}}
        node.update(kwargs)
        return node

    def finalize(nodes: list[dict]) -> list[dict]:
        def walk(items: list[dict]) -> list[dict]:
            out = []
            for node in items:
                next_node = {k: v for k, v in node.items() if k != "_children_index"}
                children = node.get("children") or []
                if children:
                    next_node["children"] = walk(children)
                out.append(next_node)
            out.sort(key=lambda x: (1 if x.get("isLeaf") else 0, str(x.get("title") or "")))
            return out

        return walk(nodes)

    project_map: dict[str, dict] = {}
    project_config_map: dict[str, dict] = {
        f"proj_{str(cfg.get('project_id') or '').strip()}": cfg
        for cfg in (project_configs or [])
        if str(cfg.get("project_id") or "").strip()
    }
    stored_project_names: dict[str, str] = {}
    for repository in repos:
        stored_project_key = str(getattr(repository, "project_key", "") or "").strip()
        if not stored_project_key or stored_project_key in stored_project_names:
            continue
        stored_detail = _safe_json_loads(getattr(repository, "repo_detail_json", None))
        stored_project_id = (
            stored_project_key[5:]
            if stored_project_key.startswith("proj_")
            else stored_project_key
        )
        stored_name = str(
            normalize_text(
                stored_detail.get("project_name")
                or stored_detail.get("name")
                or ""
            )
        ).strip()
        if stored_name and stored_name != stored_project_id:
            stored_project_names[stored_project_key] = stored_name

    def resolve_project_name(cfg: dict, project_key: str, project_id: str) -> str:
        configured_name = str(
            normalize_text(cfg.get("project_name") or "")
        ).strip()
        if configured_name and configured_name != project_id:
            return configured_name
        return stored_project_names.get(project_key) or configured_name or project_id

    upload_children: list[dict] = []

    def ensure_folder_path(
        project_node: dict,
        folder_parts: list[str],
        *,
        project_id: str,
        remote_repo_id: str,
        repo_detail: dict,
    ) -> dict:
        cursor = project_node
        current_path_parts: list[str] = []
        for folder_name in folder_parts:
            current_path_parts.append(folder_name)
            folder_key = "/".join(current_path_parts)
            next_folder = cursor["_children_index"].get(folder_key)
            if not next_folder:
                next_folder = new_branch(
                    folder_name,
                    f"dir_sync_{project_id}_{folder_key}",
                    project_id=project_id or None,
                    remote_repo_id=remote_repo_id,
                    repo_detail=repo_detail,
                )
                cursor["_children_index"][folder_key] = next_folder
                cursor["children"].append(next_folder)
            cursor = next_folder
        return cursor

    if mode != "offline":
        for cfg in project_configs or []:
            project_id = str(cfg.get("project_id") or "").strip()
            if not project_id:
                continue
            project_key = f"proj_{project_id}"
            repository_mode = _normalize_codearts_repository_mode(cfg.get("repository_mode"))
            private_source = str(cfg.get("private_source") or "").strip().lower() or None
            project_name = resolve_project_name(cfg, project_key, project_id)
            web_url = None
            if repository_mode == _CODEARTS_REPOSITORY_MODE_PRIVATE and private_source == _CODEARTS_PRIVATE_SOURCE_WEB:
                devops_url = _resolve_codearts_devops_url(cfg)
                web_url = f"{devops_url}/cloudartifact/project/{urllib.parse.quote(project_id, safe='')}/private/repoView/detail"
            safe_detail = {
                "project_id": project_id,
                "project_name": project_name,
                "repository_mode": repository_mode,
                "private_source": private_source,
                "web_url": web_url,
            }
            project_node = new_branch(
                project_name,
                project_key,
                project_id=project_id,
                repo_detail=safe_detail,
                web_url=web_url,
                repository_mode=repository_mode,
                private_source=private_source,
            )
            project_map[project_key] = project_node
            if private_source == _CODEARTS_PRIVATE_SOURCE_WEB:
                for folder_path in cfg.get("web_folder_paths") or []:
                    normalized_folder_path = _normalize_relative_path(
                        _normalize_codearts_web_display_text(folder_path)
                    )
                    folder_parts = [part for part in normalized_folder_path.strip("/").split("/") if part]
                    ensure_folder_path(
                        project_node,
                        folder_parts,
                        project_id=project_id,
                        remote_repo_id="web-private",
                        repo_detail=safe_detail,
                    )

    for r in repos:
        source_type = str(getattr(r, "source_type", "") or "")
        file_detail = _safe_json_loads(getattr(r, "file_detail_json", None))
        location_state = _get_repository_location_state(r, file_detail)
        if mode == "offline" and not location_state["local_exists"]:
            continue
        if (
            mode != "offline"
            and not location_state["local_exists"]
            and not location_state["server_exists"]
            and not location_state["remote_downloadable"]
            and source_type != "codearts_sync"
        ):
            continue

        project_key = str(getattr(r, "project_key", "") or "")
        remote_repo_id = str(getattr(r, "remote_repo_id", "") or getattr(r, "repo_id", "") or "unknown")
        project_id = project_key[5:] if project_key.startswith("proj_") else project_key
        repo_detail = _safe_json_loads(getattr(r, "repo_detail_json", None))
        authoritative_cfg = project_config_map.get(project_key)
        if authoritative_cfg:
            repository_mode = _normalize_codearts_repository_mode(authoritative_cfg.get("repository_mode"))
            private_source = str(authoritative_cfg.get("private_source") or "").strip().lower() or None
            project_name = str(
                normalize_text(authoritative_cfg.get("project_name") or project_id or "未命名项目")
            ).strip() or project_id
            project_name = resolve_project_name(
                authoritative_cfg,
                project_key,
                project_id,
            )
            repo_detail["project_name"] = project_name
            repo_detail["repository_mode"] = repository_mode
            repo_detail["private_source"] = private_source
            if private_source == _CODEARTS_PRIVATE_SOURCE_WEB:
                repo_detail["name"] = project_name
                repo_detail["web_url"] = (
                    project_map.get(project_key, {}).get("web_url")
                    or repo_detail.get("web_url")
                )
        else:
            repository_mode = _normalize_codearts_repository_mode(repo_detail.get("repository_mode"))
            project_name = str(
                normalize_text(
                    repo_detail.get("name")
                    or repo_detail.get("project_name")
                    or project_id
                    or "未命名项目"
                )
            )
        size = getattr(r, "size", None)
        if size is None:
            size = _coerce_size_bytes(file_detail.get("size"))

        file_node = {
            "title": str(getattr(r, "name", "") or "未命名文件"),
            "key": f"local_file_{r.id}",
            "isLeaf": True,
            "repo_id": r.id,
            "file_url": getattr(r, "file_url", None),
            "size": size,
            "version": getattr(r, "version", None),
            "md5": getattr(r, "md5", None) or file_detail.get("md5") or ((file_detail.get("checksums") or {}).get("md5")),
            "sha256": getattr(r, "sha256", None) or file_detail.get("sha256") or ((file_detail.get("checksums") or {}).get("sha256")),
            "download_count": getattr(r, "download_count", None) or ((file_detail.get("downloadInfo") or {}).get("downloadCount")),
            "last_download_time": getattr(r, "last_download_time", None) or ((file_detail.get("downloadInfo") or {}).get("lastDownloaded")),
            "project_id": project_id or None,
            "remote_repo_id": remote_repo_id,
            "download_uri": getattr(r, "download_uri", None) or file_detail.get("download_url_with_id") or file_detail.get("download_url"),
            "display_path": getattr(r, "display_path", None),
            "repo_detail": repo_detail,
            "file_detail": file_detail,
            "web_url": repo_detail.get("web_url"),
            "local_exists": location_state["local_exists"],
            "local_path": location_state["local_path"],
            "server_exists": location_state["server_exists"],
            "server_path": location_state["server_path"],
            "server_target": location_state["server_target"],
            "storage_location": location_state["storage_location"],
            "storage_target": location_state["storage_target"],
            "storage_path": location_state["storage_path"],
            "available_locations": location_state["available_locations"],
            "remote_downloadable": location_state["remote_downloadable"],
        }

        if source_type != "codearts_sync":
            upload_children.append(file_node)
            continue

        project_node = project_map.get(project_key)
        if not project_node:
            project_node = new_branch(
                project_name,
                project_key or f"proj_local_{len(project_map) + 1}",
                project_id=project_id or None,
                repo_detail=repo_detail,
                remote_repo_id=remote_repo_id or None,
                web_url=repo_detail.get("web_url"),
                repository_mode=repository_mode,
                private_source=repo_detail.get("private_source"),
            )
            project_map[project_key] = project_node
        elif repo_detail:
            project_node["repo_detail"] = repo_detail
            project_node["title"] = project_name
            project_node["remote_repo_id"] = remote_repo_id or project_node.get("remote_repo_id")
            project_node["web_url"] = repo_detail.get("web_url") or project_node.get("web_url")
            project_node["repository_mode"] = repository_mode
            project_node["private_source"] = repo_detail.get("private_source")

        display_path = _normalize_relative_path(getattr(r, "display_path", None) or getattr(r, "description", None), getattr(r, "name", None))
        parts = [p for p in display_path.strip("/").split("/") if p]
        folder_parts = parts[:-1]
        file_name = parts[-1] if parts else str(getattr(r, "name", "") or "未命名文件")

        cursor = ensure_folder_path(
            project_node,
            folder_parts,
            project_id=project_id,
            remote_repo_id=remote_repo_id,
            repo_detail=repo_detail,
        )

        file_node["title"] = file_name
        cursor["children"].append(file_node)

    tree_data = list(project_map.values())
    if upload_children:
        upload_root = new_branch("本地上传制品", "local_uploaded_root")
        upload_root["children"] = upload_children
        tree_data.append(upload_root)

    return finalize(tree_data)


def _get_visible_codearts_project_configs(db: Session, current_user: User) -> list[dict]:
    query = db.query(RepositoryProjectSetting)
    if not _is_super_admin(current_user):
        data_scope = getattr(getattr(current_user, "role", None), "data_scope", None) or "all"
        if data_scope != "all":
            memberships = RepositoryProjectSetting.project_key.in_(_member_project_keys(db, current_user))
            if data_scope == "self":
                query = query.filter(or_(RepositoryProjectSetting.updated_by_user_id == current_user.id, memberships))
            else:
                query = query.filter(memberships)
    configs: list[dict] = []
    for setting in query.all():
        raw_cfg = _safe_json_loads(setting.codearts_config_json)
        if bool(raw_cfg.get(_SYNC_PROJECT_DELETE_PENDING_FIELD)):
            continue
        cfg = _build_effective_codearts_config(raw_cfg)
        if bool(cfg.get("enabled")) and str(cfg.get("project_id") or "").strip():
            configs.append(cfg)
    return configs

def _default_permission_config_for_group(group: str) -> dict:
    if group == "member":
        return {
            "invite_user": False,
            "delete_user": False,
            "delete_project": False,
            "mark_flash_file": True,
            "download_file": True,
            "delete_file": False,
        }
    return {
        "invite_user": True,
        "delete_user": True,
        "delete_project": True,
        "mark_flash_file": True,
        "download_file": True,
        "delete_file": True,
    }

def _default_permission_config_by_group() -> dict:
    return {"admin": _default_permission_config_for_group("admin"), "member": _default_permission_config_for_group("member")}

def _normalize_permission_config_by_group(data: dict) -> dict:
    defaults = _default_permission_config_by_group()
    if not isinstance(data, dict):
        return defaults
    if "admin" in data or "member" in data:
        merged = {}
        for group in ["admin", "member"]:
            base = dict(defaults[group])
            gdata = data.get(group) if isinstance(data.get(group), dict) else {}
            base.update({k: bool(v) for k, v in gdata.items() if k in base})
            merged[group] = base
        return merged
    legacy = dict(defaults)
    for group in ["admin", "member"]:
        legacy[group].update({k: bool(v) for k, v in data.items() if k in legacy[group]})
    return legacy

def _get_project_permissions_by_group(db: Session, project_key: str) -> dict:
    row = db.query(RepositoryProjectSetting).filter(RepositoryProjectSetting.project_key == project_key).first()
    if not row or not row.permission_config_json:
        return _default_permission_config_by_group()
    cfg = _safe_json_loads(row.permission_config_json)
    return _normalize_permission_config_by_group(cfg)

def _ensure_project_member_seed(
    db: Session,
    project_key: str,
    current_user: User,
    *,
    allow_creator: bool = False,
) -> None:
    exists = db.query(RepositoryProjectMember.id).filter(RepositoryProjectMember.project_key == project_key).first()
    if exists:
        return
    if not _is_super_admin(current_user) and not allow_creator:
        raise HTTPException(status_code=403, detail="无项目权限")
        
    m = RepositoryProjectMember(
        project_key=project_key,
        user_id=current_user.id,
        role="admin",
        inviter_user_id=current_user.id,
        joined_at=datetime.utcnow(),
    )
    db.add(m)
    
    if current_user.username != "admin":
        admin_user = db.query(User).filter(User.username == "admin").first()
        if admin_user:
            admin_member = RepositoryProjectMember(
                project_key=project_key,
                user_id=admin_user.id,
                role="admin",
                inviter_user_id=current_user.id,
                joined_at=datetime.utcnow(),
            )
            db.add(admin_member)
            
    db.commit()

def _get_current_user_project_role(db: Session, project_key: str, current_user: User) -> Optional[str]:
    row = (
        db.query(RepositoryProjectMember)
        .filter(RepositoryProjectMember.project_key == project_key, RepositoryProjectMember.user_id == current_user.id)
        .first()
    )
    return row.role if row else None


def _require_project_membership(db: Session, project_key: str, current_user: User) -> None:
    """Require project membership without changing the project's action matrix."""
    if _is_super_admin(current_user):
        return
    if not _get_current_user_project_role(db, project_key, current_user):
        raise HTTPException(status_code=403, detail="无项目权限")


def _is_super_admin(current_user: User) -> bool:
    return current_user.username == "admin"


def _member_project_keys(db: Session, current_user: User):
    return db.query(RepositoryProjectMember.project_key).filter(RepositoryProjectMember.user_id == current_user.id)

def _require_project_permission(db: Session, project_key: str, current_user: User, perm_key: str) -> None:
    if _is_super_admin(current_user):
        return
    role = _get_current_user_project_role(db, project_key, current_user)
    if not role:
        raise HTTPException(status_code=403, detail="无项目权限")
    cfg = _get_project_permissions_by_group(db, project_key)
    group_cfg = cfg.get(role) if role in ["admin", "member"] else cfg.get("member")
    if not bool((group_cfg or {}).get(perm_key)):
        raise HTTPException(status_code=403, detail="无权限执行该操作")

def _apply_repository_scope(query, db: Session, current_user: User):
    if _is_super_admin(current_user):
        return query
    data_scope = getattr(getattr(current_user, "role", None), "data_scope", None) or "all"
    if data_scope == "all":
        return query
    memberships = Repository.project_key.in_(_member_project_keys(db, current_user))
    if data_scope == "self":
        return query.filter(or_(memberships, Repository.created_by_user_id == current_user.id))
    return query.filter(or_(memberships, Repository.project_key.is_(None), Repository.project_key == "", Repository.created_by_user_id == current_user.id))


def _get_scoped_repository_or_404(db: Session, current_user: User, repository_id: int) -> Repository:
    repository = (
        _apply_repository_scope(db.query(Repository), db, current_user)
        .filter(Repository.id == repository_id)
        .first()
    )
    if not repository:
        raise HTTPException(status_code=404, detail="项目不存在")
    return repository


def _apply_codearts_scope(projects: list[dict], db: Session, current_user: User):
    if _is_super_admin(current_user) or (getattr(getattr(current_user, "role", None), "data_scope", None) or "all") == "all":
        return projects
    allowed_ids = {key[5:] for (key,) in _member_project_keys(db, current_user) if key.startswith("proj_")}

    out = []
    for p in projects:
        pid = _guess_id(p)
        name = _guess_name(p)
        if (pid and pid in allowed_ids) or (name and name in allowed_ids):
            out.append(p)
    return out


def _list_running_tasks_for_project(db: Session, project_key: str) -> list[dict]:
    rows = (
        db.query(BurningTask, Repository)
        .join(Repository, Repository.id == BurningTask.repository_id)
        .filter(
            Repository.project_key == project_key,
            BurningTask.status.in_([int(TaskStatus.RUNNING), int(TaskStatus.TERMINATING)]),
        )
        .all()
    )
    result: list[dict] = []
    for task, repo in rows:
        result.append(
            {
                "task_id": getattr(task, "id", None),
                "software_name": str(getattr(task, "software_name", "") or ""),
                "target_name": str(getattr(task, "board_name", "") or getattr(task, "target_ip", "") or ""),
                "package_name": str(getattr(repo, "name", "") or ""),
                "package_path": str(getattr(repo, "display_path", "") or getattr(repo, "description", "") or ""),
            }
        )
    return result


def _parse_sync_timestamp(value: Optional[object]) -> Optional[datetime]:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text)
    except Exception:
        return None


def _normalize_sync_timestamp_value(value: Optional[object], fallback: Optional[datetime] = None) -> datetime:
    parsed = value if isinstance(value, datetime) else _parse_sync_timestamp(value)
    parsed = parsed or fallback or datetime.utcnow()
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed.replace(microsecond=0)


_SYNC_PAYLOAD_FIELDS = {
    "sync_uuid",
    "project_key",
    "name",
    "repo_id",
    "tenant",
    "description",
    "version",
    "size",
    "md5",
    "sha256",
    "repository_reference_sha256",
    "source_type",
    "remote_repo_id",
    "display_path",
    "download_uri",
    "repo_detail",
    "server_exists",
    "server_path",
    "server_target",
    "remote_downloadable",
    "updated_at",
    "deleted",
}


def _canonical_repository_sync_payload(payload: Optional[dict], *, project_key: str, sync_uuid: str) -> dict:
    source = payload if isinstance(payload, dict) else {}
    normalized = {key: source.get(key) for key in _SYNC_PAYLOAD_FIELDS if key in source}
    normalized["project_key"] = project_key
    normalized["sync_uuid"] = sync_uuid
    normalized.pop("created_by_user_id", None)
    return normalize_text_payload(normalized)


def _repository_sync_payload_hash(payload: Optional[dict]) -> str:
    encoded = json.dumps(payload or {}, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _repository_state_wire_payload(row: Optional[RepositorySyncState]) -> Optional[dict]:
    if not row:
        return None
    payload = _sync_state_payload(row)
    return {
        "sync_uuid": str(getattr(row, "sync_uuid", "") or ""),
        "revision": int(getattr(row, "revision", 0) or 0),
        "deleted": bool(getattr(row, "deleted", False)),
        "source_updated_at": _normalize_sync_datetime(getattr(row, "source_updated_at", None)),
        "origin_node_id": str(getattr(row, "origin_node_id", "") or "") or None,
        "origin_change_uuid": str(getattr(row, "origin_change_uuid", "") or "") or None,
        "server_instance_id": str(getattr(row, "server_instance_id", "") or "") or None,
        "payload_hash": str(getattr(row, "payload_hash", "") or "") or _repository_sync_payload_hash(payload),
        "payload": payload,
    }


def _next_repository_server_revision(db: Session, project_key: str) -> int:
    cursor = (
        db.query(RepositorySyncCursor)
        .filter(RepositorySyncCursor.project_key == project_key)
        .first()
    )
    if not cursor:
        cursor = RepositorySyncCursor(
            project_key=project_key,
            current_revision=_get_project_sync_state_revision(db, project_key),
        )
        db.add(cursor)
        db.flush()
    cursor.current_revision = int(getattr(cursor, "current_revision", 0) or 0) + 1
    db.add(cursor)
    db.flush()
    return int(cursor.current_revision)


def _current_repository_server_revision(db: Session, project_key: str) -> int:
    cursor = (
        db.query(RepositorySyncCursor.current_revision)
        .filter(RepositorySyncCursor.project_key == project_key)
        .first()
    )
    if cursor:
        return int(cursor[0] or 0)
    # Databases upgraded from the legacy JSON/state implementation can have
    # state revisions before the cursor table exists.  Never let the first new
    # write move the authoritative revision backwards.
    return _get_project_sync_state_revision(db, project_key)


def _get_repository_server_instance_id(db: Session) -> str:
    """Return the backup-aware public server incarnation/epoch.

    ``RepositorySyncInstance.instance_uuid`` remains the database marker used
    to recognize a rebuilt database.  The value exposed to peers lives in an
    application-data sidecar and also tracks revision high-water marks, so
    restoring an older copy of the same database marker rotates the epoch.
    """

    instance = db.query(RepositorySyncInstance).filter(RepositorySyncInstance.id == 1).first()
    if not instance:
        candidate = uuid.uuid4().hex
        if db.get_bind().dialect.name == "sqlite":
            db.execute(
                text(
                    "INSERT OR IGNORE INTO repository_sync_instances "
                    "(id, instance_uuid, created_at, updated_at) "
                    "VALUES (1, :instance_uuid, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                ),
                {"instance_uuid": candidate},
            )
            db.flush()
            instance = db.query(RepositorySyncInstance).filter(RepositorySyncInstance.id == 1).one()
        else:
            instance = RepositorySyncInstance(id=1, instance_uuid=candidate)
            db.add(instance)
            db.flush()
    database_instance_id = str(getattr(instance, "instance_uuid", "") or "")
    project_revisions = {
        str(project_key or "").strip(): int(current_revision or 0)
        for project_key, current_revision in db.query(
            RepositorySyncCursor.project_key,
            RepositorySyncCursor.current_revision,
        ).all()
        if str(project_key or "").strip()
    }
    business_revision = (
        db.query(BusinessSyncCursor.current_revision)
        .filter(BusinessSyncCursor.id == 1)
        .scalar()
    )
    if business_revision is not None:
        project_revisions["__business_data__"] = int(business_revision or 0)
    return get_repository_sync_server_epoch(
        database_instance_id=database_instance_id,
        project_revisions=project_revisions,
    )


def _apply_repository_peer_changes(
    db: Session,
    *,
    project_key: str,
    origin_node_id: str,
    changes: list[dict],
) -> dict:
    """Apply a peer batch transactionally to the authoritative server state."""
    results: list[dict] = []
    changed_sync_uuids: set[str] = set()
    server_node_id = get_repository_sync_node_id()
    server_instance_id = _get_repository_server_instance_id(db)

    for raw_change in changes:
        if not isinstance(raw_change, dict):
            continue
        change_uuid = str(raw_change.get("change_uuid") or "").strip()
        sync_uuid = str(raw_change.get("sync_uuid") or "").strip()
        operation = str(raw_change.get("operation") or raw_change.get("change_type") or "").strip()
        if operation == _SYNC_CHANGE_DELETE_SERVER:
            operation = "delete"
        if not change_uuid or len(change_uuid) > 64 or not sync_uuid or len(sync_uuid) > 64 or operation not in {"upsert", "delete"}:
            results.append(
                {
                    "change_uuid": change_uuid or None,
                    "sync_uuid": sync_uuid or None,
                    "outcome": "invalid",
                    "error": "同步变更标识或操作类型不正确",
                }
            )
            continue

        request_payload = _canonical_repository_sync_payload(
            raw_change.get("payload") if isinstance(raw_change.get("payload"), dict) else {},
            project_key=project_key,
            sync_uuid=sync_uuid,
        )
        request_payload["deleted"] = operation == "delete"
        if operation == "delete":
            request_payload.update(
                {
                    "download_uri": None,
                    "server_exists": False,
                    "server_path": None,
                    "server_target": None,
                    "remote_downloadable": False,
                }
            )
        request_hash = _repository_sync_payload_hash(
            {
                "node_id": origin_node_id,
                "project_key": project_key,
                "sync_uuid": sync_uuid,
                "operation": operation,
                "base_revision": int(raw_change.get("base_revision") or 0),
                "parent_change_uuid": str(raw_change.get("parent_change_uuid") or "").strip() or None,
                "changed_at": raw_change.get("changed_at") or request_payload.get("updated_at"),
                "payload": request_payload,
            }
        )

        receipt = (
            db.query(RepositorySyncReceipt)
            .filter(RepositorySyncReceipt.change_uuid == change_uuid)
            .first()
        )
        if receipt:
            if (
                str(getattr(receipt, "node_id", "") or "") != origin_node_id
                or str(getattr(receipt, "project_key", "") or "") != project_key
                or str(getattr(receipt, "sync_uuid", "") or "") != sync_uuid
            ):
                results.append(
                    {
                        "change_uuid": change_uuid,
                        "sync_uuid": sync_uuid,
                        "outcome": "invalid",
                        "error": "同步变更标识已被其他节点或项目使用",
                    }
                )
                continue
            saved_request_hash = str(getattr(receipt, "request_hash", "") or "")
            if saved_request_hash and saved_request_hash != request_hash:
                results.append(
                    {
                        "change_uuid": change_uuid,
                        "sync_uuid": sync_uuid,
                        "outcome": "invalid",
                        "error": "同步变更标识重放时载荷发生变化",
                    }
                )
                continue
            if not saved_request_hash:
                receipt.request_hash = request_hash
                db.add(receipt)
            saved_result = _safe_json_loads(getattr(receipt, "result_json", None))
            if saved_result:
                saved_result["outcome"] = "already_applied" if saved_result.get("outcome") == "applied" else saved_result.get("outcome")
                results.append(saved_result)
            else:
                state_row = (
                    db.query(RepositorySyncState)
                    .filter(
                        RepositorySyncState.project_key == project_key,
                        RepositorySyncState.sync_uuid == sync_uuid,
                    )
                    .first()
                )
                results.append(
                    {
                        "change_uuid": change_uuid,
                        "sync_uuid": sync_uuid,
                        "outcome": "already_applied",
                        "server_revision": int(getattr(receipt, "server_revision", 0) or 0),
                        "canonical": _repository_state_wire_payload(state_row),
                    }
                )
            continue

        state_row = (
            db.query(RepositorySyncState)
            .filter(
                RepositorySyncState.project_key == project_key,
                RepositorySyncState.sync_uuid == sync_uuid,
            )
            .first()
        )
        current_revision = int(getattr(state_row, "revision", 0) or 0) if state_row else 0
        base_revision = int(raw_change.get("base_revision") or 0)
        parent_change_uuid = str(raw_change.get("parent_change_uuid") or "").strip()
        current_origin_change_uuid = str(getattr(state_row, "origin_change_uuid", "") or "") if state_row else ""
        incoming_deleted = operation == "delete"
        incoming_payload = dict(request_payload)
        incoming_payload["deleted"] = incoming_deleted
        changed_at = _normalize_sync_timestamp_value(
            raw_change.get("changed_at") or incoming_payload.get("updated_at")
        )
        incoming_payload["updated_at"] = _normalize_sync_datetime(changed_at)
        if incoming_deleted:
            incoming_payload.update(
                {
                    "download_uri": None,
                    "server_exists": False,
                    "server_path": None,
                    "server_target": None,
                    "remote_downloadable": False,
                }
            )
        incoming_hash = _repository_sync_payload_hash(incoming_payload)
        current_hash = str(getattr(state_row, "payload_hash", "") or "") if state_row else ""
        if state_row and not current_hash:
            current_hash = _repository_sync_payload_hash(_sync_state_payload(state_row))
        same_content = bool(
            state_row
            and bool(getattr(state_row, "deleted", False)) == incoming_deleted
            and current_hash == incoming_hash
        )
        can_apply = bool(
            (state_row is None and base_revision == 0)
            or (state_row is not None and base_revision == current_revision)
            or (state_row is not None and parent_change_uuid and parent_change_uuid == current_origin_change_uuid)
        )

        if same_content:
            outcome = "no_op"
            resulting_revision = current_revision
        elif can_apply:
            outcome = "applied"
            resulting_revision = _next_repository_server_revision(db, project_key)
            state_row = _upsert_repository_sync_state(
                db,
                project_key=project_key,
                sync_uuid=sync_uuid,
                payload=incoming_payload,
                deleted=incoming_deleted,
                revision=resulting_revision,
                source_updated_at=changed_at,
                applied_change_id=None,
                updated_by_job_id=None,
            )
            state_row.payload_hash = incoming_hash
            state_row.origin_node_id = origin_node_id
            state_row.origin_change_uuid = change_uuid
            state_row.server_instance_id = server_instance_id
            db.add(state_row)
            db.flush()
            changed_sync_uuids.add(sync_uuid)
        else:
            outcome = "conflict_server_wins"
            resulting_revision = current_revision

        result = {
            "change_uuid": change_uuid,
            "sync_uuid": sync_uuid,
            "outcome": outcome,
            "server_revision": resulting_revision,
            "canonical": _repository_state_wire_payload(state_row),
        }
        receipt = RepositorySyncReceipt(
            change_uuid=change_uuid,
            node_id=origin_node_id,
            project_key=project_key,
            sync_uuid=sync_uuid,
            outcome=outcome,
            server_revision=resulting_revision,
            request_hash=request_hash,
            result_json=json.dumps(result, ensure_ascii=False),
        )
        db.add(receipt)
        db.flush()
        results.append(result)

    if changed_sync_uuids:
        _apply_project_sync_states_to_local(
            db,
            project_key=project_key,
            fallback_user_id=None,
            target_sync_uuids=changed_sync_uuids,
        )
        db.flush()
        # Persist the new authoritative revision high-water mark in the
        # database-external epoch sidecar before this transaction can commit.
        # If the DB later rolls back, the harmless watermark lead forces a safe
        # epoch rotation; allowing the sidecar to lag could miss restoration of
        # the newest committed revision.
        server_instance_id = _get_repository_server_instance_id(db)
    return {
        "protocol_version": _SYNC_PROTOCOL_VERSION,
        "server_node_id": server_node_id,
        "server_instance_id": server_instance_id,
        "server_revision": _current_repository_server_revision(db, project_key),
        "results": results,
    }


def _prepare_repository_sync_change(db: Session, change: RepositorySyncChange) -> None:
    sync_uuid = str(getattr(change, "repo_sync_uuid", "") or "").strip()
    if not sync_uuid:
        return
    if not str(getattr(change, "change_uuid", "") or "").strip():
        change.change_uuid = uuid.uuid4().hex
    change.origin_node_id = str(getattr(change, "origin_node_id", "") or "").strip() or get_repository_sync_node_id()
    if getattr(change, "base_revision", None) is None:
        state_row = (
            db.query(RepositorySyncState.revision)
            .filter(
                RepositorySyncState.project_key == change.project_key,
                RepositorySyncState.sync_uuid == sync_uuid,
            )
            .first()
        )
        change.base_revision = int(state_row[0] or 0) if state_row else 0
    if not str(getattr(change, "parent_change_uuid", "") or "").strip():
        previous = None
        if getattr(change, "id", None) is not None:
            previous = (
                db.query(RepositorySyncChange.change_uuid)
                .filter(
                    RepositorySyncChange.project_key == change.project_key,
                    RepositorySyncChange.repo_sync_uuid == sync_uuid,
                    RepositorySyncChange.id < change.id,
                    RepositorySyncChange.change_uuid.isnot(None),
                )
                .order_by(RepositorySyncChange.id.desc())
                .first()
            )
        if previous and str(previous[0] or "").strip():
            change.parent_change_uuid = str(previous[0]).strip()
    payload = _canonical_repository_sync_payload(
        _safe_json_loads(getattr(change, "payload_json", None)),
        project_key=str(change.project_key),
        sync_uuid=sync_uuid,
    )
    change.payload_json = json.dumps(payload, ensure_ascii=False)
    change.payload_hash = _repository_sync_payload_hash(payload)
    db.add(change)


def _repository_change_wire_payload(change: RepositorySyncChange) -> dict:
    payload = _safe_json_loads(getattr(change, "payload_json", None))
    operation = "delete" if str(getattr(change, "change_type", "") or "") == _SYNC_CHANGE_DELETE_SERVER else "upsert"
    changed_at = _normalize_sync_timestamp_value(
        payload.get("updated_at"),
        getattr(change, "created_at", None),
    )
    return {
        "change_uuid": str(getattr(change, "change_uuid", "") or ""),
        "parent_change_uuid": str(getattr(change, "parent_change_uuid", "") or "") or None,
        "sync_uuid": str(getattr(change, "repo_sync_uuid", "") or ""),
        "operation": operation,
        "base_revision": int(getattr(change, "base_revision", 0) or 0),
        "changed_at": _normalize_sync_datetime(changed_at),
        "payload": payload,
    }


def _get_or_create_repository_sync_peer(db: Session, project_key: str, server_base_url: str) -> tuple[RepositorySyncPeer, bool]:
    peer = (
        db.query(RepositorySyncPeer)
        .filter(
            RepositorySyncPeer.project_key == project_key,
            RepositorySyncPeer.server_base_url == server_base_url,
        )
        .first()
    )
    if peer:
        return peer, False
    peer = RepositorySyncPeer(
        project_key=project_key,
        server_base_url=server_base_url,
        pulled_revision=0,
    )
    db.add(peer)
    db.flush()
    return peer, True


def _seed_repository_peer_snapshot(
    db: Session,
    project_key: str,
    config: dict,
    *,
    force: bool = False,
    server_instance_id: Optional[str] = None,
) -> RepositorySyncPeer:
    peer, created = _get_or_create_repository_sync_peer(db, project_key, str(config.get("server_base_url") or ""))
    if not created and not force:
        return peer
    if force:
        peer.pulled_revision = 0
        peer.bootstrap_completed_at = None
    if server_instance_id:
        peer.server_instance_id = server_instance_id
    db.add(peer)

    # A repository can intentionally survive a server-side deletion when it
    # still has a local encrypted copy.  In that case the deleted sync state
    # (and the marker copied onto the Repository row) is authoritative during
    # bootstrap.  Discover tombstones before looking at pending changes or
    # repositories so an old local row can never be re-seeded as an upsert.
    deleted_states = (
        db.query(RepositorySyncState)
        .filter(
            RepositorySyncState.project_key == project_key,
            RepositorySyncState.deleted.is_(True),
        )
        .all()
    )
    tombstone_payloads: dict[str, dict] = {}
    for state_row in deleted_states:
        sync_uuid = str(getattr(state_row, "sync_uuid", "") or "").strip()
        if sync_uuid:
            tombstone_payloads[sync_uuid] = _sync_state_payload(state_row)

    repos = db.query(Repository).filter(Repository.project_key == project_key).all()
    for repo in repos:
        sync_uuid = _ensure_repository_sync_uuid(repo)
        db.add(repo)
        file_detail = _safe_json_loads(getattr(repo, "file_detail_json", None))
        if bool(file_detail.get("sync_deleted_on_server")):
            tombstone_payloads.setdefault(sync_uuid, _build_repository_sync_payload(repo))

    for sync_uuid, payload in list(tombstone_payloads.items()):
        canonical = _canonical_repository_sync_payload(
            payload,
            project_key=project_key,
            sync_uuid=sync_uuid,
        )
        canonical.update(
            {
                "deleted": True,
                "download_uri": None,
                "server_exists": False,
                "server_path": None,
                "server_target": None,
                "remote_downloadable": False,
            }
        )
        tombstone_payloads[sync_uuid] = canonical

    pending_rows = (
        db.query(RepositorySyncChange)
        .filter(
            RepositorySyncChange.project_key == project_key,
            RepositorySyncChange.status == _SYNC_CHANGE_PENDING,
        )
        .order_by(RepositorySyncChange.id.asc())
        .all()
    )
    pending_uuids: set[str] = set()
    last_change_by_uuid: dict[str, str] = {}
    for change in pending_rows:
        _prepare_repository_sync_change(db, change)
        sync_uuid = str(getattr(change, "repo_sync_uuid", "") or "").strip()
        if not sync_uuid:
            continue
        change.base_revision = 0
        change.parent_change_uuid = last_change_by_uuid.get(sync_uuid)
        if sync_uuid in tombstone_payloads:
            # Supersede every queued bootstrap upsert for this identity with a
            # tombstone. Receipts are globally keyed by change_uuid, not by
            # server instance, so changing either the operation or payload must
            # also create a fresh idempotency key.
            tombstone_hash = _repository_sync_payload_hash(tombstone_payloads[sync_uuid])
            operation_or_payload_changed = bool(
                str(getattr(change, "change_type", "") or "") != _SYNC_CHANGE_DELETE_SERVER
                or str(getattr(change, "payload_hash", "") or "") != tombstone_hash
            )
            if operation_or_payload_changed:
                change.change_uuid = uuid.uuid4().hex
            change.change_type = _SYNC_CHANGE_DELETE_SERVER
            change.payload_json = json.dumps(tombstone_payloads[sync_uuid], ensure_ascii=False)
            change.payload_hash = tombstone_hash
        last_change_by_uuid[sync_uuid] = str(change.change_uuid)
        pending_uuids.add(sync_uuid)
        db.add(change)

    # Create missing tombstones before repository upserts.  The repo loop below
    # skips every UUID placed in pending_uuids, including retained local copies.
    for sync_uuid, payload in tombstone_payloads.items():
        if sync_uuid in pending_uuids:
            continue
        change = RepositorySyncChange(
            change_uuid=uuid.uuid4().hex,
            project_key=project_key,
            repo_sync_uuid=sync_uuid,
            change_type=_SYNC_CHANGE_DELETE_SERVER,
            status=_SYNC_CHANGE_PENDING,
            source="bootstrap_tombstone",
            payload_json=json.dumps(payload, ensure_ascii=False),
            payload_hash=_repository_sync_payload_hash(payload),
            base_revision=0,
            origin_node_id=get_repository_sync_node_id(),
        )
        db.add(change)
        db.flush()
        pending_uuids.add(sync_uuid)

    for repo in repos:
        sync_uuid = str(getattr(repo, "sync_uuid", "") or "").strip()
        if sync_uuid in pending_uuids:
            continue
        change = RepositorySyncChange(
            change_uuid=uuid.uuid4().hex,
            project_key=project_key,
            repo_db_id=getattr(repo, "id", None),
            repo_sync_uuid=sync_uuid,
            change_type=_SYNC_CHANGE_UPSERT,
            status=_SYNC_CHANGE_PENDING,
            source="bootstrap",
            payload_json=json.dumps(_build_repository_sync_payload(repo), ensure_ascii=False),
            base_revision=0,
            origin_node_id=get_repository_sync_node_id(),
        )
        db.add(change)
        db.flush()
        _prepare_repository_sync_change(db, change)
        pending_uuids.add(sync_uuid)
    db.flush()
    return peer


def _stage_repository_sync_state_revision_conflicts(
    db: Session,
    *,
    project_key: str,
    target_revisions: dict[str, int],
) -> None:
    """Move rows that block canonical revisions into a temporary namespace.

    SQLite enforces UNIQUE indexes after each row update.  Updating A@1,B@2 to
    A@2,B@3 therefore fails on A even though the final mapping is unique.  Move
    both incoming rows and any current holder of an incoming revision to unique
    negative revisions, flush that phase, then let the caller write the exact
    authoritative revisions.  A displaced row not present in the current page
    stays negative only until its own canonical state arrives in a later batch.
    """

    if not target_revisions:
        return
    revision_owners: dict[int, str] = {}
    for sync_uuid, revision in target_revisions.items():
        normalized_revision = int(revision or 0)
        if normalized_revision <= 0:
            raise RuntimeError("同步服务器返回了无效的状态修订号")
        previous_owner = revision_owners.get(normalized_revision)
        if previous_owner and previous_owner != sync_uuid:
            raise RuntimeError("同步服务器返回了重复的状态修订号")
        revision_owners[normalized_revision] = sync_uuid

    existing_rows = (
        db.query(RepositorySyncState)
        .filter(RepositorySyncState.project_key == project_key)
        .all()
    )
    rows_to_stage: list[RepositorySyncState] = []
    existing_revisions: list[int] = []
    for row in existing_rows:
        sync_uuid = str(getattr(row, "sync_uuid", "") or "").strip()
        current_revision = int(getattr(row, "revision", 0) or 0)
        existing_revisions.append(current_revision)
        target_revision = target_revisions.get(sync_uuid)
        incoming_owner = revision_owners.get(current_revision)
        if (
            (target_revision is not None and int(target_revision) != current_revision)
            or (incoming_owner is not None and incoming_owner != sync_uuid)
        ):
            rows_to_stage.append(row)

    if not rows_to_stage:
        return
    used_revisions = set(existing_revisions) | set(revision_owners)
    temporary_revision = min(used_revisions | {0}) - 1
    for row in rows_to_stage:
        while temporary_revision in used_revisions:
            temporary_revision -= 1
        row.revision = temporary_revision
        used_revisions.add(temporary_revision)
        temporary_revision -= 1
        db.add(row)
    db.flush()


def _apply_peer_canonical_states(
    db: Session,
    *,
    project_key: str,
    states: list[dict],
    fallback_user_id: Optional[int],
) -> int:
    prepared_states: list[tuple[dict, str, dict, int, datetime]] = []
    target_revisions: dict[str, int] = {}
    for item in states:
        if not isinstance(item, dict):
            continue
        sync_uuid = str(item.get("sync_uuid") or "").strip()
        payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
        if not sync_uuid:
            continue
        has_pending = (
            db.query(RepositorySyncChange.id)
            .filter(
                RepositorySyncChange.project_key == project_key,
                RepositorySyncChange.repo_sync_uuid == sync_uuid,
                RepositorySyncChange.status == _SYNC_CHANGE_PENDING,
            )
            .first()
        )
        if has_pending:
            continue
        revision = int(item.get("revision") or 0)
        if sync_uuid in target_revisions:
            raise RuntimeError("同步服务器在同一批次返回了重复的制品状态")
        source_updated_at = _normalize_sync_timestamp_value(item.get("source_updated_at") or payload.get("updated_at"))
        target_revisions[sync_uuid] = revision
        prepared_states.append((item, sync_uuid, payload, revision, source_updated_at))

    if not prepared_states:
        return 0
    _stage_repository_sync_state_revision_conflicts(
        db,
        project_key=project_key,
        target_revisions=target_revisions,
    )

    applied_uuids: set[str] = set()
    for item, sync_uuid, payload, revision, source_updated_at in prepared_states:
        state_row = _upsert_repository_sync_state(
            db,
            project_key=project_key,
            sync_uuid=sync_uuid,
            payload=payload,
            deleted=bool(item.get("deleted")),
            revision=revision,
            source_updated_at=source_updated_at,
            applied_change_id=None,
            updated_by_job_id=None,
        )
        state_row.payload_hash = str(item.get("payload_hash") or "") or _repository_sync_payload_hash(payload)
        state_row.origin_node_id = str(item.get("origin_node_id") or "") or None
        state_row.origin_change_uuid = str(item.get("origin_change_uuid") or "") or None
        state_row.server_instance_id = str(item.get("server_node_id") or item.get("server_instance_id") or "") or None
        db.add(state_row)
        applied_uuids.add(sync_uuid)
    db.flush()
    return _apply_project_sync_states_to_local(
        db,
        project_key=project_key,
        fallback_user_id=fallback_user_id,
        target_sync_uuids=applied_uuids,
    )


def _mark_repository_push_results(
    db: Session,
    *,
    project_key: str,
    results: list[dict],
    fallback_user_id: Optional[int],
) -> tuple[int, int, int]:
    uploaded = 0
    conflicts = 0
    failed = 0
    canonical_states: dict[str, dict] = {}
    for result in results:
        if not isinstance(result, dict):
            continue
        change_uuid = str(result.get("change_uuid") or "").strip()
        change = (
            db.query(RepositorySyncChange)
            .filter(
                RepositorySyncChange.project_key == project_key,
                RepositorySyncChange.change_uuid == change_uuid,
            )
            .first()
        )
        if not change:
            continue
        outcome = str(result.get("outcome") or "").strip()
        if outcome in {"applied", "already_applied", "no_op"}:
            change.status = _SYNC_CHANGE_SYNCED
            uploaded += 1
        elif outcome == "conflict_server_wins":
            change.status = _SYNC_CHANGE_RESOLVED_SERVER
            conflicts += 1
        else:
            change.status = _SYNC_CHANGE_FAILED
            change.error_message = str(result.get("error") or "同步服务器拒绝了该变更")
            failed += 1
        change.server_revision = int(result.get("server_revision") or 0)
        change.synced_at = datetime.utcnow()
        db.add(change)
        canonical = result.get("canonical")
        if isinstance(canonical, dict):
            sync_uuid = str(canonical.get("sync_uuid") or "").strip()
            if not sync_uuid:
                continue
            revision = int(canonical.get("revision") or 0)
            previous = canonical_states.get(sync_uuid)
            previous_revision = int(previous.get("revision") or 0) if previous else -1
            if revision > previous_revision:
                canonical_states[sync_uuid] = canonical
            elif revision == previous_revision and canonical != previous:
                raise RuntimeError("同步服务器为同一制品版本返回了不一致的状态")
    db.flush()
    _apply_peer_canonical_states(
        db,
        project_key=project_key,
        states=list(canonical_states.values()),
        fallback_user_id=fallback_user_id,
    )
    return uploaded, conflicts, failed


def _push_repository_changes_to_peer(
    db: Session,
    *,
    project_key: str,
    config: dict,
    fallback_user_id: Optional[int],
    lease_owner_id: Optional[str] = None,
    lease_seconds: int = _SYNC_LEASE_SECONDS,
    expected_server_instance_id: Optional[str] = None,
) -> tuple[int, int, int, str, str]:
    health = _repository_peer_health(config)
    server_node_id = str(health.get("node_id") or "")
    server_instance_id = str(health.get("server_instance_id") or server_node_id)
    if expected_server_instance_id and server_instance_id != expected_server_instance_id:
        raise RuntimeError("同步服务器数据库实例在本地快照准备后发生变化")
    uploaded = conflicts = failed = 0
    batch_size = max(int(config.get("batch_size") or _SYNC_AUTO_BATCH_LIMIT), 1)
    while True:
        rows = (
            db.query(RepositorySyncChange)
            .filter(
                RepositorySyncChange.project_key == project_key,
                RepositorySyncChange.status == _SYNC_CHANGE_PENDING,
            )
            .order_by(RepositorySyncChange.created_at.asc(), RepositorySyncChange.id.asc())
            .limit(batch_size)
            .all()
        )
        if not rows:
            break
        for row in rows:
            _prepare_repository_sync_change(db, row)
        if lease_owner_id:
            _renew_repository_sync_lease(db, project_key, lease_owner_id, lease_seconds=lease_seconds)
        db.commit()
        wire_changes = [_repository_change_wire_payload(row) for row in rows]
        response = _repository_peer_request_json(
            config,
            f"/api/repositories/peer-sync/v1/projects/{urllib.parse.quote(project_key, safe='')}/push",
            payload={
                "protocol_version": _SYNC_PROTOCOL_VERSION,
                "node_id": get_repository_sync_node_id(),
                "batch_uuid": uuid.uuid4().hex,
                "changes": wire_changes,
            },
        )
        response_node_id = str(response.get("server_node_id") or "")
        if response_node_id and response_node_id != server_node_id:
            raise RuntimeError("同步服务器节点标识在请求期间发生变化")
        response_instance_id = str(response.get("server_instance_id") or response_node_id)
        if response_instance_id and response_instance_id != server_instance_id:
            raise RuntimeError("同步服务器数据库实例在请求期间发生变化")
        results = response.get("results") if isinstance(response.get("results"), list) else []
        returned = {str(item.get("change_uuid") or "") for item in results if isinstance(item, dict)}
        expected = {str(item.get("change_uuid") or "") for item in wire_changes}
        if returned != expected:
            raise RuntimeError("同步服务器未完整确认本批次变更")
        batch_uploaded, batch_conflicts, batch_failed = _mark_repository_push_results(
            db,
            project_key=project_key,
            results=results,
            fallback_user_id=fallback_user_id,
        )
        uploaded += batch_uploaded
        conflicts += batch_conflicts
        failed += batch_failed
        if lease_owner_id:
            _renew_repository_sync_lease(db, project_key, lease_owner_id, lease_seconds=lease_seconds)
        db.commit()
    return uploaded, conflicts, failed, server_node_id, server_instance_id


def _pull_repository_states_from_peer(
    db: Session,
    *,
    project_key: str,
    config: dict,
    fallback_user_id: Optional[int],
    server_node_id: str,
    server_instance_id: str,
    lease_owner_id: Optional[str] = None,
    lease_seconds: int = _SYNC_LEASE_SECONDS,
) -> int:
    peer, _ = _get_or_create_repository_sync_peer(db, project_key, str(config.get("server_base_url") or ""))
    if str(getattr(peer, "server_instance_id", "") or "") not in {"", server_instance_id}:
        peer.pulled_revision = 0
    peer.server_instance_id = server_instance_id
    db.add(peer)
    if lease_owner_id:
        _renew_repository_sync_lease(db, project_key, lease_owner_id, lease_seconds=lease_seconds)
    db.commit()
    downloaded = 0
    batch_size = max(int(config.get("batch_size") or _SYNC_AUTO_BATCH_LIMIT), 1)
    while True:
        after_revision = int(getattr(peer, "pulled_revision", 0) or 0)
        query = urllib.parse.urlencode({"after_revision": after_revision, "limit": batch_size})
        response = _repository_peer_request_json(
            config,
            f"/api/repositories/peer-sync/v1/projects/{urllib.parse.quote(project_key, safe='')}/pull?{query}",
            method="GET",
        )
        response_node_id = str(response.get("server_node_id") or "")
        if response_node_id != server_node_id:
            raise RuntimeError("同步服务器节点标识发生变化")
        response_instance_id = str(response.get("server_instance_id") or response_node_id)
        if response_instance_id != server_instance_id:
            raise RuntimeError("同步服务器数据库实例发生变化")
        states = response.get("states") if isinstance(response.get("states"), list) else []
        downloaded += _apply_peer_canonical_states(
            db,
            project_key=project_key,
            states=states,
            fallback_user_id=fallback_user_id,
        )
        peer = (
            db.query(RepositorySyncPeer)
            .filter(
                RepositorySyncPeer.project_key == project_key,
                RepositorySyncPeer.server_base_url == str(config.get("server_base_url") or ""),
            )
            .one()
        )
        peer.server_instance_id = server_instance_id
        peer.pulled_revision = max(
            int(getattr(peer, "pulled_revision", 0) or 0),
            int(response.get("next_revision") or after_revision),
        )
        peer.last_pull_at = datetime.utcnow()
        db.add(peer)
        if lease_owner_id:
            _renew_repository_sync_lease(db, project_key, lease_owner_id, lease_seconds=lease_seconds)
        db.commit()
        if not bool(response.get("has_more")):
            break
    return downloaded


def _seed_authoritative_repository_snapshot(db: Session, project_key: str) -> int:
    """Queue baseline changes for repositories created before the outbox existed.

    Server/standalone upgrades can contain business rows but no sync state.  If
    a client then sends a zero-based bootstrap change, the empty state table
    would incorrectly let the client replace server data.  Seed those rows into
    the normal transactional outbox first; publishing them establishes a
    non-zero authoritative revision before peer changes are evaluated.
    """

    state_uuids = {
        str(row[0] or "").strip()
        for row in db.query(RepositorySyncState.sync_uuid)
        .filter(RepositorySyncState.project_key == project_key)
        .all()
        if str(row[0] or "").strip()
    }
    pending_uuids = {
        str(row[0] or "").strip()
        for row in db.query(RepositorySyncChange.repo_sync_uuid)
        .filter(
            RepositorySyncChange.project_key == project_key,
            RepositorySyncChange.status == _SYNC_CHANGE_PENDING,
        )
        .all()
        if str(row[0] or "").strip()
    }
    seeded = 0
    repos = db.query(Repository).filter(Repository.project_key == project_key).all()
    for repo in repos:
        sync_uuid = _ensure_repository_sync_uuid(repo)
        db.add(repo)
        if sync_uuid in state_uuids or sync_uuid in pending_uuids:
            continue
        file_detail = _safe_json_loads(getattr(repo, "file_detail_json", None))
        change_type = (
            _SYNC_CHANGE_DELETE_SERVER
            if bool(file_detail.get("sync_deleted_on_server"))
            else _SYNC_CHANGE_UPSERT
        )
        change = _record_repository_sync_change_for_repo(
            db,
            repo,
            change_type=change_type,
            current_user=None,
            source="server_upgrade_baseline",
        )
        if change is not None:
            pending_uuids.add(sync_uuid)
            seeded += 1
    return seeded


def _publish_local_repository_changes(
    db: Session,
    *,
    project_key: str,
    fallback_user_id: Optional[int] = None,
    lease_owner_id: Optional[str] = None,
    lease_seconds: int = _SYNC_LEASE_SECONDS,
) -> tuple[int, int, int]:
    uploaded = conflicts = failed = 0
    # This is called only for authoritative roles (the local server job and
    # peer endpoints).  Keep baseline seeding in the same caller-owned
    # transaction as the first publication batch.
    _seed_authoritative_repository_snapshot(db, project_key)
    while True:
        rows = (
            db.query(RepositorySyncChange)
            .filter(
                RepositorySyncChange.project_key == project_key,
                RepositorySyncChange.status == _SYNC_CHANGE_PENDING,
            )
            .order_by(RepositorySyncChange.created_at.asc(), RepositorySyncChange.id.asc())
            .limit(_SYNC_AUTO_BATCH_LIMIT)
            .all()
        )
        if not rows:
            break
        for row in rows:
            _prepare_repository_sync_change(db, row)
        db.flush()
        result = _apply_repository_peer_changes(
            db,
            project_key=project_key,
            origin_node_id=get_repository_sync_node_id(),
            changes=[_repository_change_wire_payload(row) for row in rows],
        )
        batch_uploaded, batch_conflicts, batch_failed = _mark_repository_push_results(
            db,
            project_key=project_key,
            results=result.get("results") if isinstance(result.get("results"), list) else [],
            fallback_user_id=fallback_user_id,
        )
        uploaded += batch_uploaded
        conflicts += batch_conflicts
        failed += batch_failed
        if lease_owner_id:
            _renew_repository_sync_lease(db, project_key, lease_owner_id, lease_seconds=lease_seconds)
        db.commit()
    # Persist committed revision high-water marks before a job or endpoint can
    # report success.  If the sidecar cannot be made durable, a retry is safer
    # than acknowledging a cursor that a later database restore could hide.
    _get_repository_server_instance_id(db)
    return uploaded, conflicts, failed


def _acquire_repository_sync_lease(
    db: Session,
    project_key: str,
    owner_id: str,
    *,
    lease_seconds: int = _SYNC_LEASE_SECONDS,
) -> bool:
    db.rollback()
    if db.get_bind().dialect.name == "sqlite":
        db.execute(text("BEGIN IMMEDIATE"))
    now = datetime.utcnow()
    lease = (
        db.query(RepositorySyncLease)
        .filter(RepositorySyncLease.project_key == project_key)
        .first()
    )
    if lease and str(getattr(lease, "owner_id", "") or "") != owner_id and getattr(lease, "lease_until", None) and lease.lease_until > now:
        db.rollback()
        return False
    if not lease:
        lease = RepositorySyncLease(project_key=project_key)
    lease.owner_id = owner_id
    lease.lease_until = now + timedelta(seconds=max(int(lease_seconds), 60))
    lease.heartbeat_at = now
    db.add(lease)
    db.commit()
    return True


def _renew_repository_sync_lease(
    db: Session,
    project_key: str,
    owner_id: str,
    *,
    lease_seconds: int = _SYNC_LEASE_SECONDS,
) -> None:
    lease = (
        db.query(RepositorySyncLease)
        .filter(
            RepositorySyncLease.project_key == project_key,
            RepositorySyncLease.owner_id == owner_id,
        )
        .first()
    )
    if not lease:
        raise RuntimeError("仓库数据同步租约已丢失")
    now = datetime.utcnow()
    lease.lease_until = now + timedelta(seconds=max(int(lease_seconds), 60))
    lease.heartbeat_at = now
    db.add(lease)


def _release_repository_sync_lease(db: Session, project_key: str, owner_id: str) -> None:
    db.rollback()
    lease = (
        db.query(RepositorySyncLease)
        .filter(
            RepositorySyncLease.project_key == project_key,
            RepositorySyncLease.owner_id == owner_id,
        )
        .first()
    )
    if lease:
        # owner_id/lease_until are deliberately NOT NULL.  Removing the row is
        # both the clean release operation and prevents a stale owner from
        # blocking the next background cycle.
        db.delete(lease)
        db.commit()


def _apply_project_auto_sync_entry_to_local(
    db: Session,
    *,
    project_key: str,
    sync_uuid: str,
    entry: dict,
    existing_by_sync_uuid: dict[str, Repository],
    fallback_user_id: Optional[int],
) -> int:
    repo = existing_by_sync_uuid.get(sync_uuid)
    deleted = bool(entry.get("deleted"))

    if deleted:
        if not repo:
            return 0
        file_detail = _safe_json_loads(getattr(repo, "file_detail_json", None))
        location_state = _get_repository_location_state(repo, file_detail)
        if location_state["local_exists"]:
            repo.download_uri = None
            file_detail.pop("download_url", None)
            file_detail.pop("download_url_with_id", None)
            file_detail["sync_deleted_on_server"] = True
            _apply_repository_location_state(
                repo,
                file_detail,
                local_exists=location_state["local_exists"],
                local_path=location_state["local_path"],
                server_exists=False,
                server_path=None,
                server_target=None,
            )
            db.add(repo)
            return 1
        _detach_repository_references(db, repo, project_key=project_key)
        db.delete(repo)
        existing_by_sync_uuid.pop(sync_uuid, None)
        return 1

    created = False
    if not repo:
        local_user_id: Optional[int] = None
        try:
            candidate_user_id = int(fallback_user_id) if fallback_user_id is not None else None
        except (TypeError, ValueError):
            candidate_user_id = None
        if candidate_user_id is not None:
            local_user_id = (
                db.query(User.id)
                .filter(User.id == candidate_user_id)
                .scalar()
            )
        repo = Repository(
            project_key=project_key,
            # Never consume a user ID from a remote/legacy payload.  Only a
            # verified user from this local database may own the new row.
            created_by_user_id=local_user_id,
            source_type=str(entry.get("source_type") or "local_upload"),
        )
        created = True

    previous_detail_json = str(getattr(repo, "file_detail_json", "") or "")
    previous_payload = {
        "name": getattr(repo, "name", None),
        "repo_id": getattr(repo, "repo_id", None),
        "tenant": getattr(repo, "tenant", None),
        "description": getattr(repo, "description", None),
        "version": getattr(repo, "version", None),
        "size": getattr(repo, "size", None),
        "md5": getattr(repo, "md5", None),
        "sha256": getattr(repo, "sha256", None),
        "source_type": getattr(repo, "source_type", None),
        "remote_repo_id": getattr(repo, "remote_repo_id", None),
        "display_path": getattr(repo, "display_path", None),
        "download_uri": getattr(repo, "download_uri", None),
        "repo_detail_json": getattr(repo, "repo_detail_json", None),
    }

    current_payload = {
        "name": str(entry.get("name") or previous_payload["name"] or "未命名文件"),
        "repo_id": entry.get("repo_id"),
        "tenant": entry.get("tenant"),
        "description": entry.get("description"),
        "version": entry.get("version"),
        "size": entry.get("size"),
        "md5": entry.get("md5"),
        "sha256": entry.get("sha256"),
        "source_type": str(entry.get("source_type") or previous_payload["source_type"] or "local_upload"),
        "remote_repo_id": entry.get("remote_repo_id"),
        "display_path": entry.get("display_path"),
        "download_uri": entry.get("download_uri"),
        "repo_detail_json": json.dumps(entry.get("repo_detail") or {}, ensure_ascii=False) if entry.get("repo_detail") else None,
    }

    file_detail = _safe_json_loads(previous_detail_json)
    previous_reference = file_detail.get("repository_reference_sha256")
    image_reference = str(entry.get("repository_reference_sha256") or "").strip().lower()
    if current_payload["name"].lower().endswith(".img") and re.fullmatch(r"[0-9a-f]{64}", image_reference):
        file_detail["repository_reference_sha256"] = image_reference
    else:
        file_detail.pop("repository_reference_sha256", None)
    needs_update = (
        created or
        previous_payload != current_payload or
        previous_reference != file_detail.get("repository_reference_sha256") or
        bool(file_detail.get("server_exists")) != bool(entry.get("server_exists")) or
        str(file_detail.get("server_path") or "").strip() != str(entry.get("server_path") or "").strip() or
        str(file_detail.get("server_target") or "").strip() != str(entry.get("server_target") or "").strip() or
        file_detail.get("sync_deleted_on_server") is not False
    )

    if not needs_update:
        return 0

    repo.sync_uuid = sync_uuid
    repo.project_key = project_key
    repo.name = current_payload["name"]
    repo.repo_id = current_payload["repo_id"]
    repo.tenant = current_payload["tenant"]
    repo.description = current_payload["description"]
    repo.version = current_payload["version"]
    repo.size = current_payload["size"]
    repo.md5 = current_payload["md5"]
    repo.sha256 = current_payload["sha256"]
    repo.source_type = current_payload["source_type"]
    repo.remote_repo_id = current_payload["remote_repo_id"]
    repo.display_path = current_payload["display_path"]
    repo.download_uri = current_payload["download_uri"]
    repo.repo_detail_json = current_payload["repo_detail_json"]

    location_state = _get_repository_location_state(repo, file_detail)
    if repo.download_uri:
        file_detail["download_url"] = repo.download_uri
        file_detail["download_url_with_id"] = repo.download_uri
    else:
        file_detail.pop("download_url", None)
        file_detail.pop("download_url_with_id", None)
    file_detail["sync_deleted_on_server"] = False
    _apply_repository_location_state(
        repo,
        file_detail,
        local_exists=location_state["local_exists"],
        local_path=location_state["local_path"],
        server_exists=bool(entry.get("server_exists")),
        server_path=entry.get("server_path"),
        server_target=entry.get("server_target"),
    )
    db.add(repo)
    existing_by_sync_uuid[sync_uuid] = repo

    return 1


def _apply_project_auto_sync_state_to_local(
    db: Session,
    *,
    project_key: str,
    state: dict,
    fallback_user_id: Optional[int],
    target_sync_uuids: Optional[set[str]] = None,
) -> int:
    changed_count = 0
    query = db.query(Repository).filter(Repository.project_key == project_key)
    if target_sync_uuids is not None:
        query = query.filter(Repository.sync_uuid.in_(target_sync_uuids))

    rows = query.all()
    existing_by_sync_uuid: dict[str, Repository] = {}
    for row in rows:
        sync_uuid = _ensure_repository_sync_uuid(row)
        existing_by_sync_uuid[sync_uuid] = row
        db.add(row)
    entries = state.get("entries") if isinstance(state.get("entries"), dict) else {}
    for sync_uuid, entry in entries.items():
        if not isinstance(entry, dict):
            continue
        if target_sync_uuids is not None and str(sync_uuid) not in target_sync_uuids:
            continue
        changed_count += _apply_project_auto_sync_entry_to_local(
            db,
            project_key=project_key,
            sync_uuid=str(sync_uuid),
            entry=entry,
            existing_by_sync_uuid=existing_by_sync_uuid,
            fallback_user_id=fallback_user_id,
        )
    return changed_count


def _apply_project_sync_states_to_local(
    db: Session,
    *,
    project_key: str,
    fallback_user_id: Optional[int],
    target_sync_uuids: Optional[set[str]] = None,
) -> int:
    query = (
        db.query(RepositorySyncState)
        .filter(RepositorySyncState.project_key == project_key)
    )
    if target_sync_uuids is not None:
        query = query.filter(RepositorySyncState.sync_uuid.in_(target_sync_uuids))

    rows = query.order_by(RepositorySyncState.revision.asc(), RepositorySyncState.id.asc()).all()

    state = {
        "revision": max([int(getattr(row, "revision", 0) or 0) for row in rows] or [0]),
        "entries": {},
    }
    for row in rows:
        sync_uuid = str(getattr(row, "sync_uuid", "") or "").strip()
        if not sync_uuid:
            continue
        state["entries"][sync_uuid] = _sync_state_payload(row)
    return _apply_project_auto_sync_state_to_local(
        db,
        project_key=project_key,
        state=state,
        fallback_user_id=fallback_user_id,
        target_sync_uuids=target_sync_uuids,
    )


def _run_repository_auto_sync_job(job_id: int, project_key: str) -> None:
    db = SessionLocal()
    owner_id = uuid.uuid4().hex
    lease_acquired = False
    try:
        job = db.query(RepositorySyncJob).filter(RepositorySyncJob.id == job_id).first()
        if not job:
            return
        sync_config = _get_repository_data_sync_config()
        lease_seconds = max(
            _SYNC_LEASE_SECONDS,
            int(float(sync_config.get("request_timeout_seconds") or 30)) + 60,
        )
        lease_acquired = _acquire_repository_sync_lease(
            db,
            project_key,
            owner_id,
            lease_seconds=lease_seconds,
        )
        if not lease_acquired:
            raise RuntimeError("当前项目已有其他实例正在同步")
        setting = _get_or_create_project_setting(db, project_key)
        setting_config = _safe_json_loads(getattr(setting, "codearts_config_json", None))
        project_delete_pending = bool(setting_config.get(_SYNC_PROJECT_DELETE_PENDING_FIELD))
        total_pending_before = (
            db.query(RepositorySyncChange)
            .filter(
                RepositorySyncChange.project_key == project_key,
                RepositorySyncChange.status == _SYNC_CHANGE_PENDING,
            )
            .count()
        )
        job.status = _SYNC_JOB_RUNNING
        job.started_at = datetime.utcnow()
        job.finished_at = None
        job.error_message = None
        job.pending_change_count = total_pending_before
        db.add(job)
        db.commit()

        _migrate_legacy_auto_sync_state(db, setting, project_key)
        if setting and getattr(setting, "auto_sync_state_json", None):
            setting.auto_sync_state_json = None
            db.add(setting)
        db.commit()
        upload_count = conflict_count = skipped_count = download_count = 0
        server_node_id: Optional[str] = None
        server_instance_id: Optional[str] = None
        if sync_config.get("role") == "client":
            initial_health = _repository_peer_health(sync_config)
            initial_instance_id = str(
                initial_health.get("server_instance_id")
                or initial_health.get("node_id")
                or ""
            )
            existing_peer = (
                db.query(RepositorySyncPeer)
                .filter(
                    RepositorySyncPeer.project_key == project_key,
                    RepositorySyncPeer.server_base_url == str(sync_config.get("server_base_url") or ""),
                )
                .first()
            )
            previous_instance_id = str(getattr(existing_peer, "server_instance_id", "") or "") if existing_peer else ""
            force_bootstrap = bool(
                existing_peer
                and (
                    previous_instance_id != initial_instance_id
                    or (
                        not previous_instance_id
                        and int(getattr(existing_peer, "pulled_revision", 0) or 0) > 0
                    )
                )
            )
            peer = _seed_repository_peer_snapshot(
                db,
                project_key,
                sync_config,
                force=force_bootstrap,
                server_instance_id=initial_instance_id,
            )
            db.commit()
            # A cycle is push followed by pull. If a local edit arrives during
            # pull, start another cycle so a successful job never leaves work
            # silently queued.
            for _ in range(20):
                pushed, conflicts, failed, server_node_id, server_instance_id = _push_repository_changes_to_peer(
                    db,
                    project_key=project_key,
                    config=sync_config,
                    fallback_user_id=getattr(job, "triggered_by_user_id", None),
                    lease_owner_id=owner_id,
                    lease_seconds=lease_seconds,
                    expected_server_instance_id=initial_instance_id,
                )
                upload_count += pushed
                conflict_count += conflicts
                skipped_count += failed
                download_count += _pull_repository_states_from_peer(
                    db,
                    project_key=project_key,
                    config=sync_config,
                    fallback_user_id=getattr(job, "triggered_by_user_id", None),
                    server_node_id=server_node_id,
                    server_instance_id=server_instance_id,
                    lease_owner_id=owner_id,
                    lease_seconds=lease_seconds,
                )
                remaining = (
                    db.query(RepositorySyncChange.id)
                    .filter(
                        RepositorySyncChange.project_key == project_key,
                        RepositorySyncChange.status == _SYNC_CHANGE_PENDING,
                    )
                    .count()
                )
                if remaining == 0:
                    break
            else:
                raise RuntimeError("同步期间本地变更持续写入，已达到安全循环上限")
            peer = (
                db.query(RepositorySyncPeer)
                .filter(
                    RepositorySyncPeer.project_key == project_key,
                    RepositorySyncPeer.server_base_url == str(sync_config.get("server_base_url") or ""),
                )
                .one()
            )
            peer.bootstrap_completed_at = peer.bootstrap_completed_at or datetime.utcnow()
            peer.last_push_at = datetime.utcnow()
            peer.last_success_at = datetime.utcnow()
            peer.last_error = None
            db.add(peer)
            db.commit()
        else:
            upload_count, conflict_count, skipped_count = _publish_local_repository_changes(
                db,
                project_key=project_key,
                fallback_user_id=getattr(job, "triggered_by_user_id", None),
                lease_owner_id=owner_id,
                lease_seconds=lease_seconds,
            )

        remaining_pending = (
            db.query(RepositorySyncChange)
            .filter(
                RepositorySyncChange.project_key == project_key,
                RepositorySyncChange.status == _SYNC_CHANGE_PENDING,
            )
            .count()
        )
        job.status = _SYNC_JOB_SUCCESS
        job.finished_at = datetime.utcnow()
        job.upload_count = upload_count
        job.download_count = download_count
        job.conflict_count = conflict_count
        job.total_synced_count = upload_count + download_count
        job.pending_change_count = remaining_pending
        job.skipped_count = skipped_count
        job.result_json = json.dumps(
            {
                "mode": "peer" if sync_config.get("role") == "client" else "authoritative",
                "server_node_id": server_node_id,
                "server_instance_id": server_instance_id,
                "revision": _get_project_sync_state_revision(db, project_key),
                "upload_count": upload_count,
                "download_count": download_count,
                "conflict_count": conflict_count,
                "pending_change_count": remaining_pending,
                "batch_limit": int(sync_config.get("batch_size") or _SYNC_AUTO_BATCH_LIMIT),
            },
            ensure_ascii=False,
        )
        # The project may have been re-added while this older delete job was
        # running.  Refresh before removing the setting: a stale job must not
        # delete the new configuration or its freshly seeded members.
        db.refresh(setting)
        current_setting_config = _safe_json_loads(getattr(setting, "codearts_config_json", None))
        delete_still_pending = bool(current_setting_config.get(_SYNC_PROJECT_DELETE_PENDING_FIELD))
        delete_completed = bool(
            project_delete_pending
            and delete_still_pending
            and remaining_pending == 0
            and conflict_count == 0
            and skipped_count == 0
        )
        if delete_completed:
            db.query(RepositoryProjectMember).filter(
                RepositoryProjectMember.project_key == project_key
            ).delete(synchronize_session=False)
            db.delete(setting)
        else:
            if project_delete_pending and delete_still_pending and (conflict_count > 0 or skipped_count > 0):
                # Server-wins conflict means the requested project deletion did
                # not complete.  Make the project visible again instead of
                # leaving a permanently hidden, non-retryable configuration.
                current_setting_config.pop(_SYNC_PROJECT_DELETE_PENDING_FIELD, None)
                setting.codearts_config_json = json.dumps(current_setting_config, ensure_ascii=False)
                setting.auto_sync_last_error = "项目删除未被同步服务器接受，已保留服务器状态"
            else:
                setting.auto_sync_last_error = None
            setting.auto_sync_last_job_id = job.id
            setting.auto_sync_last_success_at = job.finished_at
            db.add(setting)
        db.add(job)
        db.commit()
    except Exception as exc:
        db.rollback()
        job = db.query(RepositorySyncJob).filter(RepositorySyncJob.id == job_id).first()
        setting = db.query(RepositoryProjectSetting).filter(RepositoryProjectSetting.project_key == project_key).first()
        if job:
            job.status = _SYNC_JOB_FAILED
            job.finished_at = datetime.utcnow()
            job.error_message = str(exc)
            db.add(job)
        if setting:
            setting.auto_sync_last_job_id = getattr(job, "id", None)
            setting.auto_sync_last_error = str(exc)
            db.add(setting)
        db.commit()
        logger.exception(
            "repository.auto_sync.failed | %s",
            json.dumps({"project_key": project_key, "job_id": job_id, "error": str(exc)}, ensure_ascii=False, default=str),
        )
    finally:
        if lease_acquired:
            try:
                _release_repository_sync_lease(db, project_key, owner_id)
            except Exception:
                logger.exception("repository.auto_sync.lease_release_failed | project_key=%s", project_key)
        db.close()
        with _SYNC_RUNTIME_LOCK:
            _SYNC_RUNNING_PROJECTS.discard(project_key)


def _launch_repository_auto_sync_job(job_id: int, project_key: str) -> bool:
    with _SYNC_RUNTIME_LOCK:
        if project_key in _SYNC_RUNNING_PROJECTS:
            return False
        _SYNC_RUNNING_PROJECTS.add(project_key)
    worker = threading.Thread(
        target=_run_repository_auto_sync_job,
        args=(job_id, project_key),
        name=f"repository-auto-sync-{project_key}",
        daemon=True,
    )
    worker.start()
    _mark_repository_auto_sync_launched(project_key)
    return True


def recover_repository_auto_sync_jobs() -> None:
    db = SessionLocal()
    try:
        # Lease owners are in-process worker identities.  After a service
        # restart none of them can still be alive, so retaining a future lease
        # would unnecessarily block automatic recovery for up to the request
        # timeout window.
        db.query(RepositorySyncLease).delete(synchronize_session=False)
        interrupted_jobs = (
            db.query(RepositorySyncJob)
            .filter(RepositorySyncJob.status.in_([_SYNC_JOB_PENDING, _SYNC_JOB_RUNNING]))
            .all()
        )
        if not interrupted_jobs:
            db.commit()
            return
        interrupted_projects = {str(getattr(job, "project_key", "") or "").strip() for job in interrupted_jobs if str(getattr(job, "project_key", "") or "").strip()}
        now = datetime.utcnow()
        for job in interrupted_jobs:
            job.status = _SYNC_JOB_FAILED
            job.finished_at = now
            job.error_message = "服务重启导致同步作业中断，可自动重新触发"
            db.add(job)
        for project_key in interrupted_projects:
            setting = db.query(RepositoryProjectSetting).filter(RepositoryProjectSetting.project_key == project_key).first()
            if setting:
                setting.auto_sync_last_error = "服务重启导致同步作业中断，可自动重新触发"
                db.add(setting)
        db.commit()
    finally:
        db.close()


def _list_enabled_repository_sync_projects() -> list[dict]:
    """Load enabled CodeArts projects without depending on an interactive user."""
    db = SessionLocal()
    try:
        candidates: list[dict] = []
        for setting in db.query(RepositoryProjectSetting).all():
            project_key = str(getattr(setting, "project_key", "") or "").strip()
            raw_config = _safe_json_loads(getattr(setting, "codearts_config_json", None))
            delete_pending = bool(raw_config.get(_SYNC_PROJECT_DELETE_PENDING_FIELD))
            if not project_key.startswith("proj_") or not (bool(raw_config.get("enabled")) or delete_pending):
                continue
            candidates.append(
                {
                    "project_key": project_key,
                    "codearts_config": _build_effective_codearts_config(raw_config),
                    "triggered_by_user_id": getattr(setting, "updated_by_user_id", None),
                    "project_delete_pending": delete_pending,
                }
            )
        return candidates
    finally:
        db.close()


def _enqueue_repository_data_sync_job(
    project_key: str,
    *,
    triggered_by_user_id: Optional[int],
    trigger_source: str,
) -> Optional[int]:
    """Create and launch one durable job unless the project already has one."""
    if _is_repository_auto_sync_running(project_key):
        return None
    db = SessionLocal()
    job_id: Optional[int] = None
    try:
        running = (
            db.query(RepositorySyncJob)
            .filter(
                RepositorySyncJob.project_key == project_key,
                RepositorySyncJob.status.in_([_SYNC_JOB_PENDING, _SYNC_JOB_RUNNING]),
            )
            .first()
        )
        if running:
            return None
        pending_count = (
            db.query(RepositorySyncChange)
            .filter(
                RepositorySyncChange.project_key == project_key,
                RepositorySyncChange.status == _SYNC_CHANGE_PENDING,
            )
            .count()
        )
        setting = _get_or_create_project_setting(db, project_key)
        job = RepositorySyncJob(
            project_key=project_key,
            triggered_by_user_id=triggered_by_user_id,
            trigger_source=trigger_source,
            status=_SYNC_JOB_PENDING,
            pending_change_count=pending_count,
        )
        db.add(job)
        db.flush()
        job_id = int(job.id)
        setting.auto_sync_last_job_id = job_id
        setting.auto_sync_last_error = None
        db.add(setting)
        db.commit()
    finally:
        db.close()

    if job_id is None:
        return None
    if _launch_repository_auto_sync_job(job_id, project_key):
        return job_id

    # A simultaneous request won the in-process launch race.  Do not leave a
    # durable pending row that would make all future cycles appear busy.
    db = SessionLocal()
    try:
        job = db.query(RepositorySyncJob).filter(RepositorySyncJob.id == job_id).first()
        if job and job.status == _SYNC_JOB_PENDING:
            job.status = _SYNC_JOB_FAILED
            job.finished_at = datetime.utcnow()
            job.error_message = "auto sync already running; duplicate trigger skipped"
            db.add(job)
            db.commit()
    finally:
        db.close()
    return None


def _repository_sync_project_needs_run(
    project_key: str,
    sync_config: dict,
    *,
    became_online: bool,
) -> bool:
    """Check local outbox and, for a client, the remote revision cursor."""
    db = SessionLocal()
    try:
        pending_count = (
            db.query(RepositorySyncChange.id)
            .filter(
                RepositorySyncChange.project_key == project_key,
                RepositorySyncChange.status == _SYNC_CHANGE_PENDING,
            )
            .count()
        )
        if sync_config.get("role") != "client":
            if pending_count > 0:
                return True
            # An upgraded server may have repository rows that predate the
            # transactional outbox.  Treat a missing state as runnable work so
            # the coordinator establishes the authoritative baseline without
            # waiting for the first client request.
            state_uuids = {
                str(row[0] or "").strip()
                for row in db.query(RepositorySyncState.sync_uuid)
                .filter(RepositorySyncState.project_key == project_key)
                .all()
                if str(row[0] or "").strip()
            }
            repository_sync_uuids = [
                str(row[0] or "").strip()
                for row in db.query(Repository.sync_uuid)
                .filter(Repository.project_key == project_key)
                .all()
            ]
            return any(
                not sync_uuid or sync_uuid not in state_uuids
                for sync_uuid in repository_sync_uuids
            )
        peer = (
            db.query(RepositorySyncPeer)
            .filter(
                RepositorySyncPeer.project_key == project_key,
                RepositorySyncPeer.server_base_url == str(sync_config.get("server_base_url") or ""),
            )
            .first()
        )
        after_revision = int(getattr(peer, "pulled_revision", 0) or 0) if peer else 0
        peer_instance_id = str(getattr(peer, "server_instance_id", "") or "") if peer else ""
        needs_bootstrap = peer is None or getattr(peer, "bootstrap_completed_at", None) is None
    finally:
        db.close()

    # Verify the configured PCIDS server before creating a job, keeping normal
    # network outages silent and free from failed-job spam.
    health = _repository_peer_health(sync_config)
    server_node_id = str(health.get("node_id") or "")
    server_instance_id = str(health.get("server_instance_id") or server_node_id)
    if pending_count > 0 or became_online or needs_bootstrap or peer_instance_id != server_instance_id:
        return True
    query = urllib.parse.urlencode({"after_revision": after_revision})
    status = _repository_peer_request_json(
        sync_config,
        f"/api/repositories/peer-sync/v1/projects/{urllib.parse.quote(project_key, safe='')}/status?{query}",
        method="GET",
        timeout_seconds=float(sync_config.get("connect_timeout_seconds") or 3),
    )
    if str(status.get("server_node_id") or "") != server_node_id:
        raise RuntimeError("同步服务器节点标识在连通性检查期间发生变化")
    status_instance_id = str(status.get("server_instance_id") or server_node_id)
    return status_instance_id != server_instance_id or bool(status.get("has_changes"))


def _log_repository_sync_monitor_error(project_key: str, exc: Exception) -> None:
    now = time.monotonic()
    last_logged = _SYNC_MONITOR_ERROR_LOGGED_AT.get(project_key, 0.0)
    if now - last_logged < 300:
        return
    _SYNC_MONITOR_ERROR_LOGGED_AT[project_key] = now
    logger.warning(
        "repository.data_sync.monitor_unavailable | %s",
        json.dumps({"project_key": project_key, "error": str(exc)}, ensure_ascii=False, default=str),
    )


async def _monitor_repository_sync_project(candidate: dict, sync_config: dict) -> None:
    project_key = str(candidate.get("project_key") or "")
    codearts_config = candidate.get("codearts_config") if isinstance(candidate.get("codearts_config"), dict) else {}
    try:
        reachable = await asyncio.to_thread(
            _probe_codearts_repository_domain,
            codearts_config,
            float(sync_config.get("connect_timeout_seconds") or 3),
        )
        if not reachable:
            _SYNC_CODEARTS_ONLINE_PROJECTS.discard(project_key)
            return
        became_online = project_key not in _SYNC_CODEARTS_ONLINE_PROJECTS
        _SYNC_CODEARTS_ONLINE_PROJECTS.add(project_key)
        needs_run = await asyncio.to_thread(
            _repository_sync_project_needs_run,
            project_key,
            sync_config,
            became_online=became_online,
        )
        if needs_run:
            await asyncio.to_thread(
                _enqueue_repository_data_sync_job,
                project_key,
                triggered_by_user_id=candidate.get("triggered_by_user_id"),
                trigger_source="codearts_connection_monitor",
            )
        _SYNC_MONITOR_ERROR_LOGGED_AT.pop(project_key, None)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        _log_repository_sync_monitor_error(project_key, exc)


async def run_repository_data_sync_coordinator() -> None:
    """Continuously perform silent CodeArts reachability-triggered data sync."""
    global _SYNC_MONITOR_WAKE_EVENT
    wake_event = asyncio.Event()
    _SYNC_MONITOR_WAKE_EVENT = wake_event
    try:
        while True:
            wake_event.clear()
            interval_seconds = 30.0
            try:
                license_status = await asyncio.to_thread(get_license_status)
                if not license_status["valid"]:
                    interval_seconds = 5.0
                    _SYNC_CODEARTS_ONLINE_PROJECTS.clear()
                else:
                    sync_config = await asyncio.to_thread(_get_repository_data_sync_config)
                    interval_seconds = float(sync_config.get("interval_seconds") or interval_seconds)
                    if bool(sync_config.get("enabled")):
                        candidates = await asyncio.to_thread(_list_enabled_repository_sync_projects)
                        if candidates:
                            await asyncio.gather(
                                *(
                                    _monitor_repository_sync_project(candidate, sync_config)
                                    for candidate in candidates
                                )
                            )
                        configured_projects = {str(item.get("project_key") or "") for item in candidates}
                        _SYNC_CODEARTS_ONLINE_PROJECTS.intersection_update(configured_projects)
                    else:
                        _SYNC_CODEARTS_ONLINE_PROJECTS.clear()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("repository.data_sync.coordinator_cycle_failed")
            try:
                await asyncio.wait_for(wake_event.wait(), timeout=max(interval_seconds, 5.0))
            except asyncio.TimeoutError:
                pass
    except asyncio.CancelledError:
        raise
    finally:
        if _SYNC_MONITOR_WAKE_EVENT is wake_event:
            _SYNC_MONITOR_WAKE_EVENT = None
        _SYNC_CODEARTS_ONLINE_PROJECTS.clear()


def wake_repository_data_sync_coordinator() -> None:
    wake_event = _SYNC_MONITOR_WAKE_EVENT
    if wake_event is not None:
        wake_event.set()


def _ensure_repository_peer_server_enabled() -> dict:
    config = _get_repository_data_sync_config()
    if not bool(config.get("enabled")) or config.get("role") != "server":
        raise HTTPException(status_code=409, detail="当前实例不是仓库数据同步服务器")
    return config


def _acquire_repository_peer_project_lease(db: Session, project_key: str, config: dict) -> tuple[str, int]:
    owner_id = uuid.uuid4().hex
    lease_seconds = max(
        _SYNC_LEASE_SECONDS,
        int(float(config.get("request_timeout_seconds") or 30)) + 60,
    )
    if not _acquire_repository_sync_lease(
        db,
        project_key,
        owner_id,
        lease_seconds=lease_seconds,
    ):
        raise HTTPException(status_code=409, detail="当前项目正在同步，请稍后重试")
    return owner_id, lease_seconds


@router.get("/peer-sync/v1/health", response_model=Response)
async def repository_peer_sync_health(
    request: Request,
    db: Session = Depends(get_db),
):
    require_repository_sync_request(request)
    _ensure_repository_peer_server_enabled()
    server_instance_id = _get_repository_server_instance_id(db)
    db.commit()
    return {
        "code": 0,
        "message": "success",
        "data": {
            "protocol_version": _SYNC_PROTOCOL_VERSION,
            "node_id": get_repository_sync_node_id(),
            "server_instance_id": server_instance_id,
            "service": "pcids-repository-peer-sync",
        },
    }


@router.post("/peer-sync/v1/projects/{project_key}/push", response_model=Response)
async def repository_peer_sync_push(
    project_key: str,
    request: Request,
    payload: dict = Body(...),
    db: Session = Depends(get_db),
):
    request_context = require_repository_sync_request(request)
    config = _ensure_repository_peer_server_enabled()
    normalized_project_key = _normalize_project_sync_key(project_key)
    if int(payload.get("protocol_version") or 0) != _SYNC_PROTOCOL_VERSION:
        raise HTTPException(status_code=409, detail="仓库同步协议版本不兼容")
    origin_node_id = str(request_context.get("origin_node_id") or "")
    if str(payload.get("node_id") or "").strip() != origin_node_id:
        raise HTTPException(status_code=400, detail="同步节点标识与请求头不一致")
    changes = payload.get("changes") if isinstance(payload.get("changes"), list) else []
    max_batch = max(int(config.get("batch_size") or _SYNC_AUTO_BATCH_LIMIT), 1)
    if not changes or len(changes) > max_batch:
        raise HTTPException(status_code=400, detail=f"同步批次必须包含 1 到 {max_batch} 条变更")
    lease_owner_id, lease_seconds = _acquire_repository_peer_project_lease(
        db,
        normalized_project_key,
        config,
    )
    try:
        # Publish server-side CRUD first so incoming base revisions compare
        # against the latest authoritative state.
        _publish_local_repository_changes(
            db,
            project_key=normalized_project_key,
            lease_owner_id=lease_owner_id,
            lease_seconds=lease_seconds,
        )
        db.rollback()
        if db.get_bind().dialect.name == "sqlite":
            db.execute(text("BEGIN IMMEDIATE"))
        result = _apply_repository_peer_changes(
            db,
            project_key=normalized_project_key,
            origin_node_id=origin_node_id,
            changes=changes,
        )
        _renew_repository_sync_lease(
            db,
            normalized_project_key,
            lease_owner_id,
            lease_seconds=lease_seconds,
        )
        db.commit()
        result["server_instance_id"] = _get_repository_server_instance_id(db)
    except HTTPException:
        db.rollback()
        raise
    except Exception as exc:
        db.rollback()
        logger.exception("repository.peer_sync.push_failed | project_key=%s", normalized_project_key)
        raise HTTPException(status_code=500, detail=f"服务器应用同步变更失败：{exc}") from exc
    finally:
        try:
            _release_repository_sync_lease(db, normalized_project_key, lease_owner_id)
        except Exception:
            logger.exception("repository.peer_sync.lease_release_failed | project_key=%s", normalized_project_key)
    return {"code": 0, "message": "success", "data": result}


@router.get("/peer-sync/v1/projects/{project_key}/pull", response_model=Response)
async def repository_peer_sync_pull(
    project_key: str,
    request: Request,
    after_revision: int = Query(0, ge=0),
    limit: int = Query(500, ge=1, le=5000),
    db: Session = Depends(get_db),
):
    require_repository_sync_request(request)
    config = _ensure_repository_peer_server_enabled()
    normalized_project_key = _normalize_project_sync_key(project_key)
    effective_limit = min(int(limit), max(int(config.get("batch_size") or limit), 1))
    lease_owner_id, lease_seconds = _acquire_repository_peer_project_lease(db, normalized_project_key, config)
    try:
        _publish_local_repository_changes(
            db,
            project_key=normalized_project_key,
            lease_owner_id=lease_owner_id,
            lease_seconds=lease_seconds,
        )
        rows = (
            db.query(RepositorySyncState)
            .filter(
                RepositorySyncState.project_key == normalized_project_key,
                RepositorySyncState.revision > int(after_revision),
            )
            .order_by(RepositorySyncState.revision.asc(), RepositorySyncState.id.asc())
            .limit(effective_limit + 1)
            .all()
        )
        has_more = len(rows) > effective_limit
        page_rows = rows[:effective_limit]
        next_revision = max([int(getattr(row, "revision", 0) or 0) for row in page_rows] or [int(after_revision)])
        response_data = {
            "protocol_version": _SYNC_PROTOCOL_VERSION,
            "server_node_id": get_repository_sync_node_id(),
            "server_instance_id": _get_repository_server_instance_id(db),
            "server_revision": _current_repository_server_revision(db, normalized_project_key),
            "next_revision": next_revision,
            "has_more": has_more,
            "states": [_repository_state_wire_payload(row) for row in page_rows],
        }
    finally:
        _release_repository_sync_lease(db, normalized_project_key, lease_owner_id)
    return {
        "code": 0,
        "message": "success",
        "data": response_data,
    }


@router.get("/peer-sync/v1/projects/{project_key}/status", response_model=Response)
async def repository_peer_sync_status(
    project_key: str,
    request: Request,
    after_revision: int = Query(0, ge=0),
    db: Session = Depends(get_db),
):
    require_repository_sync_request(request)
    config = _ensure_repository_peer_server_enabled()
    normalized_project_key = _normalize_project_sync_key(project_key)
    lease_owner_id, lease_seconds = _acquire_repository_peer_project_lease(db, normalized_project_key, config)
    try:
        _publish_local_repository_changes(
            db,
            project_key=normalized_project_key,
            lease_owner_id=lease_owner_id,
            lease_seconds=lease_seconds,
        )
        revision = _current_repository_server_revision(db, normalized_project_key)
        server_instance_id = _get_repository_server_instance_id(db)
    finally:
        _release_repository_sync_lease(db, normalized_project_key, lease_owner_id)
    return {
        "code": 0,
        "message": "success",
        "data": {
            "protocol_version": _SYNC_PROTOCOL_VERSION,
            "server_node_id": get_repository_sync_node_id(),
            "server_instance_id": server_instance_id,
            "server_revision": revision,
            "has_changes": revision > int(after_revision),
        },
    }


@router.get("/codearts/config", response_model=Response)
async def get_codearts_config(
    project_key: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    normalized_project_key = _normalize_project_sync_key(project_key) if project_key else None
    if normalized_project_key:
        _require_project_membership(db, normalized_project_key, current_user)
    stored = _get_project_codearts_config_raw(db, normalized_project_key, current_user)
    cfg = _build_effective_codearts_config(stored)
    cfg["project_name"] = str(normalize_text(stored.get("project_name") or "")).strip()
    cfg.pop("download_username", None)
    cfg.pop("download_password", None)
    cfg.pop("devops_url", None)
    cfg.pop(_CODEARTS_INITIAL_SYNC_CREATOR, None)
    token_present = bool(cfg.get("token"))
    password_present = bool(cfg.get("password"))
    if "token" in cfg:
        cfg["token"] = ""
    if "password" in cfg:
        cfg["password"] = ""
    cfg["token_present"] = token_present
    cfg["password_present"] = password_present
    _log_event(
        "repository.codearts_config.get",
        **_current_user_log_context(current_user),
        enabled=bool(cfg.get("enabled")),
        repo_count=len(cfg.get("repo_ids") or []) if isinstance(cfg.get("repo_ids"), list) else 0,
        token_present=token_present,
        password_present=password_present,
    )
    return {"code": 0, "message": "success", "data": cfg}


@router.get("/codearts/status", response_model=Response)
async def get_codearts_status(
    project_key: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    response: FastAPIResponse = None,
    _: None = Depends(require_permission("repository:view")),
):
    if response is not None:
        response.headers["Cache-Control"] = "no-store"
    normalized_project_key = _normalize_project_sync_key(project_key) if project_key else None
    can_view_connection_details = True
    if normalized_project_key and not _is_super_admin(current_user):
        can_view_connection_details = bool(_get_current_user_project_role(db, normalized_project_key, current_user))
        if not can_view_connection_details:
            data_scope = getattr(getattr(current_user, "role", None), "data_scope", None) or "all"
            stored = _get_project_codearts_config_raw(db, normalized_project_key, current_user) if data_scope == "all" else {}
            if (
                not stored.get("enabled")
                or stored.get(_SYNC_PROJECT_DELETE_PENDING_FIELD)
                or f"proj_{str(stored.get('project_id') or '').strip()}" != normalized_project_key
            ):
                raise HTTPException(status_code=403, detail="无项目权限")
    phase = "configuration"
    failure_status = None
    try:
        stored_cfg = _get_project_codearts_config(db, normalized_project_key, current_user)
        if _is_codearts_web_private_config(stored_cfg):
            configured = bool(
                stored_cfg.get("enabled")
                and str(stored_cfg.get("project_id") or "").strip()
                and str(stored_cfg.get("domain_name") or "").strip()
                and str(stored_cfg.get("username") or "").strip()
                and str(stored_cfg.get("password") or "").strip()
            )
            phase = "web_reachability"
            connected = bool(
                configured
                and await asyncio.to_thread(
                    _probe_codearts_repository_domain,
                    stored_cfg,
                    int(_get_repository_data_sync_config().get("connect_timeout_seconds") or 3),
                )
            )
            detail = "" if connected else "Web 制品仓库域名当前不可访问" if configured else "Web 页面库配置不完整"
        else:
            phase = "iam"
            cfg, token = await _build_codearts_download_context_async(
                current_user,
                db,
                normalized_project_key,
            )
            phase = "repository_api"
            region = str(cfg.get("region") or "").strip()
            base_url = _safe_format_path(cfg["base_url"].rstrip("/"), region=region)
            if _normalize_codearts_repository_mode(cfg.get("repository_mode")) == _CODEARTS_REPOSITORY_MODE_PRIVATE:
                private_repo_id = str(cfg.get("private_repo_id") or "").strip()
                if not private_repo_id:
                    raise HTTPException(status_code=400, detail="私有库仓库地址未配置完整")
                await asyncio.to_thread(_get_codearts_private_repository_info, base_url, token, private_repo_id)
            else:
                await asyncio.to_thread(_get_codearts_project_list, base_url, token)
            connected, detail = True, ""
    except HTTPException as exc:
        failure_status = exc.status_code
        connected, detail = False, str(exc.detail or "CodeArts 连接失败")
    except Exception as exc:
        connected, detail = False, f"CodeArts 连接失败：{str(exc)}"
    _log_event(
        "repository.codearts_status.checked", project_key=normalized_project_key,
        phase=phase, connected=connected, failure_status=failure_status,
    )
    if not connected and not can_view_connection_details:
        detail = "当前项目无法连接 CodeArts"
    return {"code": 0, "message": "success", "data": {"connected": connected, "detail": detail}}


@router.get("/codearts/auto-sync/status", response_model=Response)
async def get_codearts_auto_sync_status(
    project_key: str = Query(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_permission("repository:view")),
):
    normalized_project_key = _normalize_project_sync_key(project_key)
    _require_project_membership(db, normalized_project_key, current_user)
    pending_change_count = (
        db.query(RepositorySyncChange)
        .filter(
            RepositorySyncChange.project_key == normalized_project_key,
            RepositorySyncChange.status == _SYNC_CHANGE_PENDING,
        )
        .count()
    )
    latest_job = (
        db.query(RepositorySyncJob)
        .filter(RepositorySyncJob.project_key == normalized_project_key)
        .order_by(RepositorySyncJob.id.desc())
        .first()
    )
    return {
        "code": 0,
        "message": "success",
        "data": {
            "project_key": normalized_project_key,
            "pending_change_count": pending_change_count,
            "running": bool(
                _is_repository_auto_sync_running(normalized_project_key)
                or latest_job
                and str(getattr(latest_job, "status", "") or "").strip() in {_SYNC_JOB_PENDING, _SYNC_JOB_RUNNING}
            ),
            "job": _sync_job_to_dict(latest_job, pending_change_count=pending_change_count),
        },
    }


@router.post("/codearts/auto-sync/trigger", response_model=Response)
async def trigger_codearts_auto_sync(
    payload: dict = Body(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_permission("repository:view")),
):
    normalized_project_key = _normalize_project_sync_key(payload.get("project_key"))
    _require_project_membership(db, normalized_project_key, current_user)
    codearts_cfg = _get_project_codearts_config(db, normalized_project_key, current_user)
    if not bool(codearts_cfg.get("enabled")):
        raise HTTPException(status_code=400, detail="当前项目未启用 CodeArts 自动同步")

    running_job = (
        db.query(RepositorySyncJob)
        .filter(
            RepositorySyncJob.project_key == normalized_project_key,
            RepositorySyncJob.status.in_([_SYNC_JOB_PENDING, _SYNC_JOB_RUNNING]),
        )
        .order_by(RepositorySyncJob.id.desc())
        .first()
    )
    pending_change_count = (
        db.query(RepositorySyncChange)
        .filter(
            RepositorySyncChange.project_key == normalized_project_key,
            RepositorySyncChange.status == _SYNC_CHANGE_PENDING,
        )
        .count()
    )
    latest_job = (
        db.query(RepositorySyncJob)
        .filter(RepositorySyncJob.project_key == normalized_project_key)
        .order_by(RepositorySyncJob.id.desc())
        .first()
    )
    data_sync_config = _get_repository_data_sync_config()
    if _is_repository_auto_sync_running(normalized_project_key):
        return {
            "code": 0,
            "message": "auto sync already running",
            "data": {
                "project_key": normalized_project_key,
                "pending_change_count": pending_change_count,
                "job": _sync_job_to_dict(running_job or latest_job, pending_change_count=pending_change_count),
            },
        }
    if running_job:
        return {
            "code": 0,
            "message": "同步任务已在后台运行",
            "data": {
                "project_key": normalized_project_key,
                "pending_change_count": pending_change_count,
                "job": _sync_job_to_dict(running_job, pending_change_count=pending_change_count),
            },
        }

    if (
        data_sync_config.get("role") != "client"
        and pending_change_count <= 0
        and latest_job
        and str(getattr(latest_job, "status", "") or "").strip() == _SYNC_JOB_SUCCESS
    ):
        return {
            "code": 0,
            "message": "no pending sync changes",
            "data": {
                "project_key": normalized_project_key,
                "pending_change_count": 0,
                "job": _sync_job_to_dict(latest_job, pending_change_count=0),
            },
        }
    if (
        data_sync_config.get("role") != "client"
        and pending_change_count <= 0
        and _repository_auto_sync_recently_launched(normalized_project_key)
    ):
        return {
            "code": 0,
            "message": "auto sync trigger throttled",
            "data": {
                "project_key": normalized_project_key,
                "pending_change_count": 0,
                "job": _sync_job_to_dict(latest_job, pending_change_count=0),
            },
        }

    setting = _get_or_create_project_setting(db, normalized_project_key)
    job = RepositorySyncJob(
        project_key=normalized_project_key,
        triggered_by_user_id=current_user.id,
        trigger_source=str(payload.get("trigger_source") or "auto_connection").strip() or "auto_connection",
        status=_SYNC_JOB_PENDING,
        pending_change_count=pending_change_count,
    )
    db.add(job)
    db.flush()
    setting.auto_sync_last_job_id = job.id
    setting.auto_sync_last_error = None
    db.add(setting)
    db.commit()
    db.refresh(job)

    if not _launch_repository_auto_sync_job(job.id, normalized_project_key):
        job.status = _SYNC_JOB_FAILED
        job.finished_at = datetime.utcnow()
        job.error_message = "auto sync already running; duplicate trigger skipped"
        db.add(job)
        db.commit()
        running_job = (
            db.query(RepositorySyncJob)
            .filter(
                RepositorySyncJob.project_key == normalized_project_key,
                RepositorySyncJob.status.in_([_SYNC_JOB_PENDING, _SYNC_JOB_RUNNING]),
            )
            .order_by(RepositorySyncJob.id.desc())
            .first()
        )
        return {
            "code": 0,
            "message": "同步任务已在后台运行",
            "data": {
                "project_key": normalized_project_key,
                "pending_change_count": pending_change_count,
                "job": _sync_job_to_dict(running_job, pending_change_count=pending_change_count),
            },
        }

    return {
        "code": 0,
        "message": "同步任务已在后台启动",
        "data": {
            "project_key": normalized_project_key,
            "pending_change_count": pending_change_count,
            "job": _sync_job_to_dict(job, pending_change_count=pending_change_count),
        },
    }


@router.post("/codearts/config", response_model=Response)
async def set_codearts_config(
    payload: dict = Body(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_any_permission("repository:add", "repository:edit")),
):
    _log_event(
        "repository.codearts_config.set.start",
        **_current_user_log_context(current_user),
        payload=payload,
    )
    project_id = str(payload.get("project_id") or "").strip()
    if not project_id:
        raise HTTPException(status_code=400, detail="项目ID未配置完整")
    project_key = f"proj_{project_id}"
    existing_setting = (
        db.query(RepositoryProjectSetting)
        .filter(RepositoryProjectSetting.project_key == project_key)
        .first()
    )
    existing_config = _safe_json_loads(getattr(existing_setting, "codearts_config_json", None)) if existing_setting else {}
    replacing_deleted_project = bool(existing_config.get(_SYNC_PROJECT_DELETE_PENDING_FIELD))

    operation = str(payload.get("operation") or "").strip().lower()
    if (operation == "create" or not existing_setting or replacing_deleted_project) and not _is_super_admin(current_user):
        if "repository:add" not in current_user.get_permissions():
            raise HTTPException(status_code=403, detail="缺少新建项目权限")
    elif existing_setting and not _is_super_admin(current_user) and "repository:edit" not in current_user.get_permissions():
        raise HTTPException(status_code=403, detail="缺少修改项目配置权限")
    if operation == "create" and existing_setting and not replacing_deleted_project:
        raise HTTPException(status_code=409, detail="该项目已存在，请使用“修改当前项目”更新配置")
    if operation == "edit" and not existing_setting:
        raise HTTPException(status_code=404, detail="要修改的项目不存在，请先新增项目")
    if existing_setting and not _is_super_admin(current_user):
        if replacing_deleted_project:
            # Members are intentionally removed during deletion.  Only the
            # user who initiated that deletion may revive its hidden setting.
            if existing_setting.updated_by_user_id != getattr(current_user, "id", None):
                raise HTTPException(status_code=403, detail="只有删除该项目的用户或超级管理员可以重新添加")
        elif _get_current_user_project_role(db, project_key, current_user) != "admin":
            raise HTTPException(status_code=403, detail="只有项目管理员可以修改项目配置")
    existing = existing_config
    merged = _merge_codearts_config(existing, payload)
    if replacing_deleted_project:
        merged.pop(_SYNC_PROJECT_DELETE_PENDING_FIELD, None)
    if existing_setting is None or replacing_deleted_project:
        merged[_CODEARTS_INITIAL_SYNC_CREATOR] = current_user.username
    effective = _build_effective_codearts_config(merged)
    is_web_private = _is_codearts_web_private_config(effective)
    configured_region = str(effective.get("region") or "").strip()
    if not configured_region and not is_web_private:
        raise HTTPException(status_code=400, detail="CodeArts 区域未配置")
    if configured_region and not is_web_private:
        _validate_codearts_region(configured_region)
    if _normalize_codearts_repository_mode(effective.get("repository_mode")) == _CODEARTS_REPOSITORY_MODE_PRIVATE and not is_web_private:
        private_repository_url = str(effective.get("private_repository_url") or "").strip()
        private_repo_id = str(effective.get("private_repo_id") or "").strip()
        if not private_repo_id:
            raise HTTPException(status_code=400, detail="私有库模式必须配置仓库 ID")
        address_repo_id, _ = _parse_codearts_private_repository_url(private_repository_url)
        if address_repo_id and address_repo_id != private_repo_id:
            raise HTTPException(status_code=400, detail=f"私有库仓库地址中的仓库 ID 与新增项目配置的仓库 ID 不一致：{address_repo_id}")
    if is_web_private:
        # The page is authoritative for Web projects.  A value submitted by an
        # old client must never rename synchronized rows before the remote page
        # has been read.  Keep the last synchronized name while editing, and use
        # project_id only as the pre-first-sync placeholder for a new project.
        merged["project_name"] = (
            _normalize_codearts_web_display_text(existing.get("project_name"))
            or project_id
        )
        renamed_rows = 0
    else:
        renamed_rows = 0
    _save_project_codearts_config(db, project_key, merged, current_user)
    _ensure_project_member_seed(
        db,
        project_key,
        current_user,
        allow_creator=not bool(existing_setting) or replacing_deleted_project,
    )
    db.commit()
    wake_repository_data_sync_coordinator()
    _log_event(
        "repository.codearts_config.set.success",
        **_current_user_log_context(current_user),
        enabled=bool(effective.get("enabled")),
        repo_count=(
            1
            if _normalize_codearts_repository_mode(effective.get("repository_mode")) == _CODEARTS_REPOSITORY_MODE_PRIVATE
            and str(effective.get("private_repo_id") or "").strip()
            else len(effective.get("repo_ids") or []) if isinstance(effective.get("repo_ids"), list) else 0
        ),
        region=effective.get("region"),
        project_id=effective.get("project_id"),
        project_name=merged.get("project_name"),
        renamed_repository_rows=renamed_rows,
    )
    return {
        "code": 0,
        "message": "保存成功",
        "data": {
            "enabled": bool(effective.get("enabled")),
            # A revived delete-pending setting is not a brand-new project.
            # This prevents the UI's first-sync failure rollback from removing
            # the original deletion outbox records.
            "created": existing_setting is None,
            "replaced_deleted_project": replacing_deleted_project,
            "project_key": project_key,
        },
    }


@router.delete("/codearts/config/{project_id}/rollback", response_model=Response)
async def rollback_new_codearts_project(
    project_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_permission("repository:add")),
):
    """Remove a just-created project when its mandatory first sync fails."""
    normalized_project_id = str(project_id or "").strip()
    if not normalized_project_id:
        raise HTTPException(status_code=400, detail="项目ID未配置完整")
    project_key = f"proj_{normalized_project_id}"
    setting = (
        db.query(RepositoryProjectSetting)
        .filter(RepositoryProjectSetting.project_key == project_key)
        .first()
    )
    if setting is None:
        return {
            "code": 0,
            "message": "无需回滚",
            "data": {"project_key": project_key, "rolled_back": False},
        }
    if not _is_super_admin(current_user):
        creator = db.query(RepositoryProjectMember.id).filter_by(
            project_key=project_key,
            user_id=current_user.id,
            inviter_user_id=current_user.id,
            role="admin",
        ).first()
        if setting.updated_by_user_id != current_user.id or creator is None:
            raise HTTPException(status_code=403, detail="只能回滚当前用户刚创建的项目")

    active_job = (
        db.query(RepositorySyncJob.id)
        .filter(
            RepositorySyncJob.project_key == project_key,
            RepositorySyncJob.status.in_([_SYNC_JOB_PENDING, _SYNC_JOB_RUNNING]),
        )
        .first()
    )
    has_server_sync_evidence = bool(
        getattr(setting, "auto_sync_last_success_at", None)
        or db.query(RepositorySyncState.id)
        .filter(RepositorySyncState.project_key == project_key)
        .first()
        or db.query(RepositorySyncChange.id)
        .filter(
            RepositorySyncChange.project_key == project_key,
            RepositorySyncChange.status.in_([_SYNC_CHANGE_SYNCED, _SYNC_CHANGE_RESOLVED_SERVER]),
        )
        .first()
    )
    if active_job or has_server_sync_evidence:
        raise HTTPException(
            status_code=409,
            detail="该项目已开始数据同步，不能按首次创建失败回滚，请使用项目删除",
        )

    repos = db.query(Repository).filter(Repository.project_key == project_key).all()
    for repo in repos:
        _detach_repository_references(db, repo, project_key=project_key)
        db.delete(repo)
    # Initial CodeArts synchronization can queue local outbox rows before the
    # request reports a failure.  They were never published (guarded above), so
    # remove them with the rolled-back project instead of leaving orphan work.
    db.query(RepositorySyncChange).filter(
        RepositorySyncChange.project_key == project_key
    ).delete(synchronize_session=False)
    db.query(RepositoryProjectMember).filter(
        RepositoryProjectMember.project_key == project_key
    ).delete(synchronize_session=False)
    db.delete(setting)
    db.commit()
    for repo in repos:
        _remove_repository_local_file_safely(
            repo,
            current_user=current_user,
            project_key=project_key,
            reason="rollback_failed_initial_sync",
        )
    _log_event(
        "repository.codearts_config.rollback_initial_sync",
        **_current_user_log_context(current_user),
        project_key=project_key,
        deleted_repo_count=len(repos),
    )
    return {
        "code": 0,
        "message": "首次同步失败，未创建项目",
        "data": {"project_key": project_key, "rolled_back": True},
    }


@router.post("/codearts/sync", response_model=Response)
async def sync_codearts_project(
    payload: dict = Body(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_any_permission("repository:sync", "repository:add")),
):
    trace_id = uuid.uuid4().hex[:12]
    ensure_schema()
    _log_event(
        "repository.codearts_sync.start",
        **_current_user_log_context(current_user),
        payload=payload,
    )
    # #region debug-point A:sync-entry
    await asyncio.to_thread(
        _report_codearts_debug_event,
        "A",
        "[DEBUG] codearts sync entry",
        {
            "trace_id": trace_id,
            "payload_project_id": str(payload.get("project_id") or "").strip() or None,
            "full_refresh": bool(payload.get("full_refresh")),
            "user_id": getattr(current_user, "id", None),
        },
    )
    # #endregion

    payload_project_id = str(payload.get("project_id") or "").strip()
    if not payload_project_id:
        raise HTTPException(status_code=400, detail="项目ID未配置完整")
    project_key = f"proj_{payload_project_id}"
    _ensure_project_member_seed(db, project_key, current_user)
    _require_project_membership(db, project_key, current_user)
    initial_sync_only = not _is_super_admin(current_user) and "repository:sync" not in current_user.get_permissions()
    if initial_sync_only:
        stored = _get_project_codearts_config_raw(db, project_key, current_user)
        if payload.get("initial_sync") is not True or stored.get(_CODEARTS_INITIAL_SYNC_CREATOR) != current_user.username:
            raise HTTPException(status_code=403, detail="缺少同步 CodeArts 权限")
    merged = _get_project_codearts_sync_config(db, payload_project_id, current_user)

    enabled = bool(merged.get("enabled"))
    domain_name = str(merged.get("domain_name") or "").strip()
    username = str(merged.get("username") or "").strip()
    password = str(merged.get("password") or "").strip()
    region = str(merged.get("region") or "").strip()
    tenant_id = str(merged.get("tenant_id") or "").strip()
    project_id = str(merged.get("project_id") or "").strip()
    base_url = str(merged.get("base_url") or "").rstrip("/")
    repo_ids = [str(x).strip() for x in (merged.get("repo_ids") or []) if str(x).strip()]
    private_repo_id = str(merged.get("private_repo_id") or "").strip()
    repository_mode = _normalize_codearts_repository_mode(merged.get("repository_mode"))
    is_web_private = _is_codearts_web_private_config(merged)
    active_repo_ids = [private_repo_id] if repository_mode == _CODEARTS_REPOSITORY_MODE_PRIVATE and private_repo_id else repo_ids
    private_repository_url = str(merged.get("private_repository_url") or "").strip()
    full_refresh = bool(payload.get("full_refresh"))

    if not enabled:
        raise HTTPException(status_code=400, detail="CodeArts 未启用")
    if not domain_name or not username or not password:
        raise HTTPException(status_code=400, detail="IAM认证信息(账号名/用户名/密码)未配置完整")
    if not project_id:
        raise HTTPException(status_code=400, detail="项目ID未配置完整")
    if repository_mode == _CODEARTS_REPOSITORY_MODE_PRIVATE and not is_web_private:
        if not private_repo_id:
            raise HTTPException(status_code=400, detail="私有库仓库 ID 未配置完整")
    if not is_web_private:
        _validate_codearts_region(region)

    try:
        if is_web_private:
            token = ""
        elif repository_mode == _CODEARTS_REPOSITORY_MODE_PRIVATE:
            token, token_tenant_id = await asyncio.to_thread(
                _get_private_iam_token_context,
                domain_name,
                username,
                password,
                region,
                project_id,
                iam_token_url=merged.get("iam_token_url"),
            )
            tenant_id = token_tenant_id or tenant_id
        else:
            token = await asyncio.to_thread(
                _get_iam_token,
                domain_name,
                username,
                password,
                region,
                iam_token_url=merged.get("iam_token_url"),
            )
    except Exception as e:
        logger.exception(
            "repository.codearts_sync.token_error | %s",
            json.dumps(
                _sanitize_log_data(
                    {
                        **_current_user_log_context(current_user),
                        "region": region,
                        "tenant_id": tenant_id,
                        "project_id": project_id,
                        "repo_ids": active_repo_ids,
                    }
                ),
                ensure_ascii=False,
                default=str,
            ),
        )
        status_code, detail = _codearts_auth_error(e, region)
        raise HTTPException(status_code=status_code, detail=detail)

    base_url = base_url.replace("{region}", region)
    private_repository_url = private_repository_url.replace("{region}", region)

    try:
        if is_web_private:
            codearts_files, web_sync_meta = await asyncio.to_thread(
                _list_codearts_web_private_files,
                merged,
            )
            snapshot_complete, snapshot_incomplete_reasons = (
                _codearts_web_snapshot_status(web_sync_meta)
            )
            if full_refresh and not snapshot_complete:
                _log_event(
                    "repository.codearts_web_sync.snapshot_rejected",
                    level="error",
                    **_current_user_log_context(current_user),
                    project_key=f"proj_{project_id}",
                    remote_file_count=len(codearts_files),
                    reasons=snapshot_incomplete_reasons,
                    summary=web_sync_meta.get("summary") or {},
                )
                raise HTTPException(
                    status_code=502,
                    detail="本次网页同步未获取到完整的制品快照，已保留原有仓库数据，请重新同步",
                )
            remote_project_meta = (
                web_sync_meta.get("remote_project")
                if isinstance(web_sync_meta.get("remote_project"), dict)
                else {}
            )
            remote_project_name = _normalize_codearts_web_display_text(
                remote_project_meta.get("name")
                or next(
                    (
                        item.get("project_name")
                        or (item.get("repo_detail") or {}).get("project_name")
                        or (item.get("repo_detail") or {}).get("name")
                        for item in codearts_files
                        if isinstance(item, dict)
                    ),
                    "",
                )
            )
            authoritative_project_name = (
                remote_project_name
                or _normalize_codearts_web_display_text(merged.get("project_name"))
                or project_id
            )
            merged["project_name"] = authoritative_project_name
            web_folder_paths: list[str] = []
            for folder in web_sync_meta.get("folders") or []:
                if not isinstance(folder, dict):
                    continue
                detail = dict(folder.get("_detail") or folder)
                listing = dict(folder.get("_list") or {})
                folder_name = _normalize_codearts_web_display_text(
                    detail.get("name") or listing.get("name") or ""
                )
                folder_path = _normalize_relative_path(
                    _normalize_codearts_web_display_text(
                        detail.get("repoFilePath")
                        or detail.get("path")
                        or listing.get("repoFilePath")
                        or listing.get("path")
                    ),
                    folder_name,
                )
                if folder_path != "/" and folder_path not in web_folder_paths:
                    web_folder_paths.append(folder_path)
            merged["web_folder_paths"] = web_folder_paths
            _save_project_codearts_config(
                db,
                f"proj_{project_id}",
                merged,
                current_user,
            )
            _log_event(
                "repository.codearts_web_sync.diagnostics",
                **_current_user_log_context(current_user),
                project_key=f"proj_{project_id}",
                request_count=len(web_sync_meta.get("request_records") or []),
                summary=web_sync_meta.get("summary") or {},
            )
            for web_file in codearts_files:
                web_file.setdefault("repo_detail", {})["web_sync"] = web_sync_meta
            project_info = {
                "project_id": project_id,
                "repo_name": "web-private",
                "name": authoritative_project_name,
                "project_name": authoritative_project_name,
                "repository_mode": "private",
                "private_source": "web",
                "web_sync": web_sync_meta,
            }
            renamed_by_remote_rows = 0
            for existing_repo in (
                db.query(Repository)
                .filter(
                    Repository.project_key == f"proj_{project_id}",
                    Repository.source_type == "codearts_sync",
                )
                .all()
            ):
                existing_repo_detail = _safe_json_loads(
                    getattr(existing_repo, "repo_detail_json", None)
                )
                if str(existing_repo_detail.get("private_source") or "").strip().lower() not in {"", "web"}:
                    continue
                existing_repo_detail["name"] = authoritative_project_name
                existing_repo_detail["project_name"] = authoritative_project_name
                existing_repo_detail["repository_mode"] = _CODEARTS_REPOSITORY_MODE_PRIVATE
                existing_repo_detail["private_source"] = _CODEARTS_PRIVATE_SOURCE_WEB
                existing_repo.repo_detail_json = json.dumps(
                    existing_repo_detail,
                    ensure_ascii=False,
                )
                db.add(existing_repo)
                renamed_by_remote_rows += 1
            _log_event(
                "repository.codearts_web_sync.project_name_applied",
                **_current_user_log_context(current_user),
                project_key=f"proj_{project_id}",
                remote_project_name=remote_project_name or None,
                applied_project_name=authoritative_project_name,
                metadata_source=remote_project_meta.get("source"),
                renamed_repository_rows=renamed_by_remote_rows,
            )
        elif repository_mode == _CODEARTS_REPOSITORY_MODE_PRIVATE:
            repo_id = private_repo_id
            repository_info = await asyncio.to_thread(_get_codearts_private_repository_info, base_url, token, repo_id)
            codearts_files = await asyncio.to_thread(
                _list_codearts_private_repository_files,
                base_url=base_url,
                private_repository_url=private_repository_url,
                token=token,
                tenant_id=tenant_id,
                project_id=project_id,
                repo_id=repo_id,
                repository_info=repository_info,
            )
            project_info = {
                "project_id": project_id,
                "repo_name": repo_id,
                "name": repository_info.get("repositoryName") or repository_info.get("displayName") or repository_info.get("name"),
                "project_name": repository_info.get("projectName") or repository_info.get("project_name"),
            }
        else:
            project_list = await asyncio.to_thread(
                _get_codearts_project_list,
                base_url,
                token,
            )
            project_info = next((p for p in project_list if str(p.get("project_id") or "").strip() == project_id), None)
            if not project_info:
                raise HTTPException(
                    status_code=404,
                    detail=f"区域 {region} 下未找到项目 ID {project_id}，请检查区域和项目 ID 是否匹配",
                )
            if repo_ids:
                repo_name = str(project_info.get("repo_name") or "").strip()
                if repo_name and repo_name not in repo_ids:
                    raise HTTPException(
                        status_code=400,
                        detail=f"仓库 ID 不匹配：项目 {project_id} 对应仓库为 {repo_name}",
                    )
            codearts_files = await asyncio.to_thread(
                _list_codearts_project_files,
                base_url,
                token,
                project_info,
            )
        configured_project_name = str(normalize_text(merged.get("project_name") or "")).strip()
        remote_project_name = str(
            normalize_text(project_info.get("project_name") or project_info.get("name") or "")
        ).strip()
        if not configured_project_name and remote_project_name:
            stored = _get_project_codearts_config_raw(db, project_key, current_user)
            stored_name = str(normalize_text(stored.get("project_name") or "")).strip()
            merged["project_name"] = stored_name or remote_project_name
            if not stored_name:
                _save_project_codearts_config(db, project_key, {**stored, "project_name": remote_project_name}, current_user)
        _log_event(
            "repository.codearts_sync.remote_snapshot",
            **_current_user_log_context(current_user),
            project_key=f"proj_{project_id}",
            full_refresh=full_refresh,
            repository_mode=repository_mode,
            remote_repo_name=str(project_info.get("repo_name") or "").strip() or None,
            remote_project_name=str(project_info.get("name") or "").strip() or None,
            remote_file_count=len(codearts_files),
            remote_files=[
                {
                    "name": str(item.get("name") or "").strip(),
                    "display_path": str(item.get("display_path") or "").strip(),
                    "download_uri": str(item.get("download_uri") or "").strip(),
                    "remote_repo_id": str(item.get("remote_repo_id") or "").strip(),
                    "version": _extract_repository_version(
                        item,
                        item.get("file_detail"),
                        item.get("repo_detail"),
                    ),
                }
                for item in codearts_files
            ],
        )
        # #region debug-point B:remote-snapshot
        await asyncio.to_thread(
            _report_codearts_debug_event,
            "B",
            "[DEBUG] codearts remote snapshot ready",
            {
                "trace_id": trace_id,
                "project_id": project_id,
                "project_key": f"proj_{project_id}",
                "remote_file_count": len(codearts_files),
                "repo_ids": active_repo_ids,
                "sample_files": [
                    {
                        "name": str(item.get("name") or "").strip() or None,
                        "display_path": str(item.get("display_path") or "").strip() or None,
                        "download_uri": str(item.get("download_uri") or "").strip() or None,
                    }
                    for item in codearts_files[:5]
                ],
            },
        )
        # #endregion
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(
            "repository.codearts_sync.list_error | %s",
            json.dumps(
                _sanitize_log_data(
                    {
                        **_current_user_log_context(current_user),
                        "tenant_id": tenant_id,
                        "project_id": project_id,
                        "repo_ids": active_repo_ids,
                    }
                ),
                ensure_ascii=False,
                default=str,
            ),
        )
        raise HTTPException(status_code=502, detail=f"读取 CodeArts 项目数据失败：{str(e)}")

    project_key = f"proj_{project_id}"
    _ensure_project_member_seed(db, project_key, current_user)
    db.commit()
    if full_refresh:
        running_tasks = _list_running_tasks_for_project(db, project_key)
        if running_tasks:
            task_lines = []
            for task in running_tasks[:3]:
                task_id = task.get("task_id")
                target_name = str(task.get("target_name") or "未命名目标")
                software_name = str(task.get("software_name") or "未命名任务")
                package_name = str(task.get("package_name") or "未命名包")
                package_path = str(task.get("package_path") or "").strip()
                package_text = f"{package_name}（{package_path}）" if package_path else package_name
                task_lines.append(f"任务#{task_id} [{target_name}] 正在执行 {software_name}，使用包：{package_text}")
            more_count = max(len(running_tasks) - len(task_lines), 0)
            suffix = f"；其余 {more_count} 个任务也在执行中" if more_count > 0 else ""
            raise HTTPException(
                status_code=409,
                detail=f"当前项目有执行中的烧录任务正在使用仓库包，请等待任务完成后再同步 CodeArts 数据：{'；'.join(task_lines)}{suffix}",
            )
    if repository_mode == _CODEARTS_REPOSITORY_MODE_RELEASE:
        # Fetch remote metadata before changing repository rows so slow requests
        # cannot hold a local write transaction. Bound concurrent CodeArts calls.
        detail_slots = asyncio.Semaphore(4)
        user_log_context = _current_user_log_context(current_user)

        async def enrich_release_file(item: dict) -> dict:
            async with detail_slots:
                detail = await asyncio.to_thread(
                    _enrich_codearts_file_detail, base_url, token, project_id, item,
                    user_log_context=user_log_context,
                )
            return {**item, "file_detail": detail}

        codearts_files = await asyncio.gather(*(enrich_release_file(item) for item in codearts_files))
    project_stats = _build_project_stats(codearts_files)

    setting = db.query(RepositoryProjectSetting).filter_by(project_key=project_key).populate_existing().first()
    current_config = _safe_json_loads(setting.codearts_config_json) if setting else {}
    if initial_sync_only and current_config.get(_CODEARTS_INITIAL_SYNC_CREATOR) != current_user.username:
        raise HTTPException(status_code=403, detail="首次同步资格已失效")
    if _CODEARTS_INITIAL_SYNC_CREATOR in current_config:
        current_config.pop(_CODEARTS_INITIAL_SYNC_CREATOR)
        setting.codearts_config_json = json.dumps(current_config, ensure_ascii=False)

    project_rows = (
        db.query(Repository)
        .filter(
            Repository.project_key == project_key,
            Repository.source_type == "codearts_sync",
        )
        .all()
    )
    existing_rows = [
        row
        for row in project_rows
        if (
            (_repository_codearts_mode(row) or _CODEARTS_REPOSITORY_MODE_RELEASE) == repository_mode
            and (
                repository_mode != _CODEARTS_REPOSITORY_MODE_PRIVATE
                or _repository_codearts_private_source(row) == (
                    _CODEARTS_PRIVATE_SOURCE_WEB if is_web_private else "api"
                )
            )
        )
    ]
    _log_event(
        "repository.codearts_sync.local_snapshot_before",
        **_current_user_log_context(current_user),
        project_key=project_key,
        full_refresh=full_refresh,
        local_file_count=len(existing_rows),
        local_files=[
            {
                "repo_db_id": getattr(row, "id", None),
                "name": str(getattr(row, "name", "") or ""),
                "version": str(getattr(row, "version", "") or "") or None,
                "display_path": str(getattr(row, "display_path", "") or ""),
                "download_uri": str(getattr(row, "download_uri", "") or ""),
                "file_url": str(getattr(row, "file_url", "") or ""),
            }
            for row in existing_rows
        ],
    )
    existing_by_key: dict[str, Repository] = {}
    for row in existing_rows:
        sync_key = _repository_codearts_sync_key(row)
        if sync_key:
            existing_by_key[sync_key] = row

    remote_sync_keys = {
        _codearts_file_sync_key(item)
        for item in codearts_files
        if _codearts_file_sync_key(item)
    }
    deleted_sync_changes: list[dict] = []
    deferred_local_file_cleanup: list[Repository] = []
    if full_refresh:
        deleted_files = []
        retained_rows = []
        for row in existing_rows:
            sync_key = _repository_codearts_sync_key(row)
            if sync_key and sync_key in remote_sync_keys:
                retained_rows.append(row)
                continue
            sync_uuid = _ensure_repository_sync_uuid(row)
            deleted_payload = _build_repository_sync_payload(row)
            deleted_payload.update(
                {
                    "deleted": True,
                    "download_uri": None,
                    "server_exists": False,
                    "server_path": None,
                    "server_target": None,
                    "remote_downloadable": False,
                }
            )
            deleted_sync_changes.append(
                {
                    "repo_db_id": getattr(row, "id", None),
                    "repo_sync_uuid": sync_uuid,
                    "payload": deleted_payload,
                }
            )
            deleted_files.append(
                {
                    "repo_db_id": getattr(row, "id", None),
                    "name": str(getattr(row, "name", "") or ""),
                    "display_path": str(getattr(row, "display_path", "") or ""),
                    "download_uri": str(getattr(row, "download_uri", "") or ""),
                    "file_url": str(getattr(row, "file_url", "") or ""),
                }
            )
            deferred_local_file_cleanup.append(row)
            _detach_repository_references(db, row, project_key=project_key)
            db.delete(row)
        db.flush()
        # #region debug-point C:full-refresh-delete
        await asyncio.to_thread(
            _report_codearts_debug_event,
            "C",
            "[DEBUG] codearts full refresh delete stage finished",
            {
                "trace_id": trace_id,
                "project_key": project_key,
                "deleted_file_count": len(deleted_files),
                "retained_row_count": len(retained_rows),
                "remote_sync_key_count": len(remote_sync_keys),
            },
        )
        # #endregion
        if deleted_files:
            _log_event(
                "repository.codearts_sync.local_deleted_for_full_refresh",
                **_current_user_log_context(current_user),
                project_key=project_key,
                deleted_file_count=len(deleted_files),
                deleted_files=deleted_files,
            )
        existing_rows = retained_rows
        existing_by_key = {}
        for row in existing_rows:
            sync_key = _repository_codearts_sync_key(row)
            if sync_key:
                existing_by_key[sync_key] = row

    synced_count = 0
    skipped_count = 0
    synced_repos: dict[str, Repository] = {}
    for item in codearts_files:
        download_uri = str(item.get("download_uri") or "").strip()
        filename = str(item.get("name") or "artifact.bin").strip() or "artifact.bin"
        remote_repo_id = str(item.get("remote_repo_id") or "").strip() or None
        repo_detail = dict(item.get("repo_detail") or {})
        file_detail = dict(item.get("file_detail") or {})
        if is_web_private:
            authoritative_project_name = (
                _normalize_codearts_web_display_text(
                    project_info.get("name")
                    or item.get("project_name")
                    or merged.get("project_name")
                    or project_id
                )
                or project_id
            )
            repo_detail["name"] = authoritative_project_name
            repo_detail["project_name"] = authoritative_project_name
            repo_detail["repository_mode"] = _CODEARTS_REPOSITORY_MODE_PRIVATE
            repo_detail["private_source"] = _CODEARTS_PRIVATE_SOURCE_WEB
        else:
            repo_detail["project_name"] = (
                merged.get("project_name")
                or item.get("project_name")
                or repo_detail.get("project_name")
                or repo_detail.get("name")
            )
        project_stat = project_stats.get(project_id)
        if project_stat:
            repo_detail["artifact_count"] = project_stat.get("artifact_count")
            repo_detail["total_size_mb"] = project_stat.get("total_size_mb")
        size = _coerce_size_bytes(file_detail.get("size"), item.get("display_size"))
        checksums = file_detail.get("checksums") or {}
        md5_value, sha256_value = _extract_checksums(file_detail, checksums, item)
        file_detail.pop("repository_reference_sha256", None)
        if filename.lower().endswith(".img") and sha256_value and re.fullmatch(r"[0-9a-fA-F]{64}", sha256_value):
            file_detail["repository_reference_sha256"] = sha256_value.lower()

        display_path = str(item.get("display_path") or "").strip() or None
        sync_key = _codearts_file_sync_key(item)
        repo = existing_by_key.get(sync_key)
        resolved_version = (
            _normalize_repository_version(file_detail.get("version"))
            or _extract_repository_version(file_detail)
            or _normalize_repository_version(item.get("version"))
            or _normalize_repository_version(getattr(repo, "version", None))
        )
        if resolved_version:
            file_detail["version"] = resolved_version
        if not repo:
            repo = Repository(
                name=filename,
                description=display_path,
                version=resolved_version,
                file_url=None,
                size=size,
                md5=md5_value,
                sha256=sha256_value,
                project_key=project_key,
                repo_id=remote_repo_id,
                tenant=tenant_id,
            )
            repo.created_by_user_id = current_user.id
            repo.source_type = "codearts_sync"
        if not str(getattr(repo, "sync_uuid", "") or "").strip():
            repo.sync_uuid = generate_codearts_repository_sync_uuid(
                project_key=project_key,
                remote_repo_id=remote_repo_id,
                display_path=display_path,
                name=filename,
                repository_mode=repository_mode,
            )
        repo.name = filename
        repo.description = display_path
        repo.version = resolved_version
        repo.size = size
        existing_detail = _safe_json_loads(getattr(repo, "file_detail_json", None))
        preserved_md5 = str(getattr(repo, "md5", "") or existing_detail.get("md5") or "").strip() or None
        preserved_sha256 = str(getattr(repo, "sha256", "") or existing_detail.get("sha256") or "").strip() or None
        repo.md5 = md5_value or preserved_md5
        repo.sha256 = sha256_value or preserved_sha256
        repo.project_key = project_key
        repo.repo_id = remote_repo_id
        repo.tenant = tenant_id
        repo.remote_repo_id = remote_repo_id
        repo.display_path = display_path
        repo.download_uri = download_uri or None
        repo.repo_detail_json = json.dumps(repo_detail, ensure_ascii=False) if repo_detail else None
        file_detail.update(
            {
                "local_exists": existing_detail.get("local_exists"),
                "local_path": existing_detail.get("local_path"),
                "server_exists": existing_detail.get("server_exists"),
                "server_path": existing_detail.get("server_path"),
                "server_target": existing_detail.get("server_target"),
                "storage_location": existing_detail.get("storage_location"),
                "storage_path": existing_detail.get("storage_path"),
                "storage_target": existing_detail.get("storage_target"),
            }
        )
        if repo.md5 and not file_detail.get("md5"):
            file_detail["md5"] = repo.md5
        if repo.sha256 and not file_detail.get("sha256"):
            file_detail["sha256"] = repo.sha256
        merged_checksums = dict(file_detail.get("checksums") or {})
        if repo.md5 and not merged_checksums.get("md5"):
            merged_checksums["md5"] = repo.md5
        if repo.sha256 and not merged_checksums.get("sha256"):
            merged_checksums["sha256"] = repo.sha256
        if merged_checksums:
            file_detail["checksums"] = merged_checksums
        _apply_repository_location_state(repo, file_detail)
        db.add(repo)
        synced_repos[sync_key] = repo
        synced_count += 1

    # CodeArts synchronization is also a repository-data change. Queue the
    # resulting snapshot (including full-refresh deletions) so the existing
    # data warehouse synchronization uses the same path as CRUD and downloads.
    db.flush()
    for deleted_change in deleted_sync_changes:
        _record_repository_sync_change(
            db,
            project_key=project_key,
            repo_db_id=deleted_change["repo_db_id"],
            repo_sync_uuid=deleted_change["repo_sync_uuid"],
            payload=deleted_change["payload"],
            change_type=_SYNC_CHANGE_DELETE_SERVER,
            current_user=current_user,
            source="codearts_sync",
        )
    for repo in synced_repos.values():
        _record_repository_sync_change_for_repo(
            db,
            repo,
            change_type=_SYNC_CHANGE_UPSERT,
            current_user=current_user,
            source="codearts_sync",
        )
    db.commit()
    wake_repository_data_sync_coordinator()
    # Physical cleanup must happen after the database transaction succeeds.
    # If the commit fails, the rows and their encrypted local files stay intact.
    for deleted_repo in deferred_local_file_cleanup:
        _remove_repository_local_file_safely(
            deleted_repo,
            current_user=current_user,
            project_key=project_key,
            reason="codearts_full_refresh",
        )
    final_project_rows = (
        db.query(Repository)
        .filter(
            Repository.project_key == project_key,
            Repository.source_type == "codearts_sync",
        )
        .all()
    )
    final_rows = [
        row
        for row in final_project_rows
        if (
            (_repository_codearts_mode(row) or _CODEARTS_REPOSITORY_MODE_RELEASE) == repository_mode
            and (
                repository_mode != _CODEARTS_REPOSITORY_MODE_PRIVATE
                or _repository_codearts_private_source(row) == (
                    _CODEARTS_PRIVATE_SOURCE_WEB if is_web_private else "api"
                )
            )
        )
    ]
    _log_event(
        "repository.codearts_sync.local_snapshot_after",
        **_current_user_log_context(current_user),
        project_key=project_key,
        final_file_count=len(final_rows),
        final_files=[
            {
                "repo_db_id": getattr(row, "id", None),
                "name": str(getattr(row, "name", "") or ""),
                "version": str(getattr(row, "version", "") or "") or None,
                "display_path": str(getattr(row, "display_path", "") or ""),
                "download_uri": str(getattr(row, "download_uri", "") or ""),
                "file_url": str(getattr(row, "file_url", "") or ""),
            }
            for row in final_rows
        ],
    )
    _log_event(
        "repository.codearts_sync.success",
        **_current_user_log_context(current_user),
        project_key=project_key,
        synced_count=synced_count,
        skipped_count=skipped_count,
        repo_count=len(active_repo_ids),
    )
    # #region debug-point D:sync-return
    await asyncio.to_thread(
        _report_codearts_debug_event,
        "D",
        "[DEBUG] codearts sync about to return success response",
        {
            "trace_id": trace_id,
            "project_key": project_key,
            "project_name": str(merged.get("project_name") or project_info.get("project_name") or project_info.get("name") or project_id),
            "synced_count": synced_count,
            "skipped_count": skipped_count,
            "repo_count": len(active_repo_ids),
            "final_row_count": len(final_rows),
        },
    )
    # #endregion
    return {
        "code": 0,
        "message": "同步成功",
        "data": {
            "project_key": project_key,
            "project_name": str(
                merged.get("project_name")
                or project_info.get("project_name")
                or project_info.get("name")
                or project_id
            ),
            "synced_count": synced_count,
            "skipped_count": skipped_count,
            "repo_count": len(active_repo_ids),
        },
    }


@router.post("/codearts/import", response_model=Response)
async def import_codearts_artifact(
    payload: dict = Body(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_permission("repository:add")),
):
    _log_event(
        "repository.codearts_import.start",
        **_current_user_log_context(current_user),
        payload=payload,
    )
    payload_project_id = str(payload.get("project_id") or "").strip()
    if not payload_project_id:
        raise HTTPException(status_code=400, detail="项目ID未配置完整")
    _require_project_membership(
        db,
        f"proj_{payload_project_id}",
        current_user,
    )
    cfg = _get_project_codearts_sync_config(db, payload_project_id, current_user)
    enabled = bool(cfg.get("enabled"))
    base_url = str(cfg.get("base_url") or "").rstrip("/")
    domain_name = str(cfg.get("domain_name") or "").strip()
    username = str(cfg.get("username") or "").strip()
    password = str(cfg.get("password") or "").strip()
    region = str(cfg.get("region") or "").strip()
    tenant_id = str(cfg.get("tenant_id") or "").strip()
    project_id_cfg = str(cfg.get("project_id") or "").strip()
    repository_mode = _normalize_codearts_repository_mode(cfg.get("repository_mode"))

    if not enabled:
        _log_event("repository.codearts_import.disabled", level="warning", **_current_user_log_context(current_user))
        raise HTTPException(status_code=400, detail="CodeArts 未启用")
    if not domain_name or not username or not password:
        _log_event("repository.codearts_import.invalid_config", level="warning", **_current_user_log_context(current_user))
        raise HTTPException(status_code=400, detail="IAM认证信息(账号名/用户名/密码)未配置完整")

    try:
        if repository_mode == _CODEARTS_REPOSITORY_MODE_PRIVATE:
            token, token_tenant_id = await asyncio.to_thread(
                _get_private_iam_token_context,
                domain_name,
                username,
                password,
                region,
                project_id_cfg,
                iam_token_url=cfg.get("iam_token_url"),
            )
            tenant_id = token_tenant_id or tenant_id
        else:
            token = await asyncio.to_thread(
                _get_iam_token,
                domain_name,
                username,
                password,
                region,
                iam_token_url=cfg.get("iam_token_url"),
            )
    except Exception as e:
        logger.exception(
            "repository.codearts_import.token_error | %s",
            json.dumps(
                _sanitize_log_data(
                    {
                        **_current_user_log_context(current_user),
                        "region": region,
                        "project_id": project_id_cfg,
                    }
                ),
                ensure_ascii=False,
                default=str,
            ),
        )
        status_code, detail = _codearts_auth_error(e, region)
        raise HTTPException(status_code=status_code, detail=detail) from e

    base_url = base_url.replace("{region}", region)
    download_auth = await asyncio.to_thread(
        _resolve_codearts_download_auth,
        cfg,
        base_url,
        token,
    )

    project_id = str(payload_project_id or project_id_cfg).strip()
    package_id = str(payload.get("package_id") or "").strip()
    version_id = str(payload.get("version_id") or "").strip()
    repo_id = str(payload.get("repo_id") or "").strip()
    name = str(payload.get("name") or "CodeArts制品").strip() or "CodeArts制品"
    version = str(payload.get("version") or "").strip() or None
    description = str(payload.get("description") or "").strip() or None
    download_uri = str(payload.get("download_uri") or "").strip()
    resolved_version = _extract_repository_version(payload, payload.get("file_detail"), payload.get("repo_detail"))

    if not project_id:
        _log_event(
            "repository.codearts_import.missing_args",
            level="warning",
            **_current_user_log_context(current_user),
            project_id=project_id,
            package_id=package_id,
            version_id=version_id,
            repo_id=repo_id,
        )
        raise HTTPException(status_code=400, detail="缺少 project_id")
    if not download_uri:
        _log_event(
            "repository.codearts_import.missing_download_uri",
            level="warning",
            **_current_user_log_context(current_user),
            project_id=project_id,
            package_id=package_id,
            version_id=version_id,
            repo_id=repo_id,
        )
        raise HTTPException(status_code=400, detail="缺少文件的下载链接(download_uri)")

    project_key = f"proj_{project_id}"
    _ensure_project_member_seed(db, project_key, current_user)
    
    _require_project_permission(db, project_key, current_user, "download_file")

    upload_dir = _get_repository_download_root()
    file_path = build_encrypted_artifact_path(upload_dir, name)

    try:
        stored_artifact = await asyncio.to_thread(
            _encrypt_remote_artifact_to_storage,
            download_uri=download_uri,
            destination_path=file_path,
            original_name=name,
            token=download_auth["token"],
            username=download_auth["username"],
            password=download_auth["password"],
            timeout_seconds=300,
        )
    except (ArtifactEncryptionError, ArtifactKeyValidationError, ArtifactPermissionDeniedError) as e:
        if os.path.exists(file_path):
            try:
                os.remove(file_path)
            except Exception:
                pass
        logger.exception(
            "repository.codearts_import.encrypt_error | %s",
            json.dumps(
                _sanitize_log_data(
                    {
                        **_current_user_log_context(current_user),
                        "project_id": project_id,
                        "package_id": package_id,
                        "version_id": version_id,
                        "repo_id": repo_id,
                        "download_uri": download_uri,
                        "error": str(e),
                    }
                ),
                ensure_ascii=False,
                default=str,
            ),
        )
        raise HTTPException(status_code=500, detail=f"加密落盘失败：{str(e)}")
    except Exception as e:
        if os.path.exists(file_path):
            try:
                os.remove(file_path)
            except Exception:
                pass
        logger.exception(
            "repository.codearts_import.download_error | %s",
            json.dumps(
                _sanitize_log_data(
                    {
                        **_current_user_log_context(current_user),
                        "project_id": project_id,
                        "package_id": package_id,
                        "version_id": version_id,
                        "repo_id": repo_id,
                        "download_uri": download_uri,
                    }
                ),
                ensure_ascii=False,
                default=str,
            ),
        )
        raise HTTPException(status_code=502, detail=f"下载失败：{str(e)}")

    md5v = stored_artifact.md5
    sha256v = stored_artifact.sha256
    size = stored_artifact.plaintext_size

    repo = Repository(
        name=name,
        description=description,
        version=resolved_version or version,
        file_url=_normalize_repository_file_url(file_path),
        size=size,
        md5=md5v,
        sha256=sha256v,
        project_key=project_key,
        repo_id=f"codearts:{project_id}:{package_id or 'na'}:{version_id or uuid.uuid4().hex}",
    )
    repo.created_by_user_id = current_user.id
    repo.source_type = "codearts_sync"
    repo.download_uri = download_uri
    if repository_mode == _CODEARTS_REPOSITORY_MODE_PRIVATE:
        repo.repo_detail_json = json.dumps(
            {
                "repository_mode": _CODEARTS_REPOSITORY_MODE_PRIVATE,
                "tenant_id": tenant_id,
                "repo_id": repo_id or str(cfg.get("private_repo_id") or "").strip() or None,
            },
            ensure_ascii=False,
        )
    _apply_repository_location_state(
        repo,
        {
            "download_url": download_uri,
            "download_url_with_id": download_uri,
            "encrypted_storage": stored_artifact.to_storage_metadata(),
        },
        local_exists=True,
        local_path=_normalize_repository_file_url(file_path),
    )
    db.add(repo)
    db.flush()
    _record_repository_sync_change_for_repo(
        db,
        repo,
        change_type=_SYNC_CHANGE_UPSERT,
        current_user=current_user,
    )
    db.commit()
    db.refresh(repo)
    wake_repository_data_sync_coordinator()
    _log_event(
        "repository.codearts_import.success",
        **_current_user_log_context(current_user),
        repo_db_id=repo.id,
        project_key=project_key,
        repo_id=repo.repo_id,
        size=size,
    )

    return {
        "code": 0,
        "message": "导入成功",
        "data": {
            "id": repo.id,
            "file_url": repo.file_url,
            "size": repo.size,
            "md5": repo.md5,
            "sha256": repo.sha256,
            "saved_path": repo.file_url,
        },
    }


@router.get("/codearts/download/progress/{progress_id}", response_model=Response)
def get_codearts_download_progress(
    progress_id: uuid.UUID,
    response: FastAPIResponse,
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_permission("repository:download")),
):
    response.headers["Cache-Control"] = "no-store"
    return {"code": 0, "message": "success", "data": get_download_progress(current_user.id, progress_id.hex)}


@router.post("/codearts/download/server", response_model=Response)
async def download_codearts_artifact_to_server(
    payload: dict = Body(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_permission("repository:download")),
):
    progress_id = str(payload.get("progress_id") or "").strip()
    if not progress_id:
        return await _download_codearts_artifact(payload, db, current_user)
    try:
        progress_key = uuid.UUID(progress_id).hex
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="下载进度 ID 格式无效") from exc
    try:
        with track_download(current_user.id, progress_key) as progress:
            return await _download_codearts_artifact(payload, db, current_user, download_progress=progress)
    except DownloadProgressAlreadyTracked as exc:
        raise HTTPException(status_code=409, detail="该下载正在进行") from exc


async def _download_codearts_artifact(
    payload: dict,
    db: Session,
    current_user: User,
    *,
    download_progress: Optional[DownloadProgress] = None,
):
    project_id = str(payload.get("project_id") or "").strip()
    download_uri = str(payload.get("download_uri") or "").strip()
    preferred_name = str(payload.get("name") or "").strip() or None
    repo_db_id = payload.get("id")
    target = str(payload.get("target") or "server").strip()
    trace_id = f"repository-download-{uuid.uuid4().hex[:12]}"

    if not project_id:
        raise HTTPException(status_code=400, detail="缺少 project_id")

    project_key = f"proj_{project_id}"
    _ensure_project_member_seed(db, project_key, current_user)
    _require_project_permission(db, project_key, current_user, "download_file")
    repo_record = (
        db.query(Repository)
        .filter(Repository.id == repo_db_id, Repository.project_key == project_key)
        .first()
        if repo_db_id
        else None
    )
    repo_file_detail = _safe_json_loads(getattr(repo_record, "file_detail_json", None)) if repo_record else {}

    preserved_local_exists = False
    preserved_local_path = None
    preserved_server_exists = False
    preserved_server_path = None
    preserved_server_target = None

    if repo_record:
        if download_progress is not None:
            download_progress.set_expected_bytes(repo_record.size)
        existing_location_state = _get_repository_location_state(repo_record, repo_file_detail)
        preserved_local_exists = bool(existing_location_state["local_exists"])
        preserved_local_path = existing_location_state["local_path"] if preserved_local_exists else None
        preserved_server_exists = bool(existing_location_state["server_exists"])
        preserved_server_path = existing_location_state["server_path"] if preserved_server_exists else None
        preserved_server_target = existing_location_state["server_target"] if preserved_server_exists else None

    codearts_cfg, token = await _build_codearts_download_context_async(
        current_user,
        db,
        project_key,
        repository_mode=_repository_codearts_mode(repo_record),
    )
    codearts_region = str(codearts_cfg.get("region") or "").strip()
    codearts_base_url = _safe_format_path(str(codearts_cfg.get("base_url") or "").rstrip("/"), region=codearts_region)
    is_web_download = _is_codearts_web_private_config(codearts_cfg)
    download_auth = (
        {"token": None, "username": None, "password": None, "mode": "web_session"}
        if is_web_download
        else await asyncio.to_thread(
            _resolve_codearts_download_auth,
            codearts_cfg,
            codearts_base_url,
            token,
        )
    )
    web_click_target: dict = {}
    if is_web_download:
        web_click_target = _codearts_web_click_target(
            repo_record,
            repo_file_detail,
            preferred_name=preferred_name,
        )
        click_identity = (
            download_uri
            or str(repo_file_detail.get("download_url_with_id") or "").strip()
            or str(repo_file_detail.get("download_url") or "").strip()
            or f"web-page-click://{web_click_target.get('artifactId') or web_click_target.get('artifactName')}"
        )
        download_candidates = [click_identity]
    else:
        download_candidates = []
        for candidate in [
            repo_file_detail.get("download_url_with_id"),
            repo_file_detail.get("download_url"),
            download_uri,
        ]:
            normalized_candidate = str(candidate or "").strip()
            if (
                normalized_candidate
                and normalized_candidate.lower() not in {"null", "none", "undefined", "-"}
                and normalized_candidate not in download_candidates
            ):
                download_candidates.append(normalized_candidate)
    if not download_candidates:
        raise HTTPException(status_code=400, detail="该制品没有可用的下载链接，请重新同步项目")
    _log_event(
        "repository.codearts_download.request",
        **_current_user_log_context(current_user),
        trace_id=trace_id,
        project_key=project_key,
        repo_db_id=repo_db_id,
        requested_target=target,
        source_mode=download_auth["mode"],
        candidate_count=len(download_candidates),
        download_candidates=download_candidates,
        web_click_target=web_click_target or None,
    )
    download_root = _get_repository_download_root()
    filename = _guess_download_filename(download_candidates[0], preferred_name)
    file_path = build_encrypted_artifact_path(download_root, filename)
    progress_options = {"download_progress": download_progress} if download_progress is not None else {}

    try:
        download_errors = []
        stored_artifact = None
        for candidate_index, candidate_uri in enumerate(download_candidates, start=1):
            if download_progress is not None:
                download_progress.update("connecting")
            try:
                if is_web_download:
                    stored_artifact, _ = await asyncio.to_thread(
                        _encrypt_codearts_web_download,
                        cfg=codearts_cfg,
                        download_uri=candidate_uri,
                        destination_path=file_path,
                        original_name=filename,
                        click_target=web_click_target,
                        trace_id=f"{trace_id}-source-{candidate_index}",
                        **progress_options,
                    )
                else:
                    stored_artifact = await asyncio.to_thread(
                        _encrypt_remote_artifact_to_storage,
                        download_uri=candidate_uri,
                        destination_path=file_path,
                        original_name=filename,
                        token=download_auth["token"],
                        username=download_auth["username"],
                        password=download_auth["password"],
                        timeout_seconds=300,
                        **progress_options,
                    )
                download_uri = candidate_uri
                break
            except Exception as candidate_error:
                download_errors.append(str(candidate_error))
                _log_event(
                    "repository.codearts_download.candidate_failed",
                    level="warning",
                    **_current_user_log_context(current_user),
                    trace_id=trace_id,
                    project_key=project_key,
                    repo_db_id=repo_db_id,
                    candidate_index=candidate_index,
                    candidate_uri=candidate_uri,
                    source_mode=download_auth["mode"],
                    error=str(candidate_error),
                )
        if stored_artifact is None:
            unique_errors = list(dict.fromkeys(download_errors))
            raise RuntimeError("；".join(unique_errors) or "CodeArts 未返回可用下载内容")
    except (ArtifactEncryptionError, ArtifactKeyValidationError, ArtifactPermissionDeniedError) as e:
        if os.path.exists(file_path):
            try:
                os.remove(file_path)
            except Exception:
                pass
        logger.exception(
            "repository.codearts_download_server.encrypt_error | %s",
            json.dumps(
                _sanitize_log_data(
                    {
                        **_current_user_log_context(current_user),
                        "project_id": project_id,
                        "download_uri": download_uri,
                        "repo_db_id": repo_db_id,
                        "target": target,
                        "auth_mode": download_auth["mode"],
                        "trace_id": trace_id,
                        "error": str(e),
                    }
                ),
                ensure_ascii=False,
                default=str,
            ),
        )
        raise HTTPException(status_code=500, detail=f"加密落盘失败：{str(e)}")
    except Exception as e:
        if os.path.exists(file_path):
            try:
                os.remove(file_path)
            except Exception:
                pass
        logger.exception(
            "repository.codearts_download_server.download_error | %s",
            json.dumps(
                _sanitize_log_data(
                    {
                        **_current_user_log_context(current_user),
                        "project_id": project_id,
                        "download_uri": download_uri,
                        "repo_db_id": repo_db_id,
                        "target": target,
                        "auth_mode": download_auth["mode"],
                        "trace_id": trace_id,
                    }
                ),
                ensure_ascii=False,
                default=str,
            ),
        )
        detail = "CodeArts 源文件下载失败" if target == "local" else "CodeArts 源文件下载失败，尚未开始服务器传输"
        raise HTTPException(status_code=502, detail=f"{detail}：{str(e)}")

    md5v = stored_artifact.md5
    sha256v = stored_artifact.sha256
    size = stored_artifact.plaintext_size
    if download_progress is not None:
        download_progress.update("saving", size, size)
    _log_event(
        "repository.codearts_download.source_ready",
        **_current_user_log_context(current_user),
        trace_id=trace_id,
        project_key=project_key,
        repo_db_id=repo_db_id,
        source_mode=download_auth["mode"],
        plaintext_size=size,
        md5=md5v,
        sha256=sha256v,
    )

    cfg = _get_repository_download_config()
    server_config = _get_repository_server_transport_config()
    server_ip = server_config["host"]
    server_port = server_config["port"]
    server_transport = server_config["transport"]
    server_api_path = str(cfg.get("server_api_path") or "/upload").strip()
    server_storage_root = _get_repository_server_storage_root()

    # A workstation without an explicitly configured transfer server must keep
    # the encrypted CodeArts artifact locally.  Previously the default SSH
    # mode tried to connect with blank host/user values and failed after the
    # download had already completed.
    if target == "server" and (
        server_transport == "local"
        or not server_ip
        or (server_transport == "ssh" and not server_config["username"])
    ):
        _log_event(
            "repository.codearts_download.server_fallback_local",
            level="warning",
            **_current_user_log_context(current_user),
            trace_id=trace_id,
            project_key=project_key,
            configured_transport=server_transport,
            server_host_configured=bool(server_ip),
            server_username_configured=bool(server_config["username"]),
        )
        target = "local"

    target_server = f"{server_ip}:{server_port}" if (target == "server" and server_ip and server_port) else ("local" if target == "server" else "")
    server_saved_path = None

    if target == "server" and server_transport == "ssh":
        if download_progress is not None:
            download_progress.update("transferring")
        _log_event(
            "repository.codearts_download.transfer.begin",
            **_current_user_log_context(current_user),
            trace_id=trace_id,
            project_key=project_key,
            transport="ssh",
            target_server=target_server,
            plaintext_size=size,
        )
        try:
            server_saved_path, target_server = await asyncio.to_thread(
                _transfer_repository_artifact_via_ssh,
                file_path,
                filename,
                server_config,
            )
        except Exception as e:
            logger.exception(
                "repository.codearts_download_server.ssh_transfer_error | %s",
                json.dumps(_sanitize_log_data({"trace_id": trace_id, "project_key": project_key, "target_server": target_server, "error": str(e)}), ensure_ascii=False),
            )
            raise HTTPException(status_code=502, detail=f"通过 SSH 传输到目标服务器失败：{str(e)}")
    elif target == "server" and server_ip and server_port:
        if download_progress is not None:
            download_progress.update("transferring")
        import urllib.request
        encrypted_filename = filename if filename.lower().endswith(".pcenc") else f"{filename}.pcenc"
        server_saved_path = _build_repository_server_saved_path(
            encrypted_filename,
            server_config.get("server_os"),
            server_storage_root,
        )
        target_url = f"http://{server_ip}:{server_port}{server_api_path}"
        _log_event(
            "repository.codearts_download.transfer.begin",
            **_current_user_log_context(current_user),
            trace_id=trace_id,
            project_key=project_key,
            transport="http",
            target_url=target_url,
            plaintext_size=size,
        )
        try:
            def transfer_via_http() -> None:
                boundary = f"----PCIDSBoundary{uuid.uuid4().hex}"
                body_prefix = (
                    f"--{boundary}\r\n"
                    f'Content-Disposition: form-data; name="file"; filename="{encrypted_filename}"\r\n'
                    "Content-Type: application/octet-stream\r\n\r\n"
                ).encode("utf-8")
                body_suffix = f"\r\n--{boundary}--\r\n".encode("utf-8")
                with open(file_path, "rb") as encrypted_file:
                    transfer_payload = body_prefix + encrypted_file.read() + body_suffix
                req = urllib.request.Request(
                    target_url,
                    data=transfer_payload,
                    method="POST",
                    headers={
                        "Content-Type": f"multipart/form-data; boundary={boundary}",
                        "Content-Length": str(len(transfer_payload)),
                    },
                )
                with urllib.request.urlopen(req, timeout=300) as resp:
                    if getattr(resp, "status", 200) >= 400:
                        raise RuntimeError(f"HTTP {resp.status}")

            await asyncio.to_thread(transfer_via_http)
        except Exception as e:
            logger.exception(
                "repository.codearts_download_server.internal_transfer_error | %s",
                json.dumps(_sanitize_log_data({"trace_id": trace_id, "project_key": project_key, "target_url": target_url, "error": str(e)}), ensure_ascii=False),
            )
            raise HTTPException(status_code=502, detail=f"内网传输到目标服务器失败：{str(e)}")

    if download_progress is not None and server_saved_path:
        download_progress.update("finalizing")
    local_saved_path = _normalize_repository_file_url(file_path)
    saved_path_url = server_saved_path or local_saved_path

    if repo_db_id:
        if repo_record:
            file_detail = _safe_json_loads(getattr(repo_record, "file_detail_json", None))
            repo_record.md5 = md5v
            repo_record.sha256 = sha256v
            repo_record.size = size
            file_detail["encrypted_storage"] = stored_artifact.to_storage_metadata()
            if target == "server":
                _apply_repository_location_state(
                    repo_record,
                    file_detail,
                    local_exists=preserved_local_exists,
                    local_path=preserved_local_path,
                    server_exists=True,
                    server_path=server_saved_path or local_saved_path,
                    server_target=target_server,
                )
                if server_saved_path and local_saved_path != preserved_local_path:
                    _remove_repository_file_by_path(local_saved_path)
            else:
                _apply_repository_location_state(
                    repo_record,
                    file_detail,
                    server_exists=preserved_server_exists,
                    server_path=preserved_server_path,
                    server_target=preserved_server_target,
                    local_exists=True,
                    local_path=local_saved_path,
                )
            db.add(repo_record)
            db.flush()
            if getattr(repo_record, "project_key", None):
                _record_repository_sync_change_for_repo(
                    db,
                    repo_record,
                    change_type=_SYNC_CHANGE_UPSERT,
                    current_user=current_user,
                )
            db.commit()
            db.refresh(repo_record)
            wake_repository_data_sync_coordinator()
            file_detail = _safe_json_loads(getattr(repo_record, "file_detail_json", None))

    _log_event(
        "repository.codearts_download_server.success",
        **_current_user_log_context(current_user),
        trace_id=trace_id,
        project_key=project_key,
        repo_db_id=repo_db_id,
        final_target=target,
        source_mode=download_auth["mode"],
        plaintext_size=size,
        md5=md5v,
        sha256=sha256v,
        file_path=saved_path_url,
        target_server=target_server,
    )
    location_state = _get_repository_location_state(repo_record, file_detail) if repo_record else {
        "local_exists": target != "server",
        "local_path": local_saved_path if target != "server" else None,
        "server_exists": target == "server",
        "server_path": server_saved_path,
        "server_target": target_server or None,
        "storage_location": "server" if target == "server" else "local",
        "storage_path": server_saved_path if target == "server" else local_saved_path,
        "storage_target": target_server if target == "server" else "local",
        "available_locations": [target],
        "remote_downloadable": True,
    }
    return {
        "code": 0,
        "message": "下载并传输到服务器成功" if (target == "server" and server_ip and server_port) else "下载成功",
        "data": {
            "saved_path": saved_path_url,
            "local_path": location_state.get("local_path"),
            "server_path": location_state.get("server_path"),
            "server_target": location_state.get("server_target"),
            "location_state": location_state,
            "filename": filename,
            "target_server": target_server,
            "size": size,
        },
    }


@router.get("/codearts/download/local")
async def download_codearts_artifact_to_local(
    project_id: str = Query(...),
    download_uri: str = Query(...),
    name: Optional[str] = Query(None),
    id: Optional[int] = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_permission("repository:download")),
):
    project_id = str(project_id or "").strip()
    download_uri = str(download_uri or "").strip()
    if not project_id:
        raise HTTPException(status_code=400, detail="缺少 project_id")
    if not download_uri:
        raise HTTPException(status_code=400, detail="缺少文件的下载链接(download_uri)")

    project_key = f"proj_{project_id}"
    _require_project_permission(db, project_key, current_user, "download_file")

    repo_record = (
        db.query(Repository)
        .filter(Repository.id == id, Repository.project_key == project_key)
        .first()
        if id
        else None
    )
    codearts_cfg, token = await _build_codearts_download_context_async(
        current_user,
        db,
        project_key,
        repository_mode=_repository_codearts_mode(repo_record),
    )
    codearts_region = str(codearts_cfg.get("region") or "").strip()
    codearts_base_url = _safe_format_path(str(codearts_cfg.get("base_url") or "").rstrip("/"), region=codearts_region)
    is_web_download = _is_codearts_web_private_config(codearts_cfg)
    download_auth = (
        {"token": None, "username": None, "password": None, "mode": "web_session"}
        if is_web_download
        else await asyncio.to_thread(
            _resolve_codearts_download_auth,
            codearts_cfg,
            codearts_base_url,
            token,
        )
    )
    repo_file_detail = _safe_json_loads(getattr(repo_record, "file_detail_json", None)) if repo_record else {}
    web_click_target: dict = {}
    if is_web_download:
        web_click_target = _codearts_web_click_target(
            repo_record,
            repo_file_detail,
            preferred_name=name,
        )
        click_identity = (
            download_uri
            or str(repo_file_detail.get("download_url_with_id") or "").strip()
            or str(repo_file_detail.get("download_url") or "").strip()
            or f"web-page-click://{web_click_target.get('artifactId') or web_click_target.get('artifactName')}"
        )
        download_candidates = [click_identity]
    else:
        download_candidates = []
        for candidate in [
            repo_file_detail.get("download_url_with_id"),
            repo_file_detail.get("download_url"),
            download_uri,
        ]:
            candidate_text = str(candidate or "").strip()
            if (
                candidate_text
                and candidate_text.lower() not in {"null", "none", "undefined", "-"}
                and candidate_text not in download_candidates
            ):
                download_candidates.append(candidate_text)
    if not download_candidates:
        raise HTTPException(status_code=400, detail="该制品没有可用的下载链接，请重新同步项目")

    filename = _guess_download_filename(download_candidates[0], name)
    trace_id = f"repository-local-download-{uuid.uuid4().hex[:12]}"
    _log_event(
        "repository.codearts_download_local.begin",
        **_current_user_log_context(current_user),
        trace_id=trace_id,
        project_key=project_key,
        repo_db_id=id,
        filename=filename,
        source_mode=download_auth["mode"],
        candidate_count=len(download_candidates),
        download_candidates=download_candidates,
        web_click_target=web_click_target or None,
    )

    if is_web_download:
        temporary = tempfile.NamedTemporaryFile(
            prefix="pcids-web-local-",
            suffix=Path(filename).suffix or ".bin",
            delete=False,
        )
        temporary_path = temporary.name
        temporary.close()
        selected_uri = None
        diagnostics: list[dict] = []
        try:
            errors: list[str] = []
            for candidate_index, candidate_uri in enumerate(download_candidates, start=1):
                try:
                    diagnostics = await asyncio.to_thread(
                        _run_codearts_web_download_to_path,
                        cfg=codearts_cfg,
                        download_uri=candidate_uri,
                        output_path=temporary_path,
                        click_target=web_click_target,
                        trace_id=f"{trace_id}-source-{candidate_index}",
                    )
                    selected_uri = candidate_uri
                    break
                except Exception as candidate_error:
                    errors.append(str(candidate_error))
                    _log_event(
                        "repository.codearts_download_local.candidate_failed",
                        level="warning",
                        **_current_user_log_context(current_user),
                        trace_id=trace_id,
                        project_key=project_key,
                        candidate_index=candidate_index,
                        candidate_uri=candidate_uri,
                        error=str(candidate_error),
                    )
            if not selected_uri:
                raise RuntimeError("；".join(dict.fromkeys(errors)) or "页面会话下载失败")
        except Exception as exc:
            _remove_temporary_download(temporary_path)
            raise HTTPException(status_code=502, detail=f"下载到本地失败：{str(exc)}") from exc

        media_type = "application/octet-stream"
        if diagnostics:
            response_headers = ((diagnostics[-1].get("response") or {}).get("headers") or {})
            media_type = str(response_headers.get("content-type") or media_type).split(";", 1)[0]
        _log_event(
            "repository.codearts_download_local.ready",
            **_current_user_log_context(current_user),
            trace_id=trace_id,
            project_key=project_key,
            repo_db_id=id,
            filename=filename,
            selected_uri=selected_uri,
            plaintext_size=Path(temporary_path).stat().st_size,
            media_type=media_type,
        )
        return FileResponse(
            temporary_path,
            media_type=media_type,
            filename=filename,
            background=BackgroundTask(_remove_temporary_download, temporary_path),
        )

    upstream = None
    selected_uri = None
    errors: list[str] = []
    for candidate_uri in download_candidates:
        try:
            upstream = await asyncio.to_thread(
                _open_remote_download_stream,
                candidate_uri,
                token=download_auth["token"],
                username=download_auth["username"],
                password=download_auth["password"],
            )
            selected_uri = candidate_uri
            break
        except Exception as exc:
            errors.append(str(exc))
    if upstream is None:
        raise HTTPException(
            status_code=502,
            detail=f"下载到本地失败：{'；'.join(dict.fromkeys(errors)) or '没有可用下载地址'}",
        )

    def iter_stream():
        try:
            while True:
                chunk = upstream.read(1024 * 1024)
                if not chunk:
                    break
                yield chunk
        finally:
            upstream.close()

    import urllib.parse

    media_type = upstream.headers.get("Content-Type") or "application/octet-stream"
    content_disposition = f"attachment; filename*=UTF-8''{urllib.parse.quote(filename)}"
    _log_event(
        "repository.codearts_download_local.proxy",
        **_current_user_log_context(current_user),
        trace_id=trace_id,
        project_key=project_key,
        filename=filename,
        selected_uri=selected_uri,
    )
    return StreamingResponse(
        iter_stream(),
        media_type=media_type,
        headers={"Content-Disposition": content_disposition},
    )


@router.get("/tree", response_model=dict)
async def get_repository_tree(
    mode: Optional[str] = "online",
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_permission("repository:view")),
):
    ensure_schema()
    """
    对接 CodeArts API 或 本地制品包
    - mode: online (云端) 或 offline (局域网本地)
    """
    query = _apply_repository_scope(db.query(Repository), db, current_user)
    repos = _filter_repositories_for_active_codearts_mode(query.all(), db, current_user)
    project_configs = _get_visible_codearts_project_configs(db, current_user)
    _log_event(
        "repository.tree.get.start",
        **_current_user_log_context(current_user),
        mode=mode,
        local_repo_count=len(repos),
    )
    
    if mode == "offline":
        tree_data = _build_local_tree(repos, mode="offline")
        _log_event(
            "repository.tree.get.offline_success",
            **_current_user_log_context(current_user),
            root_count=len(tree_data),
            artifact_count=len(
                [
                    r
                    for r in repos
                    if str(getattr(r, "source_type", "") or "") == "codearts_sync" or getattr(r, "file_url", None)
                ]
            ),
        )
    else:
        tree_data = _build_local_tree(repos, mode="online", project_configs=project_configs)
    _log_event(
        "repository.tree.get.success",
        **_current_user_log_context(current_user),
        mode=mode,
        root_count=len(tree_data),
    )
    return {
        "code": 0,
        "message": "success",
        "data": tree_data
    }


@router.delete("/projects/{project_key}", response_model=Response)
async def delete_project(
    project_key: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_permission("repository:delete")),
):
    _log_event("repository.project.delete.start", **_current_user_log_context(current_user), project_key=project_key)
    _ensure_project_member_seed(db, project_key, current_user)
    _require_project_permission(db, project_key, current_user, "delete_project")

    repos = db.query(Repository).filter(Repository.project_key == project_key).all()
    deleted_repo_count = len(repos)
    queued_delete_count = 0
    repository_sync_uuids: set[str] = set()
    for r in repos:
        sync_uuid = _ensure_repository_sync_uuid(r)
        repository_sync_uuids.add(sync_uuid)
        if _record_repository_sync_change_for_repo(
            db,
            r,
            change_type=_SYNC_CHANGE_DELETE_SERVER,
            current_user=current_user,
            source="delete_project",
        ):
            queued_delete_count += 1
        _detach_repository_references(db, r, project_key=project_key)
        db.delete(r)

    # A previous server snapshot may contain rows that are no longer present in
    # the local repositories table.  Preserve their tombstones as part of the
    # project deletion too, otherwise they could return on the next pull.
    stale_states = (
        db.query(RepositorySyncState)
        .filter(
            RepositorySyncState.project_key == project_key,
            RepositorySyncState.deleted.is_(False),
        )
        .all()
    )
    for state_row in stale_states:
        sync_uuid = str(getattr(state_row, "sync_uuid", "") or "").strip()
        if not sync_uuid or sync_uuid in repository_sync_uuids:
            continue
        if _record_repository_sync_change(
            db,
            project_key=project_key,
            repo_db_id=None,
            repo_sync_uuid=sync_uuid,
            payload=_sync_state_payload(state_row),
            change_type=_SYNC_CHANGE_DELETE_SERVER,
            current_user=current_user,
            source="delete_project",
        ):
            queued_delete_count += 1

    db.query(RepositoryProjectMember).filter(RepositoryProjectMember.project_key == project_key).delete(synchronize_session=False)
    setting = (
        db.query(RepositoryProjectSetting)
        .filter(RepositoryProjectSetting.project_key == project_key)
        .first()
    )
    if queued_delete_count:
        setting = setting or RepositoryProjectSetting(project_key=project_key)
        raw_config = _safe_json_loads(getattr(setting, "codearts_config_json", None))
        raw_config[_SYNC_PROJECT_DELETE_PENDING_FIELD] = True
        setting.codearts_config_json = json.dumps(raw_config, ensure_ascii=False)
        setting.updated_by_user_id = getattr(current_user, "id", None)
        db.add(setting)
    elif setting:
        db.delete(setting)
    db.commit()
    if queued_delete_count:
        wake_repository_data_sync_coordinator()

    # External files are removed only after the repository rows and durable
    # tombstones commit together.  A database failure therefore cannot leave a
    # live row pointing at a file that was already erased.
    for repo in repos:
        _remove_repository_local_file_safely(
            repo,
            current_user=current_user,
            project_key=project_key,
            reason="delete_project",
        )
    _log_event(
        "repository.project.delete.success",
        **_current_user_log_context(current_user),
        project_key=project_key,
        deleted_repo_count=deleted_repo_count,
        queued_delete_count=queued_delete_count,
    )
    return {"code": 0, "message": "删除成功", "data": {"project_key": project_key}}


@router.get("/projects/{project_key}/members", response_model=Response)
async def list_project_members(
    project_key: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_permission("repository:view")),
):
    from backend.models.user import User as UserModel
    from sqlalchemy.orm import aliased

    data_scope = getattr(getattr(current_user, "role", None), "data_scope", None) or "all"
    if data_scope != "all":
        _require_project_membership(db, project_key, current_user)

    inviter = aliased(UserModel)

    rows = (
        db.query(RepositoryProjectMember, UserModel, inviter)
        .join(UserModel, RepositoryProjectMember.user_id == UserModel.id)
        .outerjoin(inviter, RepositoryProjectMember.inviter_user_id == inviter.id)
        .filter(RepositoryProjectMember.project_key == project_key)
        .order_by(RepositoryProjectMember.created_at.desc())
        .all()
    )
    data = []
    for m, u, inv in rows:
        data.append(
            {
                "id": m.id,
                "user_id": m.user_id,
                "username": u.username,
                "display_name": u.display_name,
                "avatar_url": u.avatar_url,
                "role": m.role,
                "joined_at": (m.joined_at or m.created_at).isoformat() if (m.joined_at or m.created_at) else None,
                "inviter_user_id": m.inviter_user_id,
                "inviter_username": getattr(inv, "username", None) if inv else None,
                "inviter_display_name": getattr(inv, "display_name", None) if inv else None,
                "inviter_avatar_url": getattr(inv, "avatar_url", None) if inv else None,
            }
        )
    _log_event(
        "repository.project_members.list",
        **_current_user_log_context(current_user),
        project_key=project_key,
        member_count=len(data),
    )
    return {"code": 0, "message": "success", "data": data}


@router.get("/projects/{project_key}/invite-candidates", response_model=Response)
async def list_project_invite_candidates(
    project_key: str,
    keyword: Optional[str] = Query(None, max_length=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_permission("repository:perm_change")),
):
    _require_project_permission(db, project_key, current_user, "invite_user")
    existing_members = db.query(RepositoryProjectMember.user_id).filter_by(project_key=project_key)
    query = db.query(User).filter(User.status == 1, User.id.not_in(existing_members))
    term = str(keyword or "").strip()
    if term:
        query = query.filter(or_(User.username.contains(term, autoescape=True), User.display_name.contains(term, autoescape=True)))
    users = query.order_by(User.username.asc()).limit(50).all()
    return {"code": 0, "message": "success", "data": [
        {"id": user.id, "username": user.username, "display_name": user.display_name, "avatar_url": user.avatar_url}
        for user in users
    ]}


@router.post("/projects/{project_key}/members", response_model=Response)
async def invite_project_member(
    project_key: str,
    payload: dict = Body(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_permission("repository:perm_change")),
):
    from backend.models.user import User as UserModel
    _ensure_project_member_seed(db, project_key, current_user)
    _require_project_permission(db, project_key, current_user, "invite_user")

    username = str(payload.get("username") or "").strip()
    role = str(payload.get("role") or "member").strip() or "member"
    if role not in ["admin", "member"]:
        role = "member"
    can_assign_admin = _is_super_admin(current_user) or _get_current_user_project_role(db, project_key, current_user) == "admin"
    if role == "admin" and not can_assign_admin:
        raise HTTPException(status_code=403, detail="仅项目管理员可以分配管理员组")
    if not username:
        raise HTTPException(status_code=400, detail="请输入用户名")

    user = db.query(UserModel).filter(UserModel.username == username).first()
    if not user:
        raise HTTPException(status_code=404, detail="用户不存在")

    existing = (
        db.query(RepositoryProjectMember)
        .filter(RepositoryProjectMember.project_key == project_key, RepositoryProjectMember.user_id == user.id)
        .first()
    )
    if existing:
        if existing.role == "admin" and not can_assign_admin:
            raise HTTPException(status_code=403, detail="仅项目管理员可以更改管理员组成员")
        existing.role = role
        db.commit()
        _log_event(
            "repository.project_members.upsert_role",
            **_current_user_log_context(current_user),
            project_key=project_key,
            target_user_id=user.id,
            target_username=user.username,
            role=role,
        )
        return {"code": 0, "message": "已更新成员角色", "data": {"id": existing.id}}

    m = RepositoryProjectMember(
        project_key=project_key,
        user_id=user.id,
        role=role,
        inviter_user_id=current_user.id,
        joined_at=datetime.utcnow(),
    )
    db.add(m)
    db.commit()
    db.refresh(m)
    _log_event(
        "repository.project_members.invite",
        **_current_user_log_context(current_user),
        project_key=project_key,
        target_user_id=user.id,
        target_username=user.username,
        role=role,
    )
    return {"code": 0, "message": "邀请成功", "data": {"id": m.id}}


@router.put("/projects/{project_key}/members/{user_id}", response_model=Response)
async def update_project_member_role(
    project_key: str,
    user_id: int,
    payload: dict = Body(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_permission("repository:perm_change")),
):
    _ensure_project_member_seed(db, project_key, current_user)
    if not _is_super_admin(current_user) and _get_current_user_project_role(db, project_key, current_user) != "admin":
        raise HTTPException(status_code=403, detail="无项目权限")
    role = str(payload.get("role") or "member").strip() or "member"
    if role not in ["admin", "member"]:
        role = "member"
    m = (
        db.query(RepositoryProjectMember)
        .filter(RepositoryProjectMember.project_key == project_key, RepositoryProjectMember.user_id == user_id)
        .first()
    )
    if not m:
        raise HTTPException(status_code=404, detail="成员不存在")
    m.role = role
    db.commit()
    _log_event(
        "repository.project_members.update_role",
        **_current_user_log_context(current_user),
        project_key=project_key,
        target_user_id=user_id,
        role=role,
    )
    return {"code": 0, "message": "更新成功"}


@router.delete("/projects/{project_key}/members/{user_id}", response_model=Response)
async def delete_project_member(
    project_key: str,
    user_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_permission("repository:perm_change")),
):
    _ensure_project_member_seed(db, project_key, current_user)
    _require_project_permission(db, project_key, current_user, "delete_user")
    m = (
        db.query(RepositoryProjectMember)
        .filter(RepositoryProjectMember.project_key == project_key, RepositoryProjectMember.user_id == user_id)
        .first()
    )
    if not m:
        raise HTTPException(status_code=404, detail="成员不存在")
    if m.role == "admin" and not _is_super_admin(current_user) and _get_current_user_project_role(db, project_key, current_user) != "admin":
        raise HTTPException(status_code=403, detail="仅项目管理员可以移除管理员组成员")
    db.delete(m)
    db.commit()
    _log_event(
        "repository.project_members.delete",
        **_current_user_log_context(current_user),
        project_key=project_key,
        target_user_id=user_id,
    )
    return {"code": 0, "message": "删除成功"}


@router.get("/projects/{project_key}/permissions", response_model=Response)
async def get_project_permissions(
    project_key: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_permission("repository:view")),
):
    data_scope = getattr(getattr(current_user, "role", None), "data_scope", None) or "all"
    if data_scope != "all":
        _require_project_membership(db, project_key, current_user)
    cfg = _get_project_permissions_by_group(db, project_key)
    current_role = "admin" if _is_super_admin(current_user) else _get_current_user_project_role(db, project_key, current_user)
    effective_permissions = (
        _default_permission_config_for_group("admin")
        if _is_super_admin(current_user)
        else dict(cfg.get("admin" if current_role == "admin" else "member") or {}) if current_role else {}
    )
    _log_event(
        "repository.project_permissions.get",
        **_current_user_log_context(current_user),
        project_key=project_key,
        groups=list(cfg.keys()),
    )
    return {
        "code": 0,
        "message": "success",
        "data": {
            **cfg,
            "_current_role": current_role,
            "_effective_permissions": effective_permissions,
            "_can_manage_permissions": _is_super_admin(current_user) or current_role == "admin",
        },
    }


@router.put("/projects/{project_key}/permissions", response_model=Response)
async def set_project_permissions(
    project_key: str,
    payload: dict = Body(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_permission("repository:perm_change")),
):
    _ensure_project_member_seed(db, project_key, current_user)
    if not _is_super_admin(current_user) and _get_current_user_project_role(db, project_key, current_user) != "admin":
        raise HTTPException(status_code=403, detail="无项目权限")
    row = db.query(RepositoryProjectSetting).filter(RepositoryProjectSetting.project_key == project_key).first()
    if not row:
        row = RepositoryProjectSetting(project_key=project_key)
        db.add(row)
        db.commit()
        db.refresh(row)

    current = _get_project_permissions_by_group(db, project_key)
    group = str(payload.get("group") or "").strip()
    if group not in ["admin", "member"]:
        group = ""
    if group:
        next_cfg = dict(current)
        gcfg = dict(next_cfg.get(group) or _default_permission_config_for_group(group))
        for k in gcfg.keys():
            if k in payload:
                gcfg[k] = bool(payload.get(k))
        next_cfg[group] = gcfg
    else:
        next_cfg = _normalize_permission_config_by_group(payload)

    row.permission_config_json = json.dumps(next_cfg, ensure_ascii=False)
    row.updated_by_user_id = current_user.id
    db.commit()
    _log_event(
        "repository.project_permissions.set",
        **_current_user_log_context(current_user),
        project_key=project_key,
        group=group or "all",
    )
    current_role = "admin" if _is_super_admin(current_user) else _get_current_user_project_role(db, project_key, current_user)
    effective_permissions = (
        _default_permission_config_for_group("admin")
        if _is_super_admin(current_user)
        else dict(next_cfg.get(current_role) or {})
    )
    return {
        "code": 0,
        "message": "保存成功",
        "data": {
            **next_cfg,
            "_current_role": current_role,
            "_effective_permissions": effective_permissions,
            "_can_manage_permissions": _is_super_admin(current_user) or current_role == "admin",
        },
    }


@router.get("", response_model=dict)
def list_repositories(
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=1000),
    keyword: Optional[str] = None,
    project_key: Optional[str] = None,
    artifact_location: Optional[Literal["local", "server", "codearts"]] = None,
    focus_id: Optional[int] = None,
    catalog: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_catalog_permission("repository:view")),
):
    ensure_schema()
    if catalog:
        if not project_key:
            raise HTTPException(status_code=400, detail="请选择烧录项目")
        _require_project_permission(db, project_key, current_user, "mark_flash_file")
    query = _apply_repository_scope(db.query(Repository), db, current_user)
    if project_key:
        query = query.filter(Repository.project_key == project_key)

    search = str(keyword or "").strip()
    if search:
        query = query.filter(or_(*(
            field.contains(search, autoescape=True)
            for field in (
                Repository.name, Repository.version, Repository.repo_id, Repository.tenant,
                Repository.project_key, Repository.display_path, Repository.file_url, Repository.download_uri,
            )
        )))

    # Keep the same CodeArts mode rules as the tree, including older rows without mode metadata.
    detail = case((func.json_valid(Repository.repo_detail_json) == 1, Repository.repo_detail_json))
    row_mode = func.lower(func.trim(func.coalesce(func.json_extract(detail, "$.repository_mode"), "")))
    row_source = func.lower(func.trim(func.coalesce(func.json_extract(detail, "$.private_source"), "")))
    visible_modes = []
    sync_project_keys = (
        query.filter(Repository.source_type == "codearts_sync")
        .with_entities(Repository.project_key).distinct()
    )
    for (key,) in sync_project_keys:
        config = _get_project_codearts_config(db, key, current_user) if key else {}
        mode = _normalize_codearts_repository_mode(config.get("repository_mode"))
        visible = [Repository.project_key == key, row_mode == mode]
        if mode == _CODEARTS_REPOSITORY_MODE_PRIVATE:
            is_web = row_source == _CODEARTS_PRIVATE_SOURCE_WEB
            visible.append(is_web if _is_codearts_web_private_config(config) else ~is_web)
        visible_modes.append(and_(*visible))
    query = query.filter(or_(
        Repository.source_type.is_(None),
        Repository.source_type != "codearts_sync",
        row_mode.not_in((_CODEARTS_REPOSITORY_MODE_RELEASE, _CODEARTS_REPOSITORY_MODE_PRIVATE)),
        *visible_modes,
    ))
    sort_columns = (Repository.created_at.desc(), Repository.id.desc())
    ordered = query.order_by(*sort_columns)
    start = (page - 1) * page_size
    allowed_roots = _repository_allowed_roots()
    if artifact_location:
        # Local-copy availability is checked against the filesystem and can change independently of SQLite.
        total = 0
        data = []
        page_rows = []
        focused_rows = None
        for repo in ordered.yield_per(100):
            state = _get_repository_location_state(repo, _safe_json_loads(repo.file_detail_json), allowed_roots=allowed_roots)
            locations = state["available_locations"] or ["codearts"]
            if artifact_location in locations:
                if focus_id is not None:
                    if total % page_size == 0:
                        page_rows = []
                    page_rows.append(repo)
                    if repo.id == focus_id:
                        page = total // page_size + 1
                        focused_rows = page_rows
                if start <= total < start + page_size:
                    data.append(repo)
                total += 1
        if focused_rows is not None:
            data = focused_rows
    else:
        total = query.count()
        if focus_id is not None:
            # Rank within the same scoped, sorted results used for normal pagination.
            ranked = query.with_entities(
                Repository.id,
                func.row_number().over(order_by=sort_columns).label("position"),
            ).subquery()
            position = db.query(ranked.c.position).filter(ranked.c.id == focus_id).scalar()
            if position is not None:
                page = (position - 1) // page_size + 1
                start = (page - 1) * page_size
        data = ordered.offset(start).limit(page_size).all()

    return {
        "code": 0,
        "message": "success",
        "data": [repository_to_dict(r, allowed_roots=allowed_roots, db=db) for r in data],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


@router.get("/security/readiness", response_model=dict)
async def get_repository_security_readiness(
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_permission("repository:view")),
):
    _log_event("repository.security_readiness.get", **_current_user_log_context(current_user))
    return {
        "code": 0,
        "message": "success",
        "data": build_windows_deployment_readiness(),
    }


@router.get("/{repo_id_db}", response_model=dict)
async def get_repository(
    repo_id_db: int,
    catalog: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_catalog_permission("repository:view")),
):
    ensure_schema()
    repo = _apply_repository_scope(db.query(Repository), db, current_user).filter(Repository.id == repo_id_db).first()
    if not repo:
        raise HTTPException(status_code=404, detail="项目不存在")
    if catalog and repo.project_key:
        _require_project_permission(db, repo.project_key, current_user, "mark_flash_file")
    _log_event("repository.get", **_current_user_log_context(current_user), repo_db_id=repo_id_db)
    return repository_to_dict(repo, db=db)


def _get_authorized_local_artifact(db: Session, current_user: User, repo_id_db: int) -> tuple[Repository, str]:
    repo = _get_scoped_repository_or_404(db, current_user, repo_id_db)
    file_detail = _safe_json_loads(getattr(repo, "file_detail_json", None))
    location_state = _get_repository_location_state(repo, file_detail)
    if not location_state["local_exists"] or not location_state["local_path"]:
        raise HTTPException(status_code=404, detail="文件不存在")

    project_key = getattr(repo, "project_key", None)
    if project_key:
        _require_project_permission(db, project_key, current_user, "download_file")

    file_path = _resolve_repository_file_path(location_state["local_path"])
    if not file_path:
        raise HTTPException(status_code=404, detail="文件不存在")

    allowed_roots = _repository_allowed_roots()
    if not any(_is_path_within_root(file_path, root) for root in allowed_roots):
        raise HTTPException(status_code=400, detail="不支持下载该文件")

    if not os.path.exists(file_path) or not os.path.isfile(file_path):
        raise HTTPException(status_code=404, detail="文件不存在")
    return repo, file_path


def _registered_artifact_digests(repo: Repository) -> dict[str, str]:
    detail = _safe_json_loads(repo.file_detail_json)
    checksums = detail.get("checksums")
    if not isinstance(checksums, dict):
        checksums = {}
    registered = {}
    for algorithm, width in (("sha256", 64), ("md5", 32)):
        for value in (getattr(repo, algorithm, None), detail.get(algorithm), checksums.get(algorithm)):
            normalized = str(value or "").strip().lower()
            if len(normalized) == width and re.fullmatch(r"[0-9a-f]+", normalized):
                registered[algorithm] = normalized
                break
    return registered


def _local_artifact_revision(path: str) -> tuple[int, int, int, int, int]:
    state = os.stat(path)
    return state.st_dev, state.st_ino, state.st_size, state.st_mtime_ns, state.st_ctime_ns


@router.post("/{repo_id_db}/verify-local", response_model=Response)
def verify_local_repository_file(
    repo_id_db: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_permission("repository:download")),
):
    repo, file_path = _get_authorized_local_artifact(db, current_user, repo_id_db)
    registered = _registered_artifact_digests(repo)
    version = repo.version
    try:
        observed = _local_artifact_revision(file_path)
        md5, sha256, byte_count = compute_decrypted_artifact_hashes(file_path)
        if observed != _local_artifact_revision(file_path):
            raise HTTPException(status_code=409, detail="核验期间本地制品发生变化，请重新核验")
    except (OSError, ArtifactSecurityError) as exc:
        raise HTTPException(status_code=400, detail="无法读取本地制品，请检查文件、密钥和读取权限") from exc

    actual = {"sha256": sha256, "md5": md5}
    compared = {algorithm: actual[algorithm] == digest for algorithm, digest in registered.items()}
    status = "unregistered"
    if compared:
        status = "matched" if all(compared.values()) else "mismatch"
    _log_event("repository.verify_local", **_current_user_log_context(current_user), repo_db_id=repo_id_db, result=status)
    return {"code": 0, "message": "success", "data": {
        "status": status, "version": version, "bytes": byte_count, "actual": actual,
        "registered": registered, "matches": compared,
    }}


@router.get("/{repo_id_db}/download")
async def download_repository_file(
    repo_id_db: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_permission("repository:download")),
):
    repo, file_path = _get_authorized_local_artifact(db, current_user, repo_id_db)
    project_key = repo.project_key

    repo.download_count = (repo.download_count or 0) + 1
    repo.last_download_time = datetime.utcnow()
    db.commit()
    _log_event(
        "repository.download",
        **_current_user_log_context(current_user),
        repo_db_id=repo.id,
        project_key=project_key,
        download_count=repo.download_count,
        file_path=file_path,
    )

    filename = str(getattr(repo, "name", None) or os.path.basename(file_path) or "artifact.bin")

    def iter_stream():
        try:
            yield from iter_decrypted_artifact(file_path)
        except (ArtifactDecryptionError, ArtifactKeyValidationError, ArtifactPermissionDeniedError) as exc:
            logger.exception(
                "repository.download.decrypt_failed | %s",
                json.dumps(
                    {
                        "repo_db_id": repo.id,
                        "file_path": file_path,
                        "error": str(exc),
                    },
                    ensure_ascii=False,
                    default=str,
                ),
            )
            raise

    import urllib.parse

    content_disposition = f"attachment; filename*=UTF-8''{urllib.parse.quote(filename)}"
    return StreamingResponse(
        iter_stream(),
        media_type="application/octet-stream",
        headers={"Content-Disposition": content_disposition},
    )


@router.post("/upload", response_model=Response)
async def upload_repository_file(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_permission("repository:add"))
):
    """
    局域网离线模式：上传制品包文件
    """
    upload_dir = _get_repository_download_root()

    file_path = build_encrypted_artifact_path(upload_dir, file.filename)
    try:
        stored_artifact = store_encrypted_artifact(file.file, file_path, original_name=file.filename)
    except (ArtifactEncryptionError, ArtifactKeyValidationError, ArtifactPermissionDeniedError) as exc:
        if os.path.exists(file_path):
            try:
                os.remove(file_path)
            except Exception:
                pass
        logger.exception(
            "repository.upload.encrypt_failed | %s",
            json.dumps(
                {
                    **_current_user_log_context(current_user),
                    "filename": file.filename,
                    "error": str(exc),
                },
                ensure_ascii=False,
                default=str,
            ),
        )
        raise HTTPException(status_code=500, detail=f"加密落盘失败：{str(exc)}")

    _log_event(
        "repository.upload",
        **_current_user_log_context(current_user),
        filename=file.filename,
        stored_path=file_path,
        size=stored_artifact.plaintext_size,
    )
        
    return {
        "code": 0,
        "message": "文件上传成功",
        "data": {
            "filename": file.filename,
            "file_url": _normalize_repository_file_url(file_path),
            "size": stored_artifact.plaintext_size,
            "md5": stored_artifact.md5,
            "sha256": stored_artifact.sha256,
        }
    }

@router.post("", response_model=Response)
async def create_repository(
    data: RepositoryCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_permission("repository:add")),
):
    repo = Repository(**data.model_dump())
    repo.created_by_user_id = current_user.id
    repo.source_type = getattr(repo, "source_type", None) or "local_upload"
    project_key = str(getattr(repo, "project_key", "") or "").strip()
    if project_key:
        project_exists = bool(
            db.query(Repository.id).filter(Repository.project_key == project_key).first()
            or db.query(RepositoryProjectSetting.project_key).filter(RepositoryProjectSetting.project_key == project_key).first()
            or db.query(RepositoryProjectMember.id).filter(RepositoryProjectMember.project_key == project_key).first()
        )
        if project_exists:
            _require_project_permission(db, project_key, current_user, "mark_flash_file")
    if getattr(repo, "file_url", None):
        _apply_repository_location_state(
            repo,
            {},
            local_exists=True,
            local_path=_normalize_repository_file_url(str(repo.file_url)),
        )
    db.add(repo)
    db.flush()
    if getattr(repo, "project_key", None):
        _record_repository_sync_change_for_repo(
            db,
            repo,
            change_type=_SYNC_CHANGE_UPSERT,
            current_user=current_user,
        )
        _ensure_project_member_seed(db, repo.project_key, current_user, allow_creator=True)
    db.commit()
    db.refresh(repo)
    wake_repository_data_sync_coordinator()
    _log_event(
        "repository.create",
        **_current_user_log_context(current_user),
        repo_db_id=repo.id,
        repo_id=repo.repo_id,
        project_key=repo.project_key,
        name=repo.name,
    )
    return {"code": 0, "message": "创建成功", "data": {"id": repo.id}}


@router.put("/{repo_id_db}", response_model=Response)
async def update_repository(
    repo_id_db: int, data: RepositoryUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_permission("repository:edit")),
):
    repo = _get_scoped_repository_or_404(db, current_user, repo_id_db)
    if not repo:
        raise HTTPException(status_code=404, detail="项目不存在")
    updates = data.model_dump(exclude_unset=True)
    current_project_key = str(getattr(repo, "project_key", "") or "").strip()
    sync_uuid = _ensure_repository_sync_uuid(repo)
    previous_payload = _build_repository_sync_payload(repo)
    if current_project_key:
        _require_project_permission(db, current_project_key, current_user, "mark_flash_file")
    next_project_key = str(updates.get("project_key") or "").strip() if "project_key" in updates else current_project_key
    if next_project_key and next_project_key != current_project_key:
        _require_project_permission(db, next_project_key, current_user, "mark_flash_file")
    for field, value in updates.items():
        setattr(repo, field, value)
    db.add(repo)
    db.flush()
    if current_project_key and current_project_key != next_project_key:
        _record_repository_sync_change(
            db,
            project_key=current_project_key,
            repo_db_id=repo.id,
            repo_sync_uuid=sync_uuid,
            payload=previous_payload,
            change_type=_SYNC_CHANGE_DELETE_SERVER,
            current_user=current_user,
        )
    if next_project_key:
        _record_repository_sync_change_for_repo(
            db,
            repo,
            change_type=_SYNC_CHANGE_UPSERT,
            current_user=current_user,
        )
    db.commit()
    db.refresh(repo)
    wake_repository_data_sync_coordinator()
    _log_event(
        "repository.update",
        **_current_user_log_context(current_user),
        repo_db_id=repo_id_db,
        fields=list(data.model_dump(exclude_unset=True).keys()),
    )
    return {"code": 0, "message": "更新成功"}


@router.delete("/{repo_id_db}/artifact", response_model=Response)
async def delete_repository_artifact(
    repo_id_db: int,
    scope: str = Query("all"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_permission("repository:delete")),
):
    repo = _get_scoped_repository_or_404(db, current_user, repo_id_db)
    if not repo:
        raise HTTPException(status_code=404, detail="项目不存在")
    project_key = str(getattr(repo, "project_key", "") or "").strip()
    if project_key:
        _require_project_permission(db, project_key, current_user, "delete_file")

    normalized_scope = str(scope or "all").strip().lower()
    if normalized_scope not in {"local", "server", "all"}:
        raise HTTPException(status_code=400, detail="删除范围不正确")

    file_detail = _safe_json_loads(getattr(repo, "file_detail_json", None))
    location_state = _get_repository_location_state(repo, file_detail)
    if normalized_scope in {"local", "all"} and not location_state["local_exists"] and normalized_scope != "all":
        raise HTTPException(status_code=400, detail="当前制品不存在本地副本")
    if normalized_scope == "server" and not location_state["server_exists"]:
        raise HTTPException(status_code=400, detail="当前制品不存在服务器副本")
    if normalized_scope == "all" and not (location_state["local_exists"] and location_state["server_exists"]):
        raise HTTPException(status_code=400, detail="当前制品未同时存在本地和服务器副本")

    next_local_exists = location_state["local_exists"] and normalized_scope not in {"local", "all"}
    next_server_exists = location_state["server_exists"] and normalized_scope not in {"server", "all"}
    _apply_repository_location_state(
        repo,
        file_detail,
        local_exists=next_local_exists,
        local_path=location_state["local_path"] if next_local_exists else None,
        server_exists=next_server_exists,
        server_path=location_state["server_path"] if next_server_exists else None,
        server_target=location_state["server_target"] if next_server_exists else None,
    )

    remaining_state = _get_repository_location_state(repo, _safe_json_loads(getattr(repo, "file_detail_json", None)))
    should_keep_record = remaining_state["local_exists"] or remaining_state["server_exists"] or remaining_state["remote_downloadable"] or str(getattr(repo, "source_type", "") or "") == "codearts_sync"
    if project_key and (normalized_scope in {"server", "all"} or not should_keep_record):
        _record_repository_sync_change_for_repo(
            db,
            repo,
            change_type=_SYNC_CHANGE_DELETE_SERVER,
            current_user=current_user,
        )
    if should_keep_record:
        db.add(repo)
    else:
        _detach_repository_references(db, repo, project_key=project_key)
        db.delete(repo)
    db.commit()
    wake_repository_data_sync_coordinator()

    # Database state and its outbox entry are durable before external files are
    # touched.  Cleanup is best effort and cannot undo a committed logical
    # deletion.
    if normalized_scope in {"local", "all"} and location_state["local_exists"]:
        _remove_repository_file_by_path(location_state["local_path"])
    cleanup_warning = None
    if normalized_scope in {"server", "all"} and location_state["server_exists"]:
        try:
            _remove_repository_server_artifact(location_state["server_path"], location_state["server_target"])
        except Exception as exc:
            cleanup_warning = f"服务器制品清理失败，将保留日志供后续处理：{str(exc)}"
            logger.exception(
                "repository.artifact.server_cleanup_failed | repo_db_id=%s",
                repo_id_db,
            )
    return {
        "code": 0,
        "message": "删除成功",
        "data": {"scope": normalized_scope, "cleanup_warning": cleanup_warning},
    }


@router.delete("/{repo_id_db}", response_model=Response)
async def delete_repository(
    repo_id_db: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_permission("repository:delete")),
):
    repo = _get_scoped_repository_or_404(db, current_user, repo_id_db)
    if not repo:
        raise HTTPException(status_code=404, detail="项目不存在")
    repo_name = repo.name
    repo_code = repo.repo_id
    project_key = str(getattr(repo, "project_key", "") or "").strip()
    if project_key:
        _require_project_permission(db, project_key, current_user, "delete_file")
    file_detail = _safe_json_loads(getattr(repo, "file_detail_json", None))
    location_state = _get_repository_location_state(repo, file_detail)
    if project_key:
        _record_repository_sync_change_for_repo(
            db,
            repo,
            change_type=_SYNC_CHANGE_DELETE_SERVER,
            current_user=current_user,
        )
    _detach_repository_references(db, repo, project_key=project_key)
    db.delete(repo)
    db.commit()
    wake_repository_data_sync_coordinator()
    if location_state["local_exists"]:
        _remove_repository_file_by_path(location_state["local_path"])
    if location_state["server_exists"]:
        try:
            _remove_repository_server_artifact(location_state["server_path"], location_state["server_target"])
        except Exception:
            logger.exception(
                "repository.delete.server_cleanup_failed | %s",
                json.dumps({"repo_db_id": repo_id_db, "server_path": location_state["server_path"]}, ensure_ascii=False, default=str),
            )
    _log_event(
        "repository.delete",
        **_current_user_log_context(current_user),
        repo_db_id=repo_id_db,
        repo_id=repo_code,
        name=repo_name,
    )
    return {"code": 0, "message": "删除成功"}
