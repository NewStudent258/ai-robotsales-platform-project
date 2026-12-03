# 2026-12-03 配件与兼容性配置（product-compatibility）

## 1. 目标与非目标

### 目标

把 `product_compatibilities` 表从「只有模型、没有契约」变成一条可验收的商品关系能力：
客户在销售页打开产品详情时，能看到**这款机器人可以搭配 / 需要 / 可以升级到什么**，
并且能一键把配套产品加入报价单；运营侧有受控的登记与撤销入口。

- 一个只读端点 `GET /api/v1/products/{product_id}/compatibilities`；
- 两个运营端点 `POST/DELETE /api/v1/admin/product-compatibilities`（`X-Admin-Token`，默认拒绝）；
- 销售页产品详情新增「配套与兼容」区块：加载态、空态、失败重试、加入报价单；
- 种子脚本补齐演示关系，使功能在演示环境可见；
- 记录本次的页面加载优化（HTML 条件请求 304）与查询计划验证。

### 非目标

- 不做成套配置器（BOM 展开、组合价、必选/可选校验的强制拦截）——**关系只用于展示与选品引导**，
  正式金额仍由 `/quotes` 一次算清，客户端不做任何加法；
- 不做多级依赖闭包（A→B→C 的自动展开）与环检测，单跳关系即可满足当前展示；
- 不做兼容性的「硬校验」：把不兼容产品放进同一张报价单**不会**被拒绝，
  因为兼容是商品建议而非交易规则（若未来要拦截，需先在 ARCH 定义报价资格规则）；
- 不做批量导入、排序权重、生效窗口与审批流；
- 不做写 API 的幂等键（与既有 `POST /products` 一致，运营写操作以令牌 + 唯一约束兜底）。

## 2. 接口契约

### 2.1 只读：列出某产品的配套项

| 项 | 值 |
|---|---|
| 方法/路径 | `GET /api/v1/products/{product_id}/compatibilities` |
| 鉴权 | 无（与 `GET /products` 同级，商品目录本来就是公开事实） |
| 成功响应 | 200，`CompatibilityList` |
| 追踪 | 响应头 `X-Trace-Id`；错误沿用统一封套 |

```jsonc
{
  "product_id": 1,
  "product_name": "Edu Vision 教育机器人",
  "items": [
    {
      "id": 3,
      "relation": "requires",
      "relation_label": "必需配件",
      "note": "货架异常需巡检终端到场复核",
      "compatible_product": {
        "id": 6,
        "sku": "RB-PAT-006",
        "name": "Patrol Scout S 室内巡检机器人",
        "base_price": "26800.00",
        "currency": "CNY",
        "use_cases": ["巡检", "园区"],
        "capabilities": ["自主导航", "异常记录", "远程监控"]
      }
    }
  ]
}
```

| 字段 | 类型 | 口径 |
|---|---|---|
| `product_id` / `product_name` | int / string | 回显被查询的产品；产品不存在时 404，不返回空壳 |
| `items[].id` | int | 关系行主键，删除时使用 |
| `items[].relation` | enum | `compatible` / `requires` / `upgrade`，存储值即枚举值 |
| `items[].relation_label` | string | 面向展示的中文标签，由**服务端**决定，前端不再维护映射 |
| `items[].note` | string \| null | 运营备注，纯展示，不参与任何计算 |
| `items[].compatible_product` | object | 关联产品的目录快照字段；**不包含** `description`/`specs`，详情页点击跳目录详情 |
| `items[].compatible_product.base_price` | decimal(2) 字符串 | 目录价（未含规则折扣），仅供展示与加购参考 |

**排序（契约）**：先按 `relation` 的展示优先级 `requires → upgrade → compatible`，
再按 `compatible_product.id` 升序。同一份数据多次请求逐字节一致；空关系返回 `items: []`。

**过滤（契约）**：只返回**发起方存在**且**关联方 `is_active = true`** 的关系。
下架产品的关系仍留在库中（便于恢复），但不进入任何响应——否则销售页会显示无法加购的死链接。

### 2.2 运营：登记一条关系

| 项 | 值 |
|---|---|
| 方法/路径 | `POST /api/v1/admin/product-compatibilities` |
| 鉴权 | `X-Admin-Token`（与 `POST /products`、订单状态迁移、看板同一凭证） |
| 请求体 | `{product_id, compatible_product_id, relation?, note?}`（`extra="forbid"`） |
| 成功响应 | 201，返回单条 `CompatibilityRead`（字段同 `items[]`，不含外层 `product_id`/`product_name`） |

- `relation` 缺省 `compatible`；取值必须是三个枚举之一，否则 422 `VALIDATION_ERROR`（带 `error.fields`）；
- `note` 最长 500 字符，可空；
- 两侧产品都必须存在且 `is_active = true`，否则 404 `PRODUCT_NOT_FOUND`（不区分哪一侧，避免探测下架商品）；
- 自指（`product_id == compatible_product_id`）返回 422 `COMPATIBILITY_SELF_LINK`；
- 同一对产品**只能有一条关系**（表上有 `UniqueConstraint(product_id, compatible_product_id)`），
  重复登记返回 409 `COMPATIBILITY_DUPLICATE`；想换关系语义先删除再重建，避免「一条关系两种含义」。

