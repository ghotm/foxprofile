"""页面内 widget 的 HTML 预筛通道：命中标记之后才允许看页面。

GeeTest 在任何响应里都会被检测器判成 ``none``（它没有自己的 ``ChallengeType``），
所以"普通页面"与"带 GeeTest 的页面"只能靠一次便宜的 HTML 正则区分。正则未命中时
这里立即返回 ``ok``——语义是**未尝试**，不是求解成功；调用方（router）照样会跑
终态复核，但页面本身不会被多问一次，普通页面因此不付额外的 ``evaluate``。

命中之后按 ``EMBEDDED_SOLVERS`` 顺序发现并求解：发现与求解共用调用方给的同一个
``Budget``，不在这里新建预算。求解结果原样回传（``ok`` / ``captcha-required`` /
``timeout``）；发现不到 widget 也算未尝试，返回 ``ok``。
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from typing import Any

from src.services.challenge.budget import Budget
from src.services.challenge.types import Resolution

from .geetest import has_geetest_slide, solve_geetest

# 与 ``detect`` 侧的厂商标记无关：这是"页面里可能有 GeeTest"的廉价证据，命中才
# 值得调用页面探针。源实现写作 JS 正则 ``/geetest|gt_container|initGeetest/i``；
# Python 侧去掉分隔符，改用 ``re.IGNORECASE``。
_EMBEDDED_MARKER = re.compile(r"geetest|gt_container|initGeetest", re.IGNORECASE)

# (名字, 发现函数, 求解函数)。发现函数返回 ``False`` 时视为未尝试。
EmbeddedSolver = tuple[
    str,
    Callable[[Any, Budget], Awaitable[bool]],
    Callable[[Any, Budget], Awaitable[Resolution]],
]

EMBEDDED_SOLVERS: tuple[EmbeddedSolver, ...] = (("geetest", has_geetest_slide, solve_geetest),)


def has_embedded_marker(html: str | bytes | None) -> bool:
    """HTML 里是否有 embedded 通道认得出来的标记（大小写不敏感）。"""
    if isinstance(html, (bytes, bytearray)):
        html = bytes(html).decode("utf-8", "replace")
    return bool(_EMBEDDED_MARKER.search(html or ""))


async def solve_embedded(page: Any, budget: Budget, html: str | bytes | None) -> Resolution:
    """预筛命中后依次发现并驱动页面内 widget，返回统一 resolution。

    ``html`` 与 :func:`has_embedded_marker` 保持同一契约：接受 ``str``、``bytes``
    或 ``None``，由标记函数自行解码/归一化。没有标记时不碰 ``page``（一次
    ``evaluate`` 都不发）；命中但没有 widget 时同样返回 ``ok``，把"未尝试"与
    "已解出"留给调用方的终态复核去区分。
    """
    if not has_embedded_marker(html):
        return "ok"

    for _name, has_widget, solve in EMBEDDED_SOLVERS:
        if not await has_widget(page, budget):
            continue
        return await solve(page, budget)
    return "ok"


__all__ = ["EMBEDDED_SOLVERS", "has_embedded_marker", "solve_embedded"]
