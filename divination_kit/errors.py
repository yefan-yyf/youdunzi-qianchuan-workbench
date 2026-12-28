"""Package exceptions.

All exceptions carry a stable machine-readable ``code`` so callers can map
them to their own transport (HTTP status, UI banner, log line) without
parsing Chinese prose.
"""

from __future__ import annotations


class DivinationKitError(Exception):
    """Base error for engine, runtime and validation failures."""

    def __init__(self, message: str, *, code: str = "engine_error",
                 status: int = 503, detail: str | None = None) -> None:
        super().__init__(message)
        self.message = str(message)
        self.code = str(code)
        self.status = int(status)
        self.detail = detail

    def to_dict(self) -> dict:
        out = {"ok": False, "error": {
            "code": self.code,
            "message": self.message,
            "status": self.status,
        }}
        if self.detail:
            out["error"]["detail"] = self.detail
        return out


class AIOutputError(DivinationKitError):
    """The model replied, but the reply failed the safety/shape checks."""

    def __init__(self, reason: str) -> None:
        self.reason = str(reason)
        super().__init__(
            "模型输出未通过安全校验，已保留本地摘要。",
            code="ai_output_rejected",
            status=422,
            detail=self.reason,
        )

