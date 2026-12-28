#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""feishu_notify --faults-only 的离线隔离回归测试。

不连飞书、不读真实配置 / 业务快照、不执行 cron / 生产脚本：
- 把真实的 feishu_notify.py / quiet_hours.py 复制到临时目录后以子进程运行；
- 用临时假的 board / acct / urllib 模块替代真实取数、账户与 HTTP；
- 从 trace、假 HTTP 记录、状态文件和退出码观察真实 CLI 行为。

覆盖：--faults-only 不读业务数据（含对照组）、只发故障/授权、扫描/dry 不发送、
参数冲突与退出码、冷却去重、类型开关、静默 P0 穿透开关、--force 穿透与立即探测、
发送失败退出码 1、授权倒计时各档位只提醒一次。
"""
import datetime
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
NOTIFY_SRC = os.path.join(ROOT, "qc_board", "feishu_notify.py")
QUIET_SRC = os.path.join(ROOT, "qc_board", "quiet_hours.py")

# 假 board：记录任何取数调用；正常模式会返回当日的空烧业务预警，--faults-only 不该走到这里。
FAKE_BOARD = '''# -*- coding: utf-8 -*-
import os
import time

SNAP_DIR = os.environ.get("QC_MONITOR_DIR") or ""


def _record(kind, detail=""):
    with open(os.environ["FAKE_TRACE"], "a", encoding="utf-8") as fh:
        fh.write("|".join([part for part in (kind, detail) if part]) + chr(10))


def get_data(*args, **kwargs):
    _record("board.get_data")
    return {
        "day": time.strftime("%Y-%m-%d"),
        "accounts": [{"adv": "biz", "short": "业务户", "warn": 2.0, "cost": 100.0,
                      "n_on": 1, "bal": {"value": 10000.0}, "hourly": []}],
        "plans": [{"adv": "biz", "acct": "业务户", "id": "9001", "name": "业务计划",
                   "cost": 999.0, "gmv": 0.0, "pay_orders": 0.0, "goal": 2.0}],
    }, None


def _detail_meta(*args, **kwargs):
    _record("board._detail_meta")
    return {}


def _rep(adv, *args, **kwargs):
    _record("board._rep", str(adv))
    if os.environ.get("FAKE_PROBE_FAIL") == "1":
        raise RuntimeError("code=40100 接口总频控")
    return []
'''

FAKE_ACCT = '''# -*- coding: utf-8 -*-
def all():
    return [{"adv": "adv1", "short": "测试户"}]
'''

FAKE_URLLIB_INIT = '''# -*- coding: utf-8 -*-
'''

FAKE_URLLIB_ERROR = '''# -*- coding: utf-8 -*-
class HTTPError(Exception):
    def __init__(self, code=500, detail=""):
        super(HTTPError, self).__init__("HTTP %s" % code)
        self.code = code
        self._detail = detail

    def read(self):
        return self._detail.encode("utf-8")
'''

# 假 HTTP：请求只写本地 JSONL，绝不访问网络；按 FAKE_HTTP_CFG 返回成功或失败。
FAKE_URLLIB_REQUEST = '''# -*- coding: utf-8 -*-
import json
import os


class Request(object):
    def __init__(self, url, data=None, method="GET", headers=None):
        self.url = url
        self.data = data
        self.method = method
        self.headers = headers or {}


class _Response(object):
    def __init__(self, payload):
        self._raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def urlopen(request, timeout=None):
    body = None
    if request.data:
        try:
            body = json.loads(request.data.decode("utf-8"))
        except Exception:
            body = request.data.decode("utf-8", "replace")
    with open(os.environ["FAKE_HTTP_LOG"], "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"url": request.url, "method": request.method,
                             "headers": request.headers, "body": body},
                            ensure_ascii=False) + chr(10))
    try:
        with open(os.environ["FAKE_HTTP_CFG"], encoding="utf-8") as fh:
            cfg = json.load(fh)
    except Exception:
        cfg = {}
    if "/tenant_access_token/" in request.url:
        if cfg.get("fail") == "token":
            return _Response({"code": 9999, "msg": "token denied"})
        return _Response({"code": 0, "tenant_access_token": "fake-tenant-token"})
    if cfg.get("fail") == "send":
        return _Response({"code": 99991663, "msg": "fake send failure"})
    return _Response({"code": 0, "msg": "ok", "data": {"message_id": "om_fake"}})
'''


class FaultsOnlyCase(unittest.TestCase):
    """每个用例一套临时包 + 假模块 + 假 HTTP；同一用例内可多次运行共享状态。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="qc-faults-only-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.app = os.path.join(self.tmp, "app")
        self.pkg = os.path.join(self.app, "qc_board")
        self.site = os.path.join(self.tmp, "site")
        os.makedirs(self.pkg)
        os.makedirs(os.path.join(self.site, "urllib"))
        self.monitor = os.path.join(self.tmp, "monitor")
        os.makedirs(self.monitor)

        shutil.copy2(NOTIFY_SRC, os.path.join(self.pkg, "feishu_notify.py"))
        shutil.copy2(QUIET_SRC, os.path.join(self.pkg, "quiet_hours.py"))
        self._write(os.path.join(self.pkg, "board.py"), FAKE_BOARD)
        self._write(os.path.join(self.pkg, "acct.py"), FAKE_ACCT)
        self._write(os.path.join(self.site, "urllib", "__init__.py"), FAKE_URLLIB_INIT)
        self._write(os.path.join(self.site, "urllib", "error.py"), FAKE_URLLIB_ERROR)
        self._write(os.path.join(self.site, "urllib", "request.py"), FAKE_URLLIB_REQUEST)

        self.cfg_path = os.path.join(self.tmp, "feishu.json")
        self._write(self.cfg_path, json.dumps({
            "app_id": "cli_fake", "app_secret": "fake-secret",
            "chat_id": "oc_fake", "open_id": "ou_fake"}, ensure_ascii=False))
        self.token_path = os.path.join(self.tmp, "token.json")
        self.board_conf = os.path.join(self.tmp, "board.json")
        self.trace = os.path.join(self.tmp, "trace.log")
        self.http_log = os.path.join(self.tmp, "http.jsonl")
        self.http_cfg = os.path.join(self.tmp, "http_cfg.json")
        self.state_path = os.path.join(self.monitor, "alert_seen.json")
        self._write(self.trace, "")
        self._write(self.http_log, "")
        self._write(self.http_cfg, json.dumps({}))
        self._set_quiet("00:00", "00:00")  # 默认不静默，避免真实时钟落在 00:00-07:30
        self._write_token(1)               # 默认健康授权，不产生倒计时提醒

    @staticmethod
    def _write(path, text):
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)

    def _set_quiet(self, start, end, p0_bypass=True):
        self._write(self.board_conf, json.dumps({
            "feishu_quiet": {"start": start, "end": end, "p0_bypass": p0_bypass},
        }, ensure_ascii=False))

    def _write_token(self, days_since, refresh_days=30):
        """写临时 token.json：上次刷新距今 days_since 天，刷新令牌有效期 refresh_days 天。"""
        obtained = int(time.time() - float(days_since) * 86400)
        self._write(self.token_path, json.dumps({
            "_obtained_at": obtained,
            "expires_in": 86400,
            "refresh_token_expires_in": int(float(refresh_days) * 86400),
            "access_token": "fake-access",
        }))

    def _run(self, args, **extra_env):
        env = os.environ.copy()
        for key in list(env):
            if key.startswith("QC_") or key.startswith("FAKE_"):
                env.pop(key)
        env.pop("PYTHONPATH", None)
        env.update({
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "PYTHONPATH": self.site,
            "PYTHONNOUSERSITE": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "QC_FEISHU_CFG": self.cfg_path,
            "QC_TOKEN_JSON": self.token_path,
            "QC_MONITOR_DIR": self.monitor,
            "QC_BOARD_CONF": self.board_conf,
            "QC_FAULT_PROBE": "off",
            "FAKE_TRACE": self.trace,
            "FAKE_HTTP_LOG": self.http_log,
            "FAKE_HTTP_CFG": self.http_cfg,
        })
        env.update(extra_env)
        return subprocess.run(
            [sys.executable, os.path.join(self.pkg, "feishu_notify.py")] + list(args),
            cwd=self.tmp, env=env, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, universal_newlines=True, timeout=30)

    def _calls(self):
        with open(self.trace, encoding="utf-8") as fh:
            return [line.rstrip("\n") for line in fh if line.strip()]

    def _business_touched(self):
        return any(call.startswith(("board.get_data", "board._detail_meta"))
                   for call in self._calls())

    def _probed(self):
        return [call for call in self._calls() if call.startswith("board._rep")]

    def _http(self):
        with open(self.http_log, encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]

    def _sent_texts(self):
        texts = []
        for entry in self._http():
            if "/im/v1/messages" not in entry.get("url", ""):
                continue
            content = (entry.get("body") or {}).get("content")
            try:
                texts.append(json.loads(content).get("text") or "")
            except Exception:
                texts.append(str(content))
        return texts

    def _state(self):
        if not os.path.exists(self.state_path):
            return None
        with open(self.state_path, encoding="utf-8") as fh:
            return json.load(fh)

    def _probe_cfg_not_due(self):
        """周探测配成“两天后”，保证不带 --force 时不会到点。"""
        weekday = (datetime.datetime.now().weekday() + 2) % 7
        return "%d,2359" % weekday

    def _due_cfg_today(self):
        """配成今天已到点（0000）；临近跨日时跳过，避免子进程启动时 weekday 已变。"""
        now = datetime.datetime.now()
        if now.hour == 23 and now.minute >= 58:
            self.skipTest("临近跨日，周探测 weekday 断言不稳定")
        return "%d,0000" % now.weekday()


