"""Add prepaid AI credit packages and their append-only ledger; nothing is enforced."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "20261204_0029"
down_revision = "20261204_0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "credit_plan",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("package_name", sa.String(80), nullable=False),
        sa.Column("monthly_credits", sa.Integer(), nullable=False),
        sa.Column("weekly_credits", sa.Integer(), nullable=False),
        sa.Column("overdraft_percent", sa.Integer(), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("organization_id"),
        sa.ForeignKeyConstraint(["organization_id"], ["organization.id"]),
        sa.ForeignKeyConstraint(["updated_by"], ["app_user.id"]),
        sa.CheckConstraint(
            "weekly_credits >= 0 AND monthly_credits >= weekly_credits",
            name="credit_plan_amounts",
        ),
        sa.CheckConstraint(
            "overdraft_percent >= 0 AND overdraft_percent <= 50",
            name="credit_plan_overdraft",
        ),
    )
    op.create_table(
        "credit_ledger",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("credits", sa.Integer(), nullable=False),
        sa.Column("note", sa.String(200), nullable=False),
        sa.Column("actor_user_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["organization_id"], ["organization.id"]),
        sa.ForeignKeyConstraint(["actor_user_id"], ["app_user.id"]),
        sa.CheckConstraint("kind IN ('grant','adjustment')", name="credit_ledger_kind"),
        sa.CheckConstraint("credits <> 0", name="credit_ledger_credits"),
    )
    op.create_index(
        "ix_credit_ledger_org_created",
        "credit_ledger",
        ["organization_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_credit_ledger_org_created", table_name="credit_ledger")
    op.drop_table("credit_ledger")
    op.drop_table("credit_plan")
