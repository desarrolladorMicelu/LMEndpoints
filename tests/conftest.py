from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.container import build_container
from app.core.config import Settings
from app.main import create_app
from tests.fixtures.fakes import FakeGhlClient, FakeHiMedClient

API_KEY = "test-api-key-0123456789abcdef"
PATIENT_ONE = "1000000001"
PATIENT_ONE_NAME = "PACIENTE DE PRUEBAS UNO"
PATIENT_TWO = "1000000002"
PATIENT_TWO_NAME = "PACIENTE DE PRUEBAS DOS"
GHl_CONTACT = "contact-test-1"
FUTURE_DATE = "2030-03-11"
FUTURE_DATE_2 = "2030-03-12"
SLOT_1 = "08:00:00"
SLOT_2 = "09:00:00"


def make_settings(tmp_path, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "node_env": "test",
        "himed_env": "sandbox",
        "himed_mode": "mock",
        "database_url": f"sqlite:///{tmp_path / 'test.db'}",
        "integration_api_key": API_KEY,
        "reference_hash_secret": "test-reference-secret-0123456789abcdef",
        "himed_read_retries": 0,
        "mcp_enabled": False,
        "rate_limit_max_requests": 5000,
        "rate_limit_window_seconds": 60,
        "ghl_private_integration_token": "ghl-test-token",
        "ghl_api_version": "2021-07-28",
        "ghl_location_id": "loc-test-1",
        "ghl_field_himed_patient_id": "field-patient",
        "ghl_field_himed_entity_id": "field-entity",
        "ghl_field_himed_appointment_id": "field-appointment",
        "ghl_field_himed_appointment_date": "field-date",
        "ghl_field_himed_appointment_status": "field-status",
        "enable_docs": False,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


class Harness:
    def __init__(
        self,
        settings: Settings,
        himed: FakeHiMedClient,
        ghl: FakeGhlClient,
        container,
        app,
        client: TestClient,
    ) -> None:
        self.settings = settings
        self.himed = himed
        self.ghl = ghl
        self.container = container
        self.app = app
        self.client = client
        self.headers = {"X-API-Key": settings.integration_api_key}

    def validate_patient(
        self,
        patient_id: str = PATIENT_ONE,
        ghl_contact_id: str | None = GHl_CONTACT,
        headers: dict[str, str] | None = None,
    ):
        body: dict[str, Any] = {"patientId": patient_id}
        if ghl_contact_id is not None:
            body["ghlContactId"] = ghl_contact_id
        return self.client.post(
            "/api/v1/patients/validate", json=body, headers=headers or self.headers
        )

    def verify_patient(
        self,
        verification_session_id: str,
        full_name: str,
        ghl_contact_id: str | None = GHl_CONTACT,
    ):
        body: dict[str, Any] = {
            "verificationSessionId": verification_session_id,
            "fullName": full_name,
        }
        if ghl_contact_id is not None:
            body["ghlContactId"] = ghl_contact_id
        return self.client.post("/api/v1/patients/verify", json=body, headers=self.headers)

    def get_patient_token(
        self,
        patient_id: str = PATIENT_ONE,
        full_name: str = PATIENT_ONE_NAME,
        ghl_contact_id: str | None = GHl_CONTACT,
    ) -> str:
        validate = self.validate_patient(patient_id, ghl_contact_id)
        assert validate.status_code == 200, validate.text
        session_id = validate.json()["data"]["verificationSessionId"]
        verify = self.verify_patient(session_id, full_name, ghl_contact_id)
        assert verify.status_code == 200, verify.text
        return verify.json()["data"]["patientVerificationToken"]

    def request_create_confirmation(
        self,
        patient_token: str,
        *,
        patient_id: str = PATIENT_ONE,
        ghl_contact_id: str | None = GHl_CONTACT,
        location_id: str = "1",
        professional_id: str = "2000000001",
        modality_id: str = "1",
        appointment_type_id: str | None = "1",
        date: str = FUTURE_DATE,
        start_time: str = SLOT_1,
        expect_status: int | None = None,
    ):
        body: dict[str, Any] = {
            "patientId": patient_id,
            "patientVerificationToken": patient_token,
            "locationId": location_id,
            "professionalId": professional_id,
            "modalityId": modality_id,
            "date": date,
            "startTime": start_time,
        }
        if appointment_type_id is not None:
            body["appointmentTypeId"] = appointment_type_id
        if ghl_contact_id is not None:
            body["ghlContactId"] = ghl_contact_id
        response = self.client.post(
            "/api/v1/confirmations/appointment-create", json=body, headers=self.headers
        )
        if expect_status is not None:
            assert response.status_code == expect_status, response.text
        return response

    def create_appointment(
        self,
        patient_token: str,
        confirmation_token: str,
        *,
        patient_id: str = PATIENT_ONE,
        ghl_contact_id: str | None = GHl_CONTACT,
        location_id: str = "1",
        professional_id: str = "2000000001",
        modality_id: str = "1",
        appointment_type_id: str | None = "1",
        date: str = FUTURE_DATE,
        start_time: str = SLOT_1,
        idempotency_key: str | None = None,
        headers: dict[str, str] | None = None,
    ):
        body: dict[str, Any] = {
            "patientId": patient_id,
            "patientVerificationToken": patient_token,
            "confirmationToken": confirmation_token,
            "locationId": location_id,
            "professionalId": professional_id,
            "modalityId": modality_id,
            "date": date,
            "startTime": start_time,
        }
        if appointment_type_id is not None:
            body["appointmentTypeId"] = appointment_type_id
        if ghl_contact_id is not None:
            body["ghlContactId"] = ghl_contact_id
        if idempotency_key is not None:
            body["idempotencyKey"] = idempotency_key
        merged_headers = dict(self.headers)
        if headers:
            merged_headers.update(headers)
        return self.client.post(
            "/api/v1/appointments/create", json=body, headers=merged_headers
        )

    def book(
        self,
        *,
        patient_id: str = PATIENT_ONE,
        patient_name: str = PATIENT_ONE_NAME,
        ghl_contact_id: str | None = GHl_CONTACT,
        date: str = FUTURE_DATE,
        start_time: str = SLOT_1,
        location_id: str = "1",
        professional_id: str = "2000000001",
        modality_id: str = "1",
    ):
        token = self.get_patient_token(patient_id, patient_name, ghl_contact_id)
        confirmation = self.request_create_confirmation(
            token,
            patient_id=patient_id,
            ghl_contact_id=ghl_contact_id,
            location_id=location_id,
            professional_id=professional_id,
            modality_id=modality_id,
            date=date,
            start_time=start_time,
        )
        assert confirmation.status_code == 200, confirmation.text
        confirmation_token = confirmation.json()["data"]["confirmationToken"]
        return token, confirmation_token, self.create_appointment(
            token,
            confirmation_token,
            patient_id=patient_id,
            ghl_contact_id=ghl_contact_id,
            location_id=location_id,
            professional_id=professional_id,
            modality_id=modality_id,
            date=date,
            start_time=start_time,
        )


@pytest.fixture
def harness(tmp_path):
    settings = make_settings(tmp_path)
    himed = FakeHiMedClient()
    ghl = FakeGhlClient()
    container = build_container(settings, himed=himed, ghl_client=ghl)
    app = create_app(settings, container=container)
    with TestClient(app) as client:
        yield Harness(settings, himed, ghl, container, app, client)


@pytest.fixture
def harness_factory(tmp_path):
    stack = []
    counter = {"n": 0}

    def _make(**overrides: Any) -> Harness:
        himed_obj = overrides.pop("himed_obj", None)
        ghl_obj = overrides.pop("ghl_obj", None)
        counter["n"] += 1
        overrides.setdefault(
            "database_url",
            f"sqlite:///{tmp_path / f'test_{counter['n']}.db'}",
        )
        settings = make_settings(tmp_path, **overrides)
        himed = himed_obj or FakeHiMedClient()
        ghl = ghl_obj or FakeGhlClient()
        container = build_container(
            settings,
            himed=himed,
            ghl_client=ghl,
        )
        app = create_app(settings, container=container)
        client = TestClient(app)
        client.__enter__()
        h = Harness(settings, himed, ghl, container, app, client)
        stack.append((client, container))
        return h

    yield _make
    for client, container in reversed(stack):
        try:
            client.__exit__(None, None, None)
        except Exception:
            pass
        container.close()
