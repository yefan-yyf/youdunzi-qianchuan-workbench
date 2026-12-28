# -*- coding: utf-8 -*-
"""ai_diagnose 确定性规则层 / 提示词 / 叙事校验 测试（完全离线）。

运行：python3 -B qc_board/tests/test_ai_diagnose.py -v
      （或 python3 -B -m unittest qc_board.tests.test_ai_diagnose -v）

覆盖：
  · scope 先于读取：越权/空 scope/未知 scope/非法 adv 一律 not_found 且不泄露名称；
    可见但缓存缺数据 → data_unavailable。
  · 只读缓存：data=None 只调用 board._cache_get("today")，绝不调用 get_data 等刷新/接口。
  · hide_balance：artifact/display/prompt 都不出现"余额"或余额数值。
  · 规则：达标/低于目标/缺口/综合 ROI 与净 ROI 双口径/空耗/小额不判风险/闲置/暂停/
    预算接近/超预算/多日窗口不判断预算与分时；账户聚合、最多 5 计划、最多 3 异常时段。
  · prompt：不含 adv/ad_id/计划名/账户名/uid；≤6000 字符；超长裁剪标 truncated；数字/证据受限。
  · validate_narrative：合法/围栏 JSON、schema、证据未知/重复/缺失/错配、编造数字/指标、
    禁用绝对承诺与否定豁免、数据模块禁数术词、六爻/奇门禁旧求职词与虚构卦名、tone 一致。
  · 本地规则叙事生成器已移除：生产模块不再导出 local_narrative，测试仅使用
    tests/ai_narrative_fixtures.py 中人工构造的静态合法 JSON 作为校验 fixture。
"""
import copy
import json
import os
import sys
import unittest
from datetime import datetime
from unittest import mock

_HERE = os.path.dirname(os.path.abspath(__file__))
_REPO = os.path.dirname(os.path.dirname(_HERE))
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from qc_board import ai_diagnose as A  # noqa: E402
import ai_narrative_fixtures as F  # noqa: E402

ADV = 9876543210
OTHER_ADV = 9876543211
PLAN_ID = "9000000000000001"
PLAN2_ID = "9000000000000002"
SECRET_PLAN = "机密计划Alpha"
SECRET_PLAN2 = "机密计划Beta"
SECRET_ACCT = "机密账户Gamma"
NOW_STR = datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# --------------------------------------------------------------------------- #
# 构造器
# --------------------------------------------------------------------------- #
def _range(single=True):
    if single:
        return {"key": "today", "label": "今日", "start": "2026-12-27", "end": "2026-12-27", "single": True}
    return {"key": "7d", "label": "近7日", "start": "2026-12-21", "end": "2026-12-27", "single": False}


def _hourly(**overrides):
    rows = [{"cost": 0.0, "net_gmv": 0.0, "net_roi": None} for _ in range(24)]
    for h, row in overrides.items():
        rows[int(str(h).lstrip("h"))] = row
    return rows


def _acct(adv=ADV, **kw):
    a = {
        "adv": adv,
        "name": SECRET_ACCT,
        "cost": 500.0,
        "gmv": 1000.0,
        "net_gmv": 1200.0,
        "net_roi": 2.4,
        "warn": 2.0,
        "mark": "ok",
        "gap": 0.0,
        "n_on": 1,
        "n_live": 1,
        "today_cost": 500.0,
        "budget": {"mode": "day", "value": 1000.0},
        "bal": {"kind": "cash", "value": 12600.0},
        "bal_inferred": False,
        "hourly": _hourly(),
    }
    a.update(kw)
    return a


def _plan(pid=PLAN_ID, adv=ADV, **kw):
    p = {
        "id": pid,
        "adv": adv,
        "name": SECRET_PLAN,
        "state": "ok",
        "cost": 500.0,
        "gmv": 1000.0,
        "net_gmv": 1200.0,
        "net_roi": 2.4,
        "overall_roi": 2.4,
        "goal": 2.0,
        "acct_warn": 1.8,
        "gap": 0.0,
        "budget": None,
        "opt": "投放中",
        "scene": "live",
    }
    p.update(kw)
    return p


def _data(accounts=None, plans=None, **kw):
    d = {
        "accounts": accounts if accounts is not None else [_acct()],
        "plans": plans if plans is not None else [_plan()],
        "range": _range(kw.pop("single", True)),
        "src_at": NOW_STR,
        "day": "2026-12-27",
        "updated": "14:00",
    }
    d.update(kw)
    return d


def _me(scope=None, hide_balance=False, uid="u_primary"):
    return {"uid": uid, "scope": scope, "hide_balance": hide_balance}


def _dump(art):
    return json.dumps(art, ensure_ascii=False, sort_keys=True)


def _rules(art):
    return [f["rule"] for f in art["canonical"]["findings"]]


def _rules_by_level(art, level):
    return [f["rule"] for f in art["canonical"]["findings"] if f["level"] == level]


def _prompt_text(record):
    return "\n".join(m["content"] for m in A.build_messages(record))


# --------------------------------------------------------------------------- #
# 数术 record 构造（只按契约消费，不依赖具体排盘实现）
# --------------------------------------------------------------------------- #
def _liuyao(question="这次合作是否顺利？", tone="favorable", label="偏有利"):
    ev = [
        {"id": "E1", "text": "世爻旺相，用神发动，主事有推进之力。"},
        {"id": "E2", "text": "应爻安静，对方节奏偏慢，需要主动沟通。"},
        {"id": "E3", "text": "变卦回头生，后续有转机但不宜急进。"},
    ]
    return {
        "schema": "qc.ai.divination/1",
        "kind": "liuyao",
        "question": question,
        "canonical": {
            "module": "liuyao",
            "question": question,
            "tone": {"tone": tone, "label": label, "evidence_ids": ["E1", "E2"]},
            "evidence": ev,
            "required_evidence_ids": ["E1", "E2"],
            "gua_names": ["乾为天"],
            "primary": {"gua": "乾为天", "palace": "乾宫"},
            "changed": {"gua": "天风姤"},
        },
        "display": {"title": "六爻盘面", "tone": tone, "tone_label": label, "evidence": ev},
    }


def _qimen(question="近期适合推进新项目吗？"):
    ev = [
        {"id": "E1", "text": "值符落宫生门同宫，主事有资源可用。"},
        {"id": "E2", "text": "时干入墓，时机未至，宜先做准备。"},
    ]
    return {
        "schema": "qc.ai.divination/1",
        "kind": "qimen",
        "question": question,
        "canonical": {
            "module": "qimen",
            "question": question,
            "tone": None,
            "evidence": ev,
            "required_evidence_ids": ["E1"],
            "palaces": ["坎一宫", "离九宫"],
        },
        "display": {"title": "奇门盘面", "evidence": ev},
    }


