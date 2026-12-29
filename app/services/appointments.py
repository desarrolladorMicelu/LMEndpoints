"""Servicio de citas: listar, crear, cancelar y reagendar (compuesto)."""

from __future__ import annotations

import unicodedata
from datetime import timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.dates import iso_utc, utcnow
from app.core.errors import (
    AppError,
    appointment_not_available,
    invalid_request,
    production_writes_disabled,
)
from app.core.logging import get_logger
from app.core.security import hash_token, patient_reference
from app.db.models import (
    AppointmentReference,
    IntegrationOperation,
    RescheduleOperation,
    SlotLock,
)
from app.integrations.himed.types import (
    Appointment,
    CreateAppointmentPayload,
    HiMedAuthError,
    HiMedClientProtocol,
    HiMedInvalidResponse,
    HiMedOperationFailed,
    HiMedTimeout,
    HiMedUnavailable,
)
from app.services.availability import AvailabilityService
from app.services.booking_profile import resolve_booking_selection
from app.services.confirmations import (
    OP_CANCEL,
    OP_CREATE,
    OP_RESCHEDULE,
    ConfirmationService,
    cancel_payload_details,
    create_payload_details,
    reschedule_payload_details,
)
from app.services.errors import map_himed_exception
from app.services.operations import OperationService
from app.services.sync import SyncService
from app.services.verification import VerificationService

logger = get_logger("services.appointments")

PARENTESCO_PACIENTE_MISMO = 15
TIPO_PACIENTE = "paciente"


def _same_id(left: str | None, right: str | None) -> bool:
    if left is None or right is None:
        return False
    return str(left).strip().upper() == str(right).strip().upper()


def _normalize_text(value: Any) -> str:
    decomposed = unicodedata.normalize("NFKD", str(value or ""))
    ascii_text = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    cleaned = "".join(ch if ch.isalnum() else " " for ch in ascii_text.lower())
    return " ".join(cleaned.split())


def _serialize_appointment(appt: Appointment) -> dict[str, Any]:
    return {
        "appointmentId": appt.id,
        "date": appt.date,
        "time": appt.time,
        "modality": appt.modality,
        "status": appt.status,
        "statusCode": appt.status_code,
        "location": appt.location,
        "professional": appt.professional,
        "specialty": appt.specialty,
        "office": appt.office,
        "recommendation": appt.recommendation,
    }