### 2.3 运营：撤销一条关系

| 项 | 值 |
|---|---|
| 方法/路径 | `DELETE /api/v1/admin/product-compatibilities/{compatibility_id}` |
| 鉴权 | `X-Admin-Token` |
| 成功响应 | 204，无响应体 |
| 不存在 | 404 `COMPATIBILITY_NOT_FOUND` |

删除是物理删除：关系不是交易事实，不参与审计链，不留软删除标记（与 `product_compatibilities` 的定位一致）。

## 3. 状态与错误码

关系本身没有状态机（没有 `ACTIVE/DRAFT`），只有「存在 / 不存在」；产品上下架通过 `products.is_active` 表达。

| HTTP | `error.code` | 触发条件 | `retryable` | `handoff_required` |
|---|---|---|---|---|
| 401 | `ADMIN_AUTH_INVALID` | 写接口未带令牌或令牌错误 | false | false |
| 403 | `ADMIN_AUTH_REQUIRED` | 服务端未配置 `ADMIN_API_TOKEN`（默认拒绝） | false | false |
| 404 | `PRODUCT_NOT_FOUND` | 被查询产品不存在；或登记时任一侧产品不存在/已下架 | false | false |
| 404 | `COMPATIBILITY_NOT_FOUND` | 删除的关系行不存在 | false | false |
| 409 | `COMPATIBILITY_DUPLICATE` | 同一对产品重复登记（含并发写入被唯一约束裁决） | false | false |
| 422 | `COMPATIBILITY_SELF_LINK` | 产品与自己建立关系 | false | false |
| 422 | `VALIDATION_ERROR` | `relation` 不在枚举内、`note` 超长、字段缺失、多余字段 | false | false |
| 500 | `INTERNAL_ERROR` | 未预期异常 | false | false |

新增错误码都补进 `DEFAULT_MESSAGES`，因此不会退化成「请求失败。」这类无信息文案。

## 4. 影响页面

| 页面 | 变化 |
|---|---|
| `/sales` | 产品详情弹窗新增「配套与兼容」区块：加载骨架文案 → 关系列表（中文标签 + 备注 + 目录价 + 加入报价单）→ 空态/失败重试；加入后按钮就地反馈「已加入」并通过 `role="status"` 朗读 |
| `/sales`（可访问性） | 全局 `:focus-visible` 焦点环；关系标签用颜色 + 文字双编码，不只靠颜色传达含义 |
| `/`、`/ops` | 无功能变化，仅共享 HTML 条件请求（304）与既有缓存策略 |

加购仍然只写入浏览器 `localStorage` 的选品清单（产品 ID + 数量），**不在前端做金额加法**：
详情里的价格是目录价展示，正式金额以 `POST /api/v1/quotes` 返回为准。

## 5. 验收方式

1. 空数据：`GET /products/{id}/compatibilities` 返回 200、`items: []`，详情弹窗显示空态而不是报错。
2. 有数据：种子脚本后，打开「Edu Vision 教育机器人」详情，能看到两条关系，标签分别是「兼容」「升级选项」；
   点「加入」后报价单数量 +1，且询价时服务端只按所选产品重新计价。
3. 过滤：把关联产品 `is_active` 置 false（或直接调用下架逻辑外的 DB 更新），该关系从响应中消失。
4. 鉴权：无令牌 403（未配置场景由既有契约测试覆盖）、错令牌 401；无令牌无法写。
5. 校验：自指 422、重复 409、非法 `relation` 422 且 `error.fields` 指向 `relation`。
6. 删除：`DELETE` 返回 204，再查该产品关系已少一条；删除不存在 ID 返回 404。
7. 一致性：`items` 排序为 `requires → upgrade → compatible`，同关系内按产品 ID 升序；重复请求逐字节一致。
8. 加载：`GET /` 带 `If-None-Match` 返回 304 与空体；换页面 ETag 不同；`GET` 不带条件仍返回 200 与完整 HTML。

## 6. 测试计划

| 层次 | 用例 |
|---|---|
| 单元 | 排序优先级；`relation_label` 映射；下架过滤；自指拒绝；重复冲突映射为 409 |
| 契约 | 响应字段集合与类型（金额为两位小数串）；`X-Trace-Id` 存在；401/404/409/422 错误码与封套 |
| 数据 | 关系行落库；删除后消失；同一对产品不同 `relation` 仍 409（唯一约束按产品对） |
| 前端 | `sales.js` 引用兼容性端点、含加载/空态/失败分支、无 `innerHTML`；`sales.css` 含关系标签与焦点态 |
| 加载 | HTML ETag 生成、304 空体、不同页面 ETag 不同、无条件下仍 200 |
| 索引 | 只读查询使用 `ix_product_compatibilities_product_id`（`EXPLAIN QUERY PLAN` 记录在 §9） |

