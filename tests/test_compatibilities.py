"""配件与兼容性（产品关系）的契约测试。

锁定 docs/modules/2026-12-03-product-compatibility.md 的口径：
排序（requires → upgrade → compatible，再按产品 ID）、中文标签由服务端给出、
下架关联产品不返回、自指/重复/非法枚举的错误码，以及运营写接口的默认拒绝。
"""

from decimal import Decimal

from app.models.product import Product

ADMIN = {"X-Admin-Token": "test-admin-token"}
CREATE = "/api/v1/admin/product-compatibilities"


def read_url(product_id: int) -> str:
    return f"/api/v1/products/{product_id}/compatibilities"


async def _product(client, sku: str, name: str, price: str = "1000.00", **overrides) -> dict:
    payload = {
        "sku": sku,
        "slug": sku.lower(),
        "name": name,
        "description": f"{name} 的演示描述",
        "base_price": price,
        "currency": "CNY",
        "use_cases": ["教育"],
        "capabilities": ["Python SDK"],
        **overrides,
    }
    response = await client.post("/api/v1/products", json=payload, headers=ADMIN)
    assert response.status_code == 201, response.text
    return response.json()


async def _link(client, product_id: int, related_id: int, relation: str, note: str | None = None):
    body = {
        "product_id": product_id,
        "compatible_product_id": related_id,
        "relation": relation,
    }
    if note is not None:
        body["note"] = note
    response = await client.post(CREATE, json=body, headers=ADMIN)
    assert response.status_code == 201, response.text
    return response.json()


class TestReadContract:
    async def test_product_without_relations_returns_empty_list(self, client) -> None:
        product = await _product(client, "COMP-001", "无配套机器人")

        response = await client.get(read_url(product["id"]))

        assert response.status_code == 200
        body = response.json()
        assert body == {"product_id": product["id"], "product_name": product["name"], "items": []}
        assert response.headers["X-Trace-Id"]

    async def test_unknown_product_is_404_with_envelope(self, client) -> None:
        response = await client.get(read_url(999999))

        assert response.status_code == 404
        body = response.json()
        assert body["data"] is None
        assert body["error"]["code"] == "PRODUCT_NOT_FOUND"
        assert body["trace_id"]

    async def test_ordering_and_labels_are_server_decided(self, client) -> None:
        base = await _product(client, "COMP-100", "主机甲", "1000.00")
        plain = await _product(client, "COMP-101", "兼容件", "200.00")
        upgrade = await _product(client, "COMP-102", "升级件", "300.00")
        required = await _product(client, "COMP-103", "必需件", "400.00")

        # 故意按「普通→升级→必需」的顺序登记，验证返回顺序由服务端而非插入顺序决定。
        await _link(client, base["id"], plain["id"], "compatible", "同场景可替换")
        await _link(client, base["id"], upgrade["id"], "upgrade")
        await _link(client, base["id"], required["id"], "requires")

        body = (await client.get(read_url(base["id"]))).json()
        items = body["items"]

        assert [item["relation"] for item in items] == ["requires", "upgrade", "compatible"]
        assert [item["relation_label"] for item in items] == ["必需配件", "升级选项", "兼容"]
        assert [item["compatible_product"]["sku"] for item in items] == [
            "COMP-103",
            "COMP-102",
            "COMP-101",
        ]

        first = items[0]
        assert set(first) == {"id", "relation", "relation_label", "note", "compatible_product"}
        assert first["note"] is None
        # 金额为两位小数字符串，前端不做二次舍入。
        assert Decimal(first["compatible_product"]["base_price"]) == Decimal("400.00")
        assert first["compatible_product"]["currency"] == "CNY"
        assert "description" not in first["compatible_product"]
        assert "specs" not in first["compatible_product"]

    async def test_inactive_related_product_is_hidden(self, client, session_factory) -> None:
        base = await _product(client, "COMP-200", "主机乙")
        related = await _product(client, "COMP-201", "待下架配件")
        await _link(client, base["id"], related["id"], "compatible")

        async with session_factory() as session:
            product = await session.get(Product, related["id"])
            product.is_active = False
            await session.commit()

        body = (await client.get(read_url(base["id"]))).json()
        assert body["items"] == []

    async def test_repeated_reads_are_byte_identical(self, client) -> None:
        base = await _product(client, "COMP-300", "主机丙")
        for index in range(3):
            related = await _product(client, f"COMP-30{index + 1}", f"配件{index}")
            await _link(client, base["id"], related["id"], "compatible")

        first = await client.get(read_url(base["id"]))
        second = await client.get(read_url(base["id"]))
        assert first.content == second.content


