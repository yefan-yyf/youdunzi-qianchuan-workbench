"""Public casting API for the two offline engines.

Both functions return the engine's protocol object unchanged on success:
``{"ok": True, "module": ..., "engine": ..., "board": ..., "rule_tags": ...,
"warnings": ..., "meta": ...}``. A rejected input or runtime failure raises
``DivinationKitError`` with a stable ``code``.
"""

from __future__ import annotations

import secrets
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone as dt_timezone
from typing import Any

from .errors import DivinationKitError
from .node_runtime import run_engine

SHANGHAI = dt_timezone(timedelta(hours=8), name="Asia/Shanghai")
_TIME_KEYS = ("year", "month", "day", "hour", "minute")
_QIMEN_TIME_KEYS = _TIME_KEYS + ("timezone",)
_GENERAL_ERRORS = {"INVALID_INPUT", "OUT_OF_RANGE", "INVALID_DATE",
                   "UNSUPPORTED_TIMEZONE", "INCONSISTENT_INPUT"}
_LINE_LABEL = {6: "老阴", 7: "少阳", 8: "少阴", 9: "老阳"}
_LINE_VALUE = {0: 6, 1: 7, 2: 8, 3: 9}


def _invalid(message: str) -> DivinationKitError:
    return DivinationKitError(message, code="invalid_input", status=400)


def shanghai_now() -> datetime:
    """Current time in the engines' fixed UTC+08:00 wall-clock zone."""
    return datetime.now(SHANGHAI)


def toss_coins(count: int = 6) -> dict:
    """Toss three coins per line with ``secrets.randbits`` (CSPRNG).

    ``count`` is 1 (single quick trial) or 6 (one full hexagram, 初爻→上爻).
    The result is exactly the shape the vendored engine accepts as
    ``coin_lines`` plus a random ``seed`` for the record::

        {"ok": True, "throws": [{"coins": [0, 1, 0], "backs": 1,
                                  "value": 7, "label": "少阳"}, ...],
         "seed": "<32 hex chars>"}

    Pass ``[t["coins"] for t in result["throws"]]`` as ``coin_lines`` and
    ``result["seed"]`` as ``seed``. Nothing is persisted and the caller may
    choose its own RNG when determinism or an audit trail is required.
    """
    if isinstance(count, bool) or count not in (1, 6):
        raise _invalid("count 只能为 1 或 6。")
    throws = []
    for _ in range(count):
        coins = [secrets.randbits(1) for _ in range(3)]
        backs = sum(coins)
        value = _LINE_VALUE[backs]
        throws.append({
            "coins": coins,
            "backs": backs,
            "value": value,
            "label": _LINE_LABEL[value],
        })
    return {"ok": True, "throws": throws, "seed": secrets.token_hex(16)}


def _datetime_fields(value: datetime) -> dict:
    if value.tzinfo is None:
        value = value.replace(tzinfo=SHANGHAI)
    else:
        value = value.astimezone(SHANGHAI)
    return {
        "year": value.year,
        "month": value.month,
        "day": value.day,
        "hour": value.hour,
        "minute": value.minute,
    }


def _time_payload(value: Any, *, module: str) -> dict:
    allowed = _QIMEN_TIME_KEYS if module == "qimen" else _TIME_KEYS
    if isinstance(value, datetime):
        return _datetime_fields(value)
    if isinstance(value, str):
        text = value.strip()
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError as exc:
            raise _invalid("time 不是可解析的公历时间，请用 ISO 格式（如 2026-12-27 11:30）。") from exc
        return _datetime_fields(parsed)
    if isinstance(value, Mapping):
        unknown = set(value) - set(allowed)
        if unknown:
            raise _invalid("time 含未知字段：" + "、".join(sorted(map(str, unknown))))
        out = {}
        for key in allowed:
            if key not in value:
                continue
            item = value[key]
            if key == "timezone":
                if not isinstance(item, str):
                    raise _invalid("time.timezone 必须是字符串。")
                out[key] = item
            else:
                if isinstance(item, bool) or not isinstance(item, int):
                    raise _invalid("time.%s 必须是整数。" % key)
                out[key] = item
        return out
    raise _invalid("time 须为 datetime、ISO 时间字符串或 {year,month,day,hour,minute} 映射。")


def _call(module: str, payload: dict, timeout: float) -> dict:
    data = run_engine(module, payload, timeout=timeout)
    if data.get("ok") is True:
        return data
    raw_code = str(data.get("code") or "ENGINE_ERROR").upper()
    message = data.get("error")
    if not isinstance(message, str) or not message.strip():
        message = "本地排盘引擎拒绝了本次输入。"
    status = 422 if raw_code in _GENERAL_ERRORS else 503
    raise DivinationKitError(message.strip()[:300],
                             code=raw_code.lower(), status=status)


