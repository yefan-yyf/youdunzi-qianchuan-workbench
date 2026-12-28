# -*- coding: utf-8 -*-
"""抽屉「趋势 / 分时」接口的纯逻辑测试（v3.7.6 乘方·直播计划修复）。

覆盖：
  · ad → adv/场景 解析（直播日报缓存优先，零接口）
  · /api/plan/hourly 的 adv 参数兜底（前端带 adv 时直接用）
  · 乘方直播计划：小时 × 主播 → 本地按主播过滤成单条计划的分时
  · 全域直播计划：接口没有小时维度 → 明确 error，不调接口
  · /api/plan/trend 的直播计划趋势（只读直播日报缓存）
  · 查不到计划时的错误信息（不再静默空图）

原则：全部 mock `qc_api.get`，不出网、不读 token、不启动 board.py。
运行：python3 qc_board/tests/test_plan_routes.py -v
"""
import datetime
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
BOARD_ROOT = os.path.dirname(HERE)
sys.path.insert(0, BOARD_ROOT)

import board      # noqa: E402


AD = "9000000000000001"
ADV = "9000000000000002"


def _hour_row(anchor_show, anchor_name, hour, cost, gmv, net_gmv):
    """造一行直播小时报表（维度 ValueStr + metrics Value）"""
    return {
        "dimensions": {
            "range_stat_time_hour": {"ValueStr": "%02d:00 ~ %02d:00" % (hour, hour + 1)},
            "anchor_show_id": {"ValueStr": anchor_show},
            "anchor_name": {"ValueStr": anchor_name},
        },
        "metrics": {
            "stat_cost": {"Value": cost},
            "total_pay_order_gmv_include_coupon_for_roi2": {"Value": gmv},
            "total_order_settle_amount_for_roi2_1h": {"Value": net_gmv},
            "total_order_settle_count_for_roi2_1h": {"Value": 1},
            "total_pay_order_count_for_roi2": {"Value": 2},
        },
    }


def _live_row(ad, adv, scene="cf", anchor_show="show_a", anchor_name="示例账户E号",
              days=None, plan_name="示例账户E乘方直播"):
    return {"ad_id": ad, "adv": adv, "scene": scene, "plan_name": plan_name,
            "anchor_show": anchor_show, "anchor_name": anchor_name,
            "days": days or {}}