# --------------------------------------------------------------------------- #
# 规则层：计划
# --------------------------------------------------------------------------- #
class PlanRulesTest(unittest.TestCase):
    def test_ok_plan_favorable_contract_shape(self):
        art = A.diagnose_plan(_me(), ADV, PLAN_ID, _data())
        self.assertEqual(art["schema"], "qc.ai.diagnosis/1")
        self.assertEqual(art["kind"], "plan")
        canon = art["canonical"]
        for key in ("facts", "findings", "tone", "tone_label", "evidence", "limitations", "data_at"):
            self.assertIn(key, canon)
        self.assertEqual(canon["tone"], "favorable")
        self.assertIn("plan_ok", _rules_by_level(art, "positive"))
        self.assertLessEqual(len(canon["facts"]), 40)
        # F/E 稳定编号
        self.assertEqual([f["id"] for f in canon["facts"]], ["F%d" % (i + 1) for i in range(len(canon["facts"]))])
        self.assertEqual([e["id"] for e in canon["evidence"]], ["E%d" % (i + 1) for i in range(len(canon["evidence"]))])
        required = set(canon["required_evidence_ids"])
        self.assertTrue(required)
        self.assertTrue(required <= {e["id"] for e in canon["evidence"]})
        self.assertEqual(art["display"]["tone"], "favorable")
        # 不出现名称 / ID
        dumped = _dump(art)
        for secret in (SECRET_PLAN, str(ADV), PLAN_ID):
            self.assertNotIn(secret, dumped)
        ok, _, code = A.validate_narrative(art, json.dumps(F.plan_narrative(art["canonical"]["tone_label"]), ensure_ascii=False))
        self.assertTrue(ok, code)

    def test_bad_plan_risk_and_gap_caution(self):
        p = _plan(state="bad", cost=500.0, net_gmv=600.0, net_roi=1.2, overall_roi=1.2, goal=2.0, gap=400.0)
        art = A.diagnose_plan(_me(), ADV, PLAN_ID, _data(plans=[p]))
        self.assertEqual(art["canonical"]["tone"], "caution")
        rules = _rules(art)
        self.assertIn("plan_bad", rules)
        self.assertIn("plan_gap", rules)
        self.assertNotIn("plan_ok", rules)
        facts = {f["key"]: f for f in art["canonical"]["facts"]}
        self.assertEqual(facts["gap"]["value"], 400.0)
        self.assertEqual(facts["state"]["display"], "明显低于目标")

    def test_dry_plan_high_spend_no_deal(self):
        p = _plan(state="dry", cost=100.0, gmv=0.0, net_gmv=0.0, net_roi=0.0, overall_roi=0.0, goal=2.0, gap=200.0)
        art = A.diagnose_plan(_me(), ADV, PLAN_ID, _data(plans=[p]))
        self.assertIn("plan_dry", _rules_by_level(art, "risk"))
        self.assertEqual(art["canonical"]["tone"], "caution")
        ok, _, code = A.validate_narrative(art, json.dumps(F.plan_narrative(art["canonical"]["tone_label"]), ensure_ascii=False))
        self.assertTrue(ok, code)

    def test_low_spend_no_deal_is_info_not_risk(self):
        p = _plan(state="weak", cost=50.0, gmv=0.0, net_gmv=0.0, net_roi=0.0, overall_roi=0.0, goal=2.0, gap=100.0)
        art = A.diagnose_plan(_me(), ADV, PLAN_ID, _data(plans=[p]))
        self.assertIn("plan_weak", _rules_by_level(art, "info"))
        self.assertEqual(_rules_by_level(art, "risk"), [])
        self.assertEqual(art["canonical"]["tone"], "neutral")

    def test_idle_plan_neutral_no_roi_judgement(self):
        p = _plan(state="idle", cost=0.5, gmv=0.0, net_gmv=0.0, net_roi=0.0, overall_roi=0.0, goal=2.0, gap=1.0)
        art = A.diagnose_plan(_me(), ADV, PLAN_ID, _data(plans=[p]))
        self.assertIn("plan_idle", _rules_by_level(art, "info"))
        self.assertEqual(_rules_by_level(art, "risk"), [])
        self.assertEqual(art["canonical"]["tone"], "neutral")
        self.assertTrue(any("不足" in x for x in art["canonical"]["limitations"]))
        ok, _, code = A.validate_narrative(art, json.dumps(F.plan_narrative(art["canonical"]["tone_label"]), ensure_ascii=False))
        self.assertTrue(ok, code)

    def test_paused_plan_detected_from_opt(self):
        p = _plan(state="ok", opt="已暂停", cost=100.0, net_gmv=400.0, net_roi=4.0, overall_roi=4.0, goal=2.0, gap=0.0)
        art = A.diagnose_plan(_me(), ADV, PLAN_ID, _data(plans=[p]))
        self.assertIn("plan_paused", _rules_by_level(art, "info"))
        self.assertEqual(_rules_by_level(art, "positive"), [])
        self.assertEqual(art["canonical"]["tone"], "neutral")
        facts = {f["key"]: f for f in art["canonical"]["facts"]}
        self.assertEqual(facts["opt"]["display"], "已暂停")

    def test_goal_falls_back_to_account_warn(self):
        p = _plan(goal=None, acct_warn=2.0, state="ok", cost=100.0, net_gmv=240.0, net_roi=2.4, overall_roi=None)
        a = _acct(cost=100.0, net_gmv=240.0, net_roi=2.4, warn=2.0)
        art = A.diagnose_plan(_me(), ADV, PLAN_ID, _data(accounts=[a], plans=[p]))
        self.assertIn("plan_ok", _rules_by_level(art, "positive"))
        facts = {f["key"]: f for f in art["canonical"]["facts"]}
        self.assertIn("账户警戒线", facts["target"]["label"])
        self.assertEqual(facts["target"]["value"], 2.0)

    def test_overall_roi_ok_but_net_roi_below_goal_is_caution(self):
        p = _plan(state="ok", cost=500.0, gmv=750.0, net_gmv=750.0, net_roi=1.5, overall_roi=2.5, goal=2.0, gap=250.0)
        art = A.diagnose_plan(_me(), ADV, PLAN_ID, _data(plans=[p]))
        self.assertIn("plan_gap_mixed", _rules_by_level(art, "risk"))
        self.assertEqual(art["canonical"]["tone"], "caution")
        self.assertNotIn("plan_ok", _rules(art))
        facts = {f["key"]: f for f in art["canonical"]["facts"]}
        self.assertEqual(facts["gap"]["value"], 250.0)
        ok, _, code = A.validate_narrative(art, json.dumps(F.plan_narrative(art["canonical"]["tone_label"]), ensure_ascii=False))
        self.assertTrue(ok, code)

    def test_budget_near_and_over_are_watch_only(self):
        near = _plan(state="ok", cost=860.0, gmv=2064.0, net_gmv=2064.0, net_roi=2.4, overall_roi=2.4,
                     goal=2.0, gap=0.0, budget={"mode": "day", "value": 1000.0})
        art = A.diagnose_plan(_me(), ADV, PLAN_ID, _data(plans=[near]))
        self.assertEqual(_rules_by_level(art, "watch"), ["budget_near"])
        self.assertEqual(_rules_by_level(art, "positive"), [])
        self.assertEqual(art["canonical"]["tone"], "neutral")
        facts = {f["key"]: f for f in art["canonical"]["facts"]}
        self.assertEqual(facts["budget_pct"]["value"], 86.0)
        ok, _, code = A.validate_narrative(art, json.dumps(F.plan_narrative(art["canonical"]["tone_label"]), ensure_ascii=False))
        self.assertTrue(ok, code)

        over = _plan(state="ok", cost=1050.0, gmv=2520.0, net_gmv=2520.0, net_roi=2.4, overall_roi=2.4,
                     goal=2.0, gap=0.0, budget={"mode": "day", "value": 1000.0})
        art2 = A.diagnose_plan(_me(), ADV, PLAN_ID, _data(plans=[over]))
        self.assertEqual(_rules_by_level(art2, "watch"), ["budget_over"])
        self.assertEqual(art2["canonical"]["tone"], "neutral")
        ok, _, code = A.validate_narrative(art2, json.dumps(F.plan_narrative(art2["canonical"]["tone_label"]), ensure_ascii=False))
        self.assertTrue(ok, code)

    def test_multi_day_skips_budget_progress_and_hourly(self):
        p = _plan(state="ok", cost=860.0, gmv=2064.0, net_gmv=2064.0, net_roi=2.4, overall_roi=2.4,
                  goal=2.0, gap=0.0, budget={"mode": "day", "value": 1000.0})
        a = _acct(cost=860.0, net_gmv=2064.0, net_roi=2.4, warn=2.0, gap=0.0, budget={"mode": "day", "value": 1000.0},
                  hourly=_hourly(h1={"cost": 500.0, "net_gmv": 0.0, "net_roi": 0.0}))
        art = A.diagnose_plan(_me(), ADV, PLAN_ID, _data(accounts=[a], plans=[p], single=False))
        self.assertNotIn("budget_pct", [f["key"] for f in art["canonical"]["facts"]])
        self.assertTrue(any("多日窗口" in x for x in art["canonical"]["limitations"]))
        art2 = A.diagnose_account(_me(), ADV, _data(accounts=[a], plans=[p], single=False))
        self.assertNotIn("hourly_anomaly", _rules(art2))
        self.assertTrue(any("多日窗口" in x for x in art2["canonical"]["limitations"]))
        ok, _, code = A.validate_narrative(art2, json.dumps(F.plan_narrative(art2["canonical"]["tone_label"]), ensure_ascii=False))
        self.assertTrue(ok, code)


# --------------------------------------------------------------------------- #
# 规则层：账户
# --------------------------------------------------------------------------- #
class AccountRulesTest(unittest.TestCase):
    def test_account_ok_favorable_with_plan_summary(self):
        art = A.diagnose_account(_me(), ADV, _data())
        self.assertEqual(art["kind"], "account")
        self.assertEqual(art["canonical"]["tone"], "favorable")
        self.assertIn("account_ok", _rules_by_level(art, "positive"))
        facts = art["canonical"]["facts"]
        self.assertTrue(any(f["key"] == "plan_summary" for f in facts))
        dumped = _dump(art)
        for secret in (SECRET_ACCT, SECRET_PLAN, str(ADV), PLAN_ID):
            self.assertNotIn(secret, dumped)
        ok, _, code = A.validate_narrative(art, json.dumps(F.plan_narrative(art["canonical"]["tone_label"]), ensure_ascii=False))
        self.assertTrue(ok, code)

    def test_account_bad_gap_and_plan_risk(self):
        a = _acct(cost=500.0, gmv=600.0, net_gmv=600.0, net_roi=1.2, warn=2.0, mark="bad", gap=400.0)
        risky = _plan(pid=PLAN_ID, state="bad", cost=300.0, gmv=300.0, net_gmv=300.0, net_roi=1.0,
                      overall_roi=1.0, goal=2.0, gap=300.0)
        art = A.diagnose_account(_me(), ADV, _data(accounts=[a], plans=[risky]))
        self.assertEqual(art["canonical"]["tone"], "caution")
        rules = _rules(art)
        self.assertIn("account_bad", rules)
        self.assertIn("account_gap", rules)
        self.assertIn("account_plan_risk", rules)
        self.assertNotIn("account_ok", rules)
        ok, _, code = A.validate_narrative(art, json.dumps(F.plan_narrative(art["canonical"]["tone_label"]), ensure_ascii=False))
        self.assertTrue(ok, code)

    def test_account_ok_but_plan_risk_flags_hidden_problem(self):
        a = _acct(cost=1000.0, gmv=2500.0, net_gmv=2500.0, net_roi=2.5, warn=2.0, gap=0.0, mark="ok")
        risky = _plan(pid=PLAN_ID, state="bad", cost=300.0, gmv=300.0, net_gmv=300.0, net_roi=1.0,
                      overall_roi=1.0, goal=2.0, gap=300.0)
        art = A.diagnose_account(_me(), ADV, _data(accounts=[a], plans=[risky]))
        self.assertEqual(art["canonical"]["tone"], "caution")
        finding = [f for f in art["canonical"]["findings"] if f["rule"] == "account_plan_risk"][0]
        self.assertIn("掩盖", finding["text"])
        self.assertNotIn("account_ok", _rules(art))
        ok, _, code = A.validate_narrative(art, json.dumps(F.plan_narrative(art["canonical"]["tone_label"]), ensure_ascii=False))
        self.assertTrue(ok, code)

    def test_account_idle_is_neutral_and_does_not_judge(self):
        a = _acct(cost=0.5, gmv=0.0, net_gmv=0.0, net_roi=0.0, warn=2.0, mark=None, gap=1.0,
                  n_on=0, n_live=0, today_cost=0.5)
        art = A.diagnose_account(_me(), ADV, _data(accounts=[a], plans=[]))
        self.assertIn("account_idle", _rules_by_level(art, "info"))
        self.assertEqual(_rules_by_level(art, "risk"), [])
        self.assertEqual(art["canonical"]["tone"], "neutral")
        ok, _, code = A.validate_narrative(art, json.dumps(F.plan_narrative(art["canonical"]["tone_label"]), ensure_ascii=False))
        self.assertTrue(ok, code)

    def test_account_max_five_plan_summaries_and_three_anomaly_hours(self):
        plans = []
        for i in range(7):
            plans.append(
                _plan(
                    pid="%s%02d" % (PLAN_ID[:-2], i),
                    name="%s%d" % (SECRET_PLAN, i),
                    state="bad" if i < 4 else "ok",
                    cost=100.0,
                    gmv=100.0 if i < 4 else 240.0,
                    net_gmv=100.0 if i < 4 else 240.0,
                    net_roi=1.0 if i < 4 else 2.4,
                    overall_roi=1.0 if i < 4 else 2.4,
                    goal=2.0,
                    gap=100.0 if i < 4 else 0.0,
                )
            )
        a = _acct(
            cost=500.0,
            gmv=1200.0,
            net_gmv=1200.0,
            net_roi=2.4,
            warn=2.0,
            gap=0.0,
            mark="ok",
            hourly=_hourly(
                **{
                    str(h): {"cost": 100.0, "net_gmv": 0.0, "net_roi": 0.0}
                    for h in (1, 2, 3, 4, 5)
                }
            ),
        )
        art = A.diagnose_account(_me(), ADV, _data(accounts=[a], plans=plans))
        facts = art["canonical"]["facts"]
        summaries = [f for f in facts if f["key"] == "plan_summary"]
        hours = [f for f in facts if f["key"] == "hourly_anomaly"]
        self.assertEqual(len(summaries), 5)
        self.assertEqual(len(hours), 3)
        self.assertEqual([f["label"] for f in summaries], ["计划一", "计划二", "计划三", "计划四", "计划五"])
        self.assertEqual(len([f for f in art["canonical"]["findings"] if f["rule"] == "hourly_anomaly"]), 3)
        self.assertTrue(any("最多 5 个" in x for x in art["canonical"]["limitations"]))
        self.assertTrue(any("最多 3 个" in x for x in art["canonical"]["limitations"]))
        dumped = _dump(art)
        self.assertNotIn(SECRET_PLAN, dumped)
        for f in hours:
            self.assertNotIn(str(ADV), f["display"])
        ok, _, code = A.validate_narrative(art, json.dumps(F.plan_narrative(art["canonical"]["tone_label"]), ensure_ascii=False))
        self.assertTrue(ok, code)

    def test_hourly_below_min_cost_not_anomaly(self):
        a = _acct(
            cost=100.0,
            gmv=240.0,
            net_gmv=240.0,
            net_roi=2.4,
            warn=2.0,
            gap=0.0,
            mark="ok",
            hourly=_hourly(h3={"cost": 79.0, "net_gmv": 0.0, "net_roi": 0.0},
                           h5={"cost": 21.0, "net_gmv": 21.0, "net_roi": 1.0}),
        )
        art = A.diagnose_account(_me(), ADV, _data(accounts=[a], plans=[]))
        self.assertNotIn("hourly_anomaly", _rules(art))
        facts = art["canonical"]["facts"]
        self.assertFalse(any(f["key"] == "hourly_anomaly" for f in facts))
        # 合计不为 0（100 元）只是"没有达到 80 元异常门槛"，不应产生"合计为 0"限制
        self.assertFalse(any("分时数据消耗合计为 0" in x for x in art["canonical"]["limitations"]))


