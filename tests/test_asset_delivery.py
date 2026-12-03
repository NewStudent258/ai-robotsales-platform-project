"""页面加载优化的契约测试。

本文件锁定的不是「配置写了什么」，而是浏览器真实能看到的结果：
文本响应是否压缩、静态资源是否带版本号与长缓存头、外部字体是否还阻塞首屏。
"""

import gzip
from pathlib import Path

from app.core.assets import CACHE_HTML, CACHE_IMMUTABLE, CACHE_UNVERSIONED, AssetRegistry
from app.main import assets

ROOT = Path(__file__).parents[1]
FRONTEND = ROOT / "frontend"
PAGES = ("/", "/sales", "/ops")


class TestAssetVersioning:
    async def test_pages_reference_versioned_assets(self, client) -> None:
        for page in PAGES:
            response = await client.get(page)
            assert response.status_code == 200
            # 所有 /static/... 引用都必须带版本号，否则长缓存会把旧文件钉死。
            assert 'src="/static/ops.js"' not in response.text
            assert 'href="/static/styles.css"' not in response.text
            assert "/static/styles.css?v=" in response.text

    async def test_versioned_assets_are_served_and_immutable(self, client) -> None:
        home = await client.get("/")
        versioned = "/static/app.js?v=" + assets.token("app.js")
        assert versioned in home.text

        asset = await client.get(versioned)
        assert asset.status_code == 200
        assert asset.headers["Cache-Control"] == CACHE_IMMUTABLE
        assert "javascript" in asset.headers["content-type"]

    async def test_unversioned_asset_gets_short_cache(self, client) -> None:
        asset = await client.get("/static/styles.css")
        assert asset.status_code == 200
        assert asset.headers["Cache-Control"] == CACHE_UNVERSIONED

    async def test_html_is_not_cached(self, client) -> None:
        for page in PAGES:
            response = await client.get(page)
            assert response.headers["Cache-Control"] == CACHE_HTML

    def test_token_changes_when_file_changes(self, tmp_path) -> None:
        """文件一变指纹就变：这正是长缓存不会返回旧文件的原因。"""
        asset = tmp_path / "demo.css"
        asset.write_text("body{color:red}", encoding="utf-8")
        registry = AssetRegistry(tmp_path)
        first = registry.token("demo.css")

        asset.write_text("body{color:blue}", encoding="utf-8")  # 体积不同，指纹必变
        second = registry.token("demo.css")

        assert first != second
        assert len(first) == 10


class TestHtmlConditionalRequests:
    """HTML 必须回源校验，但回源不等于重传整页：ETag 命中时只回 304 空体。"""

    async def test_pages_expose_content_etag(self, client) -> None:
        for page in PAGES:
            response = await client.get(page)
            etag = response.headers["etag"]
            assert etag.startswith('"') and etag.endswith('"')
            assert len(etag.strip('"')) == 16

    async def test_matching_etag_returns_304_without_body(self, client) -> None:
        first = await client.get("/")
        etag = first.headers["etag"]

        second = await client.get("/", headers={"If-None-Match": etag})

        assert second.status_code == 304
        assert second.content == b""
        assert second.headers["etag"] == etag
        # 304 仍然要带缓存策略，否则浏览器不知道沿用多久的副本。
        assert second.headers["Cache-Control"] == CACHE_HTML

    async def test_stale_etag_returns_full_page(self, client) -> None:
        response = await client.get("/sales", headers={"If-None-Match": '"stale-etag"'})

        assert response.status_code == 200
        assert "ROBOTIQ SALES FLOOR" in response.text

    async def test_pages_have_distinct_etags(self, client) -> None:
        etags = set()
        for page in PAGES:
            etags.add((await client.get(page)).headers["etag"])
        assert len(etags) == len(PAGES)

    async def test_etag_changes_when_page_changes(self, tmp_path) -> None:
        page = tmp_path / "page.html"
        page.write_text('<link rel="stylesheet" href="/static/a.css" />', encoding="utf-8")
        (tmp_path / "a.css").write_text("body{color:red}", encoding="utf-8")
        registry = AssetRegistry(tmp_path)

        _, first = registry.document("page.html")
        page.write_text(
            '<link rel="stylesheet" href="/static/a.css" /><p>more</p>', encoding="utf-8"
        )
        _, second = registry.document("page.html")

        assert first != second


