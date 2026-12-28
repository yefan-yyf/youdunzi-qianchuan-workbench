"""Locate a Node.js runtime and run the two offline engine CLIs.

Only Node built-ins and files vendored next to this package are used; nothing
in this module touches the network, the clock or the filesystem at import time.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .errors import DivinationKitError

ENGINES_DIR = Path(__file__).resolve().parent / "engines"

# First the explicit override, then the Node bundled with the current harness
# (the desktop app ships a usable CLI there), then common system locations.
_BUNDLED_NODE_CANDIDATES = (
    Path("/Applications/DeepSeek Harness.app/Contents/Resources/runtime/"
         "primary-runtime/dependencies/node/bin/node"),
    Path.home() / ".dsh/dsh-runtimes/dsh-primary-runtime/dependencies/node/bin/node",
)
_PATH_NODE_CANDIDATES = (
    "/opt/homebrew/bin/node",
    "/usr/local/bin/node",
    "/usr/bin/node",
)


def _candidate_ok(path: str | os.PathLike | None) -> bool:
    if not path:
        return False
    p = Path(path).expanduser()
    return p.is_file() and os.access(p, os.X_OK)


def locate_node() -> str:
    """Return an executable Node path or raise ``DivinationKitError``."""
    override = os.environ.get("DIVINATION_KIT_NODE")
    if override:
        if _candidate_ok(override):
            return str(Path(override).expanduser())
        raise DivinationKitError(
            "DIVINATION_KIT_NODE 指向的 Node 不可执行。",
            code="engine_unavailable",
            status=503,
        )
    for path in _BUNDLED_NODE_CANDIDATES:
        if _candidate_ok(path):
            return str(path)
    found = shutil.which("node")
    if found:
        return found
    for path in _PATH_NODE_CANDIDATES:
        if _candidate_ok(path):
            return path
    raise DivinationKitError(
        "未找到可用的 Node.js（需 Node 18+）。请安装 Node 或设置 "
        "DIVINATION_KIT_NODE 指向 node 可执行文件。",
        code="engine_unavailable",
        status=503,
    )


def _child_env() -> dict:
    env = dict(os.environ)
    env["PATH"] = "/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
    env["LC_ALL"] = "C.UTF-8"
    env["LANG"] = "C.UTF-8"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def run_engine(module: str, payload: dict, *, timeout: float = 20.0) -> dict:
    """Run ``oracle_<module>.js <module>`` with JSON on stdin.

    Returns the decoded protocol object on exit code 0. Raises
    ``DivinationKitError`` when Node is missing, the process fails/times out,
    or stdout is not a JSON object. Business rejection (``ok: false``) is
    returned to the caller and mapped to an exception in ``engines.py``.
    """
    if module not in ("liuyao", "qimen"):
        raise ValueError("module must be 'liuyao' or 'qimen'")
    script = ENGINES_DIR / f"oracle_{module}.js"
    if not script.is_file():
        raise DivinationKitError(
            "引擎文件缺失，请重新安装完整包。",
            code="engine_unavailable",
            status=503,
        )
    node = locate_node()
    try:
        proc = subprocess.run(
            [node, str(script), module],
            input=json.dumps(payload, ensure_ascii=False),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=str(ENGINES_DIR),
            env=_child_env(),
            timeout=float(timeout),
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise DivinationKitError(
            "本地排盘引擎响应超时，请稍后重试。",
            code="engine_timeout",
            status=503,
        ) from exc
    except OSError as exc:
        raise DivinationKitError(
            "无法启动本地排盘引擎。",
            code="engine_unavailable",
            status=503,
        ) from exc
    stdout = (proc.stdout or "").strip()
    if proc.returncode != 0 or not stdout:
        raise DivinationKitError(
            "本地排盘引擎运行失败，请稍后重试。",
            code="engine_failed",
            status=503,
            detail=f"exit={proc.returncode}",
        )
    # Protocol contract: stdout is exactly one JSON line; tolerate a trailing
    # newline but do not mine stderr or mixed logs for a JSON fragment.
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise DivinationKitError(
            "本地排盘引擎返回了无法解析的结果。",
            code="engine_bad_json",
            status=503,
        ) from exc
    if not isinstance(data, dict):
        raise DivinationKitError(
            "本地排盘引擎返回了无法解析的结果。",
            code="engine_bad_json",
            status=503,
        )
    return data
