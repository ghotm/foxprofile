"""包导出面的测试：公开名字齐全、``__all__`` 不漂移、导入不拖进 playwright。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

import src.services.challenge as challenge

# 每个模块必须出现在包级命名空间里的公开名字。分组只为可读，导出是扁平的。
REQUIRED_BY_MODULE: dict[str, tuple[str, ...]] = {
    "types": ("CHALLENGE_TYPES", "ChallengeType", "Resolution", "ChallengeOutcome"),
    "budget": ("Budget",),
    "html_dom": ("Doc", "parse_html"),
    "detect": (
        "detect_challenge_type",
        "is_cloudflare_error_url",
        "is_cloudflare_challenge_title",
        "has_cloudflare_challenge_header",
        "is_cloudflare_page",
        "get_aws_waf_action",
        "get_datadome_action",
        "has_embedded_widget_markers",
        "has_altcha",
        "has_friendly_captcha",
        "has_cap_challenge",
        "has_recaptcha",
        "has_hcaptcha",
        "has_shumei",
        "has_imperva_challenge",
        "has_akamai_challenge",
    ),
    "anubis": (
        "is_anubis_page",
        "anubis_challenge_params",
        "anubis_digest_input",
        "anubis_page_state",
    ),
    "browser_wall": (
        "Wall",
        "persistent_browser_wall",
        "is_blocked",
        "is_challenge_wall",
    ),
    "cookies": ("domain_matches", "snapshot_cookies"),
    "waiters": (
        "wait_cloudflare",
        "wait_imperva",
        "wait_akamai",
        "wait_ddosguard",
        "wait_awswaf",
        "wait_datadome",
        "wait_anubis",
        "wait_visible",
        "wait_turnstile_widget",
    ),
    "solvers": (
        "solve_altcha",
        "solve_friendly",
        "solve_cap",
        "solve_geetest",
        "solve_shumei",
        "solve_embedded",
        "match_geetest_piece",
        "find_geetest_notch",
        "analyze_click_captcha",
        "has_geetest_slide",
        "has_shumei_widget",
        "ShumeiTarget",
    ),
    "pow": ("prewarm",),
}


@pytest.mark.parametrize(
    ("module", "name"),
    [(module, name) for module, names in REQUIRED_BY_MODULE.items() for name in names],
)
def test_public_name_is_exported(module: str, name: str) -> None:
    """逐个模块地确认公开名字能从包根导入。"""
    assert hasattr(challenge, name), f"src.services.challenge 缺少 {module}.{name}"


def test_all_entries_are_resolvable() -> None:
    """``__all__`` 里每个名字都必须真实存在，防止手写清单漂移。"""
    assert challenge.__all__, "__all__ 不能为空"
    missing = [name for name in challenge.__all__ if not hasattr(challenge, name)]
    assert missing == []


def test_all_entries_are_public() -> None:
    """``__all__`` 不应包含下划线开头的内部名字。"""
    assert [name for name in challenge.__all__ if name.startswith("_")] == []


def test_all_has_no_duplicates() -> None:
    assert len(challenge.__all__) == len(set(challenge.__all__))


def test_turnstile_widget_waiter_is_exported_by_waiters() -> None:
    """独立 widget 等待器既在子包里，也从包根导出。"""
    from src.services.challenge import waiters

    assert callable(waiters.wait_turnstile_widget)
    assert "wait_turnstile_widget" in waiters.__all__


def test_import_does_not_pull_playwright_or_start_processes() -> None:
    """挑战层是纯逻辑：导入它不能把 playwright 带进进程，也不能起子进程。

    ``pow`` 的 multiprocessing/forkserver 只在 ``run_pow``/``prewarm`` 被**调用**
    时才工作；import 阶段只登记 forkserver 的 preload 名单。
    """
    root = Path(__file__).resolve().parents[2]
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import multiprocessing, sys\n"
            "import src.services.challenge\n"
            "print('playwright' in sys.modules)\n"
            "print(len(multiprocessing.active_children()))",
        ],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.split() == ["False", "0"]
