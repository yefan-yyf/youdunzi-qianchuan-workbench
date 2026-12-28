#!/usr/bin/env python3
"""千川多账户巡检（带警戒线 + 归因 + 素材排查）

账户与警戒线：
  1000000000000001 账户A(某品牌)   警戒线 1.8
  1000000000000002 某品牌(礼包/KOC) 警戒线 1.8
  1000000000000003 示例账户D(肉制品)     警戒线 4.0
  1000000000000004 示例账户C(KOC)      警戒线 5.0
  1000000000000005 示例账户E               无警戒线

输出：每个账户
  - 今日 / 昨日同期 / ROI，是否高于警戒线
  - 高于警戒线的计划（按消耗排序，带占比）
  - 低于警戒线的计划（带缺口），并逐条归因：
      A 结构性：近3日 ROI 已持续低于警戒线 → 计划本身跑不上来
      B 素材拖累：近3日达标但今日掉 + 消耗集中在少数素材 → 建议删差素材
      C 学习期：创建≤3天
  - 对归因B的计划，拉计划内素材消耗分布 + 平台低效素材标记
"""
import json, os, re, sys, time
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qc_api
import acct

D = os.path.dirname(os.path.abspath(__file__))
SNAP_DIR = os.path.join(D, "monitor")
os.makedirs(SNAP_DIR, exist_ok=True)
LAST = os.path.join(SNAP_DIR, "last.json")

ACCOUNTS = [c for c in acct.active() if c.get("adv")]
if not ACCOUNTS:
    # 配置文件读不出来时退回建站时的五个账户，宁可数据旧也不能整轮巡检空转
    ACCOUNTS = [
        {"adv": 1000000000000001, "alias": "示例账户A", "short": "账户A", "warn": 1.8, "bal": "cash"},
        {"adv": 1000000000000002, "alias": "示例账户B", "short": "账户B", "warn": 1.8, "bal": ""},
        {"adv": 1000000000000003, "alias": "示例账户D", "short": "账户D", "warn": 4.0, "bal": "wallet"},
        {"adv": 1000000000000004, "alias": "示例账户C", "short": "账户C", "warn": 5.0, "bal": "cash"},
        {"adv": 1000000000000005, "alias": "示例账户E", "short": "账户E", "warn": None, "bal": "", "mode": "line"},
    ]

MET = ["stat_cost", "total_pay_order_gmv_include_coupon_for_roi2",
       "total_prepay_and_pay_order_roi2", "total_pay_order_count_for_roi2"]

# 乘方是独立的 data_topic，与全域互不重叠，相加才是账户全部
TOPIC_UNI = "SITE_PROMOTION_PRODUCT_AD"
TOPIC_CF = "OVERALL_ROI_PRODUCT_PROJECT"
COST_OF = {"uni": "stat_cost", "cf": "stat_cost_for_roi2"}
REP = "/open_api/v1.0/qianchuan/report/uni_promotion/data/get/"
LIST = "/open_api/v1.0/qianchuan/uni_promotion/list/"
MAT = "/open_api/v1.0/qianchuan/uni_promotion/ad/material/get/"
EFF = "/open_api/v1.0/qianchuan/file/video/efficiency/get/"

RETRY = {40100, 40000, 50000, 51010}


def _rate(r):
    if r.get("code") in RETRY:
        m = str(r.get("message") or "")
        return ("限" in m) or ("频率" in m) or ("超时" in m) or ("内部错误" in m) or r.get("code") == 40100
    return False


def call(path, payload, n=8):
    r = None
    for i in range(n):
        r = qc_api.get(path, payload)
        if not _rate(r):
            return r
        time.sleep(4 + i * 2)
    return r


def v(x, k):
    return ((x or {}).get(k) or {}).get("Value") or 0.0


def _dims_of(dims, scene):
    """乘方没有 stat_time_hour 维度，要用 range_stat_time_hour"""
    if scene != "cf":
        return list(dims)
    return ["range_stat_time_hour" if d == "stat_time_hour" else d for d in dims]


