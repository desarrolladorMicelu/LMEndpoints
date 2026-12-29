"""Configuración central de la aplicación, validada al iniciar."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEV_API_KEY = "dev-local-api-key-change-me"
DEV_REFERENCE_SECRET = "dev-local-reference-secret-change-me"

INSECURE_VALUES = {
    "",
    DEV_API_KEY,
    DEV_REFERENCE_SECRET,
    "change-me",
    "changeme",
    "secret",
    "test",
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    node_env: Literal["development", "test", "production"] = "development"
    port: int = Field(default=3000, ge=1, le=65535)

    database_url: str = "sqlite:///./data/lm_dermatologica.db"

    # --- HiMed ---
    himed_env: Literal["sandbox", "production"] = "sandbox"
    himed_mode: Literal["live", "mock"] = "mock"
    himed_sandbox_url: str = (
        "https://demo-notificaciones.medsas.co/notificaciones/envioConsumoAutoagendamiento"
    )
    himed_production_url: str = ""
    himed_availability_forma: Literal["array", "texto"] = "array"
    himed_availability_professional_field: Literal["idUsuario", "idEspecialista"] = "idEspecialista"
    himed_availability_include_patient: bool = False
    himed_timeout_seconds: float = Field(default=10.0, gt=0, le=120)
    himed_connect_timeout_seconds: float = Field(default=5.0, gt=0, le=60)
    himed_read_retries: int = Field(default=2, ge=0, le=5)
    himed_recheck_availability_on_create: bool = True

    himed_autoagendamiento_sandbox_codigo_servicio: str = ""
    himed_autoagendamiento_sandbox_token: str = ""
    himed_autoagendamiento_production_codigo_servicio: str = ""
    himed_autoagendamiento_production_token: str = ""

    himed_consulta_citas_sandbox_key: str = ""
    himed_consulta_citas_production_key: str = ""
    himed_demograficos_out_sandbox_key: str = ""
    himed_demograficos_out_production_key: str = ""
    himed_demograficos_in_sandbox_key: str = ""
    himed_demograficos_in_production_key: str = ""

    # --- Perfil fijo de agendamiento (opcional) ---
    # Si se configura, los 5 IDs son obligatorios y el backend solo agenda
    # con ese perfil. Los nombres son opcionales (solo para resúmenes).
    booking_location_id: str = ""
    booking_specialty_id: str = ""
    booking_professional_id: str = ""
    booking_modality_id: str = ""
    booking_appointment_type_id: str = ""
    booking_location_name: str = ""
    booking_specialty_name: str = ""
    booking_professional_name: str = ""
    booking_modality_name: str = ""
    booking_appointment_type_name: str = ""
    booking_default_days: int = Field(default=14, ge=1, le=60)

    # --- GoHighLevel ---
    ghl_base_url: str = "https://services.leadconnectorhq.com"
    ghl_api_version: str = ""
    ghl_private_integration_token: str = ""
    ghl_location_id: str = ""
    ghl_field_himed_patient_id: str = ""
    ghl_field_himed_entity_id: str = ""
    ghl_field_himed_appointment_id: str = ""
    ghl_field_himed_appointment_date: str = ""
    ghl_field_himed_appointment_status: str = ""

    # --- Seguridad ---
    integration_api_key: str = DEV_API_KEY
    reference_hash_secret: str = DEV_REFERENCE_SECRET
    patient_verification_mode: Literal["full_name", "human_handoff"] = "full_name"
    verification_session_ttl_seconds: int = Field(default=600, ge=60, le=3600)
    verification_max_attempts: int = Field(default=3, ge=1, le=10)
    patient_token_ttl_seconds: int = Field(default=1800, ge=60, le=86400)
    confirmation_ttl_seconds: int = Field(default=600, ge=60, le=3600)
    ghl_sync_max_attempts: int = Field(default=5, ge=1, le=20)
    slot_lock_ttl_seconds: int = Field(default=900, ge=60, le=86400)
    rate_limit_max_requests: int = Field(default=120, ge=1)
    rate_limit_window_seconds: int = Field(default=60, ge=1)
    allow_production_writes: bool = False

    enable_docs: bool | None = None

    # --- MCP ---
    mcp_enabled: bool = True
    mcp_allowed_hosts: str = ""

    timezone: str = "America/Bogota"
    log_level: str = "info"

    @field_validator("log_level")
    @classmethod
    def _normalize_log_level(cls, value: str) -> str:
        value = value.strip().upper()
        if value not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError("LOG_LEVEL inválido")
        return value

    @field_validator(
        "himed_sandbox_url",
        "himed_production_url",
        "ghl_base_url",
    )
    @classmethod
    def _strip_url(cls, value: str) -> str:
        return value.strip()

    @model_validator(mode="after")
    def _validate_booking_profile(self) -> Settings:
        ids = [
            self.booking_location_id.strip(),
            self.booking_specialty_id.strip(),
            self.booking_professional_id.strip(),
            self.booking_modality_id.strip(),
            self.booking_appointment_type_id.strip(),
        ]
        if any(ids) and not all(ids):
            raise ValueError(
                "Configuración parcial de BOOKING_*: define los 5 IDs "
                "(BOOKING_LOCATION_ID, BOOKING_SPECIALTY_ID, BOOKING_PROFESSIONAL_ID, "
                "BOOKING_MODALITY_ID, BOOKING_APPOINTMENT_TYPE_ID) o deja todos vacíos."
            )
        return self

    @model_validator(mode="after")
    def _validate_environment(self) -> Settings:
        if self.node_env == "production":
            if self.integration_api_key.lower() in INSECURE_VALUES or len(
                self.integration_api_key
            ) < 24:
                raise ValueError(
                    "INTEGRATION_API_KEY debe ser un secreto de al menos 24 caracteres en producción"
                )
            if self.reference_hash_secret.lower() in INSECURE_VALUES or len(
                self.reference_hash_secret
            ) < 24:
                raise ValueError(
                    "REFERENCE_HASH_SECRET debe ser un secreto de al menos 24 caracteres en producción"
                )
            if self.himed_mode == "mock":
                raise ValueError("HIMED_MODE=mock no está permitido con NODE_ENV=production")
            if self.mcp_enabled and not self.mcp_allowed_host_list:
                raise ValueError(
                    "MCP_ALLOWED_HOSTS es obligatorio en producción cuando MCP_ENABLED=true"
                )

        if self.himed_mode == "live":
            if self.himed_env == "sandbox":
                if not self.himed_sandbox_url:
                    raise ValueError("HIMED_SANDBOX_URL es obligatorio en HIMED_ENV=sandbox")
                if not (
                    self.himed_autoagendamiento_sandbox_codigo_servicio
                    and self.himed_autoagendamiento_sandbox_token
                ):
                    raise ValueError(
                        "Faltan credenciales de sandbox de Autoagendamiento "
                        "(HIMED_AUTOAGENDAMIENTO_SANDBOX_CODIGO_SERVICIO / TOKEN). "
                        "No se utiliza producción como respaldo."
                    )
            else:
                if not self.himed_production_url:
                    raise ValueError(
                        "HIMED_PRODUCTION_URL es obligatorio en HIMED_ENV=production. "
                        "Confirmar la URL real con HiMed."
                    )
                if not (
                    self.himed_autoagendamiento_production_codigo_servicio
                    and self.himed_autoagendamiento_production_token
                ):
                    raise ValueError(
                        "Faltan credenciales de producción de Autoagendamiento "
                        "(HIMED_AUTOAGENDAMIENTO_PRODUCTION_CODIGO_SERVICIO / TOKEN)."
                    )

        return self

    # --- Propiedades derivadas ---

    @property
    def booking_profile_enabled(self) -> bool:
        return bool(
            self.booking_location_id.strip()
            and self.booking_specialty_id.strip()
            and self.booking_professional_id.strip()
            and self.booking_modality_id.strip()
            and self.booking_appointment_type_id.strip()
        )

    @property
    def booking_profile(self) -> dict[str, str]:
        return {
            "locationId": self.booking_location_id.strip(),
            "specialtyId": self.booking_specialty_id.strip(),
            "professionalId": self.booking_professional_id.strip(),
            "modalityId": self.booking_modality_id.strip(),
            "appointmentTypeId": self.booking_appointment_type_id.strip(),
            "locationName": self.booking_location_name.strip(),
            "specialtyName": self.booking_specialty_name.strip(),
            "professionalName": self.booking_professional_name.strip(),
            "modalityName": self.booking_modality_name.strip(),
            "appointmentTypeName": self.booking_appointment_type_name.strip(),
        }

    @property
    def docs_enabled(self) -> bool:
        if self.enable_docs is not None:
            return self.enable_docs
        return self.node_env != "production"

    @property
    def himed_base_url(self) -> str:
        if self.himed_env == "sandbox":
            return self.himed_sandbox_url
        return self.himed_production_url

    @property
    def himed_codigo_servicio(self) -> str:
        if self.himed_env == "sandbox":
            return self.himed_autoagendamiento_sandbox_codigo_servicio
        return self.himed_autoagendamiento_production_codigo_servicio

    @property
    def himed_token(self) -> str:
        if self.himed_env == "sandbox":
            return self.himed_autoagendamiento_sandbox_token
        return self.himed_autoagendamiento_production_token

    @property
    def himed_environment(self) -> str:
        return self.himed_env

    @property
    def ghl_field_map(self) -> dict[str, str]:
        mapping = {
            "patientId": self.ghl_field_himed_patient_id,
            "entityId": self.ghl_field_himed_entity_id,
            "appointmentId": self.ghl_field_himed_appointment_id,
            "appointmentDate": self.ghl_field_himed_appointment_date,
            "appointmentStatus": self.ghl_field_himed_appointment_status,
        }
        return {key: value.strip() for key, value in mapping.items() if value.strip()}

    @property
    def ghl_sync_enabled(self) -> bool:
        return bool(
            self.ghl_private_integration_token.strip()
            and self.ghl_api_version.strip()
            and self.ghl_field_map
        )

    @property
    def mcp_allowed_host_list(self) -> list[str]:
        return [host.strip() for host in self.mcp_allowed_hosts.split(",") if host.strip()]

    def ensure_production_writes_allowed(self) -> None:
        if self.himed_env == "production" and not self.allow_production_writes:
            raise RuntimeError(
                "Operaciones de escritura bloqueadas en producción. "
                "Establecer ALLOW_PRODUCTION_WRITES=true solo tras autorización expresa."
            )


@lru_cache
def get_settings() -> Settings:
    return Settings()
