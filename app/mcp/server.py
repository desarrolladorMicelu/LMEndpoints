"""Servidor MCP (Model Context Protocol) que expone las mismas operaciones del backend.

Transportes:
- stdio: `python -m app.mcp.server` (proceso local confiable)
- HTTP streamable: montado en `/mcp` del mismo servicio FastAPI (protegido con X-API-Key)
"""

from __future__ import annotations

import re
import time
import uuid
from datetime import datetime
from typing import Any

from mcp.server.mcpserver import MCPServer
from pydantic import ValidationError

from app.api.schemas import (
    CancelAppointmentRequest,
    CancelConfirmationRequest,
    CreateAppointmentRequest,
    CreateConfirmationRequest,
    ListAppointmentsRequest,
    ReconcileRescheduleRequest,
    RescheduleAppointmentRequest,
    RescheduleConfirmationRequest,
    ValidatePatientRequest,
    VerifyPatientRequest,
)
from app.container import Container
from app.core.errors import AppError, error_payload, invalid_request
from app.core.logging import get_logger

logger = get_logger("mcp")

ID_PATTERN = re.compile(r"^[A-Za-z0-9_.:\-]{1,64}$")

INSTRUCTIONS = """
Integración LM Dermatológica <-> HiMed. Flujo obligatorio para agendar:
1. validate_patient(patient_id): si existe, devuelve verificationSessionId.
2. Pide al paciente su NOMBRE COMPLETO (no reveles el nombre registrado) y llama verify_patient.
   Guarda patientVerificationToken; no lo muestres en la conversación.
3. check_availability: si el backend tiene perfil fijo de agendamiento configurado, llama
   sin professional_id/location_id y sin fechas (usa el perfil configurado y los próximos
   14 días). Si el perfil no está configurado, obtén los IDs con get_booking_catalog y
   envíalos; las fechas van en YYYY-MM-DD (rango máximo 2 meses).
4. El paciente elige un horario. Llama request_appointment_confirmation con date y start_time
   (y los IDs solo si el perfil no está configurado). Lee el resumen al paciente y solicita
   confirmación explícita.
5. Solo tras confirmación explícita llama create_appointment con confirmationToken (y los
   mismos IDs solo si el perfil no está configurado).
6. Informa éxito únicamente si la respuesta tiene success=true.
Consultar citas: list_appointments. Cancelar: request_cancellation_confirmation -> cancel_appointment.
Reagendar: request_reschedule_confirmation -> reschedule_appointment.
Si recibes handoffRequired=true, PATIENT_VERIFICATION_REQUIRED, OPERATION_STATUS_UNKNOWN o
RESCHEDULE_PARTIALLY_COMPLETED, NO afirmes que la operación se completó: transfiere a atención humana.
Nunca inventes horarios ni confirmes citas sin idCita devuelto por HiMed.
""".strip()


def _validate(model_cls: type, **kwargs: Any) -> Any:
    try:
        return model_cls(**kwargs)
    except ValidationError as exc:
        fields = []
        for err in exc.errors():
            loc = ".".join(str(part) for part in err.get("loc", []))
            fields.append({"field": loc, "message": err.get("msg", "inválido")})
        raise AppError(
            "INVALID_REQUEST",
            "Parámetros inválidos.",
            422,
            details={"fields": fields},
        ) from exc


def _check_id(value: str, name: str) -> str:
    if not isinstance(value, str) or not ID_PATTERN.match(value.strip()):
        raise invalid_request(f"Parámetro {name} inválido.")
    return value.strip()


