import asyncio
import json

from app.mcp.server import create_mcp_server
from tests.conftest import (
    FUTURE_DATE,
    FUTURE_DATE_2,
    PATIENT_ONE,
    PATIENT_ONE_NAME,
    SLOT_1,
    SLOT_2,
    GHl_CONTACT,
)

EXPECTED_TOOLS = {
    "validate_patient",
    "verify_patient",
    "list_locations",
    "list_specialties",
    "list_professionals",
    "list_modalities",
    "list_appointment_types",
    "get_booking_catalog",
    "check_availability",
    "request_appointment_confirmation",
    "create_appointment",
    "list_appointments",
    "request_cancellation_confirmation",
    "cancel_appointment",
    "request_reschedule_confirmation",
    "reschedule_appointment",
    "reconcile_reschedule",
    "get_operation_status",
    "retry_pending_ghl_sync",
}


def call_tool(server, name, arguments=None):
    result = asyncio.run(server.call_tool(name, arguments or {}))
    return result.structured_content


def test_mcp_tools_registered(harness):
    server = create_mcp_server(harness.container)
    tools = asyncio.run(server.list_tools())
    names = {tool.name for tool in tools}
    assert EXPECTED_TOOLS.issubset(names)


def test_mcp_full_booking_flow(harness):
    server = create_mcp_server(harness.container)

    validate = call_tool(
        server, "validate_patient", {"patient_id": PATIENT_ONE, "ghl_contact_id": GHl_CONTACT}
    )
    assert validate["success"] is True
    session_id = validate["data"]["verificationSessionId"]

    verify = call_tool(
        server,
        "verify_patient",
        {
            "verification_session_id": session_id,
            "full_name": PATIENT_ONE_NAME.lower(),
            "ghl_contact_id": GHl_CONTACT,
        },
    )
    assert verify["success"] is True
    patient_token = verify["data"]["patientVerificationToken"]

    catalog = call_tool(server, "get_booking_catalog")
    assert catalog["success"] is True
    assert catalog["data"]["counts"] == {
        "locations": 2,
        "specialties": 2,
        "professionals": 2,
        "modalities": 3,
        "appointmentTypes": 3,
    }
    filtered_catalog = call_tool(
        server, "get_booking_catalog", {"location_id": "1", "professional_id": "2000000001"}
    )
    assert filtered_catalog["data"]["counts"]["professionals"] == 1
    # Filtro por nombre (como podría enviarlo el agente) y filtro inválido con fallback
    name_catalog = call_tool(
        server, "get_booking_catalog", {"location_id": "Sede Ficticia Dos"}
    )
    assert name_catalog["success"] is True
    assert name_catalog["data"]["counts"]["locations"] == 1
    assert name_catalog["data"]["locations"][0]["locationId"] == "2"
    bogus_catalog = call_tool(
        server, "get_booking_catalog", {"location_id": "{{locationId}}"}
    )
    assert bogus_catalog["success"] is True
    assert bogus_catalog["data"]["counts"]["locations"] == 2
    assert bogus_catalog["data"]["warnings"]

    locations = call_tool(server, "list_locations")
    assert locations["data"]["count"] == 2
    specialties = call_tool(server, "list_specialties", {"location_id": "1"})
    assert specialties["data"]["count"] == 1
    professionals = call_tool(
        server, "list_professionals", {"location_id": "1", "specialty_id": "101"}
    )
    assert professionals["data"]["count"] == 1
    modalities = call_tool(
        server, "list_modalities", {"professional_id": "2000000001", "location_id": "1"}
    )
    assert modalities["data"]["count"] == 2
    types = call_tool(server, "list_appointment_types", {"professional_id": "2000000001"})
    assert types["data"]["count"] == 2

    availability = call_tool(
        server,
        "check_availability",
        {
            "professional_id": "2000000001",
            "location_id": "1",
            "start_date": FUTURE_DATE,
            "end_date": FUTURE_DATE_2,
        },
    )
    assert availability["success"] is True
    assert availability["data"]["count"] == 8

    confirmation = call_tool(
        server,
        "request_appointment_confirmation",
        {
            "patient_id": PATIENT_ONE,
            "patient_verification_token": patient_token,
            "location_id": "1",
            "professional_id": "2000000001",
            "modality_id": "1",
            "appointment_type_id": "1",
            "date": FUTURE_DATE,
            "start_time": SLOT_1,
            "ghl_contact_id": GHl_CONTACT,
        },
    )
    assert confirmation["success"] is True
    confirmation_token = confirmation["data"]["confirmationToken"]

    created = call_tool(
        server,
        "create_appointment",
        {
            "patient_id": PATIENT_ONE,
            "patient_verification_token": patient_token,
            "confirmation_token": confirmation_token,
            "location_id": "1",
            "professional_id": "2000000001",
            "modality_id": "1",
            "appointment_type_id": "1",
            "date": FUTURE_DATE,
            "start_time": SLOT_1,
            "ghl_contact_id": GHl_CONTACT,
        },
    )
    assert created["success"] is True
    appointment_id = created["data"]["appointmentId"]
    assert created["data"]["ghlSync"]["status"] == "synced"

    listed = call_tool(
        server,
        "list_appointments",
        {
            "patient_id": PATIENT_ONE,
            "patient_verification_token": patient_token,
            "ghl_contact_id": GHl_CONTACT,
        },
    )
    assert listed["data"]["count"] == 1

    cancel_req = call_tool(
        server,
        "request_cancellation_confirmation",
        {
            "patient_id": PATIENT_ONE,
            "patient_verification_token": patient_token,
            "appointment_id": appointment_id,
            "ghl_contact_id": GHl_CONTACT,
        },
    )
    cancel = call_tool(
        server,
        "cancel_appointment",
        {
            "patient_id": PATIENT_ONE,
            "patient_verification_token": patient_token,
            "confirmation_token": cancel_req["data"]["confirmationToken"],
            "appointment_id": appointment_id,
            "ghl_contact_id": GHl_CONTACT,
        },
    )
    assert cancel["success"] is True
    assert cancel["data"]["status"] == "cancelled"


