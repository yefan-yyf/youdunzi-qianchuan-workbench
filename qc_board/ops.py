#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""千川批量操作后端：达人授权 / 批量建计划 / 批量调计划

只做三件事，全部有操作日志，全部按账户维度加锁串行，避免限频。
写操作永久只允许主账号；子账号只能看。
"""
import json
import os
import re
import time
import threading
import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
LOG_PATH = os.path.join(HERE, "ops_log.jsonl")
SNAP_DIR = os.environ.get("QC_BOARD_SNAP") or os.path.join(HERE, "monitor")

P_AUTH = "/open_api/v1.0/qianchuan/tools/aweme_auth/"
P_AUTH_LIST = "/open_api/v1.0/qianchuan/aweme_auth_list/get/"
P_SHOPS = "/open_api/v1.0/qianchuan/uni_promotion/authorizable_shop/list/"
P_APPLY = "/open_api/v1.0/qianchuan/uni_promotion/authorization/apply/"
P_AWEME = "/open_api/v1.0/qianchuan/uni_aweme/authorized/get/"
P_CREATE = "/open_api/v1.0/qianchuan/uni_aweme/ad/create/"
# 乘方商品计划（v3.4）：官方独立接口，不是全域的参数升级
P_CREATE_CF = "/open_api/v1.0/qianchuan/overall_video/create/"        # 乘方·商品
P_CREATE_CF_LIVE = "/open_api/v1.0/qianchuan/overall_live/create/"   # 乘方·直播
# v3.7.4：全域·直播建计划。官方 doc_id=LONG_ID。
# ⚠️ 这个接口同时用于商品全域（marketing_goal=VIDEO_PROM_GOODS），靠 marketing_goal 区分；
#    直播全域下 aweme_id 必填、且**不支持放量**。
P_CREATE_UNI_LIVE = "/open_api/v1.0/qianchuan/uni_aweme/ad/create/"
# 全域计划升级为乘方（v3.4）：**不可逆**，会终止小店随心推订单
P_TO_CF = "/open_api/v1.0/qianchuan/ad/overall_marketing/update/"
P_BUDGET = "/open_api/v1.0/qianchuan/uni_promotion/ad/budget/update/"
P_ROI = "/open_api/v1.0/qianchuan/uni_promotion/ad/roi2_goal/update/"
P_DETAIL = "/open_api/v1.0/qianchuan/uni_promotion/ad/detail/"
ROI_MAX_BATCH = 10          # 官方限制：一次最多 10 条计划
ROI_MIN, ROI_MAX = 0.1, 100.0
P_STATUS = "/open_api/v1.0/qianchuan/uni_promotion/ad/status/update/"
P_LIST = "/open_api/v1.0/qianchuan/uni_promotion/list/"
# 官方：budget/update「单次最多支持10个」、status/update「一次最多支持10个计划」
# （docs/api_snapshot_20261126.zip#LONG_ID.txt / #LONG_ID.txt）
# 旧实现一次最多传 50 条，超过 10 条整批失败。
ADJUST_MAX_BATCH = 10
ADJUST_BATCH_SLEEP = 0.6    # 批间小延时，避免触发 40100 共享频控

WLOCK = threading.Lock()
_CACHE = {}


def _api():
    import qc_api
    return qc_api


def _retry(fn, n=3, wait=6):
    """40100 是限频，退避重试；其余直接返回"""
    r = {}
    for i in range(n):
        try:
            r = fn()
        except Exception as e:
            return {"code": -1, "message": str(e)[:200]}
        if r.get("code") != 40100:
            return r
        time.sleep(wait * (i + 1))
    return r


def _post(paths, payload):
    if isinstance(paths, str):
        paths = [paths]
    r = {}
    for p in paths:
        r = _retry(lambda: _api().post(p, payload))
        if r.get("code") in (404, -404) or "404" in str(r.get("message"))[:40]:
            continue
        return r
    return r


def _ok(r):
    return r.get("code") == 0


def _is_dup_auth(r):
    """① 合作码授权重复提交时平台返回 40000「该授权类型已存在，不支持重复授权」。

    ⚠️ 这里必须严格区分三种「40000」：
      - 「该授权类型已存在 / 不支持重复授权」→ 之前真的授权成功过，算**已授权**（不算失败）
      - 「邀请码错误 / 合作码错误」→ **真失败**，绝不能被上面那条关键字吞掉
      - 其它 40000 → 真失败
    2026-12-04 用户反馈「明明有失败却显示全部成功」：原来的只做 any() 关键字包含，
    平台换个说法就误判，现在改成先排除「错误」类，再认「重复」类。
    """
    msg = str(r.get("message") or "")
    if any(w in msg for w in ("邀请码", "合作码", "错误", "失败", "无效", "不合法", "不存在")):
        return False
    return any(w in msg for w in ("已存在", "不支持重复授权", "无需重复", "已经授权"))


# ---------------- 操作日志 ----------------
def _name_map(adv):
    """ad_id → 计划名。日志里必须带名字，只写 id 事后谁也认不出是哪条。"""
    p = os.path.join(SNAP_DIR, "plans_%d.json" % adv)
    try:
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        return {}
    return {str(k): str((v or {}).get("name") or k) for k, v in d.items()}


def _name_list(adv, ad_ids, limit=None):
    """按传入顺序返回 [{"id": ..., "name": ...}]，快照里查不到就只留 id。"""
    m = _name_map(adv)
    out = []
    for a in (ad_ids if limit is None else list(ad_ids)[:limit]):
        k = str(a)
        out.append({"id": k, "name": m.get(k) or ""})
    return out


def _brief(names, n=2, width=16):
    """（保留）把计划名压成一行摘要，需要纯文本可读时用。"""
    got = [x["name"] or ("…" + x["id"][-6:]) for x in names]
    if not got:
        return ""
    head = "、".join(s if len(s) <= width else s[:width] + "…" for s in got[:n])
    return head + ("等 %d 条" % len(got) if len(got) > n else "")


def log(kind, adv, short, detail, result, n_ok=0, n_fail=0, who="", plans=None):
    row = {
        "ts": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "kind": kind, "adv": adv, "acct": short, "who": who,
        "detail": detail, "code": result.get("code"),
        "msg": str(result.get("message") or "")[:160],
        "ok": n_ok, "fail": n_fail,
    }
    if plans:
        row["plans"] = [{"id": str(x.get("id")), "name": str(x.get("name") or "")}
                        for x in plans]
    try:
        with WLOCK:
            with open(LOG_PATH, "a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception:
        pass
    return row


def read_log(n=40):
    out = []
    try:
        with open(LOG_PATH, encoding="utf-8") as f:
            lines = f.readlines()[-n:]
        for s in lines:
            try:
                out.append(json.loads(s))
            except Exception:
                pass
    except Exception:
        pass
    out.reverse()

    # 老日志只存了 ad_id，这里用当前快照把名字补回去（查不到的保留 id）
    cache = {}
    for r in out:
        if r.get("plans") or r.get("kind") not in ("roi", "adjust"):
            continue
        adv = r.get("adv")
        if adv not in cache:
            cache[adv] = _name_map(adv)
        m = cache[adv]
        ids = re.findall(r"\b\d{15,}\b", str(r.get("detail") or ""))
        if ids:
            r["plans"] = [{"id": i, "name": m.get(i) or ""} for i in ids]
    return out


# ---------------- 已授权达人 ----------------
def _aweme_rows(path, adv, filt, max_page=8):
    """分页拉一个授权列表，返回 (rows, err)。"""
    out, page, err = [], 1, None
    while page <= max_page:
        r = _retry(lambda: _api().get(path, {
            "advertiser_id": adv, "page": page, "page_size": 100,
            "filtering": json.dumps(filt, ensure_ascii=False),
        }))
        if not _ok(r):
            err = "%s %s" % (r.get("code"), str(r.get("message"))[:100])
            break
        d = r.get("data") or {}
        lst = d.get("aweme_id_list") or d.get("authorization_infos") or d.get("list") or []
        out.extend(lst)
        pi = d.get("page_info") or {}
        if not lst or page >= (pi.get("total_page") or 1):
            break
        page += 1
        time.sleep(1.1)
    return out, err


def awemes(adv, force=False, scene="CREATE"):
    """已授权抖音号：合并「全域投放授权」和「抖音号授权」两个列表。

    踩过的坑：只查 uni_aweme/authorized（第二步·全域投放授权）时，只做了第一步
    抖音号授权的号会彻底消失——用户明明授权过、千川后台也能手动建计划，工具里却
    找不到。现在两个列表都拉，逐号标 uni_auth / dy_auth，前端据此提示补授权。
    """
    key = "%s|%s" % (adv, scene)
    if not force:
        c = _CACHE.get(key)
        if c and time.time() - c[0] < 120:
            return c[1], None

    uni, e1 = _aweme_rows(P_AWEME, adv, {"scene": scene})
    dy, e2 = _aweme_rows(P_AUTH_LIST, adv, {"auth_status": "ALL"})

    book = {}

    def slot(aid):
        if aid not in book:
            book[aid] = {"aweme_id": aid, "name": "", "show_id": "",
                         "uni_auth": False, "dy_auth": False,
                         "auth": False, "reason": ""}
        return book[aid]

    for a in dy:
        aid = str(a.get("aweme_id") or "")
        if not aid:
            continue
        it = slot(aid)
        it["dy_auth"] = True
        it["name"] = it["name"] or str(a.get("aweme_name") or "").strip()
        it["show_id"] = it["show_id"] or str(a.get("aweme_show_id") or "")

    for a in uni:
        aid = str(a.get("aweme_id") or "")
        if not aid:
            continue
        it = slot(aid)
        it["uni_auth"] = True
        it["auth"] = True
        it["reason"] = str(a.get("has_authorized_reason") or "")
        it["name"] = it["name"] or str(a.get("aweme_name") or "").strip()
        it["show_id"] = it["show_id"] or str(a.get("aweme_show_id") or "")

    out = list(book.values())
    out.sort(key=lambda x: (0 if x["uni_auth"] else 1, x["name"] or "", x["show_id"] or ""))
    err = None
    if not out:
        err = e1 or e2 or "两个授权列表都为空"
    elif not uni and e1:
        err = "全域投放授权列表取数失败：" + e1
    if out:
        _CACHE[key] = (time.time(), out)
    return out, err


# ---------------- 计划列表（读监控快照） ----------------
_REFRESH = {}


def _list_page(adv, page, tries=3, wait=20):
    """单页拉计划。

    这个接口限频极狠：连拉两页就 40100（实测单账户 381 条，第 3 页必超）。
    所以碰到 40100 不按 6 秒退避，直接等 20 秒再来，最多 3 次。
    """
    r = {}
    for i in range(tries):
        r = _api().get(P_LIST, {
            "advertiser_id": adv, "adlab_scene": "UNI_PROJECT",
            "marketing_goal": "VIDEO_PROM_GOODS",
            "page": page, "page_size": 100,
        })
        if r.get("code") != 40100:
            return r
        if i < tries - 1:
            time.sleep(wait)
    return r


def refresh_plans(adv, ttl=600, full=False):
    """主动拉计划列表并合并进快照（默认只拉「第 1 页 + 最后一页」）。

    为什么要这么绕：
    - 监控侧 plans() 的 TTL 是 6 小时，刚建的计划 6 小时内查不到。
    - 这个接口**限频极狠**：连拉 3 页必 40100（单账户 381 条实测），
      全量拉一遍要 50 秒，聊天里等不起。
    - 列表是**按创建时间正序**（第 1 页最老、最后一页最新），
      所以「最新建的计划」在最后一页 —— 拉第 1 页只为了拿 total_page，
      再直接跳最后一页，两次调用就能覆盖到新计划，约 3 秒。
    full=True 才逐页拉全（只在对不上号时兜底用）。
    """
    key = str(adv)
    if not full:
        c = _REFRESH.get(key)
        if c and time.time() - c < ttl:
            return True

    p = os.path.join(SNAP_DIR, "plans_%d.json" % adv)
    base = {}
    try:
        with open(p, encoding="utf-8") as f:
            base = json.load(f) or {}
    except Exception:
        base = {}

    got = [0]

    def merge(r):
        if r.get("code") != 0:
            return None
        d = r.get("data") or {}
        rows = d.get("ad_list") or []
        for it in rows:
            ai = it.get("ad_info") or it
            base[str(ai.get("id"))] = {
                "name": ai.get("name"), "opt": ai.get("opt_status"),
                "roi": ai.get("roi2_goal"), "budget": ai.get("budget"),
            }
        got[0] += len(rows)
        return (d.get("page_info") or {}).get("total_page") or 1

    total = merge(_list_page(adv, 1))
    if total is None:
        return False

    if full:
        page = 2
        while page <= min(total, 10):
            time.sleep(2.5)
            if merge(_list_page(adv, page)) is None:
                break
            page += 1
    elif total > 1:
        time.sleep(2)
        merge(_list_page(adv, total))

    if not got[0]:
        return False
    try:
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(base, f, ensure_ascii=False)
        os.replace(tmp, p)
        _REFRESH[key] = time.time()
        return True
    except Exception:
        return False


def plans(adv, short=""):
    p = os.path.join(SNAP_DIR, "plans_%d.json" % adv)
    out = []
    try:
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        for k, v in d.items():
            out.append({
                "ad_id": str(k),
                "raw": v.get("name") or k,
                "name": _nick(v.get("name") or k),
                "opt": v.get("opt") or "",
                "roi": v.get("roi"),
                "budget": v.get("budget"),
                "acct": short,
                "adv": adv,
            })
    except Exception:
        pass
    return out


PRE = [
    r"^\d{4}[-_.年]?\d{1,2}[-_.月]?\d{1,2}日?[_\-.\s]*",
    r"^\d{1,2}[-_.月]\d{1,2}日?[_\-.\s]+",
]
SUF = [
    r"[_\-\s]*(?:新建|新素材|新投|重投|转投|备用|测试|旧版?|原版?|拷贝|复制|xyx|XYX|复制副本)\s*\d*$",
    r"[_\-\s]*\d{1,2}月\d{1,2}日?$",
    r"[_\-\s]+$",
]


def _nick(n):
    s = str(n or "").strip()
    for _ in range(2):
        for p in PRE:
            s = re.sub(p, "", s)
        for p in SUF:
            s = re.sub(p, "", s)
    s = s.strip(" _-·.、,")
    return s or str(n or "")


# ---------------- 批量授权达人 ----------------
AUTH_DAYS = 180          # 平台给的最长授权期就是 180 天，传更远会被截断甚至报错


AUTH_END_UNLIMITED = "2099-12-31 23:59:59"   # v3.7.13：官方「不限授权」就用这个值（doc LONG_ID）


def auth_end_time(days=None):
    """授权到期时间。默认「不限」= 2099-12-31（官方用法）；传 days 才按天算。

    旧行为默认今天+180 天，180 天后达人授权会集体失效导致投放中断。
    """
    if not days:
        return AUTH_END_UNLIMITED, "2099-12-31"
    t = datetime.datetime.now() + datetime.timedelta(days=int(days))
    return t.strftime("%Y-%m-%d %H:%M:%S"), t.strftime("%Y-%m-%d")


def shops(adv, force=False):
    """该账户全域商品投放的可授权店铺，缓存 10 分钟"""
    key = "%s|shop" % adv
    if not force:
        c = _CACHE.get(key)
        if c and time.time() - c[0] < 600:
            return c[1], c[2]
    r = _retry(lambda: _api().get(P_SHOPS, {"advertiser_id": adv, "page": 1, "page_size": 50}))
    if not _ok(r):
        return [], "%s %s" % (r.get("code"), str(r.get("message"))[:100])
    lst = ((r.get("data") or {}).get("shop_list")) or []
    out = [{"shop_id": s.get("shop_id"), "shop_name": s.get("shop_name")} for s in lst]
    _CACHE[key] = (time.time(), out, None)
    return out, None


def aweme_id_of(adv, show_id, tries=4, wait=2.0):
    """①授权提交后，用 show_id 反查抖音号数字 id + 昵称（待达人确认状态也能查到）。

    返回 (aweme_id, auth_status, err, aweme_name)。
    用户只填「抖音号+合作码」时，昵称就靠这里反查回来——授权列表本来就带 aweme_name，
    没必要让结果里显示抖音号占位（v3.5.2 用户反馈）。
    """
    for i in range(tries):
        r = _retry(lambda: _api().get(P_AUTH_LIST, {
            "advertiser_id": adv, "page": 1, "page_size": 10,
            "filtering": json.dumps({"auth_status": "ALL", "aweme_show_id": [show_id]},
                                    ensure_ascii=False),
        }))
        if _ok(r):
            for a in ((r.get("data") or {}).get("authorization_infos") or []):
                if str(a.get("aweme_show_id")) == str(show_id) and a.get("aweme_id"):
                    return (int(a["aweme_id"]), a.get("auth_status"), None,
                            str(a.get("aweme_name") or "").strip())
        elif r.get("code") not in (0, None):
            last = "%s %s" % (r.get("code"), str(r.get("message"))[:100])
            if i == tries - 1:
                return None, None, last, ""
        if i < tries - 1:
            time.sleep(wait)
    return None, None, "抖音号 %s 还没出现在授权列表里" % show_id, ""


def apply_uni(adv, aweme_ids, goal="VIDEO_PROM_GOODS", shop_id=None):
    """②全域投放授权申请，一次最多 20 个；返回 {aweme_id: (ok, msg)}"""
    out = {}
    ids = [int(x) for x in aweme_ids if x]
    for i in range(0, len(ids), 20):
        chunk = ids[i:i + 20]
        body = {"advertiser_id": adv, "aweme_ids": chunk, "marketing_goal": goal}
        if goal == "VIDEO_PROM_GOODS" and shop_id:
            body["shop_id"] = shop_id
        r = _retry(lambda: _api().post(P_APPLY, body))
        if not _ok(r):
            msg = "%s %s" % (r.get("code"), str(r.get("message"))[:100])
            for a in chunk:
                out[a] = (False, msg)
            continue
        res = ((r.get("data") or {}).get("apply_result")) or []
        for x in res:
            ok = str(x.get("apply_status")).upper() == "SUCCESS"
            emsg = str(x.get("err_msg") or "")
            if not ok and any(w in emsg for w in ("已经发起过", "无需重复申请", "已获得")):
                # 重复/已生效：说明上一次已经录进平台了，不算失败
                ok, emsg = True, "已申请过（平台已记录）"
            out[int(x.get("aweme_id") or 0)] = (ok, (emsg or ("已发出" if ok else "平台拒绝"))[:100])
        for a in chunk:
            out.setdefault(a, (False, "平台未返回该抖音号结果"))
    return out


def batch_auth(adv, short, items, who=""):
    """items: [{name, show_id, code, days?, goal?}]
    一次提交做两件事：① 合作码授权（180 天）→ ② 全域商品/直播投放授权申请。
    发出即结束，不等达人确认。"""
    res, n_ok, n_uni, n_dup = [], 0, 0, 0
    for it in items:
        name = str(it.get("name") or "").strip()
        show_id = str(it.get("show_id") or "").strip()
        code = str(it.get("code") or "").strip()
        goal = str(it.get("goal") or "VIDEO_PROM_GOODS").upper()
        # name 先保留用户填的（可空）；后面从授权列表反查昵称回填，最后才兜底 show_id
        item = {"name": name, "show_id": show_id, "goal": goal}
        if not show_id or not code:
            item.update({"ok": False, "msg": "抖音号或合作码为空"})
            res.append(item)
            continue
        end_time, end_date = auth_end_time(it.get("days"))
        payload = {
            "advertiser_id": adv,
            "aweme_show_id": show_id,
            "code": code,
            "auth_type": "AWEME_COOPERATOR",
            "end_time": end_time,
        }
        if it.get("aweme_id"):
            payload["aweme_id"] = str(it["aweme_id"])
        if name:
            payload["notes"] = name[:30]
        r = _retry(lambda: _api().post(P_AUTH, payload))
        ok = _ok(r) and bool((r.get("data") or {}).get("auth_success", True))
        msg = str(r.get("message") or "")[:120]
        dup = False
        if not _ok(r) and _is_dup_auth(r):
            # 已经授权过：不算失败，继续走②，但要和「本次新提交成功」分开统计
            ok, dup = True, True
            msg = "此前已授权过，本次跳过重复提交"
        elif _ok(r) and not ok:
            # auth_success=false：合作码错误 / 达人关系不成立 —— 这是真失败，别报成功
            ok = False
            msg = msg or "授权未通过（平台未返回原因）"
        elif _ok(r):
            msg = "已提交，待达人在抖音端确认"
        item.update({"ok": ok, "msg": msg, "code": r.get("code"), "dup": dup,
                     "end_time": end_time, "end_date": end_date})
        if ok:
            n_ok += 1
            if dup:
                n_dup += 1
        res.append(item)
        time.sleep(1.2)

    # ② 全域投放授权：把①成功的号批量申请
    todo = [x for x in res if x.get("ok")]
    if todo:
        shop_list, serr = shops(adv)
        if not shop_list:
            for x in todo:
                x["uni_ok"], x["uni_msg"] = False, "该账户没有可授权店铺" + ("（%s）" % serr if serr else "")
        else:
            shop_id = shop_list[0]["shop_id"]
            sid_note = "" if len(shop_list) == 1 else "（账户有 %d 个店铺，用了 %s）" % (
                len(shop_list), shop_list[0]["shop_name"])
            got = {}
            for x in todo:
                aid, status, err, aw_name = aweme_id_of(adv, x["show_id"])
                x["aweme_id"] = aid
                x["auth_status"] = status
                # 反查到昵称就带上（用户只填抖音号+合作码时，结果显示真实昵称而不是抖音号）
                if aw_name and not x.get("name"):
                    x["name"] = aw_name
                if aid:
                    got[aid] = x
                else:
                    x["uni_ok"], x["uni_msg"] = False, err or "取抖音号 id 失败"
            if got:
                goals = {}
                for aid, x in got.items():
                    goals.setdefault(x["goal"], []).append(aid)
                for g, ids in goals.items():
                    ret = apply_uni(adv, ids, g, shop_id if g == "VIDEO_PROM_GOODS" else None)
                    for aid in ids:
                        uok, umsg = ret.get(aid, (False, "无返回"))
                        got[aid]["uni_ok"] = uok
                        got[aid]["uni_msg"] = umsg + sid_note
                        if uok:
                            n_uni += 1

    for x in res:
        if not x.get("name"):
            x["name"] = x.get("show_id") or ""
    names = "、".join("%s(%s)" % (x.get("name") or "", x.get("show_id") or "") for x in res)
    n_new = n_ok - n_dup
    n_bad = len(items) - n_ok
    log("auth", adv, short, "授权 %d 个达人：%s" % (len(items), names[:220]),
        {"code": 0 if n_ok == len(items) else -1,
         "message": "①本次提交成功 %d / 此前已授权 %d / 失败 %d；②全域申请成功 %d"
                    % (n_new, n_dup, n_bad, n_uni)},
        n_new, n_bad, who)
    _CACHE.pop("%s|CREATE" % adv, None)
    _CACHE.pop("%s|APPLY" % adv, None)
    return res


# ---------------- 批量建计划 ----------------
# ---------------- 计划名清理 ----------------
# 千川建计划会拒收含 emoji 的名称，报「存在特殊字符（如emoji表情），请删除后重试」。
# 2026-11-20 某账户批量建计划就是先去掉 emoji 才跑通的，这里把那次的做法固化进代码，
# 这样网页批量、飞书指令、脚本三条路都会自动生效。
_EMOJI_RE = re.compile(
    "["
    "\U0001F000-\U0001F1FF"   # 麻将 / 扑克 / 封闭字母数字 / 国旗
    "\U0001F200-\U0001F2FF"   # 封闭表意文字补充（🈵🈶🈚🈸🈺🈷 等，达人昵称常见）
    "\U0001F300-\U0001F5FF"   # 符号和象形文字
    "\U0001F600-\U0001F64F"   # 表情
    "\U0001F680-\U0001F6FF"   # 交通和地图
    "\U0001F700-\U0001FAFF"   # 炼金术 / 几何扩展 / 补充箭头 / 补充符号 A
    "\U00002300-\U000023FF"   # 技术符号（⌚⏰⏳ 等）
    "\U000025A0-\U000025FF"   # 几何图形（▪▫●○）
    "\U00002600-\U000027BF"   # 杂项符号 / 装饰符号（✔✖❗⭐☀ 等）
    "\U00002B00-\U00002BFF"   # 杂项符号和箭头（⬆⭐ 等）
    "\U0000FE00-\U0000FE0F"   # 变体选择符
    "\U0000200D"              # 零宽连接符（组合 emoji 用）
    "\U000020E3"              # 键帽组合符
    "]+", re.UNICODE)

# 千川同样会拒收这些半角符号
_BAD_SYM_RE = re.compile(r'[|/\\*?"<>:\r\n\t]')


def clean_plan_name(s, fallback=""):
    """清掉 emoji 与千川拒收的符号；清空时用 fallback 兜底。

    额外兜一道「undefined / null / NaN」：检查前一度出现过计划名拼成
    「2026-12-04_undefined」的事故（前端 aweme_id 类型不一致匹配不到达人，
    拼进了字面量 undefined）。平台能接受这串字母，所以不会报错，
    只会静悄悄建出一条名字怪异的计划 —— 必须在入口拦掉。
    """
    s = _EMOJI_RE.sub("", str(s or ""))
    s = _BAD_SYM_RE.sub("", s)
    s = re.sub(r"\s+", " ", s).strip()
    # 把裸的 undefined/null/NaN 段剔掉（含连着下划线或空格的情形）
    s = re.sub(r"(?i)(^|[_\s\-])(undefined|null|nan)(?=$|[_\s\-])", "", s)
    s = re.sub(r"[_\s\-]{2,}", "_", s).strip("_- ").strip()
    # 只剩日期（如「2026-12-04」）= 达人名整段丢了，补上 aweme_id 才不会建出无主计划
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s) and fallback:
        return (s + "_" + re.sub(r"^.*_", "", str(fallback))).strip("_")
    if not s:
        return str(fallback or "").strip()
    return s


def create_plans(adv, short, product_id, items, who="", goal_default="VIDEO_PROM_GOODS"):
    """items: [{name, aweme_id, roi, budget, plan_name}]

    建计划前统一做两件事（沿用 2026-11-20 首次跑通时的做法）：
    1) 清洗计划名：去掉 emoji 与千川拒收的符号，否则会报「存在特殊字符」
    2) 调用方没给素材时，自动拉该达人挂了本商品的挂车视频并挂上
    """
    res, n_ok = [], 0
    for it in items:
        aweme_id = str(it.get("aweme_id") or "").strip()
        roi = float(it.get("roi") or 0)
        budget = int(float(it.get("budget") or 0))

        # ① 清洗计划名（原值可能是「2026-11-24_芋泥啵啵丸子🌱」这种）
        _raw = str(it.get("plan_name") or it.get("name") or "").strip()
        name = clean_plan_name(_raw, fallback="%s_%s" % (short, aweme_id))
        it["plan_name"] = name
        if name != _raw:
            it["name_cleaned"] = True

        if not aweme_id or roi <= 0 or budget <= 0 or not name:
            res.append({"name": it.get("name") or aweme_id, "ok": False, "msg": "参数不完整"})
            continue

        # ② 素材：没传就现拉「该达人挂本商品」的挂车视频（11-20 跑通的做法）
        if not it.get("items"):
            _vids, _vmsg = [], ""
            try:
                import video as _vv
                _vr = _vv.list_videos(adv, aweme_id, product_id=product_id, pages=2, want=50)
                _vids = [v["item_id"] for v in (_vr.get("videos") or [])]
                if not _vr.get("ok"):
                    _vmsg = "拉取视频失败：%s" % (_vr.get("msg") or "")[:60]
            except Exception as e:
                _vmsg = "拉取视频异常：%s" % str(e)[:60]
            it["items"] = _vids
            it["_vmsg"] = _vmsg
        payload = {
            "advertiser_id": adv,
            "aweme_id": int(aweme_id) if aweme_id.isdigit() else aweme_id,
            "marketing_goal": goal_default,
            "name": name[:100],
            "product_ids": [int(product_id)],
            "multi_product_creative_list": [{
                "product_id": int(product_id),
                "creative_type": "PROGRAMMATIC_CREATIVE",
                "hide_in_aweme": True,
            }],
            "delivery_setting": {
                "smart_bid_type": "SMART_BID_CUSTOM",
                "deep_external_action": "AD_CONVERT_TYPE_LIVE_PURE_PAY_ROI",
                "roi2_goal": roi,
                "budget_mode": "BUDGET_MODE_DAY",
                "budget": budget,
                "external_action": "AD_CONVERT_TYPE_SHOPPING",
                "pricing_type": "OCPM",
                "deep_bid_type": "MIN",
                "qcpx_mode": "QCPX_MODE_ON",
                "video_schedule_type": "SCHEDULE_FROM_NOW",
            },
        }
        r = _retry(lambda: _api().post(P_CREATE, payload))
        ok = _ok(r)
        ad_id = (r.get("data") or {}).get("ad_id") if ok else None
        res.append({
            "name": it.get("name") or name, "plan_name": name,
            "ok": ok, "ad_id": ad_id, "code": r.get("code"),
            "msg": str(r.get("message") or "")[:120],
            "video_count": len(it.get("items") or []),
            "name_cleaned": bool(it.get("name_cleaned")),
        })
        if ok:
            n_ok += 1
            # 建完顺手挂素材（素材已在上面自动拉好）
            _mount = it.get("items") or []
            if _mount:
                try:
                    import video as _v
                    mr = _v.add(adv, ad_id, _mount)
                    res[-1]["mount_ok"] = bool(mr.get("ok"))
                    res[-1]["mount_msg"] = ("已挂 %d 条" % len(mr.get("added") or [])
                                            if mr.get("ok") else (mr.get("msg") or "挂载失败"))
                except Exception as e:
                    res[-1]["mount_ok"] = False
                    res[-1]["mount_msg"] = str(e)[:60]
            else:
                res[-1]["mount_ok"] = False
                res[-1]["mount_msg"] = (it.get("_vmsg")
                                        or "该达人没有挂本店商品的视频，未挂素材")
        time.sleep(1.5)
    created = [{"id": str(x.get("ad_id") or ""), "name": x.get("plan_name") or x.get("name") or ""}
               for x in res if x.get("ok")]
    log("create", adv, short, "建计划 %d 条（商品 %s）" % (len(items), product_id),
        {"code": 0 if n_ok == len(items) else -1,
         "message": "成功 %d / 失败 %d" % (n_ok, len(items) - n_ok)},
        n_ok, len(items) - n_ok, who, plans=created)
    return res


def create_plans_overall(adv, short, product_id, items, who="",
                          marketing_goal="VIDEO_PROM_GOODS", scene="cf"):
    """建乘方 / 全域计划。

    v3.7.4 新增 `scene`：
      "cf"  乘方（原来只有这个）
      "uni" 全域 —— 直播走 `/qianchuan/uni_aweme/ad/create/`
             （官方 doc_id=LONG_ID，`marketing_goal=LIVE_PROM_GOODS`）

    ⚠️ 全域直播与乘方直播的差异（逐条对过官方文档，别照搬）：
      · 接口路径不同：全域 `uni_aweme/ad/create/`，乘方 `overall_live/create/`
      · **全域直播下抖音号必填**（`aweme_id` 顶层），乘方可 no_aweme_id
      · 全域直播**不支持放量**（`SMART_BID_CONSERVATIVE` 报错），只能控成本
      · 全域直播 `roi2_goal` 在控成本时必填；乘方同理

    接口：POST /open_api/v1.0/qianchuan/overall_video/create/
    官方文档 doc_id=LONG_ID，参数比全域**更少**：
      必填 advertiser_id / name / product_ids / delivery_setting / multi_product_creative_list
      delivery_setting: smart_bid_type(只能 SMART_BID_CUSTOM) / roi2_goal / budget
                        / video_schedule_type；可选 qcpx_mode / start_time / end_time
                        / overall_cost_items / no_aweme_id 等
    与全域的差别（别照搬全域的 payload）：
      - 没有 budget_mode / external_action / pricing_type / deep_bid_type
      - 抖音号在 multi_product_creative_list[].aweme_uid（不是顶层 aweme_id）
      - **有号商家 aweme_uid 必填**；无号商家传 no_aweme_id=true 投商城
      - 乘方只支持控成本，不支持放量

    items: [{name, aweme_id, roi, budget, plan_name}]
    aweme_id 用**数字 uid**（不是 show_id），建计划要的是数字 id。
    """
    res, n_ok = [], 0
    _is_live = (marketing_goal == "LIVE_PROM_GOODS")
    if not _is_live and not str(product_id or "").isdigit():
        return [{"name": "-", "ok": False, "msg": "乘方商品计划需要商品 ID"}]
    for it in items:
        aweme_id = str(it.get("aweme_id") or "").strip()
        roi = float(it.get("roi") or 0)
        budget = int(float(it.get("budget") or 0))

        # ① 清洗计划名（emoji 等会被平台拒）
        _raw = str(it.get("plan_name") or it.get("name") or "").strip()
        name = clean_plan_name(_raw, fallback="%s_%s" % (short, aweme_id))
        it["plan_name"] = name
        if name != _raw:
            it["name_cleaned"] = True

        no_aweme = bool(it.get("no_aweme_id"))
        _uni_live = (marketing_goal == "LIVE_PROM_GOODS"
                     and str(scene or "cf").lower() in ("uni", "overall", "uni_project"))
        if _uni_live and no_aweme:
            # 全域直播下抖音号必填（官方：在直播全域下，抖音号必填），
            # 传 no_aweme_id=true 会直接被平台拒；这里先拦，别浪费一次接口
            res.append({"name": it.get("name") or aweme_id, "ok": False,
                        "msg": "全域直播必须指定抖音号（不支持无号投放），请勾选达人"})
            continue
        if not no_aweme and (not aweme_id or not aweme_id.isdigit()):
            res.append({"name": it.get("name") or aweme_id, "ok": False,
                        "msg": "建计划需要达人的数字 aweme uid（不是抖音号 show_id）" if aweme_id
                               else "参数不完整"})
            continue
        if roi <= 0 or budget <= 0 or not name:
            res.append({"name": it.get("name") or name, "ok": False, "msg": "参数不完整"})
            continue

        # ② 素材：没传就现拉该达人的视频（和全域同一套逻辑，但直播不按商品过滤）
        if not it.get("items"):
            _vids, _vmsg = [], ""
            try:
                import video as _vv
                _pid = None if _is_live else product_id
                _vr = _vv.list_videos(adv, aweme_id, product_id=_pid, pages=2, want=50)
                _vids = [v["item_id"] for v in (_vr.get("videos") or [])]
                if not _vr.get("ok"):
                    _vmsg = "拉取视频失败：%s" % (_vr.get("msg") or "")[:60]
            except Exception as e:
                _vmsg = "拉取视频异常：%s" % str(e)[:60]
            it["items"] = _vids
            it["_vmsg"] = _vmsg

        _mats = it.get("items") or []
        _vids = [{"image_mode": "VIDEO_VERTICAL", "aweme_item_id": int(x)}
                 for x in _mats if str(x).isdigit()]

        if marketing_goal == "LIVE_PROM_GOODS" and str(scene or "cf").lower() in ("uni", "overall", "uni_project"):
            # ── 全域 · 直播（uni_aweme/ad/create/）v3.7.4 ──
            # 官方 doc_id=LONG_ID。与乘方直播的区别：
            #   ① 直播全域下**抖音号必填**，不能 no_aweme_id
            #   ② **不支持放量**，smart_bid_type 只能 SMART_BID_CUSTOM
            #   ③ 创意在 creative_setting.programmatic_creative_media_list
            uni_smart = str(it.get("smart_bid_type") or "SMART_BID_CUSTOM").upper()
            if uni_smart != "SMART_BID_CUSTOM":
                uni_smart = "SMART_BID_CUSTOM"     # 放量会被平台拒，直接收敛
            payload = {
                "advertiser_id": int(adv),
                "marketing_goal": "LIVE_PROM_GOODS",
                "name": name[:100],
                "aweme_id": int(aweme_id),          # 直播全域必填
                "delivery_setting": {
                    "smart_bid_type": uni_smart,
                    "roi2_goal": roi,
                    "budget": budget,
                    "live_schedule_type": "SCHEDULE_FROM_NOW",
                    "deep_external_action": "AD_CONVERT_TYPE_LIVE_PAY_ROI",
                },
            }
            if _vids:
                payload["creative_setting"] = {
                    "smart_select_material": True,
                    "programmatic_creative_media_list": {"video_material": _vids},
                }
            api_path = P_CREATE_UNI_LIVE
        elif marketing_goal == "LIVE_PROM_GOODS":
            # ── 乘方·直播（overall_live/create/）──
            # 与商品版的差异：用 live_schedule_type；素材在 creative_setting 下；
            # **直播乘方支持放量**（SMART_BID_CONSERVATIVE），商品不支持。
            live_smart = str(it.get("smart_bid_type") or "SMART_BID_CUSTOM").upper()
            if live_smart not in ("SMART_BID_CUSTOM", "SMART_BID_CONSERVATIVE"):
                live_smart = "SMART_BID_CUSTOM"
            payload = {
                "advertiser_id": int(adv),
                "marketing_goal": "LIVE_PROM_GOODS",
                "name": name[:100],
                "delivery_setting": {
                    "smart_bid_type": live_smart,
                    "roi2_goal": roi,
                    "budget": budget,
                    "live_schedule_type": "SCHEDULE_FROM_NOW",
                    # 乘方直播只支持净成交 ROI
                    "deep_external_action": "AD_CONVERT_TYPE_LIVE_PURE_PAY_ROI",
                },
            }
            if aweme_id and aweme_id.isdigit():
                payload["aweme_id"] = int(aweme_id)
            if _vids:
                payload["creative_setting"] = {
                    "smart_select_material": True,
                    "programmatic_creative_media_list": {"video_material": _vids},
                }
            api_path = P_CREATE_CF_LIVE
        else:
            # ── 乘方·商品（overall_video/create/）──
            creative = {
                "product_id": int(product_id),
                "creative_type": "PROGRAMMATIC_CREATIVE",
                "hide_in_aweme": True,
            }
            if not no_aweme:
                creative["aweme_uid"] = int(aweme_id)
            # 素材建计划时一起带上：乘方没有全域那个 material/add 接口，
            # 分两步容易漏 aweme_uid 报「商品未选择抖音号」
            if _vids:
                creative["video_material"] = _vids
            payload = {
                "advertiser_id": int(adv),
                "marketing_goal": "VIDEO_PROM_GOODS",
                "name": name[:100],
                "product_ids": [int(product_id)],
                "multi_product_creative_list": [creative],
                "delivery_setting": {
                    "smart_bid_type": "SMART_BID_CUSTOM",
                    "roi2_goal": roi,
                    "budget": budget,
                    "video_schedule_type": "SCHEDULE_FROM_NOW",
                },
            }
            if no_aweme:
                payload["no_aweme_id"] = True
            api_path = P_CREATE_CF

        r = _retry(lambda: _api().post(api_path, payload))
        ok = _ok(r)
        ad_id = (r.get("data") or {}).get("ad_id") if ok else None
        row = {
            "name": it.get("name") or name, "plan_name": name,
            "ok": ok, "ad_id": ad_id, "code": r.get("code"),
            "msg": str(r.get("message") or "")[:120],
            "video_count": len(_mats),
            "name_cleaned": bool(it.get("name_cleaned")),
            # v3.7.4：原来写死 "cf"，现在同一个函数也建全域直播计划，
            # 结果行要如实带上场景（前端/日志靠它区分）
            "scene": "uni" if _uni_live else "cf",
        }
        res.append(row)
        if ok:
            n_ok += 1
            if _mats:
                # 素材已随建计划一起提交；回读确认真的挂上了
                _ok_mount = False
                _msg = ""
                try:
                    import video as _v
                    _sn = _v.snap(adv, ad_id)
                    _ok_mount = all(int(x) in [int(y) for y in (_sn.get("items") or [])]
                                    for x in _mats if str(x).isdigit())
                    _msg = ("已挂 %d 条" % len(_mats)) if _ok_mount else "素材未确认，稍后回读核对"
                except Exception as e:
                    _msg = "素材回读异常：%s" % str(e)[:50]
                res[-1]["mount_ok"] = _ok_mount
                res[-1]["mount_msg"] = _msg
            else:
                res[-1]["mount_ok"] = False
                res[-1]["mount_msg"] = (it.get("_vmsg")
                                        or "该达人没有挂本店商品的视频，未挂素材")
        time.sleep(1.5)
    created = [{"id": str(x.get("ad_id") or ""), "name": x.get("plan_name") or x.get("name") or ""}
               for x in res if x.get("ok")]
    _what = ("全域直播计划" if _uni_live else
             ("乘方直播计划" if _is_live
              else ("乘方计划（商品 %s）" % product_id)))
    log("create_uni_live" if _uni_live else "create_cf", adv, short,
        "建%s %d 条" % (_what, len(items)),
        {"code": 0 if n_ok == len(items) else -1,
         "message": "成功 %d / 失败 %d" % (n_ok, len(items) - n_ok)},
        n_ok, len(items) - n_ok, who, plans=created)
    return res


def material_targets(adv, short=""):
    """挂素材用计划清单：商品计划 + 直播计划两路都拉，带 is_live 标记。

    v3.7.3：列表接口**必须带 marketing_goal**，不带报 40000；且商品/直播是
    两次独立请求（传 VIDEO_PROM_GOODS 只回商品，传 LIVE_PROM_GOODS 只回直播），
    不存在「不带 goal 就全给你」这回事 —— 实测不带 goal 直接 40000。
    只收正在投放的（ENABLE / DELIVERY_OK），停用的挂上去也是白挂。
    """
    out, errs = [], []
    for goal, is_live in (("VIDEO_PROM_GOODS", False), ("LIVE_PROM_GOODS", True)):
        page = 1
        while page <= 6:
            r = _retry(lambda: _api().get(P_LIST, {
                "advertiser_id": int(adv), "adlab_scene": "UNI_PROJECT",
                "marketing_goal": goal, "page": page, "page_size": 100}))
            if not _ok(r):
                errs.append("%s 第%d页 %s" % (goal, page,
                                              str(r.get("message") or "")[:60]))
                break
            d = r.get("data") or {}
            rows = d.get("ad_list") or []
            if not rows:
                break
            for x in rows:
                ai = x.get("ad_info") or x
                aid = str(ai.get("id") or "")
                if not aid:
                    continue
                out.append({
                    "ad_id": aid,
                    "name": ai.get("name") or aid,
                    "status": (ai.get("status") or ai.get("opt_status") or "").upper(),
                    "budget": float(ai.get("budget") or 0),
                    "roi2_goal": float(ai.get("roi2_goal") or 0),
                    "is_live": is_live,
                    "goal": goal,
                })
            if len(rows) < 100:
                break
            page += 1
            time.sleep(1.2)
    # 去重（两个 goal 理论上不重叠，但同名 id 出现过就保留直播标记那条）
    seen, uniq = set(), []
    for x in out:
        if x["ad_id"] in seen:
            continue
        seen.add(x["ad_id"])
        uniq.append(x)
    uniq.sort(key=lambda x: (x["is_live"], -x["budget"]))
    return {"ok": True, "list": uniq, "adv": adv, "short": short,
            "n_live": sum(1 for x in uniq if x["is_live"]),
            "n_goods": sum(1 for x in uniq if not x["is_live"]),
            "errors": errs}


def list_uni_plans(adv, short=""):
    """列出可升级为乘方的全域商品计划（转乘方页的勾选列表用）。

    只取 UNI_PROJECT（全域），排除已是乘方的；状态/ROI 从接口实时读。
    """
    out = []
    page = 1
    while page <= 5:
        r = _retry(lambda: _api().get(P_LIST, {
            "advertiser_id": int(adv), "adlab_scene": "UNI_PROJECT",
            "marketing_goal": "VIDEO_PROM_GOODS",
            "page": page, "page_size": 100}))
        if not _ok(r):
            break
        rows = (r.get("data") or {}).get("ad_list") or []
        if not rows:
            break
        for x in rows:
            ai = x.get("ad_info") or {}
            aid = str(ai.get("id") or "")
            if not aid:
                continue
            st = (ai.get("status") or "").upper()
            goal = float(ai.get("roi2_goal") or 0)
            # 已停用 / 无 ROI 目标的，标出原因但不排除（让用户知道为什么不能升）
            why = ""
            if st in ("DISABLE", "SYSTEM_DISABLE"):
                why = "已停用，平台不允许升级"
            elif not goal:
                why = "没有 ROI 目标"
            out.append({
                "ad_id": aid,
                "name": ai.get("name") or aid,
                "status": st,
                "roi2_goal": goal,
                "budget": float(ai.get("budget") or 0),
                "can": (not why),
                "why": why,
            })
        if len(rows) < 100:
            break
        page += 1
    out.sort(key=lambda x: (not x["can"], -x["budget"]))
    return {"ok": True, "list": out, "adv": adv, "short": short}


def check_to_cf(adv, short, ad_ids, roi_goal=None, who=""):
    """转乘方 · 体检（第一段）：看哪些计划能升级、哪些会被跳过，为什么。

    **升级不可逆**：会把全域计划改成乘方，且会终止该计划的小店随心推订单。
    所以先体检再预览，最后才执行，三段都不能省。

    ad_ids: [计划id 或 快照里的编号]
    roi_goal: 目标综合 ROI（不给就用计划现有的 roi2_goal）
    返回 {items:[...], ok_count, skip_count}
    """
    items = []
    # ① 拉计划现状
    #    列表接口只收录稳定计划，**新建的计划暂时查不到**（实测刚建的 ad_id 不在 list 里），
    #    所以列表只用来做「按末位编号匹配」，真正的状态用 ad/detail 逐条查。
    plans = {}
    try:
        for scene, enum in (("uni", "UNI_PROJECT"), ("cf", "OVERALL_PROJECT")):
            page = 1
            while page <= 5:
                r = _retry(lambda: _api().get(P_LIST, {
                    "advertiser_id": int(adv), "adlab_scene": enum,
                    "marketing_goal": "VIDEO_PROM_GOODS",
                    "page": page, "page_size": 100}))
                if not _ok(r):
                    break
                rows = (r.get("data") or {}).get("ad_list") or []
                if not rows:
                    break
                for x in rows:
                    ai = x.get("ad_info") or {}
                    key = str(ai.get("id") or "")
                    if not key:
                        continue
                    p = plans.setdefault(key, {})
                    p["name"] = ai.get("name") or key
                    p["scene"] = ai.get("adlab_scene") or scene
                    p["opt_status"] = ai.get("status") or ai.get("opt_status") or ""
                    p["roi2_goal"] = ai.get("roi2_goal") or 0
                if len(rows) < 100:
                    break
                page += 1
    except Exception as e:
        return {"ok": False, "error": "读计划列表失败：%s" % str(e)[:80], "items": []}
    if not plans:
        return {"ok": False, "error": "没读到任何计划", "items": []}

    # ② 逐条判断
    for raw in (ad_ids or []):
        aid = str(raw).strip()
        if not aid:
            continue
        # 支持传快照里的 6 位末位编号
        if not aid.isdigit() or len(aid) < 10:
            hit = None
            for k in plans:
                if k.endswith(aid):
                    hit = k
                    break
            aid = hit or aid
        p = dict(plans.get(aid) or {})
        # 列表查不到（新计划 / 乘方计划可能不在全域列表里）→ 用 ad/detail 逐条回读
        if not p:
            try:
                d = _retry(lambda: _api().get(P_DETAIL, {
                    "advertiser_id": int(adv), "ad_id": aid}))
                if _ok(d):
                    det = d.get("data") or {}
                    sc = det.get("adlab_scene")
                    p = {
                        "name": det.get("name") or aid,
                        # adlab_scene：数字 0=全域 1=乘方；列表里是字符串
                        "scene": "cf" if sc in (1, "1", "OVERALL_PROJECT") else "uni",
                        "opt_status": det.get("status") or det.get("opt_status") or "",
                        "roi2_goal": (det.get("delivery_setting") or {}).get("roi2_goal") or 0,
                    }
            except Exception:
                pass
        name = p.get("name") or aid
        scene = p.get("scene") or ""
        opt = (p.get("opt_status") or "").upper()
        goal = roi_goal or p.get("roi2_goal") or 0
        skip = ""
        if not aid.isdigit():
            skip = "计划编号找不到"
        elif not p:
            skip = "查不到这条计划（可能已删除或不属于本账户）"
        elif scene in ("cf", "OVERALL_PROJECT", "overall"):
            skip = "已经是乘方计划，不用转"
        elif opt in ("DISABLE", "SYSTEM_DISABLE"):
            skip = "计划已停用，平台不允许升级（先启用再转）"
        elif not goal:
            skip = "没有 ROI 目标，转不了（控成本计划才有 roi2_goal）"
        items.append({
            "ad_id": aid, "name": name, "scene": scene, "status": opt,
            "roi2_goal": goal, "can": (not skip), "skip_reason": skip,
        })
    ok = [x for x in items if x["can"]]
    sk = [x for x in items if not x["can"]]
    return {"ok": True, "items": items, "ok_count": len(ok), "skip_count": len(sk),
            "adv": adv, "short": short}


def to_cf(adv, short, ad_id_list, who=""):
    """转乘方 · 执行（第三段）：真调接口。

    ad_id_list: [{ad_id, roi2_goal}]，来自体检+预览确认后的清单。
    返回 {ok, results:[{ad_id, flag, code, msg}]}
    """
    if not ad_id_list:
        return {"ok": False, "error": "没有要升级的计划"}
    payload = {
        "advertiser_id": int(adv),
        "ad_id_list": [{"ad_id": int(x["ad_id"]), "roi2_goal": float(x["roi2_goal"])}
                       for x in ad_id_list],
    }
    r = _retry(lambda: _api().post(P_TO_CF, payload))
    if not _ok(r):
        return {"ok": False, "error": str(r.get("message") or r.get("code"))[:120],
                "code": r.get("code"), "results": []}
    results = []
    for u in ((r.get("data") or {}).get("upgrade_msg") or []):
        err = u.get("error") or {}
        results.append({
            "ad_id": str(u.get("ad_id") or ""),
            "flag": bool(u.get("flag")),
            "code": err.get("error_code"),
            "msg": err.get("error_message") or ("" if u.get("flag") else "升级失败"),
        })
    n_ok = sum(1 for x in results if x["flag"])
    log("to_cf", adv, short, "全域转乘方 %d 条" % len(ad_id_list),
        {"code": 0 if n_ok == len(ad_id_list) else -1,
         "message": "成功 %d / 失败 %d" % (n_ok, len(ad_id_list) - n_ok)},
        n_ok, len(ad_id_list) - n_ok, who)
    return {"ok": True, "results": results, "n_ok": n_ok, "n_fail": len(ad_id_list) - n_ok}


# ---------------- 批量调计划 ----------------
def roi_now(adv, ad_id):
    """实时回读计划当前 ROI 目标。

    快照里的 roi 可能是建计划时写下的，之后被人在后台改过；
    涨跌幅模式必须基于真实现值，否则会改错。返回 (值, 错误)。
    """
    try:
        r = _api().get(P_DETAIL, {"advertiser_id": int(adv), "ad_id": int(ad_id)})
    except Exception as e:
        return None, str(e)[:80]
    if r.get("code") != 0:
        return None, str(r.get("message") or "")[:80]
    ds = (r.get("data") or {}).get("delivery_setting") or {}
    try:
        return round(float(ds.get("roi2_goal")), 2), ""
    except Exception:
        return None, "该计划不是控成本出价，没有 ROI 目标"


def roi_target(cur, mode, value):
    """mode: abs=绝对值 / pct=涨跌幅百分比 / delta=加减绝对值"""
    if mode == "pct":
        t = float(cur) * (1 + float(value) / 100.0)
    elif mode == "delta":
        t = float(cur) + float(value)
    else:
        t = float(value)
    return round(t, 2)


def adjust_roi(adv, short, ad_ids, mode, value, who=""):
    """改支付 ROI 目标（控成本计划）。先回读现值 → 算目标 → 写 → 再回读。"""
    ad_ids = [int(x) for x in ad_ids]
    if not ad_ids:
        return {"ok": False, "msg": "没有选中计划", "plan": []}
    if len(ad_ids) > ROI_MAX_BATCH:
        # v3.7.13：官方单次最多 10 条；旧的「静默截断只改前 10 条」会让用户误以为全改了
        return {"ok": False, "msg": "一次最多 %d 条，请分批操作" % ROI_MAX_BATCH, "plan": []}

    plan, ok_rows = [], []
    nm = _name_map(adv)
    for a in ad_ids:
        cur, err = roi_now(adv, a)
        row = {"ad_id": a, "name": nm.get(str(a)) or "", "cur": cur, "err": err,
               "target": None, "status": ""}
        if cur is not None:
            row["target"] = roi_target(cur, mode, value)
            if not (ROI_MIN <= row["target"] <= ROI_MAX):
                row["err"] = "目标 %.2f 超出允许范围（%.1f~%.0f）" % (row["target"], ROI_MIN, ROI_MAX)
            else:
                ok_rows.append(row)
        plan.append(row)
        time.sleep(0.15)

    if not ok_rows:
        return {"ok": False, "msg": "没有可改的计划", "plan": plan}

    status, code, message = {}, None, ""
    for i in range(0, len(ok_rows), ROI_MAX_BATCH):
        chunk = ok_rows[i:i + ROI_MAX_BATCH]
        payload = {"advertiser_id": int(adv), "update_roi2_infos": [
            {"ad_id": int(p["ad_id"]), "roi2_goal": float(p["target"])} for p in chunk]}
        r = _post(P_ROI, payload)
        code, message = r.get("code"), str(r.get("message") or "")[:160]
        for x in ((r.get("data") or {}).get("results") or []):
            try:
                status[int(x.get("ad_id"))] = str(x.get("status") or "")
            except Exception:
                pass
        time.sleep(0.6)

    # 回读校验：接口说 SUCCESS 也要自己看一遍
    for p in plan:
        if p["err"]:
            p["status"] = p["status"] or "SKIP"
            continue
        time.sleep(0.15)
        v, _ = roi_now(adv, p["ad_id"])
        p["after"] = v
        p["verified"] = (v is not None and abs(float(v) - float(p["target"])) < 1e-6)
        p["status"] = status.get(int(p["ad_id"]), p["status"] or "")

    done = sum(1 for p in plan if p.get("verified"))
    if mode == "pct":
        desc = "ROI 变动 %+.1f%% · %d 条" % (float(value), len(plan))
    elif mode == "delta":
        desc = "ROI 变动 %+.2f · %d 条" % (float(value), len(plan))
    else:
        desc = "ROI 改为 %.2f · %d 条" % (float(value), len(plan))
    names = _name_list(adv, [p["ad_id"] for p in plan])
    log("roi", adv, short, desc,
        {"code": code, "message": message}, done, len(plan) - done, who, plans=names)
    _write_snap_roi(adv, plan)
    return {"ok": done > 0, "code": code, "msg": message, "done": done,
            "plan": plan, "desc": desc}


def _write_snap_roi(adv, plan):
    """把改成功的 ROI 写回快照，列表/后续涨跌幅才算得准"""
    p = os.path.join(SNAP_DIR, "plans_%d.json" % adv)
    try:
        d = json.load(open(p, encoding="utf-8"))
    except Exception:
        return False
    n = 0
    for x in plan:
        k = str(x["ad_id"])
        if x.get("verified") and k in d:
            d[k]["roi"] = x["target"]
            n += 1
    if not n:
        return False
    try:
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)
        os.replace(tmp, p)
        return True
    except Exception:
        return False


def _adjust_failures(action, r, ids):
    """解析一批调价应答，返回 {ad_id: 失败原因}；不在结果里的计划视为成功或按旧字段判断。

    官方 results[]（2026-11 文档核对）：
      status/update: {ad_id, flag(bool), error:{error_code,error_message}}
      budget/update: {ad_id, status(SUCCESS/FAILED), error_message}
    旧的 fail_ad_ids / failed_ad_ids 官方没有（实测恒空），只在 results 为空时回退。
    """
    if not _ok(r):
        # 请求级失败（如重试后仍 40100）：这一批全部算失败，别让失败数恒 0
        why = str(r.get("message") or ("code %s" % r.get("code")))[:120]
        return {a: why for a in ids}
    data = r.get("data") or {}
    if isinstance(data, list):
        data = data[0] if data else {}
    results = data.get("results") or []
    if results:
        failed, seen = {}, set()
        for x in results:
            try:
                aid = int(x.get("ad_id"))
            except (TypeError, ValueError):
                continue
            seen.add(aid)
            if action == "budget":
                st = str(x.get("status") or "").upper()
                if st == "SUCCESS":
                    continue
                failed[aid] = str(x.get("error_message") or ("状态 %s" % (st or "空")))[:120]
            else:
                if x.get("flag") is True:
                    continue
                err = x.get("error")
                if isinstance(err, dict):
                    reason = err.get("error_message") or err.get("error_code")
                else:
                    reason = err
                failed[aid] = str(reason or "更新失败")[:120]
        # results 有返回但漏掉的计划：宁可报失败，也不悄悄算成功
        for a in ids:
            if a not in seen:
                failed[a] = "接口未返回处理结果"
        return failed
    # 回退：官方已无此字段，兼容老版本/代理层
    for key in ("fail_ad_ids", "failed_ad_ids"):
        raw = data.get(key) or []
        if raw:
            out = {}
            for v in raw:
                try:
                    out[int(v)] = "更新失败"
                except (TypeError, ValueError):
                    continue
            return out
    return {}


def adjust(adv, short, ad_ids, action, budget=None, who=""):
    ad_ids = [int(x) for x in ad_ids]
    if not ad_ids:
        return {"ok": False, "msg": "没有选中计划"}
    if len(ad_ids) > 50:
        return {"ok": False, "msg": "一次最多 50 条"}
    if action == "budget":
        if not budget or int(budget) <= 0:
            return {"ok": False, "msg": "预算不合法"}
        desc = "改预算为 %s 元 · %d 条" % (budget, len(ad_ids))
        path = P_BUDGET
    elif action in ("pause", "enable", "disable"):
        action = "pause" if action in ("pause", "disable") else "enable"
        desc = ("暂停" if action == "pause" else "开启") + " %d 条" % len(ad_ids)
        path = P_STATUS
    else:
        return {"ok": False, "msg": "未知操作"}

    # 官方单次最多 10 条：预算与状态都按 ≤10 分片，逐批合并结果
    failed, msgs, code = {}, [], 0
    n = len(ad_ids)
    for i in range(0, n, ADJUST_MAX_BATCH):
        chunk = ad_ids[i:i + ADJUST_MAX_BATCH]
        if action == "budget":
            payload = {"advertiser_id": adv,
                       "update_budget_infos": [{"ad_id": a, "budget": round(float(budget), 2)}
                                               for a in chunk]}
        else:
            payload = {"advertiser_id": adv, "ad_ids": chunk,
                       "opt_status": "DISABLE" if action == "pause" else "ENABLE"}
        r = _post(path, payload)
        if not _ok(r) and not code:
            code = r.get("code")
        m = str(r.get("message") or "")[:120]
        if m and m not in msgs:
            msgs.append(m)
        failed.update(_adjust_failures(action, r, chunk))
        if i + ADJUST_MAX_BATCH < n:
            time.sleep(ADJUST_BATCH_SLEEP)

    failed_ids = [a for a in ad_ids if a in failed]
    detail = [{"ad_id": a, "reason": failed[a]} for a in failed_ids]
    done = n - len(failed_ids)
    ok = code == 0 and not failed_ids
    if failed_ids:
        msg = "成功 %d 条，失败 %d 条：%s" % (done, len(failed_ids), failed[failed_ids[0]][:60])
    else:
        msg = msgs[0] if msgs else ""
    names = _name_list(adv, ad_ids)
    log("adjust", adv, short, desc,
        {"code": code, "message": msg}, done, len(failed_ids), who, plans=names)
    return {
        "ok": ok, "code": code, "msg": msg[:160],
        "done": done, "failed": failed_ids, "desc": desc,
        "failed_detail": detail,
    }


# ══════════════════════════════════════════════════════════════════════
# v3.7.0 直播调控：一键起量 / 素材追投 / 一键控量
#
# 对应千川后台「直播乘方」计划行上的「一键调速 / 素材·人群追投 / 搜索抢首屏」。
# 三类任务共用一个入口 `/uni_promotion/ad/control_task/create`，靠 scene 区分：
#   SMART_BOOST           一键起量（加预算跑量，可选探索目标）
#   MATERIAL_ADD_BUDGET   素材追投（指定素材 / 直播间画面 + 预算 + 时长 + ROI 目标）
#
# ⚠️ 这是**花钱**动作，和改预算同一级别：必须主账号/有 adjust 权限 + 二次确认。
# ⚠️ 调控任务不能凭空建：母计划必须是**乘方(OVERALL)控成本计划**，且母计划在投。
# ══════════════════════════════════════════════════════════════════════
P_CT_CREATE = "/open_api/v1.0/qianchuan/uni_promotion/ad/control_task/create/"
P_CT_LIST = "/open_api/v1.0/qianchuan/uni_promotion/ad/control_task/list/"
P_CT_UPDATE = "/open_api/v1.0/qianchuan/uni_promotion/ad/control_task/update/"
P_CT_STATUS = "/open_api/v1.0/qianchuan/uni_promotion/ad/control_task/status/update/"
P_CT_BUDGET = "/open_api/v1.0/qianchuan/uni_promotion/ad/control_task/budget/update/"
P_CT_DUR = "/open_api/v1.0/qianchuan/uni_promotion/ad/control_task/duration/update/"
P_SC_CREATE = "/open_api/v1.0/qianchuan/uni_promotion/ad/control_task/smart_control/create/"
P_SC_STATUS = "/open_api/v1.0/qianchuan/uni_promotion/ad/control_task/smart_control/status/update/"

CT_SCENE = {"SMART_BOOST": "一键起量", "MATERIAL_ADD_BUDGET": "素材追投"}
# v3.7.3：调控列表补齐千川后台「调控」页同款 12 列。
# 之前只有消耗/成交/订单/ROI，实测后台还有展示次数、点击次数、点击率、转化率，
# 这四个字段接口本来就支持（CT_FIELDS 里加上就行），只是代码没取。
CT_FIELDS = ["stat_cost_for_roi2_assist", "total_pay_order_gmv_for_roi2_assist",
             "total_pay_order_count_for_roi2_assist",
             "total_prepay_and_pay_order_roi2_assist",
             "show_cnt_for_roi2_assist", "click_cnt_for_roi2_assist",
             "ctr_for_roi2_assist", "convert_rate_for_roi2_assist"]


CT_STATUS_TXT = {
    "PROCESSING": "调控中", "FROZEN": "调控结束",
    "OFFLINE_TIME": "到达投放时间", "OFFLINE_BUDGET": "预算已花完",
    "OFFLINE_BALANCE": "余额不足", "DISABLE": "手动关停",
    "ROI2_DISABLE": "全域已暂停", "DELETED": "已删除",
    # 实测（v3.7.3）直播调控特有：直播间没开播，调控任务挂着不跑
    "LIVE_ROOM_OFF": "直播间断开",
    "PAUSED": "已暂停", "AUDIT": "审核中", "REJECT": "审核不通过",
}
# 探索目标：后台「起量探索目标」列
CT_ACTION_TXT = {
    "AD_CONVERT_TYPE_LIVE_SUCCESSORDER_PAY": "直播间成交",
    "AD_CONVERT_TYPE_LIVE_PAY_ROI": "支付ROI",
    "AD_CONVERT_TYPE_LIVE_PURE_PAY_ROI": "净成交支付ROI",
    "AD_CONVERT_TYPE_LIVE_HEAT": "直播间人气",
}
CT_BID_TXT = {"SMART_BID_CONSERVATIVE": "放量投放", "SMART_BID_CUSTOM": "控成本投放"}


CT_PAGE_SIZE = 100      # v3.7.7 官方允许 page_size 10/20/50/100，取满一页
CT_MAX_PAGES = 10       # 保险丝：单计划单 scene 最多翻 10 页（1000 条）


# ══════════════════════════════════════════════════════════════════════
# v3.7.9 直播调控语义层（P0 用户报障：功能不全 / UI 建了后台没有）
#
# 前端「新建调控任务」表单是语义值（放量/控成本、综合营销ROI、定向人群…），
# 官方 create 只认枚举字段。映射全部以官方快照 doc_id=LONG_ID 为准，
# 不猜字段名：
#   mode 放量/控成本            -> smart_bid_type SMART_BID_CONSERVATIVE/CUSTOM
#   scene 一键起量/素材追投      -> SMART_BOOST / MATERIAL_ADD_BUDGET
#   daily_budget/total_budget   -> budget（官方只有一个调控预算字段）
#   optimize_goal 支付ROI/综合营销ROI（前端语义）
#                                 -> external_action=LIVE_SUCCESSORDER_PAY
#                                    + deep_external_action=LIVE_PAY_ROI + roi2_goal
#     注意：官方没有叫「综合营销ROI」的字段名，它是千川后台的展示口径，
#     落库靠 deep_external_action=LIVE_PAY_ROI；净成交ROI 落 LIVE_PURE_PAY_ROI
#     （需白名单 assist_pure_roi_allcut）。
#   optimize_goal 直播间成交/购买 -> external_action=LIVE_SUCCESSORDER_PAY（+ bid）
#   optimize_goal 直播间人气      -> external_action=LIVE_HEAT（仅一键起量）
#   target_audience             -> audience{gender,age,city,location_type,
#                                  district,district_type,aweme_fan_accounts…}
#   material_type 直播间画面      -> material_type=LIVE_ROOM + room_material_id
# 平台确实没有的（新客、排除抖音号粉丝、ROI/出价/定向/名称的二次修改接口）
# 一律 ok:false + code，不静默丢参数。
# ══════════════════════════════════════════════════════════════════════
CT_MODE = {
    "放量": "SMART_BID_CONSERVATIVE", "放量追投": "SMART_BID_CONSERVATIVE",
    "SMART_BID_CONSERVATIVE": "SMART_BID_CONSERVATIVE",
    "CONSERVATIVE": "SMART_BID_CONSERVATIVE",
    "控成本": "SMART_BID_CUSTOM", "控成本追投": "SMART_BID_CUSTOM",
    "SMART_BID_CUSTOM": "SMART_BID_CUSTOM", "CUSTOM": "SMART_BID_CUSTOM",
}
CT_SCENE_ALIAS = {
    "一键起量": "SMART_BOOST", "起量": "SMART_BOOST", "SMART_BOOST": "SMART_BOOST",
    "素材追投": "MATERIAL_ADD_BUDGET", "追投": "MATERIAL_ADD_BUDGET",
    "MATERIAL_ADD_BUDGET": "MATERIAL_ADD_BUDGET",
    # 一键控量不是 scene，走 smart_control/create（doc_id=LONG_ID）
    "一键控量": "SMART_CONTROL", "控量": "SMART_CONTROL",
    "SMART_CONTROL": "SMART_CONTROL",
}
CT_MATERIAL_TYPE = {
    "video": "VIDEO", "VIDEO": "VIDEO", "视频": "VIDEO", "视频素材": "VIDEO",
    "live_room": "LIVE_ROOM", "LIVE_ROOM": "LIVE_ROOM", "直播间画面": "LIVE_ROOM",
    "直播画面": "LIVE_ROOM", "room": "LIVE_ROOM",
}
CT_STATUS_OPT = {
    "暂停": "PAUSE", "PAUSE": "PAUSE", "pause": "PAUSE",
    "开启": "ENABLE", "恢复": "ENABLE", "ENABLE": "ENABLE", "enable": "ENABLE",
    "关停": "DISABLE", "结束": "DISABLE", "手动结束": "DISABLE",
    "DISABLE": "DISABLE", "disable": "DISABLE",
    "删除": "DELETE", "DELETE": "DELETE", "delete": "DELETE",
}
# 年龄语义 -> 官方枚举（doc_id=LONG_ID audience.age）
CT_AGE = {}
for _age_enum, _age_labels in (
        ("AGE_BETWEEN_18_23", ("18-23", "18~23", "18-23岁", "18~23岁")),
        ("AGE_BETWEEN_24_30", ("24-30", "24~30", "24-30岁", "24~30岁")),
        ("AGE_BETWEEN_31_40", ("31-40", "31~40", "31-40岁", "31~40岁")),
        ("AGE_BETWEEN_41_49", ("41-49", "41~49", "41-49岁", "41~49岁")),
        ("AGE_ABOVE_50", ("50+", "50岁以上", "50+岁", "大于50")),
):
    CT_AGE[_age_enum] = _age_enum
    for _lb in _age_labels:
        CT_AGE[_lb] = _age_enum
# 性别语义 -> 官方枚举（1 男 / 2 女 是千川后台老口径，一并兼容）
CT_SEX = {
    "男": "GENDER_MALE", "男性": "GENDER_MALE", "male": "GENDER_MALE",
    "M": "GENDER_MALE", "GENDER_MALE": "GENDER_MALE", 1: "GENDER_MALE",
    "女": "GENDER_FEMALE", "女性": "GENDER_FEMALE", "female": "GENDER_FEMALE",
    "F": "GENDER_FEMALE", "GENDER_FEMALE": "GENDER_FEMALE", 2: "GENDER_FEMALE",
    "不限": "NONE", "全部": "NONE", "all": "NONE", "none": "NONE",
    "": "NONE", "NONE": "NONE", 0: "NONE",
}


def _ct_bool(v):
    """语义布尔：1/true/yes/是/排除 都算 True。"""
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    return str(v or "").strip().lower() in ("1", "true", "yes", "y", "on", "是", "排除")


def _ct_ids(v):
    """把 [123, "456"] / "123,456" 统一成去重保序的 int 列表。"""
    if v is None or v == "":
        return []
    if not isinstance(v, (list, tuple, set)):
        v = re.split(r"[,，\s]+", str(v))
    out = []
    for x in v:
        s = str(x).strip()
        if s.isdigit() and int(s) not in out:
            out.append(int(s))
    return out


def _ct_audience(src):
    """语义定向 -> 官方 audience。

    返回 (aud, code, msg)，code 非空即参数不合法（调用方直接原样返回）。
    官方 audience 只挂在「素材追投-控成本追投」下（doc_id=LONG_ID），
    平台没有「新客」「排除抖音号粉丝」字段 → 明确报错，不静默丢。
    """
    if src is None or src == "" or src == {}:
        return {}, "", ""
    if not isinstance(src, dict):
        return {}, "BAD_AUDIENCE", "定向人群格式不对（应为对象）"
    if _ct_bool(src.get("new_customer")):
        return {}, "PLATFORM_NOT_SUPPORTED", "平台调控任务定向暂不支持「新客」"
    if _ct_bool(src.get("exclude_fans")):
        return {}, "PLATFORM_NOT_SUPPORTED", "平台调控任务定向暂不支持「排除抖音号粉丝」"
    aud = {}
    sex = src.get("sex", src.get("gender", None))
    if sex not in (None, ""):
        key = sex if not isinstance(sex, str) else sex.strip()
        if key not in CT_SEX:
            return {}, "BAD_AUDIENCE", "不支持的性别：%s" % sex
        if CT_SEX[key] != "NONE":
            aud["gender"] = CT_SEX[key]
    ages = src.get("age")
    if ages:
        if not isinstance(ages, (list, tuple, set)):
            ages = [ages]
        got = []
        for a in ages:
            key = str(a).strip()
            if key not in CT_AGE:
                return {}, "BAD_AUDIENCE", "不支持的年龄：%s" % a
            if CT_AGE[key] not in got:
                got.append(CT_AGE[key])
        if got:
            aud["age"] = got
    reg = src.get("region")
    if reg:
        if isinstance(reg, dict):
            cities = _ct_ids(reg.get("cities") or reg.get("city") or [])
            district = str(reg.get("district") or "").upper()
            loc = str(reg.get("location_type") or "ALL").upper()
            excl = _ct_bool(reg.get("exclude") if "exclude" in reg
                            else reg.get("district_type"))
        else:
            cities = _ct_ids(reg)
            district, loc, excl = "", "ALL", False
        if cities:
            aud["city"] = cities
            aud["district"] = district if district in ("CITY", "COUNTY") else "CITY"
            if loc in ("ALL", "CURRENT", "HOME", "TRAVEL"):
                aud["location_type"] = loc
            aud["district_type"] = bool(excl)
    authors = _ct_ids(src.get("aweme_authors") or src.get("aweme_fan_accounts"))
    if authors:
        aud["aweme_fan_accounts"] = authors
    # v3.7.9：前端按官方字段平铺传（city/district/district_type/location_type
    # 直接在 audience 顶层，不在 region 里）——也要能映射，别把地域默默丢掉。
    if ("city" in src or "district" in src or "district_type" in src) and "city" not in aud:
        cities = _ct_ids(src.get("city"))
        if cities:
            district = str(src.get("district") or "").upper()
            aud["city"] = cities
            aud["district"] = district if district in ("CITY", "COUNTY", "NONE") else "CITY"
            loc = str(src.get("location_type") or "ALL").upper()
            if loc in ("ALL", "CURRENT", "HOME", "TRAVEL"):
                aud["location_type"] = loc
            aud["district_type"] = bool(_ct_bool(src.get("district_type")))
    # 官方原始字段透传（行为/品类/达人），方便高级调用方直接用官方枚举
    for k in ("aweme_fan_behaviors", "aweme_fan_behaviors_days",
              "aweme_fan_categories", "location_type"):
        v = src.get(k)
        if v and k not in aud:
            aud[k] = list(v) if isinstance(v, (list, tuple)) else v
    raw = src.get("audience")
    if isinstance(raw, dict):
        aud.update({k: v for k, v in raw.items()
                    if v not in (None, "", [], {})})
    if not aud:
        return {}, "BAD_AUDIENCE", "定向人群为空（选了定向但没给地域/性别/年龄/达人）"
    return aud, "", ""


def _ct_materials(ml):
    """官方 material_list[] -> 台账缩略图/详情用的素材项。

    官方原字段：material_id / aweme_item_id / video_duration / title /
    cover_image{image_url,width,height,id}（doc_id=LONG_ID）。
    前端 <img> 直接用 cover_url，保留 cover 兼容旧前端。
    """
    out = []
    for m in (ml or []):
        if not isinstance(m, dict):
            continue
        cover = m.get("cover_image") or {}
        url = (cover.get("image_url") or m.get("cover_url")
               or m.get("cover") or "")
        out.append({
            "material_id": str(m.get("material_id") or m.get("id") or ""),
            "aweme_item_id": str(m.get("aweme_item_id") or m.get("item_id") or ""),
            "title": m.get("title") or "",
            "duration": _f(m.get("video_duration")),
            "cover_url": url,
            "cover": url,
            "width": cover.get("width") or 0,
            "height": cover.get("height") or 0,
        })
    return out


def _plan_is_product(adv, ad_id):
    """ad_id 是否在本地商品计划快照里（plans_<adv>.json）。

    官方 control_task/list 的 marketing_goal 必填（商品全域 VIDEO_PROM_GOODS /
    直播全域 LIVE_PROM_GOODS），但 /api/room/tasks 这条老路由没有 marketing_goal
    参数。快照里只有商品计划、直播计划由 /api/live 单独取，所以「ad_id 在商品
    快照里 → 商品」这个判定对两种调用方都成立，且不用多调一次接口。
    快照缺失时返回 False（保持旧行为，直播口径）。
    """
    try:
        p = os.path.join(SNAP_DIR, "plans_%d.json" % int(adv))
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        return str(ad_id) in d
    except Exception:
        return False


def ct_list(adv, ad_id, scene, start, end, short="", marketing_goal=None,
            keyword=None, max_pages=None):
    """某条计划下的调控任务（当前在跑的追投/起量）。只读。

    v3.7.9：补 filtering.search_keyword（官方支持按任务id/名称搜索，
      doc_id=LONG_ID），详情接口靠它单条精确查；列表默认不带
      filtering，行为不变。另把 material_list / room_info / audience /
      external_action_name / deep_external_action_name / create_time / bid
      解析出来（台账缩略图、任务详情要用）。官方**应答没有 external_action
      字段**，只有 external_action_name/deep_external_action_name 中文名，
      所以标签优先用中文名，代码枚举仅作兼容。

    v3.7.3：补齐后台「调控」页那 12 列（展示/点击/点击率/转化率），
    并把状态、探索目标、追投方式翻成中文 —— 原来直出 PROCESSING / FROZEN
    这类英文和原始枚举，用户看不懂还以为没数据。

    v3.7.8：加 marketing_goal 参数，支持**推商品**计划（VIDEO_PROM_GOODS）。
      v3.7.6 之前写死 LIVE_PROM_GOODS，推商品计划查台账会报参数错 / 查空；
      这里不传时按本地 plans_<adv>.json 是否含该 ad_id 自动判定（商品快照只有
      商品计划，直播计划不在里面），直播调用方行为不变。

    v3.7.7 修「今天新建的调控任务台账里看不到」（用户 2026-12-06 15:5x 报障）：
      官方 control_task/list 的 order_type 默认 **ASC**、order_field 默认
      create_time（快照 doc_id=LONG_ID），而旧代码只取 page=1、
      page_size=50 —— 手里永远是**最老的 50 条**。某计划某 scene 累计调控
      任务一旦超过 50 条，今天新建的任务就永远翻不到，正好是用户看到的
      「新任务不在、老任务全在」形态。现在显式 order_type=DESC +
      order_field=create_time，并逐页取全（按 task_id 去重），最新任务
      一定在结果里。
      另外：翻页途中某页失败不再静默当成「没有任务」——保留已取到的部分
      并给 warn；首页就失败则返回 ok=False + ts/fetched_at，前端能提示，
      而不是整段台账凭空少一块。
    """
    # 官方 list 的 marketing_goal 必填：VIDEO_PROM_GOODS 商品全域 /
    # LIVE_PROM_GOODS 直播全域。旧调用方不传就按本地计划快照自动判定。
    goal = str(marketing_goal or "").upper().strip()
    if goal not in ("VIDEO_PROM_GOODS", "LIVE_PROM_GOODS"):
        goal = ("VIDEO_PROM_GOODS" if _plan_is_product(adv, ad_id)
                else "LIVE_PROM_GOODS")
    fetched_at = time.strftime("%Y-%m-%d %H:%M:%S")
    ts = int(time.time())
    tasks, seen = [], set()
    total, page, warn = 0, 1, ""
    # v3.7.9：关键字过滤（官方 filtering.search_keyword，按 任务id/名称 检索），
    # 详情接口靠它单条精确查询（官方没有单独 detail 接口）。
    kw = str(keyword or "").strip()
    filtering = {"search_keyword": kw} if kw else None
    # 详情接口单条查询通常 1 页就够，省一次往返（不传则保持翻全）。
    maxp = CT_MAX_PAGES
    if max_pages is not None:
        try:
            maxp = max(1, min(int(max_pages), CT_MAX_PAGES))
        except (TypeError, ValueError):
            maxp = CT_MAX_PAGES
    while page <= maxp:
        req = {
            "advertiser_id": int(adv), "ad_id": int(ad_id),
            "marketing_goal": goal, "scene": scene,
            "start_time": start, "end_time": end,
            "fields": json.dumps(CT_FIELDS),
            "page": page, "page_size": CT_PAGE_SIZE,
            # v3.7.7：接口默认按 create_time 升序，只取第 1 页 = 最老的 N 条，
            # 最新建的任务永远取不到；必须显式倒序 + 翻页取全。
            "order_type": "DESC", "order_field": "create_time",
        }
        if filtering:
            req["filtering"] = json.dumps(filtering)
        r = _retry(lambda: _api().get(P_CT_LIST, req))
        if not _ok(r):
            if not tasks:
                return {"ok": False, "code": r.get("code"),
                        "msg": str(r.get("message") or "")[:160], "tasks": [],
                        "ts": ts, "fetched_at": fetched_at}
            warn = "第%d页拉取失败（%s），仅显示已取到的 %d 条" % (
                page, str(r.get("message") or "")[:80], len(tasks))
            break
        d = r.get("data") or {}
        pi = d.get("page_info") or {}
        try:
            total = max(total, int(pi.get("total_number") or 0))
        except (TypeError, ValueError):
            pass
        batch = d.get("task_list") or []
        for t in batch:
            tid = str(t.get("task_id") or t.get("id") or "")
            if tid and tid in seen:
                continue
            if tid:
                seen.add(tid)
            m = t.get("metrics") or {}
            st = str(t.get("task_status") or t.get("status") or "")
            act = str(t.get("external_action") or "")
            act_name = str(t.get("external_action_name") or "")
            deep_name = str(t.get("deep_external_action_name") or "")
            sbt = str(t.get("smart_bid_type") or "")
            mats = _ct_materials(t.get("material_list"))
            # 转化率同全域口径：接口已返百分数，别再 ×100
            cvr = _f(m.get("convert_rate_for_roi2_assist"))
            if 0 < cvr <= 1:
                cvr = cvr * 100
            action_label = (deep_name or act_name or
                            (CT_ACTION_TXT.get(act, "—") if act else "—"))
            tasks.append({
                "task_id": tid,
                "name": t.get("name") or "",
                # v3.7.9：前端历史字段名是 task_name/created_at，官方是 name/create_time，
                # 双别名一起返回，避免联调时字段对不上（旧字段全保留）。
                "task_name": t.get("name") or "",
                "scene": scene,
                "scene_label": CT_SCENE.get(scene, scene),
                "status": st,
                # 官方字段名叫 task_status（doc_id=LONG_ID），
                # 前端两套命名都可能用，双别名返回避免联调时字段对不上。
                "task_status": st,
                "status_label": CT_STATUS_TXT.get(st, st or "—"),
                "budget": t.get("budget") or 0,
                "roi2_goal": t.get("roi2_goal") or 0,
                # ⚠️ 查询返回的 duration 单位**不是小时**：实测 87672.0，而建任务时
                #    duration 传的是小时（0.5~24）。这是秒数（87672s ≈ 24.4h），
                #    直接当小时显示会变成「87672h」。除以 3600 换回小时再给前端。
                "duration": round(_f(t.get("duration")) / 3600.0, 1)
                            if _f(t.get("duration")) > 48 else _f(t.get("duration")),
                "start": t.get("create_time") or t.get("start_time") or "",
                "create_time": t.get("create_time") or "",
                # 前端兼容别名（老 UI 用 created_at/createdAt）
                "created_at": t.get("create_time") or "",
                "createdAt": t.get("create_time") or "",
                "end": t.get("end_time") or "",
                "bid": _f(t.get("bid")),
                "external_action_name": act_name,
                "deep_external_action_name": deep_name,
                # 官方应答没有 external_action 字段，只有中文名：
                # 标签优先用中文名，代码枚举仅兼容老 mock/历史数据。
                "action": act,
                "external_action": act,
                "action_label": action_label,
                "external_action_label": action_label,
                "material_list": mats,
                "material_count": len(mats),
                "material_ids": [m.get("material_id") for m in mats],
                # 直播素材追投的「直播间画面」素材（create 的 room_material_id）
                "room_info": t.get("room_info") or {},
                # 官方返回的定向条件（详情页/编辑回填要用）
                "audience": t.get("audience") or {},
                "smart_bid_type": sbt,
                # 推商品没有放量/控成本追投方式（smart_bid_type 是直播专属），
                # 「方式」列直接显示工具名，避免后台台账整列「—」。
                "bid_label": (CT_SCENE.get(scene, scene) if goal == "VIDEO_PROM_GOODS"
                              else (CT_BID_TXT.get(sbt, "—") if sbt else "—")),
                "cost": _f(m.get("stat_cost_for_roi2_assist")),
                "gmv": _f(m.get("total_pay_order_gmv_for_roi2_assist")),
                "orders": int(_f(m.get("total_pay_order_count_for_roi2_assist"))),
                "roi": round(_f(m.get("total_prepay_and_pay_order_roi2_assist")), 2),
                "show": int(_f(m.get("show_cnt_for_roi2_assist"))),
                "click": int(_f(m.get("click_cnt_for_roi2_assist"))),
                "ctr": round(_f(m.get("ctr_for_roi2_assist")), 2),
                "cvr": round(cvr, 2),
            })
        try:
            total_page = int(pi.get("total_page") or 0)
        except (TypeError, ValueError):
            total_page = 0
        # 最后一页（或接口没给 total_page 但本页不满）就收工
        if len(batch) < CT_PAGE_SIZE or (total_page and page >= total_page):
            break
        page += 1
    # 台账顺序：在跑的在前，再按新建时间倒序（今天新建的在最上面），同时间按消耗
    tasks.sort(key=lambda x: x.get("create_time") or "", reverse=True)
    tasks.sort(key=lambda x: 0 if x["status"] == "PROCESSING" else 1)
    out = {"ok": True, "marketing_goal": goal, "tasks": tasks,
           "count": total or len(tasks), "ts": ts, "fetched_at": fetched_at}
    if warn:
        out["warn"] = warn
    return out


def _f(v):
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _ct_num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _ct_fail(code, msg, **extra):
    out = {"ok": False, "code": code, "msg": msg}
    out.update(extra)
    return out


def control_smart_control(adv, short, ad_id, budget=None, parent_budget=None,
                          who="", total_budget=None, daily_budget=None):
    """一键控量（官方 smart_control/create，doc_id=LONG_ID）。

    注意它**不是 scene**：body 只有 advertiser_id/ad_id/budget；应答只有
    request_id、不返回 task_id，停止走 smart_control/status/update
    （doc_id=LONG_ID）。官方限制：只对直播全域计划可用。
    """
    aid = str(ad_id or "").strip()
    if not aid.isdigit():
        return _ct_fail("BAD_PARAM", "一键控量缺少 ad_id")
    b = total_budget if total_budget not in (None, "") else (
        daily_budget if daily_budget not in (None, "") else budget)
    b = _ct_num(b)
    if b is None or b <= 0:
        return _ct_fail("BAD_PARAM", "一键控量预算必须大于 0")
    pb = _plan_budget(adv, ad_id) or (_ct_num(parent_budget) or 0)
    if pb and b > pb + 0.005:
        return _ct_fail("PARENT_BUDGET",
                        "调控预算 %.2f 元超过母计划预算 %.2f 元" % (b, pb))
    payload = {"advertiser_id": int(adv), "ad_id": int(aid),
               "budget": round(b, 2)}
    r = _post(P_SC_CREATE, payload)
    ok = _ok(r)
    log("live_control", adv, short, "一键控量 · 预算 %.2f 元" % b,
        {"code": r.get("code"), "message": str(r.get("message") or "")},
        1 if ok else 0, 0 if ok else 1, who, plans=_name_list(adv, [ad_id]))
    return {"ok": ok, "code": r.get("code") if not ok else 0,
            "msg": "创建成功" if ok else str(r.get("message") or "")[:160],
            "scene": "SMART_CONTROL", "scene_label": "一键控量",
            "budget": round(b, 2), "request": payload, "task_id": "",
            "note": "一键控量接口不返回 task_id；停止请调"
                    " /api/plan/control/update（ad_id + action=stop_control）"}


def ct_smart_control_status(adv, ad_id, opt="DISABLE", who="", short=""):
    """停止一键控量（官方 smart_control/status/update，doc_id=LONG_ID）。"""
    aid = str(ad_id or "").strip()
    if not aid.isdigit():
        return _ct_fail("BAD_PARAM", "缺少 ad_id")
    o = str(opt or "").upper().strip()
    if o != "DISABLE" and not any(k in str(opt or "") for k in ("停止", "关")):
        return _ct_fail("BAD_PARAM", "一键控量只支持停止（opt_type=DISABLE）")
    payload = {"advertiser_id": int(adv), "ad_id": int(aid), "opt_type": "DISABLE"}
    r = _post(P_SC_STATUS, payload)
    ok = _ok(r)
    log("live_control", adv, short, "一键控量 · 停止",
        {"code": r.get("code"), "message": str(r.get("message") or "")},
        1 if ok else 0, 0 if ok else 1, who, plans=_name_list(adv, [ad_id]))
    return {"ok": ok, "code": r.get("code") if not ok else 0,
            "msg": "已停止" if ok else str(r.get("message") or "")[:160],
            "ad_id": int(aid), "opt_type": "DISABLE", "request": payload}


def control(adv, short, ad_id, scene, budget=None, duration=None,
            material_ids=None, roi2_goal=None, bid=None, external_action=None,
            smart_bid_type=None, name=None, who="", mode=None,
            optimize_goal=None, roi_goal=None, daily_budget=None,
            total_budget=None, material_type=None, target_audience=None,
            room_material_id=None, deep_external_action=None, parent_budget=None):
    """创建调控任务（**花钱**）。

    三种工具（官方 doc_id=LONG_ID create、LONG_ID
    smart_control/create）：
      scene=SMART_BOOST          一键起量（探索目标：直播间成交 / 直播间人气）
      scene=MATERIAL_ADD_BUDGET  素材追投（放量追投 / 控成本追投）
      scene=SMART_CONTROL        一键控量（走 smart_control/create，无 task_id）
    mode 兼容两套前端语义：放量/控成本 → smart_bid_type；起量/控量/素材追投
    → 工具类型。所有校验失败返回 {ok:false, code, msg}，不再静默截断/丢弃。
    """
    # ---------- 1. 工具/场景解析（兼容 放量/控成本 与 起量/控量/素材追投 两套 mode）----------
    mode_s = str(mode or "").strip()
    raw = str(scene or "").strip()
    raw_up = raw.upper()
    if raw_up.endswith("_PROD"):
        # v3.7.8：推商品调控（商品全域）走同一个入口，scene 后缀区分口径
        return control_product(adv, short, ad_id, raw_up[:-5],
                               budget=(total_budget if total_budget not in (None, "")
                                       else (daily_budget if daily_budget not in (None, "")
                                             else budget)),
                               duration=duration, material_ids=material_ids,
                               name=name, who=who)
    if mode_s in CT_MODE:
        smart_bid_type = smart_bid_type or mode_s
    elif mode_s:
        sc = CT_SCENE_ALIAS.get(mode_s) or CT_SCENE_ALIAS.get(mode_s.upper())
        if not sc:
            return _ct_fail("BAD_PARAM",
                            "不支持的 mode：%s（应为 放量/控成本/起量/控量/素材追投）" % mode_s)
        if raw_up and raw_up != sc and raw_up != "SMART_CONTROL":
            return _ct_fail("BAD_PARAM",
                            "mode 与 scene 冲突：%s / %s" % (mode, scene))
        raw_up = sc
    sc = CT_SCENE_ALIAS.get(raw) or CT_SCENE_ALIAS.get(raw_up) or raw_up
    if sc == "SMART_CONTROL":
        return control_smart_control(adv, short, ad_id, budget=budget,
                                     parent_budget=parent_budget, who=who,
                                     total_budget=total_budget,
                                     daily_budget=daily_budget)
    if sc not in CT_SCENE:
        return _ct_fail("BAD_PARAM", "不支持的调控类型：%s" % (scene or mode or ""))
    scene = sc
    aid = str(ad_id or "").strip()
    if not aid.isdigit():
        return _ct_fail("BAD_PARAM", "缺少 ad_id（母计划id）")

    # ---------- 2. 预算：daily_budget/total_budget 都是语义，官方只有一个 budget ----------
    b = total_budget if total_budget not in (None, "") else (
        daily_budget if daily_budget not in (None, "") else budget)
    b = _ct_num(b)
    if b is None or b <= 0:
        return _ct_fail("BAD_PARAM", "调控预算必须大于 0")
    pb = _plan_budget(adv, ad_id) or (_ct_num(parent_budget) or 0)
    if pb and b > pb + 0.005:
        return _ct_fail("PARENT_BUDGET",
                        "调控预算 %.2f 元超过母计划预算 %.2f 元" % (b, pb))

    # ---------- 3. 投放方式 / 优化目标 ----------
    sbt = ""
    if smart_bid_type:
        sbt = CT_MODE.get(str(smart_bid_type).strip(),
                          str(smart_bid_type).strip().upper())
        if sbt not in ("SMART_BID_CONSERVATIVE", "SMART_BID_CUSTOM"):
            return _ct_fail("BAD_PARAM", "不支持的投放方式：%s" % smart_bid_type)
    goal_raw = str(optimize_goal or "").strip()
    goal = ""
    if goal_raw:
        g = goal_raw.upper()
        if "PURE" in g or goal_raw in ("净成交ROI", "净成交roi", "净成交支付ROI"):
            goal = "PURE"
        elif "ROI" in g or goal_raw in ("综合营销ROI", "支付ROI", "roi"):
            goal = "ROI"
        elif g in ("LIVE_HEAT", "HEAT") or goal_raw in ("直播间人气", "人气"):
            goal = "HEAT"
        elif g in ("PAY", "CONVERT") or goal_raw in ("直播间成交", "直播间购买",
                                                     "成交", "购买"):
            goal = "PAY"
        else:
            return _ct_fail("BAD_PARAM", "不支持的优化目标：%s" % goal_raw)
    ext = str(external_action or "").strip().upper()
    deep = str(deep_external_action or "").strip().upper()
    if deep and deep not in ("AD_CONVERT_TYPE_LIVE_PAY_ROI",
                             "AD_CONVERT_TYPE_LIVE_PURE_PAY_ROI"):
        return _ct_fail("BAD_PARAM", "不支持的 deep_external_action：%s" % deep)
    roi2 = _ct_num(roi_goal if roi_goal not in (None, "") else roi2_goal)
    if roi2 is not None and not (0.01 <= roi2 <= 100):
        return _ct_fail("BAD_PARAM", "ROI 目标需在 0.01~100 之间")
    bid_v = _ct_num(bid)
    if bid_v is not None and not (0.01 <= bid_v <= 10000):
        return _ct_fail("BAD_PARAM", "出价需在 0.01~10000 元之间")

    payload = {"advertiser_id": int(adv), "ad_id": int(aid),
               "scene": scene, "budget": round(b, 2)}
    notes = []

    # ---------- 4. 素材 ----------
    rm = None
    if room_material_id not in (None, ""):
        rm = _ct_num(room_material_id)
        if rm is None:
            return _ct_fail("BAD_PARAM", "room_material_id 必须是数字")
        rm = int(rm)
    mids = _ct_ids(material_ids)
    mt = CT_MATERIAL_TYPE.get(str(material_type or "").strip(), "")

    # ---------- 5. 一键起量 ----------
    if scene == "SMART_BOOST":
        if goal in ("ROI", "PURE") or roi2 is not None:
            return _ct_fail("PLATFORM_NOT_SUPPORTED",
                            "一键起量不支持 ROI 目标（官方只支持探索目标：直播间成交 / 直播间人气）")
        if goal == "HEAT":
            ext = ext or "AD_CONVERT_TYPE_LIVE_HEAT"
        else:
            ext = ext or "AD_CONVERT_TYPE_LIVE_SUCCESSORDER_PAY"
        if ext not in ("AD_CONVERT_TYPE_LIVE_SUCCESSORDER_PAY",
                       "AD_CONVERT_TYPE_LIVE_HEAT"):
            return _ct_fail("BAD_PARAM", "一键起量探索目标非法：%s" % ext)
        if goal == "HEAT" and ext != "AD_CONVERT_TYPE_LIVE_HEAT":
            return _ct_fail("BAD_PARAM", "优化目标（直播间人气）与 external_action 冲突")
        if goal == "PAY" and ext != "AD_CONVERT_TYPE_LIVE_SUCCESSORDER_PAY":
            return _ct_fail("BAD_PARAM", "优化目标（直播间成交）与 external_action 冲突")
        if target_audience not in (None, "", {}):
            return _ct_fail("PLATFORM_NOT_SUPPORTED",
                            "一键起量不支持定向人群（官方 audience 仅素材追投-控成本支持）")
        if mids or rm is not None:
            return _ct_fail("BAD_PARAM", "一键起量不支持指定追投素材")
        if deep or bid_v is not None:
            return _ct_fail("BAD_PARAM", "一键起量不支持出价/ROI 目标")
        dur = _ct_num(duration)
        if dur is None:
            return _ct_fail("BAD_PARAM", "一键起量必须设置时长（0.5~24 小时，步进 0.5）")
        if dur < 0.5 or dur > 24:
            return _ct_fail("BAD_PARAM", "时长需在 0.5~24 小时之间")
        if round(dur * 2) != dur * 2:
            return _ct_fail("BAD_PARAM", "时长步进必须是 0.5 小时")
        payload["duration"] = dur
        payload["external_action"] = ext

    # ---------- 6. 素材追投 ----------
    else:
        if not mids:
            return _ct_fail("BAD_PARAM", "素材追投至少要选 1 个素材")
        if len(mids) > 20:
            return _ct_fail("BAD_PARAM", "一次最多 20 个素材")
        payload["material_ids"] = mids
        if rm is not None:
            if mt and mt != "LIVE_ROOM":
                return _ct_fail("BAD_PARAM",
                                "已指定直播间画面素材，material_type 应为 live_room")
            payload["room_material_id"] = rm
            payload["material_type"] = "LIVE_ROOM"
        elif mt == "LIVE_ROOM":
            return _ct_fail("BAD_PARAM",
                            "素材类型为直播间画面时必须给 room_material_id")
        elif mt == "VIDEO":
            payload["material_type"] = "VIDEO"
        if sbt == "SMART_BID_CONSERVATIVE":
            # 放量追投：只吃 budget + material_ids（+时长），目标/出价/ROI/定向
            # 官方都不挂在放量追投下（doc_id=LONG_ID）。
            if any((roi2 is not None, bid_v is not None, deep,
                    goal in ("ROI", "PURE", "HEAT"),
                    target_audience not in (None, "", {}),
                    room_material_id not in (None, ""))):
                return _ct_fail("PLATFORM_NOT_SUPPORTED",
                                "放量追投不支持优化目标/出价/ROI/定向人群/直播间画面素材"
                                "（官方仅控成本追投支持）")
            payload["smart_bid_type"] = sbt
            dur = _ct_num(duration)
            if dur is not None:
                if dur < 0.5 or dur > 24 or round(dur * 2) != dur * 2:
                    return _ct_fail("BAD_PARAM", "时长需在 0.5~24 小时之间且步进 0.5")
                payload["duration"] = dur
        else:
            # 控成本追投（默认口径：官方直播素材追投建议显式指定）
            if sbt == "":
                sbt = "SMART_BID_CUSTOM"
            if goal == "HEAT":
                return _ct_fail("PLATFORM_NOT_SUPPORTED",
                                "控成本追投不支持「直播间人气」目标（官方只支持直播间成交/ROI）")
            if ext and ext != "AD_CONVERT_TYPE_LIVE_SUCCESSORDER_PAY":
                return _ct_fail("PLATFORM_NOT_SUPPORTED",
                                "素材追投-控成本只支持「直播间成交」目标")
            if ext == "":
                ext = "AD_CONVERT_TYPE_LIVE_SUCCESSORDER_PAY"
            if deep == "" and goal in ("ROI", "PURE"):
                deep = ("AD_CONVERT_TYPE_LIVE_PURE_PAY_ROI" if goal == "PURE"
                        else "AD_CONVERT_TYPE_LIVE_PAY_ROI")
            if deep and roi2 is None:
                return _ct_fail("BAD_PARAM",
                                "设置 ROI 目标必须给 roi_goal（如 2.5）")
            if not deep and bid_v is None:
                return _ct_fail("BAD_PARAM",
                                "控成本追投需给出价（bid）或 ROI 目标（roi_goal）")
            if bid_v is not None and b < bid_v * 5:
                notes.append("调控预算低于出价的 5 倍，平台可能不通过")
            if _ct_num(duration) is not None:
                notes.append("控成本追投不支持设置时长（官方默认长期有效），已忽略 duration")
            if target_audience not in (None, "", {}):
                aud, code, msg = _ct_audience(target_audience)
                if code:
                    return _ct_fail(code, msg)
                payload["audience"] = aud
            payload["smart_bid_type"] = sbt
            payload["external_action"] = ext
            if deep:
                payload["deep_external_action"] = deep
            if roi2 is not None:
                payload["roi2_goal"] = round(roi2, 2)
            if bid_v is not None:
                payload["bid"] = round(bid_v, 2)

    # ---------- 7. 任务名：官方除一键调速/一键控速外必填，空则自动生成 ----------
    nm = str(name or "").strip()
    if not nm:
        nm = _prod_task_name(scene)
        notes.append("任务名自动生成：%s" % nm)
    if len(nm) > 50:
        return _ct_fail("BAD_PARAM", "任务名称最长 50 个字")
    payload["name"] = nm

    r = _post(P_CT_CREATE, payload)
    ok = _ok(r)
    tid = (r.get("data") or {}).get("id") or (r.get("data") or {}).get("task_id") or ""
    desc = "%s · 预算 %s 元%s%s" % (
        CT_SCENE.get(scene, scene), ("%.2f" % b),
        " · 时长 %.1fh" % payload["duration"] if payload.get("duration") else "",
        " · %d 个素材" % len(mids) if mids else "")
    log("live_control", adv, short, desc,
        {"code": r.get("code"), "message": str(r.get("message") or "")},
        1 if ok else 0, 0 if ok else 1, who,
        plans=_name_list(adv, [ad_id]))
    out = {"ok": ok, "code": r.get("code") if not ok else 0,
           "msg": "创建成功" if ok else str(r.get("message") or "")[:160],
           "task_id": str(tid), "desc": desc, "scene": scene,
           "scene_label": CT_SCENE.get(scene, scene),
           "budget": round(b, 2), "request": payload}
    if notes:
        out["notes"] = notes
    return out


# ══════════════════════════════════════════════════════════════════════
# v3.7.8 推商品（商品全域）计划调控
#
# 官方 create（doc_id=LONG_ID）的 ad_id 定义是「全域&乘方控成本
# 计划id」，并不只限直播 —— 推商品的全域/乘方计划同样能挂调控。商品场景
# 只接受这 7 个字段：
#   advertiser_id / ad_id / scene / name / budget / duration / material_ids
# smart_bid_type、external_action、roi2_goal、bid、audience、
# room_material_id、material_type=LIVE_ROOM 都是**直播全域专属**，商品场景
# 传了会被判参数错（旧前端把推商品也套直播口径，就是用户报的问题）。
# 另：开放平台没有「搜索抢首屏」接口（251 篇文档索引里查无此工具），
# 只能提示用户去千川后台手动开。
# ══════════════════════════════════════════════════════════════════════
def _plan_budget(adv, ad_id):
    """母计划日预算（读本地 plans_<adv>.json，读不到返回 0）。只用于提交前兜底。"""
    try:
        p = os.path.join(SNAP_DIR, "plans_%d.json" % int(adv))
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        b = float((d.get(str(ad_id)) or {}).get("budget") or 0)
        return b if b > 0 else 0.0
    except Exception:
        return 0.0


def _prod_task_name(scene):
    """后台默认任务名 YYYYMMDD_工具_时间（1-50 字）。"""
    return "%s_%s_%s" % (time.strftime("%Y%m%d"),
                         CT_SCENE.get(scene, "调控"), time.strftime("%H%M"))


def control_product(adv, short, ad_id, scene, budget=None, duration=None,
                    material_ids=None, name=None, who=""):
    """创建**推商品**计划调控任务（花钱）。scene=SMART_BOOST / MATERIAL_ADD_BUDGET。

    与 control() 的直播口径区别：
      * 不传 smart_bid_type / external_action / roi2_goal / bid；
      * name 必填（1-50 字，不传按后台默认规则生成）；
      * duration 必填，0.5~24.0h 且为 0.5 的倍数；
      * 素材追投只传 material_ids（最多 20 个视频素材）。
    """
    scene = str(scene or "").upper().strip()
    if scene not in CT_SCENE:
        return {"ok": False, "msg": "不支持的调控类型"}
    try:
        ad_id = int(ad_id)
    except Exception:
        ad_id = 0
    if ad_id <= 0:
        return {"ok": False, "msg": "缺少推广计划 id"}
    try:
        budget = float(budget or 0)
    except Exception:
        budget = 0
    if budget <= 0:
        return {"ok": False, "msg": "调控预算必须大于 0"}
    budget = round(budget, 2)
    pb = _plan_budget(adv, ad_id)
    if pb and budget > pb + 0.005:
        return {"ok": False,
                "msg": "调控预算不能超过母计划预算（该计划 %s 元）" % ("%.0f" % pb)}

    try:
        dur = float(duration or 0)
    except Exception:
        dur = 0
    if dur <= 0:
        return {"ok": False, "msg": "调控时长必填（0.5~24 小时，步进 0.5）"}
    if abs(dur * 2 - round(dur * 2)) > 1e-6:
        return {"ok": False, "msg": "调控时长只能按 0.5 小时步进"}
    if dur < 0.5 or dur > 24.0:
        return {"ok": False, "msg": "调控时长需在 0.5~24 小时之间"}
    dur = round(dur * 2) / 2.0

    nm = str(name or "").strip() or _prod_task_name(scene)
    if len(nm) > 50:
        return {"ok": False, "msg": "任务名称最多 50 个字"}

    mids = []
    for x in (material_ids or []):
        s2 = str(x).strip()
        if s2.isdigit() and int(s2) not in mids:
            mids.append(int(s2))
    if scene == "MATERIAL_ADD_BUDGET":
        if not mids:
            return {"ok": False, "msg": "素材追投至少要选 1 个视频素材"}
        if len(mids) > 20:
            return {"ok": False, "msg": "一次最多追投 20 个素材"}

    payload = {"advertiser_id": int(adv), "ad_id": ad_id, "scene": scene,
               "name": nm, "budget": budget, "duration": dur}
    # material_ids 只属于素材追投；一键起量即使误传也不发（参数校验会整单报错）
    if scene == "MATERIAL_ADD_BUDGET" and mids:
        payload["material_ids"] = mids

    r = _post(P_CT_CREATE, payload)
    ok = _ok(r)
    tid = (r.get("data") or {}).get("id") or (r.get("data") or {}).get("task_id") or ""
    desc = "推商品·%s · 预算 %s 元 · %.1fh%s" % (
        CT_SCENE.get(scene, scene), ("%.0f" % budget), dur,
        " · %d 个素材" % len(mids) if mids else "")
    log("prod_control", adv, short, desc,
        {"code": r.get("code"), "message": str(r.get("message") or "")},
        1 if ok else 0, 0 if ok else 1, who,
        plans=_name_list(adv, [ad_id]))
    return {"ok": ok, "code": r.get("code"),
            "msg": str(r.get("message") or "")[:160],
            "task_id": str(tid), "desc": desc, "request": payload}


def ct_duration(adv, task_id, duration, who="", short=""):
    """改调控任务投放时长。官方要求 1.5h~24.0h 且为 0.5h 的倍数
    （注意：与 create 的 0.5h 下限不同，doc_id=LONG_ID）。"""
    try:
        dur = float(duration or 0)
    except Exception:
        dur = 0
    if dur <= 0 or abs(dur * 2 - round(dur * 2)) > 1e-6:
        return {"ok": False, "msg": "调控时长只能是 0.5 小时的倍数"}
    dur = round(dur * 2) / 2.0
    if dur < 1.5 or dur > 24.0:
        return {"ok": False, "msg": "改时长只支持 1.5~24.0 小时（新建任务可 0.5h）"}
    try:
        tid = int(task_id)
    except Exception:
        return {"ok": False, "msg": "缺少调控任务 id"}
    r = _post(P_CT_DUR, {"advertiser_id": int(adv),
                         "update_duration_infos": [{"task_id": tid, "duration": dur}]})
    d = r.get("data") or {}
    res = d.get("results") or {}
    okids = res.get("task_ids") or []
    errs = res.get("errors") or []
    ok = _ok(r) and not errs
    if ok and okids and str(tid) not in [str(x) for x in okids]:
        ok = False
        errs = [{"task_id": tid, "error_message": "接口未返回该任务"}] if not errs else errs
    msg = "；".join(str(x.get("error_message") or "")[:80] for x in errs if x)
    log("prod_control", adv, short, "调控任务 %s 时长改 %.1fh" % (task_id, dur),
        {"code": r.get("code"), "message": str(r.get("message") or "")[:120]},
        1 if ok else 0, 0 if ok else 1, who)
    return {"ok": ok, "code": r.get("code"),
            "msg": msg or str(r.get("message") or "")[:160],
            "task_ids": okids, "errors": errs, "duration": dur}


def ct_status(adv, task_ids, opt, who="", short=""):
    """改调控任务状态：DISABLE 手动结束 / PAUSE 暂停 / ENABLE 开启 / DELETE 删除"""
    if opt not in ("DISABLE", "PAUSE", "ENABLE", "DELETE"):
        return {"ok": False, "msg": "不支持的状态"}
    ids = [int(x) for x in (task_ids or []) if str(x).isdigit()]
    if not ids:
        return {"ok": False, "msg": "没有选中任务"}
    if len(ids) > 10:
        return {"ok": False, "msg": "一次最多 10 个任务"}
    r = _post(P_CT_STATUS, {"advertiser_id": int(adv), "task_ids": ids, "opt_type": opt})
    # 官方应答是 data.task_ids（成功）+ data.errors[{task_id,error_message}]
    # （doc_id=LONG_ID），不是只看顶层 code：部分失败必须报出来。
    d = r.get("data") or {}
    okids = [int(x) for x in (d.get("task_ids") or []) if str(x).isdigit()]
    errs = d.get("errors") or []
    ok = _ok(r) and not errs
    if ok and not okids:
        okids = list(ids)
    if not _ok(r) and not errs:
        errs = [{"task_id": x, "error_message": str(r.get("message") or "")[:100]}
                for x in ids]
    msg = "；".join(str(x.get("error_message") or "")[:80] for x in errs if x)
    txt = {"DISABLE": "手动结束", "PAUSE": "暂停", "ENABLE": "开启", "DELETE": "删除"}[opt]
    log("live_control", adv, short, "%s %d 个调控任务" % (txt, len(ids)),
        {"code": r.get("code"), "message": str(r.get("message") or "")[:120]},
        len(okids) if ok else 0, 0 if ok else max(1, len(errs) or len(ids)), who)
    return {"ok": ok, "code": r.get("code"),
            "msg": msg or str(r.get("message") or "")[:160],
            "task_ids": okids, "errors": errs,
            "desc": "%s %d 个" % (txt, len(ids))}


def ct_budget(adv, task_id, budget, who="", short=""):
    try:
        budget = float(budget or 0)
    except Exception:
        budget = 0
    if budget <= 0:
        return {"ok": False, "msg": "预算不合法"}
    try:
        tid = int(task_id)
    except Exception:
        return {"ok": False, "msg": "缺少调控任务 id"}
    # v3.7.8 修请求体：官方要求 update_budget_infos:[{task_id,budget}]，
    # 旧代码把 task_id/budget 放在顶层，接口必报参数错（doc_id=LONG_ID）。
    r = _post(P_CT_BUDGET, {"advertiser_id": int(adv),
                            "update_budget_infos": [{"task_id": tid,
                                                     "budget": round(budget, 2)}]})
    d = r.get("data") or {}
    res = d.get("results") or []
    mine = [x for x in res if str(x.get("task_id")) == str(tid)] or res
    ok = _ok(r) and all(bool(x.get("status")) for x in mine)
    errs = [str(x.get("error_message") or "")[:80] for x in mine
            if x and not x.get("status")]
    if not errs and not ok:
        errs = [str(r.get("message") or "")[:160]]
    log("live_control", adv, short, "调控任务 %s 预算改 %.0f 元" % (task_id, budget),
        {"code": r.get("code"), "message": str(r.get("message") or "")[:120]},
        1 if ok else 0, 0 if ok else 1, who)
    return {"ok": ok, "code": r.get("code"),
            "msg": "；".join(x for x in errs if x) or str(r.get("message") or "")[:160],
            "results": res}


def ct_detail(adv, ad_id, task_id, scene=None, marketing_goal=None,
              days=90, short=""):
    """单条调控任务详情（只读）。

    平台**没有** detail 接口（251 篇官方文档核对结论），实现 = control_task/list
    + filtering.search_keyword（官方支持按任务id/名称搜索，doc_id=LONG_ID），
    返回单条完整字段（预算/时长/消耗/ROI/素材/定向/直播间素材/创建时间/调控动作）
    并带 fetched_at；scene 不传则两种工具都查。
    """
    tid = str(task_id or "").strip()
    sc_req = str(scene or "").strip()
    if not tid and not sc_req:
        # 前端「任务单独查看」老接口只带 adv/ad_id/scene（不传 task_id），
        # 这时取该 scene 最新一条（列表已按 create_time DESC + 在跑优先排序）。
        return {"ok": False, "code": "BAD_PARAM",
                "msg": "缺少 task_id（或给 scene 取该 scene 最新一条）"}
    if not str(ad_id or "").strip().isdigit():
        return {"ok": False, "code": "BAD_PARAM", "msg": "缺少 ad_id"}
    end = time.strftime("%Y-%m-%d %H:%M:%S")
    start = time.strftime(
        "%Y-%m-%d 00:00:00",
        time.localtime(time.time() - max(1, int(days)) * 86400))
    scenes = [scene] if scene else ["SMART_BOOST", "MATERIAL_ADD_BUDGET"]
    task, errs, goal_used = None, [], ""
    for sc in scenes:
        sc_up = str(sc or "").upper().strip()
        sc_up = CT_SCENE_ALIAS.get(sc_up) or CT_SCENE_ALIAS.get(str(sc or "").strip()) or sc_up
        if sc_up not in CT_SCENE:
            errs.append("不支持的调控类型：%s" % sc)
            continue
        r = ct_list(adv, ad_id, sc_up, start, end, short=short,
                    marketing_goal=marketing_goal,
                    keyword=(tid or None), max_pages=(2 if tid else 1))
        if not r.get("ok"):
            errs.append(str(r.get("msg") or "")[:120])
            continue
        goal_used = r.get("marketing_goal") or goal_used
        for t in r.get("tasks") or []:
            if not tid or str(t.get("task_id")) == tid:
                task = t
                break
        if task:
            break
    fetched_at = time.strftime("%Y-%m-%d %H:%M:%S")
    if not task:
        return {"ok": False, "code": "NOT_FOUND",
                "msg": "没查到调控任务 %s（%s）" % (
                    tid, "；".join([e for e in errs if e]) or "列表为空"),
                "fetched_at": fetched_at, "ts": int(time.time())}
    room = task.get("room_info") or {}
    return {"ok": True, "task": task, "fetched_at": fetched_at,
            "ts": int(time.time()), "marketing_goal": goal_used,
            "source": "control_task/list" + (
                " + filtering.search_keyword" if tid else "（无 task_id，取 scene 最新一条）"),
            "detail_available": False,
            # 千川后台弹窗里的这三个金额来自计划侧预算接口，control_task/list
            # 不返回；取不到就给 None（前端显示 —），绝不瞎算。
            "daily_total_budget": None,
            "can_add_budget": None,
            "max_extra_budget": None,
            "room_material_id": room.get("material_id") or None,
            "note": "平台无独立详情接口，字段取自控制任务列表（含素材/定向/指标）"}


def ct_update(adv, ad_id, task_id, action="update", scene=None,
              name=None, budget=None, roi_goal=None, roi2_goal=None,
              material_ids=None, duration=None, bid=None,
              target_audience=None, external_action=None,
              deep_external_action=None, smart_bid_type=None,
              material_type=None, who="", short=""):
    """编辑调控任务 / 暂停开启关停（三个官方写接口，doc_id 见下）。

    - 只改预算 → budget/update（LONG_ID）
    - 改 name/budget/roi2_goal/material_ids/duration/bid/audience →
      control_task/update（LONG_ID；官方必带 task_id+name+budget，
      这里先用 ct_detail 回填当前 name/原预算，避免调用方漏传）
    - 暂停/开启/关停/删除 → status/update（LONG_ID，一次≤10 个）
    - 停止一键控量 → smart_control/status/update（LONG_ID）
    官方没有「单独改 ROI/出价/定向」的接口，control_task/update 就是它们的
    载体；external_action/deep_external_action/smart_bid_type/material_type
    不在 update 入参里 → 明确 ok:false，不静默。
    """
    aid = str(ad_id or "").strip()
    tid = str(task_id or "").strip()
    act = str(action or "").strip()
    # 一键控量停止（ad_id 级，没有 task_id）
    if act in ("stop_control", "stop_smart_control", "停止控量", "停止一键控量"):
        return ct_smart_control_status(adv, ad_id, "DISABLE", who=who, short=short)
    # 平台不支持通过本接口修改的字段
    if external_action or deep_external_action or smart_bid_type or material_type:
        return _ct_fail("PLATFORM_NOT_SUPPORTED",
                        "官方 control_task/update 不支持修改 external_action / "
                        "deep_external_action / smart_bid_type / material_type"
                        "（doc_id=LONG_ID），请新建调控任务")
    # 状态类动作走 status/update
    opt = CT_STATUS_OPT.get(act, act.upper() if act else "")
    if opt in ("PAUSE", "ENABLE", "DISABLE", "DELETE"):
        if not tid.isdigit():
            return _ct_fail("BAD_PARAM", "缺少 task_id")
        r = ct_status(adv, [tid], opt, who=who, short=short)
        r["action"] = opt
        r["task_id"] = tid
        return r
    if act and act not in ("update", "edit", "修改", "编辑"):
        return _ct_fail("BAD_PARAM", "不支持的操作：%s" % act)
    if not tid.isdigit():
        return _ct_fail("BAD_PARAM", "缺少 task_id")
    if not aid.isdigit():
        return _ct_fail("BAD_PARAM", "缺少 ad_id")

    # 数值参数校验
    nb = _ct_num(budget)
    if budget not in (None, "") and (nb is None or nb <= 0):
        return _ct_fail("BAD_PARAM", "预算必须大于 0")
    roi2 = _ct_num(roi_goal if roi_goal not in (None, "") else roi2_goal)
    if roi2 is not None and not (0.01 <= roi2 <= 100):
        return _ct_fail("BAD_PARAM", "ROI 目标需在 0.01~100 之间")
    bid_v = _ct_num(bid)
    if bid_v is not None and not (0.01 <= bid_v <= 10000):
        return _ct_fail("BAD_PARAM", "出价需在 0.01~10000 元之间")
    mids = _ct_ids(material_ids)
    if len(mids) > 20:
        return _ct_fail("BAD_PARAM", "一次最多 20 个素材")
    dur = _ct_num(duration)
    if dur is not None and (dur < 0.5 or dur > 24 or round(dur * 2) != dur * 2):
        return _ct_fail("BAD_PARAM", "时长需在 0.5~24 小时之间且步进 0.5")
    aud = None
    if target_audience not in (None, "", {}):
        aud, code, msg = _ct_audience(target_audience)
        if code:
            return _ct_fail(code, msg)
    nm = str(name or "").strip()
    if len(nm) > 50:
        return _ct_fail("BAD_PARAM", "任务名称最长 50 个字")
    others = any((roi2 is not None, mids, dur is not None, bid_v is not None,
                  aud is not None, nm))
    if nb is None and not others:
        return _ct_fail("BAD_PARAM", "没有要修改的字段（预算/名称/ROI/出价/素材/时长/定向）")

    # 只改预算：官方建议走 budget/update，顺带不碰 name
    if nb is not None and not others:
        return ct_budget(adv, tid, nb, who=who, short=short)

    # control_task/update：官方必带 task_id + name + budget → 先用详情回填
    cur = ct_detail(adv, aid, tid, scene=scene, short=short)
    task = cur.get("task") or {}
    new_name = nm or str(task.get("name") or "").strip()
    if not new_name:
        new_name = _prod_task_name(CT_SCENE_ALIAS.get(str(scene or "").strip(),
                                                      str(scene or "").upper()))
    new_budget = nb if nb is not None else _ct_num(task.get("budget"))
    if not new_budget or new_budget <= 0:
        return _ct_fail("BAD_PARAM",
                        "改任务设置必须带 budget（官方 update 必填，且取不到当前预算）")
    payload = {"advertiser_id": int(adv), "task_id": int(tid),
               "name": new_name, "budget": round(new_budget, 2)}
    if roi2 is not None:
        payload["roi2_goal"] = round(roi2, 2)
    if mids:
        payload["material_ids"] = mids
    if dur is not None:
        payload["duration"] = dur
    if bid_v is not None:
        payload["bid"] = round(bid_v, 2)
    if aud is not None:
        payload["audience"] = aud
    r = _post(P_CT_UPDATE, payload)
    d = r.get("data") or {}
    failed = d.get("failed_infos") or []
    ok = _ok(r) and str(tid) not in [str(x) for x in failed]
    log("live_control", adv, short,
        "调控任务 %s 改设置%s" % (tid, ("，预算 %.2f 元" % round(new_budget, 2))),
        {"code": r.get("code"), "message": str(r.get("message") or "")[:120]},
        1 if ok else 0, 0 if ok else 1, who)
    out = {"ok": ok, "code": r.get("code"),
           "msg": "修改成功" if ok else (
               "任务 %s 修改失败" % tid if failed
               else str(r.get("message") or "")[:160]),
           "task_id": tid, "failed_infos": failed, "request": payload,
           "before": {"name": task.get("name") or "",
                      "budget": task.get("budget") or 0,
                      "roi2_goal": task.get("roi2_goal") or 0,
                      "duration": task.get("duration") or 0,
                      "bid": task.get("bid") or 0}}
    return out


def boost_report(adv, ad_id, start, end):
    """一键起量报告（只读）：给「这次起量到底带来了多少」用。"""
    r = _retry(lambda: _api().get(
        "/open_api/v1.0/qianchuan/tools/smart_boost/ad_boost/report/get/",
        {"advertiser_id": int(adv), "ad_id": int(ad_id),
         "start_time": start, "end_time": end}))
    if not _ok(r):
        return {"ok": False, "code": r.get("code"),
                "msg": str(r.get("message") or "")[:140]}
    return {"ok": True, "data": r.get("data") or {}}
