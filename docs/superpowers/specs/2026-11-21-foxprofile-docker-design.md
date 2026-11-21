# FoxProfile Docker 化与集成改造设计文档

日期：2026-11-21
状态：待用户批准
范围：仅 foxprofile 仓库（`/workspace/camofox/foxprofile`）

## 1. 意图与背景

FoxProfile 当前只能以桌面（Flet）或裸机 systemd（`deploy/` + `docs/DEPLOY.md`）方式运行。用户（自用）希望把它部署到本地 NUC 服务器上，**用 Web 面板统一管理多个 profile**，并对外提供 WS / REST / MCP 三种接入；noVNC 仅用于偶尔人工介入看一眼。

本次改造一次解决四件事：

1. **Docker 单容器部署**：开箱即用地跑在 NUC 上，无需 systemd/nginx。
2. **per-profile noVNC**：每个 profile 可勾选开启独立 noVNC 入口（默认关），复用 per-profile Xvfb，人工可随时接入观察。
3. **WS 直连接入**：profile 浏览器以 WS 为底层控制面，外部 Playwright 脚本可 `connect()` 直连，与 REST/MCP 共用同一个浏览器实例，继承 profile 的指纹 / 代理 / 时区 / 持久登录态。
4. **验证码求解集成**：把 playwright-captcha 集成进 runner / REST API / MCP 工具，实现"检测 → 求解 → 回填提交"一条调用（per-profile 开关，默认关）。

## 2. 目标 / 非目标 / 反目标

**目标**

- Docker 单容器一键部署 foxprofile server 模式（FastAPI + Web 面板）。
- **Web 面板为唯一图形管理入口**（Flet 桌面代码原样保留，不投入改造）。
- 每 profile 可选独立 noVNC（websockify + 各自的 Xvfb display），经主 API 反代 + token 鉴权访问。
- **单一 WS 控制面**：每 profile 一个浏览器、一个共享持久 context；多个客户端（外部脚本 + REST/MCP 内部桥）共享同一 context；指纹 / 代理 / 时区 / Cookie 保留。
- REST / MCP 均为该 WS 的**派生客户端**，不再各自起浏览器。
- Cookie 天然持久：浏览器退出时落盘，重启后仍在。
- WS 占用/释放机制：其它客户端 `newContext()` 被守门代理真正拒绝（error 帧）；REST/MCP 冲突返回 409 `profile_busy`。
- 验证码求解端点 + MCP 工具（detect/solve），仅作用于持久 runner 页面。
- **双引擎保留**：Docker 镜像内也装 chromium，Chrome profile 在容器内可照常启停与现有 REST/MCP 页面操作。
- 现有功能（profile 管理、双引擎、MCP）不回归。

**非目标**

- 不做集群 / 多容器编排（HAProxy、Redis 等）。
- 不改其他兄弟项目（camoufox、camoufox-connector、Boterdrop-Solver、playwright-captcha 等）的源码，只作依赖引用或模式参考。
- 不做 Chrome 引擎的 CDP 直连。
- 不解决同一页面多客户端并发写冲突的自动仲裁（靠 ws-lock 约定，见 5.3）。
- 不改造 / 不删除 Flet 桌面模式。

**反目标（做了就算失败）**

- 引入 CDP（Chrome DevTools Protocol）作为接入通道。
- 破坏现有 REST API / MCP 的兼容性。
- 让指纹种子或代理配置随连接方式改变（profile 身份必须稳定）。
- 把 Boterdrop-Solver 整个服务塞进容器。
- 修改 camoufox / Playwright 上游源码来实现共享（只允许在 foxprofile 内自带启动脚本）。

## 3. 现有架构要点（侦察结论）

