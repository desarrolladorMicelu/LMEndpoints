"""Endpoints REST versionados /api/v1 y de estado."""

from __future__ import annotations

import re
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.schemas import (
    AvailabilityRequest,
    CancelAppointmentRequest,
    CancelConfirmationRequest,
    CreateAppointmentRequest,
    CreateConfirmationRequest,
    ListAppointmentsRequest,
    ReconcileRescheduleRequest,
    RescheduleAppointmentRequest,
    RescheduleConfirmationRequest,
    RetryGhlSyncRequest,
    ValidatePatientRequest,
    VerifyPatientRequest,
)
from app.api.security import api_key_is_valid
from app.container import Container
from app.core.errors import (
    invalid_request,
    unauthorized,
)
from app.core.logging import get_logger

logger = get_logger("api")

IDEMPOTENCY_RE = re.compile(r"^[A-Za-z0-9_.:\-]{4,100}$")


# --- Dependencias ---

def get_container(request: Request) -> Container:
    return request.app.state.container


def get_request_id(request: Request) -> str:
    request_id = getattr(request.state, "request_id", None)
    if request_id:
        return str(request_id)
    import uuid

    request_id = str(uuid.uuid4())
    request.state.request_id = request_id
    return request_id


def get_db(request: Request):
    container = get_container(request)
    session = container.new_session()
    try:
        yield session
    finally:
        session.close()


def require_api_key(
    request: Request,
    x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
) -> None:
    container = get_container(request)
    if not api_key_is_valid(x_api_key, container.settings):
        raise unauthorized()


def ok(request: Request, data: dict[str, Any], message: str) -> dict[str, Any]:
    return {
        "success": True,
        "data": data,
        "message": message,
        "requestId": get_request_id(request),
    }


DbSession = Annotated[Session, Depends(get_db)]
RequestId = Annotated[str, Depends(get_request_id)]


# --- Health ---

health_router = APIRouter(tags=["Health"])


@health_router.get("/health", summary="Estado del servicio")
def health(request: Request) -> dict[str, Any]:
    container = get_container(request)
    settings = container.settings
    return {
        "status": "ok",
        "service": "lm-dermatologica-integration",
        "environment": settings.node_env,
        "himedEnvironment": settings.himed_env,
        "himedMode": "mock" if container.himed_is_mock else "live",
        "ghlSyncEnabled": settings.ghl_sync_enabled,
        "bookingProfileEnabled": settings.booking_profile_enabled,
    }


@health_router.get("/ready", summary="Disponibilidad del servicio")
def ready(request: Request) -> JSONResponse:
    container = get_container(request)
    settings = container.settings
    checks: dict[str, str] = {}
    healthy = True

    try:
        with container.new_session() as session:
            session.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception:  # noqa: BLE001
        checks["database"] = "error"
        healthy = False

    if container.himed_is_mock:
        checks["himed"] = "mock"
    elif settings.himed_base_url and settings.himed_codigo_servicio and settings.himed_token:
        checks["himed"] = "configured"
    else:
        checks["himed"] = "misconfigured"
        healthy = False

    return JSONResponse(
        status_code=200 if healthy else 503,
        content={"status": "ready" if healthy else "not_ready", "checks": checks},
    )


# --- API v1 ---

router = APIRouter(prefix="/api/v1", tags=["LM Dermatológica"], dependencies=[Depends(require_api_key)])


def _resolve_idempotency_key(request: Request, body_key: str | None) -> str | None:
    header_key = request.headers.get("Idempotency-Key")
    header_key = header_key.strip() if header_key else None
    if header_key and body_key and header_key != body_key:
        raise invalid_request(
            "Idempotency-Key del header y del cuerpo no coinciden."
        )
    key = header_key or body_key
    if key and not IDEMPOTENCY_RE.match(key):
        raise invalid_request(
            "idempotencyKey inválido. Usa 4-100 caracteres alfanuméricos, '.', '_', ':' o '-'."
        )
    return key


# --- Pacientes ---

