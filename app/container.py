"""Contenedor de dependencias compartido por REST y MCP."""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.db.models import Base
from app.db.session import create_engine_from_url, create_session_factory
from app.integrations.ghl.client import GhlClientProtocol, GhlHttpClient
from app.integrations.himed.client import HiMedHttpClient
from app.integrations.himed.mock import MockHiMedClient
from app.integrations.himed.types import HiMedClientProtocol
from app.services.appointments import AppointmentService
from app.services.availability import AvailabilityService
from app.services.catalogs import CatalogService
from app.services.confirmations import ConfirmationService
from app.services.operations import OperationService
from app.services.sync import SyncService
from app.services.verification import VerificationService


@dataclass
class Container:
    settings: Settings
    engine: Engine
    session_factory: sessionmaker[Session]
    himed: HiMedClientProtocol
    ghl_client: GhlClientProtocol | None
    operations: OperationService = field(init=False)
    verification: VerificationService = field(init=False)
    availability: AvailabilityService = field(init=False)
    confirmations: ConfirmationService = field(init=False)
    catalogs: CatalogService = field(init=False)
    sync: SyncService = field(init=False)
    appointments: AppointmentService = field(init=False)

    def __post_init__(self) -> None:
        self.operations = OperationService()
        self.verification = VerificationService(self.settings, self.himed)
        self.availability = AvailabilityService(self.settings, self.himed)
        self.confirmations = ConfirmationService(
            self.settings, self.himed, self.verification, self.availability
        )
        self.catalogs = CatalogService(self.settings, self.himed)
        self.sync = SyncService(self.settings, self.ghl_client)
        self.appointments = AppointmentService(
            self.settings,
            self.himed,
            self.verification,
            self.confirmations,
            self.availability,
            self.operations,
            self.sync,
        )

    def new_session(self) -> Session:
        return self.session_factory()

    @property
    def himed_is_mock(self) -> bool:
        return self.settings.himed_mode == "mock" or isinstance(self.himed, MockHiMedClient)

    def close(self) -> None:
        for client in (self.himed, self.ghl_client):
            close = getattr(client, "close", None)
            if callable(close):
                close()
        self.engine.dispose()


def build_container(
    settings: Settings,
    *,
    engine: Engine | None = None,
    himed: HiMedClientProtocol | None = None,
    ghl_client: GhlClientProtocol | None = None,
) -> Container:
    db_engine = engine or create_engine_from_url(settings.database_url)
    if settings.node_env != "production":
        Base.metadata.create_all(db_engine)
    session_factory = create_session_factory(db_engine)

    if himed is None:
        if settings.himed_mode == "mock":
            himed = MockHiMedClient(settings)
        else:
            himed = HiMedHttpClient(settings)

    if ghl_client is None and settings.ghl_sync_enabled:
        ghl_client = GhlHttpClient(settings)

    return Container(
        settings=settings,
        engine=db_engine,
        session_factory=session_factory,
        himed=himed,
        ghl_client=ghl_client,
    )