- `python -m src.server` → FastAPI（`/api/v1`）+ 单文件 Web 面板（`src/web/index.html`）；桌面模式 `src/main.py`（Flet + 后台线程共享 Container），两者共用 runner。
- 每 profile 独立 runner 子进程：`src/services/browser/process.py` spawn `runner.py <name> <proxy> <os> [tz] [locale]`（Chrome 引擎走 `chrome_engine/runner.py`，同 stdout 协议：`CONTROL:<port>:<token>` / `BROWSER_STARTED` / `BROWSER_CLOSED` / `LAUNCH_FAILED`）。
- runner 现状用 `AsyncCamoufox(persistent_context=True, user_data_dir=DATA_DIR/<name>, humanize=True, geoip=ip)`；`HEADLESS=virtual` 时自建 per-profile Xvfb（默认 1x1x24，`CAMOUFOX_VIRTUAL_DISPLAY_SIZE` 可覆盖），`display.py` 记录 PID/display 并 sweep 清理（目前只认 comm=="Xvfb"）。
- runner 内嵌 per-profile control HTTP 服务（`control.py`，aiohttp，随机端口 + token），launcher 转发动作（navigate/snapshot/click/…）。
- 配置 `src/core/config.py`：`FOXPROFILE_API_HOST/PORT/TOKEN/HEADLESS/RESTORE_TABS/LAUNCH_TIMEOUT`，server 模式默认 HEADLESS=true。
- MCP：`src/mcp_server/server.py` = FastMCP 薄客户端（`FOXPROFILE_URL` / `FOXPROFILE_API_TOKEN`）。
- Docker 现状：**无 Dockerfile / compose**，deploy/ 只有 systemd + nginx。
- 开源约束（CLAUDE.md）：公开仓库，示例 / 测试用文档 IP 与假数据，CHANGELOG `[Unreleased]` 记录用户可见变更，README.md / README.vi.md 双语同步。

**上游约束（已 spike 实测，Playwright 1.62.0 + camoufox 0.5.7）**：

- camoufox 的 `launch_server` 会把 kwargs 经 `camel_case()` 转换（`_sharedBrowser` → `_sharedbrowser`，大小写丢失），无法透传隐藏开关；且 `AsyncCamoufox` 无 `launch_server` 方法（同步 `NoReturn`，只打印 ws 地址到 stdout）。
- Playwright `BrowserType.launchServer` 支持两个**未公开**选项：`_sharedBrowser: true`（`isolateContexts: false`，多客户端共享 pre-launched context）与 `_userDataDir`（走 `launchPersistentContext`）。二者组合 = 单浏览器持久 context 多客户端共享，cookie 优雅关闭后落盘、重启仍在。
- 共享模式下客户端 `newContext()` 仍被允许（无原生拒绝机制）；`context.close()` / 客户端 `browser.close()` 会杀死整个浏览器（对所有客户端）。
- 客户端主动断开（transport close / context manager 退出）对其他客户端无影响。
- Playwright Python 协议消息为 `{id, guid, method, params, metadata}`；关闭调用统一是 `method=="close"`（没有 `context.close` / `browser.close` 这种方法名），对象靠 `guid` 区分（详见 5.3 守门规则）。
- **humanize 不是 launch 级参数**：必须由某个客户端进程对连上的 browser 调 `camoufox.humanize.attach(browser, humanize, os)`，且只作用于该客户端发出的操作。

## 4. 用户已确认的架构决策

