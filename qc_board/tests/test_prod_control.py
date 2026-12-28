# -*- coding: utf-8 -*-
"""推商品（商品全域）计划调控 —— qc_board/ops.py 单元测试。

背景（P0，官方文档核对，2026-12-06 用户报障）：
  用户原话：「推商品计划下的一键起量这个不对，他跟直播的一键起量不是一样的，
  素材追投也是不对」。千川后台「推商品 · 新建调控任务」三件套 =
  一键起量 / 素材追投 / 搜索抢首屏；开放平台只有前两个的接口，且商品口径
  只认 advertiser_id / ad_id / scene / name / budget / duration / material_ids
  （直播口径的 smart_bid_type / external_action / roi2_goal / bid 不能传）。

官方依据（快照 docs/api_snapshot_20261126.zip）：
  * create   doc_id=9000000000000001  名称条件必填(1-50字)、duration 0.5~24h 步进0.5、
            material_ids 最多20个仅视频；smart_bid_type/external_action 仅直播全域条件必填
  * list     doc_id=9000000000000002  marketing_goal 必填 VIDEO_PROM_GOODS/LIVE_PROM_GOODS
  * status   doc_id=9000000000000003  data.task_ids + data.errors[]
  * budget   doc_id=9000000000000004  update_budget_infos:[{task_id,budget}]
                                     data.results:[{task_id,status,error_message}]
  * duration doc_id=9000000000000005  update_duration_infos:[{task_id,duration}]
                                     1.5h~24h 且 0.5 的倍数；data.results.task_ids/errors

原则：只 mock qc_api.get/post，零网络、不创建真实调控任务（花钱）、不启动 board.py。
运行（仓库根目录）：
    python3 -m unittest discover -s qc_board/tests -v
"""
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from unittest import mock

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(_HERE))   # qc_board/

import ops       # noqa: E402
import qc_api    # noqa: E402

ADV = 123
PROD_AD = 9001        # 商品计划（写进 plans_123.json）
LIVE_AD = 5555        # 直播计划（不在商品快照里）


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._patchers = [
            mock.patch.object(ops, "LOG_PATH", os.path.join(self.tmp, "ops_log.jsonl")),
            mock.patch.object(ops, "SNAP_DIR", self.tmp),
            mock.patch.object(ops, "ADJUST_BATCH_SLEEP", 0),
        ]
        for p in self._patchers:
            p.start()
        self.calls = []       # [(path, payload)]
        self.gets = []        # [(path, params)]

    def tearDown(self):
        for p in reversed(self._patchers):
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _write_plans(self, plans=None):
        plans = plans if plans is not None else {
            str(PROD_AD): {"name": "20261201_推商品计划", "budget": 1000},
        }
        with open(os.path.join(self.tmp, "plans_%d.json" % ADV), "w",
                  encoding="utf-8") as f:
            json.dump(plans, f, ensure_ascii=False)

    def _post(self, responder):
        def fake_post(path, payload=None, host=None):
            self.calls.append((path, payload))
            return responder(path, payload)
        return mock.patch.object(qc_api, "post", side_effect=fake_post)

    def _get(self, responder):
        def fake_get(path, params=None, host=None):
            self.gets.append((path, params))
            return responder(path, params)
        return mock.patch.object(qc_api, "get", side_effect=fake_get)

    def _last_log(self):
        with open(ops.LOG_PATH, encoding="utf-8") as f:
            rows = [json.loads(x) for x in f if x.strip()]
        return rows[-1]


