"""Upload audit events without adding columns or publishing them in the pull feed."""
from __future__ import annotations

import hashlib
import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import String, cast, literal
from sqlalchemy.orm import Session

from backend.models import BusinessSyncEntity, BusinessSyncReceipt, LoginLog, OperationLog
from backend.utils.repository_data_sync import get_repository_sync_node_id

AUDIT_MODELS = {"login": LoginLog, "operation": OperationLog}


class AuditEvent(BaseModel):
    kind: Literal["login", "operation"]
    event_uuid: str = Field(pattern=r"^[0-9a-f]{32}$")
    user_uuid: str | None = Field(None, max_length=64)
    at: datetime
    result: str | None = Field(None, max_length=100)
    log_type: str | None = Field(None, max_length=20)
    module: str | None = Field(None, max_length=100)
    action: str | None = Field(None, max_length=1024)
    content: str | None = None


class AuditBatch(BaseModel):
    events: list[AuditEvent] = Field(min_length=1, max_length=100)


def _receipt(key: str, node: str, digest: str) -> BusinessSyncReceipt:
    return BusinessSyncReceipt(change_uuid=key, origin_node_id=node, request_hash=digest,
                               result_json='{"outcome":"applied"}')


def upload_audit_logs(db: Session, config: dict, send) -> int:
    node = get_repository_sync_node_id()
    count = 0
    for kind, model in AUDIT_MODELS.items():
        # SQLite may reuse local IDs after clearing a log. Include event time
        # and keep the delivery markers separate from business change UUIDs.
        at = model.login_time if kind == "login" else model.operation_time
        key = literal("sent:" + kind[0] + ":") + cast(model.id, String) + ":" + cast(at, String)
        rows = (db.query(model, key).outerjoin(BusinessSyncReceipt, BusinessSyncReceipt.change_uuid == key)
                .filter(BusinessSyncReceipt.id.is_(None)).order_by(model.id).limit(100).all())
        if not rows:
            continue
        user_map = dict(db.query(BusinessSyncEntity.local_id, BusinessSyncEntity.entity_uuid)
                        .filter_by(entity_type="user").all())
        events = []
        markers = []
        for row, marker in rows:
            event_id = uuid.uuid5(uuid.NAMESPACE_URL, f"pcids:{node}:{marker}").hex
            detail = (dict(log_type=row.log_type, at=row.login_time) if kind == "login"
                      else dict(module=row.module, action=row.action, content=row.content, at=row.operation_time))
            event = AuditEvent(kind=kind, event_uuid=event_id, user_uuid=user_map.get(row.user_id),
                               result=row.result, **detail)
            events.append(event.model_dump(mode="json"))
            markers.append(_receipt(marker, node, hashlib.sha256(event_id.encode()).hexdigest()))
        db.commit()
        reply = send(config, "/api/business-sync/v1/audit", payload={"events": events})
        if set(reply.get("accepted") or []) != {item["event_uuid"] for item in events}:
            raise RuntimeError("服务端未完整确认审计日志")
        db.add_all(markers)
        db.commit()
        count += len(events)
    return count


def receive_audit_logs(db: Session, batch: AuditBatch, origin: str, peer_ip: str | None) -> list[str]:
    users = dict(db.query(BusinessSyncEntity.entity_uuid, BusinessSyncEntity.local_id)
                 .filter_by(entity_type="user").all())
    accepted = []
    for item in batch.events:
        key = "audit:" + item.event_uuid
        digest = hashlib.sha256(item.model_dump_json().encode()).hexdigest()
        existing = db.query(BusinessSyncReceipt).filter_by(change_uuid=key).first()
        if existing is not None:
            if existing.origin_node_id != origin or existing.request_hash != digest:
                raise ValueError("日志重传内容或来源不一致")
        else:
            fields = (dict(log_type=item.log_type, login_time=item.at) if item.kind == "login"
                      else dict(module=item.module, action=item.action,
                                content=item.content, operation_time=item.at))
            # The desktop frontend talks to its own loopback backend. Only the
            # center sees the actual station address on the authenticated push.
            model = AUDIT_MODELS[item.kind]
            db.add(model(ip_address=peer_ip, user_id=users.get(item.user_uuid), result=item.result, **fields))
            db.add(_receipt(key, origin, digest))
            db.flush()
        accepted.append(item.event_uuid)
    return accepted
