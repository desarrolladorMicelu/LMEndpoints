"""Fakes/mocks de HiMed y GHL para pruebas. Solo datos ficticios."""

from __future__ import annotations

import threading
from datetime import date, timedelta
from typing import Any

from app.integrations.ghl.client import GhlError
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

DEFAULT_TIMES = ("08:00:00", "09:00:00", "10:00:00", "11:00:00")


class FakeHiMedClient:
    def __init__(self) -> None:
        self.patients: dict[str, tuple[str, str]] = {
            "1000000001": ("PACIENTE DE PRUEBAS UNO", "ENT-001"),
            "1000000002": ("PACIENTE DE PRUEBAS DOS", "ENT-002"),
            "900123456": ("PACIENTE FICTICIO TRES", "ENT-001"),
        }
        self.locations = [
            Location(id="1", name="Sede Ficticia Uno", phone="3000000001", mobile="3000000001"),
            Location(id="2", name="Sede Ficticia Dos", phone="3000000002", mobile="3000000002"),
        ]
        self.specialties = {
            "1": [Specialty(id="101", description="Dermatología")],
            "2": [Specialty(id="102", description="Dermatología Estética")],
        }
        self.professionals = {
            ("1", "101"): [Professional(id="2000000001", name="Dra. Ficticia Dermatóloga", specialty="DERMATOLOGÍA")],
            ("2", "102"): [Professional(id="2000000002", name="Dr. Ficticio Estética", specialty="DERMATOLOGÍA ESTÉTICA")],
        }
        self.modalities = {
            ("2000000001", "1"): [
                Modality(id="1", description="Presencial"),
                Modality(id="2", description="Telemedicina interactiva"),
            ],
            ("2000000002", "2"): [Modality(id="1", description="Presencial")],
        }
        self.appointment_types = {
            "2000000001": [
                AppointmentType(id="1", name="Primera vez"),
                AppointmentType(id="2", name="Control", recommendation="Llegar 10 minutos antes"),
            ],
            "2000000002": [AppointmentType(id="1", name="Primera vez")],
        }

        self.calls: list[tuple[str, Any]] = []
        self.appointments: dict[str, dict[str, Any]] = {}
        self._next_id = 500
        self._lock = threading.RLock()

        self.exists_behavior = "ok"  # ok | timeout | unavailable | auth_error
        self.catalogs_behavior = "ok"
        self.availability_behavior = "ok"
        self.list_behavior = "ok"
        self.create_behavior = "ok"
        self.cancel_behavior = "ok"
        self.slots: list[AvailabilitySlot] | None = None
        self.create_gate: threading.Event | None = None
        self.create_entered: threading.Event | None = None
        self.cancel_fail_ids: set[str] = set()
        self.cancel_timeout_ids: set[str] = set()
        self.cancel_unavailable_ids: set[str] = set()
        self.cancel_auth_error_ids: set[str] = set()

    # --- Helpers de prueba ---

    def seed_appointment(
        self,
        *,
        patient_id: str = "1000000001",
        appointment_date: str = "2030-03-11",
        start_time: str = "08:00:00",
        location_id: str = "1",
        professional_id: str = "2000000001",
        modality: str = "Presencial",
        status_code: int = 1,
        active: bool = True,
    ) -> str:
        with self._lock:
            appointment_id = str(self._next_id)
            self._next_id += 1
            self.appointments[appointment_id] = {
                "id": appointment_id,
                "patient_id": patient_id,
                "date": appointment_date,
                "time": start_time,
                "location_id": location_id,
                "location": "Sede Ficticia Uno" if location_id == "1" else "Sede Ficticia Dos",
                "professional_id": professional_id,
                "professional": "Dra. Ficticia Dermatóloga",
                "specialty": "Dermatología",
                "modality": modality,
                "status_code": status_code,
                "active": active,
            }
            return appointment_id

    def call_names(self) -> list[str]:
        return [name for name, _payload in self.calls]

    def _slot_available(self, payload: CreateAppointmentPayload) -> bool:
        if payload.start_time not in DEFAULT_TIMES:
            return False
        slot_date = payload.date
        if self.slots is not None:
            if not any(
                slot.date == slot_date and slot.start_time == payload.start_time
                for slot in self.slots
            ):
                return False
        with self._lock:
            for appt in self.appointments.values():
                if not appt["active"]:
                    continue
                if (
                    appt["professional_id"] == str(payload.professional_id)
                    and appt["location_id"] == str(payload.location_id)
                    and appt["date"] == slot_date
                    and appt["time"] == payload.start_time
                ):
                    return False
        return True

    # --- Implementación de la interfaz HiMed ---

    def existe_paciente(self, patient_id: str) -> PatientExistence:
        self.calls.append(("existePaciente", {"idPaciente": patient_id}))
        if self.exists_behavior == "timeout":
            raise HiMedTimeout("timeout simulado")
        if self.exists_behavior == "unavailable":
            raise HiMedUnavailable("no disponible simulado")
        if self.exists_behavior == "auth_error":
            raise HiMedAuthError("auth simulada")
        record = self.patients.get(str(patient_id))
        if not record:
            return PatientExistence(exists=False)
        return PatientExistence(exists=True, full_name=record[0], entity_id=record[1])

    def _catalog_guard(self, action: str) -> None:
        if self.catalogs_behavior == "timeout":
            raise HiMedTimeout("timeout simulado")
        if self.catalogs_behavior == "invalid":
            raise HiMedInvalidResponse("respuesta inválida simulada")
        if self.catalogs_behavior == "auth_error":
            raise HiMedAuthError("auth simulada")

    def listar_sedes(self) -> list[Location]:
        self.calls.append(("listarSedes", {}))
        self._catalog_guard("listarSedes")
        return list(self.locations)

    def listar_especialidades(self, location_id: str) -> list[Specialty]:
        self.calls.append(("listarEspecialidades", {"idSede": location_id}))
        self._catalog_guard("listarEspecialidades")
        return list(self.specialties.get(str(location_id), []))

    def listar_usuarios(self, location_id: str, specialty_id: str) -> list[Professional]:
        self.calls.append(
            ("listarUsuarios", {"idSede": location_id, "idEspecialidad": specialty_id})
        )
        self._catalog_guard("listarUsuarios")
        return list(self.professionals.get((str(location_id), str(specialty_id)), []))

    def listar_modalidades(self, professional_id: str, location_id: str) -> list[Modality]:
        self.calls.append(
            ("listarModalidades", {"idUsuario": professional_id, "idSede": location_id})
        )
        self._catalog_guard("listarModalidades")
        return list(self.modalities.get((str(professional_id), str(location_id)), []))

    def listar_tipos_citas(self, professional_id: str) -> list[AppointmentType]:
        self.calls.append(("listarTiposCitas", {"idUsuario": professional_id}))
        self._catalog_guard("listarTiposCitas")
        return list(self.appointment_types.get(str(professional_id), []))

    def consultar_disponibilidad(
        self,
        *,
        professional_id: str,
        location_id: str,
        start_date: str,
        end_date: str,
        patient_id: str | None = None,
    ) -> list[AvailabilitySlot]:
        self.calls.append(
            (
                "consultarDisponibilidad",
                {
                    "idUsuario": professional_id,
                    "idSede": location_id,
                    "fechaInicial": start_date,
                    "fechaFinal": end_date,
                },
            )
        )
        if self.availability_behavior == "timeout":
            raise HiMedTimeout("timeout simulado")
        if self.availability_behavior == "unavailable":
            raise HiMedUnavailable("no disponible simulado")
        if self.availability_behavior == "invalid":
            raise HiMedInvalidResponse("respuesta inválida simulada")

        start = date.fromisoformat(start_date)
        end = date.fromisoformat(end_date)
        source = self.slots
        if source is None:
            booked = {
                (appt["date"], appt["time"])
                for appt in self.appointments.values()
                if appt["active"]
                and appt["professional_id"] == str(professional_id)
                and appt["location_id"] == str(location_id)
            }
            generated: list[AvailabilitySlot] = []
            current = start
            while current <= end:
                for slot_time in DEFAULT_TIMES:
                    iso = current.isoformat()
                    if (iso, slot_time) in booked:
                        continue
                    generated.append(
                        AvailabilitySlot(
                            date=iso,
                            start_time=slot_time,
                            duration="00:30:00",
                            label=f"{iso} {slot_time[:5]}",
                        )
                    )
                current += timedelta(days=1)
            source = generated
        return [slot for slot in source if start_date <= slot.date <= end_date]

    def crear_cita(self, payload: CreateAppointmentPayload) -> CreateAppointmentResult:
        self.calls.append(("CrearCita", payload))
        if self.create_entered is not None:
            self.create_entered.set()
        if self.create_gate is not None:
            self.create_gate.wait(timeout=10)
        if self.create_behavior == "business_error":
            raise HiMedOperationFailed("La cita no se pudo guardar.", raw_message="La cita no se pudo guardar.")
        if self.create_behavior == "timeout":
            raise HiMedTimeout("timeout ambiguo simulado")
        if self.create_behavior == "unavailable":
            raise HiMedUnavailable("error de conexión simulado")
        if self.create_behavior == "auth_error":
            raise HiMedAuthError("auth simulada")
        if self.create_behavior == "invalid_ambiguous":
            raise HiMedInvalidResponse("respuesta inválida simulada", ambiguous=True)
        if self.create_behavior == "success_no_id":
            return CreateAppointmentResult(success=True, appointment_id=None)
        if str(payload.patient_id) not in self.patients:
            raise HiMedOperationFailed("El paciente no se encuentra registrado.")
        if not self._slot_available(payload):
            raise HiMedOperationFailed("El horario seleccionado no está disponible.")
        with self._lock:
            appointment_id = str(self._next_id)
            self._next_id += 1
            self.appointments[appointment_id] = {
                "id": appointment_id,
                "patient_id": str(payload.patient_id),
                "date": payload.date,
                "time": payload.start_time,
                "location_id": str(payload.location_id),
                "location": "Sede Ficticia Uno" if str(payload.location_id) == "1" else "Sede Ficticia Dos",
                "professional_id": str(payload.professional_id),
                "professional": "Dra. Ficticia Dermatóloga",
                "specialty": "Dermatología",
                "modality": "Presencial",
                "modality_id": str(payload.modality_id),
                "appointment_type_id": payload.appointment_type_id,
                "status_code": 1,
                "active": True,
            }
            return CreateAppointmentResult(
                success=True,
                appointment_id=appointment_id,
                message="La cita se ha creado con éxito.",
            )

    def citas_paciente(self, patient_id: str, *, forma: str = "array") -> list[Appointment]:
        self.calls.append(("citasPaciente", {"idPaciente": patient_id, "forma": forma}))
        if self.list_behavior == "timeout":
            raise HiMedTimeout("timeout simulado")
        if self.list_behavior == "invalid":
            raise HiMedInvalidResponse("respuesta inválida simulada")
        with self._lock:
            result: list[Appointment] = []
            for appt in self.appointments.values():
                if not appt["active"] or appt["patient_id"] != str(patient_id):
                    continue
                result.append(
                    Appointment(
                        id=appt["id"],
                        date=appt["date"],
                        time=appt["time"],
                        modality=appt["modality"],
                        status_code=appt["status_code"],
                        status="scheduled",
                        location=appt["location"],
                        professional=appt["professional"],
                        specialty=appt["specialty"],
                        office="Consultorio Ficticio",
                        recommendation=None,
                        patient_id=appt["patient_id"],
                        professional_id=appt.get("professional_id"),
                    )
                )
            return result

    def cancelar_cita(self, appointment_id: str, patient_id: str) -> CancelAppointmentResult:
        self.calls.append(("cancelarCita", {"idCita": appointment_id, "idPaciente": patient_id}))
        if str(appointment_id) in self.cancel_timeout_ids:
            raise HiMedTimeout("timeout ambiguo simulado")
        if str(appointment_id) in self.cancel_unavailable_ids:
            raise HiMedUnavailable("error de conexión simulado")
        if str(appointment_id) in self.cancel_auth_error_ids:
            raise HiMedAuthError("auth simulada")
        if self.cancel_behavior == "timeout":
            raise HiMedTimeout("timeout ambiguo simulado")
        if self.cancel_behavior == "unavailable":
            raise HiMedUnavailable("error de conexión simulado")
        if self.cancel_behavior == "invalid_ambiguous":
            raise HiMedInvalidResponse("respuesta inválida simulada", ambiguous=True)
        if self.cancel_behavior == "business_error" or str(appointment_id) in self.cancel_fail_ids:
            raise HiMedOperationFailed("Cita no cancelada", raw_message="No se encontró una cita relacionada")
        with self._lock:
            appt = self.appointments.get(str(appointment_id))
            if not appt or appt["patient_id"] != str(patient_id) or not appt["active"]:
                raise HiMedOperationFailed("No se encontró una cita relacionada")
            appt["active"] = False
            appt["status_code"] = 2
            return CancelAppointmentResult(
                success=True,
                message="La cita ha sido cancelada correctamente. Gracias por usar nuestros servicios.",
            )


class FakeGhlClient:
    def __init__(self) -> None:
        self.updates: list[tuple[str, list[dict[str, str]]]] = []
        self.attempts = 0
        self.fail_remaining = 0
        self.always_fail = False

    def update_contact_custom_fields(
        self, contact_id: str, custom_fields: list[dict[str, str]]
    ) -> None:
        self.attempts += 1
        self.updates.append((contact_id, custom_fields))
        if self.always_fail or self.fail_remaining > 0:
            if self.fail_remaining > 0:
                self.fail_remaining -= 1
            raise GhlError("fallo simulado de GHL", status=500)
