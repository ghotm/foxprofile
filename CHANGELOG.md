# Changelog

Định dạng theo [Keep a Changelog](https://keepachangelog.com/vi/1.1.0/); phiên bản theo [Semantic Versioning](https://semver.org/lang/vi/).

## [Unreleased]

### 新增
- **空闲自动释放浏览器**：全局设置 `FOXPROFILE_IDLE_RELEASE_MINUTES`（默认 60 分钟，`0` 关闭）作为初始值；有外部 WS client 或 noVNC 观看者连接时保持运行，全部断开后超过设定时间自动调用 `stop_profile`（与手动停止相同的优雅关闭，cookie 正常落盘）。可在 web 面板或 `GET/PATCH /api/v1/settings` 修改，改动保存在 `settings.json`。
- **MCP 对齐 REST 缺口**：新增 `delete_profile(name)`（要求 profile 已停止，删除时一并移除其数据目录与 fingerprint，不可恢复；不存在返回 404）。空闲释放阈值刻意**不**提供 MCP 工具——它属于运维设置，只从 web 面板或 `PATCH /api/v1/settings` 修改，避免模型自行放宽资源回收策略。
- **MCP 再补齐四个 REST 缺口**：新增 `browser_keyboard(profile, text)`（向当前焦点元素发送键盘输入，无需 selector，对应 `POST /browser/<name>/page/keyboard`）与 `check_geo(proxy="", timezone="", locale="")`（保存 profile 前预览「代理 + 时区 + 语言」组合的落地国家/城市、自动时区与冲突告警，对应 `POST /proxy/geo-check`，空字符串表示未提供）；`browser_navigate` 新增 `wait_until`（`load` / `domcontentloaded` / `networkidle` / `commit`，默认 `load`，始终随 body 发送）；`browser_type` 新增 `timeout_ms`（默认 `10000`，范围 100–120000，映射到 REST body 的 `timeout` 键）。
- **Triển khai Docker một container** (`Dockerfile`, `docker-compose.yml`, `docker/entrypoint.sh`): web panel, REST API, MCP, Camoufox, Xvfb và trợ thủ noVNC chạy chung; `./data` giữ `profiles.json`, thư mục từng profile, log, `schema_version.json`, `runtime.json` và `backups/` qua mọi lần rebuild. Có `PUID`/`PGID`, `shm_size: 1g` và font CJK để tab không crash và trang tiếng Trung/Nhật/Hàn không thành ô vuông.
- **noVNC theo từng profile** (mặc định tắt): profile bật noVNC chạy trên Xvfb ở độ phân giải thật (`FOXPROFILE_NOVNC_RESOLUTION`, mặc định `1280x800x24`), xem tại `/p/<tên>/vnc?token=...`; cần `HEADLESS=virtual`.
- **Phiên trình duyệt dùng chung qua WebSocket**: mở một cổng `ws://<host>:9300/p/<tên>?token=...`; nhiều client Playwright dùng cùng context với fingerprint, proxy, timezone và cookie của profile, và REST/MCP cũng đi qua chính trình duyệt đó. Thêm `GET /browser/<tên>/ws`, `POST`/`DELETE /browser/<tên>/ws-lock`; trong lúc khóa, launch và thao tác trang trả 409 `profile_busy`. Đóng context bị từ chối; `browser.close()` được trả thành công giả rồi ngắt riêng client đó; muốn kết thúc profile thì gọi stop.
- **Giải captcha** (bật theo profile, mặc định tắt): `POST /browser/<tên>/page/detect-captcha` và `POST /browser/<tên>/page/solve-captcha`; hỗ trợ Turnstile/Interstitial dạng bấm và reCAPTCHA v2/v3/CutCaptcha qua `FOXPROFILE_TWOCAPTCHA_API_KEY`. MCP có thêm `browser_detect_captcha`, `browser_solve_captcha`.
- MCP có thêm `browser_get_ws`, `browser_ws_lock`, `browser_ws_unlock`, `browser_export_ws_state`.
- **挑战检测与等待层**（`src/services/challenge/`，移植自 trawl）：从 HTML、响应头与状态码按固定优先级判定 16 类挑战（Cloudflare 间歇页/Turnstile、Imperva、Akamai、DDoS-Guard、AWS WAF、DataDome、DuckDuckGo、Anubis、ALTCHA、Friendly Captcha、CAP、hCaptcha、reCAPTCHA、Shumei）；`cf-mitigated`、`x-amzn-waf-action`、`x-dd-b` 等响应头优先于页面标记，被动 telemetry 不单独构成挑战。另含按厂商轮询的 7 个等待器、`aws-waf-token`/`datadome` cookie 快照，以及解法跑完后的终态复核（`persistentBrowserWall`）。（M3 已把它接线到 `navigate` 并加入 Cloudflare 点击，见下条。）
- **`navigate` 的挑战处理**：`POST /browser/<name>/page/navigate` 新增可选参数 `handle_challenge`（默认 `false`）。开启后 `goto` 结束会判定挑战类型并按类型等待，预算 45 秒，响应新增 `challenge: {type, resolution, solved, reason}`；`false` 时返回体与以前完全一致。本批实际等待 Cloudflare 间歇页（含点击，需 `click_stealth`）、Imperva、Akamai、DDoS-Guard、AWS WAF、DataDome、Anubis；Turnstile 独立 widget、ALTCHA、Friendly Captcha、CAP、hCaptcha、reCAPTCHA、数美、DuckDuckGo 只返回 `captcha-required`（M4/M5 接入 solver）。`resolution` 取值为 `ok` / `timeout` / `blocked` / `captcha-required` / `ip-blocked`，超时不会抛错。MCP 的 `browser_navigate` 本批尚未暴露该参数（后续已加为 `handle_challenge`）。
- **页面内挑战求解器接线**（M4）：`handle_challenge` 现在把四类 widget 交给各自的求解器——独立 Turnstile widget（等 token；`click_stealth` 开启时最多点三次，且与源一致不发送键盘输入）、ALTCHA（调用 widget 自己的 `verify()`）、Friendly Captcha（v2 调 `start()`；v1 需原生库，用 `FOXPROFILE_POW_LIB` 指定库路径（旧名 `FOXPROFILE_POWSOLVE_LIB` 作为回退），缺库降级为 `captcha-required`）与 CAP（优先 `cap-widget` 的 `solve()`，否则按坐标点 shadow DOM 里的 trigger）。求解器只触发 widget、绝不写回隐藏 input；返回 `captcha-required` 时不重试，抛异常也只降级为 `captcha-required`，不会冒泡成 REST 错误。hCaptcha、reCAPTCHA、数美与 DuckDuckGo 仍直接返回 `captcha-required`。本地 PoW 在一次性 forkserver 子进程里执行（硬上限 1 秒、全局单槽串行），浏览器控制服务启动时预热一次，预热失败只记日志。包根新导出 `solve_altcha` / `solve_friendly` / `solve_cap` / `wait_turnstile_widget` / `prewarm`。
- **`click_stealth`**（按 profile，默认关闭）：开启后 Camoufox 以 `forceScopeAccess=True`、`i_know_what_im_doing=True` 启动，`page.evaluate` 在 system principal 下执行，能读到 closed shadow root（`Element.shadowRootUnl`），Cloudflare 的 Turnstile checkbox 才点得到。`evaluate` 是公开的 REST/MCP 动作，开启等于给调用方更高的页面权限，因此默认关、按 profile 逐个开；修改后需重启该 profile 的浏览器才生效，Chrome profile 在面板上强制关闭；与 `captcha` 互斥（`captcha` 开启时 Cloudflare 交给 `playwright-captcha`）。
- Tài liệu `docs/WS.md` (quy ước client WebSocket) và `docs/DEPLOY.md` (Docker, volume, khôi phục sau rebuild).
- **页面内挑战求解器接线（M5）**：`handle_challenge` 现在支持 GeeTest v4 滑块与数美 `mode-spatial_select` 点选。GeeTest 没有独立的 `ChallengeType`，走 `solvers/embedded.py` 的 HTML 预筛通道：检测结果为 `none` 时先用 `geetest` / `gt_container` / `initGeetest` 判断是否值得碰页面，未命中时一次 `evaluate` 都不多发；数美作为 `DEFAULT_SOLVERS` 的一员，`PAGE_CAPTCHA_TYPES` 只保留 hCaptcha、reCAPTCHA 与 DuckDuckGo。两者都在本地用 Pillow 离线分析截图，求解结果仍经 `persistent_browser_wall` 终态复核；包根新导出 `solve_geetest` / `solve_shumei` / `solve_embedded` / `match_geetest_piece` / `find_geetest_notch` / `analyze_click_captcha` / `has_geetest_slide` / `has_shumei_widget` / `ShumeiTarget`。

### Thay đổi
- **查看器支持滚动**：远程查看器新增 ↑/↓/←/→ 四个滚动按钮（一次滚 70% 视口），并转发鼠标滚轮（120ms 累积节流，按指针位置滚到对应的滚动容器）；新增 `POST /browser/{name}/page/scroll`，`mouse.wheel` 不可用时降级为 `window.scrollBy`。
- **查看屏幕更流畅、更省带宽**：面板截图轮询改用 JPEG（`?format=jpeg&quality=75`，1 秒一帧），并按 `ETag`/`If-None-Match` 跳过静止画面——304 时不传帧、不重建图片（零带宽）；同时修复 DPR≠1 时点击坐标偏移：截图固定 `scale=css`，图像尺寸等于 CSS 像素，`click-at` 坐标 1:1。`GET /browser/<name>/page/screenshot` 现支持 `format=jpeg|png|json` 与 `quality`（1–100）；MCP 的 `browser_screenshot` 行为不变（`format=json` 仍返回 PNG）。
- Web 面板语言从越南语改为中文：默认 `zh`（点"中文"），English 仍可用；文档新增中文版 `README.zh.md` 取代 `README.vi.md`。
- Ở chế độ server (`python -m src.server`), mỗi profile chạy một launch server WebSocket với context bền (`FOXPROFILE_WS_MODE=1`), và REST/MCP trở thành client của chính phiên đó thay vì runner tự mở trình duyệt. Hành vi REST/MCP không đổi; chế độ desktop giữ nguyên.
- Dữ liệu cũ được nâng cấp tại chỗ: profile thiếu `novnc`/`captcha`/`click_stealth` nhận `false`, có ghi `schema_version.json`; nếu `runtime.json` khác phiên bản đang chạy, FoxProfile sao lưu profile vào `backups/` rồi từ chối khởi động, không tự xóa hay tạo lại profile.
- Cấu hình mới: `FOXPROFILE_WS_MODE`, `FOXPROFILE_WS_PORT`, `FOXPROFILE_PUBLIC_WS_HOST`, `FOXPROFILE_NOVNC_RESOLUTION`, `FOXPROFILE_TWOCAPTCHA_API_KEY`; mỗi profile có thêm ba cờ `novnc`, `captcha` và `click_stealth`.

### 修复
- **noVNC 视图不再被裁切**：Xvfb 屏幕尺寸改为按 profile 指纹推导（screen 的 CSS 尺寸 × devicePixelRatio），浏览器窗口不再大于屏幕、右侧和下方不再缺失；`FOXPROFILE_NOVNC_RESOLUTION` 仅作为显式覆盖，未设置时不再固定为 `1280x800x24`。

### 移除
- 移除 Flet 桌面端，只保留 web 面板、REST API 和 MCP 三个入口；`flet` 依赖一并删除。桌面端相关测试与文档段落同步移除，代码仍可从 git 历史找回。
### 移除
- 移除 Flet 桌面端，只保留 web 面板、REST API 和 MCP 三个入口；`flet` 依赖一并删除。桌面端相关测试与文档段落同步移除，代码仍可从 git 历史找回。

## [2.5.0] - 2026-11-25

### 新增
- web 面板侧栏底部新增“Buy me a coffee”支持链接与版权行（GitHub 链接、版本、MIT 许可）。它们只是普通链接，用户点击前不发起任何网络请求。

## [2.4.1] - 2026-11-18

### Sửa
- CI: kiểm tra timezone của Chrome engine không còn báo sai khi hệ điều hành dùng tz database mới (Linux gần đây đã bỏ các tên cũ như `Asia/Saigon`, `Asia/Calcutta`, `Europe/Kiev`). Các tên cũ được quy về tên chuẩn trước khi so sánh, không còn phụ thuộc hệ thống còn giữ tên cũ hay không.

### Phụ thuộc
- Nâng `camoufox` lên `>=0.5.9`, `tzdata` lên `>=2026.6`; `flet` lên `>=1.1.2` (đã chạy thử app desktop với bản mới). Dev: `pytest` `>=9.2.0`, `ruff` `>=0.17.4`.

## [2.4.0] - 2026-10-30

### Thay đổi
- Engine Chrome không còn là thử nghiệm: bỏ nhãn "experimental"/"thử nghiệm" trong app, web panel, API và MCP. README có mục "Giới hạn đã biết" (font lấy từ máy, kích thước màn hình thật khi chạy có cửa sổ, không có Widevine, ghim bản 148, WebRTC khi có proxy).
- Locale tự động được chọn một lần cho mỗi quốc gia rồi giữ cố định theo profile (file `geo_locale.json` trong thư mục profile), trên cả Camoufox và Chrome. Trước đây locale bị chọn lại ngẫu nhiên ở mỗi lần mở, nên cùng một tài khoản có thể hôm nay là `en-US`, hôm sau là `es-US`. Locale này đi kèm khi xuất profile và bị xoá khi tạo fingerprint mới.
- Kiểm tra IP không còn cảnh báo "locale ngẫu nhiên"; khi kiểm tra theo profile (`/profiles/{name}/ip-check`, MCP `check_profile_ip`) kết quả hiện locale mà profile đang giữ.
- Ngôn ngữ giao diện mặc định của app desktop và web panel là English; đặt `FOXPROFILE_LANG=vi` (hoặc bấm "Tiếng Việt" trong app) để dùng tiếng Việt.

### Sửa
- App desktop: nút "Launch" không còn bị gãy chữ thành hai dòng khi dùng giao diện English.
- Proxy dạng `host:port:user:pass` có `@` hoặc `:` trong mật khẩu không còn bị bỏ qua (trước đây profile mở mà không qua proxy). Chấp nhận proxy IPv6 dạng `[2001:db8::1]`; host proxy tối đa 253 ký tự.
- Tên profile không phân biệt hoa thường: "Demo" và "demo" không còn tạo được hai profile dùng chung một thư mục dữ liệu trên Windows/macOS. Đổi tên chỉ khác hoa thường vẫn giữ nguyên dữ liệu; tên chứa ký tự điều khiển bị từ chối.
- Đổi tên profile sang tên có thư mục dữ liệu sót lại trả về lỗi 409 thay vì làm hỏng danh sách profile. `profiles.json` được ghi nguyên tử, và các thao tác đồng thời (API, MCP, app) không còn ghi đè lẫn nhau, gây lỗi 500 hay xoá nhầm thư mục của profile vừa tạo lại.
- Proxy không vào được mạng báo lỗi dễ hiểu ("no internet connection through proxy host:port") thay vì chuỗi lỗi nội bộ; chi tiết vẫn có trong log.
- MCP `update_profile(proxy="")` xoá được proxy.
- Điều khiển trang từ chối cả scheme bị mã hoá phần trăm (`%66ile:`) và URL hỏng như `[::1`.
- Web panel: xác nhận "New fingerprint" không còn đóng luôn hộp thoại cookie; Esc đóng màn hình xem trực tiếp và đúng hộp thoại trên cùng; hiện lỗi kèm nút Thử lại khi không kết nối được server thay vì trang trắng; nút Lưu và các thao tác cookie bị khoá khi đang chạy; lỗi 422 hiển thị dễ đọc.
- App desktop: hỏi xác nhận trước khi tạo fingerprint mới; ô chọn ở tiêu đề bảng không còn bỏ chọn các profile ở trang khác; rail hiện số profile và số trình duyệt đang chạy; hộp thoại xoá nói rõ cookie và dữ liệu sẽ mất vĩnh viễn.

## [2.3.1] - 2026-10-09

### Sửa
- Web panel: bảng profile không còn tràn mất cột thao tác (Mở/Dừng) khi cửa sổ trình duyệt hẹp hơn khoảng 1460px; bảng giờ đổi bố cục theo bề rộng thực của chính nó.
- Profile không còn kẹt ở trạng thái "Đang mở" trên app desktop khi cùng lúc được mở qua API hoặc MCP; hai lệnh mở đồng thời cho cùng một profile không còn khởi chạy hai trình duyệt.

## [2.3.0] - 2026-10-09

### Thay đổi
- Thiết kế lại giao diện app desktop và web panel theo một hệ thống chung (xem `DESIGN.md`): nền giấy sáng, rail xanh, bảng profile thẳng cột với cột Thiết bị / Proxy / Timezone · Locale, và "dấu" trạng thái (đang chạy, đang mở, lỗi) phân biệt bằng cả hình dạng lẫn màu. Font Be Vietnam Pro và JetBrains Mono được đóng gói sẵn (OFL), chạy được không cần mạng.
- Thêm bộ lọc profile kèm số đếm (tất cả, đang chạy, có/không proxy, engine Chrome) trên cả hai giao diện; web panel có thêm thao tác hàng loạt và hộp thoại xác nhận riêng; app desktop đổi được Tiếng Việt / English ngay khi đang chạy.
- Thuật ngữ chuyên ngành giữ tiếng Anh trong giao diện tiếng Việt (fingerprint, engine, timezone, locale).

### Thêm
- Nhân **Chrome (thử nghiệm)** bên cạnh Camoufox, dựa trên fingerprint-chromium: chọn khi tạo profile trên app, web panel, REST API (`"engine": "chrome"`) và MCP (`create_profile(engine="chrome")`). Nhân cố định sau khi tạo. Cookie, fingerprint, điều khiển trang, mở lại tab và Kiểm tra IP dùng được như profile Camoufox. Bản trình duyệt được tự tải ở nền khi tạo profile Chrome đầu tiên, hoặc lúc mở profile nếu chưa có (cũng tải tay được bằng `python -m chrome_engine fetch`).
- Proxy dạng `host:port:user:pass` (định dạng thường gặp của nhà bán proxy) được chấp nhận ở mọi nơi nhập proxy, kể cả có tiền tố `socks5://`.
- Mở lại các tab đang mở khi profile được dừng (lưu vào `camoufox_data/<profile>/tabs.json` mỗi 2 giây khi tab thay đổi, chỉ `http`/`https`, tối đa 30 tab). Tắt bằng `FOXPROFILE_RESTORE_TABS=false`.

### Sửa
- Rò rỉ DNS khi dùng proxy `socks5://`/`socks4://`: việc tra IP đi ra lúc mở profile và nút **Kiểm tra IP** từng phân giải tên miền bằng DNS của máy (lộ nhà mạng thật). Nay chuyển sang `socks5h://`/`socks4a://` để proxy phân giải. Bản thân trình duyệt không bị ảnh hưởng.
- Chế độ `HEADLESS=virtual` (server Linux) không còn bỏ sót tiến trình Xvfb khi profile mở lỗi (ví dụ proxy không vào được) hoặc khi runner bị kill cứng/crash. Runner tự quản lý màn hình ảo và ghi lại Xvfb nó đã bật (theo PID và thời điểm khởi động, trong thư mục tạm riêng của user) để launcher, hoặc lần mở sau, tắt đúng Xvfb đó.

## [2.2.0] - 2026-10-08

### Thêm
- Đặt cố định múi giờ (IANA) và ngôn ngữ (`vi-VN`) cho từng profile; để trống vẫn tự động theo IP.
- Nút **Kiểm tra IP**: đối chiếu IP đi ra với Cloudflare, ipinfo và ip-api, cảnh báo lệch quốc gia/múi giờ, IP datacenter, proxy dual-stack và ngôn ngữ ngẫu nhiên. Có trên app, web panel, REST API (`GET /profiles/{name}/ip-check`, `POST /proxy/geo-check`) và MCP (`check_profile_ip`).
- Hướng dẫn triển khai lên server Linux (`docs/DEPLOY.md`, `deploy/`) và các script e2e thủ công (`tests/e2e/`).

## [2.1.0] - 2026-10-08

### Thêm
- MCP server (27 tool) cho AI agent, qua stdio và qua HTTP tại `/mcp`.
- Web panel có token bảo vệ, xem và điều khiển màn hình trình duyệt từ xa.
- Server mode chạy ẩn trình duyệt (`python -m src.server`).
- Hộp thoại hướng dẫn kết nối MCP cho Claude Code, Cursor, VS Code và Claude Desktop.

### Sửa
- Server mode đọc đúng `FOXPROFILE_HEADLESS` từ `.env`.

## [2.0.0] - 2026-10-08

Phát hành đầu tiên của FoxProfile: vân tay cố định theo profile, proxy riêng, xuất/nhập cookie (JSON và Netscape), REST API, giao diện tiếng Việt/tiếng Anh.

[Unreleased]: https://github.com/chienbm98/foxprofile/compare/v2.5.0...HEAD
[2.5.0]: https://github.com/chienbm98/foxprofile/compare/v2.4.1...v2.5.0
[2.4.1]: https://github.com/chienbm98/foxprofile/compare/v2.4.0...v2.4.1
[2.4.0]: https://github.com/chienbm98/foxprofile/compare/v2.3.1...v2.4.0
[2.3.1]: https://github.com/chienbm98/foxprofile/compare/v2.3.0...v2.3.1
[2.3.0]: https://github.com/chienbm98/foxprofile/compare/v2.2.0...v2.3.0
[2.2.0]: https://github.com/chienbm98/foxprofile/compare/v2.1.0...v2.2.0
[2.1.0]: https://github.com/chienbm98/foxprofile/compare/v2.0.0...v2.1.0
[2.0.0]: https://github.com/chienbm98/foxprofile/releases/tag/v2.0.0
