# -*- coding: utf-8 -*-
"""直播大屏（live_room.py）纯逻辑测试。

原则：全部 mock `qc_api.get` / screen 依赖，不出网、不读 token、不启动 board.py。
运行：python3 qc_board/tests/test_live_room.py -v
"""
import os
import sys
import threading
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
BOARD_ROOT = os.path.dirname(HERE)
sys.path.insert(0, BOARD_ROOT)

import live_room  # noqa: E402
import qc_api     # noqa: E402


class _Base(unittest.TestCase):
    def setUp(self):
        live_room.clear_cache()


class HourlyCacheTest(_Base):
    """小时曲线缓存键必须带时间窗口，否则不同日期/场次会串数据（断流）。"""

    @staticmethod
    def _fake_get(path, params, **kw):
        return {"code": 0, "data": {"list": [
            {"stat_datetime": params["start_time"]}]}}

    def test_different_windows_are_not_shared(self):
        with mock.patch.object(qc_api, "get", side_effect=self._fake_get):
            a = live_room.hourly(1, 2, "2026-12-05 20:00:00",
                                 "2026-12-05 21:00:00", ttl=90)
            b = live_room.hourly(1, 2, "2026-12-04 20:00:00",
                                 "2026-12-04 21:00:00", ttl=90)
        self.assertEqual(a[0]["stat_datetime"], "2026-12-05 20:00:00")
        self.assertEqual(b[0]["stat_datetime"], "2026-12-04 20:00:00",
                         "换窗口后不能命中上一个窗口的缓存")

    def test_concurrent_different_windows_are_isolated(self):
        """本地并发压测：20 线程交替请求两天的窗口，结果不能串。"""
        results, errs = [], []
        lock = threading.Lock()

        def work(day):
            try:
                r = live_room.hourly(9, 8, day + " 20:00:00",
                                     day + " 21:00:00", ttl=90)
                with lock:
                    results.append((day, r[0]["stat_datetime"]))
            except Exception as e:  # pragma: no cover
                with lock:
                    errs.append(e)

        days = ["2026-12-0%d" % (2 + i % 2) for i in range(20)]
        with mock.patch.object(qc_api, "get", side_effect=self._fake_get):
            ts = [threading.Thread(target=work, args=(d,)) for d in days]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
        self.assertEqual(errs, [])
        for day, got in results:
            self.assertEqual(got[:10], day, "并发时窗口缓存串了数据")


class CacheTest(_Base):
    def test_failure_not_cached(self):
        calls = {"n": 0}

        def flaky():
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("50000 服务端瞬时故障")
            return {"ok": 1}

        with self.assertRaises(RuntimeError):
            live_room._cache("kf", 60, flaky)
        self.assertEqual(live_room._cache("kf", 60, flaky), {"ok": 1},
                         "异常不能被写进缓存")
        self.assertEqual(calls["n"], 2)


