# -*- coding: utf-8 -*-
"""AI 解读 / 起卦 HTTP 集成层（v3.8.x, task-30）。

board.py 只做路由分发与演示模式（?demo= / qcd cookie / X-QC-Demo）兜底；
本模块负责：
  * 静态页：GET /ai、/ai.js、/ai.css、/api/ai/assets/liuyao-coin-{front,back}.png
    （/ai 未登录 → 302 /login；.js/.css 与铜钱图公开只读、不要求登录）
  * 设置：GET/POST /api/ai/settings、POST /api/ai/settings/test
  * 共享：GET/POST /api/ai/share（仅主账号）
  * 解读：POST /api/ai/interpret（plan/account 先诊断建记录；liuyao/qimen 读当前 uid 记录）
  * 历史：GET /api/ai/history、GET /api/ai/history/<id>[/card]、POST /api/ai/history/delete
  * 起卦：POST /api/divination/liuyao/cast、/api/divination/liuyao、/api/divination/qimen

安全约束：
  * 业务数据归属一律来自会话 ``me``（board 的 ``self._user()``）；请求体/路径里的
    uid 不接受（白名单校验会拒绝）。
  * 任何响应都不含 api_key、模型原始响应（raw_text）或内部 prompt。
  * 只读本地看板缓存（ai_diagnose 自己读取），不触发千川 API / 缓存刷新。
"""

import datetime
import json
import os
import re
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

AI_MODULES = ("plan", "account", "liuyao", "qimen")
_DIVINATION_KINDS = ("liuyao", "qimen")
_ID_RE = re.compile(r"^[0-9a-f]{24}$")
_MAX_BODY = 64 * 1024
_MAX_DELETE = 100
_JSON_CT = "application/json; charset=utf-8"

# 模型未配置 / 未真正调用 / 截断 / 盘面不完整时的固定安全文案（R16：不再有本地规则兜底）。
_EXTRA_MESSAGES = {
    "not_configured": "尚未配置模型 Key，未生成解读。请先到 AI 设置中配置后再试。",
    "primary_ai_not_configured": "主账号尚未配置可共享的模型 Key，未生成解读。请先到 AI 设置中配置后再试。",
    "own_config_incomplete": "当前身份的 AI 配置不完整，未生成解读。请先到 AI 设置中补全后再试。",
    "ai_not_ready": "请先生成一次 AI 诊断再追问",
    "divination_ai_not_ready": "请先生成一次有效的 AI 解读再追问",
    "module_disabled": "当前 AI 模块未开启，请先在 AI 设置中开启后再追问",
    "ai_stale": "本次解读已更新或已有新的追问，请刷新后再试",
    "http_401": "模型服务鉴权失败，本次未生成解读，请检查 API Key 后重试。",
    "http_402": "模型服务账户余额不足或已欠费，本次未生成解读，请检查账户后重试。",
    "http_403": "模型服务拒绝了本次请求（权限不足），本次未生成解读，请检查配置后重试。",
    "http_404": "模型服务地址或模型不存在，本次未生成解读，请检查配置。",
    "http_429": "模型服务繁忙（限流），本次未生成解读，请稍后再试。",
    "http_500": "模型服务返回错误，本次未生成解读，请稍后重试。",
    "truncated": "模型这次输出过长，没有完整返回，本次未生成解读。请重试。",
    "canonical_incomplete": "盘面数据不完整，未调用模型，本次未生成解读，请重新起盘后再试。",
    "timing_cast_failed": "择时排盘失败，本次未生成解读，请重试。",
    # 排盘引擎（divination_kit / Node 运行时）不可用时的固定中文文案。
    "engine_unavailable": "排盘引擎暂不可用（未找到可用的 Node.js 运行环境），请稍后重试或联系管理员",
    "engine_timeout": "排盘引擎响应超时，请稍后重试",
    "engine_failed": "排盘引擎执行失败，请稍后重试",
    "engine_bad_json": "排盘引擎返回的数据格式异常，请稍后重试",
}

_DEFAULT_MESSAGES = {
    "unauthorized": "请先登录",
    "not_found": "记录不存在，或无权查看",
    "bad_request": "请求参数不正确",
    "bad_json": "请求格式不正确",
    "unexpected_field": "请求包含未支持的字段",
    "payload_too_large": "请求内容过大",
    "forbidden": "无权执行该操作",
    "notice_required": "开启 AI 解读前，请先确认数据发送与费用告知",
    "data_unavailable": "看板数据暂不可用，请先刷新后再试",
    "quota_exceeded": "已达到今日 AI 调用次数上限",
    "token_limit_exceeded": "已达到今日 AI Token 用量上限",
    "rate_limited": "操作过于频繁，请稍后再试",
    "internal_error": "服务暂时不可用，请稍后再试",
}

# 模型输出未通过校验时的固定文案（不把模型原文/校验细节回给前端）。
# R16：不再声称「已改用本地规则摘要」；未通过校验就是未成功，narrative=None。
_REJECT_MESSAGES = {
    "schema": "模型输出未通过校验：格式不符合要求，本次未生成解读。请重试或重新起盘。",
    "invalid_json": "模型输出未通过校验：不是有效的 JSON，本次未生成解读。请重试或重新起盘。",
    "banned_phrase": "模型输出未通过校验：包含绝对化或承诺性表述，本次未生成解读。请重试或重新起盘。",
    "banned_term": "模型输出未通过校验：包含不允许的表述，本次未生成解读。请重试或重新起盘。",
    "unsupported_claim": "模型输出未通过校验：包含缺乏证据支持的结论，本次未生成解读。请重试或重新起盘。",
    "tone_mismatch": "模型输出未通过校验：倾向判断与规则盘面不一致，本次未生成解读。请重试或重新起盘。",
    "bad_evidence": "模型输出未通过校验：引用了不存在的证据，本次未生成解读。请重试或重新起盘。",
    "missing_conclusion": "模型输出未通过校验：未给出明确结论，本次未生成解读。请重试或重新起盘。",
    "output_guard": "模型输出未通过校验：包含日期、时间、联系方式或其他不允许的表述，本次未生成解读。请重试或重新起盘。",
    "auto_execute": "模型输出未通过校验：声称已自动执行操作或改写盘面记录，本次未生成解读。请重试或重新起盘。",
    "prompt_leak": "模型输出未通过校验：包含系统提示或凭证泄露风险，本次未生成解读。请重试或重新起盘。",
}
_REJECT_DEFAULT = "模型输出未通过校验，本次未生成解读。请重试或重新起盘。"

# 追问回复未通过校验时的固定文案（追问没有本地规则兜底，直接提示重试/重问）。
_FOLLOWUP_REJECT_MESSAGES = {
    "schema": "模型回复格式不符合要求，请稍后重试",
    "invalid_json": "模型回复格式不符合要求，请稍后重试",
    "banned_phrase": "模型回复包含绝对化或承诺性表述，请重新提问",
    "banned_term": "模型回复包含不允许的表述，请重新提问",
    "unsupported_claim": "模型回复包含快照外的数字或缺乏依据的结论，请重新提问",
    "tone_mismatch": "模型回复与当前诊断倾向不一致，请重新提问",
    "bad_evidence": "模型回复包含证据编号，请重新提问",
}
_FOLLOWUP_REJECT_DEFAULT = "模型回复未通过校验，请稍后重试"

_STATUS_BY_CODE = {
    "bad_request": 400,
    "bad_json": 400,
    "unexpected_field": 400,
    "bad_id": 400,
    "bad_uid": 400,
    "bad_datetime": 400,
    "invalid_lines": 400,
    "out_of_range": 400,
    "payload_too_large": 413,
    "forbidden": 403,
    "unauthorized": 401,
    "not_found": 404,
    "notice_required": 409,
    "data_unavailable": 409,
    "conflict": 409,
    "ai_not_ready": 409,
    "ai_stale": 409,
    "module_disabled": 409,
    "not_configured": 409,
    "primary_ai_not_configured": 409,
    "own_config_incomplete": 409,
    "quota_exceeded": 429,
    "token_limit_exceeded": 429,
    "rate_limited": 429,
    "state_corrupt": 500,
    "state_unavailable": 500,
    "save_failed": 500,
    "delete_failed": 500,
    "state_error": 500,
    "internal_error": 500,
    "engine_unavailable": 503,
    "engine_timeout": 503,
    "engine_failed": 503,
    "engine_bad_json": 503,
}


