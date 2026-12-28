# -*- coding: utf-8 -*-
"""AI 核心模块：设置/凭据、记录存储、用量与调用防护。

只依赖 Python 标准库。安全约定：
  · API Key 只存 ``settings.json``（0600），永不回显、不写日志、不进入异常文案；
    ``public_settings`` 只暴露 ``has_key``。
  · 出站地址严格校验：公网仅 HTTPS；本机/内网需显式 allow_local；禁代理、禁重定向；
    DNS 解析后检查 IP，拒绝元数据/链路本地/组播等地址；响应体/总耗时都有上限。
  · 错误只使用固定安全中文文案，绝不透传上游响应体、请求头或 Key。
  · 跨 uid 隔离：``history/<uid>/`` 与 ``settings.identities[uid]``；更新/删除校验归属。
  · 状态目录 0700、文件 0600、原子写；损坏时 fail-closed。

对外主要接口（供 ai_http.py / board.py 调用）::

    public_settings(uid) / save_settings(uid, body)
    test_connection(uid) -> dict
    resolve_credentials(uid, conf) -> dict
    module_enabled(uid, module) / notice_acknowledged(uid)
    check_quota(uid, source_uid=None, module=None) -> QuotaResult
    record_usage(uid, source_uid=None, module=None, *, source=None, status="ok", usage=None, ...)
    usage_summary(uid) / usage_ledger_for_primary(conf=None, limit=100, date=None)
    call_model(config, messages, max_tokens=None, timeout=None) -> dict
    invoke_model(uid, source_uid, module, config, messages, max_tokens=None, timeout=None) -> dict

    new_record(uid, kind, artifact, subject=None) -> record
    get_record(uid, id) -> record | None
    list_records(uid, kind=None) -> [summary]
    delete_records(uid, ids) -> {"ok": True, "deleted": n}
    update_ai(uid, id, ai_patch) -> record
    public_record(record) -> record (无 uid / ai.raw_text)
    delete_identity_state(uid) -> {"ok": True}
    share_children(conf) -> [{"uid","name","allow_primary_ai"}]
    save_shared_policy(uid, body) / get_shared_policy()

所有可预期失败抛 ``AIError(code, message)``，HTTP 层按 ``err.code`` 映射状态码；
错误对象可带 ``attempted`` / ``usage`` / ``latency_ms`` 属性（仅出站尝试后的失败
``attempted`` 为 True，预检失败为 False，供用量记录判断）。
"""
from __future__ import print_function

import datetime
import http.client
import ipaddress
import json
import logging
import os
import re
import secrets
import shutil
import socket
import ssl
import stat
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

__all__ = [
    "AIError", "NOTICE_VERSION", "MODULES", "RECORD_KINDS", "SETTINGS_SCHEMA",
    "TEST_LIMIT_PER_HOUR", "TEST_LIMIT_PER_DAY",
    "public_settings", "save_settings", "test_connection", "resolve_credentials",
    "module_enabled", "notice_acknowledged", "check_quota", "record_usage",
    "usage_summary", "usage_ledger_for_primary", "call_model", "invoke_model",
    "new_record", "get_record", "list_records", "delete_records", "update_ai",
    "public_record", "delete_identity_state", "share_children",
    "get_shared_policy", "save_shared_policy",
    "get_state_dir", "reset_test_rate_limit", "estimate_tokens",
]

_LOGGER = logging.getLogger("qc_board.ai_core")

# --------------------------------------------------------------------------- #
# 常量
# --------------------------------------------------------------------------- #
NOTICE_VERSION = "ai_notice_v1"
SETTINGS_SCHEMA = "qc.ai.settings/1"

MODULES = ("plan", "account", "liuyao", "qimen")
RECORD_KINDS = ("plan", "account", "liuyao", "qimen")
# local_fallback 仅保留用于读取/兼容历史记录；R16 起生产路径不再写入该状态，
# 任何对外序列化入口都会把它归一为 failed（narrative=None）。
AI_STATUSES = ("off", "ok", "rejected", "failed", "local_fallback")
LEGACY_LOCAL_SOURCES = ("local_fallback", "local_template")
LEGACY_LOCAL_STATUSES = ("local_fallback",)
LEGACY_LOCAL_MESSAGE = "本次未生成解读，请重试或重新起盘。"
_AUTH_MODES = ("bearer", "none")

DEFAULT_TIMEOUT_SEC = 30
# R16：择时解读要按 24 个时辰初筛后交给模型，单次可能超过 60s；超时上限提到 120s
# （仍受设置校验约束，_run_ai 只对本次请求副本取 max(已保存超时, 120)，不回写设置）。
MIN_TIMEOUT_SEC, MAX_TIMEOUT_SEC = 5, 120
DEFAULT_MAX_OUTPUT_TOKENS = 2048
# R16：上游实测接受 12288/16384；输出预算上限提到 16384（默认仍 2048，下限 1600）。
MIN_OUTPUT_TOKENS, MAX_OUTPUT_TOKENS = 1600, 16384
# 自有 Key 不设每日调用次数 / token 硬限额；以下默认值与上下限仅保留用于
# 设置字段兼容（public_settings 仍返回、save_settings 仍校验），不再阻断 own 调用。
DEFAULT_DAILY_CALL_LIMIT = 20
MIN_DAILY_CALLS, MAX_DAILY_CALLS = 1, 50
DEFAULT_DAILY_TOKEN_LIMIT = 60000
MIN_DAILY_TOKENS, MAX_DAILY_TOKENS = 1000, 200000

DEFAULT_SHARED_POOL = {"daily_calls": 100, "daily_tokens": 200000}
DEFAULT_SHARED_PER_SUB = {"daily_calls": 10, "daily_tokens": 20000}
MIN_SHARED_CALLS, MAX_SHARED_CALLS = 0, 500
MIN_SHARED_TOKENS, MAX_SHARED_TOKENS = 0, 2000000

MAX_STATE_FILE_BYTES = 4 * 1024 * 1024      # settings / 单个记录文件读取上限
MAX_RECORD_BYTES = 1024 * 1024              # 单条记录（artifact 等）上限
MAX_SUBJECT_BYTES = 8 * 1024
MAX_PROMPT_CHARS = 60000
MAX_OUTPUT_TEXT_CHARS = 12000
MAX_RESPONSE_BYTES = 256 * 1024
RESPONSE_CHUNK = 8192
MAX_MESSAGES = 24
MAX_KEY_CHARS = 500
MAX_MODEL_CHARS = 120
MAX_BASE_URL_CHARS = 300
MAX_STORED_TEST_MESSAGE = 200
READ_TIMEOUT_GRACE = 0.5
DNS_TIMEOUT_SEC = 3.0

TEST_LIMIT_PER_HOUR = 5
TEST_LIMIT_PER_DAY = 20
_TEST_HOUR_SEC = 3600
_TEST_DAY_SEC = 86400
MAX_TEST_MESSAGES = 8

_OUTBOUND_CONCURRENCY = 4
_OUTBOUND_SEM = threading.BoundedSemaphore(_OUTBOUND_CONCURRENCY)

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_DIR = os.path.dirname(_THIS_DIR)


def _compute_default_state_dir():
    conf = os.environ.get("QC_BOARD_CONF")
    if conf:
        base = conf if os.path.isdir(conf) else os.path.dirname(os.path.abspath(conf))
        return os.path.join(base, "ai_state")
    return os.path.join(_REPO_DIR, "ai_state")


#: 默认状态目录。内部通过 get_state_dir() 读取，支持 monkeypatch 本变量或
#: 设置环境变量 QC_AI_STATE_DIR（测试用临时目录走这里）。
STATE_DIR = _compute_default_state_dir()

_TZ8 = datetime.timezone(datetime.timedelta(hours=8))
_UID_RE = re.compile(r"^[a-z0-9_]{1,40}$")
_RECORD_ID_RE = re.compile(r"^[0-9a-f]{24}$")
_HOST_RE = re.compile(
    r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)"
    r"(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*$"
)
_KEY_RE = re.compile(r"^[\x21-\x7e]{1,%d}$" % MAX_KEY_CHARS)
_MODEL_RE = re.compile(r"^[A-Za-z0-9._:/@+\-]{1,%d}$" % MAX_MODEL_CHARS)
_USAGE_UID_RE = re.compile(r"^[a-z0-9_]{1,40}$")
_ERROR_CODE_RE = re.compile(r"^[a-z0-9_]{1,40}$")
_STATUS_RE = re.compile(r"^[a-z_]{1,24}$")

#: 永远拒绝访问的地址（云元数据等），优先级高于 allow_local。
_BLOCKED_IPS = frozenset({
    "169.254.169.254",
    "100.100.100.200",
    "fd00:ec2::254",
    "255.255.255.255",
})
_BLOCKED_HOSTNAMES = frozenset({
    "metadata.google.internal",
    "metadata",
    "instance-data",
})

_SAFE_MESSAGES = {
    "bad_request": "请求参数不正确",
    "bad_uid": "身份标识不合法",
    "bad_id": "记录编号不合法",
    "bad_state": "AI 状态目录异常",
    "not_found": "记录不存在或已被删除",
    "forbidden": "没有权限执行该操作",
    "state_corrupt": "AI 配置状态损坏，已停止读取，请联系管理员修复",
    "state_unavailable": "AI 状态目录不可用",
    "save_failed": "保存 AI 状态失败，请稍后重试",
    "delete_failed": "删除失败，请稍后重试",
    "notice_required": "开启 AI 解读前，请先确认数据发送与费用告知",
    "key_required": "当前认证方式需要填写 API Key",
    "not_configured": "尚未配置完整的 AI 服务",
    "url_not_allowed": "模型地址不符合安全要求（公网仅允许 HTTPS，本机/内网需显式允许）",
    "timeout": "请求模型服务超时，请稍后重试",
    "network": "无法连接模型服务，请检查地址与网络",
    "tls": "模型服务 TLS 证书校验失败",
    "busy": "AI 服务当前繁忙，请稍后再试",
    "rate_limited": "请求过于频繁，请稍后再试",
    "quota_exceeded": "已达到今日 AI 调用次数上限",
    "token_limit_exceeded": "已达到今日 token 上限",
    "redirect_blocked": "模型服务返回重定向，已拒绝跟随",
    "response_too_large": "模型服务响应过大，已中止",
    "invalid_json": "模型服务返回的不是有效 JSON",
    "bad_response": "模型服务返回格式异常",
    "truncated": "模型输出仍被截断（已自动重试一次），本次仍未生成完整解读，请稍后重试",
    "http_400": "模型服务拒绝了请求（400），请检查模型名与参数",
    "http_401": "模型服务鉴权失败（401），请检查 API Key 或权限",
    "http_403": "模型服务拒绝访问（403），请检查权限",
    "http_404": "模型服务地址或模型不存在（404），请检查 Base URL 与模型名",
    "http_429": "模型服务限流或额度不足（429），请稍后再试",
    "http_4xx": "模型服务拒绝了请求，请检查配置",
    "http_5xx": "模型服务暂时不可用，请稍后再试",
    "config_changed": "配置已修改，请重新测试连接",
}


class AIError(Exception):
    """可预期的 AI 业务错误；``str(err)`` 永远是固定安全文案。"""

    def __init__(self, code, message=None):
        self.code = str(code or "error")
        if isinstance(message, str) and message:
            self.message = message
        else:
            self.message = _SAFE_MESSAGES.get(self.code, "AI 服务暂时不可用")
        self.attempted = False
        self.usage = None
        self.latency_ms = None
        super(AIError, self).__init__(self.message)

    def to_dict(self):
        return {"code": self.code, "message": self.message}

    def __repr__(self):
        return "AIError(%r, %r)" % (self.code, self.message)


# --------------------------------------------------------------------------- #
# 基础工具：时间 / uid / 锁 / 路径 / 原子写
# --------------------------------------------------------------------------- #
def _now_iso():
    return datetime.datetime.now(_TZ8).isoformat(timespec="milliseconds")


def _today_str():
    return datetime.datetime.now(_TZ8).strftime("%Y-%m-%d")


def _elapsed_ms(started):
    return int(round((time.monotonic() - started) * 1000))


def _check_uid(uid):
    if not isinstance(uid, str) or not _UID_RE.match(uid):
        raise AIError("bad_uid")
    return uid


_LOCK_GUARD = threading.Lock()
_LOCKS = {}


def _lock(name):
    with _LOCK_GUARD:
        lk = _LOCKS.get(name)
        if lk is None:
            lk = threading.RLock()
            _LOCKS[name] = lk
        return lk


