<div align="center">
  <img src="src/assets/icon.png" width="112" alt="FoxProfile logo" />
  <h1>FoxProfile</h1>
  <p><strong>免费、开源的反检测浏览器 profile 管理器</strong></p>
  <p>每个 profile 拥有独立的设备 fingerprint、cookie 和 proxy · 双 engine：Camoufox（Firefox）和 Chrome · 中文与英文界面 · 提供 REST API 和 MCP 用于自动化</p>

  <p>
    <a href="https://github.com/chienbm98/foxprofile/actions/workflows/ci.yml"><img src="https://github.com/chienbm98/foxprofile/actions/workflows/ci.yml/badge.svg" alt="CI" /></a>
    <a href="https://github.com/chienbm98/foxprofile/releases/latest"><img src="https://img.shields.io/github/v/release/chienbm98/foxprofile" alt="Release" /></a>
    <img src="https://img.shields.io/badge/python-3.10%2B-blue" alt="Python 3.10+" />
    <img src="https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-lightgrey" alt="Windows | macOS | Linux" />
    <a href="LICENSE"><img src="https://img.shields.io/github/license/chienbm98/foxprofile" alt="MIT License" /></a>
    <a href="https://buymeacoffee.com/chienbm98"><img src="https://img.shields.io/badge/Buy%20me%20a%20coffee-%E2%98%95-FFDD00?logo=buymeacoffee&logoColor=black" alt="Buy me a coffee" /></a>
  </p>

  <p><a href="README.md">English</a> · 中文</p>
  <p>
    <a href="#快速开始">快速开始</a> ·
    <a href="#功能">功能</a> ·
    <a href="#rest-api">REST API</a> ·
    <a href="#mcp让-ai-agent-驱动浏览器">MCP</a> ·
    <a href="#参与贡献">参与贡献</a>
  </p>
</div>

![FoxProfile](docs/images/en/panel.png)

