"""Remote control of a running profile's pages.

runner.py starts `serve()` next to the browser. It listens on 127.0.0.1 on a
random port, requires a random per-launch token, and announces itself on
stdout as "CONTROL:<port>:<token>" so the launcher can forward API calls.
"""

from __future__ import annotations

import asyncio
import base64
import re
import secrets
from typing import Any
from urllib.parse import unquote, urlparse

from aiohttp import web

from src.core import config
from src.core.logging import get_logger
from src.services.browser import captcha
from src.services.browser.captcha import SUPPORTED
from src.services.challenge import Budget
from src.services.challenge import router as challenge_router
from src.services.challenge.pow import prewarm as pow_prewarm

logger = get_logger("browser.control")

ALLOWED_SCHEMES = ("http", "https", "about")
MAX_FULL_PAGE_HEIGHT = 16_384
MAX_TEXT = 40_000
TOKEN_HEADER = "X-Control-Token"
# 一次 navigate 允许花在挑战上的总时间。45s 是 trawl 的默认等待窗口
# （``tiers`` 的 DEFAULT_TIMEOUT_MS = 45_000），与它保持一致，调用方的
# HTTP 超时（launcher 默认 60s）仍留有一次导航与收尾的余量。
CHALLENGE_BUDGET_MS = 45_000
# 读取 goto 响应元数据（状态码 / 响应头）的等待上限：响应对象在导航后可能
# 已经失效，读不到就算没有，不能因此让 navigate 失败。
RESPONSE_META_TIMEOUT_S = 5.0


class ControlError(Exception):
    pass


_SCHEME = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*):(.*)$", re.S)


def _check_url(url: str) -> str:
    url = url.strip()
    # "%66ile:" or "java%73cript:" would miss _SCHEME and get https:// prepended;
    # decode a percent-encoded scheme and check it like any other.
    colon = url.find(":")
    slash = url.find("/")
    if colon != -1 and "%" in url[:colon] and (slash == -1 or colon < slash):
        decoded_scheme = unquote(url[:colon]).lower()
        if decoded_scheme not in ALLOWED_SCHEMES:
            raise ControlError(f"URL scheme '{decoded_scheme}' is not allowed")

    match = _SCHEME.match(url)
    # "localhost:8080/x" looks like a scheme but is host:port; bare hosts get https.
    if not match or re.match(r"\d+(/|$)", match.group(2)):
        url = "https://" + url
    try:
        parsed = urlparse(url)
        host = parsed.hostname
    except ValueError as e:  # e.g. an unclosed IPv6 bracket: "[::1"
        raise ControlError(f"Malformed URL: {e}") from e
    scheme = parsed.scheme.lower()
    if scheme in ("http", "https") and not host:
        # Older Python versions parse "https://[]" without raising.
        raise ControlError("Malformed URL: no host")
    if scheme not in ALLOWED_SCHEMES:
        # file:, view-source:, chrome: etc. would let a remote caller read
        # local files or browser internals through the snapshot.
        raise ControlError(f"URL scheme '{scheme}' is not allowed")
    if scheme == "about" and url.lower() != "about:blank":
        # about:config, about:logins etc. expose or change browser internals.
        raise ControlError("Only about:blank is allowed among about: pages")
    return url


def _truncate(text: str, limit: int) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    return text[:limit], True


