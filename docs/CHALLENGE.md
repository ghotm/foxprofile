# 挑战处理（captcha / WAF）运维与维护指南

本文件面向部署者与维护者，说明 FoxProfile 内置的挑战处理层怎么开、能过什么、过不了什么、出问题先看哪里。
安装、Docker、REST/MCP 的通用说明见 `README.zh.md` 与 `docs/DEPLOY.md`；此处只讲挑战这一层。

挑战层从 [trawl](https://github.com/germondai/trawl) 移植而来，保留其分层结构：

```
检测（detect）→ 等待器（waiters）或求解器（solvers）→ 终态复核（browser_wall）
```

代码在 `src/services/challenge/`，**不改变** runner 与 REST 的既有行为，只在 `handle_challenge=true` 时介入。

## 1. 怎么开启

### 1.1 单次请求

```bash
curl -X POST http://127.0.0.1:8000/api/v1/browser/tiktok-us-02/page/navigate \
  -H "Authorization: Bearer $FOXPROFILE_API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"url": "https://example.com/", "handle_challenge": true}'
```

`handle_challenge` 默认 `false`；不传时返回体与以前完全一致（只有 `url` / `title`）。

### 1.2 Cloudflare 点击链（per-profile）

Cloudflare 间歇页需要真的点那个复选框。这条路依赖启动层加固，代价是 `page.evaluate` 获得更高权限，因此做成了 **per-profile、默认关闭** 的开关：

- Web 面板编辑 profile → 勾选「挑战点击读取 closed shadow root」（`click_stealth`）。
- 或 REST `PATCH /api/v1/profiles/{name}` → `{"click_stealth": true}`。
- **改完要重启该 profile 的浏览器**才生效。

开启后 runner 会在 Camoufox 启动配置里加 `forceScopeAccess=True`（并置 `i_know_what_im_doing=True` 静音告警），使 closed shadow root 可读，点击链的 A 段才能拿到 Turnstile 的 checkbox。

已知取舍：

- 权限面变大：`evaluate` 以更高权限执行，只对确认可信的 profile 开启。
- 与 `captcha` 互斥：`captcha=true` 时 Cloudflare 交给 `playwright-captcha` 库，内置点击链不参与（否则两套会重复点、重置 widget）。实际判定是 `click_enabled = click_stealth and not captcha`。
- Chrome 引擎下强制关闭（面板会锁成 false）。

## 2. 返回结构与 `resolution`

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

`challenge` 恒存在（没检测到就是 `type: "none"`），调用方只需判一个键。

| `resolution` | 含义 | 调用方该怎么办 |
| --- | --- | --- |
| `ok` | 没有挑战，或已经过去 | 正常抓内容 |
| `timeout` | 45 秒预算用尽 | 可重试；仍超时就换 IP 或加预算 |
| `blocked` | 等待器/求解器说过了，但终态复核仍是墙；或该类型没有处理器 | 换 IP / 换 profile；不要盲目重试 |
| `captcha-required` | 需要人或付费求解器 | 交给人工、`playwright-captcha` 或外部服务 |
| `ip-blocked` | 站点直接拒绝 | 换出口 IP 或代理 |

两点容易误用：

- GeeTest 命中但没解出来时 `type` 仍是 `"none"`，`resolution` 才是非 `ok`。**请以 `resolution` 为准。**
- `solved` 目前恒为空——求解成功只体现在 `resolution`。字段留着是为了将来列出解过的 widget。

## 3. 能力矩阵

### 3.1 有等待器（等 cookie / token / 页面变化）

| 挑战 | 通过判据（简） |
| --- | --- |
| Cloudflare 间歇页 | 连续两次非挑战 + load；`cf_clearance` 域名匹配后会重导航一次复核 |
| Imperva | `reese84` / `___utmvc` 生效后重导航 |
| Akamai | `_abck` 第二段不为 `-1`，6 秒后重导航复核 |
| DDoS-Guard | `__ddg2_` / `__ddg5_`，宽限 8 秒、最多重导航 2 次 |
| AWS WAF | 出现新 token 且连续两次非挑战；有 token 仍墙 → `ip-blocked` |
| DataDome | cookie 值变化且连续两次无墙；`t=bv` → `ip-blocked`，滑块 → `captcha-required` |
| Anubis | 页面自身 JS 算 PoW；连续两次同 URL 且无验证态 |

### 3.2 有页面内求解器（只触发 widget，不写回隐藏字段）

| Widget | 做法 | 限制 |
| --- | --- | --- |
| Turnstile（独立） | 等 token；`click_stealth` 开启时最多点 3 次，从不发键盘 | 勾选态不算通过，必须见到 token |
| ALTCHA | 调 widget 自己的 `verify()` | v1 本地 PoW 在 `pow/` 里，不会注入活页面 |
| Friendly Captcha | v2 调 `start()`；v1 需原生库 | 缺 `libpowsolve` 时 35ms 内降级为 `captcha-required` |
| CAP | `solve()` 优先，否则点 shadow DOM 里的 trigger | token 非空即成功（与源一致） |
| GeeTest | 图像 NCC 匹配缺口 + 拖动 | **只支持 v4 滑块**；点选、图标点选、无感模式不支持；iframe 内不支持 |
| 数美 | HSV 取色 + 最小连通块 bbox 中心点击 | **只支持 `mode-spatial_select`**，且提示语须是「单一颜色取最小」；其它模式直接 `captcha-required`；iframe 内不支持 |

### 3.3 只检测、不处理（直接 `captcha-required`）

hCaptcha、reCAPTCHA、DuckDuckGo。这三类要么需要点击/音频求解（未移植），要么源项目本身也只做检测。

## 4. 依赖与运行时

| 依赖 | 用途 | 备注 |
| --- | --- | --- |
| `lxml[cssselect]` | HTML 解析与选择器 | manylinux wheel，不需要 `libxml2-dev` |
| `Pillow>=10` | GeeTest / 数美的截图分析 | 纯本地，无外部调用 |
| `libpowsolve.so`（可选） | Friendly Captcha v1 原生 PoW | 用 `FOXPROFILE_POW_LIB` 指向；旧名 `FOXPROFILE_POWSOLVE_LIB` 仍作为回退。缺它只会让 v1 降级，不影响其它类型 |

PoW 运行时要点（`pow/runtime.py`）：

- 在**可 kill 的子进程**里跑（forkserver，POSIX；spawn 兜底），硬超时上限 1 秒、载荷上限 16 KB、全局单槽。
- `run_pow` 是同步阻塞调用，最坏占用调用线程约 3 秒，**async 层必须用 `loop.run_in_executor` 卸载**；不能用 `asyncio.to_thread` 实现它（线程不可 kill）。
- 服务启动时会预热一次 forkserver，抹平首次 250ms 的启动成本。

## 5. 预算与超时

- 挑战预算：`CHALLENGE_BUDGET_MS = 45_000`，从 `goto` 结束开始计。
- 动作超时：只有 `handle_challenge=true` 的 navigate 放宽到 **90 秒**，其余动作仍是 60 秒。
- 两者都超了才会看到 504（而不是返回一个 `challenge`）。慢站 + 挑战时优先调大上游调用方的超时。

## 6. 排错顺序

1. **先看 `resolution` 再怀疑代码。** `ip-blocked` 与大部分 CF 间歇页 `timeout` 都是出口 IP 信誉问题——机房 IP 打 CF 间歇页基本必失败，裸 Camoufox 也一样。需要住宅/移动 IP 复测。
2. **`blocked` 且 `reason` 形如 `cloudflare-wall`**：说明等待器认为过了但终态复核仍见墙。多半是 clearance cookie 没落到对的域名，或站点改了墙的标记。
3. **`captcha-required` 但站点看起来是 Turnstile**：确认 `click_stealth` 是否开启并**重启过** profile；确认 profile 没同时开 `captcha`（互斥）。
4. **日志看不到挑战细节**：挑战模块用 `getLogger(__name__)`，不在 `foxprofile` logger 树下。需要时单独配 `src.services.challenge` 的 logger 级别。
5. **真机复现**：用内置端到端脚本，它自起服务、建 profile、跑真实站点：

```bash
xvfb-run -a python tests/e2e/challenge_m3_e2e.py --click-stealth on --port 8123
# 只测指定站点
xvfb-run -a python tests/e2e/challenge_m3_e2e.py --no-defaults --url cf=https://example.com/
```

## 7. 维护者地图

| 模块 | 职责 |
| --- | --- |
| `types.py` | `CHALLENGE_TYPES`（16 项，顺序即契约）、`Resolution`、`ChallengeOutcome` |
| `budget.py` | 可注入时钟的预算；`slice` 从剩余时间派生，`sleep` 自动 clamp |
| `html_dom.py` | lxml 包装；任何损坏输入都不抛 |
| `detect.py` | 16 类判定，**响应头优先**（`cf-mitigated` / `x-amzn-waf-action` / `x-dd-b`） |
| `anubis.py` | Anubis 参数提取与 PoW 摘要拼接 |
| `browser_wall.py` | 终态复核：过了挑战之后页面是不是还是墙 |
| `cookies.py` | clearance cookie 快照与域名匹配 |
| `waiters/` | 各家等待器；`cloudflare_click.py` 是四段点击链 |
| `solvers/` | 页面内 widget；`*_image.py` 是纯图像算法 |
| `pow/` | 可 kill 的 PoW 子进程与本地算法 |
| `router.py` | 分派：detect → waiter/solver → 终态复核 |

改这一层时的两条硬规矩：

- **不要给 `ChallengeType` 加值。** 16 项是对外契约；GeeTest/数美这类不是独立类型的，走「页面内 widget」通道。
- **纯函数模块不要 import `playwright`。** 等待器需要 `Page` 时用 `Protocol` 或 `TYPE_CHECKING`，测试全部用 fake page，不启浏览器。

## 8. 测试

```bash
# 挑战层离线测试（不启浏览器、不联网）
python -m pytest tests/challenge -q

# 全量
FOXPROFILE_API_TOKEN= python -m pytest -q --ignore=tests/e2e
```

`tests/challenge/fixtures/` 里的 HTML 夹具逐字来自 trawl，文件头注明来源路径与行号；改判定规则时优先补夹具，不要只改断言。
