"""Prueba del cliente MockHiMed (modo demo sin credenciales)."""

from fastapi.testclient import TestClient

from app.core.config import Settings
from tests.conftest import PATIENT_ONE, PATIENT_ONE_NAME


def test_full_flow_with_builtin_mock_client(tmp_path):
    settings = Settings(
        _env_file=None,
        node_env="test",
        himed_mode="mock",
        himed_env="sandbox",
        database_url=f"sqlite:///{tmp_path / 'mock.db'}",
        integration_api_key="test-api-key-0123456789abcdef",
        reference_hash_secret="test-reference-secret-0123456789abcdef",
        mcp_enabled=False,
        enable_docs=False,
    )
    from app.main import create_app

    headers = {"X-API-Key": settings.integration_api_key}
    with TestClient(create_app(settings)) as client:
        assert client.get("/health").json()["himedMode"] == "mock"
        validate = client.post(
            "/api/v1/patients/validate", json={"patientId": PATIENT_ONE}, headers=headers
        )
        assert validate.status_code == 200, validate.text
        token = client.post(
            "/api/v1/patients/verify",
            json={
                "verificationSessionId": validate.json()["data"]["verificationSessionId"],
                "fullName": PATIENT_ONE_NAME,
            },
            headers=headers,
        ).json()["data"]["patientVerificationToken"]

        locations = client.get("/api/v1/locations", headers=headers).json()["data"]["locations"]
        assert locations
        specialties = client.get(
            "/api/v1/specialties", params={"locationId": locations[0]["locationId"]}, headers=headers
        ).json()["data"]["specialties"]
        professionals = client.get(
            "/api/v1/professionals",
            params={
                "locationId": locations[0]["locationId"],
                "specialtyId": specialties[0]["specialtyId"],
            },
            headers=headers,
        ).json()["data"]["professionals"]
        modalities = client.get(
            "/api/v1/modalities",
            params={
                "professionalId": professionals[0]["professionalId"],
                "locationId": locations[0]["locationId"],
            },
            headers=headers,
        ).json()["data"]["modalities"]
        types = client.get(
            "/api/v1/appointment-types",
            params={"professionalId": professionals[0]["professionalId"]},
            headers=headers,
        ).json()["data"]["appointmentTypes"]

        availability = client.post(
            "/api/v1/availability",
            json={
                "professionalId": professionals[0]["professionalId"],
                "locationId": locations[0]["locationId"],
                "startDate": "2030-03-11",
                "endDate": "2030-03-12",
            },
            headers=headers,
        ).json()["data"]
        slot = availability["slots"][0]
        common = {
            "patientId": PATIENT_ONE,
            "patientVerificationToken": token,
            "locationId": locations[0]["locationId"],
            "professionalId": professionals[0]["professionalId"],
            "modalityId": modalities[0]["modalityId"],
            "appointmentTypeId": types[0]["appointmentTypeId"],
            "date": slot["date"],
            "startTime": slot["startTime"],
        }
        confirmation = client.post(
            "/api/v1/confirmations/appointment-create", json=common, headers=headers
        )
        assert confirmation.status_code == 200, confirmation.text
        created = client.post(
            "/api/v1/appointments/create",
            json={**common, "confirmationToken": confirmation.json()["data"]["confirmationToken"]},
            headers=headers,
        )
        assert created.status_code == 200, created.text
        appointment_id = created.json()["data"]["appointmentId"]

        listed = client.post(
            "/api/v1/appointments/list",
            json={"patientId": PATIENT_ONE, "patientVerificationToken": token},
            headers=headers,
        )
        assert listed.json()["data"]["count"] == 1

        cancel_conf = client.post(
            "/api/v1/confirmations/appointment-cancel",
            json={
                "patientId": PATIENT_ONE,
                "patientVerificationToken": token,
                "appointmentId": appointment_id,
            },
            headers=headers,
        )
        cancelled = client.post(
            "/api/v1/appointments/cancel",
            json={
                "patientId": PATIENT_ONE,
                "patientVerificationToken": token,
                "confirmationToken": cancel_conf.json()["data"]["confirmationToken"],
                "appointmentId": appointment_id,
            },
            headers=headers,
        )
        assert cancelled.status_code == 200, cancelled.text
        assert cancelled.json()["data"]["status"] == "cancelled"
