import threading

from sqlalchemy import select

from app.db.models import AppointmentReference, IntegrationOperation, SlotLock
from tests.conftest import (
    FUTURE_DATE,
    PATIENT_ONE,
    PATIENT_TWO,
    SLOT_1,
    SLOT_2,
    GHl_CONTACT,
)


def test_create_appointment_success_and_ghl_sync(harness):
    token, confirmation_token, response = harness.book()
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["success"] is True
    data = body["data"]
    appointment_id = data["appointmentId"]
    assert appointment_id
    assert data["status"] == "scheduled"
    assert data["date"] == FUTURE_DATE
    assert data["startTime"] == SLOT_1
    assert data["ghlSync"]["status"] == "synced"
    assert harness.himed.call_names().count("CrearCita") == 1

    # Referencia local guardada con idCita
    with harness.container.new_session() as session:
        reference = session.scalar(select(AppointmentReference))
        assert reference.himed_appointment_id == appointment_id
        assert reference.status == "scheduled"
        assert reference.ghl_contact_id == GHl_CONTACT
        assert reference.appointment_date == FUTURE_DATE

    # Sincronización GHL con campos configurados
    assert len(harness.ghl.updates) == 1
    contact_id, custom_fields = harness.ghl.updates[0]
    assert contact_id == GHl_CONTACT
    fields = {field["id"]: field["value"] for field in custom_fields}
    assert fields == {
        "field-patient": PATIENT_ONE,
        "field-entity": "ENT-001",
        "field-appointment": appointment_id,
        "field-date": FUTURE_DATE,
        "field-status": "scheduled",
    }


def test_create_without_ghl_contact_skips_sync(harness):
    token = harness.get_patient_token(ghl_contact_id=None)
    confirmation = harness.request_create_confirmation(token, ghl_contact_id=None)
    confirmation_token = confirmation.json()["data"]["confirmationToken"]
    response = harness.create_appointment(token, confirmation_token, ghl_contact_id=None)
    assert response.status_code == 200, response.text
    assert response.json()["data"]["ghlSync"] == {
        "status": "skipped",
        "reason": "NO_GHL_CONTACT",
    }
    assert harness.ghl.updates == []


def test_idempotent_replay_by_confirmation_token_does_not_duplicate(harness):
    token = harness.get_patient_token()
    confirmation = harness.request_create_confirmation(token)
    confirmation_token = confirmation.json()["data"]["confirmationToken"]

    first = harness.create_appointment(token, confirmation_token)
    assert first.status_code == 200, first.text
    first_id = first.json()["data"]["appointmentId"]

    replay = harness.create_appointment(token, confirmation_token)
    assert replay.status_code == 200, replay.text
    assert replay.json()["data"]["appointmentId"] == first_id
    assert harness.himed.call_names().count("CrearCita") == 1
    assert len(harness.ghl.updates) == 1


def test_idempotency_key_header_supports_replay_and_mismatch_rejected(harness):
    token = harness.get_patient_token()
    confirmation = harness.request_create_confirmation(token)
    confirmation_token = confirmation.json()["data"]["confirmationToken"]

    mismatch = harness.create_appointment(
        token,
        confirmation_token,
        idempotency_key="body-key-123",
        headers={"Idempotency-Key": "header-key-456"},
    )
    assert mismatch.status_code == 422
    assert mismatch.json()["error"]["code"] == "INVALID_REQUEST"
    assert "CrearCita" not in harness.himed.call_names()

    first = harness.create_appointment(
        token, confirmation_token, headers={"Idempotency-Key": "header-key-789"}
    )
    assert first.status_code == 200, first.text
    second = harness.create_appointment(
        token, confirmation_token, headers={"Idempotency-Key": "header-key-789"}
    )
    assert second.status_code == 200
    assert second.json()["data"]["appointmentId"] == first.json()["data"]["appointmentId"]
    assert harness.himed.call_names().count("CrearCita") == 1


def test_invalid_confirmation_token(harness):
    token = harness.get_patient_token()
    response = harness.create_appointment(token, "not-a-real-confirmation-token")
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "CONFIRMATION_REQUIRED"
    assert "CrearCita" not in harness.himed.call_names()


def test_himed_business_failure_returns_create_failed_and_keeps_operation_failed(harness):
    token = harness.get_patient_token()
    confirmation = harness.request_create_confirmation(token)
    confirmation_token = confirmation.json()["data"]["confirmationToken"]
    harness.himed.create_behavior = "business_error"

    response = harness.create_appointment(token, confirmation_token)
    assert response.status_code == 422
    body = response.json()
    assert body["error"]["code"] == "APPOINTMENT_CREATE_FAILED"
    assert "CrearCita" in harness.himed.call_names()

    replay = harness.create_appointment(token, confirmation_token)
    assert replay.status_code == 422
    assert replay.json()["error"]["code"] == "APPOINTMENT_CREATE_FAILED"
    assert harness.himed.call_names().count("CrearCita") == 1

    # No se creó cita ni referencia
    with harness.container.new_session() as session:
        assert session.scalar(select(AppointmentReference)) is None
        operation = session.scalar(select(IntegrationOperation))
        assert operation.status == "failed"
        assert operation.error_code == "APPOINTMENT_CREATE_FAILED"