def report(adv, t0, t1, dims, hour=False):
    """双 topic 取数：全域 + 乘方

    乘方的消耗字段叫 stat_cost_for_roi2，这里归一化回 stat_cost，
    所以上层聚合（都在读 stat_cost）一行都不用改。
    """
    out, last = [], None
    for scene in ("uni", "cf"):
        cost_key = COST_OF[scene]
        met = [cost_key if x == "stat_cost" else x for x in MET]
        page = 1
        while True:
            p = {"advertiser_id": adv, "start_time": t0, "end_time": t1,
                 "time_granularity": "STAT_TIME_GRANULARITY_HOURLY" if hour else "STAT_TIME_GRANULARITY_DAILY",
                 "data_topic": TOPIC_CF if scene == "cf" else TOPIC_UNI,
                 "dimensions": _dims_of(dims, scene),
                 "metrics": met, "filters": [],
                 "order_by": [{"type": 2, "field": cost_key}],
                 "page": page, "page_size": 100}
            r = call(REP, p)
            if r.get("code") != 0:
                last = r.get("message")
                break
            d = r.get("data") or {}
            for row in d.get("rows") or []:
                m = row.get("metrics") or {}
                if cost_key != "stat_cost" and cost_key in m:
                    m["stat_cost"] = m.get(cost_key)
                row["_scene"] = scene
                out.append(row)
            pi = d.get("page_info") or {}
            if page >= (pi.get("total_page") or 1):
                break
            page += 1
            time.sleep(1.0)
        time.sleep(0.8)
    return out, last


def plans(adv, ttl_hours=6):
    cache = os.path.join(SNAP_DIR, "plans_%s.json" % adv)
    stale = {}
    if os.path.exists(cache):
        try:
            stale = json.load(open(cache, encoding="utf-8"))
            if time.time() - os.path.getmtime(cache) < ttl_hours * 3600:
                return stale
        except Exception:
            stale = {}
    m, page, complete = {}, 1, False
    while True:
        r = call(LIST, {"advertiser_id": adv, "adlab_scene": "UNI_PROJECT",
                        "marketing_goal": "VIDEO_PROM_GOODS", "page": page, "page_size": 100})
        if r.get("code") != 0:
            print("  [warn] plan list %s p%d %s %s" % (adv, page, r.get("code"), r.get("message")))
            break
        d = r.get("data") or {}
        for it in d.get("ad_list") or []:
            ai = it.get("ad_info") or it
            m[str(ai.get("id"))] = {"name": ai.get("name"), "opt": ai.get("opt_status"),
                                    "roi": ai.get("roi2_goal"), "budget": ai.get("budget")}
        pi = d.get("page_info") or {}
        if page >= (pi.get("total_page") or 1):
            complete = True
            break
        page += 1
        time.sleep(1.2)
    if m and complete:
        try:
            json.dump(m, open(cache, "w"), ensure_ascii=False)
        except Exception:
            pass
    if m:
        for k, x in stale.items():
            m.setdefault(k, x)
        return m
    return stale


def mat_list(adv, ad_id):
    """计划内素材（只有消耗，平台不提供素材级成交）"""
    out, page = [], 1
    while True:
        r = call(MAT, {"advertiser_id": adv, "ad_id": ad_id,
                       "filtering": {"ad_id": ad_id, "material_type": "VIDEO"},
                       "page": page, "page_size": 20})
        if r.get("code") != 0:
            return out
        d = r.get("data") or {}
        for it in d.get("ad_material_infos") or []:
            vmv = (it.get("material_info") or {}).get("video_material") or {}
            out.append({"mid": str(vmv.get("material_id") or ""),
                        "aweme": str(vmv.get("aweme_item_id") or ""),
                        "title": (vmv.get("title") or "")[:34],
                        "cost": ((it.get("stats_info") or {}).get("stat_cost_for_roi2") or 0),
                        "status": it.get("material_status") or ""})
        pi = d.get("page_info") or {}
        if page >= (pi.get("total_page") or 1):
            break
        page += 1
        time.sleep(1.0)
    return out


def low_eff(adv, mids, days=7):
    """平台标记的低效素材"""
    if not mids:
        return set()
    t1 = datetime.now().strftime("%Y-%m-%d")
    t0 = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
    r = call(EFF, {"advertiser_id": adv, "material_ids": [str(x) for x in mids],
                   "start_date": t0, "end_date": t1, "page": 1, "page_size": 20})
    if r.get("code") != 0:
        return set()
    return set(str(x) for x in ((r.get("data") or {}).get("inefficient_material_ids") or []))


