"""Persistent state: connections, runs, step results and encrypted secrets."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, LargeBinary, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(UTC)


class ConnectionState(StrEnum):
    CHECKING = "checking"
    READY = "ready"
    RUNNING = "running"
    CONNECTED = "connected"
    FAILED = "failed"
    REMOVED = "removed"


class RunState(StrEnum):
    RUNNING = "running"
    FAILED = "failed"
    CONNECTED = "connected"
    UNDOING = "undoing"
    UNDONE = "undone"


class StepStatus(StrEnum):
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    SKIPPED = "skipped"


class Base(DeclarativeBase):
    pass


class Connection(Base):
    __tablename__ = "connections"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    vobiz_auth_id: Mapped[str] = mapped_column(String(64), index=True)
    partner: Mapped[str] = mapped_column(String(32))
    number: Mapped[str] = mapped_column(String(32))
    agent_id: Mapped[str] = mapped_column(String(128))
    agent_name: Mapped[str] = mapped_column(String(256), default="")
    direction: Mapped[str] = mapped_column(String(16))
    region: Mapped[str | None] = mapped_column(String(16), nullable=True)
    state: Mapped[str] = mapped_column(String(16), default=ConnectionState.READY)
    keys_saved: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Run(Base):
    __tablename__ = "runs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    connection_id: Mapped[str] = mapped_column(ForeignKey("connections.id"), index=True)
    plan: Mapped[list[Any]] = mapped_column(JSON)
    current_step: Mapped[str | None] = mapped_column(String(8), nullable=True)
    state: Mapped[str] = mapped_column(String(16), default=RunState.RUNNING)
    # IDs and values each step produced, saved before the next step starts.
    context: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    retries: Mapped[int] = mapped_column(Integer, default=0)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class StepResult(Base):
    __tablename__ = "step_results"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id"), index=True)
    step: Mapped[str] = mapped_column(String(8))
    status: Mapped[str] = mapped_column(String(16))
    request_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    response_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # {side, type, id, label, console_link, reused}
    object: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    # {code, message, hint, partner_message}
    error: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Every API call the step made, secrets masked: {method, path, code, request_id, ms}.
    calls: Mapped[list[Any]] = mapped_column(JSON, default=list)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class Secret(Base):
    __tablename__ = "secrets"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    ciphertext: Mapped[bytes] = mapped_column(LargeBinary)
    # None means kept until the user forgets the connection (opt-in saved keys).
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
