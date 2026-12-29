"""Aplicación FastAPI + montaje del servidor MCP over HTTP en /mcp."""

from __future__ import annotations

import hashlib
import time
import uuid
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.engine import Engine
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Receive, Scope, Send

from app.api.routes import health_router, router
from app.api.security import RateLimiter, api_key_is_valid
from app.container import Container, build_container
from app.core.config import Settings, get_settings
from app.core.errors import AppError, error_payload
from app.core.logging import configure_logging, get_logger
from app.integrations.himed.types import HiMedClientProtocol

logger = get_logger("app")


def _rid(request: Request) -> str:
    return str(getattr(request.state, "request_id", None) or uuid.uuid4())


def _json_error(
    *,
    code: str,
    message: str,
    request_id: str,
    status: int,
    details: dict[str, Any] | None = None,
    data: dict[str, Any] | None = None,
    handoff_required: bool = False,
) -> JSONResponse:
    payload = error_payload(
        code, message, details=details, data=data, handoff_required=handoff_required
    )
    payload["requestId"] = request_id
    return JSONResponse(
        status_code=status, content=payload, headers={"X-Request-Id": request_id}
    )


def _register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        rid = _rid(request)
        logger.warning(
            "request_failed",
            requestId=rid,
            path=request.url.path,
            code=exc.code,
            status=exc.http_status,
        )
        return _json_error(
            code=exc.code,
            message=exc.message,
            request_id=rid,
            status=exc.http_status,
            details=exc.details,
            data=exc.data,
            handoff_required=exc.handoff_required,
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        rid = _rid(request)
        fields: list[dict[str, str]] = []
        for error in exc.errors():
            loc = ".".join(str(part) for part in error.get("loc", []) if part != "body")
            fields.append(
                {
                    "field": loc or "body",
                    "message": str(error.get("msg", "Valor inválido")),
                }
            )
        logger.info("request_validation_failed", requestId=rid, path=request.url.path)
        return _json_error(
            code="INVALID_REQUEST",
            message="La solicitud contiene parámetros inválidos o faltantes.",
            request_id=rid,
            status=422,
            details={"fields": fields},
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(
        request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        rid = _rid(request)
        if exc.status_code == 404:
            code, message = "NOT_FOUND", "Ruta no encontrada."
        elif exc.status_code == 405:
            code, message = "METHOD_NOT_ALLOWED", "Método HTTP no permitido."
        elif exc.status_code in (401, 403):
            code, message = "UNAUTHORIZED", "No autorizado."
        elif exc.status_code == 429:
            code, message = "RATE_LIMITED", "Demasiadas solicitudes."
        else:
            code, message = "INVALID_REQUEST", "Solicitud inválida."
        return _json_error(
            code=code, message=message, request_id=rid, status=exc.status_code
        )

    @app.exception_handler(Exception)
    async def handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
        rid = _rid(request)
        logger.exception("request_internal_error", requestId=rid, path=request.url.path)
        return _json_error(
            code="INTERNAL_ERROR",
            message="Error interno procesando la solicitud.",
            request_id=rid,
            status=500,
        )


def _register_middleware(app: FastAPI, settings: Settings, rate_limiter: RateLimiter) -> None:
    @app.middleware("http")
    async def request_context(request: Request, call_next):
        rid = request.headers.get("X-Request-Id")
        rid = rid.strip()[:64] if rid and len(rid) <= 64 else str(uuid.uuid4())
        request.state.request_id = rid
        started = time.perf_counter()

        if request.url.path.startswith("/api/"):
            api_key = request.headers.get("X-API-Key") or ""
            client_host = request.client.host if request.client else "unknown"
            rate_key = (
                hashlib.sha256(api_key.encode()).hexdigest() if api_key else client_host
            )
            if not rate_limiter.allow(rate_key):
                logger.warning("rate_limited", requestId=rid, path=request.url.path)
                response = _json_error(
                    code="RATE_LIMITED",
                    message="Demasiadas solicitudes. Intenta nuevamente más tarde.",
                    request_id=rid,
                    status=429,
                )
                response.headers["Retry-After"] = str(settings.rate_limit_window_seconds)
                response.headers["X-Request-Id"] = rid
                return response

        response = await call_next(request)
        response.headers["X-Request-Id"] = rid
        duration_ms = round((time.perf_counter() - started) * 1000, 2)
        logger.info(
            "request_completed",
            requestId=rid,
            method=request.method,
            path=request.url.path,
            status=response.status_code,
            durationMs=duration_ms,
        )
        return response


def _create_fastapi_app(container: Container) -> FastAPI:
    settings = container.settings

    def lifespan(app: FastAPI):
        logger.info(
            "service_starting",
            environment=settings.node_env,
            himedEnvironment=settings.himed_env,
            himedMode="mock" if container.himed_is_mock else "live",
            ghlSyncEnabled=settings.ghl_sync_enabled,
            bookingProfileEnabled=settings.booking_profile_enabled,
        )
        try:
            yield
        finally:
            container.close()
            logger.info("service_stopped")

    docs_enabled = settings.docs_enabled
    app = FastAPI(
        title="LM Dermatológica — Integración GoHighLevel <-> HiMed",
        version="1.0.0",
        description=(
            "Backend de integración entre GoHighLevel (Conversation AI) y HiMed "
            "(API Autoagendamiento). Incluye validación de paciente, verificación de "
            "identidad, catálogos, disponibilidad real, agendamiento, consulta, "
            "cancelación, reagendamiento y sincronización de campos con GHL."
        ),
        docs_url="/docs" if docs_enabled else None,
        redoc_url=None,
        openapi_url="/openapi.json" if docs_enabled else None,
        lifespan=lifespan,
    )
    app.state.container = container
    app.state.settings = settings
    rate_limiter = RateLimiter(settings)
    app.state.rate_limiter = rate_limiter

    _register_exception_handlers(app)
    _register_middleware(app, settings, rate_limiter)
    app.include_router(health_router)
    app.include_router(router)
    return app


class CompositeApp:
    """Enruta /mcp al servidor MCP y el resto a FastAPI, con un solo lifespan."""

    def __init__(
        self,
        api_app: FastAPI,
        mcp_app: ASGIApp,
        container: Container,
        mcp_path: str = "/mcp",
    ) -> None:
        self.api_app = api_app
        self.mcp_app = mcp_app
        self.container = container
        self.mcp_path = mcp_path
        self.state = api_app.state

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self._handle_lifespan(scope, receive, send)
            return

        path = scope.get("path", "")
        if scope["type"] in ("http", "websocket") and (
            path == self.mcp_path
            or path == self.mcp_path + "/"
            or path.startswith(self.mcp_path + "/")
        ):
            if scope["type"] == "http":
                headers = {
                    key.decode("latin-1").lower(): value.decode("latin-1")
                    for key, value in scope.get("headers", [])
                }
                api_key = headers.get("x-api-key")
                if not api_key:
                    auth = headers.get("authorization", "")
                    if auth.lower().startswith("bearer "):
                        api_key = auth[7:].strip()
                if not api_key_is_valid(api_key, self.container.settings):
                    logger.warning(
                        "mcp_http_unauthorized",
                        method=scope.get("method"),
                        path=path,
                    )
                    rid = str(uuid.uuid4())
                    response = _json_error(
                        code="UNAUTHORIZED",
                        message="Credenciales de integración inválidas o ausentes.",
                        request_id=rid,
                        status=401,
                    )
                    await response(scope, receive, send)
                    return
                logger.info(
                    "mcp_http_request",
                    method=scope.get("method"),
                    path=path,
                )
            if path == self.mcp_path + "/":
                scope = dict(scope)
                scope["path"] = self.mcp_path
            await self.mcp_app(scope, receive, send)
            return

        await self.api_app(scope, receive, send)

    async def _handle_lifespan(self, scope: Scope, receive: Receive, send: Send) -> None:
        api_cm = self.api_app.router.lifespan_context(self.api_app)
        mcp_cm = self.mcp_app.router.lifespan_context(self.mcp_app)  # type: ignore[attr-defined]
        api_entered = False
        mcp_entered = False
        try:
            await api_cm.__aenter__()
            api_entered = True
            await mcp_cm.__aenter__()
            mcp_entered = True
        except BaseException as exc:  # noqa: BLE001
            if mcp_entered:
                await mcp_cm.__aexit__(type(exc), exc, exc.__traceback__)
            if api_entered:
                await api_cm.__aexit__(type(exc), exc, exc.__traceback__)
            await send({"type": "lifespan.startup.failed", "message": str(exc)[:500]})
            return

        try:
            while True:
                message = await receive()
                if message["type"] == "lifespan.startup":
                    await send({"type": "lifespan.startup.complete"})
                elif message["type"] == "lifespan.shutdown":
                    break
            try:
                await mcp_cm.__aexit__(None, None, None)
                await api_cm.__aexit__(None, None, None)
            except BaseException as exc:  # noqa: BLE001
                await send({"type": "lifespan.shutdown.failed", "message": str(exc)[:500]})
                return
            await send({"type": "lifespan.shutdown.complete"})
        finally:
            pass


def create_mcp_http_component(container: Container) -> ASGIApp:
    from mcp.server.transport_security import TransportSecuritySettings

    from app.mcp.server import create_mcp_server

    settings = container.settings
    server = create_mcp_server(container)
    if settings.node_env == "production":
        security = TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=settings.mcp_allowed_host_list,
            allowed_origins=settings.mcp_allowed_host_list,
        )
    else:
        security = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    return server.streamable_http_app(
        streamable_http_path="/mcp",
        json_response=True,
        stateless_http=True,
        transport_security=security,
    )


def create_app(
    settings: Settings | None = None,
    *,
    container: Container | None = None,
    himed: HiMedClientProtocol | None = None,
    ghl_client: Any | None = None,
    engine: Engine | None = None,
):
    """Factory de la aplicación (FastAPI o Composite con MCP montado)."""
    cfg = settings or get_settings()
    configure_logging(cfg.log_level, json_logs=cfg.node_env == "production")
    built = container or build_container(
        cfg, engine=engine, himed=himed, ghl_client=ghl_client
    )
    api_app = _create_fastapi_app(built)
    if not built.settings.mcp_enabled:
        return api_app
    mcp_app = create_mcp_http_component(built)
    return CompositeApp(api_app, mcp_app, built)


def main() -> None:
    """Ejecuta el servidor REST+MCP con uvicorn."""
    import uvicorn

    settings = get_settings()
    uvicorn.run(
        create_app(settings),
        host="0.0.0.0",
        port=settings.port,
        proxy_headers=True,
        forwarded_allow_ips="*",
    )


if __name__ == "__main__":
    main()