# ══════════════════════════════════════════════════════════════════════
# 1. 创建：推商品口径请求体（不实际创建）
# ══════════════════════════════════════════════════════════════════════
class ControlProductPayloadTest(_Base):
    def setUp(self):
        super().setUp()
        self._write_plans()

    def _ok(self):
        return {"code": 0, "message": "success", "data": {"id": 888800001}}

    def test_boost_payload_has_only_product_fields(self):
        with self._post(lambda p, pl: self._ok()):
            r = ops.control_product(ADV, "acct", PROD_AD, "SMART_BOOST",
                                    budget=300, duration=2, name="测试起量")
        self.assertTrue(r["ok"])
        self.assertEqual(r["task_id"], "888800001")
        self.assertEqual(len(self.calls), 1)
        path, payload = self.calls[0]
        self.assertEqual(path, ops.P_CT_CREATE)
        self.assertEqual(payload, {
            "advertiser_id": ADV, "ad_id": PROD_AD, "scene": "SMART_BOOST",
            "name": "测试起量", "budget": 300.0, "duration": 2.0,
        })
        # 直播专属字段一个都不能出现（传了会被判参数错）
        for live_key in ("smart_bid_type", "external_action", "roi2_goal",
                         "bid", "audience", "room_material_id", "material_type",
                         "marketing_goal"):
            self.assertNotIn(live_key, payload)
        self.assertEqual(self._last_log()["kind"], "prod_control")

    def test_material_payload_only_product_fields_plus_material_ids(self):
        with self._post(lambda p, pl: self._ok()):
            r = ops.control_product(ADV, "acct", PROD_AD, "MATERIAL_ADD_BUDGET",
                                    budget=200, duration=0.5,
                                    material_ids=["11", "11", "22", 33],
                                    name="测试追投")
        self.assertTrue(r["ok"])
        payload = self.calls[0][1]
        self.assertEqual(payload["scene"], "MATERIAL_ADD_BUDGET")
        self.assertEqual(payload["material_ids"], [11, 22, 33])   # 去重保序
        self.assertNotIn("smart_bid_type", payload)
        self.assertNotIn("roi2_goal", payload)
        self.assertNotIn("external_action", payload)

    def test_default_name_matches_backend_rule(self):
        with self._post(lambda p, pl: self._ok()):
            ops.control_product(ADV, "acct", PROD_AD, "SMART_BOOST",
                                budget=300, duration=2)
        name = self.calls[0][1]["name"]
        self.assertRegex(name, r"^\d{8}_一键起量_\d{4}$")
        self.assertLessEqual(len(name), 50)

    def test_budget_over_mother_plan_rejected_before_api(self):
        with self._post(lambda p, pl: self._ok()):
            r = ops.control_product(ADV, "acct", PROD_AD, "SMART_BOOST",
                                    budget=1001, duration=2, name="x")
        self.assertFalse(r["ok"])
        self.assertIn("母计划预算", r["msg"])
        self.assertEqual(self.calls, [])

    def test_material_requires_ids_and_max_20(self):
        with self._post(lambda p, pl: self._ok()):
            r1 = ops.control_product(ADV, "acct", PROD_AD, "MATERIAL_ADD_BUDGET",
                                     budget=100, duration=1)
            r2 = ops.control_product(ADV, "acct", PROD_AD, "MATERIAL_ADD_BUDGET",
                                     budget=100, duration=1,
                                     material_ids=list(range(1, 22)))
        self.assertFalse(r1["ok"])
        self.assertIn("至少", r1["msg"])
        self.assertFalse(r2["ok"])
        self.assertIn("20", r2["msg"])
        self.assertEqual(self.calls, [])

    def test_duration_validation(self):
        with self._post(lambda p, pl: self._ok()):
            bad = [
                ops.control_product(ADV, "acct", PROD_AD, "SMART_BOOST", budget=100),
                ops.control_product(ADV, "acct", PROD_AD, "SMART_BOOST",
                                    budget=100, duration=1.25),
                ops.control_product(ADV, "acct", PROD_AD, "SMART_BOOST",
                                    budget=100, duration=25),
                ops.control_product(ADV, "acct", PROD_AD, "SMART_BOOST",
                                    budget=100, duration=0.2),
            ]
        self.assertTrue(all(not x["ok"] for x in bad))
        self.assertEqual(self.calls, [])

    def test_duration_boundaries_accepted(self):
        with self._post(lambda p, pl: self._ok()):
            r1 = ops.control_product(ADV, "acct", PROD_AD, "SMART_BOOST",
                                     budget=100, duration=0.5, name="a")
            r2 = ops.control_product(ADV, "acct", PROD_AD, "SMART_BOOST",
                                     budget=100, duration=24, name="b")
        self.assertTrue(r1["ok"])
        self.assertTrue(r2["ok"])
        self.assertEqual([x[1]["duration"] for x in self.calls], [0.5, 24.0])

    def test_name_length_limit(self):
        with self._post(lambda p, pl: self._ok()):
            r = ops.control_product(ADV, "acct", PROD_AD, "SMART_BOOST",
                                    budget=100, duration=1, name="名" * 51)
        self.assertFalse(r["ok"])
        self.assertIn("50", r["msg"])
        self.assertEqual(self.calls, [])

    def test_api_failure_surfaces_message(self):
        with self._post(lambda p, pl: {"code": 40002, "message": "计划不满足调控条件"}):
            r = ops.control_product(ADV, "acct", PROD_AD, "SMART_BOOST",
                                    budget=100, duration=1, name="x")
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], 40002)
        self.assertIn("不满足", r["msg"])
        self.assertEqual(self._last_log()["ok"], 0)


