#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""run_hourly.sh / run_budget.sh 的退出码与下游推送隔离测试。

不执行真实 cron、网络或生产脚本：
- 两个脚本复制到临时目录后运行；
- 用临时假 date / flock 控制静默时段与文件锁分支（开发机 macOS 没有 flock(1)）；
- 用只写 trace 的假 qc 脚本代替 brand / monitor_multi / budget_alert /
  feishu_notify / notify / material_audit / cost_guard；
- 复制真实 quiet_hours.py 并写入临时 board.json，覆盖默认静默、跨零点与 --force。
- 覆盖 monitor_multi 失败时只触发 feishu_notify --faults-only（透传 quiet / force），
  通知失败或缺少通知脚本都不覆盖原采集退出码，且不跑业务推送阶段。
"""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEPLOY = os.path.join(ROOT, "qc_deploy")
QUIET_HOURS = os.path.join(ROOT, "qc_board", "quiet_hours.py")
BASH = shutil.which("bash") or "/bin/bash"

# 假的可执行程序：被脚本里的 `date` / `flock` 调用。
FAKE_DATE = '''#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import datetime
import os
import sys

raw = os.environ.get("FAKE_NOW", "2026-12-26 12:00:00")
dt = datetime.datetime.strptime(raw, "%Y-%m-%d %H:%M:%S")
if len(sys.argv) < 2:
    print(dt.strftime("%Y-%m-%d %H:%M:%S"))
else:
    for a in sys.argv[1:]:
        print(dt.strftime(a[1:]) if a.startswith("+") else dt.strftime("%Y-%m-%d %H:%M:%S"))
'''

FAKE_FLOCK = '''#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import os
import sys

sys.exit(1 if os.environ.get("FAKE_FLOCK_BUSY") == "1" else 0)
'''

# 假的 qc 业务脚本：把「脚本名|参数...」追加到 trace，打印一行输出，按环境变量返回退出码。
FAKE_QC = '''#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import os
import sys

name = os.path.basename(__file__)
key = "FAKE_RC_" + name.rsplit(".", 1)[0].replace("-", "_").upper()
rc = int(os.environ.get(key, "0"))
with open(os.environ["FAKE_TRACE"], "a", encoding="utf-8") as f:
    f.write("|".join([name] + sys.argv[1:]) + chr(10))
if name == "monitor_multi.py":
    sys.stdout.write(os.environ.get("FAKE_MONITOR_OUT", "monitor_multi ok") + chr(10))
else:
    print("%s ok" % name)
sys.exit(rc)
'''


class CronScriptCase(unittest.TestCase):
    """每个用例一套临时部署目录 + 假可执行程序，互不影响。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="qc-cron-exit-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "app")
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)
        os.makedirs(os.path.join(self.root, "qc", "monitor"))
        os.makedirs(os.path.join(self.root, "board"))
        os.makedirs(os.path.join(self.root, "logs"))

        self.trace = os.path.join(self.tmp, "trace.log")
        with open(self.trace, "w", encoding="utf-8"):
            pass

        for name in ("brand.py", "monitor_multi.py", "notify.py",
                     "material_audit.py", "cost_guard.py", "budget_alert.py"):
            self._write(os.path.join(self.root, "qc", name), FAKE_QC)
        self._write(os.path.join(self.root, "board", "feishu_notify.py"), FAKE_QC)
        shutil.copy2(QUIET_HOURS, os.path.join(self.root, "board", "quiet_hours.py"))
        shutil.copy2(os.path.join(DEPLOY, "run_hourly.sh"),
                     os.path.join(self.root, "run_hourly.sh"))
        shutil.copy2(os.path.join(DEPLOY, "run_budget.sh"),
                     os.path.join(self.root, "run_budget.sh"))

        self._write(os.path.join(self.bin, "date"), FAKE_DATE, executable=True)
        self._write(os.path.join(self.bin, "flock"), FAKE_FLOCK, executable=True)

    @staticmethod
    def _write(path, text, executable=False):
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        if executable:
            mode = os.stat(path).st_mode
            os.chmod(path, mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    def _set_quiet(self, start, end):
        """写临时 board.json 的 feishu_quiet（真实 quiet_hours.py 会读它）。"""
        path = os.path.join(self.root, "board", "board.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"feishu_quiet": {"start": start, "end": end, "p0_bypass": True}}, f)

    def _run(self, script, args=(), now="2026-12-26 12:00:00", **extra_env):
        env = os.environ.copy()
        for key in list(env):
            if key.startswith("QC_") or key.startswith("FAKE_"):
                env.pop(key)
        env.pop("PYTHONPATH", None)
        env["PATH"] = self.bin + os.pathsep + env.get("PATH", "/usr/bin:/bin")
        env["FAKE_TRACE"] = self.trace
        env["FAKE_NOW"] = now
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env.update(extra_env)
        return subprocess.run(
            [BASH, os.path.join(self.root, script)] + list(args),
            cwd=self.tmp, env=env, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, universal_newlines=True, timeout=30)

    def _calls(self):
        calls = []
        with open(self.trace, encoding="utf-8") as f:
            for line in f:
                line = line.rstrip("\n")
                if not line:
                    continue
                parts = line.split("|")
                calls.append((parts[0], parts[1:]))
        return calls

    def _names(self):
        return [c[0] for c in self._calls()]

    def _log(self):
        chunks = []
        logs = os.path.join(self.root, "logs")
        for name in sorted(os.listdir(logs)):
            if name.endswith(".log"):
                with open(os.path.join(logs, name), encoding="utf-8", errors="replace") as f:
                    chunks.append(f.read())
        return "\n".join(chunks)


class RunHourlyTest(CronScriptCase):
    ALL = ["brand.py", "monitor_multi.py", "feishu_notify.py",
           "notify.py", "material_audit.py", "cost_guard.py"]

    def test_daytime_success_runs_all_stages(self):
        p = self._run("run_hourly.sh")
        self.assertEqual(p.returncode, 0, p.stdout + self._log())
        calls = self._calls()
        self.assertEqual([c[0] for c in calls], self.ALL)
        self.assertEqual(calls[2][1], ["--send"])

    def test_monitor_failure_blocks_alerts_and_business_push(self):
        p = self._run("run_hourly.sh", FAKE_RC_MONITOR_MULTI="7")
        self.assertEqual(p.returncode, 7)
        calls = self._calls()
        self.assertEqual([c[0] for c in calls],
                         ["brand.py", "monitor_multi.py", "feishu_notify.py"])
        self.assertEqual(calls[2][1], ["--send", "--faults-only"])
        for name in ("notify.py", "material_audit.py", "cost_guard.py"):
            self.assertNotIn(name, [c[0] for c in calls])
        log = self._log()
        self.assertIn("关键采集失败", log)
        self.assertIn("monitor_multi.py 退出码 7", log)
        self.assertIn("不执行业务预警与业务推送", log)
        self.assertIn("仅保留故障/授权通知", log)

    def test_monitor_failure_in_quiet_window_still_nonzero(self):
        p = self._run("run_hourly.sh", now="2026-12-26 03:00:00",
                      FAKE_RC_MONITOR_MULTI="9")
        self.assertEqual(p.returncode, 9)
        calls = self._calls()
        self.assertEqual([c[0] for c in calls],
                         ["brand.py", "monitor_multi.py", "feishu_notify.py"])
        self.assertEqual(calls[2][1], ["--send", "--faults-only", "--quiet"])
        log = self._log()
        self.assertIn("关键采集失败", log)
        self.assertNotIn("静默时段（", log)

    def test_monitor_failure_with_force_still_nonzero(self):
        p = self._run("run_hourly.sh", args=("--force",),
                      now="2026-12-26 03:00:00", FAKE_RC_MONITOR_MULTI="5")
        self.assertEqual(p.returncode, 5)
        calls = self._calls()
        self.assertEqual([c[0] for c in calls],
                         ["brand.py", "monitor_multi.py", "feishu_notify.py"])
        self.assertEqual(calls[2][1], ["--send", "--faults-only", "--force"])
        self.assertNotIn("--quiet", calls[2][1])
        self.assertIn("不执行业务预警与业务推送", self._log())

    def test_failure_is_not_masked_by_skip_text(self):
        # 非零退出优先于「本次跳过」文本，不能把失败当成功跳过。
        p = self._run("run_hourly.sh", FAKE_RC_MONITOR_MULTI="3",
                      FAKE_MONITOR_OUT="另一轮巡检 1 秒前刚启动，本次跳过，避免重复扣账")
        self.assertEqual(p.returncode, 3)
        calls = self._calls()
        self.assertEqual([c[0] for c in calls],
                         ["brand.py", "monitor_multi.py", "feishu_notify.py"])
        self.assertEqual(calls[2][1], ["--send", "--faults-only"])
        self.assertIn("关键采集失败", self._log())

    def test_notify_failure_never_overrides_collection_exit_code(self):
        # 故障/授权通知自身失败（假通知脚本 rc=1）也不能掩盖采集 rc=7。
        p = self._run("run_hourly.sh", FAKE_RC_MONITOR_MULTI="7",
                      FAKE_RC_FEISHU_NOTIFY="1")
        self.assertEqual(p.returncode, 7)
        self.assertEqual(self._names(),
                         ["brand.py", "monitor_multi.py", "feishu_notify.py"])
        log = self._log()
        self.assertIn("关键采集失败", log)
        self.assertIn("故障/授权通知失败（不改变采集退出码 7）", log)

    def test_notify_failure_in_quiet_window_keeps_rc_and_quiet_flag(self):
        p = self._run("run_hourly.sh", now="2026-12-26 03:00:00",
                      FAKE_RC_MONITOR_MULTI="9", FAKE_RC_FEISHU_NOTIFY="1")
        self.assertEqual(p.returncode, 9)
        calls = self._calls()
        self.assertEqual([c[0] for c in calls],
                         ["brand.py", "monitor_multi.py", "feishu_notify.py"])
        self.assertEqual(calls[2][1], ["--send", "--faults-only", "--quiet"])
        self.assertIn("故障/授权通知失败（不改变采集退出码 9）", self._log())

    def test_force_notify_failure_keeps_rc_and_force_flag(self):
        p = self._run("run_hourly.sh", args=("--force",),
                      now="2026-12-26 03:00:00", FAKE_RC_MONITOR_MULTI="8",
                      FAKE_RC_FEISHU_NOTIFY="2")
        self.assertEqual(p.returncode, 8)
        calls = self._calls()
        self.assertEqual([c[0] for c in calls],
                         ["brand.py", "monitor_multi.py", "feishu_notify.py"])
        self.assertEqual(calls[2][1], ["--send", "--faults-only", "--force"])
        self.assertIn("故障/授权通知失败（不改变采集退出码 8）", self._log())

    def test_missing_notifier_keeps_collection_exit_code(self):
        os.remove(os.path.join(self.root, "board", "feishu_notify.py"))
        p = self._run("run_hourly.sh", FAKE_RC_MONITOR_MULTI="6")
        self.assertEqual(p.returncode, 6)
        self.assertEqual(self._names(), ["brand.py", "monitor_multi.py"])
        log = self._log()
        self.assertIn("未找到 feishu_notify.py", log)
        self.assertIn("不改变采集退出码 6", log)

    def test_fault_notice_falls_back_to_sibling_qc_board_path(self):
        # 部署形态：run_hourly.sh 在 qc_deploy/，通知脚本在同级 qc_board/。
        os.remove(os.path.join(self.root, "board", "feishu_notify.py"))
        fallback = os.path.join(self.tmp, "qc_board")
        os.makedirs(fallback)
        self._write(os.path.join(fallback, "feishu_notify.py"), FAKE_QC)
        p = self._run("run_hourly.sh", FAKE_RC_MONITOR_MULTI="4")
        self.assertEqual(p.returncode, 4)
        calls = self._calls()
        self.assertEqual([c[0] for c in calls],
                         ["brand.py", "monitor_multi.py", "feishu_notify.py"])
        self.assertEqual(calls[2][1], ["--send", "--faults-only"])

    def test_inner_lock_skip_keeps_success_and_skips_push(self):
        p = self._run("run_hourly.sh",
                      FAKE_MONITOR_OUT="另一轮巡检 1 秒前刚启动，本次跳过，避免重复扣账")
        self.assertEqual(p.returncode, 0, p.stdout + self._log())
        self.assertEqual(self._names(), ["brand.py", "monitor_multi.py"])
        self.assertIn("本轮被脚本内锁跳过，不推送", self._log())

    def test_global_lock_busy_keeps_success_and_skips_run(self):
        p = self._run("run_hourly.sh", FAKE_FLOCK_BUSY="1")
        self.assertEqual(p.returncode, 0, p.stdout + self._log())
        self.assertEqual(self._names(), ["brand.py"])
        self.assertIn("上一轮仍在运行，本轮跳过", self._log())

    def test_quiet_window_runs_collection_and_alerts_only(self):
        p = self._run("run_hourly.sh", now="2026-12-26 03:00:00")
        self.assertEqual(p.returncode, 0, p.stdout + self._log())
        calls = self._calls()
        self.assertEqual([c[0] for c in calls],
                         ["brand.py", "monitor_multi.py", "feishu_notify.py"])
        self.assertEqual(calls[2][1], ["--send", "--quiet"])
        self.assertIn("静默时段（00:00-07:30），数据已采集，不推送", self._log())

    def test_force_overrides_quiet_window(self):
        p = self._run("run_hourly.sh", args=("--force",), now="2026-12-26 03:00:00")
        self.assertEqual(p.returncode, 0, p.stdout + self._log())
        calls = self._calls()
        self.assertEqual([c[0] for c in calls], self.ALL)
        self.assertEqual(calls[2][1], ["--send", "--force"])
        self.assertNotIn("--quiet", calls[2][1])

    def test_custom_cross_midnight_quiet_window(self):
        self._set_quiet("23:00", "08:00")
        p = self._run("run_hourly.sh", now="2026-12-26 23:30:00")
        self.assertEqual(p.returncode, 0, p.stdout + self._log())
        calls = self._calls()
        self.assertEqual([c[0] for c in calls],
                         ["brand.py", "monitor_multi.py", "feishu_notify.py"])
        self.assertEqual(calls[2][1], ["--send", "--quiet"])
        self.assertIn("静默时段（23:00-08:00）", self._log())

    def test_custom_quiet_window_end_boundary_pushes(self):
        self._set_quiet("23:00", "08:00")
        p = self._run("run_hourly.sh", now="2026-12-26 08:00:00")
        self.assertEqual(p.returncode, 0, p.stdout + self._log())
        calls = self._calls()
        self.assertEqual([c[0] for c in calls], self.ALL)
        self.assertEqual(calls[2][1], ["--send"])


class RunBudgetTest(CronScriptCase):
    def test_success_exits_zero(self):
        p = self._run("run_budget.sh")
        self.assertEqual(p.returncode, 0, p.stdout + self._log())
        self.assertEqual(self._names(), ["budget_alert.py"])
        self.assertIn("rc=0", self._log())

    def test_failure_propagates_nonzero_and_logs(self):
        p = self._run("run_budget.sh", FAKE_RC_BUDGET_ALERT="5")
        self.assertEqual(p.returncode, 5)
        self.assertEqual(self._names(), ["budget_alert.py"])
        log = self._log()
        self.assertIn("rc=5", log)
        self.assertIn("日预算预警失败", log)
        self.assertIn("budget_alert.py 退出码 5", log)

    def test_quiet_window_skips_with_success(self):
        p = self._run("run_budget.sh", now="2026-12-26 03:00:00")
        self.assertEqual(p.returncode, 0, p.stdout + self._log())
        self.assertEqual(self._names(), [])

    def test_quiet_window_does_not_run_budget_alert(self):
        # 静默时段仍保持原语义：整轮不跑、直接成功；即使 budget_alert 会失败也不调用。
        p = self._run("run_budget.sh", now="2026-12-26 03:00:00",
                      FAKE_RC_BUDGET_ALERT="5")
        self.assertEqual(p.returncode, 0)
        self.assertEqual(self._names(), [])

    def test_force_overrides_quiet_window(self):
        p = self._run("run_budget.sh", args=("--force",), now="2026-12-26 03:00:00")
        self.assertEqual(p.returncode, 0, p.stdout + self._log())
        self.assertEqual(self._names(), ["budget_alert.py"])

    def test_force_failure_still_nonzero(self):
        p = self._run("run_budget.sh", args=("--force",),
                      now="2026-12-26 03:00:00", FAKE_RC_BUDGET_ALERT="4")
        self.assertEqual(p.returncode, 4)
        self.assertEqual(self._names(), ["budget_alert.py"])
        self.assertIn("日预算预警失败", self._log())

    def test_lock_busy_keeps_success_and_skips_run(self):
        p = self._run("run_budget.sh", FAKE_FLOCK_BUSY="1")
        self.assertEqual(p.returncode, 0, p.stdout + self._log())
        self.assertEqual(self._names(), [])
        self.assertIn("上一轮仍在跑，跳过", self._log())


class ShellSyntaxTest(unittest.TestCase):
    def test_bash_syntax(self):
        for name in ("run_hourly.sh", "run_budget.sh"):
            p = subprocess.run([BASH, "-n", os.path.join(DEPLOY, name)],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               universal_newlines=True)
            self.assertEqual(p.returncode, 0, "%s: %s" % (name, p.stderr))


if __name__ == "__main__":
    unittest.main()
