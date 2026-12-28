from app.core.errors import AppError, status_for_code


def map_himed_exception(exc: Exception) -> AppError:
    """Convierte excepciones del cliente HiMed en errores normalizados."""
    from app.integrations.himed.types import (
        HiMedAuthError,
        HiMedError,
        HiMedInvalidResponse,
        HiMedOperationFailed,
        HiMedTimeout,
        HiMedUnavailable,
    )

    if isinstance(exc, AppError):
        return exc
    if isinstance(exc, HiMedAuthError):
        return AppError(
            "HIMED_AUTH_ERROR",
            "HiMed rechazó las credenciales de la integración.",
            status_for_code("HIMED_AUTH_ERROR"),
        )
    if isinstance(exc, HiMedTimeout):
        return AppError(
            "HIMED_TIMEOUT",
            "Tiempo de espera agotado al comunicarse con HiMed.",
            status_for_code("HIMED_TIMEOUT"),
        )
    if isinstance(exc, HiMedUnavailable):
        return AppError(
            "HIMED_UNAVAILABLE",
            "HiMed no se encuentra disponible temporalmente.",
            status_for_code("HIMED_UNAVAILABLE"),
        )
    if isinstance(exc, HiMedInvalidResponse):
        return AppError(
            "HIMED_INVALID_RESPONSE",
            "HiMed devolvió una respuesta inválida.",
            status_for_code("HIMED_INVALID_RESPONSE"),
        )
    if isinstance(exc, HiMedOperationFailed):
        return AppError(
            "HIMED_OPERATION_FAILED",
            "HiMed rechazó la consulta solicitada.",
            422,
        )
    if isinstance(exc, HiMedError):
        return AppError(
            "HIMED_UNAVAILABLE",
            "Error controlado en la integración con HiMed.",
            status_for_code("HIMED_UNAVAILABLE"),
        )
    return AppError(
        "INTERNAL_ERROR",
        "Error interno procesando la solicitud.",
        status_for_code("INTERNAL_ERROR"),
    )
