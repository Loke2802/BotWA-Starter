"""Count AI credits per organization; the AI service stops new replies when paused."""

from calendar import monthrange
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from math import ceil
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.domain.credits.contracts import (
    CreditLedgerCreate,
    CreditLedgerEntry,
    CreditPeriod,
    CreditPlan,
    CreditPlanUpdate,
    CreditStatus,
    CreditUsage,
)
from app.domain.user.contracts import User
from app.infrastructure.models.ai_generation import AIAttemptModel, AIJobModel
from app.infrastructure.models.credits import CreditLedgerModel, CreditPlanModel
from app.infrastructure.models.organization import OrganizationModel
from app.infrastructure.settings import Settings
from app.security.authorization import (
    AuthorizationError,
    is_platform_admin,
    require_scoped_permission,
)

WEEK = timedelta(days=7)
WARNING_SHARE = 0.8


class CreditNotFound(ValueError):
    pass


def add_months(value: datetime, months: int) -> datetime:
    total = value.month - 1 + months
    year, month = value.year + total // 12, total % 12 + 1
    return value.replace(
        year=year, month=month, day=min(value.day, monthrange(year, month)[1])
    )


def periods(
    anchor: datetime, now: datetime
) -> tuple[tuple[datetime, datetime], tuple[datetime, datetime]]:
    """Weeks repeat every 7 days and months on the anchor's day, both from anchor."""
    week = anchor + WEEK * ((now - anchor) // WEEK)
    months = (now.year - anchor.year) * 12 + now.month - anchor.month
    if add_months(anchor, months) > now:
        months -= 1
    return (week, week + WEEK), (
        add_months(anchor, months),
        add_months(anchor, months + 1),
    )


def _by_prefix[T](table: dict[str, T], model: str) -> T | None:
    for key in sorted(table, key=len, reverse=True):
        if model.startswith(key):
            return table[key]
    return None


def margin_limit(allowance: int | None, overdraft_percent: int) -> int | None:
    return (
        None if allowance is None else allowance + allowance * overdraft_percent // 100
    )


def status_of(
    week: CreditPeriod, month: CreditPeriod
) -> tuple[CreditStatus, datetime | None]:
    if week.allowance is None or month.allowance is None:
        return "no_plan", None
    both = (week, month)
    spent = [p for p in both if p.limit is not None and p.used >= p.limit]
    if spent:
        return "paused", max(p.ends_at for p in spent)
    if any(p.used >= p.allowance for p in both if p.allowance is not None):
        return "overdraft", None
    if any(
        p.used >= p.allowance * WARNING_SHARE for p in both if p.allowance is not None
    ):
        return "warning", None
    return "ok", None


@dataclass(frozen=True)
class _Attempt:
    job_id: UUID
    model: str
    input_tokens: int
    output_tokens: int
    started_at: datetime


class CreditService:
    def __init__(self, session: Session, settings: Settings) -> None:
        self.session = session
        self.settings = settings

    def _credits(self, attempts: list[_Attempt]) -> tuple[int, int]:
        """One response = one AI job: max model rate × started token blocks."""
        jobs: dict[UUID, list[_Attempt]] = defaultdict(list)
        for attempt in attempts:
            jobs[attempt.job_id].append(attempt)
        total = 0
        for items in jobs.values():
            tokens = sum(a.input_tokens + a.output_tokens for a in items)
            rate = max(
                _by_prefix(self.settings.ai_credit_rates, a.model) or 1 for a in items
            )
            total += rate * max(1, ceil(tokens / self.settings.ai_credit_block_tokens))
        return total, len(jobs)

    def _cost(self, attempts: list[_Attempt]) -> float | None:
        cost = 0.0
        for a in attempts:
            price = _by_prefix(self.settings.ai_model_prices_usd, a.model)
            if price is None:
                return None
            cost += (a.input_tokens * price[0] + a.output_tokens * price[1]) / 1e6
        return round(cost, 4)

    def usage(
        self, organization_id: UUID, actor: User, now: datetime | None = None
    ) -> CreditUsage:
        require_scoped_permission(actor, "billing.read", organization_id)
        usage, month_rows = self._snapshot(organization_id, now or datetime.now(UTC))
        if is_platform_admin(actor):
            usage.cost_usd_month = self._cost(month_rows)
        return usage

    def snapshot(
        self, organization_id: UUID, now: datetime | None = None
    ) -> CreditUsage:
        """Internal read (no permission check) used to enforce the package."""
        return self._snapshot(organization_id, now or datetime.now(UTC))[0]

    def paused(self, organization_id: UUID) -> bool:
        """True when the package and its margin are used up (cheap without a plan)."""
        if self.session.get(CreditPlanModel, organization_id) is None:
            return False
        # shortcut: in-flight replies are not counted yet; the credit margin absorbs
        # them. Count reserved attempts too if many replies run at the same time.
        return self.snapshot(organization_id).status == "paused"

    def _snapshot(
        self, organization_id: UUID, now: datetime
    ) -> tuple[CreditUsage, list[_Attempt]]:
        plan = self.session.get(CreditPlanModel, organization_id)
        anchor = (
            plan.starts_at.replace(tzinfo=plan.starts_at.tzinfo or UTC)
            if plan
            else datetime(now.year, now.month, 1, tzinfo=UTC)
        )
        (week_start, week_end), (month_start, month_end) = periods(anchor, now)
        start, end = min(week_start, month_start), max(week_end, month_end)
        # shortcut: usage is recomputed from ai_attempt on each read with the current
        # rates; snapshot credits per job if rates change often or volume grows.
        attempts = [
            _Attempt(
                row.job_id,
                row.model,
                row.input_tokens,
                row.output_tokens or 0,
                row.started_at.replace(tzinfo=row.started_at.tzinfo or UTC),
            )
            for row in self.session.execute(
                select(
                    AIAttemptModel.job_id,
                    AIAttemptModel.model,
                    AIAttemptModel.input_tokens,
                    AIAttemptModel.output_tokens,
                    AIAttemptModel.started_at,
                )
                .join(AIJobModel, AIJobModel.id == AIAttemptModel.job_id)
                .where(
                    AIJobModel.organization_id == organization_id,
                    AIAttemptModel.started_at >= start,
                    AIAttemptModel.started_at < end,
                    AIAttemptModel.input_tokens.is_not(None),
                )
            )
        ]
        week_rows = [a for a in attempts if week_start <= a.started_at < week_end]
        month_rows = [a for a in attempts if month_start <= a.started_at < month_end]
        extra = (
            self.session.scalar(
                select(func.coalesce(func.sum(CreditLedgerModel.credits), 0)).where(
                    CreditLedgerModel.organization_id == organization_id,
                    CreditLedgerModel.created_at >= month_start,
                    CreditLedgerModel.created_at < month_end,
                )
            )
            or 0
        )
        week_used, week_responses = self._credits(week_rows)
        month_used, month_responses = self._credits(month_rows)
        month_allowance = plan.monthly_credits + extra if plan else None
        # Extra credits can be spent in any week of their month.
        week_allowance = plan.weekly_credits + extra if plan else None
        month_left = (
            month_allowance - month_used if month_allowance is not None else None
        )
        week_left = (
            min(week_allowance - week_used, month_left)
            if week_allowance is not None and month_left is not None
            else None
        )
        overdraft = plan.overdraft_percent if plan else 0
        week = CreditPeriod(
            starts_at=week_start,
            ends_at=week_end,
            used=week_used,
            responses=week_responses,
            allowance=week_allowance,
            remaining=week_left,
            limit=margin_limit(week_allowance, overdraft),
        )
        month = CreditPeriod(
            starts_at=month_start,
            ends_at=month_end,
            used=month_used,
            responses=month_responses,
            allowance=month_allowance,
            remaining=month_left,
            limit=margin_limit(month_allowance, overdraft),
        )
        status, resumes_at = status_of(week, month)
        usage = CreditUsage(
            plan=(
                CreditPlan(
                    package_name=plan.package_name,
                    monthly_credits=plan.monthly_credits,
                    weekly_credits=plan.weekly_credits,
                    overdraft_percent=plan.overdraft_percent,
                    starts_at=anchor,
                )
                if plan
                else None
            ),
            extra_credits=extra,
            week=week,
            month=month,
            status=status,
            resumes_at=resumes_at,
        )
        return usage, month_rows

    def ledger(self, organization_id: UUID, actor: User) -> list[CreditLedgerEntry]:
        require_scoped_permission(actor, "billing.read", organization_id)
        rows = self.session.scalars(
            select(CreditLedgerModel)
            .where(CreditLedgerModel.organization_id == organization_id)
            .order_by(CreditLedgerModel.created_at.desc())
            .limit(50)
        )
        return [
            CreditLedgerEntry(
                id=r.id,
                kind=r.kind,
                credits=r.credits,
                note=r.note,
                created_at=r.created_at,
            )
            for r in rows
        ]

    def _admin(self, organization_id: UUID, actor: User) -> None:
        if not is_platform_admin(actor):
            raise AuthorizationError("permission denied")
        if self.session.get(OrganizationModel, organization_id) is None:
            raise CreditNotFound("organization not found")

    def set_plan(
        self, organization_id: UUID, request: CreditPlanUpdate, actor: User
    ) -> CreditUsage:
        self._admin(organization_id, actor)
        now = datetime.now(UTC)
        plan = self.session.get(CreditPlanModel, organization_id)
        if plan is None:
            plan = CreditPlanModel(
                organization_id=organization_id, starts_at=request.starts_at or now
            )
            self.session.add(plan)
        elif request.starts_at is not None:
            plan.starts_at = request.starts_at
        plan.package_name = request.package_name
        plan.monthly_credits = request.monthly_credits
        plan.weekly_credits = request.weekly_credits
        plan.overdraft_percent = request.overdraft_percent
        plan.updated_by = actor.id
        plan.updated_at = now
        self.session.commit()
        return self.usage(organization_id, actor)

    def add_entry(
        self, organization_id: UUID, request: CreditLedgerCreate, actor: User
    ) -> CreditLedgerEntry:
        self._admin(organization_id, actor)
        row = CreditLedgerModel(
            organization_id=organization_id,
            kind=request.kind,
            credits=request.credits,
            note=request.note,
            actor_user_id=actor.id,
            created_at=datetime.now(UTC),
        )
        self.session.add(row)
        self.session.commit()
        return CreditLedgerEntry(
            id=row.id,
            kind=request.kind,
            credits=row.credits,
            note=row.note,
            created_at=row.created_at,
        )
