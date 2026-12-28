# -*- coding: utf-8 -*-
"""推商品计划抽屉 v3.7.7 修复回归测试。

覆盖两个用户反馈：

A. 「推商品计划的抽屉，默认显示的时间维度应该是今天·分时，而不是近七天」
   → 抽屉趋势默认区间 = 推商品计划 'today'，直播计划保持 '7'（前端纯逻辑，
     这里对 index.html 做静态断言，不引 jsdom/浏览器）。

B. 「素材的展示次数/点击次数/转化率没数据」
   根因：素材接口的展示/点击/转化率三字段（video.MAT_FIELDS_PROD）只有商品
   计划支持，直播计划带上整批 40000；而 video.materials() 原先固定先查「核心组」，
   只有核心组报 40000 时才补试商品组 —— 商品计划用核心组查是成功的（code=0，
   只是 stats 缺那三个键），永远进不了补试分支，前端 st.get(...) 恒 0。
   修复：materials(..., product_plan=True/False/None) 显式选字段组；
   /api/plan/materials 用本地缓存判型（board._plan_product_kind）后传入。

原则（同其他 tests/）：
  * 不联网：qc_api.get 一律 mock；
  * 不读本地素材库：video.lib 一律 mock；
  * 不真睡：time.sleep 一律 mock；
  * 标准库 unittest，无三方依赖。

运行（仓库根目录）：
    python3 -m unittest discover -s qc_board/tests -q
"""
import os
import re
import sys
import unittest
from unittest import mock

_HERE = os.path.dirname(os.path.abspath(__file__))
_BOARD_ROOT = os.path.dirname(_HERE)          # qc_board/
sys.path.insert(0, _BOARD_ROOT)

import board          # noqa: E402
import qc_api         # noqa: E402
import video          # noqa: E402

ADV = 9000000000000001
AD_ID = 9000000000000002
INDEX = os.path.join(_BOARD_ROOT, "web", "index.html")
BOARD_PY = os.path.join(_BOARD_ROOT, "board.py")


def _resp(code=0, materials=None, msg="", has_more=False):
    """素材接口应答（结构对齐 uni_promotion/ad/material/get/）。"""
    if code != 0:
        return {"code": code, "message": msg}
    return {"code": 0, "message": "", "data": {
        "ad_material_infos": materials or [],
        "page_info": {"has_more": has_more, "total_page": 1},
    }}


def _mat_info(show=58156, click=1714, cvr=8.63, cost=3986.24):
    """一条有展示/点击/转化率的商品计划素材（数值取 2026-12-05 线上实测）。"""
    st = {"stat_cost_for_roi2": cost,
          "total_order_settle_amount_for_roi2_1h": 12000.0,
          "total_order_settle_count_for_roi2_1h": 12,
          "product_show_count_for_roi2": show,
          "product_click_count_for_roi2": click,
          "product_convert_rate_for_roi2": cvr}
    return {
        "material_info": {"video_material": {
            "material_id": 900000000000000003,
            "aweme_item_id": 900000000000000004,
            "video_id": "v02c8aaa",
            "title": "测试素材",
            "video_duration": 15,
        }},
        "material_status": "DELIVERY_OK",
        "material_select_type": "PROGRAMMATIC",
        "audit_status": "AUDIT_PASS",
        "stats_info": st,
    }


class _Base(unittest.TestCase):
    def setUp(self):
        self.get = mock.patch.object(qc_api, "get").start()
        self.lib = mock.patch.object(video, "lib", return_value={}).start()
        self.sleep = mock.patch.object(video.time, "sleep").start()
        self.addCleanup(mock.patch.stopall)

    def calls_for(self, path):
        return [c for c in self.get.call_args_list if c.args and c.args[0] == path]

    def mat_params(self, i=0):
        calls = self.calls_for(video.P_MAT_GET)
        self.assertGreater(len(calls), i)
        return calls[i].args[1]


