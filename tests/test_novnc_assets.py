"""Guard the vendored noVNC tree against silently missing modules.

`.gitignore` ignores every `lib/` directory (a Python packaging rule), and noVNC
ships its pako dependency under `vendor/pako/lib/`. The files were therefore
never committed, while `core/inflator.js` imports them statically: the module
graph failed, `app/ui.js` never started, and the browser stayed on the default
"Connecting" status without ever opening the WebSocket.

Walking the import graph keeps that class of bug from coming back, whatever the
cause: a lost copy, a new ignore rule, or an incomplete upgrade of the tree.
"""

from __future__ import annotations

import re
from pathlib import Path

NOVNC_DIR = Path(__file__).resolve().parents[1] / "src" / "web" / "vendor" / "novnc"

# `import x from "../a.js"`, `export ... from './b.js'`, `import("../c.js")`
IMPORT_RE = re.compile(r"""(?:from|import\s*\()\s*["'](\.{1,2}/[^"']+)["']""")

REQUIRED_FILES = (
    "vnc.html",
    "app/ui.js",
    "core/rfb.js",
    "vendor/pako/lib/zlib/inflate.js",
    "vendor/pako/lib/zlib/deflate.js",
    "vendor/pako/lib/zlib/zstream.js",
)


def _js_files() -> list[Path]:
    return sorted(NOVNC_DIR.rglob("*.js"))


def test_required_files_exist() -> None:
    missing = [name for name in REQUIRED_FILES if not (NOVNC_DIR / name).is_file()]
    assert missing == []


def test_relative_imports_resolve_to_existing_files() -> None:
    broken: list[str] = []
    for source in _js_files():
        for spec in IMPORT_RE.findall(source.read_text(encoding="utf-8", errors="replace")):
            target = (source.parent / spec).resolve()
            if not target.is_file():
                broken.append(f"{source.relative_to(NOVNC_DIR)} -> {spec}")
    assert broken == []


def test_pako_library_is_not_ignored_by_git() -> None:
    """The pako payload must be tracked, not merely present on disk."""
    import subprocess

    result = subprocess.run(
        [
            "git",
            "ls-files",
            "--error-unmatch",
            "src/web/vendor/novnc/vendor/pako/lib/zlib/inflate.js",
        ],
        cwd=NOVNC_DIR.parents[3],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"pako files are not tracked by git: {result.stderr.strip()}"
