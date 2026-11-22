"""Imperva / Incapsula 夹具。

来源：``trawl/packages/tiers/tests/impervaDetection.test.ts:6-82``。源文件中的
``"x".repeat(n)`` 用等价的 Python 乘法还原，其余字符逐字复制。
"""

# 来源：impervaDetection.test.ts:6-10（文档页反例）。
IMPERVA_DOCS = """<html><head><title>Tiered execution | TRAWL</title></head><body><article>
<h2>Imperva/Incapsula challenges</h2><p>Imperva's <code>reese84</code> and <code>___utmvc</code> cookies
are produced by JavaScript. The identifiers visid_incap_, incap_ses_ and nlbi_ identify cookies.</p>
<pre>&lt;iframe src="/_Incapsula_Resource?test=1"&gt;&lt;/iframe&gt;</pre>
<p>Reports include an Incapsula incident ID.</p></article></body></html>"""

# 来源：impervaDetection.test.ts:11-12（iframe 墙）。
IMPERVA_IFRAME_WALL = (
    '<html><body><iframe src="/_Incapsula_Resource?SWUDNSAI=1">'
    "Incapsula incident ID: 123456-789</iframe></body></html>"
)

# 来源：impervaDetection.test.ts:13（脚本墙）。
IMPERVA_SCRIPT_WALL = (
    '<html><body><script src="/_Incapsula_Resource?challenge=1"></script></body></html>'
)

# 来源：impervaDetection.test.ts:14-15（sensor 墙）。
IMPERVA_SENSOR_WALL = (
    '<html><body><script>document.cookie = "___utmvc=" + token; location.reload();'
    "</script></body></html>"
)

# 来源：impervaDetection.test.ts:16（CDN 身份响应头）。
IMPERVA_HEADERS = {"X-Iinfo": "test-routing-info", "X-CDN": "Incapsula"}

# 来源：impervaDetection.test.ts:29-48（不得判为挑战的普通内容）。
IMPERVA_ORDINARY = (
    IMPERVA_DOCS,
    "reese84",
    "___utmvc",
    "Incapsula incident ID: 123",
    '{"cookie":"reese84"}',
    "<p>reese84</p>",
    "<p>visid_incap_ incap_ses_ nlbi_ ___utmvc</p>",
    "<p>Incapsula incident ID</p>",
    "<html><head><title>Imperva documentation</title></head><body>Incapsula incident ID: 123456-789</body></html>",
    '<html><body><script>const example = "reese84";</script>Article</body></html>',
    '<html><body><script type="application/json">{"reese84":{}}</script></body></html>',
    "<html><body><iframe src=\"javascript:alert('/_Incapsula_Resource')\"></iframe>Article</body></html>",
    "<html><body>"
    + "Article content. " * 100
    + '<script>document.cookie="reese84="+token;</script></body></html>',
    '<html><body><!-- <iframe src="/_Incapsula_Resource?test=1"></iframe> -->Article</body></html>',
    '<html><body><template><iframe src="/_Incapsula_Resource?test=1"></iframe></template>Article</body></html>',
    '<html><body><noscript><iframe src="/_Incapsula_Resource?test=1"></iframe></noscript>Article</body></html>',
    '<html><body><script type="application/json">{"cookie":"reese84"}</script>Article</body></html>',
    '<html><body><p>Article</p><a href="/_Incapsula_Resource?example=1">Example</a></body></html>',
    "<html><body>"
    + "Article content. " * 100
    + '<script src="/_Incapsula_Resource?SWJIYLWA=1"></script></body></html>',
)

# 来源：impervaDetection.test.ts:64-76（必须保留的可执行挑战检测）。
IMPERVA_CHALLENGES = (
    IMPERVA_IFRAME_WALL,
    IMPERVA_SCRIPT_WALL,
    "<html><head><title>Security check</title></head><body><p>"
    + "Please complete verification to access this site. " * 20
    + '</p><script src="/_Incapsula_Resource?challenge=1"></script></body></html>',
    "<html><head><title>Request unsuccessful</title></head><body>Incapsula incident ID: 123456-789</body></html>",
    "<html><body><script TYPE=text/javascript SRC=/_Incapsula_Resource?test=1></script></body></html>",
    '<html><body><iframe src="/_Incapsula_Resource?x=1&amp;y=2"></iframe></body></html>',
    '<html><body><script type="module">document.cookie="reese84="+token;</script></body></html>',
    IMPERVA_SENSOR_WALL,
    '<script>document.cookie="___utmvc="+token;</script>',
    "<html><body><script>window.reese84 = {challenge: true};</script></body></html>",
    "<html><body><IFRAME SRC=https://example.test/_INCAPSULA_RESOURCE?x=1></IFRAME></body></html>",
    "<html><head><script>"
    + "var x=1;" * 1000
    + ';document.cookie="___utmvc="+token;</script></head><body></body></html>',
)
