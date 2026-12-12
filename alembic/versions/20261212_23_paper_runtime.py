"""Preserve the paper account trading clock and daily risk state."""

import sqlalchemy as sa

from alembic import op

revision = "20261212_23"
down_revision = "20260713_22"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Local SQLite installations may already have applied the additive upgrade.
    columns = sa.inspect(op.get_bind()).get_columns("paper_accounts")
    if not any(column["name"] == "runtime_json" for column in columns):
        op.add_column("paper_accounts", sa.Column("runtime_json", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("paper_accounts", "runtime_json")