class _ApiError(Exception):
    """HTTP 层的可预期错误（status/code/message 全为安全常量）。"""

    def __init__(self, status, code, message):
        self.status = int(status)
        self.code = str(code or "error")
        self.message = str(message or "")
        super(_ApiError, self).__init__(self.message)


# --------------------------------------------------------------------------- #
# 基础工具
# --------------------------------------------------------------------------- #
def _now_iso():
    tz = datetime.timezone(datetime.timedelta(hours=8))
    return datetime.datetime.now(tz).isoformat(timespec="milliseconds")


def _board_conf():
    import board
    return board._conf()


def _uid_of(me):
    uid = me.get("uid") if isinstance(me, dict) else None
    if not isinstance(uid, str) or not uid:
        raise _ApiError(500, "internal_error", "会话信息不完整，请重新登录")
    return uid


def _is_primary(me):
    if not isinstance(me, dict):
        return False
    if me.get("primary") is True:
        return True
    return me.get("scope") is None and "primary" not in me


def _scope_list(me):
    """None 表示全部（主账号）；list[int] 表示子账号可见 adv 白名单。"""
    if not isinstance(me, dict):
        return []
    if me.get("primary") is True or me.get("scope") is None:
        return None
    out = []
    for x in (me.get("scope") or []):
        if isinstance(x, bool):
            continue
        try:
            out.append(int(x))
        except (TypeError, ValueError):
            continue
    return out


def _scope_allows(me, adv):
    scope = _scope_list(me)
    if scope is None:
        return True
    try:
        return int(adv) in scope
    except (TypeError, ValueError):
        return False


def _message_for(code, fallback=None):
    """把内部错误码映射成固定中文安全文案（不透传上游响应体）。"""
    code = code if isinstance(code, str) and code else "error"
    if code in _EXTRA_MESSAGES:
        return _EXTRA_MESSAGES[code]
    try:
        import ai_core
        err = ai_core.AIError(code)
        m = getattr(err, "message", "")
        if isinstance(m, str) and m and m != "AI 服务暂时不可用":
            return m
    except Exception:
        pass
    if code in _DEFAULT_MESSAGES:
        return _DEFAULT_MESSAGES[code]
    if isinstance(fallback, str) and fallback:
        return fallback
    if code.startswith("http_"):
        return "模型服务返回错误，请稍后重试"
    return "AI 服务暂时不可用，请稍后重试"


def _classify_exc(exc):
    """把任意业务异常（AIError / DiagnoseError / DivinationError / _ApiError）
    归一为 _ApiError；无法识别返回 None（由调用方按 500 兜底）。"""
    if isinstance(exc, _ApiError):
        return exc
    code = getattr(exc, "code", None)
    if isinstance(code, str) and code:
        status = _STATUS_BY_CODE.get(code)
        if status is None:
            status = 400
        msg = getattr(exc, "message", None)
        return _ApiError(status, code, _message_for(code, msg if isinstance(msg, str) else None))
    return None


# --------------------------------------------------------------------------- #
# 响应 / 读取请求
# --------------------------------------------------------------------------- #
def _json(h, status, obj):
    body = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    h._send(status, body, _JSON_CT)


def _fail(h, status, code, message):
    _json(h, status, {"ok": False, "error": {"code": code, "message": message}})


def _safe_fail(h, status, code, message):
    try:
        _fail(h, status, code, message)
    except Exception:
        pass


def _redirect(h, loc):
    h.send_response(302)
    h.send_header("Location", loc)
    h.send_header("Content-Length", "0")
    h.end_headers()


def _csrf_ok(h):
    """写路由 CSRF 校验：前端 ai.js 的所有非 GET 请求都会带 X-QC-CSRF: 1。

    与现有 SameSite=Lax cookie 叠加，跨站表单/无自定义头的请求拿不到该头 → 403。
    """
    try:
        v = h.headers.get("X-QC-CSRF")
    except Exception:
        return False
    return isinstance(v, str) and v.strip() == "1"


def _drain(h):
    """未登录/CSRF 校验失败的 POST 也把请求体读掉，避免 keep-alive 连接解析错位。"""
    try:
        n = int(h.headers.get("Content-Length") or 0)
    except Exception:
        return
    if 0 < n <= _MAX_BODY:
        try:
            h.rfile.read(n)
        except Exception:
            pass


def _read_json(h):
    try:
        n = int(h.headers.get("Content-Length") or 0)
    except Exception:
        raise _ApiError(400, "bad_request", "请求长度不正确")
    if n < 0:
        raise _ApiError(400, "bad_request", "请求长度不正确")
    if n > _MAX_BODY:
        raise _ApiError(413, "payload_too_large", "请求内容过大")
    try:
        raw = h.rfile.read(n) if n else b""
    except Exception:
        raise _ApiError(400, "bad_request", "请求体读取失败")
    if not raw:
        return {}
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise _ApiError(400, "bad_json", "请求格式不正确")
    try:
        obj = json.loads(text)
    except Exception:
        raise _ApiError(400, "bad_json", "请求格式不正确")
    if not isinstance(obj, dict):
        raise _ApiError(400, "bad_json", "请求参数不正确")
    return obj


def _check_fields(body, allowed):
    """白名单校验：请求体（或嵌套 target）只允许出现约定字段。"""
    extra = [k for k in body.keys() if k not in allowed]
    if extra:
        raise _ApiError(400, "unexpected_field", "请求包含未支持的字段")


def _parse_uint(v, default, lo, hi, what="分页参数"):
    if v is None or v == "":
        return default
    if isinstance(v, bool):
        raise _ApiError(400, "bad_request", what + "不正确")
    try:
        if isinstance(v, str):
            s = v.strip()
            if not s or (s[0] in "+-"):
                raise ValueError
            v = int(s)
        elif isinstance(v, int):
            pass
        else:
            raise ValueError
    except (TypeError, ValueError):
        raise _ApiError(400, "bad_request", what + "不正确")
    if v < lo or v > hi:
        raise _ApiError(400, "bad_request", what + "超出范围")
    return v


def _parse_target_id(v, what):
    if isinstance(v, bool) or v is None:
        raise _ApiError(400, "bad_request", "诊断目标参数不正确")
    if isinstance(v, int):
        n = v
    elif isinstance(v, str):
        s = v.strip()
        if not s.isdigit():
            raise _ApiError(400, "bad_request", "诊断目标参数不正确")
        n = int(s)
    else:
        raise _ApiError(400, "bad_request", "诊断目标参数不正确")
    if n <= 0:
        raise _ApiError(400, "bad_request", "诊断目标参数不正确")
    return n


# --------------------------------------------------------------------------- #
# 静态页
# --------------------------------------------------------------------------- #
# 六爻铜钱静态图：公开只读（与 /ai.js、/ai.css 同契约；未登录的 /ai 本身仍 302）。
# 演示态由 board.py 对 /api/ai/* 统一 404，这里不重复判断。
_COIN_ASSET_FILES = {
    "/api/ai/assets/liuyao-coin-front.png": "ai-coin-front.png",
    "/api/ai/assets/liuyao-coin-back.png": "ai-coin-back.png",
}


def _serve_static(h, path, me):
    import board
    web_dir = getattr(board, "WEB_DIR", None) or os.path.join(_HERE, "web")
    if path == "/ai":
        if me is None:
            _redirect(h, "/login")
            return
        fn, ctype = "ai.html", "text/html; charset=utf-8"
    elif path == "/ai.js":
        fn, ctype = "ai.js", "application/javascript; charset=utf-8"
    elif path in _COIN_ASSET_FILES:
        fn, ctype = _COIN_ASSET_FILES[path], "image/png"
    else:
        fn, ctype = "ai.css", "text/css; charset=utf-8"
    try:
        with open(os.path.join(web_dir, fn), "rb") as f:
            blob = f.read()
    except OSError:
        h._send(404, "AI 页面尚未就绪".encode("utf-8"), "text/plain; charset=utf-8")
        return
    h._send(200, blob, ctype)


