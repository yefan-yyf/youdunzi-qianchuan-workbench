#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""飞书双向指令：事件接收 → 指令解析 → 执行 → 回复

设计要点（踩过的坑都写在这）：
1. 飞书要求 3 秒内返回 200，否则重推。所以收到事件先回 200，真正处理放后台线程。
2. 同一个 event_id 会因超时被重推多次，必须按 event_id 去重，否则会重复建计划。
3. 事件可加密（Encrypt Key）也可明文。两种都要支持，解不开时不要 500，否则飞书会一直重试。
4. 写操作一律先出预览，用户回「确认」才执行；禁止一句话直接改预算/建计划。
5. 只认白名单 open_id（本人），别人给机器人发消息一律不理，防止群里被乱指挥。

指令：
  帮助
  状态
  户
  计划 <账户> [关键词]
  授权 <账户> <昵称> <抖音号> <合作码> [| 下一条 ...]
  建计划 <账户> <商品ID> <ROI> <预算> <昵称1,昵称2>
  暂停 <账户> <编号或名字...>
  开启 <账户> <编号或名字...>
  改预算 <账户> <金额> <编号或名字...>
  确认 / 取消
"""
import base64
import hashlib
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (HERE, "/opt/qc_monitor/qc"):
    if os.path.isdir(_p) and _p not in sys.path:
        sys.path.insert(0, _p)

BASE = "https://open.feishu.cn/open-apis"
CFG_PATH = os.environ.get("QC_FEISHU_CFG") or "/opt/qc_monitor/config/feishu.json"
SEEN_PATH = os.path.join(HERE, "feishu_seen.json")
PEND_PATH = os.path.join(HERE, "feishu_pending.json")
CMD_LOG = os.path.join(HERE, "feishu_cmd_log.jsonl")
PEND_TTL = 900          # 待确认操作 15 分钟过期
DEMO_PATH = os.path.join(HERE, "feishu_demo.json")
DEMO_TTL = 86400        # 演示模式 24 小时自动过期，免得忘了关
SEEN_MAX = 400

_LOCK = threading.Lock()
_TOK = {"v": None, "exp": 0}


# ---------------- 基础 ----------------
def _http(url, payload=None, token=None, method=None):
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if token:
        headers["Authorization"] = "Bearer " + token
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        return json.loads(urllib.request.urlopen(req, timeout=30).read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return {"code": -e.code, "msg": e.read().decode("utf-8", "ignore")[:300]}
    except Exception as e:
        return {"code": -1, "msg": str(e)[:200]}


def cfg():
    with open(CFG_PATH, encoding="utf-8") as f:
        return json.load(f)


def token():
    if _TOK["v"] and time.time() < _TOK["exp"] - 120:
        return _TOK["v"]
    c = cfg()
    r = _http(BASE + "/auth/v3/tenant_access_token/internal",
              {"app_id": c["app_id"], "app_secret": c["app_secret"]})
    tok = r.get("tenant_access_token")
    if not tok:
        raise RuntimeError("换 token 失败 code=%s msg=%s" % (r.get("code"), r.get("msg")))
    _TOK["v"] = tok
    _TOK["exp"] = time.time() + int(r.get("expire") or 7200)
    return tok


def send(chat_id, text, open_id=""):
    rid, kind = (chat_id, "chat_id") if chat_id else (open_id, "open_id")
    url = BASE + "/im/v1/messages?receive_id_type=" + kind
    body = {"receive_id": rid, "msg_type": "text",
            "content": json.dumps({"text": text}, ensure_ascii=False)}
    r = _http(url, body, token())
    if r.get("code") != 0:
        r2 = _http(url, body, token())
        if r2.get("code") == 0:
            return r2
        return r
    return r


class _CardReply(str):
    """回复文本的 str 子类，额外带一张卡片；发送层优先发卡、失败再发文本。

    做成 str 子类是为了兼容：run_command 的历史调用方、打包脚本里的
    字符串处理、以及「卡片发送失败回退文本」都不需要改。
    """

    def __new__(cls, text, card=None):
        obj = super().__new__(cls, text)
        obj.card = card
        return obj


def _card_mod():
    """延迟导入 feishu_card；部署包没带该文件时返回 None（回退纯文本）。"""
    try:
        import feishu_card
        return feishu_card
    except Exception:
        return None


def _send_reply(chat_id, reply, open_id=""):
    """发回复：reply 带 card 就先发卡片，失败/无卡片时发纯文本。"""
    card = getattr(reply, "card", None)
    if card:
        fc = _card_mod()
        if fc:
            try:
                r = fc.send_card(chat_id, card, open_id)
                if isinstance(r, dict) and r.get("code") == 0:
                    return r
                _log({"kind": "card_fail", "error": str(r)[:200]})
            except Exception as e:
                _log({"kind": "card_fail", "error": str(e)[:200]})
    if reply:
        return send(chat_id, str(reply), open_id)
    return None


def _set_confirm(chat_id, action, desc):
    """写操作：落 pending，并返回带「确认/取消」按钮的卡片回复。

    卡片模块缺失或构造失败时返回纯文本 desc，pending 照旧生效，
    所以用户仍可回「确认」执行（兼容老路径）。
    """
    card = None
    fc = _card_mod()
    if fc:
        try:
            action["tok"] = fc.new_tok()
            action["chat"] = chat_id
            card = fc.build_confirm_card(desc, action)
        except Exception as e:
            _log({"kind": "card_build_fail", "error": str(e)[:200]})
            card = None
    set_pending(chat_id, action, desc)
    return _CardReply(desc, card) if card else desc


def _load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _save_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, path)


def _log(row):
    row = dict(row, ts=time.strftime("%Y-%m-%d %H:%M:%S"))
    try:
        with open(CMD_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception:
        pass


# ---------------- 事件入口 ----------------
def _decrypt(encrypt_key, blob):
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    key = hashlib.sha256(encrypt_key.encode("utf-8")).digest()
    raw = base64.b64decode(blob)
    iv, data = raw[:16], raw[16:]
    dec = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    out = dec.update(data) + dec.finalize()
    pad = out[-1]
    if 0 < pad <= 16:
        out = out[:-pad]
    return json.loads(out.decode("utf-8"))


def handle_event(raw):
    """返回 (http_status, dict)。必须极快返回。"""
    try:
        body = json.loads(raw.decode("utf-8") or "{}")
    except Exception:
        return 200, {"code": 0}

    c = cfg()
    if "encrypt" in body:
        ek = (c.get("encrypt_key") or "").strip()
        if not ek:
            _log({"kind": "event", "error": "收到加密事件但本地没配 encrypt_key"})
            return 200, {"code": 0}
        try:
            body = _decrypt(ek, body["encrypt"])
        except Exception as e:
            _log({"kind": "event", "error": "解密失败 %s" % e})
            return 200, {"code": 0}

    # 1) 配置回调地址时的校验
    if body.get("type") == "url_verification":
        if not vt_check(c, body.get("token")):
            _log({"kind": "verify", "error": "verify_token 不匹配"})
            return 403, {"code": 403}
        return 200, {"challenge": body.get("challenge")}

    # 2) 事件推送（v2 schema）
    header = body.get("header") or {}
    et = header.get("event_type") or ""
    eid = header.get("event_id") or ""
    if vt_check(c, header.get("token")):
        pass
    else:
        _log({"kind": "event", "error": "token 不匹配", "event_id": eid})
        return 200, {"code": 0}

    if et != "im.message.receive_v1":
        # v3.8.0 菜单/卡片事件交给 feishu_menu.to_command；模块不存在就静默吞掉。
        # 用 ImportError 包住是为了兼容没带 feishu_menu.py 的部署包。
        if eid and not _mark_seen(eid):
            return 200, {"code": 0}
        try:
            import feishu_menu
        except ImportError:
            return 200, {"code": 0}
        try:
            # 传整个 body：to_command 自己会找 header.event_type/event.event_key，
            # 只传 event 会丢掉 v2 的 header 事件类型。
            cmd = feishu_menu.to_command(body)
        except Exception as e:
            _log({"kind": "menu", "error": str(e)[:200]})
            return 200, {"code": 0}
        if cmd:
            threading.Thread(target=_process_menu, args=(body, cmd),
                             daemon=True).start()
        return 200, {"code": 0}

    if eid and not _mark_seen(eid):
        return 200, {"code": 0}      # 重复推送，直接吞掉

    threading.Thread(target=_process, args=(body,), daemon=True).start()
    return 200, {"code": 0}


def vt_check(c, got):
    """校验 verify_token：未配置时保持旧行为放行（兼容旧部署）；
    配置后 token 缺失或错误一律拒绝，不能因缺失而绕过。"""
    vt = (c.get("verify_token") or "").strip()
    if not vt:
        return True
    return isinstance(got, str) and got == vt


def _mark_seen(eid):
    with _LOCK:
        seen = _load_json(SEEN_PATH, [])
        if eid in seen:
            return False
        seen.append(eid)
        _save_json(SEEN_PATH, seen[-SEEN_MAX:])
        return True


def _process(body):
    try:
        ev = body.get("event") or {}
        msg = ev.get("message") or {}
        sender = ev.get("sender") or {}
        if (sender.get("sender_type") or "") == "app":
            return
        if (msg.get("message_type") or "") != "text":
            chat = msg.get("chat_id") or ""
            send(chat, "现在只认文字指令，发「帮助」看看能做什么。",
                 (sender.get("sender_id") or {}).get("open_id", ""))
            return

        open_id = (sender.get("sender_id") or {}).get("open_id", "")
        chat_id = msg.get("chat_id") or ""
        if not _allowed(open_id):
            _log({"kind": "deny", "open_id": open_id})
            send(chat_id, "这个机器人只对指定账号开放。", open_id)
            return

        try:
            text = (json.loads(msg.get("content") or "{}") or {}).get("text") or ""
        except Exception:
            text = ""
        text = re.sub(r"@_user_\d+", " ", text).strip()
        if not text:
            return

        reply = run_command(text, chat_id, open_id)
        if reply:
            _send_reply(chat_id, reply, open_id)
    except Exception as e:
        _log({"kind": "error", "error": str(e)[:300]})
        try:
            send((body.get("event") or {}).get("message", {}).get("chat_id", ""),
                 "指令执行出错了：%s" % str(e)[:150])
        except Exception:
            pass


def _process_menu(body, cmd):
    """处理菜单/卡片事件：to_command 已翻译成文字指令，这里鉴权后执行并回复。

    event 形状兼容 v2 菜单事件（operator.open_id / context.open_chat_id）和
    老的自定义菜单事件（open_id / open_chat_id 直接在 event 上）。
    """
    try:
        ev = body.get("event") or {}
        op = ev.get("operator") or {}
        open_id = (op.get("open_id")
                   or (op.get("operator_id") or {}).get("open_id")
                   or ev.get("open_id") or "")
        chat_id = (ev.get("chat_id")
                   or (ev.get("context") or {}).get("open_chat_id")
                   or ev.get("open_chat_id") or "")
        if not open_id or not _allowed(open_id):
            _log({"kind": "deny_menu", "open_id": open_id})
            return
        reply = run_command(cmd, chat_id, open_id)
        if reply:
            _send_reply(chat_id, reply, open_id)
    except Exception as e:
        _log({"kind": "menu_error", "error": str(e)[:300]})


def _allowed(open_id):
    c = cfg()
    allow = [c.get("open_id") or ""] + list(c.get("allow_open_ids") or [])
    allow = [x for x in allow if x]
    return open_id in allow


# ---------------- 指令分发 ----------------
def run_command(text, chat_id, open_id=""):
    t = text.strip()
    low = t.lower()
    parts = re.split(r"[\s\u3000]+", t)
    head = parts[0]

    # ── 演示模式开关：进出演示都先于一切指令判断 ──
    if low in ("演示", "demo", "演示模式"):
        if not set_demo(chat_id, True, open_id=open_id):
            return "无法开启演示模式：缺少用户或会话标识。"
        return DEMO_HELLO
    if low in ("退出演示", "退出demo", "结束演示", "exit demo"):
        set_demo(chat_id, False, open_id=open_id)
        return "已退出演示模式，恢复真实数据。"
    if is_demo(chat_id, open_id=open_id):
        return demo_reply(t, low, head, chat_id)

    if low in ("help", "帮助", "指令", "?", "？", "菜单"):
        return HELP
    if low in ("status", "状态", "看板", "数据"):
        return cmd_status()
    if low in ("户", "账户", "账号", "accounts"):
        return cmd_accounts()
    if head in ("计划", "plan", "计划列表"):
        return cmd_plans(parts[1:])
    if head in ("授权", "auth"):
        return cmd_auth(t, chat_id)
    if head in ("建计划", "新建计划", "create"):
        return cmd_create(t, chat_id)
    if head in ("暂停", "pause", "开启", "enable"):
        act = "pause" if head in ("暂停", "pause") else "enable"
        return cmd_adjust(t, act, chat_id)
    if head in ("改预算", "budget"):
        return cmd_adjust(t, "budget", chat_id)
    if head in ("改ROI", "改roi", "roi", "改出价", "出价"):
        return cmd_roi(t, chat_id)
    if head in ("挂素材", "加素材", "素材", "video"):
        return cmd_video(t, chat_id)
    if head in ("删素材", "移除素材", "unvideo", "unmount"):
        return cmd_unvideo(t, chat_id)
    if head in ("素材库", "视频库", "lib"):
        return cmd_aweme_lib(t)
    if head in ("刷新计划", "刷新", "refresh"):
        return cmd_refresh(parts[1:])
    if low in ("确认", "y", "yes", "ok", "执行", "确定"):
        return do_confirm(chat_id)
    if low in ("取消", "n", "no", "算了"):
        clear_pending(chat_id)
        return "已取消，什么都没做。"
    return "没看懂「%s」。\n发「帮助」看指令清单。" % t[:30]


DEMO_HELLO = """🎭 已进入演示模式