def _uid_lock(uid):
    return _lock(("history", uid))


def _record_lock(uid, rid):
    return _lock(("record", uid, rid))


def _settings_lock():
    return _lock("settings")


def _usage_lock():
    return _lock("usage")


def _rate_lock():
    return _lock("test_rate")


def get_state_dir():
    env = os.environ.get("QC_AI_STATE_DIR")
    if env and env.strip():
        return os.path.abspath(os.path.expanduser(env.strip()))
    return os.path.abspath(STATE_DIR)


def _settings_path():
    return os.path.join(get_state_dir(), "settings.json")


def _usage_path():
    return os.path.join(get_state_dir(), "usage.jsonl")


def _history_root():
    return os.path.join(get_state_dir(), "history")


def _ensure_dir(path, mode=0o700):
    """建目录并收紧到 0700；拒绝非常规目录。"""
    try:
        if os.path.lexists(path) and os.path.islink(path):
            raise AIError("bad_state")
        os.makedirs(path, mode=mode, exist_ok=True)
        st = os.stat(path)
        if not stat.S_ISDIR(st.st_mode):
            raise AIError("bad_state")
        if stat.S_IMODE(st.st_mode) & 0o077:
            os.chmod(path, mode)
    except AIError:
        raise
    except OSError:
        raise AIError("state_unavailable")


def _path_inside(child, parent):
    try:
        rp = os.path.realpath(parent)
        rc = os.path.realpath(child)
    except OSError:
        return False
    return rc == rp or rc.startswith(rp + os.sep)


def _uid_history_dir(uid, create=False):
    """返回某 uid 的 history 目录；create=False 时不存在返回 None。"""
    root = _history_root()
    d = os.path.join(root, uid)
    if create:
        _ensure_dir(get_state_dir())
        _ensure_dir(root)
        _ensure_dir(d)
    else:
        try:
            st = os.lstat(d)
        except (FileNotFoundError, NotADirectoryError):
            return None
        except OSError:
            return None
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            return None
        if stat.S_IMODE(st.st_mode) & 0o077:
            try:
                os.chmod(d, 0o700)
            except OSError:
                return None
    if not _path_inside(d, root) or not _path_inside(d, get_state_dir()):
        raise AIError("bad_state")
    return d


def _reject_constant(value):
    raise ValueError("invalid constant")


def _fsync_dir(d):
    try:
        fd = os.open(d, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _atomic_write_text(path, text, mode=0o600):
    """同目录临时文件 + fsync + os.replace；失败保留旧文件并抛 save_failed。"""
    d = os.path.dirname(path) or "."
    try:
        _ensure_dir(d)
    except AIError:
        raise
    tmp = None
    fd = None
    try:
        fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=d)
        try:
            os.fchmod(fd, mode)
        except OSError:
            pass
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            fd = None
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
        tmp = None
        _fsync_dir(d)
    except AIError:
        raise
    except OSError:
        raise AIError("save_failed")
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _atomic_write_json(path, obj, mode=0o600, max_bytes=None):
    try:
        text = json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False)
    except (TypeError, ValueError):
        raise AIError("bad_request")
    if max_bytes is not None and len(text.encode("utf-8")) > max_bytes:
        raise AIError("bad_request")
    _atomic_write_text(path, text, mode=mode)


