#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""达人视频素材：列达人视频 / 解析链接 / 读计划现有素材 / 挂素材 / 本地视频 id 库

列视频接口（2026-11-19 实测打通，注意路径，极易写错）：
GET https://ad.oceanengine.com/open_api/v1.0/qianchuan/file/video/aweme/get/
    ?advertiser_id=&aweme_id=<抖音号 uid>&page=&page_size=
    &filtering={"product_id": <商品id>}   # 可选，只看带该商品锚点的视频
返回 data.video_list[] = {aweme_item_id, video_id, title, url, like_cnt, view_cnt, image_mode}
- **不是** `/qianchuan/aweme/video/get/`（那个路径不存在，报 40002，极具误导性：
  错误信息会把请求路径原样回显，看起来像「没权限」，实际是路径错）。
- aweme_id 传抖音号 **uid**（`1000000000000019` 这种 16 位），传短号 `20000000001` 会报 40136。
- 权限属「素材管理(23000000) 全选」，本应用早已具备，无需再申请。
- `/open_api/2/file/video/get/` 是巨量引擎（非千川）路径，千川应用调用必 404/40002，别用。

其余能力：
  1. 用户贴抖音视频链接/分享文案 → 本地正则解析出 item_id；
  2. 历史计划里同一达人投过的视频，从 `ad/detail` 挖出来存本地库（离线备份，接口挂了也能用）。