## 7. 页面加载优化（本次一并交付）

| 改动 | 说明 | 预期收益 |
|---|---|---|
| HTML 条件请求（ETag + 304） | 页面 HTML 由服务端渲染并带内容指纹 `ETag`；浏览器二次访问用 `If-None-Match` 回传，命中即返回 **304 空体** | `no-cache` 策略下 HTML 每次都要回源校验，改前回的是整页（约 8.9 KB，gzip 后约 2.6 KB），改后是一次不含体的 304；三个页面共享同一中间件，成本是一次哈希（已按 mtime 缓存） |

不做的事：不引入打包器、不加 Service Worker、不改静态资源现有的 `immutable` 长缓存策略——
它们在 `2026-12-02` 已经交付并有回归用例，重复优化只会增加缓存层次。

## 8. 页面美化（本次一并交付）

- 详情弹窗新增「配套与兼容」小区块：小标题 + 计数徽标，关系行以「标签 / 名称 / 备注 / 价格 / 加入」五段式排布，
  与既有 `detail-specs` 的网格保持同一密度与分隔线语言；
- 关系标签用两套颜色（必需 = 橙色系，兼容/升级 = 绿色系）+ 文字标签，色弱用户仍可区分；
- 加入按钮沿用 `.sales-button` 的紧凑尺寸，悬停/聚焦/已加入三态清晰，`aria-label` 带上产品名；
- 全局补 `:focus-visible` 焦点环（键盘用户此前只有浏览器默认虚线框）；
- 窄屏（≤650px）关系行改为纵向堆叠，价格与按钮不换行溢出。

## 9. 实施结果

### 端点与代码

| 层 | 文件 |
|---|---|
| Schema | `app/schemas/compatibility.py`（`Relation` 枚举、`CompatibilityList/Read/Create`） |
| 服务 | `app/services/compatibility_service.py`（关系排序、下架过滤、自指/重复裁决） |
| 路由 | `app/api/v1/compatibilities.py`（公开只读 + `require_admin` 写接口） |
| 错误文案 | `app/core/errors.py` 新增 `COMPATIBILITY_NOT_FOUND` / `_SELF_LINK` / `_DUPLICATE` |
| 页面 | `frontend/sales.js`（`compatibilitySection` / `loadCompatibilities` / `compatibilityRow`）、`frontend/sales.css` |
| 种子 | `scripts/seed_products.py` 新增 6 条演示关系，重复执行返回 `0 compatibilities` |

**不需要新迁移**：`product_compatibilities` 及其两个外键索引在初始迁移 `9336ebdc3898` 中已存在，
模型与迁移一致；本次只补服务与端点。`alembic upgrade head` 在 SQLite 上完整跑通（head `8f31c0d5a742`）。

### 测试结果

- `pytest -q`：**190 passed**（新增 11 条兼容性用例 + 5 条 HTML 条件请求用例 + 1 条前端契约用例）；
- `ruff check .`：All checks passed；
- `ruff format --check .`：70 files already formatted；
- 顺带修复一个**既有偶发失败**：`tests/test_metrics_api.py` 用 `datetime.timestamp()` 造会话 ID，
  Windows 时钟精度约 15ms，连续两次造数会撞 `session_id` 唯一约束。改为随机后缀，
  被断言的口径（会话 2 / 报价 2 / 确认 1 / 订单 1）一字未改。

### 加载实测（httpx ASGI 传输，gzip 为压缩后字节）

| 页面 | HTML | gzip | 二次访问 |
|---|---:|---:|---|
| `/` | 8 986 B | 3 308 B | 304，0 B |
| `/sales` | 8 905 B | 3 110 B | 304，0 B |
| `/ops` | 6 449 B | 2 245 B | 304，0 B |

### 索引实测（SQLite `EXPLAIN QUERY PLAN`）

| 查询 | 计划 |
|---|---|
| `product_compatibilities WHERE product_id = ?` | `SEARCH ... USING INDEX ix_product_compatibilities_product_id (product_id=?)` |
| 关联产品 JOIN | `SEARCH pc USING COVERING INDEX sqlite_autoindex_product_compatibilities_1` + `SEARCH p USING INTEGER PRIMARY KEY` |

### 已知取舍

- 关系是**有向单跳**：A→B 不会自动反查为 B→A。要做「双向兼容」需运营登记两条，
  或后续在服务层定义对称语义；当前选择显式登记，避免把方向猜错。
- 列表在服务层排序而不是 SQL 排序：单个产品的关系量级很小（个位数到几十条），
  换来 SQLite/MySQL 完全一致且可读的契约；若关系量级上万需改为 SQL 侧排序并加复合索引。
- 关系不参与报价资格校验：把不兼容产品放进同一张报价单不会被拒绝。
  这是刻意的边界（见 §1 非目标），若未来要拦截，必须先定义报价资格规则。
- 详情页的「加入」以销售页已加载的目录（`page_size=100`）为准：关联产品不在当前目录页时
  按钮显示「不可售」。目录超过 100 款时应改为按需拉取单品详情，而不是加大整页拉取量。

