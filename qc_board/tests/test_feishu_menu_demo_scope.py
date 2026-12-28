#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""飞书演示模式作用域回归（隔离单测：不触网、不读写真实配置/状态）。

线上问题：菜单事件通常只有 operator.open_id、没有 chat_id，旧实现按 chat_id
存演示开关，菜单点「演示」会写进空字符串 key；之后所有人点菜单「帮助」都读到
这个空 key 进演示，而手动消息用真实 chat_id 查不到，于是菜单和手动表现不一致。

覆盖：
  · 菜单事件（无 chat_id）点「演示」→ 手动发言仍处于演示；
    手动「演示」→ 菜单「帮助」同样处于演示；菜单/手动「退出演示」后恢复真实帮助
  · 不同 open_id 在空 chat_id 下隔离、交叉操作互不影响
  · 旧版遗留的空字符串 key（""）被忽略，下一次写入时清理，不再污染任何用户
  · 旧版按 chat_id 存的未过期演示一次性迁到 open_id（沿用旧 ts，只删当前
    chat）；open:<id> 优先于旧 chat 状态；过期/空 key 不迁移、不写、不复活
  · 无 open_id 的旧调用仍按 chat_id 兼容；带 chat_id 的退出会清掉该 chat 旧 key
  · 24h 过期、无作用域不写空 key、复用 _save_json 原子写（无 .tmp 残留）
  · 鉴权顺序不放松：非白名单/缺失 open_id 的菜单事件与消息不执行、不写状态

运行（仓库根目录）：
    python3 -m unittest discover -s qc_board/tests -p 'test_feishu_menu_demo_scope.py' -v