官方 payload（doc 1000000000000012《添加乘方&全域投放计划下素材》）：
POST https://api.oceanengine.com/open_api/v1.0/qianchuan/uni_promotion/ad/material/add/
{
  "advertiser_id": ..., "ad_id": ...,
  "multi_product_creative_list": [{
      "product_id": ...,
      "video_material": [{"image_mode": "VIDEO_VERTICAL", "aweme_item_id": ...}]
  }]
}
实测：重复提交同一 item 不会报错、也不会产生重复素材（幂等）。
"""
import json
import os
import re
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (HERE, "/opt/qc_monitor/qc"):
    if os.path.isdir(_p) and _p not in sys.path:
        sys.path.append(_p)

SNAP_DIR = os.environ.get("QC_BOARD_SNAP") or os.path.join(HERE, "monitor")

P_DETAIL = "/open_api/v1.0/qianchuan/uni_promotion/ad/detail/"
P_ADD = "/open_api/v1.0/qianchuan/uni_promotion/ad/material/add/"
P_MAT_GET = "/open_api/v1.0/qianchuan/uni_promotion/ad/material/get/"
P_MAT_DEL = "/open_api/v1.0/qianchuan/uni_promotion/ad/material/delete/"
P_VIDEOS = "/open_api/v1.0/qianchuan/file/video/aweme/get/"   # 列抖音号下的视频（实测通）
# v3.7.3：千川素材库视频（用户要挂素材库素材，不只是抖音主页视频）
# 返回 data.list[]：id=video_id、material_id、poster_url、duration、filename、image_mode
P_LIB_VIDEOS = "/open_api/v1.0/qianchuan/video/get/"
P_AWEME_AUTH = "/open_api/v1.0/qianchuan/uni_aweme/authorized/get/"

# 抖音视频链接形态：/video/7xxx、modal_id=7xxx、?item_ids=7xxx
_URL_ITEM = re.compile(r"(?:/video/|/note/|modal_id=|item_ids?=)(\d{15,25})")
# 裸数字：item_id 一般是 19 位
_BARE_ITEM = re.compile(r"(?<!\d)(\d{19})(?!\d)")


def _api():
    import qc_api
    return qc_api


# ---------------- 链接解析 ----------------
def parse_items(text):
    """从抖音链接 / 分享文案里抠视频 id，返回 [int]"""
    s = (text or "").strip()
    if not s:
        return []
    out = [int(x) for x in _URL_ITEM.findall(s)]
    if not out:
        out = [int(x) for x in _BARE_ITEM.findall(s)]
    if not out and s.isdigit() and 15 <= len(s) <= 25:
        out = [int(s)]
    seen, uniq = set(), []
    for x in out:
        if x not in seen:
            seen.add(x)
            uniq.append(x)
    return uniq


def resolve_short(text, timeout=10):
    """短链（v.douyin.com/xxx）跟一次跳转拿 item id——分享文案里通常只有短链"""
    m = re.search(r"https?://v\.douyin\.com/[A-Za-z0-9_\-]+/?", text or "")
    if not m:
        return []
    ua = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
          "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1")
    try:
        req = urllib.request.Request(m.group(0), headers={"User-Agent": ua})
        resp = urllib.request.urlopen(req, timeout=timeout)
        final = resp.geturl()
        body = resp.read(300000).decode("utf-8", "ignore")
    except Exception:
        return []
    ids = parse_items(final)
    if ids:
        return ids
    for pat in (r'"itemId"\s*:\s*"(\d{15,25})"', r'"aweme_id"\s*:\s*"(\d{15,25})"',
                r'/video/(\d{15,25})'):
        mm = re.search(pat, body)
        if mm:
            return [int(mm.group(1))]
    return []


def items_from(text):
    """链接/文案 → 视频 id（先本地正则，解析不出再跟短链跳转）"""
    return parse_items(text) or resolve_short(text)


# ---------------- 读计划现有素材 ----------------
def _mat_fields(node_lists):
    """从若干素材数组里抽出 aweme_item_id（19 位数字）和 video_id（本地上传的字符串）。

    两条路径的素材形态**完全不同**，必须分开收：
      抖音号首页视频  → aweme_item_id 有值，video_id 也常带回同一个视频的 v 串
      本地上传视频    → aweme_item_id 恒 0，只有 video_id + video_cover_id
    幂等判断两个都要用：挂首页视频查 aweme_item_id，挂本地视频查 video_id。
    """
    items, vids = [], []
    for lst in node_lists:
        for x in (lst or []):
            if not isinstance(x, dict):
                continue
            v = x.get("aweme_item_id")
            try:
                v = int(v or 0)
            except Exception:
                v = 0
            if v and v not in items:
                items.append(v)
            vid = x.get("video_id")
            if vid and vid not in vids:
                vids.append(vid)
    return items, vids


def snap(adv, ad_id, data=None):
    """计划当前素材：类型 / product_id / aweme_item_id 列表 / video_id 列表 / 绑定达人

    data：已取到的 ad/detail data（可选）。素材接口失败后 materials() 已经拉过一次
    计划详情，传进来复用，别为了兜底再白调一次（detail 限频 40100 很常见）。

    v3.7.3：**直播计划的素材字段和商品计划不是同一个**，之前只读
    multi_product_creative_list，导致直播计划永远读成「一条素材都没有」→
    幂等判断失效（重复挂）+ 前端加素材直接报「读不到 product_id」。
    实测 ad/detail 返回结构：
      商品计划  data.multi_product_creative_list[0].video_material / block_material
      直播计划  data.programmatic_creative_media_list.video_material
                                         .block_video_material / .title_material
    两者**可能同时存在**（直播计划里 multi_product_creative_list 常是空数组 []），
    所以两条都读、按 is_live 决定主用哪个。
    """
    if data is None:
        r = _api().get(P_DETAIL, {"advertiser_id": int(adv), "ad_id": int(ad_id)})
        if r.get("code") != 0:
            raise RuntimeError("读计划失败 code=%s %s" % (r.get("code"), str(r.get("message"))[:80]))
        d = r.get("data") or {}
    else:
        d = data

    # ① 商品口径
    mps = d.get("multi_product_creative_list") or []
    mp = (mps[0] if mps and isinstance(mps[0], dict) else {}) or {}
    # v3.7.12（用户反馈）：计划可能绑多个商品（multi_product / product_infos）。
    # 商品计划挂素材只能挂「本计划商品」的挂车视频，所以要把全部商品 id 收齐，
    # 只取 [0] 会让多商品计划漏掉其余商品的可挂视频、也会挂错商品。
    pids = []
    for x in (d.get("product_infos") or []):
        try:
            p = int((x or {}).get("product_id") or 0)
        except Exception:
            p = 0
        if p and p not in pids:
            pids.append(p)
    for m in mps:
        try:
            p = int((m or {}).get("product_id") or 0)
        except Exception:
            p = 0
        if p and p not in pids:
            pids.append(p)
    # v3.7.12：多商品计划每个商品各有一套素材，必须逐个商品合并，
    # 否则幂等判断只认得第一个商品的素材（漏挂/重复挂）。
    p_items, p_vids = [], []
    for _m in mps:
        _i2, _v2 = _mat_fields([(_m or {}).get("video_material"),
                                (_m or {}).get("block_material")])
        for _x in _i2:
            if _x not in p_items:
                p_items.append(_x)
        for _x in _v2:
            if _x not in p_vids:
                p_vids.append(_x)

    # ② 直播口径
    pg = d.get("programmatic_creative_media_list") or {}
    if not isinstance(pg, dict):
        pg = {}
    l_items, l_vids = _mat_fields([pg.get("video_material"),
                                   pg.get("block_video_material")])

    # ③ 判定计划类型：**只认 marketing_goal**。
    #    踩坑（2026-12-05 实测）：商品计划里 `room_info` 也存在（是结构预留，不是直播标记），
    #    `programmatic_creative_media_list` 也是三个空数组 —— 拿这两个当判据会把
    #    商品计划误判成直播，进而走错素材字段，挂载静默失败。
    #    marketing_goal 是唯一可靠字段：LIVE_PROM_GOODS / VIDEO_PROM_GOODS。
    goal = str(d.get("marketing_goal") or "").upper()
    if goal in ("LIVE_PROM_GOODS", "VIDEO_PROM_GOODS"):
        is_live = (goal == "LIVE_PROM_GOODS")
    else:
        # 兜底（老计划/字段缺失）：有商品创意就用商品口径，否则看直播素材位有没有货
        is_live = not mp.get("product_id") and bool(l_items or l_vids)
    if is_live:
        items, vids = l_items, l_vids
        pid = mp.get("product_id")
    else:
        items, vids = p_items, p_vids
        pid = mp.get("product_id")
    # 兜底：两个口径都收到东西时合并，免得 type 判偏了就丢素材
    for x in p_items:
        if x not in items:
            items.append(x)
    for x in p_vids:
        if x not in vids:
            vids.append(x)

    aw = ((d.get("aweme_infos") or [{}])[0] or {})
    return {
        "ad_id": int(ad_id), "name": d.get("name") or "",
        "opt": d.get("opt_status") or d.get("status") or "",
        "is_live": is_live, "marketing_goal": goal,
        "product_id": pid, "product_ids": pids,
        "items": items, "video_ids": vids,
        "aweme_name": aw.get("aweme_name") or "", "aweme_uid": aw.get("aweme_uid"),
        "show_id": aw.get("unique_id") or "",
    }


# ---------------- 计划 → 达人（免填 uid） ----------------
def resolve_aweme(adv, ad_id, data=None):
    """由 adv + ad_id 自动解析这条计划对应的抖音号，用户不用再填达人 uid。

    v3.7.7（用户反馈：计划本身就对应着达人，挂素材不该再要 uid）：
      * 商品计划 / 直播计划都先读 ad/detail → data.aweme_infos[0]：
          aweme_uid  = 抖音号数字 uid（16~17 位，列视频/挂素材都用它）
          unique_id  = 抖音号 show_id（对外展示的短号）
          aweme_name = 抖音号昵称
        实测直播计划 detail 同样带 aweme_uid（如 LONG_ID），不必另找主播表。
      * 极少数计划 aweme_uid 缺失但 unique_id 有值：直播计划再走
        ops.aweme_id_of(adv, show_id) 用 show_id 反查 uid 兜底（只读授权列表）。
      * 两样都拿不到 → 返回明确错误，绝不返回空 uid 让上层去猜。

    返回：
      ok            bool
      msg           str（失败原因，可直接展示给用户）
      ad_id         int
      is_live       bool
      marketing_goal str
      aweme_id      int|None   数字 uid
      show_id       str        抖音号 short id
      name          str        抖音号昵称
      from          str        "detail" | "show_id"
    """
    base = {"ad_id": int(ad_id), "is_live": False, "marketing_goal": "",
            "aweme_id": None, "show_id": "", "name": "", "from": "",
            "product_ids": [], "msg": ""}
    try:
        s = snap(adv, ad_id, data=data)
    except RuntimeError as e:
        base["msg"] = str(e)
        return {"ok": False, **base}
    except Exception as e:
        base["msg"] = "读计划详情失败：%s" % str(e)[:80]
        return {"ok": False, **base}

    base.update({"is_live": bool(s.get("is_live")),
                 "marketing_goal": s.get("marketing_goal") or "",
                 "product_ids": list(s.get("product_ids") or []),
                 "show_id": str(s.get("show_id") or ""),
                 "name": str(s.get("aweme_name") or "")})
    uid = s.get("aweme_uid")
    try:
        uid = int(uid) if uid not in (None, "", 0, "0") else 0
    except Exception:
        uid = 0
    if uid:
        base.update({"ok": True, "aweme_id": uid, "from": "detail"})
        return base

    # 兜底：show_id（unique_id）→ uid（直播计划/老计划可能只回 unique_id）
    sid = base["show_id"]
    if sid:
        try:
            import ops as _ops
            got, _st, err, nm = _ops.aweme_id_of(adv, sid)
        except Exception as e:
            got, err, nm = None, str(e)[:80], ""
        if got:
            base.update({"ok": True, "aweme_id": int(got),
                         "name": base["name"] or str(nm or ""),
                         "from": "show_id"})
            return base
        base["msg"] = ("计划只回读到抖音号 %s，反查数字 uid 失败（%s）"
                       % (sid, err or "授权列表里暂时查不到"))
        return {"ok": False, **base}

    base["msg"] = ("这条计划没有绑定抖音号（ad/detail 的 aweme_infos 为空），"
                   "无法自动确定要挂哪个达人的视频")
    return {"ok": False, **base}


def aweme_videos(adv, ad_id, pages=2, want=100):
    """免 uid：按计划自动解析达人 → 列 TA 的**本计划商品挂车视频**。

    v3.7.12（用户反馈「达人主页视频全都列出来了，但只能挂本计划商品的挂车视频」）：
      * 商品计划：只列「本计划绑定商品」（product_infos / multi_product_creative_list）
        的挂车视频——aweme/get 官方支持 filtering.product_id，按商品逐个拉再合并去重；
        每条视频带 product_id/product_ids，挂载时按视频各挂各的商品。
      * 直播计划：不涉及商品绑定，维持「该达人主页全部视频」（旧口径）。
    返回：
      {ok, msg, ad_id, is_live, marketing_goal, aweme,
       videos: [{item_id,title,url,video_id,cover,product_id,product_ids,...}],
       filtered: bool, product_ids: [int], note: str}
    """
    r = resolve_aweme(adv, ad_id)
    aweme = None
    if r.get("ok"):
        aweme = {"aweme_id": r["aweme_id"], "show_id": r["show_id"],
                 "name": r["name"], "from": r["from"]}
    base = {"ok": False, "msg": "", "ad_id": int(ad_id),
            "is_live": bool(r.get("is_live")),
            "marketing_goal": r.get("marketing_goal") or "",
            "aweme": aweme, "videos": [], "filtered": False,
            "product_ids": [], "note": ""}
    if not r.get("ok"):
        base["msg"] = r.get("msg") or "解析本计划达人失败"
        return base

    is_live = bool(r.get("is_live"))
    pids = []
    for x in (r.get("product_ids") or []):
        try:
            p = int(x)
        except Exception:
            p = 0
        if p and p not in pids:
            pids.append(p)

    if (not is_live) and pids:
        out, seen, err = [], {}, ""
        for pid in pids:
            v = list_videos(adv, r["aweme_id"], product_id=pid,
                            pages=pages, want=want)
            if v.get("msg"):
                err = err or v["msg"]
            for x in (v.get("videos") or []):
                try:
                    iid = int(x.get("item_id") or 0)
                except Exception:
                    iid = 0
                if not iid:
                    continue
                if iid in seen:
                    if pid not in seen[iid]["product_ids"]:
                        seen[iid]["product_ids"].append(pid)
                    continue
                it = dict(x)
                it["product_id"] = pid
                it["product_ids"] = [pid]
                seen[iid] = it
                out.append(it)
        if err and not out:
            err = "已解析到达人«%s»，但拉取 TA 的抖音号视频失败：%s" % (
                r.get("name") or r.get("show_id") or r["aweme_id"], err)
        base.update({
            "ok": (not err) or bool(out),
            "msg": err,
            "filtered": True,
            "product_ids": pids,
            "videos": out,
            "note": ("只显示本计划绑定商品的挂车视频（本计划 %d 个商品）；"
                     "本地上传 / 素材库不受此限制" % len(pids)),
        })
        if not out and not err:
            base["msg"] = "这个达人主页里没有本计划商品的挂车视频"
        return base

    # 直播计划 / 商品未知：保留「该达人主页全部视频」的旧口径
    v = list_videos(adv, r["aweme_id"], pages=pages, want=want)
    msg = v.get("msg") or ""
    if not v.get("ok") and not v.get("videos"):
        msg = "已解析到达人«%s»，但拉取 TA 的抖音号视频失败：%s" % (
            r.get("name") or r.get("show_id") or r["aweme_id"], msg or "未知错误")
    base.update({"ok": bool(v.get("ok")), "msg": msg,
                 "videos": v.get("videos") or []})
    if not is_live:
        base["note"] = "计划详情里没有读到商品绑定，暂显示达人主页全部视频"
    return base


# ---------------- 挂素材 ----------------
def add(adv, ad_id, items=None, video_ids=None, aweme_ids=None,
        video_cover_ids=None, product_id=None, item_pairs=None,
        image_mode="VIDEO_VERTICAL", verify=True, sleep=0):
    """追加视频素材（幂等）。返回 {ok, msg, before, after, added}。

    v3.7.3：一次能挂两种素材，且商品/直播计划自动走各自字段：
      aweme_ids       抖音号首页视频的 19 位数字 id（aweme_item_id）
      video_ids       本地上传来的字符串 id（v0300… / v02c8…）
      video_cover_ids 可选，与 video_ids 一一对应；不传就由平台自动生成封面
                      （实测上传接口只返 video_id + material_id，不返 cover id；
                        material/add 文档里 video_cover_id 未标必填，只有
                        product_id 和设定 title 时才是必填）

    ⚠️ 幂等判断必须分两套：首页视频比 aweme_item_id，本地视频比 video_id。
       之前只比 aweme_item_id，本地上传的素材（aweme_item_id 恒 0）永远判成
       「没挂过」，每次重试都重复堆一条。
    ⚠️ image_mode 传抖音号视频/本地上传视频时**必须竖版**，传横版会被静默过滤。
    """
    # v3.7.12：支持「每条视频带自己的 product_id」（推商品计划多商品时各挂各的商品）。
    #   兼容旧入参：aweme_ids=[id,...] / items=[id,...]（统一挂到计划默认商品）
    #   新增 item_pairs=[{item_id, product_id}, ...]
    pairs = []

    def _pairs_of(seq):
        for x in (seq or []):
            if isinstance(x, dict):
                try:
                    iid = int(x.get("item_id") or x.get("aweme_item_id") or 0)
                except Exception:
                    iid = 0
                try:
                    pid = int(x.get("product_id") or 0)
                except Exception:
                    pid = 0
                if iid:
                    pairs.append((iid, pid))
            else:
                try:
                    iid = int(x)
                except Exception:
                    iid = 0
                if iid:
                    pairs.append((iid, 0))

    _pairs_of(aweme_ids)
    _pairs_of(items)
    _pairs_of(item_pairs)
    _seen = set()
    aweme_pairs = []
    for iid, pid in pairs:
        if iid in _seen:
            continue
        _seen.add(iid)
        aweme_pairs.append((iid, pid))
    video_ids = [str(x) for x in (video_ids or []) if x]
    if not aweme_pairs and not video_ids:
        return {"ok": False, "msg": "没有可挂的视频 id"}

    try:
        s = snap(adv, ad_id)
    except Exception as e:
        return {"ok": False, "msg": str(e)[:120]}

    is_live = bool(s.get("is_live"))
    pid0 = int(product_id or s.get("product_id") or 0)
    plan_pids = [int(x) for x in (s.get("product_ids") or []) if str(x).isdigit()]
    if pid0 and pid0 not in plan_pids:
        plan_pids = [pid0] + plan_pids
    # 商品计划挂素材必须带 product_id（漏了报 40000「系统开小差啦」）；直播计划不需要
    if not is_live and not pid0:
        return {"ok": False, "msg": "计划里读不到 product_id，无法挂素材"}
    # 显式指定了商品就必须是本计划的商品，否则平台必然挂不上，提前挡掉
    bad = [(iid, pid) for iid, pid in aweme_pairs
           if pid and plan_pids and pid not in plan_pids]
    if not is_live and bad:
        return {"ok": False, "msg": (
            "这些视频挂车的商品不属于本计划绑定商品，平台不允许挂：%s" %
            ", ".join(str(p) for _, p in bad[:5]))}

    # 幂等去重：两套编号各比各的
    ex_items = s.get("items") or []
    ex_vids = s.get("video_ids") or []
    add_aweme_pairs = [(iid, pid) for iid, pid in aweme_pairs if iid not in ex_items]
    add_vids = [v for v in video_ids if v not in ex_vids]
    if not add_aweme_pairs and not add_vids:
        return {"ok": True, "msg": "这些视频已经在计划里了，无需重复挂",
                "is_live": is_live,
                "before": ex_items + ex_vids, "after": ex_items + ex_vids,
                "added": [], "snap": s}

    flat_aweme = [iid for iid, _ in add_aweme_pairs]
    groups = {}
    for iid, pid in add_aweme_pairs:
        gp = pid0 if is_live else (pid or pid0)
        groups.setdefault(gp, []).append(iid)

    def _group_mats(ids, vids_):
        out = []
        for x in ids:
            out.append({"image_mode": image_mode, "aweme_item_id": x})
        for i, v in enumerate(vids_):
            m = {"image_mode": image_mode, "video_id": v}
            # video_cover_ids 与 video_ids 按位对应；给不全就不给，别错位
            if video_cover_ids and i < len(video_cover_ids) and video_cover_ids[i]:
                m["video_cover_id"] = video_cover_ids[i]
            out.append(m)
        return out

    body = {"advertiser_id": int(adv), "ad_id": int(ad_id)}
    if is_live:
        # 直播计划：programmatic_creative_media_list 在**请求体顶层**
        body["programmatic_creative_media_list"] = {
            "video_material": _group_mats(flat_aweme, add_vids)}
    else:
        mpcl = []
        for gp, ids in groups.items():
            mpcl.append({"product_id": gp,
                         "video_material": _group_mats(ids, [])})
        if add_vids:
            # 本地/素材库视频不是挂车视频，挂到计划默认商品
            mpcl.append({"product_id": pid0,
                         "video_material": _group_mats([], add_vids)})
        body["multi_product_creative_list"] = mpcl

    r = _api().post(P_ADD, body)
    ok = r.get("code") == 0
    after_items, after_vids = ex_items, ex_vids
    if ok and verify:
        for _ in range(3):
            time.sleep(2)
            try:
                a = snap(adv, ad_id)
                after_items, after_vids = a.get("items") or [], a.get("video_ids") or []
            except Exception:
                continue
            if all(x in after_items for x in flat_aweme) and \
               all(v in after_vids for v in add_vids):
                break
    got = ok and all(x in after_items for x in flat_aweme) and \
          all(v in after_vids for v in add_vids)
    if sleep:
        time.sleep(sleep)
    return {"ok": got, "code": r.get("code"),
            "msg": str(r.get("message") or "")[:160],
            "is_live": is_live,
            "before": ex_items + ex_vids, "after": after_items + after_vids,
            "added": [x for x in flat_aweme if x in after_items] +
                     [v for v in add_vids if v in after_vids],
            "snap": s}


# ---------------- 本地上传视频 ----------------
def upload_video(adv, file_path=None, file_bytes=None, filename=None,
                 is_aigc=False, timeout=180):
    """上传本地 mp4 到千川素材库，同时把首帧截图上传成图片素材，返回封面 id。

    v3.7.3 实测打通（2026-12-05）：
      POST https://ad.oceanengine.com/open_api/2/file/video/ad/
      Content-Type: multipart/form-data; boundary=...
      advertiser_id + upload_type=UPLOAD_BY_FILE + video_signature(md5) + video_file

    ⚠️ 路径确实是 `/open_api/2/...`（不是 v1.0/qianchuan）。项目里曾记
       「千川应用调 /open_api/2/ 必 404/40002」——对**素材上传**这条是错的：
       实测鉴权通过、multipart 解析通过，只有文件规格不合规时报
       `40000 视频尺寸错误`（参数错，不是无权限）。
    ⚠️ 尺寸/码率不合规直接 40000「视频尺寸错误」，不细说哪里不对。竖版要求：
       宽高比 9:16，720*1280 ≤ 尺寸 ≤ 1440*2560，4s~300s，≤1000M。
       实测 768×768 / 1024×1024 / 1344×768（5:3）都会被拒。
    ⚠️ **video_cover_id 实际是必填**：只传 video_id 挂载报
       `40000 图片ID不支持传空`。而 video/get 只返回 poster_url（封面图 URL），
       不返回 cover id —— 所以必须由本函数顺手把首帧截图上传成图片素材，
       拿它返回的 data.id 当 video_cover_id。这一跳以前完全没记，是最容易卡死的地方。
    ⚠️ 上传后**不能立刻挂**：素材库有分钟级延迟，官方原话「上传素材后请勿立即
       获取并创建计划」，等 1~3 分钟。
    ⚠️ Python 3.13 已移除 cgi 模块，multipart 只能手拼 boundary。
    """
    import hashlib
    import urllib.request

    if file_bytes is None:
        if not file_path:
            return {"ok": False, "msg": "没给文件"}
        try:
            with open(file_path, "rb") as f:
                file_bytes = f.read()
        except Exception as e:
            return {"ok": False, "msg": "读文件失败：%s" % str(e)[:100]}
    if not file_bytes:
        return {"ok": False, "msg": "文件是空的"}

    fn = filename or (os.path.basename(file_path) if file_path else "upload.mp4")
    if not fn.lower().endswith((".mp4", ".mpeg", ".3gp", ".avi")):
        return {"ok": False, "msg": "只支持 mp4/mpeg/3gp/avi"}
    sig = hashlib.md5(file_bytes).hexdigest()
    tk = _api().token()

    up_fields = {"advertiser_id": int(adv), "upload_type": "UPLOAD_BY_FILE",
                 "video_signature": sig}
    if is_aigc:
        up_fields["is_aigc"] = True
    body = _mp_build(
        up_fields,
        "video_file", file_bytes, fn, "video/mp4", "----QCFormBoundary" + sig[:16])
    r = _mp_post("https://ad.oceanengine.com/open_api/2/file/video/ad/", body,
                 "----QCFormBoundary" + sig[:16], tk, timeout)
    if r is None:
        return {"ok": False, "msg": "上传视频请求失败（网络/超时）"}
    if r.get("code") != 0:
        msg = str(r.get("message") or "")[:200]
        tip = ""
        if "尺寸" in msg:
            tip = "；竖版要求 9:16、720*1280~1440*2560、4~300s、≤1000M"
        return {"ok": False, "code": r.get("code"), "msg": msg + tip}

    d = r.get("data") or {}
    vid = d.get("video_id") or ""
    # 顺手补封面：从素材库查 poster_url → 下载 → 上传成图片 → 拿 data.id
    cover_id, cover_msg = _upload_cover(adv, vid)
    return {"ok": True, "video_id": vid, "material_id": d.get("material_id"),
            "video_cover_id": cover_id, "cover_msg": cover_msg,
            "size": d.get("size"), "width": d.get("width"),
            "height": d.get("height"), "duration": d.get("duration"),
            "filename": fn, "signature": sig,
            "msg": "上传成功。素材库有分钟级延迟，等 1~3 分钟再挂"}


def _mp_build(fields, fname, fdata, ffilename, ftype, bnd):
    """拼 multipart 请求体"""
    parts = []
    for k, v in fields.items():
        parts.append(("--" + bnd + "\r\n"
                      + 'Content-Disposition: form-data; name="' + k + '"\r\n\r\n'
                      + str(v) + "\r\n").encode())
    parts.append(("--" + bnd + "\r\n"
                  + 'Content-Disposition: form-data; name="' + fname
                  + '"; filename="' + ffilename + '"\r\n'
                  + "Content-Type: " + ftype + "\r\n\r\n").encode())
    parts.append(fdata)
    parts.append(("\r\n--" + bnd + "--\r\n").encode())
    return b"".join(parts)


def _mp_post(url, body, bnd, token, timeout=180):
    """发 multipart POST，返回解析后的 JSON（失败返回 None）"""
    import urllib.request
    req = urllib.request.Request(
        url, data=body,
        headers={"Access-Token": token,
                 "Content-Type": "multipart/form-data; boundary=" + bnd},
        method="POST")
    try:
        return json.loads(urllib.request.urlopen(req, timeout=timeout).read().decode())
    except Exception as e:
        try:
            return json.loads(e.read().decode())
        except Exception:
            return None


def _upload_cover(adv, video_id, timeout=90):
    """把视频首帧截图上传成图片素材，返回 (cover_id, msg)。

    为什么必须做这一跳：`material/add` 挂本地上传视频时 **video_cover_id 必填**，
    只传 video_id 报 `40000 图片ID不支持传空`。而 video/get 只给 poster_url
    （封面图的 URL），不给 cover id —— 必须自己把图传上去换 id。
    失败不致命：返回空 cover_id，调用方降级成「只挂 video_id」（会失败但报错清楚）。
    """
    import hashlib
    import urllib.request
    if not video_id:
        return "", "没有 video_id，跳过封面"
    try:
        r = _api().get("/open_api/v1.0/qianchuan/video/get/",
                       {"advertiser_id": int(adv), "page": 1, "page_size": 10,
                        "filtering": {"video_ids": [video_id]}})
        lst = (r.get("data") or {}).get("list") or []
        pu = (lst[0].get("poster_url") if lst else "") or ""
    except Exception as e:
        return "", "查封面失败：%s" % str(e)[:80]
    if not pu:
        return "", "素材库还没返回封面（延迟中），可稍后重试"
    try:
        img = urllib.request.urlopen(pu, timeout=30).read()
    except Exception as e:
        return "", "下封面失败：%s" % str(e)[:80]
    if not img:
        return "", "封面是空的"
    sig = hashlib.md5(img).hexdigest()
    bnd = "----QCImg" + sig[:16]
    body = _mp_build({"advertiser_id": int(adv), "upload_type": "UPLOAD_BY_FILE",
                      "image_signature": sig},
                     "image_file", img, "cover.png", "image/png", bnd)
    r2 = _mp_post("https://ad.oceanengine.com/open_api/2/file/image/ad/", body,
                  bnd, _api().token(), timeout)
    if r2 is None or r2.get("code") != 0:
        return "", "传封面失败：%s" % str((r2 or {}).get("message") or "网络错误")[:100]
    cid = (r2.get("data") or {}).get("id") or ""
    return cid, "" if cid else "封面接口没返回 id"


# ---------------- 批量挂素材 ----------------
def add_batch(adv, targets, aweme_ids=None, video_ids=None,
              video_cover_ids=None, verify=True, sleep=1.6, on_progress=None):
    """一次往多个计划挂同一批素材。

    targets: [{ad_id, product_id(可选), is_live(可选)}] —— 不传 is_live 就逐条读
    ⚠️ material/add 的 ad_id 是**单值 number，不接数组**。所以「批量」= 串行循环，
       不是一次请求挂多个计划。
    ⚠️ 千川是「开发者频控 + 接口总频控」双层，必须串行 + 间隔 1.5~2s，
       超了报 40110/40100。半途而废比慢更糟 —— 所以单条失败不整体中断。
    ⚠️ 每条都回读校验；批量入口绝不能只看 code=0 就报「全部成功」。
    """
    aweme_ids = [int(x) for x in (aweme_ids or []) if str(x).isdigit()]
    video_ids = [str(x) for x in (video_ids or []) if x]
    out, n_ok, n_fail, errors = [], 0, 0, []
    tgt = [t for t in (targets or []) if t and t.get("ad_id")]

    for i, t in enumerate(tgt):
        aid = int(t["ad_id"])
        try:
            res = add(adv, aid, aweme_ids=aweme_ids, video_ids=video_ids,
                      video_cover_ids=video_cover_ids,
                      product_id=t.get("product_id"), verify=verify)
        except Exception as e:
            res = {"ok": False, "msg": str(e)[:150], "is_live": t.get("is_live")}
        row = {"ad_id": aid, "name": t.get("name") or "",
               "ok": bool(res.get("ok")), "code": res.get("code"),
               "msg": res.get("msg") or "",
               # is_live 拿不到时回落到 target 里带的标记，别让前端显示成「?」
               "is_live": res.get("is_live") if res.get("is_live") is not None
                          else t.get("is_live"),
               "added": res.get("added") or []}
        out.append(row)
        if row["ok"]:
            n_ok += 1
        else:
            n_fail += 1
            errors.append({"ad_id": aid, "msg": row["msg"][:120]})
        if on_progress:
            try:
                on_progress(i + 1, len(tgt), row)
            except Exception:
                pass
        if i < len(tgt) - 1 and sleep:
            time.sleep(sleep)
    return {"ok": n_fail == 0, "n_ok": n_ok, "n_fail": n_fail,
            "n_total": len(tgt), "items": out, "errors": errors,
            "aweme_ids": aweme_ids, "video_ids": video_ids}


# ---------------- 列计划素材 / 删素材 ----------------
# v3.5.4：素材接口自带 fields 参数，可以直接取消耗指标和预览链接，
# 不用再单独调 report/material。字段名按文档 LONG_ID「获取全域投放计划下素材」。
MAT_FIELDS = [
    "stat_cost_for_roi2",                        # 整体消耗
    "total_order_settle_amount_for_roi2_1h",     # 净成交金额
    "total_order_settle_count_for_roi2_1h",      # 净成交订单数
    "total_prepay_and_pay_settle_roi2_1h",       # 净成交 ROI
    "total_pay_order_gmv_for_roi2",              # 整体成交金额
]

# v3.7.2 踩坑（用户报「追投抓不到素材」）：
#   `product_show_count_for_roi2` / `product_click_count_for_roi2` /
#   `product_convert_rate_for_roi2` 这三个字段**只有商品计划能查**
#   （v3.7.7 实测：全域商品计划 ✅、乘方商品计划 ✅，展示/点击/转化率都有值）。
#   直播计划带上它们 → 整批 40000「参数错误」→ infos=0 →
#   前端显示「该计划暂无可用素材」，而实际有 13 条视频素材。
#   所以拆成两组：核心组（全域/直播通用）+ 商品组（商品计划专用，按需追加）。
#   v3.7.7：调用方用 materials(product_plan=True/False/None) 显式声明，别再靠
#   「核心组报 40000 才补试」——商品计划用核心组查是成功的，永远补不到。
MAT_FIELDS_PROD = [
    "product_show_count_for_roi2",               # 整体展示次数（商品计划）
    "product_click_count_for_roi2",              # 整体点击次数（商品计划）
    "product_convert_rate_for_roi2",             # 整体转化率（商品计划）
]


# v3.7.5 乘方计划素材兜底。
# 素材接口 uni_promotion/ad/material/get/ 官方标题是《获取全域投放计划下素材》
# （doc_id=LONG_ID），**乘方计划不适用**：实测固定返回 400153
# 「请求参数设置错误」。乘方只有计划详情接口可用，素材从详情里读。
# 官方字段依据 doc_id=LONG_ID《获取全域&乘方投放计划详情》应答字段：
#   data.programmatic_creative_media_list.video_material[]   程序化创意视频素材
#   data.multi_product_creative_list[].video_material[]      乘方商品计划素材
# ⚠️ 详情文档里 programmatic_creative_media_list 是 data 的**顶层**字段（docs/01
#    第 1610 行同样写 data.programmatic_creative_media_list）；而新建乘方直播计划
#    （doc_id=LONG_ID）的**请求体**把同一结构放在 creative_setting 下。
#    线上个别乘方计划详情会按建计划口径带回 creative_setting，所以两处都读、
#    去重，顶层优先——不猜字段，两个来源都有官方出处。
def _detail_media_nodes(d):
    """ad/detail data 里所有「程序化创意」节点（顶层优先，再兼容 creative_setting）。"""
    nodes = []
    pg = d.get("programmatic_creative_media_list")
    if isinstance(pg, dict):
        nodes.append(pg)
    cs = d.get("creative_setting")
    if isinstance(cs, dict):
        cs_pg = cs.get("programmatic_creative_media_list")
        if isinstance(cs_pg, dict):
            nodes.append(cs_pg)
    return nodes


def _detail_materials(d, with_stats=True, lib_map=None, max_n=100):
    """从 ad/detail 的 data 抽视频素材，结构对齐 materials() 的 materials 行。

    detail 不带素材级指标，stats 全 0，行上标 from_detail=True。
    id 仍按 v3.5.7 的约定转字符串（19 位 > 2^53，JSON 数字到前端会被截断）。
    """
    vms = []
    for node in _detail_media_nodes(d):
        vms.extend(node.get("video_material") or [])
    # 乘方商品计划（overall_video）素材在 multi_product_creative_list 下
    for mp in d.get("multi_product_creative_list") or []:
        if isinstance(mp, dict):
            vms.extend(mp.get("video_material") or [])
    zero = {"cost": 0, "net_gmv": 0, "net_orders": 0, "net_roi": 0,
            "gmv": 0, "show": 0, "click": 0, "cvr": 0}
    rows, seen = [], set()
    for vm in vms:
        if not isinstance(vm, dict):
            continue
        try:
            iid = int(vm.get("aweme_item_id") or 0)
        except Exception:
            iid = 0
        vid = str(vm.get("video_id") or "")
        if not iid and not vid:
            continue
        # 同一个视频可能同时带 aweme_item_id 和 video_id，也可能在多个素材位重复出现
        key = ("aweme", str(iid)) if iid else ("video", vid)
        if key in seen:
            continue
        seen.add(key)
        rec = (lib_map or {}).get(str(iid)) if iid else {}
        rec = rec or {}
        rows.append({
            "material_id": None,
            "item_id": str(iid) if iid else None,
            "video_id": vid,
            "title": rec.get("title") or "",
            "status": "DELIVERY_OK",
            "select_type": "PROGRAMMATIC",
            "audit": "",
            "image_mode": vm.get("image_mode") or "",
            "url": rec.get("url") or "",
            "cover": rec.get("cover") or "",
            "cover_url": rec.get("cover") or "",
            "duration": rec.get("duration") or 0,
            "from_detail": True,
            "stats": dict(zero) if with_stats else {},
        })
        if len(rows) >= max_n:
            break
    return rows


def materials(adv, ad_id, max_n=100, start_date=None, end_date=None, with_stats=True,
              product_plan=None):
    """列计划素材，给出 material_id ↔ aweme_item_id 映射（删素材必须用 material_id）。

    with_stats=True 时一并返回素材级指标（stats）和预览链接（url）；
    指标只对「查询日期内有消耗的素材」返回，所以必须带 start_date/end_date。

    ⚠️ 2026-12-04 踩坑（用户报「明明有素材却显示没素材」）：
    material/get 只返回**自提素材**，程序化创意（系统自动拉取/智选）经常一条都不返回，
    返回里还可能夹杂 status=DELETED 的历史素材。所以这里补两步：
      1) 过滤 DELETED（已从计划里删掉的，留着只会让表格全是「—」）；
      2) 再用 ad/detail 的 multi_product_creative_list 兜底补齐缺失的 aweme_item_id，
         指标为 0（detail 不带素材级数据），但至少「有素材」这件事能显示对。

    v3.7.5（2026-12-06，乘方直播计划素材页空）：乘方计划调全域素材接口会报
    400153（且该错误是**间歇性**的）。处理：400153 先原样重试一次；仍失败 /
    一条素材都没拿到时，统一用 ad/detail 的 programmatic_creative_media_list
    兜底（官方字段，doc_id=LONG_ID）；乘方详情也取不到素材时返回
    ok=False + 明确 msg，前端必须把 msg 显示出来，不能当「暂无素材」。

    v3.7.7（2026-12-06，用户报「推商品抽屉素材展示/点击/转化率没数据」）：
    这三个指标 product_show_count_for_roi2 / product_click_count_for_roi2 /
    product_convert_rate_for_roi2（MAT_FIELDS_PROD）**只有商品计划**能查，
    直播计划带上整批 40000。所以字段组必须由调用方按计划类型显式声明：
      product_plan=True  → 商品计划，直接带三个商品字段（展示/点击/转化率才有值）
      product_plan=False → 直播计划，只带核心组（带商品组会 40000）
      product_plan=None  → 兼容老调用方：只带核心组，报 40000 时才补试商品组
    ⚠️ 根因：v3.7.2 的「补试商品组」只在核心组报 40000 时触发，而商品计划
    用核心组查是**成功**的（code=0，只是 stats 里没有那三个字段），永远走不到
    补试分支 → 前端 st.get(...) 恒 0。不是详情兜底覆盖，也不是前端取错字段。
    """
    out, page, api_err = [], 1, ""
    # v3.7.2：核心组字段全域/直播通用；v3.7.7 起按调用方声明的计划类型选字段组。
    fields_now = (list(MAT_FIELDS) + MAT_FIELDS_PROD) if product_plan else list(MAT_FIELDS)
    prod_on = bool(product_plan)     # 当前请求是否带商品组字段
    prod_rejected = False             # 带商品组被 40000 拒过 → 不再尝试商品组
    prod_tried = False                # product_plan=None 的旧兜底只试一次
    # v3.7.5：400153（请求参数设置错误）是千川侧**间歇性**报的，同样参数过一会儿/重试
    # 就好了（用户 15:17 报障，15:42 连续 4 次全部正常）。所以先原样重试一次，
    # 别把一次抖动当成「乘方不支持素材接口」直接打详情兜底。
    retried_400153 = False
    while page <= 5:
        q = {
            "advertiser_id": int(adv), "ad_id": int(ad_id), "material_type": "ALL",
            "page": page, "page_size": 100,
            "filtering": {"material_type": "VIDEO", "material_status": "ALL"},
        }
        if with_stats:
            q["fields"] = fields_now
            if start_date and end_date:
                q["filtering"]["start_date"] = start_date
                q["filtering"]["end_date"] = end_date
            q["order_type"] = "DESC"
            q["order_field"] = "stat_cost_for_roi2"
        r = _api().get(P_MAT_GET, q)
        if r.get("code") != 0:
            msg = str(r.get("message") or "")
            # v3.7.5：400153 原样重试一次（同参数），仍失败再走下方 ad/detail 兜底。
            if not retried_400153 and r.get("code") == 400153:
                retried_400153 = True
                time.sleep(0.8)
                continue
            _param_err = ("参数错误" in msg or r.get("code") == 40000)
            # v3.7.7：商品计划被误判成直播计划（或反之）时退回核心组重查一次。
            # 带商品组查直播计划会整批 40000；直播计划用核心组是能成功的，
            # 所以这里只可能是「类型判错」，退回去不会丢素材。
            if page == 1 and prod_on and _param_err:
                prod_on, prod_rejected = False, True
                fields_now = list(MAT_FIELDS)
                r = _api().get(P_MAT_GET, {**q, "fields": list(MAT_FIELDS)})
                if r.get("code") != 0:
                    api_err = "%s %s" % (r.get("code"), str(r.get("message") or "")[:90])
                    break
            # v3.7.2 旧兜底（product_plan=None 时保留）：不知道计划类型，核心组
            # 报 40000 再补试一次商品组。反过来不行 —— 直播计划带商品组整批 40000。
            elif page == 1 and not prod_on and not prod_rejected and not prod_tried and _param_err:
                prod_tried = True
                r2 = _api().get(P_MAT_GET, {**q, "fields": list(MAT_FIELDS) + MAT_FIELDS_PROD})
                if r2.get("code") == 0:
                    prod_on, fields_now = True, list(MAT_FIELDS) + MAT_FIELDS_PROD
                    r = r2
                else:
                    api_err = "%s %s" % (r.get("code"), msg[:90])
                    break
            else:
                api_err = "%s %s" % (r.get("code"), msg[:90])
                break
        d = r.get("data") or {}
        infos = d.get("ad_material_infos") or []
        for x in infos:
            vm = ((x.get("material_info") or {}).get("video_material") or {})
            st = x.get("stats_info") or {}
            # v3.5.7：接口**不返回** url（踩坑：video_material 只有 aweme_item_id /
            # cover_image / material_id / title / video_duration / video_id）。
            # 能拿到的是封面图（带签名、会过期，必须服务端代理）和 video_id。
            # 所以前端「预览」= 显示封面 + 跳抖音原视频页，不硬拼不存在的 mp4 直链。
            cover = vm.get("cover_image") or {}
            # v3.5.7 精度坑：aweme_item_id / material_id 是 19 位整数（>2^53），
            # 直接 JSON 数字传给前端会被 JS 截断成 ...523000，拼出来的抖音链接
            # 指向不存在的视频。**必须转成字符串**再返回。
            _iid = vm.get("aweme_item_id")
            _mid = vm.get("material_id")
            item = {
                "material_id": str(_mid) if _mid is not None else None,
                "item_id": str(_iid) if _iid is not None else None,
                "video_id": vm.get("video_id") or "",
                "title": vm.get("title") or "", "status": x.get("material_status") or "",
                "select_type": x.get("material_select_type") or "",
                "audit": x.get("audit_status") or "",
                "url": vm.get("url") or "",
                "cover": cover.get("image_url") or "",
                # v3.7.9：前端缩略图统一用 cover_url（保留 cover 兼容老前端）
                "cover_url": cover.get("image_url") or "",
                "width": cover.get("width") or 0,
                "height": cover.get("height") or 0,
                "duration": vm.get("video_duration") or 0,
            }
            if with_stats:
                item["stats"] = {
                    "cost": st.get("stat_cost_for_roi2") or 0,
                    "net_gmv": st.get("total_order_settle_amount_for_roi2_1h") or 0,
                    "net_orders": st.get("total_order_settle_count_for_roi2_1h") or 0,
                    "net_roi": st.get("total_prepay_and_pay_settle_roi2_1h") or 0,
                    "gmv": st.get("total_pay_order_gmv_for_roi2") or 0,
                    "show": st.get("product_show_count_for_roi2") or 0,
                    "click": st.get("product_click_count_for_roi2") or 0,
                    "cvr": st.get("product_convert_rate_for_roi2") or 0,
                }
            out.append(item)
        pi = d.get("page_info") or {}
        if not infos or (not pi.get("has_more") and page >= (pi.get("total_page") or 1)) or len(out) >= max_n:
            break
        page += 1
        time.sleep(0.4)

    # 已删除的素材不展示（会在表格里堆一排「—」，用户以为计划坏了）
    alive = [x for x in out if str(x.get("status") or "").upper() != "DELETED"]
    n_deleted = len(out) - len(alive)

    # ad/detail 兜底：只在 material/get 一条可用素材都没返回时才做。
    # 用户报的正是「明明有素材却显示没素材」——这种情况下补一次 detail 就能救回来。
    # 反过来，如果 material/get 已经给了素材，就别再白调一次 detail（这接口限频，40100 很常见）。
    if not alive:
        detail_data, detail_err = None, ""
        try:
            r = _api().get(P_DETAIL, {"advertiser_id": int(adv), "ad_id": int(ad_id)})
            if r.get("code") == 0:
                detail_data = r.get("data") or {}
            else:
                detail_err = "%s %s" % (r.get("code"), str(r.get("message") or "")[:70])
        except Exception as e:
            detail_err = str(e)[:70]

        # v3.7.5：先不管计划类型，统一用详情里的素材字段救一次：
        #   - 乘方计划：官方素材接口只服务全域，详情 programmatic_creative_media_list
        #     是唯一素材来源（doc_id=LONG_ID）；
        #   - 全域计划：原兜底只认 aweme_item_id，会漏「只有 video_id」的素材库视频，
        #     这里统一用 _detail_materials（aweme / video_id 都认），字段完全对齐。
        lib_map = {}
        try:
            lib_map = {str(k): v for k, v in ((lib(adv) or {}).get("videos") or {}).items()}
        except Exception:
            lib_map = {}
        detail_rows = (_detail_materials(detail_data, with_stats=with_stats,
                                         lib_map=lib_map, max_n=max_n)
                       if isinstance(detail_data, dict) else [])
        if detail_rows:
            return {"ok": True, "msg": "", "materials": detail_rows[:max_n],
                    "n_deleted": 0, "from_detail": True}

        # 详情也取不到素材时：
        #   · 素材接口**报错**过（api_err 非空）→ 结构化错误，前端给明确提示，
        #     别再静默空数组（用户会以为计划真没素材）；
        #   · 素材接口本身成功、只是计划真没素材 → 保持 ok=True + 空列表（正常态）。
        # 乘方计划额外说明「不支持素材列表」，便于用户/客服判断。
        if api_err:
            is_cf = (isinstance(detail_data, dict)
                     and str(detail_data.get("adlab_scene") or "") == "1")
            head = ("乘方计划不支持素材列表（%s）" % api_err) if is_cf \
                else ("素材接口读取失败（%s）" % api_err)
            return {"ok": False,
                    "msg": (head + "；计划详情也未返回素材"
                            + (("：" + detail_err) if detail_err else "")),
                    "materials": [], "n_deleted": 0, "from_detail": False}

    return {"ok": True, "msg": api_err, "materials": alive, "n_deleted": n_deleted,
            "from_detail": bool(alive and alive[0].get("from_detail"))}


def remove(adv, ad_id, item_ids, verify=True):
    """按 aweme_item_id 从计划里删素材（只支持自提素材 CUSTOM，智选素材删不了）。

    注意：同一素材若在多号/多商品下在投，删除会同时生效（官方文档明示）。
    """
    # v3.5.7：item_id 现在统一是字符串（避免 JS 精度丢失），这里跟着统一成 str 比对，
    # 但调接口时 material_ids 仍要是数字。
    item_ids = [str(x).strip() for x in (item_ids or []) if str(x or "").strip()]
    if not item_ids:
        return {"ok": False, "msg": "没有要删的视频 id"}
    m = materials(adv, ad_id)
    if not m["ok"]:
        return {"ok": False, "msg": m["msg"]}
    alive = {str(x["item_id"]): x for x in m["materials"] if x.get("status") != "DELETED"}
    miss = [x for x in item_ids if x not in alive]
    if miss:
        return {"ok": False, "msg": "计划里没有这些在投素材：%s" % ", ".join(map(str, miss))}
    mids = [alive[x]["material_id"] for x in item_ids if alive[x].get("material_id")]
    if not mids:
        return {"ok": False, "msg": "素材没有 material_id，可能是智选素材，不支持删除"}
    if len(mids) > 100:
        return {"ok": False, "msg": "一次最多删除 100 个素材"}
    mids = [int(x) if str(x).isdigit() else x for x in mids]
    r = _api().post(P_MAT_DEL, {"advertiser_id": int(adv), "ad_id": int(ad_id),
                                "material_ids": mids})
    ok = r.get("code") == 0
    after = None
    if ok and verify:
        for _ in range(4):
            time.sleep(3)
            try:
                after = snap(adv, ad_id)["items"]
            except Exception:
                continue
            if all(str(x) not in {str(y) for y in after} for x in item_ids):
                break
        _aft = {str(y) for y in (after or [])}
        if after is None:
            ok = True          # 校验拉不到就别误判失败
        else:
            ok = all(x not in _aft for x in item_ids)
    return {"ok": ok, "code": r.get("code"), "msg": str(r.get("message") or "")[:120],
            "material_ids": mids, "removed": item_ids, "left": after}


# ---------------- 千川素材库视频（v3.7.3）----------------
# 用户原话：「现在是不是只能添加主页素材，素材库素材好像不行」—— 对。
# 之前 add() 只认 aweme_item_id（抖音主页视频），素材库的 video_id 挂不上。
# 千川 video/get 返回 data.list[]：
#   id=video_id（v02c8…）、material_id、poster_url（封面）、duration、
#   filename、image_mode、width/height、size、signature
# ⚠️ 返回 key 是 data.list，不是 video_list（另一个接口才叫 video_list，别混）。
def lib_videos(adv, page=1, size=30, keyword=""):
    """千川素材库视频列表。只读，带封面/时长/文件名，供选素材用。"""
    p = {"advertiser_id": int(adv), "page": max(1, int(page)),
         "page_size": min(max(int(size), 1), 100)}
    r = _api().get(P_LIB_VIDEOS, p)
    if r.get("code") != 0:
        return {"ok": False, "code": r.get("code"),
                "msg": str(r.get("message") or "")[:160], "videos": []}
    d = r.get("data") or {}
    lst = d.get("list") or []
    kw = str(keyword or "").strip().lower()
    out = []
    for x in lst:
        vid = str(x.get("id") or "")
        if not vid:
            continue
        fn = x.get("filename") or ""
        if kw and kw not in fn.lower():
            continue
        out.append({
            "video_id": vid,
            "material_id": str(x.get("material_id") or ""),
            "filename": fn,
            "duration": round(float(x.get("duration") or 0), 1),
            "cover": x.get("poster_url") or "",
            # v3.7.9：统一封面字段名（前端 <img> 直接用 cover_url）
            "cover_url": x.get("poster_url") or "",
            "image_mode": x.get("image_mode") or "VIDEO_VERTICAL",
            "width": x.get("width"),
            "height": x.get("height"),
            "create_time": x.get("create_time") or "",
        })
    pi = d.get("page_info") or {}
    return {"ok": True, "videos": out,
            "page": page, "has_more": bool(pi.get("has_more")),
            "total": pi.get("total_number") or len(out)}


# ---------------- 本地视频 id 库 ----------------
def lib_path(adv):
    return os.path.join(SNAP_DIR, "aweme_items_%s.json" % adv)


def lib(adv):
    try:
        with open(lib_path(adv), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"updated": "", "awemes": {}}


def save_lib(adv, d):
    d["updated"] = time.strftime("%Y-%m-%d %H:%M")
    p = lib_path(adv)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)


def harvest(adv, ad_ids=None, limit=400, sleep=0.5):
    """扫计划详情，把「达人 → 投过的视频 id」攒进本地库"""
    if ad_ids is None:
        p = os.path.join(SNAP_DIR, "plans_%s.json" % adv)
        try:
            with open(p, encoding="utf-8") as f:
                ad_ids = list(json.load(f).keys())
        except Exception:
            ad_ids = []
    d = lib(adv)
    n_ok, n_item, errs = 0, 0, []
    for aid in [str(x) for x in ad_ids][:limit]:
        try:
            s = snap(adv, aid)
        except Exception as e:
            errs.append("%s:%s" % (aid, str(e)[:40]))
            time.sleep(1.5)
            continue
        if s["items"]:
            key = str(s.get("aweme_uid") or s.get("show_id") or "unknown")
            rec = d["awemes"].setdefault(key, {"name": s.get("aweme_name") or "",
                                               "show_id": s.get("show_id") or "",
                                               "items": []})
            rec["name"] = rec.get("name") or s.get("aweme_name") or ""
            rec["show_id"] = rec.get("show_id") or s.get("show_id") or ""
            have = set(rec["items"])
            for it in s["items"]:
                if it not in have:
                    rec["items"].append(it)
                    have.add(it)
                    n_item += 1
            n_ok += 1
        time.sleep(sleep)
    save_lib(adv, d)
    return {"plans": len(ad_ids), "with_items": n_ok, "new_items": n_item, "errs": errs[:5],
            "awemes": len(d["awemes"])}


def find(adv, key):
    """按达人昵称/抖音号/抖音 uid 找已收集的视频"""
    d = lib(adv)
    k = str(key or "").strip()
    if not k:
        return []
    hits = []
    for uid, rec in (d.get("awemes") or {}).items():
        hay = " ".join([str(rec.get("name") or ""), str(rec.get("show_id") or ""), str(uid)])
        if k in hay:
            hits.append({"uid": uid, "name": rec.get("name"), "show_id": rec.get("show_id"),
                         "items": rec.get("items") or []})
    return hits


def list_videos(adv, aweme_id, product_id=None, pages=2, want=100):
    """列抖音号主页视频。aweme_id 传 uid（16 位），不是抖音号短号。

    product_id 传了就只返回带该商品锚点的视频（挂车视频，适合短视频带货）。
    返回 {"ok":bool,"msg":str,"videos":[{item_id,title,url,video_id,...}]}
    """
    api = _api()
    out, err, seen = [], None, set()
    # v3.7.13：官方分页是 cursor(首次不传)/count(默认30，1-50)，旧代码用文档外的 page/page_size，
    # 若被服务端忽略则永远只回 30 条且第 2 页重复。这里改官方游标翻页；
    # 万一平台对 cursor 返回错误，回退旧的 page 模式兜底（实测旧参数仍可用）。
    cursor = None
    for page in range(1, max(1, pages) + 2):
        b = {"advertiser_id": int(adv), "aweme_id": int(aweme_id),
             "count": 50}
        if cursor:
            b["cursor"] = cursor
        if product_id:
            b["filtering"] = {"product_id": int(product_id)}
        r = api.get(P_VIDEOS, b, host=api.AD_HOST)
        if r.get("code") != 0:
            err = "%s %s" % (r.get("code"), str(r.get("message"))[:100])
            break
        d = r.get("data") or {}
        lst = d.get("video_list") or []
        for x in lst:
            iid = int(x.get("aweme_item_id") or 0)
            if not iid or iid in seen:
                continue
            seen.add(iid)
            out.append({
                "item_id": iid,
                "title": x.get("title") or "",
                "url": x.get("url") or ("https://www.douyin.com/video/%d" % iid),
                "video_id": x.get("video_id") or "",
                "like": x.get("like_cnt"), "view": x.get("view_cnt"),
                "image_mode": x.get("image_mode") or "VIDEO_VERTICAL",
                # v3.7.9：官方 aweme/get 应答带封面（doc_id=LONG_ID），
                # 前端调控面板选素材要缩略图，这里补 cover/cover_url。
                "cover": x.get("video_cover_url") or "",
                "cover_url": x.get("video_cover_url") or "",
                "width": x.get("width") or 0,
                "height": x.get("height") or 0,
                "duration": x.get("duration") or 0,
                "material_id": str(x.get("material_id") or "") or "",
            })
        pi = d.get("page_info") or {}
        nxt = pi.get("cursor")
        if not lst or not nxt or len(out) >= want:
            break
        cursor = nxt
        time.sleep(0.4)
    return {"ok": err is None, "msg": err or "", "videos": out}


# ---------------- CLI ----------------
def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--adv")
    ap.add_argument("--all", action="store_true", help="所有账户都扫一遍（配 cron 用）")
    ap.add_argument("--harvest", action="store_true", help="扫计划建本地视频库")
    ap.add_argument("--find", help="按达人昵称/抖音号查已收集的视频")
    ap.add_argument("--list", dest="ls", help="列某个抖音号（uid）主页视频")
    ap.add_argument("--product", help="配合 --list：只看带该商品锚点的视频")
    ap.add_argument("--add", nargs=2, metavar=("AD_ID", "LINK_OR_ID"), help="给计划挂素材")
    ap.add_argument("--remove", nargs=2, metavar=("AD_ID", "ITEM_ID"), help="从计划删素材")
    ap.add_argument("--materials", help="列计划素材（含 material_id 与状态）")
    ap.add_argument("--snap", help="看计划现有素材")
    a = ap.parse_args()

    if a.all:
        import acct
        for c in acct.all():
            try:
                r = harvest(c["adv"])
            except Exception as e:
                r = {"err": str(e)[:80]}
            print("%s %s" % (c["short"], json.dumps(r, ensure_ascii=False)))
            time.sleep(2)
        return
    if not a.adv:
        ap.error("--adv 必填，或用 --all")

    if a.harvest:
        print(json.dumps(harvest(a.adv), ensure_ascii=False))
    elif a.ls:
        r = list_videos(a.adv, a.ls, product_id=a.product)
        if not r["ok"]:
            sys.exit("列视频失败：%s" % r["msg"])
        print("共 %d 条" % len(r["videos"]))
        for v in r["videos"]:
            print("%s  %s" % (v["item_id"], v["title"][:40]))
    elif a.find:
        for h in find(a.adv, a.find):
            print("%s（%s）%d 条：%s" % (h["name"], h["show_id"], len(h["items"]),
                                        ", ".join(str(x) for x in h["items"][:6])))
    elif a.snap:
        print(json.dumps(snap(a.adv, a.snap), ensure_ascii=False, indent=1))
    elif a.add:
        ids = parse_items(a.add[1])
        if not ids:
            sys.exit("没从「%s」里解析出视频 id" % a.add[1])
        print(json.dumps(add(a.adv, a.add[0], ids), ensure_ascii=False))
    elif a.remove:
        ids = parse_items(a.remove[1]) or [int(x) for x in re.findall(r"\d{15,25}", a.remove[1])]
        print(json.dumps(remove(a.adv, a.remove[0], ids), ensure_ascii=False))
    elif a.materials:
        m = materials(a.adv, a.materials)
        print("ok" if m["ok"] else m["msg"])
        for x in m["materials"]:
            print("%s  %-28s %-12s mid=%s" % (x["item_id"], (x["title"] or "")[:26],
                                              x["status"], x["material_id"]))
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
