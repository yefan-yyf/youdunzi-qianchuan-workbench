# -*- coding: utf-8 -*-
"""R18：六爻/奇门专业盘解展示层边界标签去重测试（完全离线）。

覆盖：
  * 四类「〔…非命结论〕」标签在行尾/行中/后接标点时的稳健移除，正文/顺序/数字/证据保留；
  * 每个有标签的记录只出现一次汇总说明，并入已有「说明」节；无「说明」节则末尾追加轻量说明节；
  * 幂等：重复清理 / 重复 public_record 不重复加说明；无标签/无专业盘解不新增说明；
  * 存量记录（落盘 display 每行带标签）读取时变干净且不迁移磁盘；新记录生成即干净；
  * canonical.professional 原文始终保留（AI/审计可继续使用）；
  * plan/account 文本不受影响；历史详情/card/生成接口等读取路径均返回归一后的 display。

运行：
    python3 -B -m unittest qc_board.tests.test_ai_r18_text_clean -v
"""
import copy
import json
import os
import re
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
BOARD_ROOT = os.path.dirname(HERE)
if BOARD_ROOT not in sys.path:
    sys.path.insert(0, BOARD_ROOT)
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import ai_core  # noqa: E402
import divination_kit_adapter as adapter  # noqa: E402
from test_ai_http import _HttpBase  # noqa: E402

QUESTION = "这个项目收益如何？"
QIMEN_QUESTION = "今天财运如何"
LINES = [9, 7, 8, 9, 7, 8]
TIME = "2026-12-27 12:00"

NOTE = "注：以上专业盘解均为传统规则机械推导；口径差异与边界说明仅作提示，均为非命结论。"
TAG_HARD = "〔规则机械推导，口径明确；非命结论〕"
TAG_SOFT = "〔规则机械推导，口径有流派差异；非命结论〕"
TAG_BOUNDARY = "〔规则边界说明，机械推导；非命结论〕"
TAG_HL = "〔规则推导；非命结论〕"
TAG_RE = re.compile(r"[〔【][^〔【〕】]*非命结论[〕】]")


def _all_lines(display):
    return [ln for sec in display.get("sections") or [] if isinstance(sec, dict)
            for ln in (sec.get("lines") or []) if isinstance(ln, str)]


def _tag_count(display):
    return sum(len(TAG_RE.findall(ln)) for ln in _all_lines(display))


def _note_count(display):
    return sum(ln.count("以上专业盘解均为传统规则机械推导") for ln in _all_lines(display))


def _new_liuyao():
    return adapter.compute_liuyao(QUESTION, lines=LINES, method="manual", created_at=TIME)


def _new_qimen():
    return adapter.compute_qimen(QIMEN_QUESTION, local_datetime=TIME)


def _legacy_liuyao_artifact():
    """构造存量六爻 artifact：display 每行仍带四类标签中的三类（与旧版落盘一致）。"""
    art = _new_liuyao()
    prof = art["canonical"]["professional"]["sections"]
    sections = [
        {"title": "本卦 兑为泽（兑宫）", "lines": ["初爻 巳丁 官鬼 青龙 发动", "上爻 未丁 父母 玄武 世"]},
    ]
    for sec in prof:
        sections.append({
            "title": adapter._PROFESSIONAL_TITLE_PREFIX + sec["title"],
            "lines": list(sec["items"]),
        })
    sections.append({
        "title": "说明",
        "lines": [
            "本盘盘面由 divination_kit 生成；八神按 kit 归一口径。",
            "传统数术为文化/复盘辅助视角，不构成对投放效果、收益或审核结果的预测或保证。",
        ],
    })
    legacy = copy.deepcopy(art)
    legacy["display"] = {
        "title": art["display"]["title"],
        "subtitle": art["display"]["subtitle"],
        "tone": "favorable",
        "tone_label": art["display"]["tone_label"],
        "sections": sections,
        "evidence": copy.deepcopy(art["display"].get("evidence") or []),
    }
    return legacy