接下来我只用**脱敏的账户名和虚构数据**回复你，方便对外展示：
　演示账户1 / 演示账户2 …　达人01 / 达人02 …
发「状态」「户」「计划」看效果；写操作（授权/建计划/改计划）会拒绝执行。
发「退出演示」回到真实模式。"""


DEMO_HELLO = """🎭 已进入演示模式

接下来我只用**脱敏的账户名和虚构数据**回复你，方便对外展示：
　演示账户1 / 演示账户2 …　达人01 / 达人02 …
查数据、授权、建计划、改计划……所有指令都能照常发，我按真实流程回你
（预览 → 确认），只是全程用假数据、不碰真实账户。
发「退出演示」回到真实模式。"""


# 演示用的假计划库（每个账户几条，编号都是明显占位符）
DEMO_PLANS = {
    "1": [("12-02_达人01_新素材", "123456", "✅", 2.6, 38000, 1842),
          ("12-02_达人02_新素材", "300002", "✅", 3.0, 50000, 2205),
          ("12-01_达人03_直播", "131457", "⏸", 1.8, 20000, 0)],
    "2": [("12-02_达人04_新素材", "246810", "✅", 2.2, 30000, 956),
          ("11-30_达人05_返场", "112233", "✅", 1.9, 25000, 1210)],
    "3": [("12-02_达人06_新素材", "334455", "✅", 1.5, 20000, 668),
          ("12-01_达人07_直播", "556677", "⛔", 1.2, 15000, 412)],
    "4": [("12-02_达人08_新素材", "667788", "✅", 2.8, 40000, 1133),
          ("12-02_达人09_新素材", "778899", "✅", 3.1, 35000, 921)],
    "5": [("12-01_达人10_新素材", "990011", "⏸", 1.6, 18000, 0)],
}


def _demo_acct(tok):
    """演示账户名 → 序号（1~5）。也认「账户1」「1」这种简写。"""
    m = re.search(r"(?:演示账户|账户)?([1-5])$", (tok or "").strip())
    return m.group(1) if m else None


def _demo_plan_rows(key):
    return [{"ad_id": x[1], "name": x[0], "opt": x[2], "roi": x[3],
             "budget": x[4], "cost": x[5]} for x in DEMO_PLANS.get(key, [])]


def demo_reply(t, low, head, chat_id):
    """演示模式：查数据给脱敏假数据；写操作走「预览→确认→假成功」，全程不碰真实接口。"""
    # ── 帮助 ──
    if low in ("help", "帮助", "指令", "?", "？", "菜单", "改计划", "调整计划"):
        return (DEMO_HELLO + "\n\n"
                "【查数据】状态 / 户 / 计划 演示账户1 / 计划 演示账户1 300001\n"
                "【授权】授权 演示账户1 达人01 13800000001 13900000002\n"
                "【建计划】建计划 演示账户1 3800000000000000001 1.9 2000 达人01\n"
                "【改计划】暂停 演示账户1 300001 ｜ 开启 演示账户1 300001\n"
                "　　　　　改预算 演示账户1 2500 300001 ｜ 改ROI 演示账户1 1.9 300001\n"
                "【素材】挂素材 演示账户1 300001 7709000000000000001 ｜ 删素材 演示账户1 300001\n"
                "　　　　素材库 演示账户1 达人01 ｜ 刷新计划 演示账户1\n"
                "写操作都会先给预览，回「确认」执行（假数据），回「取消」放弃。\n"
                "退出演示：退出演示")

    # ── 查数据 ──
    if low in ("status", "状态", "看板", "数据"):
        rows = [
            ("演示账户1", 2.31, 3820.5, 8835.0, "✅", 12600),
            ("演示账户2", 1.86, 2145.0, 3990.0, "✅", 8300),
            ("演示账户3", 1.42, 1560.8, 2216.0, "⛔", 4200),
            ("演示账户4", 2.05, 1233.6, 2529.0, "✅", 6100),
            ("演示账户5", 1.68, 502.1, 843.0, "—", 2100),
        ]
        lines = ["🎭 演示模式 · 今日 " + time.strftime("%m-%d %H:%M") + "（虚构数据）"]
        tc = tg = 0.0
        for name, roi, cost, gmv, flag, bal in rows:
            tc += cost; tg += gmv
            lines.append("%s  ROI %.2f  消耗 %s  成交 %s %s  余额 %d" % (
                name, roi, _fmt(cost), _fmt(gmv), flag, bal))
        lines.append("—" * 14)
        lines.append("合计  ROI %.2f  消耗 %s  成交 %s" % (tg / tc, _fmt(tc), _fmt(tg)))
        return "\n".join(lines)
    if low in ("户", "账户", "账号", "accounts"):
        return "🎭 可用账户（演示）：\n演示账户1　演示账户2　演示账户3　演示账户4　演示账户5"

    # ── 计划列表 / 单条详情（也认裸的「演示账户N」）──
    plan_tok = None
    if head in ("计划", "plan", "计划列表"):
        plan_tok = t.split(None, 1)[1] if " " in t.strip() else ""
    elif re.fullmatch(r"演示账户[1-5]", t.strip()):
        plan_tok = t.strip()
    if plan_tok is not None:
        rest = plan_tok.strip().split() if plan_tok.strip() else []
        key = _demo_acct(rest[0]) if rest else "1"
        if not key:
            return "🎭 演示里只有 演示账户1 ~ 演示账户5。发「户」看清单。"
        rows = _demo_plan_rows(key)
        if not rows:
            return "🎭 演示账户%s 暂无计划（虚构）。" % key
        # 单条详情
        if len(rest) >= 2:
            hit = [p for p in rows if p["ad_id"].endswith(rest[1]) or rest[1] in p["name"]]
            if not hit:
                return "🎭 没匹配到计划：%s" % rest[1]
            p = hit[0]
            return ("🎭 演示账户%s · 计划 %s %s（虚构）\n"
                    "状态 %s　ROI目标 %.1f　日预算 %s\n"
                    "今日：消耗 %s　成交 %s　ROI %.2f\n"
                    "（演示数据）") % (key, p["ad_id"], p["name"], p["opt"], p["roi"],
                                     _fmt(p["budget"], 0), _fmt(p["cost"]),
                                     _fmt(p["cost"] * p["roi"]), p["roi"])
        lines = ["🎭 演示账户%s · 计划（虚构）" % key]
        for p in rows:
            lines.append("%s　%s　%s  预算%s  ROI目标%.1f  今日消耗%s" % (
                p["name"], p["ad_id"], p["opt"], _fmt(p["budget"], 0), p["roi"], _fmt(p["cost"])))
        lines.append("（编号为末 6 位，发「计划 演示账户%s %s」看单条）" % (key, rows[0]["ad_id"]))
        return "\n".join(lines)

    # ── 授权（预览 → 确认 → 假成功）──
    if head in ("授权", "auth"):
        rest = re.sub(r"^(授权|auth)\s*", "", t, flags=re.I).strip()
        parts = re.split(r"[\s\u3000]+", rest, maxsplit=1) if rest else []
        key = _demo_acct(parts[0]) if parts else None
        if not key:
            return "用法（演示）：授权 演示账户1 达人01 13800000001 13900000002"
        body = parts[1] if len(parts) > 1 else ""
        items = []
        for seg in re.split(r"[|｜;；\n]+", body):
            seg = seg.strip()
            if not seg:
                continue
            f = re.split(r"[\s,，、\u3000]+", seg)
            if len(f) < 2:
                return "格式不对：%s（演示里也要「昵称 抖音号 合作码」或「抖音号 合作码」）" % seg
            if len(f) == 2:
                items.append({"name": "达人%02d" % (len(items) + 1), "show_id": f[0], "code": f[1]})
            else:
                items.append({"name": f[0], "show_id": f[1], "code": f[2]})
        if not items:
            return "没解析到达人信息（演示）。格式同真实：授权 演示账户1 达人01 13800000001 13900000002"
        desc = "🎭 授权（演示）· 账户：演示账户%s\n" % key
        for it in items:
            desc += "· %s　抖音号 %s　合作码 %s\n" % (it["name"], it["show_id"], it["code"])
        desc += ("\n共 %d 个达人。一次提交连做两步：① 抖音号授权 ② 全域·商品投放授权申请。\n"
                 "回复「确认」提交（假数据，不碰真实账户）。" % len(items))
        set_pending(chat_id, {"kind": "demo", "sub": "auth", "key": key, "items": items}, desc)
        return desc

    # ── 建计划 ──
    if head in ("建计划", "新建计划", "create"):
        rest = re.sub(r"^(建计划|新建计划|create)\s*", "", t, flags=re.I).strip()
        parts = re.split(r"[\s\u3000]+", rest)
        key = _demo_acct(parts[0]) if parts else None
        if not key or len(parts) < 5:
            return ("用法（演示）：建计划 演示账户1 <商品ID> <ROI> <预算> <昵称1,昵称2>\n"
                    "例：建计划 演示账户1 3800000000000000001 1.9 2000 达人01")
        try:
            roi = float(parts[2]); budget = int(float(parts[3]))
        except Exception:
            return "ROI / 预算 格式不对"
        names = [x for x in re.split(r"[,，、\s]+", " ".join(parts[4:])) if x and not x.startswith("后缀")]
        if not names:
            return "没给达人昵称"
        desc = "🎭 建计划（演示）· 账户：演示账户%s\n" % key
        for nm in names:
            desc += "· %s → %s_%s_新素材　ROI目标 %.1f　预算 %s\n" % (
                nm, time.strftime("%m-%d"), nm, roi, _fmt(budget, 0))
        desc += ("\n共 %d 条，建完即启用（假数据）。回复「确认」执行。" % len(names))
        set_pending(chat_id, {"kind": "demo", "sub": "create", "key": key,
                              "names": names, "roi": roi, "budget": budget}, desc)
        return desc

    # ── 改计划：暂停 / 开启 / 改预算 / 改ROI ──
    if head in ("暂停", "pause", "开启", "enable", "改预算", "budget",
                "改ROI", "改roi", "roi", "改出价", "出价"):
        if head in ("暂停", "pause"):
            sub, cmd = "pause", "暂停"
        elif head in ("开启", "enable"):
            sub, cmd = "enable", "开启"
        elif head in ("改预算", "budget"):
            sub, cmd = "budget", "改预算"
        else:
            sub, cmd = "roi", "改ROI"
        rest = re.sub(r"^(暂停|pause|开启|enable|改预算|budget|改ROI|改roi|roi|改出价|出价)\s*",
                      "", t, flags=re.I).strip()
        parts = re.split(r"[\s\u3000]+", rest)
        key = _demo_acct(parts[0]) if parts else None
        if not key or len(parts) < (3 if sub == "budget" else 2):
            return ("用法（演示）：\n"
                    "暂停/开启 演示账户1 <计划编号>\n"
                    "改预算 演示账户1 <预算> <计划编号>\n"
                    "改ROI 演示账户1 <值|+10%|-0.3> <计划编号>")
        rows = _demo_plan_rows(key)
        if sub == "budget":
            try:
                val = int(float(parts[1]))
            except Exception:
                return "预算格式不对"
            toks = parts[2:]
        elif sub == "roi":
            val = parts[1]
            toks = parts[2:]
        else:
            val = None
            toks = parts[1:]
        hit = []
        for tk in toks:
            hit += [p for p in rows if p["ad_id"].endswith(tk) or tk in p["name"]]
        if not hit:
            return "🎭 没匹配到计划：%s" % " ".join(toks)
        desc = "🎭 %s（演示）· 账户：演示账户%s\n" % (cmd, key)
        for p in hit:
            if sub == "pause":
                desc += "· %s %s　在投 → 已暂停\n" % (p["ad_id"], p["name"][:20])
            elif sub == "enable":
                desc += "· %s %s　已暂停 → 在投\n" % (p["ad_id"], p["name"][:20])
            elif sub == "budget":
                desc += "· %s %s　预算 %s → %s\n" % (p["ad_id"], p["name"][:20],
                                                     _fmt(p["budget"], 0), _fmt(val, 0))
            else:
                desc += "· %s %s　ROI目标 %.1f → %s\n" % (p["ad_id"], p["name"][:20], p["roi"], val)
        desc += "\n共 %d 条（假数据）。回复「确认」执行。" % len(hit)
        set_pending(chat_id, {"kind": "demo", "sub": sub, "key": key,
                              "ad_ids": [p["ad_id"] for p in hit], "val": val}, desc)
        return desc

    # ── 素材 ──
    if head in ("素材库", "视频库", "lib"):
        rest = re.sub(r"^(素材库|视频库|lib)\s*", "", t, flags=re.I).strip().split()
        key = _demo_acct(rest[0]) if rest else None
        if not key:
            return "用法（演示）：素材库 演示账户1 达人01"
        nm = rest[1] if len(rest) > 1 else "达人01"
        return ("🎭 %s 的主页视频（虚构）：\n"
                "  7709000000000000002  今天尝了新口味，太香了\n"
                "  7709000000000000003  三分钟快手早餐\n"
                "  LONG_ID  评论区问爆的配方\n"
                "用「挂素材 演示账户1 300001 <上面任一 id>」挂上（演示）。") % nm
    if head in ("挂素材", "加素材", "素材", "video"):
        rest = re.sub(r"^(挂素材|加素材|素材|video)\s*", "", t, flags=re.I).strip().split()
        key = _demo_acct(rest[0]) if rest else None
        if not key or len(rest) < 3:
            return "用法（演示）：挂素材 演示账户1 <计划编号> <视频id 或 链接>"
        rows = _demo_plan_rows(key)
        hit = [p for p in rows if p["ad_id"].endswith(rest[1]) or rest[1] in p["name"]]
        if not hit:
            return "🎭 没匹配到计划：%s" % rest[1]
        p = hit[0]
        vid = re.sub(r"\D", "", " ".join(rest[2:]))[-19:] or "7709000000000000001"
        desc = ("🎭 挂素材（演示）· 演示账户%s\n计划 %s %s\n挂上视频 %s\n"
                "回复「确认」执行（假数据）。") % (key, p["ad_id"], p["name"][:20], vid)
        set_pending(chat_id, {"kind": "demo", "sub": "video", "key": key,
                              "ad_id": p["ad_id"], "vid": vid}, desc)
        return desc
    if head in ("删素材", "移除素材", "unvideo", "unmount"):
        rest = re.sub(r"^(删素材|移除素材|unvideo|unmount)\s*", "", t, flags=re.I).strip().split()
        key = _demo_acct(rest[0]) if rest else None
        if not key or len(rest) < 2:
            return "用法（演示）：删素材 演示账户1 <计划编号> [视频id]"
        rows = _demo_plan_rows(key)
        hit = [p for p in rows if p["ad_id"].endswith(rest[1]) or rest[1] in p["name"]]
        if not hit:
            return "🎭 没匹配到计划：%s" % rest[1]
        p = hit[0]
        if len(rest) < 3:
            return ("🎭 计划 %s %s 现有素材 2 条（虚构）：\n"
                    "  7709000000000000002  今天尝了新口味，太香了\n"
                    "  7709000000000000003  三分钟快手早餐\n"
                    "要删哪条：删素材 %s %s <上面任一 id>") % (
                p["ad_id"], p["name"][:20], "演示账户" + key, p["ad_id"])
        vid = re.sub(r"\D", "", " ".join(rest[2:]))[-19:] or "7709000000000000002"
        desc = ("🗑 删素材（演示）· 演示账户%s\n计划 %s %s\n删视频 %s\n"
                "回复「确认」执行（假数据）。") % (key, p["ad_id"], p["name"][:20], vid)
        set_pending(chat_id, {"kind": "demo", "sub": "unvideo", "key": key,
                              "ad_id": p["ad_id"], "vid": vid}, desc)
        return desc
    if head in ("刷新计划", "刷新", "refresh"):
        rest = re.sub(r"^(刷新计划|刷新|refresh)\s*", "", t, flags=re.I).strip()
        key = _demo_acct(rest.split()[0]) if rest.split() else "1"
        return "🎭 已刷新演示账户%s 的计划快照（虚构，即时完成）。" % (key or "1")

    # ── 确认 / 取消：演示 pending 才给假执行，真实 pending 不动 ──
    if low in ("确认", "y", "yes", "ok", "执行", "确定"):
        p = get_pending(chat_id)
        if not p:
            return "没有待确认的操作（或已超过 15 分钟）。"
        act = p.get("action") or {}
        if act.get("kind") != "demo":
            return "🎭 演示模式：不执行真实操作。退出演示后回「确认」可继续，回「取消」放弃。"
        clear_pending(chat_id)
        sub = act.get("sub")
        if sub == "auth":
            n = len(act.get("items") or [])
            return "✅ 授权已提交（演示）共 %d 个达人，等达人在抖音端点同意。" % n
        if sub == "create":
            names = act.get("names") or []
            lines = ["✅ 建成 %d 条计划（演示）：" % len(names)]
            for i, nm in enumerate(names):
                lines.append("· %s_%s_新素材　ad_id 188344%06d（已启用）" % (
                    time.strftime("%m-%d"), nm, 400000 + i))
            return "\n".join(lines)
        if sub in ("pause", "enable"):
            return "✅ 已%s %d 条计划（演示）。" % ("暂停" if sub == "pause" else "开启",
                                                len(act.get("ad_ids") or []))
        if sub == "budget":
            return "✅ 已改预算 %d 条（演示），新预算 %s。" % (
                len(act.get("ad_ids") or []), _fmt(act.get("val"), 0))
        if sub == "roi":
            return "✅ 已改 ROI %d 条（演示），目标 %s。" % (
                len(act.get("ad_ids") or []), act.get("val"))
        if sub == "video":
            return "✅ 已挂素材（演示）：%s → 计划 %s。" % (act.get("vid"), act.get("ad_id"))
        if sub == "unvideo":
            return "✅ 已删素材（演示）：%s ← 计划 %s。" % (act.get("vid"), act.get("ad_id"))
        return "✅ 已执行（演示）。"
    if low in ("取消", "n", "no", "算了"):
        p = get_pending(chat_id)
        if p and (p.get("action") or {}).get("kind") == "demo":
            clear_pending(chat_id)
        return "已取消，什么都没做。"

    return ("🎭 演示模式没看懂「%s」。\n"
            "发「帮助」看完整清单（查数据 / 授权 / 建计划 / 改计划 / 素材都能演）。") % t[:24]


HELP = """🤖 油墩子千川投放助手 · 命令速查

