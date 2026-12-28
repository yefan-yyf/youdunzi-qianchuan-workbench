"""divination_kit — standalone offline 六爻 / 奇门 engine + AI reading layer.

No UI, no web server, no database, no network. Node.js is required only for
the two vendored engine CLIs; the Python API is synchronous.

Typical use::

    import divination_kit as dk
    record = dk.cast_liuyao(coin_lines=[[0, 1, 0], ...], question="...")
    local = dk.build_local("liuyao", record["board"], question="...")
    payload = dk.build_ai_payload("liuyao", record, question="...", local=local)
    result = dk.interpret("liuyao", record, question="...", local=local,
                          call_model=my_call_model)
"""

from .ai import (
    AI_MODULE_FOCUS,
    AI_PROMPT_SYSTEM,
    build_ai_payload,
    build_messages,
    interpret,
    validate_ai_output,
)
from .engines import cast_liuyao, cast_qimen, shanghai_now, toss_coins
from .errors import AIOutputError, DivinationKitError
from .local import build_local
from .node_runtime import locate_node

__version__ = "0.2.0"

__all__ = [
    "__version__",
    "AI_MODULE_FOCUS",
    "AI_PROMPT_SYSTEM",
    "AIOutputError",
    "DivinationKitError",
    "build_ai_payload",
    "build_local",
    "build_messages",
    "cast_liuyao",
    "cast_qimen",
    "interpret",
    "locate_node",
    "shanghai_now",
    "toss_coins",
    "validate_ai_output",
]
