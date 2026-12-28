# -*- coding: utf-8 -*-
"""直播调控台账（v3.7.7）测试：分页/DESC 取最新 + 今天新建任务不遗漏。

背景（用户 2026-12-06 15:5x 报障）：
  「直播计划抽屉 · 调控台账」只显示老任务，今天 15:53~15:56 新建的
  「20261206_素材追投_15:55:49」(9000000000000001) 和「香薰定向成交100」
  (9000000000000002) 不显示。真实原因：台账只在抽屉展开时拉一次、没有自动
  刷新（用户看的是旧快照，数据链路本身是全的）；但代码里还埋着两个会真丢
  任务的坑，这次一并修掉：
    ① qc_ops.ct_list 旧实现 page=1、page_size=50，且不传排序 —— 官方
       control_task/list 的 order_type 默认 **ASC**（按 create_time），
       等于永远只拿「最老的 50 条」；某计划某 scene 累计任务 >50 后，
       最新建的任务永远翻不到。
    ② 40100 频控重试耗尽时返回 ok=False，前端对每个 scene 静默 continue，
       整段台账凭空少一块；现在保留已取到的部分并给 warn/errs。
  board.py 的 /api/live/ct 也收口成模块级 live_ct()：合并两 scene、task_id
  去重、条数对不上时写 errors、带 ts/fetched_at（前端可显示「更新于」）。

原则：全部 mock `qc_api.get`，不出网、不读 token、不启动 board.py、不真睡。
运行（仓库根目录）：
    python3 -m unittest discover -s qc_board/tests -q
    python3 qc_board/tests/test_live_ct.py -v
"""
import json
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
BOARD_ROOT = os.path.dirname(HERE)
sys.path.insert(0, BOARD_ROOT)

import board      # noqa: E402
import ops        # noqa: E402
import qc_api     # noqa: E402

ADV = 9000000000000003
AD_ID = 9000000000000004
TODAY_NEW = "9000000000000001"      # 20261206_素材追投_15:55:49（用户报障之一）
TODAY_NEW2 = "9000000000000002"     # 香薰定向成交100（用户报障之二）


def _task(tid, name="", status="PROCESSING", start="2026-12-06 15:55:49",
          scene="MATERIAL_ADD_BUDGET", cost=0.0, budget=300):
    """造一条控制任务接口原始 task（未解析态）"""
    return {
        "task_id": tid, "name": name or ("任务" + str(tid)),
        "task_status": status, "budget": budget,
        "roi2_goal": 1.5, "duration": 0.5,
        "create_time": start, "start_time": start,
        "external_action": "AD_CONVERT_TYPE_LIVE_SUCCESSORDER_PAY",
        "smart_bid_type": "SMART_BID_CUSTOM",
        "metrics": {"stat_cost_for_roi2_assist": cost,
                    "total_pay_order_gmv_for_roi2_assist": 0,
                    "total_pay_order_count_for_roi2_assist": 0,
                    "total_prepay_and_pay_order_roi2_assist": 0,
                    "show_cnt_for_roi2_assist": 0,
                    "click_cnt_for_roi2_assist": 0,
                    "ctr_for_roi2_assist": 0,
                    "convert_rate_for_roi2_assist": 0},
    }


def _parsed(tid, name="", status="PROCESSING", start="2026-12-06 15:55:49",
            scene="MATERIAL_ADD_BUDGET", cost=0.0, budget=300):
    """造一条 ops.ct_list() 解析后的 task（live_ct 只吃这一层）"""
    return {
        "task_id": str(tid), "name": name or ("任务" + str(tid)),
        "scene": scene, "scene_label": scene,
        "status": status,
        "status_label": {"PROCESSING": "调控中", "OFFLINE_TIME": "到达投放时间"}.get(
            status, status),
        "budget": budget, "roi2_goal": 1.5, "duration": 0.5,
        "start": start, "end": "",
        "action": "AD_CONVERT_TYPE_LIVE_SUCCESSORDER_PAY", "action_label": "直播间成交",
        "smart_bid_type": "SMART_BID_CUSTOM", "bid_label": "控成本投放",
        "cost": cost, "gmv": 0.0, "orders": 0, "roi": 0.0,
        "show": 0, "click": 0, "ctr": 0.0, "cvr": 0.0,
    }


