"""metrics created_at indexes

运营看板的时间窗查询（`WHERE created_at >= ?`）此前在三张表上都只能全表扫描。
本次为会话、报价、订单补充 created_at 索引，模型层同步用 __table_args__ 声明，
由 tests/test_metrics_api.py 断言模型与迁移的索引名一致。

Revision ID: 8f31c0d5a742
Revises: eedbdc10eaf7
Create Date: 2026-12-02 09:40:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "8f31c0d5a742"
down_revision: str | None = "eedbdc10eaf7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

INDEXES: tuple[tuple[str, str], ...] = (
    ("ix_quotes_created_at", "quotes"),
    ("ix_orders_created_at", "orders"),
    ("ix_conversations_created_at", "conversations"),
)


def upgrade() -> None:
    for name, table in INDEXES:
        op.create_index(name, table, ["created_at"], unique=False)


def downgrade() -> None:
    # 逆序删除，保持与创建相反的顺序，便于逐步回滚时定位。
    for name, table in reversed(INDEXES):
        op.drop_index(name, table_name=table)
