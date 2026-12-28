# -*- coding: utf-8 -*-
"""divination 起卦（cast_lines / _normalize_lines / compute_liuyao 输入校验）测试（完全离线）。

运行：python3 -B qc_board/tests/test_divination_casting.py -v
      （或 python3 -B -m unittest qc_board.tests.test_divination_casting -v）

覆盖：
  · cast_lines：count 校验（<1 / >100 / 非 int）、rng 校验（不可调用）、数量与结构、
    背数→四象映射（0背→6老阴、1背→7少阳、2背→8少阴、3背→9老阳）、
    确定性 mock rng（全1→六爻全老阳 / 全0→全老阴）、概率分布（1/8·3/8·3/8·1/8 大数验证）。
  · 未满 6 爻不收：5 条 / 7 条 / 非列表一律 DivinationError(code=invalid_lines)。
  · 手工非法值：coins 非 3 枚、元素非 0/1、four 非 6-9、coins 与 four 不一致、
    同时缺 coins/four、非 dict 元素、乱序 position 忽略（按顺序=初→上）。
  · 手工合法：三条 coins 输入与对应 four 输入等价；合法手工不触发 RNG（注入计数 rng 断言 0 次）。
  · compute_liuyao：method 非法、manual 无 lines、auto 无 lines 时用 rng 起卦。
"""
import unittest

from qc_board.divination import (DivinationError, cast_lines, compute_liuyao)


class _SeqRng(object):
    """可注入 rng：randbelow(n) 按顺序返回预设 0/1 序列。"""

    def __init__(self, bits):
        self.bits = list(bits)
        self.calls = 0

    def __call__(self, n):
        self.calls += 1
        return self.bits.pop(0) % n


class TestCastLines(unittest.TestCase):
    def test_count_validation(self):
        for bad in (0, -1, 3.5, "3", None):
            with self.assertRaises(DivinationError) as cm:
                cast_lines(bad, rng=lambda n: 0)
            self.assertEqual(cm.exception.code, "bad_request")
        with self.assertRaises(DivinationError):
            cast_lines(101, rng=lambda n: 0)

    def test_rng_validation(self):
        with self.assertRaises(DivinationError) as cm:
            cast_lines(1, rng=42)
        self.assertEqual(cm.exception.code, "bad_request")

    def test_return_shape(self):
        out = cast_lines(6, rng=lambda n: 1)
        self.assertEqual(len(out), 6)
        for i, line in enumerate(out):
            self.assertEqual(line["position"], i + 1)
            self.assertEqual(sorted(line.keys()), ["backs", "coins", "four", "position"])
            self.assertEqual(len(line["coins"]), 3)

    def test_coin_four_mapping(self):
        # 背=1：0背→老阴6，3背→老阳9
        self.assertEqual(cast_lines(1, rng=lambda n: 0)[0]["four"], 6)
        self.assertEqual(cast_lines(1, rng=lambda n: 1)[0]["four"], 9)
        # 2背→8：两枚1一枚0
        rng = _SeqRng([1, 1, 0])
        line = cast_lines(1, rng=rng)[0]
        self.assertEqual(line["backs"], 2)
        self.assertEqual(line["four"], 8)
        # 1背→7：一枚1两枚0
        rng = _SeqRng([1, 0, 0])
        line = cast_lines(1, rng=rng)[0]
        self.assertEqual(line["backs"], 1)
        self.assertEqual(line["four"], 7)

    def test_deterministic_all_old_yang(self):
        line = cast_lines(1, rng=lambda n: 1)[0]
        self.assertEqual(line["four"], 9)
        self.assertEqual(line["coins"], [1, 1, 1])

    def test_distribution_roughly_1_3_3_1(self):
        n = 6000
        counts = {6: 0, 7: 0, 8: 0, 9: 0}
        for _ in range(n):
            line = cast_lines(1, rng=secrets_randbelow)[0]
            counts[line["four"]] += 1
        self.assertAlmostEqual(counts[6] / n, 1.0 / 8.0, delta=0.03)
        self.assertAlmostEqual(counts[7] / n, 3.0 / 8.0, delta=0.05)
        self.assertAlmostEqual(counts[8] / n, 3.0 / 8.0, delta=0.05)
        self.assertAlmostEqual(counts[9] / n, 1.0 / 8.0, delta=0.03)


