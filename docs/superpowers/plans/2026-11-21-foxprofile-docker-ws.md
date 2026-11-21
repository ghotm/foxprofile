# FoxProfile Docker 化与 WS 接入实现计划

> **面向 AI 代理的工作者：** 必需子技能：使用 subagent-driven-development（推荐）或 executing-plans 逐任务实现此计划。步骤使用复选框（`- [ ]`）语法来跟踪进度。

**目标：** 把 foxprofile 改造为 Docker 单容器部署，Web 面板统一管理，per-profile noVNC、单一 WS 控制面（共享持久 context + 守门代理）、验证码求解。

**架构：** server 模式下每个 profile 由 node 启动脚本以 `launchServer` 起一个共享持久 context 的浏览器；守门代理单端口按路径路由并拦截破坏性协议帧；REST/MCP 作为该 WS 的派生客户端；桌面 Flet 路径原样保留。

**技术栈：** Python 3.10+ / FastAPI / aiohttp / Playwright 1.62.0 / camoufox 0.5.7 / playwright-captcha / Xvfb + x11vnc + websockify / Docker

**规格：** `docs/superpowers/specs/2026-11-21-foxprofile-docker-design.md`（执行者两份都读）

## 全局约束

- Python >= 3.10；`playwright==1.62.0`（camoufox 要求 `<1.63`，playwright-captcha 要求 `>=1.52.0`）。
- ruff line-length 100，target py310；pytest testpaths = `tests` + `chrome_engine/tests` 必须全绿。
- 公开仓库：示例/测试用文档 IP 与假数据，禁止密钥入库；CHANGELOG `[Unreleased]`；README.md 与 README.vi.md 双语同步。
- 不改 `camoufox/`、`camoufox-connector/`、`Boterdrop-Solver/`、`playwright-captcha/` 的源码。
- 桌面 Flet 路径（`src/main.py` / `src/ui/**`）不改动；新功能只在 server 模式（`WS_MODE=1`）生效。
- 所有数据写在挂载卷内；任何迁移幂等、失败先备份、绝不静默删重建。

## 审查重点（Review Focus）

1. 外部 Python 客户端用 `with sync_playwright()` 正常退出时会自动 `browser.close()` —— 必须收到“伪造成功”并干净断开，不抛异常、不挂起。
2. 旧 data 卷 + 全新镜像：`profiles.json` 缺新字段、卷属主与容器 UID 不一致 —— 加载后开关默认关、数据不丢、迁移可重复执行。
3. 外部客户端关闭最后一个页面 —— 会话按原语义结束，cookie 已落盘，node launch-server 不残留。
4. 第二个客户端用 `newContext()` 或 `browser.new_page()`（协议 `newPage`，guid=browser）绕过独占 —— 两者都必须被拒绝。
5. noVNC 缺 token / 错 token —— 页面与 ws 握手都返回 401；VNC 二进制帧不得按文本处理。

---

### 任务 1：per-profile 开关（模型 / 持久化 / REST）

**文件：**
- 修改：`src/models/profile.py`
- 修改：`src/services/profile/manager.py`
- 修改：`src/api/schemas/profiles.py`
- 修改：`src/api/routes/profiles.py`
- 修改：`src/interfaces/protocols.py`
- 测试：`tests/test_profile_flags.py`

- [ ] **步骤 1：编写失败的测试**

```python
# tests/test_profile_flags.py
import json

from src.models.profile import Profile
from src.services.profile.manager import ProfileManager


def test_old_profile_file_loads_new_flags_as_false(tmp_path, monkeypatch):
    data = {"alice": {"name": "alice", "proxy": "", "os_type": "windows", "engine": "camoufox"}}
    (tmp_path / "profiles.json").write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("src.services.profile.manager.PROFILES_FILE", "profiles.json")
    pm = ProfileManager()
    assert pm.profiles["alice"].novnc is False
    assert pm.profiles["alice"].captcha is False


def test_update_profile_keeps_flags_when_not_given(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("src.services.profile.manager.PROFILES_FILE", "profiles.json")
    pm = ProfileManager()
    pm.add_profile("bob", "", "windows", None, None, "camoufox", novnc=True, captcha=False)
    pm.update_profile("bob", "bob", "", "windows", None, None, novnc=True, captcha=True)
    assert pm.profiles["bob"].captcha is True
    assert Profile(**pm.profiles["bob"].to_dict()).novnc is True
```

- [ ] **步骤 2：运行测试验证失败**

运行：`pytest tests/test_profile_flags.py -v`
预期：FAIL，`TypeError: Profile.__init__() got an unexpected keyword argument 'novnc'`

- [ ] **步骤 3：实现字段与透传**

`Profile` 增加 `novnc: bool = False`、`captcha: bool = False`（放在 `engine` 之后，保证 `to_dict()` 自动带上）。`ProfileManager._load_profiles()` 的 `clean_data` 补 `novnc=bool(raw.get("novnc", False))`、`captcha=bool(raw.get("captcha", False))`；`add_profile`/`update_profile` 末尾各加两个带默认值的参数并写入。`ProfileCreate`/`ProfileUpdate`/`ProfileResponse` 同步加字段；`routes/profiles.py` 的创建、PATCH、响应构造逐处透传；`IProfileManager` 协议签名同步。

