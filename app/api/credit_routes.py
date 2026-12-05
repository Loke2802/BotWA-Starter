from collections.abc import Generator
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException

from app.api.dependencies import require_authenticated_user
from app.application.credits.service import CreditNotFound, CreditService
from app.domain.credits.contracts import (
    CreditLedgerCreate,
    CreditLedgerEntry,
    CreditPlanUpdate,
    CreditUsage,
)
from app.domain.user.contracts import User
from app.infrastructure.database import get_session
from app.infrastructure.settings import get_settings
from app.security.authorization import AuthorizationError

router = APIRouter(prefix="/organizations/{organization_id}/credits", tags=["credits"])


def get_credit_service() -> Generator[CreditService]:
    sessions = get_session()
    try:
        yield CreditService(next(sessions), get_settings())
    finally:
        sessions.close()


Service = Annotated[CreditService, Depends(get_credit_service)]
Actor = Annotated[User, Depends(require_authenticated_user)]


def fail(exc: ValueError) -> HTTPException:
    if isinstance(exc, AuthorizationError):
        return HTTPException(403, "No tienes permiso para realizar esta acción.")
    if isinstance(exc, CreditNotFound):
        return HTTPException(404, "No encontramos esta empresa.")
    raise exc


@router.get("", response_model=CreditUsage)
def usage(organization_id: UUID, actor: Actor, service: Service) -> CreditUsage:
    try:
        return service.usage(organization_id, actor)
    except ValueError as exc:
        raise fail(exc) from exc


@router.put("/plan", response_model=CreditUsage)
def set_plan(
    organization_id: UUID, request: CreditPlanUpdate, actor: Actor, service: Service
) -> CreditUsage:
    try:
        return service.set_plan(organization_id, request, actor)
    except ValueError as exc:
        raise fail(exc) from exc


@router.get("/ledger", response_model=list[CreditLedgerEntry])
def ledger(
    organization_id: UUID, actor: Actor, service: Service
) -> list[CreditLedgerEntry]:
    try:
        return service.ledger(organization_id, actor)
    except ValueError as exc:
        raise fail(exc) from exc


@router.post("/ledger", response_model=CreditLedgerEntry, status_code=201)
def add_entry(
    organization_id: UUID, request: CreditLedgerCreate, actor: Actor, service: Service
) -> CreditLedgerEntry:
    try:
        return service.add_entry(organization_id, request, actor)
    except ValueError as exc:
        raise fail(exc) from exc
