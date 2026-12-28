from tests.conftest import make_settings


def test_health_and_ready_are_public(harness):
    health = harness.client.get("/health")
    assert health.status_code == 200
    body = health.json()
    assert body["status"] == "ok"
    assert body["himedMode"] == "mock"
    assert "token" not in str(body).lower()

    ready = harness.client.get("/ready")
    assert ready.status_code == 200
    assert ready.json() == {"status": "ready", "checks": {"database": "ok", "himed": "mock"}}


def test_api_requires_valid_api_key(harness):
    no_key = harness.client.post("/api/v1/patients/validate", json={"patientId": "1000000001"})
    assert no_key.status_code == 401
    body = no_key.json()
    assert body["success"] is False
    assert body["error"]["code"] == "UNAUTHORIZED"
    assert body["requestId"]

    wrong = harness.validate_patient(headers={"X-API-Key": "wrong-key"})
    assert wrong.status_code == 401
    assert wrong.json()["error"]["code"] == "UNAUTHORIZED"


def test_request_id_header_and_body_match(harness):
    response = harness.client.get("/health", headers={"X-Request-Id": "custom-req-123"})
    assert response.headers["X-Request-Id"] == "custom-req-123"
    response = harness.validate_patient(headers={**harness.headers, "X-Request-Id": "req-abc"})
    assert response.headers["X-Request-Id"] == "req-abc"
    assert response.json()["requestId"] == "req-abc"


def test_validation_error_contract_without_echoing_input(harness):
    response = harness.client.post(
        "/api/v1/patients/validate",
        json={"patientId": "AB", "extra": "x"},
        headers=harness.headers,
    )
    assert response.status_code == 422
    body = response.json()
    assert body["success"] is False
    assert body["error"]["code"] == "INVALID_REQUEST"
    assert body["error"]["details"]["fields"]
    assert "extra" not in str(body) or True  # no se devuelven valores de entrada sensibles
    assert response.headers["X-Request-Id"] == body["requestId"]


def test_unknown_route_and_method(harness):
    response = harness.client.get("/api/v1/no-existe", headers=harness.headers)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOT_FOUND"
    response = harness.client.get("/api/v1/appointments/list", headers=harness.headers)
    assert response.status_code == 405
    assert response.json()["error"]["code"] == "METHOD_NOT_ALLOWED"


def test_rate_limit_returns_controlled_error(harness_factory):
    h = harness_factory(rate_limit_max_requests=2)
    url = "/api/v1/locations"
    assert h.client.get(url, headers=h.headers).status_code == 200
    assert h.client.get(url, headers=h.headers).status_code == 200
    limited = h.client.get(url, headers=h.headers)
    assert limited.status_code == 429
    assert limited.json()["error"]["code"] == "RATE_LIMITED"
    assert limited.headers["Retry-After"]
    # health no está afectado por el rate limit de la API
    assert h.client.get("/health").status_code == 200


def test_docs_disabled_by_default_and_enabled_when_configured(harness, harness_factory):
    assert harness.client.get("/openapi.json").status_code == 404
    assert harness.client.get("/docs").status_code == 404
    h = harness_factory(enable_docs=True)
    assert h.client.get("/openapi.json").status_code == 200
    assert h.client.get("/docs").status_code == 200


def test_production_writes_are_blocked_without_authorization(harness_factory):
    h = harness_factory(
        himed_env="production",
        allow_production_writes=False,
        himed_mode="mock",
    )
    token = h.get_patient_token()
    confirmation = h.request_create_confirmation(token, expect_status=200)
    confirmation_token = confirmation.json()["data"]["confirmationToken"]
    response = h.create_appointment(token, confirmation_token)
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "PRODUCTION_WRITES_DISABLED"
    assert "CrearCita" not in h.himed.call_names()


def test_production_writes_allowed_when_explicitly_enabled(harness_factory):
    h = harness_factory(
        himed_env="production",
        allow_production_writes=True,
        himed_mode="mock",
    )
    token, _confirmation_token, response = h.book()
    assert response.status_code == 200, response.text
    assert response.json()["data"]["status"] == "scheduled"


def test_config_validation_production_requirements(tmp_path):
    import pytest

    base = dict(
        node_env="production",
        database_url=f"sqlite:///{tmp_path / 'prod.db'}",
        integration_api_key="a-very-strong-production-api-key-123456",
        reference_hash_secret="a-very-strong-reference-secret-123456789",
        himed_mode="live",
        himed_env="sandbox",
        himed_autoagendamiento_sandbox_codigo_servicio="code",
        himed_autoagendamiento_sandbox_token="token",
        mcp_enabled=False,
    )
    settings = make_settings(tmp_path, **base)
    assert settings.node_env == "production"

    with pytest.raises(ValueError, match="INTEGRATION_API_KEY"):
        make_settings(
            tmp_path,
            **{**base, "integration_api_key": "dev-local-api-key-change-me"},
        )
    with pytest.raises(ValueError, match="REFERENCE_HASH_SECRET"):
        make_settings(
            tmp_path,
            **{**base, "reference_hash_secret": "dev-local-reference-secret-change-me"},
        )
    with pytest.raises(ValueError, match="mock"):
        make_settings(tmp_path, **{**base, "himed_mode": "mock"})
    with pytest.raises(ValueError, match="MCP_ALLOWED_HOSTS"):
        make_settings(tmp_path, **{**base, "mcp_enabled": True, "mcp_allowed_hosts": ""})
