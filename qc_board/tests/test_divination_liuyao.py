# -*- coding: utf-8 -*-
"""六爻 rule-engine regression tests: artifact shape, 纳甲/世应/六亲/六神,
动变卦, 用神映射, 倾向评分输出. Fully offline (lunar-python vendored).

Run:
    python3 -B -m unittest qc_board.tests.test_divination_liuyao -v
or:
    python3 -B qc_board/tests/test_divination_liuyao.py -v

测试基准卦：火水未济（下坎 0,1,0 / 上离 1,0,1），离宫三世卦，世3应6。
纳甲（本卦上下卦）：戊寅 戊辰 戊午 / 己酉 己未 己巳
六亲（离宫属火）： 父母 子孙 兄弟 / 妻财 子孙 兄弟
六神（乙日青龙起）：青龙 朱雀 勾陈 / 螣蛇 白虎 玄武
"""
import unittest

from qc_board.divination import (
    DivinationError,
    compute_liuyao,
)

WEIJI = [0, 1, 0, 1, 0, 1]          # 火水未济（下坎上离）
NAJIA = ["戊寅", "戊辰", "戊午", "己酉", "己未", "己巳"]
LIUQIN = ["父母", "子孙", "兄弟", "妻财", "子孙", "兄弟"]
SPIRITS = ["青龙", "朱雀", "勾陈", "螣蛇", "白虎", "玄武"]


def _manual(pols):
    return [{"four": 8 if p == 0 else 7} for p in pols]


def _compute(question, pols=WEIJI, method="manual", **kw):
    kw.setdefault("created_at", "2026-12-27 12:00")
    return compute_liuyao(question, lines=_manual(pols), method=method, **kw)


# ---------------------------------------------------------------------------
# 输出形状（契约 §1.5 / §2 shape）
# ---------------------------------------------------------------------------
class TestLiuyaoShape(unittest.TestCase):

    def test_artifact_shape(self):
        art = _compute("本直播计划收益如何？")
        self.assertEqual(art["schema"], "qc.divination/1")
        self.assertEqual(art["kind"], "liuyao")
        self.assertEqual(art["engine_version"], "rules-0.2.0")
        self.assertIn("question", art)
        self.assertIn("created_at", art)
        self.assertIn("display", art)
        can = art["canonical"]
        for key in ("calendar", "ben_gua", "bian_gua", "yong_shen",
                    "tendency", "evidence", "uncertainties",
                    "question_type", "rule_versions"):
            self.assertIn(key, can, key)
        rv = can["rule_versions"]
        self.assertEqual(rv["calendar"], "lunar-python==1.5.0")
        self.assertEqual(rv["liuyao_rules"], "LY-1.0.0")

    def test_calendar_shape(self):
        cal = _compute("本直播计划收益如何？")["canonical"]["calendar"]
        for key in ("asked_at", "effective_date", "year_pillar",
                    "month_pillar", "day_pillar", "hour_pillar",
                    "month_branch", "day_stem", "day_branch",
                    "zhixing", "day_xun_kong"):
            self.assertIn(key, cal, key)
        self.assertEqual(cal["day_pillar"], "乙亥")
        self.assertEqual(cal["hour_pillar"], "壬午")
        self.assertEqual(cal["day_branch"], "亥")
        # 引擎按旬空地支列表输出（与奇门 xun.day_xun_kong 一致）
        self.assertEqual(cal["day_xun_kong"], ["申", "酉"])

    def test_display_shape(self):
        dsp = _compute("本直播计划收益如何？")["display"]
        for key in ("title", "subtitle", "tone", "tone_label",
                    "sections", "evidence"):
            self.assertIn(key, dsp, key)
        self.assertIn(dsp["tone"], ("favorable", "neutral", "caution"))
        self.assertTrue(dsp["sections"])
        self.assertTrue(dsp["evidence"])

    def test_tendency_shape(self):
        t = _compute("本直播计划收益如何？")["canonical"]["tendency"]
        for key in ("tier", "score", "score_capped", "ruleset"):
            self.assertIn(key, t, key)
        self.assertIn(t["tier"], ("偏有利", "中性", "需重点准备"))
        self.assertIsInstance(t["score"], (int, float))
        self.assertIsInstance(t["score_capped"], (int, float))


