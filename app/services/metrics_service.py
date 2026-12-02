"""运营漏斗指标聚合（只读）。

ARCH.md §1 要求「金额与状态由确定性服务决定」，看板同样遵守：口径、舍入与排序
只在这里定义一次，页面只做展示。全部查询为读操作，不写库、不改变任何业务状态，
因此可以在任意时刻重复调用，且同一份数据得到逐字节一致的结果。
"""

from collections import Counter
from collections.abc import Iterable
from datetime import date, datetime, time, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.commerce import Order, Quote, QuoteItem
from app.models.conversation import Conversation
from app.schemas.metrics import (
    CurrencyRevenue,
    DailyPoint,
    FunnelStage,
    MetricsOverview,
    MetricsWindow,
    StatusCount,
    TopProduct,
)

DEFAULT_DAYS = 30
MIN_DAYS = 1
MAX_DAYS = 90
TOP_PRODUCT_LIMIT = 5

# 「有效订单」= 尚未被取消/失败/过期的订单。退款与部分退货不在当前模型内。
INVALID_ORDER_STATUSES = {"CANCELLED", "FAILED", "EXPIRED"}
# 已确认报价包含已建单状态：ORDER_CREATED 表示订单已生成（见 ARCH §0）。
CONFIRMED_QUOTE_STATUSES = {"CONFIRMED", "ORDER_CREATED"}

MONEY = Decimal("0.01")
RATE = Decimal("0.0001")

# 漏斗顺序即契约，页面按此顺序渲染，不允许前端重排。
FUNNEL_LABELS: tuple[tuple[str, str], ...] = (
    ("conversations", "会话"),
    ("quotes", "报价"),
    ("confirmed", "确认"),
    ("orders", "订单"),
)


def money(value: object) -> Decimal:
    """金额量化到分（ROUND_HALF_UP），不接受浮点误差扩散。"""
    return Decimal(str(value or 0)).quantize(MONEY, rounding=ROUND_HALF_UP)


def rate(numerator: int, denominator: int) -> Decimal:
    """比率量化到 4 位小数；分母为 0 返回 0.0000，不抛错、不产生 NaN。"""
    if not denominator:
        return Decimal("0").quantize(RATE)
    return (Decimal(numerator) / Decimal(denominator)).quantize(RATE, rounding=ROUND_HALF_UP)


def as_utc(value: datetime) -> datetime:
    """SQLite/MySQL 读回的 datetime 可能不带时区；项目内一律按 UTC 存储。"""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def window_start(now: datetime, days: int) -> datetime:
    """窗口按 UTC 自然日对齐，含今天，共 `days` 天。

    对齐到自然日而非「now - days」是为了让 `daily` 的每个桶都完整覆盖一天，
    否则首桶只有半天，趋势图会系统性低估第一天。
    """
    today = as_utc(now).date()
    return datetime.combine(today - timedelta(days=days - 1), time.min, tzinfo=timezone.utc)


def _status_counts(values: Iterable[str]) -> list[StatusCount]:
    counter = Counter(values)
    return [
        StatusCount(status=status, count=count)
        for status, count in sorted(counter.items(), key=lambda item: (-item[1], item[0]))
    ]