def _record(art, kind="liuyao", rid="a" * 24):
    return {
        "id": rid,
        "uid": "u_test",
        "kind": kind,
        "question": art.get("question", ""),
        "artifact": art,
        "created_at": art.get("created_at", ""),
        "ai": {"status": "off", "narrative": None, "chat": []},
    }


class NormalizeDisplayPureTest(unittest.TestCase):

    def _tagged_display(self):
        return {
            "title": "六爻 · 专业盘解",
            "subtitle": "仅供参看",
            "tone": "neutral",
            "tone_label": "仅供参看",
            "sections": [
                {"title": "专业盘解 · 用神", "lines": [
                    "用神：妻财 临二爻。" + TAG_HARD,
                    "取用规则：甲" + TAG_SOFT + "。后文保留数字 123。",
                    "边界说明" + TAG_BOUNDARY + " 尾部。",
                    "卦象提示：上卦兑、下卦兑。" + TAG_HL + "。",
                    "无标签正文：不动。",
                ]},
                {"title": "专业盘解 · 空段", "lines": [TAG_HARD]},
                {"title": "说明", "lines": ["原有说明一。", "原有说明二。"]},
            ],
            "evidence": [{"id": "E1", "text": "证据原文 42"}],
        }

    def test_removes_four_tags_and_preserves_body_order_numbers_evidence(self):
        src = self._tagged_display()
        before = copy.deepcopy(src)
        out = adapter.normalize_display_sections(src)
        self.assertEqual(src, before, "入参 display 被原地修改")
        self.assertIsNot(out, src)
        self.assertIsNot(out["sections"], src["sections"])
        titles = [s["title"] for s in out["sections"]]
        self.assertEqual(titles, ["专业盘解 · 用神", "说明"])
        self.assertEqual(out["sections"][0]["lines"], [
            "用神：妻财 临二爻。",
            "取用规则：甲。后文保留数字 123。",
            "边界说明 尾部。",
            "卦象提示：上卦兑、下卦兑。",
            "无标签正文：不动。",
        ])
        self.assertEqual(out["sections"][1]["lines"], ["原有说明一。", "原有说明二。", NOTE])
        self.assertEqual(out["evidence"], [{"id": "E1", "text": "证据原文 42"}])
        self.assertEqual(_tag_count(out), 0)
        self.assertEqual(_note_count(out), 1)
        for label in (TAG_HARD, TAG_SOFT, TAG_BOUNDARY, TAG_HL):
            self.assertNotIn(label, json.dumps(out, ensure_ascii=False))

    def test_idempotent_and_no_duplicate_note(self):
        src = self._tagged_display()
        once = adapter.normalize_display_sections(src)
        twice = adapter.normalize_display_sections(once)
        self.assertEqual(once, twice)
        self.assertIs(twice, once)
        self.assertEqual(_note_count(once), 1)
        self.assertEqual(_note_count(twice), 1)

    def test_existing_same_note_is_not_duplicated(self):
        src = self._tagged_display()
        src["sections"][-1]["lines"] = ["原有说明。", NOTE]
        out = adapter.normalize_display_sections(src)
        self.assertEqual(_tag_count(out), 0)
        self.assertEqual(_note_count(out), 1)
        self.assertEqual(out["sections"][-1]["lines"], ["原有说明。", NOTE])

    def test_no_explanation_section_appends_one_lightweight_note_section(self):
        src = self._tagged_display()
        src["sections"] = [s for s in src["sections"] if s["title"] != "说明"]
        out = adapter.normalize_display_sections(src)
        self.assertEqual(out["sections"][-1], {"title": "说明", "lines": [NOTE]})
        self.assertEqual(_note_count(out), 1)
        self.assertEqual(out["sections"][0]["lines"], adapter.normalize_display_sections(
            self._tagged_display())["sections"][0]["lines"])

    def test_no_tags_no_note_no_change(self):
        src = {
            "title": "T",
            "sections": [
                {"title": "专业盘解 · X", "lines": ["正文一", "正文二"]},
                {"title": "说明", "lines": ["原说明"]},
            ],
            "evidence": [],
        }
        before = copy.deepcopy(src)
        out = adapter.normalize_display_sections(src)
        self.assertEqual(out, before)
        self.assertNotIn(NOTE, json.dumps(out, ensure_ascii=False))
        self.assertIsNone(adapter.normalize_display_sections(None))
        self.assertEqual(adapter.normalize_display_sections({"other": 1}), {"other": 1})