- [ ] **步骤 4：运行测试验证通过**

运行：`pytest tests/test_profile_flags.py -v`
预期：PASS（2 passed）

- [ ] **步骤 5：Commit**

```bash
git add src/models/profile.py src/services/profile/manager.py src/api/schemas/profiles.py src/api/routes/profiles.py src/interfaces/protocols.py tests/test_profile_flags.py
git commit -m "feat: add per-profile novnc and captcha flags"
```

---

### 任务 2：新配置项与依赖钉版

**文件：**
- 修改：`src/core/config.py`
- 修改：`requirements.txt`
- 修改：`pyproject.toml`
- 测试：`tests/test_config_ws.py`

- [ ] **步骤 1：编写失败的测试**

```python
# tests/test_config_ws.py
from src.core import config


def test_ws_defaults(monkeypatch):
    monkeypatch.delenv("FOXPROFILE_WS_PORT", raising=False)
    assert config.WS_PORT == 9300
    assert config.WS_INTERNAL_PORT == 9301
    assert config.PUBLIC_WS_HOST == ""
    assert config.NOVNC_RESOLUTION == "1280x800x24"
    assert config.WS_MODE is False


def test_ws_mode_env(monkeypatch):
    monkeypatch.setenv("FOXPROFILE_WS_MODE", "1")
    import importlib

    assert importlib.reload(config).WS_MODE is True
```

- [ ] **步骤 2：运行测试验证失败**

运行：`pytest tests/test_config_ws.py -v`
预期：FAIL，`AttributeError: module 'src.core.config' has no attribute 'WS_PORT'`

- [ ] **步骤 3：实现配置**

`src/core/config.py` 追加：`WS_MODE = _env("WS_MODE", "") == "1"`、`WS_PORT = int(_env("WS_PORT", "9300"))`、`WS_INTERNAL_PORT = int(_env("WS_INTERNAL_PORT", "9301"))`、`PUBLIC_WS_HOST = _env("PUBLIC_WS_HOST", "")`、`NOVNC_RESOLUTION = _env("NOVNC_RESOLUTION", "1280x800x24")`、`TWOCAPTCHA_API_KEY = _env("TWOCAPTCHA_API_KEY", "")`、`SCHEMA_VERSION = 2`。`requirements.txt` 增加 `playwright==1.62.0`、`playwright-captcha`、`aiofiles`；`pyproject.toml` 的 ruff/pytest 配置不动。

- [ ] **步骤 4：运行测试验证通过**

运行：`pytest tests/test_config_ws.py -v`
预期：PASS（2 passed）

- [ ] **步骤 5：Commit**

```bash
git add src/core/config.py requirements.txt pyproject.toml tests/test_config_ws.py
git commit -m "feat: add ws and novnc configuration"
```

---

### 任务 3：node 启动脚本与 Python 侧封装

**文件：**
- 创建：`src/services/browser/launch_server.js`
- 创建：`src/services/browser/ws_launch.py`
- 测试：`tests/test_ws_launch.py`

- [ ] **步骤 1：编写失败的测试**

```python
# tests/test_ws_launch.py
from src.services.browser.ws_launch import camelize_options, build_server_options, parse_ws_line


def test_camelize_keeps_leading_underscore():
    out = camelize_options({"firefox_user_prefs": {"a": 1}, "_sharedBrowser": True})
    assert out == {"firefoxUserPrefs": {"a": 1}, "_sharedBrowser": True}


def test_build_server_options_adds_persistent_shared(tmp_path):
    opts = build_server_options(
        base={"executable_path": "/x/firefox", "headless": False},
        profile_dir=tmp_path,
        display=":99",
    )
    assert opts["_userDataDir"] == str(tmp_path)
    assert opts["_sharedBrowser"] is True
    assert opts["env"]["DISPLAY"] == ":99"
    assert "humanize" not in opts


def test_parse_ws_line():
    assert parse_ws_line("Websocket endpoint: ws://127.0.0.1:45123/abc") == "ws://127.0.0.1:45123/abc"
    assert parse_ws_line("noise") is None
```

- [ ] **步骤 2：运行测试验证失败**

运行：`pytest tests/test_ws_launch.py -v`
预期：FAIL，`ModuleNotFoundError: No module named 'src.services.browser.ws_launch'`

- [ ] **步骤 3：实现**

`launch_server.js`：从 stdin 读一行 base64 JSON，`playwright.firefox.launchServer({...options})`，成功后 `console.log("WS:" + port)` 与 `console.log("Websocket endpoint: " + server.wsEndpoint())`，`process.stdin.resume()`，`stdin end` → `server.close()`，启动失败打印 `LAUNCH_FAILED: <msg>` 并 `exit(1)`；`require` 的 driver 路径由第二个 argv 传入。

