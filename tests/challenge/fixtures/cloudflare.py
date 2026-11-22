"""Cloudflare 夹具。

来源：``trawl/packages/tiers/tests/cloudflareDetection.test.ts:6-69``。源文件用
``"content ".repeat(1000)`` 生成填充，这里用等价的 ``"content " * 1000`` 还原；
其余字符逐字复制。
"""

# 来源：cloudflareDetection.test.ts:6（DOM 干净的大页面，靠响应头判定）。
CF_HEADER_PAGE = '<html><title>Welcome</title><body>' + "content " * 1000 + "</body></html>"

# 来源：cloudflareDetection.test.ts:11（大页面上的主动 orchestration 标记）。
CF_PADDING = "content " * 1000
CF_CHL_OPT_SCRIPT = "<script>window._cf_chl_opt={}</script>" + CF_PADDING
CF_CHALLENGE_FORM = '<form id="challenge-form"></form>' + CF_PADDING
CF_ORCHESTRATE_SCRIPT = (
    '<script src="/cdn-cgi/challenge-platform/orchestrate/chl_page/v1"></script>' + CF_PADDING
)

# 来源：cloudflareDetection.test.ts:20（普通大页面上的被动 telemetry）。
CF_PASSIVE_TELEMETRY = (
    "<html><title>Real page</title><body>"
    + "content " * 1000
    + "<script>__CF$cv$params={}</script>"
    + '<script src="/cdn-cgi/challenge-platform/scripts/jsd/main.js"></script>'
    + "</body></html>"
)

# 来源：cloudflareDetection.test.ts:25-37（不得升级为挑战的普通文本/惰性示例）。
CF_INERT_EXAMPLES = (
    "<html><title>Article</title><body><p>Some sites ask you to verify you are human.</p></body></html>",
    "<html><title>Checking delivery status</title><body><p>Your parcel is on its way.</p></body></html>",
    "<html><title>Article</title><body><!-- <script>window._cf_chl_opt={}</script> --></body></html>",
    '<html><title>Article</title><body><pre>&lt;div class="cf-turnstile"&gt;&lt;/div&gt;</pre></body></html>',
    '<html><title>Article</title><body><template><div class="cf-turnstile"></div></template></body></html>',
    '<html><title>Article</title><body><script type="application/json">{"example":"https://challenges.cloudflare.com/turnstile/v0/api.js"}</script></body></html>',
    "<html><title>Article</title><body><!-- <title>Just a moment...</title> --></body></html>",
    '<html><title>Article</title><body><pre>&lt;form id="challenge-form"&gt;&lt;/form&gt;</pre></body></html>',
    '<html><title>Article</title><body><template><form id="challenge-form"></form></template></body></html>',
    "<html><title>Article</title><body><!-- <script>__CF$cv$params={}</script> --></body></html>",
    "<html><body><noscript><title>Just a moment...</title></noscript><p>Article</p></body></html>",
    '<html><body><script type="module;example">window._cf_chl_opt={}</script><p>Article</p></body></html>',
    '<html><body><script TYPE="application/json">{"_cf_chl_opt":{}}</script><p>Article</p></body></html>',
)

# 来源：cloudflareDetection.test.ts:47-50（识别的 interstitial 标题）。
CF_CHALLENGE_TITLES = (
    "Just a moment...",
    "Please wait",
    "Checking your browser before accessing example.test",
    "Attention Required! | Cloudflare",
)

# 来源：cloudflareDetection.test.ts:52（标题命中的完整页面）。
CF_TITLE_INTERSTITIAL = (
    "<html><title>Just a moment...</title><body>Checking...</body></html>"
)

# 来源：cloudflareDetection.test.ts:56-62（活动的 Turnstile 标记）。
CF_TURNSTILE_MARKUP = (
    '<div class="cf-turnstile" data-sitekey="test"></div>',
    "<div class='contact cf-turnstile' data-sitekey='test'></div>",
    '<script src="https://challenges.cloudflare.com/turnstile/v0/api.js"></script>',
    '<iframe src="https://challenges.cloudflare.com/turnstile/v0/test"></iframe>',
    '<iframe src="/cdn-cgi/challenge-platform/h/b/turnstile/test"></iframe>',
    '<div CLASS="contact cf-turnstile" data-sitekey="test"></div>',
    '<script SRC="https://challenges.cloudflare.com/turnstile/v0/api.js"></script>',
)

# 来源：cloudflareDetection.test.ts:68-69（属性名大小写不敏感但仍有效）。
CF_CASE_INSENSITIVE_MARKUP = (
    '<div ID="cf-error-details">Access denied</div>',
    '<script SRC="/cdn-cgi/challenge-platform/orchestrate/chl_page/v1"></script>',
)

# 合成夹具：来源为 detect.ts:115-129 描述的“lean CF challenge stub”——标题与正文
# 皆空，只剩 challenge-platform 的 bootstrap 脚本。trawl 没有对应的逐字常量。
CF_LEAN_STUB = (
    "<html><head><title></title></head><body>"
    '<script src="/cdn-cgi/challenge-platform/scripts/jsd/main.js"></script>'
    '<script>window.__CF$cv$params={r:"abc",t:"def"}</script>'
    "</body></html>"
)