# --------------------------------------------------------------------------- #
# 设置 / 共享
# --------------------------------------------------------------------------- #
def _user_public(me):
    return {"name": (me.get("name") if isinstance(me, dict) else "") or "",
            "uid": _uid_of(me),
            "is_primary": _is_primary(me)}


def _handle_settings_get(h, me):
    import ai_core as core
    uid = _uid_of(me)
    conf = _board_conf()
    inner = core.public_settings(uid, conf) or {}
    user = _user_public(me)
    children = []
    if user["is_primary"]:
        try:
            children = core.share_children(conf) or []
        except Exception:
            children = []
    out = {"ok": True, "settings": inner, "user": user, "children": children}
    if isinstance(inner.get("notice_version"), str):
        out["notice_version"] = inner["notice_version"]
    _json(h, 200, out)


def _handle_settings_post(h, me, body):
    import ai_core as core
    uid = _uid_of(me)
    res = core.save_settings(uid, body)
    if not isinstance(res, dict):
        res = {}
    try:
        # 与 GET 保持一致：带上 source / allow_primary_ai / usage，避免保存后前端丢失来源标记
        enriched = core.public_settings(uid, _board_conf())
        if isinstance(enriched, dict):
            res = enriched
    except Exception:
        pass
    _json(h, 200, {"ok": True, "settings": res})


def _handle_test_post(h, me, body):
    import ai_core as core
    _check_fields(body, set())
    uid = _uid_of(me)
    res = core.test_connection(uid)
    if not isinstance(res, dict):
        res = {"ok": False, "code": "invalid_response", "message": "测试连接返回异常"}
    ok = bool(res.get("ok"))
    out = {
        "ok": ok,
        "status": "passed" if ok else "failed",
        "code": res.get("code") if res.get("code") else ("ok" if ok else "failed"),
        "message": res.get("message") or ("连接成功" if ok else "连接失败"),
        "latency_ms": res.get("latency_ms"),
        "config_rev": res.get("config_rev"),
        "at": res.get("at"),
        "result": res,
    }
    _json(h, 200, out)


def _handle_share_get(h, me):
    if not _is_primary(me):
        raise _ApiError(403, "forbidden", "仅主账号可管理 AI 共享设置")
    import ai_core as core
    conf = _board_conf()
    children = core.share_children(conf) or []
    _json(h, 200, {"ok": True, "children": children})


def _handle_share_post(h, me, body):
    if not _is_primary(me):
        raise _ApiError(403, "forbidden", "仅主账号可管理 AI 共享设置")
    _check_fields(body, {"uid", "allow"})
    uid = body.get("uid")
    allow = body.get("allow")
    if not isinstance(uid, str) or not uid.strip():
        raise _ApiError(400, "bad_request", "缺少子账号 uid")
    uid = uid.strip()
    if not isinstance(allow, bool):
        raise _ApiError(400, "bad_request", "allow 必须为布尔值")
    if uid == "primary":
        raise _ApiError(400, "bad_request", "只能对子账号设置共享")
    import board
    conf = board._conf()
    users = conf.get("users") or []
    target = None
    for u in users:
        if isinstance(u, dict) and u.get("uid") == uid:
            target = u
            break
    if target is None:
        raise _ApiError(404, "not_found", "子账号不存在")
    target["allow_primary_ai"] = allow
    try:
        board._save_conf(conf)
    except Exception:
        raise _ApiError(500, "save_failed", "保存失败，请稍后再试")
    try:
        import ai_core as core
        children = core.share_children(conf) or []
    except Exception:
        children = []
    _json(h, 200, {"ok": True, "uid": uid, "allow": allow, "children": children})


# --------------------------------------------------------------------------- #
# 历史
# --------------------------------------------------------------------------- #
def _summary_scope_ok(me, summary):
    subj = summary.get("subject") if isinstance(summary, dict) else None
    if isinstance(subj, dict) and subj.get("adv") is not None:
        return _scope_allows(me, subj.get("adv"))
    return True


def _record_scope_ok(me, rec):
    subj = rec.get("subject") if isinstance(rec, dict) else None
    if isinstance(subj, dict) and subj.get("adv") is not None:
        return _scope_allows(me, subj.get("adv"))
    return True


def _handle_history_list(h, u, me):
    import ai_core as core
    uid = _uid_of(me)
    qs = _parse_qs(u.query)
    kind_raw = (qs.get("kind", [""])[0] or "").strip().lower()
    if kind_raw in ("", "all"):
        kind = None
    elif kind_raw in AI_MODULES:
        kind = kind_raw
    else:
        raise _ApiError(400, "bad_request", "记录类型不正确")
    limit = _parse_uint(qs.get("limit", [None])[0], 100, 1, 100, "limit ")
    offset = _parse_uint(qs.get("offset", [None])[0], 0, 0, 100000, "offset ")
    items = core.list_records(uid, kind) or []
    filtered = []
    for s in items:
        if not isinstance(s, dict):
            continue
        if not _summary_scope_ok(me, s):
            # 当前 scope 不再允许：只给脱敏占位，不带 question/title/subject
            placeholder = {"id": s.get("id"), "scope_revoked": True,
                           "created_at": s.get("created_at") or ""}
            if s.get("kind"):
                placeholder["kind"] = s.get("kind")
            filtered.append(placeholder)
        else:
            filtered.append(s)
    total = len(filtered)
    page = filtered[offset:offset + limit]
    has_more = (offset + len(page)) < total
    _json(h, 200, {"ok": True, "records": page, "has_more": has_more,
                   "total": total, "offset": offset, "limit": limit})


def _parse_qs(query):
    from urllib.parse import parse_qs
    return parse_qs(query or "", keep_blank_values=True)


def _card_of(pub):
    art = pub.get("artifact") if isinstance(pub.get("artifact"), dict) else {}
    disp = art.get("display") if isinstance(art.get("display"), dict) else {}
    canon = art.get("canonical") if isinstance(art.get("canonical"), dict) else {}
    ai = pub.get("ai") if isinstance(pub.get("ai"), dict) else {}
    status = pub.get("ai_status") or ai.get("status") or "off"
    narrative = ai.get("narrative") if status != "off" and isinstance(ai.get("narrative"), dict) else None
    return {
        "record_id": pub.get("id"),
        "kind": pub.get("kind"),
        "title": disp.get("title") or "",
        "tone": disp.get("tone") or canon.get("tone") or "",
        "tone_label": disp.get("tone_label") or canon.get("tone_label") or "",
        "display": disp,
        "ai_status": status,
        "narrative": narrative,
        "evidence": disp.get("evidence") or canon.get("evidence") or [],
        "disclaimer": disp.get("disclaimer") or "仅供复盘参考，不构成投放承诺。",
    }


def _handle_history_detail(h, me, path, card=False):
    import ai_core as core
    uid = _uid_of(me)
    rest = path[len("/api/ai/history/"):]
    rid = rest[:-5] if card else rest
    if not _ID_RE.match(rid or ""):
        raise _ApiError(404, "not_found", "记录不存在，或无权查看")
    rec = core.get_record(uid, rid)
    if rec is None or not _record_scope_ok(me, rec):
        raise _ApiError(404, "not_found", "记录不存在，或无权查看")
    pub = core.public_record(rec) or {}
    if card:
        _json(h, 200, {"ok": True, "card": _card_of(pub)})
        return
    _json(h, 200, {"ok": True, "record": pub,
                   "ai_status": pub.get("ai_status") or "off"})


def _handle_history_delete(h, me, body):
    _check_fields(body, {"ids"})
    ids = body.get("ids")
    if not isinstance(ids, list) or not ids:
        raise _ApiError(400, "bad_request", "缺少要删除的记录编号")
    if len(ids) > _MAX_DELETE:
        raise _ApiError(400, "bad_request", "一次最多删除 100 条记录")
    for x in ids:
        if not isinstance(x, str):
            raise _ApiError(400, "bad_id", "记录编号格式不正确")
    import ai_core as core
    uid = _uid_of(me)
    # 与详情一致：scope 已收回的记录不可查看，也按不存在处理（禁止凭 id 删除）
    for x in ids:
        if _ID_RE.match(x):
            rec0 = core.get_record(uid, x)
            if rec0 is not None and not _record_scope_ok(me, rec0):
                raise _ApiError(404, "not_found", "记录不存在，或无权查看")
    res = core.delete_records(uid, ids)
    deleted = res.get("deleted") if isinstance(res, dict) else None
    if not isinstance(deleted, int):
        deleted = len(ids)
    _json(h, 200, {"ok": True, "deleted": deleted})


