#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""feishu_notify 单元测试：预警阈值 / 冷却静默 / 倒计时 / 周探测 / 卡片回退。"""
import json
import os
import sys
import tempfile
import unittest
from datetime import date, datetime
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import feishu_notify as fn  # noqa: E402
import quiet_hours as qh  # noqa: E402


def plan(**kw):
    base = {
        "adv": "1", "acct": "账户A", "id": "1001", "name": "达人02",
        "cost": 0.0, "gmv": 0.0, "pay_orders": 0.0,
        "overall_roi": 0.0, "net_roi": 0.0, "roi": 0.0, "goal": 2.0,
    }
    base.update(kw)
    return base


def account(adv="1", short="账户A", warn=2.0, balance=10000.0,
            budget_mode="day", budget=3000.0, hourly=None, cost=50.0, n_on=1):
    # v3.8.0：余额告警只对「有消耗或在投」的账户生效，所以默认给点消耗和在投计划数。
    return {
        "adv": adv, "short": short, "warn": warn,
        "bal": {"kind": "cash", "value": balance, "date": ""},
        "budget": {"mode": budget_mode, "value": budget},
        "cost": cost, "n_on": n_on,
        "hourly": hourly if hourly is not None else [{"cost": 0.0} for _ in range(24)],
    }


def data_of(plans=None, accounts=None, day="2026-12-08"):
    return {"day": day, "accounts": accounts or [], "plans": plans or []}


def cd_status(days, days_since=10.0, ok=True):
    if not ok:
        return {"ok": False, "error": "未找到令牌文件 /tmp/missing-token.json"}
    return {
        "ok": True, "obtained": 1000, "expires_at": 1000 + 30 * 86400,
        "remaining": days * 86400.0, "days_since": days_since,
        "obtained_str": "11-08 09:00", "expires_str": "12-08 09:00",
    }


class EmptyBurnTest(unittest.TestCase):
    def test_hit(self):
        alerts = fn.evaluate_alerts(data_of([plan(cost=80, gmv=0, pay_orders=0)]))
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["type"], "空烧")
        self.assertEqual(alerts[0]["level"], "P0")
        self.assertEqual(alerts[0]["ad_id"], "1001")
        self.assertEqual(alerts[0]["actions"][0]["act"], "pause")

    def test_not_hit_when_cost_below_or_has_order(self):
        for item in (plan(cost=79.99, gmv=0, pay_orders=0),
                     plan(cost=200, gmv=1, pay_orders=0),
                     plan(cost=200, gmv=0, pay_orders=1)):
            with self.subTest(item=item):
                alerts = fn.evaluate_alerts(data_of([item]))
                self.assertFalse([a for a in alerts if a["type"] == "空烧"])


class DragTest(unittest.TestCase):
    def test_boundary_075_no_alert(self):
        # 目标 2.0 → 阈值 1.5；恰好 1.5 不算「低于」
        alerts = fn.evaluate_alerts(data_of([plan(cost=100, gmv=150, roi=1.5)]))
        self.assertFalse([a for a in alerts if a["type"] == "拖累"])

    def test_below_075_alerts_p1(self):
        alerts = fn.evaluate_alerts(data_of([plan(cost=100, gmv=149, roi=1.49)]))
        drag = [a for a in alerts if a["type"] == "拖累"]
        self.assertEqual(len(drag), 1)
        self.assertEqual(drag[0]["level"], "P1")

    def test_no_cost_no_drag(self):
        alerts = fn.evaluate_alerts(data_of([plan(cost=0, gmv=0, roi=0)]))
        self.assertFalse([a for a in alerts if a["type"] == "拖累"])

    def test_per_type_cap_keeps_biggest_cost(self):
        items = [plan(id=str(i), name="P%d" % i, cost=i * 10, gmv=i * 5, roi=0.5)
                 for i in range(1, 13)]
        alerts = fn.evaluate_alerts(data_of(items))
        drags = [a for a in alerts if a["type"] == "拖累"]
        self.assertEqual(len(drags), fn.MAX_ALERTS_PER_TYPE)
        self.assertIn("P12", [a["plan"] for a in drags])
        self.assertNotIn("P1", [a["plan"] for a in drags])


