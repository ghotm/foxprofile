"""A forgiving DOM for challenge detection.

Detection only ever *reads* a server's HTML, and a hostile or broken server can
send anything: empty bodies, invalid UTF-8, truncated tags, megabytes of junk.
``parse_html`` therefore never raises — it degrades to an empty document — and
``Doc`` queries behave like ``document.querySelector(All)`` in a browser,
including the top-level element of the parsed tree.

lxml parses HTML into an ``<html>`` root (wrapping bare fragments in
``<body>``), which is why every selector is evaluated as a
``descendant-or-self`` XPath: the root element itself stays matchable, exactly
as a browser's ``document.querySelector("html")`` is.
"""

from __future__ import annotations

from functools import lru_cache

import lxml.html
from lxml.cssselect import CSSSelector
from lxml.html import HtmlElement

# What a failed parse degrades to; it is queryable and has no text.
_EMPTY_DOCUMENT = "<html></html>"


@lru_cache(maxsize=512)
def _xpath(selector: str) -> str:
    # cssselect emits relative paths that already start at descendant-or-self,
    # so evaluating them on the root includes the root element.
    return CSSSelector(selector).path


class Doc:
    """A parsed document with the handful of queries detection needs."""

    __slots__ = ("raw",)

    def __init__(self, raw: HtmlElement) -> None:
        self.raw = raw

    def select(self, selector: str) -> list[HtmlElement]:
        """All elements matching ``selector``, in document order."""
        return self.raw.xpath(_xpath(selector))

    def has(self, selector: str) -> bool:
        return bool(self.select(selector))

    def text(self, selector: str | None = None) -> str:
        """Text of the first match (or the whole document), outer whitespace trimmed.

        Concatenation follows the DOM's ``textContent``: no separator is added
        between text nodes, so a marker split by inline markup stays readable
        only if the server also split it in a real page.
        """
        elements = [self.raw] if selector is None else self.select(selector)[:1]
        return "".join("".join(element.itertext()) for element in elements).strip()


def _empty() -> Doc:
    return Doc(lxml.html.document_fromstring(_EMPTY_DOCUMENT))


def parse_html(html: str | bytes | None) -> Doc:
    """Parse HTML, never raising; anything unusable becomes an empty ``Doc``.

    Inputs above 64 KB are parsed in full — detection must see the tail of a
    page (a challenge script often sits after a long body), and lxml's HTML
    parser is not a security boundary here.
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
        # lxml raises ParserError for empty documents, UnicodeDecodeError for
        # bytes it cannot decode, and ValueError for NUL/control characters;
        # a caller cannot act on any of them, so all collapse to "no DOM".
        return _empty()
