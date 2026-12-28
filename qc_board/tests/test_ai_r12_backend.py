# -*- coding: utf-8 -*-
"""R12 后端回归：自然叙事/校验、计划 enrichment、直播实时诊断、追问与旧记录兼容。

全部离线：只 mock/monkeypatch（不联网、不读真实配置、不调用真实模型、不写真实状态）。
运行：python3 -B qc_board/tests/test_ai_r12_backend.py -v
"""
import copy
import json
import os
import sys
import unittest
from unittest import mock

_HERE = os.path.dirname(os.path.abspath(__file__))
_REPO = os.path.dirname(os.path.dirname(_HERE))
_BOARD = os.path.join(_REPO, "qc_board")
for _p in (_REPO, _BOARD):
    if _p not in sys.path:
        sys.path.insert(0, _p)

try:
    from qc_board.tests import test_ai_http as T
except Exception:  # 直接以脚本运行时 tests 目录在 sys.path
    import test_ai_http as T

import board  # noqa: E402
import ai_core  # noqa: E402
import ai_diagnose  # noqa: E402
import ai_narrative_fixtures as F  # noqa: E402

ADV = T.ADV
OTHER_ADV = T.OTHER_ADV
PLAN_ID = T.PLAN_ID
ROOM_ID = 123456789
SHOW_ID = "12345678901234567890"
ROOM_DAY = "2026-12-27"

SECRET_TITLE = "机密直播间标题"
SECRET_GOODS = "机密商品名"
SECRET_GOODS_2 = "另一个机密商品"
SECRET_COMMENT = "机密评论正文"
SECRET_ACCOUNT = "机密账户Gamma"
SECRET_PLAN = "机密计划Alpha"

SAFE_REPLY = (
    "当前快照里计划净 ROI 为 2.40，不低于目标 2.00；"
    "建议先复核出价与素材表现，再决定下一步。"
)
SAFE_MATERIAL = "素材一：消耗 ¥300.00，净成交 ¥200.00，净 ROI 0.67"


def _me(scope=None):
    return {"uid": "u_primary", "scope": scope}


def _facts(art):
    out = {}
    for f in art["canonical"]["facts"]:
        out[f["key"]] = f
    return out


def _rules(art):
    return [f["rule"] for f in art["canonical"]["findings"]]


def _limitations(art):
    return " ".join(str(x) for x in (art["canonical"].get("limitations") or []))


def _hours():
    rows = []
    for h, cost, ng in ((9, 100.0, 50.0), (10, 200.0, 20.0)):
        rows.append({"h": h, "cost": cost, "net_gmv": ng, "net_roi": ng / cost})
    return rows


def _mats():
    return {
        "ok": True,
        "materials": [
            {"material_id": "m1", "title": "机密素材甲",
             "stats": {"cost": 300.0, "net_gmv": 200.0, "net_roi": 0.6667}},
            {"material_id": "m2", "title": "机密素材乙",
             "stats": {"cost": 200.0, "net_gmv": 50.0, "net_roi": 0.25}},
            {"material_id": "m3", "title": "机密素材丙",
             "stats": {"cost": 100.0, "net_gmv": 300.0, "net_roi": 3.0}},
        ],
    }


def _screen(**over):
    s = {
        "room_id": ROOM_ID,
        "errors": [],
        "is_cf": False,
        "detail": {"start_time": "2026-12-27 10:00:00",
                   "end_time": "2026-12-27 12:00:00",
                   "aweme_name": SECRET_TITLE},
        "cost": {"cost": 500.0, "gmv": 1000.0, "orders": 12, "n_products": 2},
        "real": {"watch": 1200, "gmv": 1000.0},
        "flow": {
            "rows": [
                {"k": "1", "label": "付费", "kind": "pay", "value": 400},
                {"k": "2", "label": "自然", "kind": "free", "value": 100},
            ],
            "total": 500,
        },
        "products": [
            {"product_id": "9001", "title": SECRET_GOODS,
             "live_cost_per_product": 320.0,
             "luban_live_pay_order_gmv": 800.0,
             "luban_live_pay_order_count": 10},
            {"product_id": "9002", "title": SECRET_GOODS_2,
             "live_cost_per_product": 180.0,
             "luban_live_pay_order_gmv": 200.0,
             "luban_live_pay_order_count": 2},
        ],
        "hourly": [
            {"stat_datetime": "2026-12-27 10:00:00", "stat_cost": 300.0,
             "stat_cost_for_roi2": 300.0, "total_pay_order_gmv_for_roi2": 100.0,
             "total_prepay_and_pay_order_roi2": 0.33},
            {"stat_datetime": "2026-12-27 11:00:00", "stat_cost": 200.0,
             "stat_cost_for_roi2": 200.0, "total_pay_order_gmv_for_roi2": 900.0,
             "total_prepay_and_pay_order_roi2": 4.5},
        ],
        "comments": {"ok": True, "count": 56, "comments": [{"text": SECRET_COMMENT}],
                     "day": "2026-12-27"},
        "at": "12:05",
    }
    s.update(over)
    return s


def _record(art, narrative=None, chat=None):
    rec = {
        "id": "0123456789abcdef01234567",
        "kind": "plan",
        "artifact": copy.deepcopy(art),
        "ai": {
            "status": "ok",
            "validated": True,
            "narrative": copy.deepcopy(narrative if narrative is not None else F.plan_narrative(art["canonical"]["tone_label"])),
        },
    }
    if chat is not None:
        rec["ai"]["chat"] = chat
    return rec


# ---------------------------------------------------------------------------
# 1) 自然叙事与校验
# ---------------------------------------------------------------------------
class NarrativeNaturalTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.art = ai_diagnose.diagnose_plan(_me(), ADV, PLAN_ID, T._data())
        cls.nar = F.plan_narrative(cls.art["canonical"]["tone_label"])

    def test_static_narrative_plain_strings_and_validator_ok(self):
        self.assertEqual(set(self.nar.keys()), {"summary", "observations", "next_steps", "caveat"})
        self.assertIsInstance(self.nar["observations"], list)
        self.assertTrue(self.nar["observations"])
        for ob in self.nar["observations"]:
            self.assertIsInstance(ob, str)
            self.assertNotIn("evidence", ob)
        self.assertTrue(all(isinstance(s, str) for s in self.nar["next_steps"]))
        ok, norm, code = ai_diagnose.validate_narrative(
            self.art, json.dumps(self.nar, ensure_ascii=False))
        self.assertTrue(ok, code)
        self.assertEqual(code, "ok")
        self.assertTrue(all(isinstance(s, str) for s in norm["observations"]))
        self.assertNotIn("evidence", json.dumps(norm, ensure_ascii=False))

    def test_static_narrative_has_no_ids_or_evidence_words(self):
        blob = json.dumps(self.nar, ensure_ascii=False)
        self.assertNotIn("evidence", blob)
        self.assertIsNone(
            __import__("re").search(r"(?<![A-Za-z0-9_])[EF]\d+(?![A-Za-z0-9_])", blob),
            "本地叙事不应出现 E1/F1 编号")

    def test_prompts_forbid_evidence_ids(self):
        for prompt in (ai_diagnose._DATA_SYSTEM, ai_diagnose._DIV_SYSTEM):
            self.assertNotIn("evidence", prompt)
            self.assertNotIn("required_evidence_ids", prompt)
            self.assertIn("E1", prompt)
            self.assertIn("证据编号", prompt)
        follow = ai_diagnose._FOLLOWUP_SYSTEM
        self.assertIn("追问助手", follow)
        self.assertIn("纯文本", follow)
        self.assertIn("E1", follow)
        self.assertNotIn("evidence", follow)

    def test_data_payload_has_no_evidence_fields(self):
        msgs = ai_diagnose.build_messages(self.art)
        self.assertEqual(msgs[0]["role"], "system")
        system, user = msgs[0]["content"], msgs[1]["content"]
        self.assertLessEqual(len(system) + len(user), ai_diagnose.PROMPT_MAX_CHARS)
        payload = json.loads(user)
        for k in ("kind", "subject", "tone", "tone_label", "window", "data_at",
                  "facts", "findings", "limitations"):
            self.assertIn(k, payload)
        self.assertNotIn("evidence", payload)
        self.assertNotIn("required_evidence_ids", payload)
        self.assertNotIn("证据", user)
        for f in payload["facts"]:
            self.assertLessEqual(set(f.keys()), {"id", "label", "display"})
        for d in payload["findings"]:
            self.assertLessEqual(set(d.keys()), {"id", "level", "text"})
        self.assertNotIn("evidence", json.dumps(payload, ensure_ascii=False))

    def test_old_object_observations_accepted_and_normalized(self):
        n = copy.deepcopy(self.nar)
        n["observations"] = [{"text": s, "evidence": ["E1", "F1"]} for s in self.nar["observations"]]
        ok, norm, code = ai_diagnose.validate_narrative(self.art, json.dumps(n, ensure_ascii=False))
        self.assertTrue(ok, code)
        self.assertEqual(code, "ok")
        self.assertTrue(all(isinstance(s, str) for s in norm["observations"]))
        self.assertEqual(norm["observations"], self.nar["observations"])
        self.assertNotIn("evidence", json.dumps(norm, ensure_ascii=False))

    def test_evidence_refs_rejected(self):
        for field in ("summary", "caveat"):
            n = copy.deepcopy(self.nar)
            n[field] = n[field] + "（见 E1）"
            ok, _, code = ai_diagnose.validate_narrative(
                self.art, json.dumps(n, ensure_ascii=False))
            self.assertFalse(ok)
            self.assertEqual(code, "bad_evidence", field)
        n = copy.deepcopy(self.nar)
        n["observations"][0] = n["observations"][0] + " 详见 F2"
        ok, _, code = ai_diagnose.validate_narrative(
            self.art, json.dumps(n, ensure_ascii=False))
        self.assertFalse(ok)
        self.assertEqual(code, "bad_evidence")
        n = copy.deepcopy(self.nar)
        n["next_steps"][0] = n["next_steps"][0] + "（E3）"
        ok, _, code = ai_diagnose.validate_narrative(
            self.art, json.dumps(n, ensure_ascii=False))
        self.assertFalse(ok)
        self.assertEqual(code, "bad_evidence")

    def test_unsupported_numbers_rejected(self):
        n = copy.deepcopy(self.nar)
        n["summary"] = "当前整体偏有利：计划净 ROI 9.99 不低于计划目标 2.00，表现达标。"
        ok, _, code = ai_diagnose.validate_narrative(
            self.art, json.dumps(n, ensure_ascii=False))
        self.assertFalse(ok)
        self.assertEqual(code, "unsupported_claim")
        n = copy.deepcopy(self.nar)
        n["observations"][0] = "当前整体偏有利：计划消耗 4321.50 元，净 ROI 2.40 不低于目标 2.00，表现达标。"
        ok, _, code = ai_diagnose.validate_narrative(
            self.art, json.dumps(n, ensure_ascii=False))
        self.assertFalse(ok)
        self.assertEqual(code, "unsupported_claim")

    def test_banned_phrase_rejected(self):
        n = copy.deepcopy(self.nar)
        n["summary"] = "按这个趋势继续投放可以保证盈利，净 ROI 为 2.40。"
        ok, _, code = ai_diagnose.validate_narrative(
            self.art, json.dumps(n, ensure_ascii=False))
        self.assertFalse(ok)
        self.assertEqual(code, "banned_phrase")

    def test_old_narrative_objects_pass_and_new_plain_strings_pass(self):
        old_nar = copy.deepcopy(self.nar)
        old_nar["observations"] = [{"text": s, "evidence": ["E1"]} for s in self.nar["observations"]]
        ok_old, _, _ = ai_diagnose.validate_narrative(
            self.art, json.dumps(old_nar, ensure_ascii=False))
        self.assertTrue(ok_old)
        ok_new, _, _ = ai_diagnose.validate_narrative(
            self.art, json.dumps(self.nar, ensure_ascii=False))
        self.assertTrue(ok_new)


