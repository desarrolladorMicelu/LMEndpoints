from datetime import timedelta

from sqlalchemy import select

from app.core.dates import utcnow
from app.db.models import ConfirmationSession
from tests.conftest import (
    FUTURE_DATE,
    FUTURE_DATE_2,
    PATIENT_ONE,
    PATIENT_TWO,
    PATIENT_TWO_NAME,
    SLOT_1,
    SLOT_2,
    GHl_CONTACT,
)


def test_request_create_confirmation_success(harness):
    token = harness.get_patient_token()
    response = harness.request_create_confirmation(token)
    assert response.status_code == 200, response.text
    body = response.json()
    data = body["data"]
    assert data["confirmationToken"]
    assert data["operation"] == "create_appointment"
    assert data["requiresPatientConfirmation"] is True
    assert FUTURE_DATE in data["summary"] and SLOT_1 in data["summary"]
    assert data["expiresAt"]
    # No se crea ninguna cita todavía
    assert "CrearCita" not in harness.himed.call_names()


def test_request_create_confirmation_requires_valid_patient_token(harness):
    response = harness.request_create_confirmation("invalid-token-value-123456")
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "PATIENT_VERIFICATION_REQUIRED"


def test_request_create_confirmation_slot_unavailable(harness):
    token = harness.get_patient_token()
    # Otro paciente ocupa el horario
    harness.himed.seed_appointment(
        patient_id=PATIENT_TWO,
        appointment_date=FUTURE_DATE,
        start_time=SLOT_1,
    )
    response = harness.request_create_confirmation(token, expect_status=409)
    assert response.json()["error"]["code"] == "APPOINTMENT_NOT_AVAILABLE"


def test_request_create_confirmation_rejects_past_or_invalid_datetime(harness):
    token = harness.get_patient_token()
    past = harness.request_create_confirmation(token, date="2020-01-01")
    assert past.status_code == 422
    assert past.json()["error"]["code"] == "INVALID_REQUEST"
    bad_time = harness.client.post(
        "/api/v1/confirmations/appointment-create",
        json={
            "patientId": PATIENT_ONE,
            "patientVerificationToken": token,
            "locationId": "1",
            "professionalId": "2000000001",
            "modalityId": "1",
            "date": FUTURE_DATE,
            "startTime": "25:99:00",
        },
        headers=harness.headers,
    )
    assert bad_time.status_code == 422
    assert bad_time.json()["error"]["code"] == "INVALID_REQUEST"


def test_request_cancel_confirmation_checks_ownership(harness):
    token_two = harness.get_patient_token(PATIENT_TWO, PATIENT_TWO_NAME)
    foreign_appointment = harness.himed.seed_appointment(patient_id=PATIENT_ONE)
    response = harness.client.post(
        "/api/v1/confirmations/appointment-cancel",
        json={
            "patientId": PATIENT_TWO,
            "patientVerificationToken": token_two,
            "appointmentId": foreign_appointment,
            "ghlContactId": GHl_CONTACT,
        },
        headers=harness.headers,
    )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "APPOINTMENT_NOT_FOUND"


