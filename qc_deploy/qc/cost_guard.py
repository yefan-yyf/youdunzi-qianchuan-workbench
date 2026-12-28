#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v2.2 成本保障（赔付）预估 —— 按天核算

口径（按千川后台「保障历史」截图核实）：
- 保障长期有效，不是限时窗口；每天单独核算
- 只统计「全域推广-推商品」计划
- 触发条件：当天**净成交**订单 ≥10 单，且当天**净成交** ROI < 目标 ROI × 80%
- 赔付金额 = 当天消耗 − 当天净成交额 ÷ 目标 ROI
- 另需当天操作合规：改价/改定向未超规定次数、两次改价间隔 >1 小时
- **只输出真正有赔付的日期**；不满 10 单或 ROI 已达 80% 的日期直接丢弃，不占看板版面

限制（必须写清楚，避免误导）：
1. 平台按「1 小时归因」的净成交核算，接口只给自然日净成交，
   所以本脚本算出的金额通常**低于**后台实付（实测偏低 7~20%），属保守预估；
2. 开放 API 没有操作日志接口（11 个候选路径全部 404），改价次数/间隔无法自动判断，
   需到千川后台「计划日志」人工核对；
3. 最终以千川后台核算为准。

用法：
  python3 cost_guard.py            # 扫描并写缓存
  python3 cost_guard.py --dry      # 只打印
