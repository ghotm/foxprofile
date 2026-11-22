"""reCAPTCHA 夹具。

来源：``trawl/packages/tiers/tests/recaptchaDetection.test.ts:4-50``。
"""

# 来源：recaptchaDetection.test.ts:4（v3 render 脚本；不得单独构成挑战）。
RECAPTCHA_V3_RENDER_SCRIPT = (
    "https://www.google.com/recaptcha/api.js?render=6Leez8oZAAAAABJqF0uuw35s7N50I1pZkIJBO1QT"
)

# 来源：recaptchaDetection.test.ts:9（missav.ws 回归：普通大页面加载 v3）。
RECAPTCHA_V3_LARGE_PAGE = (
    "<html><body>"
    + "content " * 1000
    + f"<script>script.src = '{RECAPTCHA_V3_RENDER_SCRIPT}'</script>"
    + "content " * 500
    + "</body></html>"
)

# 来源：recaptchaDetection.test.ts:15（只引用 v3 render API 的极小页面）。
RECAPTCHA_V3_TINY_PAGE = (
    f'<html><body><script src="{RECAPTCHA_V3_RENDER_SCRIPT}"></script></body></html>'
)

# 来源：recaptchaDetection.test.ts:19（可见的 v2 checkbox shell）。
RECAPTCHA_V2_SHELL = (
    '<html><body><div class="g-recaptcha" data-sitekey="owned"></div></body></html>'
)

# 来源：recaptchaDetection.test.ts:24（无 widget 标记的 v2 API shell）。
RECAPTCHA_V2_API = (
    '<html><body><script src="https://www.google.com/recaptcha/api.js"></script></body></html>'
)

# 来源：recaptchaDetection.test.ts:31（v2 anchor iframe）。
RECAPTCHA_V2_ANCHOR = (
    '<html><body><iframe src="https://www.recaptcha.net/recaptcha/api2/anchor?k=owned">'
    "</iframe></body></html>"
)

# 来源：recaptchaDetection.test.ts:44（显式 v2 渲染，无静态 widget 标记）。
RECAPTCHA_V2_EXPLICIT = (
    '<html><script src="https://www.google.com/recaptcha/api.js?onload=ready&render=explicit">'
    "</script></html>"
)

# 来源：recaptchaDetection.test.ts:49（同一页面同时加载 v2 与 v3）。
RECAPTCHA_V2_AND_V3 = (
    f'<script src="{RECAPTCHA_V3_RENDER_SCRIPT}"></script>'
    '<script src="https://www.google.com/recaptcha/api.js"></script>'
)
