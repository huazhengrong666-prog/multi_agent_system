"""
竞品情报采集模块 —— 外部数据采集器 (v1.0)
===========================================
从 ai_agent_core/collector/spider.py 演进而来，适配 LangGraph 同步工作流。

功能:
- 异步网页抓取 + 同步包装（LangGraph 节点是同步的）
- HTML → 干净 Markdown（剔除 script/style/nav/footer 等 27 种垃圾标签）
- 内存缓存（避免同一 URL 短时间内重复抓取）
- 超时/错误处理（不阻断主工作流）

集成方式:
    from modules.competitive_intel import fetch_external_intel

    result = fetch_external_intel("https://example.com/industry-report")
    # → {"url": "...", "markdown": "...", "cached": False, "error": None}
"""

import asyncio
import logging
import re
import time
from typing import Any, Dict, List, Optional
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup, Comment, Tag

# brotli 解压库: 可选依赖。未安装时，Accept-Encoding 回退到 gzip+deflate，
# 避免服务器返回 br 压缩内容后 httpx 无法解压导致内容乱码。
try:
    import brotli  # noqa: F401
    _HAS_BROTLI = True
except ImportError:
    _HAS_BROTLI = False

logger = logging.getLogger("competitive_intel")

# 根据 brotli 可用性决定 Accept-Encoding 头
_ACCEPT_ENCODING = "gzip, deflate, br" if _HAS_BROTLI else "gzip, deflate"

# ============================================================================
# 垃圾标签集合 — 对 LLM 阅读无价值，直接剔除
# ============================================================================
JUNK_TAGS = frozenset({
    "script", "style", "nav", "footer", "header", "aside",
    "iframe", "noscript", "form", "button", "input", "select",
    "textarea", "svg", "canvas", "video", "audio", "object",
    "embed", "param", "source", "track", "map", "area",
})

# 无语义容器 — 不剔除标签本身，仅递归渲染子节点
PASSTHROUGH_TAGS = frozenset({
    "div", "span", "section", "article", "main", "figure",
    "figcaption", "details", "summary", "fieldset", "legend",
    "label", "optgroup", "option", "datalist", "output",
    "picture", "time", "address", "abbr", "cite", "dfn",
    "kbd", "samp", "var", "mark", "ins", "del", "sub", "sup",
    "small", "u", "s", "wbr", "bdi", "bdo", "ruby", "rt", "rp",
    "data", "dialog", "template", "slot",
})

# ============================================================================
# 内存缓存 — TTL 10 分钟，避免短时间内重复抓取同一 URL
# ============================================================================
_CACHE: Dict[str, Dict[str, Any]] = {}
_CACHE_TTL_SECONDS = 600  # 10 分钟


def _cache_key(url: str) -> str:
    """归一化 URL 作为缓存键（去除尾部斜杠和 fragment）。"""
    return url.rstrip("/").split("#")[0].lower()


def _cache_get(url: str) -> Optional[Dict[str, Any]]:
    key = _cache_key(url)
    entry = _CACHE.get(key)
    if entry and (time.time() - entry["_ts"]) < _CACHE_TTL_SECONDS:
        return entry["_data"]
    return None


def _cache_set(url: str, data: Dict[str, Any]) -> None:
    key = _cache_key(url)
    _CACHE[key] = {"_ts": time.time(), "_data": data}


# ============================================================================
# HTML → Markdown 渲染引擎
# ============================================================================