def _read_json_file(path, max_bytes=MAX_STATE_FILE_BYTES):
    """安全读取 JSON 状态文件，返回 (data, status)；status: ok/missing/corrupt/bad/..."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None, "missing"
    except OSError:
        return None, "error"
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return None, "bad"
    if stat.S_IMODE(st.st_mode) & 0o077:
        try:
            os.chmod(path, 0o600)
        except OSError:
            return None, "perm"
        _LOGGER.warning("ai_core: tightened permissions on %s", os.path.basename(path))
    try:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags)
    except FileNotFoundError:
        return None, "missing"
    except OSError:
        return None, "error"
    try:
        with os.fdopen(fd, "r", encoding="utf-8") as f:
            txt = f.read(max_bytes + 1)
    except (OSError, UnicodeDecodeError):
        return None, "corrupt"
    if len(txt) > max_bytes:
        return None, "too_large"
    try:
        data = json.loads(txt, parse_constant=_reject_constant)
    except (ValueError, TypeError):
        return None, "corrupt"
    return data, "ok"


# --------------------------------------------------------------------------- #
# 设置 / 身份
# --------------------------------------------------------------------------- #
def _default_modules():
    return {m: {"enabled": False, "auto": False} for m in MODULES}


def _default_identity():
    return {
        "provider": "custom",
        "base_url": "",
        "model": "",
        "api_key": "",
        "auth_mode": "bearer",
        "allow_local": False,
        "timeout_sec": DEFAULT_TIMEOUT_SEC,
        "max_output_tokens": DEFAULT_MAX_OUTPUT_TOKENS,
        "daily_call_limit": DEFAULT_DAILY_CALL_LIMIT,
        "daily_token_limit": DEFAULT_DAILY_TOKEN_LIMIT,
        "config_rev": 0,
        "test": None,
        "modules": _default_modules(),
        "notice_ack_version": None,
    }


def _merge_identity(rec):
    """把存储的身份（可能缺字段/类型异常）合并到默认值；保留 api_key 仅供内部使用。"""
    d = _default_identity()
    if not isinstance(rec, dict):
        return d
    for k in ("provider", "base_url", "model"):
        v = rec.get(k)
        if isinstance(v, str) and len(v) <= 1000:
            d[k] = v
    v = rec.get("api_key")
    if isinstance(v, str) and len(v) <= 1000:
        d["api_key"] = v
    if rec.get("auth_mode") in _AUTH_MODES:
        d["auth_mode"] = rec["auth_mode"]
    if isinstance(rec.get("allow_local"), bool):
        d["allow_local"] = rec["allow_local"]
    for k, lo, hi in (
        ("timeout_sec", MIN_TIMEOUT_SEC, MAX_TIMEOUT_SEC),
        ("daily_call_limit", MIN_DAILY_CALLS, MAX_DAILY_CALLS),
        ("daily_token_limit", MIN_DAILY_TOKENS, MAX_DAILY_TOKENS),
    ):
        v = rec.get(k)
        if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi:
            d[k] = v
    # 输出预算历史迁移：旧版本允许 100–800（生产保存过 500）。读取时落在新范围
    # 1600–16384 内的值才采用；低于 MIN 或越界的历史值归一为默认 2048，
    # 不保留旧低值继续发给模型，也不动其他设置与 API Key。
    v = rec.get("max_output_tokens")
    if isinstance(v, int) and not isinstance(v, bool) and MIN_OUTPUT_TOKENS <= v <= MAX_OUTPUT_TOKENS:
        d["max_output_tokens"] = v
    v = rec.get("config_rev")
    if isinstance(v, int) and not isinstance(v, bool) and v >= 0:
        d["config_rev"] = v
    v = rec.get("notice_ack_version")
    if isinstance(v, str) and len(v) <= 64:
        d["notice_ack_version"] = v
    mods = rec.get("modules")
    if isinstance(mods, dict):
        for m in MODULES:
            e = mods.get(m)
            if isinstance(e, dict):
                enabled = e.get("enabled") is True
                auto = e.get("auto") is True
                if not enabled:
                    auto = False
                d["modules"][m] = {"enabled": enabled, "auto": auto}
    if isinstance(rec.get("test"), dict):
        d["test"] = dict(rec["test"])
    return d


def _config_complete(cfg):
    """结构完整性：地址/模型非空，bearer 需有 key；URL 安全策略在调用时另行校验。"""
    if not isinstance(cfg, dict):
        return False
    base = cfg.get("base_url")
    model = cfg.get("model")
    if not isinstance(base, str) or not base.strip():
        return False
    if not isinstance(model, str) or not model.strip():
        return False
    auth = cfg.get("auth_mode") or "bearer"
    if auth == "none":
        return True
    if auth != "bearer":
        return False
    key = cfg.get("api_key")
    return isinstance(key, str) and bool(key)


def _has_own_connection(cfg):
    """是否填过任意自有连接字段。

    仅保存过模块开关/限额（连接字段全空）不算「有自己的配置」，否则子账号在
    共享模式下第一次保存模块开关就会把自己锁成 own_config_incomplete，共享失效。
    一旦 base_url / model / api_key 任一非空，就按 own 处理（不完整也不回退）。
    """
    if not isinstance(cfg, dict):
        return False
    for k in ("base_url", "model", "api_key"):
        v = cfg.get(k)
        if isinstance(v, str) and v.strip():
            return True
    return False


def _identity_config(merged):
    return {
        "provider": merged.get("provider", "custom"),
        "base_url": merged["base_url"].strip(),
        "model": merged["model"].strip(),
        "api_key": merged.get("api_key", ""),
        "auth_mode": merged["auth_mode"],
        "allow_local": bool(merged["allow_local"]),
        "timeout_sec": merged["timeout_sec"],
        "max_output_tokens": merged["max_output_tokens"],
        "config_rev": merged["config_rev"],
    }


def _safe_str(v, limit=200):
    if not isinstance(v, str):
        return ""
    out = []
    for ch in v:
        o = ord(ch)
        if o < 32 or o == 127:
            out.append(" ")
        else:
            out.append(ch)
        if len(out) >= limit:
            break
    return "".join(out)


def _public_test(merged):
    rev = merged["config_rev"]
    t = merged.get("test")
    base = {
        "rev": rev,
        "ok": False,
        "valid": False,
        "status": "untested",
        "at": None,
        "latency_ms": None,
        "error_code": None,
        "message": "尚未测试连接",
    }
    if not isinstance(t, dict) or not t:
        return base
    at = t.get("at") if isinstance(t.get("at"), str) else None
    if t.get("rev") != rev:
        base.update({
            "status": "stale",
            "at": at,
            "message": "配置已修改，请重新测试连接",
        })
        return base
    ok = t.get("ok") is True
    latency = t.get("latency_ms")
    if not isinstance(latency, int) or isinstance(latency, bool) or latency < 0:
        latency = None
    error_code = t.get("error_code")
    if not isinstance(error_code, str) or not _ERROR_CODE_RE.match(error_code):
        error_code = None
    msg = _safe_str(t.get("message"), 200) or ("连接成功" if ok else "连接失败")
    base.update({
        "ok": ok,
        "valid": ok,
        "status": "passed" if ok else "failed",
        "at": at,
        "latency_ms": latency,
        "error_code": error_code,
        "message": msg,
    })
    return base


def _load_settings():
    """返回 (doc, corrupt)。读失败/结构异常一律 corrupt=True（fail-closed）。"""
    empty = {"schema": SETTINGS_SCHEMA, "identities": {}}
    data, status = _read_json_file(_settings_path())
    if status == "missing":
        return empty, False
    if status != "ok" or not isinstance(data, dict):
        return empty, True
    ids = data.get("identities", {})
    if not isinstance(ids, dict):
        return empty, True
    data["identities"] = ids
    sp = data.get("shared_policy")
    if sp is not None and not isinstance(sp, dict):
        data.pop("shared_policy", None)
    return data, False


def _shared_policy(doc):
    """规范化共享池策略。"""
    pool = dict(DEFAULT_SHARED_POOL)
    per_sub = {}
    raw = doc.get("shared_policy") if isinstance(doc, dict) else None
    if isinstance(raw, dict):
        p = raw.get("pool")
        if isinstance(p, dict):
            for k, lo, hi in (
                ("daily_calls", MIN_SHARED_CALLS, MAX_SHARED_CALLS),
                ("daily_tokens", MIN_SHARED_TOKENS, MAX_SHARED_TOKENS),
            ):
                v = p.get(k)
                if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi:
                    pool[k] = v
        ps = raw.get("per_sub")
        if isinstance(ps, dict):
            for uid, lim in ps.items():
                if not isinstance(uid, str) or not _UID_RE.match(uid) or uid == "primary":
                    continue
                if not isinstance(lim, dict):
                    continue
                item = dict(DEFAULT_SHARED_PER_SUB)
                for k, lo, hi in (
                    ("daily_calls", MIN_SHARED_CALLS, 100),
                    ("daily_tokens", MIN_SHARED_TOKENS, 500000),
                ):
                    v = lim.get(k)
                    if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi:
                        item[k] = v
                per_sub[uid] = item
    return {"pool": pool, "per_sub": per_sub}


def _usage_for(entries, uid, source, today):
    calls = 0
    tokens = 0
    for e in entries:
        if e.get("date") != today:
            continue
        if e.get("kind", "interpret") == "test":
            continue
        if e.get("uid") != uid or e.get("source") != source:
            continue
        calls += 1
        t = e.get("total_tokens")
        if isinstance(t, int) and not isinstance(t, bool) and t > 0:
            tokens += t
    return calls, tokens


def usage_summary(uid):
    """某 uid 今日 own 用量 + 共享用量；不包含任何提示词/响应/Key。

    自有 Key（own）不设每日调用次数 / token 硬限额：``unlimited`` 恒为 True，
    ``limits`` / ``remaining_calls`` / ``remaining_tokens`` 为 None；用量照常记录。
    """
    uid = _check_uid(uid)
    today = _today_str()
    entries = _read_usage_entries()
    doc, corrupt = _load_settings()
    calls, tokens = _usage_for(entries, uid, "own", today)
    shared_calls, shared_tokens = _usage_for(entries, uid, "shared", today)
    out = {
        "date": today,
        "calls": calls,
        "tokens": tokens,
        "prompt_tokens": _sum_tokens(entries, uid, "own", today, "prompt_tokens"),
        "completion_tokens": _sum_tokens(entries, uid, "own", today, "completion_tokens"),
        "unlimited": True,
        "limits": None,
        "remaining_calls": None,
        "remaining_tokens": None,
        "shared": {"calls": shared_calls, "tokens": shared_tokens},
        "total_calls": calls + shared_calls,
        "total_tokens": tokens + shared_tokens,
    }
    if corrupt:
        out["state_error"] = "state_corrupt"
    return out


def _sum_tokens(entries, uid, source, today, field):
    total = 0
    for e in entries:
        if e.get("date") != today or e.get("kind", "interpret") == "test":
            continue
        if e.get("uid") != uid or e.get("source") != source:
            continue
        v = e.get(field)
        if isinstance(v, int) and not isinstance(v, bool) and v > 0:
            total += v
    return total


def public_settings(uid, conf=None):
    """给前端的设置/状态视图；绝不含 api_key、掩码或任何派生凭据。

    ``conf`` 可选：传入 board 配置时额外给出 ``source``（own/shared/none，
    由 resolve_credentials 计算）与 ``allow_primary_ai``，供前端展示子账号
    当前凭据来源；不传则只返回自身配置视图。
    """
    uid = _check_uid(uid)
    with _settings_lock():
        doc, corrupt = _load_settings()
        has_entry = uid in doc["identities"]
        rec = doc["identities"].get(uid)
        merged = _merge_identity(rec if isinstance(rec, dict) else None)
        configured = (not corrupt) and _config_complete(merged)
        out = {
            "provider": merged["provider"],
            "base_url": merged["base_url"],
            "model": merged["model"],
            "has_key": bool(merged["api_key"]),
            "auth_mode": merged["auth_mode"],
            "allow_local": bool(merged["allow_local"]),
            "timeout_sec": merged["timeout_sec"],
            "max_output_tokens": merged["max_output_tokens"],
            "daily_call_limit": merged["daily_call_limit"],
            "daily_token_limit": merged["daily_token_limit"],
            "config_rev": merged["config_rev"],
            "test": _public_test(merged),
            "modules": {m: dict(merged["modules"][m]) for m in MODULES},
            "notice_ack_version": merged["notice_ack_version"],
            "notice_version": NOTICE_VERSION,
            "configured": configured,
            "has_config": bool(has_entry),
        }
        if corrupt:
            out["state_error"] = "state_corrupt"
    out["usage"] = usage_summary(uid)
    if conf is not None:
        try:
            rc = resolve_credentials(uid, conf)
            out["source"] = rc.get("source", "none")
        except AIError:
            out["source"] = "none"
        allow = False
        if isinstance(conf, dict):
            for u in conf.get("users") or []:
                if isinstance(u, dict) and u.get("uid") == uid:
                    allow = u.get("allow_primary_ai") is True
                    break
        out["allow_primary_ai"] = allow
    return out


def _parse_int_field(body, name, lo, hi):
    v = body.get(name)
    if isinstance(v, bool):
        raise AIError("bad_request")
    if isinstance(v, int):
        n = v
    elif isinstance(v, float):
        if not v.is_integer():
            raise AIError("bad_request")
        n = int(v)
    elif isinstance(v, str) and re.match(r"^\d{1,12}$", v.strip()):
        n = int(v.strip())
    else:
        raise AIError("bad_request")
    if n < lo or n > hi:
        raise AIError("bad_request")
    return n


def _parse_key(raw):
    if not isinstance(raw, str):
        raise AIError("bad_request")
    k = raw.strip()
    if not k:
        return ""
    if not _KEY_RE.match(k):
        raise AIError("bad_request", "API Key 含有不支持的字符或长度超出限制")
    return k


def _parse_model(raw):
    if not isinstance(raw, str):
        raise AIError("bad_request")
    m = raw.strip()
    if not m:
        return ""
    if not _MODEL_RE.match(m):
        raise AIError("bad_request", "模型名称含有不支持的字符或过长")
    return m


def _parse_provider(raw):
    if not isinstance(raw, str):
        raise AIError("bad_request")
    p = raw.strip()
    if len(p) > 40 or any(ord(c) < 32 or ord(c) == 127 for c in p):
        raise AIError("bad_request")
    return p or "custom"


def save_settings(uid, body):
    """保存 AI 设置并返回 public_settings(uid)。

    · api_key 空串/缺省 = 保留旧 key；clear_key=true 清空；两者同时非空报 bad_request。
    · 连接字段（base_url/model/api_key/auth_mode/allow_local）变化 → config_rev+1，旧测试失效。
    · 任一模块 enabled false→true 时必须带当前 notice_ack_version，否则 notice_required。
    · 允许保存"不完整/未测试"配置；未测试/失败/过期不会被当作合格配置。
    """
    uid = _check_uid(uid)
    if not isinstance(body, dict):
        raise AIError("bad_request")

    with _settings_lock():
        doc, corrupt = _load_settings()
        if corrupt:
            raise AIError("state_corrupt")
        ids = doc["identities"]
        rec = ids.get(uid)
        old = _merge_identity(rec if isinstance(rec, dict) else None)
        # 保留记录的原始 key 仅用于比较（old['api_key'] 已含）
        new = _merge_identity(rec if isinstance(rec, dict) else None)
        old_modules = {m: dict(old["modules"][m]) for m in MODULES}

        # ---- 连接字段 ----
        if "provider" in body:
            new["provider"] = _parse_provider(body["provider"])
        if "auth_mode" in body:
            if body["auth_mode"] not in _AUTH_MODES:
                raise AIError("bad_request")
            new["auth_mode"] = body["auth_mode"]
        if "allow_local" in body:
            if not isinstance(body["allow_local"], bool):
                raise AIError("bad_request")
            new["allow_local"] = body["allow_local"]
        if "model" in body:
            new["model"] = _parse_model(body["model"])

        clear_key = body.get("clear_key", False)
        if not isinstance(clear_key, bool):
            raise AIError("bad_request")
        submitted_key = None
        if "api_key" in body and body["api_key"] is not None:
            submitted_key = _parse_key(body["api_key"])
        if clear_key:
            if submitted_key:
                raise AIError("bad_request", "清除与设置 API Key 不能同时提交")
            new["api_key"] = ""
        elif submitted_key:
            new["api_key"] = submitted_key
        else:
            new["api_key"] = old["api_key"]

        if "base_url" in body:
            raw_url = body["base_url"]
            if not isinstance(raw_url, str):
                raise AIError("bad_request")
            raw_url = raw_url.strip()
            if not raw_url:
                new["base_url"] = ""
            else:
                # 语法 + 策略 + 解析（保存阶段 https 域名解析失败可先保存，调用时再校验）
                new["base_url"] = _validate_base_url(
                    raw_url, allow_local=new["allow_local"], allow_unresolved=True
                )
        else:
            if new["base_url"]:
                # allow_local 变化时按新策略重新校验已有地址（同时规范化）
                new["base_url"] = _validate_base_url(
                    new["base_url"], allow_local=new["allow_local"], allow_unresolved=True
                )

        for name, lo, hi in (
            ("timeout_sec", MIN_TIMEOUT_SEC, MAX_TIMEOUT_SEC),
            ("max_output_tokens", MIN_OUTPUT_TOKENS, MAX_OUTPUT_TOKENS),
            ("daily_call_limit", MIN_DAILY_CALLS, MAX_DAILY_CALLS),
            ("daily_token_limit", MIN_DAILY_TOKENS, MAX_DAILY_TOKENS),
        ):
            if name in body:
                new[name] = _parse_int_field(body, name, lo, hi)

        # ---- 告知版本 ----
        ack = body.get("notice_ack_version", None)
        if ack is not None:
            if not isinstance(ack, str) or ack != NOTICE_VERSION:
                raise AIError("notice_required")
            new["notice_ack_version"] = NOTICE_VERSION

        # ---- 模块 ----
        mods = {m: dict(old_modules[m]) for m in MODULES}
        if "modules" in body:
            src = body["modules"]
            if not isinstance(src, dict):
                raise AIError("bad_request")
            for m, mv in src.items():
                if m not in MODULES:
                    raise AIError("bad_request", "未知模块")
                if not isinstance(mv, dict):
                    raise AIError("bad_request")
                for mk in mv:
                    if mk not in ("enabled", "auto"):
                        raise AIError("bad_request", "模块配置字段不正确")
                if "enabled" in mv:
                    if not isinstance(mv["enabled"], bool):
                        raise AIError("bad_request")
                    mods[m]["enabled"] = mv["enabled"]
                if "auto" in mv:
                    if not isinstance(mv["auto"], bool):
                        raise AIError("bad_request")
                    mods[m]["auto"] = mv["auto"]
                if mods[m]["auto"] and mv.get("enabled", True) is not False:
                    mods[m]["enabled"] = True
                if not mods[m]["enabled"]:
                    mods[m]["auto"] = False
        newly_enabled = any(mods[m]["enabled"] and not old_modules[m]["enabled"] for m in MODULES)
        if newly_enabled:
            # 必须由本次请求显式携带当前告知版本（不接受历史 ack 顶替）
            if ack != NOTICE_VERSION:
                raise AIError("notice_required")
        new["modules"] = mods

        # ---- 配置版本 / 测试失效 ----
        conn_keys = ("base_url", "model", "api_key", "auth_mode", "allow_local")
        changed = any(new[k] != old[k] for k in conn_keys)
        new["config_rev"] = old["config_rev"] + (1 if changed else 0)
        if changed:
            # 保留旧测试记录（带旧 rev），public_settings 会显示 stale / valid=false
            new["test"] = old.get("test") if isinstance(old.get("test"), dict) else None

        # 保持存储结构干净：只写已知字段（+ 原样保留未知扩展字段？不保留，防脏数据）
        stored = {
            "provider": new["provider"],
            "base_url": new["base_url"],
            "model": new["model"],
            "api_key": new["api_key"],
            "auth_mode": new["auth_mode"],
            "allow_local": bool(new["allow_local"]),
            "timeout_sec": new["timeout_sec"],
            "max_output_tokens": new["max_output_tokens"],
            "daily_call_limit": new["daily_call_limit"],
            "daily_token_limit": new["daily_token_limit"],
            "config_rev": new["config_rev"],
            "test": new["test"],
            "modules": mods,
            "notice_ack_version": new["notice_ack_version"],
        }
        doc["identities"][uid] = stored
        doc["schema"] = SETTINGS_SCHEMA
        _atomic_write_json(_settings_path(), doc)

    return public_settings(uid)


def notice_acknowledged(uid):
    uid = _check_uid(uid)
    doc, corrupt = _load_settings()
    if corrupt:
        return False
    rec = doc["identities"].get(uid)
    if not isinstance(rec, dict):
        return False
    return rec.get("notice_ack_version") == NOTICE_VERSION


def module_enabled(uid, module):
    """模块是否启用（且已确认当前告知版本）。"""
    uid = _check_uid(uid)
    if module not in MODULES:
        raise AIError("bad_request", "未知模块")
    doc, corrupt = _load_settings()
    if corrupt:
        return False
    rec = doc["identities"].get(uid)
    merged = _merge_identity(rec if isinstance(rec, dict) else None)
    return bool(merged["modules"][module]["enabled"]) and merged.get("notice_ack_version") == NOTICE_VERSION


# --------------------------------------------------------------------------- #
# 共享额度策略
# --------------------------------------------------------------------------- #
def get_shared_policy():
    doc, corrupt = _load_settings()
    sp = _shared_policy(doc if not corrupt else {})
    out = {
        "pool": dict(sp["pool"]),
        "per_sub": {uid: dict(v) for uid, v in sp["per_sub"].items()},
        "defaults": {"pool": dict(DEFAULT_SHARED_POOL), "per_sub": dict(DEFAULT_SHARED_PER_SUB)},
    }
    if corrupt:
        out["state_error"] = "state_corrupt"
    return out


def save_shared_policy(uid, body):
    """仅主账号可设置共享池/子账号额度（scope 以调用方会话校验为准）。"""
    uid = _check_uid(uid)
    if uid != "primary":
        raise AIError("forbidden", "只有主账号可以设置共享额度")
    if not isinstance(body, dict):
        raise AIError("bad_request")
    for k in body:
        if k not in ("pool", "per_sub"):
            raise AIError("bad_request", "共享额度字段不正确")
    with _settings_lock():
        doc, corrupt = _load_settings()
        if corrupt:
            raise AIError("state_corrupt")
        current = _shared_policy(doc)
        pool = dict(current["pool"])
        per_sub = {k: dict(v) for k, v in current["per_sub"].items()}
        if "pool" in body:
            p = body["pool"]
            if not isinstance(p, dict):
                raise AIError("bad_request")
            for k in p:
                if k not in ("daily_calls", "daily_tokens"):
                    raise AIError("bad_request")
            for k, lo, hi in (
                ("daily_calls", MIN_SHARED_CALLS, MAX_SHARED_CALLS),
                ("daily_tokens", MIN_SHARED_TOKENS, MAX_SHARED_TOKENS),
            ):
                if k in p:
                    v = p[k]
                    if isinstance(v, bool) or not isinstance(v, int) or not (lo <= v <= hi):
                        raise AIError("bad_request")
                    pool[k] = v
        if "per_sub" in body:
            ps = body["per_sub"]
            if not isinstance(ps, dict):
                raise AIError("bad_request")
            for sub_uid, lim in ps.items():
                if not isinstance(sub_uid, str) or not _UID_RE.match(sub_uid) or sub_uid == "primary":
                    raise AIError("bad_request")
                if not isinstance(lim, dict):
                    raise AIError("bad_request")
                for k in lim:
                    if k not in ("daily_calls", "daily_tokens"):
                        raise AIError("bad_request")
                item = dict(per_sub.get(sub_uid, DEFAULT_SHARED_PER_SUB))
                for k, lo, hi in (
                    ("daily_calls", MIN_SHARED_CALLS, 100),
                    ("daily_tokens", MIN_SHARED_TOKENS, 500000),
                ):
                    if k in lim:
                        v = lim[k]
                        if isinstance(v, bool) or not isinstance(v, int) or not (lo <= v <= hi):
                            raise AIError("bad_request")
                        item[k] = v
                per_sub[sub_uid] = item
        doc["shared_policy"] = {"pool": pool, "per_sub": per_sub}
        doc["schema"] = SETTINGS_SCHEMA
        _atomic_write_json(_settings_path(), doc)
    return get_shared_policy()


# --------------------------------------------------------------------------- #
# 用量账本
# --------------------------------------------------------------------------- #
def _nonneg_int(v, default=0):
    if isinstance(v, int) and not isinstance(v, bool) and v >= 0:
        return v
    return default


def _read_usage_entries():
    path = _usage_path()
    try:
        st = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return []
    except OSError:
        return []
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return []
    if stat.S_IMODE(st.st_mode) & 0o077:
        try:
            os.chmod(path, 0o600)
        except OSError:
            return []
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "r", encoding="utf-8") as f:
            lines = f.readlines()
    except (OSError, UnicodeDecodeError):
        return []
    out = []
    for line in lines[-50000:]:
        line = line.strip()
        if not line:
            continue
        try:
            e = json.loads(line, parse_constant=_reject_constant)
        except (ValueError, TypeError):
            continue
        if isinstance(e, dict):
            out.append(e)
    return out


def _opt_nonneg(v):
    if isinstance(v, int) and not isinstance(v, bool) and v >= 0:
        return v
    return None


def _decode_usage(usage, prompt_est, completion_est=0):
    p = _opt_nonneg(usage.get("prompt_tokens")) if isinstance(usage, dict) else None
    c = _opt_nonneg(usage.get("completion_tokens")) if isinstance(usage, dict) else None
    t = _opt_nonneg(usage.get("total_tokens")) if isinstance(usage, dict) else None
    estimated = False
    if p is None:
        p = max(0, prompt_est)
        estimated = True
    if c is None:
        c = max(0, completion_est)
        estimated = True
    if t is None:
        t = p + c
        estimated = True
    elif t < p + c:
        t = p + c
    return {"prompt_tokens": int(p), "completion_tokens": int(c), "total_tokens": int(t), "estimated": estimated}


def record_usage(uid, source_uid=None, module=None, *, source=None, status="ok",
                 usage=None, error_code=None, latency_ms=None, config_rev=None,
                 provider=None, model=None, kind="interpret", prompt_est=0):
    """追加一条用量记录到 usage.jsonl；不含提示词/响应/Key。"""
    uid = _check_uid(uid)
    if source_uid is None:
        source_uid = uid
    if not isinstance(source_uid, str) or not _USAGE_UID_RE.match(source_uid):
        raise AIError("bad_uid")
    if module is not None and module not in MODULES:
        raise AIError("bad_request", "未知模块")
    if source is None:
        source = "shared" if (uid != "primary" and source_uid == "primary") else "own"
    if source not in ("own", "shared"):
        raise AIError("bad_request")
    st = status if isinstance(status, str) and _STATUS_RE.match(status) else "failed"
    ec = error_code if isinstance(error_code, str) and _ERROR_CODE_RE.match(error_code) else None
    u = _decode_usage(usage, prompt_est)
    lm = latency_ms if isinstance(latency_ms, int) and not isinstance(latency_ms, bool) and latency_ms >= 0 else None
    rev = config_rev if isinstance(config_rev, int) and not isinstance(config_rev, bool) and config_rev >= 0 else None
    prov = _safe_str(provider, 40) if isinstance(provider, str) else None
    mod = _safe_str(model, 80) if isinstance(model, str) else None
    entry = {
        "ts": _now_iso(),
        "date": _today_str(),
        "uid": uid,
        "source": source,
        "source_uid": source_uid,
        "module": module,
        "kind": kind if isinstance(kind, str) and _STATUS_RE.match(kind) else "interpret",
        "status": st,
        "error_code": ec,
        "prompt_tokens": u["prompt_tokens"],
        "completion_tokens": u["completion_tokens"],
        "total_tokens": u["total_tokens"],
        "estimated": bool(u["estimated"]),
        "latency_ms": lm,
        "config_rev": rev,
        "provider": prov,
        "model": mod,
    }
    try:
        line = json.dumps(entry, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n"
    except (TypeError, ValueError):
        raise AIError("bad_request")
    _ensure_dir(get_state_dir())
    path = _usage_path()
    with _usage_lock():
        try:
            if os.path.lexists(path):
                st_info = os.lstat(path)
                if stat.S_ISLNK(st_info.st_mode) or not stat.S_ISREG(st_info.st_mode):
                    raise AIError("bad_state")
                if stat.S_IMODE(st_info.st_mode) & 0o077:
                    os.chmod(path, 0o600)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                try:
                    os.fchmod(fd, 0o600)
                except OSError:
                    pass
                data = line.encode("utf-8")
                os.write(fd, data)
            finally:
                try:
                    os.close(fd)
                except OSError:
                    pass
        except AIError:
            raise
        except OSError:
            raise AIError("save_failed")
    return entry


def usage_ledger_for_primary(conf=None, limit=100, date=None):
    """主账号查看今日/指定日期的共享调用账本（仅元数据，无提示词/响应/Key）。"""
    try:
        lim = int(limit)
    except (TypeError, ValueError):
        lim = 100
    lim = max(1, min(lim, 500))
    names = {}
    if isinstance(conf, dict):
        for u in conf.get("users") or []:
            if isinstance(u, dict) and isinstance(u.get("uid"), str):
                nm = u.get("name")
                names[u["uid"]] = nm if isinstance(nm, str) and nm else u["uid"]
    entries = _read_usage_entries()
    out = []
    for e in reversed(entries):
        if e.get("kind", "interpret") == "test":
            continue
        if e.get("source") != "shared" or e.get("uid") == "primary":
            continue
        if date is not None and e.get("date") != date:
            continue
        uid = e.get("uid")
        out.append({
            "uid": uid,
            "name": names.get(uid, uid),
            "time": e.get("ts"),
            "date": e.get("date"),
            "module": e.get("module"),
            "tokens": _nonneg_int(e.get("total_tokens")),
            "status": e.get("status"),
            "error_code": e.get("error_code"),
        })
        if len(out) >= lim:
            break
    return out


class QuotaResult(dict):
    """dict 子类；bool(结果) 等价于是否允许调用（ok）。"""

    def __bool__(self):
        return bool(self.get("ok"))


def check_quota(uid, source_uid=None, module=None):
    """调用前额度检查（只读，不记账）。

    自有 Key（source=own）不再受每日调用次数 / token 硬限额约束，始终放行
    （只保留 state_corrupt 等状态错误），用量由 record_usage 继续记录。
    shared 仍按子账号限额 + 主账号共享池限流。
    """
    uid = _check_uid(uid)
    if source_uid is None:
        source_uid = uid
    if not isinstance(source_uid, str) or not _USAGE_UID_RE.match(source_uid):
        raise AIError("bad_uid")
    if module is not None and module not in MODULES:
        raise AIError("bad_request", "未知模块")
    source = "shared" if (uid != "primary" and source_uid == "primary") else "own"
    today = _today_str()
    entries = _read_usage_entries()
    doc, corrupt = _load_settings()
    calls, tokens = _usage_for(entries, uid, source, today)
    out = {
        "ok": True,
        "code": None,
        "source": source,
        "uid": uid,
        "source_uid": source_uid,
        "module": module,
        "used": {"calls": calls, "tokens": tokens},
    }
    if corrupt:
        out.update({"ok": False, "code": "state_corrupt", "message": _SAFE_MESSAGES["state_corrupt"]})
        return QuotaResult(out)
    if source == "own":
        # 自有 Key：用户自己的凭据与费用，不设每日硬限额，历史超限记录也照常放行；
        # 只继续记录用量，不因用量超过旧 daily_* 字段或旧默认值而阻止调用。
        out["unlimited"] = True
        out["limits"] = None
        out["remaining"] = None
    else:
        sp = _shared_policy(doc)
        sub = sp["per_sub"].get(uid) or dict(DEFAULT_SHARED_PER_SUB)
        lim_calls = sub["daily_calls"]
        lim_tokens = sub["daily_tokens"]
        out["unlimited"] = False
        pool_calls = 0
        pool_tokens = 0
        for e in entries:
            if e.get("date") != today or e.get("kind", "interpret") == "test":
                continue
            if e.get("source") != "shared" or e.get("uid") == "primary":
                continue
            pool_calls += 1
            pool_tokens += _nonneg_int(e.get("total_tokens"))
        out["limits"] = {"calls": lim_calls, "tokens": lim_tokens}
        out["pool"] = {
            "used": {"calls": pool_calls, "tokens": pool_tokens},
            "limits": {"calls": sp["pool"]["daily_calls"], "tokens": sp["pool"]["daily_tokens"]},
        }
        out["remaining"] = {
            "calls": max(0, min(lim_calls - calls, sp["pool"]["daily_calls"] - pool_calls)),
            "tokens": max(0, min(lim_tokens - tokens, sp["pool"]["daily_tokens"] - pool_tokens)),
        }
        if (calls >= lim_calls) or (pool_calls >= sp["pool"]["daily_calls"]):
            out.update({"ok": False, "code": "quota_exceeded"})
        elif (tokens >= lim_tokens) or (pool_tokens >= sp["pool"]["daily_tokens"]):
            out.update({"ok": False, "code": "token_limit_exceeded"})
    if not out["ok"]:
        out["message"] = _SAFE_MESSAGES[out["code"]]
    return QuotaResult(out)


# --------------------------------------------------------------------------- #
# URL / 网络防护
# --------------------------------------------------------------------------- #
class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """任何 3xx 都不跟随（返回 None 让上层抛 HTTPError）。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _build_opener():
    ctx = ssl.create_default_context()
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _NoRedirectHandler(),
        urllib.request.HTTPSHandler(context=ctx),
    )