class TestAdminWrite:
    async def test_write_requires_admin_token(self, client) -> None:
        product = await _product(client, "COMP-400", "主机丁")
        related = await _product(client, "COMP-401", "配件丁")

        missing = await client.post(
            CREATE,
            json={
                "product_id": product["id"],
                "compatible_product_id": related["id"],
                "relation": "compatible",
            },
        )
        wrong = await client.post(
            CREATE,
            json={
                "product_id": product["id"],
                "compatible_product_id": related["id"],
                "relation": "compatible",
            },
            headers={"X-Admin-Token": "not-the-token"},
        )

        assert missing.status_code == 401
        assert missing.json()["error"]["code"] == "ADMIN_AUTH_INVALID"
        assert wrong.status_code == 401

    async def test_self_link_is_rejected(self, client) -> None:
        product = await _product(client, "COMP-500", "主机戊")

        response = await client.post(
            CREATE,
            json={
                "product_id": product["id"],
                "compatible_product_id": product["id"],
                "relation": "compatible",
            },
            headers=ADMIN,
        )

        assert response.status_code == 422
        assert response.json()["error"]["code"] == "COMPATIBILITY_SELF_LINK"

    async def test_missing_or_inactive_product_is_404(self, client) -> None:
        product = await _product(client, "COMP-600", "主机己")

        response = await client.post(
            CREATE,
            json={
                "product_id": product["id"],
                "compatible_product_id": 999999,
                "relation": "compatible",
            },
            headers=ADMIN,
        )

        assert response.status_code == 404
        assert response.json()["error"]["code"] == "PRODUCT_NOT_FOUND"

    async def test_duplicate_pair_is_conflict_even_with_new_relation(self, client) -> None:
        product = await _product(client, "COMP-700", "主机庚")
        related = await _product(client, "COMP-701", "配件庚")
        await _link(client, product["id"], related["id"], "compatible")

        same = await client.post(
            CREATE,
            json={
                "product_id": product["id"],
                "compatible_product_id": related["id"],
                "relation": "compatible",
            },
            headers=ADMIN,
        )
        other_relation = await client.post(
            CREATE,
            json={
                "product_id": product["id"],
                "compatible_product_id": related["id"],
                "relation": "upgrade",
            },
            headers=ADMIN,
        )

        assert same.status_code == 409
        assert same.json()["error"]["code"] == "COMPATIBILITY_DUPLICATE"
        # 唯一约束按「产品对」裁决：换关系语义也必须先删除，避免一条关系两种含义。
        assert other_relation.status_code == 409

    async def test_invalid_relation_is_validation_error(self, client) -> None:
        product = await _product(client, "COMP-800", "主机辛")
        related = await _product(client, "COMP-801", "配件辛")

        response = await client.post(
            CREATE,
            json={
                "product_id": product["id"],
                "compatible_product_id": related["id"],
                "relation": "maybe",
            },
            headers=ADMIN,
        )

        assert response.status_code == 422
        body = response.json()
        assert body["error"]["code"] == "VALIDATION_ERROR"
        assert any("relation" in field["loc"] for field in body["error"]["fields"])

    async def test_create_then_delete(self, client) -> None:
        product = await _product(client, "COMP-900", "主机壬")
        related = await _product(client, "COMP-901", "配件壬")
        link = await _link(client, product["id"], related["id"], "upgrade", "升级路径")

        assert link["relation_label"] == "升级选项"
        assert (await client.get(read_url(product["id"]))).json()["items"][0]["note"] == "升级路径"

        deleted = await client.delete(f"{CREATE}/{link['id']}", headers=ADMIN)
        assert deleted.status_code == 204
        assert deleted.content == b""
        assert (await client.get(read_url(product["id"]))).json()["items"] == []

        again = await client.delete(f"{CREATE}/{link['id']}", headers=ADMIN)
        assert again.status_code == 404
        assert again.json()["error"]["code"] == "COMPATIBILITY_NOT_FOUND"
