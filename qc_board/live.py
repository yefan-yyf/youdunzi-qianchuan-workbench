#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""直播板块数据（抖音号级表）。

结构铁律（2026-12-02 实测确认）：
  **一个抖音号在一个投放场景下只有一条直播计划，全域与乘方互斥。**
  所以「抖音号级」实质就是计划级，表格行数 = 抖音号个数，不需要再展开计划。

两个直播 topic 完全不同，别混：
  全域直播 SITE_PROMOTION_POST_DATA_LIVE
    - dimensions 必须含 anchor_id（只给 stat_time_day 报「未传入必填维度」）
    - filters 三个都必填：anchor_id / aggregate_smart_bid_type / ecp_app_id
    - 字段名一半带 _fork：stat_cost_for_roi2_fork、total_pay_order_gmv_include_coupon_for_roi2_fork
      但净成交**不带** _fork：total_order_settle_amount_for_roi2_1h
    - 只有 stat_time_day，**没有小时维度**
  乘方直播 OVERALL_ROI_LIVE_AWEME
    - 维度：anchor_name / anchor_show_id / room_name / stat_time_day / range_stat_time_hour
    - 字段名全是标准名：stat_cost / total_order_settle_amount_for_roi2_1h / stat_cost_for_overall_roi2

⚠️ 大坑（实测踩过，两层）：
  1) `uni_promotion/list` 返回的 `room_info[].anchor_id` 是**字符串占位符**（如 "某占位字符串"），
     `anchor_show_id` 是空字符串，两个都不能直接当 filter 用 → 报 40000「下游依赖服务相关错误」，
     看起来像接口坏了，实际是传错了值。
  2) 全域直播的 `anchor_id` filter 是必填的，没法"不过滤拉全账户"（filter 必填检查会拦），
     `anchor_id="0"` 虽然能返回数据，但主播维度会被聚合成 0，拿不到分主播明细。

  解法（实测跑通）：**用昵称做桥**
     uni_promotion/list 的 room_info[].anchor_name  →  达人列表 uni_aweme/authorized/get
     的 aweme_name  →  同一个 aweme_id(数字uid) / aweme_show_id(抖音号)
     →  这个 uid 就能当全域直播的 anchor_id filter（实测 code=0）。
     达人列表一次最多 100 条，要翻页。

⚠️ 官方建议：生成 data/get 请求前先调 report/uni_promotion/config/get/ 查可用维度与指标，
   不要猜字段别名。路径是 /report/uni_promotion/config/get/（不是 /report/config/get/）。
