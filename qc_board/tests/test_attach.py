#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v3.7.7「挂素材」搬进计划抽屉 · 免 uid 自动解析达人。

用户反馈：
  1. 挂素材入口不该在 /ops 批量操作，应该在推商品/直播板块的计划抽屉里；
  2. 既然已经在计划抽屉里，计划本身就对应着达人，不该再要用户填达人 uid。

覆盖（全部 mock，零网络、零真实挂载、不启动 board.py）：
  · 商品计划 / 直播计划 → 由 adv+ad_id 自动解析 aweme_id（detail 的 aweme_infos）
  · 直播计划 aweme_uid 缺失 → show_id(unique_id) 走 ops.aweme_id_of 反查兜底
  · 解析不到达人 / 读计划失败的明确错误
  · 抖音链接 / 分享文案 / 裸视频 ID 解析
  · 挂载请求体：商品计划 multi_product_creative_list + product_id；
                直播计划 programmatic_creative_media_list（顶层）；
                本地视频 video_id + video_cover_id 按位对应
  · 幂等去重、缺 product_id、平台返回失败时的提示文案
  · /api/plan/material/aweme 的底层 aweme_videos() 组装（达人 + 视频列表）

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
AID = 9000000000000003            # 抖音号数字 uid（直播计划实测值）
SHOW_ID = "1000000000000020"
ITEM = 9000000000000000004        # 19 位抖音视频 id
VID = "VIDEO_ID"
COVER = "img0300cover"

PRODUCT_ID = 9000000000000000005


def _detail(goal="VIDEO_PROM_GOODS", aweme_infos=None, product_id=PRODUCT_ID,
            items=None, video_ids=None, name="测试计划"):
    """构造 ad/detail 的 data（结构对齐 uni_promotion/ad/detail/）。

    商品计划：multi_product_creative_list[0].video_material
    直播计划：programmatic_creative_media_list.video_material
    """
    mats = [{"image_mode": "VIDEO_VERTICAL", "aweme_item_id": int(x)} for x in (items or [])]
    vids = [{"image_mode": "VIDEO_VERTICAL", "video_id": v} for v in (video_ids or [])]
    d = {"ad_id": AD_ID, "name": name, "opt_status": "ENABLE",
         "marketing_goal": goal,
         "aweme_infos": aweme_infos if aweme_infos is not None else [
             {"aweme_name": "示例达人A", "aweme_uid": AID, "unique_id": SHOW_ID}]}
    if goal == "LIVE_PROM_GOODS":
        d["programmatic_creative_media_list"] = {
            "video_material": mats + vids, "block_video_material": [],
            "title_material": []}
        d["multi_product_creative_list"] = []
    else:
        d["multi_product_creative_list"] = [
            {"product_id": product_id, "video_material": mats + vids,
             "block_material": []}]
        d["programmatic_creative_media_list"] = {
            "video_material": [], "block_video_material": [], "title_material": []}
    return d


def _resp(data=None, code=0, message=""):
    return {"code": code, "message": message, "data": data or {}}


def _video_resp(videos=None, code=0, message=""):
    if code != 0:
        return {"code": code, "message": message}
    return {"code": 0, "message": "", "data": {
        "video_list": videos or [
            {"aweme_item_id": ITEM, "video_id": VID, "title": "示例账户E视频",
             "url": "https://www.douyin.com/video/%d" % ITEM,
             "like_cnt": 12, "view_cnt": 345, "image_mode": "VIDEO_VERTICAL"}],
        "page_info": {"has_more": False, "total_page": 1},
    }}


class _Base(unittest.TestCase):
    def setUp(self):
        self.get = mock.patch.object(qc_api, "get").start()
        self.post = mock.patch.object(qc_api, "post").start()
        self.sleep = mock.patch.object(video.time, "sleep").start()
        self.addCleanup(mock.patch.stopall)

    def detail_by_path(self, detail, videos=None, video_code=0):
        """qc_api.get 按路径分派：ad/detail 返回 detail，列视频返回 videos。"""
        def fake(path, params=None, host=None):
            if path == video.P_DETAIL:
                return _resp(detail)
            if path == video.P_VIDEOS:
                return _video_resp(videos, code=video_code)
            return _resp({}, 0, "")
        self.get.side_effect = fake


