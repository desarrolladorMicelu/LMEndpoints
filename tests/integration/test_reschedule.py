from sqlalchemy import select

from app.core.security import patient_reference
from app.db.models import AppointmentReference, RescheduleOperation
from app.integrations.himed.types import CreateAppointmentPayload
from tests.conftest import (
    FUTURE_DATE,
    FUTURE_DATE_2,
    PATIENT_ONE,
    SLOT_1,
    SLOT_2,
    GHl_CONTACT,
)


def request_reschedule_confirmation(
    h,
    token,
    appointment_id,
    *,
    date=FUTURE_DATE_2,
    start_time=SLOT_2,
    expect=200,
):
    response = h.client.post(
        "/api/v1/confirmations/appointment-reschedule",
        json={
            "patientId": PATIENT_ONE,
            "patientVerificationToken": token,
            "appointmentId": appointment_id,
            "locationId": "1",
            "professionalId": "2000000001",
            "modalityId": "1",
            "appointmentTypeId": "1",
            "date": date,
            "startTime": start_time,
            "ghlContactId": GHl_CONTACT,
        },
        headers=h.headers,
    )
    assert response.status_code == expect, response.text
    return response


def do_reschedule(
    h,
    token,
    confirmation_token,
    appointment_id,
    *,
    date=FUTURE_DATE_2,
    start_time=SLOT_2,
    idempotency_key=None,
):
    body = {
        "patientId": PATIENT_ONE,
        "patientVerificationToken": token,
        "confirmationToken": confirmation_token,
        "appointmentId": appointment_id,
        "locationId": "1",
        "professionalId": "2000000001",
        "modalityId": "1",
        "appointmentTypeId": "1",
        "date": date,
        "startTime": start_time,
        "ghlContactId": GHl_CONTACT,
    }
    if idempotency_key:
        body["idempotencyKey"] = idempotency_key
    return h.client.post("/api/v1/appointments/reschedule", json=body, headers=h.headers)


def test_reschedule_success_creates_new_then_cancels_old(harness):
    token, _confirmation, created = harness.book()
    old_id = created.json()["data"]["appointmentId"]
    harness.ghl.updates.clear()

    confirmation = request_reschedule_confirmation(harness, token, old_id)
    confirmation_token = confirmation.json()["data"]["confirmationToken"]
    response = do_reschedule(harness, token, confirmation_token, old_id)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    new_id = data["newAppointmentId"]
    assert data["previousAppointmentId"] == old_id
    assert data["status"] == "rescheduled"
    assert data["date"] == FUTURE_DATE_2
    assert data["startTime"] == SLOT_2
    assert new_id != old_id
    assert data["ghlSync"]["status"] == "synced"

    assert harness.himed.appointments[old_id]["active"] is False
    assert harness.himed.appointments[new_id]["active"] is True

    with harness.container.new_session() as session:
        old_ref = session.scalar(
            select(AppointmentReference).where(
                AppointmentReference.himed_appointment_id == old_id
            )
        )
        new_ref = session.scalar(
            select(AppointmentReference).where(
                AppointmentReference.himed_appointment_id == new_id
            )
        )
        assert old_ref.status == "cancelled"
        assert new_ref.status == "scheduled"
        operation = session.get(RescheduleOperation, data["rescheduleOperationId"])
        assert operation.status == "completed"
        assert operation.old_appointment_id == old_id
        assert operation.new_appointment_id == new_id

    fields = {f["id"]: f["value"] for f in harness.ghl.updates[-1][1]}
    assert fields["field-appointment"] == new_id
    assert fields["field-date"] == FUTURE_DATE_2
    assert fields["field-status"] == "scheduled"

    calls = harness.himed.calls
    create_index = max(i for i, (name, _) in enumerate(calls) if name == "CrearCita")
    cancel_index = max(i for i, (name, _) in enumerate(calls) if name == "cancelarCita")
    assert create_index < cancel_index


def test_reschedule_create_failure_preserves_old_appointment(harness):
    token, _confirmation, created = harness.book()
    old_id = created.json()["data"]["appointmentId"]
    confirmation = request_reschedule_confirmation(harness, token, old_id)
    confirmation_token = confirmation.json()["data"]["confirmationToken"]
    harness.himed.create_behavior = "business_error"
    harness.ghl.updates.clear()

    response = do_reschedule(harness, token, confirmation_token, old_id)
    assert response.status_code == 422
    body = response.json()
    assert body["error"]["code"] == "APPOINTMENT_CREATE_FAILED"
    assert body["data"]["previousAppointmentPreserved"] is True
    assert body["data"]["previousAppointmentId"] == old_id
    assert harness.himed.appointments[old_id]["active"] is True
    assert "cancelarCita" not in harness.himed.call_names()
    with harness.container.new_session() as session:
        reschedule = session.scalar(select(RescheduleOperation))
        assert reschedule.status == "failed"
        old_ref = session.scalar(
            select(AppointmentReference).where(
                AppointmentReference.himed_appointment_id == old_id
            )
        )
        assert old_ref.status == "scheduled"
    assert harness.ghl.updates == []