class DataIsolationTest(FaultsOnlyCase):
    def test_faults_only_expired_auth_sends_without_touching_business_data(self):
        self._write_token(31)  # 已过期 → P0 授权过期
        p = self._run(["--send", "--faults-only"])
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertFalse(self._business_touched(), self._calls())
        self.assertEqual(self._probed(), [])
        texts = self._sent_texts()
        self.assertEqual(len(texts), 1)
        self.assertIn("授权过期", texts[0])
        self.assertIn("授权已于", texts[0])
        self.assertNotIn("空烧", texts[0])
        self.assertNotIn("业务计划", texts[0])
        self.assertIn("业务预警 0 条", p.stdout)
        self.assertIn("故障告警 1 条", p.stdout)
        state = self._state()
        self.assertIn("全部账户|授权过期|cd:expired", state["alerts"])
        self.assertEqual(state["countdown"]["last_tier"], "expired")

    def test_control_without_flag_would_load_and_compute_business_data(self):
        # 对照组：不带 --faults-only 时假 board.get_data() 会被调用，且能算出空烧。
        # 证明上面的“未触碰业务数据”断言不是空转。
        p = self._run(["--scan"])
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertTrue(self._business_touched(), self._calls())
        self.assertIn("业务预警 1 条", p.stdout)
        self.assertIn("空烧", p.stdout)

    def test_scan_and_dry_send_nothing_and_read_no_business_data(self):
        self._write_token(31)
        p = self._run(["--scan", "--faults-only"])
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertEqual(self._http(), [])
        self.assertFalse(self._business_touched(), self._calls())
        self.assertIn("故障告警 1 条", p.stdout)

        d = self._run(["--scan", "--dry", "--faults-only"])
        self.assertEqual(d.returncode, 0, d.stdout)
        self.assertEqual(self._http(), [])
        self.assertFalse(self._business_touched(), self._calls())
        self.assertIn('"type": "授权过期"', d.stdout)

    def test_healthy_token_sends_nothing(self):
        p = self._run(["--send", "--faults-only"])
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertEqual(self._http(), [])
        self.assertFalse(self._business_touched(), self._calls())
        self.assertIn("故障告警 0 条", p.stdout)
        self.assertIn("无需要发送的预警", p.stdout)
        self.assertIsNone(self._state())