class ProdPlanFieldsTest(_Base):
    """推商品计划：必须带商品组字段，展示/点击/转化率要有值。"""

    def test_product_plan_requests_prod_fields_and_returns_values(self):
        self.get.return_value = _resp(0, [_mat_info()])

        r = video.materials(ADV, AD_ID, start_date="2026-12-05", end_date="2026-12-05",
                            product_plan=True)

        self.assertTrue(r["ok"])
        self.assertFalse(r["from_detail"])
        q = self.mat_params()
        self.assertTrue(set(video.MAT_FIELDS_PROD) <= set(q["fields"]))
        # 原有参数一个都不能少（用户截图里的列就是靠这些字段拿的）
        self.assertEqual(q["material_type"], "ALL")
        self.assertEqual(q["order_field"], "stat_cost_for_roi2")
        self.assertEqual(q["order_type"], "DESC")
        self.assertEqual(q["filtering"]["material_type"], "VIDEO")
        self.assertEqual(q["filtering"]["start_date"], "2026-12-05")
        m = r["materials"][0]
        self.assertEqual(m["stats"]["show"], 58156)
        self.assertEqual(m["stats"]["click"], 1714)
        self.assertEqual(m["stats"]["cvr"], 8.63)
        self.assertEqual(m["stats"]["cost"], 3986.24)
        # 成功路径绝不能多调详情（详情限频 40100）
        self.assertEqual(self.calls_for(video.P_DETAIL), [])

    def test_live_plan_uses_core_fields_only(self):
        """直播计划带商品组会整批 40000 → product_plan=False 只带核心组。"""
        info = _mat_info()
        for k in video.MAT_FIELDS_PROD:
            info["stats_info"].pop(k, None)      # 核心组应答里没有这三个键
        self.get.return_value = _resp(0, [info])

        r = video.materials(ADV, 9000000000000005, start_date="2026-12-05",
                            end_date="2026-12-05", product_plan=False)

        self.assertTrue(r["ok"])
        q = self.mat_params()
        self.assertFalse(set(video.MAT_FIELDS_PROD) & set(q["fields"]))
        self.assertEqual(len(self.calls_for(video.P_MAT_GET)), 1)
        # 没有商品组字段 → stats 这三项就是 0（前端对直播计划本来就不展示）
        self.assertEqual(r["materials"][0]["stats"]["show"], 0)

    def test_default_none_keeps_legacy_behavior(self):
        """老调用方不传 product_plan：先核心组，报 40000 再补试商品组（v3.7.2 行为）。"""
        def fake(path, params=None):
            if path != video.P_MAT_GET:
                return _resp(0, [])
            if set(video.MAT_FIELDS_PROD) <= set(params.get("fields") or []):
                return _resp(0, [_mat_info()])
            return _resp(40000, msg="请求参数设置错误")

        self.get.side_effect = fake

        r = video.materials(ADV, AD_ID, start_date="2026-12-05", end_date="2026-12-05")

        self.assertTrue(r["ok"])
        self.assertEqual(len(self.calls_for(video.P_MAT_GET)), 2)
        self.assertTrue(set(video.MAT_FIELDS_PROD) <= set(self.mat_params(1)["fields"]))
        self.assertEqual(r["materials"][0]["stats"]["show"], 58156)