1. **noVNC**：每 profile 独立 noVNC；**per-profile 勾选，默认关**。勾选的 profile 用真实分辨率（放弃 VirtualDisplay 默认 1×1），需重启 profile 生效。
2. **WS 方案**：单浏览器共享持久 context（spike 已验证可行），**不采用**"双进程并存 + storage_state 导入导出"的旧方案。
3. **单一 WS 控制面**：WS 是底层，REST / MCP 都从它派生（所有客户端都说 Playwright 协议），不存在多个浏览器 / 多个输入源。
4. **WS 对外只暴露一个端口**：守门代理监听单一端口（默认 9300），按 URL 路径 `/p/<profile名>` 路由到内部各 profile；token 放 query（Playwright `connect()` 不支持自定义 header）。compose 只映射 8000 + 9300。
5. **占用/释放**：其它客户端 `newContext()` 必须**真正拒绝** → **WS 守门代理**（解析协议帧回 error）。
6. **humanize**：由 runner 作为客户端 `attach` —— REST/MCP 的点击输入保持人类化；外部 WS 直连客户端的输入不人类化（文档写明边界）。
7. **会话结束**：保留原语义 —— 最后一个页面关闭 = 会话结束（单浏览器下一个页面的关闭就是浏览器的关闭）。不做"自动补空白页"。
8. **验证码**：per-profile 开关，**默认关**（playwright-captcha 需要 launch 级参数 `main_world_eval=True` + `addons=[get_addon_path()]`，随 profile 启动注入）；类型范围先按库支持（ClickSolver: Turnstile/Interstitial；TwoCaptchaSolver: reCAPTCHA v2/v3、CutCaptcha；不支持 hCaptcha/图片点选）。
9. **图形管理**：Web 面板为唯一管理入口（加 noVNC 观看与 per-profile 开关）；Flet 桌面代码原样不动。
10. **Chrome 引擎**：双引擎保留，Docker 内也装 chromium；WS 直连 / noVNC / 验证码三个新功能对 Chrome 统一返回 `engine_not_supported`（后续可扩）。
11. **Docker**：单容器。
12. **MCP**：验证码求解同时暴露为 MCP 工具（solve / detect）。

## 5. 方案设计

### 5.1 Docker 单容器

- 根目录新增 `Dockerfile`（python:3.12-slim 基底，装 Xvfb / x11vnc / websockify / openbox / chromium 及 Playwright 驱动依赖）与 `docker-compose.yml`（挂载 `data/` 持久化 profiles + camoufox user_data_dir，映射 `8000` 与 `9300`）。
- **运行期硬性要求**（缺一就会崩或观看不可用）：
  - `shm_size: 1g`（或 `ipc: host`）：默认 64MB `/dev/shm` 会让 Chromium 标签崩溃、Firefox 大页面崩溃。
  - 镜像装 `dbus-x11`：Firefox 容器内无 dbus 会警告并影响部分功能。
  - 镜像装 `fonts-noto-cjk`：否则 noVNC 里中文页面全是豆腐块，观看功能等于不可用。
  - chromium 启动参数核查 `--no-sandbox`（chrome_engine runner 在容器内默认沙箱会起不来）。
- 入口脚本启动 `python -m src.server`（HEADLESS=virtual：per-profile Xvfb 已由 runner 自管，容器内只需装齐 X 依赖）。
- `python -m camoufox fetch`（Camoufox 浏览器）与 chromium 安装在镜像构建期或首次启动执行（镜像变大 vs 启动慢的取舍留给实现计划）。
- GeoIP 数据（geoip=True 需要）随 fetch 获取。

#### 5.1.1 数据持久化与容器重建兼容（硬性要求）

场景：`docker compose up --build` 用新镜像重建容器，但 `data/` 卷仍是旧环境留下的。要求：

- **所有状态都在挂载卷**：profile 元数据、每个 profile 的 user_data_dir、cookies、代理配置、`config.json`；容器内除镜像外的可写路径只允许瞬时文件（temp / 日志），重建即丢也无所谓。
- **数据 schema 版本化 + 幂等迁移**：data 目录写 `schema_version`；启动时执行幂等迁移，新增字段（如 noVNC / 验证码开关）在旧 profile 上取默认值（关），不因缺字段启动失败。
- **运行时版本变化检测**：新镜像可能带不同版本的 camofox / camoufox 浏览器 build；启动时校验 profile 的 user_data_dir 与新二进制的兼容性（Firefox profile 版本、prefs），不兼容时给出明确错误与迁移指引，**绝不静默删除或重建** profile；迁移前自动备份（`data/backups/<name>-<timestamp>`）。
- **文件属主与权限**：容器内固定 UID/GID（或支持 `PUID`/`PGID`），启动时校正 data 卷属主，避免旧数据 root 拥有、新容器非 root 写不进去。
- **启动自愈**：容器重启后 PID 命名空间变化，旧的 runner/xvfb/x11vnc/websockify/node PID 记录全部失效——启动时按"记录文件存在但进程不属于当前命名空间"清理 stale 记录、锁文件与残留端口占用，避免 profile 误判为已在运行。
- **验收**：`docker compose up --build` 重建后 profiles / cookies / 代理配置全部仍在、可正常启动；用上一版 data 目录启动新版能完成迁移；属主正确；无 stale 进程/锁导致启动失败。