class ArgumentAndExitCodeTest(FaultsOnlyCase):
    def test_faults_only_without_action_flag_exits_2(self):
        p = self._run(["--faults-only"])
        self.assertEqual(p.returncode, 2, p.stdout)
        self.assertIn("usage:", p.stdout.lower())
        self.assertEqual(self._http(), [])
        self.assertFalse(self._business_touched(), self._calls())

    def test_conflict_with_no_faults_exits_2(self):
        p = self._run(["--send", "--faults-only", "--no-faults"])
        self.assertEqual(p.returncode, 2, p.stdout)
        self.assertIn("不能与 --no-faults", p.stdout)
        self.assertEqual(self._http(), [])
        self.assertFalse(self._business_touched(), self._calls())

    def test_conflict_with_test_exits_2(self):
        p = self._run(["--faults-only", "--test", "--send"])
        self.assertEqual(p.returncode, 2, p.stdout)
        self.assertIn("不能与 --test", p.stdout)
        self.assertEqual(self._http(), [])
        self.assertFalse(self._business_touched(), self._calls())

    def test_send_failure_exits_1_without_nested_send(self):
        self._write_token(31)
        self._write(self.http_cfg, json.dumps({"fail": "send"}))
        p = self._run(["--send", "--faults-only"])
        self.assertEqual(p.returncode, 1, p.stdout)
        self.assertIn("发送失败", p.stdout)
        # 只应有 1 次 tenant_access_token + 1 次失败的消息请求；不应尝试嵌套发飞书。
        self.assertEqual(len(self._http()), 2)
        self.assertEqual(len(self._sent_texts()), 1)
        self.assertFalse(self._business_touched(), self._calls())
        state = self._state()
        self.assertTrue(any(key.startswith("fault|") for key in state["faults"]))