class BalanceTest(unittest.TestCase):
    def test_below_absolute_line_is_p0(self):
        alerts = fn.evaluate_alerts(data_of(accounts=[account(balance=499)]))
        low = [a for a in alerts if a["type"] == "余额低"]
        self.assertEqual(len(low), 1)
        self.assertEqual(low[0]["level"], "P0")

    def test_below_daily_budget_is_p1(self):
        alerts = fn.evaluate_alerts(data_of(
            accounts=[account(balance=1000, budget_mode="day", budget=3000)]))
        low = [a for a in alerts if a["type"] == "余额低"]
        self.assertEqual(len(low), 1)
        self.assertEqual(low[0]["level"], "P1")

    def test_idle_account_no_balance_alert(self):
        # 今天 0 消耗、0 在投：余额 0 也不推，避免闲置账户每 4 小时刷一次
        alerts = fn.evaluate_alerts(data_of(
            accounts=[account(balance=0, cost=0, n_on=0)]))
        self.assertFalse([a for a in alerts if a["type"] == "余额低"])

    def test_healthy_balance_no_alert(self):
        alerts = fn.evaluate_alerts(data_of(
            accounts=[account(balance=5000, budget_mode="day", budget=3000)]))
        self.assertFalse([a for a in alerts if a["type"] == "余额低"])


class DropTest(unittest.TestCase):
    def _hourly(self, prev, cur):
        hourly = [{"cost": 0.0} for _ in range(24)]
        hourly[7] = {"cost": prev}
        hourly[8] = {"cost": cur}
        return hourly

    def test_drop_50_percent_hits(self):
        now = datetime(2026, 12, 8, 9, 10)
        data = data_of(accounts=[account(hourly=self._hourly(300, 150))], day="2026-12-08")
        alerts = fn.evaluate_alerts(data, now)
        self.assertEqual(len([a for a in alerts if a["type"] == "消耗异常"]), 1)

    def test_drop_49_percent_no_alert(self):
        now = datetime(2026, 12, 8, 9, 10)
        data = data_of(accounts=[account(hourly=self._hourly(300, 151))], day="2026-12-08")
        alerts = fn.evaluate_alerts(data, now)
        self.assertFalse([a for a in alerts if a["type"] == "消耗异常"])

    def test_old_day_not_judged(self):
        now = datetime(2026, 12, 8, 9, 10)
        data = data_of(accounts=[account(hourly=self._hourly(300, 0))], day="2026-12-07")
        alerts = fn.evaluate_alerts(data, now)
        self.assertFalse([a for a in alerts if a["type"] == "消耗异常"])