# ---------------------------------------------------------------------------
# 2) 计划 enrichment
# ---------------------------------------------------------------------------
class PlanEnrichTest(unittest.TestCase):
    def test_default_enrich_false_does_not_touch_network(self):
        err = AssertionError("enrich=False 不应触网/读外部数据")
        with mock.patch.object(board, "plan_hourly", side_effect=err), \
                mock.patch.object(ai_diagnose, "_get_video", side_effect=err), \
                mock.patch.object(board, "_live_plan_info", side_effect=err), \
                mock.patch.object(board, "_plan_product_kind", side_effect=err):
            art = ai_diagnose.diagnose_plan(_me(), ADV, PLAN_ID, T._data())
        facts = _facts(art)
        for k in ("hourly_count", "mat_count", "bid"):
            self.assertNotIn(k, facts)
        titles = [s.get("title") for s in art["display"].get("sections") or []]
        self.assertNotIn("分时表现", titles)
        self.assertNotIn("素材表现", titles)
        self.assertNotIn("当前缓存未提供该计划的出价字段", _limitations(art))

    def test_enrich_true_adds_hourly_materials_and_prompt(self):
        video_mod = mock.MagicMock()
        video_mod.materials.return_value = _mats()
        with mock.patch.object(board, "plan_hourly",
                              return_value={"ok": True, "hours": _hours()}) as ph, \
                mock.patch.object(ai_diagnose, "_get_video", return_value=video_mod), \
                mock.patch.object(board, "_plan_product_kind", return_value="live") as pk:
            art = ai_diagnose.diagnose_plan(_me(), ADV, PLAN_ID, T._data(), enrich=True)
        ph.assert_called_once_with(str(PLAN_ID), "2026-12-27", adv_hint=str(ADV))
        pk.assert_called_once_with(str(PLAN_ID), adv_hint=str(ADV))
        video_mod.materials.assert_called_once_with(
            ADV, str(PLAN_ID), start_date="2026-12-27", end_date="2026-12-27", product_plan="live")

        facts = _facts(art)
        rules = _rules(art)
        self.assertEqual(facts["hourly_count"]["display"], "2 个小时有消耗")
        self.assertEqual(facts["hourly_peak"]["display"], "10:00 消耗 ¥200.00")
        self.assertIn("09:00、10:00", facts["hourly_low"]["display"])
        self.assertIn("plan_hourly_low", rules)
        self.assertEqual(facts["mat_count"]["display"], "3 条")
        self.assertEqual(facts["mat_top"]["display"], SAFE_MATERIAL)
        self.assertEqual(facts["mat_low"]["display"],
                         "素材二：消耗 ¥200.00，净成交 ¥50.00，净 ROI 0.25")
        self.assertEqual(facts["mat_share"]["display"],
                         "素材一占素材总消耗的 50.0%，素材总数 3 条")
        self.assertIn("plan_mat_low_roi", rules)
        mat_low = [f for f in art["canonical"]["findings"] if f["rule"] == "plan_mat_low_roi"][0]
        self.assertIn("素材二", mat_low["text"])
        self.assertIn("低于计划目标 2.00", mat_low["text"])

        # 分节展示
        titles = [s.get("title") for s in art["display"].get("sections") or []]
        self.assertIn("分时表现", titles)
        self.assertIn("素材表现", titles)

        # 提示词包含分时/素材数字与标签，且不泄露真实素材名/计划名/账户名
        prompt = "\n".join(m["content"] for m in ai_diagnose.build_messages(art))
        self.assertIn("分时消耗峰值", prompt)
        self.assertIn("消耗最高素材", prompt)
        self.assertIn("¥300.00", prompt)
        self.assertLessEqual(len(prompt), ai_diagnose.PROMPT_MAX_CHARS)
        blob = json.dumps(art, ensure_ascii=False)
        for secret in (SECRET_PLAN, SECRET_ACCOUNT, "机密素材甲", "机密素材乙", "机密素材丙"):
            self.assertNotIn(secret, blob)
            self.assertNotIn(secret, prompt)

        # 静态合法叙事 fixture + 校验仍可通过（enrich facts 的数字在 canonical 内）
        ok, _, code = ai_diagnose.validate_narrative(
            art, json.dumps(F.plan_narrative(art["canonical"]["tone_label"]), ensure_ascii=False))
        self.assertTrue(ok, code)

    def test_bid_fact_from_real_field_only(self):
        data = T._data()
        data["plans"] = [T._plan(bid=12.5), T._plan(pid="9000000000000001")]
        with mock.patch.object(board, "plan_hourly", return_value={"ok": False}), \
                mock.patch.object(ai_diagnose, "_get_video",
                                  return_value=mock.MagicMock(materials=mock.MagicMock(
                                      return_value={"ok": False}))):
            art = ai_diagnose.diagnose_plan(_me(), ADV, PLAN_ID, data, enrich=True)
        facts = _facts(art)
        self.assertIn("bid", facts)
        self.assertEqual(facts["bid"]["display"], "出价 12.50 元")
        self.assertEqual(facts["bid"]["value"], 12.5)
        self.assertEqual(facts["bid"]["group"], "core")

    def test_no_bid_field_adds_limit_only(self):
        with mock.patch.object(board, "plan_hourly", return_value={"ok": False}), \
                mock.patch.object(ai_diagnose, "_get_video",
                                  return_value=mock.MagicMock(materials=mock.MagicMock(
                                      return_value={"ok": False}))):
            art = ai_diagnose.diagnose_plan(_me(), ADV, PLAN_ID, T._data(), enrich=True)
        facts = _facts(art)
        self.assertNotIn("bid", facts)
        lim = _limitations(art)
        self.assertIn("未做出价层面判断", lim)
        self.assertIn("分时数据暂不可用", lim)
        self.assertIn("素材数据暂不可用", lim)

    def test_enrich_failures_never_break_diagnosis(self):
        with mock.patch.object(board, "plan_hourly", side_effect=RuntimeError("boom hour")), \
                mock.patch.object(ai_diagnose, "_get_video",
                                  side_effect=RuntimeError("boom video")), \
                mock.patch.object(board, "_plan_product_kind", side_effect=RuntimeError("boom kind")):
            art = ai_diagnose.diagnose_plan(_me(), ADV, PLAN_ID, T._data(), enrich=True)
        self.assertEqual(art["kind"], "plan")
        facts = _facts(art)
        self.assertIn("cost", facts)
        self.assertNotIn("hourly_count", facts)
        self.assertNotIn("mat_count", facts)
        lim = _limitations(art)
        self.assertIn("分时数据暂不可用", lim)
        self.assertIn("素材数据暂不可用", lim)

    def test_hourly_empty_falls_back_to_limit(self):
        with mock.patch.object(board, "plan_hourly", return_value={"ok": False}), \
                mock.patch.object(ai_diagnose, "_get_video",
                                  return_value=mock.MagicMock(materials=mock.MagicMock(
                                      return_value={"ok": False}))):
            art = ai_diagnose.diagnose_plan(_me(), ADV, PLAN_ID, T._data(), enrich=True)
        self.assertIn("未返回该日分时明细", _limitations(art))
        self.assertNotIn("hourly_count", _facts(art))

    def test_live_plan_fallback_from_daily_cache(self):
        data = T._data()
        data["plans"] = []
        data["accounts"] = []
        info = {"adv": ADV, "name": SECRET_PLAN,
                "days": {"2026-12-27": {"cost": 300.0, "gmv": 600.0, "net_gmv": 500.0}}}
        with mock.patch.object(board, "_live_plan_info", return_value=info), \
                mock.patch.object(board, "plan_hourly", return_value={"ok": False}), \
                mock.patch.object(ai_diagnose, "_get_video",
                                  return_value=mock.MagicMock(materials=mock.MagicMock(
                                      return_value={"ok": False}))):
            art = ai_diagnose.diagnose_plan(_me(), ADV, "9000000000000002", data)
        facts = _facts(art)
        self.assertEqual(facts["cost"]["display"], "¥300.00")
        self.assertEqual(facts["gmv"]["display"], "¥600.00")
        self.assertEqual(facts["net_gmv"]["display"], "¥500.00")
        self.assertEqual(facts["cost"]["value"], 300.0)
        self.assertEqual(facts["net_gmv"]["value"], 500.0)
        self.assertIn("当前计划诊断", art["display"]["title"])
        self.assertIn("该直播计划不在看板计划归档中", _limitations(art))
        blob = json.dumps(art, ensure_ascii=False)
        self.assertNotIn(SECRET_PLAN, blob)
        self.assertNotIn("9000000000000002", blob)

    def test_live_plan_fallback_not_used_without_cache(self):
        data = T._data()
        data["plans"] = []
        with mock.patch.object(board, "_live_plan_info", return_value=None):
            with self.assertRaises(ai_diagnose.DiagnoseError) as cm:
                ai_diagnose.diagnose_plan(_me(), ADV, "9000000000000002", data)
        self.assertEqual(cm.exception.code, "not_found")


