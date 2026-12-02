# 2026-12-02 运营漏斗看板（ops-metrics）

## 1. 目标与非目标

### 目标

给运营/管理员一个**只读**的经营事实视图：把已经发生的事实（会话、报价、订单）聚合成一条可复算的漏斗，
并配套一个 `/ops` 页面。核心承诺是「同一份数据，任何时候算出来都一样」——所有比率与金额的舍入规则写在服务里，
不在页面里二次计算。

- 一个只读聚合端点 `GET /api/v1/admin/metrics/overview`；
- 一个运营看板页 `/ops`，含加载骨架、空态、错误态（带 `trace_id`）与重试；
- 为看板的时间窗查询补索引，并用查询计划证明它真的被用上；
- 顺手修掉页面加载的阻塞项（详见 §7）。

### 非目标

- 不做实时流式指标、埋点 SDK、任意维度下钻或自定义 SQL；
- 不做预测/估算（没有 ML、没有外推），只陈述窗口内已发生的事实；
- 不重算金额：成交额取自订单事实，报价行金额取自报价明细快照；
- 不做多租户隔离与用户级细粒度权限（当前仍是共享令牌，见 ARCH §7）；
- 不导出报表、不发通知。

## 2. 接口契约

### 2.1 端点

| 项 | 值 |
|---|---|
| 方法/路径 | `GET /api/v1/admin/metrics/overview` |
| 鉴权 | `X-Admin-Token`（与 `POST /products`、`POST /orders/{id}/transition` 同一凭证） |
| 查询参数 | `days`：整数，1..90，默认 30 |
| 成功响应 | 200，直接返回指标对象（与既有报价/订单端点一致，不额外包 `data`） |
| 追踪 | 响应头 `X-Trace-Id`；错误体沿用统一封套 |

窗口定义（**契约**）：窗口按 **UTC 自然日对齐**，含今天，共 `days` 天。
`window.start` = 今天 00:00:00Z 往前推 `days - 1` 天，`window.end` = 请求时刻。
这样 `daily` 的每个桶都完整覆盖一天，不会出现「首桶只有半天」导致的口径漂移。

### 2.2 字段

```jsonc
{
  "window": {"days": 30, "start": "2026-11-03T00:00:00Z", "end": "2026-12-02T02:11:00Z"},
  "funnel": [
    {"stage": "conversations", "label": "会话", "count": 12, "conversion_from_previous": null},
    {"stage": "quotes",        "label": "报价", "count": 9,  "conversion_from_previous": "0.7500"},
    {"stage": "confirmed",     "label": "确认", "count": 6,  "conversion_from_previous": "0.6667"},
    {"stage": "orders",        "label": "订单", "count": 5,  "conversion_from_previous": "0.8333"}
  ],
  "quotes_by_status": [{"status": "PENDING_CONFIRMATION", "count": 3}],
  "orders_by_status": [{"status": "CREATED", "count": 5}],
  "revenue": [
    {"currency": "CNY", "gross_amount": "9040.00", "order_count": 5, "average_order_value": "1808.00"}
  ],
  "daily": [{"date": "2026-11-03", "conversations": 0, "quotes": 2, "orders": 1}],
  "top_products": [
    {"product_id": 1, "product_name": "教育机器人套件", "quantity": 12, "amount": "12000.00"}
  ],
  "handoff_required_count": 2,
  "generated_at": "2026-12-02T02:11:00Z"
}
```

| 字段 | 类型 | 口径 |
|---|---|---|
| `window.days` | int | 回显请求参数 |
| `window.start` / `window.end` | ISO8601 UTC | 见 §2.1 |
| `funnel[].stage` | enum | `conversations` / `quotes` / `confirmed` / `orders`，顺序固定 |
| `funnel[].count` | int | **同期群口径**：按各实体的 `created_at` 落在窗口内计数 |
| `funnel[].conversion_from_previous` | decimal(4) \| null | 本阶段 ÷ 上一阶段；首阶段为 `null`；分母为 0 时 `0.0000` |
| `quotes_by_status[].status` | string | 窗口内报价的状态分布，`count desc, status asc` |
| `orders_by_status[].status` | string | 同上，订单侧 |
| `revenue[].gross_amount` | decimal(2) | 有效订单金额合计，**有效** = 状态不属于 `CANCELLED`/`FAILED`/`EXPIRED` |
| `revenue[].average_order_value` | decimal(2) | `gross_amount ÷ order_count`，四舍五入到分；`order_count = 0` 时不出该币种 |
| `revenue[].currency` | string | 取自订单关联报价的 `currency`（订单表本身不存币种，避免两处真源） |
| `daily[]` | 每项一天 | 长度恰为 `days`，UTC 日期升序，无数据补 0 |
| `top_products` | 列表，≤5 | 窗口内报价明细聚合，`amount desc, product_id asc`；`amount` 为**未扣折扣的行金额**，`product_name` 取该产品最近一条报价明细的快照名 |
| `handoff_required_count` | int | 窗口内创建、且 `handoff_required = true` 的会话数 |
| `generated_at` | ISO8601 UTC | 服务端生成时刻，便于页面提示「数据截至」 |

