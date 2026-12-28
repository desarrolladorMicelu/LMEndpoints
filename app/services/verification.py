"""Verificación de identidad del paciente.

HiMed solo devuelve el nombre completo y el idEntidad en `existePaciente`.
No existe un mecanismo OTP documentado. Por eso se implementa un reto de
verificación de nombre completo (configurable) o transferencia a humano.
Conocer el número de documento NO autoriza por sí solo el acceso a citas.
"""

from __future__ import annotations

import hmac
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.dates import iso_utc, utcnow
from app.core.errors import (
    patient_not_found,
    verification_required,
)
from app.core.logging import get_logger
from app.core.security import (
    constant_time_equals,
    generate_token,
    hash_token,
    name_hmac,
    normalize_name,
    patient_reference,
)
from app.db.models import VerificationSession
from app.integrations.himed.types import HiMedClientProtocol
from app.services.errors import map_himed_exception

logger = get_logger("services.verification")


class VerificationService:
    def __init__(self, settings: Settings, himed: HiMedClientProtocol) -> None:
        self.settings = settings
        self.himed = himed

    def validate_patient(
        self,
        session: Session,
        *,
        patient_id: str,
        ghl_contact_id: str | None,
        request_id: str,
    ) -> dict:
        try:
            existence = self.himed.existe_paciente(patient_id)
        except Exception as exc:  # noqa: BLE001
            raise map_himed_exception(exc) from exc

        if not existence.exists:
            raise patient_not_found()

        if self.settings.patient_verification_mode == "human_handoff":
            raise verification_required(
                "El paciente existe, pero la verificación automática está deshabilitada. "
                "Transferir a atención humana.",
                handoff_required=True,
                data={
                    "exists": True,
                    "verificationMode": "human_handoff",
                    "handoffRequired": True,
                },
            )

        if not existence.full_name:
            raise verification_required(
                "HiMed no devolvió el nombre del paciente para verificar identidad. "
                "Transferir a atención humana.",
                handoff_required=True,
                data={
                    "exists": True,
                    "verificationMode": "full_name",
                    "handoffRequired": True,
                    "reason": "HIMED_NAME_UNAVAILABLE",
                },
            )

        now = utcnow()
        expires_at = now + timedelta(seconds=self.settings.verification_session_ttl_seconds)
        normalized = normalize_name(existence.full_name)
        record = VerificationSession(
            patient_reference=patient_reference(patient_id, self.settings.reference_hash_secret),
            patient_name_hmac=name_hmac(normalized, self.settings.reference_hash_secret),
            patient_entity_id=existence.entity_id,
            ghl_contact_id=ghl_contact_id,
            status="pending",
            attempts=0,
            expires_at=expires_at,
        )
        session.add(record)
        session.commit()

        logger.info(
            "patient_validation_started",
            requestId=request_id,
            verificationSessionId=record.id,
            environment=self.settings.himed_env,
        )

        return {
            "exists": True,
            "verificationRequired": True,
            "verificationMode": "full_name",
            "verificationSessionId": record.id,
            "challenge": "full_name",
            "expiresAt": iso_utc(expires_at),
            "handoffRequired": False,
            "instructions": (
                "Solicita al paciente su nombre completo tal como está registrado en la clínica. "
                "No reveles el nombre registrado ni consultes citas hasta completar la verificación."
            ),
        }

    def verify_patient(
        self,
        session: Session,
        *,
        verification_session_id: str,
        full_name: str,
        ghl_contact_id: str | None,
        request_id: str,
    ) -> dict:
        record = session.get(VerificationSession, verification_session_id)
        if record is None:
            raise verification_required("Sesión de verificación inválida o inexistente.")

        now = utcnow()

        if record.status == "verified":
            raise verification_required(
                "La sesión de verificación ya fue utilizada. Inicia una nueva validación.",
                data={"handoffRequired": False, "verificationSessionId": record.id},
            )

        if record.status == "expired" or (record.status == "pending" and now > record.expires_at):
            if record.status == "pending":
                record.status = "expired"
                session.commit()
            raise verification_required(
                "La sesión de verificación expiró. Inicia una nueva validación.",
                data={"handoffRequired": False, "expired": True},
            )

        if record.status == "failed":
            raise verification_required(
                "No fue posible verificar la identidad del paciente. Transferir a atención humana.",
                handoff_required=True,
                data={"handoffRequired": True, "status": record.status},
            )

        if record.status != "pending":
            raise verification_required("Sesión de verificación inválida.")

        if (
            record.ghl_contact_id
            and ghl_contact_id
            and record.ghl_contact_id != ghl_contact_id
        ):
            raise verification_required("La sesión de verificación no corresponde a este contacto.")

        candidate = name_hmac(
            normalize_name(full_name), self.settings.reference_hash_secret
        )
        if not hmac.compare_digest(candidate, record.patient_name_hmac):
            record.attempts += 1
            remaining = max(self.settings.verification_max_attempts - record.attempts, 0)
            exhausted = remaining <= 0
            if exhausted:
                record.status = "failed"
            session.commit()
            raise verification_required(
                "Los datos proporcionados no coinciden con el registro del paciente."
                if not exhausted
                else "No fue posible verificar la identidad del paciente. Transferir a atención humana.",
                handoff_required=exhausted,
                data={
                    "handoffRequired": exhausted,
                    "remainingAttempts": remaining,
                    "verificationSessionId": record.id,
                },
            )

        token = generate_token()
        token_expires = now + timedelta(seconds=self.settings.patient_token_ttl_seconds)
        record.status = "verified"
        record.verified_at = now
        record.token_hash = hash_token(token)
        record.token_expires_at = token_expires
        record.updated_at = now
        session.commit()

        logger.info(
            "patient_verified",
            requestId=request_id,
            verificationSessionId=record.id,
        )

        return {
            "verified": True,
            "patientVerificationToken": token,
            "tokenType": "patient_verification",
            "expiresAt": iso_utc(token_expires),
            "instructions": (
                "Usa patientVerificationToken en las siguientes acciones del paciente. "
                "No lo muestres en la conversación ni lo guardes en campos visibles."
            ),
        }

    def authenticate_patient_token(
        self,
        session: Session,
        *,
        patient_id: str,
        token: str,
        ghl_contact_id: str | None = None,
    ) -> VerificationSession:
        if not token:
            raise verification_required("Falta el token de verificación del paciente.")

        record = session.scalar(
            select(VerificationSession).where(VerificationSession.token_hash == hash_token(token))
        )
        if record is None or record.status != "verified" or record.token_expires_at is None:
            raise verification_required("Token de verificación inválido.")

        now = utcnow()
        if now > record.token_expires_at:
            raise verification_required("El token de verificación expiró. Inicia una nueva validación.")

        expected_ref = patient_reference(patient_id, self.settings.reference_hash_secret)
        if not constant_time_equals(expected_ref, record.patient_reference):
            raise verification_required("El token de verificación no corresponde al paciente.")

        if (
            record.ghl_contact_id
            and ghl_contact_id
            and record.ghl_contact_id != ghl_contact_id
        ):
            raise verification_required("El token de verificación no corresponde a este contacto.")

        return record
