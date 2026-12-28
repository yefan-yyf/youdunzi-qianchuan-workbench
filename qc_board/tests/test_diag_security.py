#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""诊断包（qc_deploy/diag.sh）脱敏安全边界回归。

全部使用临时目录里的合成数据与桩命令，不读取真实配置、日志、账户或任何隐私数据，
也不访问网络、不调用 systemd/crontab/nginx 等真实系统命令。

覆盖：
  · 成功路径：sanitize.py 全量脱敏成功并明确完成确认后，才生成唯一诊断包；
    包内合成敏感值全部被替换，不泄露到压缩包。
  · 缺文件路径：sanitize.py 缺失时失败退出，不生成任何诊断包，不打印成功提示。
  · 失败路径：sanitize.py 非零退出、报「脱敏失败」但退出码仍为 0、退出码为 0
    却没有完成确认，一律失败退出，不生成任何诊断包，不打印成功提示。
  · 工具缺失/打包失败：没有 python3 时在收集数据前失败退出；tar 失败时清理半成品，
    不生成任何诊断包，不打印成功提示。
  · 以上成功/失败路径都会清理临时目录，失败时不会留下半成品包。
  · 发布模板同步：qc_board/release_assets/diag.sh 必须与 qc_deploy/diag.sh 一致，
    且发布模板须与源模板一致、关键失败关闭逻辑完整（公开仓库不含内部打包脚本）。

运行（仓库根目录）：
    python3 -m unittest discover -s qc_board/tests -v
"""
import glob
import importlib.util
import json
import os
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
import warnings

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DIAG = os.path.join(ROOT, "qc_deploy", "diag.sh")
RELEASE_DIAG = os.path.join(ROOT, "qc_board", "release_assets", "diag.sh")
SANITIZE = os.path.join(ROOT, "qc_deploy", "sanitize.py")
PYTHON = sys.executable or shutil.which("python3") or "python3"
BASH = shutil.which("bash") or "/bin/bash"

EXPECTED_MEMBERS = {
    "README.txt", "system.txt", "services.txt", "journal.txt", "nginx.txt",
    "net.txt", "cert.txt", "config.txt", "logs.txt", "health.txt",
}

HOSTNAME_FIXTURE = "qc-diag-fixture-host"
ALIAS_FIXTURE = "测试小店A"
COMPANY_FIXTURE = "测试科技有限公司"
PHONE_FIXTURE = "13800000001"
EMAIL_FIXTURE = "fake.person@example.com"
DOMAIN_FIXTURE = "shop.example.com"
PUBLIC_IP_FIXTURE = "203.0.113.9"
ADV_ID_FIXTURE = "9000000000000001"
CLI_FIXTURE = "cli_a1b2c3d4e5f6g7h8"
OU_FIXTURE = "ou_abcdef1234567890"
FEISHU_SECRET_FIXTURE = "FAKE_FEISHU_SECRET_9f8e7d"
BOARD_PASSWORD_FIXTURE = "FAKE_BOARD_PASSWORD_123"
APP_SECRET_FIXTURE = "FAKE_QC_APP_SECRET_abcd"

# 失败路径里假 sanitize 写入的哨兵：失败后不能出现在任何产物/残留目录中。
LEAK_SENTINEL = "FAKE_LEAK_SHOULD_NOT_ESCAPE_7c1d"

ALL_FIXTURE_LEAKS = (
    ALIAS_FIXTURE, COMPANY_FIXTURE, PHONE_FIXTURE, EMAIL_FIXTURE,
    DOMAIN_FIXTURE, PUBLIC_IP_FIXTURE, ADV_ID_FIXTURE, CLI_FIXTURE,
    OU_FIXTURE, FEISHU_SECRET_FIXTURE, BOARD_PASSWORD_FIXTURE,
    APP_SECRET_FIXTURE, HOSTNAME_FIXTURE,
)

FAILURE_SANITIZER = """\
import os
import sys

root = sys.argv[1]
with open(os.path.join(root, "logs.txt"), "a", encoding="utf-8") as f:
    f.write("\\n__LEAK_SENTINEL__\\n")
