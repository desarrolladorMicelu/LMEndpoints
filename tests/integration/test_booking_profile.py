"""Pruebas del perfil fijo de agendamiento (BOOKING_*)."""

from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest

from app.core.dates import today_local
from app.mcp.server import create_mcp_server
from tests.conftest import FUTURE_DATE, FUTURE_DATE_2, SLOT_1, SLOT_2, make_settings

BOOKING_OVERRIDES = {
    "booking_location_id": "1",
    "booking_specialty_id": "101",
    "booking_professional_id": "2000000001",
    "booking_modality_id": "1",
    "booking_appointment_type_id": "1",
    "booking_location_name": "Sede Ficticia Uno",
    "booking_specialty_name": "Dermatología",
    "booking_professional_name": "Dra. Ficticia Dermatóloga",
    "booking_modality_name": "Presencial",
    "booking_appointment_type_name": "Primera vez",
    "booking_default_days": 14,
}


def test_partial_booking_profile_configuration_is_rejected(tmp_path):
    with pytest.raises(ValueError, match="BOOKING_"):
        make_settings(tmp_path, booking_location_id="1")


def test_availability_with_profile_defaults_and_14_days(harness_factory):
    h = harness_factory(**BOOKING_OVERRIDES)
    health = h.client.get("/health").json()
    assert health["bookingProfileEnabled"] is True

    response = h.client.post("/api/v1/availability", json={}, headers=h.headers)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    today = today_local(h.settings.timezone)
    expected_start = today.isoformat()
    expected_end = (today + timedelta(days=13)).isoformat()
    assert data["range"] == {"startDate": expected_start, "endDate": expected_end}
    assert data["count"] > 0
    assert all(expected_start <= slot["date"] <= expected_end for slot in data["slots"])

    calls = [payload for name, payload in h.himed.calls if name == "consultarDisponibilidad"]
    last_call = calls[-1]
    assert last_call["idUsuario"] == "2000000001"
    assert last_call["idSede"] == "1"