# ══════════════════════════════════════════════════════════════════════
# 2. control() 的 _PROD 哨兵分流（board.py 不改的前提下复用同一路由）
# ══════════════════════════════════════════════════════════════════════
class ControlSentinelTest(_Base):
    def setUp(self):
        super().setUp()
        self._write_plans()

    def test_prod_sentinel_strips_suffix_and_drops_live_fields(self):
        def responder(p, pl):
            return {"code": 0, "message": "success", "data": {"id": 1}}

        with self._post(responder):
            r = ops.control(ADV, "acct", PROD_AD, "SMART_BOOST_PROD",
                            budget=300, duration=2, name="起量",
                            roi2_goal=1.8, bid=10,
                            external_action="AD_CONVERT_TYPE_LIVE_HEAT",
                            smart_bid_type="SMART_BID_CUSTOM")
        self.assertTrue(r["ok"])
        payload = self.calls[0][1]
        self.assertEqual(payload["scene"], "SMART_BOOST")   # 发给官方的还是标准 scene
        for live_key in ("roi2_goal", "bid", "external_action", "smart_bid_type"):
            self.assertNotIn(live_key, payload)

    def test_prod_material_sentinel(self):
        with self._post(lambda p, pl: {"code": 0, "data": {"id": 2}}):
            r = ops.control(ADV, "acct", PROD_AD, "MATERIAL_ADD_BUDGET_PROD",
                            budget=200, duration=1, material_ids=[7])
        self.assertTrue(r["ok"])
        self.assertEqual(self.calls[0][1]["material_ids"], [7])


# ══════════════════════════════════════════════════════════════════════
# 3. 台账查询：marketing_goal 自动判定（商品/直播两口径都对）
# ══════════════════════════════════════════════════════════════════════
def _list_resp(task_list=None, total=1):
    return {"code": 0, "message": "success", "data": {
        "task_list": task_list if task_list is not None else [{
            "task_id": 7001, "name": "t", "task_status": "PROCESSING",
            "budget": 300, "duration": 7200,
            "metrics": {"stat_cost_for_roi2_assist": 12.5},
        }],
        "page_info": {"page": 1, "page_size": 100, "total_number": total,
                      "total_page": 1},
    }}


class CtListGoalTest(_Base):
    def test_product_plan_auto_uses_video_goal(self):
        self._write_plans()
        with self._get(lambda p, q: _list_resp()):
            r = ops.ct_list(ADV, PROD_AD, "SMART_BOOST",
                            "2026-11-30 00:00:00", "2026-12-06 23:59:59")
        self.assertTrue(r["ok"])
        self.assertEqual(self.gets[0][1]["marketing_goal"], "VIDEO_PROM_GOODS")
        self.assertEqual(r["marketing_goal"], "VIDEO_PROM_GOODS")
        # 推商品没有 smart_bid_type，「方式」列显示工具名而不是「—」
        self.assertEqual(r["tasks"][0]["bid_label"], "一键起量")
        self.assertEqual(r["tasks"][0]["duration"], 2.0)   # 秒 → 小时

    def test_live_plan_auto_keeps_live_goal(self):
        self._write_plans()      # 不含 LIVE_AD
        resp = _list_resp(task_list=[{
            "task_id": 7002, "name": "t2", "task_status": "PROCESSING",
            "budget": 300, "duration": 3600,
            "smart_bid_type": "SMART_BID_CONSERVATIVE",
            "external_action": "AD_CONVERT_TYPE_LIVE_SUCCESSORDER_PAY",
        }])
        with self._get(lambda p, q: resp):
            r = ops.ct_list(ADV, LIVE_AD, "MATERIAL_ADD_BUDGET",
                            "2026-11-30 00:00:00", "2026-12-06 23:59:59")
        self.assertEqual(self.gets[0][1]["marketing_goal"], "LIVE_PROM_GOODS")
        self.assertEqual(r["tasks"][0]["bid_label"], "放量投放")
        self.assertEqual(r["tasks"][0]["action_label"], "直播间成交")

    def test_explicit_marketing_goal_wins(self):
        self._write_plans()
        with self._get(lambda p, q: _list_resp()):
            ops.ct_list(ADV, PROD_AD, "SMART_BOOST", "a", "b",
                        marketing_goal="LIVE_PROM_GOODS")
        self.assertEqual(self.gets[0][1]["marketing_goal"], "LIVE_PROM_GOODS")

    def test_missing_snapshot_falls_back_to_live(self):
        # 不写 plans 文件：保持旧行为（直播口径），不能因为读不到快照就报错
        with self._get(lambda p, q: _list_resp()):
            r = ops.ct_list(ADV, PROD_AD, "SMART_BOOST", "a", "b")
        self.assertTrue(r["ok"])
        self.assertEqual(self.gets[0][1]["marketing_goal"], "LIVE_PROM_GOODS")