### 5.2 per-profile noVNC

- profile 增加开关字段（默认关）。开启的 profile 启动时：VirtualDisplay 用真实分辨率（如 1280×800），并额外启动 `x11vnc -display :N` + `websockify <端口> localhost:<vnc端口>`。
- **与全局 HEADLESS 的冲突**：`HEADLESS=true`（真 headless、无 Xvfb）时勾选了 noVNC 的 profile **启动即报错**，提示需 `HEADLESS=virtual`（不静默自动升级）。
- x11vnc / websockify 进程纳入 `display.py` 的记录结构（现有 record 只有 runner/xvfb/display）+ `pdeathsig`，kill -9 不留孤儿；`_is_recorded_xvfb` 清理逻辑同步扩展。
- noVNC **经主 API 反代 WebSocket 透传** + API token 鉴权（不直接暴露随机端口）；端口与 token 经现有 stdout 协议新增一行（如 `NOVNC:<port>:<token>`）上报给 launcher。
- **noVNC 前端资产由 foxprofile 自托管**（vendored noVNC 静态文件，版本钉住）；"观看"按钮生成的 URL 把 token 注入 noVNC 的 path 配置（如 `/p/<name>/vnc?token=...`）；反代路由同时接受该 path 的页面 GET 与 ws upgrade，二者都校验 token；ws 透传按**二进制帧**收发（不能按 text 处理）。
- Web 面板 profile 卡片加"观看"按钮；profile 停止时随 Xvfb 一并清理。

### 5.3 WS 直连（单浏览器共享持久 context + 单端口守门代理）

**架构（spike ws3b/ws4/ws5 已验证）**：

- runner 不再用 `AsyncCamoufox(persistent_context=...)` 自建浏览器（server 模式），改为 spawn **自带 launch 脚本**（foxprofile 内置 node 脚本，不动 camoufox 源码）：
  - Python 侧用 `camoufox.utils.launch_options(...)` 取 executable_path/args/env/firefox_user_prefs/headless，自行 camel 化（修复 camoufox `camel_case()` 大小写丢失问题），追加 `_userDataDir=<DATA_DIR>/<name>`、`_sharedBrowser: true`，base64 经 **stdin** 传给 node 脚本（argv 传参会与 node 参数解析冲突，实测 stdin 可靠）。
  - node 脚本调 `playwright.firefox.launchServer(options)`，ws 地址经 stdout `WS:<port>` 上报。
  - launch 级参数（geoip、验证码的 `main_world_eval=True` + addons）都在此注入。
