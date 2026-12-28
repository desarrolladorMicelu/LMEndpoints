from datetime import timedelta

from sqlalchemy import select

from app.core.dates import utcnow
from app.core.security import generate_token, hash_token, patient_reference
from app.db.models import AppointmentReference, ConfirmationSession
from app.services.confirmations import OP_CANCEL, cancel_payload_details, compute_payload_hash
from tests.conftest import (
    FUTURE_DATE,
    FUTURE_DATE_2,
    PATIENT_ONE,
    PATIENT_ONE_NAME,
    PATIENT_TWO,
    SLOT_1,
    SLOT_2,
    GHl_CONTACT,
)


def test_list_appointments_requires_verification_and_returns_multiple(harness):
    no_token = harness.client.post(
        "/api/v1/appointments/list",
        json={"patientId": PATIENT_ONE, "patientVerificationToken": "invalid-token-value"},
        headers=harness.headers,
    )
    assert no_token.status_code == 403
    assert no_token.json()["error"]["code"] == "PATIENT_VERIFICATION_REQUIRED"

    harness.himed.seed_appointment(appointment_date=FUTURE_DATE, start_time=SLOT_1)
    harness.himed.seed_appointment(appointment_date=FUTURE_DATE_2, start_time=SLOT_2)
    harness.himed.seed_appointment(patient_id=PATIENT_TWO, appointment_date=FUTURE_DATE, start_time="10:00:00")
    harness.himed.seed_appointment(appointment_date="2030-03-13", start_time="11:00:00", active=False)

    token = harness.get_patient_token()
    response = harness.client.post(
        "/api/v1/appointments/list",
        json={
            "patientId": PATIENT_ONE,
            "patientVerificationToken": token,
            "ghlContactId": GHl_CONTACT,
        },
        headers=harness.headers,
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["count"] == 2
    ids = {a["appointmentId"] for a in data["appointments"]}
    assert len(ids) == 2
    first = data["appointments"][0]
    assert first["status"] == "scheduled"
    assert first["statusCode"] == 1
    assert first["professional"] == "Dra. Ficticia Dermatóloga"


def test_list_appointments_maps_himed_errors(harness):
    token = harness.get_patient_token()
    harness.himed.list_behavior = "timeout"
    response = harness.client.post(
        "/api/v1/appointments/list",
        json={"patientId": PATIENT_ONE, "patientVerificationToken": token},
        headers=harness.headers,
    )
    assert response.status_code == 504
    assert response.json()["error"]["code"] == "HIMED_TIMEOUT"


def test_cancel_appointment_success_updates_references_and_ghl(harness):
    token, _confirmation, created = harness.book()
    appointment_id = created.json()["data"]["appointmentId"]
    harness.ghl.updates.clear()

    confirmation = harness.client.post(
        "/api/v1/confirmations/appointment-cancel",
        json={
            "patientId": PATIENT_ONE,
            "patientVerificationToken": token,
            "appointmentId": appointment_id,
            "ghlContactId": GHl_CONTACT,
        },
        headers=harness.headers,
    )
    assert confirmation.status_code == 200, confirmation.text
    confirmation_token = confirmation.json()["data"]["confirmationToken"]

    response = harness.client.post(
        "/api/v1/appointments/cancel",
        json={
            "patientId": PATIENT_ONE,
            "patientVerificationToken": token,
            "confirmationToken": confirmation_token,
            "appointmentId": appointment_id,
            "ghlContactId": GHl_CONTACT,
        },
        headers=harness.headers,
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["appointmentId"] == appointment_id
    assert data["status"] == "cancelled"
    assert data["ghlSync"]["status"] == "synced"
    assert harness.himed.appointments[appointment_id]["active"] is False

    with harness.container.new_session() as session:
        ref = session.scalar(
            select(AppointmentReference).where(
                AppointmentReference.himed_appointment_id == appointment_id
            )
        )
        assert ref.status == "cancelled"

    fields = {f["id"]: f["value"] for f in harness.ghl.updates[-1][1]}
    assert fields["field-appointment"] == appointment_id
    assert fields["field-status"] == "cancelled"

    # Ya no aparece en la lista de citas activas
    listed = harness.client.post(
        "/api/v1/appointments/list",
        json={"patientId": PATIENT_ONE, "patientVerificationToken": token},
        headers=harness.headers,
    )
    assert listed.json()["data"]["count"] == 0


def test_cancel_foreign_appointment_is_rejected_even_with_forged_confirmation(harness):
    token_one = harness.get_patient_token(PATIENT_ONE, PATIENT_ONE_NAME)
    foreign_id = harness.himed.seed_appointment(patient_id=PATIENT_TWO)

    # Insertamos directamente una confirmación válida para paciente 1 sobre cita ajena
    # para verificar la comprobación de titularidad en la ejecución.
    raw_token = generate_token()
    details = cancel_payload_details(appointment_id=foreign_id)
    with harness.container.new_session() as session:
        confirmation = ConfirmationSession(
            patient_reference=patient_reference(
                PATIENT_ONE, harness.settings.reference_hash_secret
            ),
            operation_type=OP_CANCEL,
            payload_hash=compute_payload_hash(
                harness.settings,
                operation_type=OP_CANCEL,
                patient_id=PATIENT_ONE,
                ghl_contact_id=GHl_CONTACT,
                details=details,
            ),
            ghl_contact_id=GHl_CONTACT,
            status="issued",
            token_hash=hash_token(raw_token),
            summary="cancelar cita ajena",
            expires_at=utcnow() + timedelta(minutes=10),
        )
        session.add(confirmation)
        session.commit()

    response = harness.client.post(
        "/api/v1/appointments/cancel",
        json={
            "patientId": PATIENT_ONE,
            "patientVerificationToken": token_one,
            "confirmationToken": raw_token,
            "appointmentId": foreign_id,
            "ghlContactId": GHl_CONTACT,
        },
        headers=harness.headers,
    )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "APPOINTMENT_NOT_FOUND"
    assert "cancelarCita" not in harness.himed.call_names()
    assert harness.himed.appointments[foreign_id]["active"] is True


def test_cancel_business_failure_keeps_appointment_scheduled(harness):
    token, _confirmation, created = harness.book()
    appointment_id = created.json()["data"]["appointmentId"]
    confirmation = harness.client.post(
        "/api/v1/confirmations/appointment-cancel",
        json={
            "patientId": PATIENT_ONE,
            "patientVerificationToken": token,
            "appointmentId": appointment_id,
            "ghlContactId": GHl_CONTACT,
        },
        headers=harness.headers,
    )
    confirmation_token = confirmation.json()["data"]["confirmationToken"]
    harness.himed.cancel_fail_ids.add(appointment_id)
    harness.ghl.updates.clear()

    response = harness.client.post(
        "/api/v1/appointments/cancel",
        json={
            "patientId": PATIENT_ONE,
            "patientVerificationToken": token,
            "confirmationToken": confirmation_token,
            "appointmentId": appointment_id,
            "ghlContactId": GHl_CONTACT,
        },
        headers=harness.headers,
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "APPOINTMENT_CANCEL_FAILED"
    assert harness.himed.appointments[appointment_id]["active"] is True
    with harness.container.new_session() as session:
        ref = session.scalar(
            select(AppointmentReference).where(
                AppointmentReference.himed_appointment_id == appointment_id
            )
        )
        assert ref.status == "scheduled"
    assert harness.ghl.updates == []


def test_cancel_timeout_marks_unknown_and_does_not_mark_cancelled(harness):
    token, _confirmation, created = harness.book()
    appointment_id = created.json()["data"]["appointmentId"]
    confirmation = harness.client.post(
        "/api/v1/confirmations/appointment-cancel",
        json={
            "patientId": PATIENT_ONE,
            "patientVerificationToken": token,
            "appointmentId": appointment_id,
            "ghlContactId": GHl_CONTACT,
        },
        headers=harness.headers,
    )
    confirmation_token = confirmation.json()["data"]["confirmationToken"]
    harness.himed.cancel_timeout_ids.add(appointment_id)

    response = harness.client.post(
        "/api/v1/appointments/cancel",
        json={
            "patientId": PATIENT_ONE,
            "patientVerificationToken": token,
            "confirmationToken": confirmation_token,
            "appointmentId": appointment_id,
            "ghlContactId": GHl_CONTACT,
        },
        headers=harness.headers,
    )
    assert response.status_code == 504
    body = response.json()
    assert body["error"]["code"] == "OPERATION_STATUS_UNKNOWN"
    assert body["data"]["appointmentCancelled"] == "unknown"
    with harness.container.new_session() as session:
        ref = session.scalar(
            select(AppointmentReference).where(
                AppointmentReference.himed_appointment_id == appointment_id
            )
        )
        assert ref.status == "scheduled"
    assert harness.himed.appointments[appointment_id]["active"] is True


def test_cancel_requires_confirmation_of_correct_operation_type(harness):
    token = harness.get_patient_token()
    appointment_id = harness.himed.seed_appointment(patient_id=PATIENT_ONE)
    create_confirmation = harness.request_create_confirmation(
        token, date=FUTURE_DATE_2, start_time=SLOT_2
    ).json()["data"]["confirmationToken"]
    response = harness.client.post(
        "/api/v1/appointments/cancel",
        json={
            "patientId": PATIENT_ONE,
            "patientVerificationToken": token,
            "confirmationToken": create_confirmation,
            "appointmentId": appointment_id,
        },
        headers=harness.headers,
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "CONFIRMATION_REQUIRED"
    assert "cancelarCita" not in harness.himed.call_names()