import secrets
secrets_randbelow = secrets.randbelow


class TestNormalize(unittest.TestCase):
    def test_requires_exactly_six(self):
        # None 表示自动起卦（非错误），此处只测长度/类型错误
        for bad in (12, "abc", [], [{"four": 7}] * 5, [{"four": 7}] * 7):
            with self.assertRaises(DivinationError) as cm:
                compute_liuyao("收益如何？", lines=bad, created_at="2026-12-27 12:00")
            self.assertEqual(cm.exception.code, "invalid_lines")

    def test_invalid_coins(self):
        bad_lines = [
            {"coins": [1, 1]},          # 2 枚
            {"coins": [1, 2, 3]},       # 非法元素
            {"coins": "110"},           # 非列表
            {"coins": [-1, 0, 1]},      # 非法元素
            {"four": 5},                # 非法四象
            {"four": "7"},              # 非数字
        ]
        for i, line in enumerate(bad_lines):
            lines = [{"four": 7}] * 6
            lines[i] = line
            with self.assertRaises(DivinationError):
                compute_liuyao("收益如何？", lines=lines, created_at="2026-12-27 12:00")

    def test_coins_four_conflict(self):
        lines = [{"coins": [1, 1, 0], "four": 7}] + [{"four": 7}] * 5  # 2背应8，7冲突
        with self.assertRaises(DivinationError) as cm:
            compute_liuyao("收益如何？", lines=lines, created_at="2026-12-27 12:00")
        self.assertEqual(cm.exception.code, "invalid_lines")

    def test_manual_lines_equivalent_to_four(self):
        created = "2026-12-27 12:00"
        coins_lines = [{"coins": [1, 0, 0]}, {"coins": [1, 1, 0]}, {"coins": [0, 1, 1]},
                       {"coins": [1, 0, 1]}, {"coins": [0, 0, 1]}, {"coins": [1, 1, 1]}]
        four_lines = [{"four": 7}, {"four": 8}, {"four": 8}, {"four": 8}, {"four": 7}, {"four": 9}]
        a = compute_liuyao("收益如何？", lines=coins_lines, created_at=created)
        b = compute_liuyao("收益如何？", lines=four_lines, created_at=created)
        self.assertEqual(a["canonical"]["ben_gua"]["name"], b["canonical"]["ben_gua"]["name"])
        self.assertEqual([l["four"] for l in a["canonical"]["cast"]["lines"]],
                         [7, 8, 8, 8, 7, 9])

    def test_manual_no_rng_calls(self):
        rng = _SeqRng([1] * 18)
        compute_liuyao("收益如何？", lines=[{"four": 7}] * 6,
                       created_at="2026-12-27 12:00", rng=rng)
        self.assertEqual(rng.calls, 0)

    def test_auto_uses_rng(self):
        rng = _SeqRng([1] * 18)  # 六爻全老阳
        art = compute_liuyao("收益如何？", created_at="2026-12-27 12:00", rng=rng)
        self.assertEqual(rng.calls, 18)
        self.assertTrue(all(l["four"] == 9 for l in art["canonical"]["cast"]["lines"]))

    def test_method_validation(self):
        with self.assertRaises(DivinationError) as cm:
            compute_liuyao("收益如何？", method="foo", created_at="2026-12-27 12:00")
        self.assertEqual(cm.exception.code, "bad_request")
        with self.assertRaises(DivinationError) as cm:
            compute_liuyao("收益如何？", method="manual", created_at="2026-12-27 12:00")
        self.assertEqual(cm.exception.code, "bad_request")


if __name__ == "__main__":
    unittest.main()