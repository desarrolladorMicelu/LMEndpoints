"""Cliente HTTP reutilizable para la API Autoagendamiento de HiMed.

Un único endpoint POST; la acción se determina por el campo `accion`.
Las credenciales (codigo_servicio, token) se envían en el cuerpo JSON.
"""

from __future__ import annotations

import json
import time
from datetime import timedelta
from typing import Any
from urllib.parse import urlparse

import httpx

from app.core.config import Settings
from app.core.dates import (
    format_dmy_hyphen,
    format_dmy_slash,
    parse_himed_date,
    parse_himed_time,
    parse_iso_date,
    parse_time,
)
from app.core.logging import get_logger
from app.integrations.himed.types import (
    Appointment,
    AppointmentType,
    AvailabilitySlot,
    CancelAppointmentResult,
    CreateAppointmentPayload,
    CreateAppointmentResult,
    HiMedAuthError,
    HiMedInvalidResponse,
    HiMedOperationFailed,
    HiMedTimeout,
    HiMedUnavailable,
    Location,
    Modality,
    PatientExistence,
    Professional,
    Specialty,
)

logger = get_logger("himed.client")

AUTH_ERROR_HINTS = (
    "token",
    "código de servicio",
    "codigo de servicio",
    "no se encontró el código",
    "credencial",
    "no autorizado",
)

STATUS_CODE_MAP = {
    1: "scheduled",
    5: "scheduled",
    8: "scheduled",
    10: "scheduled",
    12: "scheduled",
    2: "cancelled",
    9: "cancelled",
    11: "cancelled",
    13: "cancelled",
    3: "attended",
    6: "attended",
    4: "no_show",
    7: "paid",
}


def _int_if_digits(value: Any) -> Any:
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return value


