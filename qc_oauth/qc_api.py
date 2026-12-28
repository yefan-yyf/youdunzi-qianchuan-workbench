#!/usr/bin/env python3
"""千川 Marketing API 客户端：自动刷新 token、统一 GET/POST"""
import json, os, time, urllib.request, urllib.error
from urllib.parse import urlencode

HERE = os.path.dirname(os.path.abspath(__file__))
CFG = os.path.join(HERE, "app.json")
TOK = os.path.join(HERE, "token.json")

# 报表类在 api.，授权/管理类在 ad.
API_HOST = "https://api.oceanengine.com"
AD_HOST = "https://ad.oceanengine.com"


def _load(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def _save_tok(d):
    with open(TOK, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)


def token(refresh=False):
    d = _load(TOK)
    age = time.time() - d.get("_obtained_at", 0)
    if refresh or age > d.get("expires_in", 86400) - 600:
        cfg = _load(CFG)
        body = json.dumps({
            "app_id": cfg["app_id"], "secret": cfg["secret"],
            "grant_type": "refresh_token", "refresh_token": d["refresh_token"],
        }).encode()
        req = urllib.request.Request(AD_HOST + "/open_api/oauth2/refresh_token/",
                                     data=body, headers={"Content-Type": "application/json"})
        r = json.loads(urllib.request.urlopen(req, timeout=30).read().decode())
        if r.get("code") != 0:
            raise RuntimeError("refresh failed: %s" % r)
        nd = r["data"]
        nd["_obtained_at"] = int(time.time())
        nd["_app_id"] = cfg["app_id"]
        # refresh 不一定返回 refresh_token 新值，保留旧的
        nd.setdefault("refresh_token", d["refresh_token"])
        _save_tok(nd)
        return nd["access_token"]
    return d["access_token"]


def _call(method, host, path, params=None, payload=None, retry=True):
    tk = token()
    if method == "GET":
        q = urlencode({k: (v if isinstance(v, str) else json.dumps(v, ensure_ascii=False))
                       for k, v in (params or {}).items()})
        url = host + path + ("?" + q if q else "")
        req = urllib.request.Request(url, headers={"Access-Token": tk})
    else:
        req = urllib.request.Request(host + path, data=json.dumps(payload or {}).encode(),
                                     headers={"Access-Token": tk, "Content-Type": "application/json"})
    try:
        return json.loads(urllib.request.urlopen(req, timeout=60).read().decode())
    except urllib.error.HTTPError as e:
        return {"code": -e.code, "message": e.read().decode()[:300]}


def get(path, params=None, host=API_HOST):
    return _call("GET", host, path, params=params)


def post(path, payload=None, host=API_HOST):
    return _call("POST", host, path, payload=payload)


# ---------- 常用封装 ----------
def advertisers():
    """当前 token 可管理的账户（店铺/企业/工作台/代理商）"""
    cfg = _load(CFG)
    r = get("/open_api/oauth2/advertiser/get/",
            {"app_id": cfg["app_id"], "secret": cfg["secret"], "access_token": token()},
            host=AD_HOST)
    return (r.get("data") or {}).get("list") or []


def shop_qianchuan_accounts(shop_id):
    r = get("/open_api/v1.0/qianchuan/shop/advertiser/list/",
            {"shop_id": shop_id, "page": 1, "page_size": 100})
    return (r.get("data") or {}).get("adv_id_list") or []


def account_report(advertiser_id, start, end, fields, scene="OVERALL_PROJECT"):
    """账户维度聚合（含全域推广）。start/end 形如 2026-10-19 00:00:00"""
    r = get("/open_api/v1.0/qianchuan/report/all_promotion/get/", {
        "advertiser_id": advertiser_id,
        "start_time": start, "end_time": end,
        "fields": json.dumps(fields, ensure_ascii=False),
        "adlab_scene": scene,
    })
    return r


def standard_report(advertiser_id, start_date, end_date, fields):
    """标准推广账户维度报表"""
    return get("/open_api/v1.0/qianchuan/report/advertiser/get/", {
        "advertiser_id": advertiser_id, "start_date": start_date, "end_date": end_date,
        "fields": json.dumps(fields, ensure_ascii=False),
        "filtering": {"marketing_goal": "ALL", "order_platform": "QIANCHUAN",
                      "marketing_scene": "ALL"},
        "page": 1, "page_size": 10,
    })


def uni_report(advertiser_id, start, end, fields):
    """全域推广账户维度报表（已修正：日期参数是 start_date/end_date，且必须带时分秒）

    注意：fields 只能用全域(ROI2)指标名，混入标准投放字段（如 prepay_and_pay_order_roi）
    会返回 50000 服务内部错误。可用的常用指标：
      stat_cost                              消耗
      total_pay_order_gmv_for_roi2           整体成交金额
      total_pay_order_count_for_roi2         整体成交订单数
      total_prepay_and_pay_order_roi2        整体支付ROI
      total_pay_order_gmv_include_coupon_for_roi2  含券成交金额
      total_pay_order_coupon_amount_for_roi2 优惠金额
      total_ecom_platform_subsidy_amount_for_roi2 平台补贴金额
    """
    return get("/open_api/v1.0/qianchuan/report/uni_promotion/get/", {
        "advertiser_id": advertiser_id,
        "start_date": start, "end_date": end,
        "fields": json.dumps(fields, ensure_ascii=False),
        "marketing_goal": "VIDEO_PROM_GOODS",
        "order_platform": "QIANCHUAN",
    })


UNI_FIELDS = ["stat_cost", "total_pay_order_gmv_for_roi2",
              "total_pay_order_count_for_roi2", "total_prepay_and_pay_order_roi2"]


def uni_day(advertiser_id, day, retries=5, goal="VIDEO_PROM_GOODS"):
    """取单日全域推广汇总：返回 dict(消耗/成交/单数/ROI)。day 形如 2026-11-12"""
    import time as _t
    for i in range(retries):
        r = uni_report(advertiser_id, day + " 00:00:00", day + " 23:59:59", UNI_FIELDS)
        if r.get("code") == 40100:
            _t.sleep(7 * (i + 1))
            continue
        if r.get("code") != 0:
            return {"_err": r.get("code"), "_msg": r.get("message")}
        return r.get("data") or {}
    return {"_err": 40100, "_msg": "限频"}


def uni_plans(advertiser_id, start, end, goal="VIDEO_PROM_GOODS", page=1, page_size=100):
    """全域推广计划列表。注意日期参数是 start_time/end_time，格式必须 'YYYY-MM-DD HH:MM:SS'"""
    return get("/open_api/v1.0/qianchuan/uni_promotion/list/", {
        "advertiser_id": advertiser_id, "marketing_goal": goal,
        "start_time": start, "end_time": end,
        "fields": json.dumps(UNI_FIELDS, ensure_ascii=False),
        "page": page, "page_size": page_size,
    })


if __name__ == "__main__":
    print("token ok:", token()[:12], "...")
    print("账户数:", len(advertisers()))