def test_availability_profile_rejects_other_professional_or_location(harness_factory):
    h = harness_factory(**BOOKING_OVERRIDES)
    for body in (
        {"professionalId": "2000000002"},
        {"locationId": "2"},
        {"professionalId": "2000000002", "locationId": "1"},
    ):
        response = h.client.post("/api/v1/availability", json=body, headers=h.headers)
        assert response.status_code == 422, response.text
        assert response.json()["error"]["code"] == "BOOKING_PROFILE_NOT_ALLOWED"
        assert response.json()["error"]["details"]["fields"]

    # Valores explícitos que coinciden con el perfil se aceptan
    ok = h.client.post(
        "/api/v1/availability",
        json={
            "professionalId": "2000000001",
            "locationId": "1",
            "startDate": FUTURE_DATE,
            "endDate": FUTURE_DATE,
        },
        headers=h.headers,
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["data"]["range"] == {"startDate": FUTURE_DATE, "endDate": FUTURE_DATE}
    assert h.himed.call_names().count("consultarDisponibilidad") == 1


def test_confirmation_and_create_use_profile_defaults(harness_factory):
    h = harness_factory(**BOOKING_OVERRIDES)
    token = h.get_patient_token()

    confirmation = h.client.post(
        "/api/v1/confirmations/appointment-create",
        json={
            "patientId": "1000000001",
            "patientVerificationToken": token,
            "date": FUTURE_DATE,
            "startTime": SLOT_1,
        },
        headers=h.headers,
    )
    assert confirmation.status_code == 200, confirmation.text
    conf_data = confirmation.json()["data"]
    assert "Sede Ficticia Uno" in conf_data["summary"]
    assert "Dra. Ficticia Dermatóloga" in conf_data["summary"]
    assert "Presencial" in conf_data["summary"]
    assert "Primera vez" in conf_data["summary"]

    mismatch = h.client.post(
        "/api/v1/confirmations/appointment-create",
        json={
            "patientId": "1000000001",
            "patientVerificationToken": token,
            "professionalId": "2000000002",
            "date": FUTURE_DATE,
            "startTime": SLOT_1,
        },
        headers=h.headers,
    )
    assert mismatch.status_code == 422
    assert mismatch.json()["error"]["code"] == "BOOKING_PROFILE_NOT_ALLOWED"

    # Crear con IDs distintos al perfil se rechaza antes de consumir/crear
    wrong_create = h.client.post(
        "/api/v1/appointments/create",
        json={
            "patientId": "1000000001",
            "patientVerificationToken": token,
            "confirmationToken": conf_data["confirmationToken"],
            "locationId": "2",
            "date": FUTURE_DATE,
            "startTime": SLOT_1,
        },
        headers=h.headers,
    )
    assert wrong_create.status_code == 422
    assert wrong_create.json()["error"]["code"] == "BOOKING_PROFILE_NOT_ALLOWED"
    assert "CrearCita" not in h.himed.call_names()

    # Crear sin IDs usa el perfil y funciona con la confirmación anterior
    created = h.client.post(
        "/api/v1/appointments/create",
        json={
            "patientId": "1000000001",
            "patientVerificationToken": token,
            "confirmationToken": conf_data["confirmationToken"],
            "date": FUTURE_DATE,
            "startTime": SLOT_1,
        },
        headers=h.headers,
    )
    assert created.status_code == 200, created.text
    appointment_id = created.json()["data"]["appointmentId"]
    stored = h.himed.appointments[appointment_id]
    assert stored["professional_id"] == "2000000001"
    assert stored["location_id"] == "1"
    assert stored["modality_id"] == "1"
    assert stored["appointment_type_id"] == "1"


def test_list_appointments_includes_matches_booking_profile(harness_factory):
    h = harness_factory(**BOOKING_OVERRIDES)
    token = h.get_patient_token()
    conf = h.client.post(
        "/api/v1/confirmations/appointment-create",
        json={
            "patientId": "1000000001",
            "patientVerificationToken": token,
            "date": FUTURE_DATE,
            "startTime": SLOT_1,
        },
        headers=h.headers,
    )
    created = h.client.post(
        "/api/v1/appointments/create",
        json={
            "patientId": "1000000001",
            "patientVerificationToken": token,
            "confirmationToken": conf.json()["data"]["confirmationToken"],
            "date": FUTURE_DATE,
            "startTime": SLOT_1,
        },
        headers=h.headers,
    )
    assert created.status_code == 200, created.text
    own_id = created.json()["data"]["appointmentId"]
    other_id = h.himed.seed_appointment(
        patient_id="1000000001",
        appointment_date="2030-03-13",
        start_time="10:00:00",
        professional_id="2000000002",
    )
    listed = h.client.post(
        "/api/v1/appointments/list",
        json={"patientId": "1000000001", "patientVerificationToken": token},
        headers=h.headers,
    )
    assert listed.status_code == 200, listed.text
    by_id = {a["appointmentId"]: a for a in listed.json()["data"]["appointments"]}
    assert by_id[own_id]["matchesBookingProfile"] is True
    assert by_id[other_id]["matchesBookingProfile"] is False


def test_reschedule_uses_profile_defaults(harness_factory):
    h = harness_factory(**BOOKING_OVERRIDES)
    token = h.get_patient_token()
    conf = h.client.post(
        "/api/v1/confirmations/appointment-create",
        json={
            "patientId": "1000000001",
            "patientVerificationToken": token,
            "date": FUTURE_DATE,
            "startTime": SLOT_1,
        },
        headers=h.headers,
    )
    created = h.client.post(
        "/api/v1/appointments/create",
        json={
            "patientId": "1000000001",
            "patientVerificationToken": token,
            "confirmationToken": conf.json()["data"]["confirmationToken"],
            "date": FUTURE_DATE,
            "startTime": SLOT_1,
        },
        headers=h.headers,
    )
    assert created.status_code == 200, created.text
    old_id = created.json()["data"]["appointmentId"]

    bad = h.client.post(
        "/api/v1/confirmations/appointment-reschedule",
        json={
            "patientId": "1000000001",
            "patientVerificationToken": token,
            "appointmentId": old_id,
            "modalityId": "2",
            "date": FUTURE_DATE_2,
            "startTime": SLOT_2,
        },
        headers=h.headers,
    )
    assert bad.status_code == 422
    assert bad.json()["error"]["code"] == "BOOKING_PROFILE_NOT_ALLOWED"

    res_conf = h.client.post(
        "/api/v1/confirmations/appointment-reschedule",
        json={
            "patientId": "1000000001",
            "patientVerificationToken": token,
            "appointmentId": old_id,
            "date": FUTURE_DATE_2,
            "startTime": SLOT_2,
        },
        headers=h.headers,
    )
    assert res_conf.status_code == 200, res_conf.text
    assert "Dra. Ficticia Dermatóloga" in res_conf.json()["data"]["summary"]

    rescheduled = h.client.post(
        "/api/v1/appointments/reschedule",
        json={
            "patientId": "1000000001",
            "patientVerificationToken": token,
            "appointmentId": old_id,
            "confirmationToken": res_conf.json()["data"]["confirmationToken"],
            "date": FUTURE_DATE_2,
            "startTime": SLOT_2,
        },
        headers=h.headers,
    )
    assert rescheduled.status_code == 200, rescheduled.text
    new_id = rescheduled.json()["data"]["newAppointmentId"]
    assert h.himed.appointments[old_id]["active"] is False
    assert h.himed.appointments[new_id]["active"] is True
    assert h.himed.appointments[new_id]["professional_id"] == "2000000001"
    assert h.himed.appointments[new_id]["modality_id"] == "1"


def test_without_profile_legacy_required_fields_still_enforced(harness):
    availability = harness.client.post("/api/v1/availability", json={}, headers=harness.headers)
    assert availability.status_code == 422
    assert availability.json()["error"]["code"] == "INVALID_REQUEST"

    token = harness.get_patient_token()
    confirmation = harness.client.post(
        "/api/v1/confirmations/appointment-create",
        json={
            "patientId": "1000000001",
            "patientVerificationToken": token,
            "date": FUTURE_DATE,
            "startTime": SLOT_1,
        },
        headers=harness.headers,
    )
    assert confirmation.status_code == 422
    assert confirmation.json()["error"]["code"] == "INVALID_REQUEST"


def test_mcp_normalizes_human_date_and_time_formats(harness_factory):
    h = harness_factory(**BOOKING_OVERRIDES)
    server = create_mcp_server(h.container)

    def call(name, args=None):
        return asyncio.run(server.call_tool(name, args or {})).structured_content

    validate = call("validate_patient", {"patient_id": "1000000001"})
    verify = call(
        "verify_patient",
        {
            "verification_session_id": validate["data"]["verificationSessionId"],
            "full_name": "PACIENTE DE PRUEBAS UNO",
        },
    )
    token = verify["data"]["patientVerificationToken"]

    availability = call(
        "check_availability",
        {"start_date": "11/03/2030", "end_date": "12/03/2030"},
    )
    assert availability["success"] is True, availability
    assert availability["data"]["range"] == {
        "startDate": "2030-03-11",
        "endDate": "2030-03-12",
    }

    confirmation = call(
        "request_appointment_confirmation",
        {
            "patient_id": "1000000001",
            "patient_verification_token": token,
            "date": "2030-03-11",
            "start_time": "8:00 AM",
        },
    )
    assert confirmation["success"] is True, confirmation
    created = call(
        "create_appointment",
        {
            "patient_id": "1000000001",
            "patient_verification_token": token,
            "confirmation_token": confirmation["data"]["confirmationToken"],
            "date": "2030-03-11",
            "start_time": "8:00 AM",
        },
    )
    assert created["success"] is True, created
    appointment_id = created["data"]["appointmentId"]
    assert h.himed.appointments[appointment_id]["time"] == "08:00:00"


def test_mcp_profile_mode_requires_no_catalog_ids(harness_factory):
    h = harness_factory(**BOOKING_OVERRIDES)
    server = create_mcp_server(h.container)

    def call(name, args=None):
        return asyncio.run(server.call_tool(name, args or {})).structured_content

    validate = call("validate_patient", {"patient_id": "1000000001"})
    session_id = validate["data"]["verificationSessionId"]
    verify = call(
        "verify_patient",
        {"verification_session_id": session_id, "full_name": "PACIENTE DE PRUEBAS UNO"},
    )
    token = verify["data"]["patientVerificationToken"]

    availability = call("check_availability")
    assert availability["success"] is True
    assert availability["data"]["count"] > 0
    today = today_local(h.settings.timezone)
    assert availability["data"]["range"]["startDate"] == today.isoformat()
    assert availability["data"]["range"]["endDate"] == (today + timedelta(days=13)).isoformat()

    # En MCP, si GHL envía IDs viejos/incorrectos con el perfil activo, se ignoran
    # y se usa el perfil autorizado (no rompe por caché vieja del esquema).
    stale_args = call(
        "check_availability",
        {
            "professional_id": "1152442529",
            "location_id": "2",
            "start_date": FUTURE_DATE,
            "end_date": FUTURE_DATE_2,
        },
    )
    assert stale_args["success"] is True, stale_args
    assert stale_args["data"]["count"] > 0
    assert stale_args["data"]["range"] == {
        "startDate": FUTURE_DATE,
        "endDate": FUTURE_DATE_2,
    }

    confirmation = call(
        "request_appointment_confirmation",
        {
            "patient_id": "1000000001",
            "patient_verification_token": token,
            "location_id": "2",
            "professional_id": "2000000002",
            "modality_id": "2",
            "appointment_type_id": "2",
            "date": FUTURE_DATE,
            "start_time": SLOT_1,
        },
    )
    assert confirmation["success"] is True, confirmation
    assert "Dra. Ficticia Dermatóloga" in confirmation["data"]["summary"]

    created = call(
        "create_appointment",
        {
            "patient_id": "1000000001",
            "patient_verification_token": token,
            "confirmation_token": confirmation["data"]["confirmationToken"],
            "date": FUTURE_DATE,
            "start_time": SLOT_1,
        },
    )
    assert created["success"] is True, created
    appointment_id = created["data"]["appointmentId"]
    assert h.himed.appointments[appointment_id]["professional_id"] == "2000000001"