class QuietAndForceTest(FaultsOnlyCase):
    def test_quiet_holds_p1_without_consuming_then_releases(self):
        self._write_token(24)  # 剩 6 天 → P1 授权过期（7 天档）
        p = self._run(["--send", "--faults-only", "--quiet"])
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertEqual(self._http(), [])
        self.assertIn("故障告警 1 条", p.stdout)
        self.assertIn("过滤后可发送 0 条", p.stdout)
        self.assertIsNone(self._state())  # 静默被过滤不记冷却 / 不消耗倒计时档位

        # 静默时段结束（关闭静默配置）后同一档位补发
        self._set_quiet("00:00", "00:00")
        p2 = self._run(["--send", "--faults-only"])
        self.assertEqual(p2.returncode, 0, p2.stdout)
        texts = self._sent_texts()
        self.assertEqual(len(texts), 1)
        self.assertIn("授权", texts[0])
        self.assertEqual(self._state()["countdown"]["last_tier"], 7)

    def test_quiet_p0_bypass_true_sends_expired_auth(self):
        self._write_token(31)
        self._set_quiet("00:00", "00:00", p0_bypass=True)
        p = self._run(["--send", "--faults-only", "--quiet"])
        self.assertEqual(p.returncode, 0, p.stdout)
        texts = self._sent_texts()
        self.assertEqual(len(texts), 1)
        self.assertIn("授权已于", texts[0])

    def test_quiet_p0_bypass_false_silences_even_p0(self):
        self._write_token(31)
        self._set_quiet("00:00", "00:00", p0_bypass=False)
        p = self._run(["--send", "--faults-only", "--quiet"])
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertEqual(self._http(), [])
        self.assertIn("过滤后可发送 0 条", p.stdout)
        self.assertIsNone(self._state())

    def test_quiet_window_is_auto_detected_from_board_config(self):
        # 不传 --quiet：feishu_notify 自己按 board.json 的 feishu_quiet 判断静默。
        self._write_token(24)  # P1
        now = datetime.datetime.now()
        start = (now - datetime.timedelta(hours=1)).strftime("%H:%M")
        end = (now + datetime.timedelta(hours=1)).strftime("%H:%M")
        self._set_quiet(start, end, p0_bypass=True)
        p = self._run(["--send", "--faults-only"])
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertEqual(self._http(), [])
        self.assertIn("过滤后可发送 0 条", p.stdout)

    def test_force_bypasses_quiet_and_runs_probe(self):
        self._write_token(1)  # 健康授权，只由探测失败产生告警
        self._set_quiet("00:00", "00:00", p0_bypass=True)
        cfg = self._probe_cfg_not_due()

        # 不带 --force：没到周探测时间，不探测、不发送
        p0 = self._run(["--send", "--faults-only", "--quiet"], QC_FAULT_PROBE=cfg)
        self.assertEqual(p0.returncode, 0, p0.stdout)
        self.assertEqual(self._probed(), [])
        self.assertEqual(self._http(), [])

        # 带 --force + 探测失败：静默被穿透，立即探测并推送 P0 限频
        p1 = self._run(["--send", "--faults-only", "--quiet", "--force"],
                       QC_FAULT_PROBE=cfg, FAKE_PROBE_FAIL="1")
        self.assertEqual(p1.returncode, 0, p1.stdout)
        self.assertTrue(self._probed(), self._calls())
        texts = self._sent_texts()
        self.assertEqual(len(texts), 1)
        self.assertIn("限频", texts[0])
        self.assertIn("每周只读探测失败", texts[0])
        self.assertFalse(self._business_touched(), self._calls())

    def test_force_probe_success_writes_probe_record_without_alert(self):
        self._write_token(1)
        cfg = self._probe_cfg_not_due()
        p = self._run(["--send", "--faults-only", "--force"], QC_FAULT_PROBE=cfg)
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertTrue(self._probed(), self._calls())
        self.assertEqual(self._http(), [])
        self.assertIn("故障告警 0 条", p.stdout)
        with open(os.path.join(self.monitor, "fault_probe.json"), encoding="utf-8") as fh:
            record = json.load(fh)
        self.assertTrue(record["ok"])

    def test_force_bypasses_fault_cooldown(self):
        self._write_token(1)
        cfg = self._probe_cfg_not_due()
        p1 = self._run(["--send", "--faults-only", "--force"],
                       QC_FAULT_PROBE=cfg, FAKE_PROBE_FAIL="1")
        self.assertEqual(p1.returncode, 0, p1.stdout)
        self.assertEqual(len(self._sent_texts()), 1)
        p2 = self._run(["--send", "--faults-only", "--force"],
                       QC_FAULT_PROBE=cfg, FAKE_PROBE_FAIL="1")
        self.assertEqual(p2.returncode, 0, p2.stdout)
        self.assertEqual(len(self._probed()), 2)
        self.assertEqual(len(self._sent_texts()), 2)
        self.assertIn("限频", self._sent_texts()[1])


