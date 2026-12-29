"""Servicio de catálogos (sedes, especialidades, profesionales, modalidades, tipos)."""

from __future__ import annotations

import unicodedata
from typing import Any

from app.core.config import Settings
from app.core.logging import get_logger
from app.integrations.himed.types import HiMedClientProtocol, HiMedOperationFailed
from app.services.errors import map_himed_exception

logger = get_logger("services.catalogs")


def _normalize_match(value: Any) -> str:
    decomposed = unicodedata.normalize("NFKD", str(value or ""))
    ascii_text = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    cleaned = "".join(ch if ch.isalnum() else " " for ch in ascii_text.lower())
    return " ".join(cleaned.split())


def _matches_filter(raw_filter: str, identifier: str, name: str | None) -> bool:
    needle = _normalize_match(raw_filter)
    if not needle:
        return True
    if _normalize_match(identifier) == needle:
        return True
    if name and needle in _normalize_match(name):
        return True
    return False


def _log_filter(value: str | None) -> str | None:
    if value is None:
        return None
    return str(value)[:100]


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

        Consulta HiMed internamente y devuelve listas planas con IDs padre.
        Los filtros opcionales aceptan ID o nombre (sin distinguir acentos).
        Si un filtro no coincide con ninguna opción se registra una advertencia
        y se devuelve el catálogo sin aplicar ese filtro, para evitar que un
        agente/LLM deje el resultado vacío por enviar un nombre o valor inválido.

        Los errores de autenticación/conectividad/tiempo se propagan. Un
        HiMedOperationFailed en una rama (p. ej. profesional sin modalidades
        configuradas) se registra en warnings y no bloquea el resto.
        """
        warnings: list[dict[str, Any]] = []
        filters = {
            "locationId": _log_filter(location_id),
            "specialtyId": _log_filter(specialty_id),
            "professionalId": _log_filter(professional_id),
        }
        logger.info("booking_catalog_requested", requestId=request_id, filters=filters)

        try:
            locations_raw = self.himed.listar_sedes()
        except Exception as exc:  # noqa: BLE001
            raise map_himed_exception(exc) from exc

        locations_total = len(locations_raw)
        if location_id:
            matched_locations = [
                item
                for item in locations_raw
                if _matches_filter(location_id, item.id, item.name)
            ]
            if matched_locations:
                locations_raw = matched_locations
            else:
                warnings.append(
                    {
                        "scope": "filter",
                        "filter": "locationId",
                        "message": "El filtro de sede no coincidió; se devuelve el catálogo completo.",
                    }
                )
        logger.info(
            "booking_catalog_locations",
            requestId=request_id,
            totalLocations=locations_total,
            locationsAfterFilter=len(locations_raw),
        )

        # Fase 1: construir árbol sedes -> especialidades -> profesionales
        tree: list[tuple[Any, list[tuple[Any, list[Any]]]]] = []
        for location in locations_raw:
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
                specialties_raw = []
            except Exception as exc:  # noqa: BLE001
                raise map_himed_exception(exc) from exc

            specialty_entries: list[tuple[Any, list[Any]]] = []
            for specialty in specialties_raw:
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
                    professionals_raw = []
                except Exception as exc:  # noqa: BLE001
                    raise map_himed_exception(exc) from exc
                specialty_entries.append((specialty, professionals_raw))
            tree.append((location, specialty_entries))

        specialties_before = sum(len(entries) for _, entries in tree)
        if specialty_id:
            matched_any = any(
                _matches_filter(specialty_id, specialty.id, specialty.description)
                for _, entries in tree
                for specialty, _ in entries
            )
            if matched_any:
                tree = [
                    (location, filtered_entries)
                    for location, entries in tree
                    if (
                        filtered_entries := [
                            (specialty, professionals)
                            for specialty, professionals in entries
                            if _matches_filter(specialty_id, specialty.id, specialty.description)
                        ]
                    )
                ]
                logger.info(
                    "booking_catalog_filter_specialty",
                    requestId=request_id,
                    filter=filters["specialtyId"],
                    before=specialties_before,
                    after=sum(len(entries) for _, entries in tree),
                )
            else:
                warnings.append(
                    {
                        "scope": "filter",
                        "filter": "specialtyId",
                        "message": "El filtro de especialidad no coincidió; se devuelve el catálogo completo.",
                    }
                )

        professionals_before = sum(
            len(professionals) for _, entries in tree for _, professionals in entries
        )
        if professional_id:
            matched_any = any(
                _matches_filter(professional_id, professional.id, professional.name)
                for _, entries in tree
                for _, professionals in entries
                for professional in professionals
            )
            if matched_any:
                tree = [
                    (location, filtered_specialties)
                    for location, entries in tree
                    if (
                        filtered_specialties := [
                            (specialty, filtered_professionals)
                            for specialty, professionals in entries
                            if (
                                filtered_professionals := [
                                    professional
                                    for professional in professionals
                                    if _matches_filter(
                                        professional_id, professional.id, professional.name
                                    )
                                ]
                            )
                        ]
                    )
                ]
                logger.info(
                    "booking_catalog_filter_professional",
                    requestId=request_id,
                    filter=filters["professionalId"],
                    before=professionals_before,
                    after=sum(
                        len(professionals)
                        for _, entries in tree
                        for _, professionals in entries
                    ),
                )
            else:
                warnings.append(
                    {
                        "scope": "filter",
                        "filter": "professionalId",
                        "message": "El filtro de profesional no coincidió; se devuelve el catálogo completo.",
                    }
                )

        # Fase 2: construir salida plana + modalidades/tipos (deduplicados)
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

        for location, specialty_entries in tree:
            locations_out.append(
                {
                    "locationId": location.id,
                    "name": location.name,
                    "phone": location.phone,
                    "mobile": location.mobile,
                }
            )
            for specialty, professionals_raw in specialty_entries:
                specialties_out.append(
                    {
                        "specialtyId": specialty.id,
                        "locationId": location.id,
                        "name": specialty.description,
                    }
                )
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
            filters=filters,
            counts=data["counts"],
            warningCount=len(warnings),
        )
        return data