class CooldownQuietTest(unittest.TestCase):
    def _alerts(self):
        return [
            {"level": "P0", "type": "空烧", "acct": "A", "acct_adv": "1", "ad_id": "1"},
            {"level": "P1", "type": "拖累", "acct": "A", "acct_adv": "1", "ad_id": "2"},
        ]

    def test_cooldown_4h(self):
        state = {}
        now = datetime(2026, 12, 8, 10, 0)
        first = fn.select_sendable(self._alerts(), state=state, now=now, quiet=False)
        self.assertEqual(len(first), 2)
        fn.mark_sent(first, state, now)
        self.assertEqual(fn.select_sendable(self._alerts(), state=state,
                                            now=datetime(2026, 12, 8, 11, 0),
                                            quiet=False), [])
        # 恰好 4 小时：冷却条件为 < 4h，应重新放行
        again = fn.select_sendable(self._alerts(), state=state,
                                   now=datetime(2026, 12, 8, 14, 0), quiet=False)
        self.assertEqual(len(again), 2)

    def test_quiet_window_default_0000_to_0730(self):
        """默认静默 00:00–07:30（不跨零点）：23:59 可发；00:00–07:29 静默；07:30 恢复。"""
        with mock.patch.object(qh, "CONF_PATH", "/no/such/dir/qc-quiet-default.json"):
            self.assertFalse(fn.in_quiet_hours(datetime(2026, 12, 8, 23, 59)))
            self.assertTrue(fn.in_quiet_hours(datetime(2026, 12, 9, 0, 0)))
            self.assertTrue(fn.in_quiet_hours(datetime(2026, 12, 9, 3, 0)))
            self.assertTrue(fn.in_quiet_hours(datetime(2026, 12, 9, 7, 29)))
            self.assertFalse(fn.in_quiet_hours(datetime(2026, 12, 9, 7, 30)))
            self.assertFalse(fn.in_quiet_hours(datetime(2026, 12, 8, 22, 0)))

    def test_quiet_window_custom_cross_midnight(self):
        """网页可改：例如 23:00–08:00 跨零点。"""
        with mock.patch.object(fn, "quiet_settings",
                               return_value={"start": "23:00", "end": "08:00", "p0_bypass": True}):
            self.assertFalse(fn.in_quiet_hours(datetime(2026, 12, 8, 22, 59)))
            self.assertTrue(fn.in_quiet_hours(datetime(2026, 12, 8, 23, 0)))
            self.assertTrue(fn.in_quiet_hours(datetime(2026, 12, 9, 0, 0)))
            self.assertTrue(fn.in_quiet_hours(datetime(2026, 12, 9, 7, 59)))
            self.assertFalse(fn.in_quiet_hours(datetime(2026, 12, 9, 8, 0)))

    def test_p0_bypass_default_in_quiet_window(self):
        """默认 P0 穿透：静默时段只有 P0 能发；P1 静默且不记冷却，07:30 后补发。"""
        state = {}
        with mock.patch.object(fn, "quiet_settings",
                               return_value={"start": "00:00", "end": "07:30", "p0_bypass": True}):
            picked = fn.select_sendable(self._alerts(), state=state, now=datetime(2026, 12, 9, 3, 0))
            self.assertEqual([a["level"] for a in picked], ["P0"])
        morning = fn.select_sendable(self._alerts(), state=state, now=datetime(2026, 12, 9, 7, 30))
        self.assertEqual([a["level"] for a in morning], ["P0", "P1"])

    def test_p0_bypass_off_silences_all(self):
        """网页把「P0 穿透」关掉：静默时段全部级别都不发。"""
        with mock.patch.object(fn, "quiet_settings",
                               return_value={"start": "23:00", "end": "08:00", "p0_bypass": False}):
            for hh, mm in ((23, 7), (0, 0), (3, 0), (7, 59)):
                day = 8 if hh == 23 else 9
                picked = fn.select_sendable(self._alerts(), state={},
                                            now=datetime(2026, 12, day, hh, mm))
                self.assertEqual(picked, [], "%02d:%02d 不该发" % (hh, mm))
            self.assertEqual(len(fn.select_sendable(self._alerts(), state={},
                                                    now=datetime(2026, 12, 9, 10, 0))), 2)

    def test_force_bypasses_cooldown_and_quiet(self):
        state = {}
        now = datetime(2026, 12, 8, 3, 0)
        picked = fn.select_sendable(self._alerts(), state=state, now=now, force=True)
        self.assertEqual(len(picked), 2)
        fn.mark_sent(picked, state, now)
        forced = fn.select_sendable(self._alerts(), state=state, now=now, force=True)
        self.assertEqual(len(forced), 2)

    def test_type_switch_off(self):
        with mock.patch.dict(os.environ, {"QC_ALERT_OFF": "拖累"}, clear=False):
            picked = fn.select_sendable(self._alerts(), state={},
                                        now=datetime(2026, 12, 8, 10, 0), quiet=False)
        self.assertEqual([a["type"] for a in picked], ["空烧"])


class CountdownTest(unittest.TestCase):
    def test_tiers_7_3_1_each_once(self):
        state = {}
        a7 = fn.countdown_alerts(state, cd_status(6.0))
        self.assertEqual(len(a7), 1)
        self.assertEqual(a7[0]["_cd_tier"], 7)
        fn.commit_countdown(state, a7)
        self.assertEqual(fn.countdown_alerts(state, cd_status(5.0)), [])

        a3 = fn.countdown_alerts(state, cd_status(2.5))
        self.assertEqual([x["_cd_tier"] for x in a3], [3])
        fn.commit_countdown(state, a3)
        self.assertEqual(fn.countdown_alerts(state, cd_status(2.0)), [])

        a1 = fn.countdown_alerts(state, cd_status(0.5))
        self.assertEqual([x["_cd_tier"] for x in a1], [1])
        fn.commit_countdown(state, a1)
        self.assertEqual(fn.countdown_alerts(state, cd_status(0.2)), [])

    def test_not_due_at_8_days(self):
        self.assertEqual(fn.countdown_alerts({}, cd_status(8.0)), [])

    def test_expired_is_p0_once(self):
        state = {}
        alerts = fn.countdown_alerts(state, cd_status(-0.1))
        self.assertEqual(alerts[0]["level"], "P0")
        fn.commit_countdown(state, alerts)
        self.assertEqual(fn.countdown_alerts(state, cd_status(-0.2)), [])

    def test_missing_token_only_once(self):
        state = {}
        first = fn.countdown_alerts(state, cd_status(0, ok=False))
        self.assertEqual(len(first), 1)
        self.assertIn("未找到令牌文件", first[0]["text"])
        fn.commit_countdown(state, first)
        self.assertEqual(fn.countdown_alerts(state, cd_status(0, ok=False)), [])

    def test_expired_not_cooled_by_earlier_countdown(self):
        """1 天档刚推过 2 小时，紧接着过期（P0）不能被 4h 冷却压掉。"""
        now = datetime(2026, 12, 8, 10, 0)
        state = {}
        one_day = fn.countdown_alerts(state, cd_status(0.5), now)[0]
        seen = {"alerts": {fn.alert_key(one_day): now.timestamp() - 2 * 3600}}
        expired = fn.countdown_alerts({}, cd_status(-0.1), now)[0]
        picked = fn.select_sendable([expired], state=seen, now=now, quiet=False)
        self.assertEqual(len(picked), 1)
        self.assertEqual(picked[0]["level"], "P0")

    def test_token_refresh_resets_tier(self):
        state = {}
        first = fn.countdown_alerts(state, cd_status(6.0))
        fn.commit_countdown(state, first)
        refreshed = cd_status(29.0)
        refreshed["obtained"] = 2000
        refreshed["expires_at"] = 2000 + 30 * 86400
        self.assertEqual(fn.countdown_alerts(state, refreshed), [])


