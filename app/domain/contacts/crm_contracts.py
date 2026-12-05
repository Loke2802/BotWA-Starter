from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

Classification = Literal["lead", "proposal", "customer", "inactive"]
LeadStage = Literal["curious", "interested", "qualified"]
ServiceInterest = Literal["undecided", "luri", "site", "marketing", "other"]


class CustomerEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    display_name: str = Field(min_length=2, max_length=200)
    classification: Classification = "lead"
    service_interest: ServiceInterest = "undecided"
    assigned_user_id: UUID | None = None
    next_follow_up_at: datetime | None = None
    notes: str | None = Field(default=None, max_length=4000)

    @field_validator("next_follow_up_at")
    @classmethod
    def timezone_required(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is None:
            raise ValueError("timezone required")
        return value


class CustomerCreate(CustomerEdit):
    whatsapp: str = Field(pattern=r"^\+[1-9][0-9]{7,14}$")


class CustomerUpdate(CustomerEdit):
    version: int = Field(ge=0)


class CustomerItem(BaseModel):
    id: UUID
    display_name: str | None
    channel_type: str
    status: str
    classification: str
    service_interest: str
    assigned_user_id: UUID | None
    next_follow_up_at: datetime | None
    version: int
    created_at: datetime
    updated_at: datetime
    lead_stage: LeadStage | None = None
    lead_reason: str | None = None
    lead_handed_off: bool = False
    lead_suggestion: Literal["proposal", "customer"] | None = None
    lead_suggestion_reason: str | None = None


class LeadNeed(BaseModel):
    label: str
    value: str


class CustomerDetail(CustomerItem):
    external_identifier: str | None
    notes: str | None
    can_edit: bool
    can_read_sensitive: bool
    # Latest conversation, only for roles that can open the inbox.
    conversation_id: UUID | None = None
    lead_needs: list[LeadNeed] = Field(default_factory=list)
    lead_missing: list[str] = Field(default_factory=list)


class CustomerList(BaseModel):
    items: list[CustomerItem]
    total: int
    page: int
    page_size: int
    has_next: bool


class CrmAssignee(BaseModel):
    id: UUID
    name: str


class CrmSummary(BaseModel):
    leads: int
    proposals: int = 0
    stages: dict[str, int] = Field(default_factory=dict)
    customers: int
    inactive: int
    follow_ups_due: int
    suggestions: int = 0
    can_edit: bool
    can_create: bool
    can_archive: bool


class ActivityDay(BaseModel):
    day: date
    conversations: int


class CrmActivity(BaseModel):
    """Last 7 days in the business' timezone, compared with the 7 before."""

    days: list[ActivityDay]
    conversations: int
    previous: int
    luri_only: int
    waiting: int = 0
