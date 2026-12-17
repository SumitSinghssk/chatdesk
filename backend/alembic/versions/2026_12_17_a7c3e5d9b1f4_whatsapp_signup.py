"""whatsapp signup: connect through Meta's window, keep the WhatsApp Business app, token expiry

Revision ID: a7c3e5d9b1f4
Revises: d4f6b8e2a913
Create Date: 2026-12-17 16:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a7c3e5d9b1f4'
down_revision: Union[str, Sequence[str], None] = 'd4f6b8e2a913'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Existing numbers become "manual" and keep working as they are."""
    op.add_column("whatsapp_accounts", sa.Column("connection_type", sa.String(length=20), nullable=False,
                                                 server_default="manual"))
    op.add_column("whatsapp_accounts", sa.Column("business_id", sa.String(length=64), nullable=True))
    op.add_column("whatsapp_accounts", sa.Column("token_expires_at", sa.DateTime(), nullable=True))
    op.add_column("whatsapp_accounts", sa.Column("pin_secret", sa.Text(), nullable=True))
    op.add_column("whatsapp_accounts", sa.Column("onboarding", sa.JSON(), nullable=False, server_default="{}"))
    op.create_index("uq_whatsapp_accounts_platform_phone", "whatsapp_accounts", ["phone_number_id"], unique=True,
                    postgresql_where=sa.text("connection_type <> 'manual'"))


def downgrade() -> None:
    op.drop_index("uq_whatsapp_accounts_platform_phone", table_name="whatsapp_accounts")
    for name in ("onboarding", "pin_secret", "token_expires_at", "business_id", "connection_type"):
        op.drop_column("whatsapp_accounts", name)
