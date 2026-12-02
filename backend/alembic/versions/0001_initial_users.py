"""Baseline matching existing users table

Revision ID: 0001_initial_users
Revises:
Create Date: 2026-12-01
"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0001_initial_users"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    user_role_enum = postgresql.ENUM(
        "ADMIN", "DEVELOPER", name="user_role_enum", create_type=False
    )
    user_role_enum.create(op.get_bind(), checkfirst=True)
    op.execute(sa.text("CREATE SEQUENCE IF NOT EXISTS users_id_seq AS integer START WITH 1 INCREMENT BY 1"))

    op.create_table(
        "users",
        sa.Column(
            "id",
            sa.Integer(),
            server_default=sa.text("nextval('users_id_seq'::regclass)"),
            nullable=False,
        ),
        sa.Column("username", sa.String(length=50), nullable=False),
        sa.Column("email", sa.String(length=100), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column("role", user_role_enum, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="users_pkey"),
    )
    op.execute(sa.text("ALTER SEQUENCE users_id_seq OWNED BY users.id"))
    op.create_index("ix_users_id", "users", ["id"], unique=False)
    op.create_index("ix_users_username", "users", ["username"], unique=True)
    op.create_index("ix_users_email", "users", ["email"], unique=True)


def downgrade() -> None:
    raise NotImplementedError(
        "Baseline revision 0001_initial_users cannot be downgraded to preserve users and user_role_enum."
    )
