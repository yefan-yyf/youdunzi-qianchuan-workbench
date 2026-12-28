#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v3.7.12 推商品抽屉「挂选中的视频」后端契约回归测试。

真实缺陷：index.html 的 addAwemeMat 向 POST /api/plan/material/add 发
    {adv, ad_id, items: [{item_id, product_id}, ...]}
每个勾选视频带自己的挂车商品 ID；旧 handler 只读 text/item_ids/video_ids，
完全不读 body.items → 线上必 400「缺少参数」。

覆盖：
  · 真实前端 items payload：逐条 (item_id, product_id) 透传给 video.add；
  · product_id=0 / 缺省：原样交给 video.add 回落到计划默认商品；
  · 旧 text / item_ids / video_ids 调用仍然工作，且不带 items 时 kwargs 形状不变；
  · 非 JSON 对象、坏 items 类型/元素/字段/取值、坏 adv/ad_id、坏旧字段 → 400 不 500；
  · 登录 → 参数 → scope → adjust 权限顺序不变；
  · 真实 video.add（mock snap / qc_api.post，零网络）：按商品分组、
    非本计划商品在 POST 前被拒。

原则：假 Handler 不监听端口；mock video.add / video.snap / qc_api.post，
不读真实配置、token 或账户。运行（仓库根目录）：
    python3 qc_board/tests/test_material_add_contract.py -v