### 2.3 舍入与排序（确定性要求）

- 金额统一 `Decimal` + `ROUND_HALF_UP` 量化到 `0.01`，响应序列化为**字符串**（如 `"9040.00"`），不经过浮点。
- 比率量化到 `0.0001`，同样序列化为字符串；分母为 0 一律返回 `"0.0000"`，不抛异常、不返回 `NaN`。
- 所有列表都有显式排序键（见上表），同一份数据多次请求结果逐字节一致。
- 聚合在服务层完成，前端只做展示格式化，不做二次四舍五入。

## 3. 状态与错误码

本端点只读，不写库、不改变任何状态，因此没有自身状态机。错误全部来自鉴权与参数：

| HTTP | `error.code` | 触发条件 | `retryable` | `handoff_required` |
|---|---|---|---|---|
| 401 | `ADMIN_AUTH_INVALID` | 未带 `X-Admin-Token` 或与配置不符 | false | false |
| 403 | `ADMIN_AUTH_REQUIRED` | 服务端未配置 `ADMIN_API_TOKEN`（默认拒绝） | false | false |
| 422 | `VALIDATION_ERROR` | `days` 非整数或不在 1..90 | false | false |
| 500 | `INTERNAL_ERROR` | 聚合过程异常 | false | false |

`days` 越界时返回 422 而不是悄悄截断：截断会让调用方以为拿到的是自己请求的窗口。

## 4. 影响页面

| 页面 | 变化 |
|---|---|
| `/ops`（新增） | 运营看板：令牌门禁 → KPI 卡 → 漏斗条 → 30 日趋势 → 报价/订单状态分布 → TOP 产品表 |
| `/`、`/sales` | 页脚新增「运营看板」入口（不进入客户主导航）；字体加载改为非阻塞（见 §7） |
| 全部页面 | 静态资源带版本号、长缓存；文本响应默认 gzip |

## 5. 验收方式

1. 空库：`days=30` 返回 200，`funnel` 四个阶段 `count` 全 0、比率 `"0.0000"`，`daily` 长度 30 且全 0，`revenue` 为空数组，页面显示空态而非报错。
2. 造数后：手工核算「会话 2 / 报价 2 / 确认 1 / 订单 1」，接口逐字段一致；金额为 `"1000.00"` 级别的两位小数字符串。
3. 窗口外数据（把 `created_at` 改到 40 天前）：不进入任何计数。
4. 鉴权：无令牌 401、错令牌 401、服务端未配置令牌 403。
5. 参数：`days=0` 与 `days=91` 均 422。
6. 页面：键盘可完成「输入令牌 → 回车 → 看板渲染」，焦点态可见，趋势图有 `role="img"` 与文字替代说明。
7. 加载：`/static/styles.css` 在 `Accept-Encoding: gzip` 下体积显著下降，且带 `Cache-Control`；字体样式表不再阻塞首屏。

## 6. 测试计划

| 层次 | 用例 |
|---|---|
| 单元 | 空数据不除零；漏斗比率四舍五入到 4 位；金额量化到分；同一输入多次调用的输出顺序稳定 |
| 契约 | 字段集合与类型（金额为两位小数字符串、比率为四位小数字符串）；`X-Trace-Id` 存在；422/401/403 的错误码 |
| 窗口 | 窗口外记录不计入；`daily` 长度等于 `days` 且日期连续 |
| 数据 | 被取消/失败/过期订单不计入成交额；币种按报价币种分组；TOP 产品排序与截断 |
| 索引 | 模型声明的索引名与迁移一致（`quotes.created_at`、`orders.created_at`、`conversations.created_at`） |
| 前端 | `/ops` 可访问；`ops.js` 引用指标端点且不含 `innerHTML`；页面含骨架与错误态节点 |
| 加载 | gzip 生效、带版本号资源返回 `immutable` 缓存头、HTML 不再 `@import` 外部字体 |

