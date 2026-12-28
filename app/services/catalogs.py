"""Servicio de catálogos (sedes, especialidades, profesionales, modalidades, tipos)."""

from __future__ import annotations

from typing import Any

from app.core.config import Settings
from app.core.logging import get_logger
from app.integrations.himed.types import HiMedClientProtocol, HiMedOperationFailed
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

    def booking_catalog(
        self,
        *,
        location_id: str | None = None,
        specialty_id: str | None = None,
        professional_id: str | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        """Catálogo completo de agendamiento en una sola llamada para GHL.

        Consulta HiMed internamente y devuelve listas planas con IDs padre para
        que el asistente pueda encadenar selección -> disponibilidad -> cita sin
        configurar 5 acciones API Call separadas.

        Los errores de autenticación/conectividad/tiempo se propagan. Un
        `HiMedOperationFailed` en una rama (p. ej. profesional sin modalidades
        configuradas) se registra en `warnings` y no bloquea el resto.
        """
        warnings: list[dict[str, Any]] = []

        try:
            locations_raw = self.himed.listar_sedes()
        except Exception as exc:  # noqa: BLE001
            raise map_himed_exception(exc) from exc

        if location_id:
            locations_raw = [item for item in locations_raw if item.id == location_id]

        locations_out: list[dict[str, Any]] = []
        specialties_out: list[dict[str, Any]] = []
        professionals_out: list[dict[str, Any]] = []
        modalities_out: list[dict[str, Any]] = []
        appointment_types_out: list[dict[str, Any]] = []

        modalities_cache: dict[tuple[str, str], list[Any]] = {}
        types_cache: dict[str, list[Any]] = {}
        seen_professional_keys: set[tuple[str, str, str]] = set()
        seen_modality_keys: set[tuple[str, str, str]] = set()
        seen_type_keys: set[tuple[str, str]] = set()

        for location in locations_raw:
            locations_out.append(
                {
                    "locationId": location.id,
                    "name": location.name,
                    "phone": location.phone,
                    "mobile": location.mobile,
                }
            )

            try:
                specialties_raw = self.himed.listar_especialidades(location.id)
            except HiMedOperationFailed as exc:
                warnings.append(
                    {
                        "scope": "specialties",
                        "locationId": location.id,
                        "message": exc.message[:200],
                    }
                )
                continue
            except Exception as exc:  # noqa: BLE001
                raise map_himed_exception(exc) from exc

            if specialty_id:
                specialties_raw = [item for item in specialties_raw if item.id == specialty_id]

            for specialty in specialties_raw:
                specialties_out.append(
                    {
                        "specialtyId": specialty.id,
                        "locationId": location.id,
                        "name": specialty.description,
                    }
                )

                try:
                    professionals_raw = self.himed.listar_usuarios(location.id, specialty.id)
                except HiMedOperationFailed as exc:
                    warnings.append(
                        {
                            "scope": "professionals",
                            "locationId": location.id,
                            "specialtyId": specialty.id,
                            "message": exc.message[:200],
                        }
                    )
                    continue
                except Exception as exc:  # noqa: BLE001
                    raise map_himed_exception(exc) from exc

                if professional_id:
                    professionals_raw = [
                        item for item in professionals_raw if item.id == professional_id
                    ]

                for professional in professionals_raw:
                    prof_key = (location.id, specialty.id, professional.id)
                    if prof_key not in seen_professional_keys:
                        seen_professional_keys.add(prof_key)
                        professionals_out.append(
                            {
                                "professionalId": professional.id,
                                "locationId": location.id,
                                "specialtyId": specialty.id,
                                "name": professional.name,
                            }
                        )

                    modality_key = (location.id, professional.id)
                    if modality_key not in modalities_cache:
                        try:
                            modalities_cache[modality_key] = self.himed.listar_modalidades(
                                professional.id, location.id
                            )
                        except HiMedOperationFailed as exc:
                            modalities_cache[modality_key] = []
                            warnings.append(
                                {
                                    "scope": "modalities",
                                    "locationId": location.id,
                                    "professionalId": professional.id,
                                    "message": exc.message[:200],
                                }
                            )
                        except Exception as exc:  # noqa: BLE001
                            raise map_himed_exception(exc) from exc
                    for modality in modalities_cache[modality_key]:
                        m_key = (location.id, professional.id, modality.id)
                        if m_key in seen_modality_keys:
                            continue
                        seen_modality_keys.add(m_key)
                        modalities_out.append(
                            {
                                "modalityId": modality.id,
                                "locationId": location.id,
                                "professionalId": professional.id,
                                "name": modality.description,
                            }
                        )

                    if professional.id not in types_cache:
                        try:
                            types_cache[professional.id] = self.himed.listar_tipos_citas(
                                professional.id
                            )
                        except HiMedOperationFailed as exc:
                            types_cache[professional.id] = []
                            warnings.append(
                                {
                                    "scope": "appointmentTypes",
                                    "professionalId": professional.id,
                                    "message": exc.message[:200],
                                }
                            )
                        except Exception as exc:  # noqa: BLE001
                            raise map_himed_exception(exc) from exc
                    for appointment_type in types_cache[professional.id]:
                        t_key = (professional.id, appointment_type.id)
                        if t_key in seen_type_keys:
                            continue
                        seen_type_keys.add(t_key)
                        appointment_types_out.append(
                            {
                                "appointmentTypeId": appointment_type.id,
                                "professionalId": professional.id,
                                "name": appointment_type.name,
                                "recommendation": appointment_type.recommendation,
                            }
                        )

        data = {
            "locations": locations_out,
            "specialties": specialties_out,
            "professionals": professionals_out,
            "modalities": modalities_out,
            "appointmentTypes": appointment_types_out,
            "counts": {
                "locations": len(locations_out),
                "specialties": len(specialties_out),
                "professionals": len(professionals_out),
                "modalities": len(modalities_out),
                "appointmentTypes": len(appointment_types_out),
            },
            "warnings": warnings,
        }
        logger.info(
            "booking_catalog_built",
            requestId=request_id,
            counts=data["counts"],
            warningCount=len(warnings),
        )
        return data
