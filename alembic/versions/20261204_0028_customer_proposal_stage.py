"""Allow the manual "proposal sent" CRM classification; existing rows are unchanged."""

from collections.abc import Sequence

from alembic import op

revision = "20261204_0028"
down_revision = "20261030_0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NAME = "ck_customer_profile_customer_classification"


def _classification(values: str) -> None:
    with op.batch_alter_table("customer_profile") as batch:
        batch.drop_constraint(op.f(_NAME), type_="check")
        batch.create_check_constraint(op.f(_NAME), f"classification IN ({values})")


def upgrade() -> None:
    _classification("'lead','proposal','customer','inactive'")


def downgrade() -> None:
    # Proposals go back to plain leads so the narrower constraint holds.
    op.execute(
        "UPDATE customer_profile SET classification = 'lead' "
        "WHERE classification = 'proposal'"
    )
    _classification("'lead','customer','inactive'")
