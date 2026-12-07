"""PRD-026: CRM follow-ups that Luri sends by WhatsApp; reminders stay the default."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "20261207_0030"
down_revision = "20261204_0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_CHECK = "ck_customer_profile_customer_follow_up_mode"
_FK = "fk_customer_profile_follow_up_outbound_id_outbound_message_attempt"


def upgrade() -> None:
    with op.batch_alter_table("customer_profile") as batch:
        batch.add_column(
            sa.Column(
                "follow_up_mode",
                sa.String(20),
                nullable=False,
                server_default="reminder",
            )
        )
        batch.add_column(
            sa.Column("follow_up_message_ciphertext", sa.Text(), nullable=True)
        )
        batch.add_column(sa.Column("follow_up_outbound_id", sa.Uuid(), nullable=True))
        batch.add_column(
            sa.Column(
                "do_not_contact",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            )
        )
        batch.create_foreign_key(
            op.f(_FK),
            "outbound_message_attempt",
            ["follow_up_outbound_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch.create_check_constraint(
            op.f(_CHECK), "follow_up_mode IN ('reminder','whatsapp')"
        )
    with op.batch_alter_table("whatsapp_channel_configuration") as batch:
        batch.add_column(
            sa.Column("follow_up_template_name", sa.String(128), nullable=True)
        )
        batch.add_column(
            sa.Column("follow_up_template_language", sa.String(10), nullable=True)
        )


def downgrade() -> None:
    # Pending sends use an "ai:" key, so older workers fail them instead of sending.
    with op.batch_alter_table("whatsapp_channel_configuration") as batch:
        batch.drop_column("follow_up_template_language")
        batch.drop_column("follow_up_template_name")
    with op.batch_alter_table("customer_profile") as batch:
        batch.drop_constraint(op.f(_CHECK), type_="check")
        batch.drop_constraint(op.f(_FK), type_="foreignkey")
        batch.drop_column("do_not_contact")
        batch.drop_column("follow_up_outbound_id")
        batch.drop_column("follow_up_message_ciphertext")
        batch.drop_column("follow_up_mode")
