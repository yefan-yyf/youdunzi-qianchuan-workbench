#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按天归档千川全域投放数据 → daily/YYYY-MM-DD.json

为什么要有这个文件
  看板的数是从千川接口现拉的，只活在内存缓存里，服务一重启就空。
  服务器一旦到期/重装，历史数据就跟着没了。这里每天把「昨日」的账户级 +
  计划级数据落成一份 JSON：一天一个文件，同一天重拉只覆盖不追加，
  存储层面天然去重。

定案规则（与 T+7 回传对齐）
  距今 < 8 天的日期，每晚重拉覆盖（数字还会变）；
  距今 >= 8 天，标记 finalized=true，之后不再改动，除非显式 --force。

用法
  python3 archive.py                       # 归档昨天 + 重刷近 7 天未定案
  python3 archive.py 2026-11-20            # 只归档这一天
  python3 archive.py 2026-11-17 2026-11-23 # 区间回补（含首尾）
  python3 archive.py --status              # 看归档现状
  python3 archive.py --force 2026-11-20    # 强制重拉（已定案也改）

口径与看板完全一致（见 board.py）
  data_topic=SITE_PROMOTION_PRODUCT_AD 必传，order_by 必传，缺一个报 40000
  净成交字段带 _1h 后缀：total_order_settle_amount_for_roi2_1h 等

