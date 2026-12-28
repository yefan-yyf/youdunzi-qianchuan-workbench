# -*- coding: utf-8 -*-
"""直播调控 v3.7.9 —— 语义层 / 详情 / 编辑 / 台账可见性 / 素材封面 单元测试。

用户报障（2026-12-06）：
  「直播板块调控功能不全」「台账不显示今天调控」「任务不能单独查看/单独编辑」
根因（官方 251 篇快照核对）：
  * 旧 ops.control() 把前端语义值原样/半原样转发：SMART_BOOST 不传 name、
    素材追投-控成本不传 external_action、仍传 duration → 平台判参数错
    （UI 17:16 建的任务在千川后台也没有，就是 create 失败被吞）。
  * list 应答只有 external_action_name / deep_external_action_name 中文名，
    没有 external_action 字段；material_list / room_info / audience / metrics
    全被丢弃 → 台账没缩略图、详情页没数据。
  * 平台没有 detail 接口，也没有「单独改 ROI/出价/定向」接口。

官方依据（快照 docs/api_snapshot_20261126.zip）：
  * create          9000000000000001   一键起量/素材追投字段与条件必填
  * update          9000000000000002   control_task/update：必带 name+budget
  * list            9000000000000003   filtering.search_keyword、task_list 字段
  * status/update   9000000000000004   task_ids + opt_type
  * budget/update   9000000000000005   update_budget_infos
  * duration/update 9000000000000006   update_duration_infos
  * smart_control/create  9000000000000007  一键控量（无 task_id）
  * smart_control/status  9000000000000008  停止一键控量（DISABLE）

原则：只 mock qc_api.get/post，零网络、不创建真实调控任务（花钱）、不启动 board.py。
运行（仓库根目录）：
    PYTHONPYCACHEPREFIX=/tmp/dsh_pycache python3 -m unittest discover -s qc_board/tests -q
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(_HERE))   # qc_board/

import ops       # noqa: E402
import video     # noqa: E402
import qc_api    # noqa: E402

ADV = 123
LIVE_AD = 5555


def _ok_create(tid=888800001):
    return {"code": 0, "message": "success", "data": {"id": tid}}


def _ok_update(extra=None):
    d = {"failed_infos": []}
    if extra:
        d.update(extra)
    return {"code": 0, "message": "success", "data": d}


def _list_resp(task_list=None, total=None):
    task_list = task_list if task_list is not None else [_task()]
    return {"code": 0, "message": "success", "data": {
        "task_list": task_list,
        "page_info": {"page": 1, "page_size": 100,
                      "total_number": len(task_list) if total is None else total,
                      "total_page": 1},
    }}


def _task(tid=7001, **kw):
    """一条官方 list 应答形态的任务（含 material_list/room_info/audience）。"""
    t = {
        "id": tid, "name": "起量测试", "task_status": "PROCESSING",
        "budget": 300, "duration": 7200, "create_time": "2026-12-06 17:16:00",
        "bid": 12.5, "smart_bid_type": "SMART_BID_CUSTOM",
        "external_action_name": "直播间支付",
        "deep_external_action_name": "支付ROI",
        "roi2_goal": 2.5,
        "material_list": [{
            "material_id": 111, "aweme_item_id": "222",
            "video_duration": 15.0, "title": "素材A",
            "cover_image": {"image_url": "https://cdn.example/c.jpg",
                            "width": 720, "height": 1280},
        }],
        "room_info": {"aweme_id": 333, "aweme_name": "直播间"},
        "audience": {"gender": "GENDER_MALE", "age": ["AGE_BETWEEN_24_30"]},
        "metrics": {"stat_cost_for_roi2_assist": 12.5,
                    "total_pay_order_gmv_for_roi2_assist": 50,
                    "total_pay_order_count_for_roi2_assist": 2,
                    "total_prepay_and_pay_order_roi2_assist": 4.0,
                    "show_cnt_for_roi2_assist": 1000,
                    "click_cnt_for_roi2_assist": 50,
                    "ctr_for_roi2_assist": 5.0,
                    "convert_rate_for_roi2_assist": 0.04},
    }
    t.update(kw)
    return t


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

    def _write_plans(self, budget=1000):
        with open(os.path.join(self.tmp, "plans_%d.json" % ADV), "w",
                  encoding="utf-8") as f:
            json.dump({str(LIVE_AD): {"name": "直播计划", "budget": budget}}, f,
                      ensure_ascii=False)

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


# ══════════════════════════════════════════════════════════════════════
# 1. 创建：一键起量（官方 create 9000000000000001）
# ══════════════════════════════════════════════════════════════════════
class ControlBoostTest(_Base):
    def test_boost_payload_maps_fields(self):
        with self._post(lambda p, pl: _ok_create()):
            r = ops.control(ADV, "acct", LIVE_AD, "SMART_BOOST", budget=300,
                            duration=2, name="起量A",
                            optimize_goal="直播间成交")
        self.assertTrue(r["ok"])
        self.assertEqual(r["task_id"], "888800001")
        path, payload = self.calls[0]
        self.assertEqual(path, ops.P_CT_CREATE)
        self.assertEqual(payload, {
            "advertiser_id": ADV, "ad_id": LIVE_AD, "scene": "SMART_BOOST",
            "budget": 300.0, "duration": 2.0, "name": "起量A",
            "external_action": "AD_CONVERT_TYPE_LIVE_SUCCESSORDER_PAY",
        })

    def test_boost_heat_goal(self):
        with self._post(lambda p, pl: _ok_create()):
            ops.control(ADV, "acct", LIVE_AD, "SMART_BOOST", budget=200,
                        duration=0.5, name="人气", optimize_goal="直播间人气")
        self.assertEqual(self.calls[0][1]["external_action"],
                         "AD_CONVERT_TYPE_LIVE_HEAT")

    def test_boost_requires_duration(self):
        with self._post(lambda p, pl: _ok_create()):
            r = ops.control(ADV, "acct", LIVE_AD, "SMART_BOOST", budget=300,
                            name="起量A")
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], "BAD_PARAM")
        self.assertEqual(self.calls, [])

    def test_boost_duration_step_and_range(self):
        for bad in (0.3, 0.7, 25, -1):
            with self._post(lambda p, pl: _ok_create()):
                r = ops.control(ADV, "acct", LIVE_AD, "SMART_BOOST",
                                budget=300, duration=bad, name="起量A")
            self.assertFalse(r["ok"], bad)
            self.assertEqual(r["code"], "BAD_PARAM", bad)
        self.assertEqual(self.calls, [])

    def test_boost_rejects_roi_goal(self):
        with self._post(lambda p, pl: _ok_create()):
            r = ops.control(ADV, "acct", LIVE_AD, "SMART_BOOST", budget=300,
                            duration=2, name="起量A",
                            optimize_goal="支付ROI", roi_goal=2.5)
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], "PLATFORM_NOT_SUPPORTED")

    def test_boost_rejects_material(self):
        with self._post(lambda p, pl: _ok_create()):
            r = ops.control(ADV, "acct", LIVE_AD, "SMART_BOOST", budget=300,
                            duration=2, name="起量A", material_ids=[11])
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], "BAD_PARAM")

    def test_auto_name_when_missing(self):
        with self._post(lambda p, pl: _ok_create()):
            r = ops.control(ADV, "acct", LIVE_AD, "SMART_BOOST", budget=300,
                            duration=2)
        self.assertTrue(r["ok"])
        nm = self.calls[0][1]["name"]
        self.assertTrue(nm)
        self.assertLessEqual(len(nm), 50)
        self.assertIn("任务名自动生成", "；".join(r.get("notes") or []))

    def test_budget_over_parent_rejected(self):
        self._write_plans(budget=100)
        with self._post(lambda p, pl: _ok_create()):
            r = ops.control(ADV, "acct", LIVE_AD, "SMART_BOOST", budget=200,
                            duration=2, name="起量A")
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], "PARENT_BUDGET")
        self.assertEqual(self.calls, [])

    def test_parent_budget_fallback_param(self):
        with self._post(lambda p, pl: _ok_create()):
            r = ops.control(ADV, "acct", LIVE_AD, "SMART_BOOST", budget=200,
                            duration=2, name="起量A", parent_budget=100)
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], "PARENT_BUDGET")

    def test_platform_failure_reports_code(self):
        with self._post(lambda p, pl: {"code": 40000, "message": "参数错误"}):
            r = ops.control(ADV, "acct", LIVE_AD, "SMART_BOOST", budget=300,
                            duration=2, name="起量A")
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], 40000)
        self.assertIn("参数错误", r["msg"])


# ══════════════════════════════════════════════════════════════════════
# 2. 创建：素材追投（放量 / 控成本）
# ══════════════════════════════════════════════════════════════════════
class ControlMaterialTest(_Base):
    def test_conservative_payload(self):
        with self._post(lambda p, pl: _ok_create()):
            r = ops.control(ADV, "acct", LIVE_AD, "MATERIAL_ADD_BUDGET",
                            smart_bid_type="放量", budget=2400, duration=3,
                            material_ids=[11, 12], name="追投A")
        self.assertTrue(r["ok"])
        payload = self.calls[0][1]
        self.assertEqual(payload["scene"], "MATERIAL_ADD_BUDGET")
        self.assertEqual(payload["smart_bid_type"], "SMART_BID_CONSERVATIVE")
        self.assertEqual(payload["material_ids"], [11, 12])
        self.assertEqual(payload["duration"], 3.0)
        self.assertNotIn("external_action", payload)
        self.assertNotIn("roi2_goal", payload)

    def test_conservative_rejects_roi(self):
        with self._post(lambda p, pl: _ok_create()):
            r = ops.control(ADV, "acct", LIVE_AD, "MATERIAL_ADD_BUDGET",
                            smart_bid_type="放量", budget=2400,
                            material_ids=[11], roi_goal=2.5, name="追投A")
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], "PLATFORM_NOT_SUPPORTED")

    def test_custom_roi_payload(self):
        # 前端「综合营销ROI」= 后台 ROI 目标 → 落 deep_external_action=LIVE_PAY_ROI
        with self._post(lambda p, pl: _ok_create()):
            r = ops.control(ADV, "acct", LIVE_AD, "MATERIAL_ADD_BUDGET",
                            mode="控成本", optimize_goal="综合营销ROI",
                            roi_goal=2.5, budget=2400, material_ids=[11],
                            name="追投ROI", duration=3)
        self.assertTrue(r["ok"])
        payload = self.calls[0][1]
        self.assertEqual(payload["smart_bid_type"], "SMART_BID_CUSTOM")
        self.assertEqual(payload["external_action"],
                         "AD_CONVERT_TYPE_LIVE_SUCCESSORDER_PAY")
        self.assertEqual(payload["deep_external_action"],
                         "AD_CONVERT_TYPE_LIVE_PAY_ROI")
        self.assertEqual(payload["roi2_goal"], 2.5)
        # 官方：直播素材追投-控成本不支持 duration → 不能发给平台
        self.assertNotIn("duration", payload)
        self.assertIn("duration", "；".join(r.get("notes") or []))

    def test_custom_pure_roi_payload(self):
        with self._post(lambda p, pl: _ok_create()):
            ops.control(ADV, "acct", LIVE_AD, "MATERIAL_ADD_BUDGET",
                        mode="控成本", optimize_goal="净成交ROI",
                        roi_goal=3, budget=2400, material_ids=[11], name="追投PURE")
        self.assertEqual(self.calls[0][1]["deep_external_action"],
                         "AD_CONVERT_TYPE_LIVE_PURE_PAY_ROI")

    def test_custom_bid_payload(self):
        with self._post(lambda p, pl: _ok_create()):
            r = ops.control(ADV, "acct", LIVE_AD, "MATERIAL_ADD_BUDGET",
                            smart_bid_type="控成本", optimize_goal="直播间成交",
                            bid=20, budget=2400, material_ids=[11], name="追投出价")
        self.assertTrue(r["ok"])
        payload = self.calls[0][1]
        self.assertEqual(payload["bid"], 20.0)
        self.assertEqual(payload["external_action"],
                         "AD_CONVERT_TYPE_LIVE_SUCCESSORDER_PAY")
        self.assertNotIn("deep_external_action", payload)

    def test_custom_requires_bid_or_roi(self):
        with self._post(lambda p, pl: _ok_create()):
            r = ops.control(ADV, "acct", LIVE_AD, "MATERIAL_ADD_BUDGET",
                            smart_bid_type="控成本", budget=2400,
                            material_ids=[11], name="追投")
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], "BAD_PARAM")

    def test_custom_heat_unsupported(self):
        with self._post(lambda p, pl: _ok_create()):
            r = ops.control(ADV, "acct", LIVE_AD, "MATERIAL_ADD_BUDGET",
                            smart_bid_type="控成本", optimize_goal="直播间人气",
                            budget=2400, material_ids=[11], name="追投")
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], "PLATFORM_NOT_SUPPORTED")

    def test_material_ids_limit_and_required(self):
        with self._post(lambda p, pl: _ok_create()):
            r = ops.control(ADV, "acct", LIVE_AD, "MATERIAL_ADD_BUDGET",
                            smart_bid_type="放量", budget=2400, name="追投A")
            self.assertFalse(r["ok"])
            self.assertEqual(r["code"], "BAD_PARAM")
            r = ops.control(ADV, "acct", LIVE_AD, "MATERIAL_ADD_BUDGET",
                            smart_bid_type="放量", budget=2400, name="追投A",
                            material_ids=list(range(1, 22)))
            self.assertFalse(r["ok"])
            self.assertEqual(r["code"], "BAD_PARAM")

    def test_audience_mapping(self):
        with self._post(lambda p, pl: _ok_create()):
            r = ops.control(ADV, "acct", LIVE_AD, "MATERIAL_ADD_BUDGET",
                            smart_bid_type="控成本", optimize_goal="直播间成交",
                            bid=10, budget=2400, material_ids=[11], name="追投定向",
                            target_audience={
                                "sex": "男", "age": ["24-30"],
                                "region": {"cities": [1, 2], "district": "CITY",
                                           "location_type": "CURRENT",
                                           "exclude": True},
                                "aweme_authors": [99]})
        self.assertTrue(r["ok"])
        aud = self.calls[0][1]["audience"]
        self.assertEqual(aud["gender"], "GENDER_MALE")
        self.assertEqual(aud["age"], ["AGE_BETWEEN_24_30"])
        self.assertEqual(aud["city"], [1, 2])
        self.assertEqual(aud["district"], "CITY")
        self.assertEqual(aud["location_type"], "CURRENT")
        self.assertIs(aud["district_type"], True)
        self.assertEqual(aud["aweme_fan_accounts"], [99])

    def test_audience_flat_official_fields(self):
        # ctrl-ui 契约：audience 顶层直接是官方字段（city/district_type/...），
        # 不在 region 子对象里 —— 地域不能默默丢。
        with self._post(lambda p, pl: _ok_create()):
            r = ops.control(ADV, "acct", LIVE_AD, "MATERIAL_ADD_BUDGET",
                            smart_bid_type="SMART_BID_CUSTOM",
                            external_action="AD_CONVERT_TYPE_LIVE_SUCCESSORDER_PAY",
                            bid=10, budget=2400, material_ids=[11], name="追投定向",
                            target_audience={
                                "gender": "GENDER_FEMALE",
                                "age": ["AGE_BETWEEN_24_30", "AGE_ABOVE_50"],
                                "city": [1, 2], "district": "CITY",
                                "district_type": True, "location_type": "CURRENT",
                                "aweme_fan_behaviors": ["LIVE_WATCH"],
                                "aweme_fan_behaviors_days": "DAYS_30",
                                "aweme_fan_categories": [5],
                                "aweme_fan_accounts": [99]})
        self.assertTrue(r["ok"])
        aud = self.calls[0][1]["audience"]
        self.assertEqual(aud["gender"], "GENDER_FEMALE")
        self.assertEqual(aud["age"], ["AGE_BETWEEN_24_30", "AGE_ABOVE_50"])
        self.assertEqual(aud["city"], [1, 2])
        self.assertEqual(aud["district"], "CITY")
        self.assertEqual(aud["district_type"], True)
        self.assertEqual(aud["location_type"], "CURRENT")
        self.assertEqual(aud["aweme_fan_behaviors"], ["LIVE_WATCH"])
        self.assertEqual(aud["aweme_fan_behaviors_days"], "DAYS_30")
        self.assertEqual(aud["aweme_fan_categories"], [5])
        self.assertEqual(aud["aweme_fan_accounts"], [99])

    def test_new_customer_and_exclude_fans_unsupported(self):
        for k in ("new_customer", "exclude_fans"):
            with self._post(lambda p, pl: _ok_create()):
                r = ops.control(ADV, "acct", LIVE_AD, "MATERIAL_ADD_BUDGET",
                                smart_bid_type="控成本", optimize_goal="直播间成交",
                                bid=10, budget=2400, material_ids=[11],
                                name="追投定向", target_audience={k: True})
            self.assertFalse(r["ok"])
            self.assertEqual(r["code"], "PLATFORM_NOT_SUPPORTED", k)
            self.assertEqual(self.calls, [], k)

    def test_live_room_material(self):
        with self._post(lambda p, pl: _ok_create()):
            r = ops.control(ADV, "acct", LIVE_AD, "MATERIAL_ADD_BUDGET",
                            smart_bid_type="控成本", optimize_goal="直播间成交",
                            bid=10, budget=2400, material_ids=[11],
                            room_material_id=777, name="追投画面")
        self.assertTrue(r["ok"])
        payload = self.calls[0][1]
        self.assertEqual(payload["room_material_id"], 777)
        self.assertEqual(payload["material_type"], "LIVE_ROOM")


# ══════════════════════════════════════════════════════════════════════
# 3. 创建：一键控量（smart_control/create 9000000000000007）
# ══════════════════════════════════════════════════════════════════════
class ControlSmartControlTest(_Base):
    def test_smart_control_create_payload(self):
        with self._post(lambda p, pl: {"code": 0, "data": {"request_id": "r1"}}):
            r = ops.control(ADV, "acct", LIVE_AD, "", mode="控量", budget=500)
        self.assertTrue(r["ok"])
        path, payload = self.calls[0]
        self.assertEqual(path, ops.P_SC_CREATE)
        self.assertEqual(payload, {"advertiser_id": ADV, "ad_id": LIVE_AD,
                                   "budget": 500.0})
        self.assertEqual(r["task_id"], "")      # 官方不返回 task_id
        self.assertEqual(r["scene"], "SMART_CONTROL")

    def test_smart_control_budget_required(self):
        with self._post(lambda p, pl: {"code": 0}):
            r = ops.control(ADV, "acct", LIVE_AD, "", mode="控量")
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], "BAD_PARAM")
        self.assertEqual(self.calls, [])

    def test_mode_scene_conflict(self):
        with self._post(lambda p, pl: _ok_create()):
            r = ops.control(ADV, "acct", LIVE_AD, "MATERIAL_ADD_BUDGET",
                            mode="起量", budget=300, duration=2, name="x")
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], "BAD_PARAM")

    def test_stop_smart_control(self):
        with self._post(lambda p, pl: {"code": 0, "data": {"request_id": "r2"}}):
            r = ops.ct_update(ADV, LIVE_AD, "", action="stop_control")
        self.assertTrue(r["ok"])
        path, payload = self.calls[0]
        self.assertEqual(path, ops.P_SC_STATUS)
        self.assertEqual(payload, {"advertiser_id": ADV, "ad_id": LIVE_AD,
                                   "opt_type": "DISABLE"})


# ══════════════════════════════════════════════════════════════════════
# 4. 台账列表：keyword 过滤、新字段解析、今天可见（DESC + create_time）
# ══════════════════════════════════════════════════════════════════════
class CtListLiveTest(_Base):
    def test_list_parses_official_fields(self):
        with self._get(lambda p, q: _list_resp()):
            r = ops.ct_list(ADV, LIVE_AD, "MATERIAL_ADD_BUDGET",
                            "2026-12-06 00:00:00", "2026-12-06 23:59:59")
        self.assertTrue(r["ok"])
        self.assertIn("fetched_at", r)
        t = r["tasks"][0]
        self.assertEqual(t["task_id"], "7001")
        self.assertEqual(t["create_time"], "2026-12-06 17:16:00")
        self.assertEqual(t["bid"], 12.5)
        # 官方应答没有 external_action，标签来自中文名
        self.assertEqual(t["action_label"], "支付ROI")
        self.assertEqual(t["deep_external_action_name"], "支付ROI")
        self.assertEqual(t["material_count"], 1)
        self.assertEqual(t["material_list"][0]["cover_url"],
                         "https://cdn.example/c.jpg")
        self.assertEqual(t["material_list"][0]["width"], 720)
        self.assertEqual(t["room_info"]["aweme_name"], "直播间")
        self.assertEqual(t["audience"]["gender"], "GENDER_MALE")

    def test_list_old_external_action_fallback(self):
        # 老 mock/历史数据里可能只有 external_action 代码 → 仍需翻成中文
        t = _task(external_action="AD_CONVERT_TYPE_LIVE_SUCCESSORDER_PAY",
                  external_action_name=None, deep_external_action_name=None)
        with self._get(lambda p, q: _list_resp([t])):
            r = ops.ct_list(ADV, LIVE_AD, "SMART_BOOST", "a", "b")
        self.assertEqual(r["tasks"][0]["action_label"], "直播间成交")

    def test_list_keyword_goes_to_filtering(self):
        with self._get(lambda p, q: _list_resp([_task(tid=7001)])):
            r = ops.ct_list(ADV, LIVE_AD, "SMART_BOOST", "a", "b",
                            keyword="7001", max_pages=1)
        self.assertTrue(r["ok"])
        q = self.gets[0][1]
        self.assertEqual(json.loads(q["filtering"])["search_keyword"], "7001")
        self.assertEqual(q["order_type"], "DESC")
        self.assertEqual(q["order_field"], "create_time")

    def test_list_no_filtering_by_default(self):
        with self._get(lambda p, q: _list_resp()):
            ops.ct_list(ADV, LIVE_AD, "SMART_BOOST", "a", "b")
        self.assertNotIn("filtering", self.gets[0][1])

    def test_list_frontend_field_aliases(self):
        # ctrl-ui 老字段名（task_name/created_at/external_action_label/material_ids）兜底
        with self._get(lambda p, q: _list_resp()):
            r = ops.ct_list(ADV, LIVE_AD, "SMART_BOOST", "a", "b")
        t = r["tasks"][0]
        self.assertEqual(t["task_name"], t["name"])
        self.assertIn("created_at", t)
        self.assertIn("createdAt", t)
        self.assertEqual(t["external_action_label"], t["action_label"])
        self.assertEqual(t["material_ids"], ["111"])
        self.assertEqual(t["task_status"], t["status"])

    def test_today_task_sorted_first(self):
        old = _task(tid=1, create_time="2026-01-01 00:00:00", task_status="OFFLINE_TIME")
        new = _task(tid=2, create_time="2026-12-06 17:16:00")
        with self._get(lambda p, q: _list_resp([old, new])):
            r = ops.ct_list(ADV, LIVE_AD, "SMART_BOOST", "a", "b")
        self.assertEqual([x["task_id"] for x in r["tasks"]], ["2", "1"])


# ══════════════════════════════════════════════════════════════════════
# 5. 单条详情（无 detail 接口 → list + search_keyword）
# ══════════════════════════════════════════════════════════════════════
class CtDetailTest(_Base):
    def test_detail_found(self):
        with self._get(lambda p, q: _list_resp([_task(tid=7001)])):
            r = ops.ct_detail(ADV, LIVE_AD, "7001", scene="SMART_BOOST")
        self.assertTrue(r["ok"])
        self.assertIn("fetched_at", r)
        self.assertEqual(r["task"]["task_id"], "7001")
        self.assertEqual(r["task"]["budget"], 300)
        self.assertEqual(json.loads(self.gets[0][1]["filtering"])["search_keyword"],
                         "7001")

    def test_detail_not_found(self):
        with self._get(lambda p, q: _list_resp([], total=0)):
            r = ops.ct_detail(ADV, LIVE_AD, "9999")
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], "NOT_FOUND")
        self.assertIn("fetched_at", r)

    def test_detail_scene_only_returns_latest(self):
        # 前端老入口只带 adv/ad_id/scene（不带 task_id）→ 返回该 scene 最新一条
        newer = _task(tid=7002, create_time="2026-12-06 18:00:00")
        with self._get(lambda p, q: _list_resp([_task(tid=7001), newer])):
            r = ops.ct_detail(ADV, LIVE_AD, "", scene="SMART_BOOST")
        self.assertTrue(r["ok"])
        # 列表按 create_time DESC，返回 18:00 的那条（最新）
        self.assertIsNone(r["daily_total_budget"])
        self.assertIsNone(r["can_add_budget"])
        self.assertIsNone(r["max_extra_budget"])
        self.assertEqual(r["task"]["task_id"], "7002")
        self.assertIn("room_material_id", r)
        self.assertEqual(r["detail_available"], False)

    def test_detail_missing_params(self):
        self.assertFalse(ops.ct_detail(ADV, LIVE_AD, "")["ok"])
        self.assertFalse(ops.ct_detail(ADV, "", "7001")["ok"])


# ══════════════════════════════════════════════════════════════════════
# 6. 编辑（control_task/update 9000000000000002）
# ══════════════════════════════════════════════════════════════════════
class CtUpdateTest(_Base):
    def test_budget_only_uses_budget_update(self):
        with self._post(lambda p, pl: {"code": 0, "data": {"results": [
                {"task_id": 7001, "status": True, "error_message": ""}]}}):
            r = ops.ct_update(ADV, LIVE_AD, "7001", budget=600)
        self.assertTrue(r["ok"])
        path, payload = self.calls[0]
        self.assertEqual(path, ops.P_CT_BUDGET)
        self.assertEqual(payload["update_budget_infos"],
                         [{"task_id": 7001, "budget": 600.0}])

    def test_name_only_fills_current_name_and_budget(self):
        with self._get(lambda p, q: _list_resp([_task(tid=7001, name="旧名字",
                                                      budget=300)])):
            with self._post(lambda p, pl: _ok_update()):
                r = ops.ct_update(ADV, LIVE_AD, "7001", name="新名字")
        self.assertTrue(r["ok"])
        path, payload = self.calls[0]
        self.assertEqual(path, ops.P_CT_UPDATE)
        self.assertEqual(payload["task_id"], 7001)
        self.assertEqual(payload["name"], "新名字")
        self.assertEqual(payload["budget"], 300.0)   # 官方 update 必带 budget
        self.assertEqual(r["before"]["name"], "旧名字")

    def test_roi_edit_goes_to_control_task_update(self):
        with self._get(lambda p, q: _list_resp([_task(tid=7001)])):
            with self._post(lambda p, pl: _ok_update()):
                r = ops.ct_update(ADV, LIVE_AD, "7001", roi_goal=3.2, budget=500)
        self.assertTrue(r["ok"])
        payload = self.calls[0][1]
        self.assertEqual(payload["roi2_goal"], 3.2)
        self.assertEqual(payload["budget"], 500.0)

    def test_bid_edit_and_validation(self):
        with self._get(lambda p, q: _list_resp([_task(tid=7001)])):
            with self._post(lambda p, pl: _ok_update()):
                r = ops.ct_update(ADV, LIVE_AD, "7001", bid=18)
        self.assertTrue(r["ok"])
        self.assertEqual(self.calls[0][1]["bid"], 18.0)
        r = ops.ct_update(ADV, LIVE_AD, "7001", bid=0.001)
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], "BAD_PARAM")

    def test_update_failed_infos_reported(self):
        with self._get(lambda p, q: _list_resp([_task(tid=7001)])):
            with self._post(lambda p, pl: {"code": 0, "data": {
                    "failed_infos": [7001]}}):
                r = ops.ct_update(ADV, LIVE_AD, "7001", name="新名字")
        self.assertFalse(r["ok"])
        self.assertEqual(r["failed_infos"], [7001])

    def test_status_action_uses_status_update(self):
        with self._post(lambda p, pl: {"code": 0, "data": {
                "task_ids": [7001], "errors": []}}):
            r = ops.ct_update(ADV, LIVE_AD, "7001", action="暂停")
        self.assertTrue(r["ok"])
        path, payload = self.calls[0]
        self.assertEqual(path, ops.P_CT_STATUS)
        self.assertEqual(payload["task_ids"], [7001])
        self.assertEqual(payload["opt_type"], "PAUSE")

    def test_platform_unsupported_fields(self):
        r = ops.ct_update(ADV, LIVE_AD, "7001", name="x",
                          external_action="AD_CONVERT_TYPE_LIVE_HEAT")
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], "PLATFORM_NOT_SUPPORTED")
        self.assertEqual(self.calls, [])

    def test_empty_update_rejected(self):
        r = ops.ct_update(ADV, LIVE_AD, "7001")
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], "BAD_PARAM")

    def test_duration_validation(self):
        r = ops.ct_update(ADV, LIVE_AD, "7001", duration=0.7, budget=300)
        self.assertFalse(r["ok"])
        r = ops.ct_update(ADV, LIVE_AD, "7001", duration=2.5, budget=300)
        # 2.5 合法（0.5 步进），走 update 接口
        with self._get(lambda p, q: _list_resp([_task(tid=7001)])):
            with self._post(lambda p, pl: _ok_update()):
                r = ops.ct_update(ADV, LIVE_AD, "7001", duration=2.5, budget=300)
        self.assertTrue(r["ok"])
        self.assertEqual(self.calls[0][1]["duration"], 2.5)


# ══════════════════════════════════════════════════════════════════════
# 7. 素材封面（前端缩略图）
# ══════════════════════════════════════════════════════════════════════
class MaterialCoverTest(_Base):
    def test_aweme_videos_have_cover(self):
        resp = {"code": 0, "data": {"video_list": [{
            "aweme_item_id": 222, "title": "视频A",
            "video_cover_url": "https://cdn.example/v.jpg",
            "video_id": "v1", "width": 720, "height": 1280,
            "duration": 15, "material_id": 111,
        }], "page_info": {"has_more": False}}}
        with self._get(lambda p, q: resp):
            r = video.list_videos(ADV, 333, pages=1)
        self.assertTrue(r["ok"])
        v = r["videos"][0]
        self.assertEqual(v["cover"], "https://cdn.example/v.jpg")
        self.assertEqual(v["cover_url"], "https://cdn.example/v.jpg")
        self.assertEqual(v["material_id"], "111")
        self.assertEqual(v["width"], 720)

    def test_lib_videos_have_cover_url(self):
        resp = {"code": 0, "data": {"list": [{
            "id": "v02c8", "material_id": 111, "filename": "a.mp4",
            "poster_url": "https://cdn.example/p.jpg", "duration": 15,
        }], "page_info": {"has_more": False}}}
        with self._get(lambda p, q: resp):
            r = video.lib_videos(ADV)
        self.assertTrue(r["ok"])
        self.assertEqual(r["videos"][0]["cover_url"], "https://cdn.example/p.jpg")


# ══════════════════════════════════════════════════════════════════════
# 8. 路由契约（board.py 接线存在性，纯静态）
# ══════════════════════════════════════════════════════════════════════
class BoardRouteContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import board
        with open(board.__file__, encoding="utf-8") as f:
            cls.src = f.read()

    def test_routes_registered(self):
        for p in ("/api/plan/control", "/api/plan/control/update",
                  "/api/plan/control/detail"):
            self.assertIn(p, self.src, p)

    def test_routes_call_ops_layer(self):
        for fn in ("qc_ops.control(", "qc_ops.ct_update(", "qc_ops.ct_detail("):
            self.assertIn(fn, self.src, fn)

    def test_create_clears_room_cache(self):
        # create 成功后必须清直播/台账缓存（今天新建的任务马上可见）
        idx = self.src.index('/api/plan/control"')
        seg = self.src[idx: idx + 4000]
        self.assertIn("_rooms_clear_tasks()", seg)

    def test_update_accepts_mode_status_and_opt_type(self):
        idx = self.src.index('"/api/plan/control/update"')
        seg = self.src[idx: idx + 5000]
        self.assertIn('mode_s == "status"', seg)
        self.assertIn('body.get("opt_type")', seg)
        self.assertIn("/api/plan/control/detail", self.src)

    def test_confirm_required_for_create(self):
        idx = self.src.index('/api/plan/control"')
        seg = self.src[idx: idx + 2000]
        self.assertIn("CONFIRM_REQUIRED", seg)


if __name__ == "__main__":
    unittest.main()
