from datetime import timedelta

from sqlalchemy import select

from app.core.dates import utcnow
from app.db.models import VerificationSession
from tests.conftest import (
    PATIENT_ONE,
    PATIENT_ONE_NAME,
    PATIENT_TWO,
)


def test_validate_existing_patient_creates_verification_and_does_not_leak_name(harness):
    response = harness.validate_patient()
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["success"] is True
    data = body["data"]
    assert data["exists"] is True
    assert data["verificationRequired"] is True
    assert data["verificationMode"] == "full_name"
    assert data["verificationSessionId"]
    assert data["handoffRequired"] is False
    serialized = str(data)
    assert PATIENT_ONE_NAME not in serialized.upper()
    assert "ENT-001" not in serialized
    assert harness.himed.call_names() == ["existePaciente"]


def test_validate_nonexistent_patient_returns_patient_not_found(harness):
    response = harness.validate_patient(patient_id="99999999")
    assert response.status_code == 404
    body = response.json()
    assert body["error"]["code"] == "PATIENT_NOT_FOUND"
    assert body.get("handoffRequired") is True


def test_validate_maps_himed_auth_and_timeout_errors(harness):
    harness.himed.exists_behavior = "auth_error"
    response = harness.validate_patient()
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "HIMED_AUTH_ERROR"

    harness.himed.exists_behavior = "timeout"
    response = harness.validate_patient()
    assert response.status_code == 504
    assert response.json()["error"]["code"] == "HIMED_TIMEOUT"

    harness.himed.exists_behavior = "unavailable"
    response = harness.validate_patient()
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "HIMED_UNAVAILABLE"


def test_validate_rejects_invalid_patient_id(harness):
    for bad in ("123", "AB", "123456789012345678901", "12-34", "abc$"):
        response = harness.validate_patient(patient_id=bad)
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "INVALID_REQUEST"


def test_verify_success_issues_token_with_normalized_name(harness):
    validate = harness.validate_patient()
    session_id = validate.json()["data"]["verificationSessionId"]
    response = harness.verify_patient(session_id, "paciente de pruebas uno")
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["verified"] is True
    assert data["patientVerificationToken"]
    assert data["expiresAt"]
    # La sesión ya no puede reutilizarse para emitir otro token
    again = harness.verify_patient(session_id, PATIENT_ONE_NAME)
    assert again.status_code == 403
    assert again.json()["error"]["code"] == "PATIENT_VERIFICATION_REQUIRED"


def test_verify_wrong_name_decrements_attempts_and_requires_handoff(harness):
    validate = harness.validate_patient()
    session_id = validate.json()["data"]["verificationSessionId"]

    first = harness.verify_patient(session_id, "NOMBRE EQUIVOCADO")
    assert first.status_code == 403
    body = first.json()
    assert body["error"]["code"] == "PATIENT_VERIFICATION_REQUIRED"
    assert body["data"]["remainingAttempts"] == 2
    assert body["data"]["handoffRequired"] is False
    assert "handoffRequired" not in body or body.get("handoffRequired") is False

    second = harness.verify_patient(session_id, "OTRO NOMBRE")
    assert second.json()["data"]["remainingAttempts"] == 1

    third = harness.verify_patient(session_id, "OTRO MAS")
    assert third.status_code == 403
    assert third.json()["data"]["remainingAttempts"] == 0
    assert third.json()["data"]["handoffRequired"] is True
    assert third.json().get("handoffRequired") is True

    # Sesión bloqueada: ni con el nombre correcto continúa
    fourth = harness.verify_patient(session_id, PATIENT_ONE_NAME)
    assert fourth.status_code == 403
    assert fourth.json().get("handoffRequired") is True


def test_verify_expired_session(harness):
    validate = harness.validate_patient()
    session_id = validate.json()["data"]["verificationSessionId"]
    with harness.container.new_session() as session:
        record = session.get(VerificationSession, session_id)
        record.expires_at = utcnow() - timedelta(seconds=1)
        session.commit()

    response = harness.verify_patient(session_id, PATIENT_ONE_NAME)
    assert response.status_code == 403
    body = response.json()
    assert body["error"]["code"] == "PATIENT_VERIFICATION_REQUIRED"
    assert body["data"]["expired"] is True
    assert body.get("handoffRequired") is not True


def test_verify_unknown_session(harness):
    response = harness.verify_patient("00000000-0000-0000-0000-000000000000", PATIENT_ONE_NAME)
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "PATIENT_VERIFICATION_REQUIRED"


def test_verify_contact_mismatch_is_rejected(harness):
    validate = harness.validate_patient(ghl_contact_id="contact-A")
    session_id = validate.json()["data"]["verificationSessionId"]
    response = harness.verify_patient(session_id, PATIENT_ONE_NAME, ghl_contact_id="contact-B")
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "PATIENT_VERIFICATION_REQUIRED"


def test_human_handoff_mode_blocks_automatic_verification(harness_factory):
    h = harness_factory(patient_verification_mode="human_handoff")
    response = h.validate_patient()
    assert response.status_code == 403
    body = response.json()
    assert body["error"]["code"] == "PATIENT_VERIFICATION_REQUIRED"
    assert body["data"]["handoffRequired"] is True
    assert body.get("handoffRequired") is True


def test_token_is_scoped_to_patient_and_expires(harness):
    token_one = harness.get_patient_token()
    # Token del paciente 1 no puede consultar citas del paciente 2
    response = harness.client.post(
        "/api/v1/appointments/list",
        json={"patientId": PATIENT_TWO, "patientVerificationToken": token_one},
        headers=harness.headers,
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "PATIENT_VERIFICATION_REQUIRED"

    # Token válido para paciente 1
    ok = harness.client.post(
        "/api/v1/appointments/list",
        json={"patientId": PATIENT_ONE, "patientVerificationToken": token_one},
        headers=harness.headers,
    )
    assert ok.status_code == 200

    # Token expirado
    with harness.container.new_session() as session:
        record = session.scalar(
            select(VerificationSession).where(VerificationSession.status == "verified")
        )
        record.token_expires_at = utcnow() - timedelta(seconds=1)
        session.commit()
    expired = harness.client.post(
        "/api/v1/appointments/list",
        json={"patientId": PATIENT_ONE, "patientVerificationToken": token_one},
        headers=harness.headers,
    )
    assert expired.status_code == 403
    assert expired.json()["error"]["code"] == "PATIENT_VERIFICATION_REQUIRED"


def test_token_bound_to_contact(harness):
    token = harness.get_patient_token(ghl_contact_id="contact-A")
    response = harness.client.post(
        "/api/v1/appointments/list",
        json={
            "patientId": PATIENT_ONE,
            "patientVerificationToken": token,
            "ghlContactId": "contact-B",
        },
        headers=harness.headers,
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "PATIENT_VERIFICATION_REQUIRED"