"""
import json
import os
import sys
import time

import acct
import qc_api

P_REP = "/open_api/v1.0/qianchuan/report/uni_promotion/data/get/"
P_LIST = "/open_api/v1.0/qianchuan/uni_promotion/list/"

# 乘方是独立 data_topic，与全域互不重叠；两边消耗字段名也不同
TOPIC_OF = {"uni": "SITE_PROMOTION_PRODUCT_AD", "cf": "OVERALL_ROI_PRODUCT_PROJECT"}
COST_OF = {"uni": "stat_cost", "cf": "stat_cost_for_roi2"}

MIN_ORDERS = 10      # 当天成交订单门槛
ROI_RATIO = 0.8      # 当天实际 ROI < 目标 × 80%
MIN_COST = 5.0       # 当天消耗低于此值视为"未起量"，另给建议
LOOKBACK_DAYS = 7    # 回看天数（保障长期有效，只看最近 7 天）

HERE = os.path.dirname(os.path.abspath(__file__))
SNAP_DIR = os.path.join(HERE, "monitor")


def _save(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def _cache_path(adv):
    return os.path.join(SNAP_DIR, "guard_%s.json" % adv)


def _num(metrics, key):
    try:
        return float((metrics.get(key) or {}).get("Value") or 0)
    except Exception:
        return 0.0


def _rep_days(adv, d0, d1):
    """按 ad_id × 日 拉报表（全域 + 乘方两个 topic）

    返回 {ad_id: {day: {cost, net_gmv, net_orders, net_roi,
                        commission, overall_cost, scene}}}

    用「净成交」口径（剔除退款），这是平台核算成本保障的字段。
    乘方是独立 topic，消耗字段叫 stat_cost_for_roi2；两者互不重叠，各自算各自的。
    """
    out = {}
    errors = []
    for scene in ("uni", "cf"):
        cost_key = COST_OF[scene]
        page = 1
        while page <= 8:
            params = {
                "advertiser_id": int(adv),
                "start_time": d0 + " 00:00:00",
                "end_time": d1 + " 23:59:59",
                "time_granularity": "STAT_TIME_GRANULARITY_DAILY",
                "data_topic": TOPIC_OF[scene],
                "dimensions": ["ad_id", "stat_time_day"],
                "metrics": [cost_key,
                            "total_order_settle_amount_for_roi2_1h",
                            "total_order_settle_count_for_roi2_1h",
                            "total_prepay_and_pay_settle_roi2_1h",
                            "shop_estimated_comission_cost",
                            "stat_cost_for_overall_roi2"],
                "filters": [],
                "order_by": [{"type": 2, "field": cost_key}],
                "page": page, "page_size": 100,
            }
            r = _get_retry(P_REP, params)
            if not r or r.get("code") != 0:
                # 不能跳页：漏一页会导致消耗少算、判定错误，直接标记失败
                errors.append("%s 报表第 %d 页取数失败：%s"
                              % (scene, page, str((r or {}).get("message"))[:60]))
                break
            d = r.get("data") or {}
            rows = d.get("rows") or []
            for x in rows:
                dim = x.get("dimensions") or {}
                aid = str((dim.get("ad_id") or {}).get("ValueStr") or "")
                day = str((dim.get("stat_time_day") or {}).get("ValueStr") or "")[:10]
                if not aid or not day:
                    continue
                m = x.get("metrics") or {}
                cell = out.setdefault(aid, {}).setdefault(
                    day, {"cost": 0.0, "net_gmv": 0.0, "net_orders": 0.0, "net_roi": 0.0,
                          "commission": 0.0, "overall_cost": 0.0, "scene": scene})
                cell["cost"] += _num(m, cost_key)
                cell["net_gmv"] += _num(m, "total_order_settle_amount_for_roi2_1h")
                cell["net_orders"] += _num(m, "total_order_settle_count_for_roi2_1h")
                cell["net_roi"] = _num(m, "total_prepay_and_pay_settle_roi2_1h")
                cell["commission"] += _num(m, "shop_estimated_comission_cost")
                cell["overall_cost"] += _num(m, "stat_cost_for_overall_roi2")
                cell["scene"] = scene
            pi = d.get("page_info") or {}
            if page >= (pi.get("total_page") or 1):
                break
            page += 1
            time.sleep(1.2)
        time.sleep(0.8)
    return out, errors


def _get_retry(path, params, tries=3):
    """带重试的 GET：限频 40100 / 网络抖动都重试，避免静默丢数据"""
    last = None
    for i in range(tries):
        try:
            r = qc_api.get(path, params)
        except Exception as e:
            last = {"code": -1, "message": str(e)[:80]}
            time.sleep(2 + i * 2)
            continue
        if r.get("code") == 0:
            return r
        last = r
        time.sleep(2 + i * 2)
    return last or {"code": -1, "message": "unknown"}


def _plans(adv):
    """{ad_id: {name, roi, opt, bid, scene}} —— 全域 + 乘方两个 scene

    取不到 roi2_goal 的计划会被上层跳过，所以这里必须确认真的拿到了，不能静默返回空。
    乘方量少，先拉，避免被全域的页数上限挤掉。
    """
    out = {}
    for scene, key in (("cf", "OVERALL_PROJECT"), ("uni", "UNI_PROJECT")):
        page = 1
        while page <= 3:
            r = _get_retry(P_LIST, {
                "advertiser_id": int(adv),
                "adlab_scene": key,
                "marketing_goal": "VIDEO_PROM_GOODS",
                "page": page, "page_size": 100,
            })
            if not r or r.get("code") != 0:
                break
            d = r.get("data") or {}
            for it in d.get("ad_list") or []:
                ai = it.get("ad_info") or it
                aid = str(ai.get("id") or "")
                if not aid:
                    continue
                ds = ai.get("delivery_setting") or {}
                out[aid] = {"name": ai.get("name") or "",
                            "roi": ai.get("roi2_goal") or ds.get("roi2_goal") or ds.get("roi_goal"),
                            "opt": ai.get("opt_status") or "",
                            "bid": ai.get("smart_bid_type") or "",
                            "scene": scene}
            pi = d.get("page_info") or {}
            if page >= (pi.get("total_page") or 1):
                break
            page += 1
            time.sleep(1.2)
        time.sleep(0.8)
    return out


def evaluate(cost, net_gmv, net_orders, net_roi, goal, scene="uni",
             commission=0.0, overall_cost=0.0):
    """单日保障判定，按计划类型分两套口径（不做过滤，未达标也留）

    乘方（scene='cf'）—— 官方《「乘方」成本保障规则》表一：
      综合成本 = 实际消耗 + 预估达人佣金
      实际ROI  = 净成交GMV ÷ 综合成本
      出价金额 = 净成交GMV ÷ 目标ROI − 预估达人佣金
      赔付     = 实际消耗 − 出价金额
    全域（scene='uni'）—— 沿用老口径：实际ROI = GMV ÷ 消耗，赔付 = 消耗 − GMV/目标ROI

    返回 dict：
      state      达标 / 差N单 / ROI偏高 / 未起量
      payout     达标时可赔金额
      potential  未达标但 ROI 已够低时，"补到 10 单"的潜在赔付（判断值不值得继续）
      gap_orders 还差几单
      gap_roi    比赔付线高多少
      advice     一句话结论
    """
    line = goal * ROI_RATIO          # 赔付线：目标ROI × 80%
    if scene == "cf":
        # 综合成本一律用「消耗 + 预估达人佣金」自己算。
        # 接口的 stat_cost_for_overall_roi2 在计划级并不总等于综合成本（实测 11-25 返回的就是纯消耗），
        # 拿它做分母会把 ROI 算高，导致误判"达标不赔"。
        oc = cost + commission
        if oc <= 0:
            oc = overall_cost or cost
        roi = (net_gmv / oc) if oc else 0.0
        bid = (net_gmv / goal - commission) if goal else 0.0
        margin = cost - bid
        label = "综合ROI"
        tail = "；按乘方综合口径（分母含达人佣金），商品类保障结束后 8 天才定案"
    else:
        roi = net_roi if net_roi > 0 else ((net_gmv / cost) if cost else 0.0)
        margin = cost - (net_gmv / goal if goal else 0.0)
        label = "ROI"
        tail = "；需确认当天改价/定向间隔 ≥1 小时"

    if cost < MIN_COST:
        return {"state": "未起量", "payout": 0.0, "potential": 0.0,
                "gap_orders": max(0, MIN_ORDERS - int(net_orders)), "gap_roi": None,
                "advice": "消耗仅 %.2f 元，没跑起来；建议关停或提价重开" % cost}

    # ROI 优先：只要高出赔付线，不管几单都不可能赔，先说这个，别拿单数误导
    if roi >= line:
        return {"state": "ROI偏高", "payout": 0.0, "potential": 0.0,
                "gap_orders": max(0, MIN_ORDERS - int(net_orders)),
                "gap_roi": round(roi - line, 2),
                "advice": "当前 %d 单，%s %.2f 高于赔付线 %.2f；就算补够 10 单也不会赔，投产很好，不用管"
                          % (int(net_orders), label, roi, line)}

    if net_orders < MIN_ORDERS:
        need = MIN_ORDERS - int(net_orders)
        pot = round(max(0.0, margin), 2)
        return {"state": "差%d单" % need, "payout": 0.0, "potential": pot,
                "gap_orders": need, "gap_roi": None,
                "advice": "当前 %d 单，还差 %d 单；%s 已低于赔付线，补到 10 单约可赔 ¥%.2f，值得继续冲"
                          % (int(net_orders), need, label, pot)}

    return {"state": "已达标", "payout": round(max(0.0, margin), 2), "potential": 0.0,
            "gap_orders": 0, "gap_roi": None,
            "advice": "预估赔付 ¥%.2f%s" % (max(0.0, margin), tail)}


def scan(adv):
    import datetime
    today = datetime.date.today()
    d0 = (today - datetime.timedelta(days=LOOKBACK_DAYS - 1)).strftime("%Y-%m-%d")
    d1 = today.strftime("%Y-%m-%d")

    days, errors = _rep_days(adv, d0, d1)
    plans = _plans(adv)
    if not plans:
        errors.append("计划列表为空（未取到 roi2_goal），本次不判定")
    no_goal = sum(1 for a in days if not (plans.get(a) or {}).get("roi"))
    if days and no_goal == len(days):
        errors.append("全部 %d 个计划都没有目标 ROI，疑似接口异常" % len(days))

    items = []
    for aid, byday in days.items():
        meta = plans.get(aid) or {}
        try:
            goal = float(meta.get("roi") or 0)
        except Exception:
            goal = 0.0
        if goal <= 0:
            continue
        for day in sorted(byday.keys()):
            cell = byday.get(day) or {}
            cost = cell.get("cost", 0.0)
            if cost <= 0:
                continue
            net_gmv = cell.get("net_gmv", 0.0)
            net_orders = cell.get("net_orders", 0.0)
            net_roi = cell.get("net_roi", 0.0)
            scene = cell.get("scene") or meta.get("scene") or "uni"
            comm = cell.get("commission") or 0.0
            ev = evaluate(cost, net_gmv, net_orders, net_roi, goal, scene,
                          comm, cell.get("overall_cost") or 0.0)
            # 判定实际用的 ROI：乘方按「消耗+佣金」做分母，全域按消耗
            if scene == "cf":
                _oc = cost + comm
                eval_roi = round(net_gmv / _oc, 2) if _oc else 0.0
            else:
                eval_roi = round(net_roi if net_roi > 0 else (net_gmv / cost if cost else 0), 2)
            items.append({
                "ad_id": aid,
                "scene": scene,
                "plan_name": meta.get("name") or "",
                "opt": meta.get("opt") or "",
                "day": day,
                # 今天=生效中（还在跑），过去的=确认中（系统尚未核定）
                "status": "生效中" if day == d1 else "确认中",
                "cost": round(cost, 2),
                "net_gmv": round(net_gmv, 2),
                "net_orders": int(round(net_orders)),
                "net_roi": round(net_roi if net_roi > 0 else (net_gmv / cost), 2),
                "goal": goal,
                "commission": round(comm, 2),
                "eval_roi": eval_roi,
                "state": ev["state"],
                "payout": ev["payout"],
                "potential": ev["potential"],
                "gap_orders": ev["gap_orders"],
                "gap_roi": ev["gap_roi"],
                "advice": ev["advice"],
            })

    items.sort(key=lambda x: (x["day"], -x["payout"], -x["cost"]), reverse=True)
    paid = [x for x in items if x["payout"] > 0]
    return {"adv": str(adv), "items": items,
            "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
            "summary": {"days": LOOKBACK_DAYS,
                        "rows": len(items),
                        "hit_days": len({(x["ad_id"], x["day"]) for x in paid}),
                        "payout": round(sum(x["payout"] for x in paid), 2),
                        "potential": round(sum(x["potential"] for x in items), 2)},
            "rule": {"min_orders": MIN_ORDERS, "roi_ratio": ROI_RATIO,
                     "mode": "by_day", "lookback_days": LOOKBACK_DAYS,
                     "metric": "net_settle_1h"},
            "errors": errors}


def main():
    dry = "--dry" in sys.argv[1:]
    allr = {}
    # 看板展示全部账户，赔付预估同样覆盖全部
    for cfg in acct.all():
        adv = cfg["adv"]
        # 按账户开关：accounts.json 里 guard=false 的账户既不计算也不推送，省接口时间
        if cfg.get("guard") is False:
            print("[%s] 赔付预估已关闭，跳过" % (cfg.get("short") or adv))
            continue
        try:
            res = scan(adv)
        except Exception as e:
            print("[%s] 失败：%s" % (cfg.get("short"), str(e)[:80]))
            continue
        res["short"] = cfg.get("short") or str(adv)
        _save(_cache_path(adv), res)
        allr[str(adv)] = res
        s = res.get("summary") or {}
        print("[%s] 近 %d 天 %d 条 · 已达标 %d 天 ¥%.2f · 差一点可赔 ¥%.2f"
              % (res["short"], s.get("days", 0), s.get("rows", 0), s.get("hit_days", 0),
                 s.get("payout", 0), s.get("potential", 0)))
        if res.get("errors"):
            print("    ⚠ " + "；".join(res["errors"])[:200])

    if dry:
        for adv, res in allr.items():
            for x in res["items"]:
                print("%s %s | %s | %s | 消耗 %.2f 净成交 %.2f %d单 净ROI %.2f/%.2f | 赔 %.2f"
                      % (x["status"], res.get("short"), x["plan_name"][:24], x["day"],
                         x["cost"], x["net_gmv"], x["net_orders"], x["net_roi"],
                         x["goal"], x["payout"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
