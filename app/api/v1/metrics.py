"""运营看板只读端点。

数据来自已发生的事实（会话、报价、订单），由 `MetricsService` 确定性聚合；
本路由不提供任何写操作，也不接受客户端传入金额、状态或排序口径。
"""

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import require_admin
from app.db.session import get_db
from app.schemas.metrics import MetricsOverview
from app.services.metrics_service import DEFAULT_DAYS, MAX_DAYS, MIN_DAYS, MetricsService

router = APIRouter(prefix="/admin/metrics", tags=["metrics"])


@router.get("/overview", response_model=MetricsOverview)
async def metrics_overview(
    days: int = Query(
        default=DEFAULT_DAYS,
        ge=MIN_DAYS,
        le=MAX_DAYS,
        description="统计窗口天数，按 UTC 自然日对齐并包含今天。",
    ),
    db: AsyncSession = Depends(get_db),
    actor: str = Depends(require_admin),
) -> MetricsOverview:
    """窗口内的转化漏斗、状态分布、成交结构与趋势。

    越界参数由 Query 校验返回 422，而不是静默截断——截断会让调用方误以为自己
    拿到的是请求的窗口。`actor` 仅用于鉴权，看板不记录个人身份。
    """
    return await MetricsService(db).overview(days)
