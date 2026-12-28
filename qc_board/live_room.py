#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""直播间数据层（v3.7.0 新增）：今日直播间 / 详情 / 流量来源 / 商品 / 画像 / 小时曲线。

和 live.py 的分工（别混，两套完全不同的接口）：
  live.py      抖音号维度 · 计费口径（全域/乘方 topic）· 一条抖音号 = 一条直播计划
  live_room.py 直播间维度 · 全部流量口径（含自然）· 一个直播间 = 一场直播

⚠️ 三个必须记住的口径（都实测过，踩了会报 40002 / 40000 / 空数据）：
  1) `today_live/*` 系列用 **aweme_id（数字 uid）**，例如 LONG_ID。
     计划列表 room_info[].anchor_id 返回的是 **aweme_show_id 字符串**（xindongdashizaza），
     两者混用会报 40002「Account doesn't exist」或 40000。
  2) `report/today_live/room/data/get`（直播大屏数据）的 data_topic **只认
     ROOM_FLOW_PERFORMANCE / ROOM_PRODUCT_LIST**；而 `report/today_live/room/config/get`
     返回的 topic 名是 board_traffic_source / board_product_list —— 对不上，
     这是官方自己不一致。所以本模块**不走 data/get**，直接走
     `today_live/room/flow_performance|product_list`，实测更稳、字段更全。
  3) `today_live/room/get` 的 fields 必填，且**只能传文档里列出的那些**；
     传一个不认识的字段名整批报 40000。FIELDS 白名单在下面写死。
  4) 频控 40100 是「全体开发者共享额度」，跟自己的 QPS 无关，随时会撞。
     所以所有请求走 _get() 统一退避，并且**一律带缓存**，绝不让前端直连。