`ws_launch.py`：
- `camelize_options(d: dict) -> dict`：保留下划线开头的键原样，其余 snake→camel。
- `build_server_options(base, profile_dir, display) -> dict`：camel 化 base，`env` 里设 `DISPLAY=display`，追加 `_userDataDir`、`_sharedBrowser=True`，删除 `humanize`。
- `parse_ws_line(line) -> str | None`。
- `node_executable() -> str`：`from playwright._impl._driver import compute_driver_executable`，取返回的 node 路径（1.62 返回 tuple）。
- `spawn_server(profile_name, options, log) -> WsServer`：`WsServer(proc, ws_url, port)`；`async stop()` 先关 stdin、等待 `wait_for` 5s，超时 `terminate`。
- 用 `_safe_print` 风格把 `WS:<port>` 上报（沿用现有 stdout 协议）。

- [ ] **步骤 4：运行测试验证通过**

运行：`pytest tests/test_ws_launch.py -v`
预期：PASS（3 passed）

- [ ] **步骤 5：Commit**

```bash
git add src/services/browser/launch_server.js src/services/browser/ws_launch.py tests/test_ws_launch.py
git commit -m "feat: add shared persistent launch server wrapper"
```

---

### 任务 4：协议判定与 guid 注册表（纯函数）

**文件：**
- 创建：`src/services/browser/ws_protocol.py`
- 测试：`tests/test_ws_protocol.py`

- [ ] **步骤 1：编写失败的测试**

```python
# tests/test_ws_protocol.py
from src.services.browser.ws_protocol import GuidRegistry, Decision, decide


def test_registry_learns_types():
    reg = GuidRegistry()
    reg.observe({"guid": "b1", "method": "__create__", "params": {"type": "Browser"}})
    reg.observe({"guid": "c1", "method": "__create__", "params": {"type": "BrowserContext"}})
    assert reg.type_of("b1") == "Browser"
    assert reg.type_of("c1") == "BrowserContext"
    reg.observe({"guid": "c1", "method": "__dispose__"})
    assert reg.type_of("c1") is None


def test_new_context_on_browser_is_rejected():
    reg = GuidRegistry()
    reg.observe({"guid": "b1", "method": "__create__", "params": {"type": "Browser"}})
    d = decide({"id": 1, "guid": "b1", "method": "newContext"}, reg)
    assert d.kind == "reject"
    assert d.error_name == "ProfileBusyError"


def test_new_page_on_browser_is_rejected_but_on_context_allowed():
    reg = GuidRegistry()
    reg.observe({"guid": "b1", "method": "__create__", "params": {"type": "Browser"}})
    reg.observe({"guid": "c1", "method": "__create__", "params": {"type": "BrowserContext"}})
    assert decide({"id": 2, "guid": "b1", "method": "newPage"}, reg).kind == "reject"
    assert decide({"id": 3, "guid": "c1", "method": "newPage"}, reg).kind == "forward"


def test_browser_close_is_forged_success_and_context_close_rejected():
    reg = GuidRegistry()
    reg.observe({"guid": "b1", "method": "__create__", "params": {"type": "Browser"}})
    reg.observe({"guid": "c1", "method": "__create__", "params": {"type": "BrowserContext"}})
    d = decide({"id": 4, "guid": "b1", "method": "close"}, reg)
    assert (d.kind, d.forged_result) == ("forge_success", {})
    assert decide({"id": 5, "guid": "c1", "method": "close"}, reg).kind == "reject"


def test_api_name_is_used_when_guid_unknown():
    reg = GuidRegistry()
    d = decide(
        {"id": 6, "guid": "?", "method": "close", "metadata": {"apiName": "Browser.close"}},
        reg,
    )
    assert d.kind == "forge_success"


def test_page_close_forwards():
    reg = GuidRegistry()
    reg.observe({"guid": "p1", "method": "__create__", "params": {"type": "Page"}})
    assert decide({"id": 7, "guid": "p1", "method": "close"}, reg).kind == "forward"
```

- [ ] **步骤 2：运行测试验证失败**

运行：`pytest tests/test_ws_protocol.py -v`
预期：FAIL，`ModuleNotFoundError`

- [ ] **步骤 3：实现**

`GuidRegistry`：`observe(message)` 处理 `__create__`（读 `params.type`，只登记 Browser / BrowserContext / Page）与 `__dispose__`；`type_of(guid)`；`set_browser(guid)` 供 initialize 阶段兜底。

`Decision(kind, error_name=None, message="", forged_result=None)`，kind ∈ `{"forward","reject","forge_success"}`。

`decide(message, registry)` 顺序：
1. `apiName` 含 `Browser.newContext` / `Browser.newPage` → reject；`Browser.close` → forge_success；`BrowserContext.close` → reject。
2. `method in {"newContext","newPage","newContextFromNewPage"}` 且 `registry.type_of(guid) == "Browser"` → reject（`newPage` 的 guid 是 context 时 forward）。
3. `method == "close"` 且 guid 类型 Browser → forge_success；BrowserContext → reject。
4. 其余 forward。

