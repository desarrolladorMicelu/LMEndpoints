"""Cliente mock de HiMed para desarrollo local y demostración.

IMPORTANTE: este cliente devuelve datos FICTICIOS en memoria. Se identifica
claramente en logs y en /health. Nunca debe usarse con HIMED_ENV=production.
"""

from __future__ import annotations

import threading
from datetime import date, timedelta

from app.core.config import Settings
from app.core.dates import parse_iso_date, parse_time
from app.core.logging import get_logger
from app.integrations.himed.types import (
    Appointment,
    AppointmentType,
    AvailabilitySlot,
    CancelAppointmentResult,
    CreateAppointmentPayload,
    CreateAppointmentResult,
    HiMedOperationFailed,
    Location,
    Modality,
    PatientExistence,
    Professional,
    Specialty,
)

logger = get_logger("himed.mock")

MOCK_PATIENTS: dict[str, tuple[str, str]] = {
    "1000000001": ("PACIENTE DE PRUEBAS UNO", "ENT-DEMO"),
    "1000000002": ("PACIENTE DE PRUEBAS DOS", "ENT-DEMO"),
    "900123456": ("PACIENTE DE PRUEBAS TRES", "ENT-DEMO"),
}

SLOT_TIMES = ("08:00:00", "08:30:00", "09:00:00", "09:30:00", "10:00:00", "10:30:00")