# ---------------------------------------------------------------------------
# 3) 直播实时诊断（纯函数）
# ---------------------------------------------------------------------------
class LiveRoomDiagnoseTest(unittest.TestCase):
    def _art(self, screen=None, **kw):
        if screen is None:
            screen = _screen()
        return ai_diagnose.diagnose_room(
            _me(), ADV, ROOM_ID, day=ROOM_DAY, show_id=SHOW_ID, screen=screen, **kw)

    def test_room_artifact_shape_labels_and_facts(self):
        err = AssertionError("显式 screen 不应懒加载/读缓存")
        with mock.patch.object(ai_diagnose, "_get_live_room", side_effect=err), \
                mock.patch.object(ai_diagnose, "_get_board", side_effect=err):
            art = self._art()
        self.assertEqual(art["kind"], "account")
        self.assertEqual(art["schema"], "qc.ai.diagnosis/1")
        disp = art["display"]
        self.assertEqual(disp["kind_label"], "直播诊断")
        self.assertEqual(disp["scene"], "room")
        self.assertIn("当前直播间诊断", disp["title"])
        self.assertIn("本场直播", disp["subtitle"])
        for key in ("adv", "room_id", "day", "show_id"):
            self.assertEqual(art["subject"][key], {"adv": ADV, "room_id": ROOM_ID,
                                                    "day": ROOM_DAY, "show_id": SHOW_ID}[key])
            self.assertEqual(art["canonical"]["subject"][key],
                             {"adv": ADV, "room_id": ROOM_ID,
                              "day": ROOM_DAY, "show_id": SHOW_ID}[key])

        facts = _facts(art)
        self.assertEqual(facts["room_cost"]["display"], "¥500.00")
        self.assertEqual(facts["room_gmv"]["display"], "¥1,000.00")
        self.assertEqual(facts["room_orders"]["display"], "12 单")
        self.assertEqual(facts["room_roi"]["display"], "2.00")
        self.assertEqual(facts["room_watch"]["display"], "1200 人次")
        self.assertEqual(facts["flow_total"]["display"], "500 人次（付费 400 人次，自然 100 人次）")
        self.assertEqual(facts["flow_paid"]["display"], "付费 80.0%，自然 20.0%")
        self.assertEqual(facts["hourly_count"]["display"], "2 个小时有消耗")
        self.assertEqual(facts["hourly_peak"]["display"], "10:00 消耗 ¥300.00")
        self.assertIn("10:00（共 1 个）", facts["hourly_low"]["display"])
        self.assertEqual(facts["product_top"]["display"],
                         "商品一：消耗 ¥320.00，成交 ¥800.00，订单 10 单")
        self.assertEqual(facts["product_share"]["display"],
                         "有消耗商品 2 个，商品一占总消耗的 64.0%")
        self.assertEqual(facts["comments_count"]["display"], "56 条（账户评论接口口径，非实时直播弹幕）")
        self.assertEqual(facts["room_cost"]["group"], "core")

        rules = _rules(art)
        self.assertIn("room_roi_ok", rules)
        self.assertIn("room_flow_paid", rules)
        self.assertIn("room_hourly_low", rules)
        self.assertIn("room_product_ok", rules)
        self.assertIn("room_hourly_low", [f["rule"] for f in art["canonical"]["findings"] if f["level"] == "watch"])

        lim = _limitations(art)
        self.assertIn("本诊断仅基于本次读取的直播实时快照", lim)
        self.assertIn("评论数来自账户评论接口（非实时直播弹幕）", lim)
        self.assertIn("不构成投放承诺", lim)

    def test_room_privacy_no_names_or_ids_in_artifact_or_prompt(self):
        art = self._art()
        blob = json.dumps(art, ensure_ascii=False)
        prompt = "\n".join(m["content"] for m in ai_diagnose.build_messages(art))
        for secret in (SECRET_TITLE, SECRET_GOODS, SECRET_GOODS_2,
                       SECRET_COMMENT, "9001", "9002", "aweme_name"):
            self.assertNotIn(secret, blob)
            self.assertNotIn(secret, prompt)
        self.assertLessEqual(len(prompt), ai_diagnose.PROMPT_MAX_CHARS)
        # 静态合法叙事 fixture + 校验可通过
        nar = F.plan_narrative(art["canonical"]["tone_label"])
        ok, _, code = ai_diagnose.validate_narrative(art, json.dumps(nar, ensure_ascii=False))
        self.assertTrue(ok, code)

    def test_room_scope_denied_is_not_found_before_any_io(self):
        err = AssertionError("越权不应调用 screen")
        with mock.patch.object(ai_diagnose, "_get_live_room", side_effect=err):
            with self.assertRaises(ai_diagnose.DiagnoseError) as cm:
                ai_diagnose.diagnose_room(_me(scope=[OTHER_ADV]), ADV, ROOM_ID,
                                          day=ROOM_DAY, show_id=SHOW_ID)
        self.assertEqual(cm.exception.code, "not_found")
        # 子账号可见 ADV 时正常读取
        fake = mock.MagicMock()
        fake.screen.return_value = _screen()
        with mock.patch.object(ai_diagnose, "_get_live_room", return_value=fake):
            art = ai_diagnose.diagnose_room(_me(scope=[ADV]), ADV, ROOM_ID,
                                            day=ROOM_DAY, show_id=SHOW_ID)
        self.assertEqual(art["kind"], "account")
        fake.screen.assert_called_once_with(ADV, ROOM_ID, day=ROOM_DAY, show_id=SHOW_ID)

    def test_room_lazy_screen_failure_and_empty_data_raise_data_unavailable(self):
        err = AssertionError("screen 抛错时不应回显原始错误")
        fake = mock.MagicMock()
        fake.screen.side_effect = RuntimeError("SECRET upstream password")
        with mock.patch.object(ai_diagnose, "_get_live_room", return_value=fake):
            with self.assertRaises(ai_diagnose.DiagnoseError) as cm:
                ai_diagnose.diagnose_room(_me(), ADV, ROOM_ID, day=ROOM_DAY, show_id=SHOW_ID)
        self.assertEqual(cm.exception.code, "data_unavailable")
        self.assertNotIn("SECRET", cm.exception.message)
        with mock.patch.object(ai_diagnose, "_get_live_room", return_value=None):
            with self.assertRaises(ai_diagnose.DiagnoseError) as cm:
                ai_diagnose.diagnose_room(_me(), ADV, ROOM_ID)
        self.assertEqual(cm.exception.code, "data_unavailable")
        fake.screen.side_effect = None
        fake.screen.return_value = {}
        with mock.patch.object(ai_diagnose, "_get_live_room", return_value=fake):
            with self.assertRaises(ai_diagnose.DiagnoseError) as cm:
                ai_diagnose.diagnose_room(_me(), ADV, ROOM_ID)
        self.assertEqual(cm.exception.code, "data_unavailable")

    def test_room_invalid_room_or_day_is_not_found(self):
        for rid in (0, -1, "abc", None, True):
            with self.assertRaises(ai_diagnose.DiagnoseError) as cm:
                ai_diagnose.diagnose_room(_me(), ADV, rid, screen=_screen())
            self.assertEqual(cm.exception.code, "not_found", repr(rid))
        for day in ("2026/12/27", "2026-13-40", "2026-12-27 10:00:00"):
            with self.assertRaises(ai_diagnose.DiagnoseError) as cm:
                ai_diagnose.diagnose_room(_me(), ADV, ROOM_ID, day=day, screen=_screen())
            self.assertEqual(cm.exception.code, "not_found", day)

    def test_room_errors_are_sanitized(self):
        art = self._art(_screen(errors=["products：内部错误 SECRET_TOKEN", "hourly"],
                                products=[], hourly=[]))
        lim = _limitations(art)
        self.assertIn("直播大屏部分数据本次读取失败（商品明细、分时曲线）", lim)
        blob = json.dumps(art, ensure_ascii=False)
        self.assertNotIn("SECRET_TOKEN", blob)
        self.assertNotIn("内部错误", blob)
        facts = _facts(art)
        self.assertNotIn("product_top", facts)
        self.assertNotIn("hourly_count", facts)
        self.assertIn("本场商品明细暂无有效消耗记录", lim)
        self.assertIn("本场分时曲线暂无有效消耗记录", lim)

    def test_room_cf_uses_net_roi_and_basis_limit(self):
        screen = _screen(is_cf=True, cost={
            "cost": 500.0, "gmv": 1000.0, "orders": 12,
            "net_gmv": 700.0, "net_orders": 10, "net_roi": 1.4, "basis": "cf"})
        art = self._art(screen)
        facts = _facts(art)
        self.assertEqual(facts["room_roi"]["display"], "1.40")
        self.assertIn("room_roi_ok", _rules(art))
        self.assertIn("乘方场次成交与 ROI 采用乘方直播报表的净成交/净 ROI 口径", _limitations(art))

    def test_room_empty_screen_data_limits(self):
        screen = _screen(
            detail={"start_time": "2026-12-27 10:00:00"}, cost={}, real={},
            flow={}, products=[], hourly=[], comments={"ok": False}, at="")
        art = self._art(screen)
        facts = _facts(art)
        self.assertNotIn("room_cost", facts)
        self.assertNotIn("room_roi", facts)
        self.assertEqual(facts["comments_count"]["display"], "暂未取到")
        lim = _limitations(art)
        self.assertIn("本场消耗与成交数据暂未返回", lim)
        self.assertIn("本场流量来源拆分暂未返回", lim)
        self.assertIn("本场分时曲线暂无有效消耗记录", lim)
        self.assertIn("本场商品明细暂无有效消耗记录", lim)
        self.assertIn("评论数本次暂未取到", lim)

    def test_room_window_fallbacks(self):
        # 无 day 时用明细开始时间，无 start 时用 day
        art = self._art(_screen(detail={"start_time": "2026-12-26 20:00:00"}))
        self.assertIn("本场直播（2026-12-26 20:00:00 起）", art["display"]["subtitle"])
        art2 = ai_diagnose.diagnose_room(_me(), ADV, ROOM_ID, day=ROOM_DAY,
                                         screen=_screen(detail={}))
        self.assertIn("直播日 2026-12-27", art2["display"]["subtitle"])
        art3 = ai_diagnose.diagnose_room(_me(), ADV, ROOM_ID, screen=_screen(detail={}))
        self.assertIn("直播日 ", art3["display"]["subtitle"])

    def test_room_record_roundtrip_public_record_exposes_chat_and_labels(self):
        art = self._art()
        rec = ai_core.new_record("primary", "account", art,
                                 subject={"adv": ADV, "room_id": ROOM_ID, "day": ROOM_DAY,
                                          "show_id": SHOW_ID})
        pub = ai_core.public_record(rec)
        self.assertEqual(pub["kind"], "account")
        self.assertEqual(pub["subject"]["room_id"], ROOM_ID)
        self.assertEqual(pub["artifact"]["display"]["kind_label"], "直播诊断")
        self.assertEqual(pub["ai"]["chat"], [])
        self.assertNotIn("uid", pub)


