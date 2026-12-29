"""Esquemas Pydantic de entrada (contratos propios del backend, camelCase)."""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field


def _to_str(value: Any) -> Any:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return value.strip()
    return value


PatientId = Annotated[
    str,
    BeforeValidator(_to_str),
    Field(min_length=4, max_length=20, pattern=r"^[A-Za-z0-9]{4,20}$"),
]

ResourceId = Annotated[
    str,
    BeforeValidator(_to_str),
    Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.:\-]+$"),
]

AppointmentId = Annotated[
    str,
    BeforeValidator(_to_str),
    Field(min_length=1, max_length=20, pattern=r"^\d{1,20}$"),
]

GhlContactId = Annotated[
    str,
    BeforeValidator(_to_str),
    Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_\-]+$"),
]

SessionId = Annotated[
    str,
    BeforeValidator(_to_str),
    Field(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9\-]+$"),
]

OpaqueToken = Annotated[
    str,
    BeforeValidator(_to_str),
    Field(min_length=10, max_length=256, pattern=r"^[A-Za-z0-9_\-]+$"),
]

IdempotencyKeyField = Annotated[
    str,
    BeforeValidator(_to_str),
    Field(min_length=4, max_length=100, pattern=r"^[A-Za-z0-9_.:\-]+$"),
]

DateStr = Annotated[str, BeforeValidator(_to_str), Field(pattern=r"^\d{4}-\d{2}-\d{2}$")]
TimeStr = Annotated[
    str,
    BeforeValidator(_to_str),
    Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d$"),
]
FullName = Annotated[
    str,
    BeforeValidator(_to_str),
    Field(min_length=2, max_length=120),
]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ValidatePatientRequest(StrictModel):
    patientId: PatientId
    ghlContactId: GhlContactId | None = None


class VerifyPatientRequest(StrictModel):
    verificationSessionId: SessionId
    fullName: FullName
    ghlContactId: GhlContactId | None = None


class AvailabilityRequest(StrictModel):
    professionalId: ResourceId | None = None
    locationId: ResourceId | None = None
    startDate: DateStr | None = None
    endDate: DateStr | None = None


class CreateConfirmationRequest(StrictModel):
    patientId: PatientId
    patientVerificationToken: OpaqueToken
    locationId: ResourceId | None = None
    professionalId: ResourceId | None = None
    modalityId: ResourceId | None = None
    appointmentTypeId: ResourceId | None = None
    date: DateStr
    startTime: TimeStr
    ghlContactId: GhlContactId | None = None


class CancelConfirmationRequest(StrictModel):
    patientId: PatientId
    patientVerificationToken: OpaqueToken
    appointmentId: AppointmentId
    ghlContactId: GhlContactId | None = None


class RescheduleConfirmationRequest(StrictModel):
    patientId: PatientId
    patientVerificationToken: OpaqueToken
    appointmentId: AppointmentId
    locationId: ResourceId | None = None
    professionalId: ResourceId | None = None
    modalityId: ResourceId | None = None
    appointmentTypeId: ResourceId | None = None
    date: DateStr
    startTime: TimeStr
    ghlContactId: GhlContactId | None = None


class ListAppointmentsRequest(StrictModel):
    patientId: PatientId
    patientVerificationToken: OpaqueToken
    ghlContactId: GhlContactId | None = None


class CreateAppointmentRequest(CreateConfirmationRequest):
    confirmationToken: OpaqueToken
    idempotencyKey: IdempotencyKeyField | None = None


class CancelAppointmentRequest(CancelConfirmationRequest):
    confirmationToken: OpaqueToken
    idempotencyKey: IdempotencyKeyField | None = None


class RescheduleAppointmentRequest(RescheduleConfirmationRequest):
    confirmationToken: OpaqueToken
    idempotencyKey: IdempotencyKeyField | None = None


class ReconcileRescheduleRequest(StrictModel):
    patientId: PatientId


class RetryGhlSyncRequest(StrictModel):
    pendingSyncId: SessionId | None = None


class ErrorDetail(BaseModel):
    code: str
    message: str


class ErrorEnvelope(BaseModel):
    success: bool = False
    error: ErrorDetail
    requestId: str


class SuccessEnvelope(BaseModel):
    success: bool = True
    data: dict[str, Any]
    message: str
    requestId: str


class HealthResponse(BaseModel):
    status: str


class ReadinessResponse(BaseModel):
    status: str
    checks: dict[str, str] = Field(default_factory=dict)


# Compatibilidad con Python <3.12 si se ejecuta en 3.12+; se mantiene por claridad.
__all__ = [
    "ValidatePatientRequest",
    "VerifyPatientRequest",
    "AvailabilityRequest",
    "CreateConfirmationRequest",
    "CancelConfirmationRequest",
    "RescheduleConfirmationRequest",
    "ListAppointmentsRequest",
    "CreateAppointmentRequest",
    "CancelAppointmentRequest",
    "RescheduleAppointmentRequest",
    "ReconcileRescheduleRequest",
    "RetryGhlSyncRequest",
    "ErrorEnvelope",
    "SuccessEnvelope",
    "HealthResponse",
    "ReadinessResponse",
]