拒绝文案：`"This profile is locked by another client; use the REST API for shared actions."`。

- [ ] **步骤 4：运行测试验证通过**

运行：`pytest tests/test_ws_protocol.py -v`
预期：PASS（6 passed）

- [ ] **步骤 5：Commit**

```bash
git add src/services/browser/ws_protocol.py tests/test_ws_protocol.py
git commit -m "feat: add playwright frame guard rules"
```

---

### 任务 5：守门代理服务（单端口 + 内部通道 + 锁）

**文件：**
- 创建：`src/services/browser/gatekeeper.py`
- 测试：`tests/test_gatekeeper.py`

- [ ] **步骤 1：编写失败的测试**

```python
# tests/test_gatekeeper.py
import asyncio

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from src.services.browser.gatekeeper import Gatekeeper


@pytest.mark.asyncio
async def test_public_path_routes_to_registered_upstream():
    async def upstream(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.send_json({"guid": "b1", "method": "__create__", "params": {"type": "Browser"}})
        async for msg in ws:
            pass
        return ws

    up = web.Application()
    up.router.add_get("/", upstream)
    up_srv = TestServer(up)
    await up_srv.start_server()

    gk = Gatekeeper(public_token="tok")
    gk.register("alice", f"ws://127.0.0.1:{up_srv.port}/")
    app = gk.build_app()
    cli = TestClient(TestServer(app))
    await cli.start_server()

    ws = await cli.ws_connect("/p/alice?token=tok")
    first = await ws.receive_json()
    assert first["method"] == "__create__"
    assert gk.is_locked("alice") is True
    await ws.close()
    await cli.close()
    await up_srv.close()


@pytest.mark.asyncio
async def test_wrong_token_is_401():
    gk = Gatekeeper(public_token="tok")
    cli = TestClient(TestServer(gk.build_app()))
    await cli.start_server()
    resp = await cli.get("/p/alice?token=bad")
    assert resp.status == 401
    await cli.close()


@pytest.mark.asyncio
async def test_unknown_profile_is_404():
    gk = Gatekeeper(public_token="tok")
    cli = TestClient(TestServer(gk.build_app()))
    await cli.start_server()
    resp = await cli.get("/p/nobody?token=tok")
    assert resp.status == 404
    await cli.close()
```

- [ ] **步骤 2：运行测试验证失败**

运行：`pytest tests/test_gatekeeper.py -v`
预期：FAIL，`ModuleNotFoundError`

- [ ] **步骤 3：实现**

`Gatekeeper(public_token)`：
- `register(name, ws_url)` / `unregister(name)`（unregister 时关闭该 profile 全部下游）。
- `is_locked(name)`：存在外部连接即 True；`external_count(name)`。
- `build_app() -> web.Application`：
  - `GET /p/{name}`：校验 query token（`secrets.compare_digest`）→ 404/401；`web.WebSocketResponse(max_msg_size=0)`；连上游（`aiohttp.ClientSession.ws_connect`）；先读上游直到拿到 `__create__ Browser`（注册表初始化窗口，超时 10s 失败关闭）；之后双向 `asyncio.create_task` 泵。
  - 文本帧：`json.loads` → `decide()` → reject 回 `{"id": id, "error": {"error": {"message": msg, "name": error_name}}}`；forge_success 回 `{"id": id, "result": {}}` 并关闭下游、不转发；forward 透传原文。
  - 二进制帧透传 `send_bytes`。
  - 内部通道：`GET /i/{name}` 校验 `X-Internal-Token`，同样透传但**不计数、不加锁**，且不做拦截（runner 需要 attach/humanize 与自身页面操作）。
- 内部监听在 `WS_INTERNAL_PORT` 的独立 `TCPSite`，绑定 `127.0.0.1`。
- 上游断开 → 关闭全部下游；下游断开 → 仅移除自身。
- 日志用 `get_logger("browser.gatekeeper")`，不打印 token。

- [ ] **步骤 4：运行测试验证通过**

运行：`pytest tests/test_gatekeeper.py -v`
预期：PASS（3 passed）

- [ ] **步骤 5：Commit**

```bash
git add src/services/browser/gatekeeper.py tests/test_gatekeeper.py
git commit -m "feat: add single-port ws gatekeeper"
```

---

### 任务 6：runner 的 WS 模式

**文件：**
- 修改：`src/services/browser/runner.py`
- 测试：`tests/test_runner_ws.py`

- [ ] **步骤 1：编写失败的测试**

```python
# tests/test_runner_ws.py
from src.services.browser.runner import own_page_index, session_ended


def test_own_page_is_created_when_context_empty():
    assert own_page_index([]) is None


def test_session_ends_only_when_no_pages_left():
    assert session_ended(0) is True
    assert session_ended(1) is False
```

- [ ] **步骤 2：运行测试验证失败**

运行：`pytest tests/test_runner_ws.py -v`
预期：FAIL，`ImportError: cannot import name 'own_page_index'`