def cdate(name):
    """计划名前缀取创建日期：支持 2026-08-18 / 11.12 两种写法"""
    s = (name or "").strip()
    m = re.match(r"(\d{4})[-/\.](\d{1,2})[-/\.](\d{1,2})", s)
    if m:
        return "%s-%02d-%02d" % (m.group(1), int(m.group(2)), int(m.group(3)))
    m = re.match(r"(\d{1,2})\.(\d{1,2})[-_ ]", s)
    if m:
        return "%d-%02d-%02d" % (datetime.now().year, int(m.group(1)), int(m.group(2)))
    return ""


def short(n, w=26):
    n = (n or "").replace("\n", " ")
    return n if len(n) <= w else n[:w] + "…"


FUND = "/open_api/2/advertiser/fund/daily_stat/"
WBASE = os.path.join(SNAP_DIR, "wallet_base.json")


def acct_balance(adv, days=3):
    """账户余额（官方日结 balance，单位元，T+1）。返回 (balance, date) 或 (None, None)"""
    t1 = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
    t0 = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
    r = call(FUND, {"advertiser_id": adv, "start_date": t0, "end_date": t1})
    lst = ((r.get("data") or {}).get("list") or []) if r.get("code") == 0 else []
    if not lst:
        return None, None
    lst.sort(key=lambda x: str(x.get("date") or ""))
    x = lst[-1]
    return float(x.get("balance") or 0), str(x.get("date") or "")