- **WS 守门代理**（foxprofile 内 Python 实现，**单端口**，默认 9300）：
  - 对外监听 `0.0.0.0:9300`，路径 `/p/<profile名>?token=<api token>`：校验 token → 找到该 profile 的内部 ws 端点 → 建内连 → 双向透传。
  - **帧拦截判定（协议实测要点）**：线协议没有 `context.close` / `browser.close` 这样的 method 名——关闭调用统一是 `method=="close"`，目标对象靠 `guid` 区分；且 Python 客户端的 `browser.new_page()` 走 `newPage`（guid=browser），会隐式建 context，是绕过守门的后门。因此：
    - 拦截：`method=="close"` 且 guid ∈ {browser guid, 共享 context guid}；`newContext` / `newPage`（及 `newContextFromNewPage`）且 guid == browser guid。`newPage` 的 parent 是 context guid 时放行。
    - 判定依据双通道：优先用帧内 `metadata.apiName`（如 `"Browser.close"`、`"BrowserContext.close"`、`"Browser.newContext"`、`"Browser.newPage"`），并维护一张**从流量学习的 guid→类型注册表**（从 `initialize` 响应取 browser guid、从 `contexts` 列表响应取共享 context guid、从各对象创建响应取 page guid）兜底无 apiName 的内部调用。
    - **注册表初始化窗口**：网关自己先与内部端点完成 `initialize` 握手、拿到 browser/context guid 之前，**不放行任何外部帧**（外部连接先挂起/缓冲），否则首个客户端在建连窗口内发的 close/newContext 会裸奔透传。
    - **拦截响应必须补齐合法帧（关键）**：Playwright 协议调用没有默认超时，凡是被网关拦下或吞掉的请求，必须在原连接方向回一帧**格式合法、id 与原请求精确配对**的响应，否则客户端 promise 永不 resolve、`with` 块永久挂起。拒绝用 `{id, error:{error:{message, name}}}`（如 "blocked by foxprofile gateway: session close is managed by foxprofile"）；静默吞掉的 close 用 `{id, result:{}}` 伪造成功。
    - 对 browser guid 上的 `close`（`with` 退出或显式调用）：回 `{id, result:{}}` 伪造成功、断开该客户端、不转发（见接入契约）；共享 context guid 上的 `close` 回 error。
    - 其余帧透传。
  - **下游连接生命周期**：内部端点断开 / profile 停止时，网关**立即关闭该 profile 的全部下游连接**（不留下游客户端挂在僵尸 TCP 上等超时）；`/p/<name>` 匹配不到活跃 profile 时立即拒绝并返回可读错误。
- **占用/释放（锁只对外部连接生效）**：runner 是常驻内部客户端，走**免锁通道**（识别内部连接并标记 internal，不加锁）——否则"首个客户端连接即加锁"会把 runner 自己锁死，REST/MCP 永远 409。外部客户端连接时自动加锁；显式 `POST /browser/{name}/ws-lock` / `DELETE .../ws-lock` 手动管理；锁占用期 REST/MCP 页面级操作返回 409 `profile_busy`。锁只影响 REST/MCP 派生动作，**不剥夺其他外部客户端的连接权**（共享互见是卖点，spike 已证）。
- **REST/MCP 走同一桥 + 专属页面**：control 层动作（navigate/snapshot/click/…）由 runner 作为普通 Playwright 客户端连守门代理执行，并 `humanize.attach()`。runner 客户端启动时**在共享 context 内经自己的 browser handle 创建一个专属 page**，作为 control 层 `_current` 的初值；所有 REST/MCP 动作（含 captcha detect/solve）作用于 `_current`，**绝不自动挑选外部客户端创建的页面**。既有 `tabs` / `tab_new` / `tab_select` 语义保留（`tab_select` 可显式切换到 RESTORE_TABS 恢复的 tab 或任何 page，并更新 `_current`）——"专属 page"只保证默认落点确定，不改变多标签能力，也不破坏 `RESTORE_TABS`。humanize 对"自己创建的 page"生效最可能成立（对枚举所得 page 是否 humanize 列为实现前 spike 验证项；若失败，备选为对 Page 对象手动套 humanize 包装函数，camoufox 允许，不改上游源码）。
- **接入契约（一等公民，写进 WS 接入文档与 MCP INSTRUCTIONS）**：正常退出只"断开"；Python `with` 写法退出时自动发的 `browser.close()` 会被网关识别为 browser guid 上的 `close`，回一帧伪造成功（`{id, result:{}}`）并断开该客户端，**可干净退出、不报错也不挂起**，浏览器与其他客户端不受影响。想结束整个 profile 用 REST/MCP 的 stop，而不是客户端 `close`。对共享 context 发 `close` 则回 error（避免误杀）。文档给出干净退出范式示例与两种语义。
- **生命周期**：客户端结束用"断开"（context manager / transport close），**禁止**调 `context.close()` / `browser.close()`；守门代理兜底拦截。**保留原退出逻辑**：最后一个页面关闭 → `BROWSER_CLOSED` → launcher 收尸整个 profile。
  - 已实测（spike ws6）：关闭最后一个页面会让**持久 context 整体消失**（Firefox 窗口关闭），launchServer 进程仍在但已无 context、无法再 `new_page()` —— 所以"自动补空白页"不可行；由 runner 监测 context 关闭事件并显式 stop（同时完成 cookie 落盘）。
  - **`BROWSER_CLOSED` 的处理必须包含终止 node launch-server 进程**（stdin EOF 或 SIGTERM 并等待退出）——否则 node 进程滞留占端口，profile 重启后新旧 server 并存 / 端口冲突。cookie 在最后一页关闭时已即时落盘（spike ws7 实测）。
