#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v2.2 素材审核巡检

背景：计划可以是 ENABLE + DELIVERY_OK，但素材被拒审（audit_status=REJECT），
此时计划实际不跑量，容易被误判为"正常在投"。

做法：遍历在投计划的素材，找出 REJECT，写缓存给看板，并按需推送飞书。
说明：接口目前不返回拒审理由（reject_reason 字段缺失），文案只报"哪条被拒"。

用法：
  python3 material_audit.py --dry        # 只扫不推，打印结果
  python3 material_audit.py              # 扫描 + 推送新出现的拒审（同日去重）
"""
import json
import os
import sys
import time

import acct
import notify
import qc_api

P_LIST = "/open_api/v1.0/qianchuan/uni_promotion/list/"
P_MAT = "/open_api/v1.0/qianchuan/uni_promotion/ad/material/get/"

HERE = os.path.dirname(os.path.abspath(__file__))
SNAP_DIR = os.path.join(HERE, "monitor")
STATE = os.path.join(SNAP_DIR, "audit_state.json")

# 单账户最多扫多少个计划（控制接口调用量，避免 40100）
MAX_PLANS = 120
SLEEP = 0.25


def _load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _save(path, obj):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def _cache_path(adv):
    return os.path.join(SNAP_DIR, "audit_%s.json" % adv)


def _list_page(adv, scene, page):
    """带 40100/40110 退避的计划列表单页请求"""
    r = None
    for i in range(3):
        try:
            r = qc_api.get(P_LIST, {
                "advertiser_id": int(adv),
                "adlab_scene": scene,
                "marketing_goal": "VIDEO_PROM_GOODS",
                "page": page, "page_size": 100,
            })
        except Exception:
            return None
        if r and r.get("code") not in (40100, 40110):
            return r
        time.sleep(4 + i * 4)
    return r


def _plans(adv, max_n=MAX_PLANS):
    """在投计划（opt_status=ENABLE）。

    全域和乘方是两个 scene，只拉 UNI_PROJECT 会漏掉乘方计划里的拒审素材。
    列表按创建时间正序，每个 scene 取首页 + 最后一页（最新的计划）。
    """
    out, seen = [], set()
    # 乘方量少（通常 10 条上下），先拉；否则被全域占满 MAX_PLANS，乘方一条都进不来
    for scene in ("OVERALL_PROJECT", "UNI_PROJECT"):
        pages = []
        r = _list_page(adv, scene, 1)
        if not r or r.get("code") != 0:
            continue
        d = r.get("data") or {}
        pages.append(d)
        total = ((d.get("page_info") or {}).get("total_page") or 1)
        # 只补最后一页（最新的计划），避免翻全量触发 40100
        if total > 1:
            time.sleep(1.2)
            r2 = _list_page(adv, scene, total)
            if r2 and r2.get("code") == 0:
                pages.append(r2.get("data") or {})
        for d2 in pages:
            for it in d2.get("ad_list") or []:
                ai = it.get("ad_info") or it
                aid = str(ai.get("id") or "")
                if not aid or aid in seen:
                    continue
                if str(ai.get("opt_status") or "").upper() != "ENABLE":
                    continue
                seen.add(aid)
                out.append({"id": aid, "name": ai.get("name") or "",
                            "status": ai.get("status") or "",
                            "scene": "cf" if scene == "OVERALL_PROJECT" else "uni"})
                if len(out) >= max_n:
                    return out
        time.sleep(0.8)
    return out


def scan(adv, max_plans=MAX_PLANS, sleep=SLEEP):
    """扫一个账户，返回 {plans_checked, rejected[], errors[], ts}"""
    plans = _plans(adv, max_plans)
    rejected, errs = [], []
    for p in plans:
        if not p["id"]:
            continue
        try:
            r = qc_api.get(P_MAT, {
                "advertiser_id": int(adv),
                "ad_id": int(p["id"]),
                "material_type": "VIDEO",
                "page": 1, "page_size": 50,
                "filtering": json.dumps({"material_type": "VIDEO"}),
            })
            if r.get("code") != 0:
                errs.append("%s(%s) code=%s" % (p["name"][:16], p["id"], r.get("code")))
                time.sleep(2.0)
                continue
            for m in ((r.get("data") or {}).get("ad_material_infos") or []):
                if str(m.get("audit_status") or "").upper() != "REJECT":
                    continue
                vm = ((m.get("material_info") or {}).get("video_material") or {})
                rejected.append({
                    "ad_id": p["id"],
                    "plan_name": p["name"],
                    "material_status": m.get("material_status") or "",
                    "item_id": vm.get("aweme_item_id"),
                    "material_id": m.get("material_id") or "",
                })
        except Exception as e:
            errs.append("%s: %s" % (p["id"], str(e)[:60]))
        time.sleep(sleep)

    # 同计划同素材去重
    seen, uniq = set(), []
    for x in rejected:
        k = (x["ad_id"], str(x.get("item_id") or x.get("material_id")))
        if k in seen:
            continue
        seen.add(k)
        uniq.append(x)

    return {"adv": str(adv), "plans_checked": len(plans), "rejected": uniq,
            "errors": errs[:8], "ts": time.strftime("%Y-%m-%d %H:%M:%S")}


def _today():
    return time.strftime("%Y-%m-%d")


def _new_items(adv, rejected):
    """当天没推过的拒审项（按 ad_id + item_id 去重）"""
    st = _load(STATE, {})
    day = _today()
    sent = set(st.get(day, {}).get(str(adv), []))
    out = []
    for x in rejected:
        key = "%s|%s" % (x["ad_id"], x.get("item_id") or x.get("material_id"))
        if key not in sent:
            out.append(x)
    return out, st, sent


def _mark_sent(st, adv, items):
    day = _today()
    sent = set(st.get(day, {}).get(str(adv), []))
    for x in items:
        sent.add("%s|%s" % (x["ad_id"], x.get("item_id") or x.get("material_id")))
    # 只保留当天，避免文件无限增长
    st[day] = st.get(day, {})
    st[day][str(adv)] = sorted(sent)
    _save(STATE, {day: st[day]})


def text_of(short, items):
    lines = ["【素材审核异常】%s" % short,
             "有 %d 条在投素材被拒审（计划本身可能仍是「投放中」）：" % len(items)]
    for x in items[:8]:
        tail = x.get("item_id") or x.get("material_id") or ""
        lines.append("· %s（%s）｜视频 %s" % (x.get("plan_name", "")[:28], x["ad_id"], tail))
    if len(items) > 8:
        lines.append("… 另有 %d 条" % (len(items) - 8))
    lines.append("建议到千川后台「创意-视频」查看拒审原因并修改后重新提交。")
    lines.append("（接口暂不返回拒审理由，只能报出被拒的素材）")
    return "\n".join(lines)


def main():
    args = set(sys.argv[1:])
    dry = "--dry" in args
    push = "--no-push" not in args

    all_res = {}
    # 看板会展示全部账户，所以审核巡检也覆盖全部（不只看 on=True 的巡检账户）
    for cfg in acct.all():
        adv = cfg["adv"]
        res = scan(adv)
        res["short"] = cfg.get("short") or str(adv)
        _save(_cache_path(adv), res)
        all_res[str(adv)] = res
        print("[%s] 扫 %d 个计划，拒审 %d 条%s"
              % (res["short"], res["plans_checked"], len(res["rejected"]),
                 ("，错误 %d" % len(res["errors"])) if res["errors"] else ""))

        if dry or not push or not res["rejected"]:
            continue
        items, st, _ = _new_items(adv, res["rejected"])
        if not items:
            continue
        try:
            cfg_fs = notify.load_cfg()
            tok = notify.tenant_token(cfg_fs)
            r = notify.send_text(tok, cfg_fs["open_id"], text_of(res["short"], items))
            if r.get("code") == 0:
                _mark_sent(st, adv, items)
                print("   已推送飞书 %d 条" % len(items))
            else:
                print("   飞书推送失败 code=%s" % r.get("code"))
        except Exception as e:
            print("   飞书推送异常：%s" % str(e)[:80])

    if dry:
        for adv, res in all_res.items():
            if res["rejected"]:
                print("\n" + text_of(res.get("short", adv), res["rejected"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
