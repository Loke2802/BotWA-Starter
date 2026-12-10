from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from app.api.credit_routes import get_credit_service
from app.api.dependencies import require_authenticated_user
from app.application.credits.service import CreditService, add_months, periods
from app.domain.user.contracts import User
from app.infrastructure.database import Base
from app.infrastructure.models.ai_generation import AIAttemptModel, AIJobModel
from app.infrastructure.models.credits import CreditLedgerModel, CreditPlanModel
from app.infrastructure.models.organization import OrganizationModel
from app.infrastructure.settings import Settings
from app.main import create_app
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

NOW = datetime.now(UTC)


def test_periods_follow_the_anchor_and_clamp_short_months() -> None:
    anchor = datetime(2026, 1, 31, 9, tzinfo=UTC)
    assert add_months(anchor, 1) == datetime(2026, 2, 28, 9, tzinfo=UTC)
    week, month = periods(anchor, datetime(2026, 3, 1, tzinfo=UTC))
    assert month == (
        datetime(2026, 2, 28, 9, tzinfo=UTC),
        datetime(2026, 3, 31, 9, tzinfo=UTC),
    )
    assert week == (
        datetime(2026, 2, 28, 9, tzinfo=UTC),
        datetime(2026, 3, 7, 9, tzinfo=UTC),
    )
    week, month = periods(anchor, datetime(2026, 2, 27, tzinfo=UTC))
    assert month[0] == anchor and week[0] == datetime(2026, 2, 21, 9, tzinfo=UTC)


class Env:
    def __init__(self, session: Session, org: UUID, other: UUID) -> None:
        self.session, self.org, self.other = session, org, other

    def job(
        self,
        model: str,
        *tokens: tuple[int | None, int],
        org: UUID | None = None,
        at: datetime = NOW,
    ) -> None:
        job = AIJobModel(
            receipt_id=uuid4(),
            organization_id=org or self.org,
            bot_id=uuid4(),
            conversation_id=uuid4(),
            configuration_id=uuid4(),
            sequence=1,
            available_at=at,
            created_at=at,
            config_hash="x",
        )
        self.session.add(job)
        self.session.flush()
        self.session.add_all(
            AIAttemptModel(
                job_id=job.id,
                stage="reply",
                model=model,
                prompt_version="v",
                started_at=at,
                input_tokens=i,
                output_tokens=o,
            )
            for i, o in tokens
        )
        self.session.commit()


def user(org: UUID, role: str) -> User:
    return User(id=uuid4(), organization_id=org, email=f"{role}@ex.test", role=role)


@pytest.fixture
def env() -> Generator[Env]:
    # Foreign keys stay off: AI jobs reference receipts and channels not built here.
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        org, other = uuid4(), uuid4()
        session.add_all(
            [
                OrganizationModel(id=org, name="A", slug="cred-a", status="active"),
                OrganizationModel(id=other, name="B", slug="cred-b", status="active"),
            ]
        )
        session.commit()
        yield Env(session, org, other)


def service(session: Session) -> CreditService:
    return CreditService(
        session,
        Settings(
            _env_file=None,
            ai_model_prices_usd={"gpt-6-luna": (0.5, 2.0), "gpt-6.1-terra": (2, 8)},
        ),
    )


def test_usage_counts_responses_by_model_rate_and_token_blocks(env: Env) -> None:
    env.job("gpt-6-luna-2026", (8000, 3000), (5000, 1000))  # 17k → 1 block × 1
    env.job("gpt-6.1-terra", (30000, 15000))  # 45k → 3 blocks × 3
    env.job("gpt-6-luna", (None, 0))  # failed call: no usage recorded
    env.job("gpt-6.1-terra", (1000, 100), org=env.other)
    env.job("gpt-6-luna", (1000, 100), at=NOW - timedelta(days=40))

    admin = user(env.org, "organization_admin")
    usage = service(env.session).usage(env.org, admin)
    assert usage.plan is None and usage.month.allowance is None
    assert (usage.month.used, usage.month.responses) == (10, 2)
    assert usage.cost_usd_month is None  # real cost is for Luri only

    platform = user(env.other, "platform_admin")
    cost = service(env.session).usage(env.org, platform).cost_usd_month
    assert cost == pytest.approx((13000 * 0.5 + 4000 * 2 + 30000 * 2 + 15000 * 8) / 1e6)


def test_claude_models_use_their_own_credit_rates(env: Env) -> None:
    env.job("claude-haiku-5-5", (15000, 1000))  # 16k → 1 block × 1
    env.job("claude-sonnet-5-5", (30000, 5000))  # 35k → 2 blocks × 6

    usage = service(env.session).usage(env.org, user(env.org, "organization_admin"))
    assert (usage.month.used, usage.month.responses) == (13, 2)


