"""DataDome 夹具。

来源：``trawl/packages/tiers/tests/fixtures/datadome.ts:3-28``。
"""

# 来源：fixtures/datadome.ts:3-7（Device Check interstitial，i.js）。
DATADOME_INTERSTITIAL = """<html><head><title>example.test</title>
<style>#cmsg{animation: A 1.5s;}@keyframes A{0%{opacity:0;}99%{opacity:0;}100%{opacity:1;}}</style></head>
<body style="margin:0"><p id="cmsg">Please enable JS and disable any ad blocker</p>
<script data-cfasync="false">var dd={'rt':'i','cid':'AHrlqAAAAAMACAOLE2sBBRMATaDxmw==','hsh':'13C44BAB3C9D728ABD66E2A9F0233C','b':1501854,'s':48047,'host':'geo.captcha-delivery.com'}</script>
<script data-cfasync="false" src="https://ct.captcha-delivery.com/i.js"></script></body></html>"""

# 来源：fixtures/datadome.ts:9-12（交互式滑块，c.js）。
DATADOME_CAPTCHA = """<html><head><title>example.test</title></head>
<body style="margin:0"><p id="cmsg">Please enable JS and disable any ad blocker</p>
<script data-cfasync="false">var dd={'rt':'c','cid':'AHrlqAAAAAMAo6M9v7QAWXJFuQ==','hsh':'A55FBF4311ED6F1BF9911EB71931D5','b':1239798,'s':17434,'host':'geo.captcha-delivery.com'}</script>
<script data-cfasync="false" src="https://ct.captcha-delivery.com/c.js"></script></body></html>"""

# 来源：fixtures/datadome.ts:15（XHR 形态的 captcha JSON）。
DATADOME_JSON_CAPTCHA = """{"url":"https://geo.captcha-delivery.com/captcha/?initialCid=AHrlqAAAAAMAo6M9v7QAWXJFuQ%3D%3D&hash=A55FBF4311ED6F1BF9911EB71931D5&cid=nfMz~sT3&t=fe&referer=https%3A%2F%2Fexample.test%2F&s=17434&e=8b4b"}"""

# 来源：fixtures/datadome.ts:18（t=bv 硬拦截 JSON）。
DATADOME_JSON_HARD_BLOCK = """{"url":"https://geo.captcha-delivery.com/captcha/?initialCid=AHrlqAAAAAMAo6M9v7QAWXJFuQ%3D%3D&hash=A55FBF4311ED6F1BF9911EB71931D5&cid=nfMz~sT3&t=bv&referer=https%3A%2F%2Fexample.test%2F&s=17434&e=8b4b"}"""

# 来源：fixtures/datadome.ts:21-23（普通页：client tag 出现在每个页面上）。
DATADOME_TAGGED_PAGE = """<html><head><title>Shop</title>
<script src="https://js.datadome.co/tags.js" async></script></head>
<body><h1>Results</h1><p>12 items</p></body></html>"""

# 来源：fixtures/datadome.ts:28（真实 idealista.it 硬拦截：t 在 dd 对象里）。
DATADOME_HTML_HARD_BLOCK = """<html lang="it"><head><title>idealista.it</title><style>#cmsg{animation: A 1.5s;}@keyframes A{0%{opacity:0;}99%{opacity:0;}100%{opacity:1;}}</style></head><body style="margin:0"><p id="cmsg">Please enable JS and disable any ad blocker</p><script data-cfasync="false">var dd={'rt':'c','cid':'AHrlqAAAAAMA_OZ7HfRgX2wAufK3kA==','hsh':'AC81AADC3279CA4C7B968B717FBB30','t':'bv','qp':'','s':17156,'e':'3ce1daac82b52b53723d1cea77f9f9f2','host':'geo.captcha-delivery.com','cookie':'3VF_ImHd7bW6O63Zb~4Kxl0LtFajjaBn'}</script><script data-cfasync="false" src="https://ct.captcha-delivery.com/c.js"></script></body></html>"""
