"""Deterministic, offline "local summary" drafts for qimen and liuyao.

These are heuristic reading aids derived from the chart's structured fields.
They never predict outcomes, assign scores or claim a probability. They exist
so the caller always has something useful to show when AI is off/unconfigured
or when a model reply is rejected by ``ai.validate_ai_output``.
"""

from __future__ import annotations

from collections.abc import Mapping

_MODULE_LABEL = {"qimen": "奇门", "liuyao": "六爻"}

# door -> (action focus, strength, caution, action tip)
_QIMEN_DOOR_HINT = {
    "开": ("适合主动开口、说明想法和推进协作",
           "主动提出方案和下一步",
           "表达太满或节奏太急时容易让对方感到压力",
           "先说明你的结论和能解决的具体问题，再问对方最看重哪一点。"),
    "休": ("适合放慢节奏、补充信息或借力",
           "先稳住状态，把准备和沟通节奏放从容",
           "一味等条件齐全再行动容易拖延",
           "给这件事设一个明确的小截止时间，先确认一个关键条件。"),
    "生": ("适合长期经营、积累成果和培养信任",
           "用实际成果建立持续合作的信任",
           "只谈长期愿景、不给当下证据会显得空",
           "准备一条能证明持续成果的真实例子，再说明你下一步能带来什么。"),
    "伤": ("竞争和摩擦感偏强，适合就事论事、守住边界",
           "直面难题，敢于争取资源",
           "语气太强硬容易把沟通变成对抗",
           "预先写清你的底线和可谈条件；沟通中先澄清共同目标，再谈分歧。"),
    "杜": ("信息通道偏窄，适合先核实口径、设好边界",
           "先做足功课、守住边界",
           "信息不全时不宜全盘托出或马上承诺",
           "列出你想确认的三个事实，先问开放问题；未确认前不要承诺时间、费用或结果。"),
    "景": ("文书、表达和展示是重点，适合先备好材料",
           "用例子、作品或数据让准备被看见",
           "呈现多但重点散时容易被当成只会包装",
           "准备一页纸摘要和一个 60 秒开场，只围绕对方最看重的两项要求。"),
    "死": ("推进节奏偏慢或阶段要收束，适合先确认条件、别硬冲",
           "先收尾、核对和做减法",
           "把暂停理解成彻底没机会，可能过早放弃或死磕",
           "先问清流程节点和决定人，再定自己的等待期限；把每次跟进变成一次明确确认。"),
    "惊": ("消息或口径可能突然变化，适合先核实再表态",
           "反应快，能及时调整",
           "听到突发消息容易先焦虑或立刻答应",
           "重要信息请对方书面确认；先问“目前已经确定的和还没确定的是什么”。"),
}

_GENERAL_TIPS = (
    "把最想确认的三件事写下来（目标、条件、决定方），逐条核实。",
    "重要沟通后当天发一条简短纪要，列清已确认项、待定项和下次答复时间。",
)


def _as_dict(value) -> dict:
    return dict(value) if isinstance(value, Mapping) else {}


def _as_list(value) -> list:
    return list(value) if isinstance(value, (list, tuple)) else []


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        text = str(item).strip()
        if text and text not in seen:
            seen.add(text)
            out.append(text)
    return out


def _fill(items: list[str], extras: tuple[str, ...] | list[str], count: int) -> list[str]:
    out = _dedupe(items)
    for extra in extras:
        if len(out) >= count:
            break
        if extra not in out:
            out.append(extra)
    return out[:count]


