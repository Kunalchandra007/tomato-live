"""Constrain user roles and lifecycle states at the database boundary."""

from alembic import op

revision = "b517a227b411"
down_revision = "ac27b6fae47f"

checks = [
    ("users", "valid_role", "role in ('customer','restaurant','rider','admin')"),
    ("orders", "valid_payment", "payment_status in ('PENDING','PAID','REFUND_REQUIRED')"),
    (
        "orders",
        "valid_status",
        "status in ('PLACED','ACCEPTED','READY','PICKED_UP','DELIVERED','CANCELLED')",
    ),
    ("offers", "valid_offer", "status in ('PENDING','ACCEPTED','EXPIRED','CANCELLED')"),
]


def upgrade():
    for table, name, condition in checks:
        op.create_check_constraint(name, table, condition)


def downgrade():
    for table, name, _ in reversed(checks):
        op.drop_constraint(name, table, type_="check")