@router.post(
    "/patients/validate",
    summary="Validar existencia del paciente en HiMed e iniciar verificación",
    description=(
        "Consulta existePaciente en HiMed. Si existe, crea una sesión de verificación "
        "de identidad (nombre completo). Nunca devuelve citas ni datos sensibles aquí."
    ),
)
def validate_patient(
    payload: ValidatePatientRequest,
    request: Request,
    session: DbSession,
    request_id: RequestId,
) -> dict[str, Any]:
    container = get_container(request)
    data = container.verification.validate_patient(
        session,
        patient_id=payload.patientId,
        ghl_contact_id=payload.ghlContactId,
        request_id=request_id,
    )
    return ok(
        request,
        data,
        "Paciente localizado. Se requiere verificar su identidad antes de continuar.",
    )


@router.post(
    "/patients/verify",
    summary="Verificar identidad del paciente (reto de nombre completo)",
    description=(
        "Compara el nombre completo proporcionado por el paciente con el nombre "
        "registrado en HiMed (normalizado). Si coincide, emite patientVerificationToken."
    ),
)
def verify_patient(
    payload: VerifyPatientRequest,
    request: Request,
    session: DbSession,
    request_id: RequestId,
) -> dict[str, Any]:
    container = get_container(request)
    data = container.verification.verify_patient(
        session,
        verification_session_id=payload.verificationSessionId,
        full_name=payload.fullName,
        ghl_contact_id=payload.ghlContactId,
        request_id=request_id,
    )
    return ok(request, data, "Identidad del paciente verificada correctamente.")


# --- Catálogos ---

@router.get("/locations", summary="Listar sedes")
def list_locations(request: Request, request_id: RequestId) -> dict[str, Any]:
    items = get_container(request).catalogs.locations()
    return ok(request, {"locations": items, "count": len(items)}, "Sedes consultadas correctamente.")


