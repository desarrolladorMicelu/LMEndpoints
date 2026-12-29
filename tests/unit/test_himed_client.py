import json

import httpx
import pytest

from app.core.config import Settings
from app.integrations.himed.client import HiMedHttpClient
from app.integrations.himed.types import (
    CreateAppointmentPayload,
    HiMedAuthError,
    HiMedInvalidResponse,
    HiMedOperationFailed,
    HiMedTimeout,
    HiMedUnavailable,
)

SANDBOX_URL = "https://sandbox.himed.test/notificaciones/envioConsumoAutoagendamiento"
PROD_URL = "https://prod.himed.test/notificaciones/envioConsumoAutoagendamiento"


def make_live_settings(**overrides):
    values = {
        "node_env": "test",
        "himed_env": "sandbox",
        "himed_mode": "live",
        "himed_sandbox_url": SANDBOX_URL,
        "himed_production_url": PROD_URL,
        "himed_autoagendamiento_sandbox_codigo_servicio": "codigo-sandbox",
        "himed_autoagendamiento_sandbox_token": "token-sandbox",
        "himed_autoagendamiento_production_codigo_servicio": "codigo-prod",
        "himed_autoagendamiento_production_token": "token-prod",
        "himed_read_retries": 0,
        "integration_api_key": "test-api-key-0123456789abcdef",
        "reference_hash_secret": "test-reference-secret-0123456789abcdef",
        "mcp_enabled": False,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def make_client(settings, handler):
    transport = httpx.MockTransport(handler)
    http_client = httpx.Client(transport=transport)
    return HiMedHttpClient(settings, http_client=http_client)


def capture(requests, response_factory):
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        requests.append((request, body))
        return response_factory(request, body)

    return handler


def test_sandbox_request_includes_raw_credentials_and_no_bearer_header():
    requests = []

    def responder(_request, _body):
        return httpx.Response(201, json=[{"cantidad": 1, "nombre": "PACIENTE FICTICIO", "idEntidad": "ENT-1"}])

    client = make_client(make_live_settings(), capture(requests, responder))
    result = client.existe_paciente("12345678")

    assert result.exists is True
    assert result.full_name == "PACIENTE FICTICIO"
    assert result.entity_id == "ENT-1"
    request, body = requests[0]
    assert str(request.url) == SANDBOX_URL
    assert body["accion"] == "existePaciente"
    assert body["codigo_servicio"] == "codigo-sandbox"
    assert body["token"] == "token-sandbox"
    assert "authorization" not in {k.lower() for k in request.headers}
    assert request.headers["content-type"] == "application/json"


def test_production_environment_uses_production_url_and_credentials():
    requests = []

    def responder(_request, _body):
        return httpx.Response(200, json=[{"idSede": 1, "sede": "Sede Ficticia"}])

    settings = make_live_settings(himed_env="production")
    client = make_client(settings, capture(requests, responder))
    client.listar_sedes()
    request, body = requests[0]
    assert str(request.url) == PROD_URL
    assert body["codigo_servicio"] == "codigo-prod"
    assert body["token"] == "token-prod"


def test_sandbox_missing_credentials_does_not_fall_back_to_production():
    with pytest.raises(ValueError, match="sandbox"):
        make_live_settings(
            himed_autoagendamiento_sandbox_codigo_servicio="",
            himed_autoagendamiento_sandbox_token="",
        )


def test_production_url_is_required_for_production_env():
    with pytest.raises(ValueError, match="HIMED_PRODUCTION_URL"):
        make_live_settings(himed_env="production", himed_production_url="")


def test_existe_paciente_not_found_returns_exists_false():
    def responder(_request, _body):
        return httpx.Response(200, json={"mensaje": "El paciente no se encuentra registrado.", "cantidad": 0})

    client = make_client(make_live_settings(), capture([], responder))
    assert client.existe_paciente("99999999").exists is False


def test_auth_error_from_http_200_message_is_mapped():
    def responder(_request, _body):
        return httpx.Response(200, json={"mensaje": "El token ingresado no es correcto"})

    client = make_client(make_live_settings(), capture([], responder))
    with pytest.raises(HiMedAuthError):
        client.listar_sedes()


def test_catalog_parsing_and_payload_types():
    requests = []

    def responder(_request, body):
        action = body["accion"]
        if action == "listarSedes":
            return httpx.Response(200, json=[{"idSede": 1, "sede": "Sede A", "telefono": "1", "celular": "2"}])
        if action == "listarEspecialidades":
            return httpx.Response(200, json=[{"idEspecialidad": "232", "descripcion": "Dermatología"}])
        if action == "listarUsuarios":
            return httpx.Response(200, json=[{"idUsuario": "123", "usuario": "Dra. X", "especialidad": "DERM", "success": True}])
        if action == "listarModalidades":
            return httpx.Response(200, json=[{"idModalidad": 1, "descripcion": "Presencial"}])
        if action == "listarTiposCitas":
            return httpx.Response(200, json=[{"ID": 2, "nombre": "Control", "recomendacion": "Recomendación", "success": True}])
        raise AssertionError(action)

    client = make_client(make_live_settings(), capture(requests, responder))
    assert client.listar_sedes()[0].id == "1"
    assert client.listar_especialidades("1")[0].description == "Dermatología"
    assert client.listar_usuarios("1", "232")[0].name == "Dra. X"
    assert client.listar_modalidades("123", "2")[0].id == "1"
    appointment_type = client.listar_tipos_citas("123")[0]
    assert appointment_type.id == "2" and appointment_type.recommendation == "Recomendación"

    bodies = {body["accion"]: body for _req, body in requests}
    assert bodies["listarEspecialidades"]["idSede"] == 1
    assert bodies["listarUsuarios"]["idEspecialidad"] == "232"
    assert bodies["listarUsuarios"]["idSede"] == 1
    assert bodies["listarModalidades"]["idSede"] == "2"
    assert bodies["listarTiposCitas"]["idUsuario"] == "123"


def test_consultar_disponibilidad_maps_dates_and_slots():
    requests = []

    def responder(_request, _body):
        return httpx.Response(
            200,
            json=[
                {"disponibilidad": "Martes, 12 de enero - 02:00 PM", "fecha": "12-01-2027", "hora": "14:00:00", "duracion": "00:15:00"},
                {"disponibilidad": "Martes, 12 de enero - 02:15 PM", "fecha": "12-01-2027", "hora": "14:15:00", "duracion": "00:15:00"},
            ],
        )

    client = make_client(make_live_settings(), capture(requests, responder))
    slots = client.consultar_disponibilidad(
        professional_id="10000009995",
        location_id="1",
        start_date="2027-01-10",
        end_date="2027-01-20",
    )
    assert slots[0].date == "2027-01-12"
    assert slots[0].start_time == "14:00:00"
    assert slots[0].duration == "00:15:00"
    body = requests[0][1]
    assert body["accion"] == "consultarDisponibilidad"
    assert body["idEspecialista"] == "10000009995"
    assert "idUsuario" not in body
    assert body["fechaInicial"] == "10/01/2027"
    assert body["fechaFinal"] == "20/01/2027"
    assert body["idSede"] == "1"
    assert body["forma"] == "array"


def test_consultar_disponibilidad_rejects_non_parseable_response():
    def responder(_request, _body):
        return httpx.Response(200, json=[{"fecha": "no-es-fecha", "hora": "x"}])

    client = make_client(make_live_settings(), capture([], responder))
    with pytest.raises(HiMedInvalidResponse):
        client.consultar_disponibilidad(
            professional_id="1", location_id="1", start_date="2027-01-10", end_date="2027-01-20"
        )


def test_consultar_disponibilidad_parses_sandbox_day_format_and_single_day_range():
    requests = []

    def responder(_request, _body):
        return httpx.Response(
            200,
            json=[
                {
                    "idSede": 1,
                    "fecha": "2026-12-24",
                    "estado": "NA",
                    "success": True,
                    "tiempoIntervalos": "01:00:00",
                    "idUsuarioAgenda": "22222222",
                    "horas": ["11:00:00", "12:00:00"],
                    "especialista": "Prueba",
                },
                {
                    "idSede": 1,
                    "fecha": "2026-12-25",
                    "estado": "NA",
                    "success": True,
                    "tiempoIntervalos": "01:00:00",
                    "horas": ["07:00:00"],
                },
            ],
        )

    client = make_client(make_live_settings(), capture(requests, responder))
    slots = client.consultar_disponibilidad(
        professional_id="22222222",
        location_id="1",
        start_date="2026-12-24",
        end_date="2026-12-24",
    )
    body = requests[0][1]
    assert body["fechaInicial"] == "24/12/2026"
    # Evita el error de HiMed cuando fechaInicial == fechaFinal
    assert body["fechaFinal"] == "25/12/2026"
    assert [(s.date, s.start_time, s.duration) for s in slots] == [
        ("2026-12-24", "11:00:00", "01:00:00"),
        ("2026-12-24", "12:00:00", "01:00:00"),
    ]


def test_consultar_disponibilidad_no_schedule_returns_empty_list():
    def responder(_request, _body):
        return httpx.Response(
            200,
            json={"success": True, "horario": False, "mensaje": "sin disponibilidad de horario"},
        )

    client = make_client(make_live_settings(), capture([], responder))
    slots = client.consultar_disponibilidad(
        professional_id="22222222",
        location_id="1",
        start_date="2027-01-04",
        end_date="2027-01-04",
    )
    assert slots == []


def test_consultar_disponibilidad_parses_texto_format_with_duraccion_typo():
    requests = []

    def responder(_request, _body):
        return httpx.Response(
            200,
            json=[
                {
                    "disponibilidad": "Jueves, 24 de diciembre - 11:00 AM",
                    "fecha": "24-12-2026",
                    "hora": "11:00:00",
                    "duraccion": "01:00:00",
                }
            ],
        )

    settings = make_live_settings(himed_availability_forma="texto")
    client = make_client(settings, capture(requests, responder))
    slots = client.consultar_disponibilidad(
        professional_id="22222222",
        location_id="1",
        start_date="2026-12-24",
        end_date="2026-12-26",
    )
    assert len(slots) == 1
    assert slots[0].date == "2026-12-24"
    assert slots[0].start_time == "11:00:00"
    assert slots[0].duration == "01:00:00"
    assert requests[0][1]["forma"] == "texto"


def test_missing_field_error_with_http_401_is_not_auth_error():
    def responder(_request, _body):
        return httpx.Response(
            401,
            json={"success": False, "mensaje": "No se ha proporcionado el valor del campo 'idEspecialista'."},
        )

    client = make_client(make_live_settings(), capture([], responder))
    with pytest.raises(HiMedOperationFailed) as exc_info:
        client.consultar_disponibilidad(
            professional_id="1", location_id="1", start_date="2027-01-10", end_date="2027-01-20"
        )
    assert "idEspecialista" in exc_info.value.message


def test_server_traceback_is_not_exposed_in_errors():
    def responder(_request, _body):
        return httpx.Response(
            400,
            json={
                "success": False,
                "error": "{'Resultado': 'No se pudo realizar la accion.', 'Trace': 'Traceback (most recent call last): ... views.py'}",
            },
        )

    client = make_client(make_live_settings(), capture([], responder))
    with pytest.raises(HiMedInvalidResponse) as exc_info:
        client.listar_sedes()
    assert "Traceback" not in exc_info.value.message
    assert "views.py" not in exc_info.value.message


def test_crear_cita_payload_mapping_and_success():
    requests = []

    def responder(_request, _body):
        return httpx.Response(200, json={"mensaje": "La cita se ha creado con éxito.", "success": True, "idCita": 72})

    client = make_client(make_live_settings(), capture(requests, responder))
    result = client.crear_cita(
        CreateAppointmentPayload(
            patient_id="11111111",
            location_id="2",
            professional_id="123457890",
            modality_id="1",
            appointment_type_id="3",
            date="2027-01-10",
            start_time="10:30:00",
        )
    )
    assert result.success is True and result.appointment_id == "72"
    body = requests[0][1]
    assert body["accion"] == "CrearCita"
    assert body["fechaCita"] == "10-01-2027"
    assert body["horaInicioCita"] == "10:30:00"
    assert body["idSede"] == 2
    assert body["idUsuario"] == "123457890"
    assert body["idPaciente"] == "11111111"
    assert body["modalidadAtencion"] == 1
    assert body["idTipoCita"] == 3
    assert body["parentescoPideCita"] == 15
    assert body["tipo"] == "paciente"
    assert body["strModulo"] == "himed"


def test_crear_cita_business_error_and_http_200_success_false():
    def responder(_request, _body):
        return httpx.Response(200, json={"success": False, "mensaje": "La cita no se pudo guardar.", "error": "ocupado"})

    client = make_client(make_live_settings(), capture([], responder))
    with pytest.raises(HiMedOperationFailed):
        client.crear_cita(
            CreateAppointmentPayload(
                patient_id="11111111", location_id="1", professional_id="1", modality_id="1",
                appointment_type_id=None, date="2027-01-10", start_time="10:30:00",
            )
        )


def test_crear_cita_success_without_id_is_ambiguous_invalid():
    def responder(_request, _body):
        return httpx.Response(200, json={"success": True})

    client = make_client(make_live_settings(), capture([], responder))
    with pytest.raises(HiMedInvalidResponse) as exc_info:
        client.crear_cita(
            CreateAppointmentPayload(
                patient_id="11111111", location_id="1", professional_id="1", modality_id="1",
                appointment_type_id=None, date="2027-01-10", start_time="10:30:00",
            )
        )
    assert exc_info.value.ambiguous is True


def test_write_timeout_is_not_retried():
    attempts = {"count": 0}

    def responder(_request):
        attempts["count"] += 1
        raise httpx.ReadTimeout("timeout", request=_request)

    settings = make_live_settings(himed_read_retries=2)
    client = make_client(settings, responder)
    with pytest.raises(HiMedTimeout):
        client.crear_cita(
            CreateAppointmentPayload(
                patient_id="11111111", location_id="1", professional_id="1", modality_id="1",
                appointment_type_id=None, date="2027-01-10", start_time="10:30:00",
            )
        )
    assert attempts["count"] == 1


def test_read_retries_limited_on_5xx():
    attempts = {"count": 0}

    def responder(request):
        attempts["count"] += 1
        if attempts["count"] < 3:
            return httpx.Response(503, json={"mensaje": "temporal"})
        return httpx.Response(200, json=[{"idSede": 1, "sede": "Sede A"}])

    settings = make_live_settings(himed_read_retries=2)
    client = make_client(settings, responder)
    assert client.listar_sedes()[0].id == "1"
    assert attempts["count"] == 3


def test_read_5xx_exhausted_raises_unavailable():
    def responder(_request):
        return httpx.Response(503, json={"mensaje": "temporal"})

    client = make_client(make_live_settings(himed_read_retries=1), responder)
    with pytest.raises(HiMedUnavailable):
        client.listar_sedes()


def test_http_200_with_invalid_json_is_invalid_response():
    def responder(_request, _body):
        return httpx.Response(200, content=b"<html>error</html>")

    client = make_client(make_live_settings(), capture([], responder))
    with pytest.raises(HiMedInvalidResponse):
        client.listar_sedes()


def test_citas_paciente_array_mapping():
    def responder(_request, _body):
        return httpx.Response(
            200,
            json=[
                {
                    "idCita": 87,
                    "fechaCita": "2023-12-13",
                    "horaCita": "12:15 PM",
                    "modalidad": "Presencial",
                    "estadoCita": 1,
                    "idPaciente": "11111111",
                    "paciente": "Paciente de pruebas",
                    "elemento1": "Consultorio 1",
                    "elemento2": "Dermatología",
                    "elemento3": "Dra. X",
                    "sede": "Sede A",
                    "recomendacion": None,
                }
            ],
        )

    client = make_client(make_live_settings(), capture([], responder))
    appointments = client.citas_paciente("11111111")
    assert len(appointments) == 1
    appt = appointments[0]
    assert appt.id == "87"
    assert appt.date == "2023-12-13"
    assert appt.time == "12:15:00"
    assert appt.status == "scheduled"
    assert appt.professional == "Dra. X"
    assert appt.specialty == "Dermatología"
    assert appt.office == "Consultorio 1"


def test_citas_paciente_typed_levels_used_by_sandbox():
    def responder(_request, _body):
        return httpx.Response(
            200,
            json=[
                {
                    "idCita": 1093,
                    "fechaCita": "2026-12-29",
                    "horaCita": "07:00 AM",
                    "modalidad": "Presencial",
                    "estadoCita": 1,
                    "idPaciente": "123456789",
                    "paciente": "Paciente de pruebas",
                    "tipo_elemento_nive1": "usuario",
                    "tipo_elemento_nive2": "0",
                    "tipo_elemento_nive3": "0",
                    "tipo_elemento_nive4": "0",
                    "nivel1": "22222222",
                    "nivel2": "0",
                    "nivel3": "0",
                    "nivel4": "0",
                    "elemento1": "Usuario Pruebas API",
                    "elemento2": "",
                    "elemento3": "",
                    "elemento4": "",
                    "sede": "Poblado",
                    "direccion": "Calle 10 # 24a 10",
                    "telefono": "3000000000",
                    "celular": "3000000000",
                    "recomendacion": "",
                }
            ],
        )

    client = make_client(make_live_settings(), capture([], responder))
    appt = client.citas_paciente("123456789")[0]
    assert appt.id == "1093"
    assert appt.date == "2026-12-29"
    assert appt.time == "07:00:00"
    assert appt.status == "scheduled"
    assert appt.professional == "Usuario Pruebas API"
    assert appt.professional_id == "22222222"
    assert appt.specialty is None
    assert appt.office is None
    assert appt.location == "Poblado"


def test_cancelar_cita_success_and_business_false():
    def ok_responder(_request, _body):
        return httpx.Response(200, json={"success": True, "mensaje": "La cita ha sido cancelada correctamente."})

    client = make_client(make_live_settings(), capture([], ok_responder))
    assert client.cancelar_cita("25", "11111111").success is True

    def fail_responder(_request, _body):
        return httpx.Response(200, json={"success": False, "mensaje": "No se encontró una cita relacionada"})

    client = make_client(make_live_settings(), capture([], fail_responder))
    with pytest.raises(HiMedOperationFailed):
        client.cancelar_cita("25", "11111111")
