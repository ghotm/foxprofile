"""M3 挑战链的端到端手测：真浏览器、真站点、真 API。

    xvfb-run -a /tmp/opencode/mcpvenv/bin/python tests/e2e/challenge_m3_e2e.py \
        --click-stealth on --port 8123

脚本自己在临时数据目录里起一个 `python -m src.server`，创建一个 profile，
启动浏览器，然后对若干个真实站点调 navigate（先 `handle_challenge=false`
对照返回体形状，再 `handle_challenge=true` 看 `challenge` 结果），
最后停浏览器、删 profile、关服务。

判读要点：
- 普通页应为 `{"type": "none", "resolution": "ok"}`。
- Cloudflare 间歇页在 `--click-stealth on` 时应尽量到 `ok`；`off` 时
  多半停在 `blocked`/`timeout`，这正是 `click_stealth` 的价值证据。
- `handle_challenge=false` 的返回体必须只有 `url` 与 `title` 两个键。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

DEFAULT_URLS = [
    ("normal", "https://example.com/"),
    ("cloudflare", "https://www.scrapingcourse.com/cloudflare-challenge"),
]


def api(base: str, method: str, path: str, body: dict | None = None, timeout: float = 120):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        base + path, data=data, method=method, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            parsed = json.loads(raw) if raw else None
        except ValueError:
            parsed = raw.decode(errors="replace")
        return e.code, parsed


def wait_health(base: str, limit: float = 90.0) -> None:
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        try:
            code, _ = api(base, "GET", "/api/v1/health", timeout=3)
            if code == 200:
                return
        except (urllib.error.URLError, ConnectionError, OSError):
            pass
        time.sleep(0.5)
    raise SystemExit("服务在 90 秒内没有就绪")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--click-stealth", choices=["on", "off"], default="on")
    parser.add_argument("--port", type=int, default=8123)
    parser.add_argument("--url", action="append", default=[], help="额外的 name=url")
    parser.add_argument("--no-defaults", action="store_true", help="只用 --url 给的站点")
    args = parser.parse_args()

    urls = [] if args.no_defaults else list(DEFAULT_URLS)
    for item in args.url:
        name, _, url = item.partition("=")
        urls.append((name or url, url))
    if not urls:
        raise SystemExit("至少要有一个待测站点")

    base = f"http://127.0.0.1:{args.port}"
    name = "e2e-m3"
    tmp = tempfile.mkdtemp(prefix="foxprofile-m3-")

    env = dict(os.environ)
    env.update(
        {
            "FOXPROFILE_API_TOKEN": "",
            "FOXPROFILE_API_HOST": "127.0.0.1",
            "FOXPROFILE_API_PORT": str(args.port),
            "FOXPROFILE_DATA_DIR": f"{tmp}/data",
            "FOXPROFILE_PROFILES_FILE": f"{tmp}/profiles.json",
            "FOXPROFILE_SETTINGS_FILE": f"{tmp}/settings.json",
            "FOXPROFILE_WS_MODE": "1",
            # 挑战页在人机检测上对无头浏览器更苛刻，走有窗口 + Xvfb。
            "FOXPROFILE_HEADLESS": "false",
            "FOXPROFILE_LOG_LEVEL": os.environ.get("FOXPROFILE_LOG_LEVEL", "INFO"),
        }
    )

    log_path = Path(tmp) / "server.log"
    log_file = log_path.open("w")
    server = subprocess.Popen(
        [sys.executable, "-m", "src.server", "--port", str(args.port)],
        cwd=str(ROOT),
        env=env,
        stdout=log_file,
        stderr=subprocess.STDOUT,
    )

    failures: list[str] = []
    try:
        wait_health(base)

        code, created = api(
            base,
            "POST",
            "/api/v1/profiles",
            {"name": name, "click_stealth": args.click_stealth == "on"},
        )
        if code not in (200, 201):
            raise SystemExit(f"建 profile 失败：{code} {created}")
        print(f"profile 就绪：click_stealth={created.get('click_stealth')}")

        code, launched = api(base, "POST", f"/api/v1/browser/{name}/launch", timeout=180)
        if code not in (200, 202):
            raise SystemExit(f"启动浏览器失败：{code} {launched}")
        print(f"浏览器已启动：{launched}")

        print("\n-- handle_challenge=false（对照：返回体只应有 url/title）--")
        code, plain = api(
            base,
            "POST",
            f"/api/v1/browser/{name}/page/navigate",
            {"url": urls[0][1]},
        )
        keys = sorted((plain or {}).keys()) if isinstance(plain, dict) else plain
        print(f"  status={code} keys={keys}")
        if code != 200 or keys != ["title", "url"]:
            failures.append(f"对照请求返回体异常：{code} {keys}")

        print("\n-- handle_challenge=true --")
        for label, url in urls:
            started = time.monotonic()
            code, body = api(
                base,
                "POST",
                f"/api/v1/browser/{name}/page/navigate",
                {"url": url, "handle_challenge": True},
                timeout=180,
            )
            took = time.monotonic() - started
            challenge = body.get("challenge") if isinstance(body, dict) else None
            print(f"  {label:12s} {code} {took:5.1f}s {challenge}")
            if code != 200:
                failures.append(f"{label}: HTTP {code} {body}")
            elif not isinstance(challenge, dict):
                failures.append(f"{label}: 返回体缺 challenge 键")

        api(base, "DELETE", f"/api/v1/browser/{name}/stop", timeout=60)
        api(base, "DELETE", f"/api/v1/profiles/{name}", timeout=30)
    finally:
        api(base, "DELETE", f"/api/v1/browser/{name}/stop", timeout=30)
        server.terminate()
        try:
            server.wait(timeout=20)
        except subprocess.TimeoutExpired:
            server.kill()
        log_file.close()
        print(f"\n临时数据目录：{tmp}（服务日志 {log_path}）")

    if failures:
        print("\n失败项：")
        for item in failures:
            print(f"  - {item}")
        return 1
    print("\n全部检查通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