class GeneratedRecordDisplayTest(unittest.TestCase):

    def test_new_liuyao_display_clean_once_and_canonical_professional_intact(self):
        art = _new_liuyao()
        disp = art["display"]
        raw = art["canonical"]["professional"]
        self.assertEqual(_tag_count(disp), 0)
        self.assertEqual(_note_count(disp), 1)
        # 说明并入「专业盘解」之后的既有/追加「说明」节。
        self.assertEqual(disp["sections"][-1]["title"], "说明")
        self.assertEqual(disp["sections"][-1]["lines"].count(NOTE), 1)
        # 正文/顺序：专业段与 canonical.professional 一一对应，仅去掉行内标签。
        prof_disp = [s for s in disp["sections"]
                     if s["title"].startswith(adapter._PROFESSIONAL_TITLE_PREFIX)]
        self.assertEqual(len(prof_disp), 9)
        self.assertEqual([s["title"] for s in prof_disp],
                         [adapter._PROFESSIONAL_TITLE_PREFIX + s["title"] for s in raw["sections"]])
        expected = [[TAG_RE.sub("", item).strip() for item in sec["items"]] for sec in raw["sections"]]
        self.assertEqual([s["lines"] for s in prof_disp], expected)
        # canonical.professional 原文（含标签/notes/highlights）不动，AI/审计仍可用。
        self.assertIn("非命结论", json.dumps(raw, ensure_ascii=False))
        self.assertGreaterEqual(json.dumps(raw, ensure_ascii=False).count("非命结论"), 30)
        # public_record 幂等且不改入参。
        rec = _record(art)
        snapshot = copy.deepcopy(rec)
        pub1 = ai_core.public_record(rec)
        pub2 = ai_core.public_record(rec)
        self.assertEqual(rec, snapshot)
        self.assertEqual(pub1["artifact"]["display"], pub2["artifact"]["display"])
        self.assertEqual(_tag_count(pub1["artifact"]["display"]), 0)
        self.assertEqual(_note_count(pub1["artifact"]["display"]), 1)
        self.assertEqual(pub1["artifact"]["canonical"]["professional"], raw)

    def test_new_qimen_display_has_no_tags_and_no_added_note(self):
        art = _new_qimen()
        disp = art["display"]
        raw = art["canonical"]["professional"]
        self.assertEqual(_tag_count(disp), 0)
        self.assertEqual(_note_count(disp), 0)
        self.assertNotIn(NOTE, json.dumps(disp, ensure_ascii=False))
        # 奇门专业层本就不带这些标签，展示层不应凭空加说明，章节顺序/数量保持。
        self.assertEqual(len([s for s in disp["sections"]
                              if s["title"].startswith(adapter._PROFESSIONAL_TITLE_PREFIX)]), 8)
        self.assertEqual(disp["sections"][-1]["title"], "说明")
        self.assertNotIn(NOTE, disp["sections"][-1]["lines"])
        pub = ai_core.public_record(_record(art, kind="qimen"))
        self.assertEqual(pub["artifact"]["display"], disp)
        self.assertEqual(_note_count(pub["artifact"]["display"]), 0)
        # canonical.professional 未被展示层清理改写。
        self.assertEqual(pub["artifact"]["canonical"]["professional"], raw)
        self.assertEqual(art["canonical"]["professional"], raw)

    def test_liuyao_without_professional_gets_no_note(self):
        real = adapter._kit.cast_liuyao

        def no_professional(**kwargs):
            doc = copy.deepcopy(real(**kwargs))
            doc["board"].pop("professional", None)
            return doc

        with mock.patch.object(adapter._kit, "cast_liuyao", side_effect=no_professional):
            art = _new_liuyao()
        self.assertIsNone(art["canonical"].get("professional"))
        disp = art["display"]
        # 无专业盘解：复用旧展示 5 节，不凭空追加「说明」节/汇总说明。
        self.assertEqual(len(disp["sections"]), 5)
        self.assertEqual(_tag_count(disp), 0)
        self.assertEqual(_note_count(disp), 0)
        self.assertNotIn(NOTE, json.dumps(disp, ensure_ascii=False))
        pub = ai_core.public_record(_record(art))
        self.assertEqual(_note_count(pub["artifact"]["display"]), 0)