- **对外 URL**：`GET /browser/{name}/ws` 返回的 host 由新配置 `FOXPROFILE_PUBLIC_WS_HOST` 决定（缺省从请求 Host 头推导），避免返回容器内网络名导致外部脚本连不上。
- **并发写**：同一页面多客户端可并发（实测互见），规则：短任务原子操作，长流程独占 ws-lock。
- **Cookie 持久化**：持久 context 天然落盘（`cookies.sqlite`），优雅关闭后重启仍在；`POST /browser/{name}/ws-state` 整包回写方案**废弃**；保留 `GET .../ws-state` 仅作手动备份/导出。
- 新增 REST 端点：`GET /browser/{name}/ws`（返回对外 ws URL：`ws://host:9300/p/<name>?token=...`）、`GET .../ws-state`（备份导出）、`POST|DELETE .../ws-lock`。
- 服务实例随 profile 起停：launch 时起、stop 时优雅关闭（stdin EOF → server.close → cookie 落盘）。

### 5.4 验证码求解

- **作用范围**：REST/MCP 端点只作用于持久 runner 页面（经同一 WS 桥执行）；WS 直连客户端在自己的进程内自行调用 playwright-captcha。
- per-profile 开关（默认关）：开启的 profile 启动时注入 `main_world_eval=True` + `addons=[get_addon_path()]`（launch 级，见 5.3）。
- runner 的 control 层新增动作：
  - `solve_captcha`：ClickSolver（点击式，Turnstile/Interstitial）或 TwoCaptchaSolver（API 式，reCAPTCHA v2/v3、CutCaptcha，key 经 `TWOCAPTCHA_API_KEY` 环境变量，不落库不进 git）。
  - `detect_captcha`：返回页面是否存在验证码及类型。
- REST 端点：`POST /browser/{name}/page/solve-captcha`、`POST /browser/{name}/page/detect-captcha`。
- MCP 工具：`browser_detect_captcha`、`browser_solve_captcha`（薄客户端转发 REST）。
- 不支持的验证码类型（hCaptcha/图片点选）明确报错，不静默失败。

### 5.5 MCP 与文档

- MCP server 新增工具（ws endpoint 获取、ws-state 导出、ws-lock、验证码 detect / solve）；INSTRUCTIONS 补充 WS 客户端生命周期规则与 humanize 边界。
- CHANGELOG `[Unreleased]` 记录全部用户可见变更；README.md 与 README.vi.md 同步更新部署与接入说明；docs/ 补充 Docker 部署文档与 WS 接入指南。

## 6. 约束