FoxProfile 用于管理反检测浏览器 profile：每个 profile 都是一个独立身份，拥有自己的设备 fingerprint、cookie、proxy、timezone 和 locale。默认浏览器是 [Camoufox](https://github.com/daijro/camoufox)，一个在 engine 层伪造 fingerprint 的 Firefox 版本；此外还提供基于 [fingerprint-chromium](https://github.com/adryfish/fingerprint-chromium) 的 Chrome engine。它可以在你自己的机器或 VPS 上自部署，替代 GoLogin、GPM、MoreLogin 等付费反检测浏览器。

## 支持作者

FoxProfile 免费且开源，由作者用业余时间维护，并将一直如此。如果它为你节省了时间或成本，可以请作者喝杯咖啡；这些收入会用于修复 bug、跟进上游浏览器新版本，以及更快地回复 issue。

<a href="https://buymeacoffee.com/chienbm98"><img src="https://img.shields.io/badge/Buy%20me%20a%20coffee-%E2%98%95-FFDD00?style=for-the-badge&logo=buymeacoffee&logoColor=black" alt="Buy me a coffee" /></a>

## 目录

- [支持作者](#支持作者)
- [功能](#功能)
- [环境要求](#环境要求)
- [快速开始](#快速开始)
- [Timezone、locale 与检测 IP](#timezonelocale-与检测-ip)
- [Server 模式与 web panel](#server-模式与-web-panel)
- [Docker（单容器）](#docker单容器)
- [MCP：让 AI agent 驱动浏览器](#mcp让-ai-agent-驱动浏览器)
- [Chrome engine](#chrome-engine)
- [Cookie 与 fingerprint](#cookie-与-fingerprint)
- [配置](#配置)
- [REST API](#rest-api)
- [开发](#开发)
- [参与贡献](#参与贡献)
- [合理使用](#合理使用)
- [许可证](#许可证)
- [致谢](#致谢)

## 功能

- **每个 profile 拥有固定 fingerprint。** 首次启动时生成一台设备（屏幕、GPU、CPU 核心数、字体、canvas/audio 噪声）并保存；之后的启动复用同一台设备。也可以随时生成新的。
- **双 engine。** 创建 profile 时选择 Camoufox（Firefox，默认）或 Chrome（fingerprint-chromium）。Chrome 版本按需自动下载。
- **会话持久保留。** 历史记录、cookie 和登录状态都保存在 profile 目录中；上次打开的标签页会在下次启动时恢复。
- **每个 profile 独立 proxy**：支持 HTTP/HTTPS/SOCKS4/SOCKS5，可带或不带认证，包括 `host:port:user:pass` 格式，并附带 proxy 检测工具。
- **Timezone 和 locale** 跟随出口 IP，也可以按 profile 手动指定。**检测 IP** 会对比 Cloudflare、ipinfo 和 ip-api 的出口 IP 判定结果，并在国家/timezone 不一致或 IP 属于数据中心时给出警告。
- **Cookie 导出/导入**：Cookie-Editor / EditThisCookie JSON 格式（GoLogin、GPM、Multilogin、Cookie-Editor 扩展）和 Netscape `cookies.txt`（yt-dlp、curl、wget）。
- **Profile 导出/导入** 为 ZIP，可选择是否包含浏览器数据，便于跨机器迁移。fingerprint 始终随 profile 一起迁移。
- **为快速扫视而设计的 profile 表格**：每行显示 engine、模拟设备、proxy（凭据隐藏）、timezone/locale 和状态。状态不仅靠颜色还靠形状区分：紫色双线印章加启动时间表示运行中，灰色单线表示启动中，红色划线印章表示启动失败。
- **筛选与搜索**：按运行状态、有/无 proxy、Chrome engine 筛选（带计数）；按名称或 proxy 搜索。
- **批量操作**：一次启动、停止或删除多个 profile。
- **空闲自动释放**：运行中的 profile 在没有 WebSocket client、也没有 noVNC 观看者连接时，默认 60 分钟后自动停止（优雅停止，cookie 正常写入磁盘）。可在 web 面板或通过 `PATCH /api/v1/settings` 修改；设为 `0` 关闭。**有意不提供 MCP 工具**：这是运维设置，不该由模型改动。
- **MCP server**，让 AI agent（Claude、Cursor……）启动 profile、浏览页面、点击、输入和截图。
- **Server 模式 + web panel**，适合 VPS 部署：远程管理 profile 并查看其屏幕，由 token 保护。
- **单容器 Docker。** `docker compose up -d --build` 一步得到 API、web panel、Firefox、Xvfb 和 noVNC 辅助工具；profile、cookie 和日志持久化在 `./data`。
- **WebSocket 共享会话。** 用 Playwright 直连运行中的 profile，与面板和 MCP 共享同一 fingerprint、proxy、timezone、cookie 和登录状态。每个 profile 一个浏览器、多个 client，并提供独占锁。
- **按 profile 的 noVNC。** 在 profile 上勾选 **noVNC**，即可在浏览器中以真实分辨率实时查看并点击它的屏幕，受 token 保护。
- **验证码处理。** 按 profile 开启的开关会在启动时注入 `playwright-captcha`：通过点击处理 Turnstile 和 Interstitial，或通过 2Captcha 密钥处理 reCAPTCHA v2/v3 和 CutCaptcha。REST 和 MCP 均可调用。
- **REST API**，附带 Swagger 文档，方便脚本化。
- **中文**（默认）和英文界面，可在应用内切换。字体已打包，无需联网。

## 环境要求

- Python 3.10+
- Windows、macOS 或 Linux（CI 在三个平台上测试）
- 几百 MB 可用磁盘空间（Camoufox 和 GeoIP 数据库），使用 Chrome engine 再加约 140-190 MB
- 带有 Compose v2 的 Docker（可选，用于单容器部署）

## 快速开始

```bash
git clone https://github.com/chienbm98/foxprofile.git
cd foxprofile

python -m venv .venv
.venv\Scripts\activate          # Windows
source .venv/bin/activate       # Linux/macOS

pip install -r requirements.txt
python -m camoufox fetch
```

`camoufox fetch` 从 Camoufox 的 GitHub releases 下载 Camoufox 浏览器（几百 MB）。首次启动 profile 时还会下载 GeoIP 数据库（约 50 MB）。

运行 web panel 与 API：

```bash
python -m src.server                     # http://127.0.0.1:8000
```

在 Windows 上也可以双击 `run_foxprofile.bat`。打开 `http://127.0.0.1:8000/` 进入 web panel，API 文档位于 `http://127.0.0.1:8000/docs`。浏览器默认在后台隐藏运行。

## Timezone、locale 与检测 IP

默认情况下，每次启动都会（通过 profile 的 proxy）查询出口 IP，并在两个 engine 上据此设置 timezone、locale 和地理位置；Camoufox 还会通过 WebRTC 报告该 IP。有几点值得了解：

- **自动 locale 每个国家只选一次，之后保持不变。** 从某国家的首次启动会按当地各语言使用人数加权抽取（法国 IP 约有 60% 的概率得到 `fr-FR`，其余是 `en-FR`、`es-FR`……），此后每次启动都沿用该 locale，直到 proxy 换到另一个国家。想要特定 locale 就手动指定。“生成新 fingerprint”也会清除已保持的 locale。
- **GeoIP 数据库之间并不总是一致。** 同一个 IP 可能被 Cloudflare 归入一个国家，却被 Google 归入另一个；Camoufox 也可能选到偏移相同但名称不同的 timezone（越南 IP 可能得到 `Asia/Bangkok` 而不是 `Asia/Ho_Chi_Minh`）。
- **数据中心 IP 无论如何都会遇到验证码**，与浏览器外观无关。对于受 Cloudflare 保护的网站，住宅或移动 proxy 比任何其他设置都重要。

![创建 profile 对话框](docs/images/en/profile-dialog.png)

profile 对话框中有 **Timezone**（IANA 名称，例如 `Asia/Shanghai`）和 **Locale**（例如 `zh-CN`）字段；留空表示跟随 IP。**检测 IP** 会通过 proxy 解析出口 IP，与 Cloudflare、ipinfo 和 ip-api 对比，并在国家或 timezone 不一致、IP 属于数据中心、proxy 的 IPv4/IPv6 出口地址不同时给出警告。针对某个 profile 运行时（API 或 MCP 的 `check_profile_ip`），还会显示该 profile 当前保持的 locale。

## Server 模式与 web panel

服务器同时提供 API 和 web panel；浏览器在后台隐藏运行。适合 VPS。

```bash
python -m src.server                     # http://127.0.0.1:8000
python -m src.server --host 0.0.0.0      # 对外开放：必须设置 FOXPROFILE_API_TOKEN
```

打开 `http://<主机>:8000/` 进入 **web panel**：profile 表格、筛选和批量操作；创建、编辑、启动和停止 profile，导入/导出 cookie，并可以**远程查看 profile 的屏幕**。点击截图并输入文字即可登录或处理验证码，即使浏览器在服务器上以后台方式运行。

| Web panel | 远程屏幕查看 |
| --- | --- |
| ![Web panel](docs/images/en/panel.png) | ![远程屏幕查看](docs/images/en/panel-viewer.png) |

**安全：** 当监听地址不是 `127.0.0.1` 时，服务器在未设置 `FOXPROFILE_API_TOKEN`（至少 24 个字符）时**拒绝启动**。面板、REST API 和 MCP 共用该 token。

```bash
# 生成随机 token
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

在 VPS 上，请将服务器放在 HTTPS 反向代理（Caddy、Nginx）之后，避免 token 明文传输。在没有显示器的 Linux 机器上，`FOXPROFILE_HEADLESS=virtual`（需要 `xvfb`）让浏览器运行在虚拟显示器上，比普通 headless 更难被检测。

完整部署指南（Ubuntu、systemd、nginx、HTTPS）：[docs/DEPLOY.md](docs/DEPLOY.md)。

## Docker（单容器）

仓库自带 `Dockerfile` 和 `docker-compose.yml`，在单个容器中运行 server 模式、Firefox、Xvfb 和 noVNC 辅助工具。所有需要在重建后保留的内容都在 `./data` 中。

```bash
git clone https://github.com/chienbm98/foxprofile.git
cd foxprofile
cp .env.example .env
printf 'FOXPROFILE_API_TOKEN=%s\n' \
  "$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')" >> .env
docker compose up -d --build
```

- 面板和 API：`http://<主机>:8000/`；共享 WebSocket 端点：`ws://<主机>:9300/p/<profile>?token=<API token>`。
- `./data` 保存 `profiles.json`、各 profile 的浏览器数据、日志、`schema_version.json`、`runtime.json` 和自动备份。如果新镜像更改了运行时版本，会先备份 profile 再拒绝启动，而不是直接改动数据。
- 将 `PUID`/`PGID` 设为主机用户（`id -u`、`id -g`），保证 `./data` 中的文件可写。compose 文件还设置了 `shm_size: 1g`，缺少它时 Firefox 标签页在真实页面上容易崩溃。
- 在 profile 上勾选 **noVNC** 并打开 `http://<主机>:8000/p/<名称>/vnc?token=<API token>` 即可查看；虚拟屏幕尺寸按 profile 指纹推导（screen 的 CSS 尺寸 × devicePixelRatio）；只有显式设置 `FOXPROFILE_NOVNC_RESOLUTION` 时才覆盖推导值。
- WebSocket 客户端约定（锁、409 `profile_busy`、干净断开、验证码端点）见 [docs/WS.md](docs/WS.md)。

该 Docker 镜像尚未在本仓库中对真实 Docker daemon 构建过；第一次 `docker compose build` 就是冒烟测试。[docs/DEPLOY.md](docs/DEPLOY.md) 包含完整流程、卷布局和恢复步骤。

## MCP：让 AI agent 驱动浏览器

FoxProfile 内置 MCP server，让 Claude Code、Claude Desktop、Cursor、VS Code 等管理 profile 并操作页面：导航、读取、点击、输入、截图。

**最快方式：** 在 web panel 左侧栏点击 **连接 AI（MCP）**。它会为每个 AI 应用生成可直接粘贴的配置，自动填入你的地址和 token。

![连接 AI（MCP）](docs/images/en/mcp-guide.png)

MCP 通过 HTTP 在 FoxProfile 自身端口的 `/mcp` 提供，因此 FoxProfile 运行在 VPS 上时同样可用：

```bash
# Claude Code
claude mcp add --transport http foxprofile http://127.0.0.1:8000/mcp
# 带 token 的服务器：
claude mcp add --transport http foxprofile https://your-vps.example.com/mcp --header "Authorization: Bearer <token>"
```

```jsonc
// Cursor: ~/.cursor/mcp.json
{ "mcpServers": { "foxprofile": { "url": "http://127.0.0.1:8000/mcp" } } }
```

Claude Desktop 只能启动本地 MCP server：在同一台机器上使用 `foxprofile_mcp.py`，或从其他机器通过 `npx mcp-remote` 桥接。“连接 AI”对话框会生成这两种配置。

之后直接吩咐即可，例如 *“打开 profile tiktok-us-02，进入 tiktok.com 并给我截图”*。

| 分组 | 工具 |
| --- | --- |
| Profile | `list_profiles`, `get_profile`, `create_profile`, `update_profile`, `delete_profile`, `launch_profile`, `stop_profile`, `running_profiles` |
| Cookie 与 fingerprint | `export_cookies`, `import_cookies`, `get_fingerprint`, `reset_fingerprint`, `check_proxy`, `check_profile_ip`, `check_geo` |
| 页面 | `browser_navigate`, `browser_back`, `browser_snapshot`, `browser_get_text`, `browser_click`, `browser_click_at`, `browser_type`, `browser_keyboard`, `browser_press`, `browser_wait_for`, `browser_screenshot`, `browser_evaluate` |
| 标签页 | `browser_tabs`, `browser_tab_new`, `browser_tab_select`, `browser_tab_close` |
| 共享会话与验证码 | `browser_get_ws`, `browser_ws_lock`, `browser_ws_unlock`, `browser_export_ws_state`, `browser_detect_captcha`, `browser_solve_captcha` |
`delete_profile` 会先拒绝仍在运行的 profile，然后连同它的数据目录与 fingerprint 一起删除，无法恢复。它是唯一会销毁整个账号数据的工具，因此 agent 必须显式点名对应 profile。只能打开 `http`、`https` 和 `about:blank`；`file://` 和 `about:config` 被阻止。

## Chrome engine

除 Camoufox（Firefox）外，profile 还可以运行在 **Chrome** engine 上：一个在 C++ 层修补了 fingerprint 伪造的 Chromium 版本（[fingerprint-chromium](https://github.com/adryfish/fingerprint-chromium)，BSD-3 许可证）。创建 profile 时在 **Engine** 中选择；创建后不可更改。浏览器版本（约 140-190 MB，取决于操作系统，从 fingerprint-chromium 的 GitHub releases 下载并经 SHA-256 校验）会在创建第一个 Chrome profile 时立即于后台下载；如果启动时仍然缺失，则会在启动时下载；进度会输出到日志。提前手动下载：`python -m chrome_engine fetch`。

请选择运行 FoxProfile 的机器的操作系统：其他系统的 persona 会泄露该机器的字体，而 Windows/macOS 上的 Linux persona 会被拒绝，因为 WebGL 会暴露真实 GPU。支持：Windows x64、macOS Apple Silicon、Linux x64（真机测试相对较少）。详细信息和测试结果见 [chrome_engine/README.md](chrome_engine/README.md)。

已知限制：

- **字体来自本机。** 其他系统的 persona 会显示本机字体，因此应使用本机的系统。macOS 主机上的 Windows persona 还会出现 0px 覆盖式滚动条。
- **可见窗口会报告真实显示器尺寸。** fingerprint-chromium 148 忽略其屏幕尺寸开关，因此同一台机器上的 profile 共享该屏幕尺寸；后台（headless）浏览器报告 1920x1080。
- **没有 Widevine。** 该版本基于 ungoogled-chromium，DRM 视频（流媒体服务）无法播放，且网页可以检测到这一点。
- **落后于当前 Chrome 几个版本。** FoxProfile 锁定 fingerprint-chromium 148，因为 150 在页面向 canvas 绘制 emoji 时会崩溃。
- **有 proxy 时 WebRTC 完全不发送 UDP**，与 WebRTC Leak Prevent 扩展的策略相同：不会泄露地址，但 WebRTC 通话只能通过 TCP 上的 TURN 服务器进行。

## Cookie 与 fingerprint

![Cookie 与 fingerprint](docs/images/en/cookies.png)

点击 profile 行上的 cookie 按钮打开 **Cookie 与 fingerprint**。**该 profile 的浏览器必须处于停止状态**：FoxProfile 会以 headless 方式打开 profile 来读写 cookie。

- 导入的会话 cookie 会被赋予一年的有效期；否则浏览器关闭时会将其丢弃。
- “生成新 fingerprint”会删除已保存的 fingerprint，下次启动时呈现不同的设备。修改 profile 的操作系统也会重新生成。

## 配置

所有配置均可省略。要覆盖默认值，将 `.env.example` 复制为 `.env`。

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `FOXPROFILE_LANG` | `en` | 界面语言：`en` 或 `vi` |
| `FOXPROFILE_PROFILES_FILE` | `profiles.json` | profile 列表文件 |
| `FOXPROFILE_DATA_DIR` | `camoufox_data` | 数据目录，每个 profile 一个子目录 |
| `FOXPROFILE_LOG_DIR` | `logs` | 日志目录 |
| `FOXPROFILE_LOG_LEVEL` | `INFO` | 日志级别 |
| `FOXPROFILE_PROXY_TIMEOUT` | `10` | proxy 检测超时（秒） |
| `FOXPROFILE_LAUNCH_TIMEOUT` | `90` | API 等待浏览器启动完成的时长（秒） |
| `FOXPROFILE_HEADLESS` | `false`（server 模式为 `true`） | 后台运行浏览器：`true`、`false` 或 `virtual`（Linux + Xvfb） |
| `FOXPROFILE_RESTORE_TABS` | `true` | 恢复上次运行时打开的标签页 |
| `FOXPROFILE_IDLE_RELEASE_MINUTES` | `60` | 空闲释放的初始超时（分钟）；`0` 表示关闭。面板或 `PATCH /api/v1/settings` 保存到 `settings.json` 的值优先 |
| `FOXPROFILE_API_TOKEN` | *(空)* | API、web panel 和 MCP 共用的 token。API 监听超出 `127.0.0.1` 时必填 |
| `FOXPROFILE_API_HOST` | `127.0.0.1` | API 监听地址 |
| `FOXPROFILE_API_PORT` | `8000` | API 端口 |
| `FOXPROFILE_WS_MODE` | server 模式为 `1`，否则为空 | 通过共享 WebSocket launch server 运行 profile |
| `FOXPROFILE_WS_PORT` | `9300` | 对外的 WebSocket 门控端口（`/p/<name>`） |
| `FOXPROFILE_PUBLIC_WS_HOST` | *(空)* | WebSocket URL 中使用的主机名；为空时使用请求的 `Host` 头 |
| `FOXPROFILE_NOVNC_RESOLUTION` | 按指纹推导（回退 `1280x800x24`） | 启用 noVNC 的 profile 的 Xvfb 屏幕尺寸；仅在需要覆盖推导值时设置 |
| `FOXPROFILE_TWOCAPTCHA_API_KEY` | *(空)* | 用于处理 reCAPTCHA v2/v3 和 CutCaptcha 的 2Captcha 密钥 |

### Profile 字段

以下字段保存在 `profiles.json`，在创建 profile 或通过 `PATCH /profiles/{name}` 修改；它们不是环境变量。

| 字段 | 默认值 | 说明 |
| --- | --- | --- |
| `engine` | `camoufox` | `camoufox`（Firefox）或 `chrome`（Chromium）；创建后不可更改 |
| `os_type` | `windows` | fingerprint 生成时模拟的设备所属系统 |
| `proxy` | *(空)* | 每个 profile 独立的 proxy；留空表示直连 |
| `timezone`、`locale` | *(空)* | 固定值；留空表示跟随 proxy 的出口 IP |
| `novnc` | `false` | 通过 noVNC 提供浏览器画面（需要 `FOXPROFILE_HEADLESS=virtual`） |
| `captcha` | `false` | 启动时注入 `playwright-captcha`，并启用验证码端点 |
| `click_stealth` | `false` | 以 Camoufox 的 `forceScopeAccess` 启动，让挑战点击能读取 closed shadow root |

**`click_stealth`** 只对 Camoufox 生效，默认关闭；Chrome profile 在面板上会强制关掉它。开启后，runner 会在启动参数里加入 `forceScopeAccess=True` 和 `i_know_what_im_doing=True`，让 `page.evaluate` 在 system principal 下执行，从而读到 closed shadow root（`Element.shadowRootUnl`）——内置的 Cloudflare 点击正是靠这一点才点得到 Turnstile checkbox。代价是：`evaluate` 是公开的 REST 和 MCP 动作，开启它等于给调用方更高的页面权限，因此请按 profile 逐个开启，并且只在信任调用方时使用。它是启动参数，修改后需要重启该 profile 的浏览器才生效。它不能与 `captcha` 叠加：`captcha` 开启时 Cloudflare 交给 `playwright-captcha`，内置点击链路不参与（同一个 checkbox 有两个 owner 会互相重置）。

### Proxy 格式

`host:port`、`http://host:port`、`https://...`、`socks4://...`、`socks5://...`，可附带 `user:pass@`。proxy 服务商常用的 `host:port:user:pass` 格式也可用。留空表示直连。

### 数据布局

```text
profiles.json                                  profile 列表（名称、engine、proxy、操作系统、timezone、locale）
camoufox_data/<profile>/                       浏览器数据：cookie、历史记录、localStorage
camoufox_data/<profile>/fingerprint.json       设备 fingerprint（Camoufox engine）
camoufox_data/<profile>/chrome_persona.json    设备 fingerprint（Chrome engine）
camoufox_data/<profile>/tabs.json              下次启动要恢复的标签页
schema_version.json                            磁盘数据 schema（{"version": 2}）
runtime.json                                   最后一次打开数据的运行时版本
backups/profiles-<时间戳>/                      拒绝启动前自动创建的备份
logs/foxprofile_YYYYMMDD.log                   每日日志
```

在 Docker 部署中，相同的布局位于 `/data` 下：`profiles.json`、`profiles/<profile>/`、`logs/`、`schema_version.json`、`runtime.json` 和 `backups/`。

> [!WARNING]
> `camoufox_data/` 保存着每个账号的登录 cookie。切勿提交到仓库或分享给他人。

## REST API

前缀 `/api/v1`。应用运行期间，完整参考见 `/docs`。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/health` | 健康检查 |
| `GET` / `POST` | `/profiles` | 列出 / 创建 profile |
| `GET` / `PATCH` / `DELETE` | `/profiles/{name}` | 读取 / 更新 / 删除 profile（`engine` 不可更改） |
| `GET` | `/profiles/{name}/data-dir` | profile 数据目录的路径 |
| `POST` | `/profiles/{name}/export` | 将 profile 导出为 ZIP |
| `POST` | `/profiles/import` | 从 ZIP 导入 profile |
| `GET` | `/profiles/{name}/cookies?format=json\|netscape` | 导出 cookie |
| `POST` | `/profiles/{name}/cookies` | 导入 cookie（`{"content": "<JSON 或 cookies.txt>"}`） |
| `GET` / `DELETE` | `/profiles/{name}/fingerprint` | 查看 / 生成新 fingerprint |
| `GET` | `/profiles/{name}/ip-check` | Cloudflare/ipinfo/ip-api 对该 profile 出口 IP 的判定结果及不一致警告 |
| `GET` | `/browser` | 运行中的 profile |
| `GET` | `/browser/{name}/status` | profile 是否在运行 |
| `POST` | `/browser/{name}/launch` | 启动并等待就绪或失败（已运行或忙时返回 409） |
| `POST` | `/browser/{name}/stop` | 停止 |
| `GET` | `/browser/{name}/ws` | 共享 WebSocket 端点 `{name,url,locked}`（未运行或非 WS 模式时 404） |
| `POST` / `DELETE` | `/browser/{name}/ws-lock` | 获取 / 释放独占锁（`{name,locked}`）；加锁期间页面操作返回 409 |
| `GET` | `/browser/{name}/ws-state` | 导出存储状态（cookie + localStorage）用于手动备份 |
| `POST` | `/browser/{name}/page/detect-captcha` · `solve-captcha` | 检测 / 处理当前标签页中的验证码 |
| `POST` | `/proxy/check` | 检测 proxy |
| `POST` | `/proxy/geo-check` | 对未保存的 `{proxy, timezone, locale}` 执行与 `ip-check` 相同的检查 |
| `POST` | `/browser/{name}/page/navigate` · `back` | 在当前标签页打开 URL、返回上一页 |
| `GET` | `/browser/{name}/page/snapshot` · `text` | 页面无障碍树（用于选择 selector）、页面文本 |
| `POST` | `/browser/{name}/page/click` · `type` · `press` · `wait` | 点击、输入、按键、等待元素（Playwright selector） |
| `POST` | `/browser/{name}/page/click-at` · `keyboard` | 按坐标点击、向焦点元素输入 |
| `POST` | `/browser/{name}/page/scroll` | 滚动当前标签页（`dx`/`dy` 为 CSS 像素；可选 `x`/`y` 先把指针移到该处，滚轮作用于指针下的容器） |
| `GET` | `/browser/{name}/page/screenshot` | 标签页的 PNG/JPEG（`?format=jpeg&quality=75`；`?format=json` 返回 base64；支持 ETag/304；图像按 CSS 像素输出，`click-at` 坐标 1:1） |
| `POST` | `/browser/{name}/page/evaluate` | 执行 JavaScript |
| `GET` / `POST` | `/browser/{name}/page/tabs` | 列出标签页 / 打开新标签页 |
| `POST` / `DELETE` | `/browser/{name}/page/tabs/{index}/select` · `/page/tabs/{index}` | 选择 / 关闭标签页 |
| `GET` | `/mcp/setup?base_url=...` | 各 AI 应用的 MCP 配置（供“连接 AI”对话框使用） |

设置 `FOXPROFILE_API_TOKEN` 后，除 `/health` 和 `/info` 外的每个请求都需要 `Authorization: Bearer <token>`。

示例：

```bash
# 创建一个带 proxy 的 macOS profile。加 "engine": "chrome" 使用 Chrome engine（默认 "camoufox"）。
curl -X POST http://127.0.0.1:8000/api/v1/profiles \
  -H "Content-Type: application/json" \
  -d '{"name": "tiktok-us-02", "os_type": "macos", "proxy": "socks5://user:pass@203.0.113.10:1080"}'

# 启动。运行后返回 200，失败时返回 502 并附原因。
# 加 ?wait=false 立即返回（202）。
curl -X POST http://127.0.0.1:8000/api/v1/browser/tiktok-us-02/launch

# 导出 cookie 为 cookies.txt
curl "http://127.0.0.1:8000/api/v1/profiles/tiktok-us-02/cookies?format=netscape" -o cookies.txt
```

### navigate 的挑战处理

`POST /api/v1/browser/{name}/page/navigate` 新增可选参数 `handle_challenge`（默认 `false`）。设为 `true` 时，`goto` 结束后 FoxProfile 会根据 HTML、响应头和状态码判定挑战类型，再按类型等待它消失，预算 45 秒。返回体保留 `url` 和 `title`，并多出一个键：

```json
{
  "url": "https://example.com/",
  "title": "Example",
  "challenge": {
    "type": "cloudflare-interstitial",
    "resolution": "ok",
    "solved": [],
    "reason": ""
  }
}
```

不传该参数时，返回体与以前完全一致。即使没有检测到挑战，`challenge` 也存在（`type` 为 `"none"`、`resolution` 为 `"ok"`），调用方只需判断一个键。GeeTest 标记命中但未解出时，`type` 仍为 `"none"`，`resolution` 为非 `ok`；客户端判断请以 `resolution` 为准。`solved` 列出途中解掉的页面内 widget；当前求解成功只体现在 `resolution` 上，该字段仍为空，逐项汇报留待后续批次。`reason` 只在结果降级时带有简短说明，例如 `cloudflare-wall`。

| `resolution` | 含义 |
| --- | --- |
| `ok` | 本来就没有挑战，或挑战已通过 |
| `timeout` | 45 秒预算用完；返回该值而不是抛错 |
| `blocked` | 等待器/求解器认为已通过，但页面仍是墙；或该类型没有对应的执行者 |
| `captcha-required` | 需要人工或后续批次的 solver |
| `ip-blocked` | 站点确定性拒绝；需要更换 IP 或 proxy |

本批实际等待 Cloudflare 间歇页、Imperva、Akamai、DDoS-Guard、AWS WAF、DataDome 和 Anubis；Cloudflare 的四段点击链需要 profile 开启 `click_stealth`，未开启时仍会等待，但不会尝试点击。本批还会驱动能触发的页面内 widget：独立的 Turnstile widget（等 token；`click_stealth` 开启时最多点三次，且与源实现一致不发送键盘输入）、ALTCHA（调用 widget 自己的 `verify()`；本地 ALTCHA v1 PoW 在 `pow/` 中可用，但活页面路径不注入页面）、Friendly Captcha（v2 调 `start()`；v1 需要原生库，缺库降级为 `captcha-required`；用 `FOXPROFILE_POW_LIB` 指定库路径，旧名 `FOXPROFILE_POWSOLVE_LIB` 仍作为回退读取）和 CAP（`cap-widget`：优先 `solve()`，否则按坐标点 shadow DOM 里的 trigger）。求解器只触发 widget，绝不写回隐藏 input。hCaptcha、reCAPTCHA 和 DuckDuckGo 仍直接返回 `captcha-required`，留待后续批次接入。

另有两种 widget 已接入求解，但支持范围更窄：

| Widget | 进入方式 | 支持形态与限制 |
| --- | --- | --- |
| GeeTest | 不是独立的 `ChallengeType`：检测结果为 `none` 时，先用廉价的 HTML 预筛（`geetest` / `gt_container` / `initGeetest`，大小写不敏感）判断是否值得碰页面；命中后驱动页面自己的 widget，结果仍走同一套终态复核 | 只支持 v4 滑块；v3 走截图找缺口的兜底路径，点选、图标点选与无感模式不支持；iframe 内的 widget 不处理 |
| 数美 | `DEFAULT_SOLVERS["shumei"]`，与其它页面内 widget 并列 | 只支持 `mode-spatial_select`，且提示语须为「最小 + 单一颜色」；其它题型直接返回 `captcha-required`；iframe 内的 widget 不处理 |

两者都在本地离线分析挑战截图，因此运行依赖新增 `Pillow`，不会调用外部打码服务。任一求解器报 `ok` 之后仍会跑终态复核，页面仍是墙时最终结果为 `blocked`。

45 秒预算从 `goto` 结束后才开始，因此慢页面会叠加总耗时。只有这一个动作放宽到 90 秒页面动作超时（其余动作仍是 60 秒）；若仍超出，会以 504 结束，而不是返回 `challenge`。MCP 的 `browser_navigate(profile, url)` 本批尚未暴露 `handle_challenge`。

完整的类型矩阵、各家通过判据、可选 PoW 原生库与排错顺序，见 [docs/CHALLENGE.md](docs/CHALLENGE.md)。

```bash
# 等待挑战通过，而不是拿到墙页
curl -X POST http://127.0.0.1:8000/api/v1/browser/tiktok-us-02/page/navigate \
  -H "Content-Type: application/json" \
  -d '{"url": "https://example.com/", "handle_challenge": true}'
```

## 开发

```bash
pip install -r requirements-dev.txt
ruff check src tests chrome_engine
ruff format --check src tests chrome_engine
pytest                  # 需要真实浏览器的测试在未下载浏览器时自动跳过
```

项目结构、代码约定和 PR 流程见 [CONTRIBUTING.md](CONTRIBUTING.md)。UI 改动需遵循 [DESIGN.md](DESIGN.md)，并更新 web panel。发布说明见 [CHANGELOG.md](CHANGELOG.md)。

## 参与贡献

欢迎各种形式的贡献：bug 报告、功能建议、文档、翻译和代码。

- Bug 和建议：从模板创建 [issue](https://github.com/chienbm98/foxprofile/issues/new/choose)。
- 代码：提交 Pull Request 前请先阅读 [CONTRIBUTING.md](CONTRIBUTING.md)。
- 安全问题：**不要**创建公开 issue，请参阅 [SECURITY.md](SECURITY.md)。
- 所有参与者都需要遵守[行为准则](CODE_OF_CONDUCT.md)。

如果 FoxProfile 对你有用，欢迎在 GitHub 上给它一个 ⭐。

## 合理使用

反检测浏览器是合法工具，可用于隐私保护、Web 测试以及代理机构管理客户账号。但在同一平台运行多个账号仍可能违反 Facebook、TikTok、Google、Shopee 等的服务条款。你需对自己的使用方式负责。

## 许可证

基于 [MIT 许可证](LICENSE)发布。Copyright (c) 2026 chienbm98。

## 致谢

- daijro 的 [Camoufox](https://github.com/daijro/camoufox) 浏览器。
- adryfish 的 [fingerprint-chromium](https://github.com/adryfish/fingerprint-chromium)（Chrome engine，BSD-3）。
- [Be Vietnam Pro](https://github.com/bettergui/BeVietnamPro) 和 [JetBrains Mono](https://github.com/JetBrains/JetBrainsMono) 字体，SIL Open Font License（`src/assets/fonts/`）。