class LegacyRecordAndIsolationTest(unittest.TestCase):

    def test_legacy_liuyao_public_record_cleans_output_but_keeps_disk_shape(self):
        art = _legacy_liuyao_artifact()
        raw_prof = copy.deepcopy(art["canonical"]["professional"])
        self.assertIn(TAG_HARD, json.dumps(art["display"], ensure_ascii=False))
        self.assertGreater(_tag_count(art["display"]), 0)
        rec = _record(art)
        snapshot = copy.deepcopy(rec)
        pub = ai_core.public_record(rec)
        # 不改入参；canonical 与 evidence 原样；说明只在「说明」节末尾加一次。
        self.assertEqual(rec, snapshot)
        disp = pub["artifact"]["display"]
        self.assertEqual(_tag_count(disp), 0)
        self.assertEqual(_note_count(disp), 1)
        self.assertEqual(pub["artifact"]["canonical"]["professional"], raw_prof)
        self.assertIn(TAG_HARD, json.dumps(pub["artifact"]["canonical"]["professional"], ensure_ascii=False))
        self.assertEqual(disp["evidence"], art["display"]["evidence"])
        self.assertEqual([s["title"] for s in disp["sections"]], [s["title"] for s in art["display"]["sections"]])
        old_note_lines = art["display"]["sections"][-1]["lines"]
        self.assertEqual(disp["sections"][-1]["lines"], old_note_lines + [NOTE])
        # 专业段正文/顺序与 raw canonical items 仅在标签处不同。
        raw_secs = raw_prof["sections"]
        got_prof = [s for s in disp["sections"]
                    if s["title"].startswith(adapter._PROFESSIONAL_TITLE_PREFIX)]
        self.assertEqual([s["title"] for s in got_prof],
                         [adapter._PROFESSIONAL_TITLE_PREFIX + s["title"] for s in raw_secs])
        self.assertEqual([s["lines"] for s in got_prof],
                         [[TAG_RE.sub("", item).strip() for item in s["items"]] for s in raw_secs])
        # 重复读取幂等。
        pub_again = ai_core.public_record(rec)
        self.assertEqual(pub_again["artifact"]["display"], disp)
        self.assertEqual(_note_count(pub_again["artifact"]["display"]), 1)

    def test_plan_account_text_untouched_even_if_it_contains_tags(self):
        tagged_line = "计划说明" + TAG_HARD
        for kind in ("plan", "account"):
            art = {
                "kind": kind,
                "question": "q",
                "display": {
                    "title": "T",
                    "sections": [
                        {"title": "专业盘解 · 不该被改", "lines": [tagged_line]},
                        {"title": "说明", "lines": ["原说明"]},
                    ],
                    "evidence": [{"id": "E1", "text": "证据"}],
                },
            }
            rec = _record(art, kind=kind)
            pub = ai_core.public_record(rec)
            self.assertEqual(pub["artifact"]["display"]["sections"],
                             [{"title": "专业盘解 · 不该被改", "lines": [tagged_line]},
                              {"title": "说明", "lines": ["原说明"]}])
            self.assertNotIn(NOTE, json.dumps(pub, ensure_ascii=False))
            self.assertNotIn("以上专业盘解均为传统规则机械推导", json.dumps(pub, ensure_ascii=False))

    def test_liuyao_without_tags_gets_no_note(self):
        art = {
            "kind": "liuyao",
            "question": "q",
            "display": {
                "title": "T",
                "sections": [
                    {"title": "专业盘解 · 普通", "lines": ["正文 1", "正文 2"]},
                    {"title": "说明", "lines": ["原说明"]},
                ],
                "evidence": [],
            },
        }
        pub = ai_core.public_record(_record(art))
        self.assertEqual(pub["artifact"]["display"], art["display"])
        self.assertNotIn(NOTE, json.dumps(pub, ensure_ascii=False))


