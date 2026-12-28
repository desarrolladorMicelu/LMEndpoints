from datetime import timedelta

from sqlalchemy import select

from app.core.dates import utcnow
from app.db.models import AppointmentReference, PendingGhlSync
from tests.conftest import (
    FUTURE_DATE,
    FUTURE_DATE_2,
    PATIENT_ONE,
    SLOT_1,
    SLOT_2,
    GHl_CONTACT,
)


def test_ghl_failure_creates_pending_sync_without_failing_appointment(harness):
    harness.ghl.fail_remaining = 1
    token, confirmation_token, response = harness.book()
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    appointment_id = data["appointmentId"]
    assert data["status"] == "scheduled"
    assert data["ghlSync"]["status"] == "pending"
    pending_id = data["ghlSync"]["pendingSyncId"]
    assert pending_id

    with harness.container.new_session() as session:
        pending = session.get(PendingGhlSync, pending_id)
        assert pending.status == "pending"
        assert pending.attempts == 1
        assert pending.ghl_contact_id == GHl_CONTACT
        assert pending.next_retry_at is not None
        fields = {f["id"]: f["value"] for f in pending.payload_json["customFields"]}
        assert fields["field-appointment"] == appointment_id

    # Replay idempotente no repite creación de cita ni reintenta GHL aquí
    replay = harness.create_appointment(token, confirmation_token)
    assert replay.status_code == 200
    assert replay.json()["data"]["appointmentId"] == appointment_id
    assert harness.himed.call_names().count("CrearCita") == 1
    assert harness.ghl.attempts == 1

    retry = harness.client.post(
        "/api/v1/synchronization/ghl/retry",
        json={"pendingSyncId": pending_id},
        headers=harness.headers,
    )
    assert retry.status_code == 200, retry.text
    result = retry.json()["data"]["results"][0]
    assert result["status"] == "completed"
    assert result["attempts"] == 2
    assert harness.ghl.attempts == 2
    # No se repite la creación en HiMed
    assert harness.himed.call_names().count("CrearCita") == 1

    with harness.container.new_session() as session:
        pending = session.get(PendingGhlSync, pending_id)
        assert pending.status == "completed"
        assert pending.next_retry_at is None


def test_retry_all_processes_due_pending_syncs_only(harness):
    token, _c1, first = harness.book(date=FUTURE_DATE, start_time=SLOT_1)
    token2, _c2, second = harness.book(date=FUTURE_DATE_2, start_time=SLOT_2)
    assert first.status_code == 200 and second.status_code == 200

    # Hacemos fallar ambas sincronizaciones creando nuevas citas
    harness.ghl.fail_remaining = 2
    token_a, conf_a, third = harness.book(date="2030-03-13", start_time=SLOT_1)
    token_b, conf_b, fourth = harness.book(date="2030-03-14", start_time=SLOT_2)
    assert third.status_code == 200 and fourth.status_code == 200
    assert third.json()["data"]["ghlSync"]["status"] == "pending"
    assert fourth.json()["data"]["ghlSync"]["status"] == "pending"

    # Aún no están vencidos (next_retry_at futuro): sin id no se procesan
    not_due = harness.client.post(
        "/api/v1/synchronization/ghl/retry", json={}, headers=harness.headers
    )
    assert not_due.status_code == 200
    assert not_due.json()["data"]["processed"] == 0

    with harness.container.new_session() as session:
        for record in session.scalars(select(PendingGhlSync)):
            record.next_retry_at = utcnow() - timedelta(seconds=1)
        session.commit()

    due = harness.client.post(
        "/api/v1/synchronization/ghl/retry", json={}, headers=harness.headers
    )
    assert due.status_code == 200
    body = due.json()["data"]
    assert body["processed"] == 2
    assert all(r["status"] == "completed" for r in body["results"])


def test_retry_marks_failed_after_max_attempts(harness_factory):
    h = harness_factory(ghl_sync_max_attempts=2)
    h.ghl.always_fail = True
    token, _conf, response = h.book()
    assert response.status_code == 200
    pending_id = response.json()["data"]["ghlSync"]["pendingSyncId"]

    retry = h.client.post(
        "/api/v1/synchronization/ghl/retry",
        json={"pendingSyncId": pending_id},
        headers=h.headers,
    )
    assert retry.status_code == 200
    result = retry.json()["data"]["results"][0]
    assert result["status"] == "failed"
    assert result["attempts"] == 2
    assert result["errorCode"] == "GHL_SYNC_FAILED"

    with h.container.new_session() as session:
        pending = session.get(PendingGhlSync, pending_id)
        assert pending.status == "failed"
        assert pending.next_retry_at is None


def test_ghl_sync_skipped_when_not_configured(harness_factory):
    h = harness_factory(
        ghl_field_himed_patient_id="",
        ghl_field_himed_entity_id="",
        ghl_field_himed_appointment_id="",
        ghl_field_himed_appointment_date="",
        ghl_field_himed_appointment_status="",
    )
    _token, _conf, response = h.book()
    assert response.status_code == 200, response.text
    assert response.json()["data"]["ghlSync"]["status"] == "skipped"
    assert h.ghl.updates == []


def test_cancel_ghl_sync_failure_pending_and_retry(harness):
    token, _conf, created = harness.book()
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
    harness.ghl.fail_remaining = 1

    cancel = harness.client.post(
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
    assert cancel.status_code == 200, cancel.text
    data = cancel.json()["data"]
    assert data["status"] == "cancelled"
    assert data["ghlSync"]["status"] == "pending"
    pending_id = data["ghlSync"]["pendingSyncId"]

    retry = harness.client.post(
        "/api/v1/synchronization/ghl/retry",
        json={"pendingSyncId": pending_id},
        headers=harness.headers,
    )
    assert retry.status_code == 200
    assert retry.json()["data"]["results"][0]["status"] == "completed"
    assert harness.himed.call_names().count("cancelarCita") == 1

    with harness.container.new_session() as session:
        ref = session.scalar(
            select(AppointmentReference).where(
                AppointmentReference.himed_appointment_id == appointment_id
            )
        )
        assert ref.status == "cancelled"