class PlanKindMismatchFallbackTest(_Base):
    """判型错了也不能把素材弄没：商品组被 40000 拒 → 退回核心组重查。"""

    def test_prod_rejected_falls_back_to_core(self):
        def fake(path, params=None):
            if path != video.P_MAT_GET:
                return _resp(0, [])
            if set(video.MAT_FIELDS_PROD) & set(params.get("fields") or []):
                return _resp(40000, msg="请求参数设置错误，请先参考help_message自查")
            return _resp(0, [_mat_info(show=0, click=0, cvr=0)])

        self.get.side_effect = fake

        r = video.materials(ADV, 9000000000000005, start_date="2026-12-05",
                            end_date="2026-12-05", product_plan=True)

        self.assertTrue(r["ok"])
        self.assertFalse(r["from_detail"])
        self.assertEqual(len(r["materials"]), 1)
        self.assertEqual(len(self.calls_for(video.P_MAT_GET)), 2)
        self.assertFalse(set(video.MAT_FIELDS_PROD) & set(self.mat_params(1)["fields"]))
        # 回退后不会再白试一次商品组
        self.assertEqual(len(self.calls_for(video.P_DETAIL)), 0)


class PlanProductKindTest(unittest.TestCase):
    """/api/plan/materials 判型：True=商品 / False=直播 / None=判断不了。"""

    def test_live_plan(self):
        info = {"adv": str(ADV), "is_live": True, "scene": "uni"}
        with mock.patch.object(board, "_plan_adv_lookup", return_value=info):
            self.assertFalse(board._plan_product_kind(AD_ID, adv_hint=str(ADV)))

    def test_product_plan(self):
        info = {"adv": str(ADV), "is_live": False, "scene": "uni"}
        with mock.patch.object(board, "_plan_adv_lookup", return_value=info):
            self.assertTrue(board._plan_product_kind(AD_ID, adv_hint=str(ADV)))

    def test_unknown_plan(self):
        with mock.patch.object(board, "_plan_adv_lookup", return_value=None):
            self.assertIsNone(board._plan_product_kind(AD_ID, adv_hint=str(ADV)))

    def test_lookup_exception_is_safe(self):
        with mock.patch.object(board, "_plan_adv_lookup", side_effect=RuntimeError("boom")):
            self.assertIsNone(board._plan_product_kind(AD_ID, adv_hint=str(ADV)))

    def test_materials_route_passes_product_plan(self):
        """/api/plan/materials 必须把判型结果传给 video.materials（防止再次恒 0）。"""
        with open(BOARD_PY, encoding="utf-8") as f:
            src = f.read()
        self.assertIn("product_plan=_plan_product_kind(ad_id, adv_hint=str(adv))", src)


class DrawerDefaultRangeTest(unittest.TestCase):
    """抽屉默认区间：v3.7.9 起推商品与直播统一默认「今天（分时）」（用户 m01223 要求），
    近 7 天/30 天保留在下拉里。"""

    @classmethod
    def setUpClass(cls):
        with open(INDEX, encoding="utf-8") as f:
            cls.html = f.read()

    def test_default_range_helper(self):
        self.assertIn("function _trdDef(ad){", self.html)
        # v3.7.9：直播抽屉默认也从「近 7 天」改为「今天（分时）」
        self.assertIn("function _trdDef(ad){", self.html)
        self.assertRegex(self.html, r"function _trdDef\(ad\)\{[\s\S]{0,400}?return 'today';")
        self.assertNotIn("(p && p.is_live) ? '7' : 'today'", self.html)
        self.assertIn("return TRD_RANGE[ad] || _trdDef(ad);", self.html)

    def test_dropdown_button_uses_dynamic_default(self):
        self.assertIn('id="trd-rp-btn">${esc(_trdLab(_trdRange(ad)))}', self.html)
        # 不能再硬编码「近 7 天」（这是用户看到的默认维度）
        self.assertNotRegex(self.html, r'id="trd-rp-btn">近 7 天')

    def test_today_maps_to_hourly(self):
        """「今天」必须走分时（hour=true），否则改了默认也还是按天趋势。"""
        self.assertIn(
            "if(r === 'today')     return { from: t, to: t, days: 1, hour: true };",
            self.html)

    def test_seven_day_option_kept(self):
        for d in ("today", "yesterday", "before", "7", "30", "month"):
            self.assertIn('<button type="button" data-d="%s">' % d, self.html)


if __name__ == "__main__":
    unittest.main()
