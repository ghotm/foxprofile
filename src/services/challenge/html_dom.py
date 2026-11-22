"""用于挑战检测的容错 DOM。

检测只会 *读取* 服务端返回的 HTML，而恶意或有故障的服务端什么都可能发来：空响应体、
非法 UTF-8、被截断的标签、数兆字节的垃圾内容。因此 ``parse_html`` 从不抛异常——它
退化为一个空文档——``Doc`` 的查询行为也贴近浏览器的 ``document.querySelector(All)``，
包括解析树的顶层元素。

lxml 把 HTML 解析成 ``<html>`` 根（裸片段会被包进 ``<body>``），所以每个 selector
都以 ``descendant-or-self`` XPath 求值：根元素自身也保持可匹配，与浏览器的
``document.querySelector("html")`` 完全一致。
"""

from __future__ import annotations

from functools import lru_cache

import lxml.html
from lxml.cssselect import CSSSelector
from lxml.html import HtmlElement

# 解析失败时退化成的文档；它仍可查询，只是没有任何文本。
_EMPTY_DOCUMENT = "<html></html>"


@lru_cache(maxsize=512)
def _xpath(selector: str) -> str:
    # cssselect 生成的相对路径已以 descendant-or-self 轴开头，因此在根元素上
    # 求值会把根元素本身也算进匹配结果。
    return CSSSelector(selector).path


class Doc:
    """一个已解析的文档，只提供检测所需的少量查询。"""

    __slots__ = ("raw",)

    def __init__(self, raw: HtmlElement) -> None:
        self.raw = raw

    def select(self, selector: str) -> list[HtmlElement]:
        """返回所有匹配 ``selector`` 的元素，按文档顺序。"""
        return self.raw.xpath(_xpath(selector))

    def has(self, selector: str) -> bool:
        return bool(self.select(selector))

    def text(self, selector: str | None = None) -> str:
        """首个匹配元素的文本（不给 selector 时取整篇文档），并去掉首尾空白。

        拼接方式遵循 DOM 的 ``textContent``：文本节点之间不插入分隔符，因此被行内
        标签拆开的标记仍保持连续可读。整篇文档模式也会包含 ``<script>``、
        ``<style>``、``<title>`` 的文本（同样与 ``textContent`` 一致）；要近似
        浏览器 ``innerText`` 的可见文本，调用方须先用 ``select`` + ``drop_tree()``
        移除这些节点。
        """
        elements = [self.raw] if selector is None else self.select(selector)[:1]
        return "".join("".join(element.itertext()) for element in elements).strip()


def _empty() -> Doc:
    return Doc(lxml.html.document_fromstring(_EMPTY_DOCUMENT))


def parse_html(html: str | bytes | None) -> Doc:
    """解析 HTML，从不抛异常；任何不可用的输入都变成空 ``Doc``。

    超过 64 KB 的输入会完整解析——检测必须看到页面尾部（挑战脚本常常排在很长的
    body 之后），而 lxml 的 HTML parser 在这里并不是安全边界。
    """
    if html is None:
        return _empty()
    if isinstance(html, bytes):
        if not html.strip():
            return _empty()
    elif not html.strip():
        return _empty()
    try:
        return Doc(lxml.html.document_fromstring(html))
    except Exception:
        # lxml 对空文档抛 ParserError，对无法解码的 bytes 抛 UnicodeDecodeError，
        # 对 NUL/控制字符抛 ValueError；调用方无法针对其中任何一种做补救，
        # 因此全部坍缩为“没有 DOM”。
        return _empty()
