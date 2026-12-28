#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""千川日报 / 周报（分账户）

每天 09:30 推昨天的日报；周一 10:00 推上周一到周日的周报（--week）。
取数只走已跑通的报表接口，不碰计划列表接口（限频狠）。

用法：
  python3 daily_report.py               # 昨天的日报，直接发飞书
  python3 daily_report.py --dry         # 只打印，不发
  python3 daily_report.py --date 2026-11-18
  python3 daily_report.py --week        # 上周一 ~ 上周日
  python3 daily_report.py --from 2026-11-01 --to 2026-11-07
"""
import argparse
import datetime
import json
import os
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
# 注意：HERE 必须在最前，否则 qc_api 会解析到 qc_deploy/qc 那份（那份没有 token.json）
if HERE not in sys.path:
    sys.path.insert(0, HERE)
for _p in (os.path.join(HERE, "..", "qc_deploy", "qc"), "/opt/qc_monitor/qc"):
    if os.path.isdir(_p) and _p not in sys.path:
        sys.path.append(_p)

# 快照目录：服务器上是 /opt/qc_monitor/qc/monitor（监控写的），本地是 ../qc_oauth/monitor
if not os.environ.get("QC_BOARD_SNAP"):
    for _c in (os.path.join(HERE, "monitor"), "/opt/qc_monitor/qc/monitor"):
        if os.path.isdir(_c):
            os.environ["QC_BOARD_SNAP"] = _c
            break

import board  # noqa: E402
import acct  # noqa: E402

FEISHU_CFG = os.environ.get("QC_FEISHU_CFG") or "/opt/qc_monitor/config/feishu.json"
if not os.path.exists(FEISHU_CFG):
    _alt = os.path.join(HERE, "..", "qc_deploy", "config", "feishu.json")
    if os.path.exists(_alt):
        FEISHU_CFG = _alt
BASE = "https://open.feishu.cn/open-apis"
WD = "一二三四五六日"


# ---------------- 小工具 ----------------
def money(x):
    return "{:,.2f}".format(float(x or 0))


def num(x):
    return "{:,.0f}".format(float(x or 0))


def pct(cur, prev):
    cur, prev = float(cur or 0), float(prev or 0)
    if prev <= 0:
        return None
    return (cur - prev) / prev * 100.0


def spct(cur, prev):
    v = pct(cur, prev)
    if v is None:
        return "—"
    return ("%+.1f%%" % v)


def sdiff(cur, prev, n=2):
    d = float(cur or 0) - float(prev or 0)
    if abs(d) < 0.005:
        return "持平"
    return ("%+.*f" % (n, d))


def daterange(d0, d1):
    out, d = [], d0
    while d <= d1:
        out.append(d.strftime("%Y-%m-%d"))
        d += datetime.timedelta(days=1)
    return out


# ---------------- 取数 ----------------
def _daily(adv, start, end):
    """按天：{日期: {cost, gmv, net_gmv, net_orders}}"""
    rows = board._rep(adv, start + " 00:00:00", end + " 23:59:59",
                      "STAT_TIME_GRANULARITY_DAILY", ["stat_time_day"])
    out = {}
    for x in rows:
        ds = ((x.get("dimensions") or {}).get("stat_time_day") or {}).get("ValueStr") or ""
        ds = ds[:10]
        if not ds:
            continue
        m = x.get("metrics") or {}
        c = out.setdefault(ds, {"cost": 0.0, "gmv": 0.0, "net_gmv": 0.0, "net_orders": 0.0})
        c["cost"] += board._val(m, "stat_cost")
        c["gmv"] += board._val(m, "total_pay_order_gmv_include_coupon_for_roi2")
        c["net_gmv"] += board._val(m, "total_order_settle_amount_for_roi2_1h")
        c["net_orders"] += board._val(m, "total_order_settle_count_for_roi2_1h")
    return out


def _ads(adv, start, end):
    rows = board._rep(adv, start + " 00:00:00", end + " 23:59:59",
                      "STAT_TIME_GRANULARITY_DAILY", ["ad_id"])
    out = []
    for x in rows:
        aid = str(((x.get("dimensions") or {}).get("ad_id") or {}).get("ValueStr") or "")
        if not aid:
            continue
        m = x.get("metrics") or {}
        out.append({"id": aid,
                    "cost": round(board._val(m, "stat_cost"), 2),
                    "gmv": round(board._val(m, "total_pay_order_gmv_include_coupon_for_roi2"), 2),
                    "net_gmv": round(board._val(m, "total_order_settle_amount_for_roi2_1h"), 2),
                    "net_orders": round(board._val(m, "total_order_settle_count_for_roi2_1h"), 2)})
    return out


def fetch(d0, d1):
    """d0~d1 汇总 + 等长上期对比 + 各账户明细"""
    span = (d1 - d0).days + 1
    p1 = d0 - datetime.timedelta(days=1)
    p0 = p1 - datetime.timedelta(days=span - 1)
    days = daterange(d0, d1)
    accs, errs = [], []
    for cfg in acct.all():
        adv = cfg["adv"]
        it = {"adv": adv, "short": cfg["short"], "alias": cfg["alias"],
              "warn": cfg.get("warn"), "bal": None,
              "cost": 0.0, "gmv": 0.0, "roi": 0.0,
              "net_gmv": 0.0, "net_orders": 0.0, "net_roi": 0.0,
              "pcost": 0.0, "pgmv": 0.0, "proi": 0.0,
              "pnet_gmv": 0.0, "pnet_orders": 0.0, "pnet_roi": 0.0,
              "plans": [], "n_on": 0, "n_cost": 0,
              "st": {"ok": 0, "risk": 0, "bad": 0, "dry": 0, "idle": 0},
              "gap": 0.0, "day": {}, "err": None}
        try:
            dm = _daily(adv, min(p0, d0).strftime("%Y-%m-%d"), d1.strftime("%Y-%m-%d"))
            it["day"] = dm
            for d in days:
                c = dm.get(d) or {}
                it["cost"] += c.get("cost", 0.0)
                it["gmv"] += c.get("gmv", 0.0)
                it["net_gmv"] += c.get("net_gmv", 0.0)
                it["net_orders"] += c.get("net_orders", 0.0)
            for d in daterange(p0, p1):
                c = dm.get(d) or {}
                it["pcost"] += c.get("cost", 0.0)
                it["pgmv"] += c.get("gmv", 0.0)
                it["pnet_gmv"] += c.get("net_gmv", 0.0)
                it["pnet_orders"] += c.get("net_orders", 0.0)
            it["cost"], it["gmv"] = round(it["cost"], 2), round(it["gmv"], 2)
            it["net_gmv"], it["net_orders"] = round(it["net_gmv"], 2), round(it["net_orders"], 2)
            it["pcost"], it["pgmv"] = round(it["pcost"], 2), round(it["pgmv"], 2)
            it["pnet_gmv"], it["pnet_orders"] = round(it["pnet_gmv"], 2), round(it["pnet_orders"], 2)
            it["roi"] = round(it["gmv"] / it["cost"], 2) if it["cost"] else 0.0
            it["net_roi"] = round(it["net_gmv"] / it["cost"], 2) if it["cost"] else 0.0
            it["proi"] = round(it["pgmv"] / it["pcost"], 2) if it["pcost"] else 0.0
            it["pnet_roi"] = round(it["pnet_gmv"] / it["pcost"], 2) if it["pcost"] else 0.0
        except Exception as e:
            it["err"] = "日报取数失败：%s" % str(e)[:80]
            errs.append("%s：%s" % (it["short"], str(e)[:60]))
        time.sleep(0.4)

        # 计划级（区间累计）
        try:
            pm = board._plan_meta(adv)
            for a in _ads(adv, d0.strftime("%Y-%m-%d"), d1.strftime("%Y-%m-%d")):
                meta = pm.get(a["id"]) or {}
                raw = meta.get("name") or ""
                p = {"id": a["id"], "cost": a["cost"], "gmv": a["gmv"],
                     "net_gmv": a.get("net_gmv", 0.0),
                     "name": board.nick(raw) if raw else ("计划·" + a["id"][-4:]),
                     "roi": round(a["gmv"] / a["cost"], 2) if a["cost"] else 0.0,
                     "net_roi": round(a.get("net_gmv", 0.0) / a["cost"], 2) if a["cost"] else 0.0,
                     "goal": meta.get("roi") or None,
                     "budget": meta.get("budget") or None,
                     "opt": meta.get("opt") or "",
                     "acct_warn": cfg.get("warn")}
                p["state"] = board._plan_state(p)
                ge = p["goal"] or cfg.get("warn")
                p["gap"] = round(max(0.0, ge * p["cost"] - p["gmv"]), 2) if ge else 0.0
                it["plans"].append(p)
            it["plans"].sort(key=lambda x: -x["cost"])
            it["n_cost"] = sum(1 for p in it["plans"] if p["cost"] >= 1)
            it["n_on"] = board._plan_counts(adv)[0]
            for p in it["plans"]:
                if p["state"] in it["st"]:
                    it["st"][p["state"]] += 1
                it["gap"] += p["gap"]
            it["gap"] = round(it["gap"], 2)
            if cfg.get("bal") == "cash":
                b = board._cash_balance(adv)
                it["bal"] = {"label": "昨日日结", "v": b.get("value")} if b.get("value") is not None else None
            elif cfg.get("bal") == "wallet":
                # 共享钱包按「今天到现在的消耗」扣减，不用 0 当消耗
                today = datetime.date.today().strftime("%Y-%m-%d")
                try:
                    tc = (_daily(adv, today, today).get(today) or {}).get("cost", 0.0)
                except Exception:
                    tc = 0.0
                w = board._wallet(tc)
                it["bal"] = {"label": "共享钱包估算", "v": w.get("value")}
        except Exception as e:
            errs.append("%s计划：%s" % (it["short"], str(e)[:60]))
        time.sleep(0.4)
        accs.append(it)
    return accs, errs


# ---------------- 组文案（分账户，一条一户） ----------------
def _head(d0, d1, week):
    span = (d1 - d0).days + 1
    if week:
        return "📊 千川周报 · %s ~ %s（%d 天）" % (d0.strftime("%m-%d"), d1.strftime("%m-%d"), span)
    return "📊 千川日报 · %s 周%s" % (d0.strftime("%m-%d"), WD[d0.weekday()])


def _auth_line():
    """授权续期状态（长期没刷新时才返回）；feishu_notify 不在时静默跳过。"""
    try:
        import feishu_notify
        return feishu_notify.auth_status_text()
    except Exception:
        return None


def _account_anomaly(a):
    if a.get("err"):
        return a["err"]
    if a["cost"] <= 0 and a["pcost"] > 0:
        return "本期无消耗（上期 %s）" % money(a["pcost"])
    parts = []
    if a.get("warn") and a["cost"] > 0 and a["net_roi"] < a["warn"]:
        parts.append("净成交 ROI %.2f < 目标 %.2f" % (a["net_roi"], a["warn"]))
    st = a.get("st") or {}
    if st.get("dry"):
        parts.append("空烧 %d 条" % st["dry"])
    if st.get("bad"):
        parts.append("拖累 %d 条" % st["bad"])
    if a.get("gap", 0) >= 50:
        parts.append("欠账 %s" % num(a["gap"]))
    return "｜".join(parts)


def build_msgs(accs, errs, d0, d1, week=False):
    """每户一条飞书消息。返回 [(账户简称, 文本)]"""
    head = _head(d0, d1, week)
    tc = sum(a["cost"] for a in accs)
    tg = sum(a["gmv"] for a in accs)
    out = []
    for idx, a in enumerate(accs):
        L = ["%s｜%s" % (head, a["short"])]
        flag = ""
        if a["warn"] and a["cost"] > 0:
            flag = " ✅" if a["roi"] >= a["warn"] else " ⛔"
        if a["cost"] > 0 and a["gmv"] <= 0:
            flag = " ⚠无成交"
        goal = ("目标 %.2f" % a["warn"]) if a["warn"] else "无目标"
        if a["cost"] <= 0:
            L.append("本期无消耗%s" % (("（%s）" % a["err"]) if a["err"] else ""))
        else:
            L.append("ROI %s（%s）%s" % ((" %.2f" % a["roi"]).strip() if a["gmv"] > 0 else "—",
                                       goal, flag))
            L.append("消耗 %s（%s）｜成交 %s（%s）" % (
                money(a["cost"]), spct(a["cost"], a["pcost"]),
                money(a["gmv"]), spct(a["gmv"], a["pgmv"])))
            st = a["st"]
            L.append("计划 在投 %d｜有量 %d｜达标 %d 偏低 %d 差 %d 空烧 %d｜欠账 %s" % (
                a["n_on"], a["n_cost"], st["ok"], st["risk"], st["bad"], st["dry"], num(a["gap"])))
            tops = [p for p in a["plans"] if p["cost"] >= 1][:3]
            if tops:
                L.append("TOP " + "｜".join("%s %s/ROI %.2f" % (p["name"][:10], num(p["cost"]), p["roi"])
                                            for p in tops))
            bad = [p for p in a["plans"] if p["state"] in ("dry", "bad") and p["cost"] >= 100][:2]
            if bad:
                L.append("⚠ " + "｜".join("%s 耗%s ROI%.2f%s" % (
                    p["name"][:10], num(p["cost"]), p["roi"],
                    (" 欠" + num(p["gap"])) if p["gap"] >= 50 else "") for p in bad))
            if a["bal"] and a["bal"].get("v") is not None:
                v = float(a["bal"]["v"])
                L.append("余额 %s（%s）%s" % (num(v), a["bal"]["label"], "　⚠️偏低" if v < 500 else ""))
        if idx == len(accs) - 1:
            L.append("")
            L.append("全账户 消耗 %s｜成交 %s｜ROI %s" % (
                money(tc), money(tg), ("%.2f" % (tg / tc)) if tc else "—"))
            if errs:
                L.append("⚠ 取数异常：" + "；".join(errs[:3]))
            L.append("口径：全域推广 · ROI=成交÷消耗 · 余额为日结/台账估算")
            auth = _auth_line()
            if auth:
                L.append(auth)
        out.append((a["short"], "\n".join(L)))
    return out


def build_card_payload(accs, errs, d0, d1, week=False):
    """构造 feishu_card.build_report_card(payload) 的入参（纯函数，便于单测）。"""
    span = (d1 - d0).days + 1
    total_cost = round(sum(a["cost"] for a in accs), 2)
    total_gmv = round(sum(a["gmv"] for a in accs), 2)
    total_net = round(sum(a["net_gmv"] for a in accs), 2)
    total_pcost = round(sum(a["pcost"] for a in accs), 2)
    total_pgmv = round(sum(a["pgmv"] for a in accs), 2)
    total_pnet = round(sum(a["pnet_gmv"] for a in accs), 2)
    accounts, anomalies = [], []
    for a in accs:
        tops = [{"name": p["name"], "cost": round(p["cost"], 2),
                 "roi": p["roi"], "net_roi": p.get("net_roi", 0.0),
                 "gap": p.get("gap", 0.0)}
                for p in [x for x in a["plans"] if x["cost"] >= 1][:3]]
        bal = a.get("bal") or {}
        anomaly = _account_anomaly(a)
        if anomaly:
            anomalies.append("%s：%s" % (a["short"], anomaly))
        accounts.append({
            "short": a["short"], "alias": a["alias"], "adv": a["adv"],
            "cost": a["cost"], "cost_prev": a["pcost"],
            "cost_pct": pct(a["cost"], a["pcost"]),
            "gmv": a["gmv"], "gmv_prev": a["pgmv"],
            "gmv_pct": pct(a["gmv"], a["pgmv"]),
            "net_gmv": a["net_gmv"], "net_gmv_prev": a["pnet_gmv"],
            "net_orders": a["net_orders"], "net_orders_prev": a["pnet_orders"],
            "net_pct": pct(a["net_gmv"], a["pnet_gmv"]),
            "net_roi": a["net_roi"], "net_roi_prev": a["pnet_roi"],
            "net_roi_delta": (round(a["net_roi"] - a["pnet_roi"], 2)
                              if a["pnet_roi"] else None),
            "roi": a["roi"], "roi_prev": a["proi"],
            "roi_delta": round(a["roi"] - a["proi"], 2) if a["proi"] else None,
            "warn": a.get("warn"),
            "balance": bal.get("v"), "balance_label": bal.get("label"),
            "top3": tops, "anomaly": anomaly,
        })
    return {
        "kind": "week" if week else "day",
        "title": _head(d0, d1, week),
        "date": {"start": d0.strftime("%Y-%m-%d"),
                 "end": d1.strftime("%Y-%m-%d"), "days": span},
        "accounts": accounts,
        "total": {
            "cost": total_cost, "cost_prev": total_pcost,
            "cost_pct": pct(total_cost, total_pcost),
            "gmv": total_gmv, "gmv_prev": total_pgmv,
            "gmv_pct": pct(total_gmv, total_pgmv),
            "net_gmv": total_net, "net_gmv_prev": total_pnet,
            "net_pct": pct(total_net, total_pnet),
            "roi": round(total_gmv / total_cost, 2) if total_cost else 0.0,
            "net_roi": round(total_net / total_cost, 2) if total_cost else 0.0,
        },
        "errors": list(errs),
        "anomalies": anomalies,
        "auth": _auth_line() or "",
        "footer": "口径：全域推广 · ROI=成交÷消耗 · 净成交=结算口径 · 余额为日结/台账估算",
    }


# ---------------- 发送 ----------------
def _post(url, payload, token=None):
    h = {"Content-Type": "application/json; charset=utf-8"}
    if token:
        h["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, data=json.dumps(payload, ensure_ascii=False).encode(),
                                 headers=h)
    try:
        return json.loads(urllib.request.urlopen(req, timeout=30).read().decode())
    except urllib.error.HTTPError as e:
        return {"code": -e.code, "msg": e.read().decode("utf-8", "ignore")[:200]}
    except Exception as e:
        return {"code": -1, "msg": str(e)[:200]}


def send(text):
    with open(FEISHU_CFG, encoding="utf-8") as f:
        cfg = json.load(f)
    r = _post(BASE + "/auth/v3/tenant_access_token/internal",
              {"app_id": cfg["app_id"], "app_secret": cfg["app_secret"]})
    tok = r.get("tenant_access_token")
    if not tok:
        raise RuntimeError("换 token 失败：%s" % r)
    rid = cfg.get("chat_id") or cfg["open_id"]
    kind = "chat_id" if cfg.get("chat_id") else "open_id"
    body = {"receive_id": rid, "msg_type": "text",
            "content": json.dumps({"text": text}, ensure_ascii=False)}
    r = _post(BASE + "/im/v1/messages?receive_id_type=" + kind, body, tok)
    if r.get("code") != 0:
        raise RuntimeError("发送失败：code=%s msg=%s" % (r.get("code"), r.get("msg")))
    return r.get("data", {}).get("message_id")


def send_card_report(payload):
    """优先走 feishu_card 卡片；模块缺失时抛 ImportError 由 main 回退文本。"""
    import feishu_card
    with open(FEISHU_CFG, encoding="utf-8") as f:
        cfg = json.load(f)
    card = feishu_card.build_report_card(payload)
    r = feishu_card.send_card(cfg.get("chat_id") or "", card, cfg.get("open_id") or "")
    if isinstance(r, dict) and r.get("code") not in (0, None):
        raise RuntimeError("卡片发送失败：code=%s msg=%s" % (r.get("code"), r.get("msg")))
    return r


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true", help="只打印不发飞书")
    ap.add_argument("--date", help="指定某天，默认昨天")
    ap.add_argument("--week", action="store_true", help="上一周（周一~周日）")
    ap.add_argument("--from", dest="d0", help="区间起始 YYYY-MM-DD")
    ap.add_argument("--to", dest="d1", help="区间结束 YYYY-MM-DD")
    a = ap.parse_args()

    today = datetime.date.today()
    if a.d0 and a.d1:
        d0 = datetime.datetime.strptime(a.d0, "%Y-%m-%d").date()
        d1 = datetime.datetime.strptime(a.d1, "%Y-%m-%d").date()
        week = (d1 - d0).days >= 6
    elif a.week:
        this_mon = today - datetime.timedelta(days=today.weekday())
        d1 = this_mon - datetime.timedelta(days=1)
        d0 = d1 - datetime.timedelta(days=6)
        week = True
    else:
        d1 = datetime.datetime.strptime(a.date, "%Y-%m-%d").date() if a.date \
            else today - datetime.timedelta(days=1)
        d0 = d1
        week = False

    accs, errs = fetch(d0, d1)
    if not accs:
        sys.exit("没有可用账户（config/accounts.json 为空？）")
    msgs = build_msgs(accs, errs, d0, d1, week)
    try:
        payload = build_card_payload(accs, errs, d0, d1, week)
    except Exception as e:
        print("日报卡片 payload 构造失败，回退文本：%s" % e)
        payload = None

    if a.dry:
        for name, t in msgs:
            print(t)
            print("-" * 30)
        return

    # 卡片优先；payload/ImportError/构造失败/send_card code!=0 都回退逐户文本
    if payload is not None:
        try:
            send_card_report(payload)
            print("已推送日报卡片 %s ~ %s（%d 户）" % (d0, d1, len(accs)))
            return
        except ImportError as e:
            print("feishu_card 不可用，回退文本：%s" % e)
        except Exception as e:
            print("卡片推送失败，回退文本：%s" % e)
            try:
                import feishu_notify
                feishu_notify.passive_fault("日报卡片", e, send=True)
            except Exception:
                pass

    ok, fail = 0, []
    for name, t in msgs:
        try:
            mid = send(t)
            ok += 1
            print("已推送 %s %s ~ %s msg=%s" % (name, d0, d1, mid))
        except Exception as e:
            fail.append("%s：%s" % (name, e))
            print("推送失败 %s：%s" % (name, e))
            try:
                import feishu_notify
                feishu_notify.passive_fault(name, e, send=True)
            except Exception:
                pass
        time.sleep(0.4)
    print("分账户推送完成 ok=%d fail=%d（共 %d 户）" % (ok, len(fail), len(msgs)))
    if fail:
        sys.exit(2)


if __name__ == "__main__":
    main()