# ---------------------------------------------------------------------------
# 4) 追问纯函数与旧记录兼容
# ---------------------------------------------------------------------------
class FollowupPureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.art = ai_diagnose.diagnose_plan(_me(), ADV, PLAN_ID, T._data())
        cls.rec = _record(cls.art)

    def test_build_followup_messages_shape_and_history(self):
        chat = [{"role": "user", "content": "上一问"},
                {"role": "assistant", "content": "上一答"}]
        msgs = ai_diagnose.build_followup_messages(self.rec, "净 ROI 怎么样？", chat=chat)
        self.assertEqual([m["role"] for m in msgs], ["system", "user", "assistant", "user"])
        self.assertIn("追问助手", msgs[0]["content"])
        self.assertIn("纯文本", msgs[0]["content"])
        system, user = msgs[0]["content"], msgs[-1]["content"]
        self.assertLessEqual(len(system) + len(user), ai_diagnose.PROMPT_MAX_CHARS)
        payload = json.loads(user)
        for k in ("kind", "subject", "facts", "findings", "limitations",
                  "narrative", "chat", "question"):
            self.assertIn(k, payload)
        self.assertEqual(payload["kind"], "plan")
        self.assertEqual(payload["question"], "净 ROI 怎么样？")
        self.assertEqual(payload["chat"], chat)
        self.assertNotIn("evidence", user)
        self.assertNotIn("required_evidence_ids", user)
        self.assertEqual(payload["narrative"]["observations"],
                         F.plan_narrative(self.art["canonical"]["tone_label"])["observations"])
        self.assertTrue(all(isinstance(s, str) for s in payload["narrative"]["observations"]))
        blob = json.dumps(payload, ensure_ascii=False)
        for secret in (SECRET_PLAN, SECRET_ACCOUNT):
            self.assertNotIn(secret, blob)

    def test_followup_history_keeps_last_12_and_fits_prompt(self):
        chat = []
        for i in range(20):
            role = "user" if i % 2 == 0 else "assistant"
            chat.append({"role": role, "content": ("历史第%d条 " % i) + ("问" * 280)})
        msgs = ai_diagnose.build_followup_messages(self.rec, "继续说说？", chat=chat)
        system, user = msgs[0]["content"], msgs[-1]["content"]
        self.assertLessEqual(len(system) + len(user), ai_diagnose.PROMPT_MAX_CHARS)
        payload = json.loads(user)
        self.assertLessEqual(len(payload["chat"]), 12)
        self.assertEqual(payload["chat"], chat[-12:])

    def test_followup_history_from_record_chat_and_invalid_entries_dropped(self):
        raw_chat = [
            {"role": "system", "content": "x"},
            {"role": "user", "content": "  "},
            {"role": "user", "content": "有效提问"},
            {"role": "assistant", "content": "有效回答"},
            "not-a-dict",
        ]
        rec = copy.deepcopy(self.rec)
        rec["ai"]["chat"] = raw_chat
        msgs = ai_diagnose.build_followup_messages(rec, "再问")
        payload = json.loads(msgs[-1]["content"])
        self.assertEqual(payload["chat"], [
            {"role": "user", "content": "有效提问"},
            {"role": "assistant", "content": "有效回答"},
        ])

    def test_validate_followup_accepts_safe_and_question_or_history_numbers(self):
        ok, text, code = ai_diagnose.validate_followup(self.rec, SAFE_REPLY, question="净 ROI 怎么样？")
        self.assertTrue(ok, code)
        self.assertEqual(code, "ok")
        self.assertEqual(text, SAFE_REPLY)

        q = "如果消耗到 800 元，净 ROI 会到多少？"
        reply = "若消耗到 800 元，当前快照并未提供该情景的成交数据；建议先按现有 2.40 的净 ROI 人工复核。"
        ok, _, code = ai_diagnose.validate_followup(self.rec, reply, question=q)
        self.assertTrue(ok, code)

        hist = [{"role": "user", "content": "我的预算大概 650 元"},
                {"role": "assistant", "content": "收到"}]
        reply2 = "按你提到的 650 元预算，当前快照里计划净 ROI 为 2.40，建议先小步核对再决定。"
        ok, _, code = ai_diagnose.validate_followup(
            self.rec, reply2, question="那预算怎么安排？", chat=hist)
        self.assertTrue(ok, code)

    def test_validate_followup_rejects_bad_cases(self):
        cases = [
            ("净 ROI 会到 9.99。", "", None, "unsupported_claim"),
            ("结合 E1 看，计划净 ROI 为 2.40。", "", None, "bad_evidence"),
            ("按 F2 所说，净 ROI 为 2.40。", "", None, "bad_evidence"),
            ("这个计划保证盈利，净 ROI 为 2.40。", "", None, "banned_phrase"),
            ('{"answer":"净 ROI 为 2.40"}', "", None, "schema"),
            ("```text\n净 ROI 为 2.40\n```", "", None, "schema"),
            ("", "", None, "schema"),
            ("a", "", None, "schema"),
            ("净" * 1201, "", None, "schema"),
        ]
        for raw, q, chat, expect in cases:
            ok, text, code = ai_diagnose.validate_followup(self.rec, raw, question=q, chat=chat)
            self.assertFalse(ok, raw[:30])
            self.assertIsNone(text)
            self.assertEqual(code, expect, raw[:30])

    def test_build_followup_messages_invalid_inputs_raise(self):
        with self.assertRaises(ValueError):
            ai_diagnose.build_followup_messages({"kind": "liuyao", "artifact": {}}, "问")
        with self.assertRaises(ValueError):
            ai_diagnose.build_followup_messages(self.rec, "   ")

    def test_old_record_with_object_observations_and_no_chat(self):
        old_nar = {
            "summary": self.rec["ai"]["narrative"]["summary"],
            "observations": [{"text": s, "evidence": ["E1", "F1"]}
                             for s in self.rec["ai"]["narrative"]["observations"]],
            "next_steps": list(self.rec["ai"]["narrative"]["next_steps"]),
            "caveat": self.rec["ai"]["narrative"]["caveat"],
        }
        rec = _record(self.art, narrative=old_nar)
        rec["ai"].pop("chat", None)
        # public_record 对旧记录补 chat=[]
        pub = ai_core.public_record(rec)
        self.assertEqual(pub["ai"]["chat"], [])
        self.assertNotIn("raw_text", pub["ai"])
        # display.evidence 旧字段保留在记录里（前端不再渲染），不被破坏
        msgs = ai_diagnose.build_followup_messages(rec, "净 ROI 怎么样？")
        payload = json.loads(msgs[-1]["content"])
        self.assertTrue(all(isinstance(s, str) for s in payload["narrative"]["observations"]))
        self.assertEqual(payload["narrative"]["observations"],
                         [o["text"] for o in old_nar["observations"]])
        self.assertEqual(payload["chat"], [])
        self.assertEqual([m["role"] for m in msgs], ["system", "user"])
        ok, text, code = ai_diagnose.validate_followup(rec, SAFE_REPLY, question="净 ROI 怎么样？")
        self.assertTrue(ok, code)

    def test_followup_narrative_uses_record_narrative_not_artifact_tone(self):
        alt = copy.deepcopy(self.rec["ai"]["narrative"])
        alt["summary"] = "这是原 AI 诊断的摘要，净 ROI 为 2.40。"
        rec = copy.deepcopy(self.rec)
        rec["ai"]["narrative"] = alt
        msgs = ai_diagnose.build_followup_messages(rec, "解释一下")
        payload = json.loads(msgs[-1]["content"])
        self.assertEqual(payload["narrative"]["summary"], alt["summary"])


