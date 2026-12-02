from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware

from app.api.v1 import assistant, commerce, metrics, products
from app.core.assets import CACHE_HTML, CACHE_IMMUTABLE, CACHE_UNVERSIONED, AssetRegistry
from app.core.config import get_settings
from app.core.errors import install_error_handlers
from app.db.base import Base
from app.db.session import engine

settings = get_settings()
frontend_dir = Path(__file__).resolve().parent.parent / "frontend"
assets = AssetRegistry(frontend_dir)

# 需要版本化引用的页面：路由 -> 模板文件。
PAGES = {"/": "index.html", "/sales": "sales.html", "/ops": "ops.html"}


@asynccontextmanager
async def lifespan(_: FastAPI):
    if settings.auto_create_tables:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
    yield
    await engine.dispose()


app = FastAPI(title=settings.app_name, version="0.1.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=frontend_dir), name="static")
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
# 文本资源（HTML/CSS/JS/JSON）默认压缩：弱网下 CSS/JS 可降一个数量级。
# 置于 CORS 之内、trace 之外，保证压缩不丢 Vary 与 CORS 头。
app.add_middleware(GZipMiddleware, minimum_size=1024)
# 错误封套与 trace_id 中间件在 CORS 之后注册，确保它包住所有路由与异常。
install_error_handlers(app)


@app.middleware("http")
async def cache_headers(request: Request, call_next):
    """为静态资源与页面设置缓存策略。

    带 `?v=` 的静态资源内容永不变化，长缓存 + immutable；未带版本号的只短缓存，
    避免旧引用被长期钉死。HTML 必须回源校验，否则新哈希发不出去。
    """
    response = await call_next(request)
    path = request.url.path
    if path in PAGES:
        response.headers.setdefault("Cache-Control", CACHE_HTML)
    elif path.startswith("/static/"):
        policy = CACHE_IMMUTABLE if request.query_params.get("v") else CACHE_UNVERSIONED
        response.headers.setdefault("Cache-Control", policy)
    return response


app.include_router(products.router, prefix="/api/v1")
app.include_router(assistant.router, prefix="/api/v1")
app.include_router(commerce.router, prefix="/api/v1")
app.include_router(metrics.router, prefix="/api/v1")


def _page(name: str) -> HTMLResponse:
    return HTMLResponse(assets.render(name))


@app.get("/", include_in_schema=False)
async def frontend() -> HTMLResponse:
    return _page(PAGES["/"])


@app.get("/sales", include_in_schema=False)
async def sales_frontend() -> HTMLResponse:
    return _page(PAGES["/sales"])


@app.get("/ops", include_in_schema=False)
async def ops_frontend() -> HTMLResponse:
    return _page(PAGES["/ops"])


@app.get("/health", tags=["system"])
async def health() -> dict[str, str]:
    return {"status": "ok", "environment": settings.environment}