class FaultScanAndFilterTest(FaultsOnlyCase):
    def test_due_weekly_probe_runs_without_force_in_faults_only(self):
        self._write_token(1)
        due_cfg = self._due_cfg_today()
        p = self._run(["--send", "--faults-only"], QC_FAULT_PROBE=due_cfg,
                      FAKE_PROBE_FAIL="1")
        self.assertEqual(p.returncode, 0, p.stdout)
        texts = self._sent_texts()
        self.assertEqual(len(texts), 1)
        self.assertIn("每周只读探测失败", texts[0])
        self.assertFalse(self._business_touched(), self._calls())

    def test_fault_cooldown_dedups_same_probe_fault(self):
        self._write_token(1)
        cfg = self._probe_cfg_not_due()
        p1 = self._run(["--send", "--faults-only", "--force"],
                       QC_FAULT_PROBE=cfg, FAKE_PROBE_FAIL="1")
        self.assertEqual(p1.returncode, 0, p1.stdout)
        self.assertEqual(len(self._sent_texts()), 1)

        # 删掉当天探测记录，让同一类故障再次被扫描出来；冷却未过 → 不重复发送。
        os.remove(os.path.join(self.monitor, "fault_probe.json"))
        due_cfg = self._due_cfg_today()
        p2 = self._run(["--send", "--faults-only"],
                       QC_FAULT_PROBE=due_cfg, FAKE_PROBE_FAIL="1")
        self.assertEqual(p2.returncode, 0, p2.stdout)
        self.assertEqual(len(self._probed()), 2)
        self.assertEqual(len(self._sent_texts()), 1)
        self.assertIn("故障告警 1 条", p2.stdout)
        self.assertIn("过滤后可发送 0 条", p2.stdout)

    def test_type_filters_apply_to_faults_only(self):
        self._write_token(31)  # P0 授权过期
        p_off = self._run(["--send", "--faults-only"], QC_ALERT_OFF="授权过期")
        self.assertEqual(p_off.returncode, 0, p_off.stdout)
        self.assertEqual(self._http(), [])
        self.assertIn("故障告警 1 条", p_off.stdout)
        self.assertIn("过滤后可发送 0 条", p_off.stdout)

        p_on = self._run(["--send", "--faults-only"], QC_ALERT_ON="接口403")
        self.assertEqual(p_on.returncode, 0, p_on.stdout)
        self.assertEqual(self._http(), [])
        self.assertIn("过滤后可发送 0 条", p_on.stdout)

        p_ok = self._run(["--send", "--faults-only"], QC_ALERT_ON="授权过期")
        self.assertEqual(p_ok.returncode, 0, p_ok.stdout)
        texts = self._sent_texts()
        self.assertEqual(len(texts), 1)
        self.assertIn("授权过期", texts[0])
        self.assertFalse(self._business_touched(), self._calls())

    def test_countdown_tier_sent_once_then_advances(self):
        self._write_token(24)  # 剩 6 天 → 7 天档 P1
        p1 = self._run(["--send", "--faults-only"])
        self.assertEqual(p1.returncode, 0, p1.stdout)
        self.assertEqual(len(self._sent_texts()), 1)
        self.assertEqual(self._state()["countdown"]["last_tier"], 7)

        # 同档位再次扫描不应重复推送
        p2 = self._run(["--send", "--faults-only"])
        self.assertEqual(p2.returncode, 0, p2.stdout)
        self.assertEqual(len(self._sent_texts()), 1)
        self.assertIn("故障告警 0 条", p2.stdout)

        # 剩 2.5 天 → 3 天档，再次提醒
        self._write_token(27.5)
        p3 = self._run(["--send", "--faults-only"])
        self.assertEqual(p3.returncode, 0, p3.stdout)
        texts = self._sent_texts()
        self.assertEqual(len(texts), 2)
        self.assertIn("授权", texts[1])
        self.assertEqual(self._state()["countdown"]["last_tier"], 3)


if __name__ == "__main__":
    unittest.main()