def _page(tasks, total_number=None, total_page=None, page=1, page_size=100):
    return {"code": 0, "message": "success", "data": {
        "task_list": tasks,
        "page_info": {"page": page, "page_size": page_size,
                      "total_number": total_number if total_number is not None
                                      else len(tasks),
                      "total_page": total_page if total_page is not None else 1}}}


class _CtBase(unittest.TestCase):
    """mock qc_api.get；记录每次请求 payload

    频控重试不真睡：_retry 只跑一次（错误码原样透传，逻辑照样覆盖）。
    """

    def setUp(self):
        self.calls = []
        self._retry_patcher = mock.patch.object(
            ops, "_retry", lambda fn, n=3, wait=6: fn())
        self._retry_patcher.start()

    def _fake(self, responder):
        def fake_get(path, payload=None, host=None):
            self.calls.append((path, dict(payload or {})))
            return responder(len(self.calls), dict(payload or {}))
        return fake_get

    def _run(self, responder, scene="MATERIAL_ADD_BUDGET"):
        with mock.patch.object(qc_api, "get", side_effect=self._fake(responder)):
            return ops.ct_list(ADV, AD_ID, scene, "2026-11-07 00:00:00",
                               "2026-12-06 23:59:59", "示例账户E")


class CtListPagingTest(_CtBase):
    """① 必须显式 DESC 按 create_time、page_size 拉满、逐页翻到最后一页"""

    def test_v377_order_desc_page_size_100(self):
        """请求必须带 order_type=DESC / order_field=create_time / page_size=100

        旧实现不带排序 → 官方默认 ASC，第 1 页是最老的 50 条。
        """
        r = self._run(lambda n, p: _page([_task(TODAY_NEW)]))
        self.assertTrue(r["ok"], r)
        path, payload = self.calls[0]
        self.assertEqual(path, ops.P_CT_LIST)
        self.assertEqual(payload["order_type"], "DESC")
        self.assertEqual(payload["order_field"], "create_time")
        self.assertEqual(payload["page_size"], 100)
        self.assertEqual(payload["page"], 1)
        # 排序/时间窗参数保持不变
        self.assertEqual(payload["start_time"], "2026-11-07 00:00:00")
        self.assertEqual(payload["end_time"], "2026-12-06 23:59:59")
        self.assertEqual(payload["scene"], "MATERIAL_ADD_BUDGET")
        self.assertEqual(payload["marketing_goal"], "LIVE_PROM_GOODS")

    def test_paginate_all_pages_when_over_100(self):
        """>100 条时要翻页取全：今天最新任务在第 2 页也不能丢"""
        # 真实接口 DESC：第 1 页是最新的，今天新建的两条在第 1 页最前
        today = [_task(TODAY_NEW, name="20261206_素材追投_15:55:49",
                       start="2026-12-06 15:56:27"),
                 _task(TODAY_NEW2, name="香薰定向成交100",
                       start="2026-12-06 15:53:43")]
        page1 = today + [_task(str(1000 + i), start="2026-12-05 10:00:00")
                         for i in range(98)]
        page2 = [_task(str(900000 + i), start="2026-11-07 10:00:00")
                 for i in range(2)]

        def responder(n, p):
            if p["page"] == 1:
                return _page(page1, total_number=102, total_page=2, page=1)
            return _page(page2, total_number=102, total_page=2, page=2)

        r = self._run(responder)
        self.assertTrue(r["ok"], r)
        self.assertEqual(len(r["tasks"]), 102)
        self.assertEqual(r["count"], 102)
        self.assertEqual([c[1]["page"] for c in self.calls], [1, 2])
        ids = [t["task_id"] for t in r["tasks"]]
        self.assertIn(TODAY_NEW, ids)
        self.assertIn(TODAY_NEW2, ids)
        # DESC 顺序被保留（同状态、零消耗时稳定排序不改变接口顺序）
        self.assertEqual(ids[0], TODAY_NEW)
        self.assertEqual(ids[1], TODAY_NEW2)

    def test_stop_on_short_page_without_total_page(self):
        """接口没给 total_page 时，页不满 100 就认为到底，不空翻"""
        def responder(n, p):
            if p["page"] == 1:
                return _page([_task(str(i)) for i in range(100)],
                             total_number=0, total_page=0, page=1)
            return _page([_task("9000000000000001")], total_number=0,
                         total_page=0, page=2)

        r = self._run(responder)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(len(r["tasks"]), 101)

    def test_dedupe_across_pages(self):
        """分页边界重复返回同一条（接口偶发）时按 task_id 去重"""
        shared = _task("9000000000000001")

        def responder(n, p):
            if p["page"] == 1:
                return _page([shared] + [_task(str(50 + i)) for i in range(99)],
                             total_number=101, total_page=2, page=1)
            return _page([shared, _task("9000000000000002")],
                         total_number=101, total_page=2, page=2)

        r = self._run(responder)
        ids = [t["task_id"] for t in r["tasks"]]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(len(ids), 101)
        self.assertEqual(r["count"], 101)


