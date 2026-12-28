# -*- coding: utf-8 -*-
"""R16：divination_kit 0.2.0 后端接入测试（专业盘解 / 三法定局 / AI 重排同法）。

覆盖：
  * compute_qimen(ju_method)：默认拆补保持旧调用语义；三法参数校验与中文 400；
  * kit 调用始终带清洗后 question（trim + 前 200 字），artifact 顶层保留原文；
  * canonical【professional】落库 + display 专业盘解（奇门 8 节 / 六爻 9 节，前缀「专业盘解 · 」）；
  * 缺 professional 安全跳过；旧盘面/证据/业务兼容输出不改语义，旧 display 对象不被修改；
  * _kit_rebuild_board / kit_ai_bundle：奇门按原盘定局法 + 清洗 question 重排，六爻保持旧行为；
    payload/messages 仍走 kit 白名单（不含 professional / ju_method / 专业盘解文字）；
  * qimen_timing.build_timing：24 个候选全部沿用原盘 ju_method；
  * /api/divination/qimen：新字段 ju_method 白名单、类型/非法值 400（不调用 kit、不落库）。

运行：
    python3 -B -m unittest qc_board.tests.test_ai_r16_kit_backend -v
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

import divination_kit as kit  # noqa: E402
import divination_kit_adapter as adapter  # noqa: E402
import qimen_timing as qt  # noqa: E402
from test_ai_http import _HttpBase  # noqa: E402

QUESTION = "这个项目收益如何？"
QIMEN_QUESTION = "今天财运如何"
LINES = [9, 7, 8, 9, 7, 8]
TIME = "2026-12-27 12:00"
ISO = "2026-12-27T12:00:00+08:00"

PROFESSIONAL_PREFIX = "专业盘解 · "
JU_METHODS = (
    ("chai_bu", "拆补法", "chaibu"),
    ("zhi_run", "置闰法", "zhirun"),
    ("mao_shan", "茅山法", "maoshan"),
)


def _qimen_art(**kw):
    params = {"local_datetime": TIME}
    params.update(kw)
    return adapter.compute_qimen(QIMEN_QUESTION, **params)


def _record(art, kind="qimen", question=None):
    return {
        "id": "rec-1",
        "kind": kind,
        "question": art["question"] if question is None else question,
        "artifact": art,
        "created_at": art["created_at"],
    }


def _legacy_liuyao(question=QUESTION, lines=LINES, at=ISO):
    """旧规则引擎六爻（lines 需先归一为对象）；用于模拟缓存/旧记录分支。"""
    norm = adapter._normalize_input_lines(lines)
    return adapter._legacy.compute_liuyao(question, lines=[dict(r) for r in norm],
                                          method="manual", created_at=at)


def _professional_sections(display):
    return [s for s in display["sections"] if s["title"].startswith(PROFESSIONAL_PREFIX)]


def _assert_professional_matches_display(case, display, professional, prefix=PROFESSIONAL_PREFIX):
    """display 中的专业段必须与 kit professional 一一对应；R18 起仅去掉行内边界标签。"""
    got = [s for s in display["sections"] if s["title"].startswith(prefix)]
    want = professional["sections"]
    case.assertEqual([s["title"] for s in got], [prefix + s["title"] for s in want])
    # R18：display 展示层清理四类「〔…非命结论〕」标签；canonical.professional 原文不动。
    tag_re = re.compile(r"[〔【][^〔【〕】]*非命结论[〕】]")
    expected = [[tag_re.sub("", item).strip() for item in s["items"]] for s in want]
    case.assertEqual([s["lines"] for s in got], expected)
    case.assertTrue(all(isinstance(s["lines"], list) and s["lines"] for s in got))
    for s in got:
        for line in s["lines"]:
            case.assertNotIn("非命结论", line)
            case.assertNotIn("规则机械推导", line)
    # R18 汇总说明在整份 display 中只出现一次（若该记录确有标签被清理）。
    note_text = "注：以上专业盘解均为传统规则机械推导；口径差异与边界说明仅作提示，均为非命结论。"
    all_lines = [ln for sec in display.get("sections") or [] for ln in (sec.get("lines") or [])]
    if any("非命结论" in "\n".join(s.get("items") or []) for s in want if isinstance(s, dict)):
        case.assertEqual(all_lines.count(note_text), 1)


# --------------------------------------------------------------------------- #
# 一、奇门三法定局：参数校验、kit 调用、canonical/display 随法
# --------------------------------------------------------------------------- #
class QimenJuMethodTest(unittest.TestCase):

    def test_default_keeps_legacy_call_semantics_and_canonical(self):
        with mock.patch.object(kit, "cast_qimen", wraps=kit.cast_qimen) as spy:
            art = adapter.compute_qimen(QIMEN_QUESTION, local_datetime=TIME)
        kw = spy.call_args.kwargs
        # 默认：不传 ju_method（旧调用语义），仍始终传清洗后的 question 与时间。
        self.assertNotIn("ju_method", kw)
        self.assertEqual(kw.get("time"), ISO)
        self.assertEqual(kw.get("question"), QIMEN_QUESTION)
        can = art["canonical"]
        self.assertEqual(can["ju"]["name"], "阳遁4局下元")
        self.assertEqual(can["ju"]["method"], "chaibu")
        self.assertEqual(can["ju"]["method_code"], "chai_bu")
        self.assertEqual(can["ju"]["method_label"], "拆补法")
        self.assertEqual(can["school"], "shijia_zhuanpan_chaibu")
        disp = art["display"]
        self.assertEqual(disp["title"], "阳遁四局下元 · 时家奇门（拆补）")
        self.assertIn("拆补法", disp["sections"][0]["title"])
        self.assertIn("拆补法", disp["sections"][0]["lines"][0])
        self.assertEqual(disp["evidence"][0]["text"],
                         "局式：阳遁四局下元（拆补法，时家转盘）")
        self.assertEqual([e["id"] for e in disp["evidence"]],
                         ["E1", "E2", "E3", "E4", "E5"])
        self.assertEqual([e["id"] for e in can["evidence"]],
                         ["E1", "E2", "E3", "E4", "E5"])

    def test_three_methods_shape_canonical_display_and_evidence(self):
        direct = {}
        for code, label, legacy_method in JU_METHODS:
            with self.subTest(ju_method=code):
                with mock.patch.object(kit, "cast_qimen", wraps=kit.cast_qimen) as spy:
                    art = adapter.compute_qimen(QIMEN_QUESTION, local_datetime=TIME,
                                                ju_method=code)
                kw = spy.call_args.kwargs
                self.assertEqual(kw.get("ju_method"), code)
                self.assertEqual(kw.get("question"), QIMEN_QUESTION)
                self.assertEqual(kw.get("time"), ISO)
                can = art["canonical"]
                ju = can["ju"]
                self.assertEqual(ju["method_code"], code)
                self.assertEqual(ju["method_label"], label)
                self.assertEqual(ju["method"], legacy_method)
                self.assertEqual(can["school"],
                                 "shijia_zhuanpan_chaibu" if code == "chai_bu"
                                 else "shijia_zhuanpan_" + code)
                # 盘面确实是 kit 对应定局法的盘，而不是换标签。
                if code not in direct:
                    direct[code] = kit.cast_qimen(time=ISO, question=QIMEN_QUESTION,
                                                  ju_method=code)["board"]["method"]
                self.assertEqual(ju["number"], direct[code]["ju"])
                self.assertEqual(ju["dun_label"], direct[code]["dun"])
                self.assertEqual(ju["yuan_label"], direct[code]["yuan"])
                self.assertEqual(ju["name"], "%s%d局%s" % (
                    direct[code]["dun"], direct[code]["ju"], direct[code]["yuan"]))
                disp = art["display"]
                # 默认标题沿用简称「拆补」兼容旧展示；置闰/茅山用全称；起局段/说明/E1 用全称。
                if code == "chai_bu":
                    self.assertIn("拆补", disp["title"])
                else:
                    self.assertIn(label, disp["title"])
                self.assertIn(label, disp["sections"][0]["title"])
                self.assertIn(label, disp["sections"][0]["lines"][0])
                self.assertIn(label, disp["evidence"][0]["text"])
                note_titles = [s["title"] for s in disp["sections"]]
                note_lines = disp["sections"][note_titles.index("说明")]["lines"]
                self.assertTrue(any(label in ln and code in ln for ln in note_lines),
                                "说明段应写明实际定局法")
                self.assertEqual([e["id"] for e in disp["evidence"]],
                                 ["E1", "E2", "E3", "E4", "E5"])
                if code != "chai_bu":
                    # 旧标题/起局段/证据 E1 不再硬编码拆补。
                    self.assertNotIn("拆补", disp["title"])
                    self.assertNotIn("拆补", disp["sections"][0]["title"])
                    self.assertNotIn("拆补", disp["sections"][0]["lines"][0])
                    self.assertNotIn("拆补", disp["evidence"][0]["text"])
        # 三法确实得到不同盘（mao_shan 与拆补在 2026-12-27 12:00 不同局）。
        self.assertNotEqual(direct["chai_bu"]["ju"], direct["mao_shan"]["ju"])

    def test_invalid_ju_method_is_bad_request_before_cast(self):
        for bad in ("foo", "", "  ", "CHAIBU", "拆补法", 1, True, ["mao_shan"],
                    {"code": "mao_shan"}, 0):
            with self.subTest(ju_method=bad):
                with mock.patch.object(kit, "cast_qimen",
                                       wraps=kit.cast_qimen) as spy:
                    with self.assertRaises(adapter._legacy.DivinationError) as ctx:
                        adapter.compute_qimen(QIMEN_QUESTION, local_datetime=TIME,
                                              ju_method=bad)
                self.assertEqual(ctx.exception.code, "bad_request")
                self.assertIn("ju_method", str(ctx.exception))
                self.assertIn("chai_bu", str(ctx.exception))
                # 校验在排盘前完成：kit 一次都不应被调用。
                spy.assert_not_called()

    def test_kit_receives_cleaned_question_but_artifact_keeps_original(self):
        raw = "  " + "测" * 230 + "  "
        with mock.patch.object(kit, "cast_qimen", wraps=kit.cast_qimen) as spy:
            art = adapter.compute_qimen(raw, local_datetime=TIME,
                                        ju_method="mao_shan")
        kw = spy.call_args.kwargs
        self.assertEqual(kw.get("question"), ("测" * 230)[:200])
        self.assertEqual(len(kw.get("question")), 200)
        self.assertEqual(kw.get("ju_method"), "mao_shan")
        self.assertEqual(art["question"], raw)
        self.assertEqual(art["canonical"]["ju"]["method_code"], "mao_shan")

    def test_canonical_and_display_carry_kit_professional(self):
        for code, _label, _legacy in JU_METHODS:
            with self.subTest(ju_method=code):
                art = _qimen_art(ju_method=code)
                can = art["canonical"]
                direct = kit.cast_qimen(time=ISO, question=QIMEN_QUESTION,
                                        ju_method=code)["board"]
                self.assertIn("professional", can)
                self.assertEqual(can["professional"], direct["professional"])
                prof = can["professional"]
                self.assertEqual(len(prof["sections"]), 8)
                _assert_professional_matches_display(self, art["display"], prof)
                titles = [s["title"] for s in art["display"]["sections"]]
                self.assertIn("说明", titles)
                first_prof = PROFESSIONAL_PREFIX + prof["sections"][0]["title"]
                self.assertLess(titles.index(first_prof), titles.index("说明"))
                # 证据条数保持 E1–E5，不因专业层新增编号。
                self.assertEqual([e["id"] for e in art["display"]["evidence"]],
                                 ["E1", "E2", "E3", "E4", "E5"])
                self.assertEqual(len(can["evidence"]), 5)

    def test_missing_professional_is_skipped_safely(self):
        real = kit.cast_qimen

        def no_professional(**kwargs):
            doc = copy.deepcopy(real(**kwargs))
            doc["board"].pop("professional", None)
            return doc

        with mock.patch.object(kit, "cast_qimen", side_effect=no_professional):
            art = adapter.compute_qimen(QIMEN_QUESTION, local_datetime=TIME,
                                        ju_method="mao_shan")
        can = art["canonical"]
        self.assertIsNone(can.get("professional"))
        self.assertEqual(_professional_sections(art["display"]), [])
        self.assertIn("说明", [s["title"] for s in art["display"]["sections"]])
        self.assertEqual([e["id"] for e in art["display"]["evidence"]],
                         ["E1", "E2", "E3", "E4", "E5"])
        # 旧记录/no professional 的 canonical 也能直接构建展示。
        can2 = copy.deepcopy(can)
        disp2 = adapter._qimen_display(can2)
        self.assertEqual(_professional_sections(disp2), [])
        # 畸形 professional 安全跳过。
        can3 = copy.deepcopy(can)
        can3["professional"] = {"sections": "bad"}
        self.assertEqual(_professional_sections(adapter._qimen_display(can3)), [])


# --------------------------------------------------------------------------- #
# 二、六爻专业盘解：legacy 兼容分支与 kit 分支都追加、不改旧对象
# --------------------------------------------------------------------------- #
class LiuyaoProfessionalTest(unittest.TestCase):

    def test_kit_branch_stores_professional_and_appends_9_sections(self):
        art = adapter.compute_liuyao(QUESTION, lines=LINES, method="manual",
                                     created_at=TIME)
        can = art["canonical"]
        self.assertEqual(can["compat"]["legacy"], "match")
        self.assertEqual(can["compat"]["legacy_business"], "reused")
        direct = kit.cast_liuyao(question=QUESTION, time=ISO, lines=LINES)["board"]
        self.assertIn("professional", can)
        self.assertEqual(can["professional"], direct["professional"])
        prof = can["professional"]
        self.assertEqual(len(prof["sections"]), 9)
        _assert_professional_matches_display(self, art["display"], prof)
        self.assertEqual(len(_professional_sections(art["display"])), 9)
        # 旧盘面/证据/业务兼容输出不改语义。
        self.assertEqual(can["ben_gua"]["name"], "兑为泽")
        self.assertEqual(art["display"]["title"], "兑为泽（变 坎为水）")

    def test_reuse_branch_does_not_mutate_old_display_object(self):
        old = _legacy_liuyao()
        before = copy.deepcopy(old["display"])
        before_len = len(old["display"]["sections"])
        with mock.patch.object(adapter._legacy, "compute_liuyao", return_value=old):
            art = adapter.compute_liuyao(QUESTION, lines=LINES, method="manual",
                                         created_at=TIME)
        self.assertEqual(old["display"], before, "旧 display 对象被原地修改")
        self.assertEqual(len(old["display"]["sections"]), before_len)
        self.assertEqual(before_len, 5)
        can = art["canonical"]
        self.assertEqual(can["compat"]["legacy_business"], "reused")
        disp = art["display"]
        self.assertIsNot(disp, old["display"])
        for key in ("title", "subtitle", "tone", "tone_label", "evidence"):
            self.assertEqual(disp[key], before[key], key)
        self.assertEqual(disp["sections"][:before_len], before["sections"])
        # R16：旧 5 节 + 专业盘解 9 节；R18：旧盘无「说明」节时末尾追加 1 个汇总说明节。
        self.assertEqual(len(disp["sections"]), before_len + 9 + 1)
        self.assertEqual(disp["sections"][-1]["title"], "说明")
        self.assertEqual(len(disp["sections"][-1]["lines"]), 1)
        _assert_professional_matches_display(self, disp, can["professional"])
        # 业务字段（用神/倾向/证据）仍沿用旧 engine。
        self.assertEqual(can["tendency"], old["canonical"]["tendency"])
        self.assertEqual(can["evidence"], old["canonical"]["evidence"])

    def test_mismatch_branch_uses_kit_display_with_professional(self):
        old = copy.deepcopy(_legacy_liuyao())
        old["canonical"]["ben_gua"]["name"] = "乾为天"
        old["display"]["title"] = "旧标题（不应出现）"
        with mock.patch.object(adapter._legacy, "compute_liuyao", return_value=old):
            art = adapter.compute_liuyao(QUESTION, lines=LINES, method="manual",
                                         created_at=TIME)
        can = art["canonical"]
        self.assertEqual(can["compat"]["legacy"], "mismatch")
        self.assertEqual(can["compat"]["legacy_business"], "not_reused")
        self.assertEqual(len(can["professional"]["sections"]), 9)
        _assert_professional_matches_display(self, art["display"],
                                             can["professional"])
        self.assertNotEqual(art["display"]["title"], "旧标题（不应出现）")

    def test_missing_professional_on_liuyao_is_skipped_safely(self):
        real = kit.cast_liuyao

        def no_professional(**kwargs):
            doc = copy.deepcopy(real(**kwargs))
            doc["board"].pop("professional", None)
            return doc

        with mock.patch.object(kit, "cast_liuyao", side_effect=no_professional):
            art = adapter.compute_liuyao(QUESTION, lines=LINES, method="manual",
                                         created_at=TIME)
        self.assertIsNone(art["canonical"].get("professional"))
        self.assertEqual(_professional_sections(art["display"]), [])
        self.assertEqual(len(art["display"]["sections"]), 5)
        self.assertEqual(art["display"]["title"], "兑为泽（变 坎为水）")


# --------------------------------------------------------------------------- #
# 三、AI 重排：奇门同法 + 清洗 question；六爻旧行为；白名单不含专业层
# --------------------------------------------------------------------------- #
class KitRebuildAndBundleWhitelistTest(unittest.TestCase):

    def test_qimen_bundle_rebuild_uses_record_method_and_cleaned_question(self):
        raw = "  " + "今" * 230 + "  "
        for code in ("mao_shan", "zhi_run"):
            with self.subTest(ju_method=code):
                art = adapter.compute_qimen(raw, local_datetime=TIME, ju_method=code)
                rec = _record(art, kind="qimen", question=raw)
                with mock.patch.object(kit, "cast_qimen",
                                       wraps=kit.cast_qimen) as spy:
                    bundle = adapter.kit_ai_bundle(rec)
                kw = spy.call_args.kwargs
                self.assertEqual(kw.get("ju_method"), code)
                self.assertEqual(kw.get("question"), ("今" * 230)[:200])
                self.assertEqual(kw.get("time"), art["created_at"])
                board = adapter._kit_rebuild_board("qimen", art)
                self.assertEqual(board.get("ju_method"), code)
                # AI 重排得到的是同法盘（局数与起盘记录一致）。
                self.assertEqual(board["method"]["ju"],
                                 art["canonical"]["ju"]["number"])
                self.assertEqual(board["method"]["yuan"],
                                 art["canonical"]["ju"]["yuan_label"])
                self.assertEqual(bundle["kind"], "qimen")

    def test_qimen_legacy_record_method_fallback(self):
        cases = (
            ({"method": "zhirun"}, "zhi_run"),
            ({"method": "maoshan"}, "mao_shan"),
            ({"method": "chaibu"}, "chai_bu"),
            ({"method": "unknown"}, "chai_bu"),
            ({}, "chai_bu"),
        )
        for extra, want in cases:
            with self.subTest(extra=extra):
                art = adapter.compute_qimen(QIMEN_QUESTION, local_datetime=TIME,
                                            ju_method="mao_shan")
                art = copy.deepcopy(art)
                art["canonical"]["ju"].pop("method_code", None)
                art["canonical"]["ju"].pop("method_label", None)
                art["canonical"]["ju"].pop("method", None)
                art["canonical"]["ju"].update(extra)
                rec = _record(art, kind="qimen")
                with mock.patch.object(kit, "cast_qimen",
                                       wraps=kit.cast_qimen) as spy:
                    adapter.kit_ai_bundle(rec)
                self.assertEqual(spy.call_args.kwargs.get("ju_method"), want)
                self.assertEqual(spy.call_args.kwargs.get("question"),
                                 QIMEN_QUESTION)

    def test_qimen_bundle_whitelist_excludes_professional_and_ju_method(self):
        art = _qimen_art(ju_method="mao_shan")
        prof = art["canonical"]["professional"]
        sample_item = prof["sections"][0]["items"][0]
        rec = _record(art, kind="qimen")
        with mock.patch.object(kit, "cast_qimen", wraps=kit.cast_qimen):
            bundle = adapter.kit_ai_bundle(rec)
        self.assertLessEqual(set(bundle["payload"].keys()),
                             {"module", "board", "local", "context", "timing"})
        blob = json.dumps(bundle, ensure_ascii=False)
        for needle in ("professional", "ju_method", "专业盘解", "定局法",
                       sample_item):
            self.assertNotIn(needle, blob)
        self.assertNotIn("professional", bundle["payload"]["board"])
        self.assertEqual(art["canonical"]["professional"], prof,
                         "bundle 构建不应修改原记录 canonical")

    def test_liuyao_bundle_rebuild_keeps_legacy_behavior_and_whitelist(self):
        art = adapter.compute_liuyao(QUESTION, lines=LINES, method="manual",
                                     created_at=TIME)
        prof = art["canonical"]["professional"]
        rec = _record(art, kind="liuyao")
        with mock.patch.object(kit, "cast_liuyao", wraps=kit.cast_liuyao) as spy, \
                mock.patch.object(kit, "cast_qimen", wraps=kit.cast_qimen) as qspy:
            bundle = adapter.kit_ai_bundle(rec)
        kw = spy.call_args.kwargs
        self.assertEqual(kw.get("lines"), LINES)
        self.assertEqual(kw.get("mode"), "manual")
        self.assertEqual(kw.get("question"), QUESTION)
        self.assertNotIn("coin_lines", kw)
        self.assertFalse(qspy.called)
        blob = json.dumps(bundle, ensure_ascii=False)
        for needle in ("professional", "专业盘解",
                       prof["sections"][0]["title"],
                       prof["sections"][0]["items"][0]):
            self.assertNotIn(needle, blob)
        self.assertEqual(art["canonical"]["professional"], prof)

    def test_old_records_without_professional_still_bundle_and_display(self):
        # kit 0.2.0 之前落库的老记录：canonical 无 professional、ju 无 method_code/method_label。
        old_qm = copy.deepcopy(_qimen_art())
        old_qm["canonical"].pop("professional", None)
        for key in ("method_code", "method_label", "method"):
            old_qm["canonical"]["ju"].pop(key, None)
        old_qm["display"]["sections"] = [
            s for s in old_qm["display"]["sections"]
            if not s["title"].startswith(PROFESSIONAL_PREFIX)]
        bundle = adapter.kit_ai_bundle(_record(old_qm, kind="qimen"))
        self.assertEqual(bundle["kind"], "qimen")
        disp = adapter._qimen_display(old_qm["canonical"])
        self.assertEqual([e["id"] for e in disp["evidence"]],
                         ["E1", "E2", "E3", "E4", "E5"])
        self.assertIn("说明", [s["title"] for s in disp["sections"]])
        self.assertEqual(_professional_sections(disp), [])
        self.assertNotIn("professional", json.dumps(bundle, ensure_ascii=False))

        old_ly = adapter.compute_liuyao(QUESTION, lines=LINES, method="manual",
                                        created_at=TIME)
        old_ly = copy.deepcopy(old_ly)
        old_ly["canonical"].pop("professional", None)
        old_ly["display"]["sections"] = [
            s for s in old_ly["display"]["sections"]
            if not s["title"].startswith(PROFESSIONAL_PREFIX)]
        bundle2 = adapter.kit_ai_bundle(_record(old_ly, kind="liuyao"))
        self.assertEqual(bundle2["kind"], "liuyao")
        self.assertNotIn("专业盘解", json.dumps(bundle2, ensure_ascii=False))


# --------------------------------------------------------------------------- #
# 四、择时：24 个候选全部沿用原盘定局法
# --------------------------------------------------------------------------- #
class QimenTimingMethodTest(unittest.TestCase):

    def _run_timing(self, art, question="今天财运如何"):
        rec = _record(art, kind="qimen", question=question)
        seen = []

        def fake_compute(question, local_datetime=None, created_at=None,
                         tz="Asia/Shanghai", ju_method=None):
            seen.append((question, local_datetime, ju_method))
            return {"canonical": art["canonical"]}

        with mock.patch.object(adapter, "compute_qimen", side_effect=fake_compute):
            timing = qt.build_timing(rec, art, question)
        return timing, seen

    def test_all_24_candidates_keep_non_default_method_and_question(self):
        for code in ("zhi_run", "mao_shan"):
            with self.subTest(ju_method=code):
                art = adapter.compute_qimen(QIMEN_QUESTION,
                                            local_datetime="2026-12-28 14:30",
                                            ju_method=code)
                timing, seen = self._run_timing(art)
                self.assertEqual(len(seen), 24)
                self.assertEqual([s[0] for s in seen], [QIMEN_QUESTION] * 24)
                self.assertEqual([s[2] for s in seen], [code] * 24)
                self.assertEqual(seen[0][1], "2026-12-28 15:00")
                self.assertEqual(seen[-1][1], "2026-12-30 13:00")
                self.assertEqual(len(timing["candidates"]), 8)
                self.assertEqual(timing["window"]["start"],
                                 "2026-12-28T15:00:00+08:00")

    def test_default_and_legacy_records_map_to_expected_method(self):
        art = adapter.compute_qimen(QIMEN_QUESTION, local_datetime="2026-12-28 14:30")
        _timing, seen = self._run_timing(art)
        self.assertEqual([s[2] for s in seen], ["chai_bu"] * 24)

        # 旧记录无 method_code：由 ju.method 映射。
        legacy = copy.deepcopy(art)
        legacy["canonical"]["ju"].pop("method_code", None)
        legacy["canonical"]["ju"].pop("method_label", None)
        legacy["canonical"]["ju"]["method"] = "zhirun"
        _timing, seen = self._run_timing(legacy)
        self.assertEqual([s[2] for s in seen], ["zhi_run"] * 24)

        # 更旧记录连 method 都没有：缺省拆补。
        older = copy.deepcopy(art)
        older["canonical"]["ju"].pop("method_code", None)
        older["canonical"]["ju"].pop("method_label", None)
        older["canonical"]["ju"].pop("method", None)
        _timing, seen = self._run_timing(older)
        self.assertEqual([s[2] for s in seen], ["chai_bu"] * 24)

    def test_real_engine_non_default_timing_candidates_same_method(self):
        art = adapter.compute_qimen(
            QIMEN_QUESTION, local_datetime="2026-12-28 14:30", ju_method="mao_shan")
        rec = _record(art, kind="qimen")
        timing = qt.build_timing(rec, art, QIMEN_QUESTION)
        self.assertEqual(timing["mode"], "qimen_timing")
        self.assertEqual(len(timing["candidates"]), 8)
        self.assertTrue(all(c["reasons"] for c in timing["candidates"]))
        again = qt.build_timing(rec, art, QIMEN_QUESTION)
        self.assertEqual(json.dumps(timing, ensure_ascii=False, sort_keys=True),
                         json.dumps(again, ensure_ascii=False, sort_keys=True))


# --------------------------------------------------------------------------- #
# 五、HTTP：/api/divination/qimen 新字段 ju_method
# --------------------------------------------------------------------------- #
class QimenJuMethodHttpTest(_HttpBase):

    def test_http_accepts_ju_method_and_persists_method(self):
        with mock.patch.object(kit, "cast_qimen", wraps=kit.cast_qimen) as spy:
            j = self._ok(self._post("/api/divination/qimen", {
                "question": QIMEN_QUESTION, "local_datetime": TIME,
                "ju_method": "mao_shan",
            }, cookie=self.primary))
        kw = spy.call_args.kwargs
        self.assertEqual(kw.get("ju_method"), "mao_shan")
        self.assertEqual(kw.get("question"), QIMEN_QUESTION)
        rec = j["record"]
        art = rec["artifact"]
        self.assertEqual(rec["question"], QIMEN_QUESTION)
        self.assertEqual(art["question"], QIMEN_QUESTION)
        can = art["canonical"]
        self.assertEqual(can["ju"]["method_code"], "mao_shan")
        self.assertEqual(can["ju"]["method_label"], "茅山法")
        self.assertEqual(can["ju"]["method"], "maoshan")
        self.assertEqual(can["school"], "shijia_zhuanpan_mao_shan")
        disp = art["display"]
        self.assertIn("茅山法", disp["title"])
        self.assertIn("茅山法", disp["evidence"][0]["text"])
        self.assertEqual([e["id"] for e in disp["evidence"]],
                         ["E1", "E2", "E3", "E4", "E5"])
        self.assertEqual(len(can["professional"]["sections"]), 8)
        self.assertEqual(len(_professional_sections(disp)), 8)
        # 落库后 history 仍保留同法与专业层。
        self.assertEqual(self._history(query="?kind=qimen")["total"], 1)
        d = self._ok(self._get("/api/ai/history/" + j["record"]["id"],
                               cookie=self.primary))
        hist = d["record"]["artifact"]
        self.assertEqual(hist["canonical"]["ju"]["method_code"], "mao_shan")
        self.assertIn("professional", hist["canonical"])

    def test_http_zhi_run_uses_same_method_in_kit_call_and_display(self):
        with mock.patch.object(kit, "cast_qimen", wraps=kit.cast_qimen) as spy:
            j = self._ok(self._post("/api/divination/qimen", {
                "question": QIMEN_QUESTION, "ju_method": "zhi_run",
            }, cookie=self.primary))
        self.assertEqual(spy.call_args.kwargs.get("ju_method"), "zhi_run")
        art = j["record"]["artifact"]
        self.assertEqual(art["canonical"]["ju"]["method_code"], "zhi_run")
        self.assertEqual(art["canonical"]["ju"]["method_label"], "置闰法")
        self.assertIn("置闰法", art["display"]["title"])
        self.assertIn("置闰法", art["display"]["evidence"][0]["text"])
        self.assertNotIn("拆补", art["display"]["title"])

    def test_http_omitted_or_null_ju_method_keeps_default(self):
        with mock.patch.object(kit, "cast_qimen", wraps=kit.cast_qimen) as spy:
            j1 = self._ok(self._post("/api/divination/qimen", {
                "question": QIMEN_QUESTION, "local_datetime": TIME,
            }, cookie=self.primary))
            j2 = self._ok(self._post("/api/divination/qimen", {
                "question": QIMEN_QUESTION, "local_datetime": TIME,
                "ju_method": None,
            }, cookie=self.primary))
        self.assertEqual(spy.call_count, 2)
        for call in spy.call_args_list:
            self.assertNotIn("ju_method", call.kwargs)
            self.assertEqual(call.kwargs.get("question"), QIMEN_QUESTION)
        for j in (j1, j2):
            can = j["record"]["artifact"]["canonical"]
            self.assertEqual(can["ju"]["method_code"], "chai_bu")
            self.assertEqual(can["ju"]["method"], "chaibu")
            self.assertEqual(can["ju"]["method_label"], "拆补法")
            self.assertEqual(j["record"]["artifact"]["display"]["title"],
                             "阳遁四局下元 · 时家奇门（拆补）")

    def test_http_invalid_ju_method_400_without_casting_or_persisting(self):
        bad_values = ("foo", "", "  ", "CHAIBU", "拆补法", 1, 0, True, 1.5,
                      ["mao_shan"], {"code": "mao_shan"})
        with mock.patch.object(kit, "cast_qimen", wraps=kit.cast_qimen) as spy:
            for bad in bad_values:
                with self.subTest(ju_method=bad):
                    j = self._err(self._post("/api/divination/qimen", {
                        "question": QIMEN_QUESTION, "local_datetime": TIME,
                        "ju_method": bad,
                    }, cookie=self.primary), 400, "bad_request")
                    msg = j["error"]["message"]
                    self.assertIn("ju_method", msg)
                    self.assertIn("拆补法", msg)
                    self.assertIn("置闰法", msg)
                    self.assertIn("茅山法", msg)
            spy.assert_not_called()
        self.assertEqual(self._history()["total"], 0)

    def test_http_whitelist_still_rejects_unknown_fields_and_bad_question(self):
        with mock.patch.object(kit, "cast_qimen", wraps=kit.cast_qimen) as spy:
            self._err(self._post("/api/divination/qimen", {
                "question": QIMEN_QUESTION, "ju_method": "chai_bu",
                "unknown_field": 1,
            }, cookie=self.primary), 400, "unexpected_field")
            self._err(self._post("/api/divination/qimen", {
                "question": "   ", "local_datetime": TIME,
            }, cookie=self.primary), 400, "bad_request")
            self._err(self._post("/api/divination/qimen", {
                "question": QIMEN_QUESTION, "local_datetime": 123,
            }, cookie=self.primary), 400, "bad_request")
            spy.assert_not_called()
        self.assertEqual(self._history()["total"], 0)


if __name__ == "__main__":
    unittest.main()
