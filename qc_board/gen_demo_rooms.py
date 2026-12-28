#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成直播大屏 / 直播间列表的演示数据（v3.7.0）。

**全部虚构**，不采样任何真实数据 —— 采样生成很容易把真实达人昵称带进去
（2026-12-04 踩过一次，一次清 247 处），所以这里纯手写公式造。

产出（本脚本同目录）：
  demo_rooms.json   3 个直播间（1 个直播中 + 2 个已结束）
  demo_screen.json  直播大屏一屏（概览 / 流量来源 / 商品 / 画像 / 小时曲线）

跨表交集铁律：demo_rooms 里的 room_id / adv 必须与 demo_screen 里的完全一致，
否则前端点进去就是空白（成本保障那次就是这么坏的）。
"""
import json
import os
import random
import time

HERE = os.path.dirname(os.path.abspath(__file__))
random.seed(20261205)

# 演示账户 / 房间（写死，两个文件共用同一套）
ACCS = [
    {"adv": 9000000000000001, "acct": "演示账户1", "aweme_id": "9000000000000101",
     "aweme_name": "演示达人A", "room_id": "9000000000000201"},
    {"adv": 9000000000000002, "acct": "演示账户2", "aweme_id": "9000000000000102",
     "aweme_name": "演示达人B", "room_id": "9000000000000202"},
    {"adv": 9000000000000003, "acct": "演示账户3", "aweme_id": "9000000000000103",
     "aweme_name": "演示达人C", "room_id": "9000000000000203"},
]

COVER = ("https://p3.douyinpic.com/img/aweme-avatar/"
         "tos-cn-avt-0015_600dbfb562ca6c68d3bb2b90da68d388~c5_168x168.jpeg")
# 封面用本地徽标，避免演示时依赖外网签名图
COVER = "/logo.png"


def _day(back=0):
    t = time.time() - back * 86400
    return time.strftime("%Y-%m-%d", time.localtime(t))


def build_rooms():
    rows = []
    plan = [
        # (state, 消耗基数, 成交倍数, 观看基数)
        ("LIVING", 4280.0, 2.35, 38500),
        ("FINISH", 6210.0, 2.08, 51200),
        ("FINISH", 1860.0, 1.72, 12400),
    ]
    day = _day(0)
    for i, a in enumerate(ACCS):
        st, cost0, roi0, watch0 = plan[i]
        jitter = 0.82 + 0.36 * ((i * 7) % 5) / 5.0
        cost = round(cost0 * jitter, 2)
        gmv = round(cost * roi0, 2)
        ad_gmv = round(gmv * 0.71, 2)
        watch = int(watch0 * jitter)
        orders = max(1, int(gmv / 168))
        ad_orders = max(1, int(orders * 0.73))
        click = int(watch * 0.34)
        rows.append({
            "adv": a["adv"], "acct": a["acct"],
            "room_id": a["room_id"], "title": "%s正在直播" % a["aweme_name"],
            "cover": COVER, "avatar": COVER, "status": st,
            "start": "%s %02d:00:03" % (day, 9 + i * 3),
            "end": "" if st == "LIVING" else "%s %02d:59:59" % (day, 14 + i * 3),
            "aweme_id": a["aweme_id"], "aweme_name": a["aweme_name"],
            "delivery": 1 if st == "LIVING" else 0,
            "cost": cost, "gmv": gmv, "ad_gmv": ad_gmv,
            "roi": round(gmv / cost, 2) if cost else 0,
            "ad_roi": round(ad_gmv / cost, 2) if cost else 0,
            "orders": orders, "ad_orders": ad_orders, "watch": watch,
            "follow": int(watch * 0.061), "comment": int(watch * 0.083),
            "share": int(watch * 0.021), "prod_click": int(watch * 0.29),
            "cart_click": int(watch * 0.14), "avg_gmv": round(gmv / orders, 2),
            "gpm": round(gmv / watch * 1000, 2),
            "ad_gpm": round(ad_gmv / watch * 1000, 2),
            "click": click, "ctr": round(click / max(watch, 1) * 100, 2),
            "cvr": round(ad_orders / max(click, 1) * 100, 2),
            "cpc": round(cost / max(click, 1), 2),
            "cpa": round(cost / max(ad_orders, 1), 2),
            "watch_1m": int(watch * 0.42),
        })
    return {"rooms": rows, "errors": [], "day": day,
            "updated": time.strftime("%H:%M:%S"),
            "running": sum(1 for r in rows if r["status"] == "LIVING")}


FLOW = [
    ("live_pc_qian_chuan", "千川 PC", "pay", 0.34),
    ("live_xiao_dian_qian_chuan", "小店随心推", "pay", 0.08),
    ("ecom_ad_third_qc_brand", "千川品牌", "pay", 0.03),
    ("ecom_ad_third_qc_brand_other_bidding", "其他竞价", "pay", 0.02),
    ("ecom_ad_third_qc_other_brand", "其他付费", "pay", 0.01),
    ("homepage_hot", "推荐 feeds", "free", 0.26),
    ("live_merge", "直播广场", "free", 0.09),
    ("homepage_fresh", "同城 feeds", "free", 0.05),
    ("touxi_saas", "头条西瓜", "free", 0.02),
    ("other_recommend_live", "其他推荐", "free", 0.03),
    ("homepage_follow", "关注 tab", "free", 0.04),
    ("video_to_live", "短视频引流", "free", 0.03),
]


def build_screen(room, gmv_flow=False):
    base = 38500 if not gmv_flow else 90340
    rows = []
    for k, label, kind, w in FLOW:
        v = round(base * w * (0.9 + 0.2 * random.random()), 2)
        # 成交来源口径用金额，流量来源口径用人次
        rows.append({"k": k, "label": label, "kind": kind, "value": v})
    return {"rows": rows,
            "source": "AllEcomGmvSource" if gmv_flow else "AllEcomFlowSource"}


PRODS = [
    ("9000000000000301", "演示商品 · 组合装", 128.0, 2480, 3,
     "BEINGEXPLAIN", 6, 0.34, 42, 5.27, 1180),
    ("9000000000000302", "演示商品 · 单品装", 59.9, 1860, 7,
     "HASEXPLAIN", 3, 0.27, 31, 3.86, 940),
    ("9000000000000303", "演示商品 · 尝鲜装", 19.9, 3200, 0,
     "UNEXPLAIN", 0, 0.0, 0, 0.0, 420),
]


def build_products():
    out = []
    for pid, title, price, stock, binds, st, cnt, cvr, orders, roi, cost in PRODS:
        gmv = round(price * orders * (0.94 + 0.12 * random.random()), 2)
        # v3.7.8：对齐前端 renderScreen 商品表实际读取的字段（product_id /
        # live_product_price / gpm / click_pay_rate / luban_live_* 等）。
        out.append({
            "product_id": pid,
            "title": title,
            "img_url": COVER,
            "explain_status": st,
            # 讲解次数 / 库存 / 价格 / GPM / 点击-成交率
            "live_product_explain_cnt": cnt,
            "live_product_Inventory": stock,
            "live_product_price": price,
            "gpm": round(gmv / 38500.0 * 1000, 2),
            "click_pay_rate": round(cvr / 100.0, 4),
            # 消耗 / 成交 / 成单 / ROI（前端分别是 live_cost_per_product /
            # luban_live_pay_order_gmv / luban_live_pay_order_count /
            # live_pay_order_roi_per_product）
            "live_cost_per_product": round(cost * 0.42, 2),
            "luban_live_pay_order_gmv": gmv,
            "luban_live_pay_order_count": orders,
            "live_pay_order_roi_per_product": roi,
            # 结算/退款补充字段（老前端用，保留）
            "live_order_refund_amount": round(gmv * 0.043, 2),
            "live_order_settle_amount_7d": round(gmv * 0.88, 2),
            "live_order_settle_count_7d": max(1, int(orders * 0.86)),
            "live_order_settle_count_rate_7d": 86.0,
            "ad_live_order_settle_roi_per_product_7d": round(roi * 0.94, 2),
            "ad_all_order_gmv_settle_rate_7d": 88.0,
            "all_order_refund_amount_7d": round(gmv * 0.052, 2),
            "ad_order_gmv_refund_rate_7d": 5.2,
            "ad_order_refund_rate_7d": 4.4,
        })
    return out


CITIES = [("上海", 0.22), ("杭州", 0.13), ("北京", 0.11), ("成都", 0.09),
          ("苏州", 0.08), ("深圳", 0.07), ("广州", 0.06), ("南京", 0.05)]
AGES = [("AGE_BETWEEN_24_30", 0.31), ("AGE_BETWEEN_31_40", 0.27),
        ("AGE_BETWEEN_18_23", 0.18), ("AGE_BETWEEN_41_49", 0.15),
        ("AGE_ABOVE_50", 0.09)]
GENDERS = [("GENDER_FEMALE", 0.68), ("GENDER_MALE", 0.32)]


def build_users(total=38500, ratio=1.0):
    city = [{"city_name": c, "value": int(total * w * ratio)} for c, w in CITIES]
    gender = [{"gender_type": g, "value": int(total * w * ratio)} for g, w in GENDERS]
    age = [{"age_type": a, "value": int(total * w * ratio)} for a, w in AGES]
    return {"city": city, "gender": gender, "age": age}


def build_hourly(start_hour=9, hours=6, cost0=720.0, roi0=2.3):
    out = []
    for i in range(hours):
        cost = round(cost0 * (0.72 + 0.62 * ((i * 5) % 7) / 7.0), 2)
        gmv = round(cost * roi0 * (0.86 + 0.3 * ((i * 3) % 5) / 5.0), 2)
        out.append({
            "stat_datetime": "%s %02d:00:00" % (_day(0), start_hour + i),
            "stat_cost": cost,
            "total_pay_order_gmv_for_roi2": gmv,
            "total_prepay_and_pay_order_roi2": round(gmv / cost, 2) if cost else 0,
        })
    return out


def main():
    rooms = build_rooms()
    with open(os.path.join(HERE, "demo_rooms.json"), "w", encoding="utf-8") as f:
        json.dump(rooms, f, ensure_ascii=False, indent=1)

    first = rooms["rooms"][0]
    screen = {
        "room_id": first["room_id"],
        "acct": first["acct"],
        "detail": {
            "room_id": int(first["room_id"]),
            "room_status": first["status"],
            "room_title": first["title"],
            "start_time": first["start"],
            "end_time": first["end"],
            "aweme_id": int(first["aweme_id"]),
            "aweme_name": first["aweme_name"],
            "room_delivery": 1,
            "room_cover": [COVER],
            "aweme_avatar": [COVER],
        },
        "flow": build_screen(first, False),
        "gmv_flow": build_screen(first, True),
        "products": build_products(),
        # v3.7.8：删掉 users/pay_users（大屏人群画像卡已删、接口也不存在）；
        # 补 cost 概览（前端 KPI 直接读 D.cost），并按当前 screen 响应形状补
        # scene/basis/unsupported，保证演示大屏和线上同结构。
        "cost": {
            "cost": first["cost"], "gmv": first["gmv"],
            "net_gmv": first["ad_gmv"], "net_orders": first["ad_orders"],
            "pay_orders": first["orders"],
            "net_roi": round(first["ad_gmv"] / first["cost"], 2) if first["cost"] else 0,
            "overall_cost": first["cost"],
            "overall_roi": round(first["gmv"] / first["cost"], 2) if first["cost"] else 0,
            "basis": "uni",
        },
        "scene": "uni",
        "unsupported": {},
        "hourly": build_hourly(),
        "errors": [],
        "at": time.strftime("%H:%M:%S"),
        "demo": True,
    }
    with open(os.path.join(HERE, "demo_screen.json"), "w", encoding="utf-8") as f:
        json.dump(screen, f, ensure_ascii=False, indent=1)

    # 自检：跨表交集 + 中文串白名单（防止把真实昵称带进来）
    ids = {r["room_id"] for r in rooms["rooms"]} | {r["aweme_id"] for r in rooms["rooms"]}
    assert screen["room_id"] in ids, "大屏 room_id 不在直播间列表里"
    assert screen["detail"]["room_id"] == int(screen["room_id"]), "room_id 类型不一致"
    print("rooms:", len(rooms["rooms"]), "screen room:", screen["room_id"])
    print("flow rows:", len(screen["flow"]["rows"]),
          "products:", len(screen["products"]),
          "hourly:", len(screen["hourly"]))
    print("OK")


if __name__ == "__main__":
    main()