class TestCompression:
    async def test_text_assets_are_gzipped(self, client) -> None:
        async with client.stream(
            "GET", "/static/styles.css", headers={"Accept-Encoding": "gzip"}
        ) as response:
            assert response.status_code == 200
            assert response.headers["content-encoding"] == "gzip"
            assert "accept-encoding" in response.headers["vary"].lower()
            raw = b"".join([chunk async for chunk in response.aiter_raw()])

        decoded = gzip.decompress(raw)
        # 压缩必须真的减小了体积，而不是只挂了个 header。
        assert decoded.startswith(b"/*")
        assert len(raw) < len(decoded) // 2

    async def test_identity_client_gets_plain_body(self, client) -> None:
        response = await client.get("/static/styles.css", headers={"Accept-Encoding": "identity"})
        assert response.status_code == 200
        assert "content-encoding" not in response.headers

    async def test_json_is_gzipped_when_large_enough(self, client) -> None:
        """指标响应超过 1KB 阈值，弱网下同样应被压缩。"""
        async with client.stream(
            "GET",
            "/api/v1/admin/metrics/overview",
            params={"days": 90},
            headers={"X-Admin-Token": "test-admin-token", "Accept-Encoding": "gzip"},
        ) as response:
            assert response.status_code == 200
            assert response.headers["content-encoding"] == "gzip"
            raw = b"".join([chunk async for chunk in response.aiter_raw()])

        assert gzip.decompress(raw).startswith(b'{"window"')


class TestFontLoading:
    def test_css_no_longer_imports_remote_fonts(self) -> None:
        """@import 会让 CSSOM 等待第三方响应，是首屏的关键阻塞路径。"""
        css = (FRONTEND / "styles.css").read_text(encoding="utf-8")
        assert "@import url(" not in css
        assert "fonts.googleapis.com" not in css

    def test_pages_preconnect_and_load_fonts_without_blocking(self) -> None:
        for page in ("index.html", "sales.html", "ops.html"):
            html = (FRONTEND / page).read_text(encoding="utf-8")
            assert 'rel="preconnect" href="https://fonts.googleapis.com"' in html
            assert "crossorigin" in html
            # 非阻塞加载：print 媒体查询 + onload 切回 all，且有无脚本回退。
            assert 'media="print"' in html
            assert "this.media='all'" in html
            assert "<noscript>" in html
            # 字体样式表先于本地 CSS 声明，避免本地样式再阻塞一次。
            assert html.index("fonts.googleapis.com") < html.index("/static/styles.css")


class TestSkeletonScreens:
    def test_loading_states_are_skeleton_cards(self) -> None:
        home = (FRONTEND / "index.html").read_text(encoding="utf-8")
        sales = (FRONTEND / "sales.html").read_text(encoding="utf-8")
        assert "skeleton-card" in home
        assert "skeleton-card" in sales
        # 骨架卡是装饰层，真正的加载状态交给 role=status 朗读。
        assert 'role="status"' in home
        assert 'role="status"' in sales
        assert "skeleton-shimmer" in (FRONTEND / "styles.css").read_text(encoding="utf-8")


class TestOpsPage:
    async def test_ops_page_is_served(self, client) -> None:
        response = await client.get("/ops")
        assert response.status_code == 200
        for anchor in (
            'id="ops-auth"',
            'id="ops-kpis"',
            'id="ops-funnel"',
            'id="ops-trend"',
            'id="ops-error"',
            'id="ops-skeleton"',
            'id="ops-top-products"',
        ):
            assert anchor in response.text

    async def test_ops_script_uses_metrics_endpoint_without_inner_html(self) -> None:
        script = (FRONTEND / "ops.js").read_text(encoding="utf-8")
        assert "/api/v1/admin/metrics/overview" in script
        assert "X-Admin-Token" in script
        # 与销售页同一约定：一律 createElement/textContent，禁止拼 innerHTML。
        assert "innerHTML" not in script
        # 令牌不得落盘。
        assert "localStorage" not in script
        assert "sessionStorage" not in script