# --------------------------------------------------------------------------- #
# 起卦（六爻 / 奇门）
# --------------------------------------------------------------------------- #
# 起卦上下文（context）严格白名单：plan 只接受 module + adv + ad_id；
# account 接受 module + adv，并可选绑定直播间（room_id/day/show_id/ctx_name）。
# 不存账户/计划名字等客户端文本；subject 只写整数 adv / ad_id，以及绑定直播间的
# 追溯字段（ctx_name 仅用于展示，不进入 artifact / AI prompt）。
_CONTEXT_FIELDS = {
    "plan": ("module", "adv", "ad_id"),
    "account": ("module", "adv", "room_id", "day", "show_id", "ctx_name"),
}
# 上下文 id 上界：千川 adv/ad_id 远小于 2**63-1；拦住超长数字串/巨大整数（3.9 与
# 3.11+ 对超长 int 字符串行为不同，这里统一返回 400，不落到 500 或建出异常记录）。
_MAX_CONTEXT_ID = 2 ** 63 - 1


def _context_id(ctx, key):
    """context 内的正整数 id：纯数字字符串或正整数，复用 _parse_target_id。"""
    if key not in ctx:
        raise _ApiError(400, "bad_request", "起卦上下文缺少 " + key)
    try:
        n = _parse_target_id(ctx.get(key), key)
    except _ApiError:
        raise _ApiError(400, "bad_request", "起卦上下文参数不正确")
    except (TypeError, ValueError):
        # 超长数字字符串等导致的转换失败也按 400 处理，不落到 500。
        raise _ApiError(400, "bad_request", "起卦上下文参数不正确")
    if n > _MAX_CONTEXT_ID:
        raise _ApiError(400, "bad_request", "起卦上下文参数不正确")
    return n


def _divination_subject(me, body):
    """解析起卦请求的可选 context，返回要写入记录的 subject 或 None。

    * 缺省 / None：返回 None（保持旧行为，subject 仍为 None）。
    * account 可带 room_id 绑定单场直播；day/show_id/ctx_name 仅在带 room_id 时
      允许（只带这些 room 字段而不带 room_id → 400，不静默丢字段）。
    * 先完成白名单与 id 校验（非法 → 400），再做 scope 校验
      （不可见 → 404 "起卦上下文不可用"）；此函数在 compute 之前调用，
      因此任何失败都不会计算盘面或创建记录。
    """
    if "context" not in body or body.get("context") is None:
        return None
    ctx = body.get("context")
    if not isinstance(ctx, dict):
        raise _ApiError(400, "bad_request", "起卦上下文格式不正确")
    module = ctx.get("module")
    if not isinstance(module, str) or module not in _CONTEXT_FIELDS:
        raise _ApiError(400, "bad_request", "起卦上下文模块不正确")
    _check_fields(ctx, set(_CONTEXT_FIELDS[module]))
    adv = _context_id(ctx, "adv")
    if module == "plan":
        ad_id = _context_id(ctx, "ad_id")
        room_id = None
        day = ""
        show_id = ""
        ctx_name = ""
    else:
        ad_id = None
        room_raw = ctx.get("room_id")
        if room_raw is None or room_raw == "":
            # room_id 缺失/空：保持旧行为 subject 只有 {adv}；但给了任何 room 字段
            # 却不带 room_id 时明确 400，不静默丢弃。
            if any(k in ctx for k in ("day", "show_id", "ctx_name")):
                raise _ApiError(400, "bad_request", "起卦上下文参数不正确")
            room_id = None
            day = ""
            show_id = ""
            ctx_name = ""
        else:
            room_id = _context_id(ctx, "room_id")
            day = _parse_target_day(ctx.get("day"))
            show_id = _parse_target_show_id(ctx.get("show_id"))
            ctx_name = _parse_ctx_name(ctx.get("ctx_name"))
    if not _scope_allows(me, adv):
        raise _ApiError(404, "not_found", "起卦上下文不可用")
    subject = {"adv": adv}
    if module == "plan":
        subject["ad_id"] = ad_id
    elif room_id is not None:
        # 与 diagnose_room 写入的 subject 类型/字段保持一致：room_id 为整数，
        # day/show_id 为字符串（可空），ctx_name 仅在非空时写入。
        subject["room_id"] = room_id
        subject["day"] = day
        subject["show_id"] = show_id
        if ctx_name:
            subject["ctx_name"] = ctx_name
    return subject


def _new_divination_record(h, me, kind, artifact, subject=None):
    import ai_core as core
    uid = _uid_of(me)
    rec = core.new_record(uid, kind, artifact, subject=subject)
    pub = core.public_record(rec) or {}
    _json(h, 200, {"ok": True, "record": pub})


def _handle_cast(h, body):
    _check_fields(body, {"count"})
    import divination_kit_adapter as divination_adapter
    count = body.get("count", 1)
    if isinstance(count, bool) or not isinstance(count, int) or count not in (1, 6):
        raise _ApiError(400, "bad_request", "count 仅支持 1 或 6")
    lines = divination_adapter.cast_coins(count)
    _json(h, 200, {"ok": True, "lines": lines, "count": count})


def _question_of(body):
    q = body.get("question")
    if not isinstance(q, str):
        raise _ApiError(400, "bad_request", "请输入想问的问题")
    return q


def _handle_liuyao(h, me, body):
    _check_fields(body, {"question", "method", "lines", "context"})
    # 先校验 context（含 scope）再 compute：越权/非法都不计算盘面、不建记录。
    subject = _divination_subject(me, body)
    q = _question_of(body)
    method = body.get("method", "auto")
    if method is None:
        method = "auto"
    if not isinstance(method, str):
        raise _ApiError(400, "bad_request", "method 仅支持 auto/manual")
    method = method.strip().lower()
    # 前端「逐爻摇卦」用 method="step" 并传满 6 爻，语义等同 manual。
    if method == "step":
        method = "manual"
    if method not in ("auto", "manual"):
        raise _ApiError(400, "bad_request", "method 仅支持 auto/manual")
    lines = body.get("lines") if "lines" in body else None
    if lines is not None and not isinstance(lines, list):
        raise _ApiError(400, "bad_request", "lines 格式不正确")
    import divination_kit_adapter as divination_adapter
    artifact = divination_adapter.compute_liuyao(q, lines=lines, method=method)
    _new_divination_record(h, me, "liuyao", artifact, subject=subject)


def _handle_qimen(h, me, body):
    # ju_method：省略/null=默认拆补法；仅接受 chai_bu / zhi_run / mao_shan
    # （类型/枚举在路由层先校验并给可读中文 400；adapter 排盘前还会再校验一次兜底）。
    _check_fields(body, {"question", "local_datetime", "ju_method", "context"})
    subject = _divination_subject(me, body)
    q = _question_of(body)
    ldt = body.get("local_datetime")
    if ldt is not None and not isinstance(ldt, str):
        raise _ApiError(400, "bad_request", "local_datetime 格式不正确")
    ju_method = body.get("ju_method")
    if ju_method is not None and (
            not isinstance(ju_method, str)
            or ju_method not in ("chai_bu", "zhi_run", "mao_shan")):
        raise _ApiError(400, "bad_request",
                        "ju_method 仅支持 chai_bu（拆补法）、zhi_run（置闰法）、mao_shan（茅山法），或省略使用默认拆补法")
    import divination_kit_adapter as divination_adapter
    kwargs = {}
    if isinstance(ldt, str) and ldt.strip():
        kwargs["local_datetime"] = ldt.strip()
    if ju_method is not None:
        kwargs["ju_method"] = ju_method
    artifact = divination_adapter.compute_qimen(q, **kwargs)
    _new_divination_record(h, me, "qimen", artifact, subject=subject)