class CtListErrorTest(_CtBase):
    """② 频控/失败不能静默吞成「没有任务」"""

    def test_first_page_error_is_explicit(self):
        r = self._run(lambda n, p: {"code": 40100, "message": "接口总频控"})
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], 40100)
        self.assertIn("频控", r["msg"])
        self.assertEqual(r["tasks"], [])
        # 前端要靠这两个字段显示「取数失败 / 更新时间」
        self.assertIn("ts", r)
        self.assertIn("fetched_at", r)

    def test_mid_page_error_keeps_partial_and_warns(self):
        """第 1 页拿到了、第 2 页被频控：保留 100 条并给 warn，不丢已取到的"""
        def responder(n, p):
            if p["page"] == 1:
                return _page([_task(str(i)) for i in range(100)],
                             total_number=150, total_page=2, page=1)
            return {"code": 40100, "message": "接口总频控"}

        r = self._run(responder)
        self.assertTrue(r["ok"])
        self.assertEqual(len(r["tasks"]), 100)
        self.assertIn("warn", r)
        self.assertIn("第2页", r["warn"])
        self.assertIn("100", r["warn"])

    def test_business_error_code_passthrough(self):
        r = self._run(lambda n, p: {"code": 40002, "message": "参数错误"})
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], 40002)
        self.assertIn("参数错误", r["msg"])


class CtListRegressionTest(_CtBase):
    """③ 用户报障的原始场景：任务总量 >50 且最新任务在「后面」时必须取到"""

    def test_today_new_tasks_not_lost_when_plan_has_many_old_tasks(self):
        """模拟 60 条旧任务 + 今天 2 条新任务（DESC 后第 1 页就该是新的）"""
        today = [_task(TODAY_NEW, name="20261206_素材追投_15:55:49",
                       start="2026-12-06 15:56:27"),
                 _task(TODAY_NEW2, name="香薰定向成交100",
                       start="2026-12-06 15:53:43")]
        old = [_task("1880%010d" % i, start="2026-11-0%d 10:00:00" % (i % 7 + 1))
               for i in range(60)]

        def responder(n, p):
            return _page(today + old, total_number=62, total_page=1, page=1)

        r = self._run(responder)
        ids = [t["task_id"] for t in r["tasks"]]
        self.assertIn(TODAY_NEW, ids)
        self.assertIn(TODAY_NEW2, ids)
        self.assertEqual(len(ids), 62)
        self.assertEqual(ids[0], TODAY_NEW)
        self.assertEqual(ids[1], TODAY_NEW2)

    def test_parsed_task_keeps_fields_frontend_needs(self):
        """台账 12 列需要的字段不能丢（任务名/状态中文/预算/ROI/开始时间/消耗等）"""
        r = self._run(lambda n, p: _page([_task(TODAY_NEW, cost=275.0)]))
        t = r["tasks"][0]
        for k in ("task_id", "name", "status_label", "budget", "roi2_goal",
                  "duration", "start", "bid_label", "action_label",
                  "cost", "gmv", "orders", "roi", "show", "click", "ctr", "cvr"):
            self.assertIn(k, t)
        self.assertEqual(t["name"], "任务" + TODAY_NEW)
        self.assertEqual(t["status_label"], "调控中")
        self.assertEqual(t["bid_label"], "控成本投放")
        self.assertEqual(t["duration"], 0.5)      # 小时，不再除以 3600
        self.assertEqual(t["cost"], 275.0)


