# -*- coding: utf-8 -*-
"""R16 测试用人工叙事 fixture（仅测试使用）。

生产模块不再提供本地规则叙事生成器（``ai_diagnose.local_narrative`` 已删除），
这里仅提供静态/人工构造的合法四键 JSON，用于校验器、prompt 与旧记录兼容测试；
它不读取看板缓存、不生成用户可见的「本地规则结论」、也不被任何生产路径引用。
"""

_PLAN_CAVEAT = "本内容仅供投放复盘参考，不构成投放承诺；数据可能滞后，请以千川后台为准。"
_DIV_CAVEAT = "本内容属于传统文化娱乐参考，不构成决策建议或结果承诺，也不保证结果。"
_PLAN_NEXT_STEPS = [
    "先核对看板中的关键事实与时间窗口，确认数据口径一致。",
    "结合实时数据复盘后再决定是否调整投放安排。",
]
_DIV_NEXT_STEPS = [
    "先核对现实信息与时间安排，再决定下一步。",
    "把需要确认的事项逐条写下，与相关方核对后再推进。",
]
_PLAN_OBSERVATIONS = [
    "看板数据与规则观察已列明，当前状态和需要留意的事项都已展示。",
    "后续执行仍需结合实时数据复核，避免只凭单次快照做判断。",
]
_LIUYAO_OBSERVATIONS = [
    "盘面要点：世爻旺相，用神发动，主事有推进之力。",
    "现实安排仍需逐项核对，结合实际情况再作决定。",
]
_QIMEN_OBSERVATIONS = [
    "盘面要点：值符落宫生门同宫，主事有资源可用。",
    "现实安排仍需逐项核对，结合实际情况再作决定。",
]


def plan_narrative(label="偏有利"):
    """计划/账户数据模块的合法叙事 fixture；tone_label 必须与盘面一致。"""
    return {
        "summary": "结论：当前计划规则倾向为{}，整体投放状态已按看板数据核对，建议先确认关键事实再决定下一步。".format(label),
        "observations": list(_PLAN_OBSERVATIONS),
        "next_steps": list(_PLAN_NEXT_STEPS),
        "caveat": _PLAN_CAVEAT,
    }


def liuyao_narrative(label="偏有利"):
    """六爻盘面的合法叙事 fixture（默认偏有利；需重点准备时传 label）。"""
    return {
        "summary": "本次占问的整体倾向{}，建议先核对现实信息，再稳步推进具体安排。".format(label),
        "observations": list(_LIUYAO_OBSERVATIONS),
        "next_steps": list(_DIV_NEXT_STEPS),
        "caveat": _DIV_CAVEAT,
    }


def qimen_narrative():
    """奇门盘面（无倾向）的合法叙事 fixture：不含任何倾向分级词/卦名/宫名。"""
    return {
        "summary": "本次盘面已按规则整理，建议先核对现实信息，再结合具体情况反复确认后推进。",
        "observations": list(_QIMEN_OBSERVATIONS),
        "next_steps": list(_DIV_NEXT_STEPS),
        "caveat": _DIV_CAVEAT,
    }