# ── 自动解析计划达人 ────────────────────────────────────────────────
class ResolveAwemeTest(_Base):
    def test_product_plan_resolves_aweme_uid(self):
        self.detail_by_path(_detail())

        r = video.resolve_aweme(ADV, AD_ID)

        self.assertTrue(r["ok"])
        self.assertEqual(r["aweme_id"], AID)
        self.assertEqual(r["show_id"], SHOW_ID)
        self.assertEqual(r["name"], "示例达人A")
        self.assertFalse(r["is_live"])
        self.assertEqual(r["from"], "detail")
        self.assertEqual(r["msg"], "")

    def test_live_plan_resolves_aweme_uid(self):
        self.detail_by_path(_detail(goal="LIVE_PROM_GOODS"))

        r = video.resolve_aweme(ADV, AD_ID)

        self.assertTrue(r["ok"])
        self.assertEqual(r["aweme_id"], AID)
        self.assertTrue(r["is_live"])
        self.assertEqual(r["marketing_goal"], "LIVE_PROM_GOODS")

    def test_live_plan_show_id_fallback_to_ops(self):
        # 极少数直播计划只回 unique_id（show_id），没有 aweme_uid
        self.detail_by_path(_detail(goal="LIVE_PROM_GOODS",
                                    aweme_infos=[{"aweme_name": "示例达人A",
                                                  "unique_id": SHOW_ID}]))
        with mock.patch("ops.aweme_id_of", return_value=(AID, "OK", None, "示例达人A")):
            r = video.resolve_aweme(ADV, AD_ID)

        self.assertTrue(r["ok"])
        self.assertEqual(r["aweme_id"], AID)
        self.assertEqual(r["from"], "show_id")
        self.assertEqual(r["show_id"], SHOW_ID)

    def test_no_aweme_gives_clear_error(self):
        self.detail_by_path(_detail(aweme_infos=[]))

        r = video.resolve_aweme(ADV, AD_ID)

        self.assertFalse(r["ok"])
        self.assertIsNone(r["aweme_id"])
        self.assertIn("没有绑定抖音号", r["msg"])

    def test_detail_failure_gives_readable_error(self):
        self.get.return_value = _resp(code=40100, message="请求过于频繁")

        r = video.resolve_aweme(ADV, AD_ID)

        self.assertFalse(r["ok"])
        self.assertIn("读计划失败", r["msg"])
        self.assertIn("40100", r["msg"])

    def test_aweme_videos_returns_talent_and_videos(self):
        self.detail_by_path(_detail())

        r = video.aweme_videos(ADV, AD_ID)

        self.assertTrue(r["ok"])
        self.assertEqual(r["aweme"]["aweme_id"], AID)
        self.assertEqual(r["aweme"]["name"], "示例达人A")
        self.assertEqual(r["aweme"]["show_id"], SHOW_ID)
        self.assertEqual(len(r["videos"]), 1)
        self.assertEqual(r["videos"][0]["item_id"], ITEM)

    def test_aweme_videos_keeps_talent_when_video_list_fails(self):
        self.detail_by_path(_detail(), video_code=40136)

        r = video.aweme_videos(ADV, AD_ID)

        self.assertFalse(r["ok"])
        self.assertEqual(r["videos"], [])
        self.assertIsNotNone(r["aweme"])
        self.assertIn("示例达人A", r["msg"])
        self.assertIn("40136", r["msg"])


# ── 链接 / 视频 ID 解析 ─────────────────────────────────────────────
class ParseTest(_Base):
    def test_parse_douyin_video_url(self):
        ids = video.parse_items("7.92 复制打开抖音 https://www.douyin.com/video/%d 看看" % ITEM)
        self.assertEqual(ids, [ITEM])

    def test_parse_modal_id_and_bare_19(self):
        self.assertEqual(video.parse_items("https://www.douyin.com/?modal_id=%d" % ITEM),
                         [ITEM])
        self.assertEqual(video.parse_items(str(ITEM)), [ITEM])

    def test_parse_multiple_ids(self):
        second = ITEM + 1
        ids = video.parse_items("%d %d" % (ITEM, second))
        self.assertEqual(ids, [ITEM, second])


