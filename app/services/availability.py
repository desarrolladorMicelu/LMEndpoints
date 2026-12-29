"""Servicio de disponibilidad (HiMed es la única fuente de verdad)."""

from __future__ import annotations

from app.core.config import Settings
from app.core.dates import parse_iso_date
from app.core.errors import AppError, appointment_not_available
from app.core.logging import get_logger
from app.integrations.himed.types import HiMedClientProtocol
from app.services.booking_profile import (
    resolve_availability_dates,
    resolve_availability_targets,
)
from app.services.errors import map_himed_exception

logger = get_logger("services.availability")


class AvailabilityService:
    def __init__(self, settings: Settings, himed: HiMedClientProtocol) -> None:
        self.settings = settings
        self.himed = himed

    def check_availability(
        self,
        *,
        professional_id: str | None = None,
        location_id: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        request_id: str | None = None,
    ) -> dict:
        resolved_location, resolved_professional = resolve_availability_targets(
            self.settings, location_id=location_id, professional_id=professional_id
        )
        start_iso, end_iso = resolve_availability_dates(
            self.settings, start_date=start_date, end_date=end_date
        )
        start = parse_iso_date(start_iso)
        end = parse_iso_date(end_iso)
        try:
            slots = self.himed.consultar_disponibilidad(
                professional_id=resolved_professional,
                location_id=resolved_location,
                start_date=start_iso,
                end_date=end_iso,
            )
        except Exception as exc:  # noqa: BLE001
            raise map_himed_exception(exc) from exc

        normalized = [
            {
                "date": slot.date,
                "startTime": slot.start_time,
                "duration": slot.duration,
                "label": slot.label,
            }
            for slot in slots
            if start.isoformat() <= slot.date <= end.isoformat()
        ]
        logger.info(
            "availability_checked",
            requestId=request_id,
            slotCount=len(normalized),
            environment=self.settings.himed_env,
            bookingProfile=self.settings.booking_profile_enabled,
        )
        return {
            "range": {"startDate": start_iso, "endDate": end_iso},
            "timezone": self.settings.timezone,
            "slots": normalized,
            "count": len(normalized),
        }

    def ensure_slot_available(
        self,
        *,
        professional_id: str,
        location_id: str,
        appointment_date: str,
        start_time: str,
        request_id: str | None = None,
    ) -> None:
        """Verifica que el horario exacto exista en la disponibilidad de HiMed.

        Lanza APPOINTMENT_NOT_AVAILABLE si no está; propaga errores HiMed si
        no se pudo consultar.
        """
        try:
            slots = self.himed.consultar_disponibilidad(
                professional_id=professional_id,
                location_id=location_id,
                start_date=appointment_date,
                end_date=appointment_date,
            )
        except Exception as exc:  # noqa: BLE001
            raise map_himed_exception(exc) from exc

        if not any(
            slot.date == appointment_date and slot.start_time == start_time for slot in slots
        ):
            raise appointment_not_available()

    def slot_available_or_false(self, **kwargs) -> bool:
        try:
            self.ensure_slot_available(**kwargs)
            return True
        except AppError as exc:
            if exc.code == "APPOINTMENT_NOT_AVAILABLE":
                return False
            raise
