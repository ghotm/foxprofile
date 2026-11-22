"""页面内 captcha widget 的触发式求解器（ALTCHA / Friendly Captcha / CAP / 数美 / GeeTest）。

这些求解器只驱动 widget 自己的 JavaScript，**不写回**隐藏 input：token 是
widget 生成的，它拿到结果后会自己填进表单；Python 侧再写一遍只会和它的内部状态
打架（源实现同样如此，见各模块 docstring 的行号对照）。

GeeTest 与数美需要看截图：图像分析在 ``geetest_image`` / ``shumei_image``（纯
Pillow、可离线单测），驱动层只负责发现 widget、取图、点击与等待结果。GeeTest
没有独立的 ``ChallengeType``，通过 :mod:`.embedded` 的 HTML 预筛通道接入。

每个求解器只依赖 ``page`` 上少数几个方法（``evaluate`` / ``locator`` / ``mouse`` /
``screenshot``），因此可以用 fake page 完整单测，不 import playwright。分派接线在
``router``。
"""

from __future__ import annotations

from .altcha import solve_altcha
from .cap import solve_cap
from .embedded import solve_embedded
from .friendly import solve_friendly
from .geetest import has_geetest_slide, solve_geetest
from .geetest_image import find_geetest_notch, match_geetest_piece
from .shumei import has_shumei_widget, solve_shumei
from .shumei_image import ShumeiTarget, analyze_click_captcha

__all__ = [
    "ShumeiTarget",
    "analyze_click_captcha",
    "find_geetest_notch",
    "has_geetest_slide",
    "has_shumei_widget",
    "match_geetest_piece",
    "solve_altcha",
    "solve_cap",
    "solve_embedded",
    "solve_friendly",
    "solve_geetest",
    "solve_shumei",
]