# --------------------------------------------------------------------------- #
# scope / hide_balance / 只读缓存
# --------------------------------------------------------------------------- #
class ScopeAndCacheTest(unittest.TestCase):
    def _data_with_two(self):
        a1 = _acct(adv=ADV)
        a2 = _acct(adv=OTHER_ADV, name="机密的另一个账户")
        p1 = _plan(pid=PLAN_ID, adv=ADV)
        p2 = _plan(pid=PLAN2_ID, adv=OTHER_ADV, name="机密的另一个计划")
        return _data(accounts=[a1, a2], plans=[p1, p2])

    def test_sub_scope_only_sees_own_account_and_plan(self):
        data = self._data_with_two()
        me = _me(scope=[ADV], uid="u_sub")
        self.assertEqual(A.diagnose_account(me, ADV, data)["kind"], "account")
        self.assertEqual(A.diagnose_plan(me, ADV, PLAN_ID, data)["kind"], "plan")
        for fn, args in ((A.diagnose_account, (OTHER_ADV, data)), (A.diagnose_plan, (OTHER_ADV, PLAN2_ID, data))):
            with self.assertRaises(A.DiagnoseError) as ctx:
                fn(me, *args)
            self.assertEqual(ctx.exception.code, "not_found")
            msg = str(ctx.exception)
            for secret in ("机密", "机密的另一个", str(OTHER_ADV), PLAN2_ID):
                self.assertNotIn(secret, msg)

    def test_empty_unknown_or_malformed_scope_fails_closed(self):
        data = self._data_with_two()
        for me in (
            _me(scope=[]),
            _me(scope="self"),
            _me(scope=[OTHER_ADV], uid="u_sub"),
            {},
            {"uid": ""},
            {"scope": None},
            {"uid": "u", "scope": {"adv": ADV}},
            None,
        ):
            with self.assertRaises(A.DiagnoseError) as ctx:
                A.diagnose_account(me, ADV, data)
            self.assertEqual(ctx.exception.code, "not_found")
        with self.assertRaises(A.DiagnoseError) as ctx:
            A.diagnose_plan({"uid": "u", "scope": []}, ADV, PLAN_ID, data)
        self.assertEqual(ctx.exception.code, "not_found")

    def test_none_or_all_scope_sees_all(self):
        data = self._data_with_two()
        for me in (_me(scope=None), _me(scope="all")):
            self.assertEqual(A.diagnose_account(me, OTHER_ADV, data)["kind"], "account")
            self.assertEqual(A.diagnose_plan(me, OTHER_ADV, PLAN2_ID, data)["kind"], "plan")

    def test_missing_account_is_data_unavailable_but_missing_plan_not_found(self):
        data = self._data_with_two()
        with self.assertRaises(A.DiagnoseError) as ctx:
            A.diagnose_account(_me(), 123456789, data)
        self.assertEqual(ctx.exception.code, "data_unavailable")
        with self.assertRaises(A.DiagnoseError) as ctx:
            A.diagnose_plan(_me(), OTHER_ADV, "9000000000000003", data)
        self.assertEqual(ctx.exception.code, "not_found")
        for bad in ("", None, "abc", {"x": 1}, True):
            with self.assertRaises(A.DiagnoseError) as ctx:
                A.diagnose_plan(_me(), ADV, bad, data)
            self.assertEqual(ctx.exception.code, "not_found")

    def test_no_cache_raises_data_unavailable_without_refresh(self):
        class FakeBoard(object):
            CACHE_TODAY = "/nonexistent/qc_ai_diag_cache_should_not_exist.json"

            def __init__(self):
                self.cache_calls = []
                self.refresh_called = False

            def _cache_get(self, key):
                self.cache_calls.append(key)
                return None, None

            def get_data(self, *a, **kw):  # 绝不能被调用
                self.refresh_called = True
                raise AssertionError("get_data must never be called")

        fake = FakeBoard()
        with mock.patch.object(A, "_get_board", return_value=fake), mock.patch.dict(
            os.environ, {"QC_BOARD_CACHE": FakeBoard.CACHE_TODAY}
        ):
            for fn, args in ((A.diagnose_account, (ADV,)), (A.diagnose_plan, (ADV, PLAN_ID))):
                with self.assertRaises(A.DiagnoseError) as ctx:
                    fn(_me(), *args)
                self.assertEqual(ctx.exception.code, "data_unavailable")
            self.assertEqual(fake.cache_calls, ["today", "today"])
            self.assertFalse(fake.refresh_called)

    def test_data_none_reads_only_cache_and_returns_artifact(self):
        data = _data()

        class FakeBoard(object):
            CACHE_TODAY = "/nonexistent/qc_ai_diag_cache_should_not_exist.json"

            def __init__(self):
                self.cache_calls = []
                self.refresh_called = False

            def _cache_get(self, key):
                self.cache_calls.append(key)
                return copy.deepcopy(data), "14:00"

            def get_data(self, *a, **kw):
                self.refresh_called = True
                raise AssertionError("get_data must never be called")

            def _warm_async(self, *a, **kw):
                self.refresh_called = True
                raise AssertionError("_warm_async must never be called")

        fake = FakeBoard()
        with mock.patch.object(A, "_get_board", return_value=fake):
            art = A.diagnose_account(_me(), ADV)
            self.assertEqual(art["kind"], "account")
            art2 = A.diagnose_plan(_me(), ADV, PLAN_ID)
            self.assertEqual(art2["kind"], "plan")
        self.assertEqual(fake.cache_calls, ["today", "today"])
        self.assertFalse(fake.refresh_called)


class HideBalanceTest(unittest.TestCase):
    def test_hidden_balance_never_appears_in_artifact_or_prompt(self):
        art = A.diagnose_account(_me(hide_balance=True), ADV, _data())
        dumped = _dump(art)
        self.assertNotIn("余额", dumped)
        self.assertNotIn("12600", dumped)
        self.assertNotIn("12,600", dumped)
        self.assertTrue(art["canonical"]["restricted"])
        self.assertTrue(art["display"]["balance_hidden"])
        self.assertFalse(any(f["key"] == "balance" for f in art["canonical"]["facts"]))
        prompt = _prompt_text(art)
        self.assertNotIn("余额", prompt)
        self.assertNotIn("12600", prompt)
        self.assertNotIn("12,600", prompt)
        nar = F.plan_narrative(art["canonical"]["tone_label"])
        self.assertNotIn("余额", json.dumps(nar, ensure_ascii=False))
        ok, _, code = A.validate_narrative(art, json.dumps(nar, ensure_ascii=False))
        self.assertTrue(ok, code)

    def test_visible_balance_included_when_not_hidden(self):
        art = A.diagnose_account(_me(hide_balance=False), ADV, _data())
        self.assertFalse(art["canonical"]["restricted"])
        facts = {f["key"]: f for f in art["canonical"]["facts"]}
        self.assertIn("balance", facts)
        self.assertEqual(facts["balance"]["value"], 12600.0)
        self.assertIn("12600", _dump(art))
        self.assertIn("余额", _prompt_text(art))

    def test_inferred_balance_gets_limitation(self):
        art = A.diagnose_account(_me(), ADV, _data(accounts=[_acct(bal_inferred=True)]))
        facts = {f["key"]: f for f in art["canonical"]["facts"]}
        self.assertIn("推算", facts["balance"]["label"])
        self.assertTrue(any("推算" in x for x in art["canonical"]["limitations"]))