# ── 挂载请求体构造 / 失败提示 ──────────────────────────────────────
class AddBodyTest(_Base):
    def _snap_then_post(self, detail, after=None, post_resp=None, **kw):
        """add()：GET detail 回读 → POST → verify=True 再回读一次确认。"""
        self.get.side_effect = [_resp(detail)] + ([_resp(after)] if after else [])
        self.post.return_value = post_resp or _resp()
        return video.add(ADV, AD_ID, verify=True, **kw)

    def test_product_plan_body_has_product_id_and_aweme_item(self):
        r = self._snap_then_post(_detail(), after=_detail(items=[ITEM]),
                                 aweme_ids=[ITEM])

        self.assertTrue(r["ok"])
        path, body = self.post.call_args.args[0], self.post.call_args.args[1]
        self.assertEqual(path, video.P_ADD)
        self.assertEqual(body["advertiser_id"], ADV)
        self.assertEqual(body["ad_id"], AD_ID)
        mp = body["multi_product_creative_list"]
        self.assertEqual(mp[0]["product_id"], PRODUCT_ID)
        self.assertEqual(mp[0]["video_material"],
                         [{"image_mode": "VIDEO_VERTICAL", "aweme_item_id": ITEM}])
        self.assertNotIn("programmatic_creative_media_list", body)

    def test_live_plan_body_uses_programmatic_media(self):
        live = _detail(goal="LIVE_PROM_GOODS")
        r = self._snap_then_post(live, after=_detail(goal="LIVE_PROM_GOODS", items=[ITEM]),
                                 aweme_ids=[ITEM])

        self.assertTrue(r["ok"])
        body = self.post.call_args.args[1]
        self.assertEqual(body["programmatic_creative_media_list"]["video_material"],
                         [{"image_mode": "VIDEO_VERTICAL", "aweme_item_id": ITEM}])
        self.assertNotIn("multi_product_creative_list", body)

    def test_local_video_body_keeps_video_id_and_cover(self):
        self._snap_then_post(_detail(), after=_detail(video_ids=[VID]),
                             video_ids=[VID], video_cover_ids=[COVER])

        mats = self.post.call_args.args[1]["multi_product_creative_list"][0]["video_material"]
        self.assertEqual(mats, [{"image_mode": "VIDEO_VERTICAL", "video_id": VID,
                                 "video_cover_id": COVER}])

    def test_idempotent_skips_post(self):
        self.detail_by_path(_detail(items=[ITEM]))

        r = video.add(ADV, AD_ID, aweme_ids=[ITEM], verify=True)

        self.assertTrue(r["ok"])
        self.assertEqual(r["added"], [])
        self.assertIn("已经在计划里", r["msg"])
        self.post.assert_not_called()

    def test_missing_product_id_is_clear(self):
        self.detail_by_path(_detail(product_id=None))

        r = video.add(ADV, AD_ID, aweme_ids=[ITEM], verify=True)

        self.assertFalse(r["ok"])
        self.assertIn("product_id", r["msg"])
        self.post.assert_not_called()

    def test_platform_failure_message_surfaces(self):
        r = self._snap_then_post(_detail(), aweme_ids=[ITEM],
                                 post_resp=_resp(code=40000, message="系统开小差啦，请刷新页面重试"))

        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], 40000)
        self.assertIn("系统开小差", r["msg"])

    def test_verify_reads_back_and_marks_added(self):
        before = _detail(items=[])
        after = _detail(items=[ITEM])
        self.get.side_effect = [_resp(before), _resp(after)]
        self.post.return_value = _resp()

        r = video.add(ADV, AD_ID, aweme_ids=[ITEM], verify=True)

        self.assertTrue(r["ok"])
        self.assertEqual(r["added"], [ITEM])
        self.assertEqual(r["before"], [])
        self.assertEqual(r["after"], [ITEM])