class PageController:
    """Executes control actions against a Playwright BrowserContext."""

    def __init__(
        self,
        context: Any,
        initial_page: Any = None,
        captcha: bool = False,
        click_stealth: bool = False,
    ) -> None:
        self._context = context
        # A shared context belongs to every attached client: the runner passes
        # the page it opened for itself so actions never land in someone
        # else's tab by accident.
        self._current: Any = initial_page
        # The profile's captcha switch: detect/solve refuse to run without it,
        # because the browser must have been launched with the captcha addon.
        self._captcha = captcha
        # The profile's click_stealth switch: only a browser launched with
        # forceScopeAccess can read closed shadow roots for a challenge click.
        self._click_stealth = click_stealth

    # --- page selection ---------------------------------------------------

    def _open_pages(self) -> list[Any]:
        return [p for p in self._context.pages if not p.is_closed()]

    async def _page(self) -> Any:
        pages = self._open_pages()
        if self._current is not None and not self._current.is_closed():
            return self._current
        if pages:
            self._current = pages[-1]
            return self._current
        self._current = await self._context.new_page()
        return self._current

    async def _describe(self, page: Any) -> dict[str, Any]:
        return {"url": page.url, "title": await page.title()}

    # --- actions ----------------------------------------------------------

    async def navigate(
        self, url: str, wait_until: str = "load", handle_challenge: bool = False
    ) -> dict[str, Any]:
        """Open a URL; with ``handle_challenge`` also wait out a detected wall.

        The challenge pass only ever **adds** a ``challenge`` key: the plain
        result keeps its ``url``/``title`` shape and call sequence, so callers
        that do not opt in see exactly the old behaviour.
        """
        page = await self._page()
        target = _check_url(url)
        response = await page.goto(target, wait_until=wait_until)
        if not handle_challenge:
            return await self._describe(page)

        described = await self._describe(page)
        status, headers = await self._response_meta(response)
        outcome = await challenge_router.route_challenge(
            page,
            Budget(total_ms=CHALLENGE_BUDGET_MS),
            # 等待器用 target 而不是 page.url：Cloudflare 通过后会回到原地址，
            # 拿挑战页自己的 URL 再导航一次只会原地打转。
            url=target,
            headers=headers,
            status=status,
            html=await self._content(page),
            # 归属互斥：captcha 开启时 Cloudflare 交给 playwright-captcha，
            # 我们连点击都不尝试，避免两条链路抢同一个 checkbox。
            click_enabled=self._click_stealth and not self._captcha,
        )
        return {
            **described,
            "challenge": {
                "type": outcome.type,
                "resolution": outcome.resolution,
                "solved": list(outcome.solved),
                "reason": outcome.reason,
            },
        }

    async def _response_meta(self, response: Any) -> tuple[int | None, dict[str, str] | None]:
        """goto 响应的状态码与响应头；任何一步取不到都降级为 None。

        ``page.goto`` 在 ``about:`` 页面或导航被重定向接管时返回 None，响应
        对象本身也可能在导航后失效；挑战检测能接受缺失的信号，navigate 不能
        因此报错。
        """
        if response is None:
            return None, None
        try:
            status = int(response.status)
        except Exception:
            status = None
        try:
            headers = await asyncio.wait_for(
                response.all_headers(), timeout=RESPONSE_META_TIMEOUT_S
            )
        except Exception:
            headers = None
        return status, headers

    async def _content(self, page: Any) -> str:
        """当前页面 HTML；导航中读不到就当作空文档（检测层接受空串）。"""
        try:
            return await page.content()
        except Exception:
            return ""

    async def back(self) -> dict[str, Any]:
        page = await self._page()
        await page.go_back()
        return await self._describe(page)

    async def snapshot(self, max_chars: int = MAX_TEXT) -> dict[str, Any]:
        """Accessibility tree of the page: roles, names and text, compact."""
        page = await self._page()
        aria = await page.locator("body").aria_snapshot()
        aria, truncated = _truncate(aria, max_chars)
        return {**await self._describe(page), "snapshot": aria, "truncated": truncated}

    async def text(self, selector: str = "body", max_chars: int = MAX_TEXT) -> dict[str, Any]:
        page = await self._page()
        content = await page.locator(selector).first.inner_text()
        content, truncated = _truncate(content, max_chars)
        return {"text": content, "truncated": truncated}

    async def click(self, selector: str, timeout: int = 10_000) -> dict[str, Any]:
        page = await self._page()
        await page.locator(selector).first.click(timeout=timeout)
        return await self._describe(page)

    async def type(
        self,
        selector: str,
        text: str,
        submit: bool = False,
        clear: bool = True,
        timeout: int = 10_000,
    ) -> dict[str, Any]:
        page = await self._page()
        field = page.locator(selector).first
        if clear:
            await field.fill(text, timeout=timeout)
        else:
            await field.press_sequentially(text, timeout=timeout)
        if submit:
            await field.press("Enter")
        return await self._describe(page)

    async def press(self, key: str, selector: str | None = None) -> dict[str, Any]:
        page = await self._page()
        if selector:
            await page.locator(selector).first.press(key)
        else:
            await page.keyboard.press(key)
        return await self._describe(page)

    async def click_at(self, x: float, y: float) -> dict[str, Any]:
        """Click viewport coordinates, as seen on a screenshot of the active tab."""
        page = await self._page()
        await page.mouse.click(x, y)
        return await self._describe(page)

    async def scroll(
        self, dx: int = 0, dy: int = 0, x: int | None = None, y: int | None = None
    ) -> dict[str, Any]:
        """滚动当前标签页；``dx``/``dy`` 为正时向右/向下。

        滚轮事件作用于指针下方的滚动容器（页面本身、iframe 或内部可滚动区域），
        因此给了 ``x``/``y`` 时必须先把指针移过去，否则滚动的可能是别的容器。
        ``mouse.wheel`` 在部分 Firefox/Juggler 版本上不可用，抛异常时降级为
        ``window.scrollBy``；两者都失败只返回 ``scrolled: False``，不冒泡成
        REST 错误（滚动失败不应让面板弹错）。
        """
        page = await self._page()
        if x is not None and y is not None:
            await page.mouse.move(x, y)
        try:
            await page.mouse.wheel(dx, dy)
            return {"scrolled": True}
        except Exception as e:
            logger.debug("mouse.wheel 不可用，降级为 scrollBy：%s", e)
        try:
            await page.evaluate("([dx, dy]) => window.scrollBy(dx, dy)", [dx, dy])
            return {"scrolled": True}
        except Exception as e:
            logger.debug("scrollBy 也失败：%s", e)
            return {"scrolled": False}

    async def keyboard_type(self, text: str) -> dict[str, Any]:
        """Type into whatever element has focus."""
        page = await self._page()
        await page.keyboard.type(text)
        return await self._describe(page)

    async def wait_for(self, selector: str, timeout: int = 15_000) -> dict[str, Any]:
        page = await self._page()
        await page.locator(selector).first.wait_for(timeout=timeout)
        return await self._describe(page)

    async def screenshot(
        self,
        full_page: bool = False,
        image_format: str = "png",
        quality: int | None = None,
    ) -> dict[str, Any]:
        """当前标签页截图，base64 编码进 JSON 返回。

        ``image_format`` 支持 ``png``（默认）与 ``jpeg``；``quality`` 只对 jpeg
        生效（越界钳到 1..100），png 时忽略。固定 ``scale="css"``：截图尺寸等于
        CSS 像素，面板把图像坐标直接交给 ``click_at`` 才不会在 DPR≠1 时偏移
        （Playwright 默认 ``scale="device"`` 会把图像放大 devicePixelRatio 倍）。

        返回键为 ``image_base64``/``image_format``；png 时额外保留
        ``png_base64``，兼容既有 MCP 调用方（``src/mcp_server/server.py`` 的
        ``browser_screenshot`` 读这个键）。
        """
        if image_format not in ("png", "jpeg"):
            raise ControlError(f"不支持的截图格式：{image_format!r}（仅 png / jpeg）")
        page = await self._page()
        if full_page:
            height = await page.evaluate("() => document.documentElement.scrollHeight")
            if height > MAX_FULL_PAGE_HEIGHT:
                raise ControlError(
                    f"Page is {height}px tall; full-page screenshots are limited to "
                    f"{MAX_FULL_PAGE_HEIGHT}px. Scroll and take viewport screenshots instead.",
                )
        if image_format == "jpeg":
            # quality 只对 jpeg 生效，钳到 Playwright 接受的 1..100。
            shot_quality = min(100, max(1, quality)) if quality is not None else None
        else:
            # png 不接受 quality，传 None 让 Playwright 忽略。
            shot_quality = None
        shot = await page.screenshot(
            full_page=full_page, type=image_format, quality=shot_quality, scale="css"
        )
        encoded = base64.b64encode(shot).decode()
        result: dict[str, Any] = {
            **await self._describe(page),
            "image_base64": encoded,
            "image_format": image_format,
        }
        if image_format == "png":
            # 兼容键：jpeg 时这个名字会误导，只有 png 才保留。
            result["png_base64"] = encoded
        return result

    async def evaluate(self, script: str) -> dict[str, Any]:
        page = await self._page()
        return {"result": await page.evaluate(script)}

    async def export_state(self) -> dict[str, Any]:
        """上下文的 storage state（cookies 与各 origin 的 localStorage），供手动备份。"""
        return await self._context.storage_state()

    async def tabs(self) -> dict[str, Any]:
        current = await self._page()
        pages = self._open_pages()
        return {
            "tabs": [
                {"index": i, "url": p.url, "title": await p.title(), "active": p is current}
                for i, p in enumerate(pages)
            ],
        }

    async def tab_new(self, url: str | None = None) -> dict[str, Any]:
        self._current = await self._context.new_page()
        if url:
            await self._current.goto(_check_url(url))
        return await self.tabs()

    async def tab_select(self, index: int) -> dict[str, Any]:
        pages = self._open_pages()
        if not 0 <= index < len(pages):
            raise ControlError(f"No tab at index {index}")
        self._current = pages[index]
        await self._current.bring_to_front()
        return await self.tabs()

    async def tab_close(self, index: int) -> dict[str, Any]:
        pages = self._open_pages()
        if not 0 <= index < len(pages):
            raise ControlError(f"No tab at index {index}")
        if len(pages) == 1:
            # Closing the last tab closes the profile's browser.
            raise ControlError("Cannot close the last tab; stop the profile instead")
        await pages[index].close()
        self._current = None
        return await self.tabs()

    # --- captcha ------------------------------------------------------------

    def _require_captcha(self) -> None:
        if not self._captcha:
            # The captcha addon is only injected when the profile's switch is
            # on; solving without it cannot work, so refuse up front.
            raise ControlError("captcha is not enabled for this profile")

    async def detect_captcha(self) -> dict[str, Any]:
        """Which supported captcha the active tab currently shows, if any."""
        self._require_captcha()

        page = await self._page()
        return {"type": await captcha.detect(page)}

    async def solve_captcha(self, kind: str = "") -> dict[str, Any]:
        """Solve a captcha of `kind` in the active tab; the token is applied there."""
        self._require_captcha()
        if kind not in SUPPORTED:
            raise ControlError(f"Unsupported captcha kind: {kind}")

        page = await self._page()
        try:
            await captcha.solve(page, kind, config.TWOCAPTCHA_API_KEY)
        except (captcha.UnsupportedCaptcha, captcha.CaptchaConfigError) as e:
            raise ControlError(str(e)) from e
        return {"solved": True, "type": kind}

    ACTIONS = (
        "navigate",
        "back",
        "snapshot",
        "text",
        "click",
        "type",
        "press",
        "click_at",
        "scroll",
        "keyboard_type",
        "wait_for",
        "screenshot",
        "evaluate",
        "export_state",
        "tabs",
        "tab_new",
        "tab_select",
        "tab_close",
        "detect_captcha",
        "solve_captcha",
    )

    async def dispatch(self, action: str, params: dict[str, Any]) -> Any:
        if action not in self.ACTIONS:
            raise ControlError(f"Unknown action '{action}'")
        try:
            return await getattr(self, action)(**params)
        except TypeError as e:
            raise ControlError(f"Invalid parameters for '{action}': {e}") from e


