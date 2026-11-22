"""页面内 PoW captcha widget 的触发式求解器（ALTCHA / Friendly Captcha / CAP）。

这些求解器只驱动 widget 自己的 JavaScript，**不写回**隐藏 input：token 是
widget 生成的，它拿到结果后会自己填进表单；Python 侧再写一遍只会和它的内部状态
打架（源实现同样如此，见各模块 docstring 的行号对照）。

每个求解器只依赖 ``page`` 上少数几个方法（``evaluate`` / ``locator``），因此可以用
fake page 完整单测，不 import playwright。分派接线（router）在任务 6。
"""

from __future__ import annotations

from .altcha import solve_altcha
from .cap import solve_cap
from .friendly import solve_friendly

__all__ = ["solve_altcha", "solve_cap", "solve_friendly"]
