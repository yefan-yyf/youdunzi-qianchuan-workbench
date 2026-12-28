#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""推商品板块（qc_board/product.py）核心纯逻辑测试。

原则：
  * 不联网：qc_api.get 一律 mock，绝不真调千川；
  * 不起服务：不 import board.py（不会触发轮询/缓存线程）；
  * 不真睡：time.sleep 一律 mock，跑得快；
  * 标准库 unittest，无三方依赖。

运行（仓库根目录）：
    python3 -m unittest discover -s qc_board/tests -v
"""
import os
import sys
import unittest
from unittest import mock

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(_HERE))   # qc_board/

import qc_api          # noqa: E402
import product         # noqa: E402


def _row(pid=None, day=None, cost=0.0, gmv=0.0, orders=0, raw_metrics=None):
    """构造一条报表行，结构对齐千川 report data/get 实测返回。"""
    dims = {}
    if pid is not None:
        dims["qianchuan_product_id"] = {"ValueStr": str(pid), "Value": pid}
    if day is not None:
        dims["stat_time_day"] = {"ValueStr": day, "Value": day}
    metrics = raw_metrics if raw_metrics is not None else {
        "stat_cost_for_roi2": {"Value": cost},
        "total_order_settle_amount_for_roi2_1h": {"Value": gmv},
        "total_order_settle_count_for_roi2_1h": {"Value": orders},
    }
    return {"dimensions": dims, "metrics": metrics}


def _ok(rows, page_info=None):
    data = {"rows": rows}
    if page_info is not None:
        data["page_info"] = page_info
    return {"code": 0, "data": data}


class _Base(unittest.TestCase):
    """公共替身：mock 掉 qc_api.get 与所有 time.sleep。"""

    def setUp(self):
        self.get = mock.patch.object(qc_api, "get").start()
        self.sleep = mock.patch.object(product.time, "sleep").start()
        self.addCleanup(mock.patch.stopall)


class ValDimTest(unittest.TestCase):
    def test_val_missing_is_zero(self):
        self.assertEqual(product._val({}, "x"), 0.0)
        self.assertEqual(product._val(None, "x"), 0.0)

    def test_val_string_number(self):
        self.assertEqual(product._val({"x": {"Value": "12.5"}}, "x"), 12.5)

    def test_val_bad_value_is_zero(self):
        self.assertEqual(product._val({"x": {"Value": "abc"}}, "x"), 0.0)
        self.assertEqual(product._val({"x": {"Value": None}}, "x"), 0.0)

    def test_dim_prefers_value_str(self):
        row = {"dimensions": {"p": {"ValueStr": "123", "Value": 456}}}
        self.assertEqual(product._dim(row, "p"), "123")

    def test_dim_falls_back_to_value(self):
        row = {"dimensions": {"p": {"Value": 456}}}
        self.assertEqual(product._dim(row, "p"), "456")

    def test_dim_missing_is_empty(self):
        self.assertEqual(product._dim({}, "p"), "")
        self.assertEqual(product._dim(None, "p"), "")


class AggTest(unittest.TestCase):
    def test_sums_days_for_same_product(self):
        data = {"rows": [
            _row(pid=11, day="2026-12-01", cost=10.0, gmv=20.0, orders=2),
            _row(pid=11, day="2026-12-02", cost=5.0, gmv=10.0, orders=1),
        ]}
        d = product._agg(data)
        self.assertEqual(list(d.keys()), ["11"])
        a = d["11"]
        self.assertAlmostEqual(a["cost"], 15.0)
        self.assertAlmostEqual(a["net_gmv"], 30.0)
        self.assertEqual(a["net_orders"], 3)
        self.assertAlmostEqual(a["net_roi"], 2.0)
        self.assertAlmostEqual(a["roi"], 2.0)
        self.assertAlmostEqual(a["days"]["2026-12-01"]["cost"], 10.0)
        self.assertAlmostEqual(a["days"]["2026-12-02"]["net_gmv"], 10.0)

    def test_skips_rows_without_product_id(self):
        data = {"rows": [
            _row(pid=None, day="2026-12-01", cost=99.0),
            _row(pid=12, day="2026-12-01", cost=1.0),
        ]}
        d = product._agg(data)
        self.assertEqual(list(d.keys()), ["12"])
        self.assertAlmostEqual(d["12"]["cost"], 1.0)

    def test_zero_cost_roi_is_zero(self):
        d = product._agg({"rows": [_row(pid=13, day="2026-12-01", cost=0, gmv=8.0)]})
        self.assertEqual(d["13"]["net_roi"], 0.0)

    def test_multiple_products(self):
        data = {"rows": [
            _row(pid=1, day="2026-12-01", cost=1.0, gmv=3.0),
            _row(pid=2, day="2026-12-01", cost=2.0, gmv=2.0),
        ]}
        d = product._agg(data)
        self.assertAlmostEqual(d["1"]["net_roi"], 3.0)
        self.assertAlmostEqual(d["2"]["net_roi"], 1.0)


class RepProductTest(_Base):
    def test_request_params(self):
        self.get.return_value = _ok([_row(pid=7, day="2026-12-01", cost=12.5, gmv=25.0, orders=2)])
        d = product._rep_product(1001, "2026-12-01", "2026-12-01")
        self.assertEqual(self.get.call_count, 1)
        args, _kwargs = self.get.call_args
        self.assertEqual(args[0], product.REP)
        p = args[1]
        self.assertEqual(p["advertiser_id"], 1001)
        self.assertIsInstance(p["advertiser_id"], int)
        self.assertEqual(p["start_time"], "2026-12-01")
        self.assertEqual(p["end_time"], "2026-12-01")
        self.assertEqual(p["time_granularity"], "STAT_TIME_GRANULARITY_DAILY")
        self.assertEqual(p["data_topic"], product.TOPIC_CF)
        self.assertEqual(p["dimensions"],
                         ["stat_time_day", "qianchuan_product_id"])
        self.assertEqual(p["metrics"], product.MET_PRODUCT)
        self.assertEqual(p["filters"], [])
        self.assertEqual(p["order_by"],
                         [{"type": 2, "field": "stat_cost_for_roi2"}])
        self.assertEqual(p["page"], 1)
        self.assertEqual(p["page_size"], 100)
        # 商品维度可靠字段：不得混入佣金/综合成本类指标
        self.assertNotIn("shop_estimated_commission_cost", p["metrics"])
        self.assertNotIn("stat_cost_for_overall_roi2", p["metrics"])
        self.assertAlmostEqual(d["7"]["net_roi"], 2.0)

    def test_account_id_str_is_cast_to_int(self):
        self.get.return_value = _ok([])
        product._rep_product("1001", "2026-12-01", "2026-12-01")
        self.assertEqual(self.get.call_args[0][1]["advertiser_id"], 1001)

    def test_limits_retry_on_40100(self):
        self.get.side_effect = [
            {"code": 40100, "message": "限频"},
            _ok([_row(pid=8, day="2026-12-01", cost=1.0)]),
        ]
        d = product._rep_product(1001, "2026-12-01", "2026-12-01")
        self.assertEqual(self.get.call_count, 2)
        self.assertIn("8", d)
        self.assertTrue(self.sleep.called)

    def test_exception_retry(self):
        self.get.side_effect = [
            RuntimeError("网络错误"),
            _ok([_row(pid=9, day="2026-12-01", cost=1.0)]),
        ]
        d = product._rep_product(1001, "2026-12-01", "2026-12-01")
        self.assertEqual(self.get.call_count, 2)
        self.assertIn("9", d)

    def test_non_retryable_code_raises_immediately(self):
        self.get.return_value = {"code": 40000, "message": "参数错误"}
        with self.assertRaises(RuntimeError) as cm:
            product._rep_product(1001, "2026-12-01", "2026-12-01")
        self.assertIn("40000", str(cm.exception))
        self.assertEqual(self.get.call_count, 1)
        self.assertEqual(self.sleep.call_count, 0)

    def test_retry_exhausted_raises_and_no_sleep_after_last_attempt(self):
        self.get.return_value = {"code": 40100, "message": "限频"}
        with self.assertRaises(RuntimeError) as cm:
            product._rep_product(1001, "2026-12-01", "2026-12-01")
        self.assertIn("40100", str(cm.exception))
        self.assertEqual(self.get.call_count, 3)
        # 只在两次重试之间睡，最后一次失败后不该再白等
        self.assertEqual(self.sleep.call_count, 2)

    def test_pagination_follows_total_page(self):
        """商品×天数的行数会超过单页 100 行，必须翻页，否则数据被静默截断。"""
        page1 = [_row(pid=101, day="2026-12-01", cost=1.0) for _ in range(100)]
        page2 = [_row(pid=102, day="2026-12-01", cost=5.0)]
        self.get.side_effect = lambda path, params: {
            1: _ok(page1, {"total_page": 2, "page": 1, "page_size": 100}),
            2: _ok(page2, {"total_page": 2, "page": 2, "page_size": 100}),
        }[params["page"]]
        d = product._rep_product(1001, "2026-12-01", "2026-12-30")
        self.assertEqual(self.get.call_count, 2)
        self.assertEqual(set(d.keys()), {"101", "102"})
        self.assertAlmostEqual(d["101"]["cost"], 100.0)
        self.assertAlmostEqual(d["102"]["cost"], 5.0)

    def test_pagination_without_page_info_until_short_page(self):
        page1 = [_row(pid=201, day="2026-12-01", cost=1.0) for _ in range(100)]
        page2 = [_row(pid=202, day="2026-12-01", cost=2.0)]
        self.get.side_effect = lambda path, params: {
            1: _ok(page1), 2: _ok(page2),
        }[params["page"]]
        d = product._rep_product(1001, "2026-12-01", "2026-12-30")
        self.assertEqual(self.get.call_count, 2)
        self.assertEqual(set(d.keys()), {"201", "202"})

    def test_pagination_does_not_loop_forever(self):
        big = [_row(pid=301, day="2026-12-01", cost=1.0) for _ in range(100)]
        self.get.return_value = _ok(big, {"total_page": 9999})
        product._rep_product(1001, "2026-01-01", "2026-12-31")
        self.assertEqual(self.get.call_count, 50)

    def test_single_page_no_page_info(self):
        self.get.return_value = _ok([_row(pid=401, day="2026-12-01", cost=1.0)])
        d = product._rep_product(1001, "2026-12-01", "2026-12-01")
        self.assertEqual(self.get.call_count, 1)
        self.assertIn("401", d)


class BuildTest(_Base):
    def _by_adv(self, table):
        def fake(path, params):
            adv = params["advertiser_id"]
            if adv not in table:
                raise RuntimeError("账户 %s 查询失败" % adv)
            return table[adv]
        return fake

    def test_merges_accounts_and_sorts_by_cost(self):
        self.get.side_effect = self._by_adv({
            1001: _ok([_row(pid="p1", day="2026-12-01", cost=10.0, gmv=20.0, orders=2)]),
            1002: _ok([_row(pid="p2", day="2026-12-01", cost=30.0, gmv=60.0, orders=3)]),
        })
        r = product.build([(1001, "A店"), (1002, "B店")], "2026-12-01", "2026-12-01")
        self.assertEqual(r["errors"], [])
        self.assertEqual(r["covered"], 2)
        self.assertEqual([x["product_id"] for x in r["rows"]], ["p2", "p1"])
        by_id = {x["product_id"]: x for x in r["rows"]}
        self.assertEqual(by_id["p1"]["adv"], 1001)
        self.assertEqual(by_id["p1"]["acct"], "A店")
        self.assertEqual(by_id["p2"]["acct"], "B店")

    def test_error_isolated_per_account(self):
        self.get.side_effect = self._by_adv({
            1002: _ok([_row(pid="p2", day="2026-12-01", cost=30.0)]),
        })
        r = product.build([(1001, "A店"), (1002, "B店")], "2026-12-01", "2026-12-01")
        self.assertEqual(r["covered"], 1)
        self.assertEqual(len(r["errors"]), 1)
        self.assertIn("A店 商品维度：", r["errors"][0])
        self.assertEqual([x["product_id"] for x in r["rows"]], ["p2"])

    def test_empty_accounts(self):
        r = product.build([], "2026-12-01", "2026-12-01")
        self.assertEqual(r["rows"], [])
        self.assertEqual(r["errors"], [])
        self.assertEqual(r["covered"], 0)
        self.assertEqual(self.get.call_count, 0)

    def test_account_gap_between_requests(self):
        """7 个账户连续打正好在 40100 限频边缘（docs/16 §8），账户之间要留间隔。"""
        self.get.return_value = _ok([_row(pid="p", day="2026-12-01", cost=1.0)])
        advs = [(1001, "A"), (1002, "B"), (1003, "C")]
        product.build(advs, "2026-12-01", "2026-12-01")
        self.assertEqual(self.get.call_count, 3)
        # 3 个账户、每个 1 页 → 只在账户之间睡 2 次
        self.assertEqual(self.sleep.call_count, 2)


if __name__ == "__main__":
    unittest.main()