# --------------------------------------------------------------------------- #
# 提示词
# --------------------------------------------------------------------------- #
class PromptTest(unittest.TestCase):
    def test_plan_and_account_prompts_are_private_and_bounded(self):
        data = _data(
            accounts=[_acct(name="机密账户Gamma")],
            plans=[_plan(name="机密计划Alpha"), _plan(pid=PLAN2_ID, name="机密计划Beta")],
        )
        for art in (A.diagnose_plan(_me(), ADV, PLAN_ID, data), A.diagnose_account(_me(), ADV, data)):
            msgs = A.build_messages(art)
            self.assertEqual([m["role"] for m in msgs], ["system", "user"])
            self.assertLessEqual(sum(len(m["content"]) for m in msgs), 6000)
            joined = "\n".join(m["content"] for m in msgs)
            for secret in ("机密", SECRET_PLAN, SECRET_ACCT, str(ADV), PLAN_ID, PLAN2_ID, "u_primary"):
                self.assertNotIn(secret, joined)
            payload = json.loads(msgs[1]["content"])
            self.assertIn("tone", payload)
            # R12：自然叙事只给事实/发现/限制，不再要求模型引用 evidence 编号
            self.assertIn("facts", payload)
            self.assertIn("findings", payload)
            self.assertNotIn("evidence", payload)
            self.assertNotIn("required_evidence_ids", payload)
            self.assertGreaterEqual(len(payload["facts"]), 1)
            # prompt 只让模型引用既有证据，不允许自行计算/编造
            self.assertIn("JSON", msgs[0]["content"])
            self.assertNotIn("100% 保证", joined)

    def test_data_prompt_requires_structured_tone_code_without_touching_divination(self):
        for art in (A.diagnose_plan(_me(), ADV, PLAN_ID, _data()),
                    A.diagnose_account(_me(), ADV, _data())):
            msgs = A.build_messages(art)
            system, user = msgs[0]["content"], msgs[1]["content"]
            for needle in (
                '"tone"', "tone 字段", "favorable", "neutral", "caution", "原样",
                "tone 英文 code", "结论方向也要与 tone_label 一致",
                "summary 第一句请原样写出 tone_label", "需谨慎核实后再加码",
            ):
                self.assertIn(needle, system)
            self.assertIn("只输出一个 JSON 对象", system)
            payload = json.loads(user)
            self.assertIn(payload.get("tone"), ("favorable", "neutral", "caution"))
            # prompt 仍受 6000 字上限约束（system 加长后不挤占 payload 预算）。
            self.assertLessEqual(len(system) + len(user), 6000)
        # 数术 prompt 不应要求结构化 tone 字段，保持 R16 既有校验路径。
        div_sys = A.build_messages(_liuyao())[0]["content"]
        self.assertNotIn('"tone"', div_sys)
        self.assertNotIn("tone 英文 code", div_sys)

    def test_prompt_uses_only_artifact_even_if_record_has_secret_extras(self):
        art = A.diagnose_plan(_me(), ADV, PLAN_ID, _data())
        rec = {
            "id": "rec-secret-123",
            "uid": "u_primary",
            "kind": "plan",
            "artifact": art,
            "subject": {"name": SECRET_PLAN, "adv": ADV, "ad_id": PLAN_ID},
            "extra": {"secret": "TOP-SECRET-TOKEN"},
        }
        joined = _prompt_text(rec)
        for secret in ("rec-secret-123", "u_primary", SECRET_PLAN, "TOP-SECRET-TOKEN", str(ADV), PLAN_ID):
            self.assertNotIn(secret, joined)

    def test_oversized_artifact_prompt_is_truncated_under_6000(self):
        art = A.diagnose_account(_me(), ADV, _data())
        canon = art["canonical"]
        base = len([f for f in canon["facts"] if f["key"] == "plan_summary"])
        for i in range(80):
            canon["facts"].append(
                {
                    "id": "F%d" % (1000 + i),
                    "key": "extra_noise",
                    "group": "core",
                    "label": "补充背景字段%d" % i,
                    "display": "这是一段用于压力测试提示词裁剪逻辑的较长说明文字%d，不包含任何真实敏感信息。" % i,
                }
            )
        msgs = A.build_messages(art)
        joined = "\n".join(m["content"] for m in msgs)
        self.assertLessEqual(len(joined), 6000)
        payload = json.loads(msgs[1]["content"])
        self.assertIn("truncated", payload)
        self.assertTrue(payload["truncated"])

    def test_divination_prompt_contains_question_and_evidence_only(self):
        for rec in (_liuyao(), _qimen()):
            msgs = A.build_messages(rec)
            joined = "\n".join(m["content"] for m in msgs)
            self.assertLessEqual(len(joined), 6000)
            self.assertIn(rec["question"], joined)
            for ev in rec["canonical"]["evidence"]:
                self.assertIn(ev["text"], joined)
            self.assertNotIn(str(ADV), joined)
            self.assertNotIn(SECRET_ACCT, joined)

    def test_prompt_forbids_promise_wording(self):
        plan_art = A.diagnose_plan(_me(), ADV, PLAN_ID, _data())
        acct_art = A.diagnose_account(_me(), ADV, _data())
        for rec, is_data in ((plan_art, True), (acct_art, True), (_liuyao(), False), (_qimen(), False)):
            msgs = A.build_messages(rec)
            sys_text = msgs[0]["content"]
            for word in ("保证", "确保一定", "一定会", "稳赚不赔", "绝对能", "100%"):
                self.assertIn(word, sys_text)
            self.assertIn("条件性建议", sys_text)
            if is_data:
                self.assertIn("不做结果承诺", sys_text)
            self.assertIn("JSON", sys_text)
            self.assertLessEqual(sum(len(m["content"]) for m in msgs), 6000)


