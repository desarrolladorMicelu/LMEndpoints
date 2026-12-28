"""Sincronización de campos personalizados con GoHighLevel.

HiMed es la fuente de verdad. Si la cita ya fue creada/cancelada en HiMed y
falla la actualización en GHL, se registra PendingGhlSync y se reintenta
únicamente la sincronización (nunca se repite la operación en HiMed).
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.dates import iso_utc, utcnow
from app.core.errors import AppError
from app.core.logging import get_logger
from app.db.models import PendingGhlSync
from app.integrations.ghl.client import GhlClientProtocol

logger = get_logger("services.sync")


class SyncService:
    def __init__(
        self,
        settings: Settings,
        ghl_client: GhlClientProtocol | None,
    ) -> None:
        self.settings = settings
        self.ghl_client = ghl_client

    def build_custom_fields(
        self,
        *,
        patient_id: str | None,
        entity_id: str | None,
        appointment_id: str,
        appointment_date: str,
        appointment_status: str,
    ) -> list[dict[str, str]]:
        field_map = self.settings.ghl_field_map
        candidates: dict[str, str | None] = {
            "patientId": patient_id,
            "entityId": entity_id,
            "appointmentId": appointment_id,
            "appointmentDate": appointment_date,
            "appointmentStatus": appointment_status,
        }
        fields: list[dict[str, str]] = []
        for semantic_key, field_id in field_map.items():
            value = candidates.get(semantic_key)
            if value is None or value == "":
                continue
            fields.append({"id": field_id, "value": str(value)})
        return fields

    def sync_appointment(
        self,
        session: Session,
        *,
        appointment_reference_id: str | None,
        ghl_contact_id: str | None,
        patient_id: str | None,
        entity_id: str | None,
        appointment_id: str,
        appointment_date: str,
        appointment_status: str,
    ) -> dict[str, Any]:
        if not ghl_contact_id:
            return {"status": "skipped", "reason": "NO_GHL_CONTACT"}
        if not self.settings.ghl_sync_enabled or self.ghl_client is None:
            return {"status": "skipped", "reason": "GHL_NOT_CONFIGURED"}

        custom_fields = self.build_custom_fields(
            patient_id=patient_id,
            entity_id=entity_id,
            appointment_id=appointment_id,
            appointment_date=appointment_date,
            appointment_status=appointment_status,
        )
        if not custom_fields:
            return {"status": "skipped", "reason": "NO_FIELDS_CONFIGURED"}

        try:
            self.ghl_client.update_contact_custom_fields(ghl_contact_id, custom_fields)
            return {"status": "synced"}
        except Exception as exc:  # noqa: BLE001
            code = getattr(exc, "code", "GHL_SYNC_FAILED")
            now = utcnow()
            pending = PendingGhlSync(
                appointment_reference_id=appointment_reference_id,
                ghl_contact_id=ghl_contact_id,
                payload_json={"customFields": custom_fields},
                status="pending",
                attempts=1,
                next_retry_at=now + timedelta(seconds=30),
                last_error_code=code,
            )
            session.add(pending)
            session.commit()
            logger.warning(
                "ghl_sync_pending",
                pendingSyncId=pending.id,
                errorCode=code,
                contactId=ghl_contact_id,
            )
            return {
                "status": "pending",
                "pendingSyncId": pending.id,
                "reason": "GHL_UPDATE_FAILED",
            }

    def retry_pending(
        self, session: Session, *, pending_sync_id: str | None = None, request_id: str | None = None
    ) -> dict[str, Any]:
        if not self.settings.ghl_sync_enabled or self.ghl_client is None:
            raise AppError(
                "GHL_NOT_CONFIGURED",
                "La sincronización con GoHighLevel no está configurada.",
                503,
            )

        now = utcnow()
        if pending_sync_id:
            record = session.get(PendingGhlSync, pending_sync_id)
            if record is None:
                raise AppError("NOT_FOUND", "Registro de sincronización no encontrado.", 404)
            records = [record]
        else:
            records = list(
                session.scalars(
                    select(PendingGhlSync)
                    .where(
                        PendingGhlSync.status == "pending",
                        (PendingGhlSync.next_retry_at.is_(None))
                        | (PendingGhlSync.next_retry_at <= now),
                    )
                    .order_by(PendingGhlSync.created_at)
                    .limit(50)
                )
            )

        results: list[dict[str, Any]] = []
        for record in records:
            if record.status == "completed":
                results.append(
                    {"pendingSyncId": record.id, "status": "completed", "attempts": record.attempts}
                )
                continue
            if record.status == "failed":
                results.append(
                    {
                        "pendingSyncId": record.id,
                        "status": "failed",
                        "attempts": record.attempts,
                        "errorCode": record.last_error_code,
                    }
                )
                continue

            custom_fields = (record.payload_json or {}).get("customFields", [])
            record.attempts += 1
            record.updated_at = utcnow()
            try:
                self.ghl_client.update_contact_custom_fields(
                    record.ghl_contact_id, custom_fields
                )
                record.status = "completed"
                record.last_error_code = None
                record.next_retry_at = None
            except Exception as exc:  # noqa: BLE001
                record.last_error_code = getattr(exc, "code", "GHL_SYNC_FAILED")
                if record.attempts >= self.settings.ghl_sync_max_attempts:
                    record.status = "failed"
                    record.next_retry_at = None
                else:
                    backoff = min(60 * (2 ** (record.attempts - 1)), 3600)
                    record.next_retry_at = utcnow() + timedelta(seconds=backoff)
            session.commit()
            results.append(
                {
                    "pendingSyncId": record.id,
                    "status": record.status,
                    "attempts": record.attempts,
                    "nextRetryAt": iso_utc(record.next_retry_at),
                    "errorCode": record.last_error_code,
                }
            )

        logger.info(
            "ghl_sync_retry_processed",
            requestId=request_id,
            processed=len(results),
        )
        return {"processed": len(results), "results": results}
