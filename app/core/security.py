"""Seguridad: referencias de paciente, tokens opacos y normalización de nombres."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import unicodedata


def normalize_name(value: str) -> str:
    """Normaliza un nombre completo: minúsculas, sin acentos, solo alfanumérico."""
    decomposed = unicodedata.normalize("NFKD", value or "")
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    tokens = re.findall(r"[a-z0-9]+", stripped.lower())
    return " ".join(tokens)


def patient_reference(patient_id: str, secret: str) -> str:
    """Referencia irreversible del paciente para almacenamiento mínimo (HMAC-SHA256)."""
    normalized = re.sub(r"\s+", "", (patient_id or "")).upper()
    return hmac.new(
        secret.encode("utf-8"), f"patient:{normalized}".encode(), hashlib.sha256
    ).hexdigest()


def name_hmac(normalized_name: str, secret: str) -> str:
    return hmac.new(
        secret.encode("utf-8"), f"name:{normalized_name}".encode(), hashlib.sha256
    ).hexdigest()


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def generate_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def constant_time_equals(left: str, right: str) -> bool:
    if not left or not right:
        return False
    return hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))


def hash_payload(canonical_json: str) -> str:
    return hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()