class _HtmlToMarkdown:
    """内部类：将清洗后的 HTML 递归渲染为 Markdown。"""

    def convert(self, html: str, base_url: str = "") -> str:
        soup = BeautifulSoup(html, "html.parser")
        self._clean(soup)
        root = soup.find("body") or soup
        lines: List[str] = []
        self._render_children(root, lines, base_url)
        markdown = "\n".join(lines)
        markdown = re.sub(r"\n{3,}", "\n\n", markdown)
        return markdown.strip()

    # ── 清洗 ──
    def _clean(self, soup: BeautifulSoup) -> None:
        for name in JUNK_TAGS:
            for tag in soup.find_all(name):
                tag.decompose()
        for comment in soup.find_all(string=lambda t: isinstance(t, Comment)):
            comment.extract()
        for tag in soup.find_all(attrs={"hidden": True}):
            tag.decompose()
        for tag in soup.find_all(
            style=lambda v: v and "display:none" in v.replace(" ", "").lower()
        ):
            tag.decompose()

    # ── 递归渲染 ──
    def _render_children(self, parent: Tag, lines: List[str], base_url: str) -> None:
        for child in parent.children:
            if isinstance(child, str):
                text = child.strip()
                if text:
                    lines.append(text)
            elif isinstance(child, Tag):
                self._render_tag(child, lines, base_url)

    def _render_tag(self, tag: Tag, lines: List[str], base_url: str) -> None:
        name = tag.name.lower() if tag.name else ""
        if name in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            return self._heading(tag, lines)
        if name == "p":
            return self._paragraph(tag, lines, base_url)
        if name == "a":
            return self._link(tag, lines, base_url)
        if name == "img":
            return self._image(tag, lines, base_url)
        if name == "li":
            return self._list_item(tag, lines, base_url)
        if name == "ol":
            return self._ordered_list(tag, lines, base_url)
        if name == "ul":
            return self._unordered_list(tag, lines, base_url)
        if name == "blockquote":
            return self._blockquote(tag, lines, base_url)
        if name == "pre":
            return self._code_block(tag, lines)
        if name in {"strong", "b"}:
            return self._bold(tag, lines)
        if name in {"em", "i"}:
            return self._italic(tag, lines)
        if name == "table":
            return self._table(tag, lines)
        if name == "hr":
            lines.extend(["", "---", ""])
            return
        if name == "br":
            lines.append("")
            return
        self._render_children(tag, lines, base_url)

    def _heading(self, tag: Tag, lines: List[str]) -> None:
        level = int(tag.name[1])
        text = tag.get_text(" ", strip=True)
        if text:
            lines.extend(["", f"{'#' * level} {text}", ""])

    def _paragraph(self, tag: Tag, lines: List[str], base_url: str) -> None:
        text = self._inline_text(tag, base_url)
        if text:
            lines.extend(["", text, ""])

    def _link(self, tag: Tag, lines: List[str], base_url: str) -> None:
        text = tag.get_text(" ", strip=True)
        href = self._abs_url(tag.get("href", ""), base_url) if tag.get("href") else ""
        if text:
            lines.append(f"[{text}]({href})" if href else text)

    def _image(self, tag: Tag, lines: List[str], base_url: str) -> None:
        alt = tag.get("alt", "图片")
        src = self._abs_url(tag.get("src", ""), base_url) if tag.get("src") else ""
        if src:
            lines.append(f"![{alt}]({src})")

    def _list_item(self, tag: Tag, lines: List[str], base_url: str) -> None:
        text = self._inline_text(tag, base_url)
        if text:
            lines.append(f"- {text}")

    def _ordered_list(self, tag: Tag, lines: List[str], base_url: str) -> None:
        for idx, li in enumerate(tag.find_all("li", recursive=False), start=1):
            text = self._inline_text(li, base_url)
            if text:
                lines.append(f"{idx}. {text}")
        lines.append("")

    def _unordered_list(self, tag: Tag, lines: List[str], base_url: str) -> None:
        for li in tag.find_all("li", recursive=False):
            text = self._inline_text(li, base_url)
            if text:
                lines.append(f"- {text}")
        lines.append("")

    def _blockquote(self, tag: Tag, lines: List[str], base_url: str) -> None:
        inner: List[str] = []
        self._render_children(tag, inner, base_url)
        for line in inner:
            if line.strip():
                lines.append(f"> {line.strip()}")
        lines.append("")

    def _code_block(self, tag: Tag, lines: List[str]) -> None:
        code_tag = tag.find("code")
        code_text = code_tag.get_text() if code_tag else tag.get_text()
        lines.extend(["", "```", code_text.strip(), "```", ""])

    def _bold(self, tag: Tag, lines: List[str]) -> None:
        text = tag.get_text(" ", strip=True)
        if text:
            lines.append(f"**{text}**")

    def _italic(self, tag: Tag, lines: List[str]) -> None:
        text = tag.get_text(" ", strip=True)
        if text:
            lines.append(f"*{text}*")

    def _table(self, tag: Tag, lines: List[str]) -> None:
        rows = tag.find_all("tr")
        if not rows:
            return
        lines.append("")
        for row in rows:
            cells = []
            for cell in row.find_all(["th", "td"]):
                cells.append(cell.get_text(" ", strip=True))
            if cells:
                lines.append("| " + " | ".join(cells) + " |")
        lines.append("")

    def _inline_text(self, tag: Tag, base_url: str) -> str:
        """递归提取标签内的行内文本，保留链接。"""
        parts: List[str] = []
        for child in tag.children:
            if isinstance(child, str):
                parts.append(child.strip())
            elif isinstance(child, Tag):
                name = child.name.lower() if child.name else ""
                if name == "a":
                    txt = child.get_text(" ", strip=True)
                    href = self._abs_url(child.get("href", ""), base_url) if child.get("href") else ""
                    if txt:
                        parts.append(f"[{txt}]({href})" if href else txt)
                elif name in {"strong", "b"}:
                    txt = child.get_text(" ", strip=True)
                    if txt:
                        parts.append(f"**{txt}**")
                elif name in {"em", "i"}:
                    txt = child.get_text(" ", strip=True)
                    if txt:
                        parts.append(f"*{txt}*")
                elif name == "code":
                    txt = child.get_text(" ", strip=True)
                    if txt:
                        parts.append(f"`{txt}`")
                else:
                    parts.append(child.get_text(" ", strip=True))
        return " ".join(p for p in parts if p)

    def _abs_url(self, url: str, base_url: str) -> str:
        if not url:
            return ""
        return urljoin(base_url, url)


