import json

import httpx
import pytest

from app.core.config import Settings
from app.integrations.ghl.client import GhlAuthError, GhlError, GhlHttpClient


def make_settings():
    return Settings(
        _env_file=None,
        node_env="test",
        himed_mode="mock",
        integration_api_key="test-api-key-0123456789abcdef",
        reference_hash_secret="test-reference-secret-0123456789abcdef",
        ghl_base_url="https://services.leadconnectorhq.com",
        ghl_api_version="2021-07-28",
        ghl_private_integration_token="ghl-secret-token",
        ghl_location_id="loc-1",
        mcp_enabled=False,
    )


def make_client(handler):
    return GhlHttpClient(make_settings(), http_client=httpx.Client(transport=httpx.MockTransport(handler)))


def test_update_contact_custom_fields_request_shape():
    captured = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"contact": {"id": "contact-1"}})

    client = make_client(handler)
    client.update_contact_custom_fields(
        "contact-1",
        [
            {"id": "field-patient", "value": "1000000001"},
            {"id": "field-status", "value": "scheduled"},
        ],
    )

    request = captured[0]
    assert request.method == "PUT"
    assert str(request.url) == "https://services.leadconnectorhq.com/contacts/contact-1"
    assert request.headers["Authorization"] == "Bearer ghl-secret-token"
    assert request.headers["Version"] == "2021-07-28"
    assert json.loads(request.content) == {
        "customFields": [
            {"id": "field-patient", "value": "1000000001"},
            {"id": "field-status", "value": "scheduled"},
        ]
    }


def test_auth_error_is_mapped():
    def handler(_request):
        return httpx.Response(401, json={"message": "unauthorized"})

    client = make_client(handler)
    with pytest.raises(GhlAuthError):
        client.update_contact_custom_fields("contact-1", [{"id": "f", "value": "v"}])


def test_server_error_and_timeout_are_mapped():
    def handler_500(_request):
        return httpx.Response(500, json={"message": "error"})

    with pytest.raises(GhlError):
        make_client(handler_500).update_contact_custom_fields("c", [{"id": "f", "value": "v"}])

    def handler_timeout(request):
        raise httpx.ReadTimeout("timeout", request=request)

    with pytest.raises(GhlError):
        make_client(handler_timeout).update_contact_custom_fields("c", [{"id": "f", "value": "v"}])


def test_empty_fields_does_not_call_ghl():
    calls = {"n": 0}

    def handler(_request):
        calls["n"] += 1
        return httpx.Response(200, json={})

    make_client(handler).update_contact_custom_fields("c", [])
    assert calls["n"] == 0