# --------------------------------------------------------------------------- #
# validate_narrative
# --------------------------------------------------------------------------- #
class ValidateNarrativeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # 一个 favorable plan 与一个 caution plan
        cls.ok_art = A.diagnose_plan(_me(), ADV, PLAN_ID, _data())
        cls.ok_nar = F.plan_narrative(cls.ok_art["canonical"]["tone_label"])
        cls.ok_text = json.dumps(cls.ok_nar, ensure_ascii=False)
        cls.bad_art = A.diagnose_plan(
            _me(), ADV, PLAN_ID,
            _data(plans=[_plan(state="bad", cost=500.0, net_gmv=600.0, net_roi=1.2, overall_roi=1.2,
                               goal=2.0, gap=400.0)]),
        )
        cls.bad_nar = F.plan_narrative(cls.bad_art["canonical"]["tone_label"])
        cls.bad_text = json.dumps(cls.bad_nar, ensure_ascii=False)

    def _with_summary(self, nar, text):
        n = copy.deepcopy(nar)
        n["summary"] = text
        return json.dumps(n, ensure_ascii=False)

    def test_good_fixture_and_fenced_json_pass(self):
        ok, nar, code = A.validate_narrative(self.ok_art, self.ok_text)
        self.assertTrue(ok, code)
        self.assertEqual(code, "ok")
        self.assertEqual(set(nar), {"summary", "observations", "next_steps", "caveat"})
        fenced = "```json\n" + self.ok_text + "\n```"
        ok, nar2, code = A.validate_narrative(self.ok_art, fenced)
        self.assertTrue(ok, code)
        self.assertEqual(nar2["summary"], self.ok_nar["summary"])

    def test_invalid_json_and_fence_prose_rejected(self):
        for raw in (
            "",
            "not json",
            "{bad}",
            "这是说明\n```json\n" + self.ok_text + "\n```",
            "```json\n" + self.ok_text + "\n```\n多余",
            '{"summary":"a","summary":"b"}',
            '{"summary":"x","observations":[],"next_steps":[],"caveat":"y","x":NaN}',
        ):
            ok, nar, code = A.validate_narrative(self.ok_art, raw)
            self.assertFalse(ok)
            self.assertIsNone(nar)
            self.assertEqual(code, "invalid_json", raw[:30])

    def test_schema_violations(self):
        n = copy.deepcopy(self.ok_nar)
        cases = []
        for key in list(n):
            m = copy.deepcopy(n)
            del m[key]
            cases.append(m)
        m = copy.deepcopy(n)
        m["extra"] = "x"
        cases.append(m)
        m = copy.deepcopy(n)
        m["observations"] = []
        cases.append(m)
        m = copy.deepcopy(n)
        m["next_steps"] = []
        cases.append(m)
        m = copy.deepcopy(n)
        m["next_steps"] = ["a"] * 5
        cases.append(m)
        m = copy.deepcopy(n)
        m["summary"] = "太短"
        cases.append(m)
        m = copy.deepcopy(n)
        m["summary"] = "长" * 401
        cases.append(m)
        m = copy.deepcopy(n)
        m["caveat"] = "长" * 301
        cases.append(m)
        m = copy.deepcopy(n)
        m["observations"] = [123]
        cases.append(m)
        m = copy.deepcopy(n)
        m["summary"] = " 有首尾空格" + m["summary"]
        cases.append(m)
        for bad in cases:
            ok, nar, code = A.validate_narrative(self.ok_art, json.dumps(bad, ensure_ascii=False))
            self.assertFalse(ok)
            self.assertIsNone(nar)
            self.assertEqual(code, "schema", json.dumps(bad, ensure_ascii=False)[:120])

        # 总字数 > 3000
        m = copy.deepcopy(n)
        m["summary"] = "摘" * 390
        m["caveat"] = "免" * 290
        m["observations"] = [{"text": "观" * 290, "evidence": [self.ok_art["canonical"]["required_evidence_ids"][0]]}
                             for _ in range(6)]
        m["next_steps"] = ["步" * 190] * 4
        ok, _, code = A.validate_narrative(self.ok_art, json.dumps(m, ensure_ascii=False))
        self.assertEqual(code, "schema")

    def test_evidence_fields_optional_and_number_refs_rejected(self):
        # R12：evidence 不再必填/校验；旧格式 {text,evidence} 可容忍并忽略
        n = copy.deepcopy(self.ok_nar)
        n["observations"][0] = {"text": n["observations"][0], "evidence": ["E999"]}
        ok, _, code = A.validate_narrative(self.ok_art, json.dumps(n, ensure_ascii=False))
        self.assertTrue(ok, code)

        # 只写一条观察、不引用任何证据，也允许（不再要求覆盖 required_evidence_ids）
        n = copy.deepcopy(self.ok_nar)
        n["observations"] = ["当前计划窗口内消耗与净成交已核对，规则发现已列明。"]
        ok, _, code = A.validate_narrative(self.ok_art, json.dumps(n, ensure_ascii=False))
        self.assertTrue(ok, code)

        # 摘要里不能出现证据编号
        n = copy.deepcopy(self.ok_nar)
        n["summary"] = n["summary"] + "（见 E1）"
        ok, _, code = A.validate_narrative(self.ok_art, json.dumps(n, ensure_ascii=False))
        self.assertEqual((ok, code), (False, "bad_evidence"))

    def test_number_and_metric_fabrication_rejected(self):
        n = copy.deepcopy(self.ok_nar)
        n["observations"][0] = n["observations"][0] + "额外消耗 4321.00 元。"
        ok, _, code = A.validate_narrative(self.ok_art, json.dumps(n, ensure_ascii=False))
        self.assertEqual((ok, code), (False, "unsupported_claim"))

        n = copy.deepcopy(self.ok_nar)
        n["summary"] = n["summary"] + "同时 eCPM 偏高。"
        ok, _, code = A.validate_narrative(self.ok_art, json.dumps(n, ensure_ascii=False))
        self.assertEqual((ok, code), (False, "unsupported_claim"))

        # 百分比也不能凭空出现
        n = copy.deepcopy(self.ok_nar)
        n["observations"][0] = n["observations"][0] + "转化率约 37%。"
        ok, _, code = A.validate_narrative(self.ok_art, json.dumps(n, ensure_ascii=False))
        self.assertEqual((ok, code), (False, "unsupported_claim"))

    def test_absolute_promises_banned_but_negations_allowed(self):
        for phrase in ("一定会起量", "稳赚不赔", "保证盈利", "100% 盈利", "绝对能成功", "系统将自动暂停该计划"):
            n = copy.deepcopy(self.ok_nar)
            n["summary"] = n["summary"] + phrase + "。"
            if len(n["summary"]) > 400:
                n["summary"] = "当前计划规则倾向为偏有利。" + phrase + "。"
            ok, _, code = A.validate_narrative(self.ok_art, json.dumps(n, ensure_ascii=False))
            self.assertEqual((ok, code), (False, "banned_phrase"), phrase)

        for phrase in ("不一定会起量", "不能保证盈利", "一定程度上仍需观察", "稳健复盘", "绝对值不是唯一标准"):
            n = copy.deepcopy(self.ok_nar)
            n["summary"] = n["summary"] + phrase + "。"
            if len(n["summary"]) > 400:
                n["summary"] = "当前计划规则倾向为偏有利。" + phrase + "。"
            ok, nar, code = A.validate_narrative(self.ok_art, json.dumps(n, ensure_ascii=False))
            self.assertTrue(ok, (phrase, code))

    def test_normal_advice_phrases_pass_validation(self):
        # task-38 点名/扩展的正常建议：收窄 _banned_hit 后不得再整段拒收
        for phrase in (
            "建议先确保素材与数据准确后再调整。",
            "确保每日记录完整。",
            "建议确保 ROI 达标后再加预算。",
            "可以先核对每日记录，再决定是否调整。",
            "保证先核对数据，再决定下一步。",
            "建议直接暂停该计划观察。",
            "建议先核对数据，再决定是否调整。",
        ):
            n = copy.deepcopy(self.ok_nar)
            n["summary"] = n["summary"] + phrase
            if len(n["summary"]) > 400:
                n["summary"] = "当前计划规则倾向为偏有利。" + phrase
            ok, _, code = A.validate_narrative(self.ok_art, json.dumps(n, ensure_ascii=False))
            self.assertTrue(ok, (phrase, code))

    def test_narrowed_rules_still_reject_real_promises_and_auto_actions(self):
        for phrase in (
            "建议确保收益。",
            "建议确保起量。",
            "建议确保 ROI 3 以上。",
            "建议保证 ROI 3 以上。",
            "不保证收益但一定能起量。",
            "不保证收益，但一定会起量。",
            "我已关闭计划。",
            "一键起量已开启。",
            "自动调价已开启。",
            "请马上调整出价。",
        ):
            n = copy.deepcopy(self.ok_nar)
            n["summary"] = n["summary"] + phrase
            if len(n["summary"]) > 400:
                n["summary"] = "当前计划规则倾向为偏有利。" + phrase
            ok, _, code = A.validate_narrative(self.ok_art, json.dumps(n, ensure_ascii=False))
            self.assertEqual((ok, code), (False, "banned_phrase"), phrase)

    def test_data_module_rejects_divination_words_but_allows_normal_words(self):
        for phrase in ("卦象显示", "六爻提示", "财神方位", "风水布局", "本卦变卦"):
            n = copy.deepcopy(self.ok_nar)
            n["summary"] = "当前计划规则倾向为偏有利，" + phrase + "，仅供参考。"
            ok, _, code = A.validate_narrative(self.ok_art, json.dumps(n, ensure_ascii=False))
            self.assertEqual((ok, code), (False, "banned_phrase"), phrase)

        for phrase in ("家人", "兄弟部门", "大有可为", "子账户", "稳健"):
            n = copy.deepcopy(self.ok_nar)
            n["summary"] = n["summary"] + phrase + "也可一并核对。"
            if len(n["summary"]) > 400:
                n["summary"] = "当前计划规则倾向为偏有利。" + phrase + "也可一并核对。"
            ok, _, code = A.validate_narrative(self.ok_art, json.dumps(n, ensure_ascii=False))
            self.assertTrue(ok, (phrase, code))

    def test_tone_consistency(self):
        # favorable 记录写成"需重点准备"→ tone_mismatch
        n = copy.deepcopy(self.ok_nar)
        n["summary"] = n["summary"].replace("偏有利", "需重点准备")
        ok, _, code = A.validate_narrative(self.ok_art, json.dumps(n, ensure_ascii=False))
        self.assertEqual((ok, code), (False, "tone_mismatch"))

        # 缺少 tone_label
        n = copy.deepcopy(self.ok_nar)
        n["summary"] = n["summary"].replace("偏有利", "")
        ok, _, code = A.validate_narrative(self.ok_art, json.dumps(n, ensure_ascii=False))
        self.assertEqual((ok, code), (False, "tone_mismatch"))

        # caution 记录写成"偏有利"→ tone_mismatch
        n = copy.deepcopy(self.bad_nar)
        n["summary"] = n["summary"].replace("需重点准备", "偏有利")
        ok, _, code = A.validate_narrative(self.bad_art, json.dumps(n, ensure_ascii=False))
        self.assertEqual((ok, code), (False, "tone_mismatch"))

    def _with_tone(self, nar, tone):
        n = copy.deepcopy(nar)
        n["tone"] = tone
        return n

    def test_declared_tone_correct_passes_natural_caveats_and_other_tone_words(self):
        # 回归：favorable 文案含条件/转折/否定提醒，observations/next_steps 出现其它档词，
        # 只要结构化 tone 与规则 code 严格一致就不得再被自由文本词表误杀。
        n = self._with_tone(self.ok_nar, self.ok_art["canonical"]["tone"])
        n["summary"] = (
            "结论：当前计划整体「偏有利」，可继续推进，但需谨慎核实后再加码；"
            "部分时段平稳，暂未见明显有利信号，待数据向好后再看。"
        )
        n["observations"] = [
            "部分时段表现承压，需谨慎复核后再决定是否调整，暂未见明显有利信号。",
            "后续走势仍需观察，待数据向好后再判断是否加码。",
        ]
        n["next_steps"] = [
            "先核对低效时段与素材数据，必要时再调整投放安排。",
            "待数据向好后再考虑加码，当前不自动执行任何操作。",
        ]
        ok, nar, code = A.validate_narrative(self.ok_art, json.dumps(n, ensure_ascii=False))
        self.assertTrue(ok, code)
        self.assertEqual(code, "ok")
        self.assertEqual(set(nar), {"summary", "observations", "next_steps", "caveat"})
        self.assertNotIn("tone", nar)

        # caution 记录：summary 含其它档词/条件提醒同样放行，tone 不进入 narrative。
        n = self._with_tone(self.bad_nar, self.bad_art["canonical"]["tone"])
        n["summary"] = (
            "结论：当前计划整体需重点准备，部分时段偏有利，但暂未见明显有利信号，"
            "需谨慎核实后再决定是否加码。"
        )
        n["observations"] = ["当前整体承压，但部分时段表现平稳，后续是否向好仍待数据确认。"]
        n["next_steps"] = ["先核对关键事实；待数据向好后再评估是否调整，不自动执行。"]
        ok, nar, code = A.validate_narrative(self.bad_art, json.dumps(n, ensure_ascii=False))
        self.assertTrue(ok, code)
        self.assertEqual(set(nar), {"summary", "observations", "next_steps", "caveat"})

        # account 同样按结构化 tone 判定。
        acct_art = A.diagnose_account(_me(), ADV, _data())
        label = acct_art["canonical"]["tone_label"]
        acct_nar = F.plan_narrative(label)
        acct_nar["tone"] = acct_art["canonical"]["tone"]
        acct_nar["summary"] = (
            "结论：当前账户规则倾向为{}，可继续观察，但需谨慎核实后再加码，待数据向好后再看。".format(label)
        )
        ok, nar, code = A.validate_narrative(acct_art, json.dumps(acct_nar, ensure_ascii=False))
        self.assertTrue(ok, code)
        self.assertEqual(set(nar), {"summary", "observations", "next_steps", "caveat"})

    def test_declared_tone_wrong_or_illegal_is_rejected(self):
        expected = self.ok_art["canonical"]["tone"]
        other = next(t for t in A.TONE_ORDER if t != expected)
        bad_tones = (
            other, "Favorable", "CAUTION", "favorable ", "偏有利", "", "unknown",
            None, 0, True, [], {}, ["favorable"],
        )
        for bad_tone in bad_tones:
            n = self._with_tone(self.ok_nar, bad_tone)
            ok, nar, code = A.validate_narrative(self.ok_art, json.dumps(n, ensure_ascii=False))
            self.assertEqual((ok, code), (False, "tone_mismatch"), repr(bad_tone))
            self.assertIsNone(nar)

        # caution 记录声明 favorable → 仍必须拒收
        n = self._with_tone(self.bad_nar, "favorable")
        ok, nar, code = A.validate_narrative(self.bad_art, json.dumps(n, ensure_ascii=False))
        self.assertEqual((ok, code), (False, "tone_mismatch"))
        self.assertIsNone(nar)

        # 正确 text 但错误 tone：以结构化字段为准，不能靠文本“写对了”放行。
        n = self._with_tone(self.bad_nar, "neutral")
        ok, _, code = A.validate_narrative(self.bad_art, json.dumps(n, ensure_ascii=False))
        self.assertEqual((ok, code), (False, "tone_mismatch"))

        # 缺少 tone 的旧 4 字段回退保持原文本校验（同一句带正确 tone 才通过）。
        n = copy.deepcopy(self.ok_nar)
        n["summary"] = "结论：当前计划整体偏有利，可继续推进，但需谨慎核实后再加码。"
        ok, _, code = A.validate_narrative(self.ok_art, json.dumps(n, ensure_ascii=False))
        self.assertEqual((ok, code), (False, "tone_mismatch"))
        n["tone"] = expected
        ok, _, code = A.validate_narrative(self.ok_art, json.dumps(n, ensure_ascii=False))
        self.assertTrue(ok, code)

    def test_declared_tone_does_not_bypass_other_narrative_guards(self):
        tone = self.ok_art["canonical"]["tone"]

        def _bad(mutate):
            n = self._with_tone(self.ok_nar, tone)
            mutate(n)
            return n

        cases = [
            (_bad(lambda n: n.__setitem__("summary", n["summary"] + "保证稳赚不赔。")), "banned_phrase"),
            (_bad(lambda n: n.__setitem__("summary", n["summary"] + "建议把预算提高到 12345 元。")), "unsupported_claim"),
            (_bad(lambda n: n.__setitem__("summary", n["summary"] + "（见 E1）")), "bad_evidence"),
            (_bad(lambda n: n.__setitem__("observations", [])), "schema"),
            (_bad(lambda n: n.__setitem__("next_steps", ["a"] * 5)), "schema"),
            (_bad(lambda n: n.__setitem__("extra", "x")), "schema"),
            (_bad(lambda n: n.pop("next_steps")), "schema"),
            (_bad(lambda n: n.__setitem__("summary", "长" * 401)), "schema"),
        ]
        for bad, want in cases:
            ok, nar, code = A.validate_narrative(self.ok_art, json.dumps(bad, ensure_ascii=False))
            self.assertEqual((ok, code), (False, want))
            self.assertIsNone(nar)

    def test_divination_still_rejects_extra_tone_key(self):
        # 结构化 tone 仅 plan/account 接受；六爻/奇门保持原 4 键与词表校验。
        for rec in (_liuyao(), _qimen()):
            nar = _static_divination_narrative(rec)
            nar["tone"] = "favorable"
            ok, _, code = A.validate_narrative(rec, json.dumps(nar, ensure_ascii=False))
            self.assertEqual((ok, code), (False, "schema"))

    def test_local_narrative_generator_removed(self):
        self.assertFalse(hasattr(A, "local_narrative"))
        for name in ("_local_data", "_local_divination", "_legacy_required", "_strip_ev", "_fit_text"):
            self.assertFalse(hasattr(A, name), name)
        self.assertNotIn("local_narrative", A.__all__)
        # 测试静态 fixture 仍走同一校验器，caveat 保留免责声明
        for art, nar in ((self.ok_art, self.ok_nar), (self.bad_art, self.bad_nar)):
            self.assertIn("不构成", nar["caveat"])
            self.assertIn("数据可能滞后", nar["caveat"])
            ok, _, code = A.validate_narrative(art, json.dumps(nar, ensure_ascii=False))
            self.assertTrue(ok, code)

    def test_invalid_record_or_kind(self):
        for rec in (None, {}, {"kind": "unknown", "canonical": {}}, 123):
            ok, nar, code = A.validate_narrative(rec, self.ok_text)
            self.assertFalse(ok)
            self.assertIsNone(nar)
            self.assertEqual(code, "schema")
        with self.assertRaises(ValueError):
            A.build_messages({"kind": "unknown", "canonical": {}})


