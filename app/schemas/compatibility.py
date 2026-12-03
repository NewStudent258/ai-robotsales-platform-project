"""产品关系（配套 / 必需 / 升级）的对外 Schema。

金额沿用目录价（`Decimal`，序列化为两位小数字符串），由服务端给出；
关系的中文标签也由服务端决定，前端不再维护第二份映射，避免前后端口径漂移。
字段级契约见 docs/modules/2026-12-03-product-compatibility.md。
"""

from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

# 关系枚举即存储值。新增取值需同步迁移数据、服务排序与前端文案。
Relation = Literal["compatible", "requires", "upgrade"]


class CompatibleProduct(BaseModel):
    """关联产品的目录摘要。

    刻意不含 `description` / `specs`：详情弹窗只展示选择所需的字段，
    更完整的信息回到目录详情，避免同一份产品事实出现两个展示口径。
    """

    model_config = ConfigDict(from_attributes=True)

    id: int
    sku: str
    name: str
    base_price: Decimal
    currency: str
    use_cases: list[str] = Field(default_factory=list)
    capabilities: list[str] = Field(default_factory=list)


class CompatibilityRead(BaseModel):
    """一条产品关系及其关联产品。"""

    id: int
    relation: Relation
    # 面向展示的中文标签，由服务端按枚举映射，前端直接渲染。
    relation_label: str
    note: str | None = None
    compatible_product: CompatibleProduct


class CompatibilityList(BaseModel):
    """某产品作为发起方的全部关系。"""

    product_id: int
    product_name: str
    items: list[CompatibilityRead] = Field(default_factory=list)


class CompatibilityCreate(BaseModel):
    """运营登记一条关系。"""

    model_config = ConfigDict(extra="forbid")

    product_id: int = Field(ge=1)
    compatible_product_id: int = Field(ge=1)
    relation: Relation = "compatible"
    note: str | None = Field(default=None, max_length=500)