## 7. 页面加载优化（本次一并交付）

| 改动 | 说明 | 预期收益 |
|---|---|---|
| 去掉 `@import` 外部字体 | `styles.css` 首行的 Google Fonts `@import` 会让 CSSOM 必须先等第三方响应，首屏渲染被一个跨域请求串行阻塞 | 首屏不再依赖第三方 RTT；字体样式表改为 `<link media="print" onload>` 非阻塞加载 + `preconnect` |
| 文本响应 gzip | 新增 `GZipMiddleware(1024)`，覆盖 HTML/CSS/JS/JSON | CSS/JS 体积下降约 70%~80%，弱网首屏明显受益 |
| 静态资源版本化 + 长缓存 | 服务端按文件 `mtime + size` 生成短哈希，把 HTML 里的 `/static/x.css` 重写为 `/static/x.css?v=<hash>`；带版本号的请求返回 `immutable` 长缓存，HTML 返回 `no-cache` 以便及时更新引用 | 二次访问走本地缓存，零请求 |
| 骨架屏 | 首页产品网格、销售页目录、看板均改为骨架占位 | 消除「白屏 → 突然出现」的跳变，感知更快 |

## 8. 索引优化

看板的三条主查询都是「按 `created_at` 取窗口内的行」，而这三张表此前**没有 `created_at` 索引**，
只能全表扫描后按时间过滤：

| 表 | 新增索引 | 支撑的查询 |
|---|---|---|
| `quotes` | `ix_quotes_created_at` | 漏斗中的报价/确认计数、状态分布、TOP 产品的时间窗 |
| `orders` | `ix_orders_created_at` | 漏斗中的订单计数、成交额窗口 |
| `conversations` | `ix_conversations_created_at` | 会话计数与转人工率 |

模型层用 `__table_args__` 显式声明索引，迁移脚本创建同名索引，二者由测试断言保持一致。

## 9. 实施结果

- 端点：`GET /api/v1/admin/metrics/overview`；Schema `app/schemas/metrics.py`，聚合 `app/services/metrics_service.py`（只读，无写操作），路由 `app/api/v1/metrics.py`。
- 页面：`/ops`（`frontend/ops.html` + `ops.css` + `ops.js`），令牌只驻留内存，全部节点用 `createElement/textContent` 构建。
- 迁移：`alembic/versions/8f31c0d5a742_metrics_created_at_indexes.py`（upgrade/downgrade 均在 SQLite 上验证通过）。
- 测试：`tests/test_metrics_api.py`（口径/契约/鉴权/窗口/索引）、`tests/test_asset_delivery.py`（gzip/缓存头/字体/骨架屏/看板页）。全量 `pytest` 173 passed。

### 加载实测（`gzip` 为 6 级压缩后的字节数）

| 资源 | 原始 | gzip | 降幅 |
|---|---:|---:|---:|
| `styles.css` | 14.2 KB | 4.5 KB | −68% |
| `sales.css` | 15.7 KB | 4.2 KB | −73% |
| `ops.css` | 7.6 KB | 2.5 KB | −67% |
| `app.js` | 16.8 KB | 5.1 KB | −69% |
| `sales.js` | 15.4 KB | 4.7 KB | −70% |
| `ops.js` | 8.8 KB | 3.3 KB | −63% |
| 合计 | 78.6 KB | 24.4 KB | **−69%** |

首页/销售页/看板页首屏各只有 2~3 个本地静态请求，且第二次访问起命中 `immutable` 长缓存；外部字体从「阻塞 CSSOM 的 `@import`」变为非阻塞加载。

### 索引实测（SQLite `EXPLAIN QUERY PLAN`）

| 查询 | 加索引前 | 加索引后 |
|---|---|---|
| `quotes WHERE created_at >= ?` | `SCAN quotes` | `SEARCH quotes USING INDEX ix_quotes_created_at` |
| `orders WHERE created_at >= ?` | `SCAN orders` | `SEARCH orders USING INDEX ix_orders_created_at` |
| `conversations WHERE created_at >= ?` | `SCAN conversations` | `SEARCH conversations USING INDEX ix_conversations_created_at` |

### 已知取舍

- 聚合采用「窗口内取行 + 服务层计算」，使 SQLite/MySQL 得到完全一致的口径与舍入；行数增长后应改为 SQL 侧聚合或物化视图，`days` 上限 90 是当前的护栏。
- 订单表不存币种，成交额币种来自关联报价；若未来订单支持多币种结算，需要把币种固化到订单事实，届时本口径要同步升级。
