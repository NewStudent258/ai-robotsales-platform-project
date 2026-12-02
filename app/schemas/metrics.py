"""运营看板的响应 Schema。

金额与比率一律用 `Decimal`，由 Pydantic 序列化为字符串，避免 JSON 浮点在
前端二次舍入后与后端口径不一致。口径定义见 docs/modules/2026-12-02-ops-metrics.md。
"""

from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, Field


class MetricsWindow(BaseModel):
    """统计窗口：按 UTC 自然日对齐，含今天，共 `days` 天。"""

    days: int
    start: datetime
    end: datetime


class FunnelStage(BaseModel):
    """同期群漏斗的一层：按实体 `created_at` 落在窗口内计数。"""

    stage: str
    label: str
    count: int
    # 首阶段没有上游分母，返回 null；其余为 4 位小数的字符串。
    conversion_from_previous: Decimal | None = None


class StatusCount(BaseModel):
    status: str
    count: int


class CurrencyRevenue(BaseModel):
    """按币种分组的有效订单金额。订单表不存币种，取自其关联报价。"""

    currency: str
    gross_amount: Decimal
    order_count: int
    average_order_value: Decimal


class DailyPoint(BaseModel):
    date: date
    conversations: int
    quotes: int
    orders: int


class TopProduct(BaseModel):
    product_id: int
    product_name: str
    quantity: int
    amount: Decimal


class MetricsOverview(BaseModel):
    window: MetricsWindow
    funnel: list[FunnelStage]
    quotes_by_status: list[StatusCount]
    orders_by_status: list[StatusCount]
    revenue: list[CurrencyRevenue]
    daily: list[DailyPoint]
    top_products: list[TopProduct] = Field(default_factory=list)
    handoff_required_count: int
    generated_at: datetime