# --------------------------------------------------------------------------- #
# AI 解读
# --------------------------------------------------------------------------- #
def _base_patch(prev):
    prev = prev if isinstance(prev, dict) else {}
    pa = prev.get("attempts")
    if isinstance(pa, bool) or not isinstance(pa, int) or pa < 0:
        pa = 0
    return {
        "attempts": min(pa, 100000),
        "latency_ms": None,
        "usage": None,
        "source": None,
        "provider": None,
        "fallback_reason": None,
        "rejection_codes": None,
        "message": "",
        "validated": False,
    }


def _provider_of(resolved):
    if not isinstance(resolved, dict):
        return None
    if resolved.get("source") not in ("own", "shared"):
        return None
    label = resolved.get("provider")
    if not isinstance(label, str) or not label:
        label = "custom"
    host = resolved.get("host")
    model = resolved.get("model")
    return {"label": label,
            "host": host if isinstance(host, str) else "",
            "model": model if isinstance(model, str) else ""}


def _sum_usage(total, usage):
    """累计多次真实模型调用的 usage（逐次调用仍由 ai_core 各自入账）。"""
    if not isinstance(usage, dict):
        return total
    if not isinstance(total, dict):
        return dict(usage)
    out = dict(total)
    for k, v in usage.items():
        if k == "estimated":
            out["estimated"] = bool(out.get("estimated")) or bool(v)
        elif isinstance(v, bool):
            continue
        elif isinstance(v, (int, float)):
            prev = out.get(k)
            if isinstance(prev, bool) or not isinstance(prev, (int, float)):
                prev = 0
            out[k] = prev + v
        elif k not in out:
            out[k] = v
    return out


def _sum_latency(total, latency):
    """累计多次真实调用的耗时（毫秒，按记录字段上限封顶）。"""
    if isinstance(latency, bool) or not isinstance(latency, int) or latency < 0:
        return total
    if total is None:
        return min(latency, 600000)
    return min(total + latency, 600000)


def _run_ai(core, diag, me, rec, conf):
    """对一条已有记录尝试一次 AI 解读；总是返回更新后的记录（不抛模型异常）。

    截断时内部最多自动重试一次（总调用 ≤ 2）；两次调用分别由 ai_core 记账，
    attempts / usage / latency_ms 在记录里累计，不丢失第一次调用的消耗。
    """
    uid = _uid_of(me)
    module = rec.get("kind")
    rec_id = rec.get("id")
    prev = rec.get("ai") if isinstance(rec.get("ai"), dict) else {}
    base = _base_patch(prev)
    req_at = _now_iso()

    try:
        resolved = core.resolve_credentials(uid, conf) or {}
    except Exception:
        resolved = {}
    if not isinstance(resolved, dict):
        resolved = {}
    source = resolved.get("source") if resolved.get("source") in ("own", "shared") else None
    provider = _provider_of(resolved)
    configured = resolved.get("configured") is True

    def finish(status, patch):
        p = dict(base)
        p.update(patch)
        p["status"] = status
        p["requested_at"] = req_at
        p.setdefault("narrative", None)
        p.setdefault("fallback_reason", None)
        p.setdefault("rejection_codes", None)
        p.setdefault("message", "")
        p.setdefault("validated", False)
        if module in _DIVINATION_KINDS:
            # R17：六爻/奇门每次初读 finish（ok/rejected/failed/未配置/构造失败）
            # 都是一个新代际：原子自增 followup_epoch、清空旧追问 chat。
            return core.update_ai_for_new_reading(uid, rec_id, p)
        return core.update_ai(uid, rec_id, p)

    # 1) 未配置完整 → 不调用模型；R16 起未成功就是 failed，不生成本地规则叙事
    if not configured:
        reason = resolved.get("reason")
        if reason not in ("not_configured", "primary_ai_not_configured",
                          "own_config_incomplete", "state_corrupt"):
            reason = "not_configured"
        if reason == "state_corrupt":
            msg = "AI 配置读取失败，本次未生成解读。请重新保存配置后重试。"
        elif reason == "primary_ai_not_configured":
            msg = _EXTRA_MESSAGES["primary_ai_not_configured"]
        elif reason == "own_config_incomplete":
            msg = _EXTRA_MESSAGES["own_config_incomplete"]
        else:
            msg = _EXTRA_MESSAGES["not_configured"]
        return finish("failed", {
            "source": source, "provider": provider,
            "fallback_reason": reason, "message": msg,
            "narrative": None,
        })

    # 2) 构造 messages（本地盘面不完整 → 不调用模型）
    #    R15：六爻/奇门改用 divination_kit 交接包 prompt（脱敏盘面 + 本地草稿）；
    #    计划/账户仍用 data 诊断 prompt（已要求首句先给明确结论）。
    kit_ctx = None
    try:
        if module in ("liuyao", "qimen"):
            import divination_kit_adapter as divination_adapter
            # 六爻/奇门初读：prompt 允许按盘面直断；校验只关闭语气/承诺禁词，
            # 反编造（日期/百分比/盘外术语/HTML/联系方式等）仍由 kit validator 执行。
            kit_ctx = divination_adapter.kit_ai_bundle(rec, direct=True)
            if not isinstance(kit_ctx, dict):
                raise ValueError("empty kit context")
            messages = kit_ctx.get("messages")
        else:
            messages = diag.build_messages(rec)
        if not isinstance(messages, (list, tuple)) or not messages:
            raise ValueError("empty messages")
        messages = list(messages)
    except Exception as exc:
        # 择时 24 个时辰模板任一排盘失败：明确告诉用户择时排盘失败，不调用模型、不出本地内容。
        if getattr(exc, "code", None) == "timing_cast_failed":
            return finish("failed", {
                "source": source, "provider": provider,
                "fallback_reason": "timing_cast_failed",
                "message": _EXTRA_MESSAGES["timing_cast_failed"],
                "narrative": None,
            })
        return finish("failed", {
            "source": source, "provider": provider,
            "fallback_reason": "canonical_incomplete",
            "message": _EXTRA_MESSAGES["canonical_incomplete"],
            "narrative": None,
        })

    # 3) 调用模型（ai_core 内部处理配额、记账、脱敏错误）
    #    * 自有 Key：首次请求即把单次输出上限提到 MAX_OUTPUT_TOKENS（16384），
    #      避免默认 2048 触发截断；只改本次请求的配置副本，不回写已保存设置、
    #      不打印/泄露 Key。
    #    * 超时：择时解读要在 prompt 里放初筛候选时辰摘要，单次可能超过 60s；本次
    #      请求副本取 max(已保存超时, 120s)（上限 120s，仍由 ai_core 校验/bound），
    #      不回写用户设置。
    #    * 仅 code == "truncated" 自动重试一次，第二次仍用 16384；总调用 ≤ 2。
    #      无输出 / 其它错误 / 校验 rejected 都不重试。
    base_cfg = resolved.get("config") if isinstance(resolved.get("config"), dict) else {}
    attempts = base["attempts"]
    latency = None
    usage = None
    any_attempted = False
    res = None
    for call_idx in range(2):
        cfg = dict(base_cfg)
        if call_idx > 0:
            cfg["max_output_tokens"] = core.MAX_OUTPUT_TOKENS
        elif source == "own":
            cur = cfg.get("max_output_tokens")
            if isinstance(cur, bool) or not isinstance(cur, int) or cur < core.MAX_OUTPUT_TOKENS:
                cfg["max_output_tokens"] = core.MAX_OUTPUT_TOKENS
        # 本次请求副本超时：至少 120s（含择时 24 盘 prompt 与重试），不回写设置。
        # 必须写 int：ai_core._merge_identity 只接受 int 的 timeout_sec，写 float 会被
        # 忽略并回退默认 30s（线上曾因此约 30s 超时）。
        saved_timeout = cfg.get("timeout_sec")
        if isinstance(saved_timeout, bool) or not isinstance(saved_timeout, (int, float)):
            saved_timeout = 0
        cfg["timeout_sec"] = int(min(
            max(float(saved_timeout), float(core.MAX_TIMEOUT_SEC)),
            float(core.MAX_TIMEOUT_SEC)))
        try:
            res = core.invoke_model(uid, resolved.get("source_uid") or uid, module,
                                    cfg, messages)
        except Exception as exc:
            code = getattr(exc, "code", None)
            if not isinstance(code, str) or not code:
                code = "model_error"
            # truncated 必然发生在收到模型响应之后；即使异常对象没带 attempted 也按真实调用计。
            attempted = bool(getattr(exc, "attempted", False)) or code == "truncated"
            add = getattr(exc, "attempts", None)
            if isinstance(add, bool) or not isinstance(add, int) or add < 0:
                add = 1 if attempted else 0
            if attempted and add:
                any_attempted = True
            attempts = min(attempts + add, 100000)
            if attempted or add:
                latency = _sum_latency(latency, getattr(exc, "latency_ms", None))
                usage = _sum_usage(usage, getattr(exc, "usage", None))
            # 仅截断自动重试一次；第二次仍截断则按失败返回，不再循环。
            if code == "truncated" and call_idx == 0:
                continue
            msg = _message_for(code)
            # 所有模型失败（含未真正调用/限流/配额/超时/截断）统一 failed + 安全原因，
            # 不生成本地叙事；文案里明确「未生成解读」。
            if "未生成解读" not in msg:
                msg = msg.rstrip("。") + "，本次未生成解读。"
            patch = {
                "attempts": attempts,
                "latency_ms": latency,
                "usage": usage,
                "source": source, "provider": provider,
                "message": msg,
                "narrative": None,
                "fallback_reason": code,
            }
            return finish("failed", patch)
        # 成功：累计本次调用的 attempts / 耗时 / usage 后交给校验。
        add = res.get("attempts") if isinstance(res, dict) else None
        if isinstance(add, bool) or not isinstance(add, int) or add < 0:
            add = 1
        attempts = min(attempts + add, 100000)
        latency = _sum_latency(latency, res.get("latency_ms") if isinstance(res, dict) else None)
        usage = _sum_usage(usage, res.get("usage") if isinstance(res, dict) else None)
        any_attempted = True
        break

    # 4) 校验模型输出
    text = res.get("text") if isinstance(res, dict) else None
    ok = False
    narrative = None
    code = "schema"
    if isinstance(text, str):
        try:
            if kit_ctx is not None:
                import divination_kit_adapter as divination_adapter
                result = divination_adapter.kit_validate(
                    rec, text, kit_ctx.get("payload"), content_mode="relaxed")
            else:
                result = diag.validate_narrative(rec, text)
            if isinstance(result, tuple) and len(result) >= 3:
                ok, narrative, code = result[0], result[1], result[2]
        except Exception:
            ok, narrative, code = False, None, "schema"
    if ok and isinstance(narrative, dict):
        narr = dict(narrative)
        narr["source"] = "ai_validated"
        return finish("ok", {
            "validated": True, "narrative": narr, "message": "",
            "attempts": attempts,
            "latency_ms": latency,
            "usage": usage,
            "source": source, "provider": provider,
            "fallback_reason": None, "rejection_codes": None,
        })
    rej = code if isinstance(code, str) and code else "schema"
    return finish("rejected", {
        "validated": False, "narrative": None,
        "message": _REJECT_MESSAGES.get(rej, _REJECT_DEFAULT),
        "attempts": attempts,
        "latency_ms": latency,
        "usage": usage,
        "source": source, "provider": provider,
        "fallback_reason": rej, "rejection_codes": [rej],
    })