class _HttpDisplayBase(_HttpBase):
    """复用 AI HTTP 测试基类（临时 board.json / 状态目录 / 随机端口，不触网）。"""

    def _create_legacy_liuyao(self):
        return ai_core.new_record("primary", "liuyao", _legacy_liuyao_artifact())


class HttpDisplayReadTest(_HttpDisplayBase):

    def test_history_detail_and_card_return_clean_display_for_legacy_record(self):
        rec = self._create_legacy_liuyao()
        rid = rec["id"]
        # 磁盘上仍是旧 display（未迁移）。
        raw = ai_core.get_record("primary", rid)
        self.assertGreater(_tag_count(raw["artifact"]["display"]), 0)
        self.assertIn(TAG_HARD, json.dumps(raw["artifact"]["display"], ensure_ascii=False))

        detail = self._ok(self._get("/api/ai/history/" + rid, cookie=self.primary))
        disp = detail["record"]["artifact"]["display"]
        self.assertEqual(_tag_count(disp), 0)
        self.assertEqual(_note_count(disp), 1)
        self.assertEqual(disp["sections"][-1]["lines"].count(NOTE), 1)
        self.assertIn("非命结论", json.dumps(detail["record"]["artifact"]["canonical"]["professional"],
                                         ensure_ascii=False))
        self.assertEqual(detail["record"]["artifact"]["display"]["evidence"],
                         raw["artifact"]["display"]["evidence"])

        card = self._ok(self._get("/api/ai/history/" + rid + "/card", cookie=self.primary))
        self.assertEqual(card["card"]["display"], disp)
        self.assertEqual(_tag_count(card["card"]["display"]), 0)
        self.assertEqual(_note_count(card["card"]["display"]), 1)

        # 再次读取不重复加说明，磁盘依旧不动。
        again = self._ok(self._get("/api/ai/history/" + rid, cookie=self.primary))
        self.assertEqual(again["record"]["artifact"]["display"], disp)
        raw_after = ai_core.get_record("primary", rid)
        self.assertGreater(_tag_count(raw_after["artifact"]["display"]), 0)

    def test_new_liuyao_record_via_http_is_clean_on_create_and_read(self):
        r = self._post("/api/divination/liuyao",
                       {"question": QUESTION, "method": "manual", "lines": LINES},
                       cookie=self.primary)
        j = self._ok(r)
        rec = j["record"]
        rid = rec["id"]
        disp = rec["artifact"]["display"]
        self.assertEqual(_tag_count(disp), 0)
        self.assertEqual(_note_count(disp), 1)
        self.assertIn("非命结论", json.dumps(rec["artifact"]["canonical"]["professional"],
                                         ensure_ascii=False))
        detail = self._ok(self._get("/api/ai/history/" + rid, cookie=self.primary))
        self.assertEqual(detail["record"]["artifact"]["display"], disp)
        self.assertEqual(_note_count(detail["record"]["artifact"]["display"]), 1)

    def test_new_qimen_record_via_http_has_no_tags_no_added_note(self):
        r = self._post("/api/divination/qimen",
                       {"question": QIMEN_QUESTION, "local_datetime": TIME},
                       cookie=self.primary)
        j = self._ok(r)
        rec = j["record"]
        disp = rec["artifact"]["display"]
        self.assertEqual(_tag_count(disp), 0)
        self.assertEqual(_note_count(disp), 0)
        self.assertNotIn(NOTE, json.dumps(disp, ensure_ascii=False))
        detail = self._ok(self._get("/api/ai/history/" + rec["id"], cookie=self.primary))
        self.assertEqual(detail["record"]["artifact"]["display"], disp)


if __name__ == "__main__":
    unittest.main()
