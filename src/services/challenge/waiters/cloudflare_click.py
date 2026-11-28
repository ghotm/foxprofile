"""Cloudflare 挑战帧的四段点击链路（A/B/C/D）。

移植自 ``trawl/packages/tiers/src/utils/challengeWait.ts:attemptTurnstileClick``
（``:125-180``）以及它调用的 ``clickShadowCheckbox``（``:183-241``）、
``isChallengeFrame``（``:243-246``）、``clickInFrame``（``:248-270``）。

四段递进，命中第一段即返回：

- **A**（``:186-229``）：读 ``shadowRootUnl`` 注入的 closed shadow root，点里面的
  ``input[type="checkbox"]``。需要 runner 侧注入 patch 且启动开 ``forceScopeAccess``。
- **B**（``:249-263``）：在挑战帧内按序试 7 个选择器，第一个可见的就 ``force`` 点。
- **C**（``:144-160``）：``frameElement`` 的页面坐标点击，绕开 Firefox Fission 的
  跨进程 frame 限制。
- **D**（``:166-174``）：键盘 ``Tab`` → 200ms → 复核 → ``Space``，最后手段。

**返回值只表示"点了一下"**：返回 ``"a"|"b"|"c"|"d"`` 说明该段执行了点击/按键，
**不代表挑战已经通过**。是否通过必须由外层用 ``cf_clearance``、标题轮询等终态证据
判定（见 ``wait_cloudflare``）。

与源实现的差异（本任务有意省略）：源在 A/B/C 各步之间用 ``canClick()`` 反复复核
"页面是否仍是挑战页"，本模块只在 D 段做这一次复核；A/B/C 的点击结果由调用方在
下一次轮询里用终态证据判断，避免在点击链路里再读一次 title/content。
"""

from __future__ import annotations

import contextlib
import re
from typing import Any

from src.core.logging import get_logger
from src.services.challenge.budget import Budget
from src.services.challenge.waiters.base import WaitPage

logger = get_logger("challenge.click")

# ``challengeWait.ts:8``：标题信号（不区分大小写）。
_CF_CHALLENGE_TITLE = re.compile(
    r"just a moment|verify you are human|please wait|one more step|attention required",
    re.IGNORECASE,
)

# ``challengeWait.ts:168``：HTML 里的挑战标记（源实现还限定了 id 属性，这里按
# 语义保留三个 token，出现任意一个都视为仍是挑战页）。
_CF_CHALLENGE_HTML = re.compile(r"_cf_chl_opt|challenge-form|turnstile-wrapper", re.IGNORECASE)

# ``challengeWait.ts:10``：这些子串出现在 frame.url 上才算挑战帧。
_CHALLENGE_FRAME_MARKERS = ("challenges.cloudflare.com", "cdn-cgi/challenge-platform")

# ``challengeWait.ts:249-257``：B 段的选择器顺序即优先级。
_FRAME_CLICK_SELECTORS = (
    '[role="checkbox"]',
    "role=checkbox",
    ".ctp-checkbox-label",
    "label",
    'input[type="checkbox"]',
    "#challenge-stage div",
    ".cb-i",
)

# ``challengeWait.ts:186-204``：在帧内递归收集所有 ``shadowRootUnl``（含嵌套
# shadow root）。``document`` 自身没有 shadowRootUnl，这里按源实现从 document 开始。
# 刻意**不加** ``mw:``：``shadowRootUnl`` 是 forceScopeAccess 在 system principal
# 沙箱里补的 getter，加前缀会切到页面世界，反而读不到 closed shadow root。
_SHADOW_ROOTS_JS = """
() => {
  const roots = [];
  function collect(node) {
    if (node.shadowRootUnl) {
      roots.push(node.shadowRootUnl);
      collect(node.shadowRootUnl);
    }
    try {
      for (const el of node.children) collect(el);
    } catch (e) {
      /* 跨 shadow 边界，忽略 */
    }
  }
  collect(document);
  return roots;
}
"""

# ``challengeWait.ts:218``：每个 shadow root 里找 Turnstile 的 checkbox。
_CHECKBOX_JS = """(root) => root.querySelector('input[type="checkbox"]')"""

_MAX_SHADOW_CLICK_MS = 2000
_MAX_VISIBLE_MS = 400
_MAX_FRAME_CLICK_MS = 1500
_MAX_COORD_CLICK_MS = 1500
_KEYBOARD_DELAY_MS = 200


def _timeout_ms(budget: Budget, cap_ms: int) -> int | None:
    """该段可用的超时：硬编码上限与剩余预算取小；预算已尽则返回 None（跳过该段）。"""
    remaining = budget.remaining()
    if remaining <= 0:
        return None
    return min(cap_ms, remaining)


def _is_challenge_frame(frame: Any) -> bool:
    url = getattr(frame, "url", "") or ""
    return any(marker in url for marker in _CHALLENGE_FRAME_MARKERS)


async def _still_challenging(page: Any) -> bool:
    """标题或 HTML 任一命中挑战标记，就认为还没有通过。"""
    try:
        title = await page.title()
    except Exception as exc:  # 导航中
        logger.debug("cloudflare click d title read failed: %s", type(exc).__name__)
        title = ""
    if _CF_CHALLENGE_TITLE.search(title or ""):
        return True
    try:
        html = await page.content()
    except Exception as exc:
        logger.debug("cloudflare click d content read failed: %s", type(exc).__name__)
        return False
    return bool(_CF_CHALLENGE_HTML.search(html or ""))


