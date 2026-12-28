#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""日预算进度预警：计划今日消耗达到日预算 80% 就提醒，到 100% 再提一次。

数据来源：
  qc/monitor/last.json          每户今日各计划消耗（监控脚本每小时写）
  qc/monitor/plans_<adv>.json   每户计划 meta（含 budget、opt_status）

**为什么要实时回读预算**（2026-11-19 修复）：
  plans_<adv>.json 的刷新只拉列表「第 1 页 + 最后一页」（绕开限频），
  中间几百条计划的预算永远是建计划时的老值。运营白天把预算加上去了，
  快照里还是旧数字 → 会把「已经加过预算的计划」误报成超预算。
  所以只有跑到 60% 以上的计划才逐条 ad/detail 回读真实预算：60~80% 只回写
  快照（看板跟着准），80% 以上才推送；核对通过才推。

去重：同一计划同一天只报一次 80%、一次 100%，状态存 budget_alert_state.json。
      预算被调大、比例掉回 80% 以下时，会把该计划的已报档位清零，
      这样以后再涨上来能重新提醒。
手动验证：python3 qc/budget_alert.py --dry
"""
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

SNAP = os.path.join(HERE, "monitor")
LAST = os.path.join(SNAP, "last.json")
STATE = os.path.join(HERE, "budget_alert_state.json")
CACHE = os.path.join(HERE, "budget_live_cache.json")

P_DETAIL = "/open_api/v1.0/qianchuan/uni_promotion/ad/detail/"

THRESH_80 = 0.8
SYNC_THRESH = 0.6        # 到 60% 就实时回读预算并回写快照（只同步不提醒，看板跟着准）
FRESH_MIN = 100          # last.json 超过这么久没更新就不报（避免推旧数据）
MAX_ROWS = 8             # 一条消息最多列几条
LIVE_MAX = 20            # 一轮最多实时回读多少条（候选一般 0~3 条）
LIVE_TTL = 600           # 同一计划 10 分钟内不重复回读


def _load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _save(path, obj):
    try:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False)
        os.replace(tmp, path)
        return True
    except Exception:
        return False


def _api():
    import qc_api
    return qc_api


def live_budget(adv, ad_id, cache):
    """实时读一条计划的预算/状态。失败返回 None（退回快照值）。"""
    k = str(ad_id)
    c = cache.get(k)
    if c and time.time() - float(c.get("t") or 0) < LIVE_TTL:
        return c.get("v")
    try:
        r = _api().get(P_DETAIL, {"advertiser_id": int(adv), "ad_id": int(ad_id)})
    except Exception:
        return None
    if r.get("code") != 0:
        return None
    d = r.get("data") or {}
    ds = d.get("delivery_setting") or {}
    b = ds.get("budget")
    if b is None:
        b = d.get("budget")
    v = {
        "budget": b,
        "mode": ds.get("budget_mode") or "",
        "opt": d.get("opt_status") or "",
        "status": d.get("status") or "",
    }
    cache[k] = {"t": int(time.time()), "v": v}
    return v


def collect():
    """返回 (last, {adv: {alias, rows}}, resets)

    resets: 因为预算被调大、比例掉回 80% 以下的 ad_id 列表（要清掉已报档位）
    """
    last = _load(LAST, {})
    cache = _load(CACHE, {})
    cache_dirty = False
    plans_fix = {}           # {adv: {ad_id: 新预算}} 回写快照
    accts = last.get("accts") or {}
    out, resets = {}, []
    live_n = 0

    for adv, a in accts.items():
        plans_path = os.path.join(SNAP, "plans_%s.json" % adv)
        plans = _load(plans_path, {})
        rows = []
        for ad in a.get("ads") or []:
            aid = str(ad.get("id") or "")
            meta = plans.get(aid) or {}
            try:
                snap_budget = float(meta.get("budget") or 0)
                cost = float(ad.get("cost") or 0)
            except Exception:
                continue
            if snap_budget <= 0 or cost <= 0:
                continue
            if str(meta.get("opt") or "").startswith("DISABLE"):
                continue

            # 先用快照粗筛，只对临界计划花钱回读
            near = cost / snap_budget >= THRESH_80
            if not near and cost / snap_budget < SYNC_THRESH:
                continue

            budget, status, was = snap_budget, "", 0.0
            if live_n < LIVE_MAX:
                live_n += 1
                before = len(cache)
                lv = live_budget(adv, aid, cache)
                if len(cache) != before:
                    cache_dirty = True
                if lv:
                    if str(lv.get("opt") or "").startswith("DISABLE"):
                        continue                     # 已手动暂停，不报
                    mode = lv.get("mode") or ""
                    if mode and mode != "BUDGET_MODE_DAY":
                        continue                     # 总预算 / 不限预算，不按日预算比
                    try:
                        lb = float(lv.get("budget") or 0)
                    except Exception:
                        lb = 0.0
                    status = lv.get("status") or ""
                    if lb > 0:
                        if abs(lb - snap_budget) > 0.5:
                            was = snap_budget
                            plans_fix.setdefault(str(adv), {})[aid] = lb
                        budget = lb

            ratio = cost / budget
            band = 100 if ratio >= 1.0 else (80 if ratio >= THRESH_80 else 0)
            if not band:
                if near:
                    resets.append(aid)               # 预算加过 → 允许以后重新报
                continue
            rows.append({
                "ad_id": aid, "name": meta.get("name") or ad.get("name") or aid,
                "cost": cost, "budget": budget, "ratio": ratio,
                "band": band, "status": status, "was": was,
            })
        if rows:
            rows.sort(key=lambda x: (-x["band"], -x["ratio"], -x["cost"]))
            out[adv] = {"alias": a.get("alias") or adv, "rows": rows}

    if cache_dirty:
        _save(CACHE, cache)

    # 实时预算回写快照（看板同步自愈）
    for adv, fix in plans_fix.items():
        p = os.path.join(SNAP, "plans_%s.json" % adv)
        d = _load(p, {})
        if not isinstance(d, dict) or not d:
            continue
        touched = False
        for aid, b in fix.items():
            if aid in d:
                d[aid]["budget"] = int(b) if float(b).is_integer() else b
                touched = True
        if touched:
            _save(p, d)

    return last, out, resets


def _status_tail(status, ratio, left=None):
    s = (status or "").upper()
    if "OFFLINE" in s and "BUDGET" in s:
        return "平台已按预算停投（预算不足下线），不加预算不会起量"
    if "OFFLINE" in s:
        return "计划当前已下线（%s）" % status
    if ratio >= 1.05:
        return "已超 %.0f%%，建议马上看要不要加预算或压价" % ((ratio - 1) * 100)
    if ratio >= 1.0:
        return "刚过线（千川预扣有延迟，5% 内属正常浮动），盯着就行"
    if left is not None:
        return "还剩 %s 元，要不要加预算？" % _m(left)
    return "已到 %.0f%%，要不要加预算？" % (ratio * 100)


def build(last, data, resets):
    today = time.strftime("%Y-%m-%d")
    state = _load(STATE, {})
    if state.get("date") != today:
        state = {"date": today, "sent": {}}
    sent = state.get("sent") or {}
    dirty = False

    for aid in resets:
        if int(sent.get(aid) or 0) > 0:
            sent[aid] = 0
            dirty = True

    lines = []
    total = sum(len(v["rows"]) for v in data.values())
    for adv, v in data.items():
        fresh = []
        for r in v["rows"]:
            prev = int(sent.get(r["ad_id"]) or 0)
            # 预算被调大导致档位下移（100→80）：以新档位为准，掉下去以后能重新提醒
            if r["band"] < prev:
                sent[r["ad_id"]] = r["band"]
                prev = r["band"]
                dirty = True
            if r["band"] > prev:
                fresh.append(r)
        if not fresh:
            continue
        dirty = True
        lines.append("【%s】" % v["alias"])
        for r in fresh[:MAX_ROWS]:
            pct = r["ratio"] * 100
            left = max(0.0, float(r["budget"]) - float(r["cost"]))
            icon = "🚨" if r["ratio"] >= 1.0 else "⏳"
            lines.append("  %s %s\n    消耗 %s / 预算 %s（%.0f%%）→ %s" % (
                icon, r["name"][:26], _m(r["cost"]), _m(r["budget"]), pct,
                _status_tail(r.get("status"), r["ratio"], left)))
            if r.get("was"):
                lines.append("    ↳ 预算已调到 %s（快照里还是 %s，已同步）" % (
                    _m(r["budget"]), _m(r["was"])))
            sent[r["ad_id"]] = r["band"]
        if len(fresh) > MAX_ROWS:
            lines.append("  …另 %d 条也到 80%%" % (len(fresh) - MAX_ROWS))
            for r in fresh[MAX_ROWS:]:
                sent[r["ad_id"]] = r["band"]

    if not lines:
        return None, state, total, dirty
    head = "💰 日预算进度预警 · %s" % time.strftime("%H:%M")
    body = "\n".join(lines)
    tail = ("\n\n要加预算：回「改预算 <账户> <金额> <计划编号>」，或回「计划 <账户> <编号>」看详情。\n"
            "口径：消耗＝今日该计划整体消耗，预算＝刚实时回读的当前日预算（不是快照）。\n"
            "每半小时看一眼，只在新跨过 80% / 100% 时提醒一次；预算调大后掉回 80% 以下会重置，"
            "以后再涨上来能重新提醒。")
    return head + "\n\n" + body + tail, state, total, dirty


def _m(x):
    return ("%.0f" % x) if x >= 100 else ("%.1f" % x)


def main():
    dry = "--dry" in sys.argv
    last, data, resets = collect()
    total = sum(len(v["rows"]) for v in data.values())

    ts = str(last.get("time") or "")
    try:
        age = (time.time() - time.mktime(time.strptime(ts, "%Y-%m-%d %H:%M:%S"))) / 60.0
    except Exception:
        age = 0
    if age > FRESH_MIN:
        print("[budget] 快照已过期 %.0f 分钟（%s），本轮不报" % (age, ts))
        return 0

    text, state, total, dirty = build(last, data, resets)

    if not text:
        if total:
            print("[budget] %d 条到 80%%，但都已提醒过" % total)
        else:
            print("[budget] 本轮没有到 80% 的计划")
        if dirty and not dry:
            _save(STATE, state)
        return 0

    if dry:
        print("[DRY] 快照 %s（%.0f 分钟前）\n\n%s" % (ts, age, text))
        return 0

    sys.path.insert(0, HERE)
    import notify
    cfg = notify.load_cfg()
    tok = notify.tenant_token(cfg)
    r = notify.send_text(tok, cfg["open_id"], text)
    if r.get("code") == 0:
        _save(STATE, state)
        print("[budget] 已推送，%d 条预警" % total)
        return 0
    print("[budget] 推送失败 code=%s msg=%s" % (r.get("code"), r.get("msg")), file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