def _ip_kind(ip):
    """public / local / blocked。"""
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    s = str(ip)
    if s in _BLOCKED_IPS:
        return "blocked"
    try:
        if ip.is_link_local or ip.is_multicast or ip.is_unspecified:
            return "blocked"
        # 注意：Python 3.9 的 ipaddress 把 ::1 标成 is_reserved，必须先判 loopback
        if ip.is_loopback:
            return "local"
        if getattr(ip, "is_site_local", False) or ip.is_reserved:
            return "blocked"
    except ValueError:
        return "blocked"
    if ip.is_private:
        return "local"
    if ip.version == 4:
        try:
            if ip in ipaddress.ip_network("100.64.0.0/10"):
                return "local"
        except ValueError:
            pass
    if not ip.is_global:
        return "blocked"
    return "public"


def _assert_ip_allowed(ip, allow_local, scheme):
    kind = _ip_kind(ip)
    if kind == "blocked":
        raise AIError("url_not_allowed", "模型地址指向受限网络，已拒绝访问")
    if kind == "local":
        if not allow_local:
            raise AIError("url_not_allowed")
    if scheme == "http":
        # 明文 HTTP 只允许显式开启的本机/内网目标
        if not allow_local or kind != "local":
            raise AIError("url_not_allowed", "公网地址仅允许 HTTPS；明文 HTTP 仅限显式允许的本机/内网服务")
    return kind