class LiveCtMergeTest(unittest.TestCase):
    """board.live_ct()：账户级台账合并（/api/live/ct 路由的实体）"""

    def setUp(self):
        self.live = {"rows": [
            {"adv": ADV, "scene": "cf", "ad_id": str(AD_ID),
             "plan_name": "2026-10-29_直播全域投放_18:01:55",
             "anchor_name": "示例达人A"},
            {"adv": ADV, "scene": "uni", "ad_id": "9000000000000005",
             "plan_name": "全域计划", "anchor_name": "示例达人A"},
        ]}
        self.ct_calls = []
        self._patchers = [
            mock.patch.object(board, "acct", {ADV: {"short": "账户E"}}),
            mock.patch.object(board, "_live_get", lambda rng: (self.live, None)),
        ]
        for p in self._patchers:
            p.start()

    def tearDown(self):
        for p in reversed(self._patchers):
            p.stop()

    def _tasks(self, scene, n, start_prefix="2026-11-07"):
        from datetime import datetime, timedelta
        base = datetime(2026, 11, 7, 10, 0, 0)
        out = []
        for i in range(n):
            st = base + timedelta(minutes=i)
            out.append(_parsed("1880%010d" % (i + (0 if scene == "SMART_BOOST" else 500)),
                               scene=scene, start=st.strftime("%Y-%m-%d %H:%M:%S")))
        return out

    def _run(self, per_scene):
        def fake_ct(adv, ad_id, scene, start, end, short=""):
            self.ct_calls.append((adv, ad_id, scene, start, end))
            v = per_scene(scene)
            if isinstance(v, dict):
                return v
            return {"ok": True, "tasks": v, "count": len(v),
                    "ts": 1, "fetched_at": "2026-12-06 16:00:00"}
        with mock.patch.object(board.qc_ops, "ct_list", side_effect=fake_ct):
            return board.live_ct(ADV, 30)

    def test_merges_both_scenes_and_keeps_todays_new_tasks(self):
        """用户报障场景：素材追投里今天新建的两条必须出现在合并结果里"""
        mat = self._tasks("MATERIAL_ADD_BUDGET", 3)
        mat = [_parsed(TODAY_NEW, name="20261206_素材追投_15:55:49",
                       start="2026-12-06 15:56:27"),
               _parsed(TODAY_NEW2, name="香薰定向成交100",
                       start="2026-12-06 15:53:43")] + mat
        boost = self._tasks("SMART_BOOST", 2)
        r = self._run(lambda scene: mat if scene == "MATERIAL_ADD_BUDGET" else boost)
        self.assertTrue(r["ok"])
        self.assertEqual(r["total"], 7)
        self.assertEqual(r["errors"], [])
        ids = [t["task_id"] for t in r["tasks"]]
        self.assertIn(TODAY_NEW, ids)
        self.assertIn(TODAY_NEW2, ids)
        # 调控中优先，且同状态按开始时间倒序 → 今天最新两条在最前
        self.assertEqual(ids[0], TODAY_NEW)
        self.assertEqual(ids[1], TODAY_NEW2)
        self.assertEqual(r["range"]["days"], 30)
        self.assertIn("ts", r)
        self.assertIn("fetched_at", r)
        self.assertEqual(len(r["plans"]), 1)         # 只取乘方 cf，uni 不算
        # 每条任务都带上了计划信息
        for t in r["tasks"]:
            self.assertEqual(t["ad_id"], str(AD_ID))
            self.assertIn("直播全域投放", t["plan_name"])
            self.assertEqual(t["anchor_name"], "示例达人A")

    def test_processing_first_then_start_desc(self):
        old_ok = _parsed("1001", status="OFFLINE_TIME", start="2026-11-09 14:03:39")
        mid = _parsed("1002", status="PROCESSING", start="2026-12-06 15:53:43")
        new = _parsed("1003", status="PROCESSING", start="2026-12-06 15:56:27")
        r = self._run(lambda scene: [old_ok, mid, new] if scene == "SMART_BOOST" else [])
        self.assertEqual([t["task_id"] for t in r["tasks"]], ["1003", "1002", "1001"])

    def test_dedupe_same_task_id(self):
        """同一条任务被两个 scene 都返回（接口串号）时合并成一条"""
        t = _parsed(TODAY_NEW)
        r = self._run(lambda scene: [t])
        self.assertEqual(r["total"], 1)
        self.assertEqual(r["tasks"][0]["task_id"], TODAY_NEW)

    def test_count_mismatch_is_reported(self):
        """接口说 5 条、实际只拿到 2 条（频控/分页）→ errors 里必须看得见"""
        r = self._run(lambda scene: {"ok": True,
                                     "tasks": [_parsed(TODAY_NEW), _parsed(TODAY_NEW2)],
                                     "count": 5, "ts": 1, "fetched_at": "x"})
        self.assertTrue(r["ok"])
        self.assertTrue(any("共 5 条" in e and "只取到 2 条" in e for e in r["errors"]),
                        r["errors"])

    def test_scene_error_is_collected_not_silent(self):
        """某个 scene 取数失败：其它 scene 照常显示，错误进 errors"""
        def per_scene(scene):
            if scene == "SMART_BOOST":
                return {"ok": False, "code": 40100, "msg": "接口总频控", "tasks": []}
            return [_parsed(TODAY_NEW)]
        r = self._run(per_scene)
        self.assertEqual(len(r["tasks"]), 1)
        self.assertTrue(any("SMART_BOOST" in e and "频控" in e for e in r["errors"]),
                        r["errors"])

    def test_no_cf_plans_returns_note(self):
        self.live = {"rows": [{"adv": ADV, "scene": "uni", "ad_id": "1"}]}
        r = self._run(lambda scene: [])
        self.assertEqual(r["tasks"], [])
        self.assertIn("乘方直播计划", r["note"])
        self.assertEqual(self.ct_calls, [])

    def test_days_clamped(self):
        r = self._run(lambda scene: [])
        self.assertEqual(r["range"]["days"], 30)      # 默认 30 天
        with mock.patch.object(board.qc_ops, "ct_list",
                               side_effect=lambda *a, **k: {"ok": True, "tasks": [],
                                                            "count": 0}):
            self.assertEqual(board.live_ct(ADV, 999)["range"]["days"], 90)
            self.assertEqual(board.live_ct(ADV, 0)["range"]["days"], 1)


class RouteWiringTest(unittest.TestCase):
    """/api/live/ct 路由确实调用 live_ct()，且前端数据源是 /api/room/tasks"""

    def test_route_calls_live_ct(self):
        with open(os.path.join(BOARD_ROOT, "board.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn("def live_ct(adv, days=30):", src)
        i = src.index('if path == "/api/live/ct":')
        seg = src[i:i + 1600]
        self.assertIn("live_ct(adv, days)", seg)

    def test_room_tasks_route_still_source_of_truth(self):
        """抽屉台账真实数据源仍是 /api/room/tasks（不要误删）"""
        with open(os.path.join(BOARD_ROOT, "board.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn('if path == "/api/room/tasks":', src)


if __name__ == "__main__":
    unittest.main(verbosity=2)
