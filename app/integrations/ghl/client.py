"""Cliente independiente para la API oficial de GoHighLevel."""

from __future__ import annotations

from typing import Any, Protocol

import httpx

from app.core.config import Settings
from app.core.logging import get_logger

logger = get_logger("ghl.client")


class GhlError(Exception):
    code = "GHL_SYNC_FAILED"

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


class GhlAuthError(GhlError):
    code = "GHL_AUTH_ERROR"


class GhlClientProtocol(Protocol):
    def update_contact_custom_fields(
        self, contact_id: str, custom_fields: list[dict[str, str]]
    ) -> None: ...


class GhlHttpClient:
    """Actualiza campos personalizados de contactos vía PUT /contacts/{contactId}.

    Autenticación: Private Integration Token (Bearer) + header Version.
    La versión exacta de API y el body deben confirmarse en la documentación oficial.
    """

    def __init__(self, settings: Settings, *, http_client: httpx.Client | None = None) -> None:
        self.settings = settings
        self.base_url = settings.ghl_base_url.rstrip("/")
        self.token = settings.ghl_private_integration_token.strip()
        self.api_version = settings.ghl_api_version.strip()
        if not self.base_url:
            raise GhlError("GHL_BASE_URL no configurada.")
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(
            timeout=httpx.Timeout(10.0, connect=5.0),
            follow_redirects=False,
        )

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def update_contact_custom_fields(
        self, contact_id: str, custom_fields: list[dict[str, str]]
    ) -> None:
        if not self.token or not self.api_version:
            raise GhlError(
                "Cliente GHL sin token o versión de API configurados."
            )
        if not custom_fields:
            return
        url = f"{self.base_url}/contacts/{contact_id}"
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Version": self.api_version,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        body: dict[str, Any] = {"customFields": custom_fields}
        try:
            response = self._client.put(url, headers=headers, json=body)
        except httpx.TimeoutException as exc:
            raise GhlError("Tiempo de espera agotado actualizando el contacto en GHL.") from exc
        except httpx.HTTPError as exc:
            raise GhlError("No fue posible conectar con GoHighLevel.") from exc

        if response.status_code in (401, 403):
            raise GhlAuthError(
                "GoHighLevel rechazó la autenticación de la Private Integration Token.",
                status=response.status_code,
            )
        if response.status_code >= 400:
            raise GhlError(
                f"GoHighLevel rechazó la actualización del contacto (HTTP {response.status_code}).",
                status=response.status_code,
            )
        logger.info(
            "ghl_contact_updated",
            contactId=contact_id,
            fieldCount=len(custom_fields),
            status=response.status_code,
        )
