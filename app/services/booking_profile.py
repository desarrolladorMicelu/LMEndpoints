"""Resolución y validación del perfil fijo de agendamiento (BOOKING_*)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from app.core.config import Settings
from app.core.dates import add_months, parse_iso_date, today_local
from app.core.errors import AppError, invalid_request


def booking_profile_not_allowed(fields: list[str]) -> AppError:
    return AppError(
        "BOOKING_PROFILE_NOT_ALLOWED",
        "La solicitud no corresponde al perfil de agendamiento autorizado.",
        422,
        details={"fields": fields},
    )


def _mismatch(provided: Any, expected: str) -> bool:
    return provided is not None and str(provided).strip() != expected


def resolve_booking_selection(
    settings: Settings,
    *,
    location_id: str | None,
    professional_id: str | None,
    modality_id: str | None,
    appointment_type_id: str | None,
    require_modality: bool = True,
) -> dict[str, str | None]:
    """Devuelve los IDs efectivos de agendamiento.

    Con perfil configurado: completa los omitidos con el perfil y rechaza
    cualquier ID explícito diferente. Sin perfil: exige los campos requeridos
    como antes (compatibilidad).
    """
    if settings.booking_profile_enabled:
        profile = settings.booking_profile
        mismatched: list[str] = []
        if _mismatch(location_id, profile["locationId"]):
            mismatched.append("locationId")
        if _mismatch(professional_id, profile["professionalId"]):
            mismatched.append("professionalId")
        if _mismatch(modality_id, profile["modalityId"]):
            mismatched.append("modalityId")
        if _mismatch(appointment_type_id, profile["appointmentTypeId"]):
            mismatched.append("appointmentTypeId")
        if mismatched:
            raise booking_profile_not_allowed(mismatched)
        return {
            "locationId": profile["locationId"],
            "professionalId": profile["professionalId"],
            "modalityId": profile["modalityId"] if require_modality else None,
            "appointmentTypeId": profile["appointmentTypeId"],
            "locationLabel": profile["locationName"] or profile["locationId"],
            "professionalLabel": profile["professionalName"] or profile["professionalId"],
            "modalityLabel": profile["modalityName"] or profile["modalityId"],
            "appointmentTypeLabel": profile["appointmentTypeName"]
            or profile["appointmentTypeId"],
        }

    missing: list[str] = []
    if not location_id:
        missing.append("locationId")
    if not professional_id:
        missing.append("professionalId")
    if require_modality and not modality_id:
        missing.append("modalityId")
    if missing:
        raise invalid_request(
            "Faltan campos obligatorios: " + ", ".join(missing),
            fields=missing,
        )
    return {
        "locationId": str(location_id),
        "professionalId": str(professional_id),
        "modalityId": str(modality_id) if modality_id is not None else None,
        "appointmentTypeId": str(appointment_type_id) if appointment_type_id else None,
        "locationLabel": str(location_id),
        "professionalLabel": str(professional_id),
        "modalityLabel": str(modality_id) if modality_id is not None else None,
        "appointmentTypeLabel": str(appointment_type_id) if appointment_type_id else None,
    }


def resolve_availability_targets(
    settings: Settings,
    *,
    location_id: str | None,
    professional_id: str | None,
) -> tuple[str, str]:
    selection = resolve_booking_selection(
        settings,
        location_id=location_id,
        professional_id=professional_id,
        modality_id=None,
        appointment_type_id=None,
        require_modality=False,
    )
    return str(selection["locationId"]), str(selection["professionalId"])


def resolve_availability_dates(
    settings: Settings,
    *,
    start_date: str | None,
    end_date: str | None,
) -> tuple[str, str]:
    """Valida fechas y aplica el rango por defecto de N días si el perfil está activo."""
    today = today_local(settings.timezone)
    if start_date is None and end_date is None and not settings.booking_profile_enabled:
        raise invalid_request("startDate y endDate son obligatorios.")
    try:
        start = parse_iso_date(start_date) if start_date is not None else today
        if end_date is not None:
            end = parse_iso_date(end_date)
        elif settings.booking_profile_enabled:
            end = start + timedelta(days=settings.booking_default_days - 1)
        else:
            raise invalid_request("endDate es obligatorio.")
    except ValueError as exc:
        raise invalid_request(str(exc)) from exc

    if end < start:
        raise invalid_request("La fecha final no puede ser anterior a la fecha inicial.")
    if start < today:
        raise invalid_request("La fecha inicial no puede ser anterior a la fecha actual.")
    if end > add_months(start, 2):
        raise invalid_request(
            "El rango de fechas no puede superar dos meses desde la fecha inicial."
        )
    return start.isoformat(), end.isoformat()