def test_mcp_reschedule_flow_and_error_handling(harness):
    server = create_mcp_server(harness.container)

    missing = call_tool(server, "validate_patient", {"patient_id": "99999999"})
    assert missing["success"] is False
    assert missing["error"]["code"] == "PATIENT_NOT_FOUND"
    assert missing["handoffRequired"] is True

    validate = call_tool(server, "validate_patient", {"patient_id": PATIENT_ONE})
    verify = call_tool(
        server,
        "verify_patient",
        {
            "verification_session_id": validate["data"]["verificationSessionId"],
            "full_name": PATIENT_ONE_NAME,
        },
    )
    token = verify["data"]["patientVerificationToken"]
    conf = call_tool(
        server,
        "request_appointment_confirmation",
        {
            "patient_id": PATIENT_ONE,
            "patient_verification_token": token,
            "location_id": "1",
            "professional_id": "2000000001",
            "modality_id": "1",
            "date": FUTURE_DATE,
            "start_time": SLOT_1,
        },
    )
    created = call_tool(
        server,
        "create_appointment",
        {
            "patient_id": PATIENT_ONE,
            "patient_verification_token": token,
            "confirmation_token": conf["data"]["confirmationToken"],
            "location_id": "1",
            "professional_id": "2000000001",
            "modality_id": "1",
            "date": FUTURE_DATE,
            "start_time": SLOT_1,
        },
    )
    old_id = created["data"]["appointmentId"]

    reschedule_conf = call_tool(
        server,
        "request_reschedule_confirmation",
        {
            "patient_id": PATIENT_ONE,
            "patient_verification_token": token,
            "appointment_id": old_id,
            "location_id": "1",
            "professional_id": "2000000001",
            "modality_id": "1",
            "date": FUTURE_DATE_2,
            "start_time": SLOT_2,
        },
    )
    assert reschedule_conf["success"] is True
    rescheduled = call_tool(
        server,
        "reschedule_appointment",
        {
            "patient_id": PATIENT_ONE,
            "patient_verification_token": token,
            "confirmation_token": reschedule_conf["data"]["confirmationToken"],
            "appointment_id": old_id,
            "location_id": "1",
            "professional_id": "2000000001",
            "modality_id": "1",
            "date": FUTURE_DATE_2,
            "start_time": SLOT_2,
        },
    )
    assert rescheduled["success"] is True
    new_id = rescheduled["data"]["newAppointmentId"]

    status = call_tool(
        server, "get_operation_status", {"operation_id": rescheduled["requestId"]}
    )
    assert status["success"] is True
    assert status["data"]["status"] == "completed"

    invalid = call_tool(
        server,
        "check_availability",
        {
            "professional_id": "2000000001",
            "location_id": "1",
            "start_date": "2030-01-01",
            "end_date": "2030-06-01",
        },
    )
    assert invalid["success"] is False
    assert invalid["error"]["code"] == "INVALID_REQUEST"
    _ = new_id


def test_mcp_http_endpoint_mounted_and_protected(harness_factory):
    h = harness_factory(mcp_enabled=True)
    url = "/mcp"
    base_headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    init_payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "pytest", "version": "1.0"},
        },
    }
    unauthorized = h.client.post(url, json=init_payload, headers=base_headers)
    assert unauthorized.status_code == 401
    assert unauthorized.json()["error"]["code"] == "UNAUTHORIZED"

    headers = {**base_headers, "X-API-Key": h.settings.integration_api_key}
    initialized = h.client.post(url, json=init_payload, headers=headers)
    assert initialized.status_code == 200, initialized.text
    assert initialized.json()["result"]["serverInfo"]["name"] == "lm-dermatologica-integration"

    tools_list = h.client.post(
        url,
        json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        headers=headers,
    )
    assert tools_list.status_code == 200
    names = {t["name"] for t in tools_list.json()["result"]["tools"]}
    assert "validate_patient" in names and "create_appointment" in names

    call = h.client.post(
        url,
        json={
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "list_locations", "arguments": {}},
        },
        headers=headers,
    )
    assert call.status_code == 200, call.text
    content = call.json()["result"]["content"][0]["text"]
    payload = json.loads(content)
    assert payload["success"] is True
    assert payload["data"]["count"] == 2
    # REST sigue funcionando en el mismo servicio
    assert h.client.get("/health").status_code == 200
    assert h.client.get("/api/v1/locations", headers=h.headers).status_code == 200
