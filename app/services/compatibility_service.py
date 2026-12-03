"""产品关系的确定性服务。

本模块只做三件事：读取关系、登记关系、撤销关系。它不计算金额，也不改变产品与订单状态：
关系是**商品建议**，不是交易规则，正式金额始终由报价服务按目录价与规则库重算。

设计约束（与 ARCH §0 一致）：
- 关系是单跳、有向的：`product_id → compatible_product_id` 表达「A 搭配 / 需要 / 可升级到 B」；
- 同一对产品只能有一条关系（表上唯一约束），想换语义先删再建，避免一条关系两种含义；
- 列表顺序由服务端确定（`requires → upgrade → compatible`，再按产品 ID 升序），
  保证同一份数据多次请求逐字节一致；
- 关联产品下架后关系行保留但不再返回，避免页面出现无法加购的死链接。
"""

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.product import Product, ProductCompatibility
from app.schemas.compatibility import CompatibilityCreate

# 展示标签：服务端是唯一真源，前端不再维护映射表。
RELATION_LABELS: dict[str, str] = {
    "compatible": "兼容",
    "requires": "必需配件",
    "upgrade": "升级选项",
}

# 展示顺序即契约：先列「必须一起用」的，再列升级路径，最后是普通兼容。
RELATION_ORDER: dict[str, int] = {"requires": 0, "upgrade": 1, "compatible": 2}
_UNKNOWN_RELATION_ORDER = 99


def relation_label(relation: str) -> str:
    """未知关系回退为原值，避免为一条脏数据让整个列表 500。"""
    return RELATION_LABELS.get(relation, relation)


class CompatibilityService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_for_product(
        self, product_id: int
    ) -> tuple[Product, list[tuple[ProductCompatibility, Product]]]:
        """返回产品与其全部有效关系。

        发起方不存在时直接 404：返回空列表会把「产品不存在」和「没有配套」混为一谈，
        调用方与页面将无法区分是数据缺失还是产品失效。
        """
        product = await self.session.get(Product, product_id)
        if product is None:
            raise HTTPException(status_code=404, detail={"code": "PRODUCT_NOT_FOUND"})

        rows = (
            await self.session.execute(
                select(ProductCompatibility, Product)
                .join(Product, Product.id == ProductCompatibility.compatible_product_id)
                .where(
                    ProductCompatibility.product_id == product_id,
                    Product.is_active.is_(True),
                )
            )
        ).all()
        # 单个产品的关系量级是个位数到几十条，在服务层排序既保留可读性，
        # 也让 SQLite/MySQL 得到完全一致的顺序。
        ordered = sorted(
            rows,
            key=lambda row: (
                RELATION_ORDER.get(row[0].relation, _UNKNOWN_RELATION_ORDER),
                row[1].id,
            ),
        )
        return product, [(link, related) for link, related in ordered]

    async def create(self, payload: CompatibilityCreate) -> tuple[ProductCompatibility, Product]:
        if payload.product_id == payload.compatible_product_id:
            raise HTTPException(status_code=422, detail={"code": "COMPATIBILITY_SELF_LINK"})

        product_ids = {payload.product_id, payload.compatible_product_id}
        products = {
            product.id: product
            for product in await self.session.scalars(
                select(Product).where(Product.id.in_(product_ids), Product.is_active.is_(True))
            )
        }
        # 不区分是哪一侧缺失，避免通过错误码探测已下架商品。
        if len(products) != 2:
            raise HTTPException(status_code=404, detail={"code": "PRODUCT_NOT_FOUND"})

        link = ProductCompatibility(**payload.model_dump())
        self.session.add(link)
        try:
            await self.session.commit()
        except IntegrityError:
            # 唯一约束 (product_id, compatible_product_id) 是并发下的最终裁决者。
            await self.session.rollback()
            raise HTTPException(status_code=409, detail={"code": "COMPATIBILITY_DUPLICATE"})
        await self.session.refresh(link)
        return link, products[payload.compatible_product_id]

    async def delete(self, compatibility_id: int) -> None:
        link = await self.session.get(ProductCompatibility, compatibility_id)
        if link is None:
            raise HTTPException(status_code=404, detail={"code": "COMPATIBILITY_NOT_FOUND"})
        await self.session.delete(link)
        await self.session.commit()