# ══════════════════════════════════════════════════════════════════════
# 4. 改预算 / 改时长 / 改状态：请求体与 data.results 解析
# ══════════════════════════════════════════════════════════════════════
class TaskUpdateTest(_Base):
    def test_budget_uses_update_budget_infos(self):
        with self._post(lambda p, pl: {"code": 0, "data": {"results": [
                {"task_id": 77, "status": True, "error_message": ""}]}}):
            r = ops.ct_budget(ADV, 77, 600)
        self.assertTrue(r["ok"])
        payload = self.calls[0][1]
        self.assertEqual(payload["update_budget_infos"],
                         [{"task_id": 77, "budget": 600.0}])
        self.assertNotIn("task_id", payload)       # 旧实现的错法，不能再出现
        self.assertNotIn("budget", payload)

    def test_budget_partial_failure_is_reported(self):
        with self._post(lambda p, pl: {"code": 0, "data": {"results": [
                {"task_id": 77, "status": False, "error_message": "超过母计划预算"}]}}):
            r = ops.ct_budget(ADV, 77, 99999)
        self.assertFalse(r["ok"])
        self.assertIn("母计划预算", r["msg"])

    def test_duration_request_and_success(self):
        with self._post(lambda p, pl: {"code": 0, "data": {"results": {
                "task_ids": [77], "errors": []}}}):
            r = ops.ct_duration(ADV, 77, 3)
        self.assertTrue(r["ok"])
        payload = self.calls[0][1]
        self.assertEqual(payload["update_duration_infos"],
                         [{"task_id": 77, "duration": 3.0}])

    def test_duration_rejects_below_1_5h(self):
        with self._post(lambda p, pl: {"code": 0, "data": {"results": {}}}):
            r = ops.ct_duration(ADV, 77, 1.0)
        self.assertFalse(r["ok"])
        self.assertIn("1.5", r["msg"])
        self.assertEqual(self.calls, [])

    def test_duration_failure_listed(self):
        with self._post(lambda p, pl: {"code": 0, "data": {"results": {
                "task_ids": [], "errors": [{"task_id": 77,
                                           "error_message": "任务已结束"}]}}}):
            r = ops.ct_duration(ADV, 77, 2)
        self.assertFalse(r["ok"])
        self.assertIn("已结束", r["msg"])

    def test_status_partial_errors(self):
        with self._post(lambda p, pl: {"code": 0, "data": {
                "task_ids": [1], "errors": [{"task_id": 2,
                                             "error_message": "任务不存在"}]}}):
            r = ops.ct_status(ADV, [1, 2], "PAUSE")
        self.assertFalse(r["ok"])
        self.assertIn("不存在", r["msg"])
        self.assertEqual(r["task_ids"], [1])

    def test_status_all_success(self):
        with self._post(lambda p, pl: {"code": 0, "data": {
                "task_ids": [1, 2], "errors": []}}):
            r = ops.ct_status(ADV, [1, 2], "DISABLE")
        self.assertTrue(r["ok"])
        self.assertEqual(self.calls[0][1]["opt_type"], "DISABLE")


if __name__ == "__main__":
    unittest.main()