class AppointmentService:
    def __init__(
        self,
        settings: Settings,
        himed: HiMedClientProtocol,
        verification: VerificationService,
        confirmations: ConfirmationService,
        availability: AvailabilityService,
        operations: OperationService,
        sync: SyncService,
    ) -> None:
        self.settings = settings
        self.himed = himed
        self.verification = verification
        self.confirmations = confirmations
        self.availability = availability
        self.operations = operations
        self.sync = sync

    # --- Helpers internos ---

    def _guard_production_write(self) -> None:
        try:
            self.settings.ensure_production_writes_allowed()
        except RuntimeError as exc:
            raise production_writes_disabled() from exc

    def _effective_idempotency_key(
        self, idempotency_key: str | None, confirmation_token: str
    ) -> str:
        if idempotency_key:
            return f"idem:{hash_token(idempotency_key)}"
        return f"confirmation:{hash_token(confirmation_token)}"

    def _existing_or_none(
        self, session: Session, idempotency_key: str
    ) -> IntegrationOperation | None:
        existing = self.operations.find_by_idempotency_key(session, idempotency_key)
        if existing is not None:
            session.refresh(existing)
        return existing

    def _claim(self, session: Session, *, request_id: str, operation_type: str, key: str) -> tuple[IntegrationOperation, bool]:
        return self.operations.start_operation(
            session,
            request_id=request_id,
            operation_type=operation_type,
            idempotency_key=key,
            environment=self.settings.himed_env,
        )

    def _acquire_slot_lock(
        self,
        session: Session,
        *,
        operation_id: str,
        location_id: str,
        professional_id: str,
        appointment_date: str,
        start_time: str,
    ) -> None:
        cutoff = utcnow() - timedelta(seconds=self.settings.slot_lock_ttl_seconds)
        session.execute(delete(SlotLock).where(SlotLock.created_at < cutoff))
        session.commit()
        lock = SlotLock(
            environment=self.settings.himed_env,
            location_id=location_id,
            professional_id=professional_id,
            appointment_date=appointment_date,
            start_time=start_time,
            owner_operation_id=operation_id,
        )
        session.add(lock)
        try:
            session.commit()
        except IntegrityError as exc:
            session.rollback()
            raise appointment_not_available(
                "El horario está siendo procesado por otra solicitud."
            ) from exc

    def _release_slot_lock(self, session: Session, operation_id: str) -> None:
        try:
            session.execute(
                delete(SlotLock).where(SlotLock.owner_operation_id == operation_id)
            )
            session.commit()
        except Exception:  # noqa: BLE001
            session.rollback()

    def _get_reference(
        self, session: Session, himed_appointment_id: str
    ) -> AppointmentReference | None:
        return session.scalar(
            select(AppointmentReference).where(
                AppointmentReference.environment == self.settings.himed_env,
                AppointmentReference.himed_appointment_id == str(himed_appointment_id),
            )
        )

    def _upsert_reference(
        self,
        session: Session,
        *,
        himed_appointment_id: str,
        patient_ref: str,
        entity_id: str | None,
        ghl_contact_id: str | None,
        status: str,
        appointment_date: str,
        start_time: str,
        location_id: str | None,
        professional_id: str | None,
        modality_id: str | None,
        appointment_type_id: str | None,
    ) -> AppointmentReference:
        reference = self._get_reference(session, himed_appointment_id)
        if reference is None:
            reference = AppointmentReference(
                environment=self.settings.himed_env,
                himed_appointment_id=str(himed_appointment_id),
                patient_reference=patient_ref,
            )
            session.add(reference)
        reference.patient_reference = patient_ref
        if entity_id:
            reference.patient_entity_id = entity_id
        if ghl_contact_id:
            reference.ghl_contact_id = ghl_contact_id
        reference.status = status
        reference.appointment_date = (
            appointment_date or reference.appointment_date or ""
        )
        reference.start_time = start_time or reference.start_time or ""
        if location_id:
            reference.location_id = location_id
        if professional_id:
            reference.professional_id = professional_id
        if modality_id:
            reference.modality_id = modality_id
        if appointment_type_id:
            reference.appointment_type_id = appointment_type_id
        reference.updated_at = utcnow()
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            reference = self._get_reference(session, himed_appointment_id)
            if reference is None:
                raise
            reference.status = status
            reference.updated_at = utcnow()
            session.commit()
        session.refresh(reference)
        return reference

    def _sync_reference(
        self,
        session: Session,
        *,
        reference_id: str | None,
        ghl_contact_id: str | None,
        patient_id: str,
        entity_id: str | None,
        appointment_id: str,
        appointment_date: str,
        appointment_status: str,
    ) -> dict[str, Any]:
        return self.sync.sync_appointment(
            session,
            appointment_reference_id=reference_id,
            ghl_contact_id=ghl_contact_id,
            patient_id=patient_id,
            entity_id=entity_id,
            appointment_id=appointment_id,
            appointment_date=appointment_date,
            appointment_status=appointment_status,
        )

    # --- Listar citas ---

    def list_appointments(
        self,
        session: Session,
        *,
        patient_id: str,
        patient_verification_token: str,
        ghl_contact_id: str | None,
        request_id: str,
    ) -> tuple[dict[str, Any], str]:
        verification = self.verification.authenticate_patient_token(
            session,
            patient_id=patient_id,
            token=patient_verification_token,
            ghl_contact_id=ghl_contact_id,
        )
        try:
            appointments = self.himed.citas_paciente(patient_id, forma="array")
        except Exception as exc:  # noqa: BLE001
            raise map_himed_exception(exc) from exc

        safe: list[dict[str, Any]] = []
        for appt in appointments:
            if appt.patient_id is not None and not _same_id(appt.patient_id, patient_id):
                logger.warning(
                    "himed_foreign_appointment_filtered",
                    requestId=request_id,
                    appointmentId=appt.id,
                )
                continue
            existing_reference = self._get_reference(session, appt.id)
            item = _serialize_appointment(appt)
            if self.settings.booking_profile_enabled:
                item["matchesBookingProfile"] = self._matches_booking_profile(
                    appt, existing_reference
                )
            safe.append(item)
            if appt.date and appt.time:
                self._upsert_reference(
                    session,
                    himed_appointment_id=appt.id,
                    patient_ref=verification.patient_reference,
                    entity_id=verification.patient_entity_id,
                    ghl_contact_id=ghl_contact_id,
                    status="scheduled",
                    appointment_date=appt.date,
                    start_time=appt.time,
                    location_id=None,
                    professional_id=None,
                    modality_id=None,
                    appointment_type_id=None,
                )

        return (
            {"appointments": safe, "count": len(safe)},
            "Citas del paciente consultadas correctamente.",
        )

    def _matches_booking_profile(
        self, appt: Appointment, reference: AppointmentReference | None
    ) -> bool | None:
        profile = self.settings.booking_profile
        professional_ok: bool | None
        professional_id = appt.professional_id or (
            reference.professional_id if reference else None
        )
        if professional_id:
            professional_ok = str(professional_id).strip() == profile["professionalId"]
        elif appt.professional and profile["professionalName"]:
            professional_ok = _normalize_text(appt.professional) == _normalize_text(
                profile["professionalName"]
            )
        else:
            professional_ok = None
        if professional_ok is False:
            return False

        modality_id = reference.modality_id if reference else None
        if modality_id:
            if str(modality_id).strip() != profile["modalityId"]:
                return False
        elif appt.modality and profile["modalityName"]:
            if _normalize_text(appt.modality) != _normalize_text(profile["modalityName"]):
                return False

        if reference and reference.appointment_type_id:
            if str(reference.appointment_type_id).strip() != profile["appointmentTypeId"]:
                return False

        if professional_ok is None:
            return None
        return True

    # --- Crear cita ---

    def create_appointment(
        self,
        session: Session,
        *,
        request_id: str,
        patient_id: str,
        patient_verification_token: str,
        confirmation_token: str,
        location_id: str | None,
        professional_id: str | None,
        modality_id: str | None,
        appointment_type_id: str | None,
        date: str,
        start_time: str,
        ghl_contact_id: str | None,
        idempotency_key: str | None,
    ) -> tuple[dict[str, Any], str]:
        self._guard_production_write()
        key = self._effective_idempotency_key(idempotency_key, confirmation_token)

        verification = self.verification.authenticate_patient_token(
            session,
            patient_id=patient_id,
            token=patient_verification_token,
            ghl_contact_id=ghl_contact_id,
        )
        existing = self._existing_or_none(session, key)
        if existing is not None:
            return self.operations.handle_existing(existing)

        selection = resolve_booking_selection(
            self.settings,
            location_id=location_id,
            professional_id=professional_id,
            modality_id=modality_id,
            appointment_type_id=appointment_type_id,
        )
        location_id = str(selection["locationId"])
        professional_id = str(selection["professionalId"])
        modality_id = str(selection["modalityId"])
        appointment_type_id = selection["appointmentTypeId"]

        details = create_payload_details(
            location_id=location_id,
            professional_id=professional_id,
            modality_id=modality_id,
            appointment_type_id=appointment_type_id,
            date=date,
            start_time=start_time,
        )
        self.confirmations.validate_confirmation(
            session,
            token=confirmation_token,
            operation_type=OP_CREATE,
            patient_id=patient_id,
            ghl_contact_id=ghl_contact_id,
            details=details,
        )
        try:
            self.confirmations._validate_slot_datetime(date, start_time)  # noqa: SLF001
        except AppError as exc:
            raise invalid_request(exc.message) from exc

        operation, is_new = self._claim(
            session, request_id=request_id, operation_type="appointment_create", key=key
        )
        if not is_new:
            return self.operations.handle_existing(operation)

        try:
            self.confirmations.consume_confirmation(
                session,
                token=confirmation_token,
                operation_type=OP_CREATE,
                patient_id=patient_id,
                ghl_contact_id=ghl_contact_id,
                details=details,
            )
        except AppError as exc:
            self.operations.mark_failed(
                session,
                operation,
                error_code=exc.code,
                error_message=exc.message,
            )
            raise

        if self.settings.himed_recheck_availability_on_create:
            try:
                self.availability.ensure_slot_available(
                    professional_id=professional_id,
                    location_id=location_id,
                    appointment_date=date,
                    start_time=start_time,
                    request_id=request_id,
                )
            except AppError as exc:
                self.operations.mark_failed(
                    session,
                    operation,
                    error_code=exc.code,
                    error_message=exc.message,
                )
                raise

        try:
            self._acquire_slot_lock(
                session,
                operation_id=operation.id,
                location_id=location_id,
                professional_id=professional_id,
                appointment_date=date,
                start_time=start_time,
            )
        except AppError as exc:
            self.operations.mark_failed(
                session,
                operation,
                error_code=exc.code,
                error_message=exc.message,
            )
            raise

        payload = CreateAppointmentPayload(
            patient_id=patient_id,
            location_id=location_id,
            professional_id=professional_id,
            modality_id=modality_id,
            appointment_type_id=appointment_type_id,
            date=date,
            start_time=start_time,
            parentesco_pide_cita=PARENTESCO_PACIENTE_MISMO,
            tipo=TIPO_PACIENTE,
        )

        try:
            result = self.himed.crear_cita(payload)
        except HiMedOperationFailed as exc:
            self._release_slot_lock(session, operation.id)
            message = "No fue posible agendar la cita en el horario seleccionado."
            logger.warning(
                "appointment_create_failed_himed",
                requestId=request_id,
                operationId=operation.id,
                himedMessage=exc.raw_message,
            )
            self.operations.mark_failed(
                session,
                operation,
                error_code="APPOINTMENT_CREATE_FAILED",
                error_message=message,
            )
            raise AppError("APPOINTMENT_CREATE_FAILED", message, 422) from exc
        except HiMedAuthError as exc:
            self._release_slot_lock(session, operation.id)
            self.operations.mark_failed(
                session,
                operation,
                error_code="HIMED_AUTH_ERROR",
                error_message="HiMed rechazó las credenciales de la integración.",
            )
            raise map_himed_exception(exc) from exc
        except (HiMedTimeout, HiMedUnavailable) as exc:
            data = {
                "operationId": operation.id,
                "status": "unknown",
                "reconciliationRequired": True,
                "appointmentCreated": "unknown",
            }
            message = (
                "No se pudo confirmar si HiMed creó la cita. "
                "No repitas la creación; se requiere reconciliación."
            )
            self.operations.mark_unknown(
                session,
                operation,
                error_code="OPERATION_STATUS_UNKNOWN",
                error_message=message,
                data=data,
            )
            logger.error(
                "appointment_create_unknown_state",
                requestId=request_id,
                operationId=operation.id,
                errorType=type(exc).__name__,
            )
            raise AppError(
                "OPERATION_STATUS_UNKNOWN", message, 504, data=data
            ) from exc
        except HiMedInvalidResponse as exc:
            if exc.ambiguous:
                data = {
                    "operationId": operation.id,
                    "status": "unknown",
                    "reconciliationRequired": True,
                    "appointmentCreated": "unknown",
                }
                message = (
                    "HiMed devolvió una respuesta inválida tras crear la cita. "
                    "No repitas la creación; se requiere reconciliación."
                )
                self.operations.mark_unknown(
                    session,
                    operation,
                    error_code="OPERATION_STATUS_UNKNOWN",
                    error_message=message,
                    data=data,
                )
                raise AppError("OPERATION_STATUS_UNKNOWN", message, 504, data=data) from exc
            self._release_slot_lock(session, operation.id)
            self.operations.mark_failed(
                session,
                operation,
                error_code="HIMED_INVALID_RESPONSE",
                error_message="HiMed devolvió una respuesta inválida.",
            )
            raise map_himed_exception(exc) from exc
        except Exception as exc:  # noqa: BLE001
            # Error inesperado después de invocar HiMed: no sabemos si se creó.
            data = {
                "operationId": operation.id,
                "status": "unknown",
                "reconciliationRequired": True,
                "appointmentCreated": "unknown",
            }
            self.operations.mark_unknown(
                session,
                operation,
                error_code="OPERATION_STATUS_UNKNOWN",
                error_message="Error inesperado tras invocar a HiMed.",
                data=data,
            )
            logger.exception(
                "appointment_create_unexpected_error",
                requestId=request_id,
                operationId=operation.id,
            )
            raise AppError(
                "OPERATION_STATUS_UNKNOWN",
                "No se pudo confirmar el resultado de la creación de la cita.",
                504,
                data=data,
            ) from exc

        if not result.success or not result.appointment_id:
            self._release_slot_lock(session, operation.id)
            self.operations.mark_failed(
                session,
                operation,
                error_code="APPOINTMENT_CREATE_FAILED",
                error_message="HiMed no confirmó la creación de la cita.",
            )
            raise AppError(
                "APPOINTMENT_CREATE_FAILED",
                "HiMed no confirmó la creación de la cita.",
                422,
            )

        appointment_id = result.appointment_id
        reference: AppointmentReference | None = None
        try:
            reference = self._upsert_reference(
                session,
                himed_appointment_id=appointment_id,
                patient_ref=verification.patient_reference,
                entity_id=verification.patient_entity_id,
                ghl_contact_id=ghl_contact_id,
                status="scheduled",
                appointment_date=date,
                start_time=start_time,
                location_id=location_id,
                professional_id=professional_id,
                modality_id=modality_id,
                appointment_type_id=appointment_type_id,
            )
        finally:
            self._release_slot_lock(session, operation.id)

        ghl_sync = self._sync_reference(
            session,
            reference_id=reference.id if reference else None,
            ghl_contact_id=ghl_contact_id,
            patient_id=patient_id,
            entity_id=verification.patient_entity_id,
            appointment_id=appointment_id,
            appointment_date=date,
            appointment_status="scheduled",
        )

        data: dict[str, Any] = {
            "appointmentId": appointment_id,
            "status": "scheduled",
            "date": date,
            "startTime": start_time,
            "locationId": location_id,
            "professionalId": professional_id,
            "modalityId": modality_id,
            "ghlSync": ghl_sync,
        }
        if appointment_type_id:
            data["appointmentTypeId"] = appointment_type_id

        message = "La cita fue agendada correctamente."
        self.operations.mark_completed(session, operation, data=data, message=message)
        logger.info(
            "appointment_created",
            requestId=request_id,
            operationId=operation.id,
            appointmentId=appointment_id,
            environment=self.settings.himed_env,
        )
        return data, message

    # --- Cancelar cita ---

    def cancel_appointment(
        self,
        session: Session,
        *,
        request_id: str,
        patient_id: str,
        patient_verification_token: str,
        confirmation_token: str,
        appointment_id: str,
        ghl_contact_id: str | None,
        idempotency_key: str | None,
    ) -> tuple[dict[str, Any], str]:
        self._guard_production_write()
        key = self._effective_idempotency_key(idempotency_key, confirmation_token)

        verification = self.verification.authenticate_patient_token(
            session,
            patient_id=patient_id,
            token=patient_verification_token,
            ghl_contact_id=ghl_contact_id,
        )
        existing = self._existing_or_none(session, key)
        if existing is not None:
            return self.operations.handle_existing(existing)

        details = cancel_payload_details(appointment_id=appointment_id)
        self.confirmations.validate_confirmation(
            session,
            token=confirmation_token,
            operation_type=OP_CANCEL,
            patient_id=patient_id,
            ghl_contact_id=ghl_contact_id,
            details=details,
        )

        operation, is_new = self._claim(
            session, request_id=request_id, operation_type="appointment_cancel", key=key
        )
        if not is_new:
            return self.operations.handle_existing(operation)

        try:
            self.confirmations.consume_confirmation(
                session,
                token=confirmation_token,
                operation_type=OP_CANCEL,
                patient_id=patient_id,
                ghl_contact_id=ghl_contact_id,
                details=details,
            )
        except AppError as exc:
            self.operations.mark_failed(
                session, operation, error_code=exc.code, error_message=exc.message
            )
            raise

        try:
            owned = self.confirmations._get_owned_appointment(  # noqa: SLF001
                patient_id, appointment_id
            )
        except AppError as exc:
            self.operations.mark_failed(
                session, operation, error_code=exc.code, error_message=exc.message
            )
            raise

        try:
            self.himed.cancelar_cita(appointment_id, patient_id)
        except HiMedOperationFailed as exc:
            logger.warning(
                "appointment_cancel_failed_himed",
                requestId=request_id,
                operationId=operation.id,
                appointmentId=appointment_id,
                himedMessage=exc.raw_message,
            )
            message = "HiMed no confirmó la cancelación de la cita."
            self.operations.mark_failed(
                session,
                operation,
                error_code="APPOINTMENT_CANCEL_FAILED",
                error_message=message,
            )
            raise AppError("APPOINTMENT_CANCEL_FAILED", message, 422) from exc
        except HiMedAuthError as exc:
            self.operations.mark_failed(
                session,
                operation,
                error_code="HIMED_AUTH_ERROR",
                error_message="HiMed rechazó las credenciales de la integración.",
            )
            raise map_himed_exception(exc) from exc
        except (HiMedTimeout, HiMedUnavailable) as exc:
            data = {
                "operationId": operation.id,
                "appointmentId": appointment_id,
                "status": "unknown",
                "reconciliationRequired": True,
                "appointmentCancelled": "unknown",
            }
            message = (
                "No se pudo confirmar si HiMed canceló la cita. "
                "No repitas la cancelación sin verificar el estado."
            )
            self.operations.mark_unknown(
                session,
                operation,
                error_code="OPERATION_STATUS_UNKNOWN",
                error_message=message,
                data=data,
            )
            raise AppError("OPERATION_STATUS_UNKNOWN", message, 504, data=data) from exc
        except HiMedInvalidResponse as exc:
            if exc.ambiguous:
                data = {
                    "operationId": operation.id,
                    "appointmentId": appointment_id,
                    "status": "unknown",
                    "reconciliationRequired": True,
                    "appointmentCancelled": "unknown",
                }
                message = "HiMed devolvió una respuesta inválida al cancelar la cita."
                self.operations.mark_unknown(
                    session,
                    operation,
                    error_code="OPERATION_STATUS_UNKNOWN",
                    error_message=message,
                    data=data,
                )
                raise AppError("OPERATION_STATUS_UNKNOWN", message, 504, data=data) from exc
            self.operations.mark_failed(
                session,
                operation,
                error_code="HIMED_INVALID_RESPONSE",
                error_message="HiMed devolvió una respuesta inválida.",
            )
            raise map_himed_exception(exc) from exc
        except Exception as exc:  # noqa: BLE001
            data = {
                "operationId": operation.id,
                "appointmentId": appointment_id,
                "status": "unknown",
                "reconciliationRequired": True,
                "appointmentCancelled": "unknown",
            }
            self.operations.mark_unknown(
                session,
                operation,
                error_code="OPERATION_STATUS_UNKNOWN",
                error_message="Error inesperado tras invocar a HiMed.",
                data=data,
            )
            raise AppError(
                "OPERATION_STATUS_UNKNOWN",
                "No se pudo confirmar el resultado de la cancelación.",
                504,
                data=data,
            ) from exc

        reference = self._upsert_reference(
            session,
            himed_appointment_id=appointment_id,
            patient_ref=verification.patient_reference,
            entity_id=verification.patient_entity_id,
            ghl_contact_id=ghl_contact_id,
            status="cancelled",
            appointment_date=owned.date or "",
            start_time=owned.time or "",
            location_id=None,
            professional_id=None,
            modality_id=None,
            appointment_type_id=None,
        )
        ghl_sync = self._sync_reference(
            session,
            reference_id=reference.id,
            ghl_contact_id=ghl_contact_id,
            patient_id=patient_id,
            entity_id=verification.patient_entity_id,
            appointment_id=appointment_id,
            appointment_date=owned.date or reference.appointment_date or "",
            appointment_status="cancelled",
        )
        data = {
            "appointmentId": appointment_id,
            "status": "cancelled",
            "ghlSync": ghl_sync,
        }
        message = "La cita fue cancelada correctamente."
        self.operations.mark_completed(session, operation, data=data, message=message)
        logger.info(
            "appointment_cancelled",
            requestId=request_id,
            operationId=operation.id,
            appointmentId=appointment_id,
        )
        return data, message

    # --- Reagendar cita (operación compuesta) ---

    def reschedule_appointment(
        self,
        session: Session,
        *,
        request_id: str,
        patient_id: str,
        patient_verification_token: str,
        confirmation_token: str,
        appointment_id: str,
        location_id: str | None,
        professional_id: str | None,
        modality_id: str | None,
        appointment_type_id: str | None,
        date: str,
        start_time: str,
        ghl_contact_id: str | None,
        idempotency_key: str | None,
    ) -> tuple[dict[str, Any], str]:
        self._guard_production_write()
        key = self._effective_idempotency_key(idempotency_key, confirmation_token)

        verification = self.verification.authenticate_patient_token(
            session,
            patient_id=patient_id,
            token=patient_verification_token,
            ghl_contact_id=ghl_contact_id,
        )
        existing = self._existing_or_none(session, key)
        if existing is not None:
            return self.operations.handle_existing(existing)

        selection = resolve_booking_selection(
            self.settings,
            location_id=location_id,
            professional_id=professional_id,
            modality_id=modality_id,
            appointment_type_id=appointment_type_id,
        )
        location_id = str(selection["locationId"])
        professional_id = str(selection["professionalId"])
        modality_id = str(selection["modalityId"])
        appointment_type_id = selection["appointmentTypeId"]

        details = reschedule_payload_details(
            appointment_id=appointment_id,
            location_id=location_id,
            professional_id=professional_id,
            modality_id=modality_id,
            appointment_type_id=appointment_type_id,
            date=date,
            start_time=start_time,
        )
        self.confirmations.validate_confirmation(
            session,
            token=confirmation_token,
            operation_type=OP_RESCHEDULE,
            patient_id=patient_id,
            ghl_contact_id=ghl_contact_id,
            details=details,
        )
        try:
            self.confirmations._validate_slot_datetime(date, start_time)  # noqa: SLF001
        except AppError as exc:
            raise invalid_request(exc.message) from exc

        operation, is_new = self._claim(
            session, request_id=request_id, operation_type="appointment_reschedule", key=key
        )
        if not is_new:
            return self.operations.handle_existing(operation)

        try:
            self.confirmations.consume_confirmation(
                session,
                token=confirmation_token,
                operation_type=OP_RESCHEDULE,
                patient_id=patient_id,
                ghl_contact_id=ghl_contact_id,
                details=details,
            )
        except AppError as exc:
            self.operations.mark_failed(
                session, operation, error_code=exc.code, error_message=exc.message
            )
            raise

        try:
            old_appointment = self.confirmations._get_owned_appointment(  # noqa: SLF001
                patient_id, appointment_id
            )
        except AppError as exc:
            self.operations.mark_failed(
                session, operation, error_code=exc.code, error_message=exc.message
            )
            raise

        if self.settings.himed_recheck_availability_on_create:
            try:
                self.availability.ensure_slot_available(
                    professional_id=professional_id,
                    location_id=location_id,
                    appointment_date=date,
                    start_time=start_time,
                    request_id=request_id,
                )
            except AppError as exc:
                self.operations.mark_failed(
                    session, operation, error_code=exc.code, error_message=exc.message
                )
                raise

        try:
            self._acquire_slot_lock(
                session,
                operation_id=operation.id,
                location_id=location_id,
                professional_id=professional_id,
                appointment_date=date,
                start_time=start_time,
            )
        except AppError as exc:
            self.operations.mark_failed(
                session, operation, error_code=exc.code, error_message=exc.message
            )
            raise

        reschedule = RescheduleOperation(
            old_appointment_id=appointment_id,
            patient_reference=verification.patient_reference,
            patient_entity_id=verification.patient_entity_id,
            ghl_contact_id=ghl_contact_id,
            appointment_date=date,
            start_time=start_time,
            location_id=location_id,
            professional_id=professional_id,
            modality_id=modality_id,
            appointment_type_id=appointment_type_id,
            status="pending",
        )
        session.add(reschedule)
        session.commit()
        session.refresh(reschedule)

        payload = CreateAppointmentPayload(
            patient_id=patient_id,
            location_id=location_id,
            professional_id=professional_id,
            modality_id=modality_id,
            appointment_type_id=appointment_type_id,
            date=date,
            start_time=start_time,
            parentesco_pide_cita=PARENTESCO_PACIENTE_MISMO,
            tipo=TIPO_PACIENTE,
        )

        try:
            create_result = self.himed.crear_cita(payload)
        except HiMedOperationFailed as exc:
            self._release_slot_lock(session, operation.id)
            reschedule.status = "failed"
            reschedule.error_code = "APPOINTMENT_CREATE_FAILED"
            reschedule.updated_at = utcnow()
            session.commit()
            message = "No fue posible crear la nueva cita. La cita anterior se conserva."
            self.operations.mark_failed(
                session,
                operation,
                error_code="APPOINTMENT_CREATE_FAILED",
                error_message=message,
                data={
                    "rescheduleOperationId": reschedule.id,
                    "previousAppointmentId": appointment_id,
                    "previousAppointmentPreserved": True,
                },
            )
            logger.warning(
                "reschedule_create_failed_himed",
                requestId=request_id,
                rescheduleOperationId=reschedule.id,
                himedMessage=exc.raw_message,
            )
            raise AppError(
                "APPOINTMENT_CREATE_FAILED",
                message,
                422,
                data={
                    "rescheduleOperationId": reschedule.id,
                    "previousAppointmentId": appointment_id,
                    "previousAppointmentPreserved": True,
                },
            ) from exc
        except HiMedAuthError as exc:
            self._release_slot_lock(session, operation.id)
            reschedule.status = "failed"
            reschedule.error_code = "HIMED_AUTH_ERROR"
            reschedule.updated_at = utcnow()
            session.commit()
            self.operations.mark_failed(
                session,
                operation,
                error_code="HIMED_AUTH_ERROR",
                error_message="HiMed rechazó las credenciales de la integración.",
                data={
                    "rescheduleOperationId": reschedule.id,
                    "previousAppointmentId": appointment_id,
                    "previousAppointmentPreserved": True,
                },
            )
            raise map_himed_exception(exc) from exc
        except (HiMedTimeout, HiMedUnavailable, HiMedInvalidResponse) as exc:
            ambiguous = not isinstance(exc, HiMedInvalidResponse) or exc.ambiguous
            reschedule.status = "create_unknown" if ambiguous else "failed"
            reschedule.error_code = (
                "OPERATION_STATUS_UNKNOWN" if ambiguous else "HIMED_INVALID_RESPONSE"
            )
            reschedule.updated_at = utcnow()
            session.commit()
            if not ambiguous:
                self._release_slot_lock(session, operation.id)
                self.operations.mark_failed(
                    session,
                    operation,
                    error_code="HIMED_INVALID_RESPONSE",
                    error_message="HiMed devolvió una respuesta inválida.",
                    data={
                        "rescheduleOperationId": reschedule.id,
                        "previousAppointmentId": appointment_id,
                        "previousAppointmentPreserved": True,
                    },
                )
                raise map_himed_exception(exc) from exc
            data = {
                "operationId": operation.id,
                "rescheduleOperationId": reschedule.id,
                "previousAppointmentId": appointment_id,
                "newAppointmentId": None,
                "status": "unknown",
                "previousAppointmentPreserved": True,
                "reconciliationRequired": True,
            }
            message = (
                "No se pudo confirmar si se creó la nueva cita. La cita anterior no fue cancelada. "
                "Se requiere reconciliación."
            )
            self.operations.mark_unknown(
                session,
                operation,
                error_code="OPERATION_STATUS_UNKNOWN",
                error_message=message,
                data=data,
            )
            logger.error(
                "reschedule_create_unknown_state",
                requestId=request_id,
                rescheduleOperationId=reschedule.id,
                errorType=type(exc).__name__,
            )
            raise AppError("OPERATION_STATUS_UNKNOWN", message, 504, data=data) from exc
        except Exception as exc:  # noqa: BLE001
            reschedule.status = "create_unknown"
            reschedule.error_code = "OPERATION_STATUS_UNKNOWN"
            reschedule.updated_at = utcnow()
            session.commit()
            data = {
                "operationId": operation.id,
                "rescheduleOperationId": reschedule.id,
                "previousAppointmentId": appointment_id,
                "newAppointmentId": None,
                "status": "unknown",
                "previousAppointmentPreserved": True,
                "reconciliationRequired": True,
            }
            message = "No se pudo confirmar el resultado de la creación de la nueva cita."
            self.operations.mark_unknown(
                session,
                operation,
                error_code="OPERATION_STATUS_UNKNOWN",
                error_message=message,
                data=data,
            )
            raise AppError("OPERATION_STATUS_UNKNOWN", message, 504, data=data) from exc

        if not create_result.success or not create_result.appointment_id:
            self._release_slot_lock(session, operation.id)
            reschedule.status = "failed"
            reschedule.error_code = "APPOINTMENT_CREATE_FAILED"
            reschedule.updated_at = utcnow()
            session.commit()
            message = "HiMed no confirmó la creación de la nueva cita. La cita anterior se conserva."
            self.operations.mark_failed(
                session,
                operation,
                error_code="APPOINTMENT_CREATE_FAILED",
                error_message=message,
                data={
                    "rescheduleOperationId": reschedule.id,
                    "previousAppointmentId": appointment_id,
                    "previousAppointmentPreserved": True,
                },
            )
            raise AppError(
                "APPOINTMENT_CREATE_FAILED",
                message,
                422,
                data={
                    "rescheduleOperationId": reschedule.id,
                    "previousAppointmentId": appointment_id,
                    "previousAppointmentPreserved": True,
                },
            )

        new_appointment_id = create_result.appointment_id
        new_reference = self._upsert_reference(
            session,
            himed_appointment_id=new_appointment_id,
            patient_ref=verification.patient_reference,
            entity_id=verification.patient_entity_id,
            ghl_contact_id=ghl_contact_id,
            status="scheduled",
            appointment_date=date,
            start_time=start_time,
            location_id=location_id,
            professional_id=professional_id,
            modality_id=modality_id,
            appointment_type_id=appointment_type_id,
        )
        reschedule.new_appointment_id = new_appointment_id
        reschedule.status = "created_pending_cancel"
        reschedule.updated_at = utcnow()
        session.commit()
        self._release_slot_lock(session, operation.id)

        try:
            self.himed.cancelar_cita(appointment_id, patient_id)
            cancel_ok = True
            cancel_error: Exception | None = None
        except Exception as exc:  # noqa: BLE001
            cancel_ok = False
            cancel_error = exc

        if not cancel_ok:
            reschedule.status = "partially_completed"
            reschedule.error_code = "RESCHEDULE_PARTIALLY_COMPLETED"
            reschedule.updated_at = utcnow()
            session.commit()
            data = {
                "operationId": operation.id,
                "rescheduleOperationId": reschedule.id,
                "previousAppointmentId": appointment_id,
                "newAppointmentId": new_appointment_id,
                "status": "partially_completed",
                "previousAppointmentCancellationConfirmed": False,
                "newAppointmentStatus": "scheduled",
                "requiresManualReview": True,
                "reconcileEndpoint": f"/api/v1/reschedules/{reschedule.id}/reconcile",
            }
            message = (
                "La nueva cita fue creada, pero no se pudo confirmar la cancelación de la cita anterior. "
                "No informes al paciente que el reagendamiento se completó. Se requiere revisión del equipo."
            )
            self.operations.mark_partially_completed(
                session,
                operation,
                error_code="RESCHEDULE_PARTIALLY_COMPLETED",
                error_message=message,
                data=data,
            )
            logger.error(
                "reschedule_partially_completed",
                requestId=request_id,
                rescheduleOperationId=reschedule.id,
                previousAppointmentId=appointment_id,
                newAppointmentId=new_appointment_id,
                errorType=type(cancel_error).__name__ if cancel_error else None,
                alert="MANUAL_REVIEW_REQUIRED",
            )
            raise AppError(
                "RESCHEDULE_PARTIALLY_COMPLETED", message, 409, data=data
            ) from cancel_error

        old_reference = self._upsert_reference(
            session,
            himed_appointment_id=appointment_id,
            patient_ref=verification.patient_reference,
            entity_id=verification.patient_entity_id,
            ghl_contact_id=ghl_contact_id,
            status="cancelled",
            appointment_date=old_appointment.date or "",
            start_time=old_appointment.time or "",
            location_id=None,
            professional_id=None,
            modality_id=None,
            appointment_type_id=None,
        )
        reschedule.status = "completed"
        reschedule.error_code = None
        reschedule.updated_at = utcnow()
        session.commit()
        _ = old_reference

        ghl_sync = self._sync_reference(
            session,
            reference_id=new_reference.id,
            ghl_contact_id=ghl_contact_id,
            patient_id=patient_id,
            entity_id=verification.patient_entity_id,
            appointment_id=new_appointment_id,
            appointment_date=date,
            appointment_status="scheduled",
        )
        data = {
            "previousAppointmentId": appointment_id,
            "newAppointmentId": new_appointment_id,
            "status": "rescheduled",
            "date": date,
            "startTime": start_time,
            "locationId": location_id,
            "professionalId": professional_id,
            "modalityId": modality_id,
            "rescheduleOperationId": reschedule.id,
            "ghlSync": ghl_sync,
        }
        if appointment_type_id:
            data["appointmentTypeId"] = appointment_type_id
        message = "La cita fue reagendada correctamente."
        self.operations.mark_completed(session, operation, data=data, message=message)
        logger.info(
            "appointment_rescheduled",
            requestId=request_id,
            operationId=operation.id,
            rescheduleOperationId=reschedule.id,
            previousAppointmentId=appointment_id,
            newAppointmentId=new_appointment_id,
        )
        return data, message

    # --- Reconciliación de reagendamiento ---

    def reconcile_reschedule(
        self,
        session: Session,
        *,
        reschedule_operation_id: str,
        patient_id: str,
        request_id: str,
    ) -> tuple[dict[str, Any], str]:
        reschedule = session.get(RescheduleOperation, reschedule_operation_id)
        if reschedule is None:
            raise AppError("NOT_FOUND", "Operación de reagendamiento no encontrada.", 404)
        expected_ref = patient_reference(patient_id, self.settings.reference_hash_secret)
        if expected_ref != reschedule.patient_reference:
            raise AppError("NOT_FOUND", "Operación de reagendamiento no encontrada.", 404)

        if reschedule.status == "completed":
            return (
                {
                    "rescheduleOperationId": reschedule.id,
                    "previousAppointmentId": reschedule.old_appointment_id,
                    "newAppointmentId": reschedule.new_appointment_id,
                    "status": "completed",
                },
                "El reagendamiento ya estaba completado.",
            )

        try:
            active = self.himed.citas_paciente(patient_id, forma="array")
        except Exception as exc:  # noqa: BLE001
            raise map_himed_exception(exc) from exc
        active_by_id = {appt.id: appt for appt in active if appt.patient_id is None or _same_id(appt.patient_id, patient_id)}

        old_id = reschedule.old_appointment_id
        new_id = reschedule.new_appointment_id
        if new_id is None:
            candidates = [
                appt
                for appt in active_by_id.values()
                if appt.date == reschedule.appointment_date
                and appt.time == reschedule.start_time
                and appt.id != old_id
            ]
            if len(candidates) == 1:
                new_id = candidates[0].id
                reschedule.new_appointment_id = new_id
                reschedule.updated_at = utcnow()
                session.commit()
            else:
                reschedule.status = "failed"
                reschedule.error_code = "APPOINTMENT_CREATE_NOT_CONFIRMED"
                reschedule.updated_at = utcnow()
                session.commit()
                data = {
                    "rescheduleOperationId": reschedule.id,
                    "previousAppointmentId": old_id,
                    "newAppointmentId": None,
                    "status": "failed",
                    "previousAppointmentPreserved": old_id in active_by_id,
                    "requiresManualReview": True,
                }
                raise AppError(
                    "APPOINTMENT_CREATE_FAILED",
                    "No se encontró la nueva cita en HiMed. La cita anterior se conserva.",
                    422,
                    data=data,
                )

        new_active = new_id in active_by_id
        old_active = old_id in active_by_id

        if not new_active:
            reschedule.status = "partially_completed"
            reschedule.error_code = "NEW_APPOINTMENT_NOT_ACTIVE"
            reschedule.updated_at = utcnow()
            session.commit()
            data = {
                "rescheduleOperationId": reschedule.id,
                "previousAppointmentId": old_id,
                "newAppointmentId": new_id,
                "status": "requires_manual_review",
                "newAppointmentActive": False,
                "previousAppointmentActive": old_active,
                "requiresManualReview": True,
            }
            raise AppError(
                "RESCHEDULE_PARTIALLY_COMPLETED",
                "La nueva cita no está activa en HiMed. Se requiere revisión del equipo.",
                409,
                data=data,
            )

        if old_active:
            try:
                self.himed.cancelar_cita(old_id, patient_id)
            except Exception as exc:  # noqa: BLE001
                reschedule.status = "partially_completed"
                reschedule.error_code = "RESCHEDULE_PARTIALLY_COMPLETED"
                reschedule.updated_at = utcnow()
                session.commit()
                data = {
                    "rescheduleOperationId": reschedule.id,
                    "previousAppointmentId": old_id,
                    "newAppointmentId": new_id,
                    "status": "partially_completed",
                    "previousAppointmentCancellationConfirmed": False,
                    "newAppointmentStatus": "scheduled",
                    "requiresManualReview": True,
                }
                logger.error(
                    "reschedule_reconcile_cancel_failed",
                    requestId=request_id,
                    rescheduleOperationId=reschedule.id,
                    errorType=type(exc).__name__,
                )
                raise AppError(
                    "RESCHEDULE_PARTIALLY_COMPLETED",
                    "No fue posible cancelar la cita anterior durante la reconciliación.",
                    409,
                    data=data,
                ) from exc

        entity_id = reschedule.patient_entity_id
        _ = self._upsert_reference(
            session,
            himed_appointment_id=old_id,
            patient_ref=reschedule.patient_reference,
            entity_id=entity_id,
            ghl_contact_id=reschedule.ghl_contact_id,
            status="cancelled",
            appointment_date="",
            start_time="",
            location_id=None,
            professional_id=None,
            modality_id=None,
            appointment_type_id=None,
        )
        new_reference = self._upsert_reference(
            session,
            himed_appointment_id=new_id,
            patient_ref=reschedule.patient_reference,
            entity_id=entity_id,
            ghl_contact_id=reschedule.ghl_contact_id,
            status="scheduled",
            appointment_date=reschedule.appointment_date,
            start_time=reschedule.start_time,
            location_id=reschedule.location_id,
            professional_id=reschedule.professional_id,
            modality_id=reschedule.modality_id,
            appointment_type_id=reschedule.appointment_type_id,
        )
        reschedule.status = "completed"
        reschedule.error_code = None
        reschedule.updated_at = utcnow()
        session.commit()

        ghl_sync = self._sync_reference(
            session,
            reference_id=new_reference.id,
            ghl_contact_id=reschedule.ghl_contact_id,
            patient_id=patient_id,
            entity_id=entity_id,
            appointment_id=new_id,
            appointment_date=reschedule.appointment_date,
            appointment_status="scheduled",
        )
        data = {
            "rescheduleOperationId": reschedule.id,
            "previousAppointmentId": old_id,
            "newAppointmentId": new_id,
            "status": "completed",
            "ghlSync": ghl_sync,
        }
        logger.info(
            "reschedule_reconciled",
            requestId=request_id,
            rescheduleOperationId=reschedule.id,
        )
        return data, "Reagendamiento reconciliado y completado correctamente."

    # --- Estado de operación ---

    def get_operation_status(
        self, session: Session, *, request_id_or_operation_id: str
    ) -> tuple[dict[str, Any], str]:
        operation = self.operations.get_by_id(session, request_id_or_operation_id)
        if operation is None:
            operation = self.operations.get_by_request_id(session, request_id_or_operation_id)
        if operation is None:
            raise AppError("NOT_FOUND", "Operación no encontrada.", 404)
        data: dict[str, Any] = {
            "operationId": operation.id,
            "requestId": operation.request_id,
            "operationType": operation.operation_type,
            "status": operation.status,
            "errorCode": operation.error_code,
            "environment": operation.environment,
            "createdAt": iso_utc(operation.created_at),
            "updatedAt": iso_utc(operation.updated_at),
        }
        if operation.status == "completed" and operation.result_json:
            data["result"] = operation.result_json.get("data")
        elif operation.result_json:
            data["result"] = operation.result_json.get("data")
        return data, "Estado de la operación consultado correctamente."
