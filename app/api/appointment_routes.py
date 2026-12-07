"""PRD-025 appointment booking API (Phase A: services, slots, book, cancel)."""

from datetime import datetime
from typing import Annotated, NoReturn
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.api.appointment_dependencies import get_appointment_service
from app.api.dependencies import require_permission
from app.application.appointments.service import (
    AppointmentConflictError,
    AppointmentError,
    AppointmentForbiddenError,
    AppointmentNotFoundError,
    AppointmentService,
    AppointmentValidationError,
)
from app.domain.appointments.contracts import (
    AppointmentCreate,
    AppointmentListResponse,
    AppointmentResponse,
    AppointmentStatus,
    BookableServiceCreate,
    BookableServiceResponse,
    BookableServiceUpdate,
    SlotListResponse,
    SlotQuery,
)
from app.domain.user.contracts import User

router = APIRouter(
    prefix="/organizations/{organization_id}/appointments",
    tags=["appointments"],
)

Service = Annotated[AppointmentService, Depends(get_appointment_service)]


def _raise(exc: AppointmentError) -> NoReturn:
    if isinstance(exc, AppointmentNotFoundError):
        code = status.HTTP_404_NOT_FOUND
    elif isinstance(exc, AppointmentForbiddenError):
        code = status.HTTP_403_FORBIDDEN
    elif isinstance(exc, AppointmentConflictError):
        code = status.HTTP_409_CONFLICT
    elif isinstance(exc, AppointmentValidationError):
        code = status.HTTP_422_UNPROCESSABLE_CONTENT
    else:
        code = status.HTTP_502_BAD_GATEWAY
    raise HTTPException(status_code=code, detail={"code": exc.safe_code}) from exc


@router.post(
    "/services",
    response_model=BookableServiceResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_service(
    organization_id: UUID,
    payload: BookableServiceCreate,
    service: Service,
    actor: Annotated[User, Depends(require_permission("appointments.configure"))],
) -> BookableServiceResponse:
    try:
        return service.create_service(organization_id, payload, actor)
    except AppointmentError as exc:
        _raise(exc)


@router.get("/services", response_model=list[BookableServiceResponse])
def list_services(
    organization_id: UUID,
    service: Service,
    actor: Annotated[User, Depends(require_permission("appointments.read"))],
    bot_id: UUID | None = None,
) -> list[BookableServiceResponse]:
    try:
        return service.list_services(organization_id, actor, bot_id=bot_id)
    except AppointmentError as exc:
        _raise(exc)


@router.patch("/services/{service_id}", response_model=BookableServiceResponse)
def update_service(
    organization_id: UUID,
    service_id: UUID,
    payload: BookableServiceUpdate,
    service: Service,
    actor: Annotated[User, Depends(require_permission("appointments.configure"))],
) -> BookableServiceResponse:
    try:
        return service.update_service(organization_id, service_id, payload, actor)
    except AppointmentError as exc:
        _raise(exc)


@router.get("/services/{service_id}/slots", response_model=SlotListResponse)
def list_slots(
    organization_id: UUID,
    service_id: UUID,
    service: Service,
    actor: Annotated[User, Depends(require_permission("appointments.read"))],
    start: datetime,
    end: datetime,
) -> SlotListResponse:
    try:
        query = SlotQuery(start=start, end=end)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "APPOINTMENT_INVALID"},
        ) from exc
    try:
        return service.list_slots(organization_id, service_id, query, actor)
    except AppointmentError as exc:
        _raise(exc)


@router.post(
    "", response_model=AppointmentResponse, status_code=status.HTTP_201_CREATED
)
def book_appointment(
    organization_id: UUID,
    payload: AppointmentCreate,
    service: Service,
    actor: Annotated[User, Depends(require_permission("appointments.book"))],
) -> AppointmentResponse:
    try:
        return service.book(organization_id, payload, actor)
    except AppointmentError as exc:
        _raise(exc)


@router.get("", response_model=AppointmentListResponse)
def list_appointments(
    organization_id: UUID,
    service: Service,
    actor: Annotated[User, Depends(require_permission("appointments.read"))],
    bot_id: UUID | None = None,
    starts_from: datetime | None = None,
    starts_before: datetime | None = None,
    status_filter: Annotated[AppointmentStatus | None, Query(alias="status")] = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
) -> AppointmentListResponse:
    try:
        items, total = service.list_appointments(
            organization_id,
            actor,
            bot_id=bot_id,
            starts_from=starts_from,
            starts_before=starts_before,
            status=status_filter,
            offset=(page - 1) * page_size,
            limit=page_size,
        )
    except AppointmentError as exc:
        _raise(exc)
    return AppointmentListResponse(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        has_next=page * page_size < total,
    )


@router.get("/{appointment_id}", response_model=AppointmentResponse)
def get_appointment(
    organization_id: UUID,
    appointment_id: UUID,
    service: Service,
    actor: Annotated[User, Depends(require_permission("appointments.read"))],
) -> AppointmentResponse:
    try:
        return service.get_appointment(organization_id, appointment_id, actor)
    except AppointmentError as exc:
        _raise(exc)


@router.post("/{appointment_id}/cancel", response_model=AppointmentResponse)
def cancel_appointment(
    organization_id: UUID,
    appointment_id: UUID,
    service: Service,
    actor: Annotated[User, Depends(require_permission("appointments.book"))],
) -> AppointmentResponse:
    try:
        return service.cancel(organization_id, appointment_id, actor)
    except AppointmentError as exc:
        _raise(exc)
