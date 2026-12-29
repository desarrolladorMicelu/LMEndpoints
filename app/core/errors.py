"""Errores de dominio y contrato normalizado de errores."""

from __future__ import annotations

from typing import Any


class AppError(Exception):
    """Error controlado de aplicación con código estable para GHL/MCP."""

    def __init__(
        self,
        code: str,
        message: str,
        http_status: int = 400,
        *,
        details: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        handoff_required: bool = False,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status
        self.details = details
        self.data = data
        self.handoff_required = handoff_required


ERROR_HTTP_STATUS: dict[str, int] = {
    "INVALID_REQUEST": 422,
    "UNAUTHORIZED": 401,
    "RATE_LIMITED": 429,
    "PATIENT_NOT_FOUND": 404,
    "PATIENT_VERIFICATION_REQUIRED": 403,
    "CONFIRMATION_REQUIRED": 403,
    "APPOINTMENT_NOT_FOUND": 404,
    "APPOINTMENT_NOT_AVAILABLE": 409,
    "DUPLICATE_OPERATION": 409,
    "HIMED_AUTH_ERROR": 502,
    "HIMED_UNAVAILABLE": 503,
    "HIMED_TIMEOUT": 504,
    "HIMED_INVALID_RESPONSE": 502,
    "HIMED_OPERATION_FAILED": 422,
    "BOOKING_PROFILE_NOT_ALLOWED": 422,
    "APPOINTMENT_CREATE_FAILED": 422,
    "APPOINTMENT_CANCEL_FAILED": 422,
    "RESCHEDULE_PARTIALLY_COMPLETED": 409,
    "OPERATION_STATUS_UNKNOWN": 504,
    "INTERNAL_ERROR": 500,
    "PRODUCTION_WRITES_DISABLED": 403,
    "NOT_FOUND": 404,
    "METHOD_NOT_ALLOWED": 405,
}


def status_for_code(code: str, default: int = 400) -> int:
    return ERROR_HTTP_STATUS.get(code, default)


def error_payload(
    code: str,
    message: str,
    *,
    details: dict[str, Any] | None = None,
    data: dict[str, Any] | None = None,
    handoff_required: bool = False,
) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if details:
        error["details"] = details
    payload: dict[str, Any] = {"success": False, "error": error}
    if data is not None:
        payload["data"] = data
    if handoff_required:
        payload["handoffRequired"] = True
    return payload


# --- Helpers de error semántico ---

def invalid_request(message: str, **details: Any) -> AppError:
    return AppError("INVALID_REQUEST", message, 422, details=details or None)


def unauthorized(message: str = "Credenciales de integración inválidas o ausentes.") -> AppError:
    return AppError("UNAUTHORIZED", message, 401)


def patient_not_found() -> AppError:
    return AppError(
        "PATIENT_NOT_FOUND",
        "El paciente no está registrado en HiMed. Se requiere atención humana.",
        404,
        handoff_required=True,
    )


def verification_required(
    message: str = "Se requiere verificar la identidad del paciente.",
    *,
    handoff_required: bool = False,
    data: dict[str, Any] | None = None,
) -> AppError:
    return AppError(
        "PATIENT_VERIFICATION_REQUIRED",
        message,
        403,
        data=data,
        handoff_required=handoff_required,
    )


def confirmation_required(message: str = "Se requiere una confirmación válida para esta operación.") -> AppError:
    return AppError("CONFIRMATION_REQUIRED", message, 403)


def appointment_not_found() -> AppError:
    return AppError(
        "APPOINTMENT_NOT_FOUND",
        "No se encontró una cita asociada al paciente.",
        404,
    )


def appointment_not_available(message: str = "El horario seleccionado no está disponible.") -> AppError:
    return AppError("APPOINTMENT_NOT_AVAILABLE", message, 409)


def duplicate_operation(message: str = "La operación ya fue procesada o está en curso.") -> AppError:
    return AppError("DUPLICATE_OPERATION", message, 409)


def production_writes_disabled() -> AppError:
    return AppError(
        "PRODUCTION_WRITES_DISABLED",
        "Las operaciones de escritura en producción están deshabilitadas.",
        403,
    )