- [ ] **步骤 3：实现 WS 分支**

在 `runner.py` 增加：
- `own_page_index(pages) -> int | None`：无页面返回 None，否则 0（runner 专属页固定取自己创建的那一页）。
- `session_ended(page_count) -> bool`：`page_count == 0`。
- `async def run_ws(profile_name, proxy_str, os_type, timezone, locale) -> int`：`profile_dir` 计算同现有；`VirtualDisplay`（`novnc` 开启时用 `NOVNC_RESOLUTION`，否则沿用默认）；`launch_options(headless=False, os=os_type, virtual_display=display, addons=captcha_addons(profile), main_world_eval=profile.captcha)`（**不传 humanize**）；`build_server_options`；`spawn_server`；`async_playwright().firefox.connect(gatekeeper_internal_url)`；`humanize.attach(browser, True, os_type)`；`context = browser.contexts[0]`；无页面则 `await context.new_page()` 作为专属页；`PageController` 改为接受显式初始页（新增可选参数 `initial_page`）；`control.serve`；打印 `CONTROL:` 与 `BROWSER_STARTED`；监听 context `close` 事件 → 打印 `BROWSER_CLOSED`；`finally`：`await ws_server.stop()`、`display.kill()`、`xvfb.clear()`。
- `run_browser()` 入口按 `config.WS_MODE` 分派到 `run_ws`，否则走现有 `AsyncCamoufox` 路径（桌面不变）。

- [ ] **步骤 4：运行测试验证通过**

运行：`pytest tests/test_runner_ws.py -v`
预期：PASS（2 passed）

- [ ] **步骤 5：Commit**

```bash
git add src/services/browser/runner.py tests/test_runner_ws.py
git commit -m "feat: run profiles through shared ws launch server"
```

---

### 任务 7：launcher 集成与 WS / 锁 REST 端点

**文件：**
- 修改：`src/services/browser/launcher.py`
- 修改：`src/api/routes/browser.py`
- 修改：`src/api/routes/page.py`
- 修改：`src/api/schemas/browser.py`
- 修改：`src/interfaces/protocols.py`
- 测试：`tests/test_ws_routes.py`

- [ ] **步骤 1：编写失败的测试**

```python
# tests/test_ws_routes.py
from src.api.schemas.browser import WsEndpointResponse


def test_ws_endpoint_uses_public_host():
    from src.services.browser.launcher import public_ws_url

    url = public_ws_url("alice", "tok", host="nuc.lan")
    assert url == "ws://nuc.lan:9300/p/alice?token=tok"


def test_ws_response_shape():
    r = WsEndpointResponse(name="alice", url="ws://x/p/alice?token=t", locked=False)
    assert r.model_dump() == {"name": "alice", "url": "ws://x/p/alice?token=t", "locked": False}
```

- [ ] **步骤 2：运行测试验证失败**

运行：`pytest tests/test_ws_routes.py -v`
预期：FAIL，`ImportError`

- [ ] **步骤 3：实现**

- `launcher.public_ws_url(name, token, host) -> str`：host 取 `config.PUBLIC_WS_HOST`，为空时用传入 Host 头（去掉端口）；端口 `config.WS_PORT`；token 用 `urllib.parse.quote`。
- `BrowserLauncher`：持有 `Gatekeeper` 单例；`start_thread` 成功后把 `(name, internal_ws)` 注册进 gatekeeper；`stop_profile` 时 `unregister`；新增 `ws_url(name, host)`、`is_locked(name)`、`lock(name)`/`unlock(name)`（内部维护显式锁集合，与 gatekeeper 自动锁合并）。
- `schemas/browser.py`：`WsEndpointResponse(name, url, locked)`、`WsLockResponse(name, locked)`。
- `routes/browser.py`：`GET /{name}/ws`（404 未运行）、`POST /{name}/ws-lock`、`DELETE /{name}/ws-lock`、`GET /{name}/ws-state`（转发 control 动作 `export_state`）。
- `routes/page.py` 的 `_run`：动作前若 `bl.is_locked(name)` → `HTTPException(409, "profile_busy")`。
- `IBrowserLauncher` 协议补三个方法。

- [ ] **步骤 4：运行测试验证通过**

运行：`pytest tests/test_ws_routes.py -v`
预期：PASS（2 passed）

- [ ] **步骤 5：Commit**

```bash
git add src/services/browser/launcher.py src/api/routes/browser.py src/api/routes/page.py src/api/schemas/browser.py src/interfaces/protocols.py tests/test_ws_routes.py
git commit -m "feat: expose ws endpoint and lock api"
```

---

### 任务 8：noVNC（进程记录、启动、反代、面板）

**文件：**
- 修改：`src/services/browser/display.py`
- 创建：`src/services/browser/novnc.py`
- 创建：`src/api/routes/stream.py`
- 修改：`src/api/app.py`
- 修改：`src/services/browser/runner.py`
- 修改：`src/web/index.html`
- 测试：`tests/test_novnc.py`