class _Base(unittest.TestCase):
    """每个用例前清干净内存缓存 / 全局索引，避免用例之间互相污染。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="qc_plan_test_")
        board._HOUR_CACHE.clear()
        board._LIVE_HOUR_CACHE.clear()
        board._LIVE_PLAN_CACHE.clear()
        board.TREND_CACHE.clear()
        board.IDX_CACHE.clear()
        board._PLANS_IDX.update({"key": "", "at": 0, "idx": {}})
        board.LIVE_CACHE["ranges"].clear()

    def tearDown(self):
        board.LIVE_CACHE["ranges"].clear()


class LivePlanInfoTest(_Base):
    """ad → adv/场景/主播：直播日报缓存（内存 + 盘上快照）零接口反查。"""

    def test_memory_rows_resolve_plan(self):
        board.LIVE_CACHE["ranges"]["d7"] = {
            "at": time.time(),
            "data": {"rows": [_live_row(AD, ADV, "cf", days={"2026-12-05": {"cost": 12.5}})]},
        }
        info = board._live_plan_info(AD)
        self.assertEqual(info["adv"], ADV)
        self.assertEqual(info["scene"], "cf")
        self.assertEqual(info["anchor_show"], "show_a")
        self.assertEqual(info["anchor_name"], "示例账户E号")
        self.assertEqual(info["days"]["2026-12-05"]["cost"], 12.5)

    def test_snapshot_files_resolve_plan_and_merge_days(self):
        snap_dir = os.path.join(self.tmp, "livesnap")
        os.makedirs(snap_dir)
        older = {"at": time.time() - 600, "data": {"rows": [
            _live_row(AD, ADV, "cf", days={"2026-12-04": {"cost": 5.0}})]}}
        newer = {"at": time.time(), "data": {"rows": [
            _live_row(AD, ADV, "cf", days={"2026-12-05": {"cost": 9.0}})]}}
        with open(os.path.join(snap_dir, "live_yday.json"), "w", encoding="utf-8") as f:
            json.dump(older, f)
        time.sleep(0.01)
        with open(os.path.join(snap_dir, "live_d7.json"), "w", encoding="utf-8") as f:
            json.dump(newer, f)
        with mock.patch.object(board, "LIVE_SNAP_DIR", snap_dir):
            info = board._live_plan_info(AD)
        self.assertEqual(info["adv"], ADV)
        self.assertIn("2026-12-05", info["days"])
        self.assertIn("2026-12-04", info["days"])

    def test_unknown_ad_returns_none_and_is_cached(self):
        with mock.patch.object(board, "LIVE_SNAP_DIR", os.path.join(self.tmp, "nope")), \
                mock.patch.object(board, "_trend_scan", return_value={}), \
                mock.patch.object(board, "_today_plan_cell", return_value=(None, 0)), \
                mock.patch.object(board, "_plans_index", return_value={}):
            self.assertIsNone(board._live_plan_info("9000000000000003"))
            self.assertIsNone(board._plan_adv_lookup("9000000000000003"))


class PlansIndexTest(_Base):
    """plans_<adv>.json（商品计划快照）也要能反查 —— 乘方·商品计划走这里。"""

    def test_plans_snapshot_index(self):
        with open(os.path.join(self.tmp, "plans_%s.json" % ADV), "w", encoding="utf-8") as f:
            json.dump({"9000000000000001": {"name": "示例账户E乘方商品", "scene": "cf"}}, f)
        with open(os.path.join(self.tmp, "plans_note.txt"), "w", encoding="utf-8") as f:
            f.write("x")
        with mock.patch.object(board, "SNAP_DIR", self.tmp):
            idx = board._plans_index()
        self.assertEqual(idx[AD]["adv"], ADV)
        self.assertEqual(idx[AD]["scene"], "cf")
        self.assertEqual(len(idx), 1)      # 非 plans_<数字>.json 忽略


class HourlyAdvHintTest(_Base):
    """/api/plan/hourly 的 adv 参数：归档里查不到时直接用它，不走查找。"""

    def test_adv_hint_used_and_rep_called_with_it(self):
        rows = [_hour_row("", "", 10, 3.0, 30.0, 12.0)]
        with mock.patch.object(board, "_live_plan_info", return_value=None), \
                mock.patch.object(board, "_trend_scan", return_value={}), \
                mock.patch.object(board, "_today_plan_cell", return_value=(None, 0)), \
                mock.patch.object(board, "_plans_index", return_value={}), \
                mock.patch.object(board, "_hour_rep", return_value=(rows, "")) as m:
            p = board.plan_hourly(AD, "2026-12-06", adv_hint=ADV)
        self.assertTrue(p["ok"])
        self.assertEqual(p["adv"], ADV)
        self.assertFalse(p.get("is_live"))
        self.assertEqual(len(p["hours"]), 1)
        self.assertEqual(p["hours"][0]["h"], 10)
        self.assertAlmostEqual(p["total"]["cost"], 3.0)
        # 单计划单账户：解析到的账户就是前端给的 adv
        self.assertEqual(m.call_args[0][0], ADV)

    def test_no_hint_and_no_source_keeps_clear_error(self):
        with mock.patch.object(board, "_live_plan_info", return_value=None), \
                mock.patch.object(board, "_trend_scan", return_value={}), \
                mock.patch.object(board, "_today_plan_cell", return_value=(None, 0)), \
                mock.patch.object(board, "_plans_index", return_value={}), \
                mock.patch.object(board, "_hour_rep") as m:
            p = board.plan_hourly(AD, "2026-12-06")
        self.assertFalse(p["ok"])
        self.assertIn("找不到这条计划所属账户", p["error"])
        m.assert_not_called()

    def test_hint_only_empty_result_says_what_to_do(self):
        """只有 adv 兜底、商品 topic 又没数据：ok=True 但 note 必须能读懂。"""
        with mock.patch.object(board, "_live_plan_info", return_value=None), \
                mock.patch.object(board, "_trend_scan", return_value={}), \
                mock.patch.object(board, "_today_plan_cell", return_value=(None, 0)), \
                mock.patch.object(board, "_plans_index", return_value={}), \
                mock.patch.object(board, "_hour_rep", return_value=([], "")):
            p = board.plan_hourly(AD, "2026-12-06", adv_hint=ADV)
        self.assertTrue(p["ok"])
        self.assertEqual(p["hours"], [])
        self.assertIn("adv", p["note"])
        self.assertIn("直播", p["note"])


class HourlyLiveCfTest(_Base):
    """乘方直播计划：小时 × 主播整表 → 本地按主播过滤成单条计划。"""

    def _info(self):
        return {"adv": ADV, "name": "示例账户E乘方直播", "scene": "cf", "is_live": True,
                "live": {"adv": ADV, "scene": "cf", "anchor_show": "show_a",
                         "anchor_name": "示例账户E号", "days": {}}}

    def test_filter_single_plan_by_anchor(self):
        rows = [_hour_row("show_a", "示例账户E号", 10, 3.0, 30.0, 12.0),
                _hour_row("show_b", "别的号", 10, 99.0, 999.0, 888.0)]
        with mock.patch.object(board, "_plan_adv_lookup", return_value=self._info()), \
                mock.patch.object(board, "_live_hour_rows", return_value=(rows, "")) as ml, \
                mock.patch.object(board, "_hour_rep") as mg:
            p = board.plan_hourly(AD, "2026-12-06")
        self.assertTrue(p["ok"])
        self.assertTrue(p["is_live"])
        self.assertEqual(p["scene"], "cf")
        self.assertEqual(p["anchor_name"], "示例账户E号")
        # 只算本主播：另一个主播的 99 元不许混进来
        self.assertAlmostEqual(p["total"]["cost"], 3.0)
        self.assertAlmostEqual(p["total"]["gmv"], 30.0)
        self.assertAlmostEqual(p["total"]["net_gmv"], 12.0)
        # 直播计划不该再打商品 topic
        mg.assert_not_called()
        ml.assert_called_once_with(ADV, "2026-12-06")

    def test_multi_anchor_without_match_returns_reason(self):
        rows = [_hour_row("show_b", "别的号", 10, 99.0, 999.0, 888.0),
                _hour_row("show_c", "第三个号", 10, 1.0, 1.0, 1.0)]
        with mock.patch.object(board, "_plan_adv_lookup", return_value=self._info()), \
                mock.patch.object(board, "_live_hour_rows", return_value=(rows, "")):
            p = board.plan_hourly(AD, "2026-12-06")
        self.assertFalse(p["hours"])
        self.assertTrue(p["errors"])
        self.assertIn("主播维度", "".join(p["errors"]))

    def test_live_uni_returns_clear_error_without_api(self):
        info = self._info()
        info["scene"] = "uni"
        with mock.patch.object(board, "_plan_adv_lookup", return_value=info), \
                mock.patch.object(board, "_live_hour_rows") as ml, \
                mock.patch.object(board, "_hour_rep") as mg:
            p = board.plan_hourly(AD, "2026-12-06")
        self.assertFalse(p["ok"])
        self.assertTrue(p["is_live"])
        self.assertIn("全域直播", p["error"])
        self.assertIn("分时", p["error"])
        ml.assert_not_called()
        mg.assert_not_called()


class TrendLiveTest(_Base):
    """/api/plan/trend：直播计划只读直播日报缓存，零接口，缺天数要说清。"""

    def test_live_plan_series_from_cache(self):
        today = datetime.date.today()
        want = [(today - datetime.timedelta(days=n)).isoformat() for n in range(6, -1, -1)]
        days = {}
        for i, d in enumerate(want):
            days[d] = {"cost": 10.0 + i, "gmv": 40.0 + i, "net_gmv": 20.0 + i}
        live = {"adv": ADV, "scene": "cf", "name": "示例账户E乘方直播",
                "anchor_show": "show_a", "anchor_name": "示例账户E号", "days": days}
        with mock.patch.object(board, "_trend_scan", return_value={}), \
                mock.patch.object(board, "_today_plan_cell", return_value=(None, 0)), \
                mock.patch.object(board, "_live_plan_info", return_value=live):
            p = board.plan_trend(AD, 7)
        self.assertTrue(p["ok"])
        self.assertTrue(p["is_live"])
        self.assertEqual(p["adv"], ADV)
        self.assertEqual(len(p["days"]), 7)
        self.assertEqual(p["days"][0]["cost"], 10.0)
        self.assertEqual(p["days"][-1]["d"], want[-1])
        self.assertTrue(p["partial"])          # 含今天 → 前端标「进行中」
        self.assertIn("直播", p["note"])

    def test_live_plan_no_cache_gives_readable_note(self):
        with mock.patch.object(board, "_trend_scan", return_value={}), \
                mock.patch.object(board, "_today_plan_cell", return_value=(None, 0)), \
                mock.patch.object(board, "_live_plan_info", return_value=None):
            p = board.plan_trend(AD, 7)
        self.assertTrue(p["ok"])
        self.assertEqual(p["days"], [])
        self.assertEqual(len(p["missing"]), 7)
        self.assertTrue(p["note"])

    def test_hint_only_reports_live_plan_hint(self):
        with mock.patch.object(board, "_trend_scan", return_value={}), \
                mock.patch.object(board, "_today_plan_cell", return_value=(None, 0)), \
                mock.patch.object(board, "_live_plan_info", return_value=None):
            p = board.plan_trend(AD, 7, adv_hint=ADV)
        self.assertTrue(p["ok"])
        self.assertEqual(p["adv"], ADV)
        self.assertIn("直播", p["note"])

    def test_archive_plan_still_uses_archive_path(self):
        """商品计划老路径不能被直播分支抢走。"""
        today = datetime.date.today()
        want = [(today - datetime.timedelta(days=n)).isoformat() for n in range(6, -1, -1)]
        row = {"adv": ADV, "name": "示例账户E乘方商品", "scene": "cf",
               "d": {d: {"cost": 1.0, "gmv": 2.0, "net_gmv": 1.5,
                         "net_orders": 0, "pay_orders": 0, "net_roi": 0.0, "roi": 0.0,
                         "budget": 0.0, "goal": 0.0}
                     for d in want}}
        with mock.patch.object(board, "_trend_scan", return_value={AD: row}), \
                mock.patch.object(board, "_today_plan_cell", return_value=(None, 0)), \
                mock.patch.object(board, "_live_plan_info") as ml:
            p = board.plan_trend(AD, 7)
        self.assertFalse(p.get("is_live"))
        self.assertEqual(p["name"], "示例账户E乘方商品")
        # 归档路径的既有口径：今天那格只从今日缓存补，归档里今天不算一根柱子
        self.assertEqual(len(p["days"]), 6)
        self.assertEqual(p["missing"], [])
        ml.assert_not_called()             # 归档命中就不扫直播缓存


if __name__ == "__main__":
    unittest.main(verbosity=2)
