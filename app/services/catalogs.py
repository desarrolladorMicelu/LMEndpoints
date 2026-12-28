"""Servicio de catálogos (sedes, especialidades, profesionales, modalidades, tipos)."""

from __future__ import annotations

from app.core.config import Settings
from app.core.logging import get_logger
from app.integrations.himed.types import HiMedClientProtocol
from app.services.errors import map_himed_exception

logger = get_logger("services.catalogs")


class CatalogService:
    def __init__(self, settings: Settings, himed: HiMedClientProtocol) -> None:
        self.settings = settings
        self.himed = himed

    def locations(self) -> list[dict]:
        try:
            items = self.himed.listar_sedes()
        except Exception as exc:  # noqa: BLE001
            raise map_himed_exception(exc) from exc
        return [
            {
                "locationId": item.id,
                "name": item.name,
                "phone": item.phone,
                "mobile": item.mobile,
            }
            for item in items
        ]

    def specialties(self, location_id: str) -> list[dict]:
        try:
            items = self.himed.listar_especialidades(location_id)
        except Exception as exc:  # noqa: BLE001
            raise map_himed_exception(exc) from exc
        return [
            {"specialtyId": item.id, "description": item.description} for item in items
        ]

    def professionals(self, location_id: str, specialty_id: str) -> list[dict]:
        try:
            items = self.himed.listar_usuarios(location_id, specialty_id)
        except Exception as exc:  # noqa: BLE001
            raise map_himed_exception(exc) from exc
        return [
            {
                "professionalId": item.id,
                "name": item.name,
                "specialty": item.specialty,
            }
            for item in items
        ]

    def modalities(self, professional_id: str, location_id: str) -> list[dict]:
        try:
            items = self.himed.listar_modalidades(professional_id, location_id)
        except Exception as exc:  # noqa: BLE001
            raise map_himed_exception(exc) from exc
        return [
            {"modalityId": item.id, "description": item.description} for item in items
        ]

    def appointment_types(self, professional_id: str) -> list[dict]:
        try:
            items = self.himed.listar_tipos_citas(professional_id)
        except Exception as exc:  # noqa: BLE001
            raise map_himed_exception(exc) from exc
        return [
            {
                "appointmentTypeId": item.id,
                "name": item.name,
                "recommendation": item.recommendation,
            }
            for item in items
        ]
