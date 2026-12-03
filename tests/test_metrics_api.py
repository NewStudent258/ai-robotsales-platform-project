"""运营看板的契约与口径测试。

这些用例锁定 docs/modules/2026-12-02-ops-metrics.md 的口径：
同期群漏斗、比率/金额的量化位数、有效订单定义、窗口外数据不计入、
以及「模型声明的索引与迁移一致」。口径改动必须先改文档再改这里。
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import ClassVar
from uuid import uuid4

from sqlalchemy import inspect

from app.core.config import get_settings
from app.db.base import Base
from app.main import app
from app.models.commerce import Order, Quote
from app.models.conversation import Conversation
from app.services.metrics_service import MetricsService, money, rate

ADMIN = {"X-Admin-Token": "test-admin-token"}
ENDPOINT = "/api/v1/admin/metrics/overview"

PRODUCT = {
    "sku": "MET-100",
    "slug": "met-100",
    "name": "看板测试机器人",
    "description": "用于看板口径测试",
    "base_price": "1000.00",
    "currency": "CNY",
    "use_cases": ["仓储"],
}


async def _seed_product(client, **overrides) -> dict:
    payload = {**PRODUCT, **overrides}
    response = await client.post("/api/v1/products", json=payload, headers=ADMIN)
    assert response.status_code == 201, response.text
    return response.json()


async def _quote(client, product_id: int, quantity: int = 1) -> dict:
    response = await client.post(
        "/api/v1/quotes",
        json={
            "customer_name": "看板用户",
            "customer_email": "metrics@example.com",
            "items": [{"product_id": product_id, "quantity": quantity}],
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _order(client, quote: dict) -> dict:
    response = await client.post(
        "/api/v1/orders",
        params={"quote_id": quote["id"]},
        headers={
            "X-Quote-Token": quote["access_token"],
            "Idempotency-Key": f"metrics-order-{quote['id']}",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _confirm(client, quote: dict) -> None:
    response = await client.post(
        f"/api/v1/quotes/{quote['id']}/confirm",
        params={"version": quote["version"]},
        headers={"X-Quote-Token": quote["access_token"]},
    )
    assert response.status_code == 200, response.text


async def _conversation(session_factory, *, days_ago: int = 0, handoff: bool = False) -> None:
    async with session_factory() as session:
        session.add(
            Conversation(
                # 时间戳在 Windows 上的分辨率约 15ms，连续两次造数会撞上唯一约束；
                # 加随机后缀只为保证测试数据唯一，不改变任何被断言的口径。
                session_id=f"sess-{days_ago}-{handoff}-{uuid4().hex}",
                requirement={"scenario": "仓储"},
                handoff_required=handoff,
                created_at=datetime.now(timezone.utc) - timedelta(days=days_ago),
            )
        )
        await session.commit()


async def _backdate(session_factory, model, row_id: int, days_ago: int) -> None:
    """把事实的 created_at 移到窗口之外，验证窗口过滤真实生效。"""
    async with session_factory() as session:
        row = await session.get(model, row_id)
        row.created_at = datetime.now(timezone.utc) - timedelta(days=days_ago)
        await session.commit()


class TestFunnelContract:
    async def test_empty_window_returns_zeroed_shape(self, client) -> None:
        """空库不得除零，且 daily 必须铺满整个窗口。"""
        response = await client.get(ENDPOINT, params={"days": 30}, headers=ADMIN)
        assert response.status_code == 200, response.text
        body = response.json()

        assert [stage["stage"] for stage in body["funnel"]] == [
            "conversations",
            "quotes",
            "confirmed",
            "orders",
        ]
        assert [stage["count"] for stage in body["funnel"]] == [0, 0, 0, 0]
        assert body["funnel"][0]["conversion_from_previous"] is None
        assert [stage["conversion_from_previous"] for stage in body["funnel"][1:]] == [
            "0.0000",
            "0.0000",
            "0.0000",
        ]
        assert len(body["daily"]) == 30
        assert all(point["quotes"] == 0 for point in body["daily"])
        assert body["revenue"] == []
        assert body["top_products"] == []
        assert body["handoff_required_count"] == 0
        assert body["window"]["days"] == 30

    async def test_counts_follow_cohort_definition(self, client, session_factory) -> None:
        """会话 2 / 报价 2 / 确认 1 / 订单 1，逐层比率按服务端量化。"""
        product = await _seed_product(client)
        await _conversation(session_factory)
        await _conversation(session_factory)

        pending = await _quote(client, product["id"], quantity=1)
        confirmed = await _quote(client, product["id"], quantity=2)
        await _confirm(client, confirmed)
        await _order(client, confirmed)

        response = await client.get(ENDPOINT, params={"days": 30}, headers=ADMIN)
        body = response.json()
        stages = {stage["stage"]: stage for stage in body["funnel"]}

        assert stages["conversations"]["count"] == 2
        assert stages["quotes"]["count"] == 2
        assert stages["confirmed"]["count"] == 1
        assert stages["orders"]["count"] == 1
        # 1/2、1/2、1/1 均按 4 位小数输出。
        assert stages["quotes"]["conversion_from_previous"] == "1.0000"
        assert stages["confirmed"]["conversion_from_previous"] == "0.5000"
        assert stages["orders"]["conversion_from_previous"] == "1.0000"

        # 未确认的报价留在 PENDING_CONFIRMATION，状态分布按 count desc 排序。
        statuses = {row["status"]: row["count"] for row in body["quotes_by_status"]}
        assert statuses == {"PENDING_CONFIRMATION": 1, "ORDER_CREATED": 1}
        assert pending["status"] == "PENDING_CONFIRMATION"

    async def test_revenue_uses_order_facts_and_quote_currency(self, client) -> None:
        """成交额取订单事实，币种取关联报价，均值为金额除以笔数。"""
        product = await _seed_product(client)
        quote = await _quote(client, product["id"], quantity=3)
        await _confirm(client, quote)
        await _order(client, quote)

        body = (await client.get(ENDPOINT, headers=ADMIN)).json()
        revenue = body["revenue"]
        assert len(revenue) == 1
        assert revenue[0]["currency"] == "CNY"
        assert revenue[0]["gross_amount"] == "3000.00"
        assert revenue[0]["order_count"] == 1
        assert revenue[0]["average_order_value"] == "3000.00"

        top = body["top_products"][0]
        assert top["product_id"] == product["id"]
        assert top["quantity"] == 3
        assert top["amount"] == "3000.00"

    async def test_cancelled_order_excluded_from_revenue(self, client, session_factory) -> None:
        """被取消的订单仍计入漏斗（它确实发生过），但不计入成交额。"""
        product = await _seed_product(client)
        quote = await _quote(client, product["id"], quantity=1)
        await _confirm(client, quote)
        order = await _order(client, quote)

        transition = await client.post(
            f"/api/v1/orders/{order['id']}/transition",
            json={"to_status": "CANCELLED", "reason": "看板口径测试"},
            headers=ADMIN,
        )
        assert transition.status_code == 200, transition.text

        body = (await client.get(ENDPOINT, headers=ADMIN)).json()
        assert body["funnel"][3]["count"] == 1
        assert body["revenue"] == []
        assert {row["status"] for row in body["orders_by_status"]} == {"CANCELLED"}

    async def test_records_outside_window_are_ignored(self, client, session_factory) -> None:
        """窗口外的事实不进入任何计数，daily 长度仍等于请求天数。"""
        product = await _seed_product(client)
        quote = await _quote(client, product["id"])
        await _backdate(session_factory, Quote, quote["id"], days_ago=40)
        await _conversation(session_factory, days_ago=40)

        body = (await client.get(ENDPOINT, params={"days": 30}, headers=ADMIN)).json()
        assert [stage["count"] for stage in body["funnel"]] == [0, 0, 0, 0]
        assert body["top_products"] == []
        assert len(body["daily"]) == 30

        wider = (await client.get(ENDPOINT, params={"days": 90}, headers=ADMIN)).json()
        assert wider["funnel"][0]["count"] == 1
        assert wider["funnel"][1]["count"] == 1

    async def test_handoff_count(self, client, session_factory) -> None:
        await _conversation(session_factory)
        await _conversation(session_factory, handoff=True)
        body = (await client.get(ENDPOINT, headers=ADMIN)).json()
        assert body["handoff_required_count"] == 1

    async def test_daily_bucket_matches_creation_day(self, client) -> None:
        """今天的报价落在最后一个桶，且日期连续升序。"""
        product = await _seed_product(client)
        await _quote(client, product["id"])
        body = (await client.get(ENDPOINT, params={"days": 7}, headers=ADMIN)).json()
        assert len(body["daily"]) == 7
        dates = [point["date"] for point in body["daily"]]
        assert dates == sorted(dates)
        assert body["daily"][-1]["quotes"] == 1
        assert sum(point["quotes"] for point in body["daily"]) == 1


class TestMetricsAuthAndValidation:
    async def test_missing_token_is_rejected(self, client) -> None:
        response = await client.get(ENDPOINT)
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "ADMIN_AUTH_INVALID"

    async def test_wrong_token_is_rejected(self, client) -> None:
        response = await client.get(ENDPOINT, headers={"X-Admin-Token": "wrong"})
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "ADMIN_AUTH_INVALID"

    async def test_unconfigured_token_fails_closed(self, client, monkeypatch) -> None:
        """服务端未配置令牌时必须拒绝，而不是放行。"""
        settings = get_settings()
        monkeypatch.setattr(settings, "admin_api_token", None)
        response = await client.get(ENDPOINT, headers=ADMIN)
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "ADMIN_AUTH_REQUIRED"

    async def test_days_out_of_range_is_validation_error(self, client) -> None:
        """越界参数必须显式报错，不能静默截断成别的窗口。"""
        for days in (0, 91):
            response = await client.get(ENDPOINT, params={"days": days}, headers=ADMIN)
            assert response.status_code == 422
            assert response.json()["error"]["code"] == "VALIDATION_ERROR"

    async def test_trace_id_is_returned(self, client) -> None:
        response = await client.get(ENDPOINT, headers={**ADMIN, "X-Trace-Id": "metrics-trace-01"})
        assert response.status_code == 200
        assert response.headers["X-Trace-Id"] == "metrics-trace-01"
        assert response.json()["window"]["days"] == 30


class TestDeterministicHelpers:
    def test_rate_quantization_and_zero_denominator(self) -> None:
        assert rate(1, 3) == Decimal("0.3333")
        assert rate(2, 3) == Decimal("0.6667")
        assert rate(0, 0) == Decimal("0.0000")
        assert rate(5, 0) == Decimal("0.0000")

    def test_money_quantization_is_half_up(self) -> None:
        assert money("10.005") == Decimal("10.01")
        assert money(None) == Decimal("0.00")
        assert money(Decimal("1234.5")) == Decimal("1234.50")

    async def test_repeated_calls_are_byte_identical(self, client, session_factory) -> None:
        """同一份数据两次调用必须完全一致：排序键与量化都不能依赖字典/数据库顺序。"""
        cheap = await _seed_product(client, sku="MET-CHEAP", slug="met-cheap", base_price="1000.00")
        mid = await _seed_product(client, sku="MET-MID", slug="met-mid", base_price="3000.00")
        rich = await _seed_product(client, sku="MET-RICH", slug="met-rich", base_price="2000.00")
        await _quote(client, cheap["id"], quantity=1)  # 1000.00
        await _quote(client, rich["id"], quantity=2)  # 4000.00
        await _quote(client, mid["id"], quantity=1)  # 3000.00
        await _conversation(session_factory, handoff=True)

        first = (await client.get(ENDPOINT, headers=ADMIN)).json()
        second = (await client.get(ENDPOINT, headers=ADMIN)).json()
        assert first["funnel"] == second["funnel"]
        assert first["top_products"] == second["top_products"]
        assert first["quotes_by_status"] == second["quotes_by_status"]
        # TOP 产品按行金额降序：4000 > 3000 > 1000，与插入顺序无关。
        assert [item["amount"] for item in first["top_products"]] == [
            "4000.00",
            "3000.00",
            "1000.00",
        ]

    async def test_service_rejects_out_of_range_days(self, session_factory) -> None:
        """服务层同样拒绝越界窗口，避免绕过路由直接调用时口径漂移。"""
        async with session_factory() as session:
            service = MetricsService(session)
            for days in (0, 91):
                try:
                    await service.overview(days)
                except ValueError:
                    continue
                raise AssertionError(f"days={days} 应被拒绝")


class TestMetricIndexes:
    """索引是看板性能的契约：模型声明与迁移必须同名同表。"""

    EXPECTED: ClassVar[dict[str, str]] = {
        "quotes": "ix_quotes_created_at",
        "orders": "ix_orders_created_at",
        "conversations": "ix_conversations_created_at",
    }

    def test_models_declare_created_at_indexes(self) -> None:
        for table, index_name in self.EXPECTED.items():
            indexes = {index.name for index in Base.metadata.tables[table].indexes}
            assert index_name in indexes, f"{table} 缺少 {index_name}"

    async def test_created_at_index_is_usable_in_sqlite(self, session_factory) -> None:
        """内存库建表后，索引应真实存在于表上（而非只写在元数据里）。"""
        async with session_factory() as session:
            connection = await session.connection()

            def names(sync_connection, table: str) -> set[str]:
                return {index["name"] for index in inspect(sync_connection).get_indexes(table)}

            for table, index_name in self.EXPECTED.items():
                found = await connection.run_sync(names, table)
                assert index_name in found, f"{table} 上未创建 {index_name}"


def test_metrics_route_is_registered() -> None:
    """端点必须出现在 OpenAPI 契约里，否则文档与实现会各说各话。"""
    assert ENDPOINT in app.openapi()["paths"]


def test_order_and_quote_created_at_columns_exist() -> None:
    """索引建立在 created_at 上，列名漂移会让索引静默失效。"""
    assert "created_at" in Base.metadata.tables["quotes"].columns
    assert "created_at" in Base.metadata.tables["orders"].columns
    assert "created_at" in Base.metadata.tables["conversations"].columns
    assert Order.__tablename__ == "orders"