class MockHiMedClient:
    """Implementación en memoria de HiMed Autoagendamiento (datos ficticios)."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._lock = threading.RLock()
        self._next_id = 1000
        self._appointments: dict[str, dict] = {}
        self._locations = [
            Location(id="1", name="Sede Demo Principal", phone="3000000001", mobile="3000000001"),
            Location(id="2", name="Sede Demo Norte", phone="3000000002", mobile="3000000002"),
        ]
        self._specialties = {
            "1": [
                Specialty(id="101", description="Dermatología"),
                Specialty(id="102", description="Medicina General"),
            ],
            "2": [Specialty(id="101", description="Dermatología")],
        }
        prof_derm = Professional(id="2000000001", name="Dra. Demo Dermatóloga", specialty="DERMATOLOGÍA")
        prof_gen = Professional(id="2000000002", name="Dr. Demo General", specialty="MEDICINA GENERAL")
        self._professionals = {
            ("1", "101"): [prof_derm],
            ("1", "102"): [prof_gen],
            ("2", "101"): [prof_derm],
        }
        self._modalities = {
            ("2000000001", "1"): [
                Modality(id="1", description="Presencial"),
                Modality(id="2", description="Telemedicina interactiva"),
            ],
            ("2000000002", "1"): [Modality(id="1", description="Presencial")],
            ("2000000001", "2"): [Modality(id="1", description="Presencial")],
        }
        self._appointment_types = {
            "2000000001": [
                AppointmentType(id="1", name="Primera vez"),
                AppointmentType(
                    id="2", name="Control", recommendation="Recomendaciones antes de la consulta"
                ),
            ],
            "2000000002": [
                AppointmentType(id="1", name="Primera vez"),
                AppointmentType(id="2", name="Control"),
            ],
        }

    # --- Helpers ---

    def _professionals_for(self, location_id: str, specialty_id: str) -> list[Professional]:
        return self._professionals.get((str(location_id), str(specialty_id)), [])

    def _availability_unlocked(self, professional_id: str, location_id: str, start: date, end: date) -> list[AvailabilitySlot]:
        booked = {
            (appt["date"], appt["time"])
            for appt in self._appointments.values()
            if appt["active"]
            and appt["professional_id"] == str(professional_id)
            and appt["location_id"] == str(location_id)
        }
        slots: list[AvailabilitySlot] = []
        current = start
        while current <= end:
            if current.weekday() < 6:  # lunes a sábado
                for slot_time in SLOT_TIMES:
                    if (current.isoformat(), slot_time) in booked:
                        continue
                    slots.append(
                        AvailabilitySlot(
                            date=current.isoformat(),
                            start_time=slot_time,
                            duration="00:30:00",
                            label=f"{current.isoformat()} {slot_time[:5]}",
                        )
                    )
            current += timedelta(days=1)
        return slots

    # --- Acciones ---

    def existe_paciente(self, patient_id: str) -> PatientExistence:
        record = MOCK_PATIENTS.get(str(patient_id))
        if not record:
            return PatientExistence(exists=False)
        return PatientExistence(exists=True, full_name=record[0], entity_id=record[1])

    def listar_sedes(self) -> list[Location]:
        return list(self._locations)

    def listar_especialidades(self, location_id: str) -> list[Specialty]:
        return list(self._specialties.get(str(location_id), []))

    def listar_usuarios(self, location_id: str, specialty_id: str) -> list[Professional]:
        return list(self._professionals_for(location_id, specialty_id))

    def listar_modalidades(self, professional_id: str, location_id: str) -> list[Modality]:
        return list(self._modalities.get((str(professional_id), str(location_id)), []))

    def listar_tipos_citas(self, professional_id: str) -> list[AppointmentType]:
        return list(self._appointment_types.get(str(professional_id), []))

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
        with self._lock:
            return self._availability_unlocked(professional_id, location_id, start, end)

    def crear_cita(self, payload: CreateAppointmentPayload) -> CreateAppointmentResult:
        patient = MOCK_PATIENTS.get(str(payload.patient_id))
        if not patient:
            raise HiMedOperationFailed("El paciente no se encuentra registrado.")
        slot_date = parse_iso_date(payload.date)
        slot_time = parse_time(payload.start_time).strftime("%H:%M:%S")
        modalities = self._modalities.get((str(payload.professional_id), str(payload.location_id)), [])
        if not any(m.id == str(payload.modality_id) for m in modalities):
            raise HiMedOperationFailed("La modalidad de atención no está habilitada para el profesional.")
        if slot_time not in SLOT_TIMES:
            raise HiMedOperationFailed("El horario seleccionado no está disponible.")
        with self._lock:
            for appt in self._appointments.values():
                if not appt["active"]:
                    continue
                if (
                    appt["professional_id"] == str(payload.professional_id)
                    and appt["location_id"] == str(payload.location_id)
                    and appt["date"] == slot_date.isoformat()
                    and appt["time"] == slot_time
                ):
                    raise HiMedOperationFailed("El horario seleccionado ya fue ocupado.")
                if (
                    appt["patient_id"] == str(payload.patient_id)
                    and appt["date"] == slot_date.isoformat()
                    and appt["time"] == slot_time
                ):
                    raise HiMedOperationFailed("El paciente ya tiene una cita en ese horario.")
            appointment_id = str(self._next_id)
            self._next_id += 1
            self._appointments[appointment_id] = {
                "id": appointment_id,
                "patient_id": str(payload.patient_id),
                "patient_name": patient[0],
                "location_id": str(payload.location_id),
                "professional_id": str(payload.professional_id),
                "modality_id": str(payload.modality_id),
                "appointment_type_id": payload.appointment_type_id,
                "date": slot_date.isoformat(),
                "time": slot_time,
                "status_code": 1,
                "active": True,
            }
            return CreateAppointmentResult(
                success=True,
                appointment_id=appointment_id,
                message="La cita se ha creado con éxito.",
            )

    def citas_paciente(self, patient_id: str, *, forma: str = "array") -> list[Appointment]:
        with self._lock:
            result: list[Appointment] = []
            for appt in self._appointments.values():
                if appt["patient_id"] != str(patient_id) or not appt["active"]:
                    continue
                location = next(
                    (loc for loc in self._locations if loc.id == appt["location_id"]), None
                )
                professional = next(
                    (
                        p
                        for professionals in self._professionals.values()
                        for p in professionals
                        if p.id == appt["professional_id"]
                    ),
                    None,
                )
                modality = next(
                    (
                        m
                        for modalities in self._modalities.values()
                        for m in modalities
                        if m.id == appt["modality_id"]
                    ),
                    None,
                )
                result.append(
                    Appointment(
                        id=appt["id"],
                        date=appt["date"],
                        time=appt["time"],
                        modality=modality.description if modality else None,
                        status_code=appt["status_code"],
                        status="scheduled",
                        location=location.name if location else None,
                        professional=professional.name if professional else None,
                        specialty=professional.specialty if professional else None,
                        office="Consultorio Demo",
                        recommendation=None,
                        patient_id=appt["patient_id"],
                    )
                )
            return result

    def cancelar_cita(self, appointment_id: str, patient_id: str) -> CancelAppointmentResult:
        with self._lock:
            appt = self._appointments.get(str(appointment_id))
            if not appt or appt["patient_id"] != str(patient_id) or not appt["active"]:
                raise HiMedOperationFailed(
                    f"No se encontró una cita relacionada con el siguiente id: {appointment_id}"
                )
            appt["active"] = False
            appt["status_code"] = 2
            return CancelAppointmentResult(
                success=True,
                message="La cita ha sido cancelada correctamente. Gracias por usar nuestros servicios.",
            )


def create_mock_client(settings: Settings) -> MockHiMedClient:
    logger.warning(
        "himed_mock_mode_enabled",
        detail="HiMed en modo MOCK (datos ficticios en memoria). No usar en producción.",
    )
    return MockHiMedClient(settings)
