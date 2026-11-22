"""挑战等待器集合。

每个等待器只依赖 ``page`` 上的少数几个方法（见 ``base.WaitPage``），因此可以用
fake page 完整单测；真正的浏览器接线在 M3 做。
"""

from __future__ import annotations

from .akamai import wait_akamai
from .anubis_wait import wait_anubis
from .awswaf import wait_awswaf
from .cloudflare import wait_cloudflare
from .datadome import wait_datadome
from .ddosguard import wait_ddosguard
from .imperva import wait_imperva
from .turnstile_widget import wait_turnstile_widget
from .visible import wait_visible

__all__ = [
    "wait_akamai",
    "wait_anubis",
    "wait_awswaf",
    "wait_cloudflare",
    "wait_datadome",
    "wait_ddosguard",
    "wait_imperva",
    "wait_turnstile_widget",
    "wait_visible",
]