class ScreenTest(_Base):
    """大屏 screen() 必须按「本场那一天」取真实消耗/进人。"""

    def _patches(self, seen, detail_ret, cost=None, real=None):
        def fake_cost(adv, room_id, day=None, ttl=120):
            seen["cost"] = day
            return {"cost": 1, "gmv": 2, "orders": 1, "n_products": 1}

        def fake_real(adv, room_id, day=None, ttl=120):
            seen["real"] = day
            return {"watch": 3, "gmv": 4}

        fake_extra = mock.MagicMock()
        fake_extra.comment_list.return_value = {"ok": False}
        return [
            mock.patch.object(live_room, "detail", return_value=detail_ret),
            mock.patch.object(live_room, "room_cost", side_effect=cost or fake_cost),
            mock.patch.object(live_room, "flow_real", side_effect=real or fake_real),
            mock.patch.object(live_room, "flow", return_value={"rows": []}),
            mock.patch.object(live_room, "products", return_value=[]),
            mock.patch.object(live_room, "users", return_value={}),
            mock.patch.object(live_room, "hourly", return_value=[]),
            mock.patch.dict(sys.modules, {"extra": fake_extra}),
            # v3.7.6：场景判定会调 live._live_plans（真实接口）。单测必须锁成
            # "uni"，否则这里会出网 —— 零网络是本文件的原则。
            mock.patch.object(live_room, "scene_for", return_value="uni"),
        ]

    def test_screen_passes_day_param(self):
        seen = {}
        pats = self._patches(seen, {"start_time": "2026-12-05 20:00:00"})
        for p in pats:
            p.start()
        try:
            out = live_room.screen(1, 2, day="2026-12-05")
        finally:
            for p in pats:
                p.stop()
        self.assertEqual(out["errors"], [])
        self.assertEqual(seen["cost"], "2026-12-05",
                         "回看历史直播间时消耗必须按开播日取，否则恒 0")
        self.assertEqual(seen["real"], "2026-12-05",
                         "回看历史直播间时进人必须按开播日取，否则恒 0")

    def test_screen_falls_back_to_detail_start_day(self):
        seen = {}
        pats = self._patches(seen, {"start_time": "2026-12-03 19:30:00"})
        for p in pats:
            p.start()
        try:
            out = live_room.screen(1, 2)   # 前端没传 day 时用详情开播日兜底
        finally:
            for p in pats:
                p.stop()
        self.assertEqual(out["errors"], [])
        self.assertEqual(seen["cost"], "2026-12-03")
        self.assertEqual(seen["real"], "2026-12-03")

    def test_screen_passes_day_even_when_detail_fails(self):
        """详情 50000（偶发）时前端仍传了 day，消耗/进人必须按它取。"""
        seen = {}

        def boom(*a, **k):
            raise RuntimeError("50000 下游依赖服务相关错误")

        pats = self._patches(seen, {})
        pats[0] = mock.patch.object(live_room, "detail", side_effect=boom)
        for p in pats:
            p.start()
        try:
            out = live_room.screen(1, 2, day="2026-12-05")
        finally:
            for p in pats:
                p.stop()
        self.assertTrue(any("detail" in e for e in out["errors"]))
        self.assertEqual(seen["cost"], "2026-12-05")
        self.assertEqual(seen["real"], "2026-12-05")

    def test_screen_isolates_item_failures(self):
        def boom(*a, **k):
            raise RuntimeError("50000")

        pats = self._patches({}, {})
        pats[2] = mock.patch.object(live_room, "flow_real", side_effect=boom)
        for p in pats:
            p.start()
        try:
            out = live_room.screen(1, 2, day="2026-12-05")
        finally:
            for p in pats:
                p.stop()
        self.assertIn("real", out)
        self.assertTrue(any("real" in e for e in out["errors"]),
                        "单项失败要进 errors，不能整屏抛异常")
        self.assertEqual(out["cost"]["cost"], 1)


