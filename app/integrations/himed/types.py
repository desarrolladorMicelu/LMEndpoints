"""Tipos normalizados de HiMed (independientes de los nombres oficiales)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class PatientExistence:
    exists: bool
    full_name: str | None = None
    entity_id: str | None = None


@dataclass(frozen=True)
class Location:
    id: str
    name: str
    phone: str | None = None
    mobile: str | None = None


@dataclass(frozen=True)
class Specialty:
    id: str
    description: str


@dataclass(frozen=True)
class Professional:
    id: str
    name: str
    specialty: str | None = None


@dataclass(frozen=True)
class Modality:
    id: str
    description: str


@dataclass(frozen=True)
class AppointmentType:
    id: str
    name: str
    recommendation: str | None = None


@dataclass(frozen=True)
class AvailabilitySlot:
    date: str  # YYYY-MM-DD
    start_time: str  # HH:mm:ss
    duration: str | None = None  # HH:mm:ss
    label: str | None = None


@dataclass(frozen=True)
class Appointment:
    id: str
    date: str | None  # YYYY-MM-DD
    time: str | None  # HH:mm:ss
    modality: str | None
    status_code: int | None
    status: str
    location: str | None = None
    professional: str | None = None
    specialty: str | None = None
    office: str | None = None
    recommendation: str | None = None
    patient_id: str | None = None  # uso interno; no se expone en respuestas
    professional_id: str | None = None  # uso interno; no se expone en respuestas


@dataclass(frozen=True)
class CreateAppointmentPayload:
    patient_id: str
    location_id: str
    professional_id: str
    modality_id: str
    appointment_type_id: str | None
    date: str  # YYYY-MM-DD
    start_time: str  # HH:mm:ss
    parentesco_pide_cita: int = 15
    tipo: str = "paciente"
    observaciones: str | None = None
    nombre_pide_cita: str | None = None
    apellido_pide_cita: str | None = None


@dataclass(frozen=True)
class CreateAppointmentResult:
    success: bool
    appointment_id: str | None
    message: str | None = None


@dataclass(frozen=True)
class CancelAppointmentResult:
    success: bool
    message: str | None = None


class HiMedError(Exception):
    code = "HIMED_UNAVAILABLE"

    def __init__(self, message: str, *, details: dict | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}


class HiMedAuthError(HiMedError):
    code = "HIMED_AUTH_ERROR"


class HiMedUnavailable(HiMedError):
    code = "HIMED_UNAVAILABLE"


class HiMedTimeout(HiMedError):
    code = "HIMED_TIMEOUT"


class HiMedInvalidResponse(HiMedError):
    code = "HIMED_INVALID_RESPONSE"

    def __init__(self, message: str, *, ambiguous: bool = False) -> None:
        super().__init__(message)
        self.ambiguous = ambiguous


class HiMedOperationFailed(HiMedError):
    code = "HIMED_OPERATION_FAILED"

    def __init__(self, message: str, *, raw_message: str | None = None) -> None:
        super().__init__(message)
        self.raw_message = raw_message


class HiMedClientProtocol(Protocol):
    def existe_paciente(self, patient_id: str) -> PatientExistence: ...
    def listar_sedes(self) -> list[Location]: ...
    def listar_especialidades(self, location_id: str) -> list[Specialty]: ...
    def listar_usuarios(self, location_id: str, specialty_id: str) -> list[Professional]: ...
    def listar_modalidades(self, professional_id: str, location_id: str) -> list[Modality]: ...
    def listar_tipos_citas(self, professional_id: str) -> list[AppointmentType]: ...
    def consultar_disponibilidad(
        self,
        *,
        professional_id: str,
        location_id: str,
        start_date: str,
        end_date: str,
        patient_id: str | None = None,
    ) -> list[AvailabilitySlot]: ...
    def crear_cita(self, payload: CreateAppointmentPayload) -> CreateAppointmentResult: ...
    def citas_paciente(self, patient_id: str, *, forma: str = "array") -> list[Appointment]: ...
    def cancelar_cita(self, appointment_id: str, patient_id: str) -> CancelAppointmentResult: ...