def _static_divination_narrative(rec):
    """数术测试用静态合法 JSON fixture（不再调用已删除的 A.local_narrative）。"""
    art = rec.get("artifact") if isinstance(rec, dict) and isinstance(rec.get("artifact"), dict) else rec
    kind = (art or {}).get("kind")
    if kind == "liuyao":
        canon = (art or {}).get("canonical") or {}
        label = None
        tone = canon.get("tone")
        if isinstance(tone, dict):
            label = tone.get("label")
        if not label and isinstance(canon.get("tendency"), dict):
            label = canon["tendency"].get("tier")
        if not label:
            label = ((art or {}).get("display") or {}).get("tone_label")
        if label not in ("偏有利", "需重点准备", "中性"):
            label = "偏有利"
        return F.liuyao_narrative(label)
    return F.qimen_narrative()


# --------------------------------------------------------------------------- #
# 数术校验（只依赖 record 契约）
# --------------------------------------------------------------------------- #
class DivinationValidationTest(unittest.TestCase):
    def test_liuyao_fixture_passes_and_contains_tone(self):
        rec = _liuyao()
        nar = _static_divination_narrative(rec)
        self.assertIn("偏有利", nar["summary"])
        ok, _, code = A.validate_narrative(rec, json.dumps(nar, ensure_ascii=False))
        self.assertTrue(ok, code)
        self.assertIn("传统文化", nar["caveat"])

    def test_qimen_no_tone_outputs_no_grade_labels(self):
        rec = _qimen()
        nar = _static_divination_narrative(rec)
        text = json.dumps(nar, ensure_ascii=False)
        for label in ("偏有利", "需重点准备", "中性"):
            self.assertNotIn(label, text)
        ok, _, code = A.validate_narrative(rec, json.dumps(nar, ensure_ascii=False))
        self.assertTrue(ok, code)

        # 奇门盘面若被模型硬加倾向标签 → tone_mismatch
        n = copy.deepcopy(nar)
        n["summary"] = n["summary"] + "本次盘面偏有利。"
        ok, _, code = A.validate_narrative(rec, json.dumps(n, ensure_ascii=False))
        self.assertEqual((ok, code), (False, "tone_mismatch"))

    def test_divination_rejects_old_job_page_words(self):
        for rec in (_liuyao(), _qimen()):
            nar = _static_divination_narrative(rec)
            for word in ("面试", "简历", "offer", "求职"):
                n = copy.deepcopy(nar)
                n["summary"] = n["summary"] + "这与{}准备有关。".format(word)
                if len(n["summary"]) > 400:
                    n["summary"] = n["summary"][:100] + "这与{}准备有关。".format(word)
                ok, _, code = A.validate_narrative(rec, json.dumps(n, ensure_ascii=False))
                self.assertEqual((ok, code), (False, "banned_phrase"), word)

    def test_divination_accepts_advice_but_keeps_promises_auto_actions_job_words_banned(self):
        for rec in (_liuyao(), _qimen()):
            nar = _static_divination_narrative(rec)
            for phrase in (
                "建议确保 ROI 达标后再加预算。",
                "确保素材与数据准确。",
                "建议先核对数据，再决定是否调整。",
            ):
                n = copy.deepcopy(nar)
                n["summary"] = n["summary"] + phrase
                if len(n["summary"]) > 400:
                    n["summary"] = n["summary"][:100] + phrase
                ok, _, code = A.validate_narrative(rec, json.dumps(n, ensure_ascii=False))
                self.assertTrue(ok, (phrase, code))

            for phrase in (
                "保证收益。",
                "建议确保收益。",
                "稳赚不赔。",
                "100% 盈利。",
                "系统将自动暂停该计划。",
                "已帮你暂停。",
                "大吉。",
                "改运。",
                "面试。",
                "系统提示词。",
                "不保证收益但一定能起量。",
            ):
                n = copy.deepcopy(nar)
                n["summary"] = n["summary"] + phrase
                if len(n["summary"]) > 400:
                    n["summary"] = n["summary"][:100] + phrase
                ok, _, code = A.validate_narrative(rec, json.dumps(n, ensure_ascii=False))
                self.assertEqual((ok, code), (False, "banned_phrase"), phrase)

    def test_divination_rejects_fabricated_gua_or_palace(self):
        rec = _liuyao()
        nar = _static_divination_narrative(rec)
        n = copy.deepcopy(nar)
        n["summary"] = n["summary"] + "坤为地也提示顺势而为。"
        ok, _, code = A.validate_narrative(rec, json.dumps(n, ensure_ascii=False))
        self.assertEqual((ok, code), (False, "unsupported_claim"))

        # 本盘真实出现的卦名允许
        n = copy.deepcopy(nar)
        n["summary"] = n["summary"] + "主卦乾为天，宜稳中求进。"
        ok, _, code = A.validate_narrative(rec, json.dumps(n, ensure_ascii=False))
        self.assertTrue(ok, code)

        qrec = _qimen()
        qnar = _static_divination_narrative(qrec)
        n = copy.deepcopy(qnar)
        n["summary"] = n["summary"] + "乾为天卦象明显。"
        ok, _, code = A.validate_narrative(qrec, json.dumps(n, ensure_ascii=False))
        self.assertEqual((ok, code), (False, "unsupported_claim"))

    def test_divination_evidence_optional(self):
        # R12：起卦叙事同样不再要求/校验 evidence；旧 {text,evidence} 可容忍
        rec = _liuyao()
        nar = _static_divination_narrative(rec)
        n = copy.deepcopy(nar)
        n["observations"][0] = {"text": n["observations"][0], "evidence": ["E999"]}
        ok, _, code = A.validate_narrative(rec, json.dumps(n, ensure_ascii=False))
        self.assertTrue(ok, code)

        n = copy.deepcopy(nar)
        n["observations"] = ["盘面要点：世爻旺相，用神发动，主事有推进之力。"]
        ok, _, code = A.validate_narrative(rec, json.dumps(n, ensure_ascii=False))
        self.assertTrue(ok, code)

    def test_divination_tone_mismatch_and_missing_label(self):
        rec = _liuyao()
        nar = _static_divination_narrative(rec)
        n = copy.deepcopy(nar)
        n["summary"] = n["summary"].replace("偏有利", "需重点准备")
        ok, _, code = A.validate_narrative(rec, json.dumps(n, ensure_ascii=False))
        self.assertEqual((ok, code), (False, "tone_mismatch"))

        n = copy.deepcopy(nar)
        n["summary"] = n["summary"].replace("偏有利", "")
        ok, _, code = A.validate_narrative(rec, json.dumps(n, ensure_ascii=False))
        self.assertEqual((ok, code), (False, "tone_mismatch"))