async def _click_shadow(frame: Any, budget: Budget) -> str | None:
    """A 段：点 shadow root 里的 Turnstile checkbox。"""
    handles: list[Any] = []
    try:
        roots_handle = await frame.evaluate_handle(_SHADOW_ROOTS_JS)
        if roots_handle is None:
            return None
        handles.append(roots_handle)

        properties = await roots_handle.get_properties()
        if not properties:
            return None
        handles.extend(properties.values())

        for shadow_handle in properties.values():
            root = shadow_handle.as_element()
            if root is None:
                continue
            checkbox_handle = await root.evaluate_handle(_CHECKBOX_JS)
            if checkbox_handle is None:
                continue
            handles.append(checkbox_handle)
            checkbox = checkbox_handle.as_element()
            if checkbox is None:
                continue
            if not await checkbox.is_visible():
                continue
            timeout = _timeout_ms(budget, _MAX_SHADOW_CLICK_MS)
            if timeout is None:
                return None
            await checkbox.click(timeout=timeout)
            return "a"
    finally:
        for handle in handles:
            with contextlib.suppress(Exception):
                await handle.dispose()
    return None


async def _click_in_frame(frame: Any, budget: Budget) -> str | None:
    """B 段：在挑战帧内按选择器顺序点第一个可见元素。"""
    for selector in _FRAME_CLICK_SELECTORS:
        timeout = _timeout_ms(budget, _MAX_VISIBLE_MS)
        if timeout is None:
            return None
        try:
            locator = frame.locator(selector).first
            if not await locator.is_visible(timeout=timeout):
                continue
            click_timeout = _timeout_ms(budget, _MAX_FRAME_CLICK_MS)
            if click_timeout is None:
                return None
            await locator.click(timeout=click_timeout, force=True)
            return "b"
        except Exception as exc:
            logger.debug("cloudflare click b selector %r failed: %s", selector, type(exc).__name__)
    return None


async def _click_by_coords(frame: Any, budget: Budget) -> str | None:
    """C 段：在页面上按 frameElement 的坐标 hover 再点击。"""
    if _timeout_ms(budget, _MAX_COORD_CLICK_MS) is None:
        return None
    frame_element = await frame.frame_element()
    if frame_element is None:
        return None
    try:
        box = await frame_element.bounding_box()
        width = (box or {}).get("width") or 0
        height = (box or {}).get("height") or 0
        # 源实现只点宽度 > 20 的框：太窄的点位没有意义，直接交给下一段。
        if width <= 20:
            return None
        position = {"x": min(24, width * 0.15), "y": height / 2}
        hover_timeout = _timeout_ms(budget, _MAX_COORD_CLICK_MS)
        if hover_timeout is None:
            return None
        await frame_element.hover(position=position, timeout=hover_timeout)
        click_timeout = _timeout_ms(budget, _MAX_COORD_CLICK_MS)
        if click_timeout is None:
            return None
        await frame_element.click(position=position, timeout=click_timeout)
        return "c"
    finally:
        with contextlib.suppress(Exception):
            await frame_element.dispose()


async def _click_keyboard(page: Any, budget: Budget) -> str | None:
    """D 段：Tab → 200ms → 复核 → Space。"""
    if not await _still_challenging(page):
        return None
    await page.keyboard.press("Tab")
    await budget.sleep(_KEYBOARD_DELAY_MS)
    if budget.expired() or not await _still_challenging(page):
        return None
    await page.keyboard.press("Space")
    return "d"


async def click_cloudflare(
    page: WaitPage,
    budget: Budget,
    *,
    allow_keyboard: bool = True,
) -> str | None:
    """尝试点击 Cloudflare 挑战，返回实际执行的段名 ``"a"|"b"|"c"|"d"`` 或 ``None``。

    返回段名**只表示"点了一下"**，不代表挑战通过；通过与否一律由调用方用
    ``cf_clearance`` / 标题轮询等终态证据判定。

    遍历 ``page.frames``（跳过主帧），对每个 URL 命中挑战标记的 frame 依次尝试
    A、B、C；单帧失败继续下一个帧。全部帧都没命中时才尝试 D（``allow_keyboard``
    为 True 时）。每段的超时都从 ``budget`` 派生，预算耗尽立即返回 ``None``；
    单段异常只记 ``logger.debug`` 并继续下一段，不会抛给等待器。
    """
    if budget.expired():
        return None

    main_frame = getattr(page, "main_frame", None)
    for frame in list(getattr(page, "frames", ()) or ()):
        if frame is main_frame or not _is_challenge_frame(frame):
            continue
        for label, attempt in (
            ("a", _click_shadow),
            ("b", _click_in_frame),
            ("c", _click_by_coords),
        ):
            if budget.expired():
                return None
            try:
                clicked = await attempt(frame, budget)
            except Exception as exc:
                logger.debug("cloudflare click %s failed: %s", label, type(exc).__name__)
                continue
            if clicked is not None:
                return clicked

    if not allow_keyboard or budget.expired():
        return None
    try:
        return await _click_keyboard(page, budget)
    except Exception as exc:
        logger.debug("cloudflare click d failed: %s", type(exc).__name__)
    return None