"""
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import qc_api

# ── 常量 ──────────────────────────────────────────────────────────────────
TOPIC_LIVE_UNI = "SITE_PROMOTION_POST_DATA_LIVE"   # 全域 · 直播
TOPIC_LIVE_CF = "OVERALL_ROI_LIVE_AWEME"           # 乘方 · 直播

PLAN_LIST = "/open_api/v1.0/qianchuan/uni_promotion/list/"
REP = "/open_api/v1.0/qianchuan/report/uni_promotion/data/get/"
AWEME_LIST = "/open_api/v1.0/qianchuan/uni_aweme/authorized/get/"

# 全域直播指标（_fork 只加在「整体」类字段上，净成交类不加）
MET_UNI = [
    "stat_cost_for_roi2_fork",                      # 整体消耗
    "total_pay_order_gmv_include_coupon_for_roi2_fork",  # 整体成交金额
    "total_order_settle_amount_for_roi2_1h",        # 净成交金额
    "total_order_settle_count_for_roi2_1h",         # 净成交订单数
    "stat_cost_for_overall_roi2",                   # 综合成本（消耗+佣金）
]
# 乘方直播指标（全是标准名）
MET_CF = [
    "stat_cost",                                    # 整体消耗
    "total_pay_order_gmv_include_coupon_for_roi2",  # 整体成交金额
    "total_order_settle_amount_for_roi2_1h",        # 净成交金额
    "total_order_settle_count_for_roi2_1h",         # 净成交订单数
    "stat_cost_for_overall_roi2",                   # 综合成本
]


def _val(metrics, key):
    """取指标值：接口返回 {"Value": x}，取不到当 0"""
    v = (metrics or {}).get(key) or {}
    try:
        return float(v.get("Value") or 0)
    except (TypeError, ValueError):
        return 0.0


def _dim(row, key):
    """取维度字符串值"""
    v = ((row or {}).get("dimensions") or {}).get(key) or {}
    return v.get("ValueStr") or str(v.get("Value") or "")


def _get_retry(path, params, retries=4, label=""):
    """带退避的 GET。

    40100「接口总频控」是**全体开发者共享的总额度**，不是我们自己的 QPS，
    会随机截断请求。直播板块要拉的接口多（每主播一次），必须能扛过去。
    """
    last = None
    for i in range(retries):
        try:
            r = qc_api.get(path, params)
        except Exception as e:
            last = str(e)[:100]
            time.sleep(3 * (i + 1))
            continue
        code = r.get("code")
        if code == 0:
            return r
        last = "code=%s %s" % (code, str(r.get("message"))[:90])
        if code in (40100, 40110):
            time.sleep(4 * (i + 1))      # 共享频控，退避再试
            continue
        break
    raise RuntimeError(last or "未知错误")


def _live_plans(adv, scene, max_pages=3):
    """拉某账户某场景的直播计划列表。

    scene: "uni" / "cf" → adlab_scene 枚举 UNI_PROJECT / OVERALL_PROJECT
    """
    enum = "OVERALL_PROJECT" if scene == "cf" else "UNI_PROJECT"
    out = []
    for page in range(1, max_pages + 1):
        try:
            r = _get_retry(PLAN_LIST, {
                "advertiser_id": int(adv),
                "adlab_scene": enum,
                "marketing_goal": "LIVE_PROM_GOODS",
                "page": page, "page_size": 100})
        except Exception as e:
            if page == 1:
                raise
            break
        rows = (r.get("data") or {}).get("ad_list") or []
        if not rows:
            break
        for x in rows:
            ai = x.get("ad_info") or {}
            rooms = x.get("room_info") or []
            out.append({
                "ad_id": str(ai.get("id") or ""),
                "name": ai.get("name") or "",
                "scene": scene,
                "status": ai.get("status") or ai.get("opt_status") or "",
                "budget": float(ai.get("budget") or 0),
                "roi2_goal": float(ai.get("roi2_goal") or 0),
                "anchors": [{
                    # ⚠️ anchor_id 是字符串占位符（占位字符串），anchor_show_id 是空，
                    # 两个都不能直接当 filter；靠昵称去达人列表查数字 uid
                    "anchor_id": r.get("anchor_id") or "",
                    "anchor_name": r.get("anchor_name") or "",
                    "anchor_show_id": r.get("anchor_show_id") or "",
                } for r in rooms],
            })
        if len(rows) < 100:
            break
    return out


def _rep_live(adv, scene, start, end, anchor_num=None, gran="daily"):
    """拉直播报表。

    全域：必须带 anchor_id 维度 + 三个 filter。
      anchor_num 传**抖音号 show_id**（如 28000000000）——实测可用；
      传计划列表里那个字符串占位符（占位字符串）会报「下游依赖服务相关错误」。
    乘方：按 anchor_name 维度即可
    """
    if scene == "cf":
        params = {
            "advertiser_id": int(adv),
            "start_time": start, "end_time": end,
            "time_granularity": "STAT_TIME_GRANULARITY_DAILY",
            "data_topic": TOPIC_LIVE_CF,
            "dimensions": ["stat_time_day", "anchor_name", "anchor_id", "anchor_show_id"],
            "metrics": MET_CF,
            "filters": [],
            "order_by": [{"type": 2, "field": "stat_cost"}],
            "page": 1, "page_size": 100,
        }
    else:
        if not anchor_num:
            return []
        params = {
            "advertiser_id": int(adv),
            "start_time": start, "end_time": end,
            "time_granularity": "STAT_TIME_GRANULARITY_DAILY",
            "data_topic": TOPIC_LIVE_UNI,
            "dimensions": ["stat_time_day", "anchor_id", "roi2_material_anchor_name",
                          "roi2_material_anchor_show_id"],
            "metrics": MET_UNI,
            "filters": [
                {"field": "anchor_id", "type": 1, "operator": 7, "values": [str(anchor_num)]},
                {"field": "aggregate_smart_bid_type", "type": 1, "operator": 7,
                 "values": ["SMART_BID_CUSTOM"]},
                {"field": "ecp_app_id", "type": 1, "operator": 7, "values": ["0"]},
            ],
            "order_by": [{"type": 2, "field": "stat_cost_for_roi2_fork"}],
            "page": 1, "page_size": 100,
        }
    last = None
    for _ in range(3):
        try:
            r = qc_api.get(REP, params)
        except Exception as e:
            last = str(e)[:100]
            time.sleep(4)
            continue
        if r.get("code") == 0:
            return (r.get("data") or {}).get("rows") or []
        last = "code=%s %s" % (r.get("code"), str(r.get("message"))[:80])
        if r.get("code") in (40100, 40110):
            time.sleep(6)          # 共享频控，退避重试
            continue
        break
    raise RuntimeError(last or "未知错误")


def _rows_to_cell(rows):
    """报表行 → 汇总 cell"""
    c = {"cost": 0.0, "gmv": 0.0, "net_gmv": 0.0, "net_orders": 0,
         "pay_orders": 0, "overall_cost": 0.0, "days": {}}
    for x in rows:
        m = x.get("metrics") or {}
        day = _dim(x, "stat_time_day")
        cost = _val(m, "stat_cost_for_roi2_fork") if "stat_cost_for_roi2_fork" in m \
            else _val(m, "stat_cost")
        gmv = _val(m, "total_pay_order_gmv_include_coupon_for_roi2_fork") \
            if "total_pay_order_gmv_include_coupon_for_roi2_fork" in m \
            else _val(m, "total_pay_order_gmv_include_coupon_for_roi2")
        net = _val(m, "total_order_settle_amount_for_roi2_1h")
        norders = _val(m, "total_order_settle_count_for_roi2_1h")
        porder = _val(m, "total_pay_order_count_for_roi2_fork") \
            if "total_pay_order_count_for_roi2_fork" in m else 0
        oc = _val(m, "stat_cost_for_overall_roi2")
        c["cost"] += cost
        c["gmv"] += gmv
        c["net_gmv"] += net
        c["net_orders"] += int(norders)
        c["pay_orders"] += int(porder)
        c["overall_cost"] += oc
        if day:
            d = c["days"].setdefault(day, {"cost": 0.0, "gmv": 0.0, "net_gmv": 0.0})
            d["cost"] += cost
            d["gmv"] += gmv
            d["net_gmv"] += net
    c["roi"] = round(c["gmv"] / c["cost"], 2) if c["cost"] else 0.0
    c["net_roi"] = round(c["net_gmv"] / c["cost"], 2) if c["cost"] else 0.0
    c["overall_roi"] = round(c["net_gmv"] / c["overall_cost"], 2) if c["overall_cost"] \
        else c["net_roi"]
    return c


_CACHE = {}
_CACHE_LOCK = threading.Lock()
# 失败结果只记这么久（秒）。原来失败也缓存满 ttl，分时曲线 ttl=600，一次 40100
# 就返回空曲线 10 分钟——前端看起来就是「直播分时断流」。
NEG_TTL = 15


def _cache(key, ttl, fn):
    """极简内存缓存：{key: {"at": 时间, "data": 值, "good": bool}}。

    live.py 原来没有缓存层（每次调用都直接打接口），分时曲线要点开关就要重拉，
    所以这里加一个。不做落盘——重启后最多多一次请求，不值得再引一套快照。

    v3.7.5 断流修复（两个语义）：
      ① 异常 / ok=False 不缓存满 ttl，只缓存 NEG_TTL 秒，之后立刻重试；
      ② 取数失败时若手里还有上次成功值，返回上次值并标 stale=True，
         不把曲线直接抹成空（前端可据 stale 提示「展示的是上次数据」）。
    """
    now = time.time()
    prev = None
    with _CACHE_LOCK:
        c = _CACHE.get(key)
        if c:
            age = now - c["at"]
            if age < (ttl if c["good"] else min(ttl, NEG_TTL)):
                return c["data"]
            if c["good"]:
                prev = c["data"]
    try:
        d = fn()
        good = not (isinstance(d, dict) and d.get("ok") is False)
    except Exception as e:
        d, good = {"ok": False, "msg": str(e)[:90]}, False
    if not good and isinstance(prev, dict):
        stale = dict(prev)
        stale["stale"] = True
        stale.setdefault("msg", (d.get("msg") if isinstance(d, dict) else "") or
                         "取数失败，展示上次数据")
        d = stale
    with _CACHE_LOCK:
        _CACHE[key] = {"at": now, "data": d, "good": good}
    return d


def hourly_cf(adv, day, ttl=600):
    """乘方直播「按小时」消耗曲线（v3.7.4）。

    用户要求「直播分时曲线 · 乘方计划级 UI」，说 `range_stat_time_hour` 实测有数。

    ⚠️ 逐条实测确认（2026-12-06 01:0x）：
      ① 返回在 **`data.rows`**，不是 `data.list` —— 用错键会得到 n=0，
         看起来像「平台没数据」，实际是解析错了。这是本次最大的坑。
      ② `range_stat_time_hour` 的 ValueStr 是 `"16:00 ~ 17:00"` 这种**时段区间**，
         不是时间点，前端画图要按这个原样用（别自己再拼小时）。
      ③ 40100（全体开发者共享额度）很常见，必须退避重试。
      ④ 只支持乘方（OVERALL_ROI_LIVE_AWEME）。全域直播没有小时维度
         （官方只给 stat_time_day），所以这个卡片只覆盖乘方，页面必须标明。

    返回：{"points": [{hour, cost, gmv, net_gmv, net_roi}], "ok": bool}
    """
    key = "cfhour:%s:%s" % (adv, day)

    def go():
        MET = ["stat_cost", "total_pay_order_gmv_include_coupon_for_roi2",
               "total_order_settle_amount_for_roi2_1h",
               "total_order_settle_count_for_roi2_1h"]
        p = {"advertiser_id": int(adv),
             "start_time": day + " 00:00:00", "end_time": day + " 23:59:59",
             "time_granularity": "STAT_TIME_GRANULARITY_HOURLY",
             "data_topic": TOPIC_LIVE_CF,
             "dimensions": ["range_stat_time_hour", "anchor_name",
                            "anchor_id", "anchor_show_id"],
             "metrics": MET, "filters": [],
             "order_by": [{"type": 2, "field": "stat_cost"}],
             "page": 1, "page_size": 100}
        last = None
        for _ in range(3):
            try:
                r = qc_api.get(REP, p)
            except Exception as e:
                last = str(e)[:90]
                time.sleep(4)
                continue
            if r.get("code") == 0:
                rows = (r.get("data") or {}).get("rows") or []
                pts = []
                for x in rows:
                    dd = x.get("dimensions") or {}
                    m = x.get("metrics") or {}
                    hh = ((dd.get("range_stat_time_hour") or {}).get("ValueStr")
                          or (dd.get("range_stat_time_hour") or {}).get("Value") or "")
                    cost = _val(m, "stat_cost")
                    gmv = _val(m, "total_pay_order_gmv_include_coupon_for_roi2")
                    net = _val(m, "total_order_settle_amount_for_roi2_1h")
                    if not hh and not cost:
                        continue
                    pts.append({"hour": str(hh), "cost": round(cost, 2),
                                "gmv": round(gmv, 2), "net_gmv": round(net, 2),
                                "net_roi": round(net / cost, 2) if cost else 0.0})
                # 按小时起点排序（ValueStr 形如 "16:00 ~ 17:00"）
                pts.sort(key=lambda z: str(z.get("hour") or ""))
                return {"ok": True, "points": pts, "day": day}
            last = "code=%s %s" % (r.get("code"), str(r.get("message"))[:80])
            if r.get("code") in (40100, 40110):
                time.sleep(6)
                continue
            break
        return {"ok": False, "points": [], "msg": last or "未知错误", "day": day}
    return _cache(key, ttl, go)


def _aweme_map(adv, max_pages=4):
    """达人列表 → {昵称: {uid, show_id}}

    这是「昵称 → 数字 uid」的桥：直播计划列表只给昵称，
    而全域直播报表的 anchor_id filter 要数字 uid。

    返回结构 data.aweme_id_list（不是 data.list，别踩）。
    page_size 上限 100，超了报 40000。
    """
    out = {}
    for page in range(1, max_pages + 1):
        try:
            r = _get_retry(AWEME_LIST, {
                "advertiser_id": int(adv),
                "filtering": json.dumps({"scene": "CREATE"}),
                "page": page, "page_size": 100})
        except Exception:
            break
        lst = (r.get("data") or {}).get("aweme_id_list") or []
        if not lst:
            break
        for a in lst:
            nm = (a.get("aweme_name") or "").strip()
            if nm:
                out.setdefault(nm, {
                    "uid": str(a.get("aweme_id") or ""),
                    "show_id": str(a.get("aweme_show_id") or ""),
                })
        if len(lst) < 100:
            break
        time.sleep(0.4)
    return out


def build(advs, start, end, days=None):
    """拉一批账户的直播数据。

    返回 {"rows": [...], "errors": [...]}，rows 一行一个抖音号。

    账户之间并发（最多 3 路）：7 个账户串行要 16 秒，并发压到 6~8 秒。
    并发不能再高——40100 是全体开发者共享的总额度，撞上就集体退避。
    """
    rows, errors = [], []
    if not advs:
        return {"rows": rows, "errors": errors}
    out = []
    idx = [0]
    lock = threading.Lock()

    def one(item):
        adv, short = item
        try:
            return _build_one(adv, short, start, end, errors, lock)
        except Exception as e:
            with lock:
                errors.append("%s 直播取数异常：%s" % (short, str(e)[:60]))
            return []

    workers = min(3, len(advs))
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for r in ex.map(one, advs):
            out.extend(r)
    rows = out
    # 按消耗降序
    rows.sort(key=lambda x: -(x.get("cost") or 0))
    return {"rows": rows, "errors": errors}


def _build_one(adv, short, start, end, errors, lock):
    """单个账户的直播数据"""
    rows = []
    got = {"uni": [], "cf": []}
    for scene in ("uni", "cf"):
        try:
            got[scene] = _live_plans(adv, scene)
        except Exception as e:
            with lock:
                errors.append("%s 直播计划(%s)：%s" % (short, scene, str(e)[:60]))
            time.sleep(0.5)

    # 乘方：按 anchor_name 聚合（一次拉全账户）
    cf_by_name = {}
    if got["cf"]:
        try:
            for r in _rep_live(adv, "cf", start, end):
                nm = _dim(r, "anchor_name")
                cf_by_name.setdefault(nm, []).append(r)
        except Exception as e:
            with lock:
                errors.append("%s 乘方直播报表：%s" % (short, str(e)[:60]))
        time.sleep(0.6)
    # 全域：必须按抖音号逐个查（anchor_id 是必填维度）。
    # filter 值 = 达人列表里的数字 uid，用昵称做桥查出来。
    uni_plans = got["uni"]
    amap = _aweme_map(adv) if uni_plans else {}
    for p in uni_plans:
        for a in p["anchors"]:
            nm = (a.get("anchor_name") or "").strip()
            info = amap.get(nm) or {}
            if info.get("uid"):
                a["anchor_num"] = info["uid"]
                a["anchor_id_num"] = info["uid"]
                if not a.get("anchor_show_id"):
                    a["anchor_show_id"] = info.get("show_id") or ""

    for p in uni_plans:
        for a in p["anchors"]:
            num = a.get("anchor_num")
            cell = {"cost": 0.0, "gmv": 0.0, "net_gmv": 0.0, "net_orders": 0,
                    "pay_orders": 0, "overall_cost": 0.0, "roi": 0.0,
                    "net_roi": 0.0, "overall_roi": 0.0, "days": {}}
            if num:
                try:
                    rr = _rep_live(adv, "uni", start, end, anchor_num=num)
                    cell = _rows_to_cell(rr)
                    # 报表侧能拿到权威的抖音号，回填
                    for r0 in rr[:1]:
                        sid = _dim(r0, "roi2_material_anchor_show_id")
                        if sid:
                            a["anchor_show_id"] = sid
                except Exception as e:
                    with lock:
                        errors.append("%s 全域直播报表(%s)：%s"
                                      % (short, a.get("anchor_name") or num, str(e)[:50]))
                time.sleep(0.5)
            else:
                with lock:
                    errors.append("%s 全域直播(%s)：达人列表里没这个昵称，取不到数字 uid"
                                  % (short, a.get("anchor_name") or "?"))
            rows.append(_row(adv, short, p, a, cell, "uni"))

    for p in got["cf"]:
        for a in p["anchors"]:
            nm = a.get("anchor_name") or ""
            rr = cf_by_name.get(nm) or []
            cell = _rows_to_cell(rr)
            # 报表侧带权威的 anchor_id / anchor_show_id，回填（列表里可能是占位符或空）
            if rr:
                a["anchor_id_num"] = _dim(rr[0], "anchor_id")
                sid = _dim(rr[0], "anchor_show_id")
                if sid:
                    a["anchor_show_id"] = sid
                nm2 = _dim(rr[0], "anchor_name")
                if nm2:
                    a["anchor_name"] = nm2
            rows.append(_row(adv, short, p, a, cell, "cf"))

    return rows


def _row(adv, short, plan, anchor, cell, scene):
    """组装一行（一个抖音号 = 一条直播计划）

    字段命名：
      anchor_name  抖音号昵称
      anchor_show  抖音号（展示用，平台叫 anchor_show_id）
      anchor_uid   抖音号数字 uid（平台叫 anchor_id）
    """
    cost = cell.get("cost") or 0
    net = cell.get("net_gmv") or 0
    return {
        "adv": adv, "acct": short,
        "anchor_name": anchor.get("anchor_name") or "",
        "anchor_show": anchor.get("anchor_show_id") or "",
        "anchor_uid": anchor.get("anchor_id_num") or anchor.get("anchor_num") or "",
        "ad_id": plan.get("ad_id") or "",
        "plan_name": plan.get("name") or "",
        "scene": scene,
        "scene_label": "乘方" if scene == "cf" else "全域",
        "status": plan.get("status") or "",
        "budget": plan.get("budget") or 0,
        "roi2_goal": plan.get("roi2_goal") or 0,
        "cost": round(cost, 2),
        "gmv": round(cell.get("gmv") or 0, 2),
        "net_gmv": round(net, 2),
        "net_orders": cell.get("net_orders") or 0,
        "pay_orders": cell.get("pay_orders") or 0,
        "roi": cell.get("roi") or 0,
        "net_roi": cell.get("net_roi") or 0,
        "overall_cost": round(cell.get("overall_cost") or 0, 2),
        "overall_roi": cell.get("overall_roi") or 0,
        "days": cell.get("days") or {},
    }
