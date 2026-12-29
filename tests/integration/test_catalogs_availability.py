from app.integrations.himed.types import HiMedOperationFailed
from tests.conftest import FUTURE_DATE, FUTURE_DATE_2, SLOT_1


def test_booking_catalog_returns_all_levels_in_one_call(harness):
    response = harness.client.get("/api/v1/booking/catalog", headers=harness.headers)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["counts"] == {
        "locations": 2,
        "specialties": 2,
        "professionals": 2,
        "modalities": 3,
        "appointmentTypes": 3,
    }
    assert data["warnings"] == []
    assert {loc["locationId"] for loc in data["locations"]} == {"1", "2"}
    assert {(s["specialtyId"], s["locationId"]) for s in data["specialties"]} == {
        ("101", "1"),
        ("102", "2"),
    }
    assert {(p["professionalId"], p["locationId"], p["specialtyId"]) for p in data["professionals"]} == {
        ("2000000001", "1", "101"),
        ("2000000002", "2", "102"),
    }
    assert {(m["modalityId"], m["locationId"], m["professionalId"]) for m in data["modalities"]} == {
        ("1", "1", "2000000001"),
        ("2", "1", "2000000001"),
        ("1", "2", "2000000002"),
    }
    assert {(t["appointmentTypeId"], t["professionalId"]) for t in data["appointmentTypes"]} == {
        ("1", "2000000001"),
        ("2", "2000000001"),
        ("1", "2000000002"),
    }
    assert all("name" in item for item in data["locations"])
    assert all("name" in item for item in data["specialties"])
    assert all("name" in item for item in data["modalities"])
    # Llamadas internas deduplicadas por profesional/sede
    assert harness.himed.call_names().count("listarSedes") == 1
    assert harness.himed.call_names().count("listarEspecialidades") == 2
    assert harness.himed.call_names().count("listarUsuarios") == 2
    assert harness.himed.call_names().count("listarModalidades") == 2
    assert harness.himed.call_names().count("listarTiposCitas") == 2


