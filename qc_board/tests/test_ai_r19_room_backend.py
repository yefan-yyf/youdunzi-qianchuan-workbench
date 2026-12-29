# -*- coding: utf-8 -*-
"""R19 后端：六爻/奇门起卦 context 绑定单场直播（room）验收。

覆盖：
  * account context 可选 room_id/day/show_id/ctx_name → subject 落库并随
    history/detail 返回；artifact、初读 prompt、追问 prompt 不出现 ctx_name/room_id；
  * 仅 account 允许 room 字段；plan 多给 room 字段 400；
  * 非法 room_id/day/show_id/ctx_name、无 room_id 却给 room 字段 → 400；
    越权 scope → 404，且都发生在 compute/建记录之前；
  * 旧 account（仅 adv）、旧 plan context、旧无 context 行为不变；
  * /api/divination/liuyao/cast 仍只收 count。

运行：python3 -B -m unittest qc_board.tests.test_ai_r19_room_backend -v
"""
import json
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
BOARD_ROOT = os.path.dirname(HERE)
REPO_ROOT = os.path.dirname(BOARD_ROOT)
for _p in (REPO_ROOT, BOARD_ROOT, HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import ai_core  # noqa: E402
import ai_divination_followup as followup  # noqa: E402
import divination  # noqa: E402
import divination_kit_adapter as kit_adapter  # noqa: E402

try:
    from qc_board.tests import test_ai_http as T
except Exception:  # pragma: no cover - 兼容直接运行单文件
    import test_ai_http as T

ROOM_ID = 76001234
SHOW_ID = "9000000000000000001"
DAY = "2026-12-28"


class RoomDivinationContextTest(T._HttpBase):
    ENDPOINTS = (
        ("/api/divination/liuyao", "liuyao"),
        ("/api/divination/qimen", "qimen"),
    )

    def _cast(self, path, body, cookie=None):
        return self._post(path, body, cookie=cookie or self.primary)

    def _count(self, uid):
        return len(ai_core.list_records(uid))

    def _room_ctx(self, **kw):
        ctx = {
            "module": "account",
            "adv": T.ADV,
            "room_id": ROOM_ID,
            "day": DAY,
            "show_id": SHOW_ID,
            "ctx_name": "双十二 直播专场",
        }
        ctx.update(kw)
        return ctx

    def test_full_room_context_persists_subject_but_not_artifact(self):
        expected = {
            "adv": T.ADV,
            "room_id": ROOM_ID,
            "day": DAY,
            "show_id": SHOW_ID,
            "ctx_name": "双十二 直播专场",
        }
        with mock.patch.object(divination, "compute_liuyao",
                               wraps=divination.compute_liuyao), \
                mock.patch.object(divination, "compute_qimen",
                                  wraps=divination.compute_qimen):
            for i, (path, kind) in enumerate(self.ENDPOINTS):
                q = "完整直播间上下文问事%d" % i
                ctx = self._room_ctx(
                    adv=str(T.ADV) if i == 0 else T.ADV,
                    room_id=str(ROOM_ID) if i == 0 else ROOM_ID,
                )
                with self.subTest(path=path):
                    j = self._ok(self._cast(path, {"question": q, "context": ctx}))
                    rec = j["record"]
                    self.assertEqual(rec["kind"], kind)
                    self.assertEqual(rec["question"], q)
                    self.assertEqual(rec["subject"], expected)
                    self.assertEqual(set(rec["subject"]),
                                     {"adv", "room_id", "day", "show_id", "ctx_name"})
                    self.assertNotIn("uid", rec)
                    self.assertNotIn("context", rec)
                    art_txt = json.dumps(rec["artifact"], ensure_ascii=False)
                    for forbidden in ("ctx_name", "room_id",
                                      "双十二 直播专场", str(ROOM_ID)):
                        self.assertNotIn(forbidden, art_txt)
                    self.assertNotIn("ctx_name", json.dumps(rec["ai"], ensure_ascii=False))
                    raw = ai_core.get_record("primary", rec["id"])
                    self.assertEqual(raw["uid"], "primary")
                    self.assertEqual(raw["subject"], expected)
                    self.assertEqual(raw["question"], q)
                    self.assertEqual(raw["artifact"], rec["artifact"])
                    self.assertNotIn("context", raw)
                    detail = self._ok(self._get("/api/ai/history/" + rec["id"],
                                                cookie=self.primary))
                    self.assertEqual(detail["record"]["subject"], expected)
                    self.assertNotIn("context", detail["record"])
        hs = self._history()
        self.assertEqual(hs["total"], 2)
        rows = {r["question"]: r for r in hs["records"]}
        self.assertEqual(set(rows), {"完整直播间上下文问事0", "完整直播间上下文问事1"})
        for row in hs["records"]:
            self.assertEqual(row["subject"], expected)
            self.assertNotIn("uid", row)
            self.assertNotIn("context", row)
        self.assertEqual(self._count("primary"), 2)
        self.assertEqual(self._count(self.sub_uid), 0)

    def test_legacy_account_context_without_room_keeps_adv_only(self):
        cases = (
            {"module": "account", "adv": str(T.ADV)},
            {"module": "account", "adv": T.ADV},
            {"module": "account", "adv": T.ADV, "room_id": ""},
            {"module": "account", "adv": T.ADV, "room_id": None},
        )
        for path, kind in self.ENDPOINTS:
            for i, ctx in enumerate(cases):
                with self.subTest(path=path, ctx=ctx):
                    q = "旧账户上下文-%s-%d" % (kind, i)
                    j = self._ok(self._cast(path, {"question": q, "context": ctx}))
                    rec = j["record"]
                    self.assertEqual(rec["subject"], {"adv": T.ADV})
                    self.assertEqual(set(rec["subject"]), {"adv"})
                    raw = ai_core.get_record("primary", rec["id"])
                    self.assertEqual(raw["subject"], {"adv": T.ADV})
                    self.assertNotIn("context", raw)
                    self.assertNotIn("room_id", json.dumps(rec["artifact"], ensure_ascii=False))
        self.assertEqual(self._count("primary"), 8)

    def test_plan_legacy_context_unchanged(self):
        for path, kind in self.ENDPOINTS:
            for i, (adv, ad_id) in enumerate(((T.ADV, T.PLAN_ID),
                                              (str(T.ADV), int(T.PLAN_ID)))):
                with self.subTest(path=path, i=i):
                    j = self._ok(self._cast(path, {
                        "question": "旧计划上下文-%s-%d" % (kind, i),
                        "context": {"module": "plan", "adv": adv, "ad_id": ad_id},
                    }))
                    rec = j["record"]
                    self.assertEqual(rec["subject"],
                                     {"adv": T.ADV, "ad_id": int(T.PLAN_ID)})
                    self.assertEqual(set(rec["subject"]), {"adv", "ad_id"})
                    raw = ai_core.get_record("primary", rec["id"])
                    self.assertEqual(raw["subject"],
                                     {"adv": T.ADV, "ad_id": int(T.PLAN_ID)})
        self.assertEqual(self._count("primary"), 4)

    def test_plan_rejects_room_fields(self):
        room_fields = (
            ("room_id", ROOM_ID),
            ("day", DAY),
            ("show_id", SHOW_ID),
            ("ctx_name", "直播标题"),
        )
        with mock.patch.object(divination, "compute_liuyao",
                               wraps=divination.compute_liuyao) as spy_l, \
                mock.patch.object(divination, "compute_qimen",
                                  wraps=divination.compute_qimen) as spy_q:
            for path, kind in self.ENDPOINTS:
                base = {"module": "plan", "adv": T.ADV, "ad_id": T.PLAN_ID}
                variants = [dict(base, **{k: v}) for k, v in room_fields]
                variants.append(dict(base, **dict(room_fields)))
                for ctx in variants:
                    with self.subTest(path=path, ctx=ctx):
                        r = self._cast(path, {"question": "计划带room字段", "context": ctx})
                        self._err(r, 400)
            spy_l.assert_not_called()
            spy_q.assert_not_called()
        self.assertEqual(self._count("primary"), 0)
        self.assertEqual(self._history()["total"], 0)

    def test_invalid_room_id_or_adv_or_scope_400_404_no_compute(self):
        bad_room_ids = ("abc", "0", 0, -1, "-5", True, 1.5, [],
                        "9" * 5000, str(2 ** 63), 10 ** 30, "²")
        bad_advs = ("abc", "", 0, -1, True, 1.5, [], "9" * 5000, str(2 ** 63))
        with mock.patch.object(divination, "compute_liuyao",
                               wraps=divination.compute_liuyao) as spy_l, \
                mock.patch.object(divination, "compute_qimen",
                                  wraps=divination.compute_qimen) as spy_q:
            for path, kind in self.ENDPOINTS:
                for rid in bad_room_ids:
                    ctx = self._room_ctx(room_id=rid)
                    with self.subTest(path=path, room_id=repr(rid)[:40]):
                        r = self._cast(path, {"question": "非法room", "context": ctx})
                        j = self._err(r, 400)
                        self.assertIn(j["error"]["code"],
                                      ("bad_request", "unexpected_field"))
                        self.assertNotIn(str(T.ADV), r.text)
                for adv in bad_advs:
                    ctx = self._room_ctx(adv=adv)
                    with self.subTest(path=path, adv=repr(adv)[:40]):
                        r = self._cast(path, {"question": "非法adv", "context": ctx})
                        self._err(r, 400)
                # 格式校验先于 scope：子账号越权 adv + 非法 room 子字段仍是 400
                for ctx in (
                    self._room_ctx(adv=T.OTHER_ADV, room_id="bad"),
                    self._room_ctx(adv=T.OTHER_ADV, day="2026-13-40"),
                    {
                        "module": "account", "adv": T.OTHER_ADV,
                        "room_id": ROOM_ID, "show_id": "not-digits",
                    },
                    {"module": "account", "adv": T.OTHER_ADV, "ctx_name": "越权标题"},
                ):
                    with self.subTest(path=path, ctx=ctx, who="sub-format-first"):
                        r = self._cast(path, {"question": "越权且非法", "context": ctx},
                                       cookie=self.sub)
                        self._err(r, 400)
                # 格式合法但 adv 不在子账号 scope → 404，不泄露 adv/标题，不建记录
                ctx = self._room_ctx(adv=T.OTHER_ADV, ctx_name="越权直播间标题")
                with self.subTest(path=path, who="sub-other-scope"):
                    r = self._cast(path, {"question": "越权room", "context": ctx},
                                   cookie=self.sub)
                    j = self._err(r, 404, "not_found")
                    self.assertEqual(j["error"]["message"], "起卦上下文不可用")
                    self.assertNotIn(str(T.OTHER_ADV), r.text)
                    self.assertNotIn("越权直播间标题", r.text)
                    self.assertNotIn("越权", r.text)
            spy_l.assert_not_called()
            spy_q.assert_not_called()
        self.assertEqual(self._count("primary"), 0)
        self.assertEqual(self._count(self.sub_uid), 0)
        self.assertEqual(self._history()["total"], 0)
        self.assertEqual(self._history(cookie=self.sub)["total"], 0)
        # 子账号在自己 scope 内带合法 room context 可成功
        expected = {
            "adv": T.ADV, "room_id": ROOM_ID, "day": DAY,
            "show_id": SHOW_ID, "ctx_name": "子账号直播间",
        }
        for path, kind in self.ENDPOINTS:
            with self.subTest(path=path, who="sub-in-scope"):
                j = self._ok(self._cast(path, {
                    "question": "子账号room-" + kind,
                    "context": self._room_ctx(ctx_name="子账号直播间"),
                }, cookie=self.sub))
                self.assertEqual(j["record"]["subject"], expected)
                self.assertEqual(j["record"]["kind"], kind)
                self.assertNotIn("uid", j["record"])
                self.assertNotIn(self.sub_uid, json.dumps(j, ensure_ascii=False))
        self.assertEqual(self._count(self.sub_uid), 2)
        self.assertEqual(self._count("primary"), 0)
        sh = self._history(cookie=self.sub)
        self.assertEqual(sh["total"], 2)
        for row in sh["records"]:
            self.assertEqual(row["subject"], expected)

    def test_invalid_room_subfields_and_orphan_room_fields(self):
        bad_days = ("2026-13-01", "2026-02-30", "2026/12/28", 20261228,
                    True, "2026-12-28T00:00:00", [])
        bad_shows = ("abc", "1" * 33, -1, True, 1.5, [], {}, "9" * 5000)
        bad_names = (123, True, 1.5, [], {})
        with mock.patch.object(divination, "compute_liuyao",
                               wraps=divination.compute_liuyao) as spy_l, \
                mock.patch.object(divination, "compute_qimen",
                                  wraps=divination.compute_qimen) as spy_q:
            for path, kind in self.ENDPOINTS:
                for day in bad_days:
                    with self.subTest(path=path, day=repr(day)):
                        self._err(self._cast(path, {
                            "question": "非法day",
                            "context": self._room_ctx(day=day),
                        }), 400)
                for show in bad_shows:
                    with self.subTest(path=path, show=repr(show)[:40]):
                        self._err(self._cast(path, {
                            "question": "非法show",
                            "context": self._room_ctx(show_id=show),
                        }), 400)
                for name in bad_names:
                    with self.subTest(path=path, name=repr(name)):
                        self._err(self._cast(path, {
                            "question": "非法name",
                            "context": self._room_ctx(ctx_name=name),
                        }), 400)
                orphan_ctxs = (
                    {"module": "account", "adv": T.ADV, "day": DAY},
                    {"module": "account", "adv": T.ADV, "show_id": SHOW_ID},
                    {"module": "account", "adv": T.ADV, "ctx_name": "直播"},
                    {"module": "account", "adv": T.ADV, "day": DAY,
                     "show_id": SHOW_ID, "ctx_name": "直播"},
                    {"module": "account", "adv": T.ADV, "room_id": "", "day": DAY},
                    {"module": "account", "adv": T.ADV, "room_id": None, "show_id": SHOW_ID},
                    {"module": "account", "adv": T.ADV, "room_id": "", "ctx_name": ""},
                )
                for ctx in orphan_ctxs:
                    with self.subTest(path=path, orphan=ctx):
                        r = self._cast(path, {"question": "缺room_id", "context": ctx})
                        j = self._err(r, 400, "bad_request")
                        self.assertEqual(j["error"]["message"], "起卦上下文参数不正确")
            spy_l.assert_not_called()
            spy_q.assert_not_called()
        self.assertEqual(self._count("primary"), 0)
        # room_id 必填项之外的 day/show_id/ctx_name 可省略
        for path, kind in self.ENDPOINTS:
            with self.subTest(path=path, only_room_id=True):
                j = self._ok(self._cast(path, {
                    "question": "只带room_id-" + kind,
                    "context": {"module": "account", "adv": T.ADV,
                                "room_id": ROOM_ID},
                }))
                self.assertEqual(j["record"]["subject"], {
                    "adv": T.ADV, "room_id": ROOM_ID, "day": "", "show_id": "",
                })
                self.assertNotIn("ctx_name", j["record"]["subject"])
            with self.subTest(path=path, no_ctx_name=True):
                j = self._ok(self._cast(path, {
                    "question": "无标题-" + kind,
                    "context": {"module": "account", "adv": T.ADV,
                                "room_id": ROOM_ID, "day": DAY,
                                "show_id": SHOW_ID},
                }))
                self.assertEqual(j["record"]["subject"], {
                    "adv": T.ADV, "room_id": ROOM_ID, "day": DAY,
                    "show_id": SHOW_ID,
                })
                self.assertNotIn("ctx_name", j["record"]["subject"])

    def test_ctx_name_flattened_truncated_and_never_in_prompts_or_artifact(self):
        raw_name = ("  双十二\t直播专场\n"
                    + "新品发布 限量福利 " * 12
                    + "  ")
        expected_name = " ".join(raw_name.split())[:60]
        self.assertEqual(len(expected_name), 60)
        self.assertTrue(raw_name.split()[0] == "双十二")
        marker = expected_name[:12]
        for path, kind in self.ENDPOINTS:
            with self.subTest(path=path):
                j = self._ok(self._cast(path, {
                    "question": "标题不进入AI的" + kind + "问事",
                    "context": self._room_ctx(ctx_name=raw_name),
                }))
                rec = j["record"]
                self.assertEqual(rec["subject"]["ctx_name"], expected_name)
                self.assertEqual(len(rec["subject"]["ctx_name"]), 60)
                self.assertNotIn("\n", rec["subject"]["ctx_name"])
                self.assertNotIn("\t", rec["subject"]["ctx_name"])
                raw = ai_core.get_record("primary", rec["id"])
                self.assertEqual(raw["subject"]["ctx_name"], expected_name)
                # artifact 完全不含标题 / room 绑定字段
                art_txt = json.dumps(raw["artifact"], ensure_ascii=False)
                for forbidden in ("ctx_name", "room_id", marker, expected_name,
                                  str(ROOM_ID)):
                    self.assertNotIn(forbidden, art_txt)
                # 初读 prompt（kit build_messages 结果）不含标题
                bundle = kit_adapter.kit_ai_bundle(raw)
                bundle_txt = json.dumps(bundle, ensure_ascii=False)
                for forbidden in ("ctx_name", "room_id", marker, expected_name,
                                  str(ROOM_ID)):
                    self.assertNotIn(forbidden, bundle_txt)
                # R17 追问 prompt 同样不含标题
                msgs = followup.build_followup_messages(raw, "继续看看", [])
                follow_txt = json.dumps(msgs, ensure_ascii=False)
                for forbidden in ("ctx_name", "room_id", marker, expected_name,
                                  str(ROOM_ID)):
                    self.assertNotIn(forbidden, follow_txt)

    def test_cast_still_only_accepts_count(self):
        r = self._post("/api/divination/liuyao/cast", {
            "count": 1,
            "context": {"module": "account", "adv": T.ADV, "room_id": ROOM_ID},
        }, cookie=self.primary)
        self._err(r, 400)
        r = self._post("/api/divination/liuyao/cast",
                       {"count": 1, "question": "x"}, cookie=self.primary)
        self._err(r, 400)
        j = self._ok(self._post("/api/divination/liuyao/cast",
                                {"count": 1}, cookie=self.primary))
        self.assertEqual(j["count"], 1)
        self.assertEqual(len(j["lines"]), 1)
        j = self._ok(self._post("/api/divination/liuyao/cast",
                                {"count": 6}, cookie=self.primary))
        self.assertEqual(j["count"], 6)
        self.assertEqual(len(j["lines"]), 6)
        self.assertNotIn("subject", json.dumps(j, ensure_ascii=False))
        self.assertEqual(self._count("primary"), 0)
        self.assertEqual(self._history()["total"], 0)


if __name__ == "__main__":
    unittest.main()