- [ ] **步骤 1：编写失败的测试**

```python
# tests/test_novnc.py
from src.services.browser.novnc import build_vnc_command, parse_novnc_line


def test_build_commands():
    vnc, ws = build_vnc_command(display=":99", vnc_port=5901, web_port=6081, resolution="1280x800x24")
    assert vnc[:3] == ["x11vnc", "-display", ":99"]
    assert ws[0] == "websockify"
    assert "6081" in ws and "127.0.0.1:5901" in ws


def test_parse_novnc_line():
    assert parse_novnc_line("NOVNC:6081:secret") == (6081, "secret")
    assert parse_novnc_line("other") is None


def test_display_record_accepts_extra_pids(tmp_path, monkeypatch):
    from src.services.browser import display

    monkeypatch.setattr(display, "_record_dir", lambda: tmp_path)
    display.record(111, ":99", extra_pids=[222, 333])
    rec = display._load(tmp_path / "111.json")
    assert rec["extra"] == [222, 333]
```

- [ ] **步骤 2：运行测试验证失败**

运行：`pytest tests/test_novnc.py -v`
预期：FAIL，`ModuleNotFoundError`

- [ ] **步骤 3：实现**

- `display.record(xvfb_pid, display, extra_pids=())` 写入 `extra`；`_stop` 对 `extra` 逐个 SIGTERM/SIGKILL；`_is_recorded_xvfb` 之外的进程用 comm 白名单（`x11vnc`、`websockify`）校验后再杀。
- `novnc.py`：`build_vnc_command(...)`、`parse_novnc_line(line)`、`spawn(display, resolution) -> NovncHandles(vnc_proc, ws_proc, port, token)`、`stop(handles)`。
- runner：`profile.novnc` 且 `HEADLESS == "virtual"` 时启动 novnc，stdout 打印 `NOVNC:<port>:<token>`；`HEADLESS is True` 时抛 `LAUNCH_FAILED: novnc requires HEADLESS=virtual`。
- `routes/stream.py`：`GET /p/{name}/vnc` 返回 vendored `vnc.html`（token 注入为 query 参数）；`GET /p/{name}/vnc/websockify` 为 WebSocket 反代到该 profile 的 websockify 端口，双向 `bytes` 透传；两处都校验 `token`（页面校验失败 401，ws 握手失败 401）。`app.py` 注册该 router（前缀 `/api/v1` 之外直接挂根路径，鉴权用 query token）。
- `src/web/vendor/novnc/`：放入固定版本 noVNC 静态资产（`vnc.html`、`app/`、`core/`），版本写进 `src/web/vendor/novnc/VERSION`。
- `index.html`：profile 卡片增加「观看」按钮（`profile.novnc` 为真时显示），打开 `/p/{name}/vnc?token=<API token>`；设置弹窗增加两个开关（noVNC / 验证码），PATCH 提交。

- [ ] **步骤 4：运行测试验证通过**

运行：`pytest tests/test_novnc.py -v`
预期：PASS（3 passed）

- [ ] **步骤 5：Commit**

```bash
git add src/services/browser/display.py src/services/browser/novnc.py src/api/routes/stream.py src/api/app.py src/services/browser/runner.py src/web/index.html src/web/vendor tests/test_novnc.py
git commit -m "feat: add per-profile novnc"
```

---

### 任务 9：验证码求解

**文件：**
- 创建：`src/services/browser/captcha.py`
- 修改：`src/services/browser/control.py`
- 修改：`src/api/routes/page.py`
- 修改：`src/api/schemas/page.py`
- 测试：`tests/test_captcha.py`

- [ ] **步骤 1：编写失败的测试**

```python
# tests/test_captcha.py
import pytest

from src.services.browser.captcha import SUPPORTED, UnsupportedCaptcha, solve


@pytest.mark.asyncio
async def test_unsupported_type_raises():
    with pytest.raises(UnsupportedCaptcha):
        await solve(page=None, kind="hcaptcha", api_key="")


@pytest.mark.asyncio
async def test_supported_types_are_declared():
    assert "turnstile" in SUPPORTED
    assert "recaptcha_v2" in SUPPORTED
    assert "recaptcha_v3" in SUPPORTED
    assert "cutcaptcha" in SUPPORTED
```

- [ ] **步骤 2：运行测试验证失败**

运行：`pytest tests/test_captcha.py -v`
预期：FAIL，`ModuleNotFoundError`

- [ ] **步骤 3：实现**

