#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""诊断包全量脱敏（qc_deploy/sanitize.py）回归。

为什么不放进 diag.sh 直接测：脱敏是「宁可多洗不可漏洗」的安全边界，
必须有可复跑的单测，不能靠人眼看。

覆盖：
  · 账户别名（alias/short）→ 账号N；品牌词「油墩子」保留
  · 公司名 / 负责人姓名 / 手机号 / 邮箱 / 身份证
  · cli_ / ou_ / Bearer / JWT / 长十六进制 / key=value / JSON "k":"v"
  · 12 位以上 ID、公网 IP（留两段）、私网 IP（保留）、域名（官方域名保留）
  · 主机名（--hostname 传入）

运行（仓库根目录）：
    python3 -m unittest discover -s qc_board/tests -v
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "qc_deploy"))
import sanitize  # noqa: E402


def repl(aliases=(), hostname="qc-prod-01"):
    return sanitize.build_replacer(list(aliases), hostname)


class SanitizeTest(unittest.TestCase):
    def test_alias_masked_except_brand(self):
        f = repl(["示例账户E", "示例计划A小店", "油墩子"])
        out = f("账号 示例账户E 与 示例计划A小店；油墩子千川投放助手")
        self.assertIn("账号1", out)
        self.assertIn("账号2", out)
        self.assertNotIn("示例账户E", out)
        self.assertNotIn("示例计划A小店", out)
        self.assertIn("油墩子千川投放助手", out)

    def test_personal_and_company(self):
        f = repl()
        out = f("示例科技有限公司 负责人：张三 手机 13800000001 "
                "邮箱 a@b.com 身份证 110101199001011234")
        self.assertIn("<公司>", out)
        self.assertIn("<姓名>", out)
        self.assertIn("<手机号>", out)
        self.assertIn("<邮箱>", out)
        self.assertIn("<身份证>", out)
        for leak in ("示例科技", "张三", "13800000001", "a@b.com", "110101"):
            self.assertNotIn(leak, out)

    def test_secrets(self):
        f = repl()
        out = f("app_id=cli_a1b2c3d4e5 app_secret=s3cr3tValue123 "
                '{"access_token":"abcdef1234567890"} '
                "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.cGF5bG9hZA.c2ln "
                "hash=5f4dcc3b5aa765d61d8327deb882cf99aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")
        for leak in ("cli_a1b2c3d4e5", "s3cr3tValue123", "abcdef1234567890",
                     "eyJhbGciOiJIUzI1NiJ9", "5f4dcc3b5aa765d61d8327d"):
            self.assertNotIn(leak, out)
        self.assertIn("app_id=***", out)

    def test_ids_ips_domains(self):
        f = repl(hostname="qc-prod-01")
        out = f("adv=1234567890123456 访问 https://uniquedomain.com/login "
                "来自 203.0.113.10；本机 127.0.0.1 10.0.0.5 172.16.3.4 172.32.0.1")
        self.assertNotIn("1234567890123456", out)
        self.assertIn("<ID>", out)
        self.assertNotIn("uniquedomain", out)
        self.assertIn("<域名>", out)
        self.assertNotIn("203.0.113.10", out)
        self.assertIn("127.0.0.1", out)
        self.assertIn("10.0.0.5", out)
        self.assertIn("172.16.3.4", out)
        self.assertNotIn("172.32.0.1", out)

    def test_official_domains_kept(self):
        f = repl()
        for d in ("open.oceanengine.com", "api.feishu.cn", "ifconfig.me"):
            self.assertIn(d, f("curl %s" % d))

    def test_feishu_message_id(self):
        f = repl()
        # 明显合成的消息 ID：中间嵌入伪造手机号段，验证整体替换为 om_*** 且不误判为手机号
        out = f("msg=om_xfake13800000001abc")
        self.assertNotIn("om_xfake", out)
        self.assertIn("om_***", out)
        # 手机号嵌在字母/下划线中间时不能误判
        self.assertNotIn("<手机号>", out)

    def test_placeholder_untouched(self):
        f = repl()
        self.assertEqual("app_id = <id len=20>", f("app_id = <id len=20>"))

    def test_hostname(self):
        f = repl(hostname="qc-prod-01")
        self.assertNotIn("qc-prod-01", f("host qc-prod-01"))


if __name__ == "__main__":
    unittest.main()