def _ensure_ai(h, me, core, diag, rec, module):
    """模块开启才调用模型；关闭时不动记录（不花钱）。"""
    uid = _uid_of(me)
    try:
        enabled = core.module_enabled(uid, module)
    except Exception:
        enabled = False
    if not enabled:
        return rec
    conf = _board_conf()
    return _run_ai(core, diag, me, rec, conf)


def _interpret_payload(core, rec):
    pub = core.public_record(rec) or {}
    ai = pub.get("ai") if isinstance(pub.get("ai"), dict) else {}
    status = pub.get("ai_status") or ai.get("status") or "off"
    return {"ok": True, "record_id": pub.get("id"), "ai_status": status,
            "ai": ai, "record": pub}


_ROOM_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _parse_target_day(v):
    """直播目标日期：可选 YYYY-MM-DD（空/缺省 → ""）。"""
    if v is None or v == "":
        return ""
    if not isinstance(v, str) or not _ROOM_DAY_RE.match(v.strip()):
        raise _ApiError(400, "bad_request", "直播日期格式不正确")
    s = v.strip()
    try:
        datetime.datetime.strptime(s, "%Y-%m-%d")
    except ValueError:
        raise _ApiError(400, "bad_request", "直播日期格式不正确")
    return s


def _parse_target_show_id(v):
    """直播间 show_id：保留字符串（防长 ID 丢精度），只接受数字 1..32 位。"""
    if v is None or v == "":
        return ""
    if isinstance(v, bool):
        raise _ApiError(400, "bad_request", "直播间参数不正确")
    if isinstance(v, int):
        s = str(v)
    elif isinstance(v, str):
        s = v.strip()
    else:
        raise _ApiError(400, "bad_request", "直播间参数不正确")
    if not s.isdigit() or len(s) > 32:
        raise _ApiError(400, "bad_request", "直播间参数不正确")
    return s


def _parse_ctx_name(v):
    """直播间标题：仅用于记录展示，不参与诊断；压平空白并限制 60 字。"""
    if v is None or v == "":
        return ""
    if not isinstance(v, str):
        raise _ApiError(400, "bad_request", "直播间参数不正确")
    return " ".join(v.split())[:60]


def _handle_interpret(h, me, body):
    import ai_core as core
    import ai_diagnose as diag
    uid = _uid_of(me)
    module = body.get("module")
    if module not in AI_MODULES:
        raise _ApiError(400, "bad_request", "未知的解读模块")

    if module in _DIVINATION_KINDS:
        _check_fields(body, {"module", "artifact_id"})
        rid = body.get("artifact_id")
        if not isinstance(rid, str) or not rid:
            raise _ApiError(400, "bad_request", "缺少记录编号")
        rec = core.get_record(uid, rid)
        if rec is None or rec.get("kind") != module:
            raise _ApiError(404, "not_found", "记录不存在，或无权查看")
        rec = _ensure_ai(h, me, core, diag, rec, module)
        _json(h, 200, _interpret_payload(core, rec))
        return

    # plan / account：先按当前 scope 诊断并新建记录（关闭 AI 也留本地规则记录）
    _check_fields(body, {"module", "target"})
    target = body.get("target")
    if not isinstance(target, dict):
        raise _ApiError(400, "bad_request", "缺少诊断目标")
    if module == "plan":
        _check_fields(target, {"adv", "ad_id"})
        adv = _parse_target_id(target.get("adv"), "adv")
        ad_id = _parse_target_id(target.get("ad_id"), "ad_id")
        room_id = None
        day = ""
        show_id = ""
        ctx_name = ""
    else:
        _check_fields(target, {"adv", "room_id", "day", "show_id", "ctx_name"})
        adv = _parse_target_id(target.get("adv"), "adv")
        ad_id = None
        room_raw = target.get("room_id")
        if room_raw is None or room_raw == "":
            room_id = None
        else:
            room_id = _parse_target_id(room_raw, "room_id")
        day = _parse_target_day(target.get("day"))
        show_id = _parse_target_show_id(target.get("show_id"))
        ctx_name = _parse_ctx_name(target.get("ctx_name"))
    if not _scope_allows(me, adv):
        raise _ApiError(404, "not_found", "记录不存在，或无权查看")
    try:
        if module == "plan":
            artifact = diag.diagnose_plan(me, adv, ad_id, enrich=True)
        elif room_id is not None:
            try:
                artifact = diag.diagnose_room(me, adv, room_id, day=day, show_id=show_id)
            except Exception as exc:
                if getattr(exc, "code", None) == "data_unavailable":
                    raise _ApiError(409, "data_unavailable", "直播数据暂时读取失败，请稍后再试")
                raise
        else:
            artifact = diag.diagnose_account(me, adv)
    except _ApiError:
        raise
    except Exception as exc:
        if getattr(exc, "code", None) in ("not_found", "forbidden"):
            raise _ApiError(404, "not_found", "记录不存在，或无权查看")
        raise
    if not isinstance(artifact, dict):
        raise _ApiError(500, "internal_error", "诊断结果生成失败，请稍后再试")
    subject = {"adv": adv}
    if module == "plan":
        subject["ad_id"] = ad_id
    elif room_id is not None:
        subject["room_id"] = room_id
        subject["day"] = day
        subject["show_id"] = show_id
        if ctx_name:
            subject["ctx_name"] = ctx_name
    rec = core.new_record(uid, module, artifact, subject=subject)
    rec = _ensure_ai(h, me, core, diag, rec, module)
    _json(h, 200, _interpret_payload(core, rec))