def _run(request_id: str, fn, *, tool: str) -> dict[str, Any]:
    started = time.perf_counter()
    logger.info("mcp_tool_started", requestId=request_id, tool=tool)
    try:
        data, message = fn()
        logger.info(
            "mcp_tool_completed",
            requestId=request_id,
            tool=tool,
            success=True,
            durationMs=round((time.perf_counter() - started) * 1000, 1),
        )
        return {
            "success": True,
            "data": data,
            "message": message,
            "requestId": request_id,
        }
    except AppError as exc:
        logger.warning(
            "mcp_tool_failed",
            requestId=request_id,
            tool=tool,
            code=exc.code,
            status=exc.http_status,
            details=exc.details,
            durationMs=round((time.perf_counter() - started) * 1000, 1),
        )
        payload = error_payload(
            exc.code,
            exc.message,
            details=exc.details,
            data=exc.data,
            handoff_required=exc.handoff_required,
        )
        payload["requestId"] = request_id
        return payload
    except Exception:  # noqa: BLE001
        logger.exception("mcp_tool_unexpected_error", requestId=request_id, tool=tool)
        payload = error_payload(
            "INTERNAL_ERROR", "Error interno procesando la operación."
        )
        payload["requestId"] = request_id
        return payload


def _normalize_mcp_date(value: str | None) -> str | None:
    """Acepta YYYY-MM-DD (preferido) o DD/MM/YYYY y devuelve YYYY-MM-DD."""
    if value in (None, ""):
        return None
    raw = str(value).strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(raw, fmt).date().isoformat()
        except ValueError:
            continue
    return raw


def _normalize_mcp_time(value: str | None) -> str | None:
    """Normaliza horas tipo '8:00 AM', '5:00 PM', '17:00', '17:00:00' a HH:mm:ss."""
    if value in (None, ""):
        return None
    raw = " ".join(str(value).replace(".", "").upper().split())
    for fmt in ("%H:%M:%S", "%H:%M", "%I:%M %p", "%I:%M:%S %p"):
        try:
            return datetime.strptime(raw, fmt).time().strftime("%H:%M:%S")
        except ValueError:
            continue
    return raw


def _apply_profile_overrides(
    container: Container,
    request_id: str,
    tool: str,
    **fields: str | None,
) -> dict[str, str | None]:
    """Con perfil fijo activo, ignora IDs explícitos enviados por el cliente MCP.

    Así una caché vieja del esquema en GHL (que obligue a enviar
    professional_id/location_id/etc.) no rompe el flujo: siempre se usa el
    perfil autorizado configurado en el backend.
    """
    if not container.settings.booking_profile_enabled:
        return fields
    ignored = [name for name, value in fields.items() if value not in (None, "")]
    if ignored:
        logger.info(
            "mcp_booking_profile_args_ignored",
            requestId=request_id,
            tool=tool,
            fields=ignored,
        )
    return {name: None for name in fields}


