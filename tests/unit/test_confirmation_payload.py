from app.services.confirmations import (
    OP_CREATE,
    compute_payload_hash,
    create_payload_details,
)


def test_confirmation_hash_is_bound_to_patient_contact_and_slot():
    class _S:
        reference_hash_secret = "secret-for-tests"

    details = create_payload_details(
        location_id="1",
        professional_id="2",
        modality_id="3",
        appointment_type_id="4",
        date="2030-01-10",
        start_time="10:30:00",
    )
    base = compute_payload_hash(
        _S(), operation_type=OP_CREATE, patient_id="1000000001", ghl_contact_id="c1", details=details
    )
    assert base == compute_payload_hash(
        _S(), operation_type=OP_CREATE, patient_id="1000000001", ghl_contact_id="c1", details=dict(reversed(list(details.items())))
    )
    assert base != compute_payload_hash(
        _S(), operation_type=OP_CREATE, patient_id="1000000002", ghl_contact_id="c1", details=details
    )
    assert base != compute_payload_hash(
        _S(), operation_type=OP_CREATE, patient_id="1000000001", ghl_contact_id="c2", details=details
    )
    changed = dict(details)
    changed["startTime"] = "11:00:00"
    assert base != compute_payload_hash(
        _S(), operation_type=OP_CREATE, patient_id="1000000001", ghl_contact_id="c1", details=changed
    )
    assert base != compute_payload_hash(
        _S(), operation_type="cancel_appointment", patient_id="1000000001", ghl_contact_id="c1", details=details
    )