def _resolve_host(host, port, timeout=DNS_TIMEOUT_SEC):
    """限时 DNS 解析，返回去重 IP 列表；失败抛 timeout / network。"""
    try:
        return [ipaddress.ip_address(host)]
    except ValueError:
        pass
    box = {}

    def work():
        try:
            box["infos"] = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except Exception as exc:  # noqa: BLE001 - 统一映射为安全错误
            box["err"] = exc

    t = threading.Thread(target=work, name="ai-dns", daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        raise AIError("timeout", "解析模型服务地址超时，请检查网络或 DNS")
    if "err" in box:
        raise AIError("network", "无法解析模型服务地址，请检查 Base URL 与网络")
    ips = []
    seen = set()
    for info in box.get("infos") or []:
        try:
            addr = info[4][0]
            if not isinstance(addr, str):
                continue
            ip = ipaddress.ip_address(addr.split("%", 1)[0])
        except (ValueError, IndexError, TypeError):
            continue
        key = str(ip)
        if key not in seen:
            seen.add(key)
            ips.append(ip)
    if not ips:
        raise AIError("network", "无法解析模型服务地址，请检查 Base URL 与网络")
    return ips


def _validate_base_url(raw, allow_local=False, allow_unresolved=True):
    """校验并规范化 base URL（无尾斜杠）。保存与请求前都调用。"""
    if not isinstance(raw, str):
        raise AIError("bad_request")
    s = raw.strip()
    if not s:
        raise AIError("bad_request")
    if len(s) > MAX_BASE_URL_CHARS:
        raise AIError("url_not_allowed", "Base URL 过长")
    if any(ord(c) < 0x21 or ord(c) == 0x7F for c in s):
        raise AIError("url_not_allowed", "Base URL 含有空白或控制字符")
    if "\\" in s:
        raise AIError("url_not_allowed")
    if "?" in s or "#" in s:
        raise AIError("url_not_allowed", "Base URL 不能包含查询参数或片段")
    try:
        parts = urllib.parse.urlsplit(s)
    except ValueError:
        raise AIError("url_not_allowed")
    scheme = (parts.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise AIError("url_not_allowed", "Base URL 仅支持 http/https")
    if "@" in parts.netloc or parts.username is not None or parts.password is not None:
        raise AIError("url_not_allowed", "Base URL 不能包含用户名或密码")
    try:
        host = parts.hostname
        port = parts.port
    except ValueError:
        raise AIError("url_not_allowed")
    if not host:
        raise AIError("url_not_allowed")
    if port is not None and not (1 <= port <= 65535):
        raise AIError("url_not_allowed")
    host_l = host.rstrip(".").lower()
    if not host_l:
        raise AIError("url_not_allowed")
    if host_l in _BLOCKED_HOSTNAMES:
        raise AIError("url_not_allowed", "模型地址指向受限主机，已拒绝访问")
    if any(ord(c) < 0x21 or ord(c) == 0x7F for c in host_l):
        raise AIError("url_not_allowed")
    path = parts.path or ""
    if any(c in path for c in ' "\\<>{}|^`'):
        raise AIError("url_not_allowed")
    if any(seg in (".", "..") for seg in path.split("/")):
        raise AIError("url_not_allowed")
    path = path.rstrip("/")
    ip_obj = None
    try:
        ip_obj = ipaddress.ip_address(host_l)
    except ValueError:
        ip_obj = None
    if ip_obj is None:
        if not _HOST_RE.match(host_l):
            raise AIError("url_not_allowed", "Base URL 主机名不合法")
        if ":" in host_l:
            raise AIError("url_not_allowed")
        netloc = host_l
    else:
        ip_obj = ipaddress.ip_address(str(ip_obj))
        netloc = ("[%s]" % ip_obj) if ip_obj.version == 6 else str(ip_obj)
    if port is not None:
        netloc += ":%d" % port
    normalized = "%s://%s%s" % (scheme, netloc, path)

    if ip_obj is not None:
        _assert_ip_allowed(ip_obj, allow_local, scheme)
        return normalized

    dns_port = port if port is not None else (443 if scheme == "https" else 80)
    try:
        ips = _resolve_host(host_l, dns_port, DNS_TIMEOUT_SEC)
    except AIError as exc:
        if allow_unresolved and scheme == "https" and exc.code in ("timeout", "network"):
            # https 域名解析失败可先保存，调用时再解析并严格校验
            return normalized
        if allow_unresolved and scheme == "http":
            raise AIError("url_not_allowed", "明文 HTTP 目标无法解析到本机/内网地址，已拒绝保存")
        raise
    for ip in ips:
        _assert_ip_allowed(ip, allow_local, scheme)
    return normalized


# --------------------------------------------------------------------------- #
# 模型调用
# --------------------------------------------------------------------------- #
def estimate_tokens(text):
    """粗略 token 估算：CJK 字符按 1 token，其余按 4 字符 1 token。仅用于上限兜底。"""
    if not isinstance(text, str) or not text:
        return 0
    cjk = 0
    for ch in text:
        if ord(ch) >= 0x2E80:
            cjk += 1
    other = len(text) - cjk
    return cjk + (other + 3) // 4


def _estimate_messages_tokens(messages):
    total = 0
    for m in messages:
        total += 4 + estimate_tokens(m.get("content", ""))
    return total


def _normalize_messages(messages):
    if not isinstance(messages, (list, tuple)) or not messages:
        raise AIError("bad_request", "缺少对话内容")
    if len(messages) > MAX_MESSAGES:
        raise AIError("bad_request", "对话消息过多")
    out = []
    total = 0
    for m in messages:
        if not isinstance(m, dict):
            raise AIError("bad_request")
        role = m.get("role")
        content = m.get("content")
        if role not in ("system", "user", "assistant"):
            raise AIError("bad_request")
        if not isinstance(content, str):
            raise AIError("bad_request")
        total += len(content)
        if total > MAX_PROMPT_CHARS:
            raise AIError("bad_request", "请求内容过长")
        out.append({"role": role, "content": content})
    return out


def _coerce_int_override(v, lo, hi, default):
    if v is None:
        return default
    if isinstance(v, bool):
        raise AIError("bad_request")
    if isinstance(v, int):
        n = v
    elif isinstance(v, float) and v.is_integer():
        n = int(v)
    else:
        raise AIError("bad_request")
    if n < lo or n > hi:
        raise AIError("bad_request")
    return n


def _coerce_float_override(v, lo, hi, default):
    if v is None:
        return default
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise AIError("bad_request")
    f = float(v)
    if not (lo <= f <= hi):
        raise AIError("bad_request")
    return f


def _normalize_call_config(config, max_tokens, timeout):
    if not isinstance(config, dict):
        raise AIError("not_configured")
    merged = _merge_identity(config)
    if not merged["base_url"].strip() or not merged["model"].strip():
        raise AIError("not_configured")
    if merged["auth_mode"] == "bearer" and not merged["api_key"]:
        raise AIError("key_required")
    # 显式 override 允许低于 MIN（test_connection 固定用 16 做连通性探测）；
    # 未显式覆盖时用归一化后的设置值（历史 500 已在 _merge_identity 中迁移为 2048）。
    mt = _coerce_int_override(max_tokens, 1, MAX_OUTPUT_TOKENS, merged["max_output_tokens"])
    to = _coerce_float_override(timeout, 0.05, float(MAX_TIMEOUT_SEC), float(merged["timeout_sec"]))
    return merged, mt, to


def _http_status_error(status):
    if 300 <= status < 400:
        return AIError("redirect_blocked")
    if status == 400:
        return AIError("http_400")
    if status == 401:
        return AIError("http_401")
    if status == 403:
        return AIError("http_403")
    if status == 404:
        return AIError("http_404")
    if status == 429:
        return AIError("http_429")
    if 400 <= status < 500:
        return AIError("http_4xx")
    if status >= 500:
        return AIError("http_5xx")
    return AIError("bad_response")


def _parse_chat_response(body, prompt_est):
    """解析 OpenAI 兼容响应；只提取 choices[0].message.content 与 usage。"""
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        raise AIError("invalid_json")
    try:
        data = json.loads(text, parse_constant=_reject_constant)
    except (ValueError, TypeError):
        raise AIError("invalid_json")
    if not isinstance(data, dict):
        raise AIError("bad_response")
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        raise AIError("bad_response")
    ch = choices[0]
    if not isinstance(ch, dict):
        raise AIError("bad_response")
    if ch.get("finish_reason") == "length":
        err = AIError("truncated")
        # 截断响应同样保留服务端上报的 usage（供重试链条按每次真实调用如实记账）；
        # 服务端未上报时 err.usage 为 None，由 _chat_once 回退到估算值。
        if isinstance(data.get("usage"), dict):
            err.usage = _decode_usage(data.get("usage"), prompt_est, 0)
        raise err
    msg = ch.get("message")
    if not isinstance(msg, dict):
        raise AIError("bad_response")
    content = msg.get("content")
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict):
                t = part.get("text")
                if isinstance(t, str):
                    parts.append(t)
                else:
                    raise AIError("bad_response")
            elif isinstance(part, str):
                parts.append(part)
            else:
                raise AIError("bad_response")
        content = "".join(parts)
    if not isinstance(content, str):
        raise AIError("bad_response")
    if not content.strip():
        raise AIError("bad_response")
    if len(content) > MAX_OUTPUT_TEXT_CHARS:
        raise AIError("response_too_large", "模型输出过长，已中止")
    usage = _decode_usage(data.get("usage"), prompt_est, estimate_tokens(content))
    return content, usage


def _chat_once(config, messages, max_tokens=None, timeout=None, temperature=0.2):
    """单次出站调用（不重试）；失败抛 AIError 并带 attempted/usage/latency_ms。"""
    started = time.monotonic()
    state = {"attempted": False, "usage": None}
    try:
        return _chat_once_impl(config, messages, max_tokens, timeout, temperature, started, state)
    except AIError as exc:
        exc.attempted = bool(state.get("attempted"))
        exc.latency_ms = _elapsed_ms(started)
        exc.usage = getattr(exc, "usage", None) or state.get("usage")
        raise
    except Exception:  # noqa: BLE001 - 绝不透传内部异常/上游细节
        err = AIError("network")
        err.attempted = bool(state.get("attempted"))
        err.latency_ms = _elapsed_ms(started)
        err.usage = state.get("usage")
        raise err


def _chat_once_impl(config, messages, max_tokens, timeout, temperature, started, state):
    merged, mt, to = _normalize_call_config(config, max_tokens, timeout)
    msgs = _normalize_messages(messages)
    temp = _coerce_float_override(temperature, 0.0, 1.0, 0.2)
    prompt_est = _estimate_messages_tokens(msgs)
    state["usage"] = {
        "prompt_tokens": prompt_est,
        "completion_tokens": 0,
        "total_tokens": prompt_est,
        "estimated": True,
    }
    base_url_validated = _validate_base_url(
        merged["base_url"], allow_local=bool(merged["allow_local"]),
        allow_unresolved=False,
    )
    url = base_url_validated + "/chat/completions"
    payload = {
        "model": merged["model"].strip(),
        "messages": msgs,
        "temperature": temp,
        "max_tokens": mt,
        "stream": False,
    }
    try:
        data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError):
        raise AIError("bad_request")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "qc-board-ai/1",
    }
    if merged["auth_mode"] == "bearer":
        key = merged["api_key"]
        if not key or any(ord(c) < 0x21 or ord(c) > 0x7E for c in key):
            raise AIError("bad_request", "API Key 格式不正确，请重新填写")
        headers["Authorization"] = "Bearer " + key
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    deadline = started + to + READ_TIMEOUT_GRACE

    if not _OUTBOUND_SEM.acquire(blocking=False):
        raise AIError("busy")
    try:
        state["attempted"] = True
        opener = _build_opener()
        try:
            resp = opener.open(req, timeout=to)
        except urllib.error.HTTPError as exc:
            code = getattr(exc, "code", 0)
            try:
                exc.close()
            except Exception:  # noqa: BLE001
                pass
            raise _http_status_error(code)
        except (socket.timeout, TimeoutError):
            raise AIError("timeout")
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", None)
            if isinstance(reason, (socket.timeout, TimeoutError)):
                raise AIError("timeout")
            if isinstance(reason, ssl.SSLError):
                raise AIError("tls")
            raise AIError("network")
        except ssl.SSLError:
            raise AIError("tls")
        except (http.client.HTTPException, OSError, ValueError):
            raise AIError("network")

        try:
            status = getattr(resp, "status", None)
            if status is None:
                status = resp.getcode()
            if status is None or not (200 <= int(status) < 300):
                raise _http_status_error(int(status or 0))
            hdrs = getattr(resp, "headers", None)
            cl = hdrs.get("Content-Length") if hdrs is not None else None
            if isinstance(cl, str) and cl.strip().isdigit() and int(cl.strip()) > MAX_RESPONSE_BYTES:
                raise AIError("response_too_large")
            chunks = []
            total = 0
            while True:
                if time.monotonic() > deadline:
                    raise AIError("timeout")
                chunk = resp.read(RESPONSE_CHUNK)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_RESPONSE_BYTES:
                    raise AIError("response_too_large")
                chunks.append(chunk)
            if time.monotonic() > deadline + 0.05:
                raise AIError("timeout")
            body = b"".join(chunks)
        except AIError:
            raise
        except (socket.timeout, TimeoutError):
            raise AIError("timeout")
        except ssl.SSLError:
            raise AIError("tls")
        except (http.client.HTTPException, OSError, ValueError):
            raise AIError("network")
        finally:
            try:
                resp.close()
            except Exception:  # noqa: BLE001
                pass
    finally:
        _OUTBOUND_SEM.release()

    text, usage = _parse_chat_response(body, prompt_est)
    state["usage"] = usage
    return {
        "text": text,
        "usage": usage,
        "attempts": 1,
        "latency_ms": _elapsed_ms(started),
    }