@router.get("/specialties", summary="Listar especialidades de una sede")
def list_specialties(
    request: Request,
    request_id: RequestId,
    location_id: Annotated[str, Query(alias="locationId", min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.:\-]+$")],
) -> dict[str, Any]:
    items = get_container(request).catalogs.specialties(location_id)
    return ok(
        request,
        {"specialties": items, "count": len(items)},
        "Especialidades consultadas correctamente.",
    )


@router.get("/professionals", summary="Listar profesionales de una sede y especialidad")
def list_professionals(
    request: Request,
    request_id: RequestId,
    location_id: Annotated[str, Query(alias="locationId", min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.:\-]+$")],
    specialty_id: Annotated[str, Query(alias="specialtyId", min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.:\-]+$")],
) -> dict[str, Any]:
    items = get_container(request).catalogs.professionals(location_id, specialty_id)
    return ok(
        request,
        {"professionals": items, "count": len(items)},
        "Profesionales consultados correctamente.",
    )


@router.get("/modalities", summary="Listar modalidades de atención de un profesional en una sede")
def list_modalities(
    request: Request,
    request_id: RequestId,
    professional_id: Annotated[str, Query(alias="professionalId", min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.:\-]+$")],
    location_id: Annotated[str, Query(alias="locationId", min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.:\-]+$")],
) -> dict[str, Any]:
    items = get_container(request).catalogs.modalities(professional_id, location_id)
    return ok(
        request,
        {"modalities": items, "count": len(items)},
        "Modalidades consultadas correctamente.",
    )


@router.get("/appointment-types", summary="Listar tipos de cita de un profesional")
def list_appointment_types(
    request: Request,
    request_id: RequestId,
    professional_id: Annotated[str, Query(alias="professionalId", min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.:\-]+$")],
) -> dict[str, Any]:
    items = get_container(request).catalogs.appointment_types(professional_id)
    return ok(
        request,
        {"appointmentTypes": items, "count": len(items)},
        "Tipos de cita consultados correctamente.",
    )


@router.get(
    "/booking/catalog",
    summary="Catálogo completo de agendamiento en una sola llamada",
    description=(
        "Devuelve sedes, especialidades, profesionales, modalidades y tipos de cita "
        "en listas planas con IDs padre para reducir las acciones API Call en GHL. "
        "Filtros opcionales: locationId, specialtyId, professionalId."
    ),
)
def booking_catalog(
    request: Request,
    request_id: RequestId,
    location_id: Annotated[
        str | None,
        Query(alias="locationId", min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.:\-]+$"),
    ] = None,
    specialty_id: Annotated[
        str | None,
        Query(alias="specialtyId", min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.:\-]+$"),
    ] = None,
    professional_id: Annotated[
        str | None,
        Query(alias="professionalId", min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.:\-]+$"),
    ] = None,
) -> dict[str, Any]:
    data = get_container(request).catalogs.booking_catalog(
        location_id=location_id,
        specialty_id=specialty_id,
        professional_id=professional_id,
        request_id=request_id,
    )
    return ok(request, data, "Catálogo de agendamiento consultado correctamente.")


# --- Disponibilidad ---

@router.post(
    "/availability",
    summary="Consultar disponibilidad real en HiMed",
    description=(
        "Acepta fechas YYYY-MM-DD y las convierte a dd/mm/YYYY para HiMed. "
        "Rango máximo: 2 meses. Si el perfil fijo BOOKING_* está configurado, "
        "professionalId/locationId son opcionales y las fechas omitidas usan los "
        "próximos BOOKING_DEFAULT_DAYS días (14 por defecto)."
    ),
)
def availability(
    payload: AvailabilityRequest,
    request: Request,
    request_id: RequestId,
) -> dict[str, Any]:
    data = get_container(request).availability.check_availability(
        professional_id=payload.professionalId,
        location_id=payload.locationId,
        start_date=payload.startDate,
        end_date=payload.endDate,
        request_id=request_id,
    )
    return ok(request, data, "Disponibilidad consultada correctamente.")


# --- Confirmaciones ---

@router.post(
    "/confirmations/appointment-create",
    summary="Crear confirmación para agendar cita",
    description=(
        "Verifica el token del paciente, valida disponibilidad real y emite un "
        "confirmationToken de un solo uso vinculado al paciente, contacto y horario exacto."
    ),
)
def create_appointment_confirmation(
    payload: CreateConfirmationRequest,
    request: Request,
    session: DbSession,
    request_id: RequestId,
) -> dict[str, Any]:
    data = get_container(request).confirmations.create_appointment_confirmation(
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
        request_id=request_id,
    )
    return ok(
        request,
        data,
        "Confirme con el paciente antes de ejecutar el agendamiento.",
    )


@router.post(
    "/confirmations/appointment-cancel",
    summary="Crear confirmación para cancelar cita",
    description="Verifica titularidad de la cita y emite confirmationToken de un solo uso.",
)
def create_cancel_confirmation(
    payload: CancelConfirmationRequest,
    request: Request,
    session: DbSession,
    request_id: RequestId,
) -> dict[str, Any]:
    data = get_container(request).confirmations.create_cancel_confirmation(
        session,
        patient_id=payload.patientId,
        patient_verification_token=payload.patientVerificationToken,
        ghl_contact_id=payload.ghlContactId,
        appointment_id=payload.appointmentId,
        request_id=request_id,
    )
    return ok(
        request,
        data,
        "Confirme con el paciente antes de ejecutar la cancelación.",
    )


@router.post(
    "/confirmations/appointment-reschedule",
    summary="Crear confirmación para reagendar cita",
    description="Verifica titularidad de la cita anterior y disponibilidad del nuevo horario.",
)
def create_reschedule_confirmation(
    payload: RescheduleConfirmationRequest,
    request: Request,
    session: DbSession,
    request_id: RequestId,
) -> dict[str, Any]:
    data = get_container(request).confirmations.create_reschedule_confirmation(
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
        request_id=request_id,
    )
    return ok(
        request,
        data,
        "Confirme con el paciente antes de ejecutar el reagendamiento.",
    )


# --- Citas ---

@router.post(
    "/appointments/list",
    summary="Consultar citas del paciente",
    description="Requiere patientVerificationToken. Devuelve todas las citas activas del paciente.",
)
def list_appointments(
    payload: ListAppointmentsRequest,
    request: Request,
    session: DbSession,
    request_id: RequestId,
) -> dict[str, Any]:
    data, message = get_container(request).appointments.list_appointments(
        session,
        patient_id=payload.patientId,
        patient_verification_token=payload.patientVerificationToken,
        ghl_contact_id=payload.ghlContactId,
        request_id=request_id,
    )
    return ok(request, data, message)


@router.post(
    "/appointments/create",
    summary="Agendar cita real en HiMed (CrearCita)",
    description=(
        "Consume el confirmationToken, revalida disponibilidad, crea la cita en HiMed "
        "y guarda idCita. Idempotente con confirmationToken o Idempotency-Key."
    ),
)
def create_appointment(
    payload: CreateAppointmentRequest,
    request: Request,
    session: DbSession,
    request_id: RequestId,
) -> dict[str, Any]:
    idempotency_key = _resolve_idempotency_key(request, payload.idempotencyKey)
    data, message = get_container(request).appointments.create_appointment(
        session,
        request_id=request_id,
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
        idempotency_key=idempotency_key,
    )
    return ok(request, data, message)


@router.post(
    "/appointments/cancel",
    summary="Cancelar cita existente (cancelarCita)",
    description="Verifica titularidad, consume confirmationToken y solo marca cancelada si HiMed confirma success=true.",
)
def cancel_appointment(
    payload: CancelAppointmentRequest,
    request: Request,
    session: DbSession,
    request_id: RequestId,
) -> dict[str, Any]:
    idempotency_key = _resolve_idempotency_key(request, payload.idempotencyKey)
    data, message = get_container(request).appointments.cancel_appointment(
        session,
        request_id=request_id,
        patient_id=payload.patientId,
        patient_verification_token=payload.patientVerificationToken,
        confirmation_token=payload.confirmationToken,
        appointment_id=payload.appointmentId,
        ghl_contact_id=payload.ghlContactId,
        idempotency_key=idempotency_key,
    )
    return ok(request, data, message)


@router.post(
    "/appointments/reschedule",
    summary="Reagendar cita (crear nueva + cancelar anterior)",
    description=(
        "Operación compuesta no atómica: crea la nueva cita en HiMed y luego cancela la anterior. "
        "Si falla la cancelación, devuelve RESCHEDULE_PARTIALLY_COMPLETED con ambos IDs."
    ),
)
def reschedule_appointment(
    payload: RescheduleAppointmentRequest,
    request: Request,
    session: DbSession,
    request_id: RequestId,
) -> dict[str, Any]:
    idempotency_key = _resolve_idempotency_key(request, payload.idempotencyKey)
    data, message = get_container(request).appointments.reschedule_appointment(
        session,
        request_id=request_id,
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
        idempotency_key=idempotency_key,
    )
    return ok(request, data, message)


@router.post(
    "/reschedules/{reschedule_operation_id}/reconcile",
    summary="Reconciliar reagendamiento parcial o interrumpido",
    description=(
        "Consulta HiMed para verificar el estado de ambas citas y, si es seguro, "
        "cancelar la cita anterior y completar el reagendamiento."
    ),
)
def reconcile_reschedule(
    reschedule_operation_id: str,
    payload: ReconcileRescheduleRequest,
    request: Request,
    session: DbSession,
    request_id: RequestId,
) -> dict[str, Any]:
    data, message = get_container(request).appointments.reconcile_reschedule(
        session,
        reschedule_operation_id=reschedule_operation_id,
        patient_id=payload.patientId,
        request_id=request_id,
    )
    return ok(request, data, message)


@router.get(
    "/operations/{operation_id}",
    summary="Consultar estado de una operación",
    description="Consulta por operationId o requestId. No ejecuta ninguna acción.",
)
def get_operation(
    operation_id: str,
    request: Request,
    session: DbSession,
    request_id: RequestId,
) -> dict[str, Any]:
    data, message = get_container(request).appointments.get_operation_status(
        session, request_id_or_operation_id=operation_id
    )
    return ok(request, data, message)


# --- Sincronización GHL ---

@router.post(
    "/synchronization/ghl/retry",
    summary="Reintentar sincronizaciones pendientes con GHL",
    description=(
        "Reintenta únicamente actualizaciones de campos personalizados en GHL. "
        "Nunca repite creación ni cancelación de citas en HiMed."
    ),
)
def retry_ghl_sync(
    payload: RetryGhlSyncRequest,
    request: Request,
    session: DbSession,
    request_id: RequestId,
) -> dict[str, Any]:
    data = get_container(request).sync.retry_pending(
        session, pending_sync_id=payload.pendingSyncId, request_id=request_id
    )
    return ok(request, data, "Reintento de sincronización procesado.")