# ---------------------------------------------------------------------------
# 纳甲 / 世应 / 六亲 / 六神（火水未济 = 离宫三世卦）
# ---------------------------------------------------------------------------
class TestNajiaShiYingLiuQin(unittest.TestCase):

    def setUp(self):
        self.bg = _compute("本直播计划收益如何？")["canonical"]["ben_gua"]
        self.lines = self.bg["lines"]

    def test_gua_name_and_palace(self):
        self.assertEqual(self.bg["name"], "火水未济")
        self.assertEqual(self.bg["palace"], "离")           # 离宫
        self.assertEqual(self.bg["palace_element"], "火")
        self.assertEqual(self.bg["lower_trigram"], "坎")
        self.assertEqual(self.bg["upper_trigram"], "离")
        self.assertEqual(self.bg["shi_line"], 3)           # 三世卦
        self.assertEqual(self.bg["ying_line"], 6)

    def test_shiyin_line_flags(self):
        shi = [l for l in self.lines if l["is_shi"]]
        ying = [l for l in self.lines if l["is_ying"]]
        self.assertEqual(len(shi), 1)
        self.assertEqual(len(ying), 1)
        self.assertEqual(shi[0]["position"], 3)
        self.assertEqual(ying[0]["position"], 6)

    def test_najia_stems_branches(self):
        for line, want in zip(self.lines, NAJIA):
            self.assertEqual(line["stem"] + line["branch"], want,
                             "line %d" % line["position"])

    def test_liuqin_relatives(self):
        for line, want in zip(self.lines, LIUQIN):
            self.assertEqual(line["relative"], want,
                             "line %d" % line["position"])

    def test_liu_shen_spirits(self):
        for line, want in zip(self.lines, SPIRITS):
            self.assertEqual(line["six_spirit"], want,
                             "line %d" % line["position"])

    def test_polarity_and_value(self):
        for line in self.lines:
            want = WEIJI[line["position"] - 1]
            self.assertEqual(line["polarity"], want,
                             "line %d" % line["position"])
            self.assertEqual(line["value"], 8 if want == 0 else 7)


# ---------------------------------------------------------------------------
# 动爻 / 变卦
# ---------------------------------------------------------------------------
class TestDongBian(unittest.TestCase):

    def test_moving_lines_build_bian_gua(self):
        # 初爻老阳(9)动 -> 变少阴；其余静
        art = compute_liuyao(
            "本直播计划收益如何？",
            lines=[{"four": 9}, {"four": 8}, {"four": 8},
                   {"four": 7}, {"four": 7}, {"four": 7}],
            method="manual",
            created_at="2026-12-27 12:00",
        )
        bg = art["canonical"]["ben_gua"]
        bi = art["canonical"]["bian_gua"]
        self.assertTrue(bg["lines"][0]["moving"])
        self.assertFalse(bg["lines"][1]["moving"])
        self.assertEqual(bg["lines"][0]["value"], 9)      # 老阳
        self.assertEqual(bg["lines"][0]["polarity"], 1)
        self.assertEqual(bi["lines"][0]["polarity"], 0)   # 动而变阴
        self.assertTrue(bi["lines"][0]["from_moving"])
        self.assertFalse(bi["lines"][1]["from_moving"])
        self.assertNotEqual(bi["name"], bg["name"])       # 变卦: 风火家人

    def test_all_static_copies_ben(self):
        art = _compute("本直播计划收益如何？")
        bg = art["canonical"]["ben_gua"]
        bi = art["canonical"]["bian_gua"]
        self.assertEqual(bg["name"], bi["name"])
        for l in bi["lines"]:
            self.assertFalse(l["from_moving"])


