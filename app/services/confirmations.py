"""Sesiones de confirmación explícita vinculadas a paciente, operación y datos.

El token de confirmación es emitido por el backend, de un solo uso, con
expiración y alcance limitado al hash exacto de la operación solicitada.
"""

from __future__ import annotations

import hmac
import json
from datetime import timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.dates import iso_utc, parse_iso_date, parse_time, today_local, utcnow
from app.core.errors import (
    appointment_not_found,
    confirmation_required,
    invalid_request,
)
from app.core.logging import get_logger
from app.core.security import (
    constant_time_equals,
    generate_token,
    hash_payload,
    hash_token,
    patient_reference,
)
from app.db.models import ConfirmationSession
from app.integrations.himed.types import HiMedClientProtocol
from app.services.availability import AvailabilityService
from app.services.booking_profile import resolve_booking_selection
from app.services.errors import map_himed_exception
from app.services.verification import VerificationService

logger = get_logger("services.confirmations")

OP_CREATE = "create_appointment"
OP_CANCEL = "cancel_appointment"
OP_RESCHEDULE = "reschedule_appointment"


def create_payload_details(
    *,
    location_id: str,
    professional_id: str,
    modality_id: str,
    appointment_type_id: str | None,
    date: str,
    start_time: str,
) -> dict[str, Any]:
    return {
        "locationId": location_id,
        "professionalId": professional_id,
        "modalityId": modality_id,
        "appointmentTypeId": appointment_type_id,
        "date": date,
        "startTime": start_time,
    }


def cancel_payload_details(*, appointment_id: str) -> dict[str, Any]:
    return {"appointmentId": appointment_id}


def reschedule_payload_details(
    *,
    appointment_id: str,
    location_id: str,
    professional_id: str,
    modality_id: str,
    appointment_type_id: str | None,
    date: str,
    start_time: str,
) -> dict[str, Any]:
    return {
        "previousAppointmentId": appointment_id,
        "locationId": location_id,
        "professionalId": professional_id,
        "modalityId": modality_id,
        "appointmentTypeId": appointment_type_id,
        "date": date,
        "startTime": start_time,
    }


def compute_payload_hash(
    settings: Settings,
    *,
    operation_type: str,
    patient_id: str,
    ghl_contact_id: str | None,
    details: dict[str, Any],
) -> str:
    canonical = {
        "operation": operation_type,
        "patientReference": patient_reference(patient_id, settings.reference_hash_secret),
        "ghlContactId": ghl_contact_id,
        **details,
    }
    serialized = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hash_payload(serialized)


