#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""素材审核理由（v3.5）。

之前一直以为「平台只返回 PASS/REJECT，不给拒审理由」，是错的。
官方有 `uni_promotion/ad/suggestion/` 接口，能拿到完整理由，粒度到「哪句话违规了」。

实测（2026-12-02）返回示例：
  audit_reason: ["您好，广告中不得涉及未成年人介绍、推销商品等，请修改，谢谢。 (广告视频画面、
  音频、视频字幕中存在"妈妈，再给我买点这个奶酪棒呗！"，出现未成年人推销...)"]

字段：
  audit_reason    string[]  审核建议（就是拒审/优化理由）
  desc            审核对象类型（视频 / 音频标题 / 视频标题 / 抖音主页视频标题）
  audit_platform  审核来源 AD / CONTENT
  material_id     素材ID
  product_id      商品ID
  video_material  {video_id, aweme_item_id, cover_image}
  related_video_material_id  标题类素材对应的视频素材ID

⚠️ 注意：
  1. 这个接口是 uni_promotion（全域）的命名，但**实测乘方计划也能调**（code=0）。
  2. **逐计划查，一次一个 ad_id**。13 条拒审素材 = 13 次请求，
     全量塞进主看板会拖慢首屏，所以做成「打开素材审核 tab 时才拉」的懒加载。
  3. 40100 是共享频控，并发最多 3 路。
"""
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import qc_api

SUGGESTION = "/open_api/v1.0/qianchuan/uni_promotion/ad/suggestion/"


def _one(adv, ad_id, retries=3):
    """拉单条计划的审核建议，返回 list"""
    params = {"advertiser_id": int(adv), "ad_id": int(ad_id),
              "page": 1, "page_size": 50}
    last = None
    for _ in range(retries):
        try:
            r = qc_api.get(SUGGESTION, params)
        except Exception as e:
            last = str(e)[:80]
            time.sleep(3)
            continue
        if r.get("code") == 0:
            out = []
            for x in (r.get("data") or {}).get("list") or []:
                rs = x.get("audit_reason") or []
                if isinstance(rs, str):
                    rs = [rs]
                out.append({
                    "material_id": str(x.get("material_id") or ""),
                    "desc": x.get("desc") or "",
                    "platform": x.get("audit_platform") or "",
                    "reason": " ".join([str(s) for s in rs if s]).strip(),
                    "video_id": ((x.get("video_material") or {}).get("video_id") or ""),
                    "aweme_item_id": ((x.get("video_material") or {}).get("aweme_item_id") or ""),
                })
            return [o for o in out if o["reason"] or o["material_id"]]
        last = "code=%s %s" % (r.get("code"), str(r.get("message"))[:70])
        if r.get("code") in (40100, 40110):
            time.sleep(4)
            continue
        break
    raise RuntimeError(last or "未知错误")


def reasons(pairs, max_workers=3):
    """批量拉审核理由。

    pairs: [(adv, ad_id)]  同一个 ad_id 只需一次
    返回 {"map": {ad_id: [ {desc, reason, material_id} ]}, "errors": [...]}
    """
    uniq = {}
    for adv, aid in pairs or []:
        try:
            uniq.setdefault(str(aid), (int(adv), str(aid)))
        except Exception:
            continue
    out, errors = {}, []
    lock = threading.Lock()

    def work(item):
        adv, aid = item
        try:
            rows = _one(adv, aid)
            with lock:
                out[aid] = rows
        except Exception as e:
            with lock:
                errors.append("%s: %s" % (aid, str(e)[:60]))

    if uniq:
        with ThreadPoolExecutor(max_workers=min(max_workers, len(uniq))) as ex:
            list(ex.map(work, list(uniq.values())))
    return {"map": out, "errors": errors}