def _followup_fail(code, message=None):
    """追问失败：统一 {ok:false,error:{code,message}}（由 handle_post 统一输出）。"""
    status = _STATUS_BY_CODE.get(code)
    if status is None:
        if isinstance(code, str) and code.startswith("http_"):
            status = 502
        else:
            status = 502
    return _ApiError(status, code, message or _message_for(code))


def _followup_upstream_error(code, configured_reason=None):
    """把模型调用异常码映射为追问错误（安全中文文案，不含上游明文）。"""
    if code in ("not_configured", "primary_ai_not_configured", "own_config_incomplete",
                "state_corrupt", "state_unavailable", "quota_exceeded",
                "token_limit_exceeded", "rate_limited", "unauthorized", "forbidden"):
        return _followup_fail(code)
    if code == "truncated":
        return _ApiError(502, "truncated", _message_for("truncated", "模型回复过长被截断，请稍后重试"))
    return _ApiError(502, code if isinstance(code, str) and code else "model_error",
                     _message_for(code, "AI 服务暂时不可用，请稍后重试"))


def _run_followup(core, diag, me, rec, question, chat_hist, conf):
    """对已就绪的 plan/account 记录追问一次；返回 (reply, chat) 或抛 _ApiError。"""
    uid = _uid_of(me)
    module = rec.get("kind")
    try:
        resolved = core.resolve_credentials(uid, conf) or {}
    except Exception:
        resolved = {}
    if not isinstance(resolved, dict):
        resolved = {}
    if resolved.get("configured") is not True:
        reason = resolved.get("reason")
        if reason not in ("not_configured", "primary_ai_not_configured",
                          "own_config_incomplete", "state_corrupt"):
            reason = "not_configured"
        raise _followup_upstream_error(reason)
    try:
        messages = diag.build_followup_messages(rec, question, chat=chat_hist)
        if not isinstance(messages, (list, tuple)) or not messages:
            raise ValueError("empty messages")
        messages = list(messages)
    except Exception:
        raise _ApiError(409, "ai_not_ready", "当前诊断记录不完整，请重新生成 AI 诊断后再追问")

    source = resolved.get("source") if resolved.get("source") in ("own", "shared") else None
    base_cfg = resolved.get("config") if isinstance(resolved.get("config"), dict) else {}
    source_uid = resolved.get("source_uid") or uid
    res = None
    for call_idx in range(2):
        cfg = dict(base_cfg)
        if call_idx > 0:
            cfg["max_output_tokens"] = core.MAX_OUTPUT_TOKENS
        elif source == "own":
            cur = cfg.get("max_output_tokens")
            if isinstance(cur, bool) or not isinstance(cur, int) or cur < core.MAX_OUTPUT_TOKENS:
                cfg["max_output_tokens"] = core.MAX_OUTPUT_TOKENS
        # 本次请求副本超时：至少 120s（含择时 24 盘 prompt 与重试），不回写设置。
        # 必须写 int：ai_core._merge_identity 只接受 int 的 timeout_sec，写 float 会被
        # 忽略并回退默认 30s（线上曾因此约 30s 超时）。
        saved_timeout = cfg.get("timeout_sec")
        if isinstance(saved_timeout, bool) or not isinstance(saved_timeout, (int, float)):
            saved_timeout = 0
        cfg["timeout_sec"] = int(min(
            max(float(saved_timeout), float(core.MAX_TIMEOUT_SEC)),
            float(core.MAX_TIMEOUT_SEC)))
        try:
            res = core.invoke_model(uid, source_uid, module, cfg, messages)
        except Exception as exc:
            code = getattr(exc, "code", None)
            if not isinstance(code, str) or not code:
                code = "model_error"
            if code == "truncated" and call_idx == 0:
                continue
            raise _followup_upstream_error(code)
        break

    raw = res.get("text") if isinstance(res, dict) else None
    ok, text, code = False, None, "schema"
    if isinstance(raw, str):
        try:
            out = diag.validate_followup(rec, raw, question=question, chat=chat_hist)
            if isinstance(out, tuple) and len(out) >= 3:
                ok, text, code = out[0], out[1], out[2]
        except Exception:
            ok, text, code = False, None, "schema"
    if not ok or not isinstance(text, str) or not text.strip():
        rej = code if isinstance(code, str) and code else "schema"
        raise _ApiError(502, rej,
                        _FOLLOWUP_REJECT_MESSAGES.get(rej, _FOLLOWUP_REJECT_DEFAULT))
    reply = text.strip()
    new_chat = list(chat_hist) + [
        {"role": "user", "content": question},
        {"role": "assistant", "content": reply},
    ]
    new_chat = new_chat[-12:]
    return reply, new_chat


def _handle_followup(h, me, body):
    _check_fields(body, {"record_id", "message"})
    rid = body.get("record_id")
    if not isinstance(rid, str) or not rid.strip():
        raise _ApiError(400, "bad_request", "缺少记录编号")
    rid = rid.strip()
    if not _ID_RE.match(rid):
        raise _ApiError(404, "not_found", "记录不存在，或无权查看")
    message = body.get("message")
    if not isinstance(message, str):
        raise _ApiError(400, "bad_request", "请输入要追问的问题")
    question = " ".join(message.split()).strip()
    if not question:
        raise _ApiError(400, "bad_request", "请输入要追问的问题")
    if len(question) > 400:
        raise _ApiError(400, "bad_request", "问题过长，请控制在 400 字以内")

    import ai_core as core
    import ai_diagnose as diag
    uid = _uid_of(me)
    rec = core.get_record(uid, rid)
    if rec is None or not _record_scope_ok(me, rec):
        raise _ApiError(404, "not_found", "记录不存在，或无权查看")
    ai = rec.get("ai") if isinstance(rec.get("ai"), dict) else {}
    kind = rec.get("kind")
    narr = ai.get("narrative")
    if kind in _DIVINATION_KINDS:
        import ai_divination_followup as div_followup
        if not div_followup.is_ready(rec):
            raise _ApiError(409, "ai_not_ready", _EXTRA_MESSAGES["divination_ai_not_ready"])
    else:
        ready = (
            kind in ("plan", "account")
            and isinstance(narr, dict)
            and (ai.get("status") == "ok" or ai.get("validated") is True)
        )
        if not ready:
            raise _ApiError(409, "ai_not_ready", _EXTRA_MESSAGES["ai_not_ready"])

    try:
        enabled = core.module_enabled(uid, kind)
    except Exception:
        enabled = False
    if not enabled:
        raise _ApiError(409, "module_disabled", _EXTRA_MESSAGES["module_disabled"])

    if kind in _DIVINATION_KINDS:
        # R17：六爻/奇门追问只读已有盘面与已校验初读，单次调用、不自动重试。
        # 读取时捕获 epoch 与 chat 快照；模型返回后由 ai_core 在记录锁内原子复核，
        # 期间若初读重试/另一追问已改动记录，则 409 ai_stale 且不保存本次回复。
        epoch = div_followup.epoch_of(ai)
        chat_snapshot = div_followup.snapshot_chat(ai.get("chat"))
        reply = _run_divination_followup(core, me, rec, question, chat_snapshot, _board_conf())
        updated = core.append_followup_reply(
            uid, rid, kind=kind, expected_epoch=epoch,
            expected_chat=chat_snapshot, question=question, reply=reply)
        pub = core.public_record(updated) or {}
        saved = pub.get("ai") if isinstance(pub.get("ai"), dict) else {}
        out_chat = saved.get("chat") if isinstance(saved.get("chat"), list) else []
        _json(h, 200, {"ok": True, "record_id": rid, "reply": reply, "chat": out_chat})
        return

    chat_hist = ai.get("chat") if isinstance(ai.get("chat"), list) else []
    chat_hist = [
        {"role": m.get("role"), "content": m.get("content")}
        for m in chat_hist
        if isinstance(m, dict) and m.get("role") in ("user", "assistant")
        and isinstance(m.get("content"), str) and m.get("content")
    ][-12:]
    reply, new_chat = _run_followup(core, diag, me, rec, question, chat_hist, _board_conf())
    updated = core.update_ai(uid, rid, {"chat": new_chat})
    pub = core.public_record(updated) or {}
    saved = pub.get("ai") if isinstance(pub.get("ai"), dict) else {}
    out_chat = saved.get("chat") if isinstance(saved.get("chat"), list) else new_chat
    _json(h, 200, {"ok": True, "record_id": rid, "reply": reply, "chat": out_chat})


