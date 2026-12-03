"""产品关系端点：公开只读 + 运营登记/撤销。

读端点与 `GET /products` 同级公开；写端点复用 `require_admin`，未配置令牌时默认拒绝。
关系不参与金额与订单状态，因此这里没有任何 `Idempotency-Key` 或状态机逻辑。
"""

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import require_admin
from app.db.session import get_db
from app.models.product import Product, ProductCompatibility
from app.schemas.compatibility import (
    CompatibilityCreate,
    CompatibilityList,
    CompatibilityRead,
    CompatibleProduct,
)
from app.services.compatibility_service import CompatibilityService, relation_label

router = APIRouter(tags=["compatibilities"])


def _read(link: ProductCompatibility, related: Product) -> CompatibilityRead:
    return CompatibilityRead(
        id=link.id,
        relation=link.relation,
        relation_label=relation_label(link.relation),
        note=link.note,
        compatible_product=CompatibleProduct.model_validate(related),
    )


@router.get("/products/{product_id}/compatibilities", response_model=CompatibilityList)
async def list_compatibilities(
    product_id: int, db: AsyncSession = Depends(get_db)
) -> CompatibilityList:
    """列出某产品的配套 / 必需 / 升级项。

    排序与过滤口径由服务层确定：`requires → upgrade → compatible`，同关系内按产品 ID 升序；
    关联产品下架后关系不再返回。
    """
    product, rows = await CompatibilityService(db).list_for_product(product_id)
    return CompatibilityList(
        product_id=product.id,
        product_name=product.name,
        items=[_read(link, related) for link, related in rows],
    )


@router.post(
    "/admin/product-compatibilities",
    response_model=CompatibilityRead,
    status_code=status.HTTP_201_CREATED,
)
async def create_compatibility(
    payload: CompatibilityCreate,
    db: AsyncSession = Depends(get_db),
    actor: str = Depends(require_admin),
) -> CompatibilityRead:
    """登记一条产品关系。

    高风险写操作（会改变客户看到的商品建议）与产品写入共用后台令牌；
    自指返回 422，重复登记由唯一约束裁决为 409。
    """
    link, related = await CompatibilityService(db).create(payload)
    return _read(link, related)


@router.delete(
    "/admin/product-compatibilities/{compatibility_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_compatibility(
    compatibility_id: int,
    db: AsyncSession = Depends(get_db),
    actor: str = Depends(require_admin),
) -> Response:
    """撤销一条产品关系。关系不是交易事实，物理删除、无需软删除标记。"""
    await CompatibilityService(db).delete(compatibility_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