def test_reschedule_old_cancel_failure_is_partial_and_reconcile_completes(harness):
    token, _confirmation, created = harness.book()
    old_id = created.json()["data"]["appointmentId"]
    confirmation = request_reschedule_confirmation(harness, token, old_id)
    confirmation_token = confirmation.json()["data"]["confirmationToken"]
    harness.himed.cancel_fail_ids.add(old_id)
    harness.ghl.updates.clear()

    response = do_reschedule(harness, token, confirmation_token, old_id)
    assert response.status_code == 409
    body = response.json()
    assert body["error"]["code"] == "RESCHEDULE_PARTIALLY_COMPLETED"
    data = body["data"]
    new_id = data["newAppointmentId"]
    assert data["previousAppointmentId"] == old_id
    assert data["status"] == "partially_completed"
    assert data["previousAppointmentCancellationConfirmed"] is False
    assert data["newAppointmentStatus"] == "scheduled"
    assert data["requiresManualReview"] is True
    assert harness.himed.appointments[old_id]["active"] is True
    assert harness.himed.appointments[new_id]["active"] is True
    # No se informa éxito ni se actualiza GHL como reagendado
    assert harness.ghl.updates == []

    with harness.container.new_session() as session:
        reschedule = session.get(RescheduleOperation, data["rescheduleOperationId"])
        assert reschedule.status == "partially_completed"
        assert reschedule.old_appointment_id == old_id
        assert reschedule.new_appointment_id == new_id

    harness.himed.cancel_fail_ids.discard(old_id)
    reconcile = harness.client.post(
        f"/api/v1/reschedules/{data['rescheduleOperationId']}/reconcile",
        json={"patientId": PATIENT_ONE},
        headers=harness.headers,
    )
    assert reconcile.status_code == 200, reconcile.text
    reconciled = reconcile.json()["data"]
    assert reconciled["status"] == "completed"
    assert reconciled["previousAppointmentId"] == old_id
    assert reconciled["newAppointmentId"] == new_id
    assert reconciled["ghlSync"]["status"] == "synced"
    assert harness.himed.appointments[old_id]["active"] is False
    assert harness.himed.appointments[new_id]["active"] is True

    fields = {f["id"]: f["value"] for f in harness.ghl.updates[-1][1]}
    assert fields["field-appointment"] == new_id


def test_reschedule_old_cancel_timeout_is_partial_then_reconcile(harness):
    token, _confirmation, created = harness.book()
    old_id = created.json()["data"]["appointmentId"]
    confirmation = request_reschedule_confirmation(harness, token, old_id)
    confirmation_token = confirmation.json()["data"]["confirmationToken"]
    harness.himed.cancel_timeout_ids.add(old_id)

    response = do_reschedule(harness, token, confirmation_token, old_id)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "RESCHEDULE_PARTIALLY_COMPLETED"

    # En la reconciliación también hay timeout: sigue parcial y no miente
    reconcile = harness.client.post(
        f"/api/v1/reschedules/{response.json()['data']['rescheduleOperationId']}/reconcile",
        json={"patientId": PATIENT_ONE},
        headers=harness.headers,
    )
    assert reconcile.status_code == 409
    assert reconcile.json()["error"]["code"] == "RESCHEDULE_PARTIALLY_COMPLETED"

    harness.himed.cancel_timeout_ids.discard(old_id)
    reconcile_ok = harness.client.post(
        f"/api/v1/reschedules/{response.json()['data']['rescheduleOperationId']}/reconcile",
        json={"patientId": PATIENT_ONE},
        headers=harness.headers,
    )
    assert reconcile_ok.status_code == 200, reconcile_ok.text
    assert reconcile_ok.json()["data"]["status"] == "completed"


def test_reschedule_create_timeout_keeps_old_and_is_unknown(harness):
    token, _confirmation, created = harness.book()
    old_id = created.json()["data"]["appointmentId"]
    confirmation = request_reschedule_confirmation(harness, token, old_id)
    confirmation_token = confirmation.json()["data"]["confirmationToken"]
    harness.himed.create_behavior = "timeout"

    response = do_reschedule(harness, token, confirmation_token, old_id)
    assert response.status_code == 504
    body = response.json()
    assert body["error"]["code"] == "OPERATION_STATUS_UNKNOWN"
    assert body["data"]["previousAppointmentPreserved"] is True
    assert body["data"]["newAppointmentId"] is None
    assert harness.himed.appointments[old_id]["active"] is True
    assert "cancelarCita" not in harness.himed.call_names()

    with harness.container.new_session() as session:
        reschedule = session.get(RescheduleOperation, body["data"]["rescheduleOperationId"])
        assert reschedule.status == "create_unknown"
        assert reschedule.new_appointment_id is None

    # Reconciliación: no hay nueva cita en HiMed -> falla de forma controlada, cita vieja intacta
    harness.himed.create_behavior = "ok"
    reconcile = harness.client.post(
        f"/api/v1/reschedules/{body['data']['rescheduleOperationId']}/reconcile",
        json={"patientId": PATIENT_ONE},
        headers=harness.headers,
    )
    assert reconcile.status_code == 422
    assert reconcile.json()["error"]["code"] == "APPOINTMENT_CREATE_FAILED"
    assert reconcile.json()["data"]["previousAppointmentPreserved"] is True
    assert harness.himed.appointments[old_id]["active"] is True


