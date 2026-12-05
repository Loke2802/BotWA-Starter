from datetime import datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

LedgerKind = Literal["grant", "adjustment"]
# no_plan: only counted. warning: 80 % of a period used. overdraft: spending the
# credit margin. paused: package and margin used up; new AI replies hand off.
CreditStatus = Literal["no_plan", "ok", "warning", "overdraft", "paused"]


class CreditPlanUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    package_name: str = Field(min_length=1, max_length=80)
    monthly_credits: int = Field(ge=0, le=10_000_000)
    weekly_credits: int = Field(ge=0, le=10_000_000)
    overdraft_percent: int = Field(default=10, ge=0, le=50)
    starts_at: datetime | None = None

    @model_validator(mode="after")
    def weekly_within_month(self) -> Self:
        if self.weekly_credits > self.monthly_credits:
            raise ValueError("El tope semanal no puede superar al mensual.")
        return self


class CreditLedgerCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    kind: LedgerKind = "grant"
    credits: int = Field(ge=-1_000_000, le=1_000_000)
    note: str = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def valid_amount(self) -> Self:
        if self.credits == 0 or (self.kind == "grant" and self.credits < 0):
            raise ValueError("Una recarga debe sumar créditos (mayor que 0).")
        return self


class CreditPlan(BaseModel):
    package_name: str
    monthly_credits: int
    weekly_credits: int
    overdraft_percent: int
    starts_at: datetime


class CreditPeriod(BaseModel):
    starts_at: datetime
    ends_at: datetime
    used: int
    responses: int
    # None when the organization has no package yet (usage is only counted).
    allowance: int | None
    remaining: int | None
    # allowance + credit margin: AI replies stop once used reaches it.
    limit: int | None = None


class CreditUsage(BaseModel):
    plan: CreditPlan | None
    extra_credits: int
    week: CreditPeriod
    month: CreditPeriod
    status: CreditStatus = "no_plan"
    # When the pause ends on its own (end of the period that ran out).
    resumes_at: datetime | None = None
    # Platform admin only; None when hidden or model prices are not configured.
    cost_usd_month: float | None = None


class CreditLedgerEntry(BaseModel):
    id: UUID
    kind: LedgerKind
    credits: int
    note: str
    created_at: datetime
