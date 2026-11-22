"""AWS WAF 夹具。

来源：``trawl/packages/tiers/tests/awsWaf.test.ts:10-11``。
"""

# 来源：awsWaf.test.ts:10（JS challenge 中间页）。
AWS_WAF_CHALLENGE_HTML = '<script>window.gokuProps={"key":"x"}</script><script src="https://x.token.awswaf.com/x/challenge.js"></script>'

# 来源：awsWaf.test.ts:11（CAPTCHA 中间页）。
AWS_WAF_CAPTCHA_HTML = '<script>window.gokuProps={"key":"x"}</script><script src="https://x.token.awswaf.com/x/captcha.js"></script>'