def build_app(controller: PageController, token: str) -> web.Application:
    async def handle(request: web.Request) -> web.Response:
        if not secrets.compare_digest(request.headers.get(TOKEN_HEADER, ""), token):
            return web.json_response({"ok": False, "error": "unauthorized"}, status=401)
        try:
            body = await request.json()
            result = await controller.dispatch(body.get("action", ""), body.get("params") or {})
        except ControlError as e:
            return web.json_response({"ok": False, "error": str(e)}, status=400)
        except Exception as e:  # Playwright timeouts, navigation errors, JS errors
            message = " ".join(str(e).split())
            if "Call log:" in message:
                message = message.split("Call log:", 1)[0].strip()
            return web.json_response(
                {"ok": False, "error": f"{type(e).__name__}: {message[:500]}"},
                status=422,
            )
        return web.json_response({"ok": True, "result": result})

    app = web.Application(client_max_size=4 * 1024 * 1024)
    app.router.add_post("/action", handle)
    return app


async def serve(
    context: Any,
    initial_page: Any = None,
    captcha: bool = False,
    click_stealth: bool = False,
) -> tuple[web.AppRunner, int, str]:
    """Start the control server for a context. Returns (runner, port, token)."""
    token = secrets.token_urlsafe(24)
    controller = PageController(
        context,
        initial_page=initial_page,
        captcha=captcha,
        click_stealth=click_stealth,
    )
    # 预热 PoW 的 forkserver：首个 ALTCHA/Friendly 本地解不必再付导入整条包链的
    # 启动成本。prewarm 永不抛异常，这里的兜底只防 executor 本身出问题；预热失败
    # 不影响任何导航，只让第一次求解慢一点。
    try:
        await asyncio.get_running_loop().run_in_executor(None, pow_prewarm)
    except Exception:
        logger.warning("PoW forkserver 预热失败，首个本地求解会慢一些", exc_info=True)
    runner = web.AppRunner(build_app(controller, token), access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    return runner, port, token