"""
import json
import os
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(_HERE))   # qc_board/

import feishu_bot as bot  # noqa: E402
import feishu_menu  # noqa: E402

# 全部是明显的假 ID，不含任何真实 open_id / chat_id / token / 配置。
OPEN_A = "ou_test_alpha"
OPEN_B = "ou_test_beta"
OUTSIDER = "ou_test_outsider"
CHAT_A = "oc_test_chat_a"
CHAT_B = "oc_test_chat_b"
CHAT_OUTSIDER = "oc_test_chat_outsider"

USER_KEY_A = "open:" + OPEN_A
USER_KEY_B = "open:" + OPEN_B


class _SyncThread:
    """替代 feishu_bot.threading：handle_event 派发的线程同步执行，便于断言。"""

    def __init__(self, target=None, args=(), kwargs=None, daemon=None):
        self.target = target
        self.args = args
        self.kwargs = kwargs or {}
        self.daemon = daemon

    def start(self):
        if self.target:
            self.target(*self.args, **self.kwargs)


class _IsolatedDemoTest(unittest.TestCase):
    """临时配置/状态/日志 + 同步线程 + 禁止真实网络和卡片发送。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="qc-feishu-demo-scope-")
        self.addCleanup(self._tmp.cleanup)
        d = self._tmp.name
        self.cfg_path = os.path.join(d, "feishu.json")
        self.demo_path = os.path.join(d, "feishu_demo.json")
        self.pending_path = os.path.join(d, "feishu_pending.json")
        self.seen_path = os.path.join(d, "feishu_seen.json")
        self.log_path = os.path.join(d, "feishu_cmd_log.jsonl")
        self._seq = 0
        self.sent = []

        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump({"open_id": OPEN_A, "allow_open_ids": [OPEN_B]}, f)

        def fake_send(chat_id, text, open_id=""):
            self.sent.append({"chat_id": chat_id, "text": text,
                              "open_id": open_id})
            return {"code": 0}

        patches = [
            mock.patch.object(bot, "CFG_PATH", self.cfg_path),
            mock.patch.object(bot, "DEMO_PATH", self.demo_path),
            mock.patch.object(bot, "PEND_PATH", self.pending_path),
            mock.patch.object(bot, "SEEN_PATH", self.seen_path),
            mock.patch.object(bot, "CMD_LOG", self.log_path),
            # 兜底：任何真实网络/卡片发送都直接失败，绝不碰线上
            mock.patch.object(bot, "_http",
                              side_effect=AssertionError("单测禁止访问飞书接口")),
            mock.patch.object(bot, "send", new=fake_send),
            mock.patch.object(bot, "_card_mod", return_value=None),
            mock.patch.object(bot, "threading",
                              types.SimpleNamespace(Thread=_SyncThread)),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    # ---------- 临时文件小工具 ----------
    def read_demo(self):
        try:
            with open(self.demo_path, encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            return {}

    def seed_demo(self, db):
        with open(self.demo_path, "w", encoding="utf-8") as f:
            json.dump(db, f)

    def assert_no_real_ids(self):
        """测试文件/状态只含假 ID；顺手确认没写出真实 empty key 之外的意外键。"""
        db = self.read_demo()
        for key in db:
            self.assertTrue(
                key in ("", CHAT_A, CHAT_B, USER_KEY_A, USER_KEY_B),
                "出现预期外的演示状态 key：%r" % (key,))

    # ---------- 事件构造 ----------
    def _next_id(self, prefix):
        self._seq += 1
        return "evt-%s-%d" % (prefix, self._seq)

    def menu_event(self, key, open_id=OPEN_A, event_id=None, chat_id=None):
        ev = {
            "operator": {"operator_id": {"open_id": open_id}},
            "event_key": key,
            "timestamp": 1669364458,
        }
        if chat_id is not None:
            ev["context"] = {"open_chat_id": chat_id}
        return {
            "schema": "2.0",
            "header": {"event_id": event_id or self._next_id("menu"),
                       "event_type": "application.bot.menu_v6",
                       "create_time": "0"},
            "event": ev,
        }

    def chat_event(self, text, open_id=OPEN_A, chat_id=CHAT_A, event_id=None):
        msg = {"chat_id": chat_id, "message_type": "text",
               "content": json.dumps({"text": text}, ensure_ascii=False)}
        return {
            "schema": "2.0",
            "header": {"event_id": event_id or self._next_id("msg"),
                       "event_type": "im.message.receive_v1",
                       "create_time": "0"},
            "event": {"sender": {"sender_id": {"open_id": open_id},
                                 "sender_type": "user"},
                      "message": msg},
        }

    def post(self, body):
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        return bot.handle_event(raw)

    def click_menu(self, key, open_id=OPEN_A):
        before = len(self.sent)
        code, payload = self.post(self.menu_event(key, open_id))
        self.assertEqual((code, payload), (200, {"code": 0}))
        if len(self.sent) == before:
            return None
        self.assertEqual(len(self.sent), before + 1)
        return self.sent[-1]

    def send_chat(self, text, open_id=OPEN_A, chat_id=CHAT_A):
        before = len(self.sent)
        code, payload = self.post(self.chat_event(text, open_id, chat_id))
        self.assertEqual((code, payload), (200, {"code": 0}))
        if len(self.sent) == before:
            return None
        self.assertEqual(len(self.sent), before + 1)
        return self.sent[-1]

    def deliver_menu_command(self, open_id, cmd):
        """菜单/卡片事件经 to_command 翻译出 cmd 后交给 _process_menu 的路径。"""
        before = len(self.sent)
        body = self.menu_event("exit-demo", open_id=open_id)
        bot._process_menu(body, cmd)
        if len(self.sent) == before:
            return None
        self.assertEqual(len(self.sent), before + 1)
        return self.sent[-1]


class DemoScopeHelperTest(_IsolatedDemoTest):
    """is_demo / set_demo 的作用域与兼容语义。"""

    def test_open_id_scope_isolated_when_chat_id_empty(self):
        self.assertTrue(bot.set_demo("", True, open_id=OPEN_A))
        self.assertTrue(bot.is_demo("", open_id=OPEN_A))
        self.assertFalse(bot.is_demo("", open_id=OPEN_B))
        self.assertFalse(bot.is_demo(""))
        self.assertEqual(bot._demo_key("", OPEN_A), USER_KEY_A)
        self.assertEqual(set(self.read_demo()), {USER_KEY_A})
        self.assertNotIn("", self.read_demo())

    def test_same_empty_chat_two_users_do_not_share(self):
        self.assertTrue(bot.set_demo("", True, open_id=OPEN_A))
        self.assertTrue(bot.set_demo("", True, open_id=OPEN_B))
        self.assertTrue(bot.is_demo("", open_id=OPEN_A))
        self.assertTrue(bot.is_demo("", open_id=OPEN_B))
        self.assertEqual(set(self.read_demo()), {USER_KEY_A, USER_KEY_B})

        bot.set_demo("", False, open_id=OPEN_A)
        self.assertFalse(bot.is_demo("", open_id=OPEN_A))
        self.assertTrue(bot.is_demo("", open_id=OPEN_B))
        self.assertEqual(set(self.read_demo()), {USER_KEY_B})

    def test_chat_id_does_not_replace_open_id_scope(self):
        # 菜单事件即使带了 chat 上下文，也按已鉴权用户作用域存，避免群聊串状态。
        self.assertTrue(bot.set_demo(CHAT_A, True, open_id=OPEN_A))
        self.assertTrue(bot.is_demo("", open_id=OPEN_A))
        self.assertTrue(bot.is_demo(CHAT_A, open_id=OPEN_A))
        self.assertFalse(bot.is_demo(CHAT_A))          # 旧无 open_id 调用看不到
        self.assertEqual(set(self.read_demo()), {USER_KEY_A})

    def test_legacy_chat_id_callers_still_work_and_migrate(self):
        # 保持旧签名/旧 chat 作用域：不传 open_id 的调用照旧按 chat_id 开关。
        self.assertTrue(bot.set_demo(CHAT_A, True))
        self.assertTrue(bot.is_demo(CHAT_A))
        self.assertFalse(bot.is_demo(CHAT_B))
        self.assertEqual(set(self.read_demo()), {CHAT_A})
        # 已鉴权路径带同 chat 调用时，把旧 chat 状态一次性迁到用户作用域；
        # 别的 chat 不会触发迁移。
        self.assertFalse(bot.is_demo(CHAT_B, open_id=OPEN_A))
        self.assertEqual(set(self.read_demo()), {CHAT_A})
        self.assertTrue(bot.is_demo(CHAT_A, open_id=OPEN_A))
        self.assertEqual(set(self.read_demo()), {USER_KEY_A})
        self.assertTrue(bot.is_demo("", open_id=OPEN_A))
        self.assertFalse(bot.is_demo(CHAT_A))      # 旧 chat key 已迁走
        bot.set_demo(CHAT_A, False, open_id=OPEN_A)
        self.assertFalse(bot.is_demo(CHAT_A))
        self.assertFalse(bot.is_demo("", open_id=OPEN_A))
        self.assertEqual(self.read_demo(), {})

    def test_legacy_chat_fresh_migrates_preserving_old_ts(self):
        legacy_ts = time.time() - 3600
        self.seed_demo({CHAT_A: {"ts": legacy_ts}})
        self.assertTrue(bot.is_demo(CHAT_A, open_id=OPEN_A))
        db = self.read_demo()
        self.assertEqual(set(db), {USER_KEY_A})
        self.assertEqual(db[USER_KEY_A]["ts"], legacy_ts)   # 沿用旧 ts，不续期
        self.assertFalse(bot.is_demo(CHAT_A))               # 旧 chat key 已删除
        self.assertTrue(bot.is_demo("", open_id=OPEN_A))    # 随后菜单无 chat 仍演示
        self.assertFalse(bot.is_demo("", open_id=OPEN_B))
        self.assertFalse(os.path.exists(self.demo_path + ".tmp"))

    def test_legacy_chat_expired_is_not_migrated_and_writes_nothing(self):
        old = time.time() - bot.DEMO_TTL - 5
        self.seed_demo({CHAT_A: {"ts": old}})
        with open(self.demo_path, "rb") as f:
            before = f.read()
        self.assertFalse(bot.is_demo(CHAT_A, open_id=OPEN_A))
        self.assertFalse(bot.is_demo("", open_id=OPEN_A))
        with open(self.demo_path, "rb") as f:
            self.assertEqual(f.read(), before)     # 过期旧状态不迁移、不写、不复活
        self.assertEqual(set(self.read_demo()), {CHAT_A})

    def test_migrated_entry_expires_on_original_ttl(self):
        legacy_ts = time.time() - 60
        self.seed_demo({CHAT_A: {"ts": legacy_ts}})
        self.assertTrue(bot.is_demo(CHAT_A, open_id=OPEN_A))
        fake_time = types.SimpleNamespace(
            time=lambda: legacy_ts + bot.DEMO_TTL + 1)
        with mock.patch.object(bot, "time", fake_time):
            self.assertFalse(bot.is_demo("", open_id=OPEN_A))
        self.assertEqual(self.read_demo(), {})

    def test_open_key_takes_precedence_over_fresh_legacy_key(self):
        legacy_ts = time.time() - 7200
        open_ts = time.time() - 60
        self.seed_demo({CHAT_A: {"ts": legacy_ts},
                        USER_KEY_A: {"ts": open_ts}})
        self.assertTrue(bot.is_demo(CHAT_A, open_id=OPEN_A))
        db = self.read_demo()
        self.assertEqual(db[USER_KEY_A]["ts"], open_ts)   # 不改写 open ts
        self.assertEqual(db[CHAT_A]["ts"], legacy_ts)     # 未迁移、未误删旧 key
        self.assertEqual(set(db), {USER_KEY_A, CHAT_A})

    def test_expired_open_key_wins_over_fresh_legacy_key(self):
        self.seed_demo({
            USER_KEY_A: {"ts": time.time() - bot.DEMO_TTL - 5},
            CHAT_A: {"ts": time.time() - 10},
        })
        # open key 存在（即使过期）就以 open 为准：false，且不能迁旧 chat 状态。
        self.assertFalse(bot.is_demo(CHAT_A, open_id=OPEN_A))
        self.assertFalse(bot.is_demo("", open_id=OPEN_A))
        self.assertEqual(self.read_demo(), {})

    def test_legacy_migration_isolated_across_users_and_chats(self):
        legacy_ts = time.time() - 30
        self.seed_demo({CHAT_A: {"ts": legacy_ts}})
        # 别的用户/别的 chat 不触发迁移、不串状态。
        self.assertFalse(bot.is_demo(CHAT_B, open_id=OPEN_B))
        self.assertEqual(set(self.read_demo()), {CHAT_A})
        # A 用 CHAT_A 迁移后，旧 key 绑定到 A；B 再用同一 chat 也拿不到。
        self.assertTrue(bot.is_demo(CHAT_A, open_id=OPEN_A))
        self.assertFalse(bot.is_demo(CHAT_A, open_id=OPEN_B))
        self.assertFalse(bot.is_demo("", open_id=OPEN_B))
        self.assertEqual(set(self.read_demo()), {USER_KEY_A})
        self.assertEqual(self.read_demo()[USER_KEY_A]["ts"], legacy_ts)

    def test_empty_key_is_never_migrated_even_with_chat_id(self):
        self.seed_demo({"": {"ts": time.time()}})
        self.assertFalse(bot.is_demo("", open_id=OPEN_A))
        self.assertFalse(bot.is_demo(CHAT_A, open_id=OPEN_A))
        self.assertFalse(bot.is_demo(CHAT_A, open_id=OPEN_B))
        self.assertEqual(set(self.read_demo()), {""})
        # 空 key 不生效，也不阻断真实帮助；下一次写入时才清理。
        self.assertEqual(bot.run_command("帮助", CHAT_A, OPEN_A), bot.HELP)
        self.assertFalse(bot.set_demo("", True))
        self.assertEqual(set(self.read_demo()), {""})

    def test_legacy_chat_id_run_command_still_in_demo(self):
        # 无 open_id 的旧 run_command 调用仍按 chat_id 兼容。
        self.assertTrue(bot.set_demo(CHAT_A, True))
        reply = bot.run_command("帮助", CHAT_A)
        self.assertNotEqual(reply, bot.HELP)
        self.assertIn("查数据", reply)

    def test_legacy_empty_key_is_ignored(self):
        self.seed_demo({"": {"ts": time.time()}})
        self.assertFalse(bot.is_demo(""))
        self.assertFalse(bot.is_demo("", open_id=OPEN_A))
        self.assertFalse(bot.is_demo("", open_id=OPEN_B))
        self.assertEqual(bot._demo_key("", ""), "")
        # 无作用域 set 不写任何 key（也不新建/污染空 key 或某个用户 key）
        self.assertFalse(bot.set_demo("", True))
        self.assertEqual(set(self.read_demo()), {""})

    def test_write_cleans_legacy_empty_key(self):
        self.seed_demo({"": {"ts": time.time()}})
        self.assertTrue(bot.set_demo("", True, open_id=OPEN_A))
        db = self.read_demo()
        self.assertEqual(set(db), {USER_KEY_A})
        self.assertNotIn("", db)
        self.assertTrue(bot.is_demo("", open_id=OPEN_A))
        self.assertFalse(bot.is_demo("", open_id=OPEN_B))

    def test_expired_entries_are_removed(self):
        old = time.time() - bot.DEMO_TTL - 5
        self.seed_demo({USER_KEY_A: {"ts": old},
                        USER_KEY_B: {"ts": time.time()},
                        CHAT_A: {"ts": old}})
        self.assertFalse(bot.is_demo("", open_id=OPEN_A))
        self.assertTrue(bot.is_demo("", open_id=OPEN_B))
        self.assertFalse(bot.is_demo(CHAT_A))
        self.assertEqual(set(self.read_demo()), {USER_KEY_B})

    def test_no_scope_never_writes_state(self):
        self.assertFalse(bot.set_demo("", True))
        self.assertFalse(bot.set_demo("", True, open_id="   "))
        self.assertFalse(bot.set_demo("   ", True, open_id=""))
        self.assertFalse(bot.is_demo(""))
        self.assertFalse(bot.is_demo("", open_id="   "))
        # 无作用域时 run_command 也不能假装“已进入演示”。
        reply = bot.run_command("演示", "", "")
        self.assertIn("缺少用户或会话标识", reply)
        self.assertFalse(os.path.exists(self.demo_path))

    def test_atomic_write_keeps_other_users_and_leaves_no_tmp(self):
        bot.set_demo("", True, open_id=OPEN_A)
        bot.set_demo("", True, open_id=OPEN_B)
        bot.set_demo("", False, open_id=OPEN_A)
        self.assertEqual(set(self.read_demo()), {USER_KEY_B})
        self.assertFalse(os.path.exists(self.demo_path + ".tmp"))
        with open(self.demo_path, encoding="utf-8") as f:
            json.load(f)          # 状态文件始终是完整合法 JSON


class MenuDemoScopeFlowTest(_IsolatedDemoTest):
    """走真实事件入口：菜单事件无 chat_id，消息事件带真实 chat_id。"""

    def test_fresh_menu_help_returns_real_help(self):
        menu_reply = self.click_menu("help")
        chat_reply = self.send_chat("帮助")
        self.assertIsNotNone(menu_reply)
        self.assertEqual(menu_reply["text"], bot.HELP)
        self.assertEqual(chat_reply["text"], bot.HELP)
        self.assertEqual(self.read_demo(), {})

    def test_menu_demo_then_chat_then_menu_exit(self):
        # 1) 菜单“演示”：事件只有 operator.open_id，没有 chat_id；回复回退 open_id。
        r = self.click_menu("demo")
        self.assertIsNotNone(r)
        self.assertIn("已进入演示模式", r["text"])
        self.assertEqual(r["chat_id"], "")
        self.assertEqual(r["open_id"], OPEN_A)
        self.assertEqual(set(self.read_demo()), {USER_KEY_A})
        self.assertTrue(bot.is_demo("", open_id=OPEN_A))

        # 2) 手动发言用真实 chat_id 查状态，仍处于演示；真实状态查询不得被调用。
        with mock.patch.object(
                bot, "cmd_status",
                side_effect=AssertionError("演示模式不应调用真实状态查询")):
            r = self.send_chat("状态")
        self.assertIsNotNone(r)
        self.assertIn("演示模式", r["text"])
        self.assertEqual(r["chat_id"], CHAT_A)
        self.assertEqual(r["open_id"], OPEN_A)
        self.assertTrue(bot.is_demo(CHAT_A, open_id=OPEN_A))

        # 3) 手动“帮助”走演示帮助，而不是真实 HELP。
        r = self.send_chat("帮助")
        self.assertNotEqual(r["text"], bot.HELP)
        self.assertIn("查数据", r["text"])

        # 4) 菜单/卡片事件翻译出的“退出演示”（无 chat_id）按同一用户作用域退出。
        r = self.deliver_menu_command(OPEN_A, "退出演示")
        self.assertIsNotNone(r)
        self.assertEqual(r["text"], "已退出演示模式，恢复真实数据。")
        self.assertEqual(r["chat_id"], "")
        self.assertFalse(bot.is_demo("", open_id=OPEN_A))
        self.assertFalse(bot.is_demo(CHAT_A, open_id=OPEN_A))
        self.assertEqual(self.read_demo(), {})

        # 5) 退出后手动/菜单帮助都回到真实 HELP。
        self.assertEqual(self.send_chat("帮助")["text"], bot.HELP)
        self.assertEqual(self.click_menu("help")["text"], bot.HELP)

    def test_manual_demo_then_menu_help_is_demo_then_manual_exit(self):
        r = self.send_chat("演示")
        self.assertIn("已进入演示模式", r["text"])
        self.assertEqual(set(self.read_demo()), {USER_KEY_A})

        # 手动进入后，菜单“帮助”（无 chat_id）也必须看到同一个用户作用域。
        r = self.click_menu("help")
        self.assertIsNotNone(r)
        self.assertNotEqual(r["text"], bot.HELP)
        self.assertIn("查数据", r["text"])
        self.assertEqual(r["chat_id"], "")
        self.assertEqual(r["open_id"], OPEN_A)

        # 手动退出；之后菜单“帮助”恢复真实 HELP。
        r = self.send_chat("退出演示")
        self.assertEqual(r["text"], "已退出演示模式，恢复真实数据。")
        self.assertFalse(bot.is_demo(CHAT_A, open_id=OPEN_A))
        self.assertFalse(bot.is_demo("", open_id=OPEN_A))
        self.assertEqual(self.click_menu("help")["text"], bot.HELP)

    def test_legacy_chat_demo_survives_upgrade_then_menu_help_is_demo(self):
        # 上线回归：旧版手动开的演示存在真实 chat_id key；升级后第一条手动
        # 消息不能静默退回真实模式，而是迁移到 open_id 并保持演示。
        legacy_ts = time.time() - 120
        self.seed_demo({CHAT_A: {"ts": legacy_ts}})
        r = self.send_chat("帮助")
        self.assertNotEqual(r["text"], bot.HELP)
        self.assertIn("查数据", r["text"])
        db = self.read_demo()
        self.assertEqual(set(db), {USER_KEY_A})
        self.assertEqual(db[USER_KEY_A]["ts"], legacy_ts)

        # 迁移后菜单（无 chat_id）也看到同一用户作用域。
        r = self.click_menu("help")
        self.assertNotEqual(r["text"], bot.HELP)
        self.assertIn("查数据", r["text"])

        # 手动退出后真实恢复；旧 chat key 已不存在，不会被再次迁回演示。
        r = self.send_chat("退出演示")
        self.assertEqual(r["text"], "已退出演示模式，恢复真实数据。")
        self.assertEqual(self.read_demo(), {})
        self.assertEqual(self.send_chat("帮助")["text"], bot.HELP)
        self.assertEqual(self.click_menu("help")["text"], bot.HELP)

    def test_manual_exit_first_clears_legacy_chat_state(self):
        # 旧版用户升级后第一条就是“退出演示”：必须连旧 chat key 一起清掉，
        # 下一条帮助不能又被旧状态迁回演示。
        self.seed_demo({CHAT_A: {"ts": time.time() - 60}})
        r = self.send_chat("退出演示")
        self.assertEqual(r["text"], "已退出演示模式，恢复真实数据。")
        self.assertEqual(self.read_demo(), {})
        self.assertEqual(self.send_chat("帮助")["text"], bot.HELP)
        self.assertEqual(self.click_menu("help")["text"], bot.HELP)

    def test_chatless_menu_help_cannot_infer_legacy_chat_demo(self):
        # 旧 chat 状态存在时，无 chat_id 的菜单无法安全推断归属，不能猜/共享。
        self.seed_demo({CHAT_A: {"ts": time.time() - 60}})
        self.assertEqual(self.click_menu("help", OPEN_A)["text"], bot.HELP)
        self.assertEqual(self.click_menu("help", OPEN_B)["text"], bot.HELP)
        self.assertEqual(set(self.read_demo()), {CHAT_A})
        # 同用户带真实 chat_id 的第一条消息会迁移并保持演示。
        self.assertNotEqual(
            self.send_chat("帮助", OPEN_A, CHAT_A)["text"], bot.HELP)
        self.assertEqual(set(self.read_demo()), {USER_KEY_A})

    def test_two_users_cross_with_empty_chat(self):
        # A 用菜单进入演示（无 chat_id）；B 的菜单/手动帮助都应为真实 HELP。
        self.click_menu("demo", OPEN_A)
        r = self.click_menu("help", OPEN_B)
        self.assertEqual(r["text"], bot.HELP)
        self.assertEqual(r["open_id"], OPEN_B)
        self.assertEqual(self.send_chat("帮助", OPEN_B, CHAT_B)["text"], bot.HELP)

        # A 手动帮助仍处于演示。
        r = self.send_chat("帮助", OPEN_A, CHAT_A)
        self.assertIn("查数据", r["text"])
        self.assertNotEqual(r["text"], bot.HELP)

        # B 手动进入演示；A 菜单退出不应影响 B。
        self.send_chat("演示", OPEN_B, CHAT_B)
        self.deliver_menu_command(OPEN_A, "退出演示")
        self.assertFalse(bot.is_demo("", open_id=OPEN_A))
        self.assertTrue(bot.is_demo("", open_id=OPEN_B))
        self.assertTrue(bot.is_demo(CHAT_B, open_id=OPEN_B))
        self.assertIn("查数据", self.click_menu("help", OPEN_B)["text"])
        self.assertEqual(self.click_menu("help", OPEN_A)["text"], bot.HELP)
        # 文件里只剩 B 的用户 key：无空 key、无 chat key。
        self.assertEqual(set(self.read_demo()), {USER_KEY_B})

    def test_menu_help_ignores_old_empty_key_and_cleans_it(self):
        # 旧版本菜单“演示”写下的空字符串 key：所有人共用、24h 才过期。
        self.seed_demo({"": {"ts": time.time()}})
        self.assertFalse(bot.is_demo(""))

        # 旧空键还在时，A/B 点菜单“帮助”都应是真实 HELP，而不是被空键污染。
        self.assertEqual(self.click_menu("help", OPEN_A)["text"], bot.HELP)
        self.assertEqual(self.click_menu("help", OPEN_B)["text"], bot.HELP)

        # A 点菜单“演示”：写 A 自己的用户 key，并顺手清掉旧空 key。
        r = self.click_menu("demo", OPEN_A)
        self.assertIn("已进入演示模式", r["text"])
        db = self.read_demo()
        self.assertEqual(set(db), {USER_KEY_A})
        self.assertNotIn("", db)

        # 只有 A 进演示；B 点菜单“帮助”仍是真实 HELP。
        self.assertNotEqual(self.click_menu("help", OPEN_A)["text"], bot.HELP)
        self.assertEqual(self.click_menu("help", OPEN_B)["text"], bot.HELP)
        self.assert_no_real_ids()

    def test_menu_with_chat_context_uses_open_id_scope(self):
        # 若某些菜单/卡片事件带 context.open_chat_id，也仍按 open_id 存，
        # 不能让同群其他白名单用户共享演示状态。
        body = self.menu_event("demo", OPEN_A, chat_id=CHAT_A)
        bot._process_menu(body, feishu_menu.to_command(body))
        self.assertEqual(set(self.read_demo()), {USER_KEY_A})
        self.assertTrue(bot.is_demo(CHAT_A, open_id=OPEN_A))
        self.assertFalse(bot.is_demo(CHAT_A, open_id=OPEN_B))

    def test_auth_still_checked_before_demo_state(self):
        # 1) 非白名单菜单事件：不执行、不回复、不写状态。
        body = self.menu_event("demo", OUTSIDER)
        code, payload = self.post(body)
        self.assertEqual((code, payload), (200, {"code": 0}))
        self.assertEqual(self.sent, [])
        self.assertEqual(self.read_demo(), {})

        # 2) 缺 open_id 的菜单事件同样直接拒绝。
        body = self.menu_event("demo", "")
        bot._process_menu(body, "演示")
        self.assertEqual(self.sent, [])
        self.assertEqual(self.read_demo(), {})

        # 3) 非白名单手动消息：只回拒绝文案，不进入演示、不写状态。
        r = self.send_chat("演示", OUTSIDER, CHAT_OUTSIDER)
        self.assertIsNotNone(r)
        self.assertIn("只对指定账号开放", r["text"])
        self.assertEqual(self.read_demo(), {})
        # 白名单用户不受影响：仍然从真实 HELP 开始。
        self.assertEqual(self.send_chat("帮助", OPEN_A, CHAT_A)["text"], bot.HELP)


if __name__ == "__main__":
    unittest.main()
