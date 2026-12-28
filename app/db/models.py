"""Modelos de base de datos (minimización de datos personales).

Se almacena únicamente lo necesario para operar citas, verificación,
confirmaciones, idempotencia y sincronización. El paciente se referencia
mediante HMAC-SHA256, no con su número de documento en claro.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.core.dates import utcnow


class Base(DeclarativeBase):
    pass


def _uuid() -> str:
    import uuid

    return str(uuid.uuid4())


class IntegrationOperation(Base):
    __tablename__ = "integration_operations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    request_id: Mapped[str] = mapped_column(String(36), unique=True, nullable=False)
    operation_type: Mapped[str] = mapped_column(String(64), nullable=False)
    idempotency_key: Mapped[str | None] = mapped_column(String(128), unique=True, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False)  # in_progress|completed|failed|unknown|partially_completed
    environment: Mapped[str] = mapped_column(String(16), nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    result_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False), default=utcnow, onupdate=utcnow, nullable=False
    )


class AppointmentReference(Base):
    __tablename__ = "appointment_references"
    __table_args__ = (
        UniqueConstraint("environment", "himed_appointment_id", name="uq_appt_env_himed_id"),
        Index("ix_appt_patient_ref", "patient_reference"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    environment: Mapped[str] = mapped_column(String(16), nullable=False)
    patient_reference: Mapped[str] = mapped_column(String(64), nullable=False)
    patient_entity_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    himed_appointment_id: Mapped[str] = mapped_column(String(64), nullable=False)
    ghl_contact_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="scheduled")
    appointment_date: Mapped[str] = mapped_column(String(10), nullable=False)  # YYYY-MM-DD
    start_time: Mapped[str] = mapped_column(String(8), nullable=False)  # HH:mm:ss
    location_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    professional_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    modality_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    appointment_type_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False), default=utcnow, onupdate=utcnow, nullable=False
    )


class RescheduleOperation(Base):
    __tablename__ = "reschedule_operations"
    __table_args__ = (Index("ix_resched_patient_ref", "patient_reference"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    old_appointment_id: Mapped[str] = mapped_column(String(64), nullable=False)
    new_appointment_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    patient_reference: Mapped[str] = mapped_column(String(64), nullable=False)
    patient_entity_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    ghl_contact_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    appointment_date: Mapped[str] = mapped_column(String(10), nullable=False)
    start_time: Mapped[str] = mapped_column(String(8), nullable=False)
    location_id: Mapped[str] = mapped_column(String(64), nullable=False)
    professional_id: Mapped[str] = mapped_column(String(64), nullable=False)
    modality_id: Mapped[str] = mapped_column(String(64), nullable=False)
    appointment_type_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    # pending | create_unknown | created_pending_cancel | completed | partially_completed | failed
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False), default=utcnow, onupdate=utcnow, nullable=False
    )


class PendingGhlSync(Base):
    __tablename__ = "pending_ghl_syncs"
    __table_args__ = (Index("ix_ghl_sync_status_retry", "status", "next_retry_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    appointment_reference_id: Mapped[str | None] = mapped_column(
        ForeignKey("appointment_references.id"), nullable=True
    )
    ghl_contact_id: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=False), nullable=True)
    last_error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False), default=utcnow, onupdate=utcnow, nullable=False
    )


class VerificationSession(Base):
    __tablename__ = "verification_sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    patient_reference: Mapped[str] = mapped_column(String(64), nullable=False)
    patient_name_hmac: Mapped[str] = mapped_column(String(64), nullable=False)
    patient_entity_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    ghl_contact_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    # pending | verified | failed | expired
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), nullable=False)
    token_hash: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
    token_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=False), nullable=True)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=False), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False), default=utcnow, onupdate=utcnow, nullable=False
    )


class ConfirmationSession(Base):
    __tablename__ = "confirmation_sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    patient_reference: Mapped[str] = mapped_column(String(64), nullable=False)
    operation_type: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    ghl_contact_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="issued")
    # issued | consumed | expired
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=False), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False), default=utcnow, onupdate=utcnow, nullable=False
    )


class SlotLock(Base):
    __tablename__ = "slot_locks"
    __table_args__ = (
        UniqueConstraint(
            "environment",
            "location_id",
            "professional_id",
            "appointment_date",
            "start_time",
            name="uq_slot_lock",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    environment: Mapped[str] = mapped_column(String(16), nullable=False)
    location_id: Mapped[str] = mapped_column(String(64), nullable=False)
    professional_id: Mapped[str] = mapped_column(String(64), nullable=False)
    appointment_date: Mapped[str] = mapped_column(String(10), nullable=False)
    start_time: Mapped[str] = mapped_column(String(8), nullable=False)
    owner_operation_id: Mapped[str] = mapped_column(String(36), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), default=utcnow, nullable=False)