def _run_divination_followup(core, me, rec, question, chat_snapshot, conf):
    """R17：对已就绪的六爻/奇门记录追问一次。

    与 plan/account 的 ``_run_followup`` 完全独立：
      * 专用只读 prompt + 专用 validator（不调用 kit 排盘/重摇/重算与初读校验）；
      * 单次模型调用：截断/超时/模型错误/校验拒收一律不自动重试；
      * 失败抛安全 ``_ApiError``，不写记录、不改 narrative/旧 chat；
      * 成功只返回校验后的 reply 文本，由调用方原子复核后追加 chat。
    """
    import ai_divination_followup as div_followup
    uid = _uid_of(me)
    module = rec.get("kind")
    if module not in _DIVINATION_KINDS:
        raise _ApiError(400, "bad_request", "不支持的解读类型")
    try:
        resolved = core.resolve_credentials(uid, conf) or {}
    except Exception:
        resolved = {}
    if not isinstance(resolved, dict):
        resolved = {}
    if resolved.get("configured") is not True:
        reason = resolved.get("reason")
        if reason not in ("not_configured", "primary_ai_not_configured",
                          "own_config_incomplete", "state_corrupt"):
            reason = "not_configured"
        raise _followup_upstream_error(reason)
    try:
        messages = div_followup.build_followup_messages(rec, question, chat_snapshot)
        if not isinstance(messages, (list, tuple)) or not messages:
            raise ValueError("empty messages")
        messages = list(messages)
    except Exception:
        raise _ApiError(409, "ai_not_ready", _EXTRA_MESSAGES["divination_ai_not_ready"])

    source = resolved.get("source") if resolved.get("source") in ("own", "shared") else None
    base_cfg = resolved.get("config") if isinstance(resolved.get("config"), dict) else {}
    source_uid = resolved.get("source_uid") or uid
    # 单次调用：只改本次请求的配置副本，不回写已保存设置。
    cfg = dict(base_cfg)
    if source == "own":
        cur = cfg.get("max_output_tokens")
        if isinstance(cur, bool) or not isinstance(cur, int) or cur < core.MAX_OUTPUT_TOKENS:
            cfg["max_output_tokens"] = core.MAX_OUTPUT_TOKENS
    # 必须写 int：ai_core._merge_identity 只接受 int 的 timeout_sec，写 float 会被
    # 忽略并回退默认 30s（线上曾因此约 30s 超时）。
    saved_timeout = cfg.get("timeout_sec")
    if isinstance(saved_timeout, bool) or not isinstance(saved_timeout, (int, float)):
        saved_timeout = 0
    cfg["timeout_sec"] = int(min(
        max(float(saved_timeout), float(core.MAX_TIMEOUT_SEC)),
        float(core.MAX_TIMEOUT_SEC)))
    try:
        res = core.invoke_model(uid, source_uid, module, cfg, messages)
    except Exception as exc:
        code = getattr(exc, "code", None)
        if not isinstance(code, str) or not code:
            code = "model_error"
        raise _followup_upstream_error(code)

    raw = res.get("text") if isinstance(res, dict) else None
    ok, text, rej = False, "", "schema"
    if isinstance(raw, str):
        try:
            out = div_followup.validate_followup_reply(
                rec, raw, question=question, chat=chat_snapshot)
            if isinstance(out, tuple) and len(out) >= 3:
                ok, text, rej = out[0], out[1], out[2]
        except Exception:
            ok, text, rej = False, "", "schema"
    if not ok or not isinstance(text, str) or not text.strip():
        rej_code = rej if isinstance(rej, str) and rej else "schema"
        raise _ApiError(502, "followup_rejected", div_followup.reject_message(rej_code))
    return text.strip()


# --------------------------------------------------------------------------- #
# 入口
# --------------------------------------------------------------------------- #
def handle_get(h, u, me=None):
    """GET /ai、/ai.js、/ai.css、/api/ai/assets/*、/api/ai/*。"""
    path = getattr(u, "path", None) or "/"
    try:
        if path in ("/ai", "/ai.js", "/ai.css") or path in _COIN_ASSET_FILES:
            _serve_static(h, path, me)
            return
        if not (path == "/api/ai" or path.startswith("/api/ai/")):
            raise _ApiError(404, "not_found", "接口不存在")
        if me is None:
            _json(h, 401, {"ok": False, "error": {"code": "unauthorized", "message": "请先登录"}})
            return
        if path in ("/api/ai/settings", "/api/ai/settings/"):
            _handle_settings_get(h, me)
        elif path in ("/api/ai/history", "/api/ai/history/"):
            _handle_history_list(h, u, me)
        elif path == "/api/ai/share":
            _handle_share_get(h, me)
        elif path.startswith("/api/ai/history/"):
            rest = path[len("/api/ai/history/"):]
            card = rest.endswith("/card")
            _handle_history_detail(h, me, path, card=card)
        else:
            raise _ApiError(404, "not_found", "接口不存在")
    except Exception as exc:
        mapped = _classify_exc(exc)
        if mapped is not None:
            _safe_fail(h, mapped.status, mapped.code, mapped.message)
        else:
            try:
                sys.stderr.write("[ai_http] GET %s unexpected: %s\n" % (path, type(exc).__name__))
            except Exception:
                pass
            _safe_fail(h, 500, "internal_error", "服务暂时不可用，请稍后再试")


def handle_post(h, u, me=None):
    """POST /api/ai/*、/api/divination/*。"""
    path = getattr(u, "path", None) or "/"
    try:
        if not (path.startswith("/api/ai/") or path.startswith("/api/divination/")):
            raise _ApiError(404, "not_found", "接口不存在")
        if me is None:
            _drain(h)
            _json(h, 401, {"ok": False, "error": {"code": "unauthorized", "message": "请先登录"}})
            return
        # 写路由 CSRF：必须带前端 fetch 注入的 X-QC-CSRF: 1（缺头/错值 → 403）。
        if not _csrf_ok(h):
            _drain(h)
            _fail(h, 403, "csrf_failed", "请求校验失败，请刷新页面后重试")
            return
        body = _read_json(h)
        if path == "/api/ai/settings":
            _handle_settings_post(h, me, body)
        elif path == "/api/ai/settings/test":
            _handle_test_post(h, me, body)
        elif path == "/api/ai/share":
            _handle_share_post(h, me, body)
        elif path == "/api/ai/interpret":
            _handle_interpret(h, me, body)
        elif path == "/api/ai/followup":
            _handle_followup(h, me, body)
        elif path == "/api/ai/history/delete":
            _handle_history_delete(h, me, body)
        elif path == "/api/divination/liuyao/cast":
            _handle_cast(h, body)
        elif path == "/api/divination/liuyao":
            _handle_liuyao(h, me, body)
        elif path == "/api/divination/qimen":
            _handle_qimen(h, me, body)
        else:
            raise _ApiError(404, "not_found", "接口不存在")
    except Exception as exc:
        mapped = _classify_exc(exc)
        if mapped is not None:
            _safe_fail(h, mapped.status, mapped.code, mapped.message)
        else:
            try:
                sys.stderr.write("[ai_http] POST %s unexpected: %s\n" % (path, type(exc).__name__))
            except Exception:
                pass
            _safe_fail(h, 500, "internal_error", "服务暂时不可用，请稍后再试")


__all__ = ["handle_get", "handle_post", "AI_MODULES"]