# ---------------------------------------------------------------------------
# 用神映射（契约 §5.1 初稿）
# ---------------------------------------------------------------------------
class TestYongShen(unittest.TestCase):

    def test_roi_uses_wife_cai(self):
        ys = _compute("本直播计划收益如何？")["canonical"]["yong_shen"]
        self.assertEqual(ys["question_type"], "roi")
        self.assertEqual(ys["role"], "wife_cai")          # 收益 -> 妻财
        self.assertEqual(ys["primary_line"], 3)           # 四爻 己酉金 妻财
        self.assertEqual(ys["candidate_lines"], [3])
        self.assertFalse(ys["hidden"])

    def test_scale_uses_zi_sun(self):
        ys = _compute("本计划起量扩量可行性如何？")["canonical"]["yong_shen"]
        self.assertEqual(ys["question_type"], "scale")
        self.assertEqual(ys["role"], "zi_sun")            # 规模 -> 子孙
        self.assertEqual(ys["primary_line"], 1)           # 二爻 戊辰土 子孙
        self.assertIn(1, ys["candidate_lines"])

    def test_asset_uses_fu_mu(self):
        ys = _compute("本次投放素材内容如何？")["canonical"]["yong_shen"]
        self.assertEqual(ys["question_type"], "asset")
        self.assertEqual(ys["role"], "fu_mu")             # 资产 -> 父母
        self.assertEqual(ys["primary_line"], 0)           # 初爻 戊寅木 父母

    def test_review_and_competition_use_shi(self):
        for q in ("本次素材审核风险如何？", "本次投放竞争情况如何？"):
            ys = _compute(q)["canonical"]["yong_shen"]
            self.assertEqual(ys["primary_line"], 2)       # 用神 = 世爻(三爻)

    def test_kitchen_sink_two_xian_pick_lower(self):
        # 两现时按初稿规则平手取爻位低（子孙两现：二爻 vs 五爻 -> 二爻）
        ys = _compute("本计划起量扩量可行性如何？")["canonical"]["yong_shen"]
        self.assertLess(ys["primary_line"], 5)            # 子孙两现于 1, 4


# ---------------------------------------------------------------------------
# 证据 / 不确定性 / 倾向
# ---------------------------------------------------------------------------
class TestEvidenceTendency(unittest.TestCase):

    def test_evidence_and_uncertainties_present(self):
        can = _compute("本直播计划收益如何？")["canonical"]
        self.assertTrue(can["evidence"])
        self.assertTrue(can["uncertainties"])             # 必须至少1条不确定性
        ids = [e["id"] for e in can["evidence"]]
        self.assertEqual(ids, sorted(ids))
        self.assertTrue(all(i.startswith("E") for i in ids))
        for e in can["evidence"]:
            for key in ("rule_id", "category", "delta", "text"):
                self.assertIn(key, e, key)
            self.assertIn("target_line", e)

    def test_tendency_tier_matches_score(self):
        t = _compute("本直播计划收益如何？")["canonical"]["tendency"]
        s = t["score"]
        if s >= 3:
            self.assertEqual(t["tier"], "偏有利")
        elif s <= -3:
            self.assertEqual(t["tier"], "需重点准备")
        else:
            self.assertEqual(t["tier"], "中性")

    def test_unclassified_question_is_neutral(self):
        art = _compute("随便问问天气如何？")
        can = art["canonical"]
        self.assertEqual(can["question_type"], None)
        self.assertIsNone(can["yong_shen"])
        self.assertIsNone(can["tendency"])
        self.assertTrue(can["uncertainties"])
        self.assertEqual(art["display"]["tone"], "neutral")


# ---------------------------------------------------------------------------
# 错误路径（与 compute_liuyao 一致的校验）
# ---------------------------------------------------------------------------
class TestLiuyaoErrors(unittest.TestCase):

    def test_bad_method(self):
        with self.assertRaises(DivinationError) as ctx:
            compute_liuyao("本直播计划收益如何？",
                           lines=[{"four": 8}] * 6,
                           method="step",
                           created_at="2026-12-27 12:00")
        self.assertIn("method", str(ctx.exception).lower())

    def test_short_lines_rejected(self):
        with self.assertRaises(DivinationError):
            compute_liuyao("本直播计划收益如何？",
                           lines=[{"four": 8}] * 3,
                           method="manual",
                           created_at="2026-12-27 12:00")

    def test_invalid_datetime_rejected(self):
        with self.assertRaises(DivinationError):
            compute_liuyao("本直播计划收益如何？",
                           lines=[{"four": 8}] * 6,
                           method="manual",
                           created_at="2026-13-40 12:00")


if __name__ == "__main__":
    unittest.main(verbosity=2)