class ScreenStressTest(_Base):
    """本地模拟压测：20 并发打 screen()，单项偶发失败不能整屏抛异常。"""

    def test_concurrent_screen_calls_are_isolated(self):
        fake_extra = mock.MagicMock()
        fake_extra.comment_list.return_value = {"ok": True, "comments": []}
        counter = {"flow": 0}
        lock = threading.Lock()

        def flaky_flow(*a, **k):
            with lock:
                counter["flow"] += 1
                n = counter["flow"]
            if n % 5 == 0:
                raise RuntimeError("40100 共享频控")
            return {"rows": []}

        outs, errs = [], []
        lock2 = threading.Lock()

        def work(i):
            try:
                r = live_room.screen(1, 2, day="2026-12-0%d" % (2 + i % 2))
                with lock2:
                    outs.append(r)
            except Exception as e:  # pragma: no cover
                with lock2:
                    errs.append(e)

        pats = [
            mock.patch.object(live_room, "detail", return_value={}),
            mock.patch.object(live_room, "room_cost",
                              return_value={"cost": 1, "gmv": 2, "orders": 1}),
            mock.patch.object(live_room, "flow_real",
                              return_value={"watch": 1, "gmv": 2}),
            mock.patch.object(live_room, "flow", side_effect=flaky_flow),
            mock.patch.object(live_room, "products", return_value=[]),
            mock.patch.object(live_room, "users", return_value={}),
            mock.patch.object(live_room, "hourly", return_value=[]),
            mock.patch.dict(sys.modules, {"extra": fake_extra}),
            mock.patch.object(live_room, "scene_for", return_value="uni"),
        ]
        for p in pats:
            p.start()
        try:
            ts = [threading.Thread(target=work, args=(i,)) for i in range(20)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
        finally:
            for p in pats:
                p.stop()
        self.assertEqual(errs, [])
        self.assertEqual(len(outs), 20)
        self.assertTrue(all("at" in o and "errors" in o for o in outs))
        # 失败的那几次进了 errors，成功的没有；整屏结构始终完整
        self.assertTrue(any(o["errors"] for o in outs))


class SceneForTest(_Base):
    """v3.7.6：大屏要按场次所属计划场景（cf 乘方 / uni 全域）分支取数。"""

    @staticmethod
    def _plans(cf_anchors, uni_anchors):
        def fake(adv, scene, max_pages=3):
            anchors = cf_anchors if scene == "cf" else uni_anchors
            return [{"anchors": anchors}] if anchors else []
        return fake

    def test_matches_cf_by_show_id(self):
        fake = self._plans(
            [{"anchor_name": "示例达人A", "anchor_show_id": "1000000000000020"}],
            [{"anchor_name": "OTHER", "anchor_show_id": "999"}])
        with mock.patch.object(live_room._live, "_live_plans", side_effect=fake):
            got = live_room.scene_for(9000000000000001, 9000000000000000002,
                                      "2026-12-05", show_id="1000000000000020")
        self.assertEqual(got, "cf")

    def test_matches_cf_by_aweme_name(self):
        """乘方计划列表的 anchor_show_id 可能是空（占位符），要靠昵称兜底。"""
        fake = self._plans([{"anchor_name": "示例达人A", "anchor_show_id": ""}],
                           [{"anchor_name": "OTHER", "anchor_show_id": "999"}])
        with mock.patch.object(live_room._live, "_live_plans", side_effect=fake):
            got = live_room.scene_for(1, 2, "2026-12-05",
                                      aweme_name="示例达人A")
        self.assertEqual(got, "cf")

    def test_matches_uni(self):
        fake = self._plans([{"anchor_name": "CF号", "anchor_show_id": "1"}],
                           [{"anchor_name": "UNI号", "anchor_show_id": "2"}])
        with mock.patch.object(live_room._live, "_live_plans", side_effect=fake):
            got = live_room.scene_for(1, 2, "2026-12-05", show_id="2")
        self.assertEqual(got, "uni")

    def test_falls_back_to_cf_when_only_cf_plans(self):
        """匹配不上但账户只有乘方计划 → 按「乘方/全域互斥」判 cf。"""
        fake = self._plans([{"anchor_name": "示例达人A", "anchor_show_id": ""}], [])
        with mock.patch.object(live_room._live, "_live_plans", side_effect=fake):
            got = live_room.scene_for(1, 2, "2026-12-05", show_id="nope")
        self.assertEqual(got, "cf")

    def test_cf_hit_skips_uni_plans(self):
        """命中乘方就不再拉全域计划列表（省一次接口/避免额外汇总延迟）。"""
        seen = []
        fake = self._plans(
            [{"anchor_name": "示例达人A", "anchor_show_id": "1000000000000020"}], [])

        def spy(adv, scene, max_pages=3):
            seen.append(scene)
            return fake(adv, scene, max_pages)

        with mock.patch.object(live_room._live, "_live_plans", side_effect=spy):
            self.assertEqual(live_room.scene_for(1, 2, show_id="1000000000000020"), "cf")
        self.assertEqual(seen, ["cf"])

    def test_defaults_to_uni_on_error(self):
        def boom(*a, **k):
            raise RuntimeError("40100")
        with mock.patch.object(live_room._live, "_live_plans", side_effect=boom):
            self.assertEqual(live_room.scene_for(1, 2), "uni",
                             "判不出场景时退回修复前行为，不能让大屏整块挂掉")


class CfCellTest(_Base):
    """乘方直播当日报表 → 概览成交/成单（净成交口径）。"""

    @staticmethod
    def _row(name, sid, cost, gmv, net, orders, oc):
        return {"dimensions": {
                    "stat_time_day": {"ValueStr": "2026-12-05"},
                    "anchor_name": {"ValueStr": name},
                    "anchor_id": {"ValueStr": "123"},
                    "anchor_show_id": {"ValueStr": sid}},
                "metrics": {
                    "stat_cost": {"Value": cost},
                    "total_pay_order_gmv_include_coupon_for_roi2": {"Value": gmv},
                    "total_order_settle_amount_for_roi2_1h": {"Value": net},
                    "total_order_settle_count_for_roi2_1h": {"Value": orders},
                    "stat_cost_for_overall_roi2": {"Value": oc}}}

    def test_filters_to_this_anchor(self):
        rows = [self._row("示例达人A", "1000000000000020", 100.0, 260.0, 250.0, 2, 110.0),
                self._row("别人家", "999", 50.0, 0.0, 0.0, 0, 55.0)]
        with mock.patch.object(live_room._live, "_rep_live", return_value=rows):
            cell = live_room.cf_cell(9000000000000001, "2026-12-05",
                                     show_id="1000000000000020")
        self.assertTrue(cell["matched"])
        self.assertEqual(cell["rows"], 1)
        self.assertEqual(cell["net_gmv"], 250.0)
        self.assertEqual(cell["net_orders"], 2)
        self.assertEqual(cell["net_roi"], 2.5)
        self.assertEqual(cell["overall_roi"], round(250.0 / 110.0, 2))

    def test_single_anchor_fallback(self):
        """前端没传 show_id 时，账户只有一个主播就直接用（乘方单号常见）。"""
        rows = [self._row("示例达人A", "1000000000000020", 100.0, 260.0, 250.0, 2, 110.0)]
        with mock.patch.object(live_room._live, "_rep_live", return_value=rows):
            cell = live_room.cf_cell(1, "2026-12-05", show_id="")
        self.assertTrue(cell["matched"])
        self.assertEqual(cell["net_gmv"], 250.0)

    def test_no_match_is_flagged(self):
        rows = [self._row("A", "1", 1.0, 0, 0, 0, 1.0),
                self._row("B", "2", 2.0, 0, 0, 0, 2.0)]
        with mock.patch.object(live_room._live, "_rep_live", return_value=rows):
            cell = live_room.cf_cell(1, "2026-12-05", show_id="zzz")
        self.assertFalse(cell["matched"])
        self.assertEqual(cell["net_gmv"], 0.0)


class CfHourlyTest(_Base):
    """乘方分时曲线：复用 live.hourly_cf，按本场小时区间截取。"""

    POINTS = [
        {"hour": "14:00 ~ 15:00", "cost": 9.0, "gmv": 0.0, "net_gmv": 0.0, "net_roi": 0.0},
        {"hour": "15:00 ~ 16:00", "cost": 32.62, "gmv": 0.0, "net_gmv": 0.0, "net_roi": 0.0},
        {"hour": "16:00 ~ 17:00", "cost": 153.15, "gmv": 0.0, "net_gmv": 100.0, "net_roi": 0.65},
        {"hour": "18:00 ~ 19:00", "cost": 10.41, "gmv": 0.0, "net_gmv": 0.0, "net_roi": 0.0},
        {"hour": "19:00 ~ 20:00", "cost": 0.07, "gmv": 0.0, "net_gmv": 0.0, "net_roi": 0.0},
    ]

    def test_session_window_and_frontend_shape(self):
        with mock.patch.object(live_room._live, "hourly_cf",
                               return_value={"ok": True, "points": self.POINTS}):
            rows = live_room.cf_hourly(9000000000000001, "2026-12-05",
                                       "2026-12-05 15:24:52", "2026-12-05 18:26:30")
        self.assertEqual([r["stat_datetime"] for r in rows],
                         ["2026-12-05 15:00", "2026-12-05 16:00", "2026-12-05 18:00"],
                         "只保留本场开播~结束小时内的小时点（多场不串）")
        r16 = rows[1]
        self.assertEqual(r16["stat_cost"], 153.15)
        self.assertEqual(r16["total_pay_order_gmv_for_roi2"], 100.0,
                         "乘方成交取净成交金额")
        self.assertEqual(r16["total_prepay_and_pay_order_roi2"], 0.65)
        self.assertEqual(r16["scene"], "cf")
        self.assertIn("total_pay_order_gmv_for_roi2", r16,
                      "字段名必须和 uni 小时曲线一致，前端不用改")

    def test_failure_raises_for_safe_wrapper(self):
        with mock.patch.object(live_room._live, "hourly_cf",
                               return_value={"ok": False, "msg": "40100 共享频控"}):
            with self.assertRaises(RuntimeError):
                live_room.cf_hourly(1, "2026-12-05")

    def test_cross_midnight_session_keeps_launch_night(self):
        pts = [{"hour": "22:00 ~ 23:00", "cost": 1.0},
               {"hour": "23:00 ~ 00:00", "cost": 2.0},
               {"hour": "00:00 ~ 01:00", "cost": 3.0},
               {"hour": "01:00 ~ 02:00", "cost": 4.0}]
        with mock.patch.object(live_room._live, "hourly_cf",
                               return_value={"ok": True, "points": pts}):
            rows = live_room.cf_hourly(1, "2026-12-05",
                                       "2026-12-05 23:10:00", "2026-12-06 01:30:00")
        self.assertEqual([r["stat_cost"] for r in rows], [2.0],
                         "跨零点场次：开播当晚只保留 >= 开播小时的点（次日数据另一天拉）")


class ProductRowsTest(_Base):
    """ROOM_PRODUCT_LIST 商品行（乘方唯一能拿到的商品维度消耗源）。"""

    @staticmethod
    def _fake_get(path, params, **kw):
        return {"code": 0, "data": {"page_info": {"total_page": 1}, "rows": [
            {"dimensions": {"product_id": {"Value": "9000000000000000003"}},
             "metrics": {"live_cost_per_product": {"Value": 10.0},
                         "luban_live_pay_order_gmv": {"Value": 100.0},
                         "luban_live_pay_order_count": {"Value": 2},
                         "live_pay_order_roi_per_product": {"Value": 10.0}}},
            {"dimensions": {"product_id": {"Value": "2"}},
             "metrics": {"live_cost_per_product": {"Value": 5.0},
                         "luban_live_pay_order_gmv": {"Value": 0.0},
                         "luban_live_pay_order_count": {"Value": 0},
                         "live_pay_order_roi_per_product": {"Value": 0.0}}},
        ]}}

    def test_room_cost_sums_product_rows(self):
        with mock.patch.object(qc_api, "get", side_effect=self._fake_get):
            rows = live_room.product_rows(11, 22, "2026-12-05")
            c = live_room.room_cost(11, 22, "2026-12-05")
        self.assertEqual(len(rows), 2)
        self.assertEqual(c["cost"], 15.0)
        self.assertEqual(c["gmv"], 100.0)
        self.assertEqual(c["orders"], 2)
        self.assertEqual(c["n_products"], 2)

    def test_cf_products_sorted_and_flagged(self):
        with mock.patch.object(live_room, "product_rows", return_value=[
                {"product_id": "111", "cost": 10.0, "gmv": 0.0, "orders": 0, "roi": 0.0},
                {"product_id": "222", "cost": 20.0, "gmv": 5.0, "orders": 1, "roi": 0.25}]):
            rows = live_room.cf_products(1, 2, "2026-12-05")
        self.assertEqual([r["product_id"] for r in rows], ["222", "111"])
        self.assertTrue(rows[0]["no_detail"])
        self.assertEqual(rows[0]["title"], "222")
        self.assertEqual(rows[0]["live_cost_per_product"], 20.0)
        self.assertEqual(rows[0]["luban_live_pay_order_gmv"], 5.0)


class ScreenCfTest(_Base):
    """乘方场次大屏：概览成交/分时/商品改走乘方口径，拿不到的标 unsupported。"""

    @staticmethod
    def _fake_extra():
        m = mock.MagicMock()
        m.comment_list.return_value = {"ok": False}
        return m

    def test_cf_branch(self):
        pats = [
            mock.patch.object(live_room, "detail", return_value={
                "start_time": "2026-12-05 15:25:32",
                "end_time": "2026-12-05 18:26:30",
                "aweme_name": "示例达人A"}),
            mock.patch.object(live_room, "scene_for", return_value="cf"),
            mock.patch.object(live_room, "room_cost", return_value={
                "cost": 269.53, "gmv": 0.0, "orders": 0, "n_products": 4}),
            mock.patch.object(live_room, "flow_real",
                              return_value={"watch": 719, "gmv": 0.0}),
            mock.patch.object(live_room, "cf_cell", return_value={
                "cost": 334.32, "gmv": 0.0, "net_gmv": 1234.5, "net_orders": 7,
                "net_roi": 3.69, "overall_cost": 340.0, "overall_roi": 3.63,
                "matched": True, "rows": 1, "days": {}}),
            mock.patch.object(live_room, "cf_products", return_value=[
                {"product_id": "9000000000000000003", "no_detail": True}]),
            mock.patch.object(live_room, "cf_hourly", return_value=[
                {"stat_datetime": "2026-12-05 15:00", "stat_cost": 32.62,
                 "total_pay_order_gmv_for_roi2": 0.0,
                 "total_prepay_and_pay_order_roi2": 0.0, "scene": "cf"}]),
            mock.patch.dict(sys.modules, {"extra": self._fake_extra()}),
        ]
        for p in pats:
            p.start()
        try:
            out = live_room.screen(9000000000000001, 9000000000000000002,
                                   day="2026-12-05", show_id="1000000000000020")
        finally:
            for p in pats:
                p.stop()
        self.assertEqual(out["errors"], [])
        self.assertEqual(out["scene"], "cf")
        self.assertTrue(out["is_cf"])
        # 概览成交/成单 = 乘方净成交口径（原来恒 0）
        self.assertEqual(out["cost"]["gmv"], 1234.5)
        self.assertEqual(out["cost"]["orders"], 7)
        self.assertEqual(out["cost"]["basis"], "cf")
        self.assertEqual(out["cost"]["overall_roi"], 3.63,
                         "综合营销 ROI 口径（前端用它显示整体 ROI）")
        self.assertEqual(out["cost"]["overall_cost"], 340.0)
        self.assertEqual(out["cost"]["cf_cost"], 334.32)
        self.assertEqual(out["cost"]["cost"], 269.53, "消耗仍用大屏消耗口径（用户说 270 正常）")
        self.assertEqual(out["cf"]["net_roi"], 3.69)
        # 流量/成交来源、人群画像标「乘方不提供」，不再假 0
        self.assertEqual(out["flow"]["rows"], [])
        self.assertTrue(out["flow"]["unsupported"])
        self.assertTrue(out["gmv_flow"]["unsupported"])
        # v3.7.8：平台确认无「人群画像/实时在线/曝光」接口后，大屏人群画像卡已删，
        # screen() 不再返回 users/pay_users（前端已无引用），此处断言字段已移除。
        self.assertNotIn("users", out)
        self.assertIn("follow", out["unsupported"])
        self.assertIn("flow", out["unsupported"])
        # 分时、商品走乘方数据
        self.assertEqual(out["hourly"][0]["stat_cost"], 32.62)
        self.assertTrue(out["products"][0]["no_detail"])

    def test_uni_branch_keeps_old_calls(self):
        calls = {"flow": 0, "products": 0, "hourly": 0}

        def f_flow(*a, **k):
            calls["flow"] += 1
            return {"rows": [{"k": "live_pc_qian_chuan", "label": "千川 PC",
                              "kind": "pay", "value": 10.0}]}

        def f_prod(*a, **k):
            calls["products"] += 1
            return [{"title": "x"}]

        def f_hour(*a, **k):
            calls["hourly"] += 1
            return [{"stat_datetime": "2026-12-05 20:00", "stat_cost": 5.0}]

        pats = [
            mock.patch.object(live_room, "detail", return_value={
                "start_time": "2026-12-05 19:00:00", "aweme_name": "示例账户C"}),
            mock.patch.object(live_room, "scene_for", return_value="uni"),
            mock.patch.object(live_room, "room_cost", return_value={"cost": 1}),
            mock.patch.object(live_room, "flow_real", return_value={"watch": 2}),
            mock.patch.object(live_room, "flow", side_effect=f_flow),
            mock.patch.object(live_room, "products", side_effect=f_prod),
            mock.patch.object(live_room, "users", return_value={"city": []}),
            mock.patch.object(live_room, "hourly", side_effect=f_hour),
            mock.patch.dict(sys.modules, {"extra": self._fake_extra()}),
        ]
        for p in pats:
            p.start()
        try:
            out = live_room.screen(1, 2, day="2026-12-05")
        finally:
            for p in pats:
                p.stop()
        self.assertEqual(out["errors"], [])
        self.assertEqual(out["scene"], "uni")
        self.assertFalse(out["is_cf"])
        self.assertNotIn("unsupported", out)
        self.assertNotIn("cf", out)
        self.assertEqual(calls, {"flow": 2, "products": 1, "hourly": 1},
                         "全域分支行为不变（流量+成交来源各一次，商品/小时各一次）")
        self.assertEqual(out["hourly"][0]["stat_cost"], 5.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