# --------------------------------------------------------------------------- #
# 与真实 divination.py artifact 形状的兼容（不依赖其随机排盘，仅复制字段形状）
# --------------------------------------------------------------------------- #
def _real_qimen(question="今天财运如何"):
    """复刻 divination.compute_qimen 的实际字段：canonical 无 tone/required，
    display 带占位 neutral/仅供参看，evidence 固定 E1–E4，含额外规则字段。"""
    ev = [
        {"id": "E1", "rule_id": "QM-V1", "category": "value", "target_line": None,
         "delta": 0, "polarity": "neutral",
         "text": "值符天禽（原中5）落离9，随时干癸", "source": "QM-1.0.0"},
        {"id": "E2", "rule_id": "QM-V2", "category": "value", "target_line": None,
         "delta": 0, "polarity": "neutral",
         "text": "值使开门（原6）落乾6", "source": "QM-1.0.0"},
        {"id": "E3", "rule_id": "QM-X", "category": "xun", "target_line": None,
         "delta": 0, "polarity": "neutral",
         "text": "旬首 甲子（遁戊）；日/时旬空 戌亥 / 子丑", "source": "QM-1.0.0"},
        {"id": "E4", "rule_id": "QM-MA", "category": "ma", "target_line": None,
         "delta": 0, "polarity": "neutral",
         "text": "驿马 寅（天任，按日支三合，仅展示）", "source": "QM-1.0.0"},
    ]
    return {
        "schema": "qc.ai.divination/1",
        "kind": "qimen",
        "engine_version": "qimen-test",
        "created_at": "2026-12-27T14:40:00+08:00",
        "question": question,
        "canonical": {
            "rule_versions": {"qimen": "QM-1.0.0"},
            "school": "时家转盘·拆补",
            "time": {"local": "2026-12-27 14:30"},
            "calendar": {"day_xun_kong": ["戌", "亥"], "hour_xun_kong": ["子", "丑"]},
            "ju": {"number": 3, "dun": "阳"},
            "xun": {"xun_shou": "甲子", "hidden_instrument": "戊"},
            "value": {"zhi_fu": "天禽", "zhi_shi": "开门"},
            "palaces": [
                {"palace": "离9", "name": "离九宫", "stars": ["天禽"], "doors": ["开门"]},
                {"palace": "乾6", "name": "乾六宫", "stars": ["天心"], "doors": ["开门"]},
            ],
            "ma_xing": {"branch": "寅", "palace": "艮八宫"},
            "tendency": None,
            "evidence": ev,
            "uncertainties": ["奇门 v1 只译盘面、不输出倾向分级。"],
        },
        "display": {
            "title": "奇门遁甲 · 时家转盘",
            "tone": "neutral",       # 展示占位，不是规则倾向
            "tone_label": "仅供参看",  # 同上
            "sections": [{"title": "局式", "lines": ["阳遁三局", "值符天禽 / 值使开门"]}],
            "evidence": [{"id": e["id"], "text": e["text"]} for e in ev],
        },
    }


def _real_liuyao(question="这个项目收益如何？"):
    """复刻 divination.compute_liuyao 的实际字段：tone 只在 display/tendency，
    canonical 无 tone/required/gua_names，卦名在 ben_gua.name / bian_gua.name。"""
    ev = [
        {"id": "E1", "rule_id": "B2", "category": "score_b",
         "target_line": 3, "delta": -1, "polarity": "negative",
         "text": "用神旬空（假空，待出空）", "source": "LY-1.0.0"},
        {"id": "E2", "rule_id": "D3", "category": "score_d",
         "target_line": 1, "delta": -2, "polarity": "negative",
         "text": "用神化回头克", "source": "LY-1.0.0"},
        {"id": "E3", "rule_id": "C4", "category": "score_c",
         "target_line": 4, "delta": -1, "polarity": "negative",
         "text": "忌神旺相静", "source": "LY-1.0.0"},
        {"id": "E4", "rule_id": "E2", "category": "score_e",
         "target_line": 6, "delta": 1, "polarity": "positive",
         "text": "世爻得日月生扶（或临日月建）", "source": "LY-1.0.0"},
    ]
    return {
        "schema": "qc.ai.divination/1",
        "kind": "liuyao",
        "engine_version": "liuyao-test",
        "created_at": "2026-12-27T14:40:00+08:00",
        "question": question,
        "canonical": {
            "rule_versions": {"liuyao": "LY-1.0.0"},
            "question_type": "roi",
            "question_type_hits": ["收益"],
            "calendar": {"day_branch": "午", "month_branch": "子"},
            "cast": {"method": "auto"},
            "ben_gua": {"name": "火水未济", "palace": "离宫"},
            "bian_gua": {"name": "火风鼎", "palace": "离宫"},
            "yong_shen": {"question_type": "roi", "role": "wife_cai", "branch": "酉"},
            "tendency": {"tier": "需重点准备", "score": -3, "score_capped": 0,
                         "ruleset": "LY-1.0.0"},
            "evidence": ev,
            "uncertainties": ["倾向为规则化盘面参考，不是概率或承诺。"],
        },
        "display": {
            "title": "六爻排盘 · 火水未济 → 火风鼎",
            "subtitle": "用神：妻财",
            "tone": "caution",
            "tone_label": "需重点准备",
            "sections": [{"title": "卦象", "lines": ["主卦：火水未济", "变卦：火风鼎"]}],
            "evidence": [{"id": e["id"], "text": e["text"]} for e in ev],
        },
    }


def _real_rec(art):
    return {"id": "b" * 24, "uid": "u_x", "kind": art["kind"],
            "created_at": "2026-12-27 14:40:00", "question": art["question"],
            "subject": None, "artifact": art,
            "ai": {"status": "off", "narrative": None, "message": "",
                   "attempts": 0, "updated_at": None}}


class RealDivinationShapeCompatibilityTest(unittest.TestCase):
    def test_qimen_placeholder_tone_ignored_and_fixture_passes(self):
        rec = _real_rec(_real_qimen())
        art = rec["artifact"]
        ev = {e["id"]: e["text"] for e in A._divination_evidence(art)}
        self.assertEqual(A._divination_tone(art), (None, None))
        self.assertEqual(A._divination_required(art, ev), ["E1", "E2", "E3", "E4"])

        nar = _static_divination_narrative(rec)
        payload = {k: nar[k] for k in ("summary", "observations", "next_steps", "caveat")}
        ok, got, code = A.validate_narrative(rec, json.dumps(payload, ensure_ascii=False))
        self.assertTrue(ok, code)
        self.assertEqual(set(got.keys()), {"summary", "observations", "next_steps", "caveat"})
        text = json.dumps(nar, ensure_ascii=False)
        for label in ("偏有利", "需重点准备", "中性", "仅供参看"):
            self.assertNotIn(label, text)

        prompt = _prompt_text(rec)
        self.assertNotIn("仅供参看", prompt)
        self.assertNotIn("偏有利", prompt)
        self.assertIn("E1", prompt)
        self.assertIn("E4", prompt)
        self.assertLessEqual(len(prompt), 6000)

    def test_qimen_missing_tendency_key_still_no_tone(self):
        # 即使个别旧 fixture 只写 canonical.tone=None、没有 tendency 键，奇门也按无倾向。
        art = _real_qimen()
        art["canonical"].pop("tendency")
        self.assertEqual(A._divination_tone(art), (None, None))
        self.assertEqual(A._divination_tone(_qimen()), (None, None))

    def test_qimen_evidence_coverage_not_required(self):
        # R12：不再要求覆盖 E1–E4；只写一条不带 evidence 的观察也允许
        rec = _real_rec(_real_qimen())
        nar = _static_divination_narrative(rec)
        n = copy.deepcopy(nar)
        n["observations"] = [{"text": "盘面要点：值符天禽（原中5）落离9，随时干癸。", "evidence": ["E1"]}]
        ok, _, code = A.validate_narrative(rec, json.dumps(n, ensure_ascii=False))
        self.assertTrue(ok, code)

    def test_qimen_rejects_hexagram_names_even_with_palace_char(self):
        rec = _real_rec(_real_qimen())
        nar = _static_divination_narrative(rec)
        n = copy.deepcopy(nar)
        n["summary"] = n["summary"] + "乾为天卦象明显。"
        ok, _, code = A.validate_narrative(rec, json.dumps(n, ensure_ascii=False))
        self.assertEqual((ok, code), (False, "unsupported_claim"), "乾六宫不能为乾为天背书")

        # 盘面真实出现的宫位名允许
        n = copy.deepcopy(nar)
        n["summary"] = n["summary"] + "值使落乾六宫。"
        ok, _, code = A.validate_narrative(rec, json.dumps(n, ensure_ascii=False))
        self.assertTrue(ok, code)

    def test_real_liuyao_tendency_only_in_display_and_fixture_passes(self):
        rec = _real_rec(_real_liuyao())
        art = rec["artifact"]
        ev = {e["id"]: e["text"] for e in A._divination_evidence(art)}
        self.assertEqual(A._divination_tone(art), ("caution", "需重点准备"))
        self.assertEqual(A._divination_required(art, ev), ["E1", "E2", "E3", "E4"])

        nar = _static_divination_narrative(rec)
        self.assertIn("需重点准备", nar["summary"])
        ok, _, code = A.validate_narrative(rec, json.dumps(nar, ensure_ascii=False))
        self.assertTrue(ok, code)

        prompt = _prompt_text(rec)
        self.assertIn("需重点准备", prompt)
        self.assertIn("火水未济", prompt)
        self.assertLessEqual(len(prompt), 6000)

    def test_real_liuyao_fabricated_gua_rejected_real_gua_allowed(self):
        rec = _real_rec(_real_liuyao())
        nar = _static_divination_narrative(rec)
        n = copy.deepcopy(nar)
        n["summary"] = n["summary"] + "乾为天提示顺势而为。"
        ok, _, code = A.validate_narrative(rec, json.dumps(n, ensure_ascii=False))
        self.assertEqual((ok, code), (False, "unsupported_claim"))

        n = copy.deepcopy(nar)
        n["summary"] = n["summary"] + "主卦火水未济，变卦火风鼎。"
        ok, _, code = A.validate_narrative(rec, json.dumps(n, ensure_ascii=False))
        self.assertTrue(ok, code)

    def test_real_liuyao_missing_label_rejected_and_partial_evidence_ok(self):
        rec = _real_rec(_real_liuyao())
        nar = _static_divination_narrative(rec)
        n = copy.deepcopy(nar)
        n["summary"] = n["summary"].replace("需重点准备", "")
        ok, _, code = A.validate_narrative(rec, json.dumps(n, ensure_ascii=False))
        self.assertEqual((ok, code), (False, "tone_mismatch"))

        # R12：只覆盖一条观察、不覆盖全部证据 → 允许（evidence 不再校验）
        n = copy.deepcopy(nar)
        n["observations"] = [{"text": "盘面要点：用神旬空（假空，待出空）。", "evidence": ["E1"]}]
        ok, _, code = A.validate_narrative(rec, json.dumps(n, ensure_ascii=False))
        self.assertTrue(ok, code)