if __name__ == "__main__":
    unittest.main()


# ── v3.7.12：推商品计划只列「本计划商品」的挂车视频 ──────────────────
class AwemeProductFilterTest(_Base):
    """用户反馈：达人主页视频不能全列——只能挂本计划绑定商品的挂车视频。"""

    P1 = 9000000000000000006
    P2 = 9000000000000000007
    ITEM1 = 9000000000000000008
    ITEM2 = 9000000000000000009

    def _detail_2prod(self):
        d = _detail()
        d["product_infos"] = [{"product_id": self.P1}, {"product_id": self.P2}]
        d["multi_product_creative_list"] = [
            {"product_id": self.P1, "video_material": [], "block_material": []},
            {"product_id": self.P2, "video_material": [], "block_material": []},
        ]
        return d

    def _get_side(self, detail):
        def fake(path, params=None, host=None):
            if path == video.P_DETAIL:
                return _resp(detail)
            if path == video.P_VIDEOS:
                pid = int(((params or {}).get("filtering") or {}).get("product_id") or 0)
                iid = self.ITEM1 if pid == self.P1 else self.ITEM2
                return _video_resp([{
                    "aweme_item_id": iid, "video_id": "v%s" % pid,
                    "title": "商品%d视频" % pid, "image_mode": "VIDEO_VERTICAL"}])
            return _resp({})
        return fake

    def test_only_plan_product_videos_are_listed(self):
        self.get.side_effect = self._get_side(self._detail_2prod())

        r = video.aweme_videos(ADV, AD_ID)

        self.assertTrue(r["ok"])
        self.assertTrue(r["filtered"])
        self.assertEqual(r["product_ids"], [self.P1, self.P2])
        self.assertEqual(len(r["videos"]), 2)
        by_item = {v["item_id"]: v for v in r["videos"]}
        self.assertEqual(by_item[self.ITEM1]["product_id"], self.P1)
        self.assertEqual(by_item[self.ITEM2]["product_id"], self.P2)
        self.assertIn("本计划绑定商品", r["note"])

    def test_live_plan_keeps_all_videos(self):
        live = _detail(goal="LIVE_PROM_GOODS")
        self.get.side_effect = self._get_side(live)

        r = video.aweme_videos(ADV, AD_ID)

        self.assertTrue(r["ok"])
        self.assertFalse(r["filtered"])
        self.assertEqual(len(r["videos"]), 1)

    def test_add_groups_items_by_product(self):
        detail = self._detail_2prod()
        after = self._detail_2prod()
        after["multi_product_creative_list"] = [
            {"product_id": self.P1, "video_material": [
                {"image_mode": "VIDEO_VERTICAL", "aweme_item_id": self.ITEM1}],
             "block_material": []},
            {"product_id": self.P2, "video_material": [
                {"image_mode": "VIDEO_VERTICAL", "aweme_item_id": self.ITEM2}],
             "block_material": []},
        ]
        self.get.side_effect = [_resp(detail), _resp(after)]
        self.post.return_value = _resp()

        r = video.add(ADV, AD_ID, item_pairs=[
            {"item_id": self.ITEM1, "product_id": self.P1},
            {"item_id": self.ITEM2, "product_id": self.P2}], verify=True)

        self.assertTrue(r["ok"])
        body = self.post.call_args.args[1]
        groups = {g["product_id"]: g["video_material"]
                  for g in body["multi_product_creative_list"]}
        self.assertEqual(groups[self.P1],
                         [{"image_mode": "VIDEO_VERTICAL", "aweme_item_id": self.ITEM1}])
        self.assertEqual(groups[self.P2],
                         [{"image_mode": "VIDEO_VERTICAL", "aweme_item_id": self.ITEM2}])

    def test_add_rejects_product_not_in_plan(self):
        self.get.side_effect = [_resp(self._detail_2prod())]

        r = video.add(ADV, AD_ID, item_pairs=[
            {"item_id": self.ITEM1, "product_id": 123456789}], verify=True)

        self.assertFalse(r["ok"])
        self.assertIn("不属于本计划", r["msg"])
        self.post.assert_not_called()