class MetricsService:
    """窗口内会话/报价/订单的聚合。只读，无副作用。"""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def overview(self, days: int, *, now: datetime | None = None) -> MetricsOverview:
        if not MIN_DAYS <= days <= MAX_DAYS:
            raise ValueError(f"days must be within {MIN_DAYS}..{MAX_DAYS}")

        generated_at = as_utc(now or datetime.now(timezone.utc))
        start = window_start(generated_at, days)

        conversations = (
            await self.session.execute(
                select(Conversation.created_at, Conversation.handoff_required).where(
                    Conversation.created_at >= start
                )
            )
        ).all()
        quotes = (
            await self.session.execute(
                select(Quote.created_at, Quote.status).where(Quote.created_at >= start)
            )
        ).all()
        # 订单表不存币种：币种取自其关联报价，避免同一事实存在两处真源。
        orders = (
            await self.session.execute(
                select(Order.created_at, Order.status, Order.total, Quote.currency)
                .join(Quote, Quote.id == Order.quote_id)
                .where(Order.created_at >= start)
            )
        ).all()
        items = (
            await self.session.execute(
                select(
                    QuoteItem.quote_id,
                    QuoteItem.product_id,
                    QuoteItem.product_name,
                    QuoteItem.quantity,
                    QuoteItem.line_total,
                )
                .join(Quote, Quote.id == QuoteItem.quote_id)
                .where(Quote.created_at >= start)
                .order_by(QuoteItem.quote_id.asc(), QuoteItem.id.asc())
            )
        ).all()

        return MetricsOverview(
            window=MetricsWindow(days=days, start=start, end=generated_at),
            funnel=self._funnel(conversations, quotes, orders),
            quotes_by_status=_status_counts(row.status for row in quotes),
            orders_by_status=_status_counts(row.status for row in orders),
            revenue=self._revenue(orders),
            daily=self._daily(start, days, conversations, quotes, orders),
            top_products=self._top_products(items),
            handoff_required_count=sum(1 for row in conversations if row.handoff_required),
            generated_at=generated_at,
        )

    def _funnel(self, conversations: list, quotes: list, orders: list) -> list[FunnelStage]:
        counts = {
            "conversations": len(conversations),
            "quotes": len(quotes),
            "confirmed": sum(1 for row in quotes if row.status in CONFIRMED_QUOTE_STATUSES),
            "orders": len(orders),
        }
        stages: list[FunnelStage] = []
        previous: int | None = None
        for stage, label in FUNNEL_LABELS:
            count = counts[stage]
            stages.append(
                FunnelStage(
                    stage=stage,
                    label=label,
                    count=count,
                    conversion_from_previous=None if previous is None else rate(count, previous),
                )
            )
            previous = count
        return stages

    def _revenue(self, orders: list) -> list[CurrencyRevenue]:
        totals: dict[str, tuple[Decimal, int]] = {}
        for row in orders:
            if row.status in INVALID_ORDER_STATUSES:
                continue
            amount, count = totals.get(row.currency, (Decimal("0"), 0))
            totals[row.currency] = (amount + Decimal(row.total or 0), count + 1)
        return [
            CurrencyRevenue(
                currency=currency,
                gross_amount=money(amount),
                order_count=count,
                average_order_value=money(amount / count) if count else money(0),
            )
            for currency, (amount, count) in sorted(
                totals.items(), key=lambda item: (-money(item[1][0]), item[0])
            )
        ]

    def _daily(
        self, start: datetime, days: int, conversations: list, quotes: list, orders: list
    ) -> list[DailyPoint]:
        buckets: dict[date, list[int]] = {
            (start + timedelta(days=offset)).date(): [0, 0, 0] for offset in range(days)
        }
        for column, rows in enumerate((conversations, quotes, orders)):
            for row in rows:
                bucket = buckets.get(as_utc(row.created_at).date())
                if bucket is not None:
                    bucket[column] += 1
        return [
            DailyPoint(date=day, conversations=counts[0], quotes=counts[1], orders=counts[2])
            for day, counts in sorted(buckets.items())
        ]

    def _top_products(self, items: list) -> list[TopProduct]:
        totals: dict[int, tuple[str, int, Decimal]] = {}
        # 行按 quote_id 升序遍历，产品名取该产品最近一条报价明细的快照名。
        for row in items:
            _, quantity, amount = totals.get(row.product_id, (row.product_name, 0, Decimal("0")))
            totals[row.product_id] = (
                row.product_name,
                quantity + int(row.quantity or 0),
                amount + Decimal(row.line_total or 0),
            )
        ranked = sorted(totals.items(), key=lambda item: (-money(item[1][2]), item[0]))
        return [
            TopProduct(
                product_id=product_id,
                product_name=name,
                quantity=quantity,
                amount=money(amount),
            )
            for product_id, (name, quantity, amount) in ranked[:TOP_PRODUCT_LIMIT]
        ]
