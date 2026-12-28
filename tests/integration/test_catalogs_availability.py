from tests.conftest import FUTURE_DATE, FUTURE_DATE_2, SLOT_1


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