- `captcha.py`：`SUPPORTED = {"turnstile": ClickSolver, "interstitial": ClickSolver, "recaptcha_v2": TwoCaptchaSolver, "recaptcha_v3": TwoCaptchaSolver, "cutcaptcha": TwoCaptchaSolver}`；`UnsupportedCaptcha(RuntimeError)`；`async detect(page) -> str | None`（调用 playwright-captcha 的检测入口，找不到返回 None）；`async solve(page, kind, api_key)`；`api_key` 为空且是 API 式 → `CaptchaConfigError("TWOCAPTCHA_API_KEY is not set")`。
- `control.py`：`ACTIONS` 增加 `detect_captcha`、`solve_captcha`；`PageController.detect_captcha()` / `solve_captcha(kind="")` 作用于 `_current`；profile 未开验证码开关时抛 `ControlError("captcha is not enabled for this profile")`（runner 把开关作为构造参数传入）。
- `routes/page.py`：`POST /detect-captcha`、`POST /solve-captcha`（body `{"kind": "turnstile"}`）。
- `schemas/page.py`：`CaptchaDetectResponse(type: str | None)`、`CaptchaSolveRequest(kind: str)`、`CaptchaSolveResponse(solved: bool, type: str)`。

- [ ] **步骤 4：运行测试验证通过**

运行：`pytest tests/test_captcha.py -v`
预期：PASS（2 passed）

- [ ] **步骤 5：Commit**

```bash
git add src/services/browser/captcha.py src/services/browser/control.py src/api/routes/page.py src/api/schemas/page.py tests/test_captcha.py
git commit -m "feat: add captcha detect and solve"
```

---

### 任务 10：MCP 工具

**文件：**
- 修改：`src/mcp_server/server.py`
- 测试：`tests/test_mcp_ws_tools.py`

- [ ] **步骤 1：编写失败的测试**

```python
# tests/test_mcp_ws_tools.py
from src.mcp_server import server


def test_ws_tools_are_registered():
    names = {t.name for t in server.mcp._tool_manager.list_tools()}
    assert {"browser_get_ws", "browser_ws_lock", "browser_ws_unlock"} <= names
    assert {"browser_detect_captcha", "browser_solve_captcha"} <= names


def test_create_profile_sends_flags(monkeypatch):
    calls = []
    monkeypatch.setattr(server, "_request", lambda *a, **k: calls.append((a, k)) or {})
    server.create_profile("alice", novnc=True, captcha=False)
    body = calls[0][0][2]
    assert body["novnc"] is True and body["captcha"] is False
```

- [ ] **步骤 2：运行测试验证失败**

运行：`pytest tests/test_mcp_ws_tools.py -v`
预期：FAIL，工具名集合断言失败

- [ ] **步骤 3：实现**

`server.py` 增加工具：`browser_get_ws(profile)` → `GET /browser/{name}/ws`；`browser_ws_lock` / `browser_ws_unlock` → POST/DELETE；`browser_export_ws_state` → `GET .../ws-state`；`browser_detect_captcha(profile)` / `browser_solve_captcha(profile, kind)` → `POST /browser/{name}/page/...`。`create_profile` / `update_profile` 增加 `novnc: bool = False`、`captcha: bool = False`。`INSTRUCTIONS` 补三条：共享 WS 用 `disconnect` 而非 `close`；`with` 退出会被网关伪造成功；验证码需 profile 开关 + `TWOCAPTCHA_API_KEY`。

- [ ] **步骤 4：运行测试验证通过**

运行：`pytest tests/test_mcp_ws_tools.py -v`
预期：PASS（2 passed）

- [ ] **步骤 5：Commit**

```bash
git add src/mcp_server/server.py tests/test_mcp_ws_tools.py
git commit -m "feat: expose ws and captcha tools over mcp"
```

---

### 任务 11：Docker 镜像、迁移与启动清理

**文件：**
- 创建：`Dockerfile`
- 创建：`docker-compose.yml`
- 创建：`docker/entrypoint.sh`
- 创建：`src/core/migration.py`
- 修改：`src/server.py`
- 测试：`tests/test_migration.py`

- [ ] **步骤 1：编写失败的测试**

```python
# tests/test_migration.py
import json

from src.core.migration import migrate_profiles_file, read_schema_version


def test_migration_adds_flags_and_is_idempotent(tmp_path):
    p = tmp_path / "profiles.json"
    p.write_text(json.dumps({"alice": {"name": "alice", "engine": "camoufox"}}), encoding="utf-8")
    migrate_profiles_file(p, version_file=tmp_path / ".schema_version")
    data = json.loads(p.read_text(encoding="utf-8"))
    assert data["alice"]["novnc"] is False
    assert read_schema_version(tmp_path / ".schema_version") == 2
    migrate_profiles_file(p, version_file=tmp_path / ".schema_version")
    assert json.loads(p.read_text(encoding="utf-8"))["alice"]["captcha"] is False


def test_backup_before_runtime_change(tmp_path):
    from src.core.migration import backup_profile_dirs

    profile = tmp_path / "camoufox_data" / "alice"
    profile.mkdir(parents=True)
    (profile / "x.txt").write_text("data", encoding="utf-8")
    dest = backup_profile_dirs(tmp_path / "camoufox_data", tmp_path / "backups", "2026-11-21T00-00-00")
    assert (dest / "alice" / "x.txt").read_text(encoding="utf-8") == "data"
```

- [ ] **步骤 2：运行测试验证失败**

运行：`pytest tests/test_migration.py -v`
预期：FAIL，`ModuleNotFoundError`