def _local_qimen(board: Mapping) -> dict:
    method = _as_dict(board.get("method"))
    zhi_fu = _as_dict(board.get("zhi_fu"))
    zhi_shi = _as_dict(board.get("zhi_shi"))
    dunju = str(method.get("dunju") or method.get("dun") or "")
    zhifu = str(zhi_fu.get("star") or "")
    zhishi = str(zhi_shi.get("door") or "")
    door_base = zhishi[:-1] if zhishi.endswith("门") else zhishi
    hint = _QIMEN_DOOR_HINT.get(door_base)

    parts = ["从奇门盘看"]
    if dunju:
        parts.append("遁局「" + dunju + "」")
    if zhifu:
        parts.append("值符「" + zhifu + "」")
    if zhishi:
        parts.append("值使「" + zhishi + "」")
    summary = "，".join(parts) + "。"
    if hint:
        summary += "值使是这张盘的行动落点：" + hint[0] + "。"
    if zhifu:
        summary += "值符「" + zhifu + "」提醒先抓住当前最核心的变量，再决定推进节奏。"
    summary += "可把它当作沟通与准备的提醒，而不是结果预测。"

    if hint:
        strengths = [hint[1], "先抓住最核心的条件，再安排沟通和准备"]
        cautions = [hint[2], "盘面信息不完整时，不做绝对化判断，回到事实与条件。"]
        tips = [hint[3], _GENERAL_TIPS[0], _GENERAL_TIPS[1]]
    else:
        strengths = ["先核实信息，再安排下一步的沟通与准备"]
        cautions = ["盘面信息不完整时，不做绝对化判断，回到事实与条件。"]
        tips = [_GENERAL_TIPS[0], _GENERAL_TIPS[1],
                "把所问拆成一个可核对的问题，再决定下一步行动。"]
    strengths = _fill(strengths, (
        "用具体问题和例子替代泛泛的自我评价，便于对方判断。",
        "把大目标拆成今天能完成的第一步。",
    ), 3)
    cautions = _fill(cautions, (
        "先听清对方口径再表态，避免把推测当成事实。",
        "把盘面提示当作准备清单，不用它替代真实反馈。",
    ), 3)
    tips = _fill(tips, _GENERAL_TIPS, 3)
    return {
        "summary": summary,
        "strengths": strengths,
        "cautions": cautions,
        "tips": tips,
        "suggestions": tips[:2],
    }


_ASK_HINTS = (
    (("费", "价格", "费用", "报酬", "待遇", "薪资", "工资", "预算", "成本", "钱"),
     "涉及费用或待遇时，先确认构成、口径与书面约定，没有明确说法的数字不先替对方假定。",
     "谈费用前把固定部分、浮动口径、支付节点和有效期写成四个单问，逐项确认。"),
    (("沟通", "见面", "电话", "会谈", "聊", "拜访", "联系", "谈判"),
     "先把沟通前能核对的信息列清：条件、口径、节点；听到模糊说法就追问具体含义。",
     "沟通前列出三个要确认的要点，对方回答模糊时追问判断标准。"),
    (("结果", "通过", "达成", "成功", "机会", "批准", "同意", "成事"),
     "把盘面当作准备提醒，把精力用在核对硬条件和可展示的真实材料上；结果仍由你与相关方确认。",
     "把事项的硬条件逐条对照已有事实，缺的材料先确认能否补齐，不用卦象代替结果。"),
    (("推进", "反馈", "跟进", "多久", "下一步", "节奏", "进展", "等待"),
     "推进上先对齐下一步负责人、所需材料和可接受的答复时间，不要把猜测当成对方态度。",
     "跟进时一次只确认三件事：当前阶段、还缺什么、何时给下一次反馈。"),
)


def _ask_hint(question: str) -> tuple[str, str]:
    for words, add, tip in _ASK_HINTS:
        if any(word in question for word in words):
            return add, tip
    return ("先把问题拆成一个对方能明确回答的动作，再用可核对的条件和事实材料推进。",
            "把所问改写成一句可核对的问题（对象、条件、时间），再决定下一步沟通或准备。")