sys.stderr.write("模拟全量脱敏失败：PermissionError\\n")
sys.exit(1)
""".replace("__LEAK_SENTINEL__", LEAK_SENTINEL)

PARTIAL_FAILURE_SANITIZER = """\
import sys

sys.stderr.write("⚠ 脱敏失败：logs.txt（PermissionError）\\n")
sys.stdout.write("全量脱敏完成：处理 0 个文件（目录 /tmp/fake）\\n")
sys.exit(0)
"""

SILENT_SANITIZER = """\
import sys

sys.stdout.write("sanitize.py fixture: nothing done\\n")
sys.exit(0)
"""


class DiagSecurityTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="qc-diag-test-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.app = os.path.join(self.root, "app")
        self.out = os.path.join(self.root, "out")
        self.tool = os.path.join(self.root, "tool")
        self.bin = os.path.join(self.root, "bin")
        self.mktemp_log = os.path.join(self.root, "mktemp.log")
        for d in (self.app, self.out, self.tool, self.bin):
            os.makedirs(d)
        shutil.copy2(DIAG, os.path.join(self.tool, "diag.sh"))
        self._write_fixture_app()
        self._write_stubs()

    # ── 合成数据 / 桩命令 ────────────────────────────────────────────────
    def _write_fixture_app(self):
        for rel in ("config", "qc", "board", "logs"):
            os.makedirs(os.path.join(self.app, rel))

        def dump(rel, obj):
            with open(os.path.join(self.app, rel), "w", encoding="utf-8") as f:
                json.dump(obj, f, ensure_ascii=False)

        dump("config/feishu.json", {
            "app_id": CLI_FIXTURE,
            "app_secret": FEISHU_SECRET_FIXTURE,
            "bot_name": "合成机器人",
        })
        dump("config/accounts.json", {"accounts": [{
            "alias": ALIAS_FIXTURE,
            "adv": ADV_ID_FIXTURE,
        }]})
        dump("qc/app.json", {
            "client_id": "cli_zzzzzzzzzzzzzzzz",
            "app_secret": APP_SECRET_FIXTURE,
        })
        dump("board/board.json", {
            "password": BOARD_PASSWORD_FIXTURE,
            "accounts": [{"alias": ALIAS_FIXTURE}],
        })

        with open(os.path.join(self.app, "board", "VERSION"), "w", encoding="utf-8") as f:
            f.write("3.7.15-diag-fixture\n")
        with open(os.path.join(self.app, "qc", "brand.py"), "w", encoding="utf-8") as f:
            f.write("print('brand fixture ok')\n")
        with open(os.path.join(self.app, "logs", "board.log"), "w", encoding="utf-8") as f:
            f.write("\n".join([
                "2026-01-01 00:00:00 INFO 账户 %s 登录" % ALIAS_FIXTURE,
                "2026-01-01 00:00:01 INFO 公司 %s 联系人 测试员 手机 %s"
                % (COMPANY_FIXTURE, PHONE_FIXTURE),
                "2026-01-01 00:00:02 INFO 邮箱 %s 域名 %s IP %s"
                % (EMAIL_FIXTURE, DOMAIN_FIXTURE, PUBLIC_IP_FIXTURE),
                "2026-01-01 00:00:03 INFO host=%s open_id=%s cli=%s"
                % (HOSTNAME_FIXTURE, OU_FIXTURE, CLI_FIXTURE),
                "2026-01-01 00:00:04 INFO app_secret=%s advertiser_id=%s"
                % (FEISHU_SECRET_FIXTURE, ADV_ID_FIXTURE),
            ]) + "\n")

    def _stub(self, name, body):
        path = os.path.join(self.bin, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\n" + body)
        os.chmod(path, 0o755)
        return path

    def _write_stubs(self):
        real_mktemp = shutil.which("mktemp")
        self.assertIsNotNone(real_mktemp, "测试环境缺少 mktemp")

        # 真实的 Python 解释器垫片：保证 diag.sh 里的 python3 与当前解释器一致。
        self._stub("python3", 'exec %s "$@"\n' % shlex.quote(PYTHON))
        self._stub("hostname", "echo %s\n" % shlex.quote(HOSTNAME_FIXTURE))
        self._stub("uname", "echo 'Linux qc-fixture 6.0.0 #1 SMP'\n")
        self._stub("free", "echo 'Mem: 2048 1024 1024'\n")
        self._stub("df", "echo '/dev/fake 40G 10G 30G 25% /'\n")
        self._stub("systemctl", (
            'case "$1" in\n'
            '  --version) echo "systemd 999 (fixture)" ;;\n'
            '  list-timers) echo "qc-monitor.timer Mon 2026-01-01" ;;\n'
            '  *) echo "systemctl fixture: $*" ;;\n'
            'esac\n'
            'exit 0\n'
        ))
        self._stub("crontab", 'echo "0 * * * * root /opt/qc_monitor/run_hourly.sh host %s"\n'
                    % HOSTNAME_FIXTURE)
        self._stub("journalctl", (
            'echo "2026-01-01 journal fixture: %s %s %s"\n'
            % (ALIAS_FIXTURE, PHONE_FIXTURE, EMAIL_FIXTURE)
        ))
        self._stub("ss", 'echo "State Recv-Q Send-Q Local Address:Port"\n')
        self._stub("netstat", 'echo "State Recv-Q Send-Q Local Address:Port"\n')
        self._stub("nginx", (
            'if [ "$1" = "-v" ]; then\n'
            '  echo "nginx version: nginx/9.9.9" >&2\n'
            'else\n'
            '  echo "worker_processes 1;"\n'
            'fi\n'
        ))
        self._stub("curl", "echo 200\n")
        self._stub("certbot", 'echo "Certificate Name: fake.example"\n')

        # 记录 diag.sh 真正创建的临时目录，用来断言退出时已清理（含失败路径）。
        self._stub("mktemp", (
            'out=$(%s "$@") || exit $?\n'
            "printf '%%s\\n' \"$out\" >> %s\n"
            "printf '%%s\\n' \"$out\"\n"
        ) % (shlex.quote(real_mktemp), shlex.quote(self.mktemp_log)))

    def _install_real_sanitize(self):
        shutil.copy2(SANITIZE, os.path.join(self.tool, "sanitize.py"))

    def _install_fake_sanitize(self, body):
        with open(os.path.join(self.tool, "sanitize.py"), "w", encoding="utf-8") as f:
            f.write(body)

    def _run(self, path=None):
        env = dict(os.environ)
        if path is None:
            path = self.bin + os.pathsep + env.get("PATH", "/usr/bin:/bin")
        env["PATH"] = path
        env["QC_APP"] = self.app
        # macOS 的 bsdtar 默认会给带扩展属性的文件加 ._ 成员；Linux 目标环境没有这些。
        env["COPYFILE_DISABLE"] = "1"
        return subprocess.run(
            [BASH, os.path.join(self.tool, "diag.sh"), "--out", self.out],
            cwd=self.root, env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=120,
        )

    # ── 断言辅助 ──────────────────────────────────────────────────────────
    def _output(self, proc):
        return (proc.stdout or "") + (proc.stderr or "")

    def _assert_no_package(self, proc):
        self.assertNotEqual(proc.returncode, 0, "失败路径必须返回非 0 退出码")
        found = glob.glob(os.path.join(self.out, "qc-diag-*"))
        self.assertEqual(found, [], "失败路径不得留下任何诊断包（含 .part 半成品）")
        self.assertEqual(os.listdir(self.out), [], "失败路径输出目录应为空")
        text = self._output(proc)
        self.assertNotIn("已生成：", text, "失败路径不得输出成功提示")
        self.assertNotIn("把这个文件发给技术支持", text, "失败路径不得引导外发")
        self.assertNotIn("诊断包大小：", text, "失败路径不得输出成功摘要")
        self.assertNotIn("已全量脱敏", text)
        return text

    def _assert_temp_cleaned(self):
        paths = []
        if os.path.exists(self.mktemp_log):
            with open(self.mktemp_log, encoding="utf-8") as f:
                paths = [line.strip() for line in f if line.strip()]
        leaked = [p for p in paths if os.path.exists(p)]
        for p in leaked:
            shutil.rmtree(p, ignore_errors=True)
        self.assertEqual(leaked, [], "diag.sh 退出后遗留了临时目录：%r" % leaked)

    # ── 成功路径 ──────────────────────────────────────────────────────────
    def test_success_packages_only_after_full_sanitization(self):
        self._install_real_sanitize()
        proc = self._run()
        self.assertEqual(proc.returncode, 0, self._output(proc))
        self.assertIn("全量脱敏完成", proc.stdout)
        self.assertIn("已生成：", proc.stdout)

        pkgs = glob.glob(os.path.join(self.out, "qc-diag-*.tar.gz"))
        self.assertEqual(len(pkgs), 1, "成功路径应生成唯一诊断包：%r" % os.listdir(self.out))
        self.assertEqual(os.listdir(self.out), [os.path.basename(pkgs[0])],
                         "成功路径不应留下 .part 等半成品")
        self.assertRegex(os.path.basename(pkgs[0]),
                         r"^qc-diag-\d{8}-\d{6}\.tar\.gz$")

        texts = {}
        with tarfile.open(pkgs[0], "r:gz") as tf:
            self.assertEqual(set(tf.getnames()), EXPECTED_MEMBERS)
            for name in EXPECTED_MEMBERS:
                data = tf.extractfile(name).read()
                texts[name] = data.decode("utf-8", "replace")

        logs = texts["logs.txt"]
        # 合成敏感值在包内任何文件（尤其 logs.txt）都不能出现。
        for name, content in texts.items():
            for leak in ALL_FIXTURE_LEAKS:
                self.assertNotIn(leak, content,
                                 "%s 泄漏了合成敏感值 %r" % (name, leak))

        # logs.txt 确实经过了全量脱敏（而不是原样没被处理）。
        for placeholder in ("账号1", "<公司>", "<手机号>", "<邮箱>", "<域名>",
                            "203.0.*.*", "<主机名>", "<ID>", "cli_***", "ou_***",
                            "app_secret=***"):
            self.assertIn(placeholder, logs, "logs.txt 缺少脱敏占位符 %r" % placeholder)

        # config.txt 只输出脱敏预览，不输出任何合成密钥/密码原文。
        config = texts["config.txt"]
        self.assertIn("app_secret = ***", config)
        self.assertIn("password = ***", config)
        self.assertIn("脱敏预览", config)

        # 其他文本也会过一遍全量脱敏（例如 crontab 里的主机名 → <主机名>）。
        self.assertNotIn(HOSTNAME_FIXTURE, texts["README.txt"])
        self.assertNotIn(HOSTNAME_FIXTURE, texts["services.txt"])
        self.assertIn("<主机名>", texts["services.txt"])

        self._assert_temp_cleaned()

    # ── 缺文件路径 ────────────────────────────────────────────────────────
    def test_missing_sanitize_fails_closed_without_package(self):
        self.assertFalse(os.path.exists(os.path.join(self.tool, "sanitize.py")))
        proc = self._run()
        text = self._assert_no_package(proc)
        self.assertIn("未找到全量脱敏脚本", text)
        self.assertIn("sanitize.py", text)
        self.assertIn("未生成诊断包", text)
        self.assertIn("不要外发", text)
        self.assertIn("重新解压完整安装包", text)
        self._assert_temp_cleaned()

    def test_missing_python3_fails_closed_before_collecting_data(self):
        bare = os.path.join(self.root, "bare-bin")
        os.makedirs(bare)
        for name in ("id", "mkdir", "dirname"):
            real = shutil.which(name)
            self.assertIsNotNone(real, "测试环境缺少 %s" % name)
            os.symlink(real, os.path.join(bare, name))
        # 该 PATH 中没有 python3（也没有任何其他工具）。
        proc = self._run(path=bare)
        text = self._assert_no_package(proc)
        self.assertIn("未找到 python3", text)
        self.assertIn("无法执行全量脱敏", text)
        self.assertIn("未生成诊断包", text)
        self.assertIn("不要外发", text)
        self._assert_temp_cleaned()

    # ── 失败路径 ──────────────────────────────────────────────────────────
    def test_sanitize_nonzero_exit_fails_closed(self):
        self._install_fake_sanitize(FAILURE_SANITIZER)
        proc = self._run()
        text = self._assert_no_package(proc)
        self.assertIn("全量脱敏失败", text)
        self.assertIn("退出码 1", text)
        self.assertIn("模拟全量脱敏失败", text)  # 保留 sanitize.py 的原始错误，方便排障
        self.assertIn("未生成诊断包", text)
        self.assertIn("请勿外发", text)
        self._assert_temp_cleaned()
        # 假 sanitize 失败前写入的哨兵不能通过任何残留文件/目录逃逸。
        for base, _dirs, files in os.walk(self.root):
            if base.startswith(self.bin) or base == self.tool:
                continue
            for name in files:
                with open(os.path.join(base, name), "rb") as f:
                    self.assertNotIn(LEAK_SENTINEL.encode(), f.read(),
                                     "失败后仍有敏感哨兵残留：%s" % os.path.join(base, name))

    def test_partial_sanitize_failure_exit_zero_still_fails_closed(self):
        self._install_fake_sanitize(PARTIAL_FAILURE_SANITIZER)
        proc = self._run()
        text = self._assert_no_package(proc)
        self.assertIn("脱敏失败", text)
        self.assertIn("未完整通过", text)
        self.assertIn("未生成诊断包", text)
        # sanitize.py 的误导性「全量脱敏完成」stdout 不应被当成功播报。
        self.assertNotIn("全量脱敏完成", proc.stdout)
        self._assert_temp_cleaned()

    def test_sanitize_without_completion_confirmation_fails_closed(self):
        self._install_fake_sanitize(SILENT_SANITIZER)
        proc = self._run()
        text = self._assert_no_package(proc)
        self.assertIn("未收到全量脱敏完成确认", text)
        self.assertIn("未生成诊断包", text)
        self._assert_temp_cleaned()

    def test_packaging_failure_leaves_no_partial_package(self):
        self._install_real_sanitize()
        self._stub("tar", "echo 'tar fixture: simulated failure' >&2\nexit 1\n")
        proc = self._run()
        text = self._assert_no_package(proc)
        self.assertIn("打包失败", text)
        self.assertIn("未生成诊断包", text)
        self._assert_temp_cleaned()


class DiagReleaseTemplateTest(unittest.TestCase):
    """客户包实际读取 release_assets 模板，必须与修复后的来源模板保持一致。"""

    def test_release_template_synced_and_unchanged_by_packaging_desensitize(self):
        with open(DIAG, encoding="utf-8") as f:
            source = f.read()
        with open(RELEASE_DIAG, encoding="utf-8") as f:
            release = f.read()
        self.assertEqual(
            release, source,
            "qc_board/release_assets/diag.sh 与 qc_deploy/diag.sh 不一致；客户包会带旧版诊断逻辑",
        )

        # 公开仓库不含内部打包脚本（私有映射表只在私有仓库），这里先验证公开模板的
        # 关键失败关闭逻辑完整，再跳过“打包脱敏不改写模板”的私有契约校验。
        for marker in (
            "SAN_RC", "PKG_TMP", "全量脱敏失败", "全量脱敏完成",
            "未生成诊断包", "截断后重新打包失败",
        ):
            self.assertIn(marker, source, "发布版 diag.sh 缺少关键失败关闭逻辑：%s" % marker)
        for old in ("scrub_text", "只做基础脱敏"):
            self.assertNotIn(old, source, "发布版 diag.sh 仍含旧版回退逻辑：%s" % old)
        self.skipTest("公开仓库不含内部打包脚本（仅私有仓库有），跳过打包脱敏不改写模板的契约校验")


if __name__ == "__main__":
    unittest.main()
