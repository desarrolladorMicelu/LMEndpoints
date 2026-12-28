from app.core.security import (
    constant_time_equals,
    generate_token,
    hash_payload,
    hash_token,
    name_hmac,
    normalize_name,
    patient_reference,
)

SECRET = "unit-test-secret"


def test_normalize_name_removes_accents_case_and_punctuation():
    assert normalize_name("  José   María  Pérez-Gómez ") == "jose maria perez gomez"
    assert normalize_name("PACIENTE DE PRUEBAS UNO") == "paciente de pruebas uno"
    assert normalize_name("") == ""


def test_patient_reference_is_irreversible_and_deterministic():
    ref = patient_reference("1000000001", SECRET)
    assert ref == patient_reference(" 1000000001 ", SECRET)
    assert "1000000001" not in ref
    assert ref != patient_reference("1000000002", SECRET)
    assert ref != patient_reference("1000000001", "otro-secreto")


def test_tokens_are_random_and_stored_hashed():
    t1, t2 = generate_token(), generate_token()
    assert t1 != t2
    assert hash_token(t1) != t1
    assert hash_token(t1) == hash_token(t1)


def test_name_hmac_and_payload_hash_are_stable():
    assert name_hmac("paciente de pruebas uno", SECRET) == name_hmac(
        normalize_name("PACIENTE DE PRUEBAS UNO"), SECRET
    )
    assert hash_payload('{"a":1}') != hash_payload('{"a":2}')


def test_constant_time_equals():
    assert constant_time_equals("abc", "abc")
    assert not constant_time_equals("abc", "abd")
    assert not constant_time_equals("", "")
    assert not constant_time_equals("", "abc")