def wallet_line(adv, cost_today):
    """共享钱包余额估算（API 无「资金共享」权限点）
    维护一本流水账：balance 每小时按新增消耗递减，跨天自动续算。
    wallet_base.json 里 base/base_at 是用户后台截图的锚点。"""
    try:
        st = json.load(open(WBASE, encoding="utf-8"))
    except Exception:
        return None
    today = datetime.now().strftime("%Y-%m-%d")
    bal = float(st.get("balance") or 0)
    lastc = float(st.get("last_cost") or 0)
    lastd = st.get("last_date") or ""
    delta = (cost_today - lastc) if lastd == today else cost_today
    delta = max(0.0, delta)
    est = bal - delta
    base = float(st.get("base") or bal)
    st.update({"balance": round(est, 2), "last_cost": round(cost_today, 2),
               "last_date": today, "updated": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
    try:
        json.dump(st, open(WBASE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    except Exception:
        pass
    return {"base": base, "at": st.get("base_at") or "", "est": est, "since": delta}


now = datetime.now()
nows = now.strftime("%Y-%m-%d %H:%M:%S")

# 防止并发重跑（手动跑 + 定时跑撞车会把共享钱包台账重复扣减）
LOCK = os.path.join(SNAP_DIR, "run.lock")
if os.path.exists(LOCK) and time.time() - os.path.getmtime(LOCK) < 900:
    print("另一轮巡检 %.0f 秒前刚启动，本次跳过，避免重复扣账" % (time.time() - os.path.getmtime(LOCK)))
    sys.exit(0)
try:
    open(LOCK, "w").write(str(os.getpid()))
except Exception:
    pass

day0 = now.strftime("%Y-%m-%d 00:00:00")
yest = now - timedelta(days=1)
y0 = yest.strftime("%Y-%m-%d 00:00:00")
yn = yest.strftime("%Y-%m-%d %H:%M:%S")
p3_0 = (now - timedelta(days=3)).strftime("%Y-%m-%d 00:00:00")
p3_1 = yest.strftime("%Y-%m-%d 23:59:59")

last = {}
if os.path.exists(LAST):
    try:
        last = json.load(open(LAST, encoding="utf-8"))
    except Exception:
        last = {}

lines = ["【千川巡检 %s】" % nows]
snap = {"time": nows, "accts": {}}
brief_refs = []

for cfg in ACCOUNTS:
    adv, alias, warn = cfg["adv"], cfg["alias"], cfg["warn"]
    acct_brief = []
    tot, err = report(adv, day0, nows, [])
    if err:
        lines.append("")
        lines.append("%s 拉取失败：%s" % (alias, err))
        brief_refs.append("%s\n%s 拉取失败：%s" % ("【%s】" % alias, alias, err))
        continue
    ts = sum(v(x["metrics"], "stat_cost") for x in tot)
    tg = sum(v(x["metrics"], "total_pay_order_gmv_include_coupon_for_roi2") for x in tot)
    tn = sum(v(x["metrics"], "total_pay_order_count_for_roi2") for x in tot)
    troi = (tot[0]["metrics"].get("total_prepay_and_pay_order_roi2", {}) or {}).get("Value", 0) if tot else 0
    ts = round(ts, 2)
    tg = round(tg, 2)
    tn = int(tn or 0)

    ytot, _ = report(adv, y0, yn, [])
    ys = sum(v(x["metrics"], "stat_cost") for x in ytot)
    yg = sum(v(x["metrics"], "total_pay_order_gmv_include_coupon_for_roi2") for x in ytot)

    ads, _ = report(adv, day0, nows, ["ad_id"])
    hrs, _ = report(adv, day0, nows, ["stat_time_hour"], hour=True)
    hist, _ = report(adv, p3_0, p3_1, ["ad_id"])
    pm = plans(adv)

    a = []
    for x in ads:
        aid = str(x["dimensions"]["ad_id"]["ValueStr"])
        a.append({"id": aid, "cost": v(x["metrics"], "stat_cost"),
                  "gmv": v(x["metrics"], "total_pay_order_gmv_include_coupon_for_roi2"),
                  "roi": v(x["metrics"], "total_prepay_and_pay_order_roi2"),
                  "name": (pm.get(aid) or {}).get("name") or aid,
                  "roi_goal": (pm.get(aid) or {}).get("roi", ""),
                  "budget": (pm.get(aid) or {}).get("budget", "")})
    # 近3日（不含今日）每计划 ROI
    h = {}
    for x in hist:
        aid = str(x["dimensions"]["ad_id"]["ValueStr"])
        d3 = h.setdefault(aid, {"c": 0.0, "g": 0.0})
        d3["c"] += v(x["metrics"], "stat_cost")
        d3["g"] += v(x["metrics"], "total_pay_order_gmv_include_coupon_for_roi2")

    # v3.5.6：全域 + 乘方是两个 topic，同一小时会各返一行，
    # 直接 sorted 会让「近3小时」出现两个 03:00（原样 02:00 24 / 03:00 7 / 03:00 1）。
    # 必须按小时聚合求和再取最后三格。
    _hm = {}
    for x in hrs:
        hh = x["dimensions"]["stat_time_hour"]["ValueStr"]
        _hm[hh] = _hm.get(hh, 0.0) + v(x["metrics"], "stat_cost")
    hourly = sorted([{"h": k, "cost": c} for k, c in _hm.items()], key=lambda z: z["h"])

    lines.append("")
    head = "━━ %s (%s)" % (alias, adv)
    if warn:
        head += " 警戒线%.1f ━━" % warn
    else:
        head += " ━━"
    lines.append(head)
    lines.append("今日 00:00-%s ｜ 消耗 %.2f ｜ 成交 %.2f ｜ ROI %.2f"
                 % (nows[11:16], ts, tg, troi or 0))
    if warn:
        if (troi or 0) >= warn:
            lines.append("✅ 账户整体高于警戒线 %.1f（余量 %+.2f）" % (warn, (troi or 0) - warn))
        else:
            lines.append("⛔ 账户整体低于警戒线 %.1f（差 %.2f）" % (warn, warn - (troi or 0)))
    if ys:
        lines.append("昨日同期 ｜ 消耗 %.2f ｜ 成交 %.2f ｜ ROI %.2f ｜ 消耗%+.0f%% 成交%+.0f%%"
                     % (ys, yg, (yg / ys if ys else 0), (ts / ys - 1) * 100,
                        (tg / yg - 1) * 100 if yg else 0))
    lines.append("在投 %d 条，今日有消耗 %d 条" % (len(pm), len([x for x in a if x["cost"] > 0])))
    if hourly[-3:]:
        lines.append("近3小时：" + " / ".join("%s %.0f" % (t["h"][-5:], t["cost"]) for t in hourly[-3:]))

    bal_note = ""
    if cfg.get("bal") == "cash":
        bv, bd = acct_balance(adv)
        if bv is None:
            bal_note = "余额取不到"
        elif bv <= 0.01:
            bal_note = "余额已于%s清零，今日仍耗%.0f（应已充值/授信）" % (bd[5:], ts)
            lines.append("💰 账户余额 0.00（%s 日结已清零）｜ 今日仍消耗 %.0f 元"
                         % (bd, ts))
            lines.append("   → 说明今天已充值或在用授信，实际余额请以千川后台为准（API 只有 T+1 日结）")
        else:
            est = max(0.0, bv - ts)
            bal_note = "余额%.0f(%s结)－耗%.0f≈剩%.0f" % (bv, bd[5:], ts, est)
            if est < 500:
                bal_note += " ⚠️低"
                lines.append("💰 账户余额 %.2f 元（%s 官方日结）｜ 今日已耗 %.0f ｜ 预估剩 %.2f  ⚠️ 余额偏低，注意充值"
                             % (bv, bd, ts, est))
            else:
                lines.append("💰 账户余额 %.2f 元（%s 官方日结）｜ 今日已耗 %.0f ｜ 预估剩 %.2f"
                             % (bv, bd, ts, est))
    if cfg.get("bal") == "wallet":
        wt = wallet_line(adv, ts)
        if wt:
            bal_note = "共享钱包≈%.0f" % wt["est"] + (" ⚠️低" if wt["est"] < 3000 else "")
            lines.append("💰 共享钱包余额 ≈ %.2f 元（锚点 %.2f @ %s，本轮新增消耗 %.0f）%s"
                         % (wt["est"], wt["base"], wt["at"], wt["since"],
                            "  ⚠️ 余额偏低" if wt["est"] < 3000 else ""))

    if not warn:
        # ── 示例账户E专用：只看有没有成交 + 有没有新潜力计划开始消耗 ──
        bl = ["【%s】%s" % (alias, nows[11:16])]
        if tn > 0:
            bl.append("✅ 今日已出单 %d 单 ｜ 成交 %.0f ｜ 消耗 %.0f ｜ ROI %.2f"
                      % (tn, tg, ts, troi or 0))
            lines.append("✅ 今日已出单 %d 单 ｜ 成交 %.0f ｜ ROI %.2f" % (tn, tg, troi or 0))
        else:
            bl.append("⛔ 今日仍 0 成交 ｜ 已消耗 %.0f 元" % ts)
            lines.append("⛔ 今日仍 0 成交，已燃烧 %.0f 元" % ts)
        new_cut = (now - timedelta(days=3)).strftime("%Y-%m-%d")
        fresh = sorted([x for x in a if x["cost"] >= 0.5 and cdate(x["name"]) >= new_cut],
                       key=lambda x: -x["cost"])
        if fresh:
            bl.append("新计划开始消耗（近3天建，共 %d 条）：" % len(fresh))
            for x in fresh[:5]:
                tag = "已出单" if x["gmv"] > 0 else "0成交"
                cst = ("%.0f" % x["cost"]) if x["cost"] >= 10 else ("%.1f" % x["cost"])
                bl.append("   · %s 消耗%s 成交%.0f（%s）" % (short(x["name"], 18), cst, x["gmv"], tag))
                lines.append("   🆕 %s 消耗%.2f 成交%.2f ROI%.2f（%s）"
                             % (short(x["name"], 22), x["cost"], x["gmv"], x["roi"], tag))
        else:
            bl.append("近3天新建计划暂无开始消耗")
        if ts >= 200 and tn == 0:
            bl.append("⚠️ 累计消耗已超 200 元仍无成交，建议压预算或停表")
        brief_refs.append("\n".join(bl))
        snap["accts"][str(adv)] = {"alias": alias, "cost": ts, "gmv": tg, "roi": troi or 0,
                                   "ads": [{"id": x["id"], "cost": x["cost"]} for x in a]}
        time.sleep(2)
        continue

    # 分档
    live = [x for x in a if x["cost"] > 0]
    above = sorted([x for x in live if (x["roi"] or 0) >= warn], key=lambda x: -x["cost"])
    below = sorted([x for x in live if (x["roi"] or 0) < warn], key=lambda x: -x["cost"])
    ac = sum(x["cost"] for x in above)
    bc = sum(x["cost"] for x in below)
    gap = sum(warn * x["cost"] - x["gmv"] for x in below)

    mark = "✅" if (troi or 0) >= warn else "⛔"
    acct_brief.insert(0, "%s %s ROI%.2f（警戒%.1f）消耗%.0f 成交%.0f｜高%d条占%.0f%% / 低%d条占%.0f%% 缺口%.0f"
                      % (alias, mark, troi or 0, warn, ts, tg, len(above),
                         ac / ts * 100 if ts else 0, len(below),
                         bc / ts * 100 if ts else 0, max(0.0, gap)))
    acct_brief.insert(0, "【%s】%s" % (alias, nows[11:16]))
    if bal_note:
        acct_brief[1] += "｜" + bal_note
    brief_refs.append("\n".join(acct_brief))

    lines.append("高于警戒线 %d 条（占消耗 %.0f%%）：" % (len(above), ac / ts * 100 if ts else 0))
    if above:
        for x in above[:6]:
            lines.append("   ✅ %s ｜消耗%.0f 成交%.0f ROI%.2f（目标%s）"
                         % (short(x["name"], 24), x["cost"], x["gmv"], x["roi"], x["roi_goal"]))
        if len(above) > 6:
            lines.append("   …另 %d 条" % (len(above) - 6))
    else:
        lines.append("   （无）")

    lines.append("低于警戒线 %d 条（占消耗 %.0f%%，合计缺口 %.0f 元/考核成交）："
                 % (len(below), bc / ts * 100 if ts else 0, max(0.0, gap)))
    # 归因（按缺口从大到小看影响）
    below.sort(key=lambda x: -(warn * x["cost"] - x["gmv"]))
    mat_budget = 3   # 每账户最多深挖 3 条素材
    mat_used = shown = 0
    tiny_n, tiny_c, tiny_gap = 0, 0.0, 0.0
    min_show = max(30.0, ts * 0.01)
    for x in below:
        xgap = max(0.0, warn * x["cost"] - x["gmv"])
        if x["cost"] < min_show:
            tiny_n += 1
            tiny_c += x["cost"]
            tiny_gap += xgap
            continue
        if shown >= 8:
            continue
        shown += 1
        hh = h.get(x["id"]) or {}
        prev3 = (hh["g"] / hh["c"]) if hh.get("c") else None
        cd = cdate(x["name"])
        newp = bool(cd) and cd >= (now - timedelta(days=3)).strftime("%Y-%m-%d")
        if newp:
            kind = "C 学习期"
            why = "创建于 %s，仍在学习期，先控预算别放量" % cd
        elif prev3 is not None and prev3 < warn:
            kind = "A 结构性"
            why = "近3日 ROI 合计 %.2f（持续低于%.1f），不是今天才掉，是这条计划本身跑不上来 → 建议降预算或停" % (prev3, warn)
        elif prev3 is not None:
            kind = "B 今日掉档"
            why = "近3日 ROI 合计 %.2f（达标），今日掉到 %.2f → 大概率素材/流量波动" % (prev3, x["roi"])
        else:
            kind = "C 学习期"
            why = "近3日无稳定数据"
        lines.append("   ⛔ %s ｜消耗%.0f 成交%.0f ROI%.2f 缺口%.0f（%s）"
                     % (short(x["name"], 24), x["cost"], x["gmv"], x["roi"], xgap, kind))
        lines.append("      → " + why)
        bnote = "近3日%.2f" % prev3 if prev3 is not None else "无历史"

        # 对 B 类、且消耗较大，深挖素材
        if kind.startswith("B") and mat_used < mat_budget and x["cost"] >= max(60.0, ts * 0.05):
            mat_used += 1
            ms = mat_list(adv, x["id"])
            tot_m = sum(m["cost"] for m in ms) or 0
            active = sorted([m for m in ms if m["cost"] > 0], key=lambda z: -z["cost"])
            if active and tot_m > 0:
                eff = low_eff(adv, [m["mid"] for m in active])
                lines.append("      计划内素材 %d 条（有消耗 %d 条），今日消耗分布："
                             % (len(ms), len(active)))
                for m in active[:4]:
                    flag = "｜平台低效" if m["mid"] in eff else ""
                    mk = "（已删/不可投）" if m["status"] in ("DELETED", "AUDIT_DENY") else ""
                    lines.append("        · %.0f（%.0f%%）%s%s%s"
                                 % (m["cost"], m["cost"] / tot_m * 100, m["title"], mk, flag))
                top = active[0]
                share = top["cost"] / tot_m * 100
                if top["mid"] in eff:
                    lines.append("        ⇒ 消耗最集中的那条被平台标记为低效素材，建议删掉这条")
                    mat_note = "最集中素材被平台判低效，建议删"
                elif share >= 55:
                    lines.append("        ⇒ %.0f%% 预算压在 1 条素材上，计划掉档大概率是这条带不动 → 建议删/换这条，再看 1-2 天" % share)
                    mat_note = "%.0f%%预算压在1条素材，建议删/换该素材" % share
                else:
                    lines.append("        ⇒ 预算分散在多条素材（最高仅 %.0f%%），不是单条素材拖的，属计划层面问题，优先动预算/目标ROI" % share)
                    mat_note = "素材分散(最高%.0f%%)，非素材问题" % share
            else:
                lines.append("      （该计划今日无素材级消耗数据）")
                mat_note = "无素材级数据"
        else:
            mat_note = ""
        if shown <= 3:
            acct_brief.append("   ⛔ %s 消耗%.0f/成交%.0f/ROI%.2f %s（%s）%s"
                              % (short(x["name"], 20), x["cost"], x["gmv"], x["roi"], kind, bnote,
                                 ("｜" + mat_note) if mat_note else ""))

    if tiny_n:
        lines.append("   另有 %d 条小额计划（单条消耗<%.0f），合计消耗 %.0f，缺口 %.0f"
                     % (tiny_n, min_show, tiny_c, tiny_gap))

    rest = len(below) - shown - tiny_n
    if rest > 0:
        lines.append("   …另有 %d 条未展开，见快照文件" % rest)

    # 突增
    prev = (last.get("accts") or {}).get(str(adv)) or {}
    prev_ads = {x["id"]: x["cost"] for x in prev.get("ads", [])}
    if prev_ads:
        jump = sorted([(x["cost"] - prev_ads.get(x["id"], 0), x) for x in live],
                      key=lambda t: -t[0])
        jump = [(dc, x) for dc, x in jump if dc >= 80]
        if jump:
            lines.append("🟠 本轮增量≥80：")
            for dc, x in jump[:3]:
                lines.append("   %s +%.0f（累计%.0f ROI%.2f）"
                             % (short(x["name"], 22), dc, x["cost"], x["roi"]))

    snap["accts"][str(adv)] = {"alias": alias, "cost": ts, "gmv": tg, "roi": troi or 0,
                               "warn": warn,
                               "ads": [{"id": x["id"], "cost": x["cost"]} for x in a]}
    time.sleep(2)

# 断档提示：睡眠/关机导致漏跑的，首条消息顶上说明
try:
    _lt = datetime.strptime(str(last.get("time") or ""), "%Y-%m-%d %H:%M:%S")
    gaph = (now - _lt).total_seconds() / 3600.0
except Exception:
    gaph = 0.0
if gaph >= 2 and brief_refs:
    note = "⚠️ 上轮 %s，中断 %.0f 小时（睡眠/关机期间未推送）" % (str(last.get("time"))[5:16], gaph)
    brief_refs[0] = note + "\n" + brief_refs[0]
    lines.insert(1, note)

json.dump(snap, open(LAST, "w"), ensure_ascii=False, indent=1)
json.dump(snap, open(os.path.join(SNAP_DIR, "snap_%s.json" % now.strftime("%m%d_%H%M")), "w"),
          ensure_ascii=False, indent=1)
txt = "\n".join(lines)
open(os.path.join(SNAP_DIR, "report_%s.txt" % now.strftime("%m%d_%H%M")), "w").write(txt)

brief = "\n\n".join(brief_refs)
brief += ("\n\n口径：消耗=整体消耗，成交=整体成交金额(含优惠券)，"
          "ROI=整体支付ROI＝成交÷消耗（与千川后台一致，差异只是快照时间 %s）" % nows[11:19])
brief_path = os.path.join(SNAP_DIR, "brief_%s.txt" % now.strftime("%m%d_%H%M"))
open(brief_path, "w").write(brief)
open(os.path.join(SNAP_DIR, "brief_latest.txt"), "w").write(brief)

# 每账户一条消息，按 ACCOUNTS 顺序落成独立文件，供 push_each.sh 逐条发送
msg_files = []
for i, b in enumerate(brief_refs, 1):
    fp = os.path.join(SNAP_DIR, "msg_%d.txt" % i)
    open(fp, "w").write(b + "\n\n" + "口径：消耗=整体消耗，成交=整体成交金额(含优惠券)，ROI=成交÷消耗；快照 %s" % nows[11:19])
    msg_files.append(fp)
json.dump(msg_files, open(os.path.join(SNAP_DIR, "msg_files.json"), "w"), ensure_ascii=False)

print(txt)
print("\n\n========== 飞书精简版（每账户一条，共 %d 条）==========\n" % len(brief_refs))
print(brief)