def test_interrupted_reschedule_created_before_cancel_is_recoverable(harness):
    # Simula una caída después de crear la nueva cita y antes de cancelar la anterior.
    old_id = harness.himed.seed_appointment(
        patient_id=PATIENT_ONE, appointment_date=FUTURE_DATE, start_time=SLOT_1
    )
    result = harness.himed.crear_cita(
        CreateAppointmentPayload(
            patient_id=PATIENT_ONE,
            location_id="1",
            professional_id="2000000001",
            modality_id="1",
            appointment_type_id="1",
            date=FUTURE_DATE_2,
            start_time=SLOT_2,
        )
    )
    new_id = result.appointment_id
    assert new_id
    with harness.container.new_session() as session:
        reschedule = RescheduleOperation(
            old_appointment_id=old_id,
            new_appointment_id=new_id,
            patient_reference=patient_reference(PATIENT_ONE, harness.settings.reference_hash_secret),
            patient_entity_id="ENT-001",
            ghl_contact_id=GHl_CONTACT,
            appointment_date=FUTURE_DATE_2,
            start_time=SLOT_2,
            location_id="1",
            professional_id="2000000001",
            modality_id="1",
            appointment_type_id="1",
            status="created_pending_cancel",
        )
        session.add(reschedule)
        session.commit()
        reschedule_id = reschedule.id

    reconcile = harness.client.post(
        f"/api/v1/reschedules/{reschedule_id}/reconcile",
        json={"patientId": PATIENT_ONE},
        headers=harness.headers,
    )
    assert reconcile.status_code == 200, reconcile.text
    assert reconcile.json()["data"]["status"] == "completed"
    assert harness.himed.appointments[old_id]["active"] is False
    assert harness.himed.appointments[new_id]["active"] is True


def test_interrupted_reschedule_with_unknown_new_id_discovers_candidate(harness):
    old_id = harness.himed.seed_appointment(
        patient_id=PATIENT_ONE, appointment_date=FUTURE_DATE, start_time=SLOT_1
    )
    result = harness.himed.crear_cita(
        CreateAppointmentPayload(
            patient_id=PATIENT_ONE,
            location_id="1",
            professional_id="2000000001",
            modality_id="1",
            appointment_type_id="1",
            date=FUTURE_DATE_2,
            start_time=SLOT_2,
        )
    )
    new_id = result.appointment_id
    with harness.container.new_session() as session:
        reschedule = RescheduleOperation(
            old_appointment_id=old_id,
            new_appointment_id=None,
            patient_reference=patient_reference(PATIENT_ONE, harness.settings.reference_hash_secret),
            patient_entity_id="ENT-001",
            ghl_contact_id=GHl_CONTACT,
            appointment_date=FUTURE_DATE_2,
            start_time=SLOT_2,
            location_id="1",
            professional_id="2000000001",
            modality_id="1",
            appointment_type_id="1",
            status="create_unknown",
        )
        session.add(reschedule)
        session.commit()
        reschedule_id = reschedule.id

    reconcile = harness.client.post(
        f"/api/v1/reschedules/{reschedule_id}/reconcile",
        json={"patientId": PATIENT_ONE},
        headers=harness.headers,
    )
    assert reconcile.status_code == 200, reconcile.text
    data = reconcile.json()["data"]
    assert data["status"] == "completed"
    assert data["newAppointmentId"] == new_id
    assert harness.himed.appointments[old_id]["active"] is False


def test_reconcile_requires_matching_patient(harness):
    old_id = harness.himed.seed_appointment(patient_id=PATIENT_ONE)
    with harness.container.new_session() as session:
        reschedule = RescheduleOperation(
            old_appointment_id=old_id,
            patient_reference=patient_reference(PATIENT_ONE, harness.settings.reference_hash_secret),
            appointment_date=FUTURE_DATE_2,
            start_time=SLOT_2,
            location_id="1",
            professional_id="2000000001",
            modality_id="1",
            appointment_type_id="1",
            status="created_pending_cancel",
        )
        session.add(reschedule)
        session.commit()
        reschedule_id = reschedule.id
    response = harness.client.post(
        f"/api/v1/reschedules/{reschedule_id}/reconcile",
        json={"patientId": "1000000002"},
        headers=harness.headers,
    )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOT_FOUND"