# ---------------------------------------------------------------------------
# 5) HTTP：计划解读入口（enrich=True 与直播计划回退）
# ---------------------------------------------------------------------------
class InterpretEnrichHttpTest(T._HttpBase):
    def test_plan_interpret_passes_enrich_and_uses_hourly_materials(self):
        self._configure(enabled=("plan",))
        video_mod = mock.MagicMock()
        video_mod.materials.return_value = _mats()
        calls = []
        with mock.patch.object(board, "plan_hourly",
                               return_value={"ok": True, "hours": _hours()}) as ph, \
                mock.patch.object(ai_diagnose, "_get_video", return_value=video_mod), \
                mock.patch.object(board, "_plan_product_kind", return_value="live"), \
                mock.patch.object(ai_core, "invoke_model",
                                  side_effect=self._fake_invoke(calls=calls)):
            rec = self._ok(self._interpret(
                {"module": "plan", "target": {"adv": ADV, "ad_id": PLAN_ID}}))["record"]
        ph.assert_called_once_with(int(PLAN_ID), "2026-12-27", adv_hint=str(ADV))
        video_mod.materials.assert_called_once_with(
            ADV, int(PLAN_ID), start_date="2026-12-27", end_date="2026-12-27", product_plan="live")
        self.assertEqual(len(calls), 1)
        prompt = "\n".join(m["content"] for m in calls[0]["messages"])
        self.assertIn("分时消耗峰值", prompt)
        self.assertIn("消耗最高素材", prompt)
        self.assertIn("10:00 消耗 ¥200.00", prompt)
        self.assertLessEqual(len(prompt), ai_diagnose.PROMPT_MAX_CHARS)
        facts = _facts(rec["artifact"])
        self.assertIn("hourly_count", facts)
        self.assertIn("mat_count", facts)
        self.assertEqual(facts["mat_top"]["display"], SAFE_MATERIAL)
        self.assertIn("plan_hourly_low", _rules(rec["artifact"]))
        self.assertIn("plan_mat_low_roi", _rules(rec["artifact"]))
        self.assertEqual(rec["ai_status"], "ok")
        self.assertNotIn("机密素材甲", json.dumps(rec, ensure_ascii=False))

    def test_plan_interpret_falls_back_to_live_plan_cache(self):
        self._configure(enabled=("plan",))
        data = copy.deepcopy(board.CACHE["data"])
        data["plans"] = []
        info = {"adv": ADV, "name": SECRET_PLAN,
                "days": {"2026-12-27": {"cost": 300.0, "gmv": 600.0, "net_gmv": 500.0}}}
        with mock.patch.dict(board.CACHE, {"data": data}), \
                mock.patch.object(board, "_live_plan_info", return_value=info), \
                mock.patch.object(ai_core, "invoke_model",
                                  side_effect=self._fake_invoke()):
            rec = self._ok(self._interpret(
                {"module": "plan", "target": {"adv": ADV, "ad_id": "9000000000000002"}}))["record"]
        facts = _facts(rec["artifact"])
        self.assertEqual(facts["cost"]["display"], "¥300.00")
        self.assertEqual(facts["gmv"]["display"], "¥600.00")
        self.assertEqual(facts["net_gmv"]["display"], "¥500.00")
        self.assertIn("当前计划诊断", rec["artifact"]["display"]["title"])
        self.assertIn("该直播计划不在看板计划归档中", _limitations(rec["artifact"]))
        self.assertEqual(int(rec["subject"]["ad_id"]), 9000000000000002)
        self.assertNotIn(SECRET_PLAN, json.dumps(rec["artifact"], ensure_ascii=False))
        self.assertEqual(rec["ai_status"], "ok")

    def test_plan_interpret_unknown_plan_still_404(self):
        self._configure(enabled=("plan",))
        err = AssertionError("未知计划不应调用模型")
        with mock.patch.object(board, "_live_plan_info", return_value=None), \
                mock.patch.object(ai_core, "invoke_model", side_effect=err):
            r = self._interpret({"module": "plan", "target": {"adv": ADV, "ad_id": "9000000000000002"}})
        self._err(r, 404, "not_found")


