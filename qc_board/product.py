#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""商品维度看板（仅乘方侧）。

⚠️ 覆盖范围限制（必须写在页面上）：
  **只有乘方 topic 有商品维度**。全域 topic（SITE_PROMOTION_PRODUCT_AD）
  的维度只有 stat_time_day / stat_time_hour / ad_id / aggregate_smart_bid_type，
  没有任何商品维度 → 平台侧拆不出来。
  所以这个看板**只覆盖乘方账户**，不是全量。

实测（2026-12-02）：
  乘方 topic 维度 8 个，比全域多出来的正是
  anchor_name / anchor_show_id / anchor_icon / qianchuan_product_id
  / ad_name / range_stat_time_hour
  → 商品维度 = qianchuan_product_id，实测能按商品拆开。

指标互斥与口径坑（实测踩到，三个都栽过）：
  1. `shop_estimated_commission_cost`（预估达人佣金）**与商品维度互斥**，
     一起传报 40000「参数错误」。
  2. `stat_cost_for_overall_roi2`（综合成本）虽然**能传不报错**，但它不在乘方
     topic 的 config 指标清单里，数值也不是该 topic 的综合成本口径：
     实测账户A商品维度下它只有 4164.20，而消耗是 14348.94 —— 明显不是「消耗+佣金」。
     不分维度/按计划/按商品三种维度下这个字段合计完全相同，说明它压根不是这个口径。
  3. `total_prepay_and_pay_settle_overall_roi2_1h`（综合营销ROI）同样不可信：
     按它反推的综合成本小于消耗，比值荒谬。

  → 结论：**商品维度只用可靠字段**（消耗 / 净成交金额 / 净成交单数），
    不显示综合成本与综合 ROI。要看综合 ROI 请回账户级看板（那边口径是对的）。
"""
import json
import time

import qc_api

REP = "/open_api/v1.0/qianchuan/report/uni_promotion/data/get/"
TOPIC_CF = "OVERALL_ROI_PRODUCT_PROJECT"     # 乘方商品-计划数据

# 商品维度可靠指标（佣金/综合成本类字段在此维度下不可信，一律不用）
MET_PRODUCT = [
    "stat_cost_for_roi2",                        # 消耗
    "total_order_settle_amount_for_roi2_1h",    # 净成交金额
    "total_order_settle_count_for_roi2_1h",     # 净成交订单数
]

# 平台单页上限 100 行；dimensions 带 stat_time_day 时行数=商品数×天数，
# d7/d30/自定义区间会超过一页，必须翻页，否则数据被静默截断。
PAGE_SIZE = 100
MAX_PAGES = 50            # 封顶 5000 行，防 page_info 异常导致死循环
PAGE_GAP = 0.5            # 翻页间隔，规避连续调用 40100 限频（docs/16 §8）
ACCT_GAP = 0.6            # 账户间隔，同上；7 个账户连续打正好在限频边缘


def _val(metrics, key):
    v = (metrics or {}).get(key) or {}
    try:
        return float(v.get("Value") or 0)
    except (TypeError, ValueError):
        return 0.0


def _dim(row, key):
    v = ((row or {}).get("dimensions") or {}).get(key) or {}
    return v.get("ValueStr") or str(v.get("Value") or "")


def _call(params, retries=3):
    """单页取数：网络异常/限频(40100/40110)重试，其它错误立即失败。"""
    last = None
    for i in range(retries):
        try:
            r = qc_api.get(REP, params)
        except Exception as e:
            last = str(e)[:100]
            if i < retries - 1:            # 最后一次失败后不再白等
                time.sleep(4)
            continue
        if r.get("code") == 0:
            return r.get("data") or {}
        last = "code=%s %s" % (r.get("code"), str(r.get("message"))[:80])
        if r.get("code") in (40100, 40110):
            if i < retries - 1:
                time.sleep(6)
            continue
        break
    raise RuntimeError(last or "未知错误")


def _rep_product(adv, start, end):
    """拉乘方商品维度数据（自动翻页）。返回 {product_id: {...}}"""
    params = {
        "advertiser_id": int(adv),
        "start_time": start, "end_time": end,
        "time_granularity": "STAT_TIME_GRANULARITY_DAILY",
        "data_topic": TOPIC_CF,
        "dimensions": ["stat_time_day", "qianchuan_product_id"],
        "metrics": MET_PRODUCT,
        "filters": [],
        "order_by": [{"type": 2, "field": "stat_cost_for_roi2"}],
        "page": 1, "page_size": PAGE_SIZE,
    }
    rows = []
    for page in range(1, MAX_PAGES + 1):
        if page > 1:
            time.sleep(PAGE_GAP)
        params["page"] = page
        data = _call(params)
        rows.extend(data.get("rows") or [])
        pi = data.get("page_info") or {}
        try:
            total_page = int(pi.get("total_page") or 0)
        except (TypeError, ValueError):
            total_page = 0
        if total_page:
            if page >= total_page:
                break
        elif len(data.get("rows") or []) < PAGE_SIZE:
            break
    return _agg({"rows": rows})


def _agg(data):
    """报表行 → {商品id: {消耗/净成交/单数/天数}}"""
    out = {}
    for x in (data or {}).get("rows") or []:
        pid = _dim(x, "qianchuan_product_id")
        if not pid:
            continue
        m = x.get("metrics") or {}
        a = out.setdefault(pid, {
            "product_id": pid, "cost": 0.0, "net_gmv": 0.0, "net_orders": 0,
            "days": {},
        })
        a["cost"] += _val(m, "stat_cost_for_roi2")
        a["net_gmv"] += _val(m, "total_order_settle_amount_for_roi2_1h")
        a["net_orders"] += int(_val(m, "total_order_settle_count_for_roi2_1h"))
        day = _dim(x, "stat_time_day")
        if day:
            d = a["days"].setdefault(day, {"cost": 0.0, "net_gmv": 0.0})
            d["cost"] += _val(m, "stat_cost_for_roi2")
            d["net_gmv"] += _val(m, "total_order_settle_amount_for_roi2_1h")
    for a in out.values():
        a["net_roi"] = round(a["net_gmv"] / a["cost"], 2) if a["cost"] else 0.0
        a["roi"] = a["net_roi"]
    return out


def build(advs, start, end):
    """拉一批账户的商品维度数据。

    advs: [(adv, short)]
    返回 {"rows": [...], "errors": [...], "covered": n}
    rows 一行一个商品，acct 字段标明来自哪个账户。
    """
    rows, errors = [], []
    for i, (adv, short) in enumerate(advs):
        if i:
            time.sleep(ACCT_GAP)   # 账户之间留间隔，规避连续调用 40100 限频
        try:
            d = _rep_product(adv, start, end)
        except Exception as e:
            errors.append("%s 商品维度：%s" % (short, str(e)[:60]))
            continue
        for pid, a in d.items():
            a["adv"] = adv
            a["acct"] = short
            rows.append(a)
    rows.sort(key=lambda x: -(x.get("cost") or 0))
    return {"rows": rows, "errors": errors,
            "covered": len({r.get("adv") for r in rows})}