- Python 3.10+；现有依赖不动版本，仅新增（playwright-captcha 及其依赖 2captcha-python-async==1.5.1、aiofiles）。
- **依赖矩阵已核实**：camoufox 0.5.7 要求 `playwright<1.63`（`camoufox.server` 依赖私有 API `playwright._impl._driver`）；playwright-captcha 要求 `playwright>=1.52.0`。交集 = **1.62.0**，且全部共享模式 spike 就是在该版本上跑通的 → pyproject 钉 `playwright==1.62.0`，无冲突。
- ruff line-length 100；pytest（tests + chrome_engine/tests）保持全绿；新增功能配测试。
- 公开仓库规范：示例 / 测试假数据（192.0.2.0/24 等）、无密钥入库、双语 README。
- 不修改 camoufox / camoufox-connector / Boterdrop-Solver / playwright-captcha 等兄弟项目源码。
- 桌面 Flet 模式代码不改动；新功能仅在 server 模式生效。

## 7. 留给建造者决定的部分（实现计划时定夺）

- camoufox fetch 与 chromium 安装放构建期还是首启动期。
- 守门代理实现形态：纯 asyncio TCP 中继解析帧 vs 复用 Playwright 内部连接类；路径路由与 token 校验细节。
- websockify 用独立进程还是 Python 库内嵌。
- noVNC 真实分辨率的具体默认值与可配置项。
- ClickSolver 在共享持久 context page 上的具体调用形态。
- 内部 ws 端点与守门代理端口的记录方式。
- e2e 手测脚本（tests/e2e/）覆盖新功能的范围。

## 8. 验收标准

1. `docker compose up` 单容器起 foxprofile server（`shm_size` ≥1g、装 dbus-x11 与 fonts-noto-cjk），Web 面板可用，profiles / cookies / 代理数据持久化；Chrome 引擎 profile 在容器内可正常启停。
2. **容器重建兼容**：`docker compose up --build`（新镜像 + 旧 data 卷）后 profiles / cookies / 代理配置全部仍在、可正常启动；旧版 data 目录能自动迁移（新字段取默认值、不兼容给出明确错误并先备份）；data 卷属主正确；容器重启后 stale PID / 锁 / 端口记录被自动清理，不误判 profile 运行中。
3. 勾选 noVNC 的 profile 启动 → 打开观看页能看到真实分辨率浏览器画面（token 鉴权）；停止后进程 / display / x11vnc / websockify 全部清理；kill -9 主进程后无孤儿进程；`HEADLESS=true` 时勾选 noVNC 明确报错。
4. 外部 Playwright 脚本连 `ws://<host>:9300/p/<name>?token=...`：与 REST/MCP 共享同一 context（互见操作、cookie 共享）；第二个客户端 `newContext()` / `browser.new_page()` 被拒绝（error 帧，id 配对、不挂起）；调 `context.close()` 被 error 拒绝，调 `browser.close()` 收到伪造成功并被断开（`with` 写法干净退出、浏览器与其它客户端存活）；客户端断开不影响其他客户端；profile 停止时下游连接立即关闭（不留僵尸连接）；浏览器优雅关闭后 cookie 落盘、重启仍在；最后一页关闭后无残留 node 进程（端口可复用）。
5. REST/MCP 的点击输入仍走 humanize（外部 WS 客户端输入不 humanize，文档写明）；REST/MCP 动作默认作用于 runner 专属页面，`tabs`/`tab_select` 可显式切换；外部 ws-lock 占用时 REST/MCP 返回 409 `profile_busy`（锁不影响其他外部客户端连接）。
6. 对含验证码的测试页调用 solve 端点 / MCP 工具能完成检测 → 求解 → 回填提交；未开启 per-profile 开关时明确报功能未启用；Chrome profile 调新功能返回 `engine_not_supported`。
7. 最后一个页面关闭仍结束 profile 会话（原语义），且 cookie 正常落盘；现有 pytest 全绿；新功能有对应测试；REST/MCP 既有端点行为不回归。
8. CHANGELOG / README（en+vi）/ 部署文档 / WS 接入文档更新完毕。
