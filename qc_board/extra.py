#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""千川扩展能力后端：评论管理 / 计划体检 / 素材标签 / 操作日志

v3.7.3 新建。四组能力全部只读，写操作（回复评论、屏蔽）单独走 _post + 二次确认。

  1. 评论管理   直播间评论列表、回复、隐藏、屏蔽词、屏蔽用户
  2. 计划体检   审核建议、学习期状态、成本保障状态、在投配额
  3. 素材标签   低效素材、首发素材
  4. 操作日志   谁在什么时候改了预算/暂停了计划

全部接口来自官方文档，路径与字段名逐条核对过，不猜。
"""
import json
import time
import re

HERE = None


def _api():
    import qc_api
    return qc_api


# ── 接口路径（逐条核对官方文档，勿改）──
P_COMMENT_LIST = "/open_api/v3.0/tools/comment/get/"
P_COMMENT_REPLY = "/open_api/v3.0/tools/comment/reply/"
P_COMMENT_HIDE = "/open_api/v3.0/tools/comment/hide/"
P_COMMENT_TERMS = "/open_api/v3.0/tools/comment/terms_banned/get/"
P_COMMENT_TERMS_ADD = "/open_api/v3.0/tools/comment/terms_banned/add/"
P_BANNED_USER = "/open_api/v3.0/tools/aweme_banned/list/"
P_BANNED_USER_ADD = "/open_api/v3.0/tools/aweme_banned/create/"

P_SUGGESTION = "/open_api/v1.0/qianchuan/uni_promotion/ad/suggestion/"
P_LEARNING = "/open_api/v1.0/qianchuan/ad/learing_status/get/"
P_COMPENSATE = "/open_api/v1.0/qianchuan/ad/compensate_status/get/"
P_QUOTA = "/open_api/v1.0/qianchuan/ad/quota/get/"

P_EFFICIENCY = "/open_api/v1.0/qianchuan/file/video/efficiency/get/"
P_ORIGINAL = "/open_api/v1.0/qianchuan/file/video/original/get/"

P_LOG = "/open_api/v1.0/qianchuan/tools/log_search/"


def _retry(fn, n=3, wait=6):
    """带退避的重试。40100 是全体开发者共享额度，必须扛住。"""
    r = None
    for i in range(n):
        try:
            r = fn()
        except Exception:
            time.sleep(wait * (i + 1))
            continue
        if r.get("code") == 0:
            return r
        if r.get("code") in (40100, 40110):
            time.sleep(wait * (i + 1))
            continue
        return r
    return r or {}


def _get(path, params):
    return _retry(lambda: _api().get(path, params))


def _post(path, payload):
    return _retry(lambda: _api().post(path, payload))


def _num(v):
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


# ══════════════════════════════════════════════════════════════════════
# 1. 评论管理
# ══════════════════════════════════════════════════════════════════════
def comment_list(adv, start, end, page=1, size=20, ad_id=None,
                 level=None, hide=None, reply=None, order="CREATE_TIME"):
    """直播间评论列表。只读。

    ⚠️ start/end 只认 **yyyy-MM-dd**，传「yyyy-MM-dd HH:MM:SS」直接报
       40000 `start_time: Not a string of format: datetime=2006-01-02`。
       这和直播报表接口要带时分秒正好相反，实测踩到。
    """
    p = {"advertiser_id": int(adv), "start_time": start, "end_time": end,
         "page": page, "page_size": size, "order_field": order,
         "order_type": "DESC"}
    f = {}
    if ad_id:
        f["ad_ids"] = [int(ad_id)]
    if level in ("LEVEL_ALL", "LEVEL_ONE", "LEVEL_TWO"):
        f["level_type"] = level
    if hide in ("ALL", "HIDE", "NOT_HIDE"):
        f["hide_status"] = hide
    if reply in ("YES", "NO"):
        f["is_replied"] = 1 if reply == "YES" else 0
    if f:
        p["filtering"] = f
    r = _get(P_COMMENT_LIST, p)
    if r.get("code") != 0:
        return {"ok": False, "code": r.get("code"),
                "msg": str(r.get("message") or "")[:160], "comments": []}
    d = r.get("data") or {}
    lst = d.get("comment_list") or []
    out = []
    for c in lst:
        out.append({
            "comment_id": str(c.get("comment_id") or ""),
            "text": c.get("text") or "",
            "create_time": c.get("create_time") or "",
            "reply_count": int(_num(c.get("reply_count"))),
            "like_count": int(_num(c.get("like_count"))),
            "hide_status": c.get("hide_status") or "",
            "level_type": c.get("level_type") or "",
            "emotion": c.get("emotion_type") or "",
            "aweme_id": str(c.get("aweme_id") or ""),
        })
    pi = d.get("page_info") or {}
    return {"ok": True, "comments": out,
            "count": pi.get("total_number") or len(out)}


def comment_reply(adv, comment_ids, text):
    """回复评论（写操作）。"""
    ids = [int(x) for x in comment_ids if str(x).isdigit()]
    if not ids:
        return {"ok": False, "msg": "没有可回复的评论 id"}
    text = str(text or "").strip()
    if not text:
        return {"ok": False, "msg": "回复内容不能为空"}
    if len(text) > 100:
        return {"ok": False, "msg": "回复内容最多 100 字"}
    if len(ids) > 20:
        return {"ok": False, "msg": "一次最多回复 20 条"}
    r = _post(P_COMMENT_REPLY, {"advertiser_id": int(adv), "comment_ids": ids,
                                "reply_text": text})
    d = r.get("data") or {}
    done = [str(x) for x in (d.get("success_comment_ids") or [])]
    ok = r.get("code") == 0
    msg = str(r.get("message") or "")[:160]
    if ok and done and len(done) < len(ids):
        msg = ("%s（部分成功 %d/%d）" % (msg or "", len(done), len(ids)))[:160]
    return {"ok": ok, "code": r.get("code"), "msg": msg,
            "success_comment_ids": done, "replied": len(done)}


def comment_hide(adv, comment_ids):
    """隐藏评论（写操作）。"""
    ids = [int(x) for x in comment_ids if str(x).isdigit()]
    if not ids:
        return {"ok": False, "msg": "没有可隐藏的评论 id"}
    if len(ids) > 20:
        return {"ok": False, "msg": "一次最多隐藏 20 条"}
    r = _post(P_COMMENT_HIDE, {"advertiser_id": int(adv), "comment_ids": ids})
    d = r.get("data") or {}
    done = [str(x) for x in (d.get("success_comment_ids") or [])]
    ok = r.get("code") == 0
    msg = str(r.get("message") or "")[:160]
    if ok and done and len(done) < len(ids):
        msg = ("%s（部分成功 %d/%d）" % (msg or "", len(done), len(ids)))[:160]
    return {"ok": ok, "code": r.get("code"), "msg": msg,
            "success_comment_ids": done, "hidden": len(done)}


def terms_list(adv, aweme_id=None, page=1, size=100):
    """屏蔽词列表。只读。

    ⚠️ **aweme_id 要抖音号（show_id，如 26578399254），不是 16 位数字 uid**。
       实测：传 LONG_ID（uid）报 40000「未指定抖音号」，
       传 26578399254（show_id）才 0 OK。这个字段名和别的接口同名不同义，
       千川里 aweme_id 有时指 uid 有时指 show_id，必须逐接口实测。
    ⚠️ is_apply_to_adv=True 时会报 40002「您没有权限操作该抖音号」，
       说明这里是按抖音号粒度查，不要传账户级开关。
    ⚠️ 返回是 data.terms（string[]），不是 data.list。
    """
    p = {"advertiser_id": int(adv), "page": page, "page_size": size}
    if aweme_id:
        p["aweme_id"] = str(aweme_id)
    r = _get(P_COMMENT_TERMS, p)
    if r.get("code") != 0:
        return {"ok": False, "msg": str(r.get("message") or "")[:160], "terms": []}
    d = r.get("data") or {}
    lst = d.get("terms") or d.get("list") or []
    terms = [x.get("term") or x.get("word") or "" if isinstance(x, dict) else str(x)
             for x in lst if x]
    return {"ok": True, "terms": terms, "count": len(terms)}


def terms_add(adv, terms, apply_to_adv=True, aweme_id=None):
    """批量添加屏蔽词（写操作）。"""
    terms = [str(x).strip() for x in (terms or []) if str(x).strip()]
    if not terms:
        return {"ok": False, "msg": "没有要添加的屏蔽词"}
    if len(terms) > 100:
        return {"ok": False, "msg": "一次最多添加 100 个屏蔽词"}
    bad = [t for t in terms if len(t) > 20]
    if bad:
        return {"ok": False, "msg": "单个屏蔽词最多 20 字"}
    payload = {"advertiser_id": int(adv), "terms": terms,
               "is_apply_to_adv": bool(apply_to_adv)}
    if aweme_id:
        payload["aweme_id"] = str(aweme_id)
    r = _post(P_COMMENT_TERMS_ADD, payload)
    return {"ok": r.get("code") == 0, "code": r.get("code"),
            "msg": str(r.get("message") or "")[:160]}


def banned_user_list(adv, page=1, size=100):
    """屏蔽用户列表。只读。"""
    r = _get(P_BANNED_USER, {"advertiser_id": int(adv),
                             "page": page, "page_size": size})
    if r.get("code") != 0:
        return {"ok": False, "msg": str(r.get("message") or "")[:160], "users": []}
    d = r.get("data") or {}
    lst = d.get("list") or []
    return {"ok": True, "users": lst, "count": len(lst)}


def banned_user_add(adv, aweme_id, aweme_user_ids, banned_type="AWEME_TYPE"):
    """屏蔽用户（写操作）。官方参数：advertiser_id + aweme_id + banned_type + aweme_user_ids。

    v3.7.13 修复：旧实现传 aweme_ids 且缺 aweme_id/banned_type，调用必 40000。
    """
    ids = [str(x).strip() for x in (aweme_user_ids or []) if str(x).strip()]
    if not ids:
        return {"ok": False, "msg": "没有要屏蔽的用户"}
    if banned_type not in ("AWEME_TYPE", "CUSTOM_TYPE"):
        return {"ok": False, "msg": "banned_type 只支持 AWEME_TYPE/CUSTOM_TYPE"}
    if not aweme_id:
        return {"ok": False, "msg": "缺少 aweme_id（抖音号）"}
    r = _post(P_BANNED_USER_ADD, {"advertiser_id": int(adv),
                                  "aweme_id": str(aweme_id),
                                  "banned_type": banned_type,
                                  "aweme_user_ids": ids})
    return {"ok": r.get("code") == 0, "code": r.get("code"),
            "msg": str(r.get("message") or "")[:160]}


# ══════════════════════════════════════════════════════════════════════
# 2. 计划体检
# ══════════════════════════════════════════════════════════════════════
SUG_TXT = {
    "UNKNOWN": "未知",
    "AD": "广告审核",
    "CONTENT": "内容审核",
}


def suggestion(adv, ad_id, material_ids=None, page=1, size=50):
    """计划审核建议：为什么跑不动。只读。"""
    p = {"advertiser_id": int(adv), "ad_id": int(ad_id),
         "page": page, "page_size": size}
    if material_ids:
        # v3.7.13：官方要求 material_ids 放在 filtering.object 里，旧实现放顶层 → 过滤失效
        p["filtering"] = {"object": {"material_ids": [int(x) for x in material_ids if str(x).isdigit()]}}
    r = _get(P_SUGGESTION, p)
    if r.get("code") != 0:
        return {"ok": False, "code": r.get("code"),
                "msg": str(r.get("message") or "")[:160], "items": []}
    d = r.get("data") or {}
    lst = d.get("list") or []
    items = []
    for x in lst:
        items.append({
            "product_id": str(x.get("product_id") or ""),
            "material_id": str(x.get("material_id") or ""),
            "desc": x.get("desc") or "",
            "audit_platform": SUG_TXT.get(x.get("audit_platform"), x.get("audit_platform") or ""),
            "reasons": x.get("audit_reason") or [],
        })
    return {"ok": True, "items": items, "count": len(items)}


LEARN_TXT = {
    "LEARNING": "学习中", "LEARNED": "学习期结束",
    "LEARN_FAILED": "学习期失败", "": "无学习期",
}


def learning(adv, ad_ids):
    """计划学习期状态。只读。只支持一次最多 50 条。"""
    ids = [int(x) for x in (ad_ids or []) if str(x).isdigit()]
    if not ids:
        return {"ok": False, "msg": "没有计划 id"}
    if len(ids) > 50:
        return {"ok": False, "msg": "一次最多 50 条计划"}
    r = _get(P_LEARNING, {"advertiser_id": int(adv),
                          "ad_ids": ids})
    if r.get("code") != 0:
        return {"ok": False, "msg": str(r.get("message") or "")[:160], "items": []}
    d = r.get("data") or {}
    lst = d.get("list") or []
    items = []
    for x in lst:
        st = str(x.get("status") or "").upper()
        items.append({
            "ad_id": str(x.get("ad_id") or ""),
            "status": st,
            "label": LEARN_TXT.get(st, st or "—"),
        })
    return {"ok": True, "items": items}


COMP_TXT = {
    "IN_EFFECT": "成本保障生效中",
    "INVALID": "成本保障已失效",
    "CONFIRMING": "成本保障确认中",
    "PAID": "成本保障已到账",
    "ENDED": "成本保障已结束",
    "": "无成本保障",
}


def compensate(adv, ad_ids):
    """计划成本保障状态。只读。"""
    ids = [int(x) for x in (ad_ids or []) if str(x).isdigit()]
    if not ids:
        return {"ok": False, "msg": "没有计划 id"}
    if len(ids) > 50:
        return {"ok": False, "msg": "一次最多 50 条计划"}
    r = _get(P_COMPENSATE, {"advertiser_id": int(adv), "ad_ids": ids})
    if r.get("code") != 0:
        return {"ok": False, "msg": str(r.get("message") or "")[:160], "items": []}
    d = r.get("data") or {}
    lst = d.get("list") or []
    items = []
    for x in lst:
        st = str(x.get("compensate_status") or "").upper()
        items.append({
            "ad_id": str(x.get("ad_id") or ""),
            "status": st,
            "label": COMP_TXT.get(st, st or "—"),
            "reason": x.get("reason") or "",
            "url": x.get("url") or "",
        })
    return {"ok": True, "items": items}


def quota(adv):
    """在投计划配额：还能建几条。只读。"""
    r = _get(P_QUOTA, {"advertiser_id": int(adv)})
    if r.get("code") != 0:
        return {"ok": False, "msg": str(r.get("message") or "")[:160]}
    d = r.get("data") or {}
    qf = d.get("quota_feed") or {}
    return {"ok": True,
            "gear": d.get("quota_gear") or qf.get("quota_gear") or 0,
            "month_cost": d.get("month_cost") or 0,
            "quota": qf,
            "raw_keys": list(d.keys())}


# ══════════════════════════════════════════════════════════════════════
# 3. 素材标签
# ══════════════════════════════════════════════════════════════════════
def efficiency(adv, material_ids):
    """低效素材识别。只读。一次最多 100 个。"""
    ids = [str(x) for x in (material_ids or []) if str(x).strip()]
    if not ids:
        return {"ok": False, "msg": "没有素材 id"}
    r = _get(P_EFFICIENCY, {"advertiser_id": int(adv),
                            "material_ids": ids[:100]})
    if r.get("code") != 0:
        return {"ok": False, "msg": str(r.get("message") or "")[:160], "ids": []}
    d = r.get("data") or {}
    return {"ok": True, "ids": d.get("inefficient_material_ids") or []}


def original(adv, material_ids):
    """首发素材识别。只读。一次最多 100 个。"""
    ids = [str(x) for x in (material_ids or []) if str(x).strip()]
    if not ids:
        return {"ok": False, "msg": "没有素材 id"}
    r = _get(P_ORIGINAL, {"advertiser_id": int(adv),
                          "material_ids": ids[:100]})
    if r.get("code") != 0:
        return {"ok": False, "msg": str(r.get("message") or "")[:160], "ids": []}
    d = r.get("data") or {}
    return {"ok": True, "ids": d.get("original_material_ids") or []}


# ══════════════════════════════════════════════════════════════════════
# 4. 操作日志
# ══════════════════════════════════════════════════════════════════════
def op_logs(adv, start, end, page=1, size=20, object_type="AD", object_id=None,
            operator_id=None):
    """操作日志：谁在什么时候改了什么。只读。

    ⚠️ object_type=AD 时 object_id 必填（计划 id），不传报 40000。
    """
    if object_type == "AD" and not object_id:
        return {"ok": False, "msg": "object_type=AD 时 object_id 必填（计划 id）", "logs": []}
    p = {"advertiser_id": int(adv), "object_type": object_type,
         "start_time": start, "end_time": end,
         "page": page, "page_size": min(int(size), 20)}
    if object_id:
        p["object_id"] = int(object_id)
    if operator_id:
        p["operator_id"] = int(operator_id)
    r = _get(P_LOG, p)
    if r.get("code") != 0:
        return {"ok": False, "code": r.get("code"),
                "msg": str(r.get("message") or "")[:160], "logs": []}
    d = r.get("data") or {}
    lst = d.get("logs") or []
    out = []
    for x in lst:
        out.append({
            "log_id": str(x.get("log_id") or ""),
            "content_title": x.get("content_title") or "",
            "object_type": x.get("object_type") or "",
            "object_id": str(x.get("object_id") or ""),
            "object_name": x.get("object_name") or "",
            "create_time": x.get("create_time") or "",
            "content_log": x.get("content_log") or [],
            "operator_name": x.get("operator_name") or "",
            "operator_id": str(x.get("operator_id") or ""),
        })
    pi = d.get("page_info") or {}
    return {"ok": True, "logs": out, "count": pi.get("total_number") or len(out)}


# ── CLI ──
def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--adv", type=int)
    ap.add_argument("--what", default="comment",
                    choices=["comment", "terms", "suggest", "learning",
                             "compensate", "quota", "efficiency", "original", "log"])
    ap.add_argument("--ad_id")
    ap.add_argument("--aweme_id")
    ap.add_argument("--ids")
    a = ap.parse_args()
    adv = a.adv
    ids = [x for x in (a.ids or "").split(",") if x.strip()]
    if a.what == "comment":
        # 评论接口 start_time/end_time 只认 yyyy-MM-dd（带时分秒报 40000）
        res = comment_list(adv, time.strftime("%Y-%m-%d"), time.strftime("%Y-%m-%d"))
    elif a.what == "terms":
        res = terms_list(adv, aweme_id=a.aweme_id)
    elif a.what == "suggest":
        res = suggestion(adv, int(a.ad_id or 0), material_ids=ids or None)
    elif a.what == "learning":
        res = learning(adv, ids)
    elif a.what == "compensate":
        res = compensate(adv, ids)
    elif a.what == "quota":
        res = quota(adv)
    elif a.what == "efficiency":
        res = efficiency(adv, ids)
    elif a.what == "original":
        res = original(adv, ids)
    else:
        res = op_logs(adv, time.strftime("%Y-%m-%d 00:00:00"),
                      time.strftime("%Y-%m-%d 23:59:59"),
                      object_id=a.ad_id)
    print(json.dumps(res, ensure_ascii=False, indent=1)[:3000])


if __name__ == "__main__":
    main()