- [ ] **步骤 3：实现**

- `migration.py`：`read_schema_version(path)`；`migrate_profiles_file(profiles_file, version_file)`（补 `novnc`/`captcha` 默认值、原子写、版本写 2、幂等）；`backup_profile_dirs(data_dir, backup_dir, stamp) -> Path`；`check_runtime(runtime_file, current: dict) -> str | None`（返回不兼容说明）；`cleanup_stale()` 调 `display.sweep_stale()` 并清理 gatekeeper 端口记录文件。
- `src/server.py` 启动顺序：`migration.migrate_profiles_file(...)` → `migration.check_runtime(...)`（不兼容则备份 + 明确报错退出）→ `migration.cleanup_stale()` → 启动 API；`WS_MODE` 环境由 server 置 `"1"` 并启动 gatekeeper 的公共/内部监听。
- `Dockerfile`：`python:3.12-slim`；apt 装 `xvfb x11vnc websockify openbox dbus-x11 fonts-noto-cjk curl ca-certificates`；`pip install -r requirements.txt`；`python -m camoufox fetch`（构建期）；`RUN useradd -u 1000 fox && mkdir -p /data && chown fox /data`；`ENV FOXPROFILE_DATA_DIR=/data FOXPROFILE_HEADLESS=virtual FOXPROFILE_WS_MODE=1`；`EXPOSE 8000 9300`；入口 `docker/entrypoint.sh`。
- `docker/entrypoint.sh`：`set -e`；按 `PUID`/`PGID` 改 `fox` 用户；`chown -R fox:fox /data`；`exec gosu fox python -m src.server`（镜像装 `gosu`）。
- `docker-compose.yml`：`build: .`；`ports: ["8000:8000","9300:9300"]`；`shm_size: 1g`；`volumes: ["./data:/data"]`；`environment: FOXPROFILE_API_TOKEN=${FOXPROFILE_API_TOKEN:?set me}, FOXPROFILE_PUBLIC_WS_HOST=${FOXPROFILE_PUBLIC_WS_HOST:-}`；`restart: unless-stopped`。

- [ ] **步骤 4：运行测试验证通过**

运行：`pytest tests/test_migration.py -v`
预期：PASS（2 passed）

- [ ] **步骤 5：Commit**

```bash
git add Dockerfile docker-compose.yml docker/entrypoint.sh src/core/migration.py src/server.py tests/test_migration.py
git commit -m "feat: add docker deployment and data migration"
```

---

### 任务 12：文档与 CHANGELOG

**文件：**
- 修改：`CHANGELOG.md`
- 修改：`README.md`
- 修改：`README.vi.md`
- 修改：`docs/DEPLOY.md`
- 创建：`docs/WS.md`

- [ ] **步骤 1：写 CHANGELOG `[Unreleased]`**

条目：Docker 单容器部署；per-profile noVNC；共享 WS 端点与守门代理；验证码 detect/solve（REST + MCP）；新配置项 `WS_MODE`/`WS_PORT`/`WS_INTERNAL_PORT`/`PUBLIC_WS_HOST`/`NOVNC_RESOLUTION`/`TWOCAPTCHA_API_KEY`。

- [ ] **步骤 2：写 `docs/WS.md`**

必须包含：`ws://<host>:9300/p/<name>?token=<token>`；`with` 退出会被伪造成功（正常现象）；禁止 `context.close()` / `browser.close()`；外部客户端输入不走 humanize；验证码需 profile 开关；锁与 409 行为；示例脚本（文档 IP `192.0.2.10`、假 token）。

- [ ] **步骤 3：更新 README 双语与 DEPLOY**

README.md / README.vi.md 增加 Docker 一节与新功能列表；`docs/DEPLOY.md` 增加 Docker 部署、数据卷、`shm_size`、字体、`PUID/PGID`、容器重建兼容说明（引用 MindOS 经验条目）。

- [ ] **步骤 4：验证**

运行：`ruff check . && pytest -q`
预期：ruff 无错误；pytest 全绿。

- [ ] **步骤 5：Commit**

```bash
git add CHANGELOG.md README.md README.vi.md docs/DEPLOY.md docs/WS.md
git commit -m "docs: document docker deployment and ws access"
```

---

## 交接前自检记录

- 规格覆盖：5.1 → 任务 11；5.1.1 → 任务 11；5.2 → 任务 8；5.3 → 任务 3/4/5/6/7；5.4 → 任务 9；5.5 → 任务 10/12；第 6 节约束 → 任务 2/11；第 8 节验收 → 任务 6/7/8/9 的测试与任务 12 的验证。
- 步骤扫描：每个实现步骤只给签名/规则，函数体留给实现者；无“处理边界情况”类空步骤。
- 类型一致性：`Gatekeeper.register/is_locked`、`WsEndpointResponse`、`public_ws_url`、`NovncHandles`、`UnsupportedCaptcha` 在任务间引用一致。
- 审查重点 5 条均有对应测试（任务 4/5/6/1/8）。
