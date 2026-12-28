"""Flujo conversacional completo vía REST (E2E con HiMed/GHL simulados)."""

from tests.conftest import (
    FUTURE_DATE,
    FUTURE_DATE_2,
    PATIENT_ONE,
    PATIENT_ONE_NAME,
    SLOT_1,
    SLOT_2,
    GHl_CONTACT,
)


def test_full_conversation_flow_validate_catalogs_book_reschedule_cancel(harness):
    headers = harness.headers
    c = harness.client

    # 1) Validar paciente
    validate = c.post("/api/v1/patients/validate", json={"patientId": PATIENT_ONE}, headers=headers)
    assert validate.status_code == 200
    session_id = validate.json()["data"]["verificationSessionId"]

    # 2) Verificar identidad con nombre completo
    verify = c.post(
        "/api/v1/patients/verify",
        json={"verificationSessionId": session_id, "fullName": "José no es este"},
        headers=headers,
    )
    assert verify.status_code == 403
    verify = c.post(
        "/api/v1/patients/verify",
        json={"verificationSessionId": session_id, "fullName": PATIENT_ONE_NAME},
        headers=headers,
    )
    assert verify.status_code == 200
    token = verify.json()["data"]["patientVerificationToken"]

    # 3) Catálogos
    locations = c.get("/api/v1/locations", headers=headers).json()["data"]["locations"]
    token_for_contact = token
    location_id = locations[0]["locationId"]
    specialties = c.get(
        "/api/v1/specialties", params={"locationId": location_id}, headers=headers
    ).json()["data"]["specialties"]
    specialty_id = specialties[0]["specialtyId"]
    professionals = c.get(
        "/api/v1/professionals",
        params={"locationId": location_id, "specialtyId": specialty_id},
        headers=headers,
    ).json()["data"]["professionals"]
    professional_id = professionals[0]["professionalId"]
    modalities = c.get(
        "/api/v1/modalities",
        params={"professionalId": professional_id, "locationId": location_id},
        headers=headers,
    ).json()["data"]["modalities"]
    modality_id = modalities[0]["modalityId"]
    types = c.get(
        "/api/v1/appointment-types",
        params={"professionalId": professional_id},
        headers=headers,
    ).json()["data"]["appointmentTypes"]
    type_id = types[0]["appointmentTypeId"]

    # 4) Disponibilidad real
    availability = c.post(
        "/api/v1/availability",
        json={
            "professionalId": professional_id,
            "locationId": location_id,
            "startDate": FUTURE_DATE,
            "endDate": FUTURE_DATE_2,
        },
        headers=headers,
    )
    assert availability.status_code == 200
    slots = availability.json()["data"]["slots"]
    chosen = next(
        s for s in slots if s["date"] == FUTURE_DATE and s["startTime"] == SLOT_1
    )

    # 5) Confirmación explícita y creación
    common = {
        "patientId": PATIENT_ONE,
        "patientVerificationToken": token_for_contact,
        "locationId": location_id,
        "professionalId": professional_id,
        "modalityId": modality_id,
        "appointmentTypeId": type_id,
        "ghlContactId": GHl_CONTACT,
    }
    conf = c.post(
        "/api/v1/confirmations/appointment-create",
        json={**common, "date": chosen["date"], "startTime": chosen["startTime"]},
        headers=headers,
    )
    assert conf.status_code == 200, conf.text
    conf_data = conf.json()["data"]
    assert conf_data["requiresPatientConfirmation"] is True

    created = c.post(
        "/api/v1/appointments/create",
        json={
            **common,
            "confirmationToken": conf_data["confirmationToken"],
            "date": chosen["date"],
            "startTime": chosen["startTime"],
        },
        headers=headers,
    )
    assert created.status_code == 200, created.text
    appointment_id = created.json()["data"]["appointmentId"]
    assert created.json()["data"]["status"] == "scheduled"

    # 6) Listar citas
    listed = c.post(
        "/api/v1/appointments/list",
        json={
            "patientId": PATIENT_ONE,
            "patientVerificationToken": token_for_contact,
            "ghlContactId": GHl_CONTACT,
        },
        headers=headers,
    )
    assert listed.status_code == 200
    assert listed.json()["data"]["count"] == 1
    assert listed.json()["data"]["appointments"][0]["appointmentId"] == appointment_id

    # 7) Reagendar
    new_slot = next(
        s for s in slots if s["date"] == FUTURE_DATE_2 and s["startTime"] == SLOT_2
    )
    resched_conf = c.post(
        "/api/v1/confirmations/appointment-reschedule",
        json={
            **common,
            "appointmentId": appointment_id,
            "date": new_slot["date"],
            "startTime": new_slot["startTime"],
        },
        headers=headers,
    )
    assert resched_conf.status_code == 200, resched_conf.text
    rescheduled = c.post(
        "/api/v1/appointments/reschedule",
        json={
            **common,
            "appointmentId": appointment_id,
            "confirmationToken": resched_conf.json()["data"]["confirmationToken"],
            "date": new_slot["date"],
            "startTime": new_slot["startTime"],
        },
        headers=headers,
    )
    assert rescheduled.status_code == 200, rescheduled.text
    new_id = rescheduled.json()["data"]["newAppointmentId"]
    assert new_id != appointment_id

    listed = c.post(
        "/api/v1/appointments/list",
        json={
            "patientId": PATIENT_ONE,
            "patientVerificationToken": token_for_contact,
            "ghlContactId": GHl_CONTACT,
        },
        headers=headers,
    )
    assert listed.json()["data"]["count"] == 1
    assert listed.json()["data"]["appointments"][0]["appointmentId"] == new_id

    # 8) Cancelar la nueva cita
    cancel_conf = c.post(
        "/api/v1/confirmations/appointment-cancel",
        json={
            "patientId": PATIENT_ONE,
            "patientVerificationToken": token_for_contact,
            "appointmentId": new_id,
            "ghlContactId": GHl_CONTACT,
        },
        headers=headers,
    )
    assert cancel_conf.status_code == 200
    cancelled = c.post(
        "/api/v1/appointments/cancel",
        json={
            "patientId": PATIENT_ONE,
            "patientVerificationToken": token_for_contact,
            "confirmationToken": cancel_conf.json()["data"]["confirmationToken"],
            "appointmentId": new_id,
            "ghlContactId": GHl_CONTACT,
        },
        headers=headers,
    )
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["data"]["status"] == "cancelled"

    final_list = c.post(
        "/api/v1/appointments/list",
        json={
            "patientId": PATIENT_ONE,
            "patientVerificationToken": token_for_contact,
            "ghlContactId": GHl_CONTACT,
        },
        headers=headers,
    )
    assert final_list.json()["data"]["count"] == 0

    # GHL recibió el estado final
    final_fields = {f["id"]: f["value"] for f in harness.ghl.updates[-1][1]}
    assert final_fields["field-appointment"] == new_id
    assert final_fields["field-status"] == "cancelled"
    assert harness.himed.appointments[appointment_id]["active"] is False
    assert harness.himed.appointments[new_id]["active"] is False