class AuthStatusTest(unittest.TestCase):
    def _write_token(self, path, obtained):
        payload = {
            "_obtained_at": int(obtained),
            "expires_in": 86400,
            "refresh_token_expires_in": 30 * 86400,
        }
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
        return path

    def test_long_gap_line(self):
        now = datetime(2026, 12, 8, 12, 0)
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_token(os.path.join(tmp, "token.json"),
                                     now.timestamp() - 3 * 86400)
            text = fn.auth_status_text(now, path)
        self.assertIsNotNone(text)
        self.assertIn("授权续期状态：上次刷新", text)
        self.assertIn("剩余", text)

    def test_recent_refresh_no_line(self):
        now = datetime(2026, 12, 8, 12, 0)
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_token(os.path.join(tmp, "token.json"),
                                     now.timestamp() - 3600)
            self.assertIsNone(fn.auth_status_text(now, path))

    def test_missing_file_no_crash(self):
        self.assertIsNone(fn.auth_status_text(datetime(2026, 12, 8), "/tmp/no-such-token.json"))
        status = fn.token_status(datetime(2026, 12, 8), "/tmp/no-such-token.json")
        self.assertFalse(status["ok"])


class ProbeTest(unittest.TestCase):
    def test_due_only_on_weekday_after_time(self):
        cfg = {"weekday": 0, "time": "09:30"}
        self.assertFalse(fn.fault_probe_due(datetime(2026, 12, 7, 9, 29), cfg, last={}))
        self.assertTrue(fn.fault_probe_due(datetime(2026, 12, 7, 9, 30), cfg, last={}))
        self.assertFalse(fn.fault_probe_due(datetime(2026, 12, 8, 10, 0), cfg, last={}))

    def test_already_probed_today(self):
        cfg = {"weekday": 0, "time": "09:30"}
        last = {"date": "2026-12-07", "ok": True}
        self.assertFalse(fn.fault_probe_due(datetime(2026, 12, 7, 10, 0), cfg, last=last))

    def test_parse_cfg(self):
        self.assertEqual(fn.parse_probe_cfg("mon,0930"), {"weekday": 0, "time": "09:30"})
        self.assertEqual(fn.parse_probe_cfg("2,21:05"), {"weekday": 2, "time": "21:05"})

    def test_probe_off(self):
        cfg = fn.parse_probe_cfg("off")
        self.assertFalse(fn.fault_probe_due(datetime(2026, 12, 7, 10, 0), cfg, last={}))
        self.assertEqual(fn.run_probe({}, cfg, now=datetime(2026, 12, 7, 10, 0),
                                      accounts=[{"adv": "1", "short": "A"}]), [])

    def test_failure_aggregated_p0(self):
        def boom(adv, now):
            raise RuntimeError("code=40100 接口总频控")

        accounts = [{"adv": "1", "short": "A"}, {"adv": "2", "short": "B"}]
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "fault_probe.json")
            alerts = fn.run_probe({}, {"weekday": 0, "time": "09:30"},
                                  now=datetime(2026, 12, 7, 9, 30),
                                  accounts=accounts, probe_fn=boom, path=path)
            self.assertEqual(len(alerts), 1)
            self.assertEqual(alerts[0]["type"], "限频")
            self.assertEqual(alerts[0]["level"], "P0")
            self.assertEqual(alerts[0]["acct"], "全部账户")
            record = fn.load_probe(path)
        self.assertFalse(record["ok"])
        self.assertEqual(set(record["accounts"]), {"1", "2"})

    def test_success_writes_ok_and_no_alert(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "fault_probe.json")
            alerts = fn.run_probe({}, {"weekday": 0, "time": "09:30"},
                                  now=datetime(2026, 12, 7, 9, 30),
                                  accounts=[{"adv": "1", "short": "A"}],
                                  probe_fn=lambda adv, now: [], path=path)
            record = fn.load_probe(path)
        self.assertEqual(alerts, [])
        self.assertTrue(record["ok"])

    def test_scan_faults_skips_probe_when_disabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            token = os.path.join(tmp, "token.json")
            state = {}
            alerts = fn.scan_faults(
                now=datetime(2026, 12, 7, 9, 30), state=state,
                allow_probe=False, token_path=token)
        self.assertEqual([a["type"] for a in alerts], ["token失效"])


