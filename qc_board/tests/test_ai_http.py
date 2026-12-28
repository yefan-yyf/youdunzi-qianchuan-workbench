# -*- coding: utf-8 -*-
"""AI 工作台 HTTP 集成回归（/ai 页面、/api/ai/*、/api/divination/*、稳定 uid）。

覆盖：
  · 稳定 uid：_users / _ensure_uids / _conf 迁移落盘 / _save_user / _admin_state /
    _demo_admin_state（演示假 uid）；旧 board.json 首次读取补 uid 并持久化；
  · 静态页与鉴权：/ai 未登录 302 /login、已登录 200 html；/ai.js、/ai.css 公开；
  · CSRF：所有写路由缺 X-QC-CSRF / 值不对 → 403；登录校验先于 CSRF，CSRF 先于读 body；
  · 演示隔离：?demo=1 / qcd cookie / X-QC-Demo 头下 /ai 与 AI、起卦 API 一律 404，
    且不读真实设置/历史、不落任何起卦记录；
  · 设置与共享：GET 不回 key、保存不回显 key、子账号看不到主账号配置、key 只落在
    临时状态目录；测试连接（mock，不联网）；共享仅主账号可管、参数校验、共享后
    AI 来源 source=shared 且记账在子账号；notice_required → 409；清空 key；
  · 起卦：摇卦 / 六爻自动·逐步·手动 / 奇门；创建记录不自动调用模型；
    参数错误映射（400）；真实规则引擎产出的 artifact 原样入历史；
  · 解读：模块关闭返回 off 且不建/不改；未配置/盘面不完整/模型失败/截断/限额 →
    failed（ai.narrative=None，fallback_reason 为机器码，不调用本地规则）；校验通过 →
    ok（source=ai_validated）；校验拒绝 → rejected（narrative=None）；
    诊断失败/越权/数据缺失映射；隐藏余额；记录只归 self._user()；
  · 历史与删除：主/子隔离、分页、kind 过滤、详情/card、scope 回收占位、
    删除范围校验与 all-or-none、非法编号；
  · 真实链路冒烟：真实 divination.compute_liuyao / compute_qimen +
    ai_diagnose.diagnose_plan / diagnose_account + 静态合法叙事 fixture 回灌校验通过；
    仅 mock ai_core.invoke_model / ai_core.test_connection，不联网、不读真实配置。

运行：python3 qc_board/tests/test_ai_http.py -v
"""
import http.client
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock
from urllib.parse import urlencode

HERE = os.path.dirname(os.path.abspath(__file__))
BOARD_ROOT = os.path.dirname(HERE)
if BOARD_ROOT not in sys.path:
    sys.path.insert(0, BOARD_ROOT)
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import ai_narrative_fixtures as F  # noqa: E402
import board  # noqa: E402
import ai_core  # noqa: E402
import ai_diagnose  # noqa: E402
import divination  # noqa: E402
import divination_kit_adapter  # noqa: E402

PRIMARY_PW = "test-primary-pw-123"
SUB_PW = "test-sub-pw-456"
ADV = 9876543210
OTHER_ADV = 9876543211
PLAN_ID = "9000000000000001"
UID_RE = re.compile(r"^u_[0-9a-f]{16}$")
SECRET_KEY = "sk-http-test-SECRET-123456"
SECRET_KEY_2 = "sk-http-test-SUB-SECRET-789"
NOTICE = getattr(ai_core, "NOTICE_VERSION", "ai_notice_v1")
MODULES = ("plan", "account", "liuyao", "qimen")


# --------------------------------------------------------------------------- #
# 夹具：临时 board.json（主账号 + 一个子账号，scope 仅 ADV）
# --------------------------------------------------------------------------- #
def _conf_data():
    return {
        "password": PRIMARY_PW,
        "owner_name": "主账号",
        "pw_ver": 0,
        "users": [{
            "name": "子账号",
            "password": SUB_PW,
            "scope": [ADV],
            "ops": {"auth": False, "create": False, "adjust": False},
            "view": {"pet": True, "live": False},
            "hide_balance": False,
            # 注意：故意不给 uid，走真实旧配置迁移路径
        }],
    }


def _hourly():
    return [{"cost": 0.0, "net_gmv": 0.0, "net_roi": None} for _ in range(24)]


