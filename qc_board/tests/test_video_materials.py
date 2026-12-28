#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""计划素材（qc_board/video.py::materials）回归测试。

覆盖两个真实线上问题：
  1. 乘方（cf）计划调全域素材接口会报 400153（间歇性）→ 先同参数重试一次，
     仍失败走计划详情兜底；详情也取不到时返回结构化错误，不能静默空数组；
  2. 全域（uni）计划行为不变：素材接口正常时**不**额外调详情，报错时保留原兜底。

原则（同其他 tests/）：
  * 不联网：qc_api.get 一律 mock；
  * 不读本地素材库：video.lib 一律 mock；
  * 不真睡：time.sleep 一律 mock；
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
import video           # noqa: E402

ADV = 9000000000000001
AD_ID = 9000000000000002


def _mat_get_resp(code=0, materials=None, msg="", has_more=False):
    """构造素材接口应答（结构对齐 uni_promotion/ad/material/get/）。"""
    if code != 0:
        return {"code": code, "message": msg}
    return {"code": 0, "message": "", "data": {
        "ad_material_infos": materials or [],
        "page_info": {"has_more": has_more, "total_page": 1},
    }}


def _mat_info(material_id=900000000000000003, iid=900000000000000004,
              video_id="v02c8aaa", title="测试素材", cost=12.5):
    return {
        "material_info": {"video_material": {
            "material_id": material_id,
            "aweme_item_id": iid,
            "video_id": video_id,
            "title": title,
            "video_duration": 15,
            "cover_image": {"image_url": "https://example.com/c.jpg"},
        }},
        "material_status": "DELIVERY_OK",
        "material_select_type": "PROGRAMMATIC",
        "audit_status": "AUDIT_PASS",
        "stats_info": {"stat_cost_for_roi2": cost},
    }


def _detail_resp(data):
    return {"code": 0, "message": "", "data": data}


def _cf_detail(materials, nested=False, scene=1):
    """乘方计划详情应答。

    官方字段（doc_id=9000000000000005）是 data.programmatic_creative_media_list；
    nested=True 模拟「按建计划口径放在 creative_setting 下」的返回。
    """
    pg = {"video_material": materials, "title_material": [], "block_video_material": []}
    d = {"ad_id": AD_ID, "adlab_scene": scene, "name": "测试乘方计划",
         "marketing_goal": "LIVE_PROM_GOODS"}
    if nested:
        d["creative_setting"] = {"programmatic_creative_media_list": pg}
    else:
        d["programmatic_creative_media_list"] = pg
    return d


class _Base(unittest.TestCase):
    """公共替身：mock qc_api.get / video.lib / time.sleep。"""

    def setUp(self):
        self.get = mock.patch.object(qc_api, "get").start()
        self.lib = mock.patch.object(video, "lib", return_value={}).start()
        self.sleep = mock.patch.object(video.time, "sleep").start()
        self.addCleanup(mock.patch.stopall)

    def calls_for(self, path):
        return [c for c in self.get.call_args_list if c.args and c.args[0] == path]