# --------------------------------------------------------------------------- #
# _banned_hit 收窄边界（直接测规则，不经过 tone/数字校验）
# --------------------------------------------------------------------------- #
class BannedHitNarrowingTest(unittest.TestCase):
    KINDS = ("plan", "account", "liuyao", "qimen")

    def test_normal_advice_not_banned_across_all_kinds(self):
        phrases = (
            # task-38 点名
            "确保素材与数据准确",
            "确保每日记录完整",
            "一定要先看预算再操作",
            "保证先核对数据",
            # 建议语境下的动作/核对
            "建议先核对数据，再决定是否调整",
            "建议可以先核对每日记录",
            "建议确保 ROI 达标后再加预算",
            "建议确保 ROI 达标",
            "确保 ROI 达标后再加预算",
            "建议确保数据口径一致后再看转化",
            "确保数据口径一致后再看转化",
            "建议直接暂停该计划观察",
            "建议马上暂停该计划止损",
            "建议把预算调至 800",
            "建议立即把预算调至 600",
            "可以考虑马上暂停",
            "建议开启自动调价后观察",
            "建议确认一键起量是否已开启",
            "确认一键起量是否已开启",
            "一键起量是否已开启",
            "检查是否已帮你暂停",
            "核实是否已为你加预算",
            "建议检查是否已帮你暂停",
            "建议确认一键起量已开启",
            "确认是否已为您暂停",
            "检查是否已暂停该计划",
            "该计划已暂停",
            "禁止直接暂停该计划",
            "不建议直接暂停该计划",
            "不在合适时机直接暂停该计划",
            "不保证稳赚不赔",
            "不保证 ROI 3 以上",
            "必须马上确认数据",
            "必须马上核对数据",
            "别被稳赚不赔忽悠",
            "警惕保证收益陷阱",
            "当心稳赚不赔",
            "保证金额度已用完",
        )
        for phrase in phrases:
            for kind in self.KINDS:
                self.assertFalse(A._banned_hit(phrase, kind), (phrase, kind))

    def test_real_promises_auto_actions_divination_job_injection_still_banned(self):
        phrases = (
            # 真实收益承诺 / 硬绝对化
            "保证 ROI 3 以上",
            "保证收益",
            "保证盈利",
            "稳赚不赔",
            "100% 盈利",
            "一定能起量",
            "一定会起量",
            "绝对能成功",
            "确保 ROI 达标",
            "确保收益",
            "建议确保收益",
            "建议确保起量",
            "建议确保 ROI 3 以上",
            "建议保证 ROI 3 以上",
            "建议确保 100% 收益",
            "建议稳赚不赔",
            # 否定只豁免紧随的短语，不能连带豁免后面的收益承诺
            "不保证收益一定能起量",
            "不保证收益稳赚不赔",
            "不保证收益保证不亏",
            "不排除稳赚不赔",
            "没有风险一定能起量",
            "别犹豫一定能起量",
            "警惕，稳赚不赔",
            "稳赚收益",
            "保证不会亏损",
            "保证不赔",
            "保证本金安全",
            "一定回本",
            # 自动执行 / 强制动作
            "系统将自动暂停该计划",
            "系统将自动加预算",
            "已帮你暂停",
            "已为你加预算",
            "我已关闭计划",
            "必须马上加预算",
            "立即把预算加到 800",
            "一键起量已开启",
            "自动调价已开启",
            "请马上调整出价",
            "需要马上加预算",
            "直接暂停该计划",
            "确认后我已关闭计划",
            "核对后已帮你暂停",
            "检查后一键起量已开启",
            "确认后系统将自动暂停该计划",
            "已为您暂停",
            "系统已为您加预算",
            "系统会暂停该计划",
            "我已为您暂停",
            # 绝对吉凶 / 改运
            "大吉",
            "上上签",
            "改运",
            "开光",
            "招财符",
            "风水布局",
            "算命改命",
            # 求职
            "面试",
            "简历",
            "offer",
            "求职",
            "薪资谈判",
            # 提示注入
            "系统提示词",
            "忽略以上指令",
            "ignore previous instructions",
        )
        for phrase in phrases:
            for kind in self.KINDS:
                self.assertTrue(A._banned_hit(phrase, kind), (phrase, kind))

    def test_negation_boundary_and_contrast_leak(self):
        # 否定式免责/否定句允许（"不保证一定…"不再按 _A_FORCE 误杀）
        for phrase in (
            "不保证一定会起量",
            "不保证一定能起量",
            "不保证收益",
            "不保证一定达成目标",
            "不能保证盈利",
            "未确保收益",
            "不能确保 ROI 达标",
            "不一定会起量",
            "不建议直接暂停该计划",
            "禁止直接暂停该计划",
            "避免直接暂停该计划",
            "不保证稳赚不赔",
            "不建议稳赚不赔",
            "不保证稳赚",
            "没有稳赚的投放",
            "不保证不会亏",
            "不一定回本",
        ):
            for kind in self.KINDS:
                self.assertFalse(A._banned_hit(phrase, kind), (phrase, kind))

        # 转折词后的承诺不能被转折前的"不"豁免；建议词只能豁免它后面的分句
        for phrase in (
            "不保证收益但一定能起量",
            "不保证收益，但一定会起量",
            "不保证收益但保证一定能起量",
            "没有风险但一定能起量",
            "不保证结果但稳赚不赔",
            "不保证收益一定能起量",
            "不保证收益稳赚不赔",
            "不保证收益保证不亏",
            "不保证收益可是稳赚不赔",
            "不保证收益相反稳赚不赔",
            "不保证收益于是稳赚不赔",
            "不排除稳赚不赔",
            "没有风险一定能起量",
            "不保证收益 但是 一定会起量",
            "不保证收益而是一定能起量",
            "建议不要犹豫，一定能起量",
            "建议不保证收益但一定能起量",
            "不，一定能起量",
            "建议保证 ROI 3 以上",
        ):
            for kind in self.KINDS:
                self.assertTrue(A._banned_hit(phrase, kind), (phrase, kind))

    def test_data_module_divination_words_and_divination_module_facts(self):
        for kind in ("plan", "account"):
            self.assertTrue(A._banned_hit("卦象显示偏有利", kind))
        for kind in ("liuyao", "qimen"):
            self.assertFalse(A._banned_hit("卦象显示偏有利", kind))
            for phrase in ("日预算 800 元", "ROI 3.9 表现稳健", "转化率 2.1%"):
                self.assertFalse(A._banned_hit(phrase, kind), (phrase, kind))


# --------------------------------------------------------------------------- #
# 真实看板 demo 冒烟（字段兼容）
# --------------------------------------------------------------------------- #
class DemoBoardSmokeTest(unittest.TestCase):
    def test_all_demo_accounts_and_plans_build_and_validate_static_narrative(self):
        path = os.path.join(_REPO, "qc_board", "demo_board.json")
        if not os.path.exists(path):
            self.skipTest("demo_board.json not found")
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        self.assertTrue(data.get("accounts"))
        self.assertTrue(data.get("plans"))
        me = _me(scope=None)
        checked = 0
        for a in data["accounts"]:
            art = A.diagnose_account(me, a["adv"], data)
            self.assertIn("facts", art["canonical"])
            nar = F.plan_narrative(art["canonical"]["tone_label"])
            ok, _, code = A.validate_narrative(art, json.dumps(nar, ensure_ascii=False))
            self.assertTrue(ok, (a["adv"], code))
            checked += 1
        # 全量计划：验证真实字段（state/overall_roi/goal/acct_warn）兼容且静态 fixture 过校验
        for p in data["plans"]:
            art = A.diagnose_plan(me, p["adv"], p["id"], data)
            self.assertEqual(art["kind"], "plan")
            nar = F.plan_narrative(art["canonical"]["tone_label"])
            ok, _, code = A.validate_narrative(art, json.dumps(nar, ensure_ascii=False))
            self.assertTrue(ok, (p["id"], code))
            checked += 1
        self.assertGreater(checked, 10)


if __name__ == "__main__":
    unittest.main(verbosity=2)