"""
import json
import threading
import time

import live as _live
import qc_api

P_ROOMS = "/open_api/v1.0/qianchuan/today_live/room/get/"
P_DETAIL = "/open_api/v1.0/qianchuan/today_live/room/detail/get/"
P_FLOW = "/open_api/v1.0/qianchuan/today_live/room/flow_performance/get/"
P_PROD = "/open_api/v1.0/qianchuan/today_live/room/product_list/get/"
P_USER = "/open_api/v1.0/qianchuan/today_live/room/user/get/"
P_CFG = "/open_api/v1.0/qianchuan/report/today_live/room/config/get/"
P_DIM_ROOM = "/open_api/v1.0/qianchuan/report/uni_promotion/dimension_data/room/get/"
P_AWEME = "/open_api/v1.0/qianchuan/uni_aweme/authorized/get/"
# v3.7.2 关键修正：直播间**消耗不在** today_live/room/get 里（那里 stat_cost 恒 0），
# 也不在 flow_performance（那是流量口径，只有 2 个指标）。
# 真正带消耗的是大屏数据接口的 ROOM_PRODUCT_LIST topic —— 但它的维度**禁止传 room_id**，
# room_id 只能当 filters。所以：按 product_id 聚合拿到每个商品的消耗，再由调用方求和。
P_SCREEN_DATA = "/open_api/v1.0/qianchuan/report/today_live/room/data/get/"
SCREEN_COST_METRICS = ["live_cost_per_product", "luban_live_pay_order_gmv",
                       "luban_live_pay_order_count", "live_pay_order_roi_per_product"]

# 直播间列表可用字段（白名单，多传一个报 40000）
FIELDS = [
    "stat_cost", "click_cnt", "ctr", "cpm_platform", "cpc_platform",
    "ecp_convert_cnt", "ecp_convert_rate", "ecp_cpa_platform",
    "live_pay_order_gmv_alias", "luban_live_pay_order_gmv",
    "live_pay_order_gmv_roi", "ad_live_prepay_and_pay_order_gmv_roi",
    "live_pay_order_count_alias", "luban_live_pay_order_count",
    "live_create_order_count_alias",
    "total_live_watch_cnt", "total_live_follow_cnt", "total_live_comment_cnt",
    "total_live_share_cnt", "live_click_product_count_alias",
    "live_click_cart_count_alias", "live_pay_order_gmv_avg",
    "live_watch_one_minute_count", "total_live_pay_order_gpm",
    "luban_live_pay_order_gpm",
]

# 商品列表可用字段（白名单）
PROD_FIELDS = [
    "live_cost_per_product", "luban_live_pay_order_gmv",
    "luban_live_pay_order_count", "live_product_explain_cnt",
    "live_order_refund_amount", "live_order_settle_amount_7d",
    "live_order_settle_count_7d", "live_order_settle_count_rate_7d",
    "ad_live_order_settle_roi_per_product_7d", "ad_live_order_settle_cost_per_product_7d",
    "ad_all_order_gmv_settle_rate_7d", "all_order_refund_amount_7d",
    "ad_order_gmv_refund_rate_7d", "ad_order_refund_rate_7d",
    "live_pay_order_roi_per_product",
]

# v3.7.7 官方直播大屏「流量来源 / 成交渠道构成」的拆分维度。
# 来源：report/today_live/room/config/get 的 board_traffic_source 配置里
# dimension=combined_third_flow_category_expand_ecom_nature 的 range_values
# （label=字段名，value=中文），实测 data/get ROOM_FLOW_PERFORMANCE 返回 22~24 行。
# 和上面 flow_performance 的 FLOW_LABEL 不同：这里的分类是官方大屏口径，
# 包含 搜索 / 抖音商城推荐 / 个人主页&店铺&橱窗 / 头条西瓜 / 活动页 等。
SCREEN_FLOW_DIM = "combined_third_flow_category_expand_ecom_nature"
SCREEN_FLOW_LABEL = {
    "nature_recommend_feeds": "推荐feeds",
    "nature_search": "搜索",
    "nature_homepage_shop_showcase": "个人主页&店铺&橱窗",
    "nature_douyin_mall_recommend": "抖音商城推荐",
    "nature_toutiao_xigua": "头条西瓜",
    "nature_follow_tab": "关注tab",
    "nature_live_square": "直播广场",
    "nature_video_flow": "短视频引流",
    "nature_activity_page": "活动页",
    "nature_neighbor_feeds": "同城feeds",
    "nature_other_recommend": "其他推荐场景",
    "ad_qianchuan_pc": "千川PC投放",
    "ad_small_shop": "小店随心推",
    "ad_dou_plus": "DOU+投放",
    "ad_other_auction": "其他竞价投放",
    "ad_non_qianchuan_brand": "非千川品牌投放",
    "ad_qianchuan_brand_videolive": "千川品牌videolive广告",
    "ad_qianchuan_brand_videolive_service": "千川品牌videolive服务",
    "ad_qianchuan_brand_feedslive": "千川品牌feedslive广告",
    "ad_qianchuan_brand_feedslive_service": "千川品牌feedslive服务",
    "ad_qianchuan_brand_search": "千川品牌搜索品专",
    "ad_qianchuan_brand_mall_guess_like": "千川品牌商城猜你喜欢",
    "ad_qianchuan_brand_others": "千川品牌其他",
    "others": "其他",
}

# v3.7.7 官方大屏「售卖商品」的完整列。config/get 的 board_product_list 里
# product_name / product_image / product_discount_price / product_stock /
# live_product_explain_cnt / product_explain_status / GPM / 点击-成交转化率
# 都只是「维度」，但 data/get ROOM_PRODUCT_LIST 把维度当列返回 → 乘方场次
# 也能拿到商品标题/图/价/库存/讲解/GPM（today_live/room/product_list 对 cf 返回空）。
SCREEN_PROD_DIMS = [
    "product_id", "product_name", "product_image", "product_discount_price",
    "product_stock", "live_product_explain_cnt", "product_explain_status",
    "product_total_live_pay_order_gpm_ecom", "product_click_pay_ucnt_ratio",
    "product_live_pay_order_gmv_alias", "product_live_pay_order_count_alias",
]
# 商品讲解状态：config 只列了 1=未讲解 / 2=已讲解；实测 3=讲解中（在播商品）
EXPLAIN_STATUS_TXT = {"1": "未讲解", "2": "已讲解", "3": "讲解中"}

# 流量来源字段 → 中文（顺序就是页面展示顺序：先付费后自然）
FLOW_LABEL = [
    ("live_pc_qian_chuan", "千川 PC", "pay"),
    ("live_xiao_dian_qian_chuan", "小店随心推", "pay"),
    ("ecom_ad_third_qc_brand", "千川品牌", "pay"),
    ("ecom_ad_third_qc_brand_other_bidding", "其他竞价", "pay"),
    ("ecom_ad_third_qc_other_brand", "其他付费", "pay"),
    ("homepage_hot", "推荐 feeds", "free"),
    ("live_merge", "直播广场", "free"),
    ("homepage_fresh", "同城 feeds", "free"),
    ("touxi_saas", "头条西瓜", "free"),
    ("other_recommend_live", "其他推荐", "free"),
    ("homepage_follow", "关注 tab", "free"),
    ("video_to_live", "短视频引流", "free"),
    # v3.7.7：官方 flow_performance 还有这 5 类来源，之前漏配 → uni 场次
    # 「流量来源/成交渠道构成」少显示 搜索/抖音商城推荐/个人主页&店铺&橱窗/
    # 活动页/其他，看起来像数据缺失（官方大屏是有的）。
    ("general_search", "搜索", "free"),
    ("douyin_shopping_center", "抖音商城推荐", "free"),
    ("others_homepage", "个人主页&店铺&橱窗", "free"),
    ("activity", "活动页", "free"),
    ("ecom_other", "其他", "free"),
]

_CACHE = {}
_CACHE_LOCK = threading.Lock()


def _get(path, params, retries=4, label=""):
    """统一 GET：40100/40110 是共享频控，50000 是服务端瞬时故障，都退避重试；
    其它错误立刻抛（参数错/没权限，重试一万次也没用）。"""
    last = ""
    for i in range(retries):
        try:
            r = qc_api.get(path, params)
        except Exception as e:
            last = str(e)[:120]
            time.sleep(2 * (i + 1))
            continue
        code = r.get("code")
        if code == 0:
            return r
        last = "code=%s %s" % (code, str(r.get("message"))[:90])
        if code in (40100, 40110):
            time.sleep(3 * (i + 1))
            continue
        if code == 50000:
            # 实测「抖音号列表」偶发 50000，同参数重试即 OK（与归档 400153 同类）
            time.sleep(1.5 * (i + 1))
            continue
        if code == 400153:
            # v3.7.7：直播大屏 data/get 在播中偶发 400153「请求参数设置错误」，
            # 同参数隔 1 秒重试即成功（实测今日场连续 3 次里第 3 次撞上），
            # 属平台瞬时抖动，不当参数错直接抛。
            time.sleep(2 * (i + 1))
            continue
        raise RuntimeError("%s%s" % (label + "：" if label else "", last))
    raise RuntimeError("%s%s" % (label + "：" if label else "", last or "未知错误"))


def _cache(key, ttl, fn):
    """带时效的内存缓存。fn 出异常不写缓存，直接把异常抛给上层。"""
    now = time.time()
    with _CACHE_LOCK:
        c = _CACHE.get(key)
    if c and now - c[0] < ttl:
        return c[1]
    v = fn()
    with _CACHE_LOCK:
        _CACHE[key] = (now, v)
    return v


def clear_cache():
    with _CACHE_LOCK:
        _CACHE.clear()


def _ttl(day, live_ttl, hist_ttl):
    """v3.7.8 延迟修复：按「今天 / 历史」区分缓存 TTL。

    原来今日路径 detail=120s、product_rows=120s、cf_hourly=600s（且 live.py
    hourly_cf 内部还叠一层 600s，合计最长约 20 分钟不更新）——用户实测 16:39
    官方大屏消耗 992 元，我们大屏「分时消耗」合计只有 783 元（15:00=58、
    16:00=725，两小时前拉的旧值）。
    历史日期的数据不会再变，保持原长 TTL 省接口额度；只有「今天」是活的，
    用短 TTL。day 为空也按今天算（详情没进来时无法判断日期，宁可多拉一次）。
    """
    d = str(day or "")[:10]
    if not d or d == time.strftime("%Y-%m-%d"):
        return live_ttl
    return hist_ttl


# ── 基础取数 ────────────────────────────────────────────────────────────
def rooms(adv, aweme_id, day, ttl=None):
    """某抖音号在某天的直播间列表（含整场累计指标）。"""
    ttl = ttl if ttl is not None else _ttl(day, 30, 60)
    def go():
        r = _get(P_ROOMS, {
            "advertiser_id": int(adv), "aweme_id": int(aweme_id),
            "date_time": day, "fields": json.dumps(FIELDS),
            "room_status": "ALL", "page": 1, "page_size": 20,
        }, label="直播间列表")
        return (r.get("data") or {}).get("room_list") or []
    return _cache("rooms:%s:%s:%s" % (adv, aweme_id, day), ttl, go)


def detail(adv, room_id, day=None, ttl=None):
    """直播间详情。v3.7.8：加 day 参数只为区分今天(60s)/历史(120s) TTL。"""
    ttl = ttl if ttl is not None else _ttl(day, 60, 120)

    def go():
        r = _get(P_DETAIL, {"advertiser_id": int(adv), "room_id": int(room_id)},
                 label="直播间详情")
        return r.get("data") or {}
    return _cache("dtl:%s:%s" % (adv, room_id), ttl, go)


def flow(adv, room_id, source="AllEcomFlowSource", ttl=90):
    """流量来源构成。source: AllEcomFlowSource(流量) / AllEcomGmvSource(成交)。"""
    def go():
        r = _get(P_FLOW, {"advertiser_id": int(adv), "room_id": int(room_id),
                          "flow_source": source}, label="流量来源")
        d = r.get("data") or {}
        # 归一成 [{k,label,kind,value}]，前端直接用，别在前端再做一次映射
        out = []
        for k, label, kind in FLOW_LABEL:
            v = d.get(k)
            if v is None:
                continue
            out.append({"k": k, "label": label, "kind": kind, "value": float(v or 0)})
        return {"rows": out, "source": source}
    return _cache("flow:%s:%s:%s" % (adv, room_id, source), ttl, go)


def _flow_split_rows(adv, room_id, day, page_size=100, label="流量来源拆分"):
    """v3.7.7 data/get ROOM_FLOW_PERFORMANCE 按官方来源维度拆分的原始行。

    dimensions 传 SCREEN_FLOW_DIM 时 room_id 过滤依然生效（实测 12-05 场
    719 = flow_real() 空维度合计 719，逐来源相加完全一致）。
    """
    r = _get(P_SCREEN_DATA, {
        "advertiser_id": int(adv),
        "data_topic": "ROOM_FLOW_PERFORMANCE",
        "dimensions": json.dumps([SCREEN_FLOW_DIM]),
        "metrics": json.dumps(["total_live_watch_cnt_flow_ecom",
                               "total_live_pay_order_gmv_flow_ecom"]),
        "filters": json.dumps([{"field": "room_id", "type": 1, "operator": 7,
                                "values": [str(room_id)]}]),
        "order_by": json.dumps([{"type": 2, "field": "total_live_watch_cnt_flow_ecom"}]),
        "start_time": "%s 00:00:00" % day,
        "end_time": "%s 23:59:59" % day,
        "page": 1, "page_size": page_size,
    }, label=label)
    return (r.get("data") or {}).get("rows") or []


def _parse_flow_split(rows):
    """把来源维度行解析成前端要的 flow / gmv_flow 两个列表。

    返回 {"flow": [{k,label,kind,value}], "gmv_flow": [...],
          "watch": 合计进入人次, "gmv": 合计成交金额}
    kind=pay/free 供前端分「付费/自然」两栏；0 值来源不展示，避免大屏一屏 0。
    """
    flow, gmv_flow = [], []
    tw = tg = 0.0
    for x in rows:
        dd = (x.get("dimensions") or {}).get(SCREEN_FLOW_DIM) or {}
        k = str(dd.get("Value") or "")
        m = x.get("metrics") or {}
        w = _num((m.get("total_live_watch_cnt_flow_ecom") or {}).get("Value"))
        g = _num((m.get("total_live_pay_order_gmv_flow_ecom") or {}).get("Value"))
        tw += w
        tg += g
        label = SCREEN_FLOW_LABEL.get(k) or str(dd.get("ValueStr") or k or "其他")
        kind = "pay" if k.startswith("ad_") else "free"
        if w > 0:
            flow.append({"k": k, "label": label, "kind": kind, "value": round(w, 0)})
        if g > 0:
            gmv_flow.append({"k": k, "label": label, "kind": kind, "value": round(g, 2)})
    gmv_flow.sort(key=lambda z: -z["value"])
    return {"flow": flow, "gmv_flow": gmv_flow, "watch": int(tw), "gmv": round(tg, 2)}


def flow_breakdown(adv, room_id, day=None, ttl=None):
    """v3.7.7 官方大屏口径的「流量来源 / 成交渠道构成」（按来源拆分）。

    之前 flow_performance 对 cf 返回空，被误判成「乘方不提供来源拆分」；
    实际走 data/get ROOM_FLOW_PERFORMANCE + 来源维度就能拿到（含付费+自然），
    12-05 示例账户E场 22 行 / 719 人次，今日在播场同样有值。
    """
    day = day or time.strftime("%Y-%m-%d")
    ttl = ttl if ttl is not None else _ttl(day, 60, 120)

    def go():
        return _parse_flow_split(_flow_split_rows(adv, room_id, day))  # v3.7.7
    return _cache("flowb:%s:%s:%s" % (adv, room_id, day), ttl, go)


def products(adv, room_id, ttl=90):
    def go():
        r = _get(P_PROD, {"advertiser_id": int(adv), "room_id": int(room_id),
                          "fields": json.dumps(PROD_FIELDS),
                          "explain_status": "ALL"}, label="直播间商品")
        return (r.get("data") or {}).get("list") or []
    return _cache("prod:%s:%s" % (adv, room_id), ttl, go)


def flow_real(adv, room_id, day=None, ttl=None):
    """v3.7.2：直播间真实进人/成交（全流量）。

    ⚠️ 又一个坑：同样是大屏 data/get + ROOM_FLOW_PERFORMANCE，
    但 `dimensions` 必须传 **空数组 []**，room_id 才在 filters 里生效。
    传 ["combined_third_flow_..."] 会把 room_id 过滤丢掉，返回全部直播间的合计。
    实测传 [] 拿到 719 人次（罗盘同场 555，差异是时间窗口）。
    """
    day = day or time.strftime("%Y-%m-%d")
    ttl = ttl if ttl is not None else _ttl(day, 60, 120)

    def go():
        r = _get(P_SCREEN_DATA, {
            "advertiser_id": int(adv),
            "data_topic": "ROOM_FLOW_PERFORMANCE",
            "dimensions": json.dumps([]),
            "metrics": json.dumps(["total_live_watch_cnt_flow_ecom",
                                   "total_live_pay_order_gmv_flow_ecom"]),
            "filters": json.dumps([{"field": "room_id", "type": 1, "operator": 7,
                                    "values": [str(room_id)]}]),
            "order_by": json.dumps([{"type": 2, "field": "total_live_watch_cnt_flow_ecom"}]),
            "start_time": "%s 00:00:00" % day,
            "end_time": "%s 23:59:59" % day,
            "page": 1, "page_size": 10,
        }, label="直播间进人")
        rows = (r.get("data") or {}).get("rows") or []
        m = (rows[0].get("metrics") if rows else {}) or {}
        base = {"watch": int((m.get("total_live_watch_cnt_flow_ecom") or {}).get("Value", 0) or 0),
                "gmv": float((m.get("total_live_pay_order_gmv_flow_ecom") or {}).get("Value", 0) or 0)}
        # v3.7.7：顺带取官方大屏口径的「流量来源 / 成交渠道构成」拆分 —— 同一个
        # data/get 接口，只是 dimensions 换成来源维度。放在这里是为了复用本函数
        # 的缓存窗口，且 screen() 里这一项出错不单独计入 errors（非关键路径）。
        try:
            base["by_source"] = _parse_flow_split(_flow_split_rows(adv, room_id, day, label="流量来源"))
        except Exception:
            base["by_source"] = {}
        return base
    return _cache("freal:%s:%s:%s" % (adv, room_id, day), ttl, go)


def product_rows(adv, room_id, day=None, ttl=None):
    """ROOM_PRODUCT_LIST 按「商品维度」的原始行（v3.7.6 从 room_cost 拆出来）。

    ⚠️ 为什么必须是这个接口（实测三条都对不上）：
      1) `today_live/room/get` 的 stat_cost 恒为 0 —— 它只给流量侧指标；
      2) `flow_performance` 是流量口径，只有 2 个指标（进人次数 / 成交金额），没有消耗；
      3) 真正带 `live_cost_per_product` 的是大屏数据接口的 ROOM_PRODUCT_LIST，
         但它的**维度禁止传 room_id**（传了整批 40000），room_id 只能放 filters。
    所以：维度用 ["product_id"]，room_id 走 filters，逐商品取消耗/成交。

    乘方（cf）场次也能拿到这里的行（实测 12-05 示例账户E 4 个商品、消耗 269.53 元），
    只是这个「只传 product_id」的版本没有 title / 价格 / 讲解 / 库存 —— 那几项
    在 `today_live/room/product_list` 里对 cf 返回空；v3.7.7 起改由
    product_screen_rows() 把 config 里的商品伪维度一起传给 data/get ROOM_PRODUCT_LIST
    拿全（cf 也有标题/图/价/库存/讲解/GPM/点击-成交率），本函数保留作 room_cost 的
    轻量口径与大屏「商品详情取不到」时的兜底。
    """
    day = day or time.strftime("%Y-%m-%d")
    ttl = ttl if ttl is not None else _ttl(day, 60, 120)

    def go():
        out = []
        page = 1
        while page <= 5:
            r = _get(P_SCREEN_DATA, {
                "advertiser_id": int(adv),
                "data_topic": "ROOM_PRODUCT_LIST",
                "dimensions": json.dumps(["product_id"]),
                "metrics": json.dumps(SCREEN_COST_METRICS),
                "filters": json.dumps([{"field": "room_id", "type": 1, "operator": 7,
                                        "values": [str(room_id)]}]),
                "order_by": json.dumps([{"type": 2, "field": "live_cost_per_product"}]),
                "start_time": "%s 00:00:00" % day,
                "end_time": "%s 23:59:59" % day,
                "page": page, "page_size": 100,
            }, label="直播间消耗")
            rows = (r.get("data") or {}).get("rows") or []
            for x in rows:
                dd = x.get("dimensions") or {}
                m = x.get("metrics") or {}
                pid = str((dd.get("product_id") or {}).get("Value") or "")
                cost = _num((m.get("live_cost_per_product") or {}).get("Value"))
                gmv = _num((m.get("luban_live_pay_order_gmv") or {}).get("Value"))
                orders = int(_num((m.get("luban_live_pay_order_count") or {}).get("Value")))
                roi = _num((m.get("live_pay_order_roi_per_product") or {}).get("Value"))
                if not pid and not cost and not gmv:
                    continue
                out.append({"product_id": pid, "cost": round(cost, 2),
                            "gmv": round(gmv, 2), "orders": orders,
                            "roi": round(roi, 2)})
            pi = (r.get("data") or {}).get("page_info") or {}
            if len(rows) < 100 or page >= (pi.get("total_page") or 1):
                break
            page += 1
        return out
    return _cache("prows:%s:%s:%s" % (adv, room_id, day), ttl, go)


def product_screen_rows(adv, room_id, day=None, ttl=None):
    """v3.7.7 大屏「售卖商品」完整行：商品详情 + 投放指标。

    还是 data/get ROOM_PRODUCT_LIST，但把 config 里那批「维度」当列一起传：
    product_name / product_image / product_discount_price / product_stock /
    live_product_explain_cnt / product_explain_status / GPM /
    product_click_pay_ucnt_ratio / 累积 GMV / 累计成交订单。
    实测乘方场次（示例账户E 12-05 / 今日）都能拿回标题、图、价格(分)、库存、讲解次数，
    所以「乘方无商品详情」这条限制已经不存在了（today_live/room/product_list
    对乘方仍返回空，但大屏数据接口给）。

    返回行与 products()（product_list 接口）字段名对齐，前端同一套渲染：
      title / img_url / explain_status / live_product_price(元) /
      live_product_explain_cnt / live_product_Inventory / gpm / click_pay_rate，
      外加投放侧 live_cost_per_product / luban_live_pay_order_gmv /
      luban_live_pay_order_count / live_pay_order_roi_per_product。
    """
    day = day or time.strftime("%Y-%m-%d")
    ttl = ttl if ttl is not None else _ttl(day, 60, 120)

    def go():
        out = []
        page = 1
        while page <= 5:
            r = _get(P_SCREEN_DATA, {
                "advertiser_id": int(adv),
                "data_topic": "ROOM_PRODUCT_LIST",
                "dimensions": json.dumps(SCREEN_PROD_DIMS),
                "metrics": json.dumps(SCREEN_COST_METRICS),
                "filters": json.dumps([{"field": "room_id", "type": 1, "operator": 7,
                                        "values": [str(room_id)]}]),
                "order_by": json.dumps([{"type": 2, "field": "live_cost_per_product"}]),
                "start_time": "%s 00:00:00" % day,
                "end_time": "%s 23:59:59" % day,
                "page": page, "page_size": 100,
            }, label="直播间商品详情")
            rows = (r.get("data") or {}).get("rows") or []
            for x in rows:
                dd = x.get("dimensions") or {}
                m = x.get("metrics") or {}

                def dv(k):
                    return (dd.get(k) or {}).get("Value")
                pid = str(dv("product_id") or "")
                if not pid:
                    continue
                price_fen = _num(dv("product_discount_price"))
                cost = _num((m.get("live_cost_per_product") or {}).get("Value"))
                gmv = _num((m.get("luban_live_pay_order_gmv") or {}).get("Value"))
                orders = int(_num((m.get("luban_live_pay_order_count") or {}).get("Value")))
                roi = _num((m.get("live_pay_order_roi_per_product") or {}).get("Value"))
                out.append({
                    "product_id": pid,
                    "title": str(dv("product_name") or ""),
                    "img_url": str(dv("product_image") or ""),
                    "explain_status": EXPLAIN_STATUS_TXT.get(str(dv("product_explain_status") or ""), ""),
                    "live_product_price": round(price_fen / 100.0, 2),  # 接口单位：分
                    "live_product_explain_cnt": int(_num(dv("live_product_explain_cnt"))),
                    "live_product_Inventory": (int(_num(dv("product_stock")))
                                               if dv("product_stock") is not None else None),
                    "gpm": round(_num(dv("product_total_live_pay_order_gpm_ecom")), 2),
                    "click_pay_rate": round(_num(dv("product_click_pay_ucnt_ratio")), 4),
                    "cum_gmv": round(_num(dv("product_live_pay_order_gmv_alias")), 2),
                    "cum_orders": int(_num(dv("product_live_pay_order_count_alias"))),
                    "live_cost_per_product": round(cost, 2),
                    "luban_live_pay_order_gmv": round(gmv, 2),
                    "luban_live_pay_order_count": orders,
                    "live_pay_order_roi_per_product": round(roi, 2),
                })
            pi = (r.get("data") or {}).get("page_info") or {}
            if len(rows) < 100 or page >= (pi.get("total_page") or 1):
                break
            page += 1
        return out
    return _cache("psrows:%s:%s:%s" % (adv, room_id, day), ttl, go)


def room_cost(adv, room_id, day=None, ttl=None):
    """直播间真实消耗 / 成交（按商品维度聚合求和）。

    实测某品牌场次 4 个商品合计 312.1 元（罗盘显示 334.4，
    差额是罗盘含了未落到商品维度的部分），已经能对上量级。
    """
    day = day or time.strftime("%Y-%m-%d")
    ttl = ttl if ttl is not None else _ttl(day, 60, 120)
    rows = product_rows(adv, room_id, day, ttl)
    return {"cost": round(sum(r["cost"] for r in rows), 2),
            "gmv": round(sum(r["gmv"] for r in rows), 2),
            "orders": sum(int(r["orders"] or 0) for r in rows),
            "n_products": len(rows)}


# ── 乘方（cf）场次 ──────────────────────────────────────────────────────
# 为什么大屏要单独开 cf 分支（2026-12-06 线上只读复现，示例账户E adv=1000000000000005）：
#   同一场 12-05 直播（room LONG_ID，cf 计划 LONG_ID）——
#   · today_live/room/{flow_performance,product_list,user} 全返回空 → 大屏
#     「流量来源 / 成交来源 / 人群画像 / 商品详情」整块暂无数据；
#   · uni_promotion/dimension_data/room（小时曲线）有 4 行但 stat_cost 全 0
#     → 分时消耗/成交画出来全是 0；
#   · today_live/room/get 的成交/涨粉/商品点击/1分观看字段对 cf 全 0。
#   乘方的直播数据只在 *乘方直播 topic* OVERALL_ROI_LIVE_AWEME（= live.py 的
#   TOPIC_LIVE_CF）里：daily 报表给消耗/净成交/综合ROI，hourly 给分时消耗。
#   所以按场次所属计划的 scene（cf/uni）分支：cf 走 live.py 已实测跑通的
#   _rep_live / hourly_cf；确实拿不到的区块显式标 unsupported，让人看见
#   「乘方不提供」而不是假的 0 / 空白。
def _norm(s):
    """比对昵称/抖音号用：去空白 + 小写。"""
    return "".join(str(s or "").split()).lower()


def _hour_of(s):
    """'2026-12-05 15:24:52' → 15；解析不出返回 None。"""
    try:
        return int(str(s or "")[11:13])
    except (TypeError, ValueError):
        return None


def scene_for(adv, room_id, day="", show_id="", aweme_name="", ttl=300):
    """判断这场直播属于哪个投放场景：'cf'（乘方）/ 'uni'（全域）。

    判据：拿账户的直播计划列表（乘方 OVERALL_PROJECT / 全域 UNI_PROJECT），
    把场次抖音号 show_id 或抖音号昵称与计划里的主播锚点比对。
    ⚠️ 乘方计划列表里 anchor_show_id 可能是空、anchor_id 是占位符
    （见 live.py _live_plans 注释），所以昵称兜底很重要 —— 直播间详情的
    aweme_name 正好就是报表里的 anchor_name（实测两边一致）。
    两个都匹配不上时按「乘方/全域互斥、有乘方计划就是乘方」推断，
    再不行退回 'uni'（保持修复前的行为，不让大屏整块挂掉）。
    """
    def go():
        sid, nm = _norm(show_id), _norm(aweme_name)

        def plans(sc):
            try:
                return _live._live_plans(adv, sc) or []
            except Exception:
                return []

        def hit(ps):
            for p in ps:
                for a in (p.get("anchors") or []):
                    if sid and _norm(a.get("anchor_show_id")) == sid:
                        return True
                    if nm and _norm(a.get("anchor_name")) == nm:
                        return True
            return False

        # 先查乘方：命中就不用再拉全域计划列表（乘方账户 1 次请求搞定）。
        cf = plans("cf")
        if hit(cf):
            return "cf"
        uni = plans("uni")
        if hit(uni):
            return "uni"
        # 两边都没匹配上：乘方/全域互斥，账户只有乘方计划就算乘方。
        if cf and not uni:
            return "cf"
        return "uni"
    return _cache("scene:%s:%s:%s" % (adv, room_id, show_id or aweme_name), ttl, go)


def cf_cell(adv, day, show_id="", aweme_name="", ttl=90):
    """乘方直播当日报表 → 汇总 cell（消耗 / 净成交 / 净成交单数 / 综合ROI）。

    走 live.py 已有实测链路 `_rep_live(adv, "cf", ...)`（OVERALL_ROI_LIVE_AWEME），
    按主播维度行过滤出本场抖音号；只有一个主播行时直接用它兜底。
    """
    def go():
        start = "%s 00:00:00" % day
        end = "%s 23:59:59" % day
        rows = _live._rep_live(adv, "cf", start, end)
        sid, nm = _norm(show_id), _norm(aweme_name)
        picked = [x for x in rows
                  if (sid and _norm(_live._dim(x, "anchor_show_id")) == sid)
                  or (nm and _norm(_live._dim(x, "anchor_name")) == nm)]
        matched = bool(picked)
        if not picked:
            anchors = {_norm(_live._dim(x, "anchor_name")) for x in rows}
            if rows and len(anchors) <= 1:
                picked, matched = rows, True
        cell = _live._rows_to_cell(picked)
        cell.update({"day": day, "matched": matched, "rows": len(picked),
                     "anchors": sorted({_live._dim(x, "anchor_name") for x in picked})})
        return cell
    return _cache("cfcell:%s:%s:%s" % (adv, day, show_id or aweme_name), ttl, go)


def cf_hourly(adv, day, start="", end="", ttl=None):
    """乘方场次的分时曲线（复用 live.py 已实测的 hourly_cf）。

    产出**和 uni 小时曲线同构**的行（stat_datetime / stat_cost /
    total_pay_order_gmv_for_roi2 / total_prepay_and_pay_order_roi2），
    前端一个字都不用改就能画表；额外带 scene="cf" 供标注口径。
    · 只取落在本场开播~结束小时区间内的点（同一账户一天可能有多场）
    · 成交取「净成交金额」优先（乘方大屏口径），没有再退回整体成交
    """
    ttl = ttl if ttl is not None else _ttl(day, 60, 600)

    def go():
        # 双层缓存：本层 + live.py 的 _cache（key cfhour）。v3.7.8 两层都要短，
        # 否则内层 600s 会把外层 60s 架空（原来就是 600+600 → 最长 20 分钟）。
        res = _live.hourly_cf(adv, day, ttl=_ttl(day, 60, 600))
        if not isinstance(res, dict) or res.get("ok") is False:
            raise RuntimeError((res or {}).get("msg") or "乘方小时曲线不可用")
        h0, h1 = _hour_of(start), _hour_of(end)
        wrap = (h0 is not None and h1 is not None and h1 < h0)  # 跨零点场次
        out = []
        for p in (res.get("points") or []):
            hh = str(p.get("hour") or "")
            try:
                h = int(hh[:2])
            except (TypeError, ValueError):
                continue
            if wrap:
                # 跨零点：本次只拉了开播日的报表，保留开播小时之后的小时点
                if h0 is None or h < h0:
                    continue
            else:
                if h0 is not None and h < h0:
                    continue
                if h1 is not None and h > h1:
                    continue
            cost = _num(p.get("cost"))
            net = _num(p.get("net_gmv"))
            gmv = net if net else _num(p.get("gmv"))
            out.append({
                "stat_datetime": "%s %02d:00" % (day, h),
                "stat_cost": round(cost, 2),
                "stat_cost_for_roi2": round(cost, 2),
                "total_pay_order_gmv_for_roi2": round(gmv, 2),
                "total_prepay_and_pay_order_roi2": round(gmv / cost, 2) if cost else 0.0,
                "scene": "cf",
            })
        out.sort(key=lambda x: x["stat_datetime"])
        return out
    return _cache("cfhour_room:%s:%s:%s:%s" % (adv, day, start, end), ttl, go)


def cf_products(adv, room_id, day=None, ttl=120):
    """乘方场次的「售卖商品」：投放指标 +（v3.7.7 起）商品详情。

    历史上这里只能拿到商品ID + 消耗/成交/成单/ROI（当时的判断是
    today_live/room/product_list 对 cf 返回空 = 平台不给详情）。v3.7.7 实测：
    详情其实在 data/get ROOM_PRODUCT_LIST 的维度列里（product_name /
    product_image / product_discount_price / product_stock / 讲解次数 /
    product_explain_status / GPM / 点击-成交转化率），所以优先走
    product_screen_rows()；只有它取不到时才退回「仅 ID」的旧结构。
    """
    rows = []
    try:
        rows = product_screen_rows(adv, room_id, day, ttl)
    except Exception:
        rows = []
    if rows:
        for r in rows:
            r["scene"] = "cf"
            r["no_detail"] = not bool(r.get("title"))
        rows.sort(key=lambda z: -(z.get("live_cost_per_product") or 0))
        return rows
    out = []
    for r in product_rows(adv, room_id, day, ttl):
        out.append({
            "product_id": r["product_id"],
            "title": r["product_id"] or "—",
            "img_url": "",
            "explain_status": "",
            "live_product_price": 0,
            "live_product_explain_cnt": 0,
            "live_product_Inventory": None,
            "live_cost_per_product": r["cost"],
            "luban_live_pay_order_gmv": r["gmv"],
            "luban_live_pay_order_count": r["orders"],
            "live_pay_order_roi_per_product": r["roi"],
            "no_detail": True,
            "scene": "cf",
        })
    out.sort(key=lambda z: -(z.get("live_cost_per_product") or 0))
    return out


def users(adv, room_id, action="ENTER", dims=("CITY", "GENDER", "AGE"), ttl=300):
    """用户洞察。action: ENTER 进入直播间 / PAY 支付成功。"""
    key = "user:%s:%s:%s" % (adv, room_id, action)
    def go():
        r = _get(P_USER, {"advertiser_id": int(adv), "room_id": int(room_id),
                          "action_event": action,
                          "dimension": json.dumps(list(dims))}, label="用户洞察")
        return r.get("data") or {}
    return _cache(key, ttl, go)


def hourly(adv, room_id, start, end, ttl=90):
    """小时级曲线（全域直播间维度）。时间跨度上限 7 天。

    v3.7.5：缓存键必须带 start/end。原来只有 adv+room_id，先看今天再看昨天
    （或同一场次换窗口）会命中旧缓存，把另一段时间的曲线当本场数据（断流/串数据）。
    """
    def go():
        r = _get(P_DIM_ROOM, {
            "advertiser_id": int(adv), "room_id": int(room_id),
            "start_time": start, "end_time": end,
            "dimension": "TIME_GRANULARITY_HOURLY",
            "metrics": json.dumps(["stat_cost", "total_pay_order_gmv_for_roi2",
                                   "total_prepay_and_pay_order_roi2"]),
            "page": 1, "page_size": 100,
        }, label="小时曲线")
        return (r.get("data") or {}).get("list") or []
    return _cache("hour:%s:%s:%s:%s" % (adv, room_id, start, end), ttl, go)


def screen_cfg(adv, ttl=3600):
    """直播大屏可用维度/指标（配置类，缓存久）。"""
    def go():
        r = _get(P_CFG, {"advertiser_id": int(adv),
                         "data_topics": json.dumps(["ROOM_FLOW_PERFORMANCE",
                                                    "ROOM_PRODUCT_LIST"])},
                 label="大屏配置")
        return (r.get("data") or {}).get("custom_config_datas") or []
    return _cache("cfg:%s" % adv, ttl, go)


def awemes(adv, ttl=1800):
    """该账户已授权可投的抖音号（数字 uid 是关键）。"""
    def go():
        out, page = [], 1
        while page <= 4:
            r = _get(P_AWEME, {"advertiser_id": int(adv), "page": page,
                               "page_size": 100}, label="抖音号列表")
            d = r.get("data") or {}
            lst = d.get("aweme_id_list") or []
            if not lst:
                break
            for a in lst:
                # ⚠️ 字段名是 has_live_permission，不是 aweme_has_live_permission
                # （后者是 aweme/authorized/get 里的字段，两个接口不一样，踩过）
                out.append({
                    "aweme_id": str(a.get("aweme_id") or ""),
                    "name": a.get("aweme_name") or "",
                    "show_id": a.get("aweme_show_id") or "",
                    "_live": (a.get("has_live_permission") is not False),
                })
            if len(lst) < 100:
                break
            page += 1
            time.sleep(0.6)
        return out
    return _cache("aweme:%s" % adv, ttl, go)


# ── 聚合 ────────────────────────────────────────────────────────────────
def _num(v):
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _room_row(adv, short, rm):
    """直播间原始行 → 页面行（字段名对齐千川后台叫法）。"""
    cost = _num(rm.get("stat_cost"))
    gmv = _num(rm.get("live_pay_order_gmv_alias"))
    ad_gmv = _num(rm.get("luban_live_pay_order_gmv"))
    return {
        "adv": adv, "acct": short,
        "room_id": str(rm.get("room_id") or ""),
        "title": rm.get("room_title") or "",
        "cover": (rm.get("room_cover") or [""])[0],
        "avatar": (rm.get("aweme_avatar") or [""])[0],
        "status": rm.get("room_status") or "",
        "start": rm.get("start_time") or "",
        "end": rm.get("end_time") or "",
        "aweme_id": str(rm.get("aweme_id") or ""),
        "aweme_name": rm.get("aweme_name") or "",
        "delivery": int(_num(rm.get("room_delivery"))),
        "cost": round(cost, 2),
        "gmv": round(gmv, 2),
        "ad_gmv": round(ad_gmv, 2),
        "roi": round(_num(rm.get("live_pay_order_gmv_roi")), 2),
        "ad_roi": round(_num(rm.get("ad_live_prepay_and_pay_order_gmv_roi")), 2),
        "orders": int(_num(rm.get("live_pay_order_count_alias"))),
        "ad_orders": int(_num(rm.get("luban_live_pay_order_count"))),
        "watch": int(_num(rm.get("total_live_watch_cnt"))),
        "follow": int(_num(rm.get("total_live_follow_cnt"))),
        "comment": int(_num(rm.get("total_live_comment_cnt"))),
        "share": int(_num(rm.get("total_live_share_cnt"))),
        "prod_click": int(_num(rm.get("live_click_product_count_alias"))),
        "cart_click": int(_num(rm.get("live_click_cart_count_alias"))),
        "avg_gmv": round(_num(rm.get("live_pay_order_gmv_avg")), 2),
        "gpm": round(_num(rm.get("total_live_pay_order_gpm")), 2),
        "ad_gpm": round(_num(rm.get("luban_live_pay_order_gpm")), 2),
        "click": int(_num(rm.get("click_cnt"))),
        "ctr": round(_num(rm.get("ctr")) * 100, 2),      # 接口返小数，统一成百分数
        "cvr": round(_num(rm.get("ecp_convert_rate")) * 100, 2),
        "cpc": round(_num(rm.get("cpc_platform")), 2),
        "cpa": round(_num(rm.get("ecp_cpa_platform")), 2),
        "watch_1m": int(_num(rm.get("live_watch_one_minute_count"))),
    }


# 单账户最多查多少个抖音号。实测：7 个账户合计 138 个「可投广」号，
# 但真正会开播的官方号只有十几个，达人号绝大多数当天不开播。
# 全量串行查一遍 ≈ 2 分钟，会撞 40100 并且页面等不到 —— 所以按上限截断，
# 账户之间并发 3 路（和 live.py 同一套力度）。
MAX_AWEME_PER_ADV = 14
BUILD_WORKERS = 3


def build(advs, day, max_rooms=3, errors=None):
    """拉一批账户某天的直播间。

    advs: [(adv, short), ...]
    返回 {"rooms": [...], "errors": [...], "day": ...}

    频控/耗时设计（每一条都是实测踩出来的）：
      ① 抖音号列表缓存 30 分钟 —— 这接口本身就要翻页，不能每次都拉
      ② 每账户最多查 MAX_AWEME_PER_ADV 个号；官方号（bind_type OFFICIAL）
         排在前面优先查，因为真正开播的多是官方号
      ③ 账户之间并发 3 路。再高就撞 40100（全体开发者共享额度）
      ④ 每号之间 0.45 秒 —— 同一 token 连发太快会被截断成空
    """
    rooms_out, errs = [], ([] if errors is None else errors)
    if errors is not None:
        errs = errors

    def one(item):
        adv, short = item
        out, e2 = [], []
        try:
            aws = [a for a in awemes(adv) if a.get("_live")]
        except Exception as e:
            e2.append("%s 抖音号列表：%s" % (short, str(e)[:60]))
            return out, e2
        if not aws:
            e2.append("%s 没有可投广直播间权限的抖音号" % short)
            return out, e2
        # 官方/自运营号优先（bind_type 只在 aweme/authorized 里有，这里退一步：
        # 按「号是否在直播计划里出现过」排不出优先级，就按原顺序取前 N 个）
        got = 0
        for a in aws[:MAX_AWEME_PER_ADV]:
            if got >= max_rooms:
                break
            try:
                rl = rooms(adv, a["aweme_id"], day)
            except Exception as e:
                e2.append("%s 直播间(%s)：%s" % (short, a.get("name") or a["aweme_id"],
                                                 str(e)[:50]))
                time.sleep(1.2)
                continue
            for rm in rl:
                row = _room_row(adv, short, rm)
                # v3.7.4：补抖音号 show_id。评论接口的 aweme_ids 要的是 show_id
                # （如 26578399254），而这里拿到的是数字 uid（LONG_ID），
                # 两者不通用。`awemes()` 同一个列表里就有 show_id，直接搭过来，
                # 省一次接口（评论、大屏「本场评论」都要用它做过滤）。
                row["show_id"] = a.get("show_id") or ""
                # v3.7.2：列表接口的 stat_cost/watch 恒 0，真实值必须另取
                try:
                    rc = room_cost(adv, row["room_id"], day)
                    row["cost"] = rc["cost"]
                    row["ad_gmv"] = rc["gmv"]
                    row["ad_orders"] = rc["orders"]
                    row["n_products"] = rc["n_products"]
                    if row["cost"] > 0:
                        row["roi"] = round(row["gmv"] / row["cost"], 2) if row["gmv"] else 0
                        row["ad_roi"] = round(rc["gmv"] / row["cost"], 2)
                except Exception as e3:
                    e2.append("%s 消耗(%s)：%s" % (short, row["room_id"], str(e3)[:40]))
                try:
                    fr = flow_real(adv, row["room_id"], day)
                    if fr["watch"] > 0:
                        row["watch"] = fr["watch"]
                except Exception as e4:
                    e2.append("%s 进人(%s)：%s" % (short, row["room_id"], str(e4)[:40]))
                out.append(row)
                got += 1
                if got >= max_rooms:
                    break
            time.sleep(0.45)
        return out, e2

    if not advs:
        return {"rooms": [], "errors": errs, "day": day}

    lock = threading.Lock()
    try:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=min(BUILD_WORKERS, len(advs))) as ex:
            for out, e2 in ex.map(one, advs):
                rooms_out.extend(out)
                if e2:
                    with lock:
                        errs.extend(e2)
    except Exception as e:
        errs.append("并发取数异常：%s" % str(e)[:70])

    rooms_out.sort(key=lambda x: -(x.get("cost") or 0))
    return {"rooms": rooms_out, "errors": errs, "day": day}


def screen(adv, room_id, day="", show_id=""):
    """直播大屏一屏数据：概览 + 流量来源 + 商品 + 评论 + 小时曲线（v3.7.8 删画像）。

    每一项独立 try，某一项失败不影响其它项（大屏最忌整块白屏）。

    v3.7.4 新增 `day` / `show_id` 两个入参（可选）：
      直播间详情接口 `room/detail` 偶发 4 次重试都 50000（实测 12-06 01:34
      示例账户C那场就是），这时拿不到 start_time → 开播日会退成「今天」，
      评论按错误的日期拉 → 评论区整块空。前端手里本来就有列表行的
      `start` 和 `show_id`，直接传进来，别依赖详情。
    """
    out = {"room_id": str(room_id), "errors": []}

    def safe(key, fn, default):
        try:
            out[key] = fn()
        except Exception as e:
            out[key] = default
            out["errors"].append("%s：%s" % (key, str(e)[:70]))

    # v3.7.8：detail 传 day（今天 60s / 历史 120s，见 _ttl）
    safe("detail", lambda: detail(adv, room_id, day), {})

    # v3.7.5：真实消耗 / 进人必须按本场「那一天」取。原来不传 day，
    # room_cost/flow_real 默认今天 → 回看历史直播间大屏时消耗/观看恒 0（断流）。
    # 前端传了 day 就用它；没传时用详情里的开播日兜底；都没有才退回今天。
    def _day():
        d = out.get("detail") or {}
        return (str(day or "")[:10] or str(d.get("start_time") or "")[:10]) or None

    # v3.7.6：先判定场次所属投放场景（乘方 cf / 全域 uni），再分支取数。
    # 根因（2026-12-06 线上只读复现，示例账户E 12-05 那场 cf 计划 LONG_ID）：
    #   · today_live/room/{flow_performance,product_list,user} 对 cf 全返回空
    #     → 流量来源 / 成交来源 / 商品详情 / 人群画像 整块「暂无数据」；
    #   · uni_promotion/dimension_data/room（原来的小时曲线接口）对 cf 有行
    #     但 stat_cost 全 0 → 分时消耗/成交画出来全是 0；
    #   · today_live/room/get 的成交/涨粉/商品点击/1分观看字段对 cf 全 0
    #     → 概览「直播间成交 0 / 整体 ROI —」。
    # 乘方的直播数据只在乘方直播 topic OVERALL_ROI_LIVE_AWEME，所以这里必须
    # 按 scene 分支，不能对 cf 套 uni 的接口/指标。
    def _scene():
        d0 = out.get("detail") or {}
        return scene_for(adv, room_id, _day() or "",
                         show_id=str(show_id or ""),
                         aweme_name=d0.get("aweme_name") or "")
    safe("scene", _scene, "uni")
    if out.get("scene") not in ("cf", "uni"):
        out["scene"] = "uni"
    is_cf = out["scene"] == "cf"
    out["is_cf"] = is_cf

    safe("cost", lambda: room_cost(adv, room_id, _day()), {})

    # 乘方：概览成交/成单只能取乘方直播报表（净成交金额 / 净成交单数）。
    # ROOM_PRODUCT_LIST 对 cf 只给消耗、成交恒 0 —— 截图里的「直播间成交 0」
    # 就是这个原因，不是真的没成交数据可拿。
    if is_cf:
        def _cf():
            d0 = out.get("detail") or {}
            return cf_cell(adv, _day() or time.strftime("%Y-%m-%d"),
                           str(show_id or ""), d0.get("aweme_name") or "")
        safe("cf", _cf, {})
        cf = out.get("cf") or {}
        if cf.get("matched"):
            c0 = dict(out.get("cost") or {})
            c0.update({
                "gmv": round(_num(cf.get("net_gmv")), 2),
                "orders": int(_num(cf.get("net_orders"))),
                "net_gmv": round(_num(cf.get("net_gmv")), 2),
                "net_orders": int(_num(cf.get("net_orders"))),
                "net_roi": _num(cf.get("net_roi")),
                "cf_cost": round(_num(cf.get("cost")), 2),
                "overall_cost": round(_num(cf.get("overall_cost")), 2),
                "overall_roi": _num(cf.get("overall_roi")),
                "basis": "cf",
            })
            out["cost"] = c0
        elif cf:
            out["errors"].append("乘方：当日报表没匹配到本场主播行，成交可能有漏")

    safe("real", lambda: flow_real(adv, room_id, _day()), {})

    # v3.7.7：官方大屏「流量来源 / 成交渠道构成」改用 data/get
    # ROOM_FLOW_PERFORMANCE 按来源拆分（含付费+自然全部来源）。乘方场次实测
    # 也能拿到真实数据（12-05 场 719 人次，今日在播场 500+ 且持续增长），
    # 所以不再整块标 unsupported；只有真拿不到时才退回说明文案。
    # 拆分数据由 flow_real() 顺带取回（放在 out["real"]["by_source"]）。
    # v3.7.7：来源拆分由 flow_real() 顺带取回（同一 data/get 接口换维度）。
    # real 可能是失败后的空结构或测试替身，取不到就走下面 cf/uni 的兜底分支。
    real = out.get("real") or {}
    fb = (real.get("by_source") if isinstance(real, dict) else None) or {}
    if fb.get("flow") or fb.get("gmv_flow"):
        out["flow"] = {"rows": fb.get("flow") or [],
                       "source": "ROOM_FLOW_PERFORMANCE",
                       "total": int(fb.get("watch") or 0)}
        out["gmv_flow"] = {"rows": fb.get("gmv_flow") or [],
                           "source": "ROOM_FLOW_PERFORMANCE",
                           "total": round(_num(fb.get("gmv")), 2)}
    elif is_cf:
        # 极少数情况下大屏接口也不回本场拆分：给说明，前端显示文字而不是假 0。
        out["flow"] = {"rows": [], "source": "ROOM_FLOW_PERFORMANCE",
                       "unsupported": "大屏接口未返回本场流量来源拆分"}
        out["gmv_flow"] = {"rows": [], "source": "ROOM_FLOW_PERFORMANCE",
                           "unsupported": "大屏接口未返回本场成交渠道构成"}
    else:
        safe("flow", lambda: flow(adv, room_id), {"rows": []})
        safe("gmv_flow", lambda: flow(adv, room_id, "AllEcomGmvSource"), {"rows": []})

    # v3.7.8：不再取 users / pay_users —— 前端「人群画像」「官方大屏其余指标」
    # 两张卡已按用户要求删除（平台无接口，不占位置）。uni 场次的 users() 一次要
    # 打 3 个维度 × ENTER/PAY 共 6 个请求，纯浪费额度还拖慢大屏首次加载。
    if is_cf:
        safe("products", lambda: cf_products(adv, room_id, _day()), [])
    else:
        safe("products", lambda: products(adv, room_id), [])

    # 小时曲线：拿房间的开播→结束时间做窗口，跨度超 7 天自动截断
    def _hour():
        d = out.get("detail") or {}
        s, e = d.get("start_time") or "", d.get("end_time") or ""
        if not s and day:
            # 详情 50000 时没有开播时间：退成「那一天整日」窗口，总比整块空好
            s = str(day)[:10] + " 00:00:00"
            e = str(day)[:10] + " 23:59:59"
        if not s:
            return []
        e = e or time.strftime("%Y-%m-%d %H:%M:%S")
        if is_cf:
            # 乘方分时：live.hourly_cf（range_stat_time_hour），按本场小时区间截取。
            # 之前套 uni 的 uni_promotion/dimension_data/room → 行在但值全 0，
            # 这就是截图「分时消耗/成交全 0」的根因。
            day0 = str(s)[:10] or time.strftime("%Y-%m-%d")
            # v3.7.8：直播中场次详情没有 end_time，原来上界退成「现在」→ cf_hourly
            # 缓存键含 end，每次轮询键都变，外层 60s TTL 永不命中。直播中把上界
            # 固定成「当天 23:59:59」（cf_hourly 只按小时截取，不会多出未来小时）。
            return cf_hourly(adv, day0, s,
                             e if d.get("end_time") else (day0 + " 23:59:59"))
        return hourly(adv, room_id, s, e)
    safe("hourly", _hour, [])

    if is_cf:
        # 前端（qc_board/web/index.html）按这个表把「平台确实没有的指标」显示成
        # 「—/平台不提供」，而不是 0 或空白（cf 的 0 里混着真 0 和没数据）。
        # v3.7.7：流量来源/成交渠道构成已改走 data/get ROOM_FLOW_PERFORMANCE，
        # 实测能拿到真实数据，所以 flow/gmv_flow 两条只是「真失败时」的兜底文案；
        # GPM 平台不直接给，前端按 成交/观看×1000 估算并注明。
        out["unsupported"] = {
            "flow": "大屏接口本次未返回流量来源拆分",
            "gmv_flow": "大屏接口本次未返回成交渠道构成",
            "follow": "乘方不提供涨粉指标（平台接口无数据）",
            "prod_click": "乘方不提供商品点击指标（平台接口无数据）",
            "watch_1m": "乘方不提供 1 分观看指标（平台接口无数据）",
            "gpm": "平台未直接提供 GPM，按 成交金额/观看人次×1000 估算",
            "ad_gmv": "乘方没有营销成交口径，口径是净成交金额",
            "ad_roi": "乘方没有营销 ROI 口径，口径是综合营销 ROI",
            "ad_orders": "乘方没有营销成单口径，口径是净成交单数",
        }

    # v3.7.4：大屏要显示评论（用户要求从直播计划页挪进大屏，对标千川大屏右栏）。
    #
    # v3.7.8 修「评论停在 13:25」：根因是前端按 aweme_id==show_id 过滤。
    #   · 官方文档（doc LONG_ID）注释 + 实测：comment_list[].aweme_id 是
    #     **评论用户的抖音号**，不是本场账号；按它 == show_id 过滤只剩「本账号自己
    #     在视频下的留言」（13:25），真评论全被滤掉 —— 用户看到的「停在 13:25」。
    #   · filtering 只有 ad_ids / item_ids / level_type / is_replied / hide_status /
    #     emotion_type / content / author_ids / comment_type，**没有 room_ids /
    #     aweme_ids**（传了也不生效，实测返回同一批）。
    #   · ad_ids 生效，但传本场直播计划 LONG_ID 返回 **0 条**（直播间的
    #     评论不挂广告计划）；传 ad_id 只会把面板打空，所以不传。
    #   · 返回的是**视频/广告评论**（item_id 是视频 ID、item_title 是视频文案），
    #     平台没有「直播间实时弹幕」接口 —— 评论区口径只能是「账户评论接口」。
    # 做法：按当天拉最近 50 条 → create_time 倒序 → 尽量按本场时段过滤（窗口内
    # 没有就退回当天，不打空面板）；响应带 at=拉取时刻，前端每次 scrLoad 都刷新并
    # 显示「更新于 HH:MM:SS」。
    def _cmt():
        try:
            import extra as _ex
        except Exception:
            return {"comments": [], "show_id": show_id,
                    "at": time.strftime("%H:%M:%S")}
        d0 = out.get("detail") or {}
        # 优先用前端传进来的开播日（详情 50000 时它是空的，见函数注释）。
        sd = (str(day or "")[:10]
              or str(d0.get("start_time") or "")[:10]
              or time.strftime("%Y-%m-%d"))
        r0 = _ex.comment_list(adv, sd, sd, page=1, size=50)
        rows = (r0.get("comments") or []) if r0.get("ok") else []
        rows = sorted(rows, key=lambda c: str(c.get("create_time") or ""),
                      reverse=True)[:50]
        # 本场时段过滤：create_time 落在 [开播, 结束/现在] 内。详情拿不到开播时间
        # 时退回「当天」。窗口内为空时不把面板打空（评论大多是视频评论，时间未必
        # 落在直播时段），保留当天最新。
        st = str(d0.get("start_time") or "")
        if st:
            et = str(d0.get("end_time") or "")
            hi = et if (et and et[:10] >= st[:10]) else time.strftime("%Y-%m-%d %H:%M:%S")
            win = [c for c in rows if st <= str(c.get("create_time") or "") <= hi]
            if win:
                rows = win
        return {"comments": rows, "day": sd, "ok": bool(r0.get("ok")),
                "show_id": str(show_id or ""), "count": len(rows),
                "latest": (str(rows[0].get("create_time") or "") if rows else ""),
                "at": time.strftime("%H:%M:%S")}
    safe("comments", _cmt, {"comments": [], "show_id": show_id,
                            "at": time.strftime("%H:%M:%S")})

    out["at"] = time.strftime("%H:%M:%S")
    return out