class ConfirmationService:
    def __init__(
        self,
        settings: Settings,
        himed: HiMedClientProtocol,
        verification: VerificationService,
        availability: AvailabilityService,
    ) -> None:
        self.settings = settings
        self.himed = himed
        self.verification = verification
        self.availability = availability

    # --- Validaciones auxiliares ---

    def _validate_slot_datetime(self, date: str, start_time: str) -> None:
        try:
            parsed_date = parse_iso_date(date)
            parse_time(start_time)
        except ValueError as exc:
            raise invalid_request(str(exc)) from exc
        if parsed_date < today_local(self.settings.timezone):
            raise invalid_request("La fecha de la cita no puede ser anterior a la fecha actual.")

    def _get_owned_appointment(self, patient_id: str, appointment_id: str) -> Any:
        try:
            appointments = self.himed.citas_paciente(patient_id, forma="array")
        except Exception as exc:  # noqa: BLE001
            raise map_himed_exception(exc) from exc
        for appointment in appointments:
            if appointment.id != str(appointment_id):
                continue
            if appointment.patient_id is not None and str(appointment.patient_id) != str(patient_id):
                break
            return appointment
        raise appointment_not_found()

    def _issue(
        self,
        session: Session,
        *,
        operation_type: str,
        patient_id: str,
        ghl_contact_id: str | None,
        details: dict[str, Any],
        summary: str,
    ) -> dict:
        token = generate_token()
        now = utcnow()
        expires_at = now + timedelta(seconds=self.settings.confirmation_ttl_seconds)
        record = ConfirmationSession(
            patient_reference=patient_reference(patient_id, self.settings.reference_hash_secret),
            operation_type=operation_type,
            payload_hash=compute_payload_hash(
                self.settings,
                operation_type=operation_type,
                patient_id=patient_id,
                ghl_contact_id=ghl_contact_id,
                details=details,
            ),
            ghl_contact_id=ghl_contact_id,
            status="issued",
            token_hash=hash_token(token),
            summary=summary,
            expires_at=expires_at,
        )
        session.add(record)
        session.commit()
        return {
            "confirmationToken": token,
            "operation": operation_type,
            "expiresAt": iso_utc(expires_at),
            "summary": summary,
            "requiresPatientConfirmation": True,
            "instructions": (
                "Lee el resumen al paciente y solicita confirmación explícita. "
                "Solo si el paciente confirma, ejecuta la operación con este confirmationToken."
            ),
        }

    # --- Creación de confirmaciones ---

    def create_appointment_confirmation(
        self,
        session: Session,
        *,
        patient_id: str,
        patient_verification_token: str,
        ghl_contact_id: str | None,
        location_id: str | None,
        professional_id: str | None,
        modality_id: str | None,
        appointment_type_id: str | None,
        date: str,
        start_time: str,
        request_id: str,
    ) -> dict:
        self.verification.authenticate_patient_token(
            session,
            patient_id=patient_id,
            token=patient_verification_token,
            ghl_contact_id=ghl_contact_id,
        )
        selection = resolve_booking_selection(
            self.settings,
            location_id=location_id,
            professional_id=professional_id,
            modality_id=modality_id,
            appointment_type_id=appointment_type_id,
        )
        resolved_location = str(selection["locationId"])
        resolved_professional = str(selection["professionalId"])
        resolved_modality = str(selection["modalityId"])
        resolved_type = selection["appointmentTypeId"]
        self._validate_slot_datetime(date, start_time)
        self.availability.ensure_slot_available(
            professional_id=resolved_professional,
            location_id=resolved_location,
            appointment_date=date,
            start_time=start_time,
            request_id=request_id,
        )
        details = create_payload_details(
            location_id=resolved_location,
            professional_id=resolved_professional,
            modality_id=resolved_modality,
            appointment_type_id=resolved_type,
            date=date,
            start_time=start_time,
        )
        summary = (
            f"Agendar cita el {date} a las {start_time} en la sede {selection['locationLabel']} "
            f"con el profesional {selection['professionalLabel']}, modalidad {selection['modalityLabel']}"
            + (
                f", tipo de cita {selection['appointmentTypeLabel']}"
                if resolved_type
                else ""
            )
            + "."
        )
        data = self._issue(
            session,
            operation_type=OP_CREATE,
            patient_id=patient_id,
            ghl_contact_id=ghl_contact_id,
            details=details,
            summary=summary,
        )
        logger.info(
            "confirmation_issued",
            requestId=request_id,
            operation=OP_CREATE,
            date=date,
            startTime=start_time,
            summary=summary,
            locationId=resolved_location,
            professionalId=resolved_professional,
            modalityId=resolved_modality,
            appointmentTypeId=resolved_type,
        )
        return data

    def create_cancel_confirmation(
        self,
        session: Session,
        *,
        patient_id: str,
        patient_verification_token: str,
        ghl_contact_id: str | None,
        appointment_id: str,
        request_id: str,
    ) -> dict:
        self.verification.authenticate_patient_token(
            session,
            patient_id=patient_id,
            token=patient_verification_token,
            ghl_contact_id=ghl_contact_id,
        )
        appointment = self._get_owned_appointment(patient_id, appointment_id)
        details = cancel_payload_details(appointment_id=appointment_id)
        summary = (
            f"Cancelar la cita {appointment_id}"
            + (f" del {appointment.date} a las {appointment.time}" if appointment.date else "")
            + "."
        )
        data = self._issue(
            session,
            operation_type=OP_CANCEL,
            patient_id=patient_id,
            ghl_contact_id=ghl_contact_id,
            details=details,
            summary=summary,
        )
        logger.info("confirmation_issued", requestId=request_id, operation=OP_CANCEL)
        return data

    def create_reschedule_confirmation(
        self,
        session: Session,
        *,
        patient_id: str,
        patient_verification_token: str,
        ghl_contact_id: str | None,
        appointment_id: str,
        location_id: str | None,
        professional_id: str | None,
        modality_id: str | None,
        appointment_type_id: str | None,
        date: str,
        start_time: str,
        request_id: str,
    ) -> dict:
        self.verification.authenticate_patient_token(
            session,
            patient_id=patient_id,
            token=patient_verification_token,
            ghl_contact_id=ghl_contact_id,
        )
        self._get_owned_appointment(patient_id, appointment_id)
        selection = resolve_booking_selection(
            self.settings,
            location_id=location_id,
            professional_id=professional_id,
            modality_id=modality_id,
            appointment_type_id=appointment_type_id,
        )
        resolved_location = str(selection["locationId"])
        resolved_professional = str(selection["professionalId"])
        resolved_modality = str(selection["modalityId"])
        resolved_type = selection["appointmentTypeId"]
        self._validate_slot_datetime(date, start_time)
        self.availability.ensure_slot_available(
            professional_id=resolved_professional,
            location_id=resolved_location,
            appointment_date=date,
            start_time=start_time,
            request_id=request_id,
        )
        details = reschedule_payload_details(
            appointment_id=appointment_id,
            location_id=resolved_location,
            professional_id=resolved_professional,
            modality_id=resolved_modality,
            appointment_type_id=resolved_type,
            date=date,
            start_time=start_time,
        )
        summary = (
            f"Reagendar la cita {appointment_id} al {date} a las {start_time} en la sede "
            f"{selection['locationLabel']} con el profesional {selection['professionalLabel']}, "
            f"modalidad {selection['modalityLabel']}"
            + (
                f", tipo de cita {selection['appointmentTypeLabel']}"
                if resolved_type
                else ""
            )
            + "."
        )
        data = self._issue(
            session,
            operation_type=OP_RESCHEDULE,
            patient_id=patient_id,
            ghl_contact_id=ghl_contact_id,
            details=details,
            summary=summary,
        )
        logger.info(
            "confirmation_issued",
            requestId=request_id,
            operation=OP_RESCHEDULE,
            date=date,
            startTime=start_time,
            summary=summary,
            locationId=resolved_location,
            professionalId=resolved_professional,
            modalityId=resolved_modality,
            appointmentTypeId=resolved_type,
        )
        return data

    # --- Validación / consumo ---

    def validate_confirmation(
        self,
        session: Session,
        *,
        token: str,
        operation_type: str,
        patient_id: str,
        ghl_contact_id: str | None,
        details: dict[str, Any],
    ) -> ConfirmationSession:
        record = session.scalar(
            select(ConfirmationSession).where(ConfirmationSession.token_hash == hash_token(token))
        )
        if record is None:
            raise confirmation_required("Token de confirmación inválido.")

        now = utcnow()
        if record.status == "consumed":
            raise confirmation_required("El token de confirmación ya fue utilizado.")
        if record.status == "expired" or now > record.expires_at:
            if record.status == "issued":
                record.status = "expired"
                record.updated_at = now
                session.commit()
            raise confirmation_required("El token de confirmación expiró.")
        if record.status != "issued":
            raise confirmation_required("Token de confirmación no válido.")

        if record.operation_type != operation_type:
            raise confirmation_required("La confirmación no corresponde a esta operación.")

        expected_ref = patient_reference(patient_id, self.settings.reference_hash_secret)
        if not constant_time_equals(expected_ref, record.patient_reference):
            raise confirmation_required("La confirmación no corresponde a este paciente.")

        if (
            record.ghl_contact_id
            and ghl_contact_id
            and record.ghl_contact_id != ghl_contact_id
        ):
            raise confirmation_required("La confirmación no corresponde a este contacto.")

        # El hash usa el contacto guardado al preparar la confirmación. Así la
        # ejecución funciona aunque el agente omita ghl_contact_id al ejecutar;
        # si envía un contacto distinto, el chequeo anterior lo rechaza.
        expected_hash = compute_payload_hash(
            self.settings,
            operation_type=operation_type,
            patient_id=patient_id,
            ghl_contact_id=record.ghl_contact_id,
            details=details,
        )
        if not hmac.compare_digest(expected_hash, record.payload_hash):
            raise confirmation_required(
                "La confirmación no coincide con los datos de la operación solicitada."
            )

        return record

    def consume_confirmation(
        self,
        session: Session,
        *,
        token: str,
        operation_type: str,
        patient_id: str,
        ghl_contact_id: str | None,
        details: dict[str, Any],
    ) -> ConfirmationSession:
        record = self.validate_confirmation(
            session,
            token=token,
            operation_type=operation_type,
            patient_id=patient_id,
            ghl_contact_id=ghl_contact_id,
            details=details,
        )
        now = utcnow()
        result = session.execute(
            update(ConfirmationSession)
            .where(
                ConfirmationSession.id == record.id,
                ConfirmationSession.status == "issued",
                ConfirmationSession.expires_at > now,
            )
            .values(status="consumed", consumed_at=now, updated_at=now)
        )
        session.commit()
        if result.rowcount != 1:
            raise confirmation_required(
                "El token de confirmación ya fue utilizado o expiró."
            )
        session.refresh(record)
        return record