def _acct(adv=ADV, **kw):
    a = {
        "adv": adv,
        "name": "机密账户Gamma",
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
        "name": "机密计划Alpha",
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


def _data():
    # 缓存“新鲜度”会随真实时间变化；固定成 12-27 会让套件在 24 小时后偶尔多出一条
    # “缓存数据已超过 24 小时”限制。这里只让抓取时间保持新鲜，业务窗口仍用固定夹具。
    src_at = time.strftime("%Y-%m-%d %H:%M:%S")
    return {
        "accounts": [_acct()],
        "plans": [_plan()],
        "range": {"key": "today", "label": "今日", "start": "2026-12-27",
                  "end": "2026-12-27", "single": True},
        "src_at": src_at,
        "day": "2026-12-27",
        "updated": "14:00",
    }


def _modules(enabled=(), auto=False):
    return {m: {"enabled": m in enabled, "auto": auto} for m in MODULES}


def _static_data_text(rec):
    """R16：人工构造模型原始输出（四键严格 JSON），不依赖已删除的本地叙事生成器。"""
    art = rec.get("artifact") if isinstance(rec, dict) and isinstance(rec.get("artifact"), dict) else rec
    canon = (art or {}).get("canonical") or {}
    label = canon.get("tone_label") or {
        "favorable": "偏有利", "caution": "需重点准备", "neutral": "中性",
    }.get(canon.get("tone"), "中性")
    ln = F.plan_narrative(label)
    return json.dumps({k: ln[k] for k in ("summary", "observations", "next_steps", "caveat")},
                      ensure_ascii=False)


def _kit_good_text(rec):
    """R15：按 divination_kit 交接包构造能通过 kit 校验的六爻/奇门模型文本。"""
    import divination_kit_adapter as divination_adapter
    bundle = divination_adapter.kit_ai_bundle(rec)
    local = bundle["payload"].get("local") or {}
    tips = [str(t) for t in (local.get("tips") or []) if str(t).strip()][:3]
    while len(tips) < 3:
        tips.append("先把待确认的事项逐条写下来，再与相关方逐项核对清楚。")
    tips = tips + ["行动后把已确认与待定事项写成一页要点，发给相关方复核，收到明确回复算完成。"]
    summary = (
        "【核心判断】结合盘面信号，整体倾向先稳住节奏、按条件推进：有利信号可借力，注意信号须先核实。"
        "\n\n【盘面依据】" + str(local.get("summary") or "盘面信号有限。")
        + "\n\n【落到具体事项】先列出三项待确认事实，再与相关方逐项核对；把盘面提醒的核心变量写进沟通开场。"
        + "\n\n【优先修正与验证】先处理最需要留意的一项，逐条核实后再推进。"
    )
    return json.dumps({"summary": summary, "tips": tips}, ensure_ascii=False)


def _good_text_for(uid, kind):
    """从该身份最近的记录构造一份必然能通过校验的模型文本（真实引擎 + 真实校验）。"""
    for s in ai_core.list_records(uid, kind):
        rec = ai_core.get_record(uid, s["id"])
        if not isinstance(rec, dict):
            continue
        try:
            if kind in ("liuyao", "qimen"):
                import divination_kit_adapter as divination_adapter
                text = _kit_good_text(rec)
                bundle = divination_adapter.kit_ai_bundle(rec)
                ok = divination_adapter.kit_validate(rec, text, bundle["payload"])[0]
            else:
                text = _static_data_text(rec)
                ok = ai_diagnose.validate_narrative(rec, text)[0]
        except Exception:  # noqa: BLE001
            ok = False
        if ok:
            return text
    raise AssertionError("找不到可通过校验的 %s/%s 记录" % (uid, kind))


class _Resp:
    def __init__(self, status, data, headers):
        self.status = status
        self.data = data
        self.headers = headers
        self.text = data.decode("utf-8", "replace")

    def json(self):
        return json.loads(self.data.decode("utf-8"))


class _HttpBase(unittest.TestCase):
    """临时 board.json + 临时 AI 状态目录 + 本机随机端口服务（不触网）。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="qc_ai_http_")
        self.conf_path = os.path.join(self.tmp, "board.json")
        self.state_dir = os.path.join(self.tmp, "ai_state")
        self.cache_path = os.path.join(self.tmp, "cache", "today.json")
        self._write_conf(_conf_data())
        self._old_state_env = os.environ.get("QC_AI_STATE_DIR")
        os.environ["QC_AI_STATE_DIR"] = self.state_dir
        self._patches = [
            mock.patch.object(board, "CONF_PATH", self.conf_path),
            mock.patch.object(board, "CACHE_TODAY", self.cache_path),
            mock.patch.object(board, "CACHE", {"data": _data(), "at": time.time(), "ranges": {}}),
            mock.patch.object(board.qc_ops, "log", mock.MagicMock()),
            # R12：plan 解读现在 enrich=True；测试一律隔离外部读取（不触网/不读真实缓存）
            mock.patch.object(board, "plan_hourly",
                              return_value={"ok": False, "error": "test"}),
            mock.patch.object(board, "_live_plan_info", return_value=None),
            mock.patch.object(board, "_plan_product_kind", return_value=None),
            mock.patch.object(
                ai_diagnose, "_get_video",
                return_value=mock.MagicMock(
                    materials=mock.MagicMock(return_value={"ok": False}))),
        ]
        for p in self._patches:
            p.start()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()
        self.primary = self._login(PRIMARY_PW)
        self.sub = self._login(SUB_PW)
        self.sub_uid = self._sub_uid()

    def tearDown(self):
        try:
            self.server.shutdown()
            self.server.server_close()
        finally:
            self.thread.join(timeout=5)
        for p in reversed(self._patches):
            p.stop()
        if self._old_state_env is None:
            os.environ.pop("QC_AI_STATE_DIR", None)
        else:
            os.environ["QC_AI_STATE_DIR"] = self._old_state_env
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---- 配置读写 ----
    def _write_conf(self, conf):
        with open(self.conf_path, "w", encoding="utf-8") as f:
            json.dump(conf, f, ensure_ascii=False, indent=2)

    def _read_conf(self):
        with open(self.conf_path, encoding="utf-8") as f:
            return json.load(f)

    def _sub_uid(self):
        for u in self._read_conf().get("users") or []:
            if u.get("name") == "子账号":
                return u.get("uid")
        return None

    # ---- HTTP ----
    def _req(self, method, path, body=None, cookie=None, headers=None, csrf=True, raw=None):
        hdrs = dict(headers or {})
        if cookie:
            hdrs.setdefault("Cookie", cookie)
        payload = None
        if raw is not None:
            payload = raw if isinstance(raw, bytes) else raw.encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        elif body is not None:
            payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        if method != "GET":
            if csrf and "X-QC-CSRF" not in hdrs:
                hdrs["X-QC-CSRF"] = "1"
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        try:
            conn.request(method, path, body=payload, headers=hdrs)
            resp = conn.getresponse()
            data = resp.read()
            hs = {k.lower(): v for k, v in resp.getheaders()}
            return _Resp(resp.status, data, hs)
        finally:
            conn.close()

    def _get(self, path, cookie=None, headers=None):
        return self._req("GET", path, cookie=cookie, headers=headers)

    def _post(self, path, body=None, cookie=None, headers=None, csrf=True, raw=None):
        return self._req("POST", path, body=body, cookie=cookie, headers=headers,
                         csrf=csrf, raw=raw)

    def _login(self, pw):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        try:
            conn.request("POST", "/login", body=urlencode({"password": pw}),
                         headers={"Content-Type": "application/x-www-form-urlencoded"})
            resp = conn.getresponse()
            resp.read()
            sc = resp.getheader("Set-Cookie") or ""
            status = resp.status
        finally:
            conn.close()
        self.assertIn(status, (302, 303), "登录 %s 失败 status=%s" % (pw, status))
        pair = sc.split(";", 1)[0].strip()
        self.assertTrue(pair.startswith("qb="), pair)
        return pair

    # ---- 断言与业务助手 ----
    def _ok(self, r, status=200):
        self.assertEqual(r.status, status, "期望 %s 实际 %s: %s" % (status, r.status, r.text[:500]))
        return r.json()

    def _err(self, r, status, code=None):
        self.assertEqual(r.status, status, "期望 %s 实际 %s: %s" % (status, r.status, r.text[:500]))
        j = r.json()
        self.assertFalse(j.get("ok"))
        if code is not None:
            self.assertEqual(j["error"]["code"], code)
        self.assertTrue(j["error"].get("message"))
        return j

    def _settings_get(self, cookie):
        return self._ok(self._get("/api/ai/settings", cookie=cookie))

    def _settings_post(self, body, cookie=None):
        return self._post("/api/ai/settings", body, cookie=cookie or self.primary)

    def _configure(self, cookie=None, key=SECRET_KEY, enabled=("plan",), auto=False,
                   notice=True, extra=None):
        body = {
            "provider": "deepseek",
            "base_url": "https://api.example.test/v1",
            "model": "fake-model",
            "auth_mode": "bearer",
            "timeout_sec": 20,
            "max_output_tokens": 2048,
            "daily_call_limit": 20,
            "daily_token_limit": 60000,
            "modules": _modules(enabled, auto=auto),
        }
        if key is not None:
            body["api_key"] = key
        if notice:
            body["notice_ack_version"] = NOTICE
        if extra:
            body.update(extra)
        return self._settings_post(body, cookie=cookie or self.primary)

    def _fake_invoke(self, calls=None, raises=None, text=None, result=None,
                     text_for=None):
        """mock ai_core.invoke_model：不联网，默认回灌可通过校验的本地叙事文本。"""

        def fake(uid, source_uid, module, cfg, messages):
            if calls is not None:
                calls.append({"uid": uid, "source_uid": source_uid, "module": module,
                              "config": cfg, "messages": messages})
            if raises is not None:
                raise raises
            if result is not None:
                return result
            body = text if text is not None else (
                text_for(uid, module) if text_for else _good_text_for(uid, module))
            return {"text": body, "attempts": 1, "latency_ms": 321,
                    "usage": {"prompt_tokens": 11, "completion_tokens": 22,
                              "total_tokens": 33}}

        return fake

    def _qimen_record(self, cookie=None, question="今天财运如何"):
        r = self._post("/api/divination/qimen", {"question": question},
                       cookie=cookie or self.primary)
        return self._ok(r)["record"]

    def _liuyao_record(self, cookie=None, question="今天适合上新品吗？"):
        r = self._post("/api/divination/liuyao", {"question": question},
                       cookie=cookie or self.primary)
        return self._ok(r)["record"]

    def _interpret(self, body, cookie=None):
        return self._post("/api/ai/interpret", body, cookie=cookie or self.primary)

    def _history(self, cookie=None, query=""):
        return self._ok(self._get("/api/ai/history" + query, cookie=cookie or self.primary))


# --------------------------------------------------------------------------- #
# 一、稳定 uid（纯函数 + 落盘迁移 + 管理接口）
# --------------------------------------------------------------------------- #
class UidMigrationUnitTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="qc_uid_")
        self.conf_path = os.path.join(self.tmp, "board.json")
        self._p = mock.patch.object(board, "CONF_PATH", self.conf_path)
        self._p.start()

    def tearDown(self):
        self._p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _write(self, conf):
        with open(self.conf_path, "w", encoding="utf-8") as f:
            json.dump(conf, f, ensure_ascii=False, indent=2)

    def _read(self):
        with open(self.conf_path, encoding="utf-8") as f:
            return json.load(f)

    def test_users_assigns_stable_uids_in_memory(self):
        conf = _conf_data()
        conf["users"].append({"name": "二子号", "password": "pw-2", "scope": [ADV]})
        first = board._users(conf)
        self.assertEqual(first[0]["uid"], "primary")
        subs = [u for u in first if not u["primary"]]
        self.assertEqual(len(subs), 2)
        for u in subs:
            self.assertRegex(u["uid"], UID_RE)
        self.assertEqual(len({u["uid"] for u in subs}), 2)
        # 再调一次（同一 conf）uid 不变
        again = {u["name"]: u["uid"] for u in board._users(conf)}
        for u in subs:
            self.assertEqual(again[u["name"]], u["uid"])

    def test_ensure_uids_keeps_valid_and_repairs_bad_duplicate(self):
        valid = "u_" + "a" * 16
        conf = {"users": [
            {"name": "a", "password": "p1", "uid": valid},
            {"name": "b", "password": "p2", "uid": valid},       # 重复
            {"name": "c", "password": "p3", "uid": "not-a-uid"},  # 非法
            {"name": "d", "password": "p4"},                      # 缺失
        ]}
        users = {u["name"]: u for u in board._users(conf)}
        self.assertEqual(users["a"]["uid"], valid)                # 第一个合法 uid 保留
        uids = [u["uid"] for u in users.values()]
        self.assertEqual(len(set(uids)), 4)
        for u in users.values():
            self.assertRegex(u["uid"], UID_RE)

    def test_conf_read_migrates_and_persists_uids(self):
        self._write(_conf_data())
        self.assertNotIn("uid", self._read()["users"][0])
        c1 = board._conf()
        uid1 = c1["users"][0]["uid"]
        self.assertRegex(uid1, UID_RE)
        on_disk = self._read()["users"][0]["uid"]
        self.assertEqual(on_disk, uid1, "首次读取应把 uid 落盘（_ensure_uids → _save_conf）")
        # 后续读取稳定，不再变
        c2 = board._conf()
        self.assertEqual(c2["users"][0]["uid"], uid1)
        # 迁移只补 uid，不丢原字段
        self.assertEqual(c2["users"][0]["password"], SUB_PW)
        self.assertEqual(c2["users"][0]["scope"], [ADV])

    def test_save_user_add_update_delete_preserves_uid_and_share_flag(self):
        self._write(_conf_data())
        self.assertRegex(board._conf()["users"][0]["uid"], UID_RE)
        ok, msg = board._save_user({"action": "add", "name": "新子号",
                                    "password": "newpw-123", "scope": [ADV, OTHER_ADV],
                                    "ops": {"auth": True}, "view": {"pet": True}})
        self.assertTrue(ok, msg)
        conf = _read_cached = board._conf()
        added = [u for u in conf["users"] if u["name"] == "新子号"][0]
        self.assertRegex(added["uid"], UID_RE)
        self.assertIs(added["allow_primary_ai"], False)
        uid = added["uid"]
        # 手工把共享打开，再用「更新」改其它字段，不能被抹掉
        for u in conf["users"]:
            if u["name"] == "新子号":
                u["allow_primary_ai"] = True
        board._save_conf(conf)
        ok, msg = board._save_user({"action": "update", "name": "新子号",
                                    "scope": [ADV], "hide_balance": True,
                                    "ops": {"auth": False}, "view": {"pet": False}})
        self.assertTrue(ok, msg)
        conf = board._conf()
        upd = [u for u in conf["users"] if u["name"] == "新子号"][0]
        self.assertEqual(upd["uid"], uid)
        self.assertEqual(upd["password"], "newpw-123", "未传密码时不能改密码")
        self.assertIs(upd["allow_primary_ai"], True)
        self.assertEqual(upd["scope"], [ADV])
        # _admin_state 暴露 uid / allow_primary_ai
        st = board._admin_state(conf)
        row = [u for u in st["users"] if u["name"] == "新子号"][0]
        self.assertEqual(row["uid"], uid)
        self.assertIs(row["allow_primary_ai"], True)
        # 同名新增被拒；更新不存在的账号被拒；删除按名字
        self.assertFalse(board._save_user({"action": "add", "name": "新子号",
                                           "password": "x", "scope": [ADV]})[0])
        self.assertFalse(board._save_user({"action": "update", "name": "不存在",
                                           "scope": [ADV]})[0])
        ok, msg = board._save_user({"action": "delete", "name": "新子号"})
        self.assertTrue(ok, msg)
        self.assertNotIn("新子号", [u["name"] for u in board._conf()["users"]])

    def test_old_conf_with_corrupt_uids_gets_repaired_on_load(self):
        conf = _conf_data()
        conf["users"][0]["uid"] = "u_short"
        self._write(conf)
        uid = board._conf()["users"][0]["uid"]
        self.assertRegex(uid, UID_RE)
        self.assertEqual(self._read()["users"][0]["uid"], uid)
        # 再次读取保持稳定
        self.assertEqual(board._conf()["users"][0]["uid"], uid)

    def test_demo_admin_state_uses_fake_uid_only(self):
        fake_demo = {"accounts": [{"adv": 9000000000000001}]}
        with mock.patch.object(board, "_demo_load", return_value=fake_demo), \
                mock.patch.object(board.quiet_hours, "load", return_value={}):
            st = board._demo_admin_state()
        self.assertTrue(st["demo"])
        self.assertEqual(len(st["users"]), 1)
        self.assertEqual(st["users"][0]["uid"], "u_d%015x" % 1)
        self.assertRegex(st["users"][0]["uid"], UID_RE)
        self.assertIs(st["users"][0]["allow_primary_ai"], False)
        self.assertFalse(os.path.exists(self.conf_path), "演示状态不得写真实 board.json")


class UidAdminHttpTest(_HttpBase):
    def test_admin_save_new_user_has_uid_and_can_login(self):
        r = self._post("/api/admin/save", {
            "action": "add", "name": "张三", "password": "zhangsan-pw-1",
            "scope": [ADV], "ops": {"auth": True}, "view": {"pet": True},
        }, cookie=self.primary)
        j = self._ok(r)
        self.assertTrue(j["ok"])
        conf = self._read_conf()
        z = [u for u in conf["users"] if u["name"] == "张三"][0]
        self.assertRegex(z["uid"], UID_RE)
        self.assertIs(z["allow_primary_ai"], False)
        # 新子账号能登录并拿到自己的 uid
        zc = self._login("zhangsan-pw-1")
        s = self._settings_get(zc)
        self.assertEqual(s["user"]["uid"], z["uid"])
        self.assertIs(s["user"]["is_primary"], False)
        # 主账号的 /api/admin/state 也带 uid / allow_primary_ai
        with mock.patch.object(board, "_accounts", return_value=[]), \
                mock.patch.object(board.acct, "load", return_value={"updated": ""}), \
                mock.patch.object(board.acct, "suffixes", return_value=[]), \
                mock.patch.object(board.quiet_hours, "load", return_value={}):
            st = self._ok(self._get("/api/admin/state", cookie=self.primary))
        users = {u["name"]: u for u in st["users"]}
        self.assertEqual(users["张三"]["uid"], z["uid"])
        self.assertIs(users["张三"]["allow_primary_ai"], False)
        self.assertEqual(users["子账号"]["uid"], self.sub_uid)
        self.assertRegex(users["子账号"]["uid"], UID_RE)


# --------------------------------------------------------------------------- #
# 二、静态页、鉴权、CSRF
# --------------------------------------------------------------------------- #
class StaticAndAuthTest(_HttpBase):
    def test_ai_page_requires_login_then_serves_html(self):
        r = self._get("/ai")
        self.assertEqual(r.status, 302)
        self.assertEqual(r.headers.get("location"), "/login")
        r = self._get("/ai", cookie=self.primary)
        self.assertEqual(r.status, 200, r.text[:200])
        self.assertIn("text/html", r.headers.get("content-type", ""))
        self.assertIn("AI 工作台", r.text)
        self.assertIn("/ai.js", r.text)
        self.assertEqual(r.headers.get("cache-control"), "no-store")
        # 子账号同样可开
        self.assertEqual(self._get("/ai", cookie=self.sub).status, 200)

    def test_ai_js_css_are_public_assets(self):
        js = self._get("/ai.js")
        self.assertEqual(js.status, 200)
        self.assertIn("javascript", js.headers.get("content-type", ""))
        self.assertIn("X-QC-CSRF", js.text)
        css = self._get("/ai.css")
        self.assertEqual(css.status, 200)
        self.assertIn("text/css", css.headers.get("content-type", ""))
        self.assertNotIn("board.json", js.text)

    def test_ai_apis_require_login(self):
        for path in ("/api/ai/settings", "/api/ai/share", "/api/ai/history"):
            self._err(self._get(path), 401, "unauthorized")
        # 未登录 POST：无论带不带 CSRF 都是 401（登录校验先于 CSRF）
        for csrf in (True, False):
            self._err(self._post("/api/ai/settings", {"x": 1}, csrf=csrf), 401, "unauthorized")
            self._err(self._post("/api/ai/interpret", {"module": "plan"}, csrf=csrf),
                      401, "unauthorized")
        self._err(self._post("/api/divination/qimen", {"question": "x"}, csrf=False),
                  401, "unauthorized")
        self._err(self._post("/api/divination/liuyao/cast", {"count": 1}, csrf=False),
                  401, "unauthorized")

    def test_unknown_ai_route_404(self):
        self._err(self._get("/api/ai/nope", cookie=self.primary), 404, "not_found")
        self._err(self._get("/api/divination/nope", cookie=self.primary), 404, "not_found")
        self._err(self._post("/api/ai/nope", {}, cookie=self.primary), 404, "not_found")
        self._err(self._post("/api/divination/nope", {}, cookie=self.primary), 404, "not_found")
        self._err(self._get("/api/ai/history/not-a-valid-id", cookie=self.primary),
                  404, "not_found")


class CsrfTest(_HttpBase):
    def test_all_write_routes_require_csrf_header(self):
        cases = [
            ("/api/ai/settings", {}),
            ("/api/ai/settings/test", {}),
            ("/api/ai/share", {"uid": self.sub_uid, "allow": True}),
            ("/api/ai/interpret", {"module": "plan",
                                   "target": {"adv": ADV, "ad_id": PLAN_ID}}),
            ("/api/ai/history/delete", {"ids": ["0" * 24]}),
            ("/api/divination/liuyao/cast", {"count": 1}),
            ("/api/divination/liuyao", {"question": "x"}),
            ("/api/divination/qimen", {"question": "x"}),
        ]
        for path, body in cases:
            for headers in ({}, {"X-QC-CSRF": "0"}, {"X-QC-CSRF": "yes"},
                            {"X-QC-CSRF": ""}):
                r = self._post(path, body, cookie=self.primary, headers=headers, csrf=False)
                j = self._err(r, 403, "csrf_failed")
                self.assertNotIn("traceback", j["error"]["message"].lower())
                self.assertNotIn("sk-", r.text)
        # 子账号同样受约束
        self._err(self._post("/api/divination/qimen", {"question": "x"},
                             cookie=self.sub, csrf=False), 403, "csrf_failed")

    def test_csrf_checked_before_body_parse(self):
        # 无 CSRF + 坏 JSON → 403（而不是 400 bad_json），且 body 被安全排空
        r = self._post("/api/ai/settings", cookie=self.primary, csrf=False, raw="{not json")
        self._err(r, 403, "csrf_failed")
        # 有 CSRF 才进入解析 → 400
        r = self._post("/api/ai/settings", cookie=self.primary, raw="{not json")
        self._err(r, 400, "bad_json")
        # 服务仍然健康（坏 body 已排空，无残留解析错误）
        self.assertEqual(self._settings_get(self.primary)["ok"], True)

    def test_csrf_blocks_actual_side_effect(self):
        rec = self._qimen_record()
        r = self._post("/api/ai/history/delete", {"ids": [rec["id"]]},
                       cookie=self.primary, csrf=False)
        self._err(r, 403, "csrf_failed")
        hs = self._history(query="?kind=qimen")
        self.assertEqual([x["id"] for x in hs["records"]], [rec["id"]],
                         "缺 CSRF 的删除不得生效")
        # 带 CSRF 才真的删除
        j = self._ok(self._post("/api/ai/history/delete", {"ids": [rec["id"]]},
                                cookie=self.primary))
        self.assertEqual(j["deleted"], 1)
        self.assertEqual(self._history()["total"], 0)


# --------------------------------------------------------------------------- #
# 三、演示隔离（?demo=1 / qcd cookie / X-QC-Demo 头）
# --------------------------------------------------------------------------- #
class DemoIsolationTest(_HttpBase):
    def _state_snapshot(self):
        out = []
        for root, dirs, files in os.walk(self.state_dir):
            for f in files:
                p = os.path.join(root, f)
                try:
                    out.append((os.path.relpath(p, self.state_dir), os.path.getsize(p)))
                except OSError:
                    pass
        return sorted(out)

    def setUp(self):
        super().setUp()
        # 真实状态里已有主账号 key + 一条历史
        self.assertTrue(self._ok(self._configure(enabled=("qimen",)))["ok"])
        self.rec = self._qimen_record()
        self.before = self._state_snapshot()

    def _assert_demo_blocked(self, headers=None, cookie=None, query="?demo=1"):
        for path in ("/api/ai/settings", "/api/ai/history",
                     "/api/ai/history/" + self.rec["id"],
                     "/api/ai/history/" + self.rec["id"] + "/card"):
            r = self._get(path + query, cookie=cookie, headers=headers)
            self._err(r, 404, "not_found")
            self.assertNotIn(SECRET_KEY, r.text)
            self.assertNotIn("今天财运如何", r.text)
        for path, body in (("/api/ai/settings", {"api_key": "sk-demo-should-not-save"}),
                           ("/api/ai/settings/test", {}),
                           ("/api/ai/share", {"uid": self.sub_uid, "allow": True}),
                           ("/api/ai/interpret",
                            {"module": "plan", "target": {"adv": ADV, "ad_id": PLAN_ID}}),
                           ("/api/ai/history/delete", {"ids": [self.rec["id"]]}),
                           ("/api/divination/liuyao/cast", {"count": 1}),
                           ("/api/divination/liuyao", {"question": "演示应被拦"}),
                           ("/api/divination/qimen", {"question": "演示应被拦"})):
            r = self._post(path + query, body, cookie=cookie, headers=headers)
            self._err(r, 404, "not_found")
            self.assertNotIn("sk-demo-should-not-save", r.text)
        for path in ("/ai", "/ai.js", "/ai.css"):
            r = self._get(path + query, cookie=cookie, headers=headers)
            self._err(r, 404, "not_found")

    def test_demo_query_blocked_even_with_primary_cookie(self):
        self._assert_demo_blocked(cookie=self.primary)
        # 真实配置/历史未受影响
        s = self._settings_get(self.primary)
        self.assertTrue(s["settings"]["has_key"])
        hs = self._history()
        self.assertEqual([x["id"] for x in hs["records"]], [self.rec["id"]])
        self.assertEqual(self._state_snapshot(), self.before)

    def test_qcd_demo_cookie_blocked(self):
        cookie = self.primary + "; qcd=1"
        self._assert_demo_blocked(cookie=cookie)
        # 无 qb 的 qcd cookie 也是 404（不是 401）——演示态不落真实接口
        self._err(self._get("/api/ai/settings", cookie="qcd=1"), 404, "not_found")
        self._err(self._post("/api/divination/qimen", {"question": "x"},
                             cookie="qcd=1"), 404, "not_found")
        # /ai 带 qcd 不会漏真实页面/数据
        r = self._get("/ai", cookie="qcd=1")
        self._err(r, 404, "not_found")
        self.assertEqual(self._state_snapshot(), self.before)

    def test_x_qc_demo_header_blocked(self):
        headers = {"X-QC-Demo": "1"}
        self._assert_demo_blocked(headers=headers, query="")
        # 无 cookie 也直接 404
        self._err(self._get("/api/ai/settings", headers=headers, cookie="qcd=1"),
                  404, "not_found")
        self._err(self._get("/ai.js", headers=headers), 404, "not_found")
        self.assertEqual(self._state_snapshot(), self.before)

    def test_demo_query_blocked_for_sub(self):
        self._assert_demo_blocked(cookie=self.sub)
        self.assertEqual(self._state_snapshot(), self.before)

    def test_normal_api_without_demo_marker_unaffected(self):
        # 防过度拦截：正常访问（不带 ?demo、不带 qcd、不带头）照常 200
        self.assertEqual(self._get("/ai", cookie=self.primary).status, 200)
        s = self._ok(self._get("/api/ai/settings", cookie=self.primary))
        self.assertTrue(s["settings"]["has_key"])
        hs = self._history()
        self.assertEqual(hs["total"], 1)


# --------------------------------------------------------------------------- #
# 四、设置、测试连接、共享
# --------------------------------------------------------------------------- #
class SettingsShareTest(_HttpBase):
    def test_settings_get_shape_and_no_key(self):
        j = self._settings_get(self.primary)
        self.assertTrue(j["ok"])
        s = j["settings"]
        self.assertEqual(s["provider"], "custom")
        self.assertIs(s["has_key"], False)
        self.assertEqual(s["source"], "none")
        self.assertEqual(j["user"], {"name": "主账号", "uid": "primary", "is_primary": True})
        self.assertEqual(j["children"], [{"uid": self.sub_uid, "name": "子账号",
                                          "allow_primary_ai": False}])
        self.assertNotIn("api_key", s)
        raw = self._get("/api/ai/settings", cookie=self.primary).text
        self.assertNotIn("api_key", raw)
        # 子账号：同一结构，无 children，user 是自己的 uid
        sj = self._settings_get(self.sub)
        self.assertEqual(sj["user"], {"name": "子账号", "uid": self.sub_uid,
                                      "is_primary": False})
        self.assertEqual(sj["children"], [])
        self.assertIs(sj["settings"]["has_key"], False)
        self.assertIs(sj["settings"]["allow_primary_ai"], False)

    def test_save_key_never_echoed_and_isolated_between_identities(self):
        j = self._ok(self._configure())
        self.assertTrue(j["ok"])
        self.assertTrue(j["settings"]["has_key"])
        self.assertNotIn("api_key", j["settings"])
        self.assertNotIn(SECRET_KEY, json.dumps(j, ensure_ascii=False))
        raw = self._get("/api/ai/settings", cookie=self.primary).text
        self.assertNotIn(SECRET_KEY, raw)
        self.assertIn('"has_key":true', raw)
        # 主账号 key 不落 board.json
        self.assertNotIn(SECRET_KEY, json.dumps(self._read_conf(), ensure_ascii=False))
        # 子账号看不到主账号的 key / 模块配置
        sj = self._settings_get(self.sub)
        self.assertIs(sj["settings"]["has_key"], False)
        self.assertEqual(sj["settings"]["source"], "none")
        self.assertIs(sj["settings"]["modules"]["plan"]["enabled"], False)
        self.assertNotIn(SECRET_KEY, json.dumps(sj, ensure_ascii=False))
        # 子账号自存 key：只影响自己
        j2 = self._ok(self._configure(cookie=self.sub, key=SECRET_KEY_2,
                                      enabled=("liuyao",)))
        self.assertTrue(j2["settings"]["has_key"])
        self.assertNotIn(SECRET_KEY_2, json.dumps(j2, ensure_ascii=False))
        pj = self._settings_get(self.primary)
        self.assertTrue(pj["settings"]["has_key"])
        self.assertIs(pj["settings"]["modules"]["liuyao"]["enabled"], False)
        self.assertTrue(pj["settings"]["modules"]["plan"]["enabled"])
        # 子账号自己有 key 时不会用共享（source=own）
        self.assertEqual(self._settings_get(self.sub)["settings"]["source"], "own")
        # 清空子账号 key 后回 none
        self._ok(self._configure(cookie=self.sub, key=None, enabled=("liuyao",),
                                 extra={"clear_key": True}))
        self.assertIs(self._settings_get(self.sub)["settings"]["has_key"], False)
        self.assertTrue(self._settings_get(self.primary)["settings"]["has_key"])

    def test_save_settings_rejects_bad_values(self):
        self._err(self._settings_post({"provider": "x" * 100}), 400, "bad_request")
        self._err(self._settings_post({"timeout_sec": 999}), 400, "bad_request")
        self._err(self._settings_post({"daily_call_limit": 0}), 400, "bad_request")
        for bad_tokens in (500, 1599, 16385, 0, True, "abc", 2048.5):
            self._err(self._settings_post({"max_output_tokens": bad_tokens}),
                      400, "bad_request")
        self._err(self._settings_post({"api_key": "bad key with space"}), 400, "bad_request")
        self._err(self._settings_post({"clear_key": True, "api_key": SECRET_KEY}),
                  400, "bad_request")
        # 未知字段被忽略（不透传、不落盘）
        j = self._settings_post({"provider": "deepseek", "evil_field": "x"})
        self.assertEqual(self._ok(j)["settings"]["provider"], "deepseek")
        self.assertNotIn("evil_field", self._get("/api/ai/settings", cookie=self.primary).text)
        # 非对象 / 坏 JSON
        self._err(self._post("/api/ai/settings", cookie=self.primary, raw="[1,2]"),
                  400, "bad_json")
        self._err(self._post("/api/ai/settings", cookie=self.primary, raw="nope"),
                  400, "bad_json")

    def test_output_budget_default_floor_and_legacy_500_migrates(self):
        # 新配置默认输出预算 2048；GET 返回 own 用量语义为不限（unlimited=True）
        j = self._ok(self._configure())
        s = j["settings"]
        self.assertEqual(s["max_output_tokens"], 2048)
        self.assertIs(s["usage"]["unlimited"], True)
        self.assertIsNone(s["usage"]["limits"])
        self.assertIsNone(s["usage"]["remaining_calls"])
        self.assertIsNone(s["usage"]["remaining_tokens"])
        self.assertEqual((s["daily_call_limit"], s["daily_token_limit"]), (20, 60000))
        # 输出预算新范围 1600–4096：边界值可保存并回读
        for good in (1600, 4096, 2048):
            j = self._ok(self._settings_post({"max_output_tokens": good}))
            self.assertEqual(j["settings"]["max_output_tokens"], good)
            self.assertEqual(
                self._settings_get(self.primary)["settings"]["max_output_tokens"], good)

        # 旧版本已落盘 max_output_tokens=500（生产现场）：读取时归一为默认 2048，
        # 不丢 key / 模型 / 超时 / 模块等其他设置
        path = os.path.join(self.state_dir, "settings.json")
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
        legacy = doc["identities"]["primary"]
        legacy["max_output_tokens"] = 500
        legacy["timeout_sec"] = 17
        legacy["model"] = "legacy-model"
        legacy["config_rev"] = 3
        with open(path, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False)
        os.chmod(path, 0o600)
        raw = self._get("/api/ai/settings", cookie=self.primary).text
        self.assertNotIn(SECRET_KEY, raw)
        s = self._ok(self._get("/api/ai/settings", cookie=self.primary))["settings"]
        self.assertEqual(s["max_output_tokens"], 2048)
        self.assertTrue(s["has_key"])
        self.assertEqual((s["model"], s["timeout_sec"], s["config_rev"]),
                         ("legacy-model", 17, 3))
        self.assertEqual((s["daily_call_limit"], s["daily_token_limit"]), (20, 60000))
        self.assertTrue(s["modules"]["plan"]["enabled"])
        self.assertIs(s["usage"]["unlimited"], True)
        # 再保存其他字段：归一后的 2048 落盘，key 与其他设置不丢，config_rev 不因归一变化
        j = self._ok(self._settings_post({"timeout_sec": 21}))
        self.assertEqual(j["settings"]["max_output_tokens"], 2048)
        self.assertEqual(j["settings"]["config_rev"], 3)
        self.assertTrue(j["settings"]["has_key"])
        with open(path, encoding="utf-8") as f:
            stored = json.load(f)["identities"]["primary"]
        self.assertEqual(stored["max_output_tokens"], 2048)
        self.assertEqual(stored["api_key"], SECRET_KEY)
        self.assertEqual(stored["model"], "legacy-model")
        self.assertEqual(stored["timeout_sec"], 21)

    def test_notice_required_when_enabling_module(self):
        r = self._settings_post({"modules": {"plan": {"enabled": True, "auto": False}}})
        self._err(r, 409, "notice_required")
        s = self._settings_get(self.primary)["settings"]
        self.assertIs(s["modules"]["plan"]["enabled"], False)
        self.assertIsNone(s["notice_ack_version"])
        # 带 notice ack 后可开启
        j = self._settings_post({"notice_ack_version": NOTICE,
                                 "modules": {"plan": {"enabled": True, "auto": False}}})
        s = self._ok(j)["settings"]
        self.assertIs(s["modules"]["plan"]["enabled"], True)
        self.assertEqual(s["notice_ack_version"], NOTICE)

    def test_clear_key(self):
        self._configure()
        self.assertIs(self._settings_get(self.primary)["settings"]["has_key"], True)
        j = self._ok(self._settings_post({"clear_key": True}))
        self.assertIs(j["settings"]["has_key"], False)
        self.assertIs(j["settings"]["configured"], False)
        # 清 key 后仍保留当前身份配置条目（缺 key、不完整）→ source=own、不可调用
        self.assertEqual(j["settings"]["source"], "own")
        self.assertNotIn("api_key", j["settings"])
        self.assertIs(self._settings_get(self.primary)["settings"]["has_key"], False)

    def test_test_connection_success_and_failure_use_configured_identity(self):
        self._configure()
        good = {"ok": True, "code": "ok", "message": "连接正常", "latency_ms": 123,
                "config_rev": 1, "at": "2026-12-27T14:00:00+08:00"}
        with mock.patch.object(ai_core, "test_connection", return_value=good) as tc:
            r = self._post("/api/ai/settings/test", {}, cookie=self.primary)
        j = self._ok(r)
        tc.assert_called_once()
        self.assertEqual(tc.call_args[0][0], "primary")
        self.assertIs(j["ok"], True)
        self.assertEqual(j["status"], "passed")
        self.assertEqual(j["code"], "ok")
        self.assertEqual(j["latency_ms"], 123)
        self.assertEqual(j["config_rev"], 1)
        self.assertEqual(j["result"], good)
        self.assertNotIn("api_key", json.dumps(j, ensure_ascii=False))
        # 注：test_connection 被 mock，不会写回 settings.test 状态（真实实现会写）
        # 失败
        bad = {"ok": False, "code": "http_401", "message": "鉴权失败", "latency_ms": 80,
               "config_rev": 1, "at": "2026-12-27T14:00:01+08:00"}
        with mock.patch.object(ai_core, "test_connection", return_value=bad):
            j = self._ok(self._post("/api/ai/settings/test", {}, cookie=self.primary))
        self.assertIs(j["ok"], False)
        self.assertEqual(j["status"], "failed")
        self.assertEqual(j["code"], "http_401")
        self.assertFalse(j["result"]["ok"])

    def test_test_connection_rejects_extra_body_fields(self):
        self._configure()
        self._err(self._post("/api/ai/settings/test", {"provider": "deepseek"},
                             cookie=self.primary), 400, "unexpected_field")
        with mock.patch.object(ai_core, "test_connection") as tc:
            r = self._post("/api/ai/settings/test", None, cookie=self.primary, raw="")
        tc.assert_called_once()
        self.assertEqual(self._ok(r)["status"], "failed", "空 body 应视为 {}，走未配置失败路径")

    def test_share_only_primary_and_validates(self):
        self._err(self._get("/api/ai/share", cookie=self.sub), 403, "forbidden")
        self._err(self._post("/api/ai/share", {"uid": self.sub_uid, "allow": True},
                             cookie=self.sub), 403, "forbidden")
        j = self._ok(self._get("/api/ai/share", cookie=self.primary))
        self.assertEqual(j["children"], [{"uid": self.sub_uid, "name": "子账号",
                                          "allow_primary_ai": False}])
        j = self._ok(self._post("/api/ai/share", {"uid": self.sub_uid, "allow": True},
                                cookie=self.primary))
        self.assertEqual(j["uid"], self.sub_uid)
        self.assertIs(j["allow"], True)
        self.assertEqual(j["children"][0]["allow_primary_ai"], True)
        # 落盘 + GET 可见
        self.assertIs(self._read_conf()["users"][0]["allow_primary_ai"], True)
        self.assertIs(self._ok(self._get("/api/ai/share", cookie=self.primary))
                      ["children"][0]["allow_primary_ai"], True)
        # 子账号设置里 allow_primary_ai 同步（但不含 key）
        sj = self._settings_get(self.sub)["settings"]
        self.assertIs(sj["allow_primary_ai"], True)
        self.assertIs(sj["has_key"], False)
        # 关闭共享
        j = self._ok(self._post("/api/ai/share", {"uid": self.sub_uid, "allow": False},
                                cookie=self.primary))
        self.assertIs(j["allow"], False)
        self.assertIs(self._settings_get(self.sub)["settings"]["allow_primary_ai"], False)
        # 参数校验
        self._err(self._post("/api/ai/share", {"uid": "primary", "allow": True},
                             cookie=self.primary), 400, "bad_request")
        self._err(self._post("/api/ai/share", {"uid": "u_" + "f" * 16, "allow": True},
                             cookie=self.primary), 404, "not_found")
        self._err(self._post("/api/ai/share", {"uid": self.sub_uid, "allow": "yes"},
                             cookie=self.primary), 400, "bad_request")
        self._err(self._post("/api/ai/share", {"uid": self.sub_uid},
                             cookie=self.primary), 400, "bad_request")
        self._err(self._post("/api/ai/share", {"allow": True},
                             cookie=self.primary), 400, "bad_request")
        self._err(self._post("/api/ai/share", {"uid": self.sub_uid, "allow": True,
                                               "extra": 1}, cookie=self.primary),
                  400, "unexpected_field")
        # 不存在的账号 uid 不能破坏现有共享状态
        self.assertIs(self._read_conf()["users"][0]["allow_primary_ai"], False)


# --------------------------------------------------------------------------- #
# 五、起卦（真实规则引擎；仅 mock 模型）
# --------------------------------------------------------------------------- #
class DivinationApiTest(_HttpBase):
    def test_cast_lines_shape_and_validation(self):
        j = self._ok(self._post("/api/divination/liuyao/cast", {"count": 6},
                                cookie=self.primary))
        self.assertIs(j["ok"], True)
        self.assertEqual(len(j["lines"]), 6)
        for i, ln in enumerate(j["lines"]):
            self.assertEqual(ln["position"], i + 1)
            self.assertEqual(len(ln["coins"]), 3)
            self.assertIsInstance(ln["four"], int)
            self.assertIn(ln["four"], (6, 7, 8, 9))
        j = self._ok(self._post("/api/divination/liuyao/cast", {}, cookie=self.primary))
        self.assertEqual(len(j["lines"]), 1)
        for bad in ({"count": 2}, {"count": 0}, {"count": "6"}, {"count": True},
                    {"count": 1.0}, {"count": 1, "extra": 1}):
            self._err(self._post("/api/divination/liuyao/cast", bad, cookie=self.primary),
                      400, check_code(bad))
        # 子账号也能摇卦
        self.assertEqual(len(self._ok(self._post(
            "/api/divination/liuyao/cast", {"count": 6}, cookie=self.sub))["lines"]), 6)

    def test_liuyao_create_does_not_call_model_and_stores_no_uid(self):
        lines = self._ok(self._post("/api/divination/liuyao/cast", {"count": 6},
                                    cookie=self.primary))["lines"]
        with mock.patch.object(ai_core, "invoke_model") as inv:
            r = self._post("/api/divination/liuyao", {
                "question": "今天适合上新品吗？", "method": "auto", "lines": lines,
            }, cookie=self.primary)
            j = self._ok(r)
        inv.assert_not_called()
        rec = j["record"]
        self.assertEqual(rec["kind"], "liuyao")
        self.assertEqual(rec["question"], "今天适合上新品吗？")
        self.assertEqual(rec["artifact"]["kind"], "liuyao")
        self.assertTrue(rec["artifact"]["display"]["title"])
        self.assertEqual(rec["ai_status"], "off")
        self.assertEqual(rec["ai"]["status"], "off")
        self.assertIsNone(rec["ai"]["narrative"], "off 不出模板文案")
        self.assertIsNone(rec["ai"].get("source"))
        self.assertNotIn("uid", rec)
        self.assertNotIn("raw_text", json.dumps(rec, ensure_ascii=False))
        # 落盘记录的归属是当前登录身份，而不是 body 里的任何东西
        raw = ai_core.get_record("primary", rec["id"])
        self.assertEqual(raw["uid"], "primary")
        hs = self._history(query="?kind=liuyao")
        self.assertEqual([x["id"] for x in hs["records"]], [rec["id"]])
        # 子账号看历史时看不到这条
        self.assertEqual(self._history(cookie=self.sub)["total"], 0)

    def test_liuyao_auto_without_lines_and_step_alias(self):
        # auto 不传 lines：服务端自行摇卦
        rec = self._liuyao_record()
        self.assertTrue(rec["artifact"]["display"]["title"])
        # step（前端逐爻摇卦传满 6 爻）语义等同 manual，并且原样采用传入的 lines
        lines = self._ok(self._post("/api/divination/liuyao/cast", {"count": 6},
                                    cookie=self.primary))["lines"]
        with mock.patch.object(divination, "compute_liuyao",
                               wraps=divination.compute_liuyao) as spy:
            j = self._ok(self._post("/api/divination/liuyao", {
                "question": "这个项目收益如何？", "method": "step", "lines": lines,
            }, cookie=self.primary))
        self.assertTrue(spy.called)
        kwargs = spy.call_args.kwargs
        self.assertEqual(kwargs.get("method"), "manual")
        self.assertEqual(kwargs.get("lines"), lines)
        self.assertEqual(j["record"]["kind"], "liuyao")
        # 显式 manual
        with mock.patch.object(divination, "compute_liuyao",
                               wraps=divination.compute_liuyao) as spy:
            self._ok(self._post("/api/divination/liuyao", {
                "question": "手动摇卦", "method": "manual", "lines": lines,
            }, cookie=self.primary))
        self.assertEqual(spy.call_args.kwargs.get("method"), "manual")

    def test_liuyao_validation_and_engine_errors(self):
        self._err(self._post("/api/divination/liuyao", {"method": "auto"},
                             cookie=self.primary), 400, "bad_request")
        self._err(self._post("/api/divination/liuyao", {"question": 123},
                             cookie=self.primary), 400, "bad_request")
        self._err(self._post("/api/divination/liuyao", {"question": " "},
                             cookie=self.primary), 400, "bad_request")
        self._err(self._post("/api/divination/liuyao",
                             {"question": "x", "method": "bogus"}, cookie=self.primary),
                  400, "bad_request")
        self._err(self._post("/api/divination/liuyao",
                             {"question": "x", "method": "auto", "lines": "bad"},
                             cookie=self.primary), 400, "bad_request")
        self._err(self._post("/api/divination/liuyao",
                             {"question": "x", "method": "manual", "lines": []},
                             cookie=self.primary), 400, "invalid_lines")
        self._err(self._post("/api/divination/liuyao",
                             {"question": "x", "method": "auto", "lines": [1, 2, 3]},
                             cookie=self.primary), 400, "invalid_lines")
        self._err(self._post("/api/divination/liuyao",
                             {"question": "x", "extra": 1}, cookie=self.primary),
                  400, "unexpected_field")
        self._err(self._post("/api/divination/liuyao",
                             {"question": "x", "uid": "u_" + "a" * 16},
                             cookie=self.primary), 400, "unexpected_field")
        # 请求体不合规
        self._err(self._post("/api/divination/liuyao", cookie=self.primary, raw="[]"),
                  400, "bad_json")
        self._err(self._post("/api/divination/liuyao", cookie=self.primary, raw="{"),
                  400, "bad_json")

    def test_qimen_create_real_artifact_and_local_datetime(self):
        j = self._ok(self._post("/api/divination/qimen", {"question": "今天财运如何"},
                                cookie=self.primary))
        rec = j["record"]
        self.assertEqual(rec["kind"], "qimen")
        self.assertEqual(rec["question"], "今天财运如何")
        self.assertEqual(rec["ai_status"], "off")
        art = rec["artifact"]
        self.assertEqual(art["kind"], "qimen")
        self.assertTrue(art["display"]["title"])
        self.assertEqual(len(art["canonical"]["palaces"]), 9)
        # 指定本地时间（真实引擎解析）
        with mock.patch.object(divination_kit_adapter, "compute_qimen",
                               wraps=divination_kit_adapter.compute_qimen) as spy:
            j = self._ok(self._post("/api/divination/qimen", {
                "question": "指定时间起局", "local_datetime": "2026-12-27 14:30",
            }, cookie=self.primary))
        self.assertEqual(spy.call_args.kwargs.get("local_datetime"), "2026-12-27 14:30")
        self.assertEqual(j["record"]["question"], "指定时间起局")
        # 空 local_datetime 走默认当前时间（不传实参）
        with mock.patch.object(divination_kit_adapter, "compute_qimen",
                               wraps=divination_kit_adapter.compute_qimen) as spy:
            self._ok(self._post("/api/divination/qimen", {
                "question": "空时间", "local_datetime": "  "}, cookie=self.primary))
        self.assertEqual(spy.call_args.kwargs, {})
        # 子账号也能起局，归自己
        sr = self._ok(self._post("/api/divination/qimen", {"question": "子的奇门"},
                                 cookie=self.sub))["record"]
        self.assertEqual(ai_core.get_record(self.sub_uid, sr["id"])["uid"], self.sub_uid)
        self.assertEqual(self._history(cookie=self.sub)["total"], 1)
        self.assertEqual(self._history()["total"], 3)

    def test_qimen_validation_and_errors(self):
        self._err(self._post("/api/divination/qimen", {}, cookie=self.primary),
                  400, "bad_request")
        self._err(self._post("/api/divination/qimen", {"question": None},
                             cookie=self.primary), 400, "bad_request")
        self._err(self._post("/api/divination/qimen",
                             {"question": "x", "local_datetime": 123},
                             cookie=self.primary), 400, "bad_request")
        self._err(self._post("/api/divination/qimen",
                             {"question": "x", "local_datetime": "not-a-time"},
                             cookie=self.primary), 400)
        self._err(self._post("/api/divination/qimen",
                             {"question": "x", "uid": "u_" + "b" * 16},
                             cookie=self.primary), 400, "unexpected_field")
        self.assertEqual(self._history()["total"], 0)


class DivinationContextTest(_HttpBase):
    """R9：起卦带入计划/账户上下文（context → subject），严格白名单 + scope 校验。"""

    ENDPOINTS = (
        ("/api/divination/liuyao", "liuyao"),
        ("/api/divination/qimen", "qimen"),
    )

    def _cast(self, path, body, cookie=None):
        return self._post(path, body, cookie=cookie or self.primary)

    def _count(self, uid):
        return len(ai_core.list_records(uid))

    def test_plan_and_account_context_subjects(self):
        cases = (
            ("/api/divination/liuyao", "liuyao",
             {"module": "plan", "adv": ADV, "ad_id": PLAN_ID},
             {"adv": ADV, "ad_id": int(PLAN_ID)}),
            ("/api/divination/liuyao", "liuyao",
             {"module": "plan", "adv": str(ADV), "ad_id": int(PLAN_ID)},
             {"adv": ADV, "ad_id": int(PLAN_ID)}),
            ("/api/divination/liuyao", "liuyao",
             {"module": "account", "adv": str(ADV)},
             {"adv": ADV}),
            ("/api/divination/qimen", "qimen",
             {"module": "plan", "adv": str(ADV), "ad_id": str(PLAN_ID)},
             {"adv": ADV, "ad_id": int(PLAN_ID)}),
            ("/api/divination/qimen", "qimen",
             {"module": "plan", "adv": ADV, "ad_id": int(PLAN_ID)},
             {"adv": ADV, "ad_id": int(PLAN_ID)}),
            ("/api/divination/qimen", "qimen",
             {"module": "account", "adv": ADV},
             {"adv": ADV}),
        )
        expected = {}
        for i, (path, kind, ctx, subject) in enumerate(cases):
            q = "计划上下文问事%d" % i
            expected[q] = subject
            with self.subTest(path=path, ctx=ctx):
                j = self._ok(self._cast(path, {"question": q, "context": ctx}))
                rec = j["record"]
                self.assertEqual(rec["kind"], kind)
                self.assertEqual(rec["question"], q)
                self.assertEqual(rec["subject"], subject)
                self.assertNotIn("uid", rec)
                self.assertNotIn("context", rec)
                self.assertNotIn("context", json.dumps(rec["artifact"], ensure_ascii=False))
                self.assertNotIn("context", json.dumps(rec["ai"], ensure_ascii=False))
                self.assertEqual(set(rec["subject"].keys()),
                                 {"adv", "ad_id"} if ctx["module"] == "plan" else {"adv"})
                self.assertNotIn("uid", json.dumps(j, ensure_ascii=False))
                raw = ai_core.get_record("primary", rec["id"])
                self.assertEqual(raw["uid"], "primary")
                self.assertEqual(raw["subject"], subject)
                self.assertEqual(raw["question"], q)
                self.assertNotIn("context", raw)
        self.assertEqual(self._count("primary"), len(cases))
        self.assertEqual(self._count(self.sub_uid), 0)
        hs = self._history()
        self.assertEqual(hs["total"], len(cases))
        for row in hs["records"]:
            self.assertEqual(row["subject"], expected[row["question"]])
            self.assertNotIn("uid", row)
            self.assertNotIn("context", row)
        # 子账号在自己的 scope 内带 context 起卦：记录归子账号，subject 规范为整数
        j = self._ok(self._cast("/api/divination/liuyao", {
            "question": "子计划问事",
            "context": {"module": "plan", "adv": str(ADV), "ad_id": PLAN_ID},
        }, cookie=self.sub))
        self.assertEqual(j["record"]["subject"], {"adv": ADV, "ad_id": int(PLAN_ID)})
        self.assertNotIn("uid", j["record"])
        self.assertNotIn(self.sub_uid, json.dumps(j, ensure_ascii=False))
        j2 = self._ok(self._cast("/api/divination/qimen", {
            "question": "子账户问事",
            "context": {"module": "account", "adv": ADV},
        }, cookie=self.sub))
        self.assertEqual(j2["record"]["subject"], {"adv": ADV})
        self.assertNotIn("uid", j2["record"])
        self.assertNotIn(self.sub_uid, json.dumps(j2, ensure_ascii=False))
        self.assertEqual(self._count(self.sub_uid), 2)
        self.assertEqual(self._count("primary"), len(cases))
        sraw = ai_core.get_record(self.sub_uid, j["record"]["id"])
        self.assertEqual(sraw["uid"], self.sub_uid)
        self.assertEqual(sraw["subject"], {"adv": ADV, "ad_id": int(PLAN_ID)})
        sh = self._history(cookie=self.sub)
        self.assertEqual(sh["total"], 2)
        self.assertEqual({r["question"]: r["subject"] for r in sh["records"]}, {
            "子计划问事": {"adv": ADV, "ad_id": int(PLAN_ID)},
            "子账户问事": {"adv": ADV},
        })
        self.assertNotIn(self.sub_uid, json.dumps(sh, ensure_ascii=False))

    def test_context_absent_or_none_keeps_subject_none(self):
        for path, kind in self.ENDPOINTS:
            for mode in ("absent", "none"):
                with self.subTest(path=path, mode=mode):
                    q = "旧行为-%s-%s" % (kind, mode)
                    body = {"question": q}
                    if mode == "none":
                        body["context"] = None
                    j = self._ok(self._cast(path, body))
                    rec = j["record"]
                    self.assertEqual(rec["kind"], kind)
                    self.assertEqual(rec["question"], q)
                    self.assertIsNone(rec["subject"])
                    self.assertNotIn("uid", rec)
                    raw = ai_core.get_record("primary", rec["id"])
                    self.assertIsNone(raw["subject"])
                    self.assertNotIn("context", raw)
        hs = self._history()
        self.assertEqual(hs["total"], 4)
        for row in hs["records"]:
            self.assertIsNone(row["subject"])
        # 旧的无 context 起卦记录不受 scope 影响（既有行为保持）
        for path, kind in self.ENDPOINTS:
            j = self._ok(self._cast(path, {"question": "子无上下文-" + kind}, cookie=self.sub))
            self.assertIsNone(j["record"]["subject"])
        self.assertEqual(self._count(self.sub_uid), 2)
        conf = board._conf()
        for u in conf["users"]:
            if u["uid"] == self.sub_uid:
                u["scope"] = [OTHER_ADV]
        board._save_conf(conf)
        after = self._history(cookie=self.sub)
        self.assertEqual(after["total"], 2)
        self.assertFalse(any(r.get("scope_revoked") for r in after["records"]))
        self.assertEqual({r["question"] for r in after["records"]},
                         {"子无上下文-liuyao", "子无上下文-qimen"})

    def test_invalid_context_400_no_record_no_compute(self):
        bad_contexts = (
            123, "plan", [], True, 1.5,
            {}, {"module": "liuyao", "adv": ADV}, {"module": "qimen", "adv": ADV},
            {"module": ["plan"], "adv": ADV, "ad_id": PLAN_ID},
            {"module": "PLAN", "adv": ADV, "ad_id": PLAN_ID},
            {"module": "", "adv": ADV},
            {"module": None, "adv": ADV},
            {"adv": ADV, "ad_id": PLAN_ID},
            {"module": "plan", "ad_id": PLAN_ID},
            {"module": "plan", "adv": ADV},
            {"module": "plan", "adv": ADV, "ad_id": None},
            {"module": "plan", "adv": 0, "ad_id": PLAN_ID},
            {"module": "plan", "adv": -1, "ad_id": PLAN_ID},
            {"module": "plan", "adv": ADV, "ad_id": 0},
            {"module": "plan", "adv": ADV, "ad_id": -int(PLAN_ID)},
            {"module": "plan", "adv": "abc", "ad_id": PLAN_ID},
            {"module": "plan", "adv": "", "ad_id": PLAN_ID},
            {"module": "plan", "adv": True, "ad_id": PLAN_ID},
            {"module": "plan", "adv": 1.5, "ad_id": PLAN_ID},
            {"module": "plan", "adv": ADV, "ad_id": "12.5"},
            {"module": "plan", "adv": ADV, "ad_id": [PLAN_ID]},
            {"module": "account", "adv": 0},
            {"module": "account", "adv": "-5"},
            {"module": "account", "adv": "abc"},
            {"module": "account"},
            {"module": "account", "adv": None},
            {"module": "account", "adv": ADV, "ad_id": PLAN_ID},
            {"module": "account", "adv": ADV, "name": "机密账户Gamma"},
            {"module": "account", "adv": ADV, "acct": "机密账户Gamma"},
            {"module": "account", "adv": ADV, "alias": "机密账户Gamma"},
            {"module": "account", "adv": ADV, "uid": "u_" + "a" * 16},
            {"module": "plan", "adv": ADV, "ad_id": PLAN_ID, "name": "机密计划Alpha"},
            {"module": "plan", "adv": ADV, "ad_id": PLAN_ID, "acct": "机密账户Gamma"},
            {"module": "plan", "adv": ADV, "ad_id": PLAN_ID, "uid": "primary"},
            {"module": "plan", "adv": "9" * 5000, "ad_id": PLAN_ID},
            {"module": "account", "adv": str(2 ** 63)},
            {"module": "account", "adv": 10 ** 30},
            {"module": "account", "adv": "²"},
        )
        with mock.patch.object(divination, "compute_liuyao",
                               wraps=divination.compute_liuyao) as spy_l, \
                mock.patch.object(divination, "compute_qimen",
                                  wraps=divination.compute_qimen) as spy_q:
            for path, kind in self.ENDPOINTS:
                for ctx in bad_contexts:
                    with self.subTest(path=path, ctx=repr(ctx)[:80]):
                        r = self._cast(path, {"question": "非法上下文", "context": ctx})
                        j = self._err(r, 400)
                        self.assertIn(j["error"]["code"], ("bad_request", "unexpected_field"))
                        self.assertNotIn("机密", r.text)
                        self.assertNotIn("99999", r.text)
            # 子账号提交非法 context 同样是 400（格式校验先于 scope），不新增记录
            for path, kind in self.ENDPOINTS:
                for ctx in ({"module": "account"},
                            {"module": "account", "adv": ADV, "name": "x"},
                            {"module": "plan", "adv": 0, "ad_id": PLAN_ID}):
                    with self.subTest(path=path, ctx=ctx, who="sub"):
                        r = self._cast(path, {"question": "子非法上下文", "context": ctx},
                                       cookie=self.sub)
                        j = self._err(r, 400)
                        self.assertIn(j["error"]["code"], ("bad_request", "unexpected_field"))
        spy_l.assert_not_called()
        spy_q.assert_not_called()
        self.assertEqual(self._count("primary"), 0)
        self.assertEqual(self._count(self.sub_uid), 0)
        self.assertEqual(self._history()["total"], 0)
        self.assertEqual(self._history(cookie=self.sub)["total"], 0)

    def test_unauthorized_context_404_no_record_no_compute(self):
        bad_contexts = (
            {"module": "plan", "adv": OTHER_ADV, "ad_id": PLAN_ID},
            {"module": "plan", "adv": str(OTHER_ADV), "ad_id": PLAN_ID},
            {"module": "account", "adv": OTHER_ADV},
            {"module": "account", "adv": str(OTHER_ADV)},
        )
        with mock.patch.object(divination, "compute_liuyao",
                               wraps=divination.compute_liuyao) as spy_l, \
                mock.patch.object(divination, "compute_qimen",
                                  wraps=divination.compute_qimen) as spy_q:
            for path, kind in self.ENDPOINTS:
                for ctx in bad_contexts:
                    with self.subTest(path=path, ctx=ctx):
                        r = self._cast(path, {"question": "越权上下文", "context": ctx},
                                       cookie=self.sub)
                        j = self._err(r, 404, "not_found")
                        self.assertEqual(j["error"]["message"], "起卦上下文不可用")
                        self.assertNotIn(str(OTHER_ADV), r.text)
                        self.assertNotIn("机密", r.text)
        spy_l.assert_not_called()
        spy_q.assert_not_called()
        self.assertEqual(self._count(self.sub_uid), 0)
        self.assertEqual(self._count("primary"), 0)
        # 子账号在自己的 scope 内可以成功
        j = self._ok(self._cast("/api/divination/liuyao", {
            "question": "子计划允许",
            "context": {"module": "plan", "adv": ADV, "ad_id": PLAN_ID},
        }, cookie=self.sub))
        self.assertEqual(j["record"]["subject"], {"adv": ADV, "ad_id": int(PLAN_ID)})
        j = self._ok(self._cast("/api/divination/qimen", {
            "question": "子账户允许",
            "context": {"module": "account", "adv": str(ADV)},
        }, cookie=self.sub))
        self.assertEqual(j["record"]["subject"], {"adv": ADV})
        self.assertEqual(self._count(self.sub_uid), 2)
        self.assertEqual(self._count("primary"), 0)
        # 主账号不受子账号 scope 限制
        j = self._ok(self._cast("/api/divination/liuyao", {
            "question": "主账号任意计划",
            "context": {"module": "plan", "adv": OTHER_ADV, "ad_id": PLAN_ID},
        }))
        self.assertEqual(j["record"]["subject"], {"adv": OTHER_ADV, "ad_id": int(PLAN_ID)})
        self.assertEqual(self._count("primary"), 1)
        # scope 收回后，子账号再带该 adv 的 context → 404 且不新增记录
        conf = board._conf()
        for u in conf["users"]:
            if u["uid"] == self.sub_uid:
                u["scope"] = [OTHER_ADV]
        board._save_conf(conf)
        r = self._cast("/api/divination/qimen", {
            "question": "收回后新增",
            "context": {"module": "account", "adv": ADV},
        }, cookie=self.sub)
        j = self._err(r, 404, "not_found")
        self.assertEqual(j["error"]["message"], "起卦上下文不可用")
        self.assertEqual(self._count(self.sub_uid), 2)

    def test_scope_revoked_history_placeholder_detail_and_delete(self):
        # 子账号临时开通 OTHER_ADV，用于造两条「其他账户」上下文记录
        conf = board._conf()
        for u in conf["users"]:
            if u["uid"] == self.sub_uid:
                u["scope"] = [ADV, OTHER_ADV]
        board._save_conf(conf)
        secret_q1 = "子账户其他计划机密问事"
        secret_q2 = "子账户其他账户机密问事"
        s_hold = self._ok(self._cast("/api/divination/liuyao", {
            "question": secret_q1,
            "context": {"module": "plan", "adv": OTHER_ADV, "ad_id": PLAN_ID},
        }, cookie=self.sub))["record"]
        s_hold2 = self._ok(self._cast("/api/divination/qimen", {
            "question": secret_q2,
            "context": {"module": "account", "adv": OTHER_ADV},
        }, cookie=self.sub))["record"]
        # 子账号 scope 内的两条
        s_keep = self._ok(self._cast("/api/divination/liuyao", {
            "question": "子计划正常问事",
            "context": {"module": "plan", "adv": ADV, "ad_id": PLAN_ID},
        }, cookie=self.sub))["record"]
        s_keep2 = self._ok(self._cast("/api/divination/qimen", {
            "question": "子账户正常问事",
            "context": {"module": "account", "adv": ADV},
        }, cookie=self.sub))["record"]
        # 主账号的两条（OTHER_ADV 上下文，不因子账号 scope 变动受影响）
        p_rec = self._ok(self._cast("/api/divination/liuyao", {
            "question": "主账号计划问事",
            "context": {"module": "plan", "adv": OTHER_ADV, "ad_id": PLAN_ID},
        }))["record"]
        p_rec2 = self._ok(self._cast("/api/divination/qimen", {
            "question": "主账号账户问事",
            "context": {"module": "account", "adv": OTHER_ADV},
        }))["record"]
        self.assertEqual(s_hold["subject"], {"adv": OTHER_ADV, "ad_id": int(PLAN_ID)})
        self.assertEqual(s_hold2["subject"], {"adv": OTHER_ADV})
        self.assertEqual(s_keep["subject"], {"adv": ADV, "ad_id": int(PLAN_ID)})
        self.assertEqual(s_keep2["subject"], {"adv": ADV})
        self.assertEqual(self._count(self.sub_uid), 4)
        self.assertEqual(self._count("primary"), 2)
        # 收回 OTHER_ADV（子账号仅剩 ADV）
        conf = board._conf()
        for u in conf["users"]:
            if u["uid"] == self.sub_uid:
                u["scope"] = [ADV]
        board._save_conf(conf)
        after = self._history(cookie=self.sub)
        self.assertEqual(after["total"], 4)
        revoked = [r for r in after["records"] if r.get("scope_revoked")]
        kept = [r for r in after["records"] if not r.get("scope_revoked")]
        self.assertEqual({r["id"] for r in revoked}, {s_hold["id"], s_hold2["id"]})
        self.assertEqual({r["id"] for r in kept}, {s_keep["id"], s_keep2["id"]})
        blob = json.dumps(after, ensure_ascii=False)
        self.assertNotIn(secret_q1, blob)
        self.assertNotIn(secret_q2, blob)
        self.assertNotIn("subject", json.dumps(revoked, ensure_ascii=False))
        self.assertNotIn("机密", blob)
        self.assertNotIn(self.sub_uid, blob)
        self.assertNotIn('"uid"', blob)
        for row in revoked:
            self.assertLessEqual(set(row.keys()),
                                 {"id", "scope_revoked", "created_at", "kind"})
        for row in kept:
            if row["id"] == s_keep["id"]:
                self.assertEqual(row["subject"], {"adv": ADV, "ad_id": int(PLAN_ID)})
            else:
                self.assertEqual(row["subject"], {"adv": ADV})
        # 被收回记录的详情 / card 一律 404
        for rid in (s_hold["id"], s_hold2["id"]):
            self._err(self._get("/api/ai/history/" + rid, cookie=self.sub),
                      404, "not_found")
            self._err(self._get("/api/ai/history/" + rid + "/card", cookie=self.sub),
                      404, "not_found")
        # scope 内记录详情可见、带 subject、不露 uid
        r = self._ok(self._get("/api/ai/history/" + s_keep["id"], cookie=self.sub))
        self.assertEqual(r["record"]["subject"], {"adv": ADV, "ad_id": int(PLAN_ID)})
        self.assertNotIn("uid", r["record"])
        self.assertNotIn(self.sub_uid, json.dumps(r, ensure_ascii=False))
        # 多选删除含被收回记录 → 404，且 all-or-none：同批的 s_keep 不被删
        self._err(self._post("/api/ai/history/delete",
                             {"ids": [s_keep["id"], s_hold["id"]]}, cookie=self.sub),
                  404, "not_found")
        self._err(self._post("/api/ai/history/delete",
                             {"ids": [s_hold2["id"]]}, cookie=self.sub),
                  404, "not_found")
        self.assertEqual(self._count(self.sub_uid), 4)
        self.assertEqual(self._history(cookie=self.sub)["total"], 4)
        # 删除同批的 scope 内记录 → 成功
        d = self._ok(self._post("/api/ai/history/delete",
                                {"ids": [s_keep["id"], s_keep2["id"]]},
                                cookie=self.sub))
        self.assertEqual(d, {"ok": True, "deleted": 2})
        self.assertEqual(self._count(self.sub_uid), 2)
        still = self._history(cookie=self.sub)
        self.assertEqual({r["id"] for r in still["records"]},
                         {s_hold["id"], s_hold2["id"]})
        self.assertTrue(all(r.get("scope_revoked") for r in still["records"]))
        # 主账号记录不受子账号 scope 变动影响：可见且可删
        ph = self._history()
        self.assertEqual({r["id"] for r in ph["records"]}, {p_rec["id"], p_rec2["id"]})
        self.assertTrue(all(not r.get("scope_revoked") for r in ph["records"]))
        self.assertNotIn(self.sub_uid, json.dumps(ph, ensure_ascii=False))
        d = self._ok(self._post("/api/ai/history/delete",
                                {"ids": [p_rec["id"], p_rec2["id"]]},
                                cookie=self.primary))
        self.assertEqual(d["deleted"], 2)
        self.assertEqual(self._count("primary"), 0)
        # scope 恢复后，被收回记录重新可见、带 subject 并可删
        conf = board._conf()
        for u in conf["users"]:
            if u["uid"] == self.sub_uid:
                u["scope"] = [ADV, OTHER_ADV]
        board._save_conf(conf)
        restored = self._history(cookie=self.sub)
        self.assertEqual({r["id"] for r in restored["records"]},
                         {s_hold["id"], s_hold2["id"]})
        self.assertFalse(any(r.get("scope_revoked") for r in restored["records"]))
        by_id = {r["id"]: r for r in restored["records"]}
        self.assertEqual(by_id[s_hold["id"]]["subject"],
                         {"adv": OTHER_ADV, "ad_id": int(PLAN_ID)})
        self.assertEqual(by_id[s_hold2["id"]]["subject"], {"adv": OTHER_ADV})
        d = self._ok(self._post("/api/ai/history/delete",
                                {"ids": [s_hold["id"], s_hold2["id"]]},
                                cookie=self.sub))
        self.assertEqual(d["deleted"], 2)
        self.assertEqual(self._count(self.sub_uid), 0)

    def test_interpret_path_unchanged_with_context_records(self):
        rec = self._ok(self._cast("/api/divination/liuyao", {
            "question": "上下文后解读",
            "context": {"module": "plan", "adv": ADV, "ad_id": PLAN_ID},
        }, cookie=self.sub))["record"]
        qrec = self._ok(self._cast("/api/divination/qimen", {
            "question": "上下文后奇门解读",
            "context": {"module": "account", "adv": ADV},
        }, cookie=self.sub))["record"]
        expects = {
            "liuyao": (rec["id"], {"adv": ADV, "ad_id": int(PLAN_ID)}),
            "qimen": (qrec["id"], {"adv": ADV}),
        }
        for module, (rid, subject) in expects.items():
            with self.subTest(module=module):
                # interpret 不允许 context 字段（仍 {module, artifact_id}）
                self._err(self._interpret({
                    "module": module, "artifact_id": rid,
                    "context": {"module": "plan", "adv": ADV, "ad_id": PLAN_ID},
                }, cookie=self.sub), 400, "unexpected_field")
                # 旧 interpret 请求仍可用：只读已有 artifact，不新建记录、不改 subject
                r = self._ok(self._interpret(
                    {"module": module, "artifact_id": rid}, cookie=self.sub))
                self.assertEqual(r["record_id"], rid)
                self.assertEqual(r["ai_status"], "off")
                self.assertEqual(r["record"]["subject"], subject)
                self.assertNotIn("uid", r["record"])
                self.assertNotIn(self.sub_uid, json.dumps(r, ensure_ascii=False))
        self.assertEqual(self._count(self.sub_uid), 2)
        # plan/account interpret 同样不接受 context
        self._err(self._interpret({
            "module": "account", "target": {"adv": ADV},
            "context": {"module": "account", "adv": ADV},
        }, cookie=self.sub), 400, "unexpected_field")
        self.assertEqual(self._count(self.sub_uid), 2)


def check_code(bad):
    """cast 参数错误的 code 统一为 bad_request（unexpected_field 除外）。"""
    return "unexpected_field" if "extra" in bad else "bad_request"


# --------------------------------------------------------------------------- #
# 六、AI 解读：关闭 / 降级 / 通过 / 拒绝 / 失败 / 权限
# --------------------------------------------------------------------------- #
class InterpretTest(_HttpBase):
    def test_plan_off_creates_local_record_without_model(self):
        with mock.patch.object(ai_core, "invoke_model") as inv:
            j = self._ok(self._interpret({"module": "plan",
                                          "target": {"adv": ADV, "ad_id": PLAN_ID}}))
        inv.assert_not_called()
        rec = j["record"]
        self.assertEqual(j["ai_status"], "off")
        self.assertEqual(j["record_id"], rec["id"])
        self.assertEqual(rec["ai_status"], "off")
        self.assertEqual(rec["ai"]["status"], "off")
        self.assertEqual(rec["kind"], "plan")
        self.assertEqual(rec["subject"], {"adv": ADV, "ad_id": int(PLAN_ID)})
        self.assertIn("当前计划诊断", rec["artifact"]["display"]["title"])
        self.assertEqual(rec["artifact"]["display"]["restricted"], False)
        self.assertNotIn("uid", rec)
        # 关闭 AI 也进历史/详情
        hs = self._history(query="?kind=plan")
        self.assertEqual([x["id"] for x in hs["records"]], [rec["id"]])
        d = self._ok(self._get("/api/ai/history/" + rec["id"], cookie=self.primary))
        self.assertEqual(d["record"]["id"], rec["id"])
        self.assertEqual(d["ai_status"], "off")
        card = self._ok(self._get("/api/ai/history/" + rec["id"] + "/card",
                                  cookie=self.primary))["card"]
        self.assertEqual(card["record_id"], rec["id"])
        self.assertIs(card["narrative"], None)
        self.assertEqual(card["display"], rec["artifact"]["display"])
        self.assertTrue(card["disclaimer"])
        self.assertEqual(card["ai_status"], "off")

    def test_account_off_creates_local_record(self):
        j = self._ok(self._interpret({"module": "account", "target": {"adv": ADV}}))
        rec = j["record"]
        self.assertEqual(rec["kind"], "account")
        self.assertEqual(rec["subject"], {"adv": ADV})
        self.assertEqual(rec["ai_status"], "off")
        self.assertIn("当前账户诊断", rec["artifact"]["display"]["title"])

    def test_interpret_validation_errors(self):
        self._err(self._interpret({"module": "nope", "target": {}}), 400, "bad_request")
        self._err(self._interpret({}), 400, "bad_request")
        self._err(self._interpret({"module": "plan"}), 400, "bad_request")
        self._err(self._interpret({"module": "plan", "target": "x"}), 400, "bad_request")
        self._err(self._interpret({"module": "plan", "target": {"adv": ADV}}),
                  400, "bad_request")
        self._err(self._interpret({"module": "plan",
                                   "target": {"adv": ADV, "ad_id": PLAN_ID, "x": 1}}),
                  400, "unexpected_field")
        self._err(self._interpret({"module": "plan",
                                   "target": {"adv": "abc", "ad_id": PLAN_ID}}),
                  400, "bad_request")
        self._err(self._interpret({"module": "plan",
                                   "target": {"adv": ADV, "ad_id": 0}}),
                  400, "bad_request")
        self._err(self._interpret({"module": "plan",
                                   "target": {"adv": ADV, "ad_id": PLAN_ID},
                                   "uid": "u_" + "c" * 16}),
                  400, "unexpected_field")
        self._err(self._interpret({"module": "liuyao"}), 400, "bad_request")
        self._err(self._interpret({"module": "liuyao", "artifact_id": ""}),
                  400, "bad_request")
        self._err(self._interpret({"module": "liuyao", "artifact_id": 123}),
                  400, "bad_request")
        self._err(self._interpret({"module": "liuyao", "artifact_id": "x" * 24,
                                   "extra": 1}), 400, "unexpected_field")
        self._err(self._interpret({"module": "qimen", "artifact_id": "not-an-id"}),
                  404, "not_found")
        self._err(self._interpret({"module": "qimen", "artifact_id": "0" * 24}),
                  404, "not_found")
        self.assertEqual(self._history()["total"], 0)

    def test_scope_isolation_and_record_kind_binding(self):
        # 子账号不能诊断不在自己 scope 的账户/计划
        self._err(self._interpret({"module": "plan",
                                   "target": {"adv": OTHER_ADV, "ad_id": PLAN_ID}},
                                  cookie=self.sub), 404, "not_found")
        self._err(self._interpret({"module": "account", "target": {"adv": OTHER_ADV}},
                                  cookie=self.sub), 404, "not_found")
        # 子账号可诊断自己 scope 的账户，记录归子账号
        sj = self._ok(self._interpret({"module": "plan",
                                       "target": {"adv": ADV, "ad_id": PLAN_ID}},
                                      cookie=self.sub))
        self.assertEqual(ai_core.get_record(self.sub_uid, sj["record"]["id"])["uid"],
                         self.sub_uid)
        # 主账号不能用子账号的记录 id 作为 plan artifact（按字段白名单拒绝）
        self._err(self._interpret({"module": "plan", "artifact_id": sj["record"]["id"]}),
                  400)
        # 六爻/奇门记录跨身份引用 → 404
        lr = self._liuyao_record()
        self._err(self._interpret({"module": "liuyao", "artifact_id": lr["id"]},
                                  cookie=self.sub), 404, "not_found")
        qr = self._qimen_record(cookie=self.sub, question="子的奇门")
        self._err(self._interpret({"module": "qimen", "artifact_id": qr["id"]}),
                  404, "not_found")
        # 记录 kind 与 module 不一致 → 404
        self._err(self._interpret({"module": "qimen", "artifact_id": lr["id"]}),
                  404, "not_found")
        self._err(self._interpret({"module": "liuyao", "artifact_id": qr["id"]}),
                  404, "not_found")
        # 主账号仍能看自己的；记录数不因越权请求增加
        self.assertEqual(self._history()["total"], 1)
        self.assertEqual(self._history(cookie=self.sub)["total"], 2)

    def test_unconfigured_liuyao_local_fallback_without_model(self):
        rec = self._liuyao_record()
        with mock.patch.object(ai_core, "invoke_model") as inv:
            j = self._ok(self._interpret({"module": "liuyao", "artifact_id": rec["id"]}))
        inv.assert_not_called()
        self.assertEqual(j["ai_status"], "off", "模块关闭时仍应是 off，不消耗也不降级")
        self.assertEqual(j["record"]["ai"]["status"], "off")
        # 开启模块但不给 key → local_fallback
        self._ok(self._settings_post({"notice_ack_version": NOTICE,
                                      "modules": _modules(("liuyao",))}))
        with mock.patch.object(ai_core, "invoke_model") as inv:
            j = self._ok(self._interpret({"module": "liuyao", "artifact_id": rec["id"]}))
        inv.assert_not_called()
        # R16：未配置不再生成本地规则叙事，未成功就是 failed + narrative=None
        self.assertEqual(j["ai_status"], "failed")
        ai = j["ai"]
        self.assertEqual(ai["status"], "failed")
        # 保存过模块设置即存在本身份配置记录：source=own，但配置不完整
        self.assertEqual(ai["source"], "own")
        self.assertEqual(ai["fallback_reason"], "own_config_incomplete")
        self.assertEqual(ai["attempts"], 0)
        self.assertIs(ai["validated"], False)
        self.assertIsNone(ai["narrative"])
        self.assertIn("未生成解读", ai["message"])
        # R16：失败路径不得出现旧本地规则兜底；kit 0.2.0 专业盘面层
        # （artifact.canonical/display 的 professional）自带「本地规则引擎」免责声明，
        # 属盘面专业层而非 AI 兜底，故对 j["ai"] 断言并保留专业层存在性检查。
        ai_blob = json.dumps(j["ai"], ensure_ascii=False)
        self.assertNotIn("本地规则", ai_blob)
        self.assertNotIn("本地规则结论", ai_blob)
        self.assertNotIn("本地规则摘要", ai_blob)
        self.assertNotIn("已降级", json.dumps(j, ensure_ascii=False))
        self.assertNotIn("api_key", json.dumps(j, ensure_ascii=False))
        art = j["record"]["artifact"]
        self.assertIn("professional", art["canonical"])
        self.assertTrue(any(s["title"].startswith("专业盘解 · ")
                            for s in art["display"]["sections"]))
        # 持久化后详情/历史看到同样状态
        d = self._ok(self._get("/api/ai/history/" + rec["id"], cookie=self.primary))
        self.assertEqual(d["ai_status"], "failed")
        self.assertEqual(d["record"]["ai"]["fallback_reason"], "own_config_incomplete")
        self.assertIsNone(d["record"]["ai"]["narrative"])
        hs = self._history(query="?kind=liuyao")
        self.assertEqual(hs["records"][0]["ai_status"], "failed")
        # 子账号看不到主账号记录（即使知道 id）→ 404
        self._err(self._interpret({"module": "liuyao", "artifact_id": rec["id"]},
                                  cookie=self.sub), 404, "not_found")

    def test_ok_flow_liuyao_validated_and_attempts_accumulate(self):
        rec = self._liuyao_record()
        self._configure(enabled=("liuyao",))
        calls = []
        with mock.patch.object(ai_core, "invoke_model",
                               side_effect=self._fake_invoke(calls=calls)):
            j = self._ok(self._interpret({"module": "liuyao", "artifact_id": rec["id"]}))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["uid"], "primary")
        self.assertEqual(calls[0]["module"], "liuyao")
        self.assertEqual(calls[0]["source_uid"], "primary")
        self.assertEqual(calls[0]["config"].get("api_key"), SECRET_KEY)
        self.assertIsInstance(calls[0]["messages"], list)
        self.assertGreaterEqual(len(calls[0]["messages"]), 2)
        ai = j["ai"]
        self.assertEqual(j["ai_status"], "ok")
        self.assertEqual(ai["status"], "ok")
        self.assertEqual(ai["source"], "own")
        self.assertIs(ai["validated"], True)
        self.assertEqual(ai["attempts"], 1)
        self.assertEqual(ai["latency_ms"], 321)
        self.assertEqual(ai["usage"], {"prompt_tokens": 11, "completion_tokens": 22,
                                       "total_tokens": 33})
        self.assertEqual(ai["provider"], {"label": "deepseek", "host": "api.example.test",
                                          "model": "fake-model"})
        self.assertEqual(ai["narrative"]["source"], "ai_validated")
        narr = ai["narrative"]
        # R15：六爻 AI 叙事改为 kit 形状 {summary, tips, strengths, cautions}
        self.assertIn("【核心判断】", narr["summary"])
        self.assertEqual(len(narr["tips"]), 4)
        self.assertTrue(all(isinstance(t, str) and t for t in narr["tips"]))
        self.assertIsInstance(narr["strengths"], list)
        self.assertIsInstance(narr["cautions"], list)
        self.assertNotIn("observations", narr)
        self.assertEqual(ai["fallback_reason"], None)
        self.assertEqual(ai["rejection_codes"], None)
        self.assertEqual(ai["message"], "")
        self.assertNotIn("raw_text", json.dumps(j, ensure_ascii=False))
        self.assertNotIn(SECRET_KEY, json.dumps(j, ensure_ascii=False))
        # 记录里同样有 ai_status / ai，且无 uid
        self.assertEqual(j["record"]["ai_status"], "ok")
        self.assertEqual(j["record"]["ai"]["narrative"]["source"], "ai_validated")
        self.assertNotIn("uid", j["record"])
        # 再次解读：attempts 累加（不是每次清零）
        with mock.patch.object(ai_core, "invoke_model",
                               side_effect=self._fake_invoke()):
            j2 = self._ok(self._interpret({"module": "liuyao",
                                           "artifact_id": rec["id"]}))
        self.assertEqual(j2["ai_status"], "ok")
        self.assertEqual(j2["ai"]["attempts"], 2)
        # 历史中同样看到 ok
        hs = self._history(query="?kind=liuyao")
        self.assertEqual(hs["records"][0]["ai_status"], "ok")
        self.assertEqual(hs["total"], 1)

    def test_ok_flow_plan_and_account(self):
        for module, target, title_sub in (
            ("plan", {"adv": ADV, "ad_id": PLAN_ID}, "当前计划诊断"),
            ("account", {"adv": ADV}, "当前账户诊断"),
        ):
            self._configure(enabled=(module,))
            calls = []
            with mock.patch.object(ai_core, "invoke_model",
                                   side_effect=self._fake_invoke(calls=calls)):
                j = self._ok(self._interpret({"module": module, "target": target}))
            self.assertEqual(j["ai_status"], "ok", module)
            ai = j["ai"]
            self.assertEqual(ai["status"], "ok")
            self.assertEqual(ai["source"], "own")
            self.assertEqual(ai["validated"], True)
            self.assertEqual(ai["narrative"]["source"], "ai_validated")
            self.assertEqual(ai["attempts"], 1)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0]["uid"], "primary")
            self.assertEqual(calls[0]["module"], module)
            self.assertIn(title_sub, j["record"]["artifact"]["display"]["title"])
            self.assertEqual(j["record"]["ai_status"], "ok")
            self.assertNotIn("uid", j["record"])
            self.assertNotIn(SECRET_KEY, json.dumps(j, ensure_ascii=False))
        # 两个模块各一条历史
        hs = self._history()
        self.assertEqual(sorted(x["kind"] for x in hs["records"]), ["account", "plan"])

    def test_rejected_invalid_json_and_banned_text(self):
        rec = self._liuyao_record()
        self._configure(enabled=("liuyao",))
        # 非 JSON → invalid_json
        with mock.patch.object(ai_core, "invoke_model",
                               side_effect=self._fake_invoke(text="这不是 JSON")):
            j = self._ok(self._interpret({"module": "liuyao", "artifact_id": rec["id"]}))
        ai = j["ai"]
        self.assertEqual(j["ai_status"], "rejected")
        self.assertEqual(ai["status"], "rejected")
        self.assertIs(ai["validated"], False)
        self.assertEqual(ai["fallback_reason"], "invalid_json")
        self.assertEqual(ai["rejection_codes"], ["invalid_json"])
        self.assertEqual(ai["attempts"], 1)
        self.assertEqual(ai["source"], "own")
        # R16：校验未通过 = 未成功，不再降级为本地规则摘要
        self.assertIsNone(ai["narrative"])
        self.assertIn("未通过校验", ai["message"])
        self.assertIn("未生成解读", ai["message"])
        self.assertNotIn("本地规则", ai["message"])
        self.assertNotIn("已降级", ai["message"])
        self.assertNotIn("这不是 JSON", json.dumps(j, ensure_ascii=False))
        # schema 不合法（缺字段）→ schema
        bad = {"summary": "只有摘要", "observations": [], "next_steps": [], "caveat": "x"}
        with mock.patch.object(ai_core, "invoke_model",
                               side_effect=self._fake_invoke(text=json.dumps(bad))):
            j = self._ok(self._interpret({"module": "liuyao", "artifact_id": rec["id"]}))
        self.assertEqual(j["ai_status"], "rejected")
        self.assertEqual(j["ai"]["fallback_reason"], "schema")
        self.assertEqual(j["ai"]["attempts"], 2)
        # 违禁/绝对化用语 → banned_phrase
        good = json.loads(_good_text_for("primary", "liuyao"))
        good["summary"] = "稳赚不赔，必爆单。" + good["summary"]
        with mock.patch.object(ai_core, "invoke_model",
                               side_effect=self._fake_invoke(text=json.dumps(good, ensure_ascii=False))):
            j = self._ok(self._interpret({"module": "liuyao", "artifact_id": rec["id"]}))
        self.assertEqual(j["ai_status"], "rejected")
        self.assertEqual(j["ai"]["fallback_reason"], "banned_phrase")
        self.assertEqual(j["ai"]["rejection_codes"], ["banned_phrase"])
        self.assertEqual(j["ai"]["attempts"], 3)
        self.assertNotIn("稳赚不赔", json.dumps(j, ensure_ascii=False))
        self.assertIsNone(j["ai"]["narrative"])
        # 失败路径 AI 字段不得出现旧本地规则兜底；专业盘面层保留 kit 原文。
        ai_blob = json.dumps(j["ai"], ensure_ascii=False)
        self.assertNotIn("本地规则", ai_blob)
        self.assertNotIn("本地规则结论", ai_blob)
        self.assertNotIn("本地规则摘要", ai_blob)
        art = j["record"]["artifact"]
        self.assertIn("professional", art["canonical"])
        self.assertTrue(any(s["title"].startswith("专业盘解 · ")
                            for s in art["display"]["sections"]))

    def test_failed_when_model_attempted(self):
        rec = self._qimen_record()
        self._configure(enabled=("qimen",))
        exc = ai_core.AIError("http_500")
        exc.attempted = True
        exc.attempts = 2
        exc.latency_ms = 450
        with mock.patch.object(ai_core, "invoke_model",
                               side_effect=self._fake_invoke(raises=exc)):
            j = self._ok(self._interpret({"module": "qimen", "artifact_id": rec["id"]}))
        ai = j["ai"]
        self.assertEqual(j["ai_status"], "failed")
        self.assertEqual(ai["status"], "failed")
        self.assertEqual(ai["fallback_reason"], "http_500")
        self.assertEqual(ai["attempts"], 2)
        self.assertEqual(ai["latency_ms"], 450)
        self.assertIs(ai["validated"], False)
        self.assertEqual(ai["source"], "own")
        self.assertIsNone(ai["narrative"])
        self.assertIn("未生成解读", ai["message"])
        self.assertNotIn("本地规则", ai["message"])
        self.assertNotIn("已降级", ai["message"])
        self.assertNotIn(SECRET_KEY, json.dumps(j, ensure_ascii=False))
        # 错误文案是安全文案（不透传异常细节）
        self.assertNotIn("Traceback", json.dumps(j, ensure_ascii=False))
        # 再次失败：attempts 在旧基础上累加（2 + 2）
        exc2 = ai_core.AIError("http_500")
        exc2.attempted = True
        exc2.attempts = 2
        with mock.patch.object(ai_core, "invoke_model",
                               side_effect=self._fake_invoke(raises=exc2)):
            j = self._ok(self._interpret({"module": "qimen", "artifact_id": rec["id"]}))
        self.assertEqual(j["ai"]["attempts"], 4)

    def test_local_fallback_when_not_attempted_quota_and_model_error(self):
        rec = self._liuyao_record()
        self._configure(enabled=("liuyao",))
        # 限额/限流：未发起调用 → R16 为 failed + narrative=None
        exc = ai_core.AIError("quota_exceeded")
        with mock.patch.object(ai_core, "invoke_model",
                               side_effect=self._fake_invoke(raises=exc)):
            j = self._ok(self._interpret({"module": "liuyao", "artifact_id": rec["id"]}))
        self.assertEqual(j["ai_status"], "failed")
        self.assertEqual(j["ai"]["fallback_reason"], "quota_exceeded")
        self.assertEqual(j["ai"]["attempts"], 0)
        self.assertIsNone(j["ai"]["narrative"])
        self.assertIn("未生成解读", j["ai"]["message"])
        self.assertNotIn("本地规则", j["ai"]["message"])
        self.assertNotIn("Traceback", json.dumps(j, ensure_ascii=False))
        # 普通异常 → model_error，不泄露异常文本 → failed（attempted=False）
        with mock.patch.object(ai_core, "invoke_model",
                               side_effect=self._fake_invoke(
                                   raises=RuntimeError("secret-detail-xyz"))):
            j = self._ok(self._interpret({"module": "liuyao", "artifact_id": rec["id"]}))
        self.assertEqual(j["ai_status"], "failed")
        self.assertEqual(j["ai"]["fallback_reason"], "model_error")
        self.assertNotIn("secret-detail-xyz", json.dumps(j, ensure_ascii=False))
        self.assertEqual(j["ai"]["attempts"], 0)
        self.assertIsNone(j["ai"]["narrative"])

    def test_data_unavailable_maps_to_409_without_model(self):
        rec = self._qimen_record()
        self._configure(enabled=("plan",))
        with mock.patch.object(board, "CACHE", {"data": None, "at": 0, "ranges": {}}), \
                mock.patch.object(ai_core, "invoke_model") as inv:
            self._err(self._interpret({"module": "plan",
                                       "target": {"adv": ADV, "ad_id": PLAN_ID}}),
                      409, "data_unavailable")
        inv.assert_not_called()
        self.assertEqual(self._history()["total"], 1, "诊断失败不应留下半成品记录")

    def test_hide_balance_for_sub_plan_and_account(self):
        j = self._ok(self._interpret({"module": "plan",
                                      "target": {"adv": ADV, "ad_id": PLAN_ID}},
                                     cookie=self.sub))
        art = j["record"]["artifact"]
        self.assertIs(art["display"]["restricted"], False)
        self.assertNotIn("12600", json.dumps(art, ensure_ascii=False))
        # 打开隐藏余额
        conf = board._conf()
        for u in conf["users"]:
            if u["uid"] == self.sub_uid:
                u["hide_balance"] = True
        board._save_conf(conf)
        j = self._ok(self._interpret({"module": "account", "target": {"adv": ADV}},
                                     cookie=self.sub))
        art = j["record"]["artifact"]
        self.assertIs(art["display"]["restricted"], True)
        self.assertNotIn("12600", json.dumps(art, ensure_ascii=False))
        self.assertEqual(j["record"]["subject"], {"adv": ADV})

    def test_shared_credentials_for_sub_after_share(self):
        self._configure(enabled=("plan",), key=SECRET_KEY)
        # 子账号只是打开自己的模块（不配 key），先验证未共享的降级
        self._ok(self._settings_post({"notice_ack_version": NOTICE,
                                      "modules": _modules(("plan",))},
                                     cookie=self.sub))
        # 未共享：子账号 plan → failed，reason=not_configured，不调用模型
        with mock.patch.object(ai_core, "invoke_model") as inv:
            j = self._ok(self._interpret({"module": "plan",
                                          "target": {"adv": ADV, "ad_id": PLAN_ID}},
                                         cookie=self.sub))
        inv.assert_not_called()
        self.assertEqual(j["ai_status"], "failed")
        self.assertEqual(j["ai"]["fallback_reason"], "not_configured")
        self.assertIsNone(j["ai"]["source"])
        self.assertIsNone(j["ai"]["narrative"])
        rec0 = j["record"]["id"]
        # 共享允许但没有配置主账号 key 的场景不在此重复；直接打开共享
        self._ok(self._post("/api/ai/share", {"uid": self.sub_uid, "allow": True},
                            cookie=self.primary))
        calls = []
        with mock.patch.object(ai_core, "invoke_model",
                               side_effect=self._fake_invoke(calls=calls)):
            j = self._ok(self._interpret({"module": "plan",
                                          "target": {"adv": ADV, "ad_id": PLAN_ID}},
                                         cookie=self.sub))
        self.assertEqual(j["ai_status"], "ok")
        ai = j["ai"]
        self.assertEqual(ai["status"], "ok")
        self.assertEqual(ai["source"], "shared")
        self.assertEqual(ai["narrative"]["source"], "ai_validated")
        self.assertEqual(ai["attempts"], 1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["uid"], self.sub_uid, "记账/调用归属当前身份")
        self.assertEqual(calls[0]["source_uid"], "primary", "共享时用主账号凭据")
        self.assertEqual(calls[0]["config"].get("api_key"), SECRET_KEY)
        self.assertNotIn(SECRET_KEY, json.dumps(j, ensure_ascii=False))
        # 记录归子账号，主账号看不到
        rec_id = j["record"]["id"]
        self.assertEqual(ai_core.get_record(self.sub_uid, rec_id)["uid"], self.sub_uid)
        self.assertIsNone(ai_core.get_record("primary", rec_id))
        self.assertEqual([x["id"] for x in self._history(cookie=self.sub)["records"]],
                         [rec_id, rec0])
        self.assertEqual(self._history()["total"], 0)
        # 子账号设置仍是共享来源、无 key
        sj = self._settings_get(self.sub)["settings"]
        self.assertEqual(sj["source"], "shared")
        self.assertIs(sj["has_key"], False)
        self.assertNotIn(SECRET_KEY, json.dumps(sj, ensure_ascii=False))

    def test_share_allowed_but_primary_unconfigured(self):
        # 只开共享（子账号自己没配置、主账号也没配置）→ primary_ai_not_configured
        self._ok(self._post("/api/ai/share", {"uid": self.sub_uid, "allow": True},
                            cookie=self.primary))
        self._ok(self._settings_post({"notice_ack_version": NOTICE,
                                      "modules": _modules(("plan",))},
                                     cookie=self.sub))
        with mock.patch.object(ai_core, "invoke_model") as inv:
            j = self._ok(self._interpret({"module": "plan",
                                          "target": {"adv": ADV, "ad_id": PLAN_ID}},
                                         cookie=self.sub))
        inv.assert_not_called()
        self.assertEqual(j["ai_status"], "failed")
        self.assertEqual(j["ai"]["fallback_reason"], "primary_ai_not_configured")
        self.assertIsNone(j["ai"]["source"])
        self.assertIsNone(j["ai"]["narrative"])

    def test_model_failure_is_failed_and_no_local_narrative_generator(self):
        rec = self._liuyao_record()
        self._configure(enabled=("liuyao",))
        exc = ai_core.AIError("http_500")
        exc.attempted = True
        # R16：生产模块不再提供本地叙事生成器；模型失败直接 failed + narrative=None。
        self.assertFalse(hasattr(ai_diagnose, "local_narrative"))
        self.assertNotIn("local_narrative", ai_diagnose.__all__)
        with mock.patch.object(ai_core, "invoke_model", side_effect=exc):
            j = self._ok(self._interpret({"module": "liuyao", "artifact_id": rec["id"]}))
        self.assertEqual(j["ai_status"], "failed")
        self.assertIsNone(j["ai"]["narrative"])
        self.assertIn("未生成解读", j["ai"]["message"])
        self.assertNotIn("本地规则", j["ai"]["message"])
        self.assertNotIn("已降级", j["ai"]["message"])
        self.assertNotIn("local narrative must not run", json.dumps(j, ensure_ascii=False))

    def test_own_first_request_uses_16384_without_polluting_settings(self):
        rec = self._qimen_record()
        self._configure(enabled=("qimen",))
        self.assertEqual(
            self._settings_get(self.primary)["settings"]["max_output_tokens"], 2048)
        calls = []
        with mock.patch.object(ai_core, "invoke_model",
                               side_effect=self._fake_invoke(calls=calls)):
            j = self._ok(self._interpret({"module": "qimen", "artifact_id": rec["id"]}))
        self.assertEqual(j["ai_status"], "ok")
        self.assertEqual(len(calls), 1)
        # 自有 Key：首次 interpret 请求即用 16384，不再先发 2048 等截断
        self.assertEqual(calls[0]["config"]["max_output_tokens"], 16384)
        self.assertEqual(calls[0]["config"]["timeout_sec"], 120)
        self.assertEqual(calls[0]["config"]["api_key"], SECRET_KEY)
        self.assertEqual(j["ai"]["attempts"], 1)
        self.assertEqual(j["ai"]["usage"], {"prompt_tokens": 11, "completion_tokens": 22,
                                            "total_tokens": 33})
        # 只改本次请求的配置副本：已保存设置仍是 2048，响应/记录不含 Key
        self.assertEqual(
            self._settings_get(self.primary)["settings"]["max_output_tokens"], 2048)
        self.assertNotIn(SECRET_KEY, json.dumps(j, ensure_ascii=False))

    def test_truncated_retries_once_then_ok(self):
        rec = self._qimen_record()
        self._configure(enabled=("qimen",))
        good_text = _good_text_for("primary", "qimen")
        calls = []

        def fake(uid, source_uid, module, cfg, messages):
            calls.append({"uid": uid, "source_uid": source_uid, "module": module,
                          "config": cfg, "messages": messages})
            if len(calls) == 1:
                exc = ai_core.AIError("truncated")
                exc.attempted = True
                exc.latency_ms = 200
                exc.usage = {"prompt_tokens": 100, "completion_tokens": 0,
                             "total_tokens": 100, "estimated": True}
                raise exc
            return {"text": good_text, "attempts": 1, "latency_ms": 321,
                    "usage": {"prompt_tokens": 11, "completion_tokens": 22,
                              "total_tokens": 33}}

        with mock.patch.object(ai_core, "invoke_model", side_effect=fake):
            j = self._ok(self._interpret({"module": "qimen", "artifact_id": rec["id"]}))
        ai = j["ai"]
        self.assertEqual(j["ai_status"], "ok", ai.get("message"))
        self.assertEqual(ai["status"], "ok")
        self.assertIsNone(ai["fallback_reason"])
        self.assertEqual(ai["narrative"]["source"], "ai_validated")
        # 截断只自动重试一次：两次都用 16384
        self.assertEqual(len(calls), 2)
        self.assertEqual([c["config"]["max_output_tokens"] for c in calls], [16384, 16384])
        self.assertEqual(calls[0]["config"]["api_key"], SECRET_KEY)
        # attempts 累计真实调用次数；两次调用的耗时/usage 都留痕（第一次失败的也计入）
        self.assertEqual(ai["attempts"], 2)
        self.assertEqual(ai["latency_ms"], 521)
        self.assertEqual(ai["usage"], {"prompt_tokens": 111, "completion_tokens": 22,
                                       "total_tokens": 133, "estimated": True})
        self.assertNotIn(SECRET_KEY, json.dumps(j, ensure_ascii=False))
        # 再次解读：attempts 在旧基础上继续累计
        calls2 = []
        with mock.patch.object(ai_core, "invoke_model",
                               side_effect=self._fake_invoke(calls=calls2)):
            j2 = self._ok(self._interpret({"module": "qimen", "artifact_id": rec["id"]}))
        self.assertEqual(j2["ai_status"], "ok")
        self.assertEqual(j2["ai"]["attempts"], 3)
        self.assertEqual(len(calls2), 1)

    def test_truncated_twice_fails_with_accurate_message(self):
        rec = self._liuyao_record()
        self._configure(enabled=("liuyao",))
        calls = []

        def fake(uid, source_uid, module, cfg, messages):
            calls.append(cfg)
            # 真实链路 _chat_once 会带 attempted=True；这里故意不带，验证按 truncated 语义仍算真实调用
            exc = ai_core.AIError("truncated")
            exc.latency_ms = 150
            exc.usage = {"prompt_tokens": 60, "completion_tokens": 0,
                         "total_tokens": 60, "estimated": True}
            raise exc

        with mock.patch.object(ai_core, "invoke_model", side_effect=fake):
            j = self._ok(self._interpret({"module": "liuyao", "artifact_id": rec["id"]}))
        ai = j["ai"]
        self.assertEqual(j["ai_status"], "failed")
        self.assertEqual(ai["status"], "failed")
        self.assertEqual(ai["fallback_reason"], "truncated")
        self.assertEqual(ai["attempts"], 2)
        # 两次仍截断 → 停止，不进入第三次；不循环
        self.assertEqual(len(calls), 2)
        self.assertEqual([c["max_output_tokens"] for c in calls], [16384, 16384])
        self.assertEqual(ai["latency_ms"], 300)
        self.assertEqual(ai["usage"], {"prompt_tokens": 120, "completion_tokens": 0,
                                       "total_tokens": 120, "estimated": True})
        self.assertIs(ai["validated"], False)
        # R16：截断失败不再给本地规则摘要；文案明确未生成解读并请重试
        self.assertIsNone(ai["narrative"])
        self.assertIn("没有完整返回", ai["message"])
        self.assertIn("未生成解读", ai["message"])
        self.assertNotIn("本地规则", ai["message"])
        self.assertNotIn("已降级", ai["message"])
        self.assertNotIn("4096", ai["message"])
        self.assertNotIn("Traceback", json.dumps(j, ensure_ascii=False))

    def test_non_truncated_model_errors_not_retried(self):
        self._configure(enabled=("qimen",))
        # 无输出（bad_response）/超时/限流/鉴权/上游错误都不应自动重试
        for i, code in enumerate(("timeout", "rate_limited", "http_401", "http_500",
                                  "bad_response")):
            rec = self._qimen_record(question="不重试-%d" % i)
            calls = []
            exc = ai_core.AIError(code)
            exc.attempted = True
            exc.latency_ms = 100
            exc.usage = {"prompt_tokens": 10, "completion_tokens": 0,
                         "total_tokens": 10, "estimated": True}
            with mock.patch.object(ai_core, "invoke_model",
                                   side_effect=self._fake_invoke(calls=calls, raises=exc)):
                j = self._ok(self._interpret({"module": "qimen",
                                              "artifact_id": rec["id"]}))
            self.assertEqual(j["ai_status"], "failed", code)
            self.assertEqual(j["ai"]["fallback_reason"], code)
            self.assertEqual(len(calls), 1, "%s 不应自动重试" % code)
            self.assertEqual(j["ai"]["attempts"], 1, code)
            self.assertNotIn("已自动重试一次", j["ai"]["message"])

    def test_rejected_output_not_retried(self):
        rec = self._liuyao_record()
        self._configure(enabled=("liuyao",))
        calls = []
        with mock.patch.object(ai_core, "invoke_model",
                               side_effect=self._fake_invoke(calls=calls, text="not-json")):
            j = self._ok(self._interpret({"module": "liuyao", "artifact_id": rec["id"]}))
        self.assertEqual(j["ai_status"], "rejected")
        self.assertEqual(j["ai"]["fallback_reason"], "invalid_json")
        self.assertEqual(len(calls), 1)
        self.assertEqual(j["ai"]["attempts"], 1)

    def test_shared_truncated_retry_keeps_first_config_and_forces_16384(self):
        self._configure(enabled=("plan",), key=SECRET_KEY)
        self._ok(self._settings_post({"notice_ack_version": NOTICE,
                                      "modules": _modules(("plan",))},
                                     cookie=self.sub))
        # 共享前先以子账号身份建一条 plan 记录（未共享 → failed），供 fake 生成合法文本
        rec0 = self._ok(self._interpret({"module": "plan",
                                         "target": {"adv": ADV, "ad_id": PLAN_ID}},
                                        cookie=self.sub))
        self.assertEqual(rec0["ai_status"], "failed")
        self._ok(self._post("/api/ai/share", {"uid": self.sub_uid, "allow": True},
                            cookie=self.primary))
        calls = []

        def fake(uid, source_uid, module, cfg, messages):
            calls.append({"uid": uid, "source_uid": source_uid, "module": module,
                          "config": cfg, "messages": messages})
            if len(calls) == 1:
                exc = ai_core.AIError("truncated")
                exc.attempted = True
                exc.latency_ms = 120
                exc.usage = {"prompt_tokens": 50, "completion_tokens": 0,
                             "total_tokens": 50, "estimated": True}
                raise exc
            return {"text": _good_text_for(uid, module), "attempts": 1,
                    "latency_ms": 210,
                    "usage": {"prompt_tokens": 11, "completion_tokens": 22,
                              "total_tokens": 33}}

        with mock.patch.object(ai_core, "invoke_model", side_effect=fake):
            j = self._ok(self._interpret({"module": "plan",
                                          "target": {"adv": ADV, "ad_id": PLAN_ID}},
                                         cookie=self.sub))
        self.assertEqual(j["ai_status"], "ok", j["ai"].get("message"))
        ai = j["ai"]
        self.assertEqual(ai["source"], "shared")
        self.assertEqual(ai["attempts"], 2)
        self.assertEqual(len(calls), 2)
        # 共享首次沿用主账号已保存的 2048；仅重试时强制 16384，且第一次请求的配置不被后续改写
        self.assertEqual([c["config"]["max_output_tokens"] for c in calls], [2048, 16384])
        self.assertEqual([c["uid"] for c in calls], [self.sub_uid, self.sub_uid])
        self.assertEqual([c["source_uid"] for c in calls], ["primary", "primary"])
        self.assertEqual(calls[0]["config"]["api_key"], SECRET_KEY)
        self.assertEqual(ai["latency_ms"], 330)
        self.assertEqual(ai["usage"], {"prompt_tokens": 61, "completion_tokens": 22,
                                       "total_tokens": 83, "estimated": True})
        self.assertNotIn(SECRET_KEY, json.dumps(j, ensure_ascii=False))

    def test_retry_blocked_by_quota_is_failed_and_keeps_first_attempt(self):
        rec = self._liuyao_record()
        self._configure(enabled=("liuyao",))
        calls = []

        def fake(uid, source_uid, module, cfg, messages):
            calls.append(cfg)
            if len(calls) == 1:
                exc = ai_core.AIError("truncated")
                exc.attempted = True
                exc.latency_ms = 180
                exc.usage = {"prompt_tokens": 40, "completion_tokens": 0,
                             "total_tokens": 40, "estimated": True}
                raise exc
            # 模拟第一次截断调用已占满共享额度：重试前配额检查拦截，未真正出站
            raise ai_core.AIError("quota_exceeded")

        with mock.patch.object(ai_core, "invoke_model", side_effect=fake):
            j = self._ok(self._interpret({"module": "liuyao", "artifact_id": rec["id"]}))
        ai = j["ai"]
        self.assertEqual(j["ai_status"], "failed")
        self.assertEqual(ai["fallback_reason"], "quota_exceeded")
        # 第一次已经真实出站并截断：不能因为重试被限额拦下就退回 local_fallback/attempts=0
        self.assertEqual(ai["attempts"], 1)
        self.assertEqual(len(calls), 2)
        self.assertEqual(ai["latency_ms"], 180)
        self.assertEqual(ai["usage"]["total_tokens"], 40)
        self.assertIn("上限", ai["message"])


# --------------------------------------------------------------------------- #
# 七、历史列表 / 详情 / card / scope 回收 / 删除
# --------------------------------------------------------------------------- #
class HistoryTest(_HttpBase):
    def setUp(self):
        super().setUp()
        self.q1 = self._qimen_record(question="主一奇门")
        self.l1 = self._liuyao_record(question="主一六爻")
        self.s1 = self._qimen_record(cookie=self.sub, question="子一奇门")

    def test_list_isolation_and_filters(self):
        p = self._history()
        self.assertEqual({x["id"] for x in p["records"]}, {self.q1["id"], self.l1["id"]})
        self.assertEqual(p["total"], 2)
        s = self._history(cookie=self.sub)
        self.assertEqual([x["id"] for x in s["records"]], [self.s1["id"]])
        self.assertEqual(s["total"], 1)
        # kind 过滤
        self.assertEqual([x["id"] for x in self._history(query="?kind=qimen")["records"]],
                         [self.q1["id"]])
        self.assertEqual([x["id"] for x in self._history(query="?kind=liuyao")["records"]],
                         [self.l1["id"]])
        self.assertEqual(self._history(query="?kind=plan")["total"], 0)
        self.assertEqual(self._history(query="?kind=all")["total"], 2)
        self.assertEqual(self._history(query="?kind=")["total"], 2)
        self._err(self._get("/api/ai/history?kind=bogus", cookie=self.primary),
                  400, "bad_request")
        # 摘要不含 artifact / uid / 完整问题之外的敏感内容
        row = [x for x in p["records"] if x["id"] == self.q1["id"]][0]
        self.assertNotIn("artifact", row)
        self.assertNotIn("uid", row)
        self.assertEqual(row["kind"], "qimen")
        self.assertEqual(row["question"], "主一奇门")
        self.assertEqual(row["ai_status"], "off")
        self.assertTrue(row["title"])
        # 子账号 scope 之外看不到 → 通过 uid 不能越权
        self.assertEqual(self._history(cookie=self.sub, query="?kind=liuyao")["total"], 0)

    def test_pagination(self):
        all_ids = {x["id"] for x in self._history()["records"]}
        seen = []
        # 2 条记录按 limit=1 翻页
        r1 = self._history(query="?limit=1&offset=0")
        self.assertEqual(len(r1["records"]), 1)
        self.assertIs(r1["has_more"], True)
        self.assertEqual(r1["total"], 2)
        self.assertEqual(r1["limit"], 1)
        self.assertEqual(r1["offset"], 0)
        r2 = self._history(query="?limit=1&offset=1")
        self.assertEqual(len(r2["records"]), 1)
        self.assertIs(r2["has_more"], False)
        seen = [r1["records"][0]["id"], r2["records"][0]["id"]]
        self.assertEqual(set(seen), all_ids)
        # offset 超出
        r3 = self._history(query="?offset=99")
        self.assertEqual(r3["records"], [])
        self.assertIs(r3["has_more"], False)
        self.assertEqual(r3["total"], 2)
        # limit 上限 100 / 越界或非法 → 400
        self.assertEqual(len(self._history(query="?limit=100")["records"]), 2)
        for q in ("?limit=0", "?limit=101", "?limit=abc", "?limit=-1", "?limit=1.5",
                  "?offset=-1", "?offset=xyz"):
            self._err(self._get("/api/ai/history" + q, cookie=self.primary),
                      400, "bad_request")
        # 子账号翻页
        sr = self._history(cookie=self.sub, query="?limit=1&offset=0")
        self.assertEqual(len(sr["records"]), 1)
        self.assertIs(sr["has_more"], False)

    def test_detail_and_card_scope(self):
        r = self._ok(self._get("/api/ai/history/" + self.q1["id"], cookie=self.primary))
        rec = r["record"]
        self.assertEqual(rec["id"], self.q1["id"])
        self.assertEqual(rec["artifact"]["kind"], "qimen")
        self.assertNotIn("uid", rec)
        self.assertEqual(r["ai_status"], "off")
        # 子账号不能读主账号记录（即使知道 id）
        self._err(self._get("/api/ai/history/" + self.q1["id"], cookie=self.sub),
                  404, "not_found")
        self._err(self._get("/api/ai/history/" + self.q1["id"] + "/card",
                            cookie=self.sub), 404, "not_found")
        # 主账号不能读子账号记录
        self._err(self._get("/api/ai/history/" + self.s1["id"], cookie=self.primary),
                  404, "not_found")
        # 非法/不存在 id
        for rid in ("abc", "0" * 24, "a" * 25, "..%2F..%2Fetc"):
            self._err(self._get("/api/ai/history/" + rid, cookie=self.primary),
                      404, "not_found")
        # card 结构
        card = self._ok(self._get("/api/ai/history/" + self.q1["id"] + "/card",
                                  cookie=self.primary))["card"]
        self.assertEqual(card["record_id"], self.q1["id"])
        self.assertEqual(card["kind"], "qimen")
        self.assertEqual(card["title"], rec["artifact"]["display"]["title"])
        self.assertEqual(card["display"], rec["artifact"]["display"])
        self.assertTrue(card["evidence"])
        self.assertIs(card["narrative"], None)
        self.assertTrue(card["disclaimer"])
        self.assertNotIn("uid", card)

    def test_scope_revoked_placeholder_and_detail_hidden(self):
        # 奇门/六爻 subject 不含 adv，不受账户 scope 影响；plan/account 记录受 scope 约束
        acc_id = self._ok(self._interpret({"module": "account", "target": {"adv": ADV}},
                                          cookie=self.sub))["record"]["id"]
        before = self._history(cookie=self.sub)
        self.assertEqual(before["total"], 2)
        conf = board._conf()
        for u in conf["users"]:
            if u["uid"] == self.sub_uid:
                u["scope"] = [OTHER_ADV]
        board._save_conf(conf)
        after = self._history(cookie=self.sub)
        self.assertEqual(after["total"], before["total"])
        revoked = [r for r in after["records"] if r.get("scope_revoked")]
        self.assertEqual([r["id"] for r in revoked], [acc_id])
        row = revoked[0]
        self.assertNotIn("question", row)
        self.assertNotIn("title", row)
        self.assertNotIn("subject", row)
        self.assertIn("id", row)
        self.assertIn("created_at", row)
        self.assertIn("kind", row)
        self.assertNotIn("12600", json.dumps(after, ensure_ascii=False))
        # 奇门记录保留（无 adv 可回收）
        kept = [r for r in after["records"] if not r.get("scope_revoked")]
        self.assertEqual([r["id"] for r in kept], [self.s1["id"]])
        self.assertEqual(kept[0]["question"], "子一奇门")
        # 被回收的详情 / card / 删除 一律 404
        for path in ("/api/ai/history/" + acc_id,
                     "/api/ai/history/" + acc_id + "/card"):
            self._err(self._get(path, cookie=self.sub), 404, "not_found")
        self._err(self._post("/api/ai/history/delete", {"ids": [acc_id]},
                             cookie=self.sub), 404, "not_found")
        # scope 恢复后又可见
        conf = board._conf()
        for u in conf["users"]:
            if u["uid"] == self.sub_uid:
                u["scope"] = [ADV]
        board._save_conf(conf)
        restored = self._history(cookie=self.sub)
        self.assertIn(acc_id, [r["id"] for r in restored["records"]])
        self.assertNotIn("scope_revoked", json.dumps(restored, ensure_ascii=False))
        # 主账号自己的记录不受子账号 scope 变动影响
        self.assertEqual(self._history()["total"], 2)

    def test_delete_flow_and_validation(self):
        r = self._ok(self._post("/api/ai/history/delete", {"ids": [self.q1["id"]]},
                                cookie=self.primary))
        self.assertEqual(r, {"ok": True, "deleted": 1})
        self.assertEqual([x["id"] for x in self._history()["records"]], [self.l1["id"]])
        self._err(self._get("/api/ai/history/" + self.q1["id"], cookie=self.primary),
                  404, "not_found")
        # 校验
        for body, st, code in (
            ({}, 400, "bad_request"),
            ({"ids": []}, 400, "bad_request"),
            ({"ids": "x"}, 400, "bad_request"),
            ({"ids": ["0" * 24] * 101}, 400, "bad_request"),
            ({"ids": [123]}, 400, "bad_id"),
            ({"ids": ["not-an-id"]}, 400, "bad_id"),
            ({"ids": [self.l1["id"], self.l1["id"]]}, 400, "bad_request"),
            ({"ids": [self.l1["id"], "0" * 24]}, 404, "not_found"),
            ({"ids": [self.l1["id"], self.s1["id"]]}, 404, "not_found"),  # 跨身份
            ({"ids": [self.l1["id"]], "extra": 1}, 400, "unexpected_field"),
        ):
            self._err(self._post("/api/ai/history/delete", body, cookie=self.primary),
                      st, code)
        # 失败的删除是 all-or-none：l1 仍在
        self.assertEqual([x["id"] for x in self._history()["records"]], [self.l1["id"]])
        # 包含已删除 id → 404 not_found，且 all-or-none：同批的 l1 不得被删
        self._err(self._post("/api/ai/history/delete",
                             {"ids": [self.l1["id"], self.q1["id"]]},
                             cookie=self.primary), 404, "not_found")
        self.assertEqual([x["id"] for x in self._history()["records"]], [self.l1["id"]])
        # 单独删除 l1 后历史为空
        self._ok(self._post("/api/ai/history/delete", {"ids": [self.l1["id"]]},
                            cookie=self.primary))
        self.assertEqual(self._history()["total"], 0)

    def test_delete_own_and_duplicate_ids(self):
        # 子账号删除自己的记录
        r = self._ok(self._post("/api/ai/history/delete", {"ids": [self.s1["id"]]},
                                cookie=self.sub))
        self.assertEqual(r["deleted"], 1)
        self.assertEqual(self._history(cookie=self.sub)["total"], 0)
        # 主账号两条一起删
        r = self._ok(self._post("/api/ai/history/delete",
                                {"ids": [self.q1["id"], self.l1["id"]]},
                                cookie=self.primary))
        self.assertEqual(r["deleted"], 2)
        self.assertEqual(self._history()["total"], 0)
        self.assertEqual(ai_core.list_records("primary"), [])
        self.assertEqual(ai_core.list_records(self.sub_uid), [])


# --------------------------------------------------------------------------- #
# 八、真实链路冒烟（真实规则引擎 + 真实诊断 + 真实校验；仅 mock 模型调用）
# --------------------------------------------------------------------------- #
class RealFlowTest(_HttpBase):
    def test_liuyao_full_flow_from_cast_to_validated_narrative(self):
        lines = self._ok(self._post("/api/divination/liuyao/cast", {"count": 6},
                                    cookie=self.primary))["lines"]
        rec = self._ok(self._post("/api/divination/liuyao", {
            "question": "今天适合上新品吗？", "method": "auto", "lines": lines,
        }, cookie=self.primary))["record"]
        self.assertEqual(rec["ai_status"], "off")
        # 模块关闭 → off
        off = self._ok(self._interpret({"module": "liuyao",
                                        "artifact_id": rec["id"]}))
        self.assertEqual(off["ai_status"], "off")
        # 开模块 + key → ok
        self._configure(enabled=("liuyao",), key=SECRET_KEY)
        calls = []
        with mock.patch.object(ai_core, "invoke_model",
                               side_effect=self._fake_invoke(calls=calls)):
            j = self._ok(self._interpret({"module": "liuyao",
                                          "artifact_id": rec["id"]}))
        self.assertEqual(j["ai_status"], "ok")
        self.assertEqual(j["ai"]["narrative"]["source"], "ai_validated")
        self.assertIs(j["ai"]["validated"], True)
        self.assertEqual(j["ai"]["source"], "own")
        self.assertEqual(j["ai"]["attempts"], 1)
        self.assertEqual(len(calls), 1)
        self.assertGreaterEqual(len(calls[0]["messages"]), 2)
        # 提示词/结果中都不应出现真实 key
        self.assertNotIn(SECRET_KEY, json.dumps(calls[0]["messages"], ensure_ascii=False))
        self.assertNotIn(SECRET_KEY, json.dumps(j, ensure_ascii=False))
        # 历史 → 详情/card 保留 ok 状态与 narrative
        row = self._history(query="?kind=liuyao")["records"][0]
        self.assertEqual(row["ai_status"], "ok")
        card = self._ok(self._get("/api/ai/history/" + rec["id"] + "/card",
                                  cookie=self.primary))["card"]
        self.assertEqual(card["ai_status"], "ok")
        self.assertEqual(card["narrative"]["source"], "ai_validated")
        self.assertTrue(card["narrative"]["summary"])
        self.assertNotIn("uid", card)
        self.assertNotIn("raw_text", json.dumps(card, ensure_ascii=False))

    def test_qimen_full_flow_from_create_to_validated_narrative(self):
        rec = self._qimen_record(question="今天财运如何")
        self.assertEqual(rec["ai_status"], "off")
        self._configure(enabled=("qimen",), key=SECRET_KEY)
        with mock.patch.object(ai_core, "invoke_model",
                               side_effect=self._fake_invoke()):
            j = self._ok(self._interpret({"module": "qimen", "artifact_id": rec["id"]}))
        self.assertEqual(j["ai_status"], "ok", j.get("ai", {}).get("message"))
        self.assertEqual(j["ai"]["narrative"]["source"], "ai_validated")
        self.assertEqual(j["ai"]["source"], "own")
        self.assertEqual(j["record"]["kind"], "qimen")
        self.assertEqual(j["record"]["artifact"]["canonical"]["palaces"][0]["name"], "坎")

    def test_plan_and_account_real_diagnose_ok_flow(self):
        self._configure(enabled=("plan", "account"), key=SECRET_KEY)
        for module, target in (("plan", {"adv": ADV, "ad_id": PLAN_ID}),
                               ("account", {"adv": ADV})):
            calls = []
            with mock.patch.object(ai_core, "invoke_model",
                                   side_effect=self._fake_invoke(calls=calls)):
                j = self._ok(self._interpret({"module": module, "target": target}))
            self.assertEqual(j["ai_status"], "ok", module)
            self.assertEqual(j["ai"]["narrative"]["source"], "ai_validated")
            self.assertEqual(j["ai"]["source"], "own")
            self.assertEqual(len(calls), 1)
            art = j["record"]["artifact"]
            self.assertEqual(art["kind"], module)
            self.assertIs(art["display"]["restricted"], False)
            # 诊断数据来自临时 CACHE 夹具；只给“当前计划/当前账户”标签，不泄露名称
            blob = json.dumps(art, ensure_ascii=False)
            self.assertIn("当前计划" if module == "plan" else "当前账户", blob)
            self.assertNotIn("机密计划Alpha", blob)
            self.assertNotIn("机密账户Gamma", blob)
            self.assertNotIn(SECRET_KEY, json.dumps(j, ensure_ascii=False))
            self.assertNotIn("raw_text", json.dumps(j, ensure_ascii=False))

    def test_real_diagnose_errors_map_to_404(self):
        # 不存在的计划 → 真实 ai_diagnose 抛 not_found → 404，不建记录
        self._configure(enabled=("plan",), key=SECRET_KEY)
        with mock.patch.object(ai_core, "invoke_model") as inv:
            self._err(self._interpret({"module": "plan", "target": {
                "adv": ADV, "ad_id": "9000000000000002"}}), 404, "not_found")
        inv.assert_not_called()
        self.assertEqual(self._history()["total"], 0)

    def test_empty_question_and_long_question_handled(self):
        # 空问题：规则引擎接受与否按真实实现；这里确认不是 500
        r = self._post("/api/divination/qimen", {"question": ""}, cookie=self.primary)
        self.assertIn(r.status, (200, 400), r.text[:200])
        r = self._post("/api/divination/liuyao", {"question": "问" * 500},
                       cookie=self.primary)
        self.assertIn(r.status, (200, 400), r.text[:200])


if __name__ == "__main__":
    unittest.main(verbosity=2)