def call_model(config, messages, max_tokens=None, timeout=None):
    """对 OpenAI 兼容 /chat/completions 发起一次调用（不重试、不记录用量）。

    ``config`` 可直接用 resolve_credentials()["config"]（含 api_key，仅内存）。
    成功返回 ``{text, usage, attempts, latency_ms}``；失败抛 AIError（见模块 docstring）。
    """
    return _chat_once(config, messages, max_tokens=max_tokens, timeout=timeout, temperature=0.2)


def invoke_model(uid, source_uid, module, config, messages, max_tokens=None, timeout=None):
    """调用前查额度、调用、按结果记账的一步式封装（own/shared 自动判定）。

    额度已满/配置不足等预检失败直接抛 AIError 且不记账；出站后的失败按 failed 记账；
    成功按 ok 记账。返回 call_model 结果 + ``usage_entry`` / ``quota``。
    """
    uid = _check_uid(uid)
    if module not in MODULES:
        raise AIError("bad_request", "未知模块")
    if source_uid is None:
        source_uid = uid
    if not isinstance(source_uid, str) or not _USAGE_UID_RE.match(source_uid):
        raise AIError("bad_uid")
    source = "shared" if (uid != "primary" and source_uid == "primary") else "own"
    q = check_quota(uid, source_uid, module)
    if not q:
        raise AIError(q["code"])
    try:
        res = _chat_once(config, messages, max_tokens=max_tokens, timeout=timeout, temperature=0.2)
    except AIError as exc:
        if getattr(exc, "attempted", False):
            try:
                record_usage(
                    uid, source_uid, module, source=source, status="failed",
                    usage=getattr(exc, "usage", None), error_code=exc.code,
                    latency_ms=getattr(exc, "latency_ms", None),
                    config_rev=(config.get("config_rev") if isinstance(config, dict) else None),
                    kind="interpret",
                )
            except AIError:
                pass
        raise
    try:
        entry = record_usage(
            uid, source_uid, module, source=source, status="ok",
            usage=res["usage"], latency_ms=res["latency_ms"],
            config_rev=(config.get("config_rev") if isinstance(config, dict) else None),
            kind="interpret",
        )
    except AIError:
        # 结果已拿到但账本写失败：不再让用户白等，附加 usage_recorded=False 提示上层
        res["usage_recorded"] = False
        res["quota"] = q
        return res
    res["usage_recorded"] = True
    res["usage_entry"] = entry
    res["quota"] = q
    return res


# --------------------------------------------------------------------------- #
# 连接测试
# --------------------------------------------------------------------------- #
_TEST_HISTORY = {}


def reset_test_rate_limit(uid=None):
    """测试辅助：清空连接测试限频记录。"""
    with _rate_lock():
        if uid is None:
            _TEST_HISTORY.clear()
        else:
            _TEST_HISTORY.pop(uid, None)


def _consume_test_slot(uid):
    now = time.time()
    with _rate_lock():
        hist = [t for t in _TEST_HISTORY.get(uid, []) if now - t < _TEST_DAY_SEC]
        hour = [t for t in hist if now - t < _TEST_HOUR_SEC]
        if len(hour) >= TEST_LIMIT_PER_HOUR or len(hist) >= TEST_LIMIT_PER_DAY:
            _TEST_HISTORY[uid] = hist
            return False, len(hour), len(hist)
        hist.append(now)
        _TEST_HISTORY[uid] = hist
        return True, len(hour) + 1, len(hist) + 1


def _test_result(ok, code, message, latency_ms, config_rev, at):
    return {
        "ok": bool(ok),
        "code": code,
        "message": message if message else _SAFE_MESSAGES.get(code or "", "连接失败"),
        "latency_ms": latency_ms,
        "config_rev": config_rev,
        "at": at,
    }


def test_connection(uid):
    """用已保存配置做一次真实连通性测试（max_tokens=16，不计解读用量）。

    返回 ``{ok, code, message, latency_ms, config_rev, at}``；不改动调用方可读的
    settings 结构，只把结果写入 settings.test（绑定当前 config_rev）。
    限频：每 uid 5 次/小时、20 次/天（进程内）；失败请求同样计数。
    """
    uid = _check_uid(uid)
    at_pre = _now_iso()
    with _settings_lock():
        doc, corrupt = _load_settings()
        if corrupt:
            return _test_result(False, "state_corrupt", None, None, 0, at_pre)
        has_entry = uid in doc["identities"]
        rec = doc["identities"].get(uid)
        merged = _merge_identity(rec if isinstance(rec, dict) else None)
        rev = merged["config_rev"]
    if not has_entry or not merged["base_url"].strip() or not merged["model"].strip():
        return _test_result(False, "not_configured", None, None, rev, at_pre)
    if merged["auth_mode"] == "bearer" and not merged["api_key"]:
        return _test_result(False, "key_required", None, None, rev, at_pre)

    allowed, _, _ = _consume_test_slot(uid)
    if not allowed:
        return _test_result(False, "rate_limited", None, None, rev, at_pre)

    cfg = _identity_config(merged)
    started = time.monotonic()
    ok = False
    code = None
    msg = None
    latency_ms = None
    try:
        res = _chat_once(
            cfg,
            [{"role": "user", "content": "请只回复 OK"}],
            max_tokens=16, timeout=float(merged["timeout_sec"]), temperature=0.0,
        )
        ok = True
        latency_ms = res["latency_ms"]
        msg = "连接成功"
    except AIError as exc:
        code = exc.code
        msg = exc.message
        latency_ms = exc.latency_ms if isinstance(exc.latency_ms, int) else _elapsed_ms(started)
    except Exception:  # noqa: BLE001
        code = "network"
        msg = _SAFE_MESSAGES["network"]
        latency_ms = _elapsed_ms(started)
    at = _now_iso()

    # 仅当配置版本未变化时写入测试结果，防止慢请求覆盖新配置状态
    with _settings_lock():
        doc2, corrupt2 = _load_settings()
        if corrupt2:
            return _test_result(False, "state_corrupt", None, latency_ms, 0, at)
        rec2 = doc2["identities"].get(uid)
        if not isinstance(rec2, dict):
            return _test_result(False, "config_changed", None, latency_ms, rev, at)
        merged2 = _merge_identity(rec2)
        if merged2["config_rev"] != rev:
            return _test_result(False, "config_changed", None, latency_ms, merged2["config_rev"], at)
        stored = dict(rec2)
        stored["test"] = {
            "rev": rev,
            "ok": bool(ok),
            "at": at,
            "latency_ms": latency_ms,
            "error_code": code,
            "message": _safe_str(msg, MAX_STORED_TEST_MESSAGE),
        }
        doc2["identities"][uid] = stored
        _atomic_write_json(_settings_path(), doc2)
    return _test_result(ok, code, msg, latency_ms, rev, at)


# --------------------------------------------------------------------------- #
# 凭据解析
# --------------------------------------------------------------------------- #
def _resolve_none(uid, reason):
    return {
        "source": "none",
        "configured": False,
        "reason": reason,
        "uid": uid,
        "source_uid": uid,
        "config": None,
        "provider": None,
        "host": None,
        "model": None,
    }


def _resolve_own(uid, merged, reason=None):
    configured = reason is None and _config_complete(merged)
    cfg = _identity_config(merged) if configured else None
    host = None
    if cfg is not None:
        try:
            host = urllib.parse.urlsplit(cfg["base_url"]).hostname
        except ValueError:
            host = None
    return {
        "source": "own",
        "configured": bool(configured),
        "reason": None if configured else (reason or "own_config_incomplete"),
        "uid": uid,
        "source_uid": uid,
        "config": cfg,
        "provider": cfg["provider"] if cfg else None,
        "host": host,
        "model": cfg["model"] if cfg else None,
    }


def resolve_credentials(uid, conf):
    """解析某 uid 的模型凭据。

    · 主账号：仅用 own 配置；没有 → none/not_configured；不完整 → own/own_config_incomplete。
    · 子账号：有 own 连接字段（base_url/model/api_key 任一非空）→ source=own
      （即使不完整/未测试/失败，也绝不共享回退）；仅有模块/限额保存记录而连接
      字段全空 → 视为没有自己的配置，可走共享；
      无自有配置且 conf.users 中 allow_primary_ai=True 且主账号配置完整 → source=shared；
      否则 none（not_configured / primary_ai_not_configured）。
    · 返回的 config 含 api_key，只允许在内存中传给 call_model，绝不可回传前端或落日志。
    """
    uid = _check_uid(uid)
    doc, corrupt = _load_settings()
    if corrupt:
        return _resolve_none(uid, "state_corrupt")
    ids = doc["identities"]

    if uid == "primary":
        if "primary" not in ids:
            return _resolve_none(uid, "not_configured")
        rec = ids.get("primary")
        merged = _merge_identity(rec if isinstance(rec, dict) else None)
        if _config_complete(merged):
            return _resolve_own(uid, merged)
        return _resolve_own(uid, merged, "own_config_incomplete")

    if uid in ids:
        rec = ids.get(uid)
        merged = _merge_identity(rec if isinstance(rec, dict) else None)
        # 仅保存过模块开关/限额、连接字段全空的子账号不算自配，可继续走共享；
        # 记录损坏（非 dict）则按 own 不完整处理，宁可降级也不猜。
        if isinstance(rec, dict) and not _has_own_connection(merged):
            pass
        elif _config_complete(merged):
            return _resolve_own(uid, merged)
        else:
            return _resolve_own(uid, merged, "own_config_incomplete")

    allow_shared = False
    if isinstance(conf, dict):
        users = conf.get("users")
        if isinstance(users, list):
            for u in users:
                if not isinstance(u, dict):
                    continue
                if u.get("uid") == uid:
                    allow_shared = u.get("allow_primary_ai") is True
                    break
    if not allow_shared:
        return _resolve_none(uid, "not_configured")

    prec = ids.get("primary")
    pmerged = _merge_identity(prec if isinstance(prec, dict) else None)
    if "primary" not in ids or not _config_complete(pmerged):
        return _resolve_none(uid, "primary_ai_not_configured")

    cfg = _identity_config(pmerged)
    try:
        host = urllib.parse.urlsplit(cfg["base_url"]).hostname
    except ValueError:
        host = None
    return {
        "source": "shared",
        "configured": True,
        "reason": None,
        "uid": uid,
        "source_uid": "primary",
        "config": cfg,
        "provider": cfg["provider"],
        "host": host,
        "model": cfg["model"],
    }