def test_request_cancel_confirmation_own_appointment(harness):
    token, _confirmation, created = harness.book()
    appointment_id = created.json()["data"]["appointmentId"]
    response = harness.client.post(
        "/api/v1/confirmations/appointment-cancel",
        json={
            "patientId": PATIENT_ONE,
            "patientVerificationToken": token,
            "appointmentId": appointment_id,
            "ghlContactId": GHl_CONTACT,
        },
        headers=harness.headers,
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["operation"] == "cancel_appointment"
    assert appointment_id in data["summary"]
    assert data["confirmationToken"]


def test_request_reschedule_confirmation(harness):
    token, _confirmation, created = harness.book()
    appointment_id = created.json()["data"]["appointmentId"]

    unavailable = harness.client.post(
        "/api/v1/confirmations/appointment-reschedule",
        json={
            "patientId": PATIENT_ONE,
            "patientVerificationToken": token,
            "appointmentId": appointment_id,
            "locationId": "1",
            "professionalId": "2000000001",
            "modalityId": "1",
            "date": FUTURE_DATE,
            "startTime": SLOT_1,  # mismo horario actual: ocupado por su propia cita
            "ghlContactId": GHl_CONTACT,
        },
        headers=harness.headers,
    )
    assert unavailable.status_code == 409
    assert unavailable.json()["error"]["code"] == "APPOINTMENT_NOT_AVAILABLE"

    ok = harness.client.post(
        "/api/v1/confirmations/appointment-reschedule",
        json={
            "patientId": PATIENT_ONE,
            "patientVerificationToken": token,
            "appointmentId": appointment_id,
            "locationId": "1",
            "professionalId": "2000000001",
            "modalityId": "1",
            "date": FUTURE_DATE_2,
            "startTime": SLOT_2,
            "ghlContactId": GHl_CONTACT,
        },
        headers=harness.headers,
    )
    assert ok.status_code == 200, ok.text
    data = ok.json()["data"]
    assert data["operation"] == "reschedule_appointment"
    assert FUTURE_DATE_2 in data["summary"] and appointment_id in data["summary"]


def test_confirmation_is_bound_to_exact_payload(harness):
    token = harness.get_patient_token()
    confirmation = harness.request_create_confirmation(token)
    confirmation_token = confirmation.json()["data"]["confirmationToken"]

    mismatched = harness.create_appointment(
        token, confirmation_token, start_time=SLOT_2
    )
    assert mismatched.status_code == 403
    assert mismatched.json()["error"]["code"] == "CONFIRMATION_REQUIRED"
    assert "CrearCita" not in harness.himed.call_names()

    # La confirmación no se consumió en el intento fallido y sigue siendo válida
    ok = harness.create_appointment(token, confirmation_token, start_time=SLOT_1)
    assert ok.status_code == 200, ok.text


def test_confirmation_tolerates_omitted_contact_on_execute(harness):
    token = harness.get_patient_token(ghl_contact_id=None)
    confirmation = harness.request_create_confirmation(
        token, ghl_contact_id=GHl_CONTACT
    )
    confirmation_token = confirmation.json()["data"]["confirmationToken"]
    response = harness.create_appointment(
        token, confirmation_token, ghl_contact_id=None
    )
    assert response.status_code == 200, response.text
    assert response.json()["data"]["status"] == "scheduled"


def test_confirmation_rejects_different_contact_on_execute(harness):
    token = harness.get_patient_token(ghl_contact_id=None)
    confirmation = harness.request_create_confirmation(
        token, ghl_contact_id="contact-A"
    )
    confirmation_token = confirmation.json()["data"]["confirmationToken"]
    response = harness.create_appointment(
        token, confirmation_token, ghl_contact_id="contact-B"
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "CONFIRMATION_REQUIRED"
    assert "CrearCita" not in harness.himed.call_names()


def test_confirmation_expires(harness):
    token = harness.get_patient_token()
    confirmation = harness.request_create_confirmation(token)
    confirmation_token = confirmation.json()["data"]["confirmationToken"]
    with harness.container.new_session() as session:
        record = session.scalar(select(ConfirmationSession))
        record.expires_at = utcnow() - timedelta(seconds=1)
        session.commit()

    response = harness.create_appointment(token, confirmation_token)
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "CONFIRMATION_REQUIRED"
    assert "CrearCita" not in harness.himed.call_names()


def test_confirmation_cannot_be_reused_with_different_idempotency_key(harness):
    token = harness.get_patient_token()
    confirmation = harness.request_create_confirmation(token)
    confirmation_token = confirmation.json()["data"]["confirmationToken"]
    first = harness.create_appointment(
        token, confirmation_token, idempotency_key="key-one-123"
    )
    assert first.status_code == 200, first.text

    second = harness.create_appointment(
        token, confirmation_token, idempotency_key="key-two-456"
    )
    assert second.status_code == 403
    assert second.json()["error"]["code"] == "CONFIRMATION_REQUIRED"
    assert harness.himed.call_names().count("CrearCita") == 1