def cast_qimen(
    time: Any = None,
    *,
    year: int | None = None,
    month: int | None = None,
    day: int | None = None,
    hour: int | None = None,
    minute: int | None = None,
    ju_method: str | None = None,
    question: str = "",
    timeout: float = 20.0,
) -> dict:
    """Cast a 奇门 (转盘) chart for a Beijing wall-clock time.

    ``time`` accepts a ``datetime`` (aware values are converted to UTC+08:00;
    naive values are treated as Beijing time), an ISO-8601 string, or a
    ``{year, month, day, hour, minute[, timezone]}`` mapping. Alternatively
    pass ``year=...``/``month=...``/... directly. With no time at all the
    current Shanghai time is resolved once by Python and passed explicitly,
    so a retry within the same minute is deterministic.

    ``ju_method`` selects the chart's 定局法: ``None`` keeps the historical
    default ``"chai_bu"`` (拆补法); ``"zhi_run"`` selects 置闰法 and
    ``"mao_shan"`` selects 茅山法. ``question`` is an optional, short topic
    hint (at most 200 code points) used only for the generic professional
    use-spirit classification. It does not change the chart and is not
    echoed verbatim in the record; generic callers can leave it empty.

    Calendar range is 1900–2100 (validated by the engine). No network, no
    geocoding, no true-solar-time correction, no historical DST correction.
    """
    direct = {"year": year, "month": month, "day": day,
              "hour": hour, "minute": minute}
    if time is not None and any(v is not None for v in direct.values()):
        raise _invalid("time 与 year/month/day/hour/minute 只能二选一。")
    if time is not None:
        payload = _time_payload(time, module="qimen")
    elif any(v is not None for v in direct.values()):
        payload = {k: v for k, v in direct.items() if v is not None}
    else:
        payload = _datetime_fields(shanghai_now())
    if ju_method is not None:
        if not isinstance(ju_method, str):
            raise _invalid("ju_method 须为 'chai_bu'、'zhi_run' 或 'mao_shan'。")
        payload["ju_method"] = ju_method
    if not isinstance(question, str):
        raise _invalid("question 必须是字符串。")
    question_text = question.strip()
    if len(question_text) > 200:
        raise _invalid("question 最多 200 字，请精简后再试。")
    if question_text:
        payload["question"] = question_text
    return _call("qimen", payload, timeout)


def _validate_lines(value: Any) -> list[int]:
    if not isinstance(value, (list, tuple)) or len(value) != 6:
        raise _invalid("lines 须为 6 个整数（初爻→上爻），取值为 6/7/8/9。")
    out = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, int) or item not in (6, 7, 8, 9):
            raise _invalid("lines 须为 6 个整数（初爻→上爻），取值为 6/7/8/9。")
        out.append(item)
    return out


def _validate_coin_lines(value: Any) -> list[list[int]]:
    if not isinstance(value, (list, tuple)) or len(value) != 6:
        raise _invalid("coin_lines 须为 6 行、每行 3 个 0/1（0=字/阴，1=背/阳），初爻→上爻。")
    out = []
    for row in value:
        if not isinstance(row, (list, tuple)) or len(row) != 3:
            raise _invalid("coin_lines 须为 6 行、每行 3 个 0/1（0=字/阴，1=背/阳），初爻→上爻。")
        clean = []
        for item in row:
            if isinstance(item, bool) or not isinstance(item, int) or item not in (0, 1):
                raise _invalid("coin_lines 每枚只接受 0（字/阴）或 1（背/阳）。")
            clean.append(item)
        out.append(clean)
    return out


def cast_liuyao(
    *,
    coin_lines: Any = None,
    lines: Any = None,
    mode: str | None = None,
    question: str = "",
    seed: str | None = None,
    time: Any = None,
    timeout: float = 20.0,
) -> dict:
    """Cast a 六爻 (京房纳甲) chart from coin tosses or explicit line values.

    ``coin_lines`` is 6 rows (初爻→上爻) of three coins, ``0`` = 字/阴,
    ``1`` = 背/阳. ``lines`` is 6 values in ``{6,7,8,9}`` (6 老阴, 7 少阳,
    8 少阴, 9 老阳). Supply one, or both consistently. ``mode`` defaults to
    ``"coins"`` when ``coin_lines`` is given, otherwise ``"manual"``.
    ``question`` is echoed verbatim in the record, and a trimmed copy is
    also used for the generic keyword-based professional use-spirit
    classification; it never changes the chart. ``seed`` is recorded only.
    ``time`` has the same forms as ``cast_qimen``
    (without a timezone field) and defaults to the current Shanghai minute.
    """
    if coin_lines is None and lines is None:
        raise _invalid("请提供 coin_lines（三枚铜钱六次投掷）或 lines（六爻数值）。")
    if mode is None:
        mode = "coins" if coin_lines is not None else "manual"
    if mode not in ("coins", "manual"):
        raise _invalid("mode 只能是 'coins' 或 'manual'。")
    if not isinstance(question, str):
        raise _invalid("question 必须是字符串。")
    if seed is not None and not isinstance(seed, str):
        raise _invalid("seed 必须是字符串或 null。")
    payload: dict[str, Any] = {"mode": mode, "question": question, "seed": seed}
    if coin_lines is not None:
        payload["coin_lines"] = _validate_coin_lines(coin_lines)
    if lines is not None:
        payload["lines"] = _validate_lines(lines)
    payload["time"] = (_time_payload(time, module="liuyao") if time is not None
                       else _datetime_fields(shanghai_now()))
    return _call("liuyao", payload, timeout)