# ---------------------------------------------------------------------------
# 6) HTTP：直播实时诊断
# ---------------------------------------------------------------------------
class RoomHttpTest(T._HttpBase):
    def setUp(self):
        super().setUp()
        # 只开 plan 模块：account/room 记录仅落本地规则，不调用模型
        self._configure(enabled=("plan",))

    def test_room_interpret_creates_account_record_and_labels(self):
        fake = mock.MagicMock()
        fake.screen.return_value = _screen()
        body = {"module": "account", "target": {
            "adv": ADV, "room_id": str(ROOM_ID), "day": ROOM_DAY,
            "show_id": SHOW_ID, "ctx_name": "  " + SECRET_TITLE + "  "}}
        with mock.patch.object(ai_diagnose, "_get_live_room", return_value=fake):
            j = self._ok(self._interpret(body))
        fake.screen.assert_called_once_with(ADV, ROOM_ID, day=ROOM_DAY, show_id=SHOW_ID)
        rec = j["record"]
        self.assertTrue(j["ok"])
        self.assertEqual(j["record_id"], rec["id"])
        self.assertEqual(rec["kind"], "account")
        self.assertEqual(j["ai_status"], "off")
        self.assertEqual(rec["ai"]["chat"], [])
        self.assertEqual(rec["subject"], {"adv": ADV, "room_id": ROOM_ID, "day": ROOM_DAY,
                                          "show_id": SHOW_ID, "ctx_name": SECRET_TITLE})
        self.assertEqual(rec["artifact"]["display"]["kind_label"], "直播诊断")
        self.assertEqual(rec["artifact"]["display"]["scene"], "room")
        self.assertEqual(rec["artifact"]["subject"]["room_id"], ROOM_ID)
        self.assertEqual(rec["artifact"]["canonical"]["subject"]["room_id"], ROOM_ID)
        self.assertEqual(rec["artifact"]["subject"]["show_id"], SHOW_ID)
        # artifact 与提示词不泄露标题/商品名/评论正文
        art_blob = json.dumps(rec["artifact"], ensure_ascii=False)
        prompt = "\n".join(m["content"] for m in ai_diagnose.build_messages(rec))
        for secret in (SECRET_TITLE, SECRET_GOODS, SECRET_GOODS_2, SECRET_COMMENT):
            self.assertNotIn(secret, art_blob)
            self.assertNotIn(secret, prompt)
        # 历史详情返回公共记录（带 room 字段、chat、kind_label）
        d = self._ok(self._get("/api/ai/history/" + rec["id"], cookie=self.primary))
        href = d["record"]
        self.assertEqual(href["kind"], "account")
        self.assertEqual(href["subject"]["room_id"], ROOM_ID)
        self.assertEqual(href["artifact"]["display"]["kind_label"], "直播诊断")
        self.assertEqual(href["ai"]["chat"], [])
        self.assertNotIn("raw_text", href["ai"])
        self.assertNotIn("uid", href)

    def test_room_scope_and_parameter_errors(self):
        fake = mock.MagicMock()
        fake.screen.return_value = _screen()
        # 子账号不可见 OTHER_ADV：404，不调用 screen / 不建记录
        with mock.patch.object(ai_diagnose, "_get_live_room", return_value=fake):
            r = self._post("/api/ai/interpret", {"module": "account", "target": {
                "adv": OTHER_ADV, "room_id": ROOM_ID}}, cookie=self.sub)
        self._err(r, 404, "not_found")
        fake.screen.assert_not_called()
        self.assertEqual(self._history()["total"], 0)

        # 子账号可见 ADV：允许
        with mock.patch.object(ai_diagnose, "_get_live_room", return_value=fake):
            j = self._ok(self._post("/api/ai/interpret", {"module": "account", "target": {
                "adv": ADV, "room_id": ROOM_ID}}, cookie=self.sub))
        self.assertEqual(j["record"]["kind"], "account")
        fake.screen.assert_called_once_with(ADV, ROOM_ID, day="", show_id="")

        # 参数校验
        for target, expect_code in (
            ({"adv": ADV, "room_id": "abc"}, "bad_request"),
            ({"adv": ADV, "room_id": ROOM_ID, "day": "2026/12/27"}, "bad_request"),
            ({"adv": ADV, "room_id": ROOM_ID, "show_id": "abc"}, "bad_request"),
            ({"adv": ADV, "room_id": ROOM_ID, "ctx_name": 123}, "bad_request"),
            ({"adv": ADV, "room_id": ROOM_ID, "foo": 1}, "unexpected_field"),
        ):
            with mock.patch.object(ai_diagnose, "_get_live_room", return_value=fake):
                r = self._post("/api/ai/interpret", {"module": "account", "target": target},
                               cookie=self.primary)
            self._err(r, 400, expect_code)

    def test_room_live_failure_returns_409_and_no_record(self):
        fake = mock.MagicMock()
        fake.screen.side_effect = RuntimeError("SECRET upstream password")
        with mock.patch.object(ai_diagnose, "_get_live_room", return_value=fake):
            r = self._post("/api/ai/interpret", {"module": "account", "target": {
                "adv": ADV, "room_id": ROOM_ID, "day": ROOM_DAY}}, cookie=self.primary)
        e = self._err(r, 409, "data_unavailable")
        self.assertIn("直播数据暂时读取失败", e["error"]["message"])
        self.assertNotIn("SECRET", r.text)
        self.assertEqual(self._history()["total"], 0)

        fake.screen.side_effect = None
        fake.screen.return_value = {}
        with mock.patch.object(ai_diagnose, "_get_live_room", return_value=fake):
            r = self._post("/api/ai/interpret", {"module": "account", "target": {
                "adv": ADV, "room_id": ROOM_ID}}, cookie=self.primary)
        self._err(r, 409, "data_unavailable")
        self.assertEqual(self._history()["total"], 0)

    def test_room_errors_are_shown_as_labels_not_raw_text(self):
        screen = _screen(errors=["products：内部错误 SECRET_TOKEN", "hourly"], products=[], hourly=[])
        fake = mock.MagicMock()
        fake.screen.return_value = screen
        with mock.patch.object(ai_diagnose, "_get_live_room", return_value=fake):
            rec = self._ok(self._interpret({"module": "account", "target": {
                "adv": ADV, "room_id": ROOM_ID, "day": ROOM_DAY}}))["record"]
        lim = _limitations(rec["artifact"])
        self.assertIn("直播大屏部分数据本次读取失败（商品明细、分时曲线）", lim)
        blob = json.dumps(rec, ensure_ascii=False)
        self.assertNotIn("SECRET_TOKEN", blob)
        self.assertNotIn("内部错误", blob)

    def test_room_ai_record_followup_works_and_keeps_context(self):
        self._configure(enabled=("plan", "account"))
        fake = mock.MagicMock()
        fake.screen.return_value = _screen()
        calls = []
        reply = "当前快照本场消耗 500 元、成交 1000 元，ROI 为 2.00；建议先复盘高产出时段和商品。"
        nar = {
            "summary": "当前整体偏有利：本场消耗 500 元、成交 1000 元，ROI 约 2.00，投放已有产出。",
            "observations": ["本场流量以付费为主（付费占 80.0%），建议关注自然流量承接与付费投放的边际效率。"],
            "next_steps": ["先回看分时与商品表现，优先复盘产出较好的时段和商品。"],
            "caveat": "本结论由模型基于本次直播快照生成，仅供复盘参考，不构成投放承诺。",
        }

        def fake_invoke(uid, source_uid, module, cfg, messages):
            calls.append({"uid": uid, "source_uid": source_uid, "module": module,
                          "config": cfg, "messages": messages})
            body = reply if "追问助手" in messages[0]["content"] else json.dumps(nar, ensure_ascii=False)
            return {"text": body, "attempts": 1, "latency_ms": 5,
                    "usage": {"prompt_tokens": 11, "completion_tokens": 22, "total_tokens": 33}}

        with mock.patch.object(ai_diagnose, "_get_live_room", return_value=fake), \
                mock.patch.object(ai_core, "invoke_model", side_effect=fake_invoke):
            j = self._ok(self._interpret({"module": "account", "target": {
                "adv": ADV, "room_id": ROOM_ID, "day": ROOM_DAY}}))
            rec = j["record"]
            self.assertEqual(j["ai_status"], "ok")
            self.assertEqual(rec["ai"]["source"], "own")
            self.assertEqual(rec["ai"]["narrative"]["summary"], nar["summary"])
            jj = self._ok(self._post("/api/ai/followup",
                                     {"record_id": rec["id"], "message": "本场 ROI 怎么样？"},
                                     cookie=self.primary))
        self.assertEqual(jj["reply"], reply)
        self.assertEqual(jj["chat"], [{"role": "user", "content": "本场 ROI 怎么样？"},
                                     {"role": "assistant", "content": reply}])
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["module"], "account")
        self.assertEqual(calls[1]["module"], "account")
        self.assertEqual(calls[1]["config"]["max_output_tokens"], ai_core.MAX_OUTPUT_TOKENS)
        payload = json.loads(calls[1]["messages"][-1]["content"])
        self.assertEqual(payload["kind"], "account")
        self.assertEqual(payload["subject"], "当前直播间")
        self.assertEqual(payload["window"], "本场直播（2026-12-27 10:00:00 至 2026-12-27 12:00:00）")
        self.assertEqual(payload["narrative"]["summary"], nar["summary"])
        self.assertNotIn("evidence", calls[1]["messages"][-1]["content"])
        blob = json.dumps(payload, ensure_ascii=False)
        for secret in (SECRET_TITLE, SECRET_GOODS, SECRET_GOODS_2, SECRET_COMMENT):
            self.assertNotIn(secret, blob)
        d = self._ok(self._get("/api/ai/history/" + rec["id"], cookie=self.primary))
        self.assertEqual(d["record"]["ai"]["chat"], jj["chat"])
        self.assertEqual(d["record"]["artifact"]["display"]["kind_label"], "直播诊断")

    def test_room_record_without_ai_cannot_followup(self):
        fake = mock.MagicMock()
        fake.screen.return_value = _screen()
        with mock.patch.object(ai_diagnose, "_get_live_room", return_value=fake):
            rec = self._ok(self._interpret({"module": "account", "target": {
                "adv": ADV, "room_id": ROOM_ID, "day": ROOM_DAY}}))["record"]
        err = AssertionError("未就绪记录不应调用模型")
        with mock.patch.object(ai_core, "invoke_model", side_effect=err):
            r = self._post("/api/ai/followup", {"record_id": rec["id"], "message": "ROI 怎么样？"},
                           cookie=self.primary)
        e = self._err(r, 409, "ai_not_ready")
        self.assertIn("请先生成一次 AI 诊断再追问", e["error"]["message"])