def _message_from(data: Any) -> str | None:
    if isinstance(data, dict):
        for key in ("mensaje", "message"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        error_value = data.get("error")
        if isinstance(error_value, str):
            candidate = error_value.strip()
            lowered = candidate.lower()
            if (
                candidate
                and len(candidate) <= 200
                and "traceback" not in lowered
                and "file \"" not in lowered
                and "views.py" not in lowered
            ):
                return candidate
    return None


class HiMedHttpClient:
    """Cliente de la API Autoagendamiento (acciones vía campo `accion`)."""

    def __init__(
        self,
        settings: Settings,
        *,
        http_client: httpx.Client | None = None,
        base_url: str | None = None,
        codigo_servicio: str | None = None,
        token: str | None = None,
    ) -> None:
        self.settings = settings
        self.base_url = (base_url or settings.himed_base_url).strip()
        self.codigo_servicio = codigo_servicio or settings.himed_codigo_servicio
        self.token = token or settings.himed_token
        if not self.base_url:
            raise HiMedUnavailable(
                "URL de HiMed no configurada para el entorno seleccionado."
            )
        if not self.codigo_servicio or not self.token:
            raise HiMedAuthError(
                "Credenciales de HiMed no configuradas para el entorno seleccionado."
            )

        parsed = urlparse(self.base_url)
        if parsed.scheme not in {"http", "https"}:
            raise HiMedUnavailable("URL de HiMed inválida.")

        self._owns_client = http_client is None
        timeout = httpx.Timeout(
            settings.himed_timeout_seconds,
            connect=settings.himed_connect_timeout_seconds,
        )
        self._client = http_client or httpx.Client(
            timeout=timeout,
            follow_redirects=False,
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "LM-Dermatologica-Integration/1.0",
            },
        )
        if http_client is not None:
            self._client.timeout = timeout

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    # --- Núcleo HTTP ---

    def _build_body(self, action: str, payload: dict[str, Any]) -> dict[str, Any]:
        # Las credenciales entregadas por HiMed ya están procesadas (SHA-256 según docs).
        # No se aplica ningún hash adicional.
        body: dict[str, Any] = {
            "accion": action,
            "codigo_servicio": self.codigo_servicio,
            "token": self.token,
        }
        body.update(payload)
        return body

    def _post(
        self,
        action: str,
        payload: dict[str, Any],
        *,
        is_read: bool,
    ) -> tuple[int, Any]:
        body = self._build_body(action, payload)
        attempts = 1 + (self.settings.himed_read_retries if is_read else 0)
        last_error: Exception | None = None

        for attempt in range(attempts):
            try:
                response = self._client.post(self.base_url, json=body)
            except httpx.TimeoutException as exc:
                last_error = exc
                logger.warning(
                    "himed_timeout", action=action, attempt=attempt + 1, environment=self.settings.himed_env
                )
                if attempt + 1 < attempts:
                    time.sleep(0.2 * (attempt + 1))
                    continue
                raise HiMedTimeout("Tiempo de espera agotado al comunicarse con HiMed.") from exc
            except httpx.HTTPError as exc:
                last_error = exc
                logger.warning(
                    "himed_transport_error",
                    action=action,
                    attempt=attempt + 1,
                    errorType=type(exc).__name__,
                )
                if attempt + 1 < attempts:
                    time.sleep(0.2 * (attempt + 1))
                    continue
                raise HiMedUnavailable("No fue posible conectar con HiMed.") from exc

            try:
                data = response.json() if response.content else None
            except (json.JSONDecodeError, ValueError):
                data = None

            message = _message_from(data) or ""
            lowered = message.lower()

            has_auth_hint = any(hint in lowered for hint in AUTH_ERROR_HINTS)
            if response.status_code in (401, 403):
                if has_auth_hint or not message:
                    raise HiMedAuthError(
                        "HiMed rechazó las credenciales o la acción solicitada.",
                        details={"himedStatus": response.status_code},
                    )
                # HiMed devuelve 401 también para campos obligatorios faltantes.
                raise HiMedOperationFailed(message, raw_message=message)
            if has_auth_hint:
                raise HiMedAuthError(
                    "HiMed rechazó las credenciales o la acción solicitada.",
                    details={"himedStatus": response.status_code},
                )

            if response.status_code >= 500 or response.status_code == 429:
                if attempt + 1 < attempts:
                    time.sleep(0.2 * (attempt + 1))
                    continue
                raise HiMedUnavailable(
                    "HiMed no se encuentra disponible temporalmente.",
                    details={"himedStatus": response.status_code},
                )

            if response.status_code == 408:
                if not is_read:
                    raise HiMedTimeout("Tiempo de espera agotado en HiMed.")
                if attempt + 1 < attempts:
                    time.sleep(0.2 * (attempt + 1))
                    continue
                raise HiMedTimeout("Tiempo de espera agotado en HiMed.")

            if data is None:
                raise HiMedInvalidResponse(
                    "HiMed devolvió una respuesta que no es JSON válido.",
                    ambiguous=not is_read,
                )

            if response.status_code >= 400:
                if is_read and "no se encuentra registrado" in lowered:
                    return response.status_code, data
                if message:
                    raise HiMedOperationFailed(message, raw_message=message)
                raise HiMedInvalidResponse(
                    f"HiMed rechazó la solicitud (HTTP {response.status_code}).",
                    ambiguous=False,
                )

            return response.status_code, data

        raise HiMedUnavailable("No fue posible comunicarse con HiMed.") from last_error

    @staticmethod
    def _extract_list(action: str, data: Any) -> list[Any]:
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            if data.get("success") is False:
                message = _message_from(data) or "Operación rechazada por HiMed."
                raise HiMedOperationFailed(message)
            for key in ("data", "datos", "resultado", "respuesta"):
                if isinstance(data.get(key), list):
                    return data[key]
            message = _message_from(data)
            if message:
                raise HiMedOperationFailed(message)
        raise HiMedInvalidResponse(f"Respuesta inesperada de HiMed en {action}.")

    # --- Acciones ---

    def existe_paciente(self, patient_id: str) -> PatientExistence:
        _status, data = self._post("existePaciente", {"idPaciente": patient_id}, is_read=True)

        if isinstance(data, list):
            for item in data:
                if not isinstance(item, dict):
                    continue
                cantidad = item.get("cantidad")
                full_name = item.get("nombre")
                if full_name or (isinstance(cantidad, (int, float)) and cantidad >= 1):
                    return PatientExistence(
                        exists=True,
                        full_name=str(full_name).strip() if full_name else None,
                        entity_id=(
                            str(item.get("idEntidad")).strip()
                            if item.get("idEntidad") is not None
                            else None
                        ),
                    )
            return PatientExistence(exists=False)

        if isinstance(data, dict):
            if data.get("success") is False:
                message = _message_from(data) or "Consulta rechazada."
                if "no se encuentra registrado" in message.lower():
                    return PatientExistence(exists=False)
                raise HiMedOperationFailed(message)
            cantidad = data.get("cantidad")
            if data.get("nombre") or (isinstance(cantidad, (int, float)) and cantidad >= 1):
                return PatientExistence(
                    exists=True,
                    full_name=str(data.get("nombre")).strip() if data.get("nombre") else None,
                    entity_id=(
                        str(data.get("idEntidad")).strip()
                        if data.get("idEntidad") is not None
                        else None
                    ),
                )
            message = _message_from(data) or ""
            if (isinstance(cantidad, (int, float)) and cantidad == 0) or "no se encuentra registrado" in message.lower():
                return PatientExistence(exists=False)
            raise HiMedInvalidResponse("Respuesta inesperada de HiMed en existePaciente.")

        raise HiMedInvalidResponse("Respuesta inesperada de HiMed en existePaciente.")

    def listar_sedes(self) -> list[Location]:
        _status, data = self._post("listarSedes", {}, is_read=True)
        items = self._extract_list("listarSedes", data)
        result: list[Location] = []
        for item in items:
            if not isinstance(item, dict) or item.get("idSede") is None:
                continue
            result.append(
                Location(
                    id=str(item.get("idSede")),
                    name=str(item.get("sede") or "").strip(),
                    phone=str(item["telefono"]).strip() if item.get("telefono") else None,
                    mobile=str(item["celular"]).strip() if item.get("celular") else None,
                )
            )
        return result

    def listar_especialidades(self, location_id: str) -> list[Specialty]:
        _status, data = self._post(
            "listarEspecialidades", {"idSede": _int_if_digits(location_id)}, is_read=True
        )
        items = self._extract_list("listarEspecialidades", data)
        result: list[Specialty] = []
        for item in items:
            if not isinstance(item, dict) or item.get("idEspecialidad") is None:
                continue
            result.append(
                Specialty(
                    id=str(item.get("idEspecialidad")),
                    description=str(item.get("descripcion") or "").strip(),
                )
            )
        return result

    def listar_usuarios(self, location_id: str, specialty_id: str) -> list[Professional]:
        _status, data = self._post(
            "listarUsuarios",
            {"idSede": _int_if_digits(location_id), "idEspecialidad": str(specialty_id)},
            is_read=True,
        )
        items = self._extract_list("listarUsuarios", data)
        result: list[Professional] = []
        for item in items:
            if not isinstance(item, dict) or item.get("idUsuario") is None:
                continue
            result.append(
                Professional(
                    id=str(item.get("idUsuario")),
                    name=str(item.get("usuario") or "").strip(),
                    specialty=str(item["especialidad"]).strip() if item.get("especialidad") else None,
                )
            )
        return result

    def listar_modalidades(self, professional_id: str, location_id: str) -> list[Modality]:
        _status, data = self._post(
            "listarModalidades",
            {"idUsuario": str(professional_id), "idSede": str(location_id)},
            is_read=True,
        )
        items = self._extract_list("listarModalidades", data)
        result: list[Modality] = []
        for item in items:
            if not isinstance(item, dict) or item.get("idModalidad") is None:
                continue
            result.append(
                Modality(
                    id=str(item.get("idModalidad")),
                    description=str(item.get("descripcion") or "").strip(),
                )
            )
        return result

    def listar_tipos_citas(self, professional_id: str) -> list[AppointmentType]:
        _status, data = self._post(
            "listarTiposCitas", {"idUsuario": str(professional_id)}, is_read=True
        )
        items = self._extract_list("listarTiposCitas", data)
        result: list[AppointmentType] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            type_id = item.get("ID", item.get("idTipoCita", item.get("id")))
            if type_id is None:
                continue
            result.append(
                AppointmentType(
                    id=str(type_id),
                    name=str(item.get("nombre") or "").strip(),
                    recommendation=(
                        str(item["recomendacion"]).strip()
                        if item.get("recomendacion")
                        else None
                    ),
                )
            )
        return result

    def consultar_disponibilidad(
        self,
        *,
        professional_id: str,
        location_id: str,
        start_date: str,
        end_date: str,
        patient_id: str | None = None,
    ) -> list[AvailabilitySlot]:
        start = parse_iso_date(start_date)
        end = parse_iso_date(end_date)
        if end < start:
            raise ValueError("La fecha final no puede ser anterior a la fecha inicial.")
        # HiMed devuelve error 400/500 cuando fechaInicial == fechaFinal.
        # Se consulta hasta el día siguiente y se filtra al rango solicitado.
        request_end = end if end > start else start + timedelta(days=1)
        payload: dict[str, Any] = {
            self.settings.himed_availability_professional_field: str(professional_id),
            "fechaInicial": format_dmy_slash(start),
            "fechaFinal": format_dmy_slash(request_end),
            "idSede": str(location_id),
            "forma": self.settings.himed_availability_forma,
        }
        if self.settings.himed_availability_include_patient and patient_id:
            payload["idPaciente"] = str(patient_id)

        _status, data = self._post("consultarDisponibilidad", payload, is_read=True)
        # HiMed responde HTTP 200 con success=true y horario=false cuando no hay
        # programación en el rango: es disponibilidad vacía, no un error.
        if isinstance(data, dict):
            message = str(data.get("mensaje") or data.get("message") or "").lower()
            if data.get("horario") is False or "sin disponibilidad" in message:
                logger.info("himed_availability_empty", requestId=None)
                return []
        items = self._extract_list("consultarDisponibilidad", data)
        slots: list[AvailabilitySlot] = []
        seen: set[tuple[str, str]] = set()
        malformed = 0

        def normalize_duration(value: Any) -> str | None:
            if not value:
                return None
            try:
                return parse_himed_time(str(value))
            except ValueError:
                return None

        for item in items:
            if not isinstance(item, dict):
                malformed += 1
                continue
            if item.get("success") is False:
                continue
            # Formato sandbox (forma=array): un objeto por día con lista "horas".
            if isinstance(item.get("horas"), list):
                try:
                    slot_date = parse_himed_date(str(item.get("fecha", "")))
                except ValueError:
                    malformed += 1
                    continue
                duration = normalize_duration(
                    item.get("tiempoIntervalos") or item.get("duracion") or item.get("duraccion")
                )
                for raw_hour in item["horas"]:
                    try:
                        slot_time = parse_himed_time(str(raw_hour))
                    except ValueError:
                        malformed += 1
                        continue
                    key = (slot_date, slot_time)
                    if key in seen:
                        continue
                    seen.add(key)
                    slots.append(
                        AvailabilitySlot(
                            date=slot_date,
                            start_time=slot_time,
                            duration=duration,
                            label=f"{slot_date} {slot_time[:5]}",
                        )
                    )
                continue
            # Formato plano (documentado y forma=texto): {fecha, hora, duraccion/duracion}
            try:
                slot_date = parse_himed_date(str(item.get("fecha", "")))
                slot_time = parse_himed_time(str(item.get("hora", "")))
            except ValueError:
                malformed += 1
                continue
            key = (slot_date, slot_time)
            if key in seen:
                continue
            seen.add(key)
            duration = normalize_duration(
                item.get("duracion") or item.get("duraccion")
            )
            slots.append(
                AvailabilitySlot(
                    date=slot_date,
                    start_time=slot_time,
                    duration=duration,
                    label=str(item.get("disponibilidad")) if item.get("disponibilidad") else None,
                )
            )

        if malformed and not slots:
            raise HiMedInvalidResponse(
                "HiMed devolvió una disponibilidad con formato no reconocido."
            )
        if malformed:
            logger.warning("himed_availability_malformed_slots", malformed=malformed)
        return [
            slot for slot in slots if start.isoformat() <= slot.date <= end.isoformat()
        ]

    def crear_cita(self, payload: CreateAppointmentPayload) -> CreateAppointmentResult:
        body: dict[str, Any] = {
            "fechaCita": format_dmy_hyphen(parse_iso_date(payload.date)),
            "horaInicioCita": parse_time(payload.start_time).strftime("%H:%M:%S"),
            "idSede": _int_if_digits(payload.location_id),
            "idUsuario": str(payload.professional_id),
            "idPaciente": str(payload.patient_id),
            "modalidadAtencion": _int_if_digits(payload.modality_id),
            "parentescoPideCita": int(payload.parentesco_pide_cita),
            "tipo": payload.tipo,
            "strModulo": "himed",
        }
        if payload.appointment_type_id:
            body["idTipoCita"] = _int_if_digits(payload.appointment_type_id)
        if payload.observaciones:
            body["observaciones"] = payload.observaciones
        if payload.nombre_pide_cita:
            body["nombrePideCita"] = payload.nombre_pide_cita
        if payload.apellido_pide_cita:
            body["apellidoPideCita"] = payload.apellido_pide_cita

        _status, data = self._post("CrearCita", body, is_read=False)

        if isinstance(data, list):
            for item in data:
                if isinstance(item, dict) and item.get("success") is True and item.get("idCita") is not None:
                    return CreateAppointmentResult(
                        success=True,
                        appointment_id=str(item.get("idCita")),
                        message=_message_from(item),
                    )
            raise HiMedInvalidResponse(
                "HiMed devolvió una respuesta inesperada al crear la cita.",
                ambiguous=True,
            )

        if not isinstance(data, dict):
            raise HiMedInvalidResponse(
                "HiMed devolvió una respuesta inesperada al crear la cita.",
                ambiguous=True,
            )

        if data.get("success") is True:
            appointment_id = data.get("idCita")
            if appointment_id is None:
                raise HiMedInvalidResponse(
                    "HiMed indicó éxito pero no devolvió idCita.", ambiguous=True
                )
            return CreateAppointmentResult(
                success=True,
                appointment_id=str(appointment_id),
                message=_message_from(data),
            )

        if data.get("success") is False:
            raise HiMedOperationFailed(
                _message_from(data) or "HiMed no pudo crear la cita.",
                raw_message=_message_from(data),
            )

        raise HiMedInvalidResponse(
            "HiMed devolvió una respuesta inesperada al crear la cita.",
            ambiguous=True,
        )

    def citas_paciente(self, patient_id: str, *, forma: str = "array") -> list[Appointment]:
        _status, data = self._post(
            "citasPaciente",
            {"idPaciente": str(patient_id), "forma": forma},
            is_read=True,
        )
        items = self._extract_list("citasPaciente", data)
        appointments: list[Appointment] = []
        for item in items:
            if not isinstance(item, dict) or item.get("idCita") is None:
                continue
            status_code: int | None = None
            raw_status = item.get("estadoCita")
            if raw_status is not None:
                try:
                    status_code = int(raw_status)
                except (TypeError, ValueError):
                    status_code = None
            appointment_date: str | None = None
            if item.get("fechaCita"):
                try:
                    appointment_date = parse_himed_date(str(item["fechaCita"]))
                except ValueError:
                    appointment_date = None
            appointment_time: str | None = None
            if item.get("horaCita"):
                try:
                    appointment_time = parse_himed_time(str(item["horaCita"]))
                except ValueError:
                    appointment_time = None

            professional: str | None = None
            professional_id: str | None = None
            specialty: str | None = None
            office: str | None = None
            has_typed_levels = any(
                item.get(f"tipo_elemento_nive{i}") is not None for i in range(1, 5)
            )
            if has_typed_levels:
                for i in range(1, 5):
                    raw_type = item.get(f"tipo_elemento_nive{i}") or item.get(
                        f"tipo_elemento_nivel{i}"
                    )
                    element_name = item.get(f"elemento{i}")
                    if not element_name:
                        continue
                    element_type = str(raw_type).strip().lower() if raw_type is not None else ""
                    name = str(element_name).strip()
                    if element_type in {"usuario", "profesional"} and professional is None:
                        professional = name
                        raw_level_id = item.get(f"nivel{i}")
                        if raw_level_id not in (None, "", 0, "0"):
                            professional_id = str(raw_level_id).strip()
                    elif element_type in {"especialidad"} and specialty is None:
                        specialty = name
                    elif (
                        element_type in {"consultorio", "servicio", "equipo_medico", "equipo médico"}
                        and office is None
                    ):
                        office = name
            else:
                # Compatibilidad con ejemplos documentados sin tipo_elemento_nive*
                office = str(item.get("elemento1")).strip() if item.get("elemento1") else None
                specialty = str(item.get("elemento2")).strip() if item.get("elemento2") else None
                professional = str(item.get("elemento3")).strip() if item.get("elemento3") else None

            appointments.append(
                Appointment(
                    id=str(item.get("idCita")),
                    date=appointment_date,
                    time=appointment_time,
                    modality=str(item.get("modalidad")).strip() if item.get("modalidad") else None,
                    status_code=status_code,
                    status=STATUS_CODE_MAP.get(status_code, "unknown") if status_code is not None else "unknown",
                    location=str(item.get("sede")).strip() if item.get("sede") else None,
                    professional=professional or None,
                    specialty=specialty or None,
                    office=office or None,
                    recommendation=(
                        str(item.get("recomendacion")).strip()
                        if item.get("recomendacion")
                        else None
                    ),
                    patient_id=str(item.get("idPaciente")) if item.get("idPaciente") is not None else None,
                    professional_id=professional_id,
                )
            )
        return appointments

    def cancelar_cita(self, appointment_id: str, patient_id: str) -> CancelAppointmentResult:
        _status, data = self._post(
            "cancelarCita",
            {"idCita": _int_if_digits(appointment_id), "idPaciente": str(patient_id)},
            is_read=False,
        )
        if isinstance(data, dict):
            if data.get("success") is True:
                return CancelAppointmentResult(success=True, message=_message_from(data))
            if data.get("success") is False:
                raise HiMedOperationFailed(
                    _message_from(data) or "HiMed no pudo cancelar la cita.",
                    raw_message=_message_from(data),
                )
        if isinstance(data, list):
            for item in data:
                if isinstance(item, dict) and item.get("success") is True:
                    return CancelAppointmentResult(success=True, message=_message_from(item))
                if isinstance(item, dict) and item.get("success") is False:
                    raise HiMedOperationFailed(
                        _message_from(item) or "HiMed no pudo cancelar la cita."
                    )
        raise HiMedInvalidResponse(
            "HiMed devolvió una respuesta inesperada al cancelar la cita.",
            ambiguous=True,
        )