def test_plan_and_grants_are_platform_only_and_raise_allowance(env: Env) -> None:
    env.job("gpt-6-luna", (1000, 100))
    platform = user(env.other, "platform_admin")
    admin = user(env.org, "organization_admin")
    credit_service = service(env.session)
    app = create_app()
    app.dependency_overrides[get_credit_service] = lambda: credit_service
    actor = {"user": admin}
    app.dependency_overrides[require_authenticated_user] = lambda: actor["user"]
    base = f"/organizations/{env.org}/credits"
    plan = {
        "package_name": "Inicial",
        "monthly_credits": 2000,
        "weekly_credits": 600,
        "starts_at": (NOW - timedelta(days=1)).isoformat(),
    }
    with TestClient(app) as client:
        assert client.put(base + "/plan", json=plan).status_code == 403
        assert (
            client.post(base + "/ledger", json={"credits": 5, "note": "x"}).status_code
            == 403
        )

        actor["user"] = platform
        bad = {**plan, "weekly_credits": 3000}
        assert client.put(base + "/plan", json=bad).status_code == 422
        refund = {"credits": -5, "note": "x"}
        assert client.post(base + "/ledger", json=refund).status_code == 422
        assert client.put(base + "/plan", json=plan).status_code == 200
        grant = {"credits": 100, "note": "Pago Yape 001"}
        assert client.post(base + "/ledger", json=grant).status_code == 201
        missing = f"/organizations/{uuid4()}/credits/plan"
        assert client.put(missing, json=plan).status_code == 404

        actor["user"] = admin
        body = client.get(base).json()
        assert body["plan"]["package_name"] == "Inicial"
        assert body["extra_credits"] == 100
        assert body["month"] | {"starts_at": None, "ends_at": None} == {
            "starts_at": None,
            "ends_at": None,
            "used": 1,
            "responses": 1,
            "allowance": 2100,
            "remaining": 2099,
            "limit": 2310,  # 10 % credit margin
        }
        assert body["status"] == "ok" and body["resumes_at"] is None
        assert (body["week"]["allowance"], body["week"]["remaining"]) == (700, 699)
        assert body["cost_usd_month"] is None
        assert [e["note"] for e in client.get(base + "/ledger").json()] == [
            "Pago Yape 001"
        ]

        actor["user"] = user(env.other, "organization_admin")
        assert client.get(base).status_code == 403
        actor["user"] = user(env.org, "operator")
        assert client.get(base).status_code == 403


def plan(env: Env, weekly: int, monthly: int, overdraft: int) -> None:
    env.session.add(
        CreditPlanModel(
            organization_id=env.org,
            package_name="Prueba",
            monthly_credits=monthly,
            weekly_credits=weekly,
            overdraft_percent=overdraft,
            starts_at=NOW - timedelta(days=1),
            updated_at=NOW,
        )
    )
    env.session.commit()


def test_status_goes_ok_warning_overdraft_paused_and_a_grant_resumes(env: Env) -> None:
    def status() -> tuple[str, int | None]:
        usage = service(env.session).snapshot(env.org)
        return usage.status, usage.week.limit

    assert service(env.session).snapshot(env.org).status == "no_plan"
    plan(env, weekly=10, monthly=40, overdraft=20)
    for _ in range(7):
        env.job("gpt-6-luna", (1000, 100))  # 1 credit per response
    assert status() == ("ok", 12)
    env.job("gpt-6-luna", (1000, 100))
    assert status()[0] == "warning"  # 8 of 10
    env.job("gpt-6-luna", (1000, 100))
    env.job("gpt-6-luna", (1000, 100))
    assert status()[0] == "overdraft"  # package spent, margin in use
    env.job("gpt-6-luna", (1000, 100))
    env.job("gpt-6-luna", (1000, 100))
    usage = service(env.session).snapshot(env.org)
    assert usage.status == "paused" and usage.resumes_at == usage.week.ends_at
    env.session.add(
        CreditLedgerModel(
            organization_id=env.org,
            kind="grant",
            credits=5,
            note="Recarga",
            created_at=NOW,
        )
    )
    env.session.commit()
    assert status() == ("warning", 18)  # 12 of 15


def test_month_running_out_pauses_until_the_month_ends(env: Env) -> None:
    plan(env, weekly=3, monthly=3, overdraft=0)
    for _ in range(3):
        env.job("gpt-6-luna", (1000, 100))
    usage = service(env.session).snapshot(env.org)
    assert usage.status == "paused" and usage.resumes_at == usage.month.ends_at