class CfFallbackTest(_Base):
    """乘方计划 400153 → 计划详情兜底。"""

    def test_400153_falls_back_to_detail_top_level(self):
        vm = [
            {"aweme_item_id": 9000000000000000006, "video_id": "v02c8aaa",
             "image_mode": "VIDEO_VERTICAL"},
            # 素材库视频：aweme_item_id 恒 0，只有 video_id（旧兜底只认 aweme 会漏掉）
            {"aweme_item_id": 0, "video_id": "v0300bbb", "image_mode": "VIDEO_VERTICAL"},
        ]
        self.get.side_effect = lambda path, params=None: (
            _mat_get_resp(400153, msg="请求参数设置错误，请先参考help_message自查")
            if path == video.P_MAT_GET else _detail_resp(_cf_detail(vm)))

        r = video.materials(ADV, AD_ID)

        self.assertTrue(r["ok"])
        self.assertEqual(r["msg"], "")
        self.assertTrue(r["from_detail"])
        self.assertEqual(len(r["materials"]), 2)
        # 19 位 id 必须转字符串，否则前端 JS 精度丢失
        self.assertEqual(r["materials"][0]["item_id"], "9000000000000000006")
        self.assertEqual(r["materials"][1]["item_id"], None)
        self.assertEqual(r["materials"][1]["video_id"], "v0300bbb")
        for m in r["materials"]:
            self.assertEqual(m["status"], "DELIVERY_OK")
            self.assertTrue(m["from_detail"])
            self.assertEqual(m["stats"]["cost"], 0)
        self.assertEqual(len(self.calls_for(video.P_DETAIL)), 1)
        # 400153 先原样重试一次，仍失败才走详情兜底 → 素材接口共 2 次调用
        self.assertEqual(len(self.calls_for(video.P_MAT_GET)), 2)

    def test_400153_retry_succeeds_without_detail(self):
        """400153 是间歇性的：同参数重试一次成功后，不能再白调详情。"""
        seq = {"n": 0}

        def fake(path, params=None):
            if path == video.P_MAT_GET:
                seq["n"] += 1
                if seq["n"] == 1:
                    return _mat_get_resp(400153, msg="请求参数设置错误，请先参考help_message自查")
                return _mat_get_resp(0, [_mat_info()])
            return _detail_resp(_cf_detail([]))

        self.get.side_effect = fake

        r = video.materials(ADV, AD_ID)

        self.assertTrue(r["ok"])
        self.assertFalse(r["from_detail"])
        self.assertEqual(len(r["materials"]), 1)
        self.assertEqual(self.calls_for(video.P_DETAIL), [])
        self.assertEqual(len(self.calls_for(video.P_MAT_GET)), 2)

    def test_400153_fallback_reads_nested_creative_setting(self):
        vm = [{"aweme_item_id": 9000000000000000007, "video_id": "v02c8ccc"}]
        self.get.side_effect = lambda path, params=None: (
            _mat_get_resp(400153, msg="请求参数设置错误，请先参考help_message自查")
            if path == video.P_MAT_GET else _detail_resp(_cf_detail(vm, nested=True)))

        r = video.materials(ADV, AD_ID)

        self.assertTrue(r["ok"])
        self.assertTrue(r["from_detail"])
        self.assertEqual([m["item_id"] for m in r["materials"]],
                         ["9000000000000000007"])

    def test_cf_detail_empty_returns_structured_error(self):
        self.get.side_effect = lambda path, params=None: (
            _mat_get_resp(400153, msg="请求参数设置错误，请先参考help_message自查")
            if path == video.P_MAT_GET else _detail_resp(_cf_detail([])))

        r = video.materials(ADV, AD_ID)

        self.assertFalse(r["ok"])
        self.assertEqual(r["materials"], [])
        self.assertIn("乘方计划不支持素材列表", r["msg"])
        self.assertIn("400153", r["msg"])

    def test_cf_video_plan_reads_multi_product_creative_list(self):
        data = {
            "ad_id": AD_ID, "adlab_scene": 1, "name": "乘方商品计划",
            "marketing_goal": "VIDEO_PROM_GOODS",
            "multi_product_creative_list": [
                {"product_id": 123, "video_material": [
                    {"aweme_item_id": 9000000000000000008, "video_id": "v02c8ddd"}]},
            ],
        }
        self.get.side_effect = lambda path, params=None: (
            _mat_get_resp(400153, msg="请求参数设置错误，请先参考help_message自查")
            if path == video.P_MAT_GET else _detail_resp(data))

        r = video.materials(ADV, AD_ID)

        self.assertTrue(r["ok"])
        self.assertEqual(r["materials"][0]["item_id"], "9000000000000000008")


class UnchangedBehaviorTest(_Base):
    """全域计划现有行为不许变。"""

    def test_uni_normal_path_does_not_call_detail(self):
        self.get.return_value = _mat_get_resp(0, [_mat_info()])

        r = video.materials(ADV, AD_ID, start_date="2026-12-06", end_date="2026-12-06")

        self.assertTrue(r["ok"])
        self.assertFalse(r["from_detail"])
        self.assertEqual(len(r["materials"]), 1)
        m = r["materials"][0]
        self.assertEqual(m["item_id"], "900000000000000004")
        self.assertEqual(m["material_id"], "900000000000000003")
        self.assertEqual(m["title"], "测试素材")
        self.assertEqual(m["stats"]["cost"], 12.5)
        # 素材接口成功时绝不能多调详情（detail 限频 40100）
        self.assertEqual(self.calls_for(video.P_DETAIL), [])

    def test_uni_error_with_empty_detail_returns_structured_error(self):
        """素材接口报错且详情也没素材：明确报错，不能静默空数组（全域同样适用）。"""
        self.get.side_effect = lambda path, params=None: (
            _mat_get_resp(400153, msg="请求参数设置错误，请先参考help_message自查")
            if path == video.P_MAT_GET else _detail_resp(_cf_detail([], scene=0)))

        r = video.materials(ADV, AD_ID)

        self.assertFalse(r["ok"])
        self.assertEqual(r["materials"], [])
        self.assertIn("400153", r["msg"])
        self.assertIn("计划详情也未返回素材", r["msg"])

    def test_genuinely_empty_plan_stays_ok(self):
        """素材接口成功但计划真没素材：保持 ok=True + 空列表（正常态，不是报错）。"""
        self.get.side_effect = lambda path, params=None: (
            _mat_get_resp(0, []) if path == video.P_MAT_GET
            else _detail_resp(_cf_detail([], scene=0)))

        r = video.materials(ADV, AD_ID)

        self.assertTrue(r["ok"])
        self.assertEqual(r["materials"], [])
        self.assertEqual(r["msg"], "")

    def test_uni_error_still_uses_detail_aweme_ids(self):
        """非乘方计划失败时的原兜底保留：用详情补 aweme_item_id。"""
        data = _cf_detail([{"aweme_item_id": 9000000000000000009,
                            "video_id": "v02c8eee"}], scene=0)
        self.get.side_effect = lambda path, params=None: (
            _mat_get_resp(400153, msg="请求参数设置错误，请先参考help_message自查")
            if path == video.P_MAT_GET else _detail_resp(data))

        r = video.materials(ADV, AD_ID)

        self.assertTrue(r["ok"])
        self.assertTrue(r["from_detail"])
        self.assertEqual([m["item_id"] for m in r["materials"]],
                         ["9000000000000000009"])


if __name__ == "__main__":
    unittest.main()
