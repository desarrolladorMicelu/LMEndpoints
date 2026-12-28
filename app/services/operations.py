"""Idempotencia y registro de operaciones."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.dates import utcnow
from app.core.errors import AppError, duplicate_operation, status_for_code
from app.db.models import IntegrationOperation

OP_IN_PROGRESS = "in_progress"
OP_COMPLETED = "completed"
OP_FAILED = "failed"
OP_UNKNOWN = "unknown"
OP_PARTIALLY_COMPLETED = "partially_completed"


class OperationService:
    def find_by_idempotency_key(self, session: Session, key: str) -> IntegrationOperation | None:
        return session.scalar(
            select(IntegrationOperation).where(IntegrationOperation.idempotency_key == key)
        )

    def start_operation(
        self,
        session: Session,
        *,
        request_id: str,
        operation_type: str,
        idempotency_key: str | None,
        environment: str,
    ) -> tuple[IntegrationOperation, bool]:
        """Reclama una operación. Devuelve (operación, es_nueva).

        Si la clave ya existe, devuelve la operación existente con es_nueva=False.
        """
        if idempotency_key:
            existing = self.find_by_idempotency_key(session, idempotency_key)
            if existing is not None:
                session.refresh(existing)
                return existing, False

        operation = IntegrationOperation(
            request_id=request_id,
            operation_type=operation_type,
            idempotency_key=idempotency_key,
            status=OP_IN_PROGRESS,
            environment=environment,
        )
        session.add(operation)
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            if idempotency_key:
                existing = self.find_by_idempotency_key(session, idempotency_key)
                if existing is not None:
                    session.refresh(existing)
                    return existing, False
            raise duplicate_operation() from None
        session.refresh(operation)
        return operation, True

    def handle_existing(self, existing: IntegrationOperation) -> tuple[dict[str, Any], str]:
        """Devuelve la respuesta cacheada de una operación existente o lanza error."""
        stored = existing.result_json if isinstance(existing.result_json, dict) else {}
        data = stored.get("data") if isinstance(stored.get("data"), dict) else None

        if existing.status == OP_COMPLETED:
            message = stored.get("message") or "Operación completada correctamente."
            return data or {}, str(message)

        if existing.status == OP_FAILED:
            code = existing.error_code or "INTERNAL_ERROR"
            raise AppError(
                code,
                existing.error_message or "La operación no pudo completarse.",
                status_for_code(code, 400),
                data=data,
                details={"replayed": True},
            )

        if existing.status == OP_UNKNOWN:
            raise AppError(
                "OPERATION_STATUS_UNKNOWN",
                existing.error_message
                or "El resultado de la operación es desconocido. Requiere reconciliación.",
                504,
                data=data
                or {"operationId": existing.id, "status": "unknown"},
                details={"replayed": True},
            )

        if existing.status == OP_PARTIALLY_COMPLETED:
            raise AppError(
                "RESCHEDULE_PARTIALLY_COMPLETED",
                existing.error_message
                or "La operación quedó parcialmente completada y requiere revisión.",
                409,
                data=data,
                details={"replayed": True},
            )

        raise duplicate_operation(
            "La operación con esta clave de idempotencia está en curso."
        )

    def mark_completed(
        self, session: Session, operation: IntegrationOperation, *, data: dict[str, Any], message: str
    ) -> None:
        operation.status = OP_COMPLETED
        operation.error_code = None
        operation.error_message = None
        operation.result_json = {"data": data, "message": message}
        operation.updated_at = utcnow()
        session.commit()

    def mark_failed(
        self,
        session: Session,
        operation: IntegrationOperation,
        *,
        error_code: str,
        error_message: str,
        data: dict[str, Any] | None = None,
    ) -> None:
        operation.status = OP_FAILED
        operation.error_code = error_code
        operation.error_message = error_message
        operation.result_json = {"data": data} if data else None
        operation.updated_at = utcnow()
        session.commit()

    def mark_unknown(
        self,
        session: Session,
        operation: IntegrationOperation,
        *,
        error_code: str,
        error_message: str,
        data: dict[str, Any] | None = None,
    ) -> None:
        operation.status = OP_UNKNOWN
        operation.error_code = error_code
        operation.error_message = error_message
        operation.result_json = {"data": data} if data else None
        operation.updated_at = utcnow()
        session.commit()

    def mark_partially_completed(
        self,
        session: Session,
        operation: IntegrationOperation,
        *,
        error_code: str,
        error_message: str,
        data: dict[str, Any] | None = None,
    ) -> None:
        operation.status = OP_PARTIALLY_COMPLETED
        operation.error_code = error_code
        operation.error_message = error_message
        operation.result_json = {"data": data} if data else None
        operation.updated_at = utcnow()
        session.commit()

    def get_by_request_id(self, session: Session, request_id: str) -> IntegrationOperation | None:
        return session.scalar(
            select(IntegrationOperation).where(IntegrationOperation.request_id == request_id)
        )

    def get_by_id(self, session: Session, operation_id: str) -> IntegrationOperation | None:
        return session.get(IntegrationOperation, operation_id)
