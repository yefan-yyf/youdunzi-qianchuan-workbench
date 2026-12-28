# -*- coding: utf-8 -*-
"""直播板块（live.py）纯逻辑测试。

原则：全部 mock `qc_api.get`，不出网、不读 token、不启动 board.py。
运行：python3 qc_board/tests/test_live.py -v
"""
import os
import sys
import threading
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
BOARD_ROOT = os.path.dirname(HERE)
sys.path.insert(0, BOARD_ROOT)

import live       # noqa: E402
import qc_api     # noqa: E402


class _Base(unittest.TestCase):
    def setUp(self):
        live._CACHE.clear()


class CacheResilienceTest(_Base):
    """缓存层是「断流」的核心：一次瞬时失败不能把一段时间的数据全部抹掉。"""

    def test_transient_failure_not_cached_for_full_ttl(self):
        calls = {"n": 0}

        def flaky():
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("40100 共享频控")
            return {"ok": True, "points": [{"hour": "20:00 ~ 21:00", "cost": 1.0}]}

        # 负缓存 TTL 调 0：第二次必须立刻重试；旧实现会把失败缓存满 ttl
        with mock.patch.object(live, "NEG_TTL", 0, create=True):
            d1 = live._cache("k", 600, flaky)
            d2 = live._cache("k", 600, flaky)
        self.assertFalse(d1.get("ok"))
        self.assertTrue(d2.get("ok"), "失败只应短缓存，第二次调用必须重试成功")
        self.assertEqual(calls["n"], 2)

    def test_transient_failure_serves_last_good(self):
        live._cache("kg", 600, lambda: {"ok": True, "points": [{"cost": 9.9}]})

        def boom():
            raise RuntimeError("timeout")

        # ttl=0 强制过期后重新取数，模拟「TTL 到期但接口这次失败」
        with mock.patch.object(live, "NEG_TTL", 0, create=True):
            d = live._cache("kg", 0, boom)
        self.assertTrue(d.get("ok"), "失败时应回退上次成功值，不能清空成失败")
        self.assertTrue(d.get("stale"), "回退值应带 stale 标记，前端可提示")
        self.assertEqual(d["points"][0]["cost"], 9.9)

    def test_concurrent_readers_do_not_corrupt_cache(self):
        calls = {"n": 0}
        lock = threading.Lock()

        def slow():
            with lock:
                calls["n"] += 1
            time.sleep(0.01)
            return {"ok": True, "n": calls["n"]}

        errs = []

        def work():
            try:
                live._cache("cc", 600, slow)
            except Exception as e:  # pragma: no cover
                errs.append(e)

        ts = [threading.Thread(target=work) for _ in range(16)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(errs, [])
        self.assertTrue(live._cache("cc2", 600, lambda: {"ok": True})["ok"])


class HourlyCfTest(_Base):
    """乘方分时曲线解析（实测口径：data.rows + range_stat_time_hour.ValueStr）。"""

    @staticmethod
    def _row(hour, cost, gmv, net):
        return {
            "dimensions": {"range_stat_time_hour": {"ValueStr": hour}},
            "metrics": {
                "stat_cost": {"Value": str(cost)},
                "total_pay_order_gmv_include_coupon_for_roi2": {"Value": str(gmv)},
                "total_order_settle_amount_for_roi2_1h": {"Value": str(net)},
            },
        }

    def _assert_pts(self, d):
        self.assertTrue(d["ok"])
        pts = d["points"]
        self.assertEqual([p["hour"] for p in pts],
                         ["15:00 ~ 16:00", "16:00 ~ 17:00", "17:00 ~ 18:00"])
        self.assertEqual(pts[1]["cost"], 153.15)
        self.assertEqual(pts[1]["gmv"], 1910.5)
        self.assertEqual(pts[1]["net_roi"], round(120.4 / 153.15, 2))

    def test_parses_rows_and_sorts_by_hour(self):
        resp = {"code": 0, "data": {"rows": [
            self._row("17:00 ~ 18:00", 138.14, 1900.0, 90.0),
            self._row("16:00 ~ 17:00", 153.15, 1910.5, 120.4),
            self._row("15:00 ~ 16:00", 32.62, 76.13, 6.6),
        ]}}
        with mock.patch.object(qc_api, "get", return_value=resp):
            d = live.hourly_cf(9000000000000001, "2026-12-05")
        self._assert_pts(d)

    def test_retries_shared_rate_limit_40100(self):
        ok = {"code": 0, "data": {"rows": [
            self._row(h, 1, 2, 3) for h in
            ("15:00 ~ 16:00", "16:00 ~ 17:00", "17:00 ~ 18:00")]}}
        seq = [{"code": 40100, "message": "共享频控"},
               {"code": 40100, "message": "共享频控"}, ok]
        with mock.patch.object(qc_api, "get", side_effect=seq) as m, \
             mock.patch.object(live.time, "sleep", return_value=None):
            d = live.hourly_cf(9000000000000001, "2026-12-05")
        self.assertTrue(d["ok"])
        self.assertEqual(m.call_count, 3)

    def test_failed_curve_recovers_on_next_call(self):
        """一次失败后，下一次调用必须能重新拿到曲线（旧实现 10 分钟都返回空）。"""
        ok = {"code": 0, "data": {"rows": [
            self._row("16:00 ~ 17:00", 153.15, 1910.5, 120.4)]}}
        seq = [RuntimeError("网络抖动")] * 3 + [ok]
        with mock.patch.object(qc_api, "get", side_effect=seq), \
             mock.patch.object(live.time, "sleep", return_value=None), \
             mock.patch.object(live, "NEG_TTL", 0, create=True):
            d1 = live.hourly_cf(9000000000000001, "2026-12-05")
            d2 = live.hourly_cf(9000000000000001, "2026-12-05")
        self.assertFalse(d1["ok"])
        self.assertTrue(d2["ok"], "首次失败后仍应返回上次数据或重新拉取，不能断流 10 分钟")


class BuildTest(_Base):
    def test_build_without_accounts(self):
        self.assertEqual(live.build([], "2026-12-05 00:00:00",
                                    "2026-12-05 23:59:59"),
                         {"rows": [], "errors": []})


if __name__ == "__main__":
    unittest.main(verbosity=2)
