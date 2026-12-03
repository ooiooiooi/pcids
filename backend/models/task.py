"""
任务模型定义
"""
from enum import IntEnum

from sqlalchemy import String, Text, Integer, ForeignKey, DateTime, Index
from sqlalchemy.orm import Mapped, mapped_column
from typing import Optional
from datetime import datetime
from .base import Base, TimestampMixin


class TaskNumberCounter(Base):
    __tablename__ = "task_number_counters"

    kind: Mapped[str] = mapped_column(String(30), primary_key=True)
    day: Mapped[str] = mapped_column(String(8), primary_key=True)
    last_number: Mapped[int] = mapped_column(Integer, nullable=False)


class TaskStatus(IntEnum):
    PENDING = 0
    RUNNING = 1
    SUCCESS = 2
    FAILED = 3
    TERMINATING = 4
    TERMINATED = 5


class BurningTask(Base, TimestampMixin):
    """烧录任务表"""
    __tablename__ = "tasks"
    __table_args__ = (
        Index("ix_tasks_created_at", "created_at"),
        Index("ix_tasks_status_burner_id", "status", "burner_id"),
        Index("ix_tasks_status_created_at_id", "status", "created_at", "id"),
        Index("ix_tasks_creator_created_at_id", "created_by_user_id", "created_at", "id"),
        Index("ix_tasks_creator_updated_at_id", "created_by_user_id", "updated_at", "id"),
        Index(
            "ix_tasks_repository_status_updated_at_id",
            "repository_id",
            "status",
            "updated_at",
            "id",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    task_no: Mapped[Optional[str]] = mapped_column(String(20), index=True)
    created_by_user_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("users.id"))
    repository_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("repositories.id"))
    software_name: Mapped[str] = mapped_column(String(200))
    task_type: Mapped[Optional[str]] = mapped_column(String(20), default="board")
    executable: Mapped[Optional[str]] = mapped_column(String(500))
    serial_number: Mapped[Optional[str]] = mapped_column(String(100))
    board_name: Mapped[Optional[str]] = mapped_column(String(100))
    target_ip: Mapped[Optional[str]] = mapped_column(String(50))
    target_port: Mapped[Optional[int]] = mapped_column(Integer)
    config_json: Mapped[Optional[str]] = mapped_column(Text)
    status: Mapped[int] = mapped_column(Integer, default=0)
    progress_percent: Mapped[Optional[int]] = mapped_column(Integer, default=0)
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    result: Mapped[Optional[str]] = mapped_column(Text)
    termination_reason: Mapped[Optional[str]] = mapped_column(Text)
    termination_requested_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    terminated_by_user_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("users.id"))
    attempt_count: Mapped[Optional[int]] = mapped_column(Integer, default=0)
    max_retries: Mapped[Optional[int]] = mapped_column(Integer, default=0)
    rollback_count: Mapped[Optional[int]] = mapped_column(Integer, default=0)
    rollback_result: Mapped[Optional[str]] = mapped_column(Text)
    last_error: Mapped[Optional[str]] = mapped_column(Text)
    agent_url: Mapped[Optional[str]] = mapped_column(String(500))
    agent_run_id: Mapped[Optional[str]] = mapped_column(String(32))
    agent_run_url: Mapped[Optional[str]] = mapped_column(String(500))
    agent_recovery_pending: Mapped[Optional[int]] = mapped_column(Integer)
    report_snapshot_json: Mapped[Optional[str]] = mapped_column(Text)
    script_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("scripts.id"))
    keep_local: Mapped[Optional[int]] = mapped_column(Integer)
    integrity: Mapped[Optional[int]] = mapped_column(Integer)
    expected_checksum: Mapped[Optional[str]] = mapped_column(String(128))
    current_md5: Mapped[Optional[str]] = mapped_column(String(64))
    current_sha256: Mapped[Optional[str]] = mapped_column(String(128))
    integrity_passed: Mapped[Optional[int]] = mapped_column(Integer)
    version_check: Mapped[Optional[int]] = mapped_column(Integer)
    history_checksum: Mapped[Optional[str]] = mapped_column(String(128))
    consistency_passed: Mapped[Optional[int]] = mapped_column(Integer)
    override_confirmed: Mapped[Optional[int]] = mapped_column(Integer)

    product_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("products.id"))
    burner_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("burners.id"))