def _local_liuyao(board: Mapping, question: str = "") -> dict:
    chart = _as_dict(board.get("chart"))
    analysis = _as_dict(board.get("analysis"))
    primary = _as_dict(chart.get("primary"))
    changed = _as_dict(chart.get("changed"))
    ben = str(primary.get("name") or "")
    bian = str(changed.get("name") or "")
    use = _as_dict(analysis.get("useSpirits") or analysis.get("fixedUseSpirits"))
    official = _as_dict(use.get("official"))
    positions = _as_list(official.get("positions"))
    hidden = _as_list(official.get("hiddenPositions"))
    yongshen_parts = []
    if positions:
        yongshen_parts.append("核心事项在" + "、".join("第%s爻" % p for p in positions[:3]))
    elif hidden:
        yongshen_parts.append("核心事项伏于" + "、".join("第%s爻" % p for p in hidden[:3]))
    elif official:
        yongshen_parts.append("核心事项未上卦")
    self_spirit = _as_dict(use.get("self"))
    if self_spirit.get("position"):
        yongshen_parts.append("世在%s爻" % self_spirit["position"])
    yongshen = "；".join(yongshen_parts)

    signals = _as_list(analysis.get("signals"))
    tones = {str(s.get("tone")) for s in signals if isinstance(s, Mapping) and s.get("tone")}
    tone_note = ""
    if "favorable" in tones and "caution" in tones:
        tone_note = "盘面既有支持信号，也有需留意的提醒"
    elif "favorable" in tones:
        tone_note = "盘面有支持信号"
    elif "caution" in tones:
        tone_note = "盘面有需留意信号"

    bits = ["从六爻卦看"]
    if ben:
        bits.append("本卦「" + ben + "」")
    if bian:
        bits.append("变卦「" + bian + "」")
    if yongshen:
        bits.append("用神「" + yongshen + "」")
    summary = "，".join(bits)
    if tone_note:
        summary += "，" + tone_note
    summary += ("，以官鬼为核心事项/推进条件、父母为信息/文本/材料/通知、"
                "世爻为自己、应爻为对方或外部环境，作为参考；不预测结果。")

    ask_add, ask_tip = _ask_hint(str(question or ""))
    summary += ask_add

    favorable: list[str] = []
    cautions: list[str] = []
    for signal in signals:
        if not isinstance(signal, Mapping):
            continue
        label = str(signal.get("label") or "").strip()
        if not label:
            continue
        if signal.get("tone") == "favorable" and label not in favorable:
            favorable.append(label)
        elif signal.get("tone") == "caution" and label not in cautions:
            cautions.append(label)
    strengths = _fill(favorable[:3], (
        "卦象与六亲提供了观察局面的文化视角",
        "世应生克与用神旺衰可提示行动侧重",
        "动爻与六冲六合便于形成具体的准备提醒",
    ), 3)
    caution_lines = _fill(cautions[:2] + [
        "把卦象提示当作准备与复盘的清单，不用它替代真实反馈与事实证据。"
    ], ("先核实事实与条件，再作判断。",), 3)

    tips: list[str] = []
    labels = " ".join(str(s.get("label") or "") for s in signals if isinstance(s, Mapping))
    if "世爻旬空" in labels:
        tips.append("表态前先补齐信息与条件：确认自己的意向、可投入的时间，并用事实材料核对例子")
    if "父母" in labels and any(x in labels for x in ("失月令", "日冲", "受日克", "克世")):
        tips.append("补齐书面表达与材料：把背景、动作、结果讲清，减少临场即兴")
    if "应克世" in labels or "官鬼冲世" in labels:
        tips.append("对方要求或节奏可能偏紧：先确认重点，准备一个有依据的具体应对")
    if "官鬼发动" in labels:
        tips.append("核心事项有变动迹象：按节点确认下一步沟通与追问")
    if ask_tip and ask_tip not in tips:
        tips.insert(0, ask_tip)
    tips = _fill(tips[:3], (
        "事先把事项要求与自身条件逐条对应，准备具体事例",
        "把关注点放在准备质量而非结果预判上",
        "结合卦象提示调整心态与节奏，但不据此预测结果",
    ), 3)
    return {
        "summary": summary,
        "strengths": strengths,
        "cautions": caution_lines,
        "tips": tips,
        "suggestions": tips[:2],
    }


def build_local(module: str, board: Mapping, question: str = "") -> dict:
    """Return ``{summary, strengths, cautions, tips, suggestions}``.

    Pure function of the structured board and (for liuyao) a coarse keyword
    hint from ``question``; it never echoes the question or personal data.
    """
    if module not in _MODULE_LABEL:
        raise ValueError("module must be 'qimen' or 'liuyao'")
    if not isinstance(board, Mapping):
        raise ValueError("board must be a mapping")
    if module == "qimen":
        return _local_qimen(board)
    return _local_liuyao(board, str(question or ""))