"""
import io
import json
import os
import sys
import unittest
from email.message import Message
from unittest import mock

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(_HERE))   # qc_board/

import board      # noqa: E402
import qc_api     # noqa: E402
import video      # noqa: E402

# 全部为虚构的合成 ID，不涉及任何真实账户/计划/商品/视频。
ADV = 9000000000000001
AD_ID = 9000000000000002
OTHER_ADV = 9000000000000003
ITEM1 = 9000000000000000004
ITEM2 = 9000000000000000005
ITEM3 = 9000000000000000006
P1 = 9000000000000000007
P2 = 9000000000000000008
FOREIGN_P = 9000000000000000009
VID = "VIDEO_ID"

PRIMARY = {"name": "测试主账号", "primary": True}
SCOPED_NO_ADJUST = {"name": "测试子账号", "primary": False,
                    "scope": [ADV], "ops": {}}
SCOPED_OUT = {"name": "越权子账号", "primary": False,
              "scope": [OTHER_ADV], "ops": {"adjust": True}}

ADD_RESULT = {"ok": True, "msg": "挂载完成", "added": [ITEM1]}


def _plan_snap(items=None, product_id=P1, product_ids=None):
    """构造 video.snap() 的返回结构（只含 video.add 会用到的字段）。"""
    return {
        "is_live": False,
        "product_id": product_id,
        "product_ids": list(product_ids) if product_ids is not None else [P1, P2],
        "items": list(items or []),
        "video_ids": [],
    }


class _FakeHandler(board.Handler):
    """不调用 BaseHTTPRequestHandler.__init__：不建 socket、不读真实配置。"""

    def __init__(self, path="/api/plan/material/add", body=b"", user=PRIMARY):
        self.path = path
        self.client_address = ("127.0.0.1", 55555)
        self.rfile = io.BytesIO(body)
        self.wfile = io.BytesIO()
        self.close_connection = False
        self.headers = Message()
        self.headers["Host"] = "board.test"
        self.headers["Content-Type"] = "application/json"
        self.headers["Content-Length"] = str(len(body))
        self.status = None
        self.headers_out = []
        self._headers_sent = False
        self._user_obj = user

    def send_response(self, code, message=None):
        self.status = code

    def send_header(self, key, value):
        self.headers_out.append((key, value))

    def end_headers(self):
        self._headers_sent = True

    def _user(self):
        return self._user_obj

    def payload(self):
        return json.loads(self.wfile.getvalue().decode("utf-8"))


class _HandlerBase(unittest.TestCase):
    """假 Handler 的公共环境：合成账号、开启写开关、无演示/HTTPS。"""

    def setUp(self):
        env = mock.patch.dict(os.environ, {
            "QC_ALLOW_WRITE": "1",
            "QC_DEMO_ENABLE": "",
            "QC_DEMO_KEY": "",
            "QC_BOARD_HTTPS": "",
        })
        env.start()
        self.addCleanup(mock.patch.stopall)

    def _post(self, payload=None, user=PRIMARY, raw=None):
        if raw is None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        h = _FakeHandler(body=raw, user=user)
        h.do_POST()
        return h


class HandlerItemsPassThroughTest(_HandlerBase):
    """items 契约：校验后逐条透传，旧入口完全兼容。"""

    def setUp(self):
        super().setUp()
        self.add = mock.patch.object(
            video, "add", return_value=dict(ADD_RESULT)).start()

    def test_frontend_items_payload_passes_each_item_with_its_product(self):
        h = self._post({"adv": ADV, "ad_id": AD_ID, "items": [
            {"item_id": ITEM1, "product_id": P1},
            {"item_id": ITEM2, "product_id": P2},
        ]})

        self.assertEqual(h.status, 200)
        j = h.payload()
        self.assertTrue(j["ok"])
        self.assertEqual(j["result"], ADD_RESULT)
        args, kwargs = self.add.call_args
        self.assertEqual(args, (ADV, AD_ID))
        self.assertEqual(kwargs, {
            "aweme_ids": [],
            "video_ids": [],
            "item_pairs": [
                {"item_id": ITEM1, "product_id": P1},
                {"item_id": ITEM2, "product_id": P2},
            ],
        })

    def test_zero_or_omitted_product_id_is_kept_for_plan_default(self):
        h = self._post({"adv": ADV, "ad_id": AD_ID, "items": [
            {"item_id": ITEM1, "product_id": 0},
            {"item_id": ITEM2},
            {"item_id": ITEM3, "product_id": None},
        ]})

        self.assertEqual(h.status, 200)
        self.assertEqual(self.add.call_args[1]["item_pairs"], [
            {"item_id": ITEM1, "product_id": 0},
            {"item_id": ITEM2, "product_id": 0},
            {"item_id": ITEM3, "product_id": 0},
        ])

    def test_legacy_item_ids_still_passes_aweme_ids(self):
        h = self._post({"adv": ADV, "ad_id": AD_ID,
                        "item_ids": [ITEM1, str(ITEM2)]})

        self.assertEqual(h.status, 200)
        self.assertEqual(self.add.call_args[1],
                         {"aweme_ids": [ITEM1, ITEM2], "video_ids": []})

    def test_legacy_video_ids_still_passes_local_video_ids(self):
        h = self._post({"adv": ADV, "ad_id": AD_ID, "video_ids": [VID]})

        self.assertEqual(h.status, 200)
        self.assertEqual(self.add.call_args[1],
                         {"aweme_ids": [], "video_ids": [VID]})

    def test_legacy_text_still_parses_video_url(self):
        url = "https://www.douyin.com/video/%d" % ITEM1
        h = self._post({"adv": ADV, "ad_id": AD_ID,
                        "text": "复制打开抖音 " + url})

        self.assertEqual(h.status, 200)
        self.assertEqual(self.add.call_args[1],
                         {"aweme_ids": [ITEM1], "video_ids": []})

    def test_items_can_be_combined_with_legacy_video_ids(self):
        h = self._post({"adv": ADV, "ad_id": AD_ID,
                        "items": [{"item_id": ITEM1, "product_id": P1}],
                        "video_ids": [VID]})

        self.assertEqual(h.status, 200)
        self.assertEqual(self.add.call_args[1], {
            "aweme_ids": [],
            "video_ids": [VID],
            "item_pairs": [{"item_id": ITEM1, "product_id": P1}],
        })


class BadPayloadTest(_HandlerBase):
    """坏 payload 一律 400 JSON，不抛异常成 500，不调用 video.add。"""

    def setUp(self):
        super().setUp()
        self.add = mock.patch.object(
            video, "add", return_value=dict(ADD_RESULT)).start()

    def _assert_400(self, h, contains=None):
        self.assertEqual(h.status, 400)
        j = h.payload()
        self.assertFalse(j["ok"])
        self.assertTrue(isinstance(j.get("error"), str) and j["error"])
        if contains is not None:
            self.assertIn(contains, j["error"])

    def test_non_object_json_body_is_400_not_500(self):
        for raw in (b"[]", b"null", b'"text"', b"123", b"true"):
            with self.subTest(raw=raw):
                self._assert_400(self._post(raw=raw), "格式错误")
        self.add.assert_not_called()

    def test_malformed_json_is_400(self):
        self._assert_400(self._post(raw=b"{not-json"), "格式错误")
        self.add.assert_not_called()

    def test_bad_adv_or_ad_id_is_400_not_500(self):
        item = [{"item_id": ITEM1, "product_id": P1}]
        cases = [
            {"adv": "abc", "ad_id": AD_ID, "items": item},
            {"adv": ADV, "ad_id": {"x": 1}, "items": item},
            {"adv": [ADV], "ad_id": AD_ID, "text": "x"},
            {"adv": ADV, "ad_id": None, "items": item},
        ]
        for payload in cases:
            with self.subTest(payload=payload):
                self._assert_400(self._post(payload))
        self.add.assert_not_called()

    def test_items_must_be_a_list(self):
        for bad in ("x", {"item_id": ITEM1, "product_id": P1}, 123, True):
            with self.subTest(bad=bad):
                self._assert_400(self._post(
                    {"adv": ADV, "ad_id": AD_ID, "items": bad}), "items")
        self.add.assert_not_called()

    def test_items_elements_must_be_plain_dicts(self):
        for bad in ([ITEM1], ["x"], [None], [1], [[ITEM1]]):
            with self.subTest(bad=bad):
                self._assert_400(self._post(
                    {"adv": ADV, "ad_id": AD_ID, "items": bad}), "items")
        self.add.assert_not_called()

    def test_items_reject_missing_or_bad_item_id(self):
        cases = [
            {"product_id": P1},
            {"item_id": None, "product_id": P1},
            {"item_id": 0, "product_id": P1},
            {"item_id": -1, "product_id": P1},
            {"item_id": True, "product_id": P1},
            {"item_id": False, "product_id": P1},
            {"item_id": str(ITEM1), "product_id": P1},
            {"item_id": 1.5, "product_id": P1},
            {"item_id": [ITEM1], "product_id": P1},
            {"item_id": {"v": ITEM1}, "product_id": P1},
        ]
        for x in cases:
            with self.subTest(item=x):
                self._assert_400(self._post(
                    {"adv": ADV, "ad_id": AD_ID, "items": [x]}), "items")
        self.add.assert_not_called()

    def test_items_reject_bad_product_id(self):
        for pid in (str(P1), -1, True, False, 1.5, [P1], {"v": P1}):
            with self.subTest(product_id=pid):
                self._assert_400(self._post({
                    "adv": ADV, "ad_id": AD_ID,
                    "items": [{"item_id": ITEM1, "product_id": pid}]}), "items")
        self.add.assert_not_called()

    def test_items_reject_unknown_keys(self):
        # 只认 item_id/product_id，不把额外字段带进下游
        h = self._post({
            "adv": ADV, "ad_id": AD_ID,
            "items": [{"item_id": ITEM1, "product_id": P1,
                       "image_mode": "VIDEO_VERTICAL"}]})
        self._assert_400(h, "items")
        self.add.assert_not_called()

    def test_empty_items_without_other_input_is_missing_params(self):
        h = self._post({"adv": ADV, "ad_id": AD_ID, "items": []})
        self._assert_400(h, "缺少参数")
        self.add.assert_not_called()

    def test_no_video_ids_at_all_is_missing_params(self):
        for payload in ({"adv": ADV, "ad_id": AD_ID},
                        {"adv": ADV, "ad_id": AD_ID, "text": "   "}):
            with self.subTest(payload=payload):
                self._assert_400(self._post(payload), "缺少参数")
        self.add.assert_not_called()

    def test_bad_legacy_field_types_are_400_not_500(self):
        cases = [
            {"item_ids": str(ITEM1)},
            {"item_ids": {"a": 1}},
            {"video_ids": VID},
            {"video_ids": 123},
        ]
        for extra in cases:
            payload = {"adv": ADV, "ad_id": AD_ID}
            payload.update(extra)
            with self.subTest(extra=extra):
                self._assert_400(self._post(payload))
        self.add.assert_not_called()

    def test_overlong_legacy_digit_string_never_500(self):
        # Python 3.11+ 的 int() 超位数会 ValueError；旧版本能转就照旧透传。
        # 两种版本都只允许 400 或 200，绝不能 500。
        h = self._post({"adv": ADV, "ad_id": AD_ID,
                        "item_ids": ["9" * 5000]})
        self.assertIn(h.status, (200, 400))
        if h.status == 200:
            self.assertTrue(h.payload()["ok"])
        else:
            self.add.assert_not_called()


class AuthAndPermissionTest(_HandlerBase):
    """登录 → 参数 → scope → adjust 权限的顺序与 403 文案不变。"""

    ITEM = [{"item_id": ITEM1, "product_id": P1}]

    def setUp(self):
        super().setUp()
        self.add = mock.patch.object(
            video, "add", return_value=dict(ADD_RESULT)).start()
        self.valid = {"adv": ADV, "ad_id": AD_ID, "items": self.ITEM}

    def test_unauthenticated_is_403_before_body_parsing(self):
        for raw in (json.dumps(self.valid).encode("utf-8"), b"{not-json", b"[]"):
            with self.subTest(raw=raw[:20]):
                h = self._post(raw=raw, user=None)
                self.assertEqual(h.status, 403)
                self.assertEqual(h.payload()["error"], "未登录")
        self.add.assert_not_called()

    def test_out_of_scope_is_403_before_adjust_permission(self):
        h = self._post(self.valid, user=SCOPED_OUT)
        self.assertEqual(h.status, 403)
        self.assertEqual(h.payload()["error"], "无权限")
        self.add.assert_not_called()

    def test_in_scope_without_adjust_permission_is_403(self):
        h = self._post(self.valid, user=SCOPED_NO_ADJUST)
        self.assertEqual(h.status, 403)
        self.assertEqual(h.payload()["error"], "没有「调计划」权限")
        self.add.assert_not_called()

    def test_global_write_switch_disables_add_even_for_primary(self):
        with mock.patch.dict(os.environ, {"QC_ALLOW_WRITE": ""}):
            h = self._post(self.valid, user=PRIMARY)
        self.assertEqual(h.status, 403)
        self.assertEqual(h.payload()["error"], "没有「调计划」权限")
        self.add.assert_not_called()

    def test_authorized_bad_items_still_gets_400_not_403_or_500(self):
        h = self._post({"adv": ADV, "ad_id": AD_ID,
                        "items": [{"item_id": "bad", "product_id": P1}]})
        self.assertEqual(h.status, 400)
        self.assertIn("items", h.payload()["error"])
        self.add.assert_not_called()


class HandlerRealVideoAddTest(_HandlerBase):
    """handler → 真实 video.add：mock snap / qc_api.post，验证按商品分组与归属校验。"""

    def setUp(self):
        super().setUp()
        mock.patch.object(video.time, "sleep", return_value=None).start()
        self.snap = mock.patch.object(video, "snap").start()
        self.api_post = mock.patch.object(
            qc_api, "post", return_value={"code": 0, "message": "success"}).start()

    def test_handler_groups_items_by_product_through_real_video_add(self):
        self.snap.side_effect = [_plan_snap([]), _plan_snap([ITEM1, ITEM2])]
        h = self._post({"adv": ADV, "ad_id": AD_ID, "items": [
            {"item_id": ITEM1, "product_id": P1},
            {"item_id": ITEM2, "product_id": P2},
        ]})

        self.assertEqual(h.status, 200)
        j = h.payload()
        self.assertTrue(j["ok"])
        self.assertTrue(j["result"]["ok"], j["result"])
        self.assertEqual(j["result"]["added"], [ITEM1, ITEM2])
        self.api_post.assert_called_once()
        path, body = self.api_post.call_args[0][:2]
        self.assertEqual(path, video.P_ADD)
        groups = {g["product_id"]: g["video_material"]
                  for g in body["multi_product_creative_list"]}
        self.assertEqual(groups[P1], [
            {"image_mode": "VIDEO_VERTICAL", "aweme_item_id": ITEM1}])
        self.assertEqual(groups[P2], [
            {"image_mode": "VIDEO_VERTICAL", "aweme_item_id": ITEM2}])

    def test_handler_zero_product_id_falls_back_to_plan_product(self):
        self.snap.side_effect = [_plan_snap([]), _plan_snap([ITEM1])]
        h = self._post({"adv": ADV, "ad_id": AD_ID,
                        "items": [{"item_id": ITEM1, "product_id": 0}]})

        self.assertEqual(h.status, 200)
        j = h.payload()
        self.assertTrue(j["result"]["ok"], j["result"])
        body = self.api_post.call_args[0][1]
        self.assertEqual(body["multi_product_creative_list"], [{
            "product_id": P1,
            "video_material": [
                {"image_mode": "VIDEO_VERTICAL", "aweme_item_id": ITEM1}],
        }])

    def test_handler_rejects_item_product_not_bound_to_plan(self):
        self.snap.return_value = _plan_snap([], product_ids=[P1])
        h = self._post({"adv": ADV, "ad_id": AD_ID, "items": [
            {"item_id": ITEM1, "product_id": FOREIGN_P}]})

        self.assertEqual(h.status, 200)
        j = h.payload()
        self.assertTrue(j["ok"])
        self.assertFalse(j["result"]["ok"])
        self.assertIn("不属于本计划", j["result"]["msg"])
        self.api_post.assert_not_called()


class VideoAddItemsTest(unittest.TestCase):
    """直接验证 video.add：items/item_pairs 均按每条 product_id 分组，归属校验。"""

    def setUp(self):
        mock.patch.object(video.time, "sleep", return_value=None).start()
        self.snap = mock.patch.object(video, "snap").start()
        self.post = mock.patch.object(
            qc_api, "post", return_value={"code": 0, "message": "success"}).start()
        self.addCleanup(mock.patch.stopall)
        self.pairs = [{"item_id": ITEM1, "product_id": P1},
                      {"item_id": ITEM2, "product_id": P2}]

    def test_items_and_item_pairs_group_by_product(self):
        for key in ("items", "item_pairs"):
            with self.subTest(key=key):
                self.snap.side_effect = [
                    _plan_snap([]), _plan_snap([ITEM1, ITEM2])]
                self.post.reset_mock()
                r = video.add(ADV, AD_ID, verify=True, **{key: self.pairs})

                self.assertTrue(r["ok"], r)
                self.assertEqual(r["added"], [ITEM1, ITEM2])
                self.post.assert_called_once()
                body = self.post.call_args[0][1]
                groups = {g["product_id"]: g["video_material"]
                          for g in body["multi_product_creative_list"]}
                self.assertEqual(groups[P1], [
                    {"image_mode": "VIDEO_VERTICAL", "aweme_item_id": ITEM1}])
                self.assertEqual(groups[P2], [
                    {"image_mode": "VIDEO_VERTICAL", "aweme_item_id": ITEM2}])

    def test_zero_product_id_falls_back_to_plan_default(self):
        self.snap.side_effect = [_plan_snap([]), _plan_snap([ITEM1])]
        r = video.add(ADV, AD_ID, verify=True,
                      items=[{"item_id": ITEM1, "product_id": 0}])

        self.assertTrue(r["ok"], r)
        body = self.post.call_args[0][1]
        self.assertEqual(body["multi_product_creative_list"], [{
            "product_id": P1,
            "video_material": [
                {"image_mode": "VIDEO_VERTICAL", "aweme_item_id": ITEM1}],
        }])

    def test_product_not_bound_to_plan_is_rejected_before_post(self):
        for key in ("items", "item_pairs"):
            with self.subTest(key=key):
                self.snap.return_value = _plan_snap([], product_ids=[P1])
                r = video.add(ADV, AD_ID, verify=True, **{
                    key: [{"item_id": ITEM1, "product_id": FOREIGN_P}]})

                self.assertFalse(r["ok"])
                self.assertIn("不属于本计划", r["msg"])
        self.post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