# ============================================================================
# 异步抓取引擎 + 同步包装
# ============================================================================

class _AsyncFetcher:
    """内部异步抓取器。复用 httpx.AsyncClient 连接池。"""

    def __init__(self, timeout: float = 30.0):
        self.timeout = timeout
        self._client: Optional[httpx.AsyncClient] = None

    async def _client_get(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(self.timeout),
                follow_redirects=True,
                max_redirects=5,
                headers={
                    "User-Agent": (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/125.0.0.0 Safari/537.36"
                    ),
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                    "Accept-Encoding": _ACCEPT_ENCODING,
                },
            )
        return self._client

    async def fetch_async(self, url: str) -> str:
        client = await self._client_get()
        response = await client.get(url)
        response.raise_for_status()
        html = response.text
        base_url = str(response.url)
        converter = _HtmlToMarkdown()
        markdown = converter.convert(html, base_url)
        # 内容截断: 防 LLM 上下文溢出
        if len(markdown) > 10000:
            markdown = markdown[:10000] + "\n\n[... 内容过长，已截断为 10000 字符 ...]"
        return markdown

    async def close_async(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None


# 模块级单例 fetcher
_fetcher: Optional[_AsyncFetcher] = None


def _get_fetcher() -> _AsyncFetcher:
    global _fetcher
    if _fetcher is None:
        _fetcher = _AsyncFetcher()
    return _fetcher


# ============================================================================
# 对外公开接口（同步 — LangGraph 节点可直接调用）
# ============================================================================

def fetch_external_intel(url: str) -> Dict[str, Any]:
    """抓取指定 URL 的网页内容，返回结构化结果。

    这是 LangGraph 节点的标准输入——同步、无异常泄漏、带缓存。

    Args:
        url: 目标网页完整 URL。

    Returns:
        {"url": str, "markdown": str, "cached": bool, "error": Optional[str]}
    """
    # 1. 检查缓存
    cached = _cache_get(url)
    if cached is not None:
        logger.info(f"[CompetitiveIntel] 缓存命中: {url[:80]}...")
        return {**cached, "cached": True}

    # 2. 同步调用异步抓取
    fetcher = _get_fetcher()
    try:
        loop = asyncio.get_event_loop()
        if loop.is_running():
            # 在已运行的事件循环中（如 Streamlit 内部），创建新任务
            import concurrent.futures
            with concurrent.futures.ThreadPoolExecutor() as executor:
                future = executor.submit(asyncio.run, fetcher.fetch_async(url))
                markdown = future.result(timeout=45)
        else:
            markdown = loop.run_until_complete(fetcher.fetch_async(url))
    except httpx.HTTPStatusError as e:
        logger.warning(f"[CompetitiveIntel] HTTP {e.response.status_code}: {url[:80]}")
        result = {"url": url, "markdown": "", "cached": False, "error": f"HTTP {e.response.status_code}"}
        _cache_set(url, result)
        return result
    except httpx.RequestError as e:
        logger.warning(f"[CompetitiveIntel] 网络错误: {e} — {url[:80]}")
        result = {"url": url, "markdown": "", "cached": False, "error": f"网络请求失败: {type(e).__name__}"}
        _cache_set(url, result)
        return result
    except Exception as e:
        logger.error(f"[CompetitiveIntel] 未知错误: {e} — {url[:80]}")
        result = {"url": url, "markdown": "", "cached": False, "error": str(e)[:200]}
        _cache_set(url, result)
        return result

    result = {"url": url, "markdown": markdown, "cached": False, "error": None}
    _cache_set(url, result)
    logger.info(f"[CompetitiveIntel] 抓取完成: {len(markdown)} 字符 — {url[:80]}...")
    return result


def multi_fetch(urls: List[str]) -> List[Dict[str, Any]]:
    """批量抓取多个 URL（串行，带缓存）。

    Args:
        urls: URL 列表。

    Returns:
        results 列表，顺序与输入一致。
    """
    return [fetch_external_intel(url) for url in urls]


def clear_cache() -> None:
    """清空抓取缓存（调试用）。"""
    global _CACHE
    _CACHE = {}
    logger.info("[CompetitiveIntel] 缓存已清空")