# ---------------------------------------------------------------------------
# 7) HTTP：追问
# ---------------------------------------------------------------------------
class FollowupHttpTest(T._HttpBase):
    def setUp(self):
        super().setUp()
        self._configure(enabled=("plan", "account"))

    def _plan_record(self, text=None):
        with mock.patch.object(ai_core, "invoke_model",
                               side_effect=self._fake_invoke(text=text)):
            return self._ok(self._interpret(
                {"module": "plan", "target": {"adv": ADV, "ad_id": PLAN_ID}}))["record"]

    def _followup(self, rid, message, text=SAFE_REPLY, cookie=None, calls=None):
        with mock.patch.object(ai_core, "invoke_model",
                               side_effect=self._fake_invoke(text=text, calls=calls)):
            return self._post("/api/ai/followup", {"record_id": rid, "message": message},
                              cookie=cookie or self.primary)

    def test_followup_success_response_and_public_history(self):
        rec = self._plan_record()
        calls = []
        q = "这个计划的净 ROI 是怎么来的？"
        r = self._followup(rec["id"], q, calls=calls)
        j = self._ok(r)
        self.assertTrue(j["ok"])
        self.assertEqual(j["record_id"], rec["id"])
        self.assertEqual(j["reply"], SAFE_REPLY)
        self.assertEqual(j["chat"], [{"role": "user", "content": q},
                                     {"role": "assistant", "content": SAFE_REPLY}])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["uid"], "primary")
        self.assertEqual(calls[0]["module"], "plan")
        self.assertEqual(calls[0]["config"]["max_output_tokens"], ai_core.MAX_OUTPUT_TOKENS)
        self.assertIn("追问助手", calls[0]["messages"][0]["content"])
        self.assertNotIn("evidence", calls[0]["messages"][0]["content"])
        # 提示词不泄露真实名称
        joined = "\n".join(m["content"] for m in calls[0]["messages"])
        for secret in (SECRET_PLAN, SECRET_ACCOUNT):
            self.assertNotIn(secret, joined)

        # 历史详情/卡片：公开 ai.chat，不暴露 raw_text / uid
        d = self._ok(self._get("/api/ai/history/" + rec["id"], cookie=self.primary))
        self.assertEqual(d["record"]["ai"]["chat"], j["chat"])
        self.assertNotIn("raw_text", d["record"]["ai"])
        self.assertNotIn("uid", d["record"])
        card = self._ok(self._get("/api/ai/history/" + rec["id"] + "/card", cookie=self.primary))["card"]
        self.assertEqual(card["record_id"], rec["id"])

    def test_followup_multi_turn_keeps_last_12(self):
        rec = self._plan_record()
        j = None
        with mock.patch.object(ai_core, "invoke_model",
                               side_effect=self._fake_invoke(text=SAFE_REPLY)):
            for i in range(1, 8):
                q = "第%d轮追问：净 ROI 怎么样？" % i
                j = self._ok(self._post("/api/ai/followup",
                                        {"record_id": rec["id"], "message": q},
                                        cookie=self.primary))
        self.assertEqual(len(j["chat"]), 12)
        self.assertEqual(j["chat"][0], {"role": "user", "content": "第2轮追问：净 ROI 怎么样？"})
        self.assertEqual(j["chat"][1]["role"], "assistant")
        self.assertEqual(j["chat"][-2], {"role": "user", "content": "第7轮追问：净 ROI 怎么样？"})
        self.assertEqual(j["chat"][-1], {"role": "assistant", "content": SAFE_REPLY})
        d = self._ok(self._get("/api/ai/history/" + rec["id"], cookie=self.primary))
        self.assertEqual(d["record"]["ai"]["chat"], j["chat"])

    def test_followup_question_numbers_allowed_and_rule_violations_rejected(self):
        rec = self._plan_record()
        q = "如果消耗到 800 元，净 ROI 会到多少？"
        safe = "若消耗到 800 元，当前快照并未提供该情景的成交数据；建议先按现有 2.40 的净 ROI 人工复核。"
        j = self._ok(self._followup(rec["id"], q, text=safe))
        self.assertEqual(j["chat"][1]["content"], safe)
        good_chat = j["chat"]

        # 编造快照外数字 → 502 unsupported_claim，chat 不落盘
        r = self._followup(rec["id"], "再算一下", text="按此推算净 ROI 会到 9.99。")
        e = self._err(r, 502, "unsupported_claim")
        self.assertIn("快照外的数字", e["error"]["message"])
        self.assertEqual(self._ok(self._get("/api/ai/history/" + rec["id"], cookie=self.primary))["record"]["ai"]["chat"],
                         good_chat)

        # 证据编号 → 502 bad_evidence
        r = self._followup(rec["id"], "再说一次", text="结合 E1 看，计划净 ROI 为 2.40。")
        e = self._err(r, 502, "bad_evidence")
        self.assertIn("证据编号", e["error"]["message"])

        # 承诺/绝对化 → 502 banned_phrase
        r = self._followup(rec["id"], "能保证吗", text="这个计划保证盈利，净 ROI 为 2.40。")
        e = self._err(r, 502, "banned_phrase")
        self.assertIn("绝对化或承诺性表述", e["error"]["message"])

        # JSON/代码块 → 502 schema
        r = self._followup(rec["id"], "输出 JSON", text='{"answer": "净 ROI 为 2.40"}')
        self._err(r, 502, "schema")
        r = self._followup(rec["id"], "再输出", text="```text\n净 ROI 为 2.40\n```")
        self._err(r, 502, "schema")
        self.assertEqual(self._ok(self._get("/api/ai/history/" + rec["id"], cookie=self.primary))["record"]["ai"]["chat"],
                         good_chat)

    def test_followup_request_validation_and_auth(self):
        rec = self._plan_record()
        # 缺/空/超长 message
        self._err(self._post("/api/ai/followup", {"record_id": rec["id"]},
                             cookie=self.primary), 400, "bad_request")
        self._err(self._post("/api/ai/followup", {"record_id": rec["id"], "message": "   "},
                             cookie=self.primary), 400, "bad_request")
        self._err(self._post("/api/ai/followup", {"record_id": rec["id"], "message": "问" * 401},
                             cookie=self.primary), 400, "bad_request")
        self._err(self._post("/api/ai/followup", {"record_id": rec["id"], "message": 123},
                             cookie=self.primary), 400, "bad_request")
        self._err(self._post("/api/ai/followup", {},
                             cookie=self.primary), 400, "bad_request")
        self._err(self._post("/api/ai/followup",
                             {"record_id": rec["id"], "message": "问", "extra": 1},
                             cookie=self.primary), 400, "unexpected_field")
        # 记录编号格式/不存在/别人的记录
        self._err(self._post("/api/ai/followup", {"record_id": "not-an-id", "message": "问"},
                             cookie=self.primary), 404, "not_found")
        self._err(self._post("/api/ai/followup",
                             {"record_id": "0123456789abcdef01234567", "message": "问"},
                             cookie=self.primary), 404, "not_found")
        self._err(self._post("/api/ai/followup", {"record_id": rec["id"], "message": "问"},
                             cookie=self.sub), 404, "not_found")
        # 未登录 / CSRF
        self._err(self._req("POST", "/api/ai/followup",
                            {"record_id": rec["id"], "message": "问"}),
                  401, "unauthorized")
        self._err(self._post("/api/ai/followup", {"record_id": rec["id"], "message": "问"},
                             cookie=self.primary, csrf=False), 403, "csrf_failed")

    def test_followup_whitespace_normalized_and_saved_as_user_message(self):
        rec = self._plan_record()
        q = "这个计划的\u3000净 ROI\n 怎么样？"
        j = self._ok(self._followup(rec["id"], q))
        self.assertEqual(j["chat"][0]["content"], "这个计划的 净 ROI 怎么样？")

    def test_followup_not_ready_for_rejected_local_fallback_and_off(self):
        # 模块关闭 → off 记录
        self._configure(enabled=())
        rec_off = self._plan_record()
        d = self._ok(self._get("/api/ai/history/" + rec_off["id"], cookie=self.primary))
        self.assertEqual(d["ai_status"], "off")
        r = self._followup(rec_off["id"], "净 ROI 怎么样？")
        self._err(r, 409, "ai_not_ready")

        # 模型输出被校验拒绝 → rejected（R16：narrative=None，不可追问）
        self._configure(enabled=("plan",))
        rec_rej = self._plan_record(text='{"broken": true}')
        self.assertEqual(rec_rej["ai_status"], "rejected")
        self.assertIsNone(rec_rej["ai"]["narrative"])
        r = self._followup(rec_rej["id"], "净 ROI 怎么样？")
        self._err(r, 409, "ai_not_ready")

        # 未配置 Key → failed（R16：不再生成本地规则叙事，不可追问）
        self._ok(self._settings_post({"clear_key": True}))
        rec_local = self._plan_record()
        self.assertEqual(rec_local["ai_status"], "failed")
        self.assertIsNone(rec_local["ai"]["narrative"])
        self.assertIn("未生成解读", rec_local["ai"]["message"])
        r = self._followup(rec_local["id"], "净 ROI 怎么样？")
        self._err(r, 409, "ai_not_ready")

    def test_followup_module_disabled_does_not_call_model(self):
        rec = self._plan_record()
        self._configure(enabled=("account",))  # 关闭 plan 模块
        err = AssertionError("模块关闭时不应调用模型")
        with mock.patch.object(ai_core, "invoke_model", side_effect=err):
            r = self._post("/api/ai/followup", {"record_id": rec["id"], "message": "净 ROI 怎么样？"},
                           cookie=self.primary)
        e = self._err(r, 409, "module_disabled")
        self.assertIn("当前 AI 模块未开启", e["error"]["message"])

    def test_followup_retries_once_on_truncated(self):
        rec = self._plan_record()
        truncated = ai_core.AIError("truncated")
        truncated.attempted = True
        calls = []
        res = {"text": SAFE_REPLY, "attempts": 1, "latency_ms": 12,
               "usage": {"prompt_tokens": 5, "completion_tokens": 6, "total_tokens": 11}}

        def fake(uid, source_uid, module, cfg, messages):
            calls.append(dict(cfg))
            if len(calls) == 1:
                raise truncated
            return res

        with mock.patch.object(ai_core, "invoke_model", side_effect=fake):
            j = self._ok(self._post("/api/ai/followup",
                                    {"record_id": rec["id"], "message": "净 ROI 怎么样？"},
                                    cookie=self.primary))
        self.assertEqual(j["reply"], SAFE_REPLY)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["max_output_tokens"], ai_core.MAX_OUTPUT_TOKENS)
        self.assertEqual(calls[1]["max_output_tokens"], ai_core.MAX_OUTPUT_TOKENS)

    def test_followup_two_truncations_returns_502_truncated(self):
        rec = self._plan_record()

        def fake(uid, source_uid, module, cfg, messages):
            e = ai_core.AIError("truncated")
            e.attempted = True
            raise e

        with mock.patch.object(ai_core, "invoke_model", side_effect=fake):
            r = self._post("/api/ai/followup",
                           {"record_id": rec["id"], "message": "净 ROI 怎么样？"},
                           cookie=self.primary)
        e = self._err(r, 502, "truncated")
        self.assertIn("没有完整返回", e["error"]["message"])
        self.assertIn("未生成解读", e["error"]["message"])
        self.assertNotIn("本地规则", e["error"]["message"])
        self.assertNotIn("4096", e["error"]["message"])
        self.assertEqual(self._ok(self._get("/api/ai/history/" + rec["id"], cookie=self.primary))["record"]["ai"].get("chat", []),
                         [])

    def test_followup_upstream_errors_map_to_safe_codes(self):
        rec = self._plan_record()
        cases = [
            ("quota_exceeded", 429, "quota_exceeded"),
            ("rate_limited", 429, "rate_limited"),
            ("token_limit_exceeded", 429, "token_limit_exceeded"),
            ("not_configured", 409, "not_configured"),
            ("model_error", 502, "model_error"),
        ]
        for code, status, expect in cases:
            with mock.patch.object(ai_core, "invoke_model",
                                   side_effect=self._fake_invoke(raises=ai_core.AIError(code))):
                r = self._post("/api/ai/followup",
                               {"record_id": rec["id"], "message": "净 ROI 怎么样？"},
                               cookie=self.primary)
            e = self._err(r, status, expect)
            self.assertTrue(e["error"]["message"])
            self.assertNotIn("sk-", r.text)

    def test_followup_own_key_is_unlimited_and_usage_recorded_once(self):
        self._configure(enabled=("plan",), extra={"daily_call_limit": 1})
        chat_calls = []

        def fake_chat(config, messages, max_tokens=None, timeout=None, temperature=0.2):
            chat_calls.append({"config": dict(config), "messages": messages})
            if "追问助手" in messages[0]["content"]:
                return {"text": SAFE_REPLY, "attempts": 1, "latency_ms": 7,
                        "usage": {"prompt_tokens": 123, "completion_tokens": 45,
                                  "total_tokens": 168}}
            return {"text": T._good_text_for("primary", "plan"), "attempts": 1,
                    "latency_ms": 5,
                    "usage": {"prompt_tokens": 11, "completion_tokens": 22,
                              "total_tokens": 33}}

        with mock.patch.object(ai_core, "_chat_once", side_effect=fake_chat):
            rec = self._ok(self._interpret(
                {"module": "plan", "target": {"adv": ADV, "ad_id": PLAN_ID}}))["record"]
            before = ai_core._read_usage_entries()
            j = self._ok(self._post("/api/ai/followup",
                                    {"record_id": rec["id"], "message": "净 ROI 怎么样？"},
                                    cookie=self.primary))
            after = ai_core._read_usage_entries()
        self.assertEqual(j["reply"], SAFE_REPLY)
        self.assertEqual(len(before), 1)
        self.assertEqual(len(after), 2)
        self.assertEqual(after[-1]["status"], "ok")
        self.assertEqual(after[-1]["uid"], "primary")
        self.assertEqual(after[-1]["source"], "own")
        self.assertEqual(after[-1]["kind"], "interpret")
        self.assertEqual(after[-1]["total_tokens"], 168)
        self.assertEqual(after[-1]["prompt_tokens"], 123)
        self.assertEqual(after[-1]["completion_tokens"], 45)
        self.assertEqual(len(chat_calls), 2)
        self.assertEqual(chat_calls[0]["config"]["max_output_tokens"], ai_core.MAX_OUTPUT_TOKENS)
        self.assertEqual(chat_calls[1]["config"]["max_output_tokens"], ai_core.MAX_OUTPUT_TOKENS)
        # 自有 Key 记录不因 daily_call_limit=1 被拦截：两次调用都已发生
        self.assertTrue(all(c["config"]["api_key"] == T.SECRET_KEY for c in chat_calls))

    def test_followup_old_record_without_chat_and_object_observations(self):
        rec = self._plan_record()
        rec_get = ai_core.get_record("primary", rec["id"])
        art = rec_get["artifact"]
        old_nar = {
            "summary": rec_get["ai"]["narrative"]["summary"],
            "observations": [{"text": s, "evidence": ["E1"]}
                             for s in rec_get["ai"]["narrative"]["observations"]],
            "next_steps": rec_get["ai"]["narrative"]["next_steps"],
            "caveat": rec_get["ai"]["narrative"]["caveat"],
        }
        ai_core.update_ai("primary", rec["id"], {
            "status": "ok", "validated": True, "narrative": old_nar})
        raw = ai_core.get_record("primary", rec["id"])
        self.assertNotIn("chat", raw["ai"])
        self.assertEqual(raw["artifact"]["display"].get("evidence") is not None,
                         art["display"].get("evidence") is not None)
        # 旧记录详情：chat 补空数组，display.evidence 不被破坏
        d = self._ok(self._get("/api/ai/history/" + rec["id"], cookie=self.primary))
        self.assertEqual(d["record"]["ai"]["chat"], [])
        self.assertEqual(d["record"]["artifact"]["display"].get("evidence"),
                         art["display"].get("evidence"))
        # 追问可用：历史从空开始，上下文把旧对象 observations 规整为字符串
        calls = []
        j = self._ok(self._followup(rec["id"], "净 ROI 怎么样？", calls=calls))
        self.assertEqual(j["chat"], [{"role": "user", "content": "净 ROI 怎么样？"},
                                     {"role": "assistant", "content": SAFE_REPLY}])
        payload = json.loads(calls[0]["messages"][-1]["content"])
        self.assertEqual(payload["chat"], [])
        self.assertEqual(payload["narrative"]["observations"],
                         [o["text"] for o in old_nar["observations"]])

    def test_followup_sub_own_record_with_shared_primary_key(self):
        # 主账号把 Key 共享给子账号；子账号对本人记录追问 → source=shared，计在子账号
        self._ok(self._post("/api/ai/share", {"uid": self.sub_uid, "allow": True},
                            cookie=self.primary))
        self._ok(self._settings_post({"notice_ack_version": T.NOTICE,
                                      "modules": T._modules(("plan", "account"))},
                                     cookie=self.sub))
        with mock.patch.object(ai_core, "invoke_model",
                               side_effect=self._fake_invoke()):
            r = self._post("/api/ai/interpret", {"module": "plan",
                                                 "target": {"adv": ADV, "ad_id": PLAN_ID}},
                           cookie=self.sub)
        sub_rec = self._ok(r)["record"]
        self.assertEqual(sub_rec["ai_status"], "ok")
        self.assertEqual(sub_rec["ai"]["source"], "shared")
        uid = self._sub_uid()
        calls = []
        j = self._ok(self._followup(sub_rec["id"], "净 ROI 怎么样？", cookie=self.sub, calls=calls))
        self.assertEqual(j["reply"], SAFE_REPLY)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["uid"], uid)
        self.assertEqual(calls[0]["source_uid"], "primary")
        self.assertEqual(calls[0]["config"]["max_output_tokens"], 2048)
        # 子账号只读可见自己的记录
        d = self._ok(self._get("/api/ai/history/" + sub_rec["id"], cookie=self.sub))
        self.assertEqual(d["record"]["ai"]["chat"][1]["content"], SAFE_REPLY)
        r = self._get("/api/ai/history/" + sub_rec["id"], cookie=self.primary)
        self._err(r, 404, "not_found")


if __name__ == "__main__":
    unittest.main(verbosity=2)