【看】
状态            今日各户 ROI / 消耗 / 成交 / 余额（卡片，可点按钮）
户              可用账户名
计划 账户 [关键词]  计划列表（带末 6 位编号）
计划 账户 编号     单条详情（卡片：可以点按钮改）

【改】账户 + 计划编号或名字，都会先出确认卡
暂停 账户B 300001
开启 账户B 300001
改预算 账户B 2500 300001
改ROI 账户B 1.9 300001      绝对值
改ROI 账户B +10% 300001     涨 10%
改ROI 账户B -0.3 300001     降 0.3

【达人 / 素材】
授权 示例账户E 阿桃 13800000001 13900000002
建计划 账户B <商品ID> 1.9 2000 昵称1,昵称2
挂素材 示例账户E 300002 <抖音分享链接或整段分享文案>
素材库 示例账户E 睡嘻嘻

确认 / 取消      执行或放弃待确认操作
刷新计划 账户B   强制刷一遍（约 1 分钟）
帮助            本页

点卡片上的「暂停 / 改预算 / 改ROI」不用打字：先选项，再点确认。"""


def _fmt(x, n=0):
    try:
        v = float(x or 0)
    except Exception:
        v = 0.0
    return ("%%.%df" % n) % v


def _same_time_cmp(data):
    """昨日同一钟点的累计值，供「状态」卡做环比/进度。

    今日的 hourly 在 data.accounts[].hourly（该小时一段），昨日同款在
    qc/daily/<昨天>.json 的 accts[adv].hourly。取 0..当前小时 求和，
    与「今日至今」同口径比较；归档缺失返回 None（卡片就不显示环比）。
    """
    try:
        import board
        import datetime
        import json as _json
        import os as _os
        y = (datetime.date.today() - datetime.timedelta(days=1))
        fp = _os.path.join(board.ARCHIVE_DIR, y.strftime("%Y-%m-%d") + ".json")
        if not _os.path.isfile(fp):
            return None
        with open(fp, encoding="utf-8") as f:
            day = _json.load(f)
        h = datetime.datetime.now().hour
        accts = day.get("accts") or {}
        by_adv = {}
        tc = tg = tn = 0.0
        for adv, a in accts.items():
            hs = a.get("hourly") or []
            c = sum(float((x or {}).get("cost") or 0) for x in hs[:h + 1])
            g = sum(float((x or {}).get("gmv") or 0) for x in hs[:h + 1])
            n = sum(float((x or {}).get("net_gmv") or 0) for x in hs[:h + 1])
            by_adv[str(adv)] = {"cost": c, "gmv": g, "net_gmv": n}
            tc += c
            tg += g
            tn += n
        return {"date": y.strftime("%Y-%m-%d"), "hour": h,
                "cost": tc, "gmv": tg, "net_gmv": tn, "by_adv": by_adv}
    except Exception:
        return None


def cmd_status():
    try:
        import board
    except Exception as e:
        return "取数模块加载失败：%s" % e
    data, err = board.get_data()
    if not data:
        return "暂时取不到数据：%s" % (err or "未知原因")
    try:
        # 卡片要用的环比基数（昨日同一钟点）；纯本地归档，零接口成本
        data = dict(data)
        data["cmp"] = _same_time_cmp(data)
    except Exception:
        pass
    lines = ["📊 今日 · " + time.strftime("%m-%d %H:%M")]
    tot_c = tot_g = tot_n = 0.0
    for a in data.get("accounts") or []:
        tot_c += a["cost"]
        tot_g += a["gmv"]
        tot_n += (a.get("net_gmv") or 0.0)
        warn = a.get("warn")
        roi = a.get("roi") or 0.0
        nroi = a.get("net_roi") or 0.0
        flag = ""
        # v3.5.6：判定跟看板对齐，用【净成交 ROI】——警戒线本来就是净成交口径。
        # 早先用整体 ROI 判定，同一时刻飞书说「✅ 达标」看板说「⛔ 偏低」，用户会懵。
        if warn and a["cost"] > 0:
            flag = " ✅" if nroi >= warn else " ⛔"
        bal = a.get("bal")
        bal_s = ""
        if isinstance(bal, dict):
            v = bal.get("value")
            # v3.5.6：取不到日结时别写「余额 0」——凌晨日结还没生成，
            # 显示 0 会让人以为账户被清零，改成「—」并标日期。
            if v is None:
                bal_s = "  余额 —（日结未出）"
            else:
                bal_s = "  余额 %s" % _fmt(v, 0)
                if bal.get("date"):
                    bal_s += "（%s结）" % bal["date"]
        elif isinstance(bal, (int, float)):
            bal_s = "  余额 " + _fmt(bal, 0)
        # 用户 2026-12-08：状态只要净成交口径，整体 ROI / 成交不再展示
        roi_s = "净ROI %.2f" % nroi if a["cost"] > 0 else "净ROI —"
        lines.append("%s  %s  消耗 %s  净成交 %s%s%s" % (
            a["short"], roi_s, _fmt(a["cost"]),
            _fmt(a.get("net_gmv") if a.get("net_gmv") is not None else a["gmv"]),
            flag, bal_s))
        if a.get("err"):
            lines.append("　! %s" % str(a["err"])[:60])
    roi_all = (tot_g / tot_c) if tot_c else 0
    nroi_all = (tot_n / tot_c) if tot_c else 0
    lines.append("—" * 14)
    lines.append("合计  净ROI %.2f  消耗 %s  净成交 %s" % (
        nroi_all, _fmt(tot_c), _fmt(tot_n)))
    lines.append("口径：净成交=扣除退款后的成交；净ROI=净成交÷消耗")
    text = "\n".join(lines)
    fc = _card_mod()
    if fc:
        try:
            return _CardReply(text, fc.build_status_card(data))
        except Exception as e:
            _log({"kind": "card_build_fail", "error": str(e)[:200]})
    return text


def _accounts():
    try:
        import board
        return board._accounts()
    except Exception:
        return []


def cmd_accounts():
    rows = _accounts()
    if not rows:
        return "账户表加载失败"
    return "可用账户：\n" + "\n".join("· %s（%s）" % (r["short"], r["alias"]) for r in rows)


def _acct(name):
    rows = _accounts()
    n = (name or "").strip()
    if not n:
        return None
    for r in rows:
        if n == r["short"] or n == r["alias"]:
            return r
    for r in rows:
        if n in r["short"] or n in r["alias"]:
            return r
    return None


def _plans(adv, short):
    """读计划快照；快照太旧就先轻量刷新一次再返回。

    坑（v3.5.6）：这个快照由整点巡检（monitor_multi）写。但巡检只跑
    accounts.json 里 on=True 的账户 —— 被关掉的账户（比如「示例账户E」on=False）
    快照会一直停在关闭前那一刻，飞书里查「计划 示例账户E」看到的是两天前的名单，
    新建的计划压根查不到，预算/状态全是旧的。
    所以这里读之前先看 mtime：超过 90 分钟就调 ops.refresh_plans 轻量刷
    （只拉第 1 页 + 最后一页，约 3 秒，不吃限频），并且 20 分钟内不重复刷。
    """
    import ops
    p = os.path.join(ops.SNAP_DIR, "plans_%d.json" % adv)
    try:
        age = time.time() - os.path.getmtime(p)
    except Exception:
        age = 1e9
    if age > 90 * 60:
        try:
            ops.refresh_plans(adv, ttl=1800)
        except Exception as e:
            sys.stderr.write("[feishu] 刷新计划快照失败 %s：%s\n" % (adv, e))
    return ops.plans(adv, short)


def _snap_age(adv):
    """快照多久没更新了（秒）；读不到返回 None"""
    import ops
    p = os.path.join(ops.SNAP_DIR, "plans_%d.json" % adv)
    try:
        return time.time() - os.path.getmtime(p)
    except Exception:
        return None


def _patch_snapshot(adv, rows):
    """把刚建好的计划直接写进快照，建完立刻就能「暂停/改预算」"""
    import ops
    p = os.path.join(ops.SNAP_DIR, "plans_%d.json" % adv)
    try:
        d = json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {}
    except Exception:
        d = {}
    for it in rows:
        if it.get("ok") and it.get("ad_id"):
            d[str(it["ad_id"])] = {
                "name": it.get("plan_name"), "opt": "ENABLE",
                "roi": it.get("roi"), "budget": it.get("budget"),
            }
    try:
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)
        os.replace(tmp, p)
        return True
    except Exception:
        return False


def _plan_today(adv):
    """今日计划级实时数据：ad_id -> {cost, gmv, roi}

    只打一次报表接口（ad_id 维度），不碰计划列表接口，不会抢限频额度。
    """
    try:
        import datetime
        import board
        d0 = datetime.date.today().strftime("%Y-%m-%d 00:00:00")
        d1 = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        rows = None
        for i in range(2):                    # 400153 这类偶发参数错，重试一次就好
            try:
                rows = board._rep(adv, d0, d1, "STAT_TIME_GRANULARITY_DAILY", ["ad_id"])
                break
            except Exception as e:
                if i == 1:
                    raise
                sys.stderr.write("[plan_today] 重试一次：%s\n" % e)
                time.sleep(2)
        out = {}
        for r in rows:
            dim = (r.get("dimensions") or {}).get("ad_id") or {}
            ad = str(dim.get("ValueStr") or dim.get("Value") or "")
            if not ad:
                continue
            m = r.get("metrics") or {}

            def g(k):
                v = m.get(k)
                if isinstance(v, dict):
                    v = v.get("Value", v.get("ValueStr"))
                try:
                    return float(v or 0)
                except Exception:
                    return 0.0

            cost = g("stat_cost")
            gmv = g("total_pay_order_gmv_include_coupon_for_roi2")
            out[ad] = {"cost": cost, "gmv": gmv, "roi": (gmv / cost) if cost > 0 else 0.0}
        return out
    except Exception as e:
        sys.stderr.write("[plan_today] %s\n" % e)
        return None       # None=接口失败；{} = 拉到了但今天还没消耗（半夜常见）


def _bar(pct, n=10):
    pct = max(0.0, min(pct, 1.0))
    k = int(round(pct * n))
    return "█" * k + "░" * (n - k)


def _plan_detail(a, p):
    """单个计划详情：预算 / 今日消耗 / 成交 / ROI / 状态，够判断要不要调"""
    live_all = _plan_today(a["adv"])
    live = (live_all or {}).get(p["ad_id"]) or {}
    cost = float(live.get("cost") or 0.0)
    gmv = float(live.get("gmv") or 0.0)
    roi = (gmv / cost) if cost > 0 else 0.0
    budget = p.get("budget")
    try:
        budget = float(budget or 0)
    except Exception:
        budget = 0.0
    tgt = p.get("roi")
    opt = p.get("opt") or ""
    state = "投放中" if opt == "ENABLE" else ("已暂停" if opt == "DISABLE" else (opt or "—"))

    L = ["📌 %s · %s" % (a["short"], (p.get("raw") or p.get("name"))[:26]),
         "编号 %s　%s" % (p["ad_id"][-6:], state)]

    if tgt:
        if cost > 0:
            flag = "达标" if roi >= float(tgt) else "未达标"
            L.append("ROI 目标 %.2f　今日 %.2f（%s，差 %+.2f）" % (
                float(tgt), roi, flag, roi - float(tgt)))
        else:
            L.append("ROI 目标 %.2f　今日还没消耗" % float(tgt))
    else:
        L.append("ROI 目标 未设（非控成本计划）")

    if budget > 0:
        pct = cost / budget
        L.append("日预算 %s　今日消耗 %s　剩 %s" % (
            _fmt(budget, 0), _fmt(cost, 0), _fmt(max(0.0, budget - cost), 0)))
        L.append("[%s] %.0f%%" % (_bar(pct), pct * 100))
        if pct >= 1:
            L.append("🚨 已撞预算线，不加上限就不起量")
        elif pct >= 0.8:
            L.append("⏳ 到 80% 以上了，要不要加预算？")
    else:
        L.append("日预算 未设（不限 / 预算在平台侧）")

    if cost > 0:
        L.append("今日成交 %s　ROI %.2f" % (_fmt(gmv, 0), roi))
        if tgt:
            gap = roi - float(tgt)
            if gap >= 0:
                L.append("→ 高于目标 %.2f，可以维持；想放量就加预算" % gap)
            elif gap > -0.2:
                L.append("→ 差 %.2f，小幅低于目标，再观察一会儿" % abs(gap))
            else:
                L.append("→ 差 %.2f，明显不达标，考虑降价或改 ROI" % abs(gap))
    elif live_all is not None:
        L.append("今日还没消耗（截至 %s）" % time.strftime("%H:%M"))

    if live_all is None:
        L.append("")
        L.append("⚠️ 今日实时数据没拉回来（接口报错），以上只有快照值")

    L.append("")
    L.append("看名单：计划 %s　调 ROI：改ROI %s <值> %s" % (
        a["short"], a["short"], p["ad_id"][-6:]))
    if opt == "DISABLE":
        L.append("要重新开：开启 %s %s" % (a["short"], p["ad_id"][-6:]))
    text = "\n".join(L)
    fc = _card_mod()
    if fc:
        try:
            detail = {"acct": a["short"], "ad_id": p["ad_id"],
                      "name": p.get("raw") or p.get("name") or p["ad_id"],
                      "target": tgt, "roi": roi, "budget": budget,
                      "cost": cost, "gmv": gmv, "status": opt,
                      "live_ok": live_all is not None}
            return _CardReply(text, fc.build_plan_card(detail))
        except Exception as e:
            _log({"kind": "card_build_fail", "error": str(e)[:200]})
    return text


def cmd_plans(args):
    if not args:
        return "用法：计划 <账户> [关键词]　例：计划 账户B"
    cfg_a = _acct(args[0])
    if not cfg_a:
        return "没有这个账户：%s\n发「户」看可用账户" % args[0]
    kw = " ".join(args[1:]).strip()
    rows = _plans(cfg_a["adv"], cfg_a["short"])
    if kw:
        k = kw.lstrip("#").strip()
        rows = [p for p in rows
                if k in p["name"] or k in p["raw"] or k in p["ad_id"]
                or (len(k) >= 4 and p["ad_id"].endswith(k))]
    if len(rows) == 1:
        # 命中唯一一条 → 直接给详情，而不是丢个列表让用户再问一次
        return _plan_detail(cfg_a, rows[0])
    if not rows:
        return ("%s 没有匹配的计划。\n（快照由整点监控更新；飞书里新建的计划会立刻写入。"
                "想强制刷一遍发「刷新计划 %s」，约 1 分钟）" % (cfg_a["short"], cfg_a["short"]))
    rows.sort(key=lambda p: p["raw"], reverse=True)
    on = sum(1 for p in rows if p.get("opt") != "DISABLE")
    snap = ""
    try:
        import ops
        pth = os.path.join(ops.SNAP_DIR, "plans_%d.json" % cfg_a["adv"])
        if os.path.exists(pth):
            snap = "　快照 " + time.strftime("%m-%d %H:%M", time.localtime(os.path.getmtime(pth)))
    except Exception:
        pass

    live = _plan_today(cfg_a["adv"])
    live_ok = live is not None
    if live is None:
        live = {}
        head2 = "今日实时数据拉取失败，只显示快照"
    else:
        tc = sum(v["cost"] for v in live.values())
        tg = sum(v["gmv"] for v in live.values())
        if live:
            head2 = "今日 %s 消耗 %s｜成交 %s｜ROI %s" % (
                time.strftime("%H:%M"), _fmt(tc, 0), _fmt(tg, 0),
                ("%.2f" % (tg / tc)) if tc > 0 else "—")
            # 有量的排前面，看起来才有用
            rows.sort(key=lambda p: (-(live.get(p["ad_id"], {}).get("cost") or 0), p["raw"]))
        else:
            head2 = "今日还没有消耗（%s），先按快照列" % time.strftime("%m-%d %H:%M")

    out = ["📋 %s · 共 %d 条（在投 %d）%s" % (cfg_a["short"], len(rows), on, snap), head2]
    for p in rows[:25]:
        d = live.get(p["ad_id"]) or {}
        tail = ("　今 %s/ROI %.2f" % (_fmt(d["cost"], 0), d["roi"])) if d.get("cost", 0) >= 1 else ""
        out.append("%s  %s  ¥%s  %s%s" % (
            p["ad_id"][-6:], p["name"][:16],
            _fmt(p.get("budget"), 0), "在投" if p.get("opt") != "DISABLE" else "已停", tail))
    if len(rows) > 25:
        out.append("…还有 %d 条，加关键词缩小范围" % (len(rows) - 25))
    out.append("看单条详情：计划 %s <编号或关键词>" % cfg_a["short"])
    text = "\n".join(out)
    fc = _card_mod()
    if fc:
        try:
            card = fc.build_plan_list_card(
                cfg_a["short"], rows, live=live, live_ok=live_ok,
                snapshot_at=snap.replace("　快照 ", "").strip(),
                warn=cfg_a.get("warn"))
            return _CardReply(text, card)
        except Exception as e:
            _log({"kind": "card_build_fail", "error": str(e)[:200]})
    return text


# ---- 待确认 ----
def set_pending(chat_id, action, desc):
    with _LOCK:
        db = _load_json(PEND_PATH, {})
        db[chat_id] = {"ts": time.time(), "action": action, "desc": desc}
        _save_json(PEND_PATH, db)


def get_pending(chat_id):
    db = _load_json(PEND_PATH, {})
    p = db.get(chat_id)
    if not p:
        return None
    if time.time() - p.get("ts", 0) > PEND_TTL:
        clear_pending(chat_id)
        return None
    return p


def clear_pending(chat_id):
    with _LOCK:
        db = _load_json(PEND_PATH, {})
        if chat_id in db:
            db.pop(chat_id)
            _save_json(PEND_PATH, db)


# ---------------- 演示模式（脱敏假数据，按会话开关） ----------------
# 作用域：已鉴权的 open_id 优先（菜单事件通常没有 chat_id，只按 chat 存会让菜单
# 和手动消息各看各的键）；没有 open_id 的旧调用仍按 chat_id 兼容。空作用域一律
# 不读不写，旧版本遗留的空字符串 key 因此不会再让所有用户一起进演示。
# 旧版本按 chat_id 存的状态：已鉴权路径仅在 open:<id> 不存在且带了非空 chat_id
# 时，把该 chat 的有效旧状态一次性迁到 open:<id>（沿用旧 ts，不续期）。
_DEMO_OPEN_PREFIX = "open:"


def _demo_key(chat_id="", open_id=""):
    """演示状态存储 key：有 open_id 用用户作用域，否则回退 chat_id（兼容旧调用）。

    返回 "" 表示没有任何可用作用域，调用方不得读写空 key。
    """
    oid = (open_id or "").strip()
    if oid:
        return _DEMO_OPEN_PREFIX + oid
    return (chat_id or "").strip()


def _demo_live(p, now):
    """演示状态项是否仍在 24h TTL 内（ts 沿用旧值，不续期）。"""
    if not isinstance(p, dict):
        return False
    try:
        ts = float(p.get("ts") or 0)
    except (TypeError, ValueError):
        return False
    return now - ts <= DEMO_TTL


def is_demo(chat_id="", *, open_id=""):
    """该用户/会话是否在演示模式（脱敏假数据）。24 小时自动过期。

    open_id 由已鉴权调用方传入：只看用户作用域；若 open:<id> 尚不存在，但传入
    的非空 chat_id 有旧版按 chat 存且未过期的状态，则在锁内一次性迁到用户作用域
    （沿用旧 ts，只删这个 chat 的旧 key）。没有 chat_id 的事件（菜单）无法推导
    旧状态，仍只看 open key。空作用域/空字符串旧 key 一律不读不写；过期旧状态
    不迁移、不写文件，也不会复活。旧调用只传 chat_id 时按原 chat 作用域兼容。
    """
    oid = (open_id or "").strip()
    chat = (chat_id or "").strip()
    open_key = _DEMO_OPEN_PREFIX + oid if oid else ""
    key = open_key or chat
    if not key:
        return False
    now = time.time()
    db = _load_json(DEMO_PATH, {})
    p = db.get(key)
    if p:
        if not _demo_live(p, now):
            set_demo(chat_id, False, open_id=open_id)
            return False
        return True
    if key in db:
        # key 存在但内容不可用：按当前作用域视为非演示，不能用旧 chat 状态覆盖。
        return False
    if not open_key or not chat:
        return False

    # open:<id> 不存在，且调用带了真实 chat_id：尝试一次性迁移旧版 chat 状态。
    with _LOCK:
        db = _load_json(DEMO_PATH, {})
        now = time.time()
        if open_key in db:
            p = db.get(open_key)
            return bool(p) and _demo_live(p, now)
        legacy = db.get(chat)
        if not legacy or not _demo_live(legacy, now):
            # 无旧状态 / 旧状态已过期：正常走真实，不迁移也不写（过期不复活）。
            return False
        # 旧 ts 原样沿用，不延长 TTL；只删当前 chat 的旧 key，不动其他用户/群。
        db[open_key] = {"ts": legacy.get("ts")}
        db.pop(chat, None)
        _save_json(DEMO_PATH, db)

    return True


def set_demo(chat_id, on, *, open_id=""):
    """开关演示模式；有 open_id 按用户存，没有则按 chat_id 存（旧调用兼容）。

    无作用域时不做任何写入并返回 False；成功写入返回 True。旧版本遗留的
    空字符串 key 在任意一次写入时清掉（它不再被任何人读取）。open_id 作用域
    写入/退出时也清掉当前 chat 的旧 key，避免退出后又被旧状态迁回演示。
    """
    key = _demo_key(chat_id, open_id)
    if not key:
        return False
    oid = (open_id or "").strip()
    chat = (chat_id or "").strip()
    with _LOCK:
        db = _load_json(DEMO_PATH, {})
        db.pop("", None)
        if oid and chat and chat != key:
            db.pop(chat, None)
        if on:
            db[key] = {"ts": time.time()}
        else:
            db.pop(key, None)
        _save_json(DEMO_PATH, db)
    return True


def _resolve_plans(rows, tokens):
    """编号（ad_id 末 6 位）/ 完整 ad_id / 名字关键词 → 计划列表

    完整 ad_id（13 位以上）即使不在快照里也认——比如刚在后台建、快照还没更新。
    这时名字留空，执行后靠 ad/detail 回读补上。
    """
    hit, note = [], []
    for tok in tokens:
        tok = tok.strip()
        if not tok:
            continue
        if re.fullmatch(r"\d{13,}", tok):
            m = [p for p in rows if p["ad_id"] == tok]
            if not m:
                m = [{"ad_id": tok, "name": tok[-6:], "raw": tok, "opt": "",
                      "roi": None, "budget": None}]
        elif re.fullmatch(r"\d{1,12}", tok):
            m = [p for p in rows if p["ad_id"].endswith(tok)]
        else:
            m = [p for p in rows if tok in p["name"] or tok in p["raw"]]
        if not m:
            note.append("「%s」没找到" % tok)
        elif len(m) > 8:
            note.append("「%s」匹配 %d 条太多，说具体点" % (tok, len(m)))
        else:
            hit.extend(m)
    seen, out = set(), []
    for p in hit:
        if p["ad_id"] not in seen:
            seen.add(p["ad_id"])
            out.append(p)
    return out, note


def cmd_auth(text, chat_id):
    rest = re.sub(r"^(授权|auth)\s*", "", text, flags=re.I).strip()
    if not rest:
        return ("用法：授权 <账户> <昵称> <抖音号> <合作码>\n"
                "批量：授权 示例账户E 甲 123 456 | 乙 789 012")
    parts = re.split(r"[\s\u3000]+", rest, maxsplit=1)
    a = _acct(parts[0])
    if not a:
        return "没有这个账户：%s\n发「户」看可用账户" % parts[0]
    body = parts[1] if len(parts) > 1 else ""
    items = []
    for seg in re.split(r"[|｜;；\n]+", body):
        seg = seg.strip()
        if not seg:
            continue
        f = re.split(r"[\s,，、\u3000]+", seg)
        if len(f) < 3:
            return "格式不对：%s\n要「昵称 抖音号 合作码」三项" % seg
        items.append({"name": f[0], "show_id": f[1], "code": f[2]})
    if not items:
        return "没解析到达人信息，格式：授权 示例账户E 达人乙 13800000001 13900000002"

    desc = "账户：%s\n" % a["short"]
    for it in items:
        desc += "· %s　抖音号 %s　合作码 %s\n" % (it["name"], it["show_id"], it["code"])
    desc += ("\n共 %d 个达人。一次提交会连做两步：① 抖音号授权（180 天）② 全域·商品投放授权申请。\n"
             "发出即完成，之后等达人在抖音端点同意。\n回复「确认」提交。" % len(items))
    set_pending(chat_id, {"kind": "auth", "adv": a["adv"], "short": a["short"],
                          "items": items}, desc)
    return desc


def cmd_create(text, chat_id):
    rest = re.sub(r"^(建计划|新建计划|create)\s*", "", text, flags=re.I).strip()
    parts = re.split(r"[\s\u3000]+", rest)
    if len(parts) < 5:
        return ("用法：建计划 <账户> <商品ID> <ROI> <预算> <昵称1,昵称2> [后缀=xxx]\n"
                "例：建计划 账户B 3800000000000000001 1.9 2000 达人甲\n"
                "　　（默认后缀 _v1；不要后缀写 后缀=无，自定义写 后缀=_abc）")
    a = _acct(parts[0])
    if not a:
        return "没有这个账户：%s" % parts[0]
    try:
        product_id = re.sub(r"\D", "", parts[1])
        roi = float(parts[2])
        budget = int(float(parts[3]))
    except Exception:
        return "商品ID / ROI / 预算 格式不对"
    if not product_id or roi <= 0 or budget <= 0:
        return "商品ID / ROI / 预算 不合法"
    raw = " ".join(parts[4:])
    try:
        import acct as _acctcfg
        _sfx = _acctcfg.suffixes()
        suf = _sfx[0] if _sfx else "_v1"
    except Exception:
        suf = "_v1"
    m = re.search(r"(?:后缀|suffix)\s*[=：:]\s*(\S+)", raw, flags=re.I)
    if m:
        tok = m.group(1)
        raw = raw.replace(m.group(0), " ")
        if tok in ("无", "none", "no", "-", "0"):
            suf = ""
        else:
            suf = tok if tok[0] in "_-." else "_" + tok
    names = [x for x in re.split(r"[,，、\s]+", raw) if x]
    if not names:
        return "没给达人昵称"

    import ops
    aw, aerr = ops.awemes(a["adv"])
    if aerr:
        return "拉已授权达人失败：%s" % aerr
    # 建全域计划必须已完成第二步「全域投放授权」；只做了抖音号授权的号不能建，先排除
    aw = [x for x in aw if x.get("uni_auth")]
    picked, miss = [], []
    for n in names:
        exact = [x for x in aw if x["name"] == n]
        cand = exact or [x for x in aw if n in x["name"]]
        if not cand:
            miss.append(n)
        else:
            picked.append(cand[0])
    if miss:
        return "这些昵称在 %s 的已授权达人里没找到：%s\n（先「授权」再建计划）" % (
            a["short"], "、".join(miss))
    day = time.strftime("%m%d")
    items = [{"name": x["name"], "aweme_id": x["aweme_id"], "roi": roi, "budget": budget,
              "plan_name": "%s%s%s" % (day, x["name"], suf)} for x in picked]
    desc = "账户：%s\n商品：%s\nROI：%s　预算：%s 元/天\n" % (a["short"], product_id, roi, budget)
    for it in items:
        desc += "· %s → %s\n" % (it["name"], it["plan_name"])
    desc += "\n共 %d 条，回复「确认」创建。" % len(items)
    set_pending(chat_id, {"kind": "create", "adv": a["adv"], "short": a["short"],
                          "product_id": product_id, "items": items}, desc)
    return desc


def cmd_adjust(text, act, chat_id):
    head = {"pause": "暂停", "enable": "开启", "budget": "改预算"}[act]
    rest = re.sub(r"^(暂停|pause|开启|enable|改预算|budget)\s*", "", text, flags=re.I).strip()
    parts = re.split(r"[\s\u3000]+", rest)
    if len(parts) < 2:
        return "用法：%s <账户> %s<编号或名字>" % (
            head, "<金额> " if act == "budget" else "")
    a = _acct(parts[0])
    if not a:
        return "没有这个账户：%s" % parts[0]
    budget = None
    idx = 1
    if act == "budget":
        try:
            budget = int(float(parts[1]))
        except Exception:
            return "金额不对：%s" % parts[1]
        if budget <= 0:
            return "金额要大于 0"
        idx = 2
    toks = parts[idx:]
    if not toks:
        return "要指定计划：编号（ad_id 末 6 位）或名字关键词，先发「计划 %s」看列表" % a["short"]

    rows = _plans(a["adv"], a["short"])
    if not rows:
        return "%s 还没有计划快照，等下一轮整点刷新（每小时 :05）" % a["short"]
    hit, note = _resolve_plans(rows, toks)
    if not hit:
        return "没匹配到计划：%s" % ("；".join(note) or "参数为空")
    if len(hit) > 50:
        return "一次最多 50 条，现在匹配到 %d 条，缩小范围" % len(hit)

    desc = "%s · %s\n" % (a["short"], head + ("为 %d 元" % budget if budget else ""))
    for p in hit[:20]:
        desc += "· %s %s（现 ¥%s）\n" % (p["ad_id"][-6:], p["name"][:16], _fmt(p.get("budget"), 0))
    if len(hit) > 20:
        desc += "…共 %d 条\n" % len(hit)
    if note:
        desc += "⚠️ " + "；".join(note) + "\n"
    desc += "\n回复「确认」执行，回复「取消」放弃。"
    return _set_confirm(chat_id, {
        "kind": "adjust", "adv": a["adv"], "short": a["short"],
        "ad_ids": [p["ad_id"] for p in hit], "action": act, "budget": budget,
    }, desc)


def _roi_arg(tok):
    """解析 ROI 参数：1.9=绝对值 / +10%=-10% 涨跌幅 / +0.2 -0.3 加减"""
    s = (tok or "").strip().replace("％", "%").replace("＋", "+").replace("－", "-")
    try:
        if s.endswith("%"):
            return "pct", float(s[:-1])
        if s[:1] in ("+", "-"):
            return "delta", float(s)
        return "abs", float(s)
    except Exception:
        return None, None


def cmd_roi(text, chat_id):
    """改ROI <账户> <1.9 | +10% | -0.2> <计划...>"""
    rest = re.sub(r"^(改ROI|改roi|roi|改出价|出价)\s*", "", text, flags=re.I).strip()
    parts = re.split(r"[\s\u3000]+", rest)
    if len(parts) < 3:
        return ("用法：改ROI <账户> <目标> <计划……>\n"
                "目标写法：1.9=改成 1.9　+10%=涨 10%　-0.3=降 0.3\n"
                "例：改ROI 账户B +10% 达人甲\n"
                "一次最多 10 条（平台限制）")
    a = _acct(parts[0])
    if not a:
        return "没有这个账户：%s" % parts[0]
    mode, val = _roi_arg(parts[1])
    if mode is None:
        return "目标值看不懂：%s\n写 1.9 / +10%% / -0.3 这种" % parts[1]
    if mode == "abs" and val <= 0:
        return "ROI 目标要大于 0"

    rows = _plans(a["adv"], a["short"])
    if not rows:
        return "%s 还没有计划快照，等下一轮整点刷新（每小时 :05）" % a["short"]
    hit, note = _resolve_plans(rows, parts[2:])
    if not hit:
        return "没匹配到计划：%s" % ("；".join(note) or "参数为空")
    if len(hit) > 10:
        return "一次最多 10 条（平台限制），现在匹配到 %d 条，缩小范围" % len(hit)

    import ops
    lines, ok_ids, bad = [], [], []
    for p in hit:
        cur, err = ops.roi_now(a["adv"], p["ad_id"])
        if cur is None:
            bad.append("· %s %s　%s" % (p["ad_id"][-6:], p["name"][:14], err))
            continue
        tgt = ops.roi_target(cur, mode, val)
        if not (ops.ROI_MIN <= tgt <= ops.ROI_MAX):
            bad.append("· %s %s　%.2f → %.2f 超出范围" % (p["ad_id"][-6:], p["name"][:14], cur, tgt))
            continue
        pct = (tgt / cur - 1) * 100 if cur else 0
        mark = " ⚠️" if abs(pct) >= 50 else ""
        lines.append("· %s %s　%.2f → %.2f（%+.0f%%）%s" % (
            p["ad_id"][-6:], p["name"][:14], cur, tgt, pct, mark))
        ok_ids.append(int(p["ad_id"]))
    if not ok_ids:
        return "没有可改的计划：\n" + "\n".join(bad[:10])

    head = {"pct": "🎯 改 ROI · %s（%+.1f%%）",
            "delta": "🎯 改 ROI · %s（%+.2f）",
            "abs": "🎯 改 ROI · %s（改为 %.2f）"}[mode]
    desc = (head % (a["short"], val)) + "\n" + "\n".join(lines)
    if bad:
        desc += "\n跳过 %d 条：\n" % len(bad) + "\n".join(bad)
    desc += "\n共改 %d 条　回复「确认」执行，回复「取消」放弃。" % len(ok_ids)
    return _set_confirm(chat_id, {"kind": "roi", "adv": a["adv"],
                                  "short": a["short"], "ad_ids": ok_ids,
                                  "mode": mode, "value": val}, desc)


def cmd_video(text, chat_id):
    """挂素材 <账户> <计划编号> <抖音链接或19位视频id>"""
    rest = re.sub(r"^(挂素材|加素材|素材|video)\s*", "", text, flags=re.I).strip()
    parts = re.split(r"[\s\u3000]+", rest)
    if len(parts) < 3:
        return ("用法：挂素材 <账户> <计划编号> <视频链接或19位视频id>\n"
                "例：挂素材 示例账户E 300002 https://www.douyin.com/video/7xxxxxxxxxxxxxxxx\n"
                "抖音分享文案整段粘过来也行（短链会自动跟跳转）")
    a = _acct(parts[0])
    if not a:
        return "没有这个账户：%s" % parts[0]
    token = parts[1]
    link = " ".join(parts[2:])

    try:
        import video as vmod
    except Exception as e:
        return "素材模块加载失败：%s" % e
    ids = vmod.items_from(link)
    if not ids:
        return ("没解析出视频 id。\n要么给整条 `https://www.douyin.com/video/7xxx` 链接，"
                "要么直接给 19 位视频 id。")

    rows = _plans(a["adv"], a["short"])
    if not rows:
        return "%s 还没有计划快照，等整点刷新" % a["short"]
    hit, note = _resolve_plans(rows, [token])
    if not hit:
        return "没匹配到计划：%s" % token
    if len(hit) > 1:
        return "匹配到 %d 条计划，把编号写全一点：\n%s" % (
            len(hit), "\n".join("· %s %s" % (p["ad_id"][-6:], p["name"][:18]) for p in hit[:6]))
    p = hit[0]
    try:
        s = vmod.snap(a["adv"], p["ad_id"])
    except Exception as e:
        return "读计划失败：%s" % str(e)[:120]

    dup = [x for x in ids if x in s["items"]]
    new = [x for x in ids if x not in s["items"]]
    desc = "🎬 挂素材 · %s\n" % a["short"]
    desc += "计划 %s %s\n" % (p["ad_id"][-6:], (s.get("name") or p["name"])[:22])
    desc += "达人 %s%s\n" % (s.get("aweme_name") or "?",
                            ("（%s）" % s["show_id"]) if s.get("show_id") else "")
    desc += "现有素材 %d 条\n" % len(s["items"])
    if new:
        desc += "将新增 %d 条：%s\n" % (len(new), ", ".join(str(x) for x in new))
    if dup:
        desc += "已在计划里（跳过）：%s\n" % ", ".join(str(x) for x in dup)
    if not new:
        return desc + "\n这些视频都挂过了，不用重复操作。"
    desc += "\n回复「确认」执行，回复「取消」放弃。"
    return _set_confirm(chat_id, {"kind": "video", "adv": a["adv"],
                                  "short": a["short"], "ad_id": p["ad_id"],
                                  "items": new}, desc)


def cmd_aweme_lib(text):
    """素材库 <账户> <达人关键词>：直接列她主页视频（接口已通），失败再退回本地库"""
    parts = re.split(r"[\s\u3000]+", re.sub(r"^(素材库|视频库|lib)\s*", "", text, flags=re.I).strip())
    if len(parts) < 2:
        return "用法：素材库 <账户> <达人昵称或抖音号>"
    a = _acct(parts[0])
    if not a:
        return "没有这个账户：%s" % parts[0]
    kw = " ".join(parts[1:]).strip()
    try:
        import video as vmod
        import ops
        aw, _e = ops.awemes(a["adv"])
    except Exception as e:
        return "拉达人列表失败：%s" % e
    hit = [x for x in aw if kw and (kw in (x["name"] or "") or kw == x["show_id"]
                                    or kw == x["aweme_id"])]
    if hit:
        x = hit[0]
        try:
            r = vmod.list_videos(a["adv"], x["aweme_id"])
        except Exception as e:
            r = {"ok": False, "msg": str(e)[:80], "videos": []}
        if r.get("ok") and r.get("videos"):
            vs = r["videos"]
            lines = ["%s（%s）主页 %d 条：" % (x["name"], x["show_id"], len(vs))]
            for v in vs[:10]:
                lines.append("  %s  %s" % (v["item_id"], (v["title"] or "")[:26]))
            if len(vs) > 10:
                lines.append("  …其余 %d 条" % (len(vs) - 10))
            lines.append("用「挂素材 %s <计划编号> <上面任一 id>」即可挂上" % a["short"])
            return "\n".join(lines)
        note = "（接口返回：%s）" % (r.get("msg") or "空列表")
    else:
        note = "（已授权达人里没匹配到「%s」）" % kw
    hits = vmod.find(a["adv"], kw)
    if not hits:
        return ("没查到。%s\n可直接发抖音链接给「挂素材」，也能用。链接我能解析。" % note)
    out = [note]
    for h in hits[:6]:
        out.append("%s（%s）历史投过 %d 条：\n  %s" % (
            h["name"], h["show_id"], len(h["items"]),
            "\n  ".join(str(y) for y in h["items"][:5])))
    return "\n".join(out)


def cmd_unvideo(text, chat_id):
    """删素材 <账户> <计划编号> [视频id或链接]：不给 id 就先列现有素材"""
    rest = re.sub(r"^(删素材|移除素材|unvideo|unmount)\s*", "", text, flags=re.I).strip()
    parts = re.split(r"[\s\u3000]+", rest)
    if len(parts) < 2:
        return ("用法：删素材 <账户> <计划编号> [视频id 或 链接]\n"
                "只发「删素材 示例账户E 1000000000000008」会先列出计划里现有素材，你再挑一条删。")
    a = _acct(parts[0])
    if not a:
        return "没有这个账户：%s" % parts[0]
    rows = _plans(a["adv"], a["short"])
    if not rows:
        return "%s 还没有计划快照，等整点刷新" % a["short"]
    hit, _note = _resolve_plans(rows, [parts[1]])
    if not hit:
        return "没匹配到计划：%s" % parts[1]
    if len(hit) > 1:
        return "匹配到 %d 条计划，把编号写全一点：\n%s" % (
            len(hit), "\n".join("· %s %s" % (p["ad_id"][-6:], p["name"][:18]) for p in hit[:6]))
    p = hit[0]
    try:
        import video as vmod
        m = vmod.materials(a["adv"], p["ad_id"])
    except Exception as e:
        return "读素材失败：%s" % str(e)[:120]
    if not m.get("ok"):
        return "读素材失败：%s" % m.get("msg")
    try:
        pname = vmod.snap(a["adv"], p["ad_id"]).get("name") or ""
    except Exception:
        pname = ""
    if not pname and p.get("name") and p["name"] != p["ad_id"]:
        pname = p["name"]

    tail = " ".join(parts[2:]).strip()
    if not tail:
        alive = [x for x in m["materials"] if x.get("status") != "DELETED"]
        if not alive:
            return "这条计划现在没有在投素材。"
        L = ["%s 计划 %s %s 现有素材 %d 条：" % (
            a["short"], p["ad_id"][-6:], pname, len(alive))]
        for x in alive:
            L.append("  %s  %s" % (x["item_id"], (x["title"] or "")[:26]))
        L.append("要删哪条：删素材 %s %s <上面任一 id>" % (a["short"], p["ad_id"][-6:]))
        return "\n".join(L)

    ids = vmod.items_from(tail) or [int(x) for x in re.findall(r"\d{15,25}", tail)]
    if not ids:
        return "没从「%s」里解析出视频 id" % tail[:40]
    alive = {x["item_id"]: x for x in m["materials"] if x.get("status") != "DELETED"}
    gone = [x for x in ids if x not in alive]
    if gone:
        return "这些不在该计划在投素材里：%s\n（可能已删，或本来就属于别的计划）" % ", ".join(
            str(x) for x in gone)
    desc = "🗑 删素材 · %s\n" % a["short"]
    desc += "计划 %s %s\n" % (p["ad_id"][-6:], pname[:22])
    desc += "现有素材 %d 条 → 删后 %d 条\n" % (len(alive), len(alive) - len(ids))
    for x in ids:
        desc += "  %s  %s\n" % (x, (alive[x]["title"] or "")[:26])
    if len(alive) - len(ids) <= 0:
        desc += "⚠ 删完这条计划就一条素材都不剩了，会直接停量。\n"
    desc += "⚠ 同一素材若在多号/多商品在投，删除会一起生效。\n"
    desc += "\n回复「确认」执行，回复「取消」放弃。"
    return _set_confirm(chat_id, {"kind": "unmount", "adv": a["adv"],
                                  "short": a["short"], "ad_id": p["ad_id"],
                                  "items": ids}, desc)


def do_confirm(chat_id):
    p = get_pending(chat_id)
    if not p:
        return "没有待确认的操作（或已超过 15 分钟）。"
    # v3.7.13：先原子「占坑」（同一 pending 只允许一个请求执行），避免并发「确认」重复执行
    # （例如 +10% 调价连点两次会叠加成 +21%）
    with _LOCK:
        db = _load_json(PEND_PATH, {})
        cur = db.get(chat_id)
        if not cur or cur.get("ts") != p.get("ts"):
            return "这条操作已被处理（或已过期），无需重复确认。"
        db.pop(chat_id, None)
        _save_json(PEND_PATH, db)
    act = p.get("action") or {}
    try:
        import ops
        kind = act.get("kind")
        if kind == "adjust":
            r = ops.adjust(act["adv"], act["short"], act["ad_ids"],
                           act["action"], act.get("budget"), who="feishu")
            ok = r.get("ok")
            msg = "%s %s\n%s" % ("✅" if ok else "❌", r.get("desc") or "",
                                 ("失败 %s" % r.get("failed")) if r.get("failed") else "")
            msg += "\n" + _verify(act)
        elif kind == "roi":
            r = ops.adjust_roi(act["adv"], act["short"], act["ad_ids"],
                               act["mode"], act["value"], who="feishu")
            ok = r.get("ok")
            msg = "%s %s\n" % ("✅" if ok else "❌", r.get("desc") or "改 ROI")
            for p in r.get("plan") or []:
                label = p.get("name") or ("…" + str(p["ad_id"])[-6:])
                if p.get("err"):
                    msg += "· %s 跳过：%s\n" % (label[:24], p["err"][:40])
                    continue
                msg += "· %s　%.2f → %.2f %s\n" % (
                    label[:24], float(p["cur"]), float(p.get("after") or p["target"]),
                    "✅" if p.get("verified") else "❌未生效")
            msg += "（逐条回读 ad/detail 确认）"
        elif kind == "auth":
            res = ops.batch_auth(act["adv"], act["short"], act["items"], who="feishu")
            okn = sum(1 for x in res if x["ok"])
            unin = sum(1 for x in res if x.get("uni_ok"))
            msg = "授权完成：①抖音号授权 %d 成功 · ②全域申请 %d 成功 / 共 %d\n" % (
                okn, unin, len(res))
            for x in res:
                line = "%s %s　①%s" % ("✅" if x["ok"] else "⏳", x["name"], x["msg"][:40])
                if x.get("end_date"):
                    line += "（至 %s）" % x["end_date"]
                if x["ok"]:
                    line += "　②%s" % ("已发出" if x.get("uni_ok")
                                       else (x.get("uni_msg") or "未发出")[:40])
                msg += line + "\n"
            msg += "发出即完成，等达人在抖音端点同意即可。"
        elif kind == "video":
            import video as vmod
            r = vmod.add(act["adv"], act["ad_id"], act["items"])
            if not r.get("ok"):
                msg = "❌ 挂素材失败：%s" % (r.get("msg") or "未知原因")
            else:
                msg = "✅ 已挂 %d 条素材\n" % len(r.get("added") or [])
                s = r.get("snap") or {}
                msg += "计划 %s %s\n" % (str(act["ad_id"])[-6:], (s.get("name") or "")[:22])
                msg += "素材 %d → %d 条" % (len(r.get("before") or []), len(r.get("after") or []))
                if r.get("added"):
                    msg += "\n新挂：" + ", ".join(str(x) for x in r["added"])
                msg += "\n（已回读计划确认）"
        elif kind == "unmount":
            import video as vmod
            r = vmod.remove(act["adv"], act["ad_id"], act["items"])
            if not r.get("ok"):
                msg = "❌ 删素材失败：%s" % (r.get("msg") or "未知原因")
            else:
                msg = "✅ 已删 %d 条素材\n" % len(r.get("removed") or [])
                msg += "计划 %s\n" % str(act["ad_id"])[-6:]
                if r.get("left") is not None:
                    msg += "剩余在投素材 %d 条" % len(r["left"])
                    if r["left"]:
                        msg += "：" + ", ".join(str(x) for x in r["left"])
                msg += "\n（原始记录仍可在后台素材列表看到，状态为已删除）"
        elif kind == "create":
            res = ops.create_plans(act["adv"], act["short"], act["product_id"],
                                   act["items"], who="feishu")
            okn = sum(1 for x in res if x["ok"])
            msg = "建计划完成：成功 %d / %d\n" % (okn, len(res))
            for x in res:
                msg += "%s %s　%s\n" % ("✅" if x["ok"] else "❌", x["plan_name"][:24],
                                       ("ad_id %s" % x.get("ad_id")) if x["ok"] else x["msg"][:60])
            msg += "\n素材用「挂素材 %s <编号> <抖音链接>」补，接口已通。" % act["short"]
            for it, src in zip(res, act.get("items") or []):
                it.setdefault("roi", src.get("roi"))
                it.setdefault("budget", src.get("budget"))
            if _patch_snapshot(act["adv"], res):
                msg += "\n已写入计划快照，接着发「暂停 %s <编号>」就能调。" % act["short"]
        else:
            msg = "未知操作，已丢弃。"
        _log({"kind": "confirm", "act": kind, "result": msg[:200]})
        clear_pending(chat_id)
        return msg
    except Exception as e:
        return "执行失败：%s" % str(e)[:200]


def cmd_refresh(args):
    if not args:
        return "用法：刷新计划 <账户>"
    a = _acct(args[0])
    if not a:
        return "没有这个账户：%s" % args[0]
    import ops
    t0 = time.time()
    ok = ops.refresh_plans(a["adv"], ttl=0, full=True)
    n = len(ops.plans(a["adv"], a["short"]))
    return "%s 刷新%s，现有 %d 条计划，耗时 %.0f 秒。\n（这个接口限频很紧，别连着刷）" % (
        a["short"], "成功" if ok else "失败", n, time.time() - t0)


def _verify(act):
    """改完回读 ad/detail，确认真的生效

    坑：预算/ROI 不在顶层，在 data.delivery_setting 里面
    （opt_status / name 才在顶层）。早期版本取 d["budget"] 永远拿到 None。
    """
    try:
        import qc_api
        P = "/open_api/v1.0/qianchuan/uni_promotion/ad/detail/"
        # 暂停/开启是异步生效：回读最多 3 次（间隔 2 秒），别把「还没生效」报成失败
        want = {"pause": "DISABLE", "enable": "ENABLE",
                "disable": "DISABLE"}.get(str(act.get("action") or ""))
        rows = []
        for ad_id in act["ad_ids"][:5]:
            d, code = {}, 0
            for attempt in range(3):
                r = qc_api.get(P, {"advertiser_id": act["adv"], "ad_id": int(ad_id)})
                d = (r.get("data") or {})
                if isinstance(d, list):
                    d = d[0] if d else {}
                code = r.get("code")
                if code != 0:
                    break
                if not want or str(d.get("opt_status") or "") == want:
                    break
                if attempt < 2:
                    time.sleep(2)
            if code != 0:
                rows.append("回读 %s 失败 %s" % (str(ad_id)[-6:], code))
                continue
            ds = d.get("delivery_setting") or {}
            b = ds.get("budget")
            roi = ds.get("roi2_goal")
            st = {"ENABLE": "在投", "DISABLE": "已停"}.get(d.get("opt_status") or "", d.get("opt_status") or "")
            if want and str(d.get("opt_status") or "") != want:
                st += "（千川还没生效，稍后发「计划」复核）"
            rows.append("回读 %s %s　¥%s ROI%s　%s" % (
                str(ad_id)[-6:], str(d.get("name") or "")[:16], b, roi, st))
        return "\n".join(rows)
    except Exception as e:
        return "（回读跳过：%s）" % str(e)[:60]


# ---------------- 本地自测 ----------------
if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--challenge":
        raw = json.dumps({"type": "url_verification", "challenge": "test123",
                          "token": "t"}).encode()
        print(handle_event(raw))
    elif len(sys.argv) > 1:
        print(run_command(" ".join(sys.argv[1:]).strip(), "local", "local"))
    else:
        c = cfg()
        print("app_id", c.get("app_id"))
        print("token ok", bool(token()))
