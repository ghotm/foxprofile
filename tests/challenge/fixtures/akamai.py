"""Akamai 夹具。

来源：``trawl/packages/tiers/tests/akamai.test.ts:6-26``。
"""

# 来源：akamai.test.ts:6-15（Behavioral Detection interstitial，保留首尾换行）。
AKAMAI_INTERSTITIAL = """
  <html>
    <body>
      <div id="sec-if-cpt-container" class="behavioral-content">
        <button id="progress-button">Press and hold</button>
      </div>
      <footer>Powered and protected by Akamai</footer>
    </body>
  </html>
"""

# 来源：akamai.test.ts:24（普通大页面上的被动 telemetry）。
AKAMAI_PASSIVE_PAGE = (
    "<html><body>"
    + "real content " * 400
    + '<script src="https://akamai.com/sec-cpt.js"></script>'
    + "</body></html>"
)