def test_himed_timeout_on_create_marks_operation_unknown_and_does_not_retry(harness):
    token = harness.get_patient_token()
    confirmation = harness.request_create_confirmation(token)
    confirmation_token = confirmation.json()["data"]["confirmationToken"]
    harness.himed.create_behavior = "timeout"

    response = harness.create_appointment(token, confirmation_token)
    assert response.status_code == 504
    body = response.json()
    assert body["error"]["code"] == "OPERATION_STATUS_UNKNOWN"
    assert body["data"]["status"] == "unknown"
    assert body["data"]["reconciliationRequired"] is True
    assert body["data"]["appointmentCreated"] == "unknown"

    replay = harness.create_appointment(token, confirmation_token)
    assert replay.status_code == 504
    assert replay.json()["error"]["code"] == "OPERATION_STATUS_UNKNOWN"
    assert harness.himed.call_names().count("CrearCita") == 1

    with harness.container.new_session() as session:
        operation = session.scalar(select(IntegrationOperation))
        assert operation.status == "unknown"
        # Bloqueo de horario conservado para evitar doble reserva mientras se reconcilia
        assert session.scalar(select(SlotLock)) is not None

    status = harness.client.get(
        f"/api/v1/operations/{body['data']['operationId']}", headers=harness.headers
    )
    assert status.status_code == 200
    assert status.json()["data"]["status"] == "unknown"


def test_himed_unavailable_and_ambiguous_invalid_on_create_are_unknown(harness):
    for behavior, slot in (("unavailable", SLOT_1), ("invalid_ambiguous", SLOT_2)):
        token = harness.get_patient_token()
        confirmation = harness.request_create_confirmation(token, start_time=slot)
        confirmation_token = confirmation.json()["data"]["confirmationToken"]
        harness.himed.create_behavior = behavior
        response = harness.create_appointment(token, confirmation_token, start_time=slot)
        assert response.status_code == 504, (behavior, response.text)
        assert response.json()["error"]["code"] == "OPERATION_STATUS_UNKNOWN"
        harness.himed.create_behavior = "ok"


def test_himed_auth_error_on_create_is_definitive(harness):
    token = harness.get_patient_token()
    confirmation = harness.request_create_confirmation(token)
    confirmation_token = confirmation.json()["data"]["confirmationToken"]
    harness.himed.create_behavior = "auth_error"
    response = harness.create_appointment(token, confirmation_token)
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "HIMED_AUTH_ERROR"


def test_availability_recheck_blocks_creation_if_slot_taken_after_confirmation(harness):
    token = harness.get_patient_token()
    confirmation = harness.request_create_confirmation(token)
    confirmation_token = confirmation.json()["data"]["confirmationToken"]
    # Otro paciente toma el horario después de emitida la confirmación
    harness.himed.seed_appointment(
        patient_id=PATIENT_TWO,
        appointment_date=FUTURE_DATE,
        start_time=SLOT_1,
    )
    response = harness.create_appointment(token, confirmation_token)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "APPOINTMENT_NOT_AVAILABLE"
    assert "CrearCita" not in harness.himed.call_names()


def test_two_patients_cannot_book_same_slot(harness):
    response_one, response_two = None, None
    token_one = harness.get_patient_token(PATIENT_ONE, "PACIENTE DE PRUEBAS UNO")
    token_two = harness.get_patient_token(PATIENT_TWO, "PACIENTE DE PRUEBAS DOS")
    conf_one = harness.request_create_confirmation(token_one).json()["data"]["confirmationToken"]
    conf_two = harness.request_create_confirmation(token_two, patient_id=PATIENT_TWO).json()["data"]["confirmationToken"]
    response_one = harness.create_appointment(token_one, conf_one)
    assert response_one.status_code == 200
    response_two = harness.create_appointment(
        token_two, conf_two, patient_id=PATIENT_TWO
    )
    # La revalidación de disponibilidad detecta que el horario ya no está libre
    assert response_two.status_code in (409, 422)
    assert response_two.json()["error"]["code"] in (
        "APPOINTMENT_NOT_AVAILABLE",
        "APPOINTMENT_CREATE_FAILED",
    )
    assert harness.himed.call_names().count("CrearCita") == 1


def test_concurrent_requests_with_same_confirmation_only_create_once(harness):
    token = harness.get_patient_token()
    confirmation = harness.request_create_confirmation(token)
    confirmation_token = confirmation.json()["data"]["confirmationToken"]

    harness.himed.create_gate = threading.Event()
    harness.himed.create_entered = threading.Event()
    results = {}

    def first_worker():
        results["first"] = harness.create_appointment(token, confirmation_token)

    thread = threading.Thread(target=first_worker)
    thread.start()
    assert harness.himed.create_entered.wait(timeout=5)

    second = harness.create_appointment(token, confirmation_token)
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "DUPLICATE_OPERATION"

    harness.himed.create_gate.set()
    thread.join(timeout=10)
    assert results["first"].status_code == 200
    assert harness.himed.call_names().count("CrearCita") == 1

    # Reintento posterior devuelve el resultado idempotente
    replay = harness.create_appointment(token, confirmation_token)
    assert replay.status_code == 200
    assert replay.json()["data"]["appointmentId"] == results["first"].json()["data"]["appointmentId"]
    assert harness.himed.call_names().count("CrearCita") == 1