class CardFallbackTest(unittest.TestCase):
    CFG = {"app_id": "cli_test", "app_secret": "s", "chat_id": "oc_x", "open_id": "ou_x"}

    def test_build_failure_falls_back_to_text(self):
        class Broken:
            @staticmethod
            def build_alert_card(payload):
                raise RuntimeError("card boom")

            @staticmethod
            def send_card(*args, **kwargs):
                raise AssertionError("send_card should not be called")

        with mock.patch.object(fn, "_card_module", return_value=Broken), \
                mock.patch.object(fn, "_send_text", return_value="mid-1") as send_text:
            result = fn.send_alerts([fn.fake_alert()], cfg=self.CFG)
        self.assertTrue(result["ok"])
        self.assertEqual(result["via"], "text")
        send_text.assert_called_once()

    def test_send_card_nonzero_code_falls_back(self):
        class BadCode:
            @staticmethod
            def build_alert_card(payload):
                return {"card": "x"}

            @staticmethod
            def send_card(*args, **kwargs):
                return {"code": 99991663, "msg": "token invalid"}

        with mock.patch.object(fn, "_card_module", return_value=BadCode), \
                mock.patch.object(fn, "_send_text", return_value="mid-2") as send_text:
            result = fn.send_alerts([fn.fake_alert()], cfg=self.CFG)
        self.assertEqual(result["via"], "text")
        self.assertIn("code=99991663", result["card_error"])
        send_text.assert_called_once()

    def test_dry_returns_payload_without_sending(self):
        with mock.patch.object(fn, "_send_text") as send_text:
            result = fn.send_alerts([fn.fake_alert()], cfg=self.CFG, dry=True)
        self.assertTrue(result["dry"])
        self.assertIn("千川巡检预警", result["text"])
        self.assertEqual(result["alerts"][0]["type"], "空烧")
        send_text.assert_not_called()


class DailyPayloadTest(unittest.TestCase):
    def test_payload_fields_for_card(self):
        import daily_report
        acc = {
            "adv": "1", "short": "账户A", "alias": "账户A",
            "warn": 2.0, "cost": 100.0, "gmv": 150.0, "net_gmv": 120.0,
            "net_orders": 8, "net_roi": 1.2, "roi": 1.5,
            "pcost": 80.0, "pgmv": 140.0, "pnet_gmv": 110.0,
            "pnet_orders": 7, "pnet_roi": 1.375, "proi": 1.75,
            "bal": {"label": "共享钱包估算", "v": 4200.0},
            "plans": [{"name": "达人02", "cost": 60.0, "gmv": 100.0,
                       "net_gmv": 80.0, "roi": 1.67, "net_roi": 1.33, "gap": 20.0}],
            "st": {"ok": 1, "risk": 0, "bad": 0, "dry": 0, "idle": 0},
            "gap": 20.0, "err": None,
        }
        payload = daily_report.build_card_payload(
            [acc], ["A：超时"], date(2026, 12, 7), date(2026, 12, 7), False)
        self.assertEqual(payload["kind"], "day")
        self.assertEqual(payload["date"]["days"], 1)
        item = payload["accounts"][0]
        self.assertEqual(item["net_roi"], 1.2)
        self.assertEqual(item["net_pct"], (120.0 - 110.0) / 110.0 * 100.0)
        self.assertEqual(item["balance"], 4200.0)
        self.assertEqual(item["top3"][0]["name"], "达人02")
        self.assertAlmostEqual(payload["total"]["net_roi"], 1.2)
        self.assertEqual(payload["errors"], ["A：超时"])


if __name__ == "__main__":
    unittest.main()
