"""PRD-025 appointment contracts. Google Calendar stays the source of occupancy."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

AppointmentStatus = Literal["confirmed", "cancelled", "attended", "no_show"]
ACTIVE_APPOINTMENT_STATUSES: tuple[AppointmentStatus, ...] = ("confirmed",)
ReminderStep = Literal["24h", "2h"]
ReminderStatus = Literal["scheduled", "sent", "cancelled", "failed"]
AppointmentSource = Literal["portal", "whatsapp"]

MAX_SLOT_WINDOW_DAYS = 14
SLOT_STEP_MINUTES = 15


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class BookableServiceCreate(StrictModel):
    bot_id: UUID
    integration_id: UUID
    name: str = Field(min_length=1, max_length=120)
    duration_minutes: int = Field(ge=5, le=480)
    buffer_minutes: int = Field(default=0, ge=0, le=240)
    min_notice_minutes: int = Field(default=120, ge=0, le=10080)
    max_advance_days: int = Field(default=30, ge=1, le=180)
    reminders_enabled: bool = True


class BookableServiceUpdate(StrictModel):
    expected_version: int = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=120)
    duration_minutes: int | None = Field(default=None, ge=5, le=480)
    buffer_minutes: int | None = Field(default=None, ge=0, le=240)
    min_notice_minutes: int | None = Field(default=None, ge=0, le=10080)
    max_advance_days: int | None = Field(default=None, ge=1, le=180)
    reminders_enabled: bool | None = None
    active: bool | None = None


class BookableServiceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True, frozen=True)

    id: UUID
    organization_id: UUID
    bot_id: UUID
    integration_id: UUID
    name: str
    duration_minutes: int
    buffer_minutes: int
    min_notice_minutes: int
    max_advance_days: int
    reminders_enabled: bool
    active: bool
    version: int
    created_at: datetime
    updated_at: datetime


class SlotQuery(StrictModel):
    start: datetime
    end: datetime

    @model_validator(mode="after")
    def valid_window(self) -> "SlotQuery":
        if self.start.tzinfo is None or self.end.tzinfo is None:
            raise ValueError("slot window must be timezone-aware")
        if self.start >= self.end:
            raise ValueError("slot window start must precede end")
        if (self.end - self.start).days >= MAX_SLOT_WINDOW_DAYS:
            raise ValueError("slot window is too long")
        return self


class Slot(StrictModel):
    start: datetime
    end: datetime


class SlotListResponse(StrictModel):
    service_id: UUID
    timezone: str | None
    slots: list[Slot]


class AppointmentCreate(StrictModel):
    service_id: UUID
    start: datetime
    customer_name: str = Field(min_length=1, max_length=120)
    customer_phone: str = Field(pattern=r"^[1-9][0-9]{7,14}$")
    note: str = Field(default="", max_length=500)
    conversation_id: UUID | None = None
    idempotency_key: str = Field(min_length=8, max_length=120)

    @model_validator(mode="after")
    def aware_start(self) -> "AppointmentCreate":
        if self.start.tzinfo is None:
            raise ValueError("appointment start must be timezone-aware")
        return self


class AppointmentReminderResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True, frozen=True)

    step: ReminderStep
    due_at: datetime
    status: ReminderStatus


class AppointmentResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: UUID
    organization_id: UUID
    bot_id: UUID
    service_id: UUID
    conversation_id: UUID | None
    customer_name: str
    customer_phone: str
    starts_at: datetime
    ends_at: datetime
    status: AppointmentStatus
    source: AppointmentSource
    google_event_id: str
    reminders: list[AppointmentReminderResponse]
    created_at: datetime
    cancelled_at: datetime | None


class AppointmentListResponse(StrictModel):
    items: list[AppointmentResponse]
    total: int
    page: int
    page_size: int
    has_next: bool
