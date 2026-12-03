"""静态资源版本号、页面指纹与缓存策略（不引入构建工具）。

页面加载的一部分成本来自「浏览器无法确定资源有没有变」，只能反复协商。这里用
文件 `mtime + size` 生成短哈希，在返回 HTML 时把 `/static/x.css` 重写为
`/static/x.css?v=<hash>`，于是静态资源可以带 `immutable` 长缓存：文件一变哈希
就变，缓存自动失效，既不需要构建步骤，也不需要手工维护版本号。

页面 HTML 本身不能长缓存（否则新哈希发不出去），但可以带内容指纹：浏览器下次
用 `If-None-Match` 回传，命中即返回 304 空体，省掉整页重传。
"""

import hashlib
import re
from pathlib import Path

# 只重写被引号包裹的 /static/... 属性值，避免误伤页面正文。
_ASSET_REFERENCE = re.compile(r'"(/static/[A-Za-z0-9._-]+)"')

# 带版本号的资源内容永不变化，可以长缓存；HTML 必须回源校验，否则会一直引用旧哈希。
CACHE_IMMUTABLE = "public, max-age=31536000, immutable"
CACHE_UNVERSIONED = "public, max-age=300"
CACHE_HTML = "no-cache"


def _asset_name(url: str) -> str:
    return url.rsplit("/", 1)[-1]


class AssetRegistry:
    """按文件指纹给页面里的静态资源引用加版本号，并给出页面指纹。"""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self._tokens: dict[str, tuple[int, int, str]] = {}
        # 路径 -> (mtime, size, 渲染后的 HTML, ETag)。四者一起失效，避免正文与指纹错配。
        # 键里带文件大小：部分文件系统的时间戳精度较粗，同一时钟刻度内的两次写入
        # 会得到相同的 mtime，只用 mtime 判定会返回旧页面。
        self._documents: dict[Path, tuple[int, int, str, str]] = {}

    def token(self, name: str) -> str:
        stat = (self.directory / name).stat()
        cached = self._tokens.get(name)
        if cached and cached[0] == stat.st_mtime_ns and cached[1] == stat.st_size:
            return cached[2]
        digest = hashlib.sha256(f"{name}:{stat.st_mtime_ns}:{stat.st_size}".encode()).hexdigest()
        token = digest[:10]
        self._tokens[name] = (stat.st_mtime_ns, stat.st_size, token)
        return token

    def document(self, name: str) -> tuple[str, str]:
        """返回渲染后的页面 HTML 与其内容指纹（ETag，带引号的强校验器）。"""
        path = self.directory / name
        stat = path.stat()
        cached = self._documents.get(path)
        if cached and cached[0] == stat.st_mtime_ns and cached[1] == stat.st_size:
            return cached[2], cached[3]
        text = _ASSET_REFERENCE.sub(
            lambda match: f'"{match.group(1)}?v={self.token(_asset_name(match.group(1)))}"',
            path.read_text(encoding="utf-8"),
        )
        # 指纹只取决于最终发送的字节：模板或资源版本任一变化都会改变 ETag。
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
        etag = f'"{digest}"'
        self._documents[path] = (stat.st_mtime_ns, stat.st_size, text, etag)
        return text, etag

    def render(self, name: str) -> str:
        """读取页面 HTML，并给其中的静态资源引用补上版本号。"""
        return self.document(name)[0]