# --------------------------------------------------------------------------- #
# 历史记录
# --------------------------------------------------------------------------- #
def _record_path(uid_dir, rid):
    path = os.path.join(uid_dir, rid + ".json")
    if not _path_inside(path, uid_dir):
        raise AIError("bad_state")
    return path


def _summary_of(rec):
    art = rec.get("artifact") if isinstance(rec.get("artifact"), dict) else {}
    disp = art.get("display") if isinstance(art.get("display"), dict) else {}
    ai = rec.get("ai") if isinstance(rec.get("ai"), dict) else {}
    ai = _normalize_ai_for_public(ai)
    status = ai.get("status") if ai.get("status") in AI_STATUSES else "off"
    title = disp.get("title") if isinstance(disp.get("title"), str) else ""
    tone = disp.get("tone") if isinstance(disp.get("tone"), str) else ""
    tone_label = disp.get("tone_label") if isinstance(disp.get("tone_label"), str) else ""
    question = rec.get("question") if isinstance(rec.get("question"), str) else ""
    subject = rec.get("subject") if isinstance(rec.get("subject"), dict) else None
    return {
        "id": rec.get("id"),
        "kind": rec.get("kind"),
        "created_at": rec.get("created_at"),
        "question": question,
        "subject": subject,
        "ai": {"status": status},
        "ai_status": status,
        "title": title,
        "tone": tone,
        "tone_label": tone_label,
    }


def new_record(uid, kind, artifact, subject=None):
    """新建一条解读/诊断记录（ai.status="off"，不自动调用 AI）。

    ``artifact``：规则层产出的完整盘面/诊断对象（dict，可 JSON 序列化，≤1MB）；
    ``subject``：可选的受测对象（如 {"name": "...", "adv": "...", "ad_id": "..."}）。
    """
    uid = _check_uid(uid)
    if kind not in RECORD_KINDS:
        raise AIError("bad_request", "未知记录类型")
    if not isinstance(artifact, dict):
        raise AIError("bad_request", "盘面数据格式不正确")
    if subject is not None and not isinstance(subject, dict):
        raise AIError("bad_request", "受测对象格式不正确")
    try:
        art_text = json.dumps(artifact, ensure_ascii=False, allow_nan=False)
        subj_text = json.dumps(subject, ensure_ascii=False, allow_nan=False) if subject is not None else "null"
    except (TypeError, ValueError):
        raise AIError("bad_request", "盘面数据无法保存")
    if len(art_text.encode("utf-8")) > MAX_RECORD_BYTES:
        raise AIError("bad_request", "盘面数据过大，无法保存")
    if len(subj_text.encode("utf-8")) > MAX_SUBJECT_BYTES:
        raise AIError("bad_request", "受测对象数据过大，无法保存")
    art_copy = json.loads(art_text)
    subj_copy = json.loads(subj_text) if subject is not None else None
    q = art_copy.get("question")
    question = q[:1000] if isinstance(q, str) else ""
    now = _now_iso()

    with _uid_lock(uid):
        d = _uid_history_dir(uid, create=True)
        rid = None
        for _ in range(8):
            cand = secrets.token_hex(12)
            if not os.path.lexists(os.path.join(d, cand + ".json")):
                rid = cand
                break
        if rid is None:
            raise AIError("save_failed")
        record = {
            "id": rid,
            "uid": uid,
            "kind": kind,
            "created_at": now,
            "question": question,
            "subject": subj_copy,
            "artifact": art_copy,
            "ai": {
                "status": "off",
                "narrative": None,
                "message": "",
                "attempts": 0,
                "updated_at": None,
            },
        }
        _atomic_write_json(_record_path(d, rid), record)
    return json.loads(json.dumps(record, ensure_ascii=False))


def _record_structurally_valid(data, rid, uid):
    """记录的最小结构校验：归属、类型、artifact/ai 为 dict。"""
    if not isinstance(data, dict):
        return False
    if data.get("id") != rid or data.get("uid") != uid:
        return False
    if data.get("kind") not in RECORD_KINDS:
        return False
    if not isinstance(data.get("artifact"), dict):
        return False
    if not isinstance(data.get("ai"), dict):
        return False
    return True


def get_record(uid, id):
    """读取单条记录；任何非法/跨 uid/损坏/符号链接情况返回 None（不抛异常）。"""
    if not isinstance(uid, str) or not _UID_RE.match(uid):
        return None
    if not isinstance(id, str) or not _RECORD_ID_RE.match(id):
        return None
    try:
        d = _uid_history_dir(uid, create=False)
    except AIError:
        return None
    if not d:
        return None
    try:
        path = _record_path(d, id)
    except AIError:
        return None
    data, status = _read_json_file(path, MAX_RECORD_BYTES + 65536)
    if status != "ok" or not _record_structurally_valid(data, id, uid):
        return None
    return data


def list_records(uid, kind=None):
    """列出摘要（created_at 倒序）；不含 artifact / raw_text / uid。"""
    uid = _check_uid(uid)
    if kind is not None and kind not in RECORD_KINDS:
        raise AIError("bad_request", "未知记录类型")
    try:
        d = _uid_history_dir(uid, create=False)
    except AIError:
        return []
    if not d:
        return []
    try:
        names = os.listdir(d)
    except OSError:
        return []
    out = []
    for name in names:
        if not name.endswith(".json"):
            continue
        rid = name[:-5]
        if not _RECORD_ID_RE.match(rid):
            continue
        try:
            path = _record_path(d, rid)
        except AIError:
            continue
        rec, status = _read_json_file(path, MAX_RECORD_BYTES + 65536)
        if status != "ok" or not _record_structurally_valid(rec, rid, uid):
            continue
        if kind is not None and rec.get("kind") != kind:
            continue
        try:
            out.append(_summary_of(rec))
        except Exception:  # noqa: BLE001
            continue
    out.sort(key=lambda r: (str(r.get("created_at") or ""), str(r.get("id") or "")), reverse=True)
    return out


def delete_records(uid, ids):
    """删除若干条记录（仅本人；全有或全无预检；返回 {ok, deleted}）。"""
    uid = _check_uid(uid)
    if not isinstance(ids, (list, tuple)):
        raise AIError("bad_request", "ids 格式不正确")
    if not ids:
        raise AIError("bad_request", "缺少要删除的记录")
    if len(ids) > 100:
        raise AIError("bad_request", "一次最多删除 100 条记录")
    for rid in ids:
        if not isinstance(rid, str) or not _RECORD_ID_RE.match(rid):
            raise AIError("bad_id")
    if len(set(ids)) != len(ids):
        raise AIError("bad_request", "记录编号重复")

    with _uid_lock(uid):
        try:
            d = _uid_history_dir(uid, create=False)
        except AIError:
            d = None
        if not d:
            raise AIError("not_found")
        paths = {}
        for rid in ids:
            path = _record_path(d, rid)
            rec, status = _read_json_file(path, MAX_RECORD_BYTES + 65536)
            if status != "ok" or not isinstance(rec, dict):
                raise AIError("not_found")
            if rec.get("id") != rid or rec.get("uid") != uid:
                raise AIError("not_found")
            paths[rid] = path
        # 锁顺序固定（按 rid 排序）避免死锁；与 update_ai 的记录锁互斥
        locks = [_record_lock(uid, rid) for rid in sorted(ids)]
        for lk in locks:
            lk.acquire()
        try:
            # 两阶段删除：先把所有目标原子改名为同目录隐藏暂存名，全部成功后才
            # 真正 unlink；任一步 rename 失败则逆序恢复，保证「全有或全无」。
            # 暂存名既不以 24 位 hex id 结尾，也不会被 list/get 识别。
            staged = []
            try:
                for rid in sorted(ids):
                    src = paths[rid]
                    tmp = os.path.join(d, ".del-" + rid + "-" + secrets.token_hex(4))
                    os.rename(src, tmp)
                    staged.append((src, tmp))
            except OSError:
                for src, tmp in reversed(staged):
                    try:
                        os.rename(tmp, src)
                    except OSError:
                        pass
                raise AIError("delete_failed")
            for _src, tmp in staged:
                try:
                    os.unlink(tmp)
                except OSError:
                    # 已不可见；残留隐藏暂存文件不影响列表/详情，尽力清理即可
                    pass
            try:
                _fsync_dir(d)
            except Exception:  # noqa: BLE001
                pass
            return {"ok": True, "deleted": len(staged)}
        finally:
            for lk in reversed(locks):
                lk.release()


_AI_PATCH_KEYS = frozenset({
    "status", "narrative", "message", "attempts", "fallback_reason",
    "rejection_codes", "source", "provider", "usage", "latency_ms",
    "requested_at", "validator_version", "validated", "template_id",
    "raw_text", "updated_at", "chat", "followup_epoch",
})


