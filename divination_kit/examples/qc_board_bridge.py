"""Example adapter: divination_kit AI layer on top of qc_board.ai_core.

Put the 千川助手 project root on ``sys.path`` and import::

    from divination_kit.examples.qc_board_bridge import run, patch_from_result

(The kit must sit at the project root as the ``divination_kit/`` package, or
otherwise be importable next to ``qc_board``.)

This file is an integration example, not part of the kit's runtime. It assumes
the host application (qc_board) already:

* loaded its AI settings document and passes it as ``conf``;
* checked login/uid and calls this only for authenticated requests;
* decides how to present / persist records. The kit does not write to the
  qc_board history store by itself.

Why use ``invoke_model`` instead of ``call_model``: invoke_model enforces the
target's quota / shared-pool rules and writes the usage ledger. Calling
``call_model`` directly would bypass them. The adapter maps the kit's neutral
result to the target's AI patch vocabulary for ``ai_core.update_ai``.
"""

from __future__ import annotations

try:
    from qc_board import ai_core
except ImportError as exc:  # running the kit outside the host project
    raise SystemExit("请把本文件放在 qc_board 包可导入的目录（项目根）再运行。") from exc

import divination_kit as dk

# Reasons that mean "do not count as a provider failure; show local text and
# let the user retry later". Mirrors ai_core's pre-call checks.
LOCAL_FALLBACK_REASONS = frozenset({
    "module_disabled", "not_configured", "primary_ai_not_configured",
    "own_config_incomplete", "state_corrupt", "quota_exceeded",
    "token_limit_exceeded",
})


def local_narrative(local: dict) -> dict:
    """Narrative object stored by ai_core: summary + tips + provenance."""
    return {
        "summary": local.get("summary", ""),
        "tips": list(local.get("tips") or []),
        "source": "local",
    }


def _fallback(reason: str, module: str, board, question: str, local=None) -> dict:
    fallback_local = local if local is not None else dk.build_local(module, board, question)
    return {
        "ok": False,
        "status": "local_fallback",
        "summary": None,
        "tips": [],
        "local": fallback_local,
        "error": {
            "code": "AI_NOT_CONFIGURED" if reason in ("not_configured", "module_disabled",
                                                     "primary_ai_not_configured",
                                                     "own_config_incomplete")
            else "AI_CALL_FAILED",
            "reason": reason,
            "message": "本次使用本地摘要；可在设置中检查 AI 开关、凭据与额度。",
        },
        "meta": {},
    }


def run(uid: str, module: str, board, question: str = "", *, conf: dict,
        local=None) -> dict:
    """Run one kit reading through the host's ai_core; no real call on import.

    Returns the ``divination_kit.interpret`` result shape plus
    ``credential_source``; status may also be ``local_fallback``.
    """
    if module not in ("qimen", "liuyao"):
        raise ValueError("module must be 'qimen' or 'liuyao'")
    local_doc = local if local is not None else dk.build_local(module, board, question)
    try:
        if not ai_core.module_enabled(uid, module):
            return _fallback("module_disabled", module, board, question, local_doc)
        resolved = ai_core.resolve_credentials(uid, conf) or {}
    except ai_core.AIError as exc:
        reason = exc.code if isinstance(exc.code, str) else "state_corrupt"
        return _fallback(reason, module, board, question, local_doc)
    if resolved.get("source") not in ("own", "shared") or not resolved.get("config"):
        return _fallback(str(resolved.get("reason") or "not_configured"),
                         module, board, question, local_doc)

    config = resolved["config"]
    source_uid = resolved.get("source_uid") or uid

    def call_model(messages, *, max_tokens=None, timeout=None):
        # Quota check + one provider call + usage ledger, exactly as ai_http
        # does for the existing modules. Errors keep ai_core.AIError.code.
        return ai_core.invoke_model(uid, source_uid, module, config, messages,
                                    max_tokens=max_tokens, timeout=timeout)

    result = dk.interpret(module, board, question=question, local=local_doc,
                          call_model=call_model)
    result["credential_source"] = resolved.get("source")
    return result


def patch_from_result(result: dict) -> dict:
    """Map a kit result to the whitelisted ``ai_patch`` for update_ai().

    Only whitelisted ai_core fields are emitted; provider messages and raw
    text are never copied. ``message`` is the kit's already-sanitised text.
    """
    local = result.get("local") or {}
    error = result.get("error") or {}
    reason = str(error.get("reason") or "")
    message = str(error.get("message") or "")
    if result.get("status") == "ok":
        return {
            "status": "ok",
            "narrative": {
                "summary": result.get("summary") or "",
                "tips": list(result.get("tips") or []),
                "source": "ai_validated",
            },
            "message": "",
            "validated": True,
            "fallback_reason": None,
            "rejection_codes": None,
        }
    if result.get("status") == "rejected":
        return {
            "status": "rejected",
            "narrative": local_narrative(local),
            "message": message,
            "validated": False,
            "fallback_reason": reason or "ai_output_rejected",
            "rejection_codes": [reason or "ai_output_rejected"],
        }
    if reason in LOCAL_FALLBACK_REASONS:
        return {
            "status": "local_fallback",
            "narrative": local_narrative(local),
            "message": message,
            "validated": False,
            "fallback_reason": reason,
            "rejection_codes": None,
        }
    return {
        "status": "failed",
        "narrative": local_narrative(local),
        "message": message or "模型调用失败，已保留本地摘要。",
        "validated": False,
        "fallback_reason": reason or "model_error",
        "rejection_codes": None,
    }


def persist_result(uid: str, record_id: str, result: dict) -> dict:
    """Optional: write the mapped patch with ai_core.update_ai().

    Warning: the qc_board history store is shared with qc_board/divination.py
    records of the same kind. If the host UI expects the old artifact shape,
    either keep kit readings in a separate store or tag the artifact and teach
    the reader which engine produced it before calling this. As a guard this
    refuses records whose artifact is not the old qc_board shape
    (``artifact["canonical"]`` missing), so a kit-shaped record is never
    silently handed to the legacy AI UI/validators.
    """
    record = ai_core.get_record(uid, record_id)
    artifact = record.get("artifact") if isinstance(record, dict) else None
    if not isinstance(artifact, dict) or "canonical" not in artifact:
        raise ValueError(
            "目标记录不是 qc_board/divination.py 的 artifact 结构（缺 canonical）；"
            "请先做 artifact 适配，或把 divination_kit 记录存入独立存储。"
        )
    return ai_core.update_ai(uid, record_id, patch_from_result(result))