def test_booking_catalog_optional_filters(harness):
    response = harness.client.get(
        "/api/v1/booking/catalog",
        params={"locationId": "1", "professionalId": "2000000001"},
        headers=harness.headers,
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["counts"] == {
        "locations": 1,
        "specialties": 1,
        "professionals": 1,
        "modalities": 2,
        "appointmentTypes": 2,
    }
    assert data["locations"][0]["locationId"] == "1"
    assert data["professionals"][0]["professionalId"] == "2000000001"
    assert all(m["professionalId"] == "2000000001" for m in data["modalities"])
    assert all(t["professionalId"] == "2000000001" for t in data["appointmentTypes"])

    bad = harness.client.get(
        "/api/v1/booking/catalog", params={"locationId": "bad id!"}, headers=harness.headers
    )
    assert bad.status_code == 422
    assert bad.json()["error"]["code"] == "INVALID_REQUEST"


def test_booking_catalog_filter_accepts_name_and_falls_back_if_no_match(harness):
    # Filtro por nombre (sin acentos) de la sede "Sede Ficticia Uno"
    by_name = harness.client.get(
        "/api/v1/booking/catalog",
        params={"locationId": "Uno"},
        headers=harness.headers,
    )
    assert by_name.status_code == 200, by_name.text
    data = by_name.json()["data"]
    assert data["counts"] == {
        "locations": 1,
        "specialties": 1,
        "professionals": 1,
        "modalities": 2,
        "appointmentTypes": 2,
    }
    assert data["locations"][0]["locationId"] == "1"

    # Filtro por nombre de especialidad sin acento
    by_specialty = harness.client.get(
        "/api/v1/booking/catalog",
        params={"specialtyId": "estetica"},
        headers=harness.headers,
    )
    assert by_specialty.status_code == 200, by_specialty.text
    data = by_specialty.json()["data"]
    assert data["counts"]["specialties"] == 1
    assert data["specialties"][0]["specialtyId"] == "102"

    # Un filtro que no coincide no deja el catálogo vacío: lo devuelve completo con warning
    fallback = harness.client.get(
        "/api/v1/booking/catalog",
        params={"locationId": "NOEXISTE"},
        headers=harness.headers,
    )
    assert fallback.status_code == 200, fallback.text
    body = fallback.json()["data"]
    assert body["counts"] == {
        "locations": 2,
        "specialties": 2,
        "professionals": 2,
        "modalities": 3,
        "appointmentTypes": 3,
    }
    assert any(
        w.get("scope") == "filter" and w.get("filter") == "locationId"
        for w in body["warnings"]
    )


def test_booking_catalog_maps_core_himed_errors(harness):
    harness.himed.catalogs_behavior = "timeout"
    response = harness.client.get("/api/v1/booking/catalog", headers=harness.headers)
    assert response.status_code == 504
    assert response.json()["error"]["code"] == "HIMED_TIMEOUT"

    harness.himed.catalogs_behavior = "auth_error"
    response = harness.client.get("/api/v1/booking/catalog", headers=harness.headers)
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "HIMED_AUTH_ERROR"


def test_booking_catalog_branch_business_error_is_warning(harness):
    original = harness.himed.listar_modalidades

    def fail_for_second(professional_id: str, location_id: str):
        if str(professional_id) == "2000000002":
            raise HiMedOperationFailed("No se encontró una configuración de autoagendamiento.")
        return original(professional_id, location_id)

    harness.himed.listar_modalidades = fail_for_second
    response = harness.client.get("/api/v1/booking/catalog", headers=harness.headers)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["counts"]["professionals"] == 2
    assert data["counts"]["modalities"] == 2  # solo las del profesional 1
    assert data["counts"]["appointmentTypes"] == 3
    assert len(data["warnings"]) == 1
    assert data["warnings"][0]["scope"] == "modalities"
    assert data["warnings"][0]["professionalId"] == "2000000002"


def test_catalog_endpoints(harness):
    headers = harness.headers
    locations = harness.client.get("/api/v1/locations", headers=headers)
    assert locations.status_code == 200
    data = locations.json()["data"]
    assert data["count"] == 2
    assert data["locations"][0]["locationId"] == "1"

    specialties = harness.client.get(
        "/api/v1/specialties", params={"locationId": "1"}, headers=headers
    )
    assert specialties.status_code == 200
    assert specialties.json()["data"]["specialties"][0]["specialtyId"] == "101"

    professionals = harness.client.get(
        "/api/v1/professionals",
        params={"locationId": "1", "specialtyId": "101"},
        headers=headers,
    )
    assert professionals.status_code == 200
    assert professionals.json()["data"]["professionals"][0]["professionalId"] == "2000000001"

    modalities = harness.client.get(
        "/api/v1/modalities",
        params={"professionalId": "2000000001", "locationId": "1"},
        headers=headers,
    )
    assert modalities.status_code == 200
    assert {m["modalityId"] for m in modalities.json()["data"]["modalities"]} == {"1", "2"}

    types = harness.client.get(
        "/api/v1/appointment-types",
        params={"professionalId": "2000000001"},
        headers=headers,
    )
    assert types.status_code == 200
    assert types.json()["data"]["appointmentTypes"][0]["appointmentTypeId"] == "1"


def test_catalog_query_validation(harness):
    assert harness.client.get("/api/v1/specialties", headers=harness.headers).status_code == 422
    bad = harness.client.get(
        "/api/v1/professionals",
        params={"locationId": "1", "specialtyId": "bad id!"},
        headers=harness.headers,
    )
    assert bad.status_code == 422
    assert bad.json()["error"]["code"] == "INVALID_REQUEST"


def test_catalog_himed_errors(harness):
    harness.himed.catalogs_behavior = "timeout"
    response = harness.client.get("/api/v1/locations", headers=harness.headers)
    assert response.status_code == 504
    assert response.json()["error"]["code"] == "HIMED_TIMEOUT"

    harness.himed.catalogs_behavior = "invalid"
    response = harness.client.get("/api/v1/locations", headers=harness.headers)
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "HIMED_INVALID_RESPONSE"

    harness.himed.catalogs_behavior = "auth_error"
    response = harness.client.get("/api/v1/locations", headers=harness.headers)
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "HIMED_AUTH_ERROR"


def test_availability_success_uses_himed_slots(harness):
    response = harness.client.post(
        "/api/v1/availability",
        json={
            "professionalId": "2000000001",
            "locationId": "1",
            "startDate": FUTURE_DATE,
            "endDate": FUTURE_DATE_2,
        },
        headers=harness.headers,
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["count"] == 8  # 4 horarios x 2 días
    assert data["timezone"] == "America/Bogota"
    assert data["slots"][0] == {
        "date": FUTURE_DATE,
        "startTime": SLOT_1,
        "duration": "00:30:00",
        "label": f"{FUTURE_DATE} 08:00",
    }
    assert data["range"] == {"startDate": FUTURE_DATE, "endDate": FUTURE_DATE_2}


def test_availability_empty_is_success(harness):
    harness.himed.slots = []
    response = harness.client.post(
        "/api/v1/availability",
        json={
            "professionalId": "2000000001",
            "locationId": "1",
            "startDate": FUTURE_DATE,
            "endDate": FUTURE_DATE,
        },
        headers=harness.headers,
    )
    assert response.status_code == 200
    assert response.json()["data"]["count"] == 0
    assert response.json()["data"]["slots"] == []


def test_availability_rejects_invalid_dates(harness):
    headers = harness.headers
    cases = [
        {"startDate": "2030-02-30", "endDate": "2030-03-01"},
        {"startDate": "11/03/2030", "endDate": "2030-03-12"},
        {"startDate": "2030-03-12", "endDate": "2030-03-11"},
        {"startDate": "2030-01-01", "endDate": "2030-03-02"},  # > 2 meses
        {"startDate": "2020-01-01", "endDate": "2020-01-02"},  # pasada
    ]
    for case in cases:
        response = harness.client.post(
            "/api/v1/availability",
            json={
                "professionalId": "2000000001",
                "locationId": "1",
                **case,
            },
            headers=headers,
        )
        assert response.status_code == 422, (case, response.text)
        assert response.json()["error"]["code"] == "INVALID_REQUEST"


def test_availability_two_month_boundary_is_allowed(harness):
    response = harness.client.post(
        "/api/v1/availability",
        json={
            "professionalId": "2000000001",
            "locationId": "1",
            "startDate": "2030-01-10",
            "endDate": "2030-03-10",
        },
        headers=harness.headers,
    )
    assert response.status_code == 200, response.text


def test_availability_maps_himed_errors(harness):
    harness.himed.availability_behavior = "timeout"
    response = harness.client.post(
        "/api/v1/availability",
        json={
            "professionalId": "2000000001",
            "locationId": "1",
            "startDate": FUTURE_DATE,
            "endDate": FUTURE_DATE,
        },
        headers=harness.headers,
    )
    assert response.status_code == 504
    assert response.json()["error"]["code"] == "HIMED_TIMEOUT"

    harness.himed.availability_behavior = "invalid"
    response = harness.client.post(
        "/api/v1/availability",
        json={
            "professionalId": "2000000001",
            "locationId": "1",
            "startDate": FUTURE_DATE,
            "endDate": FUTURE_DATE,
        },
        headers=harness.headers,
    )
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "HIMED_INVALID_RESPONSE"