def _validate_ai_patch(patch):
    """校验并返回规范化后的 ai patch（只允许白名单键）。"""
    out = {}
    for k, v in patch.items():
        if k == "attempt_count":
            k = "attempts"
        if k not in _AI_PATCH_KEYS:
            raise AIError("bad_request", "AI 状态字段不合法")
        if k == "status":
            if v not in AI_STATUSES:
                raise AIError("bad_request", "AI 状态不合法")
        elif k == "attempts":
            if isinstance(v, bool) or not isinstance(v, int) or v < 0 or v > 100000:
                raise AIError("bad_request")
        elif k == "message":
            if not isinstance(v, str) or len(v) > 2000:
                raise AIError("bad_request")
        elif k == "narrative":
            if v is not None and not isinstance(v, dict):
                raise AIError("bad_request")
        elif k == "fallback_reason":
            if v is not None and (not isinstance(v, str) or len(v) > 64):
                raise AIError("bad_request")
        elif k == "rejection_codes":
            if v is None:
                pass
            elif isinstance(v, (list, tuple)) and len(v) <= 20 and all(isinstance(x, str) and len(x) <= 64 for x in v):
                v = list(v)
            else:
                raise AIError("bad_request")
        elif k == "source":
            if v is not None and v not in ("own", "shared"):
                raise AIError("bad_request")
        elif k == "provider":
            if v is not None and not isinstance(v, dict):
                raise AIError("bad_request")
        elif k == "usage":
            if v is not None and not isinstance(v, dict):
                raise AIError("bad_request")
        elif k == "latency_ms":
            if v is not None and (isinstance(v, bool) or not isinstance(v, int) or v < 0 or v > 600000):
                raise AIError("bad_request")
        elif k in ("requested_at", "validator_version", "template_id"):
            if v is not None and not isinstance(v, str):
                raise AIError("bad_request")
            if isinstance(v, str) and len(v) > 80:
                raise AIError("bad_request")
        elif k == "raw_text":
            if v is not None and (not isinstance(v, str) or len(v) > 16000):
                raise AIError("bad_request")
        elif k == "validated":
            if v is not None and not isinstance(v, (dict, bool, list)):
                raise AIError("bad_request")
        elif k == "updated_at":
            # 由服务端自动写入，忽略调用方值
            continue
        elif k == "chat":
            # R12：追问对话（最多最近 12 条，仅 role/content，脱敏后随记录保存）
            if v is None:
                pass
            elif isinstance(v, (list, tuple)) and len(v) <= 12:
                clean = []
                for m in v:
                    if not isinstance(m, dict):
                        raise AIError("bad_request", "对话记录格式不正确")
                    role = m.get("role")
                    content = m.get("content")
                    if role not in ("user", "assistant"):
                        raise AIError("bad_request", "对话记录格式不正确")
                    if not isinstance(content, str) or not content or len(content) > 1200:
                        raise AIError("bad_request", "对话记录格式不正确")
                    clean.append({"role": role, "content": content})
                v = clean
            else:
                raise AIError("bad_request", "对话记录过多或格式不正确")
        elif k == "followup_epoch":
            # R17：六爻/奇门初读代际；每次初读 finish 由服务端原子自增，旧记录缺省 0
            if isinstance(v, bool) or not isinstance(v, int) or v < 0 or v > 1000000000:
                raise AIError("bad_request", "追问代际不合法")
        out[k] = v
    try:
        json.dumps(out, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        raise AIError("bad_request", "AI 状态无法保存")
    return out


def update_ai(uid, id, ai_patch):
    """更新记录的 ai 字段（服务端内部接口；仅服务端调，接受白名单字段）。"""
    uid = _check_uid(uid)
    if not isinstance(id, str) or not _RECORD_ID_RE.match(id):
        raise AIError("bad_id")
    if not isinstance(ai_patch, dict):
        raise AIError("bad_request", "AI 状态格式不正确")
    patch = _validate_ai_patch(ai_patch)
    with _record_lock(uid, id):
        try:
            d = _uid_history_dir(uid, create=False)
        except AIError:
            d = None
        if not d:
            raise AIError("not_found")
        path = _record_path(d, id)
        rec, status = _read_json_file(path, MAX_RECORD_BYTES + 65536)
        if status == "missing":
            raise AIError("not_found")
        if status != "ok" or not isinstance(rec, dict):
            raise AIError("state_corrupt")
        if rec.get("id") != id or rec.get("uid") != uid:
            raise AIError("not_found")
        ai = rec.get("ai") if isinstance(rec.get("ai"), dict) else {}
        ai = json.loads(json.dumps(ai, ensure_ascii=False))
        for k, v in patch.items():
            ai[k] = v
        ai.setdefault("status", "off")
        ai.setdefault("narrative", None)
        ai.setdefault("message", "")
        ai["attempts"] = _nonneg_int(ai.get("attempts"), 0)
        ai["updated_at"] = _now_iso()
        # 控制单条记录体积（raw_text 已限 16000，整体再兜底）
        rec["ai"] = ai
        try:
            text = json.dumps(rec, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError):
            raise AIError("bad_request", "AI 状态无法保存")
        if len(text.encode("utf-8")) > MAX_RECORD_BYTES:
            raise AIError("bad_request", "AI 状态数据过大，无法保存")
        _atomic_write_json(path, rec)
    return json.loads(json.dumps(rec, ensure_ascii=False))


def _followup_module():
    """延迟加载 R17 只读上下文/validator，避免 ai_core 顶层导入 divination_kit。"""
    try:
        from . import ai_divination_followup as mod  # type: ignore
    except Exception:
        import ai_divination_followup as mod  # type: ignore
    return mod


def _read_locked_record(uid, id):
    """在已持有 _record_lock 时读取并核对记录；返回 (path, rec)。"""
    try:
        d = _uid_history_dir(uid, create=False)
    except AIError:
        d = None
    if not d:
        raise AIError("not_found")
    path = _record_path(d, id)
    rec, status = _read_json_file(path, MAX_RECORD_BYTES + 65536)
    if status == "missing":
        raise AIError("not_found")
    if status != "ok" or not isinstance(rec, dict):
        raise AIError("state_corrupt")
    if rec.get("id") != id or rec.get("uid") != uid:
        raise AIError("not_found")
    return path, rec


def _write_locked_record(path, rec):
    try:
        text = json.dumps(rec, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        raise AIError("bad_request", "AI 状态无法保存")
    if len(text.encode("utf-8")) > MAX_RECORD_BYTES:
        raise AIError("bad_request", "AI 状态数据过大，无法保存")
    _atomic_write_json(path, rec)


def update_ai_for_new_reading(uid, id, ai_patch):
    """R17：六爻/奇门每次初读 finish 原子开新代际。

    在 ``_record_lock`` 内读取**当前** ai（不依赖调用方旧快照），把
    ``followup_epoch`` 自增 1、强制 ``chat=[]``，再合并本次初读结果字段并落盘。
    并发初读时后完成者基于前者的 epoch 再自增，不会丢代际；旧 chat 必然清空。
    plan/account 初读仍走 ``update_ai``，不受影响。
    """
    uid = _check_uid(uid)
    if not isinstance(id, str) or not _RECORD_ID_RE.match(id):
        raise AIError("bad_id")
    if not isinstance(ai_patch, dict):
        raise AIError("bad_request", "AI 状态格式不正确")
    patch = _validate_ai_patch(ai_patch)
    patch.pop("followup_epoch", None)
    with _record_lock(uid, id):
        path, rec = _read_locked_record(uid, id)
        ai = rec.get("ai") if isinstance(rec.get("ai"), dict) else {}
        ai = json.loads(json.dumps(ai, ensure_ascii=False))
        current = _nonneg_int(ai.get("followup_epoch"), 0)
        for k, v in patch.items():
            ai[k] = v
        ai["followup_epoch"] = current + 1
        ai["chat"] = []
        ai.setdefault("status", "off")
        ai.setdefault("narrative", None)
        ai.setdefault("message", "")
        ai["attempts"] = _nonneg_int(ai.get("attempts"), 0)
        ai["updated_at"] = _now_iso()
        rec["ai"] = ai
        _write_locked_record(path, rec)
    return json.loads(json.dumps(rec, ensure_ascii=False))


def append_followup_reply(uid, id, *, kind, expected_epoch, expected_chat,
                          question, reply):
    """R17：原子复核快照并追加六爻/奇门追问的一问一答。

    在 ``_record_lock`` 内重新读取记录并校验：仍存在、kind 一致、仍为有效
    已校验初读、epoch 未变、chat 快照完全一致。任一不满足抛
    ``AIError("ai_stale")`` 且不写盘；成功才追加 user/assistant 并保留最后 12 条。
    """
    uid = _check_uid(uid)
    if not isinstance(id, str) or not _RECORD_ID_RE.match(id):
        raise AIError("bad_id")
    mod = _followup_module()
    if kind not in mod.KINDS:
        raise AIError("bad_request", "不支持的解读类型")
    if isinstance(expected_epoch, bool) or not isinstance(expected_epoch, int) or expected_epoch < 0:
        raise AIError("bad_request", "追问代际不合法")
    if not isinstance(expected_chat, (list, tuple)):
        raise AIError("bad_request", "对话快照格式不正确")
    snap = mod.snapshot_chat(list(expected_chat))
    # 调用方快照必须本身就是干净的 role/content，避免比较口径漂移。
    if len(snap) != len(list(expected_chat)):
        raise AIError("bad_request", "对话快照格式不正确")
    if not isinstance(question, str) or not question or len(question) > 400:
        raise AIError("bad_request", "追问内容不合法")
    if not isinstance(reply, str) or not reply:
        raise AIError("bad_request", "追问回复不合法")
    with _record_lock(uid, id):
        path, rec = _read_locked_record(uid, id)
        if rec.get("kind") != kind or not mod.is_ready(rec):
            raise AIError("ai_stale", "本次解读已更新或已有新的追问，请刷新后再试")
        ai = rec.get("ai") if isinstance(rec.get("ai"), dict) else {}
        if mod.epoch_of(ai) != expected_epoch:
            raise AIError("ai_stale", "本次解读已更新或已有新的追问，请刷新后再试")
        current = mod.snapshot_chat(ai.get("chat"))
        if current != snap:
            raise AIError("ai_stale", "本次解读已更新或已有新的追问，请刷新后再试")
        candidate = current + [
            {"role": "user", "content": question},
            {"role": "assistant", "content": reply},
        ]
        candidate = candidate[-12:]
        clean = _validate_ai_patch({"chat": candidate})["chat"]
        ai = json.loads(json.dumps(ai, ensure_ascii=False))
        ai["chat"] = clean
        ai["updated_at"] = _now_iso()
        rec["ai"] = ai
        _write_locked_record(path, rec)
    return json.loads(json.dumps(rec, ensure_ascii=False))


def _normalize_ai_for_public(ai):
    """R16：把历史本地规则叙事归一为未成功，绝不把旧兜底内容返回前端。

    - narrative.source 为 local_fallback / local_template（无论旧 status 是
      ok、rejected、failed 还是 local_fallback）→ status=failed、narrative=None。
    - 旧 status=local_fallback 且没有 narrative → 同样归一为 failed。
    - 旧 status=off 且无 narrative → 保持 off。
    只作用于返回副本，不改写磁盘旧记录；保留 fallback_reason（机器码）与
    rejection_codes 供前端定位/兼容。
    """
    if not isinstance(ai, dict):
        return ai
    out = dict(ai)
    narr = out.get("narrative")
    source = narr.get("source") if isinstance(narr, dict) else None
    legacy_narr = source in LEGACY_LOCAL_SOURCES
    legacy_status = out.get("status") in LEGACY_LOCAL_STATUSES
    if not legacy_narr and not legacy_status:
        return out
    out["narrative"] = None
    out["validated"] = False
    out["message"] = LEGACY_LOCAL_MESSAGE
    out["status"] = "failed"
    if not out.get("fallback_reason"):
        out["fallback_reason"] = "local_narrative_removed"
    return out


def public_record(record):
    """返回可安全给前端的记录：去掉 uid 与 ai.raw_text，平铺 ai_status。"""
    if not isinstance(record, dict):
        return None
    try:
        out = json.loads(json.dumps(record, ensure_ascii=False, allow_nan=False))
    except (TypeError, ValueError):
        return None
    out.pop("uid", None)
    out.pop("owner_uid", None)
    ai = out.get("ai")
    if isinstance(ai, dict):
        ai.pop("raw_text", None)
        if not isinstance(ai.get("chat"), list):
            ai["chat"] = []
        epoch = ai.get("followup_epoch")
        if isinstance(epoch, bool) or not isinstance(epoch, int) or epoch < 0:
            ai["followup_epoch"] = 0
        ai = _normalize_ai_for_public(ai)
        out["ai"] = ai
        out["ai_status"] = ai.get("status", "off")
    else:
        out["ai_status"] = "off"
    # R18：六爻/奇门存量记录里每行重复的规则边界标签只在对外展示层清理；
    # 磁盘上的 artifact/display 与 canonical.professional 保持原样（不迁移）。
    if out.get("kind") in ("liuyao", "qimen"):
        art = out.get("artifact")
        if isinstance(art, dict) and isinstance(art.get("display"), dict):
            try:
                from . import divination_kit_adapter as _display_adapter
            except Exception:
                try:
                    import divination_kit_adapter as _display_adapter
                except Exception:
                    _display_adapter = None
            if _display_adapter is not None:
                art["display"] = _display_adapter.normalize_display_sections(art["display"])
    return out


def delete_identity_state(uid):
    """子账号删除时清理其 AI 状态（记录/设置/用量/测试限频）；主账号禁止。"""
    uid = _check_uid(uid)
    if uid == "primary":
        raise AIError("forbidden", "不能删除主账号的 AI 状态")
    with _uid_lock(uid):
        try:
            d = _uid_history_dir(uid, create=False)
        except AIError:
            d = None
        if d:
            root = os.path.realpath(_history_root())
            real = os.path.realpath(d)
            if real == root or not real.startswith(root + os.sep):
                raise AIError("bad_state")
            try:
                shutil.rmtree(d)
            except OSError:
                raise AIError("delete_failed")
    with _settings_lock():
        doc, corrupt = _load_settings()
        if not corrupt:
            changed = False
            if uid in doc["identities"]:
                del doc["identities"][uid]
                changed = True
            sp = doc.get("shared_policy")
            if isinstance(sp, dict) and isinstance(sp.get("per_sub"), dict) and uid in sp["per_sub"]:
                del sp["per_sub"][uid]
                changed = True
            if changed:
                _atomic_write_json(_settings_path(), doc)
    with _usage_lock():
        entries = _read_usage_entries()
        kept = [e for e in entries if e.get("uid") != uid and e.get("source_uid") != uid]
        if len(kept) != len(entries):
            text = "".join(
                json.dumps(e, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n"
                for e in kept
            )
            _atomic_write_text(_usage_path(), text)
    with _rate_lock():
        _TEST_HISTORY.pop(uid, None)
    return {"ok": True}


def share_children(conf):
    """主账号共享设置用：从 board conf 抽取子账号列表（无密码/scope/parent 等敏感字段）。"""
    out = []
    if not isinstance(conf, dict):
        return out
    users = conf.get("users")
    if not isinstance(users, list):
        return out
    seen = set()
    for u in users:
        if not isinstance(u, dict):
            continue
        uid = u.get("uid")
        if not isinstance(uid, str) or not _UID_RE.match(uid) or uid == "primary" or uid in seen:
            continue
        seen.add(uid)
        name = u.get("name")
        name = name if isinstance(name, str) else ""
        out.append({
            "uid": uid,
            "name": name[:80],
            "allow_primary_ai": u.get("allow_primary_ai") is True,
        })
    return out