def create_mcp_server(container: Container) -> MCPServer:
    server = MCPServer(
        name="lm-dermatologica-integration",
        instructions=INSTRUCTIONS,
        version="1.0.0",
    )

    # --- Pacientes ---

    @server.tool(
        name="validate_patient",
        description=(
            "Valida si el paciente existe en HiMed (existePaciente) e inicia la verificación "
            "de identidad. Devuelve verificationSessionId. No consulta citas."
        ),
    )
    def validate_patient(patient_id: str, ghl_contact_id: str | None = None) -> dict[str, Any]:
        rid = str(uuid.uuid4())
        def action():
            payload = _validate(
                ValidatePatientRequest, patientId=patient_id, ghlContactId=ghl_contact_id
            )
            with container.new_session() as session:
                data = container.verification.validate_patient(
                    session,
                    patient_id=payload.patientId,
                    ghl_contact_id=payload.ghlContactId,
                    request_id=rid,
                )
            return data, "Paciente localizado. Se requiere verificar su identidad antes de continuar."
        return _run(rid, action, tool="validate_patient")

    @server.tool(
        name="verify_patient",
        description=(
            "Verifica la identidad del paciente con su nombre completo registrado. "
            "Si coincide, devuelve patientVerificationToken."
        ),
    )
    def verify_patient(
        verification_session_id: str,
        full_name: str,
        ghl_contact_id: str | None = None,
    ) -> dict[str, Any]:
        rid = str(uuid.uuid4())
        def action():
            payload = _validate(
                VerifyPatientRequest,
                verificationSessionId=verification_session_id,
                fullName=full_name,
                ghlContactId=ghl_contact_id,
            )
            with container.new_session() as session:
                data = container.verification.verify_patient(
                    session,
                    verification_session_id=payload.verificationSessionId,
                    full_name=payload.fullName,
                    ghl_contact_id=payload.ghlContactId,
                    request_id=rid,
                )
            return data, "Identidad del paciente verificada correctamente."
        return _run(rid, action, tool="verify_patient")

    # --- Catálogos ---

    @server.tool(name="list_locations", description="Lista las sedes con autoagendamiento en HiMed.")
    def list_locations() -> dict[str, Any]:
        rid = str(uuid.uuid4())
        def action():
            items = container.catalogs.locations()
            return {"locations": items, "count": len(items)}, "Sedes consultadas correctamente."
        return _run(rid, action, tool="list_locations")

    @server.tool(name="list_specialties", description="Lista especialidades de una sede (idSede de HiMed).")
    def list_specialties(location_id: str) -> dict[str, Any]:
        rid = str(uuid.uuid4())
        def action():
            loc = _check_id(location_id, "locationId")
            items = container.catalogs.specialties(loc)
            return {"specialties": items, "count": len(items)}, "Especialidades consultadas correctamente."
        return _run(rid, action, tool="list_specialties")

    @server.tool(name="list_professionals", description="Lista profesionales de una sede y especialidad.")
    def list_professionals(location_id: str, specialty_id: str) -> dict[str, Any]:
        rid = str(uuid.uuid4())
        def action():
            loc = _check_id(location_id, "locationId")
            spec = _check_id(specialty_id, "specialtyId")
            items = container.catalogs.professionals(loc, spec)
            return {"professionals": items, "count": len(items)}, "Profesionales consultados correctamente."
        return _run(rid, action, tool="list_professionals")

    @server.tool(name="list_modalities", description="Lista modalidades de atención para un profesional y sede.")
    def list_modalities(professional_id: str, location_id: str) -> dict[str, Any]:
        rid = str(uuid.uuid4())
        def action():
            prof = _check_id(professional_id, "professionalId")
            loc = _check_id(location_id, "locationId")
            items = container.catalogs.modalities(prof, loc)
            return {"modalities": items, "count": len(items)}, "Modalidades consultadas correctamente."
        return _run(rid, action, tool="list_modalities")

    @server.tool(name="list_appointment_types", description="Lista tipos de cita disponibles para un profesional.")
    def list_appointment_types(professional_id: str) -> dict[str, Any]:
        rid = str(uuid.uuid4())
        def action():
            prof = _check_id(professional_id, "professionalId")
            items = container.catalogs.appointment_types(prof)
            return {"appointmentTypes": items, "count": len(items)}, "Tipos de cita consultados correctamente."
        return _run(rid, action, tool="list_appointment_types")

    @server.tool(
        name="get_booking_catalog",
        description=(
            "Catálogo completo de agendamiento en una sola llamada: sedes, especialidades, "
            "profesionales, modalidades y tipos de cita con IDs padre. Filtros opcionales."
        ),
    )
    def get_booking_catalog(
        location_id: str | None = None,
        specialty_id: str | None = None,
        professional_id: str | None = None,
    ) -> dict[str, Any]:
        rid = str(uuid.uuid4())
        logger.info(
            "mcp_get_booking_catalog_args",
            requestId=rid,
            locationId=(str(location_id)[:100] if location_id is not None else None),
            specialtyId=(str(specialty_id)[:100] if specialty_id is not None else None),
            professionalId=(str(professional_id)[:100] if professional_id is not None else None),
        )
        def action():
            # Los filtros se aceptan por ID o por nombre (sin distinción de acentos);
            # si no coinciden se devuelve el catálogo completo con warning.
            loc = str(location_id).strip() if location_id not in (None, "") else None
            spec = str(specialty_id).strip() if specialty_id not in (None, "") else None
            prof = str(professional_id).strip() if professional_id not in (None, "") else None
            data = container.catalogs.booking_catalog(
                location_id=loc,
                specialty_id=spec,
                professional_id=prof,
                request_id=rid,
            )
            return data, "Catálogo de agendamiento consultado correctamente."
        return _run(rid, action, tool="get_booking_catalog")

    # --- Disponibilidad ---

    @server.tool(
        name="check_availability",
        description=(
            "Consulta disponibilidad REAL en HiMed. Si el backend tiene perfil fijo de "
            "agendamiento, puedes llamarla sin professional_id/location_id y sin fechas "
            "(usa los próximos 14 días). Fechas YYYY-MM-DD, rango máximo 2 meses. "
            "No inventes horarios: usa únicamente los slots devueltos."
        ),
    )
    def check_availability(
        professional_id: str | None = None,
        location_id: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> dict[str, Any]:
        rid = str(uuid.uuid4())
        def action():
            overrides = _apply_profile_overrides(
                container,
                rid,
                "check_availability",
                professional_id=professional_id,
                location_id=location_id,
            )
            prof = (
                _check_id(overrides["professional_id"], "professionalId")
                if overrides["professional_id"]
                else None
            )
            loc = (
                _check_id(overrides["location_id"], "locationId")
                if overrides["location_id"]
                else None
            )
            data = container.availability.check_availability(
                professional_id=prof,
                location_id=loc,
                start_date=_normalize_mcp_date(start_date),
                end_date=_normalize_mcp_date(end_date),
                request_id=rid,
            )
            return data, "Disponibilidad consultada correctamente."
        return _run(rid, action, tool="check_availability")

    # --- Confirmaciones y citas ---

    @server.tool(
        name="request_appointment_confirmation",
        description=(
            "Valida token del paciente y disponibilidad, y emite confirmationToken para agendar. "
            "Después lee el resumen al paciente y pide confirmación explícita."
        ),
    )
    def request_appointment_confirmation(
        patient_id: str,
        patient_verification_token: str,
        date: str,
        start_time: str,
        location_id: str | None = None,
        professional_id: str | None = None,
        modality_id: str | None = None,
        appointment_type_id: str | None = None,
        ghl_contact_id: str | None = None,
    ) -> dict[str, Any]:
        rid = str(uuid.uuid4())
        def action():
            overrides = _apply_profile_overrides(
                container,
                rid,
                "request_appointment_confirmation",
                location_id=location_id,
                professional_id=professional_id,
                modality_id=modality_id,
                appointment_type_id=appointment_type_id,
            )
            payload = _validate(
                CreateConfirmationRequest,
                patientId=patient_id,
                patientVerificationToken=patient_verification_token,
                locationId=overrides["location_id"],
                professionalId=overrides["professional_id"],
                modalityId=overrides["modality_id"],
                appointmentTypeId=overrides["appointment_type_id"],
                date=_normalize_mcp_date(date),
                startTime=_normalize_mcp_time(start_time),
                ghlContactId=ghl_contact_id,
            )
            with container.new_session() as session:
                data = container.confirmations.create_appointment_confirmation(
                    session,
                    patient_id=payload.patientId,
                    patient_verification_token=payload.patientVerificationToken,
                    ghl_contact_id=payload.ghlContactId,
                    location_id=payload.locationId,
                    professional_id=payload.professionalId,
                    modality_id=payload.modalityId,
                    appointment_type_id=payload.appointmentTypeId,
                    date=payload.date,
                    start_time=payload.startTime,
                    request_id=rid,
                )
            return data, "Confirme con el paciente antes de ejecutar el agendamiento."
        return _run(rid, action, tool="request_appointment_confirmation")

    @server.tool(
        name="create_appointment",
        description=(
            "Crea la cita real en HiMed (CrearCita) consumiendo confirmationToken. "
            "Solo llamar tras confirmación explícita del paciente. Idempotente."
        ),
    )
    def create_appointment(
        patient_id: str,
        patient_verification_token: str,
        confirmation_token: str,
        date: str,
        start_time: str,
        location_id: str | None = None,
        professional_id: str | None = None,
        modality_id: str | None = None,
        appointment_type_id: str | None = None,
        ghl_contact_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        rid = str(uuid.uuid4())
        def action():
            overrides = _apply_profile_overrides(
                container,
                rid,
                "create_appointment",
                location_id=location_id,
                professional_id=professional_id,
                modality_id=modality_id,
                appointment_type_id=appointment_type_id,
            )
            payload = _validate(
                CreateAppointmentRequest,
                patientId=patient_id,
                patientVerificationToken=patient_verification_token,
                confirmationToken=confirmation_token,
                locationId=overrides["location_id"],
                professionalId=overrides["professional_id"],
                modalityId=overrides["modality_id"],
                appointmentTypeId=overrides["appointment_type_id"],
                date=_normalize_mcp_date(date),
                startTime=_normalize_mcp_time(start_time),
                ghlContactId=ghl_contact_id,
                idempotencyKey=idempotency_key,
            )
            with container.new_session() as session:
                return container.appointments.create_appointment(
                    session,
                    request_id=rid,
                    patient_id=payload.patientId,
                    patient_verification_token=payload.patientVerificationToken,
                    confirmation_token=payload.confirmationToken,
                    location_id=payload.locationId,
                    professional_id=payload.professionalId,
                    modality_id=payload.modalityId,
                    appointment_type_id=payload.appointmentTypeId,
                    date=payload.date,
                    start_time=payload.startTime,
                    ghl_contact_id=payload.ghlContactId,
                    idempotency_key=payload.idempotencyKey,
                )
        return _run(rid, action, tool="create_appointment")

    @server.tool(
        name="list_appointments",
        description=(
            "Lista las citas activas del paciente autenticado (puede tener varias). "
            "Con perfil fijo, cada cita incluye matchesBookingProfile (true/false/null) "
            "para saber si corresponde al perfil autorizado."
        ),
    )
    def list_appointments(
        patient_id: str,
        patient_verification_token: str,
        ghl_contact_id: str | None = None,
    ) -> dict[str, Any]:
        rid = str(uuid.uuid4())
        def action():
            payload = _validate(
                ListAppointmentsRequest,
                patientId=patient_id,
                patientVerificationToken=patient_verification_token,
                ghlContactId=ghl_contact_id,
            )
            with container.new_session() as session:
                return container.appointments.list_appointments(
                    session,
                    patient_id=payload.patientId,
                    patient_verification_token=payload.patientVerificationToken,
                    ghl_contact_id=payload.ghlContactId,
                    request_id=rid,
                )
        return _run(rid, action, tool="list_appointments")

    @server.tool(
        name="request_cancellation_confirmation",
        description=(
            "Verifica que la cita pertenezca al paciente y emite confirmationToken para cancelar. "
            "Luego pide confirmación explícita antes de cancel_appointment."
        ),
    )
    def request_cancellation_confirmation(
        patient_id: str,
        patient_verification_token: str,
        appointment_id: str,
        ghl_contact_id: str | None = None,
    ) -> dict[str, Any]:
        rid = str(uuid.uuid4())
        def action():
            payload = _validate(
                CancelConfirmationRequest,
                patientId=patient_id,
                patientVerificationToken=patient_verification_token,
                appointmentId=appointment_id,
                ghlContactId=ghl_contact_id,
            )
            with container.new_session() as session:
                data = container.confirmations.create_cancel_confirmation(
                    session,
                    patient_id=payload.patientId,
                    patient_verification_token=payload.patientVerificationToken,
                    ghl_contact_id=payload.ghlContactId,
                    appointment_id=payload.appointmentId,
                    request_id=rid,
                )
            return data, "Confirme con el paciente antes de ejecutar la cancelación."
        return _run(rid, action, tool="request_cancellation_confirmation")

    @server.tool(
        name="cancel_appointment",
        description=(
            "Cancela la cita en HiMed consumiendo confirmationToken. "
            "Solo llamar tras confirmación explícita. Verifica success=true de HiMed."
        ),
    )
    def cancel_appointment(
        patient_id: str,
        patient_verification_token: str,
        confirmation_token: str,
        appointment_id: str,
        ghl_contact_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        rid = str(uuid.uuid4())
        def action():
            payload = _validate(
                CancelAppointmentRequest,
                patientId=patient_id,
                patientVerificationToken=patient_verification_token,
                confirmationToken=confirmation_token,
                appointmentId=appointment_id,
                ghlContactId=ghl_contact_id,
                idempotencyKey=idempotency_key,
            )
            with container.new_session() as session:
                return container.appointments.cancel_appointment(
                    session,
                    request_id=rid,
                    patient_id=payload.patientId,
                    patient_verification_token=payload.patientVerificationToken,
                    confirmation_token=payload.confirmationToken,
                    appointment_id=payload.appointmentId,
                    ghl_contact_id=payload.ghlContactId,
                    idempotency_key=payload.idempotencyKey,
                )
        return _run(rid, action, tool="cancel_appointment")

    @server.tool(
        name="request_reschedule_confirmation",
        description=(
            "Verifica titularidad de la cita anterior y disponibilidad del nuevo horario, "
            "y emite confirmationToken para reagendar. Luego pide confirmación explícita."
        ),
    )
    def request_reschedule_confirmation(
        patient_id: str,
        patient_verification_token: str,
        appointment_id: str,
        date: str,
        start_time: str,
        location_id: str | None = None,
        professional_id: str | None = None,
        modality_id: str | None = None,
        appointment_type_id: str | None = None,
        ghl_contact_id: str | None = None,
    ) -> dict[str, Any]:
        rid = str(uuid.uuid4())
        def action():
            overrides = _apply_profile_overrides(
                container,
                rid,
                "request_reschedule_confirmation",
                location_id=location_id,
                professional_id=professional_id,
                modality_id=modality_id,
                appointment_type_id=appointment_type_id,
            )
            payload = _validate(
                RescheduleConfirmationRequest,
                patientId=patient_id,
                patientVerificationToken=patient_verification_token,
                appointmentId=appointment_id,
                locationId=overrides["location_id"],
                professionalId=overrides["professional_id"],
                modalityId=overrides["modality_id"],
                appointmentTypeId=overrides["appointment_type_id"],
                date=_normalize_mcp_date(date),
                startTime=_normalize_mcp_time(start_time),
                ghlContactId=ghl_contact_id,
            )
            with container.new_session() as session:
                data = container.confirmations.create_reschedule_confirmation(
                    session,
                    patient_id=payload.patientId,
                    patient_verification_token=payload.patientVerificationToken,
                    ghl_contact_id=payload.ghlContactId,
                    appointment_id=payload.appointmentId,
                    location_id=payload.locationId,
                    professional_id=payload.professionalId,
                    modality_id=payload.modalityId,
                    appointment_type_id=payload.appointmentTypeId,
                    date=payload.date,
                    start_time=payload.startTime,
                    request_id=rid,
                )
            return data, "Confirme con el paciente antes de ejecutar el reagendamiento."
        return _run(rid, action, tool="request_reschedule_confirmation")

    @server.tool(
        name="reschedule_appointment",
        description=(
            "Reagenda creando nueva cita y cancelando la anterior en HiMed. "
            "Si devuelve RESCHEDULE_PARTIALLY_COMPLETED, NO informar éxito al paciente."
        ),
    )
    def reschedule_appointment(
        patient_id: str,
        patient_verification_token: str,
        confirmation_token: str,
        appointment_id: str,
        date: str,
        start_time: str,
        location_id: str | None = None,
        professional_id: str | None = None,
        modality_id: str | None = None,
        appointment_type_id: str | None = None,
        ghl_contact_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        rid = str(uuid.uuid4())
        def action():
            overrides = _apply_profile_overrides(
                container,
                rid,
                "reschedule_appointment",
                location_id=location_id,
                professional_id=professional_id,
                modality_id=modality_id,
                appointment_type_id=appointment_type_id,
            )
            payload = _validate(
                RescheduleAppointmentRequest,
                patientId=patient_id,
                patientVerificationToken=patient_verification_token,
                confirmationToken=confirmation_token,
                appointmentId=appointment_id,
                locationId=overrides["location_id"],
                professionalId=overrides["professional_id"],
                modalityId=overrides["modality_id"],
                appointmentTypeId=overrides["appointment_type_id"],
                date=_normalize_mcp_date(date),
                startTime=_normalize_mcp_time(start_time),
                ghlContactId=ghl_contact_id,
                idempotencyKey=idempotency_key,
            )
            with container.new_session() as session:
                return container.appointments.reschedule_appointment(
                    session,
                    request_id=rid,
                    patient_id=payload.patientId,
                    patient_verification_token=payload.patientVerificationToken,
                    confirmation_token=payload.confirmationToken,
                    appointment_id=payload.appointmentId,
                    location_id=payload.locationId,
                    professional_id=payload.professionalId,
                    modality_id=payload.modalityId,
                    appointment_type_id=payload.appointmentTypeId,
                    date=payload.date,
                    start_time=payload.startTime,
                    ghl_contact_id=payload.ghlContactId,
                    idempotency_key=payload.idempotencyKey,
                )
        return _run(rid, action, tool="reschedule_appointment")

    @server.tool(
        name="reconcile_reschedule",
        description=(
            "Reconcilia un reagendamiento parcial o interrumpido consultando HiMed. "
            "Requiere patient_id para verificar titularidad."
        ),
    )
    def reconcile_reschedule(reschedule_operation_id: str, patient_id: str) -> dict[str, Any]:
        rid = str(uuid.uuid4())
        def action():
            payload = _validate(
                ReconcileRescheduleRequest, patientId=patient_id
            )
            with container.new_session() as session:
                return container.appointments.reconcile_reschedule(
                    session,
                    reschedule_operation_id=reschedule_operation_id,
                    patient_id=payload.patientId,
                    request_id=rid,
                )
        return _run(rid, action, tool="reconcile_reschedule")

    @server.tool(
        name="get_operation_status",
        description="Consulta el estado persistido de una operación por operationId o requestId.",
    )
    def get_operation_status(operation_id: str) -> dict[str, Any]:
        rid = str(uuid.uuid4())
        def action():
            with container.new_session() as session:
                return container.appointments.get_operation_status(
                    session, request_id_or_operation_id=operation_id
                )
        return _run(rid, action, tool="get_operation_status")

    @server.tool(
        name="retry_pending_ghl_sync",
        description=(
            "Reintenta únicamente actualizaciones pendientes de campos personalizados en GHL. "
            "Nunca repite creación/cancelación de citas en HiMed."
        ),
    )
    def retry_pending_ghl_sync(pending_sync_id: str | None = None) -> dict[str, Any]:
        rid = str(uuid.uuid4())
        def action():
            with container.new_session() as session:
                data = container.sync.retry_pending(
                    session, pending_sync_id=pending_sync_id, request_id=rid
                )
            return data, "Reintento de sincronización procesado."
        return _run(rid, action, tool="retry_pending_ghl_sync")

    return server


__all__ = ["create_mcp_server", "INSTRUCTIONS"]


if __name__ == "__main__":
    from app.mcp.__main__ import main

    main()