注意：需要在服务器上跑（token.json 只在线上），本机没有授权会失败。
"""
import os
import sys
import json
import time
import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (HERE, "/opt/qc_monitor/qc"):
    if os.path.isdir(_p) and _p not in sys.path:
        sys.path.append(_p)

import qc_api  # noqa: E402
import acct    # noqa: E402

REP = "/open_api/v1.0/qianchuan/report/uni_promotion/data/get/"

# ── v3.0 乘方 / 全域双 topic ────────────────────────────────────────────
# 乘方是独立 data_topic，不是全域的参数升级；两者互不重叠，相加才是账户全部。
TOPIC_UNI = "SITE_PROMOTION_PRODUCT_AD"
PLAN_LIST = "/open_api/v1.0/qianchuan/uni_promotion/list/"
TOPIC_CF = "OVERALL_ROI_PRODUCT_PROJECT"
SCENES = ("uni", "cf")
COST_OF = {"uni": "stat_cost", "cf": "stat_cost_for_roi2"}   # ⚠️ 消耗字段名两个 topic 不同

MET_BASE = [
    "total_pay_order_gmv_include_coupon_for_roi2",
    "total_prepay_and_pay_order_roi2",
    "total_pay_order_count_for_roi2",
    "total_order_settle_amount_for_roi2_1h",
    "total_order_settle_count_for_roi2_1h",
    "total_prepay_and_pay_settle_roi2_1h",
    "total_cost_per_pay_order_settle_for_roi2_1h",
    "total_order_settle_amount_for_roi2_7d",
    "total_order_settle_count_for_roi2_7d",
    "total_prepay_and_pay_settle_roi2_7d",
    # v3.0 乘方口径
    "total_prepay_and_pay_settle_overall_roi2_1h",     # 综合营销ROI
    "stat_cost_for_overall_roi2",                      # 综合成本 = 消耗 + 佣金
    "shop_estimated_comission_cost",                   # 预估达人佣金
]

DAILY = os.environ.get("QC_ARCHIVE_DIR") or os.path.join(HERE, "daily")
SNAP_DIR = os.environ.get("QC_ARCHIVE_SNAP") or os.environ.get("QC_BOARD_SNAP") \
    or "/opt/qc_monitor/qc/monitor"
FINAL_DAYS = 8            # 距今天数 >= 8 视为定案
REFRESH_DAYS = 7          # 每晚重刷最近 7 天
VER = 1


def _val(metrics, key):
    v = (metrics or {}).get(key) or {}
    return float(v.get("Value") or 0)


def _blank():
    """一格空数据：账户级 / 分时 / 类型明细共用"""
    return {"cost": 0.0, "gmv": 0.0, "net_gmv": 0.0, "net_orders": 0,
            "pay_orders": 0, "gmv_7d": 0.0, "orders_7d": 0,
            "commission": 0.0, "overall_cost": 0.0}


def _add(box, m):
    """把一行 metrics 累加进一个格"""
    box["cost"] += _val(m, "stat_cost")
    box["gmv"] += _val(m, "total_pay_order_gmv_include_coupon_for_roi2")
    box["net_gmv"] += _val(m, "total_order_settle_amount_for_roi2_1h")
    box["net_orders"] += _val(m, "total_order_settle_count_for_roi2_1h")
    box["pay_orders"] += _val(m, "total_pay_order_count_for_roi2")
    box["gmv_7d"] += _val(m, "total_order_settle_amount_for_roi2_7d")
    box["orders_7d"] += _val(m, "total_order_settle_count_for_roi2_7d")
    box["commission"] += _val(m, "shop_estimated_comission_cost")
    box["overall_cost"] += _val(m, "stat_cost_for_overall_roi2")


def _fin(c):
    """收口：四舍五入 + 派生 ROI（综合ROI 优先拿综合成本做分母）"""
    d = dict(c)
    for k in ("cost", "gmv", "net_gmv", "gmv_7d", "commission", "overall_cost"):
        d[k] = round(float(d.get(k) or 0), 2)
    for k in ("net_orders", "pay_orders", "orders_7d"):
        d[k] = int(round(float(d.get(k) or 0)))
    c0 = d["cost"]
    d["roi"] = round(d["gmv"] / c0, 2) if c0 else 0.0
    d["net_roi"] = round(d["net_gmv"] / c0, 2) if c0 else 0.0
    d["roi_7d"] = round(d["gmv_7d"] / c0, 2) if c0 else 0.0
    oc = d["overall_cost"]
    d["overall_roi"] = round(d["net_gmv"] / oc, 2) if oc else d["net_roi"]
    return d


def _dims_of(dims, scene):
    """乘方 topic 没有 stat_time_hour，对应维度叫 range_stat_time_hour（返回体里两个都会带）"""
    if scene == "cf" and "stat_time_hour" in dims:
        return ["range_stat_time_hour" if d == "stat_time_hour" else d for d in dims]
    return dims


def _rep(adv, start, end, dims, page=1, gran="STAT_TIME_GRANULARITY_DAILY", scene="uni"):
    cost_key = COST_OF[scene]
    params = {
        "advertiser_id": adv,
        "start_time": start,
        "end_time": end,
        "time_granularity": gran,
        "data_topic": TOPIC_CF if scene == "cf" else TOPIC_UNI,
        "dimensions": _dims_of(dims, scene),
        "metrics": [cost_key] + MET_BASE,
        "filters": [],
        "order_by": [{"type": 2, "field": cost_key}],
        "page": page,
        "page_size": 100,
    }
    last = None
    for i in range(5):
        r = qc_api.get(REP, params)
        code = r.get("code")
        if code == 0:
            d = r.get("data") or {}
            rows = d.get("rows") or []
            for x in rows:
                m = x.get("metrics") or {}
                if cost_key != "stat_cost" and cost_key in m:
                    m["stat_cost"] = m.get(cost_key)     # 归一化，上层只认 stat_cost
                x["_scene"] = scene
            return rows, d.get("page_info") or {}
        last = "code=%s %s" % (code, str(r.get("message"))[:100])
        # 40100 是「接口总频控」（全体开发者共享），硬重试会被升级成分钟级/天级惩罚
        if code == 40100:
            time.sleep(3.0 + i * 3.0)      # 总频控是共享的，等太久会拖垮整轮归档
            continue
        # 40000 参数 / 50000 服务端 / 51010 超时 / 400153 偶发（实测重跑即好）
        if code in (40000, 50000, 51010, 400153):
            time.sleep(2.5 + i * 3.0)
            continue
        break
    raise RuntimeError(last or "取数失败")


def _rep_all(adv, start, end, dims, gran="STAT_TIME_GRANULARITY_DAILY"):
    """两个 topic 一起拉，合并返回（每行带 _scene）。单个失败不拖垮另一半。"""
    rows, errs = [], []
    for idx, sc in enumerate(SCENES):
        if idx:
            time.sleep(0.6)
        try:
            r, _pi = _rep(adv, start, end, dims, 1, gran, sc)
            rows.extend(r)
        except Exception as e:
            errs.append("%s:%s" % ("乘方" if sc == "cf" else "全域", str(e)[:60]))
    if errs:
        raise RuntimeError("；".join(errs))
    return rows


def _rep_paged(adv, start, end, dims, scene="uni"):
    """分页取全（计划级一天可能 >100 行，漏页会少算）"""
    rows, page = [], 1
    while True:
        r, pi = _rep(adv, start, end, dims, page, scene=scene)
        rows.extend(r)
        total = int(pi.get("total_page") or 1)
        if page >= total or not r:
            break
        page += 1
        time.sleep(1.2)
    return rows


def _rep_paged_all(adv, start, end, dims):
    """两个 topic 分别分页拉全，合并"""
    rows, errs = [], []
    for idx, sc in enumerate(SCENES):
        if idx:
            time.sleep(0.6)
        try:
            rows.extend(_rep_paged(adv, start, end, dims, sc))
        except Exception as e:
            errs.append("%s:%s" % ("乘方" if sc == "cf" else "全域", str(e)[:60]))
    if errs:
        raise RuntimeError("；".join(errs))
    return rows


def _plan_meta(adv):
    try:
        with open(os.path.join(SNAP_DIR, "plans_%d.json" % adv), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _plan_list(adv, max_pages=6):
    """计划列表（全域 + 乘方）→ {ad_id: {name, goal, budget, opt, scene}}

    巡检写的 plans_<adv>.json 只有全域、且没有目标ROI，所以归档侧自己拉一份。
    目标ROI 是成本保障公式的必需项（总出价金额 = GMV/目标ROI - 佣金）。
    """
    out = {}
    for scene, key in (("uni", "UNI_PROJECT"), ("cf", "OVERALL_PROJECT")):
        page = 1
        while page <= max_pages:
            r = None
            for i in range(3):
                r = qc_api.get(PLAN_LIST, {
                    "advertiser_id": adv, "adlab_scene": key,
                    "marketing_goal": "VIDEO_PROM_GOODS",
                    "page": page, "page_size": 100})
                if r.get("code") not in (40100, 40110):
                    break
                time.sleep(4 + i * 4)
            if not r or r.get("code") != 0:
                break
            d = r.get("data") or {}
            for it in d.get("ad_list") or []:
                ai = it.get("ad_info") or it
                aid = str(ai.get("id") or "")
                if not aid:
                    continue
                out[aid] = {"name": ai.get("name"), "goal": ai.get("roi2_goal"),
                            "budget": ai.get("budget"), "opt": ai.get("opt_status"),
                            "scene": scene}
            pi = d.get("page_info") or {}
            if page >= (pi.get("total_page") or 1):
                break
            page += 1
            time.sleep(1.0)
        time.sleep(0.6)
    return out

def _bounds(d):
    return d + " 00:00:00", d + " 23:59:59"


def _path(d):
    return os.path.join(DAILY, d + ".json")


IDX = os.path.join(DAILY, "_index.json")


def _index_load():
    try:
        with open(IDX, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _index_put(d, info):
    idx = _index_load()
    idx[d] = info
    try:
        tmp = IDX + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(idx, f, ensure_ascii=False, indent=1, sort_keys=True)
        os.replace(tmp, IDX)
    except Exception as e:
        sys.stderr.write("[archive] 索引写入失败 %s\n" % e)


def reindex():
    """不调接口，只给已有归档补内容指纹、重建 _index.json（一次性/修复用）"""
    os.makedirs(DAILY, exist_ok=True)
    idx = {}
    for fn in sorted(os.listdir(DAILY)):
        if not fn.endswith(".json") or fn.startswith("_"):
            continue
        p = os.path.join(DAILY, fn)
        try:
            with open(p, encoding="utf-8") as f:
                j = json.load(f)
        except Exception as e:
            print("跳过 %s：%s" % (fn, e))
            continue
        dd = j.get("date") or fn[:-5]
        h = _hash_of(dd, j)
        if j.get("hash") != h:
            j["hash"] = h
            tmp = p + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(j, f, ensure_ascii=False, indent=1)
            os.replace(tmp, p)
        idx[dd] = {"hash": h, "mtime": int(os.path.getmtime(p)), "size": os.path.getsize(p),
                   "accts": sorted((j.get("accts") or {}).keys()),
                   "finalized": bool(j.get("finalized")),
                   "incomplete": bool(j.get("incomplete"))}
    try:
        tmp = IDX + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(idx, f, ensure_ascii=False, indent=1, sort_keys=True)
        os.replace(tmp, IDX)
    except Exception as e:
        sys.stderr.write("索引写入失败 %s\n" % e)
    print("已重建索引：%d 天" % len(idx))
    return 0


_HASH_KEYS = ("cost", "gmv", "net_gmv", "net_orders", "pay_orders", "gmv_7d", "orders_7d")


def _hash_of(d, j):
    """一天的「内容指纹」——只算钱和单数，不算计划名/别名/排序。

    踩过：一开始把计划名和「按消耗排序后的列表」一起 hash，结果改个计划名、
    或两条计划消耗相同导致顺序不同，指纹就变，用户被要求重复导出。
    """
    import hashlib
    accts = {}
    for adv, a in sorted((j.get("accts") or {}).items()):
        row = [round(float(a.get(k) or 0), 2) for k in _HASH_KEYS]
        # v3.0：把乘方消耗也算进指纹。否则「全域搬到乘方、总量没变」这种情况
        # 指纹不变，用户就永远不会被提示重新导出
        row.append(round(float(((a.get("sc") or {}).get("cf") or {}).get("cost") or 0), 2))
        accts[adv] = row
    plans = {}
    for adv, lst in sorted((j.get("plans") or {}).items()):
        plans[adv] = sorted([[str(p.get("id"))] +
                             [round(float(p.get(k) or 0), 2) for k in
                              ("cost", "gmv", "net_gmv", "gmv_7d")] +
                             [int(p.get(k) or 0) for k in
                              ("net_orders", "pay_orders", "orders_7d")]
                             for p in lst])
    core = {"date": d, "accts": accts, "plans": plans}
    return hashlib.sha256(
        json.dumps(core, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def _is_finalized(d, today=None):
    today = today or datetime.date.today()
    dd = datetime.datetime.strptime(d, "%Y-%m-%d").date()
    return (today - dd).days >= FINAL_DAYS


def _incomplete_file(p):
    """已定案但当时有一段没取到 → 允许再补一次，别把残缺数据当定案"""
    try:
        with open(p, encoding="utf-8") as f:
            return bool(json.load(f).get("incomplete"))
    except Exception:
        return True


def archive_day(d, force=False, quiet=False):
    """归档单日。返回 (状态, 说明)；状态 ∈ created / refreshed / skipped / error"""
    os.makedirs(DAILY, exist_ok=True)
    p = _path(d)
    exists = os.path.exists(p)
    finalized = _is_finalized(d)

    if finalized and exists and not force and not _incomplete_file(p):
        return "skipped", "已定案"

    start, end = _bounds(d)
    out = {
        "date": d,
        "ver": VER,
        "fetched": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "finalized": finalized,
        "range": {"start": start, "end": end},
        "src": "api:report/uni_promotion/data/get",
        "metric_note": ("cost=整体消耗 cost；gmv=含券成交额；net_gmv/net_orders=净成交(字段 *_1h)；"
                        "pay_orders=整体支付单；gmv_7d/orders_7d=7日结算；roi=gmv/cost；net_roi=net_gmv/cost"),
        "accts": {},
        "plans": {},
        "totals": {"cost": 0.0, "gmv": 0.0, "net_gmv": 0.0, "net_orders": 0,
                   "pay_orders": 0, "gmv_7d": 0.0, "orders_7d": 0},
        "errors": [],
    }

    accounts = acct.all()
    for cfg in accounts:
        adv = int(cfg["adv"])
        short = cfg.get("short") or cfg.get("alias") or str(adv)
        try:
            rows = _rep_all(adv, start, end, [])
            acc = {s: _blank() for s in SCENES}
            for x in rows:
                _add(acc[x.get("_scene") or "uni"], x.get("metrics") or {})
            sc_detail = {s: _fin(acc[s]) for s in SCENES}
            tot = _fin({k: sum(acc[s][k] for s in SCENES) for k in acc["uni"]})
            out["accts"][str(adv)] = {
                "alias": cfg.get("alias"), "short": short, "warn": cfg.get("warn"),
                "cost": tot["cost"], "gmv": tot["gmv"],
                "net_gmv": tot["net_gmv"], "net_orders": tot["net_orders"],
                "pay_orders": tot["pay_orders"],
                "gmv_7d": tot["gmv_7d"], "orders_7d": tot["orders_7d"],
                "roi": tot["roi"], "net_roi": tot["net_roi"], "roi_7d": tot["roi_7d"],
                "sc": sc_detail,
            }
            t = out["totals"]
            t["cost"] += tot["cost"]
            t["gmv"] += tot["gmv"]
            t["net_gmv"] += tot["net_gmv"]
            t["net_orders"] += tot["net_orders"]
            t["pay_orders"] += tot["pay_orders"]
            t["gmv_7d"] += tot["gmv_7d"]
            t["orders_7d"] += tot["orders_7d"]
        except Exception as e:
            out["accts"][str(adv)] = {"alias": cfg.get("alias"), "short": short,
                                      "cost": None, "err": str(e)[:120]}
            out["errors"].append("%s 账户级：%s" % (short, str(e)[:100]))
        time.sleep(0.5)

        # 分时 24 点：单日查询要画小时曲线，必须存下来（多日查询用不到，一并存）
        try:
            hrows = _rep_all(adv, start, end, ["stat_time_hour"],
                             gran="STAT_TIME_GRANULARITY_HOURLY")
            hours = [_blank() for _ in range(24)]
            hsc = {s: [_blank() for _ in range(24)] for s in SCENES}
            for x in hrows:
                hs = ((x.get("dimensions") or {}).get("stat_time_hour") or {}).get("ValueStr") or ""
                try:
                    h = int(hs[11:13])
                except Exception:
                    continue
                if not 0 <= h < 24:
                    continue
                mm = x.get("metrics") or {}
                _add(hours[h], mm)
                _add(hsc[x.get("_scene") or "uni"][h], mm)
            out["accts"][str(adv)]["hourly"] = [_fin(z) for z in hours]
            out["accts"][str(adv)]["hourly_sc"] = {s: [_fin(z) for z in hsc[s]]
                                                   for s in SCENES}
        except Exception as e:
            if str(adv) in out["accts"]:
                out["accts"][str(adv)]["hourly"] = []
            out["errors"].append("%s 分时：%s" % (short, str(e)[:100]))
        time.sleep(0.4)

        try:
            adrows = _rep_paged_all(adv, start, end, ["ad_id"])
            meta = _plan_list(adv)          # 含 goal（目标ROI），成本保障要用
            if not meta:
                meta = _plan_meta(adv)
            plist = []
            for x in adrows:
                aid = str(((x.get("dimensions") or {}).get("ad_id") or {}).get("ValueStr") or "")
                if not aid:
                    continue
                mm = x.get("metrics") or {}
                c = _val(mm, "stat_cost")
                g = _val(mm, "total_pay_order_gmv_include_coupon_for_roi2")
                ng = _val(mm, "total_order_settle_amount_for_roi2_1h")
                ncnt = _val(mm, "total_order_settle_count_for_roi2_1h")
                pcnt = _val(mm, "total_pay_order_count_for_roi2")
                g7 = _val(mm, "total_order_settle_amount_for_roi2_7d")
                o7 = _val(mm, "total_order_settle_count_for_roi2_7d")
                comm = _val(mm, "shop_estimated_comission_cost")
                oc = _val(mm, "stat_cost_for_overall_roi2")
                mi = meta.get(aid) or {}
                plist.append({
                    "id": aid,
                    "name": mi.get("name") or "",
                    "scene": x.get("_scene") or mi.get("scene") or "uni",
                    "cost": round(c, 2), "gmv": round(g, 2),
                    "net_gmv": round(ng, 2), "net_orders": int(round(ncnt)),
                    "pay_orders": int(round(pcnt)),
                    "gmv_7d": round(g7, 2), "orders_7d": int(round(o7)),
                    "goal": mi.get("goal"),
                    "budget": mi.get("budget"),
                    "commission": round(comm, 2),
                    "overall_cost": round(oc, 2),
                    "roi": round(g / c, 2) if c else 0.0,
                    "net_roi": round(ng / c, 2) if c else 0.0,
                    "overall_roi": round(ng / oc, 2) if oc else (round(ng / c, 2) if c else 0.0),
                })
            plist.sort(key=lambda z: -z["cost"])
            out["plans"][str(adv)] = plist
        except Exception as e:
            out["plans"][str(adv)] = []
            out["errors"].append("%s 计划级：%s" % (short, str(e)[:100]))
        time.sleep(0.5)

    for k in ("cost", "gmv", "net_gmv", "gmv_7d"):
        out["totals"][k] = round(out["totals"][k], 2)
    # 有任何一段没取到就不算完整：看板不拿这种日子冒充「定案数据」，导出里也标出来
    out["incomplete"] = bool(out["errors"])
    # 内容指纹：导出侧靠它判断「这一天到底变没变」，重写了但数没变就不该让用户再导一遍
    out["hash"] = _hash_of(d, out)

    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)
    _index_put(d, {"hash": out["hash"], "mtime": int(os.path.getmtime(p)),
                   "size": os.path.getsize(p),
                   "accts": sorted(out["accts"].keys()),
                   "finalized": finalized, "incomplete": out["incomplete"]})

    if not quiet:
        sys.stderr.write("[archive] %s %s 消耗=%.2f 净成交=%.2f 计划=%d 户=%d%s\n" % (
            d, "定案" if finalized else "未定案", out["totals"]["cost"],
            out["totals"]["net_gmv"],
            sum(len(v) for v in out["plans"].values()), len(out["accts"]),
            (" 错误=%d" % len(out["errors"])) if out["errors"] else ""))
    return ("refreshed" if exists else "created"), "ok"


def refresh_window():
    """归档昨天 + 重刷近 7 天未定案"""
    today = datetime.date.today()
    done = 0
    for i in range(1, REFRESH_DAYS + 2):
        d = (today - datetime.timedelta(days=i)).strftime("%Y-%m-%d")
        st, msg = archive_day(d)
        if st in ("created", "refreshed"):
            done += 1
        elif st == "skipped":
            sys.stderr.write("[archive] %s 跳过（%s）\n" % (d, msg))
    sys.stderr.write("[archive] 本轮写入 %d 天\n" % done)
    return done


def show_status():
    os.makedirs(DAILY, exist_ok=True)
    files = sorted(f for f in os.listdir(DAILY) if f.endswith(".json") and not f.startswith("_"))
    today = datetime.date.today()
    print("归档目录：%s" % DAILY)
    print("共 %d 天" % len(files))
    if not files:
        return
    total = 0
    for f in files:
        p = os.path.join(DAILY, f)
        sz = os.path.getsize(p)
        total += sz
        try:
            with open(p, encoding="utf-8") as fh:
                j = json.load(fh)
            t = j.get("totals") or {}
            print("  %s  %5.1fKB  消耗=%9.2f  净成交=%9.2f  计划=%3d  %s  %s" % (
                j.get("date"), sz / 1024.0, t.get("cost") or 0, t.get("net_gmv") or 0,
                sum(len(v) for v in (j.get("plans") or {}).values()),
                "定案" if j.get("finalized") else "未定案",
                ("不完整 err=%d" % len(j.get("errors") or [])) if j.get("errors") else ""))
        except Exception as e:
            print("  %s  读取失败 %s" % (f, e))
    print("合计 %.2f MB，平均 %.1f KB/天" % (total / 1048576.0, total / 1024.0 / len(files)))
    print("按此推算 90 天约 %.1f MB" % (total / 1024.0 / len(files) * 90 / 1024.0))


def main(argv):
    force = "--force" in argv
    args = [a for a in argv[1:] if not a.startswith("--")]
    if "--status" in argv:
        show_status()
        return 0
    if "--reindex" in argv:
        return reindex()
    if not args:
        refresh_window()
        return 0
    if len(args) == 1:
        dates = [args[0]]
    else:
        d0 = datetime.datetime.strptime(args[0], "%Y-%m-%d").date()
        d1 = datetime.datetime.strptime(args[1], "%Y-%m-%d").date()
        n = (d1 - d0).days
        if n < 0:
            sys.stderr.write("日期顺序反了\n")
            return 2
        dates = [(d0 + datetime.timedelta(days=i)).strftime("%Y-%m-%d") for i in range(n + 1)]
    bad = 0
    for d in dates:
        try:
            datetime.datetime.strptime(d, "%Y-%m-%d")
        except ValueError:
            sys.stderr.write("日期格式应为 YYYY-MM-DD：%s\n" % d)
            return 2
        if d >= datetime.date.today().strftime("%Y-%m-%d"):
            sys.stderr.write("%s 是今天或未来，不归档\n" % d)
            continue
        try:
            st, msg = archive_day(d, force=force)
            if st == "skipped":
                sys.stderr.write("[archive] %s 跳过（%s）\n" % (d, msg))
        except Exception as e:
            bad += 1
            sys.stderr.write("[archive] %s 失败：%s\n" % (d, e))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
