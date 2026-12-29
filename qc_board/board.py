#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""千川投放看板 · 简版
只用 Python 标准库，无第三方依赖。
数据来源：千川 open_api 实时拉取（分时 + 近7日），带 3 分钟缓存。
"""
import os
import re
import sys
import io
import json
import time
import hmac
import hashlib
import secrets
import html as _html
import zipfile
import threading
import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
# HERE 必须排在最前：否则 import qc_api 会解析到 qc_deploy/qc 那份（本机没有 token.json）
if HERE not in sys.path:
    sys.path.insert(0, HERE)
for _p in (os.path.join(HERE, "..", "qc_deploy", "qc"), "/opt/qc_monitor/qc"):
    if os.path.isdir(_p) and _p not in sys.path:
        sys.path.append(_p)
import qc_api  # noqa: E402
import acct  # noqa: E402
import ops as qc_ops  # noqa: E402
import quiet_hours  # noqa: E402  飞书推送静默时段（board.json 的 feishu_quiet）


def _brand_guard():
    """品牌完整性校验（运行期，不只是安装时）。

    「油墩子千川投放助手」的名称、logo 与宠物形象为品牌保留项。部署方装了包之后
    把网页上的名字改掉、换掉 logo、删掉宠物，是这条最容易被绕过的路径 ——
    所以每次进程启动都校验一次，不完整就拒绝启动。
    校验逻辑在 qc/brand.py（install.sh 也调它）；模块缺失时放行并告警，
    避免开发环境（只跑 board 不跑 qc）被卡住。
    """
    try:
        import brand
    except Exception as e:                     # 源码模式下可能没有 qc 目录
        sys.stderr.write("[brand] 跳过品牌校验：%s\n" % e)
        return
    try:
        brand.guard(quiet=True)
    except SystemExit:
        sys.stderr.write("✗ 品牌校验未通过，服务拒绝启动。若你是部署方，"
                         "请恢复原始的「油墩子千川投放助手」名称、logo 与宠物形象。\n")
        raise

SNAP_DIR = os.environ.get("QC_BOARD_SNAP") or os.path.join(HERE, "monitor")
CONF_PATH = os.environ.get("QC_BOARD_CONF") or os.path.join(HERE, "board.json")
WEB_DIR = os.environ.get("QC_BOARD_WEB") or os.path.join(HERE, "web")
# pet.js 是 ~40MB 的桌宠脚本；GET /pet.js 必须按块流式发送，不能整文件 read()。
PET_JS_CHUNK_BYTES = 64 * 1024
# 按天归档（qc/archive.py 每天写）与导出台账：导出只给「还没导过 / 已被重刷改动过」的日期，
# 所以反复点导出不会在硬盘上堆重复数据
def _pick_archive_dir():
    """归档目录：显式 env > 快照目录的兄弟目录 > 线上固定路径。
    只按 env 取过一次坑：测试进程没带 QC_BOARD_SNAP，结果指到了不存在的 board/daily。"""
    cands = [os.environ.get("QC_ARCHIVE_DIR"),
             os.path.join(os.path.dirname(SNAP_DIR), "daily"),
             "/opt/qc_monitor/qc/daily"]
    for c in cands:
        if c and os.path.isdir(c):
            return c
    return cands[1]


ARCHIVE_DIR = _pick_archive_dir()
EXPORT_LEDGER = os.environ.get("QC_EXPORT_LEDGER") or os.path.join(os.path.dirname(ARCHIVE_DIR),
                                                                 "export_ledger.json")

REP = "/open_api/v1.0/qianchuan/report/uni_promotion/data/get/"
PLAN_LIST = "/open_api/v1.0/qianchuan/uni_promotion/list/"
AD_DETAIL = "/open_api/v1.0/qianchuan/uni_promotion/ad/detail/"

# ── v3.0 乘方 / 全域双 topic ────────────────────────────────────────────
# 官方把乘方做成独立 data_topic，不是全域的参数升级。两者数据互不重叠，
# 相加才是账户全部（11-26 实测：1601.10 + 398.90 = 2000.00）。
TOPIC_UNI = "SITE_PROMOTION_PRODUCT_AD"      # 全域 · 商品-计划数据
TOPIC_CF = "OVERALL_ROI_PRODUCT_PROJECT"     # 乘方 · 商品-计划数据
SCENES = ("uni", "cf")
# ⚠️ 两个 topic 的「整体消耗」字段名不同，照搬 stat_cost 去拉乘方只会拿到 0，还不报错
COST_OF = {"uni": "stat_cost", "cf": "stat_cost_for_roi2"}

# ── 直播板块专属 topic（独立于商品投放的两套）────────────────────────────
# 一个抖音号在一个场景下只有一条直播计划，全域与乘方互斥，所以「抖音号级」即计划级。
TOPIC_LIVE_UNI = "SITE_PROMOTION_POST_DATA_LIVE"   # 全域 · 直播（按天，无小时维度）
TOPIC_LIVE_CF = "OVERALL_ROI_LIVE_AWEME"           # 乘方 · 直播（可分时）
# 全域直播必须带 anchor_id 维度 + 三个 filter；乘方直播消耗字段是综合成本（含佣金）
LIVE_COST_OF = {"uni": "stat_cost_for_roi2_fork", "cf": "stat_cost_for_overall_roi2"}

# 两个 topic 都支持的指标（消耗字段单独拼，因为名字不一样）
MET_BASE = [
    "total_pay_order_gmv_include_coupon_for_roi2",
    "total_prepay_and_pay_order_roi2",
    "total_pay_order_count_for_roi2",
    # v2.2 净成交（字段带 _1h 后缀，实测可用）
    "total_order_settle_amount_for_roi2_1h",
    "total_order_settle_count_for_roi2_1h",
    "total_prepay_and_pay_settle_roi2_1h",
    "total_cost_per_pay_order_settle_for_roi2_1h",
    # 7 日结算
    "total_order_settle_amount_for_roi2_7d",
    "total_order_settle_count_for_roi2_7d",
    "total_prepay_and_pay_settle_roi2_7d",
    # v3.0 乘方口径（全域 topic 也返回这三个字段，但值恒为 0）
    "total_prepay_and_pay_settle_overall_roi2_1h",     # 综合营销ROI
    "stat_cost_for_overall_roi2",                      # 综合成本 = 消耗 + 佣金
    "shop_estimated_comission_cost",                   # 预估达人佣金
]
MET = ["stat_cost"] + MET_BASE      # 兼容旧引用

def _accounts():
    """账户清单来自 config/accounts.json（唯一配置源，网页上改完立即生效）"""
    try:
        return acct.all()
    except Exception as e:
        sys.stderr.write("[acct] %s\n" % e)
        return []


CACHE = {"at": 0, "data": None, "err": None, "busy": False, "ranges": {}}
OPS_LIVE = {}           # adv → {at, data}：批量操作页的计划级实时数据缓存
LOCK = threading.Lock()
BUILD_LOCK = threading.Lock()
TTL = 180
TTL_HIS = 600            # 历史区间不常变，缓存久一点，少打接口
LOCAL_TTL = 1800         # 本地归档拼出来的数据基本不变，缓存半小时

RANGES = {
    "today":  ("今天", 0),
    "yday":   ("昨天", 1),
    "before": ("前天", 2),
    "d7":     ("近 7 天", 7),
    "d30":    ("近 30 天", 30),
    "month":  ("本月", None),
}
SINGLE_RANGES = ("today", "yday", "before")
MAX_SPAN = 366          # 自定义区间最长一年，再长平台也拉不出来


def _parse_rng(rng):
    """归一化 ?range= ：today / yday / d7 … 或 c:2026-11-01:2026-11-10

    自定义区间的合法 key 就是 "c:<起>:<止>"，直接当缓存键用。
    非法、倒置、超出今天、超过 366 天都在这里纠正，后面代码不用再判。
    """
    s = (rng or "today").strip().lower()
    if s in RANGES:
        return s
    if s.startswith("c:"):
        p = s.split(":")
        if len(p) == 3:
            try:
                d0 = datetime.datetime.strptime(p[1], "%Y-%m-%d")
                d1 = datetime.datetime.strptime(p[2], "%Y-%m-%d")
            except Exception:
                return "today"
            if d1 < d0:
                d0, d1 = d1, d0
            today = datetime.datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
            if d1 > today:
                d1 = today
            if d0 > today:
                d0 = today
            if (d1 - d0).days > MAX_SPAN:
                d0 = d1 - datetime.timedelta(days=MAX_SPAN)
            return "c:%s:%s" % (d0.strftime("%Y-%m-%d"), d1.strftime("%Y-%m-%d"))
    return "today"


def _range(rng):
    """区间 → 起止时间。单日为 True（曲线按小时），多日为 False（曲线按天）"""
    now = datetime.datetime.now()
    key = _parse_rng(rng)

    if key.startswith("c:"):
        _, s0, s1 = key.split(":")
        start = datetime.datetime.strptime(s0, "%Y-%m-%d")
        last = datetime.datetime.strptime(s1, "%Y-%m-%d")
        end = last.replace(hour=23, minute=59, second=59)
        if last.date() == now.date():          # 结束日是今天 → 截到此刻
            end = now
        same_day = start.date() == last.date()
        label = ("%s" % start.strftime("%m-%d")) if same_day else \
                ("%s ~ %s" % (start.strftime("%m-%d"), last.strftime("%m-%d")))
        span = (last.date() - start.date()).days + 1
        return {
            "key": key, "label": label, "single": same_day,
            "start": start, "end": end,
            "start_s": start.strftime("%Y-%m-%d %H:%M:%S"),
            "end_s": end.strftime("%Y-%m-%d %H:%M:%S"),
            "days": [(start + datetime.timedelta(days=i)).strftime("%Y-%m-%d")
                     for i in range(max(1, span))],
        }

    label, n = RANGES[key]
    if key == "month":
        start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        end = now
    elif key == "today":
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        end = now
    elif key in ("yday", "before"):
        d = now - datetime.timedelta(days=n)
        start = d.replace(hour=0, minute=0, second=0, microsecond=0)
        end = d.replace(hour=23, minute=59, second=59, microsecond=0)
    else:
        start = (now - datetime.timedelta(days=n - 1)).replace(
            hour=0, minute=0, second=0, microsecond=0)
        end = now
    span = (end.date() - start.date()).days + 1
    return {
        "key": key, "label": label, "single": key in SINGLE_RANGES,
        "start": start, "end": end,
        "start_s": start.strftime("%Y-%m-%d %H:%M:%S"),
        "end_s": end.strftime("%Y-%m-%d %H:%M:%S"),
        "days": [(start + datetime.timedelta(days=i)).strftime("%Y-%m-%d")
                 for i in range(max(1, span))],
    }


def _conf():
    """读配置。v3.7.13 安全加固：配置缺失/损坏时**拒绝启动**，不再 fail-open。

    旧行为：读不到配置就回退成空密码、无用户 → `_user()` 返回「本机 primary」，
    等于全站免登录且可写。部署包一旦丢掉 board.json 就是裸奔，必须硬失败。
    """
    if not os.path.exists(CONF_PATH):
        sys.exit("✗ 缺少配置文件 %s —— 看板拒绝启动（避免无鉴权裸奔）。"
                 "请从 board.json.example 复制后填写密码。" % CONF_PATH)
    try:
        conf = json.load(open(CONF_PATH, encoding="utf-8"))
    except Exception as e:
        sys.exit("✗ 配置文件 %s 解析失败：%s —— 看板拒绝启动。" % (CONF_PATH, e))
    # v3.8.x AI/起卦：稳定 uid 启动迁移（只新增子账号 uid 字段，账密/scope/ops/view 一律不动）。
    # 幂等；迁移后立刻写回 board.json。首次读到旧配置时触发，后续读取无改动、不写盘。
    try:
        if _ensure_uids(conf):
            _save_conf(conf)
    except Exception as e:
        sys.stderr.write("[uid] 迁移写回失败（本次仅在内存中生效）：%s\n" % e)
    return conf


def _mat_cache_dir():
    """素材缩略图落盘目录。跟快照放同一层，便于一起备份/清理。

    v3.5.8：封面原图一张 260KB，素材表一屏 6 张就是 1.5MB，手机上很卡。
    缩到 72px 宽约 3KB，缓存后第二次直接读盘，不再回源。
    """
    d = os.environ.get("QC_BOARD_MATCACHE") or os.path.join(
        os.path.dirname(qc_ops.SNAP_DIR), "matcache")
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        pass
    return d


MAX_UPLOAD_BYTES = 200 * 1024 * 1024   # v3.7.13：本地上传上限 200MB（防 Content-Length 打满内存）


def _parse_multipart(handler):
    """手写 multipart/form-data 解析。返回 (fields, files)。

    v3.7.3：本地上传视频要走 POST + multipart，而 Python 3.13 **已移除 cgi 模块**
    （线上 3.12 也已弃用），不能再 import cgi。这里只实现本场景够用的最小子集：
      - 普通字段 → fields{name: str}
      - 文件字段 → files{name: {filename, data(bytes)}}
    ⚠️ 必须按 Content-Length 读完整个 body，不能边读边 split —— 视频几百 KB 到
       1GB，分块读后再拼，否则 boundary 会被切在两块之间。
    ⚠️ boundary 从 Content-Type 头里取；取不到直接报错，别猜。
    """
    ctype = handler.headers.get("Content-Type") or ""
    if "multipart/form-data" not in ctype.lower():
        raise ValueError("不是 multipart/form-data")
    bnd = ""
    for seg in ctype.split(";"):
        seg = seg.strip()
        if seg.lower().startswith("boundary="):
            bnd = seg.split("=", 1)[1].strip().strip('"')
            break
    if not bnd:
        raise ValueError("缺少 boundary")

    n = int(handler.headers.get("Content-Length") or 0)
    if n <= 0:
        raise ValueError("空请求体")
    raw = handler.rfile.read(n)

    delim = ("--" + bnd).encode()
    fields, files = {}, {}
    # 按 delimiter 切成若干段；第一段是空，最后一段是 "--\r\n"
    for chunk in raw.split(delim):
        if not chunk or chunk in (b"--\r\n", b"--", b"\r\n"):
            continue
        chunk = chunk.lstrip(b"\r\n")
        if not chunk:
            continue
        head, sep, body = chunk.partition(b"\r\n\r\n")
        if not sep:
            continue
        # 去掉段尾的 \r\n
        if body.endswith(b"\r\n"):
            body = body[:-2]
        htxt = head.decode("utf-8", "ignore")
        name, filename = "", ""
        for line in htxt.split("\r\n"):
            low = line.lower()
            if low.startswith("content-disposition"):
                for kv in line.split(";")[1:]:
                    kv = kv.strip()
                    if kv.lower().startswith("name="):
                        name = kv.split("=", 1)[1].strip().strip('"')
                    elif kv.lower().startswith("filename="):
                        filename = kv.split("=", 1)[1].strip().strip('"')
        if not name:
            continue
        if filename:
            files[name] = {"filename": filename, "data": body}
        else:
            fields[name] = body.decode("utf-8", "ignore")
    return fields, files


def _val(metrics, key):
    v = (metrics or {}).get(key) or {}
    return float(v.get("Value") or 0)


_LAST_ERRS = []          # 本轮取数的非致命错误（某个 topic 挂了但另一个成功），由 _build 取走


def _rep(adv, start, end, gran, dims, retries=4, scenes=SCENES):
    """拉报表。v3.0 起默认拉「全域 + 乘方」两个 topic 并合并。

    返回的每一行都带 `_scene`（uni / cf），乘方的消耗字段已归一化成 `stat_cost`，
    所以上层只认 `stat_cost` 一个名字就够 —— 这是为了不改动 _build 的聚合逻辑。

    单个 topic 失败不拖垮整体：另一半照常用，失败记到 _LAST_ERRS 里由看板提示。
    """
    rows, errs = [], []
    for idx, sc in enumerate(scenes):
        if idx:
            time.sleep(0.6)          # 两个 topic 之间留间隔，别自己撞自己的频控
        try:
            rows.extend(_rep_one(adv, start, end, gran, dims, sc, retries))
        except Exception as e:
            errs.append("%s:%s" % ("乘方" if sc == "cf" else "全域", str(e)[:60]))
    if not rows and errs:
        raise RuntimeError("；".join(errs))
    if errs:
        sys.stderr.write("[rep] %s %s 部分失败：%s\n" % (adv, gran, "；".join(errs)))
        _LAST_ERRS.extend(errs)
    return rows


def _dims_of(dims, scene):
    """乘方 topic 没有 `stat_time_hour` 这个维度，对应的叫 `range_stat_time_hour`。

    踩过：直接传 stat_time_hour 会报 40000「非指定可传入的维度」，
    导致乘方在单日视图里整块为 0，而多日视图（按天）却是好的。
    返回体里两个 key 都会带上，且 stat_time_hour 仍是 "YYYY-MM-DD HH:00" 格式，
    所以 _sum_hours 的解析逻辑不用改，只改请求。
    """
    if scene == "cf" and "stat_time_hour" in dims:
        return ["range_stat_time_hour" if d == "stat_time_hour" else d for d in dims]
    return dims


def _rep_one(adv, start, end, gran, dims, scene, retries=4):
    cost_key = COST_OF[scene]
    params = {
        "advertiser_id": adv,
        "start_time": start,
        "end_time": end,
        "time_granularity": gran,
        "data_topic": TOPIC_CF if scene == "cf" else TOPIC_UNI,
        "dimensions": _dims_of(dims, scene),
        "metrics": [cost_key] + MET_BASE,
        "filters": [],
        "order_by": [{"type": 2, "field": cost_key}],
        "page": 1,
        "page_size": 100,
    }
    last = None
    for i in range(retries):
        r = qc_api.get(REP, params)
        code = r.get("code")
        if code == 0:
            rows = (r.get("data") or {}).get("rows") or []
            for x in rows:
                m = x.get("metrics") or {}
                if cost_key != "stat_cost" and cost_key in m:
                    m["stat_cost"] = m.get(cost_key)     # 归一化
                x["_scene"] = scene
            return rows
        last = "code=%s %s" % (code, str(r.get("message"))[:100])
        if code in (40100, 40110):
            # 40100「接口总频控」全体开发者共享 / 40110 开发者自己的 QPS
            # 硬重试会升级成分钟级(锁5分钟)甚至天级(当天不可用)，所以只退避不猛打
            time.sleep(3.5 + i * 3.0)
            continue
        if code in (40000, 50000, 51010, 400153):
            # 400153 实测是偶发（同一账户重跑即好），归档侧早就在重试，看板侧漏了
            time.sleep(2.5 + i * 2.5)
            continue
        break
    raise RuntimeError(last or "取数失败")


def _cash_balance(adv, days=7):
    """账户自有余额（官方日结 T+1）

    坑（v3.5.6）：只查「昨天」一天的话，凌晨查会拿不到 —— 昨天的日结
    要今天上午 9~10 点才生成，凌晨 list 为空 → 余额全显示 0，
    飞书「状态」里每个户都变成「余额 0」，看着像账户被清零。
    改成往前回退 7 天、取最近一条有数据的，凌晨也能显示前天的权威余额。
    """
    today = datetime.date.today()
    d1 = (today - datetime.timedelta(days=1)).strftime("%Y-%m-%d")
    d0 = (today - datetime.timedelta(days=days)).strftime("%Y-%m-%d")
    try:
        r = qc_api.get("/open_api/2/advertiser/fund/daily_stat/",
                       {"advertiser_id": adv, "start_date": d0, "end_date": d1})
        lst = (r.get("data") or {}).get("list") or []
        if lst:
            lst.sort(key=lambda x: str(x.get("date") or ""))
            x = lst[-1]
            return {"kind": "cash", "value": round(float(x.get("balance") or 0), 2),
                    "date": str(x.get("date") or "")[5:], "stale_days": days}
    except Exception:
        pass
    return {"kind": "cash", "value": None, "date": d1[5:]}


def _wallet(spend_today):
    """共享钱包：锚点台账 - 锚点之后的新增消耗"""
    try:
        b = json.load(open(os.path.join(SNAP_DIR, "wallet_base.json"), encoding="utf-8"))
        base = float(b.get("balance") or 0)
        last_cost = float(b.get("last_cost") or 0)
        est = base - max(0.0, spend_today - last_cost)
        return {"kind": "wallet", "value": round(est, 2), "at": b.get("base_at") or ""}
    except Exception:
        return {"kind": "wallet", "value": None, "at": ""}


# 账户日预算：不常变，缓存 10 分钟。否则每次刷新都要多打 N 次接口
_BUDGET_CACHE = {}


def _acct_budget(adv):
    """账户日预算 → {mode: 'day'|'infinite'|None, value: 元}"""
    k = str(adv)
    now = time.time()
    c = _BUDGET_CACHE.get(k)
    if c and now - c[0] < 600:
        return c[1]
    out = {"mode": None, "value": None}
    try:
        r = qc_api.get("/open_api/v1.0/qianchuan/account/budget/get/",
                       {"advertiser_id": int(adv)})
        if r.get("code") == 0:
            d = r.get("data") or {}
            mode = str(d.get("budget_mode") or "")
            if mode == "INFINITE":
                out = {"mode": "infinite", "value": None}
            elif mode == "SPECIFIED":
                out = {"mode": "day", "value": round(float(d.get("budget") or 0), 2)}
    except Exception:
        pass
    _BUDGET_CACHE[k] = (now, out)
    return out


BOOT = {}                 # adv → 上次自动建档的尝试时间，防重复
BOOT_LOCK = threading.Lock()


def _fetch_plans(adv, max_pages=3):
    """拉计划列表 → {ad_id: {name, opt, roi, budget, scene}}

    v3.0：`adlab_scene` 的默认值是 UNI_PROJECT（全域），不传就只拿到一半计划，
    而且**不报错**。所以这里两个 scene 都拉一遍，合并后每条打上 scene 标记。

    新账户第一次进看板时必须先有这个快照，否则「在投 / 有量 / 计划明细 / 预算进度」
    全是空的。计划列表接口限频狠，只拉前几页（新账户通常就 1 页）。
    """
    snap = {}
    for scene, enum in (("uni", "UNI_PROJECT"), ("cf", "OVERALL_PROJECT")):
        page = 1
        while page <= max_pages:
            try:
                r = qc_api.get(PLAN_LIST, {
                    "advertiser_id": int(adv), "adlab_scene": enum,
                    "marketing_goal": "VIDEO_PROM_GOODS",
                    "page": page, "page_size": 100})
            except Exception as e:
                sys.stderr.write("[boot] %s 计划列表(%s) p%d 异常：%s\n" % (adv, enum, page, e))
                break
            if r.get("code") != 0:
                sys.stderr.write("[boot] %s 计划列表(%s) p%d code=%s %s\n"
                                 % (adv, enum, page, r.get("code"), str(r.get("message"))[:80]))
                break
            d = r.get("data") or {}
            for it in d.get("ad_list") or []:
                ai = it.get("ad_info") or it
                aid = str(ai.get("id") or "")
                if not aid:
                    continue
                snap[aid] = {"name": ai.get("name"), "opt": ai.get("opt_status"),
                             "roi": ai.get("roi2_goal"), "budget": ai.get("budget"),
                             "scene": scene}
            pi = d.get("page_info") or {}
            if page >= (pi.get("total_page") or 1):
                break
            page += 1
            time.sleep(1.2)
        time.sleep(0.8)
    return snap


PLAN_REFRESH_TTL = 1800      # 计划快照补全：每个账户半小时最多刷一次
_PLAN_REFRESH = {}
PLAN_LOCK = threading.Lock()


def _refresh_plans(adv, pages=8, miss=0):
    """全量刷新 plans_<adv>.json 并合并（补新计划的名字）。

    为什么需要：快照只在「建档」时生成一次，之后靠预算脚本零星刷新；
    11-22 之后新建的计划一直没有名字，看板只能显示「计划·后6位」。
    计划列表接口限频狠，调用方负责节流，这里只干活。
    返回刷新后快照条数，失败返回 0。
    """
    snap = _fetch_plans(adv, max_pages=pages)
    if not snap:
        return 0
    p = os.path.join(SNAP_DIR, "plans_%d.json" % int(adv))
    old = {}
    try:
        with open(p, encoding="utf-8") as f:
            old = json.load(f) or {}
    except Exception:
        old = {}
    if not isinstance(old, dict):
        old = {}
    before = len(old)
    old.update(snap)
    if _write_json(p, old):
        sys.stderr.write("[plans] %s 补全：拉 %d 条，快照 %d→%d（缺名 %d）\n"
                         % (adv, len(snap), before, len(old), miss))
    return len(old)


def _detail_meta(adv, aid):
    """按计划 ID 回读详情（补名字用）。拿不到返回 None。"""
    try:
        r = qc_api.get(AD_DETAIL, {"advertiser_id": int(adv), "ad_id": int(aid)})
    except Exception:
        return None
    if r.get("code") != 0:
        return None
    d = r.get("data") or {}
    nm = str(d.get("name") or "").strip()
    if not nm:
        return None
    ds = d.get("delivery_setting") or {}
    # 详情里的 adlab_scene 是数字：1=乘方，0/缺省=全域
    sc = "cf" if str(d.get("adlab_scene")) in ("1", "OVERALL_PROJECT") else "uni"
    return {"name": nm, "opt": d.get("opt_status"),
            "roi": ds.get("roi2_goal"), "budget": ds.get("budget"), "scene": sc}


def _patch_plan_names(adv, items, limit=25):
    """少量缺名：逐条 ad/detail 回读，本次响应就能显示真名，并存回快照。"""
    p = os.path.join(SNAP_DIR, "plans_%d.json" % int(adv))
    try:
        with open(p, encoding="utf-8") as f:
            snap = json.load(f) or {}
    except Exception:
        snap = {}
    if not isinstance(snap, dict):
        snap = {}
    hit = 0
    for it in items[:limit]:
        meta = _detail_meta(adv, it["id"])
        if not meta:
            time.sleep(0.2)
            continue
        snap[str(it["id"])] = meta
        it["name"] = nick(meta["name"])
        it["raw"] = meta["name"]
        hit += 1
        time.sleep(0.2)
    if hit and _write_json(p, snap):
        sys.stderr.write("[plans] %s 逐条补名 %d 条\n" % (adv, hit))
    return hit


def _refresh_plans_async(adv, miss=0):
    """缺名时后台补快照，按账户节流，不阻塞看板出数。"""
    k = str(adv)
    now = time.time()
    with PLAN_LOCK:
        if now - _PLAN_REFRESH.get(k, 0) < PLAN_REFRESH_TTL:
            return False
        _PLAN_REFRESH[k] = now
    try:
        threading.Thread(target=lambda: _refresh_plans(adv, 8, miss), daemon=True).start()
    except Exception:
        pass
    return True


# v3.5.6：计划快照过期兜底（与飞书 _plans 同款思路）
# 坑：巡检只遍历 accounts.json 里 on=True 的账户 —— 被关掉的账户快照会一直停
# 在关闭前那一刻，计划/素材页展开后看到的是两天前的名单，还可能漏掉新建计划。
# 这里读之前先看 mtime：超过 max_age 就调 qc_ops.refresh_plans 轻量刷（只拉
# 第 1 页 + 最后一页，约 3 秒），它自带 30 分钟进程内节流，不会反复吃限频。
PLANS_MAX_AGE = 90 * 60
_PLANS_FRESH_AT = {}


def _plans_fresh(adv, short, max_age=PLANS_MAX_AGE):
    """读计划快照；过期先轻量刷新一次再读。刷新失败不影响返回旧名单。

    双层节流：ops.refresh_plans 自己有 30 分钟 _REFRESH（只在成功路径写入），
    这里再加一层 20 分钟，刷失败时也不会被连续点击反复重试打满限频。
    """
    p = os.path.join(qc_ops.SNAP_DIR, "plans_%s.json" % adv)
    try:
        age = time.time() - os.path.getmtime(p)
    except Exception:
        age = 1e9
    if age > max_age:
        k = str(adv)
        now = time.time()
        if now - _PLANS_FRESH_AT.get(k, 0) > 20 * 60:
            _PLANS_FRESH_AT[k] = now
            try:
                qc_ops.refresh_plans(adv, ttl=1800)
            except Exception as e:
                sys.stderr.write("[plans] 快照过期轻量刷新失败 %s：%s\n" % (adv, e))
    return qc_ops.plans(adv, short)


def _write_json(path, obj):
    try:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False)
        os.replace(tmp, path)
        return True
    except Exception as e:
        sys.stderr.write("[boot] 写快照失败 %s：%s\n" % (path, e))
        return False


def _bootstrap_account(adv, force=False):
    """给账户建档：计划快照 + 缺省警戒线 + 余额来源。

    新加一个账户，只写 accounts.json 是不够的 —— 看板的「在投 / 有量 / 计划明细 /
    预算进度」全靠 plans_<adv>.json，而那份快照平时由整点巡检在跑。这里补上，
    用户不用自己去点「刷新计划」，也不用一个个填警戒线。
    返回 {"plans": 条数, "warn": 值, "bal": 来源}，失败的项为 0/None。
    """
    adv = int(adv)
    info = {"plans": 0, "warn": None, "bal": None}
    p = os.path.join(SNAP_DIR, "plans_%d.json" % adv)

    if force or not os.path.exists(p):
        snap = _fetch_plans(adv)
        if snap:
            old = {}
            try:
                with open(p, encoding="utf-8") as f:
                    old = json.load(f)
            except Exception:
                old = {}
            if not isinstance(old, dict):
                old = {}
            old.update(snap)
            if _write_json(p, old):
                info["plans"] = len(old)

    # 缺省警戒线：在投计划目标 ROI 的中位数（大多账户所有计划同一个值）
    cfg = acct.get(adv) or {}
    meta = {}
    try:
        with open(p, encoding="utf-8") as f:
            meta = json.load(f)
    except Exception:
        meta = {}

    if cfg.get("warn") is None:
        goals = sorted(float(z["roi"]) for z in meta.values()
                       if str(z.get("opt") or "") == "ENABLE" and z.get("roi"))
        if goals:
            med = goals[len(goals) // 2]
            if med > 0:
                ok, _ = acct.update(adv, {"warn": round(med, 2)})
                if ok:
                    info["warn"] = round(med, 2)

    # 余额来源：只有真能读到现金余额才设 cash，读不到就保持「不显示余额」
    if not cfg.get("bal"):
        b = _cash_balance(adv)
        try:
            v = float((b or {}).get("value") or 0)
        except Exception:
            v = 0.0
        if v > 0:
            ok, _ = acct.update(adv, {"bal": "cash"})
            if ok:
                info["bal"] = "cash"

    if info["plans"] or info["warn"] or info["bal"]:
        _invalidate()
        sys.stderr.write("[boot] %s 建档完成 %s\n" % (adv, info))
    return info


def _maybe_bootstrap(cfg):
    """看板出数时顺手补档：缺 plans_<adv>.json 就在后台补一次（10 分钟内不重复）"""
    adv = cfg["adv"]
    if os.path.exists(os.path.join(SNAP_DIR, "plans_%d.json" % adv)):
        return False
    now = time.time()
    with BOOT_LOCK:
        if now - BOOT.get(adv, 0) < 600:
            return False
        BOOT[adv] = now
    try:
        threading.Thread(target=_bootstrap_account, args=(adv,), daemon=True).start()
    except Exception:
        pass
    return True


LIVE_CACHE = {}           # adv → (时间, 今日有量计划数)：给还没进巡检的新账户兜底


def _count_live_today(adv, ttl=300):
    """今日有量计划数（直接问报表）。只在新账户还没进 last.json 时用"""
    c = LIVE_CACHE.get(adv)
    if c and time.time() - c[0] < ttl:
        return c[1]
    n = 0
    try:
        now = datetime.datetime.now()
        rows = _rep(adv, now.strftime("%Y-%m-%d 00:00:00"),
                    now.strftime("%Y-%m-%d %H:%M:%S"), "STAT_TIME_GRANULARITY_DAILY", ["ad_id"])
        n = sum(1 for x in rows if _val(x.get("metrics") or {}, "stat_cost") > 0)
    except Exception as e:
        sys.stderr.write("[live] %s %s\n" % (adv, e))
    LIVE_CACHE[adv] = (time.time(), n)
    return n


def _plan_counts(adv):
    """在投计划数（ENABLE）与今日有量计划数"""
    n_on, n_live = 0, 0
    p = os.path.join(SNAP_DIR, "plans_%d.json" % adv)
    try:
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        n_on = sum(1 for z in d.values() if str(z.get("opt") or "") == "ENABLE")
    except Exception:
        pass
    try:
        with open(os.path.join(SNAP_DIR, "last.json"), encoding="utf-8") as f:
            last = json.load(f)
        accts = last.get("accts") or {}
        if str(adv) in accts:
            n_live = sum(1 for x in (accts[str(adv)].get("ads") or [])
                         if float(x.get("cost") or 0) > 0)
        elif n_on:
            # 刚加的账户，整点巡检还没跑到它 → 直接问报表，免得「在投 2 / 有量 0」看着像没跑通
            n_live = _count_live_today(adv)
    except Exception:
        pass
    return n_on, n_live


def _plan_meta(adv):
    try:
        return json.load(open(os.path.join(SNAP_DIR, "plans_%d.json" % adv), encoding="utf-8"))
    except Exception:
        return {}


def nick(n):
    """计划名只留达人昵称：去掉日期前缀与「新建/新素材/时间/编号」等后缀"""
    s = (n or "").replace("\n", " ").strip()
    s = re.sub(r"^\d{4}[-/\.]\d{1,2}[-/\.]\d{1,2}[\s_\-]*", "", s)
    s = re.sub(r"^\d{1,2}\.\d{1,2}[\s_\-]*", "", s)
    s = re.sub(r"^\d{4}[\s_\-]+", "", s)
    for _ in range(4):
        s = re.sub(r"[\s_\-]+(新建|新素材|老素材|备用|测试|复制|副本|跑量|起量|转投|重投|新投|新|2|3)$", "", s)
        s = re.sub(r"[\s_\-]+\d{1,2}[:：]\d{2}([:：]\d{2})?$", "", s)
        s = re.sub(r"[\s_\-]+\d{1,2}月\d{1,2}日?.*$", "", s)
        s = re.sub(r"[\s_\-]+\d{1,2}[\.\-]\d{1,2}.*$", "", s)
        s = re.sub(r"[\s_\-]+[A-Za-z0-9]{1,6}$", "", s)
        s = re.sub(r"[\s_\-]+$", "", s)
    return s.strip("_- .。～~、") or (n or "")


def _plan_state(p):
    """计划健康度：dry 空烧 / bad 明显低于目标 / risk 略低于目标 / ok 达标 / idle 无量

    v3.0 口径：乘方计划的目标值是「综合ROI」，拿净成交ROI 去比会误判——
    账面上 1.89 像达标，按综合成本算只有 1.69，其实刚好卡线。
    所以只要有综合成本，一律用综合ROI 比目标。
    """
    c, g = p["cost"], (p.get("net_gmv") or 0.0)
    roi = p.get("overall_roi") or p.get("net_roi") or 0.0
    goal = p["goal"] or p["acct_warn"]
    if c < 1:
        return "idle"
    if g <= 0:
        return "dry" if c >= 80 else "weak"
    if goal and roi < goal * 0.75:
        return "bad"
    if goal and roi < goal:
        return "risk"
    return "ok"


_HOUR_KEYS = ("cost", "gmv", "net_gmv", "net_orders", "pay_orders",
              "gmv_7d", "orders_7d", "commission", "overall_cost")


def _sum_hours(rows, scene=None):
    """HOURLY 行 → [24] 小时增量（v3.0 含佣金 / 综合成本）

    scene 传 "uni"/"cf" 时只统计该类型的行，传 None 就是合计。
    """
    out = [{"cost": 0.0, "gmv": 0.0, "net_gmv": 0.0, "net_orders": 0,
            "pay_orders": 0, "net_roi": 0.0,
            "gmv_7d": 0.0, "orders_7d": 0,
            "commission": 0.0, "overall_cost": 0.0} for _ in range(24)]
    for x in rows:
        if scene and (x.get("_scene") or "uni") != scene:
            continue
        hs = ((x.get("dimensions") or {}).get("stat_time_hour") or {}).get("ValueStr") or ""
        try:
            h = int(hs[11:13])
        except Exception:
            continue
        if 0 <= h < 24:
            m = x.get("metrics") or {}
            out[h]["cost"] += _val(m, "stat_cost")
            out[h]["gmv"] += _val(m, "total_pay_order_gmv_include_coupon_for_roi2")
            out[h]["net_gmv"] += _val(m, "total_order_settle_amount_for_roi2_1h")
            out[h]["net_orders"] += _val(m, "total_order_settle_count_for_roi2_1h")
            out[h]["pay_orders"] += _val(m, "total_pay_order_count_for_roi2")
            out[h]["gmv_7d"] += _val(m, "total_order_settle_amount_for_roi2_7d")
            out[h]["orders_7d"] += _val(m, "total_order_settle_count_for_roi2_7d")
            out[h]["commission"] += _val(m, "shop_estimated_comission_cost")
            out[h]["overall_cost"] += _val(m, "stat_cost_for_overall_roi2")
    return out


def _sum_cells(cells):
    """把若干 cell（日/小时汇总）累加成一份，并补齐派生 ROI"""
    d = {k: 0.0 for k in _HOUR_KEYS}
    for c in cells:
        for k in _HOUR_KEYS:
            d[k] += float((c or {}).get(k) or 0)
    return _fin_cell(d)


def _fin_cell(d):
    """收口：四舍五入 + 算 ROI（综合ROI 优先用综合成本做分母）"""
    d = dict(d)
    for k in ("cost", "gmv", "net_gmv", "gmv_7d", "commission", "overall_cost"):
        d[k] = round(float(d.get(k) or 0), 2)
    for k in ("net_orders", "pay_orders", "orders_7d"):
        d[k] = int(round(float(d.get(k) or 0)))
    c = d["cost"]
    d["roi"] = round(d["gmv"] / c, 2) if c else 0.0
    d["net_roi"] = round(d["net_gmv"] / c, 2) if c else 0.0
    d["roi_7d"] = round(d["gmv_7d"] / c, 2) if c else 0.0
    oc = d["overall_cost"]
    d["overall_roi"] = round(d["net_gmv"] / oc, 2) if oc else d["net_roi"]
    return d


def _build(rng="today", local=False):
    _LAST_ERRS.clear()
    rg = _range(rng)
    arch = _arch_ok(rg) if local else None
    if local and arch is None:          # 归档不齐全就老实走接口，不拼半真半旧的数
        return _build(rng, local=False)
    tail = _tail_load() if local else {}
    # 「近 7 日趋势 / 余额」只能靠最近一次实拉的快照补；没快照就老实走接口，
    # 否则页面上近 7 日会是一片空白，比慢更糟
    if local and arch is not None and not tail.get("daily"):
        return _build(rng, local=False)
    now = datetime.datetime.now()
    today = now.strftime("%Y-%m-%d")
    now_s = now.strftime("%Y-%m-%d %H:%M:%S")
    d7 = (now - datetime.timedelta(days=6)).strftime("%Y-%m-%d")
    single = rg["single"]
    start_s, end_s = rg["start_s"], rg["end_s"]
    days = rg["days"]
    # 日趋势一次拉够：既要近 7 日块，也要覆盖所选区间
    union_start = min(d7, days[0]) if days else d7

    accts, errors = [], []
    total_hourly = [{"cost": 0.0, "gmv": 0.0, "net_gmv": 0.0, "net_orders": 0,
                     "pay_orders": 0, "net_roi": 0.0,
                     "gmv_7d": 0.0, "orders_7d": 0} for _ in range(24)]
    total_hourly_sc = {s: _sum_hours([]) for s in SCENES}   # 分类型的 24 小时合计
    day_map = {}
    day_map_sc = {s: {} for s in SCENES}
    day_by_adv = {}
    day_by_adv_sc = {}
    plan_list = []

    accounts = _accounts()
    for cfg in accounts:
        adv = cfg["adv"]
        _maybe_bootstrap(cfg)          # 新账户缺计划快照时后台补一份，不用人工点刷新
        item = {
            "adv": adv, "alias": cfg["alias"], "short": cfg["short"], "warn": cfg["warn"],
            "cost": 0.0, "gmv": 0.0, "roi": 0.0, "n_on": 0, "n_live": 0,
            "net_gmv": 0.0, "net_orders": 0, "pay_orders": 0, "net_roi": 0.0,
            "gmv_7d": 0.0, "orders_7d": 0, "roi_7d": 0.0,
            "hourly": [{"cost": 0.0, "gmv": 0.0, "net_gmv": 0.0, "net_orders": 0,
                        "pay_orders": 0, "net_roi": 0.0,
                        "gmv_7d": 0.0, "orders_7d": 0} for _ in range(24)],
            "bal": None, "err": None,
        }
        try:
            if single:
                if arch:
                    hrows = _arch_hours(arch, adv, days[0])
                else:
                    hrows = _rep(adv, start_s, end_s, "STAT_TIME_GRANULARITY_HOURLY",
                                 ["stat_time_hour"])
                item["hourly"] = _sum_hours(hrows)
                item["sc"] = {s: _sum_cells(_sum_hours(hrows, s)) for s in SCENES}
                item["hourly_sc"] = {s: _sum_hours(hrows, s) for s in SCENES}
                item["cost"] = round(sum(h["cost"] for h in item["hourly"]), 2)
                item["gmv"] = round(sum(h["gmv"] for h in item["hourly"]), 2)
                item["net_gmv"] = round(sum(h["net_gmv"] for h in item["hourly"]), 2)
                item["net_orders"] = int(round(sum(h["net_orders"] for h in item["hourly"])))
                item["pay_orders"] = int(round(sum(h["pay_orders"] for h in item["hourly"])))
                item["gmv_7d"] = round(sum(h["gmv_7d"] for h in item["hourly"]), 2)
                item["orders_7d"] = int(round(sum(h["orders_7d"] for h in item["hourly"])))
                item["roi"] = round(item["gmv"] / item["cost"], 2) if item["cost"] else 0.0
                item["net_roi"] = round(item["net_gmv"] / item["cost"], 2) if item["cost"] else 0.0
                item["roi_7d"] = round(item["gmv_7d"] / item["cost"], 2) if item["cost"] else 0.0
                for i, h in enumerate(item["hourly"]):
                    total_hourly[i]["cost"] += h["cost"]
                    total_hourly[i]["gmv"] += h["gmv"]
                    total_hourly[i]["net_gmv"] += h["net_gmv"]
                    total_hourly[i]["net_orders"] += h["net_orders"]
                    total_hourly[i]["pay_orders"] += h["pay_orders"]
                    total_hourly[i]["gmv_7d"] += h["gmv_7d"]
                    total_hourly[i]["orders_7d"] += h["orders_7d"]
                for s in SCENES:
                    for i, h in enumerate(_sum_hours(hrows, s)):
                        for k in ("cost", "gmv", "net_gmv", "net_orders",
                                  "pay_orders", "gmv_7d", "orders_7d"):
                            total_hourly_sc[s][i][k] += h[k]
        except Exception as e:
            item["err"] = str(e)[:120]
            errors.append("%s：%s" % (cfg["short"], item["err"]))

        if not arch:          # 走归档时不打接口，限频等待也没必要
            time.sleep(0.4)

        try:
            if arch:
                drows = [r for r in (_arch_day_row(arch, adv, d) for d in days) if r]
            else:
                drows = _rep(adv, union_start + " 00:00:00", now_s, "STAT_TIME_GRANULARITY_DAILY",
                             ["stat_time_day"])
            adv_days = {}
            adv_days_sc = {s: {} for s in SCENES}
            for x in drows:
                ds = ((x.get("dimensions") or {}).get("stat_time_day") or {}).get("ValueStr") or ""
                ds = ds[:10]
                if not ds:
                    continue
                m = x.get("metrics") or {}
                scol = x.get("_scene") or "uni"
                for box in (adv_days, adv_days_sc[scol]):
                    cell = box.setdefault(ds, {"cost": 0.0, "gmv": 0.0, "net_gmv": 0.0,
                                               "net_orders": 0, "pay_orders": 0,
                                               "gmv_7d": 0.0, "orders_7d": 0,
                                               "commission": 0.0, "overall_cost": 0.0})
                    cell["cost"] += _val(m, "stat_cost")
                    cell["gmv"] += _val(m, "total_pay_order_gmv_include_coupon_for_roi2")
                    cell["net_gmv"] += _val(m, "total_order_settle_amount_for_roi2_1h")
                    cell["net_orders"] += _val(m, "total_order_settle_count_for_roi2_1h")
                    cell["pay_orders"] += _val(m, "total_pay_order_count_for_roi2")
                    cell["gmv_7d"] += _val(m, "total_order_settle_amount_for_roi2_7d")
                    cell["orders_7d"] += _val(m, "total_order_settle_count_for_roi2_7d")
                    cell["commission"] += _val(m, "shop_estimated_comission_cost")
                    cell["overall_cost"] += _val(m, "stat_cost_for_overall_roi2")
            day_by_adv[str(adv)] = adv_days
            day_by_adv_sc[str(adv)] = adv_days_sc
            for ds, c in adv_days.items():
                g = day_map.setdefault(ds, {"cost": 0.0, "gmv": 0.0, "net_gmv": 0.0,
                                            "net_orders": 0, "pay_orders": 0,
                                            "gmv_7d": 0.0, "orders_7d": 0})
                g["cost"] += c["cost"]
                g["gmv"] += c["gmv"]
                g["net_gmv"] += c["net_gmv"]
                g["net_orders"] += c["net_orders"]
                g["pay_orders"] += c["pay_orders"]
                g["gmv_7d"] += c["gmv_7d"]
                g["orders_7d"] += c["orders_7d"]
            for s in SCENES:
                for ds, c in adv_days_sc[s].items():
                    g = day_map_sc[s].setdefault(ds, {"cost": 0.0, "gmv": 0.0, "net_gmv": 0.0,
                                                      "net_orders": 0, "pay_orders": 0,
                                                      "gmv_7d": 0.0, "orders_7d": 0})
                    g["cost"] += c["cost"]
                    g["gmv"] += c["gmv"]
                    g["net_gmv"] += c["net_gmv"]
                    g["net_orders"] += c["net_orders"]
                    g["pay_orders"] += c["pay_orders"]
                    g["gmv_7d"] += c["gmv_7d"]
                    g["orders_7d"] += c["orders_7d"]
            # 多日区间：账户合计直接由日数据累加
            if not single:
                dc = sum((adv_days.get(d) or {}).get("cost", 0.0) for d in days)
                dg = sum((adv_days.get(d) or {}).get("gmv", 0.0) for d in days)
                dn = sum((adv_days.get(d) or {}).get("net_gmv", 0.0) for d in days)
                dno = sum((adv_days.get(d) or {}).get("net_orders", 0) for d in days)
                dpo = sum((adv_days.get(d) or {}).get("pay_orders", 0) for d in days)
                d7g = sum((adv_days.get(d) or {}).get("gmv_7d", 0.0) for d in days)
                d7o = sum((adv_days.get(d) or {}).get("orders_7d", 0) for d in days)
                item["cost"] = round(dc, 2)
                item["gmv"] = round(dg, 2)
                item["net_gmv"] = round(dn, 2)
                item["net_orders"] = int(round(dno))
                item["pay_orders"] = int(round(dpo))
                item["gmv_7d"] = round(d7g, 2)
                item["orders_7d"] = int(round(d7o))
                item["roi"] = round(dg / dc, 2) if dc else 0.0
                item["net_roi"] = round(dn / dc, 2) if dc else 0.0
                item["roi_7d"] = round(d7g / dc, 2) if dc else 0.0
                item["sc"] = {s: _sum_cells([adv_days_sc[s].get(d) for d in days])
                              for s in SCENES}
        except Exception as e:
            errors.append("%s日趋势：%s" % (cfg["short"], str(e)[:80]))

        if not arch:
            time.sleep(0.4)

        n_on, n_live = _plan_counts(adv)
        item["n_on"], item["n_live"] = n_on, n_live

        # 计划级明细（区间累计），用于底部 TOP / 预警清单
        try:
            adrows = _arch_plan_rows(arch, adv, days) if arch else \
                _rep(adv, start_s, end_s, "STAT_TIME_GRANULARITY_DAILY", ["ad_id"])
            pm = _plan_meta(adv)
            for x in adrows:
                aid = str(((x.get("dimensions") or {}).get("ad_id") or {}).get("ValueStr") or "")
                if not aid:
                    continue
                m = x.get("metrics") or {}
                c = _val(m, "stat_cost")
                g = _val(m, "total_pay_order_gmv_include_coupon_for_roi2")
                ng = _val(m, "total_order_settle_amount_for_roi2_1h")
                ncnt = _val(m, "total_order_settle_count_for_roi2_1h")
                pcnt = _val(m, "total_pay_order_count_for_roi2")
                comm = _val(m, "shop_estimated_comission_cost")
                oc = _val(m, "stat_cost_for_overall_roi2")
                meta = pm.get(aid) or {}
                rawname = meta.get("name") or ""
                scene = x.get("_scene") or meta.get("scene") or "uni"
                p = {
                    "adv": adv, "acct": cfg["short"], "id": aid,
                    "name": nick(rawname) if rawname else ("计划·" + aid[-6:]),
                    "raw": rawname or aid,
                    "scene": scene,
                    "cost": round(c, 2), "gmv": round(g, 2),
                    "roi": round(g / c, 2) if c else 0.0,
                    "net_gmv": round(ng, 2), "net_orders": int(round(ncnt)),
                    "pay_orders": int(round(pcnt)),
                    "net_roi": round(ng / c, 2) if c else 0.0,
                    "commission": round(comm, 2),
                    "overall_cost": round(oc, 2),
                    "overall_roi": round(ng / oc, 2) if oc else (round(ng / c, 2) if c else 0.0),
                    "goal": meta.get("roi") or None,
                    "budget": meta.get("budget") or None,
                    "acct_warn": cfg["warn"],
                    "opt": meta.get("opt") or "",
                }
                p["state"] = _plan_state(p)
                ge = p["goal"] or cfg["warn"]
                p["gap"] = round(max(0.0, ge * c - ng), 2) if ge else 0.0
                plan_list.append(p)
            if not arch:
                time.sleep(0.4)
        except Exception as e:
            errors.append("%s计划明细：%s" % (cfg["short"], str(e)[:80]))

        # 未配置余额类型时默认按现金查，避免整列显示「—」
        bk = cfg.get("bal") or "cash"
        item["bal_inferred"] = not cfg.get("bal")
        if bk == "cash":
            if arch:          # 余额是「当前状态」，归档里没有 → 用最近一次实拉的快照
                item["bal"] = (tail.get("bal") or {}).get(str(adv))
            else:
                item["bal"] = _cash_balance(adv)
                time.sleep(0.3)
        else:
            # 共享钱包需要该账户今日消耗，等 cost 算完再填
            item["bal"] = None

        # 账户日预算（当前状态）。本地归档模式下不实拉，用缓存里的值
        if arch:
            item["budget"] = (_BUDGET_CACHE.get(str(adv)) or (0, {"mode": None, "value": None}))[1]
        else:
            item["budget"] = _acct_budget(adv)
            time.sleep(0.2)

        accts.append(item)

    # 共享钱包与「预估剩」都按【今天】的消耗算，跟所选区间无关
    for it in accts:
        cfg = next((c for c in accounts if c["adv"] == it["adv"]), None) or {}
        if single and it["adv"] and rg["key"] == "today":
            it["today_cost"] = it["cost"]
        elif arch:
            it["today_cost"] = round(float((tail.get("today_cost") or {}).get(str(it["adv"])) or 0), 2)
        else:
            tc = ((day_by_adv.get(str(it["adv"])) or {}).get(today) or {})
            it["today_cost"] = round(float(tc.get("cost") or 0), 2)
        if cfg.get("bal") == "wallet":
            it["bal"] = _wallet(it["today_cost"])

    # 计划名兜底：快照停更时新计划只有占位符（raw == id）。
    # 后台补一次全量快照，下次打开就有真名，不拖慢本次出数。
    _miss_by_adv = {}
    for _p in plan_list:
        if str(_p.get("raw") or "") == str(_p.get("id") or ""):
            _miss_by_adv.setdefault(str(_p["adv"]), []).append(_p)
    for _adv, _items in _miss_by_adv.items():
        if len(_items) <= 25:
            # 少量缺名：逐条回读，本次就显示真名
            _patch_plan_names(_adv, _items)
        else:
            # 大量缺名：多半是快照很久没刷，后台全量补，不拖慢出数
            _refresh_plans_async(_adv, len(_items))

    # 补算缺口、状态与余额展示文案 —— 警戒线统一按净成交口径
    for it in accts:
        w = it["warn"]
        nroi = it.get("net_roi") or 0.0
        it["mark"] = None if not w else ("ok" if nroi >= w else "bad")
        it["gap"] = round(max(0.0, w * it["cost"] - (it.get("net_gmv") or 0.0)), 2) if w else 0.0

        b = it.get("bal")
        if not b or b.get("value") is None:
            continue
        if b["kind"] == "cash":
            tc = it.get("today_cost") or 0.0
            if b["value"] <= 0:
                b["tone"] = "none"
                b["main"] = "0"
                # 没配余额类型又查到 0：大概率是共享钱包，别直接判「已清零」误导判断
                b["note"] = ("未配置类型，日结 0" if it.get("bal_inferred") else "已清零")
            else:
                est = round(b["value"] - tc, 2)
                b["est"] = est
                b["main"] = "{:,.0f}".format(est)
                b["tone"] = "warn" if est < 500 else "ok"
                b["note"] = "预估剩"
        else:
            b["main"] = "≈{:,.0f}".format(b["value"])
            b["tone"] = "warn" if b["value"] < 3000 else "ok"
            b["note"] = "共享钱包"

    total = {
        "cost": round(sum(a["cost"] for a in accts), 2),
        "gmv": round(sum(a["gmv"] for a in accts), 2),
        "net_gmv": round(sum(a.get("net_gmv") or 0 for a in accts), 2),
        "net_orders": int(sum(a.get("net_orders") or 0 for a in accts)),
        "pay_orders": int(sum(a.get("pay_orders") or 0 for a in accts)),
        "gmv_7d": round(sum(a.get("gmv_7d") or 0 for a in accts), 2),
        "orders_7d": int(sum(a.get("orders_7d") or 0 for a in accts)),
        "n_on": sum(a["n_on"] for a in accts),
        "n_live": sum(a["n_live"] for a in accts),
        "hourly": total_hourly,
        "hourly_sc": total_hourly_sc,
    }
    total["roi"] = round(total["gmv"] / total["cost"], 2) if total["cost"] else 0.0
    total["net_roi"] = round(total["net_gmv"] / total["cost"], 2) if total["cost"] else 0.0
    total["roi_7d"] = round(total["gmv_7d"] / total["cost"], 2) if total["cost"] else 0.0
    # v3.0 分类型合计（前端切换「乘方/全域」时直接用这份，不再回后端重算）
    total["sc"] = {s: _sum_cells([(a.get("sc") or {}).get(s) for a in accts])
                   for s in SCENES}

    daily = []
    daily_sc = {s: [] for s in SCENES}
    for i in range(6, -1, -1):
        ds = (now - datetime.timedelta(days=i)).strftime("%Y-%m-%d")
        c = day_map.get(ds) or {"cost": 0.0, "gmv": 0.0}
        daily.append({
            "date": ds,
            "label": ds[5:],
            "cost": round(c["cost"], 2),
            "gmv": round(c["gmv"], 2),
            "net_gmv": round(c.get("net_gmv") or 0, 2),
            "net_orders": int(round(c.get("net_orders") or 0)),
            "pay_orders": int(round(c.get("pay_orders") or 0)),
            "gmv_7d": round(c.get("gmv_7d") or 0, 2),
            "orders_7d": int(round(c.get("orders_7d") or 0)),
            "roi": round(c["gmv"] / c["cost"], 2) if c["cost"] else 0.0,
            "net_roi": round((c.get("net_gmv") or 0) / c["cost"], 2) if c["cost"] else 0.0,
            "roi_7d": round((c.get("gmv_7d") or 0) / c["cost"], 2) if c["cost"] else 0.0,
            "today": i == 0,
        })
        for s in SCENES:
            cs = day_map_sc[s].get(ds) or {}
            cc = float(cs.get("cost") or 0)
            daily_sc[s].append({
                "date": ds, "label": ds[5:],
                "cost": round(cc, 2),
                "gmv": round(cs.get("gmv") or 0, 2),
                "net_gmv": round(cs.get("net_gmv") or 0, 2),
                "net_orders": int(round(cs.get("net_orders") or 0)),
                "pay_orders": int(round(cs.get("pay_orders") or 0)),
                "gmv_7d": round(cs.get("gmv_7d") or 0, 2),
                "orders_7d": int(round(cs.get("orders_7d") or 0)),
                "roi": round(float(cs.get("gmv") or 0) / cc, 2) if cc else 0.0,
                "net_roi": round(float(cs.get("net_gmv") or 0) / cc, 2) if cc else 0.0,
                "roi_7d": round(float(cs.get("gmv_7d") or 0) / cc, 2) if cc else 0.0,
                "today": i == 0,
            })

    # 走本地归档时：「近 7 日」「余额」「今日消耗」本质是当前状态，归档里没有，
    # 用最近一次实拉的快照顶上（页面会标快照时间），只补归档里没有的日期
    if arch:
        if tail.get("daily"):
            daily = tail["daily"]
        for k, v in (tail.get("day_by_adv") or {}).items():
            cell = day_by_adv.setdefault(str(k), {})
            for ds, c in (v or {}).items():
                cell.setdefault(ds, c)

    # 趋势曲线：单日按小时（今天只到当前小时），多日按天
    def _pts_hour(arr, n):
        out = []
        for h in range(n):
            c, g = arr[h]["cost"], arr[h]["gmv"]
            out.append({"label": "%02d" % h,
                        "full": "%02d:00–%02d:00" % (h, (h + 1) % 24),
                        "cost": round(c, 2), "gmv": round(g, 2),
                        "roi": round(g / c, 2) if c else 0.0})
        return out

    def _pts_day(dmap, ds_list):
        out = []
        for ds in ds_list:
            cell = dmap.get(ds) or {}
            c = cell.get("cost") or 0.0
            g = cell.get("gmv") or 0.0
            ng = cell.get("net_gmv") or 0.0
            g7 = cell.get("gmv_7d") or 0.0
            out.append({"label": ds[5:], "full": ds,
                        "cost": round(c, 2), "gmv": round(g, 2),
                        "net_gmv": round(ng, 2),
                        "net_roi": round(ng / c, 2) if c else 0.0,
                        "net_orders": int(round(cell.get("net_orders") or 0)),
                        "pay_orders": int(round(cell.get("pay_orders") or 0)),
                        "gmv_7d": round(g7, 2),
                        "roi_7d": round(g7 / c, 2) if c else 0.0,
                        "orders_7d": int(round(cell.get("orders_7d") or 0)),
                        "roi": round(g / c, 2) if c else 0.0})
        return out

    if single:
        run_today = (rg["end"].date() == now.date() and rg["end"].hour == now.hour)
        n = min(24, now.hour + 1) if run_today else 24
        curve = {"kind": "hour", "dates": [], "points": _pts_hour(total_hourly, n)}
        curve_sc = {s: {"kind": "hour", "dates": [],
                        "points": _pts_hour(total_hourly_sc[s], n)} for s in SCENES}
    else:
        curve = {"kind": "day", "dates": days, "points": _pts_day(day_map, days)}
        curve_sc = {s: {"kind": "day", "dates": days,
                        "points": _pts_day(day_map_sc[s], days)} for s in SCENES}

    plan_total_cost = sum(p["cost"] for p in plan_list) or 1.0
    for p in plan_list:
        p["share"] = round(p["cost"] / plan_total_cost * 100, 1)
    plan_list.sort(key=lambda x: -x["cost"])
    alert_n = sum(1 for p in plan_list if p["state"] in ("dry", "bad", "risk") and p["gap"] >= 50)

    # v2.2 素材审核异常：读 material_audit 的巡检缓存，看板本身不调素材接口
    audits = []
    try:
        audit_dir = os.path.join(os.path.dirname(os.path.abspath(acct.__file__)), "monitor")
        for cfg in accounts:
            fp = os.path.join(audit_dir, "audit_%s.json" % cfg["adv"])
            try:
                with open(fp, encoding="utf-8") as f:
                    d = json.load(f)
            except Exception:
                continue
            for x in d.get("rejected") or []:
                audits.append({
                    "adv": cfg["adv"], "acct": cfg["short"],
                    "ad_id": str(x.get("ad_id") or ""),
                    "plan_name": x.get("plan_name") or "",
                    "item_id": x.get("item_id"),
                    "ts": d.get("ts") or "",
                })
    except Exception as e:
        errors.append("审核缓存：%s" % str(e)[:60])

    # v2.2 成本保障（赔付）预估：读 cost_guard 的巡检缓存
    guards = []
    try:
        gdir = os.path.join(os.path.dirname(os.path.abspath(acct.__file__)), "monitor")
        for cfg in accounts:
            # 该账户关了赔付预估：不展示（哪怕旧缓存还在）
            if cfg.get("guard") is False:
                continue
            fp = os.path.join(gdir, "guard_%s.json" % cfg["adv"])
            try:
                with open(fp, encoding="utf-8") as f:
                    g = json.load(f)
            except Exception:
                continue
            # 只传「近 3 天」+「历史真正有赔付/潜力」的，避免接口被几千条日记录撑爆
            cut = (datetime.date.today() - datetime.timedelta(days=2)).strftime("%Y-%m-%d")
            for x in g.get("items") or []:
                recent = str(x.get("day") or "") >= cut
                has_val = (x.get("payout") or 0) > 0 or (x.get("potential") or 0) > 0
                if not (recent or has_val):
                    continue
                y = dict(x)
                y["adv"] = cfg["adv"]
                y["acct"] = cfg["short"]
                guards.append(y)
    except Exception as e:
        errors.append("赔付缓存：%s" % str(e)[:60])

    # 某个 topic 挂了但另一个成功：不当作整体失败，但要在页面上说清楚
    for e in _LAST_ERRS:
        msg = "部分取数失败：" + e
        if msg not in errors:
            errors.append(msg)

    out = {
        "updated": now.strftime("%H:%M:%S"),
        "day": today,
        "src": "local" if arch else "api",
        "src_at": (tail.get("at") if arch else now_s),
        "range": {"key": rg["key"], "label": rg["label"], "single": single,
                  "start": start_s, "end": end_s},
        "curve": curve,
        "curve_sc": curve_sc,
        "accounts": accts,
        "total": total,
        "daily": daily,
        "daily_sc": daily_sc,
        "day_by_adv": day_by_adv,
        "day_by_adv_sc": day_by_adv_sc,
        "plans": plan_list,
        "plan_alert": alert_n,
        "audits": audits,
        "guards": guards,
        "errors": errors,
    }
    if not arch:
        _tail_save(daily, day_by_adv, accts)
    return out


def _visible_logs(me, adv=None, n=60):
    """操作记录可见性

    - 主账号：全部（可跨账户）
    - 子账号：只本账户的记录，且看不到主账号做的（能看到其他子账号做的）
    """
    try:
        rows = qc_ops.read_log(400)
    except Exception:
        return []
    if adv:
        rows = [r for r in rows if str(r.get("adv")) == str(adv)]
    if not me.get("primary"):
        owner = (_conf().get("owner_name") or "主账号")
        hide = {owner, "主账号", "feishu", ""}
        rows = [r for r in rows if (r.get("who") or "") not in hide]
    return rows[:n]


def _today_by_plan(adv, ttl=60):
    """计划级今日实时数据（消耗/成交/ROI），60 秒缓存，避免每次点开都打报表接口"""
    now = time.time()
    c = OPS_LIVE.get(adv)
    if c and now - c["at"] < ttl:
        return c["data"]
    try:
        rows = _rep(adv,
                    datetime.date.today().strftime("%Y-%m-%d 00:00:00"),
                    datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "STAT_TIME_GRANULARITY_DAILY", ["ad_id"])
    except Exception:
        rows = []
    out = {}
    for r in rows:
        dim = (r.get("dimensions") or {}).get("ad_id") or {}
        ad = str(dim.get("ValueStr") or dim.get("Value") or "")
        if not ad:
            continue
        m = r.get("metrics") or {}
        cost = _val(m, "stat_cost")
        gmv = _val(m, "total_pay_order_gmv_include_coupon_for_roi2")
        out[ad] = {"cost": round(cost, 2), "gmv": round(gmv, 2),
                   "roi": round(gmv / cost, 2) if cost else 0.0}
    OPS_LIVE[adv] = {"at": now, "data": out}
    return out


def _cache_get(key):
    with LOCK:
        if key == "today":
            return CACHE.get("data"), CACHE.get("at") or 0
        c = (CACHE.get("ranges") or {}).get(key) or {}
        return c.get("data"), c.get("at") or 0


def _cache_put(key, data):
    with LOCK:
        if key == "today":
            CACHE["at"] = time.time()
            CACHE["data"] = data
        else:
            CACHE.setdefault("ranges", {})[key] = {"data": data, "at": time.time()}
    _cache_save(key, data)


CACHE_DIR = os.environ.get("QC_BOARD_CACHE") or os.path.join(os.path.dirname(SNAP_DIR), "cache")
CACHE_TODAY = os.path.join(CACHE_DIR, "today.json")
_WARM_AT = {}
WARM_MIN_GAP = 20        # 同一区间 20 秒内只起一次后台刷新


def _cache_save(key, data):
    """今日数据落盘：重启后第一眼也有数，不用再等一次 50 秒。"""
    if key != "today" or not data:
        return
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        tmp = CACHE_TODAY + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"at": time.time(), "data": data}, f, ensure_ascii=False)
        os.replace(tmp, CACHE_TODAY)
    except Exception as e:
        sys.stderr.write("[cache] 落盘失败：%s\n" % str(e)[:120])


def _cache_load():
    """从盘上恢复今日缓存（只补空档，不覆盖内存里更新的那份）。"""
    try:
        with open(CACHE_TODAY, encoding="utf-8") as f:
            d = json.load(f)
        data, at = d.get("data"), float(d.get("at") or 0)
        if not data:
            return False
        with LOCK:
            if not CACHE.get("data"):
                CACHE["at"] = at
                CACHE["data"] = data
        return True
    except Exception:
        return False


def _log_cache_path(adv, days):
    return os.path.join(CACHE_DIR, "opslog_%d_%d.json" % (int(adv), int(days)))


def _cache_read(path, ttl):
    """磁盘级只读缓存（不跟内存 CACHE 混，日志是低频附属数据）。

    ttl 秒内直接复用；返回 None 表示没有或过期。
    """
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        at = float(d.get("at") or 0)
        if time.time() - at > ttl:
            return None
        return d.get("data")
    except Exception:
        return None


def _cache_write(path, data):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"at": time.time(), "data": data}, f, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception as e:
        sys.stderr.write("[logcache] 落盘失败：%s\n" % str(e)[:120])


def _top_plan_ids(adv, limit=8):
    """取账户里「最值得查日志」的计划 id：按真实消耗降序。

    为什么要这样：平台账户级日志接口恒返回空（实测 1/3/7/30 天全空，带不带
    object_id 都一样），只有 object_type=AD + object_id 才有数据。所以只能
    自己挑计划。有人动过手的计划一定是有消耗的那几条，没量的小计划查了也是空。

    ⚠️ 别从 plans_<adv>.json 排：那是**计划元信息快照**，根本没有 cost 字段
       （152 条全 0），budget 又全是一档 3000，排出来等于没排，实测拿到的是
       一堆零消耗的僵尸计划，55 条日志里有大量重复。
       正确的是读日归档 `daily/<日期>.json` 的 `plans[adv]`，那里才带真 cost。
    """
    import glob
    out = []
    try:
        files = sorted(x for x in glob.glob(os.path.join(ARCHIVE_DIR, "*.json"))
                       if "_index" not in os.path.basename(x))
        for fn in reversed(files[-5:]):        # 从最新往前找 5 天，够用了
            try:
                with open(fn, encoding="utf-8") as f:
                    d = json.load(f)
            except Exception:
                continue
            bucket = (d.get("plans") or {}).get(str(adv)) or []
            rows = []
            for x in bucket:
                pid = str(x.get("id") or x.get("ad_id") or "")
                if not pid.isdigit():
                    continue
                rows.append((float(x.get("cost") or 0), pid))
            if rows:
                rows.sort(reverse=True)
                out = [pid for _, pid in rows[:limit]]
                break
    except Exception as e:
        sys.stderr.write("[logids] 取计划失败：%s\n" % str(e)[:120])
    if not out:
        # 归档还没跑到这个账户：退化成「id 最大的一批」（新计划才是人工改过的）
        try:
            snap = _plan_meta(adv) or {}
            cands = sorted((p for p in snap if str(p).isdigit()),
                           key=lambda s: (len(str(s)), str(s)), reverse=True)
            out = cands[:limit]
        except Exception:
            out = []
    return out


def _warm(key, local):
    """后台重建（非阻塞拿锁，抢不到就放弃——绝不挡住用户请求）。"""
    if not BUILD_LOCK.acquire(blocking=False):
        return
    try:
        data = _build(key, local=local)
        if data:
            _cache_put(key, data)
    except Exception as e:
        sys.stderr.write("[warm] %s 刷新失败：%s\n" % (key, str(e)[:120]))
    finally:
        BUILD_LOCK.release()


def _warm_async(key, local):
    now = time.time()
    if now - _WARM_AT.get(key, 0) < WARM_MIN_GAP:
        return False
    _WARM_AT[key] = now
    try:
        threading.Thread(target=_warm, args=(key, local), daemon=True).start()
    except Exception:
        return False
    return True


def _warm_loop():
    """营业时段每 5 分钟看一眼，今日数据超过 4 分钟没更新就在后台重建。

    这样用户打开页面基本都命中热缓存；冷启动由落盘快照兜底。
    直播板块也一起预热——它要逐主播查报表，不预热的话首次要等 20 秒。
    """
    while True:
        try:
            if 8 <= datetime.datetime.now().hour <= 23:
                _data, _at = _cache_get("today")
                if time.time() - (_at or 0) > 240:
                    _warm_async("today", False)
                # 直播：缓存超过 10 分钟就在后台重建
                with LOCK:
                    lc = LIVE_CACHE["ranges"].get("today")
                if not lc or time.time() - lc["at"] > LIVE_TTL:
                    _live_warm_async("today")
        except Exception:
            pass
        time.sleep(300)


def get_data(force=False, rng="today", src=None):
    key = _parse_rng(rng)
    local = False
    if not force and src != "api":
        try:
            local = _arch_ok(_range(key)) is not None
        except Exception:
            local = False
    ttl = LOCAL_TTL if local else (TTL if key == "today" else TTL_HIS)
    data, at = _cache_get(key)
    if not data:
        _cache_load()
        data, at = _cache_get(key)
    if data and not force and (time.time() - at < ttl):
        return data, None
    if data and not force:
        # 过期但能用：先把旧数据给出去，后台刷新。用户不再干等 50 秒。
        _warm_async(key, local)
        return data, None
    # 完全没有缓存（首次启动/清空）：只能同步建一次
    if not BUILD_LOCK.acquire(timeout=120):
        return _cache_get(key)[0], "正在更新，稍后再试"
    try:
        data, at = _cache_get(key)
        if data and not force and (time.time() - at < ttl):
            return data, None
        data = _build(key, local=local)
        _cache_put(key, data)
        return data, None
    except Exception as e:
        return _cache_get(key)[0], str(e)[:200]
    finally:
        BUILD_LOCK.release()


def _all_advs():
    try:
        return [str(c["adv"]) for c in _accounts()]
    except Exception:
        return []


def _daily_index():
    """{日期: {hash, accts, mtime, size, finalized}}。

    优先读 archive.py 维护的 _index.json（一次读全，快），没有就退回文件 stat。
    去重用「内容指纹」而不是文件时间——重写了但数字没变，不该再让用户导一遍。
    """
    out = {}
    try:
        with open(os.path.join(ARCHIVE_DIR, "_index.json"), encoding="utf-8") as f:
            idx = json.load(f)
        if isinstance(idx, dict):
            for d, v in idx.items():
                if not isinstance(v, dict):
                    continue
                out[str(d)] = {"hash": str(v.get("hash") or ""),
                               "accts": [str(x) for x in (v.get("accts") or [])],
                               "mtime": int(v.get("mtime") or 0),
                               "size": int(v.get("size") or 0),
                               "finalized": bool(v.get("finalized")),
                               "incomplete": bool(v.get("incomplete"))}
    except Exception:
        pass
    if out:
        return out
    try:
        for fn in os.listdir(ARCHIVE_DIR):
            if not fn.endswith(".json") or fn.startswith(".") or fn.startswith("_"):
                continue
            p = os.path.join(ARCHIVE_DIR, fn)
            try:
                st = os.stat(p)
            except Exception:
                continue
            out[fn[:-5]] = {"hash": "", "accts": [], "mtime": int(st.st_mtime),
                            "size": st.st_size, "finalized": False, "incomplete": False}
    except Exception:
        pass
    return out


def _finger(v):
    """一天的指纹：优先内容 hash，没有就退回 mtime 字符串"""
    return (v.get("hash") or ("m%d" % v.get("mtime", 0)))


# ── v3.6.1 单条计划趋势：只读本地归档，一次千川接口都不调 ────────────────
# 数据源 qc/daily/YYYY-MM-DD.json 里 plans[adv] 的明细，archive.py 每天 01:07 落盘。
# 实测服务器全量扫 64 天 = 140ms，所以「一次把整段区间读成一张索引」再按 ad 取，
# 比「逐天 open 找一条」更快也更好写；索引放进程内，按归档目录 mtime 失效。
TREND_CACHE = {}          # {key: (ts, payload)}  单条结果缓存
IDX_CACHE = {}            # {(days, dirkey): (ts, idx)}  整段索引缓存
TREND_TTL = 300           # 5 分钟
TREND_CACHE_MAX = 64      # 别让缓存无限长（单个 payload 约几十 KB）


def _trend_cache_key():
    """归档目录状态指纹：任何一天被重写，key 就变，旧缓存自然失效"""
    try:
        st = os.stat(ARCHIVE_DIR)
        return "%d_%d" % (int(st.st_mtime), len(os.listdir(ARCHIVE_DIR)))
    except Exception:
        return "0_0"


def _trend_scan(days):
    """把这几天读成 {ad_id: {日期: 指标}} 的大索引。

    days 是日期字符串列表（升序）。只读存在的文件；读不动的跳过，
    交给调用方通过 missing 数组告诉前端「这天没数据」。
    """
    idx = {}
    for d in days:
        p = os.path.join(ARCHIVE_DIR, d + ".json")
        if not os.path.exists(p):
            continue
        try:
            with open(p, encoding="utf-8") as f:
                blob = json.load(f)
        except Exception as e:
            sys.stderr.write("[trend] %s 读不动：%s\n" % (d, e))
            continue
        for adv, lst in (blob.get("plans") or {}).items():
            if not isinstance(lst, list):
                continue
            for pl in lst:
                if not isinstance(pl, dict):
                    continue
                # 19 位 id 超 2^53，统一 str，前端拿到数字会被截断
                aid = str(pl.get("id") or "")
                if not aid:
                    continue
                row = idx.get(aid)
                if row is None:
                    row = idx[aid] = {"adv": str(adv), "name": pl.get("name") or "",
                                      "scene": pl.get("scene") or "uni", "d": {}}
                elif not row.get("name"):
                    row["name"] = pl.get("name") or ""
                st = {"cost": float(pl.get("cost") or 0), "gmv": float(pl.get("gmv") or 0),
                      "net_gmv": float(pl.get("net_gmv") or 0),
                      "net_orders": int(pl.get("net_orders") or 0),
                      "pay_orders": int(pl.get("pay_orders") or 0),
                      "net_roi": float(pl.get("net_roi") or 0),
                      "roi": float(pl.get("roi") or 0),
                      "budget": float(pl.get("budget") or 0),
                      "goal": float(pl.get("goal") or 0)}
                # 乘方计划才有 overall_*，全域是 0，不混算
                if pl.get("overall_cost"):
                    st["overall_cost"] = float(pl.get("overall_cost") or 0)
                    st["overall_roi"] = float(pl.get("overall_roi") or 0)
                row["d"][d] = st
    return idx


def _today_plan_cell(ad):
    """从进程内「今天」缓存取这条计划的当日累计 —— 一次千川接口都不调。

    为什么需要这个：抽屉趋势只读归档 qc/daily/*.json，而归档是每天 00:10
    归「昨日」，所以趋势图里今天那一格永远是空的（标题会被前端改成「近 6 天」）。
    但首页看板本来就有今天的数（CACHE["today"]，180s TTL + 后台每 5 分钟预热），
    直接把它接过来当最后一根柱子，零额外接口调用、不占频控额度。

    返回 (cell|None, at)。cell 额外带 adv/name/scene，供归档里没有这条计划
    （今天刚建的）时也能给出名称 —— 同时保证权限校验拿得到 adv。
    """
    with LOCK:
        data = CACHE.get("data")
        at = CACHE.get("at") or 0
    if not data:
        return None, 0
    for p in (data.get("plans") or []):
        if str(p.get("id") or "") != str(ad):
            continue
        return {
            "adv": str(p.get("adv") or ""),
            "name": p.get("name") or "",
            "scene": p.get("scene") or "uni",
            "cost": float(p.get("cost") or 0),
            "gmv": float(p.get("gmv") or 0),
            "net_gmv": float(p.get("net_gmv") or 0),
            "net_orders": int(p.get("net_orders") or 0),
            "pay_orders": int(p.get("pay_orders") or 0),
            "net_roi": float(p.get("net_roi") or 0),
            "roi": float(p.get("roi") or 0),
            # ⚠️ budget 故意不传：今天是「进行中」，半天消耗本来就不该跟整日
            # 预算比。传了会让「消耗 5 元 / 预算 2000」这种正常状态被前端标成
            # 超预算红线（overspend 判定是 cost > budget，不是按时间折算）。
            # 归档里的历史天照旧带 budget，那边是已结算的整日数，比得有意义。
            "budget": 0.0,
            "goal": float(p.get("goal") or 0),
        }, at
    return None, at


def _today_cache_at():
    with LOCK:
        return CACHE.get("at") or 0


# ══════════════════════════════════════════════════════════════════════════
# v3.7.6 ad → adv/场景解析（乘方·直播计划专属，零接口）
#
# 为什么需要：抽屉的「趋势 / 分时」只从商品计划里反查 adv ——
#   ① 每日归档 qc/daily/*.json 只归档商品计划（archive.py 只拉 VIDEO_PROM_GOODS）
#   ② 内存今日缓存 CACHE["data"]["plans"] 也只含商品计划
#   ③ plans_<adv>.json 同样只含商品计划
# 乘方/全域的**直播**计划（抖音号级：一个抖音号一条计划）一条都不在里面，
# 于是打开直播计划时 /api/plan/hourly 报「找不到这条计划所属账户」、
# /api/plan/trend 返回空 days（抽屉趋势图空白）。
# 这里补一条零接口解析路径：直播日报的行（LIVE_CACHE 内存 + livesnap 落盘快照）
# 里带 ad_id / adv / scene / 主播，正好能反查 —— 用户从直播列表点进来时，
# 那份数据一定刚拉过。
# ══════════════════════════════════════════════════════════════════════════

_LIVE_PLAN_CACHE = {}      # {ad: (ts, info|None)}
_LIVE_PLAN_TTL = 60


def _live_snap_files():
    """盘上直播快照文件（新的在前）—— 跨重启也能反查直播计划"""
    try:
        names = [n for n in os.listdir(LIVE_SNAP_DIR)
                 if n.startswith("live_") and n.endswith(".json")]
    except Exception:
        return []
    out = []
    for n in names:
        try:
            p = os.path.join(LIVE_SNAP_DIR, n)
            out.append((os.path.getmtime(p), p))
        except Exception:
            pass
    out.sort(reverse=True)
    return [p for _t, p in out]


def _live_plan_sources():
    """直播日报的行集合：内存各区间 + 盘上快照，按数据新旧排（新的在前）。"""
    src = []
    try:
        with LOCK:
            buckets = list((LIVE_CACHE.get("ranges") or {}).items())
    except Exception:
        buckets = []
    for _k, b in buckets:
        b = b or {}
        rows = ((b.get("data") or {}).get("rows")) or []
        if rows:
            src.append((float(b.get("at") or 0), rows))
    for p in _live_snap_files():
        try:
            with open(p, encoding="utf-8") as f:
                blob = json.load(f)
            rows = ((blob.get("data") or {}).get("rows")) or []
            if rows:
                src.append((float(blob.get("at") or 0), rows))
        except Exception:
            continue
    src.sort(key=lambda x: -x[0])
    return [r for _at, r in src]


def _live_plan_info(ad):
    """按 ad_id 从直播日报缓存反查一条直播计划（零接口）。

    返回 None 或 {adv, scene, name, anchor_name, anchor_show, anchor_uid,
                  days:{日期:{cost,gmv,net_gmv}}, at}
    days 是各区间（yday / d7 / d30）日报里的逐日数据合并，供趋势图直接复用。
    """
    ad = str(ad)
    now = time.time()
    hit = _LIVE_PLAN_CACHE.get(ad)
    if hit and now - hit[0] < _LIVE_PLAN_TTL:
        return hit[1]
    info = None
    for rows in _live_plan_sources():
        for r in rows:
            if not isinstance(r, dict) or str(r.get("ad_id") or "") != ad:
                continue
            if info is None:
                info = {"adv": str(r.get("adv") or ""),
                        "scene": "cf" if str(r.get("scene") or "") == "cf" else "uni",
                        "name": r.get("plan_name") or "",
                        "anchor_name": r.get("anchor_name") or "",
                        "anchor_show": r.get("anchor_show") or "",
                        "anchor_uid": r.get("anchor_uid") or "",
                        "days": {}, "at": now}
            # 多区间各带一段 days：合并，新的来源先到先得
            for d, c in (r.get("days") or {}).items():
                if d and isinstance(c, dict):
                    info["days"].setdefault(d, {"cost": float(c.get("cost") or 0),
                                                "gmv": float(c.get("gmv") or 0),
                                                "net_gmv": float(c.get("net_gmv") or 0)})
    if len(_LIVE_PLAN_CACHE) > 400:
        _LIVE_PLAN_CACHE.clear()
    _LIVE_PLAN_CACHE[ad] = (now, info)
    return info


_PLANS_IDX = {"key": "", "at": 0, "idx": {}}


def _plans_index():
    """SNAP_DIR/plans_*.json（商品计划快照）→ {ad: {adv,name,scene}}，120s 缓存。

    线上 SNAP_DIR 可能有几十个 plans_<adv>.json（一个账户一份），
    每次请求都全量读盘会拖慢抽屉，所以按「文件名+mtime」做指纹缓存。
    """
    now = time.time()
    fp = []
    try:
        names = sorted(n for n in os.listdir(SNAP_DIR)
                       if n.startswith("plans_") and n.endswith(".json"))
    except Exception:
        names = []
    for n in names:
        try:
            fp.append("%s:%d" % (n, int(os.path.getmtime(os.path.join(SNAP_DIR, n)))))
        except Exception:
            pass
    key = "|".join(fp)
    if _PLANS_IDX["key"] == key and now - _PLANS_IDX["at"] < 120:
        return _PLANS_IDX["idx"]
    idx = {}
    for n in names:
        m = re.match(r"^plans_(\d+)\.json$", n)
        if not m:
            continue
        adv = m.group(1)
        try:
            with open(os.path.join(SNAP_DIR, n), encoding="utf-8") as f:
                snap = json.load(f) or {}
        except Exception:
            continue
        if not isinstance(snap, dict):
            continue
        for aid, meta in snap.items():
            if not str(aid).isdigit() or not isinstance(meta, dict):
                continue
            idx[str(aid)] = {"adv": adv, "name": meta.get("name") or "",
                             "scene": "cf" if str(meta.get("scene") or "") == "cf" else "uni"}
    _PLANS_IDX.update({"key": key, "at": now, "idx": idx})
    return idx


def _plan_adv_lookup(ad, day=None, adv_hint=""):
    """ad → {adv, name, scene, is_live, live}。

    顺序（全部零接口）：直播日报缓存 → 归档 → 今日内存缓存 → plans_*.json
                      → 前端带进来的 adv（兜底，场景不知道就按商品·全域猜）
    """
    ad = str(ad)
    live = _live_plan_info(ad)
    if live and live.get("adv"):
        return {"adv": str(live["adv"]), "name": live.get("name") or "",
                "scene": live.get("scene") or "uni", "is_live": True, "live": live}
    if day:
        row = _trend_scan([day]).get(ad)
        if row and row.get("adv"):
            return {"adv": str(row["adv"]), "name": row.get("name") or "",
                    "scene": row.get("scene") or "uni", "is_live": False, "live": None}
    tcell, _at = _today_plan_cell(ad)
    if tcell and tcell.get("adv"):
        return {"adv": str(tcell["adv"]), "name": tcell.get("name") or "",
                "scene": tcell.get("scene") or "uni", "is_live": False, "live": None}
    p = _plans_index().get(ad)
    if p and p.get("adv"):
        return {"adv": str(p["adv"]), "name": p.get("name") or "",
                "scene": p.get("scene") or "uni", "is_live": False, "live": None}
    if adv_hint:
        # 前端明确告诉了我们账户：直接用（未知场景按商品·全域查一次）
        return {"adv": str(adv_hint), "name": "", "scene": "uni",
                "is_live": False, "live": None, "guessed": True}
    return None


def _plan_product_kind(ad, adv_hint=""):
    """ad → True=商品计划 / False=直播计划 / None=判断不了（查官方接口时类型未知）。

    v3.7.7（用户报「推商品抽屉素材展示/点击/转化率没数据」）：素材接口的
    展示/点击/转化率三个字段（video.MAT_FIELDS_PROD）**只有商品计划**支持，
    直播计划带上整批 40000。所以 /api/plan/materials 要按计划类型选字段组，
    不能一律用核心组（商品计划用核心组会成功但 stats 缺这三个键 → 前端恒 0）。

    判型全部走本地缓存（直播日报 / 归档 / plans_*.json，零接口）。
    guessed（只有前端 adv、本地完全查不到）按商品计划试：直播计划被误判时
    video.materials 会自动退回核心组，不会丢素材。
    """
    try:
        info = _plan_adv_lookup(str(ad), adv_hint=adv_hint)
    except Exception:
        return None
    if not info:
        return None
    return not bool(info.get("is_live"))


# ══════════════════════════════════════════════════════════════════════════
# v3.7.4 单条计划「分时」取数（抽屉趋势支持区间选择）
#
# 为什么需要：趋势原先只读归档（按天），归档每天 00:10 才归「昨日」，
# 用户要看「今天」时只能看昨天为止。今天必须看分时才有意义。
# 官方报表接口支持按 ad_id 过滤 + STAT_TIME_GRANULARITY_HOURLY，
# 实测（2026-12-06）全域 code=0 返回 `stat_time_hour=2026-12-06 00:00 / stat_cost=52.7`。
#
# ⚠️ 两个口径必须分开，别照搬：
#   全域 topic SITE_PROMOTION_PRODUCT_AD        → 维度 stat_time_hour，消耗 stat_cost
#   乘方 topic OVERALL_ROI_PRODUCT_PROJECT      → 维度 range_stat_time_hour，消耗 stat_cost_for_roi2
# （乘方没有 stat_time_hour 这个维度，传错整块返 0，且报错很隐蔽）
#
# ⚠️ 这是**唯一会调千川接口**的趋势分支，所以要：
#   ① 只在用户明确选「今天/昨天/分时」时才走；默认区间仍走归档（零接口）
#   ② 结果进内存缓存 TTL 120s，连点同一条计划不打穿频控
#   ③ 单计划单账户，一次最多 2 个 topic（全域+乘方），不存在分页问题
# ══════════════════════════════════════════════════════════════════════════

_HOUR_CACHE = {}
_HOUR_TTL = 120

# 实测（2026-12-06）小时口径下**不能用**的指标，写死成白名单，别再传：
#   total_prepay_and_pay_settle_count_for_roi2_1h → 40000「参数错误」（只有日粒度支持）
_HOUR_METRICS = [
    "total_order_settle_amount_for_roi2_1h",
    "total_order_settle_count_for_roi2_1h",
    "total_pay_order_gmv_include_coupon_for_roi2",
    "total_pay_order_count_for_roi2",
    "total_prepay_and_pay_order_roi2",
]


def _hour_rep(adv, ad, day, scene="uni"):
    """拉这一天**单条计划**的小时数据。

    ⚠️ 只查这条计划所属的那一个 topic，不要两个都查！
    实测：同一条计划在 SITE_PROMOTION_PRODUCT_AD 和 OVERALL_ROI_PRODUCT_PROJECT
    两个 topic 下**都会返回同一份数**（ad_id 是全局唯一，topic 只影响字段名）。
    两个都查再相加 = 消耗翻倍。所以 scene 必须由归档/缓存给准。
    """
    sc = "cf" if scene == "cf" else "uni"
    dim = "range_stat_time_hour" if sc == "cf" else "stat_time_hour"
    cost_key = COST_OF[sc]
    params = {
        "advertiser_id": int(adv),
        "start_time": day + " 00:00:00", "end_time": day + " 23:59:59",
        "time_granularity": "STAT_TIME_GRANULARITY_HOURLY",
        "data_topic": TOPIC_CF if sc == "cf" else TOPIC_UNI,
        "dimensions": [dim],
        "metrics": [cost_key] + _HOUR_METRICS,
        "filters": [{"field": "ad_id", "type": 1, "operator": 7,
                     "values": [str(ad)]}],
        # ⚠️ order_by 必须按「消耗」，不能填 range_stat_time_hour：
        # 实测乘方填 range_stat_time_hour 报 40000「参数错误」，填消耗就正常。
        "order_by": [{"type": 2, "field": cost_key}],
        "page": 1, "page_size": 100,
    }
    return _rep_rows(params)


def _rep_rows(params):
    """单页报表请求（3 次退避重试）→ (rows, err)。「商品·分时」和「直播·分时」共用。"""
    last = ""
    for i in range(3):
        try:
            r = qc_api.get(REP, params)
        except Exception as e:
            last = str(e)[:70]
            time.sleep(2.0)
            continue
        if r.get("code") == 0:
            return (r.get("data") or {}).get("rows") or [], ""
        last = "code=%s %s" % (r.get("code"), str(r.get("message"))[:70])
        if r.get("code") in (40100, 40110):
            time.sleep(3.5 + i * 3.0)      # 共享额度：只退避不猛打
            continue
        break
    return [], last


# 乘方·直播分时：直播 topic 没有 ad_id 维度（一个抖音号一条计划），
# 只能按账户拉「小时 × 主播」的整表，再在本地按主播过滤出这一条计划。
# 一个账户一天一次、300s 缓存；不翻页、不限批量拉，频控风险和直播页看一次一样。
_LIVE_HOUR_CACHE = {}          # {"adv|day": (ts, rows)}
_LIVE_HOUR_TTL = 300
# 与 live.hourly_cf 实测跑通的那份请求保持一致：直播小时粒度只传这 4 个指标。
# ⚠️ 别加 stat_cost_for_overall_roi2 / 任何 _fork 字段，小时粒度可能直接 40000。
_LIVE_HOUR_METRICS = [
    "stat_cost",
    "total_pay_order_gmv_include_coupon_for_roi2",
    "total_order_settle_amount_for_roi2_1h",
    "total_order_settle_count_for_roi2_1h",
]


def _live_hour_rows(adv, day):
    """乘方直播：账户级「小时 × 主播」行，带 300s 缓存 → (rows, err)。"""
    k = "%s|%s" % (adv, day)
    hit = _LIVE_HOUR_CACHE.get(k)
    if hit and time.time() - hit[0] < _LIVE_HOUR_TTL:
        return hit[1], ""
    params = {
        "advertiser_id": int(adv),
        "start_time": day + " 00:00:00", "end_time": day + " 23:59:59",
        "time_granularity": "STAT_TIME_GRANULARITY_HOURLY",
        "data_topic": TOPIC_LIVE_CF,
        "dimensions": ["range_stat_time_hour", "anchor_name",
                       "anchor_id", "anchor_show_id"],
        "metrics": list(_LIVE_HOUR_METRICS),
        "filters": [],
        "order_by": [{"type": 2, "field": "stat_cost"}],
        "page": 1, "page_size": 100,
    }
    rows, err = _rep_rows(params)
    if rows:
        if len(_LIVE_HOUR_CACHE) > 200:
            _LIVE_HOUR_CACHE.clear()
        _LIVE_HOUR_CACHE[k] = (time.time(), rows)
    return rows, err


def _live_filter_anchor(rows, anchor_show, anchor_name):
    """账户级小时行里挑出这条直播计划所属主播的行 → (rows, err)。

    多主播账户必须过滤：不过滤画出来的是账户合计，不是这条计划的数。
    维度值对不上时（接口偶尔不回维度值），只有单主播才敢直接用。
    """
    def _s(x, key):
        v = ((x.get("dimensions") or {}).get(key)) or {}
        return str(v.get("ValueStr") or "")

    if not rows:
        return [], ""          # 整表本来就没数据：不是“拆不出来”，别报错
    if anchor_show:
        out = [x for x in rows if _s(x, "anchor_show_id") == str(anchor_show)]
        if out:
            return out, ""
    if anchor_name:
        out = [x for x in rows if _s(x, "anchor_name") == str(anchor_name)]
        if out:
            return out, ""
    seen = set()
    for x in rows:
        seen.add(_s(x, "anchor_show_id") or _s(x, "anchor_name"))
    if len(seen) == 1:
        return rows, ""
    return [], "分时接口没回这条计划的主播维度，无法把账户合计拆成单条直播计划"


def plan_hourly(ad, day=None, adv_hint=""):
    """单条计划某一天的分时曲线（24 格，缺的小时不补零 → 前端画折线）。

    返回 {ok, ad, adv, scene, day, hours:[{h, cost, gmv, net_gmv, net_orders, ...}],
          total:{cost,gmv,net_gmv,net_orders,pay_orders,net_roi}, as_of, errors, source}
    source: "api"=刚拉的 / "cache"=内存缓存
    v3.7.6：乘方直播计划走直播 topic（小时 × 主播，本地按主播过滤）；
    全域直播接口没有小时维度，直接给明确 error，不再报「找不到账户」。
    adv_hint：前端可带上账户 id（如 openPlan 里已知的 adv），解析失败时兜底用。
    """
    day = (day or datetime.date.today().isoformat())[:10]
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", day):
        day = datetime.date.today().isoformat()

    k = "%s|%s" % (ad, day)
    hit = _HOUR_CACHE.get(k)
    if hit and (time.time() - hit[0]) < _HOUR_TTL:
        p = dict(hit[1])
        p["source"] = "cache"
        return p

    # 先确认这条计划属于哪个账户 + 哪个场景 —— 不知道 adv 就没法查，
    # 不知道 scene 就会两个 topic 都查（实测同一条计划两边都返数，相加会翻倍）
    info = _plan_adv_lookup(ad, day, adv_hint)
    if not info or not info.get("adv"):
        return {"ok": False, "ad": str(ad),
                "error": "找不到这条计划所属账户（可能刚建或已删除）"}
    adv = str(info.get("adv") or "")
    name = info.get("name") or ""
    scene = info.get("scene") or "uni"
    is_live = bool(info.get("is_live"))
    live = info.get("live") or {}

    if is_live and scene != "cf":
        # 全域直播 SITE_PROMOTION_POST_DATA_LIVE 只有 stat_time_day，没有小时维度
        return {"ok": False, "ad": str(ad), "adv": adv, "name": name, "scene": scene,
                "day": day, "is_live": True, "errors": [], "source": "unsupported",
                "error": "全域直播报表只有按天维度，没有分时数据——请切到「趋势」看日曲线"}
    if is_live:
        rows, err = _live_hour_rows(adv, day)
        rows, ferr = _live_filter_anchor(rows, live.get("anchor_show"), live.get("anchor_name"))
        errs = [e for e in (err, ferr) if e]
    else:
        rows, err = _hour_rep(adv, ad, day, scene)
        errs = [err] if err else []

    # 逐行转成前端要的小时格子
    byh = {}
    for x in rows:
        m = x.get("metrics") or {}
        dm = x.get("dimensions") or {}

        def _val(k):
            v = m.get(k) or {}
            try:
                return float(v.get("Value") or 0)
            except Exception:
                return 0.0

        # 小时序号：全域给 ValueStr "YYYY-MM-DD HH:00"，乘方给 "HH:00 ~ HH:00"，
        # 两个都在 ValueStr 里带 "HH:" 片段，统一用正则抓第一个
        txt = ""
        for dv in (dm.get("stat_time_hour"), dm.get("range_stat_time_hour")):
            if isinstance(dv, dict) and dv.get("ValueStr"):
                txt = dv.get("ValueStr") or ""
                break
        mo = re.search(r"(\d{2}):\d{2}", txt)
        if not mo:
            continue
        hr = int(mo.group(1))
        if not (0 <= hr <= 23):
            continue
        # 直播乘方：消耗字段是标准名 stat_cost（不带 _for_roi2）
        if is_live:
            cost = _val("stat_cost")
        else:
            cost = _val("stat_cost_for_roi2") if scene == "cf" else _val("stat_cost")
        c = byh.setdefault(hr, {"h": hr, "cost": 0.0, "gmv": 0.0, "net_gmv": 0.0,
                                "net_orders": 0, "pay_orders": 0})
        c["cost"] += cost
        c["gmv"] += _val("total_pay_order_gmv_include_coupon_for_roi2")
        c["net_gmv"] += _val("total_order_settle_amount_for_roi2_1h")
        c["net_orders"] += int(_val("total_order_settle_count_for_roi2_1h"))
        c["pay_orders"] += int(_val("total_pay_order_count_for_roi2"))
    hours = [byh[h] for h in sorted(byh)]

    tot = {"cost": 0.0, "gmv": 0.0, "net_gmv": 0.0, "net_orders": 0, "pay_orders": 0}
    for x in hours:
        for f in tot:
            tot[f] += x[f]
    tot["net_orders"] = int(tot["net_orders"])
    tot["pay_orders"] = int(tot["pay_orders"])
    tot["net_roi"] = round(tot["net_gmv"] / tot["cost"], 2) if tot["cost"] else 0.0

    now = time.time()
    # 空小时别静默：说清为什么没柱子。adv_hint 兜底（前端只给了账户、
    # 归档/直播缓存都不认识这条计划）时，额外提醒可能是直播计划。
    if hours:
        note = ""
    elif is_live:
        note = "直播接口这天没有这条计划的小时行（没开播 / 没投放？）"
    else:
        note = "这个 topic 这天没有这条计划的小时行（计划可能不在投）"
        if info.get("guessed"):
            note += ("；账户是按前端传的 adv 兜底查的（商品归档里没有这条计划）——"
                     "若是乘方直播计划，先打开一次「直播」页让日报进缓存，再点进来")
    payload = {
        "ok": True, "ad": str(ad), "adv": adv, "name": name, "scene": scene,
        "day": day, "hours": hours, "total": tot,
        "as_of": int(now), "errors": errs, "source": "api",
        "is_live": is_live,
        # 直播计划是「抖音号级」：分时按主播过滤，把主播一起回给前端备查
        "anchor_name": live.get("anchor_name") or "",
        "anchor_show": live.get("anchor_show") or "",
        # 数据最细到小时：本小时还没走完的话，最后一格是「进行中」
        "partial_hour": (datetime.date.today().isoformat() == day),
        "note": note,
    }
    if len(_HOUR_CACHE) > 200:
        _HOUR_CACHE.clear()
    _HOUR_CACHE[k] = (now, payload)
    return payload


def _live_trend_payload(ad, want, live):
    """乘方/全域直播计划的趋势：只用直播日报缓存里的逐日数，零接口。

    直播日报的 day 里只有 cost/gmv/net_gmv（没有预算/订单数），
    前端缺字段一律按 0 处理，不会画错；口径在 note 里说清。
    """
    tday = datetime.date.today().isoformat()
    series, missing = [], []
    for d in want:
        c = (live.get("days") or {}).get(d)
        if c is None:
            missing.append(d)
            continue
        cost = float(c.get("cost") or 0)
        gmv = float(c.get("gmv") or 0)
        net = float(c.get("net_gmv") or 0)
        series.append({
            "d": d, "cost": cost, "gmv": gmv, "net_gmv": net,
            "net_orders": 0, "pay_orders": 0,
            "roi": round(gmv / cost, 2) if cost else 0.0,
            "net_roi": round(net / cost, 2) if cost else 0.0,
            "budget": 0.0, "goal": 0.0,
        })
    partial = any(x["d"] == tday for x in series)
    if series:
        note = ("直播计划不在商品归档里，趋势取自直播日报缓存"
                "（只有消耗/成交，没有预算和订单数口径）")
        if missing:
            note += "；%d 天没缓存（直播页按 7/30 天区间会缓存日报）" % len(missing)
    else:
        note = ("直播计划不在商品归档里，历史趋势只能来自直播日报缓存 —— "
                "当前缓存里没有这条计划的逐日数据，先打开一次「直播」页（近 7/30 天）再回来")
    return {"ok": True, "ad": str(ad), "adv": str(live.get("adv") or ""),
            "name": live.get("name") or "", "scene": live.get("scene") or "uni",
            "is_live": True, "days": series, "missing": missing,
            "cur": series[-1] if series else None,
            "partial": partial, "as_of": int(time.time()) if partial else None,
            "note": note}


def plan_trend(ad, days=30, adv_hint=""):
    """单条计划近 N 天趋势。

    ad: 计划 id（字符串）。days: 天数，1~120 会被夹紧。
    返回 {ok, ad, name, adv, scene, days:[...], missing:[...], cur:{...},
          partial:bool, as_of:int}
    cur 是最后一天数据（前端用它显示「今天/昨天」的口径说明）。
    v3.7.3 追加：最后一天若是「今天」，从内存今日缓存补一根柱子并标 partial，
    as_of 是那份今日缓存的采集时间戳（前端显示「截至 HH:MM」）。
    v3.7.6：商品归档里查不到时，再试直播日报缓存（乘方/全域直播计划）——
    纯本地缓存，零接口；adv_hint 是前端可选的账户兜底，只用于权限/提示。
    """
    try:
        days = int(days)
    except Exception:
        days = 30
    days = max(1, min(120, days))

    # v3.7.3：key 里带上「今日缓存」的粗粒度时间戳 —— 今日那份数每 4 分钟重建，
    # 不让它进 key 的话，趋势会一直停在 5 分钟前的那一根柱子上。
    _tat = _today_cache_at()
    key = "%s|%s|%d|%d|%s" % (ad, _trend_cache_key(), days,
                              int(_tat // TREND_TTL) if _tat else 0, adv_hint or "")
    hit = TREND_CACHE.get(key)
    if hit and (time.time() - hit[0]) < TREND_TTL:
        return hit[1]

    # 日期列表：从今天往前 days 天（归档只到昨天，今天那份还没生成）
    today = datetime.date.today()
    want = [(today - datetime.timedelta(days=n)).isoformat() for n in range(days - 1, -1, -1)]

    # 索引级缓存：同一区间只扫一次盘。没有它的话，连点 5 条计划就扫 5 遍
    # （本机 U 盘实测单次 1.2s，线上 SSD 约 140ms，但能省就省）
    ikey = "%d|%s" % (days, _trend_cache_key())
    ihit = IDX_CACHE.get(ikey)
    if ihit and (time.time() - ihit[0]) < TREND_TTL:
        idx = ihit[1]
    else:
        idx = _trend_scan(want)
        if len(IDX_CACHE) > 8:
            IDX_CACHE.clear()
        IDX_CACHE[ikey] = (time.time(), idx)

    row = idx.get(str(ad))
    # v3.7.3：「今天」这一格归档里永远没有（归档每天 00:10 才归昨日）。
    # 从内存今日缓存补一根柱子，前端标成「进行中」并显示「截至 HH:MM」。
    tcell, t_at = _today_plan_cell(ad)
    tday = today.isoformat()

    if row is None and tcell is None:
        # 商品归档 / 今日缓存都没有 → 很可能是乘方·直播计划（归档只归商品计划）。
        # 直播日报缓存里有这条计划就能给趋势；没有就给明确 note，别回空图。
        _live = _live_plan_info(ad) or {}
        if _live.get("adv"):
            payload = _live_trend_payload(ad, want, _live)
            payload["scene"] = _live.get("scene") or "uni"
        elif adv_hint:
            payload = {"ok": True, "ad": str(ad), "adv": str(adv_hint), "name": "",
                       "scene": "uni", "is_live": True, "days": [], "missing": want,
                       "cur": None, "partial": False, "as_of": None,
                       "note": "没有归档到这条计划（直播计划不进商品归档）：趋势只能"
                               "来自直播日报缓存，先打开一次「直播」页（近 7/30 天）再回来"}
        else:
            payload = {"ok": True, "ad": str(ad), "name": "", "adv": "", "scene": "uni",
                       "days": [], "missing": want, "cur": None, "partial": False,
                       "as_of": None,
                       "note": "归档里没有这条计划（可能新建不满一天，或已删除）"}
    elif row is None:
        # 归档里没有、今日缓存里有：今天新开的商品计划，只有当日一根柱子
        item = {"d": tday}
        item.update(tcell)
        payload = {"ok": True, "ad": str(ad), "name": tcell.get("name") or "",
                   "adv": str(tcell.get("adv") or ""),
                   "scene": tcell.get("scene") or "uni",
                   "days": [item], "missing": [d for d in want if d != tday],
                   "cur": item,
                   "partial": True, "as_of": int(t_at) or None,
                   "note": "今天新开的计划，只有当日数据"}
    else:
        series, missing = [], []
        for d in want:
            if d == tday:
                continue                    # 今天单独处理，见下
            cell = row["d"].get(d)
            if cell is None:
                missing.append(d)      # 缺天不补零：补零会画出一条假谷底
                continue
            item = {"d": d}
            item.update(cell)
            series.append(item)
        partial = False
        if tcell is not None:
            item = {"d": tday}
            item.update(tcell)
            series.append(item)
            partial = True
        payload = {"ok": True, "ad": str(ad), "name": row["name"],
                   "adv": row["adv"], "scene": row["scene"],
                   "days": series, "missing": missing,
                   "cur": series[-1] if series else None,
                   "partial": partial, "as_of": (int(t_at) or None) if partial else None,
                   "note": "" if partial else
                           "今天的数还没进归档（归档每天 00:10 归昨日），这里只到昨天"}
    if len(TREND_CACHE) > TREND_CACHE_MAX:
        TREND_CACHE.clear()
    TREND_CACHE[key] = (time.time(), payload)
    return payload


def _ledger():
    try:
        with open(EXPORT_LEDGER, encoding="utf-8") as f:
            d = json.load(f)
        if not isinstance(d, dict):
            return {"exported": {}, "last": None}
        d.setdefault("exported", {})
        return d
    except Exception:
        return {"exported": {}, "last": None}


def _ledger_save(d):
    try:
        tmp = EXPORT_LEDGER + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        os.replace(tmp, EXPORT_LEDGER)
    except Exception as e:
        sys.stderr.write("[export] 台账写不进去：%s\n" % e)


def _pending_dates(idx=None, sel=None):
    """待导日期 = 没导过 / 内容变了 / 上次只导了部分账户

    按「日期 × 账户覆盖」算，不再看文件时间：重写但数字没变的日期不会重复冒出来。
    """
    idx = idx if idx is not None else _daily_index()
    exp = _ledger().get("exported") or {}
    allacc = set(_all_advs())
    out = []
    for d in sorted(idx):
        v = idx[d]
        e = exp.get(d)
        if not isinstance(e, dict):          # 没导过，或老格式（只有时间戳）
            out.append(d)
            continue
        if str(e.get("h") or "") != _finger(v):
            out.append(d)
            continue
        if not set(str(x) for x in (e.get("advs") or [])) >= allacc:
            out.append(d)                     # 上次只导了部分账户
    return out


def _export_state():
    """页面顶部那行「上次导出 · 待导出」用"""
    idx = _daily_index()
    led = _ledger()
    pend = _pending_dates(idx)
    days = sorted(idx)
    age = None
    if led.get("last"):
        try:
            t = datetime.datetime.strptime(str(led["last"]), "%Y-%m-%d %H:%M:%S")
            age = max(0, (datetime.datetime.now() - t).days)
        except Exception:
            age = None
    return {"days": len(days), "pending": len(pend),
            "first": days[0] if days else None,
            "last_date": days[-1] if days else None,
            "dates": days[:400],          # 前端用来算「所选区间里实际有几天归档」
            "last_export": led.get("last"), "last_export_age": age,
            "accounts": [{"adv": str(c["adv"]), "short": c.get("short") or c.get("alias"),
                          "alias": c.get("alias")} for c in _accounts()]}


def _export_readme(dates, sel=None, subset=False):
    now_s = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    scope = ("全部账户（%d 个）" % len(sel)) if (sel and not subset) else \
            ("部分账户（%d 个，totals 只统计所选账户）" % len(sel or []))
    return ("油墩子千川投放助手 · 数据归档导出\n"
            "生成时间：%s\n"
            "覆盖日期：%s ~ %s（共 %d 天）\n"
            "账户范围：%s\n\n"
            "目录内容\n"
            "  daily/YYYY-MM-DD.json   每天一份，账户级 + 计划级原始数据（CSV 格式导出时无此目录）\n"
            "  账户级_每日.csv          日期 × 账户 一行一条（CSV 格式才有）\n"
            "  计划级_每日明细.csv      日期 × 账户 × 计划 一行一条（CSV 格式才有）\n"
            "  accounts.json           账户清单（alias 为别名，adv 为千川账户 ID）\n\n"
            "字段口径（与看板一致）\n"
            "  cost        整体消耗（元）\n"
            "  gmv         含券成交金额（元）\n"
            "  roi         gmv ÷ cost（整体支付 ROI）\n"
            "  net_gmv     净成交金额（字段 total_order_settle_amount_for_roi2_1h）\n"
            "  net_orders  净成交订单数（total_order_settle_count_for_roi2_1h）\n"
            "  net_roi     net_gmv ÷ cost（平台按这个算成本保障赔付）\n"
            "  pay_orders  整体支付订单数\n"
            "  gmv_7d / orders_7d  7 日结算金额 / 单数\n\n"
            "定案规则\n"
            "  千川 T+7 回传，8 天内数字还会变。所以距今 < 8 天的日期标记 finalized=false，\n"
            "  服务器每晚重拉覆盖；>= 8 天的标记 finalized=true，之后不再改动。\n"
            "  同一日期重复导出时，后一次的文件覆盖前一次即可（文件名就是日期，天然去重）。\n\n"
            "解压\n"
            "  unzip qcdata_*.zip -d <目录>\n"
            % (now_s, dates[0] if dates else "-", dates[-1] if dates else "-", len(dates), scope))


def _subset_day(j, sel):
    """按所选账户裁剪一天的归档，并把 totals 重算成子集口径（否则总数对不上明细）"""
    a_out = {k: v for k, v in (j.get("accts") or {}).items() if k in sel}
    p_out = {k: v for k, v in (j.get("plans") or {}).items() if k in sel}
    t = {"cost": 0.0, "gmv": 0.0, "net_gmv": 0.0, "gmv_7d": 0.0,
         "net_orders": 0, "pay_orders": 0, "orders_7d": 0}
    for v in a_out.values():
        for k in ("cost", "gmv", "net_gmv", "gmv_7d"):
            t[k] += float(v.get(k) or 0)
        for k in ("net_orders", "pay_orders", "orders_7d"):
            t[k] += int(v.get(k) or 0)
    for k in ("cost", "gmv", "net_gmv", "gmv_7d"):
        t[k] = round(t[k], 2)
    out = dict(j)
    out["accts"] = a_out
    out["plans"] = p_out
    out["totals"] = t
    out["subset_accounts"] = sorted(sel)
    return out


def _csv_cell(v):
    s = "" if v is None else str(v)
    if any(ch in s for ch in ',"\n\r'):
        s = '"' + s.replace('"', '""') + '"'
    return s


def _csv_pair(dates, sel):
    """账户级 + 计划级两张表；带 UTF-8 BOM，Excel 双击不乱码"""
    h1 = ["日期", "账户别名", "账户ID", "消耗", "成交额", "净成交额", "净成交单数", "支付单数",
          "7日结算额", "7日结算单数", "整体ROI", "净成交ROI"]
    h2 = ["日期", "账户别名", "账户ID", "计划ID", "计划名", "消耗", "成交额", "净成交额",
          "净成交单数", "支付单数", "7日结算额", "整体ROI", "净成交ROI"]
    r1, r2 = [h1], [h2]
    for d in dates:
        try:
            with open(os.path.join(ARCHIVE_DIR, d + ".json"), encoding="utf-8") as f:
                j = json.load(f)
        except Exception:
            continue
        for adv in sel:
            a = (j.get("accts") or {}).get(adv) or {}
            nm = a.get("alias") or a.get("short") or adv
            if a:
                r1.append([d, nm, adv, a.get("cost") or 0, a.get("gmv") or 0,
                           a.get("net_gmv") or 0, a.get("net_orders") or 0,
                           a.get("pay_orders") or 0, a.get("gmv_7d") or 0,
                           a.get("orders_7d") or 0, a.get("roi") or 0, a.get("net_roi") or 0])
            for p in (((j.get("plans") or {}).get(adv)) or []):
                r2.append([d, nm, adv, p.get("id"), p.get("name") or "",
                           p.get("cost") or 0, p.get("gmv") or 0, p.get("net_gmv") or 0,
                           p.get("net_orders") or 0, p.get("pay_orders") or 0,
                           p.get("gmv_7d") or 0, p.get("roi") or 0, p.get("net_roi") or 0])

    def dump(rows):
        return "\ufeff" + "\n".join(",".join(_csv_cell(x) for x in r) for r in rows) + "\n"

    return dump(r1), dump(r2)


def _build_export_zip(dates, sel=None, fmt="raw"):
    """打包归档。刻意不含 token/app/feishu 凭证

    fmt=raw → daily/*.json（原样或按账户裁剪）
    fmt=csv → 账户级、计划级两张 CSV（Excel 直接打开）
    """
    allacc = _all_advs()
    sel = [str(x) for x in (sel or allacc)]
    subset = set(sel) != set(allacc)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        if fmt == "csv":
            a, p = _csv_pair(dates, sel)
            z.writestr("账户级_每日.csv", a)
            z.writestr("计划级_每日明细.csv", p)
        else:
            for d in dates:
                p = os.path.join(ARCHIVE_DIR, d + ".json")
                if not os.path.exists(p):
                    continue
                if subset:
                    try:
                        with open(p, encoding="utf-8") as f:
                            j = json.load(f)
                    except Exception:
                        continue
                    z.writestr("daily/%s.json" % d,
                               json.dumps(_subset_day(j, set(sel)), ensure_ascii=False, indent=1))
                else:
                    z.write(p, "daily/%s.json" % d)
        try:
            ap = acct.path()
            if ap and os.path.exists(ap):
                if subset:
                    with open(ap, encoding="utf-8") as f:
                        conf = json.load(f)
                    conf = dict(conf)
                    conf["accounts"] = [a for a in (conf.get("accounts") or [])
                                        if str(a.get("adv")) in set(sel)]
                    z.writestr("accounts.json", json.dumps(conf, ensure_ascii=False, indent=1))
                else:
                    z.write(ap, "accounts.json")
        except Exception as e:
            sys.stderr.write("[export] accounts.json 未入包：%s\n" % e)
        z.writestr("README.txt", _export_readme(dates, sel, subset))
    return buf.getvalue(), subset


LIVE_TAIL = os.environ.get("QC_LIVE_TAIL") or os.path.join(os.path.dirname(ARCHIVE_DIR),
                                                          "live_tail.json")

# 归档 → 原始报表行：把 daily/*.json 还原成千川返回的那种 rows 结构，
# 这样 _build 里所有聚合逻辑一行都不用改，口径天然一致
_M_HOUR = "stat_time_hour"
_M_DAY = "stat_time_day"
_M_AD = "ad_id"


def _mk_row(dim_key, dim_val, src):
    return {"dimensions": {dim_key: {"ValueStr": dim_val}},
            "metrics": {
                "stat_cost": {"Value": src.get("cost") or 0},
                "total_pay_order_gmv_include_coupon_for_roi2": {"Value": src.get("gmv") or 0},
                "total_pay_order_count_for_roi2": {"Value": src.get("pay_orders") or 0},
                "total_order_settle_amount_for_roi2_1h": {"Value": src.get("net_gmv") or 0},
                "total_order_settle_count_for_roi2_1h": {"Value": src.get("net_orders") or 0},
                "total_order_settle_amount_for_roi2_7d": {"Value": src.get("gmv_7d") or 0},
                "total_order_settle_count_for_roi2_7d": {"Value": src.get("orders_7d") or 0},
            }}


def _arch_ok(rg):
    """区间里每一天都有「完整且已定案」的归档 → 返回 {日期: 归档 dict}，否则 None"""
    out = {}
    for d in rg["days"]:
        p = os.path.join(ARCHIVE_DIR, d + ".json")
        try:
            with open(p, encoding="utf-8") as f:
                j = json.load(f)
        except Exception:
            return None
        if not j.get("finalized") or j.get("incomplete") or not j.get("accts"):
            return None
        out[d] = j
    return out


def _arch_hours(arch, adv, d):
    a = ((arch.get(d) or {}).get("accts") or {}).get(str(adv)) or {}
    hrs = a.get("hourly") or []
    if len(hrs) != 24:
        raise RuntimeError("归档缺分时 %s" % d)
    return [_mk_row(_M_HOUR, "%s %02d:00:00" % (d, h), hrs[h]) for h in range(24)]


def _arch_day_row(arch, adv, d):
    a = ((arch.get(d) or {}).get("accts") or {}).get(str(adv)) or {}
    if a.get("cost") is None:
        return None
    return _mk_row(_M_DAY, d, a)


def _arch_plan_rows(arch, adv, days):
    acc = {}
    for d in days:
        for p in (((arch.get(d) or {}).get("plans") or {}).get(str(adv))) or []:
            c = acc.setdefault(p.get("id"), {"cost": 0.0, "gmv": 0.0, "net_gmv": 0.0,
                                             "net_orders": 0, "pay_orders": 0,
                                             "gmv_7d": 0.0, "orders_7d": 0})
            for k in c:
                c[k] += p.get(k) or 0
    return [_mk_row(_M_AD, aid, v) for aid, v in acc.items()]


def _tail_load():
    try:
        with open(LIVE_TAIL, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _tail_save(daily, day_by_adv, accts):
    """存一份「最近一次实拉」的尾巴：近 7 日趋势 + 余额 + 今日消耗。

    看历史区间走本地归档时，这三块本质上是「当前状态」（近 7 日、余额），
    归档里没有，用最近一次实拉的快照顶上，页面上会标「快照 xx:xx」。
    """
    try:
        now = datetime.datetime.now()
        tail = {"at": now.strftime("%Y-%m-%d %H:%M:%S"),
                "updated": now.strftime("%H:%M:%S"),
                "daily": daily,
                "day_by_adv": day_by_adv or {},
                "bal": {str(a["adv"]): a.get("bal") for a in accts if a.get("bal")},
                "today_cost": {str(a["adv"]): a.get("today_cost") for a in accts}}
        tmp = LIVE_TAIL + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(tail, f, ensure_ascii=False)
        os.replace(tmp, LIVE_TAIL)
    except Exception as e:
        sys.stderr.write("[tail] 写入失败 %s\n" % e)


def _demo_enabled():
    """演示模式是否对本部署可用。

    只有环境变量 QC_DEMO_ENABLE=1 才算开 —— 这是「只给主理人自己用」的硬闸：
    发给客户的部署包不设这个变量，`/demo` 入口、`/api/demo/switch` 接口、
    设置页上的开关卡片全部不生效（见发布脚本的剥离逻辑）。
    """
    return (os.environ.get("QC_DEMO_ENABLE") or "").strip() == "1"


def _demo_inject(html, mode, show_exit=False):
    """给演示页注入一小段脚本

    1) 让页面里所有 /api/ 请求自动带上 demo 参数（不动磁盘文件，只在演示返回时插）
    2) 支持 ?tab=create|adjust|auth 自动切到对应 tab，方便截图
    3) show_exit=True 时在横幅右侧加「退出演示」按钮（只有已登录主账号才传 True）

    注意：这是模块级函数，拿不到 self。判断登录态必须在调用方做（handler 里
    `self._user()`），再以参数传进来 —— 早期版本在这里直接写 self._user()，
    被 except Exception 吞成 NameError，按钮永远不出现。
    """
    snip = ("<script>(function(){var M=\"%s\",f=window.fetch;window.fetch=function(u,o){"
            "try{if(typeof u===\"string\"&&u.indexOf(\"/api/\")===0&&u.indexOf(\"demo=\")<0)"
            "{u+=((u.indexOf(\"?\")<0)?\"?\":\"&\")+\"demo=\"+M;}}catch(e){}"
            "return f(u,o);};"
            "var T=new URLSearchParams(location.search).get(\"tab\");"
            "if(T){setTimeout(function(){var e=document.querySelector('.tab[data-t=\"'+T+'\"]');"
            "if(e)e.click();},700);}"
            "var SC=new URLSearchParams(location.search).get(\"scroll\");"
            "if(SC){setTimeout(function(){window.scrollTo(0,parseInt(SC)||0);},900);}"
            "var SN=new URLSearchParams(location.search).get(\"scene\");"
            "if(SN){setTimeout(function(){var b=document.querySelector('#scenes button[data-s=\\\"'+SN+'\\\"]');"
            "if(b)b.click();},1100);}"
            "var PB=new URLSearchParams(location.search).get(\"probe\");"
            "if(PB){setTimeout(function(){var w=function(s){var e=document.querySelector(s);"
            "return e?Math.round(e.getBoundingClientRect().width):-1};"
            "document.title='PW='+window.innerWidth+' SW='+document.documentElement.scrollWidth"
            "+' BW='+document.body.scrollWidth+' K='+w('.kpis')+' M='+w('.meta')"
            "+' T='+w('#tabs')+' R='+w('#ranges')+' C='+w('.chart');},1800);}"
            "var TP=new URLSearchParams(location.search).get(\"tip\");"
            "if(TP){setTimeout(function(){var c=document.querySelector('.g-chip[data-tip]');"
            "if(c)c.click();},2000);}"
            "var AC=new URLSearchParams(location.search).get(\"acct\");"
            "if(AC){setTimeout(function(){var e=document.querySelectorAll('#tabs .tab')[parseInt(AC)||0];"
            "if(e)e.click();},1300);}"
            "})();</script>" % mode)
    html = html.replace("</head>", snip + "</head>", 1)
    # v3.5.6 演示模式横幅：别人拿到链接时一眼看出这是演示数据，不会当成真实账户
    banner = ("<div id=\"qc-demo-bar\" style=\"position:fixed;left:0;right:0;bottom:0;z-index:9999;"
              "background:rgba(37,99,235,.94);color:#fff;font:12.5px/1.6 -apple-system,"
              "BlinkMacSystemFont,'PingFang SC',sans-serif;padding:6px 12px;text-align:center;"
              "backdrop-filter:blur(8px);pointer-events:none\">"
              "演示模式 · 账户名/计划名/达人昵称均已脱敏，数据为虚构，仅供功能展示"
              "%s</div>")
    # v3.6.3：进演示后 /admin 被拦住，主理人就没有「退出演示」的入口了，只能等
    # qcd cookie 30 分钟自然过期。所以给横幅加一个退出按钮 —— 但它只在
    # 「已登录的主账号」浏览器里出现：客户拿链接（没登录 cookie）看不到这个按钮。
    tail = ""
    if show_exit:
        # 注意：这里的 mode 由 Python 直接拼进去 —— 横幅脚本和 <head> 里那段注入脚本
        # 是两个独立 <script>，那边的 M 是函数内变量，这里取不到（会 ReferenceError）。
        _mx = mode
        tail = ("<button id=\"qc-demo-exit\" style=\"pointer-events:auto;margin-left:14px;"
                "padding:2px 12px;border-radius:7px;border:1px solid rgba(255,255,255,.55);"
                "background:rgba(255,255,255,.14);color:#fff;font:inherit;cursor:pointer\">"
                "退出演示</button>"
                "<script>document.getElementById('qc-demo-exit').onclick=function(){"
                "var b=this;b.disabled=true;b.textContent='正在退出…';"
                "fetch('/api/demo/switch?on=0',{method:'POST'})"
                ".then(function(r){return r.json()})"
                ".then(function(j){location.href=(j&&j.ok)?'/admin':'/?demo=" + _mx + "';})"
                ".catch(function(){location.href='/admin';});};</script>")
    html = html.replace("</body>", (banner % tail) + "</body>", 1)
    return html


def _demo_load(name):
    """读内置演示数据（和 board.py 同目录）。文件缺失时演示模式自动失效，不影响正常看板"""
    try:
        with open(os.path.join(HERE, name), encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        sys.stderr.write("[demo] %s 读取失败：%s\n" % (name, e))
        return None


# v3.7.9 demo 补丁：演示站「模拟写」—— 演示访客在演示模式里点调控新建/编辑、
# 挂素材、调价时，后端只写内存覆盖层（重启即清空），绝不触碰线上接口。
# 目的：演示版能完整走一遍 v3.7.7~v3.7.9 的新功能，而不是点一下就 403「只读」。
_DEMO_TASK_OVR = {}      # task_id -> 被模拟修改的字段（name/budget/duration/roi2_goal/status）
_DEMO_NEW_TASKS = []     # 演示里新建的调控任务（内存）


def _demo_apply_ovr(t):
    """把演示访客「模拟修改」的字段合并进任务副本（原地改）。"""
    ov = _DEMO_TASK_OVR.get(str(t.get("task_id") or ""))
    if ov:
        for k, v in ov.items():
            if k == "name":
                t["name"] = v
                t["task_name"] = v
            elif k == "status":
                t["status"] = v
                t["status_name"] = {"PROCESSING": "调控中", "PAUSE": "已暂停",
                                    "ENABLE": "调控中", "DISABLE": "已关停",
                                    "DELETE": "已删除"}.get(v, t.get("status_name") or v)
            else:
                t[k] = v
    return t


def _demo_all_tasks():
    """演示台账任务（内存新建 + 内置 2 条），并叠加访客的模拟修改。"""
    now = time.time()
    base = [{
        "task_id": "9000000000000501", "scene": "MATERIAL_ADD_BUDGET",
        "scene_name": "素材追投", "task_name": "演示·素材追投（进行中）",
        "name": "演示·素材追投（进行中）",
        "status": "PROCESSING", "status_name": "调控中",
        "ad_id": "9000000000000001", "plan_name": "演示计划 · 今天",
        "acct": "演示账户1", "budget": 300.0, "cost": 128.5,
        "gmv": 214.0, "orders": 3, "roi": 1.66, "roi2_goal": 1.3,
        "duration": 2.0, "smart_bid_type": "SMART_BID_CUSTOM",
        "external_action": "", "external_action_name": "直播间成交", "bid": 0.0,
        "start": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now - 3600)),
        "anchor": "演示达人A",
        "material_list": [
            {"material_id": "900000000000060%d" % i, "cover_url": "/logo.png",
             "title": "演示视频 %02d · 直播间素材" % (i + 1), "duration": 15 + i}
            for i in range(3)],
        "material_ids": ["900000000000060%d" % i for i in range(3)],
        "room_info": {"room_id": "9000000000000201"},
        "metrics": {"stat_cost_for_roi2_assist": 128.5},
    }, {
        "task_id": "9000000000000502", "scene": "SMART_BOOST",
        "scene_name": "一键起量", "task_name": "演示·一键起量",
        "name": "演示·一键起量",
        "status": "OFFLINE_TIME", "status_name": "到达投放时间",
        "ad_id": "9000000000000002", "plan_name": "演示计划 · 昨天",
        "acct": "演示账户2", "budget": 300.0, "cost": 0.0,
        "gmv": 0.0, "orders": 0, "roi": 0.0, "roi2_goal": 1.3,
        "duration": 2.0, "smart_bid_type": "SMART_BID_CONSERVATIVE",
        "external_action": "LIVE_SUCCESSORDER_PAY",
        "external_action_name": "直播间成交", "bid": 0.0,
        "start": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now - 86400)),
        "anchor": "演示达人B",
        "material_list": [], "material_ids": [],
        "room_info": {}, "metrics": {},
    }]
    tasks = [dict(t) for t in _DEMO_NEW_TASKS] + base
    return [_demo_apply_ovr(t) for t in tasks]


def _demo_task_by_id(tid):
    for t in _demo_all_tasks():
        if str(t.get("task_id")) == str(tid):
            return t
    return None


def _demo_write(path, body):
    """演示模式「模拟写」：返回 200 + 假结果，绝不调线上接口。

    只改内存（_DEMO_TASK_OVR / _DEMO_NEW_TASKS），进程重启即清空。
    返回 (code, dict)，由 do_POST 直接发回。
    """
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    if path in ("/api/plan" + "/control", "/api/ops/live_control"):
        scene = str(body.get("scene") or "").upper()
        base_scene = scene.replace("_PROD", "")
        if base_scene == "SMART_CONTROL" or body.get("smart_control"):
            # 一键控量：官方无 task_id，前端提示「状态按计划看」
            return 200, {"ok": True, "demo": True, "smart_control": True,
                         "msg": "演示模式：一键控量已模拟（未真实执行、不会花钱）"}
        tid = "90000000000006%02d" % (len(_DEMO_NEW_TASKS) + 1)
        mids = [str(x) for x in (body.get("material_ids") or [])][:20]
        task = {
            "task_id": tid, "scene": base_scene,
            "scene_name": {"MATERIAL_ADD_BUDGET": "素材追投",
                           "SMART_BOOST": "一键起量"}.get(base_scene, "调控"),
            "task_name": str(body.get("name") or ("演示调控任务 %s" % now)),
            "name": str(body.get("name") or ("演示调控任务 %s" % now)),
            "status": "PROCESSING", "status_name": "调控中",
            "ad_id": str(body.get("ad_id") or "9000000000000001"),
            "plan_name": "演示计划 · 今天", "acct": "演示账户1",
            "budget": float(body.get("budget") or 300),
            "cost": 0.0, "gmv": 0.0, "orders": 0, "roi": 0.0,
            "roi2_goal": float(body.get("roi2_goal") or 1.3),
            "duration": float(body.get("duration") or 2.0),
            "smart_bid_type": "SMART_BID_CUSTOM",
            "external_action": str(body.get("external_action") or ""),
            "external_action_name": "直播间成交", "bid": 0.0,
            "start": now, "anchor": "演示达人A",
            "material_list": [{"material_id": m, "cover_url": "/logo.png",
                               "title": "演示素材 %s" % m, "duration": 15}
                              for m in mids],
            "material_ids": mids,
            "room_info": {"room_id": "9000000000000201"} if body.get("room_material_id") else {},
            "metrics": {},
        }
        _DEMO_NEW_TASKS.append(task)
        return 200, {"ok": True, "demo": True, "task_id": tid,
                     "desc": task["task_name"],
                     "msg": "演示模式：已模拟创建（未真实执行、不会花钱）"}
    if path == "/api/plan" + "/control/update":
        tid = str(body.get("task_id") or "")
        ov = _DEMO_TASK_OVR.setdefault(tid, {})
        for k in ("name", "budget", "duration", "roi2_goal"):
            if body.get(k) not in (None, ""):
                ov[k] = body.get(k)
        if body.get("status"):
            ov["status"] = str(body["status"]).upper()
        for t in _DEMO_NEW_TASKS:
            if str(t.get("task_id")) == tid:
                _demo_apply_ovr(t)
        return 200, {"ok": True, "demo": True, "task_id": tid,
                     "msg": "演示模式：修改已模拟（未真实执行）"}
    if path in ("/api/plan/material/add", "/api/plan/material/add_batch"):
        vids = [str(x) for x in (body.get("video_ids") or [])][:20]
        added = vids or ["9000000000000600"]
        if path.endswith("add_batch"):
            return 200, {"ok": True, "demo": True,
                         "results": [{"ad_id": str(body.get("ad_id") or ""),
                                      "ok": True, "added": added}],
                         "msg": "演示模式：批量挂载已模拟"}
        return 200, {"ok": True, "demo": True,
                     "result": {"ok": True, "added": added,
                                "msg": "演示模式：已模拟挂载"}}
    if path == "/api/plan/material/upload":
        return 200, {"ok": True, "demo": True,
                     "video_id": "v90000000000001",
                     "video_cover_id": "9000000000000600",
                     "msg": "演示模式：上传已模拟"}
    if path == "/api/plan/material/remove":
        return 200, {"ok": True, "demo": True,
                     "result": {"ok": True, "msg": "演示模式：删除已模拟"}}
    if path == "/api/plan/material/targets":
        return 200, {"ok": True, "demo": True, "targets": [], "materials": []}
    return 200, {"ok": True, "demo": True,
                 "msg": "演示模式：操作已模拟（不会真的执行）"}


def _token(password, ver=0):
    """登录 cookie 的值 = hmac(密码 [| pw_ver])。

    为什么把 pw_ver 拼进去（v3.6.1）：cookie 里存的是「密码的哈希」而不是随机
    session id，所以**改密码天然会让所有设备掉线**。但「手机丢了想踢设备」不该
    逼用户换密码 —— 加一个版本号，踢设备时只 +1、密码不动，所有 cookie 立刻失效。

    ver == 0（默认，即老数据）仍走原来那段算法，**保证升级当下没人被踢下线**；
    只有真正踢过设备（ver >= 1）才换新公式。
    """
    msg = str(password) if not ver else "%s|%d" % (password, ver)
    return hmac.new(msg.encode(), b"qc-board-v1", hashlib.sha256).hexdigest()[:32]


OPS_KEYS = ("auth", "create", "adjust")
# 看板显示权限（v3.5）：和批量操作权限分开，这两个管「看到什么」不是「能做什么」
VIEW_KEYS = ("pet", "live")
# v3.7.3：直播调控是**花钱**动作，单独拆一个权限点。
# 用户原话：「子账号给这个功能，但是主账号可以设置是否给他开就行了」。
#   live_ops  看得到调控台账/起量追投面板（看，不花钱）
#   live_adjust 能提交起量/追投（花钱）
# 默认都关：老账号升级后不该突然获得花钱能力。
VIEW_KEYS_LIVE = ("live_ops",)
OPS_KEYS_LIVE = ("live_adjust",)


def _ops_of(raw):
    """子账号的批量操作权限：授权达人 / 建计划 / 调计划，逐个开关

    v3.7.3：多一个 live_adjust（直播调控花钱）。**默认关**，
    老账号升级后不该突然获得花钱能力。
    """
    raw = raw or {}
    out = {k: bool(raw.get(k)) for k in OPS_KEYS}
    for k in OPS_KEYS_LIVE:
        out[k] = bool(raw.get(k, False))
    return out


def _view_of(raw):
    """子账号的看板显示权限（v3.5）：油墩子卡通形象 / 直播板块。

    和 ops 分开的原因：ops 管「能做什么」，view 管「看到什么」。
    **默认都开**（老账号升级后不该突然丢功能），只有显式存了 false 才关。
    v3.7.3 例外：live_ops（看调控台账）默认**关** —— 它是新功能，
    不该默认出现在所有子账号眼前；主账号要显式打开。
    """
    raw = raw or {}
    out = {k: bool(raw.get(k, True)) for k in VIEW_KEYS}
    for k in VIEW_KEYS_LIVE:
        out[k] = bool(raw.get(k, False))
    return out


_UID_RE = re.compile(r"^u_[a-f0-9]{16}$")


def _new_uid(conf):
    """生成一个未被占用的子账号 uid（u_ + 16 位小写 hex，随机、不可猜测）。"""
    used = {u.get("uid") for u in (conf.get("users") or []) if isinstance(u, dict)}
    while True:
        uid = "u_" + secrets.token_hex(8)
        if uid not in used:
            return uid


def _ensure_uids(conf):
    """为缺少/损坏/重复 uid 的子账号补上稳定 uid（幂等，只改 uid 字段）。

    返回是否发生改动。落盘由 `_conf()` 首次读取时负责；`_users()` 仅做内存兜底
    （直接传进来的 conf，例如单元测试，不会因此写真实 board.json）。
    主账号不落盘 uid，`_users()` 固定返回 "primary"。
    """
    changed = False
    seen = set()
    for u in conf.get("users") or []:
        if not isinstance(u, dict):
            continue
        uid = u.get("uid")
        if isinstance(uid, str) and _UID_RE.match(uid) and uid not in seen:
            seen.add(uid)
            continue
        new_uid = _new_uid(conf)
        while new_uid in seen:
            new_uid = _new_uid(conf)
        u["uid"] = new_uid
        seen.add(new_uid)
        changed = True
    return changed


# 公开仓库示例配置里的占位密码（以及旧版部署残留的占位串）。这些都不是真实密码，
# 一律视为「还没设置」：首次打开进入设置密码页，而不是拿占位串去登录。
_PW_PLACEHOLDER_MARKERS = ("填这里", "请改成你自己的登录密码")


def _is_placeholder_password(pw):
    s = str(pw or "").strip()
    return (not s) or any(m in s for m in _PW_PLACEHOLDER_MARKERS)


def _pw_eq(a, b):
    """常量时间比较密码。用 bytes 比较，支持中文等非 ASCII 密码
    （hmac.compare_digest 对 str 只接受 ASCII，遇到中文会 TypeError）。"""
    return hmac.compare_digest(
        str(a or "").encode("utf-8"), str(b or "").encode("utf-8"))


def _needs_setup(conf):
    """主账号还没有可用密码 → 需要首次设置。"""
    return not any(u.get("primary") for u in _users(conf))


def _users(conf):
    """可登录的账号：主账号（scope=None，看全部）+ 子账号（scope 为账户白名单，空列表＝看不到）"""
    _ensure_uids(conf)          # 内存兜底：缺少 uid 的旧配置这里也会有稳定 uid
    out = []
    mp = conf.get("password") or ""
    # pw_ver：踢设备用的版本号（v3.6.1）。缺失/非法一律当 0，等价于旧行为；
    # 负数也归 0（手工改坏配置时不该产生一个「负版本号」的奇怪 token）
    try:
        pv = max(0, int(conf.get("pw_ver") or 0))
    except Exception:
        pv = 0
    if not _is_placeholder_password(mp):
        out.append({"name": conf.get("owner_name") or "主账号", "password": mp,
                    "uid": "primary",
                    "pw_ver": pv,
                    "scope": None, "hide_balance": False, "primary": True,
                    "ops": {k: True for k in OPS_KEYS},
                    "view": {k: True for k in VIEW_KEYS}})
    for u in conf.get("users") or []:
        pw = u.get("password") or ""
        if not pw:
            continue
        raw = u.get("scope")
        out.append({
            "name": u.get("name") or "子账号",
            "uid": u.get("uid"),
            "password": pw,
            "pw_ver": pv,
            "scope": None if raw is None else [int(x) for x in raw],
            "hide_balance": bool(u.get("hide_balance")),
            "primary": False,
            "ops": _ops_of(u.get("ops")),
            "view": _view_of(u.get("view")),
        })
    return out


def _find_user(pw, conf):
    for u in _users(conf):
        if _pw_eq(pw, u["password"]):
            return u
    return None


def _user_by_token(tok, conf):
    for u in _users(conf):
        if _pw_eq(tok, _token(u["password"], u.get("pw_ver") or 0)):
            return u
    return None


def _save_conf(conf):
    """写回 board.json（600），先备份一份"""
    try:
        if os.path.exists(CONF_PATH):
            with open(CONF_PATH, encoding="utf-8") as f:
                old = f.read()
            with open(CONF_PATH + ".bak", "w", encoding="utf-8") as f:
                f.write(old)
            os.chmod(CONF_PATH + ".bak", 0o600)
    except Exception:
        pass
    tmp = CONF_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(conf, f, ensure_ascii=False, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, CONF_PATH)


def _demo_admin_state():
    """演示模式的设置页数据（v3.6.3）

    全部编造，绝不读 board.json —— 真实配置里有广告主 id、抖音号、子账号密码哈希，
    录屏/发视频一旦漏出去就收不回。结构与 `_admin_state()` 完全一致，
    前端不用改一行就能正常渲染、拖拽排序、勾选、点保存（保存会被 403 拦住）。
    """
    D = _demo_load("demo_board.json") or {}
    accs = []
    for i, a in enumerate((D.get("accounts") or [])[:5]):
        adv = int(a.get("adv") or (9000000000000001 + i))
        accs.append({
            "adv": adv,
            "short": "演示账户%d" % (i + 1),
            "alias": "演示账户%d" % (i + 1),
            "warn": round(1.8 + 0.04 * i, 2),
            "bal": round(12000 + 3200 * i, 2),
            "mode": "per_plan" if i % 2 else "account",
            "on": i < 4,                      # 最后一个是关停的，演示「暂停账户」样式
            "guard": True,
            "suffix": ["_v1", "", "_demo"][i % 3],
        })
    if not accs:                              # 演示数据缺失时的兜底
        accs = [{"adv": 9000000000000001 + i, "short": "演示账户%d" % (i + 1),
                 "alias": "演示账户%d" % (i + 1), "warn": 1.8, "bal": 12000.0,
                 "mode": "per_plan", "on": True, "guard": True, "suffix": ""}
                for i in range(5)]
    scope = [a["adv"] for a in accs[:3]]
    users = [{
        "name": "演示子账号", "scope": scope, "hide_balance": False,
        # v3.8.x：假 uid（合法格式 u_+16hex，但只存在于演示数据里，不落盘、不读真实状态）
        "uid": "u_d%015x" % 1,
        "allow_primary_ai": False,
        "ops": {"auth": True, "create": True, "adjust": False},
        "view": {"pet": True, "live": True},
        "has_pw": True,
    }]
    return {
        "owner": "演示主账号",
        "accounts": accs,
        "accounts_updated": "2026-12-02 18:03:30",
        "suffixes": ["_v1", "_demo", "_v2"],
        "users": users,
        "pw_ver": 0,
        "demo": True,
        "feishu_quiet": {"start": "00:00", "end": "07:30", "p0_bypass": True},
    }


def _admin_state(conf):
    _ensure_uids(conf)          # 兜底：管理页也能拿到 uid（正常情况下 `_conf()` 已迁移落盘）
    users = []
    for u in conf.get("users") or []:
        users.append({
            "name": u.get("name") or "",
            "uid": u.get("uid") or "",
            "allow_primary_ai": bool(u.get("allow_primary_ai")),
            "scope": [int(x) for x in (u.get("scope") or [])],
            "hide_balance": bool(u.get("hide_balance")),
            "ops": _ops_of(u.get("ops")),
            "view": _view_of(u.get("view")),
            "has_pw": bool(u.get("password")),
        })
    return {
        "owner": conf.get("owner_name") or "主账号",
        "accounts": [{"adv": c["adv"], "short": c["short"], "alias": c["alias"],
                      "warn": c["warn"], "bal": c["bal"], "mode": c["mode"],
                      "on": bool(c.get("on", True)),
                      "guard": bool(c.get("guard", True)),
                      # v3.5.1：账户自带的计划名默认后缀
                      "suffix": c.get("suffix") or ""} for c in _accounts()],
        "accounts_updated": (acct.load().get("updated") or ""),
        "suffixes": acct.suffixes(),
        "users": users,
        # v3.6.1：安全页要显示「当前会话版本号」（每踢一次设备 +1）
        "pw_ver": int(conf.get("pw_ver") or 0),
        # 飞书推送静默时段（网页「账号设置 → 推送设置」可改）
        "feishu_quiet": quiet_hours.load(),
    }


def _save_user(body):
    conf = _conf()
    _ensure_uids(conf)
    users = list(conf.get("users") or [])
    action = body.get("action") or "add"
    name = (body.get("name") or "").strip()

    if action == "delete":
        if not name:
            return False, "缺少账号名"
        conf["users"] = [u for u in users if (u.get("name") or "") != name]
        _save_conf(conf)
        return True, None

    if not name:
        return False, "账号名不能为空"
    scope = [int(x) for x in (body.get("scope") or [])]
    if not scope:
        return False, "至少勾选一个账户"
    pw = (body.get("password") or "").strip()
    if pw and len(pw) < 6:
        return False, "密码至少 6 位"
    if pw and pw == (conf.get("password") or ""):
        return False, "不能与主账号密码相同"
    hide = bool(body.get("hide_balance"))
    ops = _ops_of(body.get("ops"))
    view = _view_of(body.get("view"))

    idx = next((i for i, u in enumerate(users) if (u.get("name") or "") == name), None)
    if action == "add":
        if idx is not None:
            return False, "同名账号已存在"
        if not pw:
            return False, "请设置密码"
        # v3.8.x：新增子账号生成稳定 uid（AI 配置/历史按 uid 归属）；默认不允许使用主账号 AI
        users.append({"name": name, "password": pw, "uid": _new_uid(conf), "scope": scope,
                      "hide_balance": hide, "ops": ops, "view": view,
                      "allow_primary_ai": False})
    else:
        if idx is None:
            return False, "账号不存在"
        # 保留 uid / allow_primary_ai：只改管理页负责的字段，不能把 AI 归属/共享授权抹掉
        users[idx]["scope"] = scope
        users[idx]["hide_balance"] = hide
        users[idx]["ops"] = ops
        users[idx]["view"] = view
        if pw:
            users[idx]["password"] = pw
    conf["users"] = users
    _save_conf(conf)
    return True, None


def _probe_acct(adv, timeout_codes=(40100, 40000, 50000, 51010)):
    """加账户前试拉一次，确认这个 ID 真的能取到数（限频类错误不算失败）"""
    now = datetime.datetime.now()
    params = {
        "advertiser_id": adv,
        "start_time": now.strftime("%Y-%m-%d") + " 00:00:00",
        "end_time": now.strftime("%Y-%m-%d %H:%M:%S"),
        "time_granularity": "STAT_TIME_GRANULARITY_DAILY",
        "data_topic": "SITE_PROMOTION_PRODUCT_AD",
        "dimensions": [], "metrics": ["stat_cost"], "filters": [],
        "page": 1, "page_size": 10,
    }
    try:
        r = qc_api.get(REP, params)
    except Exception as e:
        return False, str(e)[:120]
    code = r.get("code")
    if code == 0 or code in timeout_codes:
        return True, None
    return False, "code=%s %s" % (code, str(r.get("message"))[:100])


def _save_account(body):
    """账户清单增删改。只允许主账号调用（在路由层已校验）"""
    conf = _conf()
    action = (body.get("action") or "add").strip()

    if action == "order":
        # 拖动排序：前端把当前顺序的 adv 列表整体发上来，多的追加在后面
        raw = body.get("advs") or []
        try:
            order = [int(str(x).strip()) for x in raw]
        except Exception:
            return False, "顺序参数不合法"
        if not order:
            return False, "顺序不能为空"
        rows = acct.all()
        idx = {r["adv"]: r for r in rows}
        head = [idx[a] for a in order if a in idx]
        seen = {r["adv"] for r in head}
        tail = [r for r in rows if r["adv"] not in seen]
        if not head:
            return False, "顺序里的账户都不存在"
        acct.save(head + tail, note="网页「账号设置」拖动排序")
        _invalidate()
        return True, {"order": [r["short"] for r in head + tail]}

    try:
        adv = int(str(body.get("adv") or "").strip())
    except Exception:
        return False, "广告主 ID 必须是纯数字"

    if action == "delete":
        row = acct.get(adv)
        if not row:
            return False, "账户不存在"
        ok, msg = acct.remove(adv)
        if not ok:
            return False, msg
        # 子账号的可见范围里也要把这个账户摘掉，否则会留下死引用
        users = list(conf.get("users") or [])
        touched = []
        for u in users:
            sc = u.get("scope")
            if sc is not None and adv in [int(x) for x in sc]:
                u["scope"] = [int(x) for x in sc if int(x) != adv]
                touched.append(u.get("name") or "")
        if touched:
            conf["users"] = users
            _save_conf(conf)
        _invalidate()
        return True, {"removed": row["short"], "users_updated": touched}

    if action == "add":
        ok, res = _probe_acct(adv)
        if not ok:
            return False, "拉不到这个账户的数据（%s）。ID 写错了，或者这个账户还没授权给当前开发者。" % res
        ok, res = acct.add({
            "adv": adv,
            "alias": body.get("alias") or ("账户" + str(adv)[-4:]),
            "short": body.get("short") or body.get("alias") or "",
            "warn": body.get("warn"),
            "bal": body.get("bal"),
            "mode": body.get("mode"),
            "on": body.get("on", True),
            "guard": body.get("guard", True),
            # v3.5.1：每个账户自带默认后缀（建计划时用），空 = 不加后缀
            "suffix": (body.get("suffix") or "").strip(),
        })
        if not ok:
            return False, res
        _invalidate()
        # 立刻建档：拉计划快照、缺省警戒线、余额来源，省得用户再去手工配一遍
        try:
            auto = _bootstrap_account(adv)
        except Exception as e:
            auto = {"error": str(e)[:120]}
        return True, {"account": res, "auto": auto}

    if action == "sync":
        # 手动补档 / 强制重建快照（账号设置页每行的「同步」按钮）
        row = acct.get(adv)
        if not row:
            return False, "账户不存在"
        try:
            auto = _bootstrap_account(adv, force=True)
        except Exception as e:
            return False, "同步失败：%s" % str(e)[:120]
        _invalidate()
        return True, auto

    if action == "update":
        row = acct.get(adv)
        if not row:
            return False, "账户不存在"
        patch = {}
        for k in ("alias", "short", "warn", "bal", "mode", "on", "guard", "suffix"):
            if k in body:
                patch[k] = body[k]
        if patch.get("short") is not None:
            patch["short"] = str(patch["short"]).strip()
        ok, res = acct.update(adv, patch)
        if not ok:
            return False, res
        _invalidate()
        return True, res

    return False, "未知操作"


def _invalidate():
    """账户清单变了，看板缓存必须作废，否则还按旧账户列表出数"""
    with LOCK:
        CACHE.update({"at": 0, "data": None, "ranges": {}})
    _LIVE_PLAN_CACHE.clear()


LIVE_CACHE = {"at": 0, "data": None, "ranges": {}}
LIVE_TTL = 600            # 直播数据变动慢，缓存 10 分钟省接口额度
LIVE_TTL_TODAY = 60       # v3.7.8：用户报「千川消耗 992、我们大屏/列表 784」——今天的数据
                          # 变动快，5 分钟/10 分钟缓存等于展示旧快照；今天区间改成 60s，
                          # 历史区间仍用 LIVE_TTL（历史数据不会变，省额度）
_LIVE_WARM_AT = {}


PRODUCT_CACHE = {"at": 0, "data": None, "ranges": {}}
PRODUCT_TTL = 900          # 商品维度变动慢，缓存 15 分钟

# v3.7.0 直播间维度（live_room.py）：按「日期」缓存 + 落盘 + 后台异步刷新
#
# ⚠️ 为什么必须落盘 + 异步（实测）：
#   7 个账户共 132 个「有直播权限」的抖音号，即使并发 3 路 + 每号限额，
#   跑一遍也要 23~30 秒。同步等 30 秒的接口页面早就转圈到用户放弃；
#   而且重启一次缓存就空，第一眼又是 30 秒。
#   所以：① 每次建完立刻落盘 ② 有盘就秒回（旧数据也比空屏好）
#        ③ 过期/没盘一律后台建，请求立即返回当前已有的
ROOM_CACHE = {"day": None, "at": 0, "data": None, "building": False, "days": {}}
ROOM_TTL = 180
_ROOM_WARM_AT = {}
# 必须落在 SNAP_DIR 内部（同级会被备份忽略、权限也不一致）
ROOM_SNAP_DIR = os.path.join(SNAP_DIR, "roomsnap")


def _rooms_snap_path(day):
    return os.path.join(ROOM_SNAP_DIR, "rooms_%s.json" % day)


def _rooms_load(day):
    try:
        with open(_rooms_snap_path(day), encoding="utf-8") as f:
            d = json.load(f)
        return d.get("data") or None
    except Exception:
        return None


def _rooms_save(day, data):
    try:
        os.makedirs(ROOM_SNAP_DIR, exist_ok=True)
        p = _rooms_snap_path(day)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"at": time.time(), "data": data}, f, ensure_ascii=False)
        os.replace(tmp, p)
    except Exception as e:
        sys.stderr.write("[rooms] 落盘失败：%s\n" % str(e)[:100])


def _rooms_get(day=None, force=False, wait_ok=False):
    """今日/指定日期的直播间列表（跨账户）。

    wait_ok=True 时允许同步建一次（只给后台预热/首次显式刷新用）；
    页面请求一律 wait_ok=False —— 立即返回，建好了前端下一轮自动拿到。

    v3.7.4 重写（用户报「看昨天要刷新很久，刷完还不显示」）：
      ① 原来只有一个 `ROOM_CACHE` 单格，切日期就整格换掉 → 「今天→昨天→今天」
         每次都在重建。现在按日期分桶 `ROOM_CACHE["days"][day]`。
      ② 原来 `_ROOM_WARM_AT` 是**单个全局时间戳**，60 秒节流把不同日期互相挡掉
         → 预热过「今天」之后 60 秒内点「昨天」直接被丢弃，永远没人建。
         现在按日期各自节流。
      ③ building 也按日期分桶：正在建昨天不影响今天。
    """
    day = day or time.strftime("%Y-%m-%d")
    now = time.time()
    with LOCK:
        bucket = ROOM_CACHE.setdefault("days", {})
        c = bucket.get(day)
        if not c:
            # 内存没有，试试盘
            d0 = _rooms_load(day)
            if d0:
                c = {"at": 0, "data": d0}
                bucket[day] = c
        building = bool((c or {}).get("building"))
        fresh = c and now - c["at"] < ROOM_TTL and not force

    if fresh:
        return c["data"], None
    if c and c.get("data"):
        # 过期/强制刷新：先把旧数据给上去，后台重建，不让人干等
        _rooms_warm_async(day)
        return c["data"], None
    if building and not wait_ok:
        # 正在建，先给占位（前端会显示「正在采集」并 10 秒后自动再来）
        return {"rooms": [], "errors": [], "day": day, "building": True,
                "updated": ""}, None
    if not wait_ok:
        # 连快照都没有（首次部署/刚跨天）：也别让人对着转圈 25 秒，
        # 先给占位 + 后台建，前端 10 秒后自动来取
        _rooms_warm_async(day)
        return {"rooms": [], "errors": [], "day": day, "building": True,
                "updated": ""}, None
    # wait_ok=True 且完全没数据：同步建一次（预热/显式刷新用）
    return _rooms_build(day)


def _rooms_build(day):
    with LOCK:
        bucket = ROOM_CACHE.setdefault("days", {})
        c0 = bucket.setdefault(day, {"at": 0, "data": None, "building": False})
        if c0.get("building"):
            # 已经有人在建，别叠罗汉（叠了必撞 40100）
            return (c0.get("data") or {}, None)
        c0["building"] = True
    try:
        import live_room as _lr
        advs = [(int(a["adv"]), a.get("short") or a.get("alias") or "")
                for a in _accounts()]
        out = _lr.build(advs, day, max_rooms=3)
        out["updated"] = time.strftime("%H:%M:%S")
        out["running"] = sum(1 for r in out["rooms"] if r.get("status") == "LIVING")
        out["building"] = False
    except Exception as e:
        sys.stderr.write("[rooms] %s\n" % e)
        with LOCK:
            bucket = ROOM_CACHE.setdefault("days", {})
            bucket.setdefault(day, {}).update({"building": False})
        return None, str(e)[:120]
    with LOCK:
        bucket = ROOM_CACHE.setdefault("days", {})
        bucket[day] = {"at": time.time(), "data": out, "building": False}
        ROOM_CACHE.update({"day": day, "at": time.time(), "data": out, "building": False})
    _rooms_save(day, out)
    return out, None


def _rooms_warm_async(day):
    """按日期节流（v3.7.4）：原来一个全局时间戳会互相挡，预热过今天就挡掉昨天"""
    now = time.time()
    if now - _ROOM_WARM_AT.get(day, 0) < 60:
        return False
    with LOCK:
        bucket = ROOM_CACHE.setdefault("days", {})
        if (bucket.get(day) or {}).get("building"):
            return False
    _ROOM_WARM_AT[day] = now

    def _go():
        try:
            _rooms_build(day)
        except Exception:
            pass
    try:
        threading.Thread(target=_go, daemon=True).start()
        return True
    except Exception:
        return False


def _rooms_warm_loop():
    """v3.7.4：把「昨天 / 前天」也预热好，切过去不用等 20 秒。

    原来只预热今天。用户点「昨天」→ 没缓存 → 前端拿到 building 占位 →
    10 秒后自动来取 → 再等一轮。体验上就是「刷很久，还不显示」。
    """
    while True:
        try:
            if 8 <= datetime.datetime.now().hour <= 23:
                now = time.time()
                for off in (1, 2):
                    d = time.strftime("%Y-%m-%d",
                                      time.localtime(now - 86400 * off))
                    with LOCK:
                        c = (ROOM_CACHE.get("days") or {}).get(d)
                        ok = c and (time.time() - c["at"] < ROOM_TTL * 4)
                    if not ok:
                        _rooms_warm_async(d)
                        time.sleep(6)      # 日期之间留口气，别把 40100 打满
        except Exception:
            pass
        time.sleep(900)


def _rooms_clear_tasks():
    """调控任务写完，直播大屏/直播间的缓存全作废（否则立刻看到的还是旧状态）"""
    try:
        import live_room as _lr
        _lr.clear_cache()
    except Exception:
        pass
    with LOCK:
        ROOM_CACHE.update({"day": None, "at": 0, "data": None, "days": {}})
        LIVE_CACHE["ranges"] = {}


def _product_get(rng, force=False):
    """商品维度数据（仅乘方侧）。

    平台限制：全域 topic 没有任何商品维度，所以这个看板只覆盖乘方账户，
    页面必须标明范围，别让人误以为是全量。
    """
    rg = _range(rng)
    key = rg["key"]
    now = time.time()
    with LOCK:
        c = PRODUCT_CACHE["ranges"].get(key)
        if c and not force and now - c["at"] < PRODUCT_TTL:
            return c["data"], None
    try:
        import product as _prod
        advs = []
        for a in _accounts():
            advs.append((int(a["adv"]), a.get("short") or a.get("alias") or ""))
        if not advs:
            return {"rows": [], "errors": [], "covered": 0,
                    "range": {"key": key, "label": rg["label"]}}, None
        out = _prod.build(advs, rg["start_s"], rg["end_s"])
        out["range"] = {"key": key, "label": rg["label"], "single": rg["single"],
                        "start": rg["start_s"], "end": rg["end_s"]}
        out["updated"] = time.strftime("%H:%M:%S")
        out["scope_note"] = "仅乘方账户（平台全域报表没有商品维度）"
    except Exception as e:
        sys.stderr.write("[product] %s\n" % e)
        return None, str(e)[:120]
    with LOCK:
        PRODUCT_CACHE["ranges"][key] = {"at": now, "data": out}
    return out, None


LIVE_SNAP_DIR = os.path.join(SNAP_DIR, "livesnap")


def _live_snap_path(key):
    """区间 key 里可能带冒号（c:2026-11-01:2026-11-10），文件名要替换掉"""
    safe = re.sub(r"[^0-9A-Za-z_\-]", "_", key)
    return os.path.join(LIVE_SNAP_DIR, "live_%s.json" % safe)


def _live_snap_load(key):
    try:
        with open(_live_snap_path(key), encoding="utf-8") as f:
            d = json.load(f)
        return d.get("data") or None
    except Exception:
        return None


def _live_snap_save(key, data):
    try:
        os.makedirs(LIVE_SNAP_DIR, exist_ok=True)
        p = _live_snap_path(key)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"at": time.time(), "data": data}, f, ensure_ascii=False)
        os.replace(tmp, p)
    except Exception as e:
        sys.stderr.write("[live] 落盘失败：%s\n" % str(e)[:120])


def _live_get(rng):
    """直播板块数据（区间缓存 + 落盘快照 + 后台预热）。

    v3.7.4 修正（用户报「看昨天的数据要刷新很久，刷完还不显示」）：
      ① 原来内存里没这个区间就直接**同步建**（7 户 × 3 路 = 15 秒），
         用户对着转圈；现在先给盘上的快照（跨重启有效），没有才同步建。
      ② 原来只预热 today，切「昨天/近 7 天」永远是冷启动。现在
         `_live_warm_loop()` 把常用区间一起预热。
      ③ 落盘后重启服务第一眼就有数，不用再等一次 15 秒。
    """
    rg = _range(rng)
    key = rg["key"]
    now = time.time()
    ttl = LIVE_TTL_TODAY if key == "today" else LIVE_TTL   # v3.7.8：今天数据要新鲜
    with LOCK:
        c = LIVE_CACHE["ranges"].get(key)
        fresh = c and now - c["at"] < ttl
    if fresh:
        return c["data"], None
    if c:
        # 过期但能用：先给旧数据，后台刷新
        _live_warm_async(key)
        return c["data"], None
    # 内存没有 → 试盘上快照（v3.7.4 新增）
    d0 = _live_snap_load(key)
    if d0:
        with LOCK:
            LIVE_CACHE["ranges"][key] = {"at": 0, "data": d0}
        _live_warm_async(key)
        return d0, None
    # 连快照都没有（首次部署 / 从没看过这个区间）：只能同步建一次
    return _live_build(rg, key)


def _live_build(rg, key):
    try:
        import live as _live
        advs = []
        for a in _accounts():
            # 不按 on 过滤：on 只管「要不要巡检」，看板本身要展示全部账户，
            # 直播板块跟着看板口径走（和 _build 一致）
            advs.append((int(a["adv"]), a.get("short") or a.get("alias") or ""))
        if not advs:
            return {"rows": [], "errors": [], "range": {"key": key, "label": rg["label"]}}, None
        out = _live.build(advs, rg["start_s"], rg["end_s"], rg.get("days"))
        out["range"] = {"key": key, "label": rg["label"], "single": rg["single"],
                        "start": rg["start_s"], "end": rg["end_s"]}
        out["updated"] = time.strftime("%H:%M:%S")
    except Exception as e:
        sys.stderr.write("[live] %s\n" % e)
        return None, str(e)[:120]
    with LOCK:
        LIVE_CACHE["ranges"][key] = {"at": time.time(), "data": out}
    _live_snap_save(key, out)
    # 直播日报更新了：抽屉「ad → adv/主播」的反查缓存立刻作废，别停在旧结果
    _LIVE_PLAN_CACHE.clear()
    return out, None


def _live_warm_async(key):
    """后台预热直播数据（同 key 5 分钟内不重复触发）"""
    now = time.time()
    if now - _LIVE_WARM_AT.get(key, 0) < 300:
        return False
    _LIVE_WARM_AT[key] = now
    try:
        def _go():
            try:
                _live_build(_range(key), key)
            except Exception:
                pass
        threading.Thread(target=_go, daemon=True).start()
        return True
    except Exception:
        return False


def _live_warm_loop():
    """把「用户最常点的区间」全部预热好，切过去就是热缓存。

    v3.7.4 新增。原来只预热 today，用户点「昨天 / 近 7 天」必等 15 秒——
    这是他明确报的问题。这里每 10 分钟轮一遍，只补「没有 or 过期」的。
    顺序 purposely 把 today 放最后：today 有 5 分钟循环盯着，优先级最低。
    """
    WARM_KEYS = ("yday", "d7", "d30", "before")
    while True:
        try:
            if 8 <= datetime.datetime.now().hour <= 23:
                for k in WARM_KEYS:
                    with LOCK:
                        c = LIVE_CACHE["ranges"].get(k)
                        ok = c and (time.time() - c["at"] < LIVE_TTL)
                    if not ok:
                        _live_warm_async(k)
                        time.sleep(8)      # 区间之间留口气，别把 40100 额度打满
        except Exception:
            pass
        time.sleep(600)


_PREV_CACHE = {}


def _prev_stats(rng_key, allow=None, ttl=600):
    """上一等长周期的推商品汇总 —— 整体看板卡片「较上周期 +x%」用。

    数据源只有按天归档（本地读，零接口成本）：
      totals{cost,gmv,net_gmv,net_orders} + 每账户 sc.uni.cost / sc.cf.cost
      + by_adv{每账户同款字段}（选中单账户时的环比，v3.5.2 用户要求补上）
    ⚠️ 口径：只有推商品（归档就是全域+乘方）。直播没有历史归档，
       不参与环比——前端拿不到的显示「—」，别硬凑。
    缺档超过半数 → 返回 None（前端不显示环比）。
    """
    if not rng_key:
        return None
    cache_key = (str(rng_key), frozenset(allow) if allow else None)
    now = time.time()
    c = _PREV_CACHE.get(cache_key)
    if c and now - c[0] < ttl:
        return c[1]

    try:
        rg = _range(rng_key)
        cur = rg.get("days") or []
        if not cur:
            return None
        span = len(cur)
        d0 = datetime.datetime.strptime(cur[0], "%Y-%m-%d").date()
        prev_days = [(d0 - datetime.timedelta(days=span - i)).strftime("%Y-%m-%d")
                     for i in range(span)]
        acc = {"cost": 0.0, "gmv": 0.0, "net_gmv": 0.0, "net_orders": 0,
               "uni_cost": 0.0, "cf_cost": 0.0}
        by_adv = {}
        ok = 0
        for d in prev_days:
            fp = os.path.join(ARCHIVE_DIR, d + ".json")
            if not os.path.isfile(fp):
                continue
            try:
                with open(fp, encoding="utf-8") as f:
                    day = json.load(f)
            except Exception:
                continue
            accts = day.get("accts") or {}
            hit = False
            for adv, a in accts.items():
                if allow is not None and int(adv) not in allow:
                    continue
                hit = True
                acc["cost"] += float(a.get("cost") or 0)
                acc["gmv"] += float(a.get("gmv") or 0)
                acc["net_gmv"] += float(a.get("net_gmv") or 0)
                acc["net_orders"] += int(a.get("net_orders") or 0)
                sc = a.get("sc") or {}
                acc["uni_cost"] += float((sc.get("uni") or {}).get("cost") or 0)
                acc["cf_cost"] += float((sc.get("cf") or {}).get("cost") or 0)
                # 分账户上期（选中单账户卡片的环比）
                b = by_adv.setdefault(str(adv), {"cost": 0.0, "gmv": 0.0, "net_gmv": 0.0,
                                                 "net_orders": 0, "uni_cost": 0.0, "cf_cost": 0.0})
                b["cost"] += float(a.get("cost") or 0)
                b["gmv"] += float(a.get("gmv") or 0)
                b["net_gmv"] += float(a.get("net_gmv") or 0)
                b["net_orders"] += int(a.get("net_orders") or 0)
                b["uni_cost"] += float((sc.get("uni") or {}).get("cost") or 0)
                b["cf_cost"] += float((sc.get("cf") or {}).get("cost") or 0)
            if hit:
                ok += 1
        if ok * 2 < span:          # 缺档过半，比了也没意义
            return None
        acc["days_ok"] = ok
        acc["net_roi"] = round(acc["net_gmv"] / acc["cost"], 2) if acc["cost"] else 0.0
        for b in by_adv.values():
            b["net_roi"] = round(b["net_gmv"] / b["cost"], 2) if b["cost"] else 0.0
        acc["by_adv"] = by_adv
    except Exception:
        return None
    _PREV_CACHE[cache_key] = (now, acc)
    return acc


def _view(data, user):
    """按账号权限裁剪数据：账户、计划、合计、日趋势；可选隐藏余额"""
    scope = user.get("scope")
    out = dict(data)
    out["viewer"] = {"name": user["name"], "restricted": scope is not None,
                     "primary": bool(user.get("primary")),
                     "ops": user.get("ops") or {},
                     # v3.5：看板显示权限。缺省全开，前端据此决定
                     # 要不要加载油墩子、整体看板算不算直播数据
                     # v3.7.3：live_ops / live_adjust 例外，缺省关
                     "view": user.get("view") or _view_of({})}
    if scope is None:
        # 演示数据自带假 prev，别用真实归档覆盖掉（泄漏真数）
        out["prev"] = data.get("prev") or _prev_stats((data.get("range") or {}).get("key"))
        return out

    allow = set(scope)
    accounts = [dict(a) for a in data["accounts"] if a["adv"] in allow]
    plans = [p for p in data["plans"] if p["adv"] in allow]

    hourly = [{"cost": 0.0, "gmv": 0.0, "net_gmv": 0.0, "net_orders": 0,
               "pay_orders": 0, "net_roi": 0.0,
               "gmv_7d": 0.0, "orders_7d": 0} for _ in range(24)]
    cost = gmv = net_gmv = gmv_7d = 0.0
    net_orders = pay_orders = orders_7d = 0
    n_on = n_live = 0
    for a in accounts:
        cost += a["cost"]; gmv += a["gmv"]
        net_gmv += a.get("net_gmv") or 0
        net_orders += a.get("net_orders") or 0
        pay_orders += a.get("pay_orders") or 0
        gmv_7d += a.get("gmv_7d") or 0
        orders_7d += a.get("orders_7d") or 0
        n_on += a["n_on"]; n_live += a["n_live"]
        for i, h in enumerate(a["hourly"]):
            hourly[i]["cost"] += h["cost"]
            hourly[i]["gmv"] += h["gmv"]
            hourly[i]["net_gmv"] += h.get("net_gmv") or 0
            hourly[i]["net_orders"] += h.get("net_orders") or 0
            hourly[i]["pay_orders"] += h.get("pay_orders") or 0
            hourly[i]["gmv_7d"] += h.get("gmv_7d") or 0
            hourly[i]["orders_7d"] += h.get("orders_7d") or 0

    dba = data.get("day_by_adv") or {}
    daily = []
    for row in data["daily"]:
        ds = row["date"]
        c = g = ng = ng7 = 0.0
        ncnt = pcnt = n7cnt = 0
        for adv in allow:
            part = (dba.get(str(adv)) or {}).get(ds) or {}
            c += float(part.get("cost") or 0)
            g += float(part.get("gmv") or 0)
            ng += float(part.get("net_gmv") or 0)
            ncnt += int(part.get("net_orders") or 0)
            pcnt += int(part.get("pay_orders") or 0)
            ng7 += float(part.get("gmv_7d") or 0)
            n7cnt += int(part.get("orders_7d") or 0)
        daily.append({"date": ds, "label": row["label"], "cost": round(c, 2),
                      "gmv": round(g, 2), "net_gmv": round(ng, 2),
                      "net_orders": ncnt, "pay_orders": pcnt,
                      "gmv_7d": round(ng7, 2), "orders_7d": n7cnt,
                      "roi": round(g / c, 2) if c else 0.0,
                      "net_roi": round(ng / c, 2) if c else 0.0,
                      "roi_7d": round(ng7 / c, 2) if c else 0.0,
                      "today": row["today"]})

    # 曲线也要按权限重算，否则子账号能从 curve 里看到没授权账户的数据
    cur = data.get("curve") or {}
    cpts = []
    if cur.get("kind") == "hour":
        for i, p in enumerate(cur.get("points") or []):
            c = g = 0.0
            for a in accounts:
                hh = a["hourly"][i] if i < len(a["hourly"]) else {"cost": 0.0, "gmv": 0.0}
                c += hh["cost"]; g += hh["gmv"]
            cpts.append({"label": p["label"], "full": p.get("full") or p["label"],
                         "cost": round(c, 2), "gmv": round(g, 2),
                         "roi": round(g / c, 2) if c else 0.0})
    else:
        for ds in (cur.get("dates") or []):
            c = g = 0.0
            for adv in allow:
                part = (dba.get(str(adv)) or {}).get(ds) or {}
                c += float(part.get("cost") or 0)
                g += float(part.get("gmv") or 0)
            cpts.append({"label": ds[5:], "full": ds, "cost": round(c, 2),
                         "gmv": round(g, 2), "roi": round(g / c, 2) if c else 0.0})
    out["curve"] = {"kind": cur.get("kind") or "hour",
                    "dates": cur.get("dates") or [], "points": cpts}

    if user.get("hide_balance"):
        for a in accounts:
            a["bal"] = {"main": "—", "note": "无权查看", "tone": "none"}

    out["accounts"] = accounts
    out["plans"] = plans
    out["daily"] = daily
    # 分账户日趋势同样要按权限裁剪，否则子账号能从前端拿到别家的数据
    out["day_by_adv"] = {k: v for k, v in dba.items()
                         if str(k).isdigit() and int(k) in allow}
    dba_sc = data.get("day_by_adv_sc") or {}
    out["day_by_adv_sc"] = {k: v for k, v in dba_sc.items()
                            if str(k).isdigit() and int(k) in allow}
    out["total"] = {
        "cost": round(cost, 2), "gmv": round(gmv, 2),
        "net_gmv": round(net_gmv, 2), "net_orders": net_orders,
        "pay_orders": pay_orders,
        "gmv_7d": round(gmv_7d, 2), "orders_7d": orders_7d,
        "roi": round(gmv / cost, 2) if cost else 0.0,
        "net_roi": round(net_gmv / cost, 2) if cost else 0.0,
        "roi_7d": round(gmv_7d / cost, 2) if cost else 0.0,
        "n_on": n_on, "n_live": n_live, "hourly": hourly,
        "sc": {s: _sum_cells([(a.get("sc") or {}).get(s) for a in accounts])
               for s in SCENES},
    }
    # 子账号不做「按投放类型切换」：分类型的日趋势/曲线没按权限重算，
    # 返回 None 让前端把切换器藏起来，避免口径不一致
    out["daily_sc"] = None
    out["curve_sc"] = None
    out["plan_alert"] = sum(1 for p in plans
                            if p["state"] in ("dry", "bad", "risk") and p["gap"] >= 50)
    out["audits"] = [x for x in (data.get("audits") or []) if x.get("adv") in allow]
    out["guards"] = [x for x in (data.get("guards") or []) if x.get("adv") in allow]
    out["prev"] = data.get("prev") or _prev_stats((data.get("range") or {}).get("key"), allow)
    return out


# --- 登录失败限流：同一来源 15 分钟内失败 5 次，锁定 15 分钟 ---
# 公网暴露后必须限制暴力破解；Nginx 反代会传 X-Real-IP，按真实来源算
LOGIN_FAIL = {}          # ip -> [失败时间戳...]
LOGIN_LOCK = {}          # ip -> 解锁时间戳
LOGIN_MAX_FAIL = 5
LOGIN_WINDOW = 900       # 15 分钟统计窗口
LOGIN_LOCK_SEC = 900     # 锁定时长


def live_ct(adv, days=30):
    """账户级调控台账（/api/live/ct 路由的实体，v3.7.3 起；v3.7.7 收口硬化）。

    对标千川后台计划详情「调控」页：把整个账户下所有乘方直播计划的
    调控任务（一键起量 / 素材追投）合并成一张表。

    ⚠️ v3.7.7 备注：前端抽屉实际调用的是 /api/room/tasks（index.html 对本
    路由零调用，grep 只在本文件命中），本路由属于账户级视图的备用接口。
    既然还要维护，就和 /api/room/tasks 同一口径硬化：
      - task_id 去重：多计划/分页重放不会出现重复行；
      - 接口报的总数 > 实际拿到的条数时写进 errors，不再静默少任务
        （v3.7.7 修：旧代码只取第 1 页且默认升序，>50 条时最新任务永远翻不到）；
      - 带 ts / fetched_at，前端可以显示「数据时间」。
    """
    try:
        days = int(days if days is not None else 30)
    except (TypeError, ValueError):
        days = 30
    days = max(1, min(days, 90))
    st = time.strftime("%Y-%m-%d", time.localtime(time.time() - 86400 * (days - 1)))
    en = time.strftime("%Y-%m-%d")
    cfg = acct.get(adv) or {}
    short = cfg.get("short") or ""
    fetched_at = time.strftime("%Y-%m-%d %H:%M:%S")
    ts = int(time.time())
    out_tasks, errs = [], []
    # 计划从直播缓存里拿（同一天已建过，零接口成本），
    # 只取乘方：调控任务只能挂在乘方控成本计划上，全域计划一定报错。
    live, _lerr = _live_get("today")
    plans = []
    if live:
        for r in live.get("rows") or []:
            if r.get("adv") == adv and r.get("scene") == "cf" and r.get("ad_id"):
                plans.append(r)
    if not plans:
        return {"ok": True, "tasks": [], "plans": [], "errors": [],
                "range": {"days": days, "start": st, "end": en},
                "total": 0, "ts": ts, "fetched_at": fetched_at,
                "note": "该账户今日没有乘方直播计划，调控任务只支持挂在乘方控成本计划上"}
    for p in plans:
        for scene in ("SMART_BOOST", "MATERIAL_ADD_BUDGET"):
            try:
                r = qc_ops.ct_list(adv, int(p["ad_id"]), scene,
                                   st + " 00:00:00", en + " 23:59:59", short)
                if not r.get("ok"):
                    errs.append("%s %s：%s" % (p.get("plan_name") or p["ad_id"],
                                               scene, r.get("msg")))
                    continue
                got = r.get("tasks") or []
                try:
                    cnt = int(r.get("count") or 0)
                except (TypeError, ValueError):
                    cnt = 0
                # v3.7.7：条数对不上（限频/分页没取全）必须显式报出来，不能静默
                if cnt > len(got):
                    errs.append("%s %s：调控任务共 %d 条，只取到 %d 条（接口限频/分页）"
                                % (p.get("plan_name") or p["ad_id"], scene,
                                   cnt, len(got)))
                for t in got:
                    t["ad_id"] = str(p["ad_id"])
                    t["plan_name"] = p.get("plan_name") or ""
                    t["anchor_name"] = p.get("anchor_name") or ""
                    out_tasks.append(t)
            except Exception as e:
                errs.append("%s %s：%s" % (p.get("plan_name") or p["ad_id"],
                                          scene, str(e)[:80]))
    # 去重：同一 task_id 只留一条（多计划串号/分页重放兜底）
    seen, uniq = set(), []
    for t in out_tasks:
        tid = str(t.get("task_id") or "")
        if tid and tid in seen:
            continue
        if tid:
            seen.add(tid)
        uniq.append(t)
    out_tasks = uniq
    # 调控中的排最前，其余按开始时间倒序（和后台默认排序一致）
    out_tasks.sort(key=lambda x: str(x.get("start") or ""), reverse=True)
    out_tasks.sort(key=lambda x: 0 if x.get("status") == "PROCESSING" else 1)
    return {
        "ok": True, "tasks": out_tasks, "errors": errs,
        "range": {"days": days, "start": st, "end": en},
        "plans": [{"ad_id": str(p["ad_id"]),
                   "plan_name": p.get("plan_name") or "",
                   "anchor_name": p.get("anchor_name") or ""} for p in plans],
        "sum": {
            "boost_cost": round(sum(float(t.get("cost") or 0) for t in out_tasks
                                    if t.get("scene") == "SMART_BOOST"), 2),
            "mat_cost": round(sum(float(t.get("cost") or 0) for t in out_tasks
                                  if t.get("scene") == "MATERIAL_ADD_BUDGET"), 2),
            "budget": round(sum(float(t.get("budget") or 0) for t in out_tasks), 2),
            "gmv": round(sum(float(t.get("gmv") or 0) for t in out_tasks), 2),
            "orders": sum(int(t.get("orders") or 0) for t in out_tasks),
        },
        "total": len(out_tasks), "ts": ts, "fetched_at": fetched_at,
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "QCBoard/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _client_ip(self):
        """真实来源 IP：优先 X-Real-IP（Nginx 注入），其次 X-Forwarded-For，最后直连"""
        ip = (self.headers.get("X-Real-IP") or "").strip()
        if not ip:
            xf = (self.headers.get("X-Forwarded-For") or "").split(",")
            ip = (xf[0] or "").strip() if xf else ""
        if not ip:
            ip = (self.client_address[0] if self.client_address else "?")
        return ip

    def _is_https(self):
        """是否经 HTTPS 访问（决定 cookie 是否加 Secure）"""
        if (self.headers.get("X-Forwarded-Proto") or "").lower() == "https":
            return True
        return os.environ.get("QC_BOARD_HTTPS") == "1"

    def _login_blocked(self, ip):
        """返回 (是否锁定, 剩余秒数)"""
        now = time.time()
        until = LOGIN_LOCK.get(ip) or 0
        if until > now:
            return True, int(until - now)
        if until:
            LOGIN_LOCK.pop(ip, None)
        return False, 0

    def _login_fail(self, ip):
        """记一次失败；达到阈值则锁定"""
        now = time.time()
        arr = [t for t in (LOGIN_FAIL.get(ip) or []) if now - t < LOGIN_WINDOW]
        arr.append(now)
        LOGIN_FAIL[ip] = arr
        if len(arr) >= LOGIN_MAX_FAIL:
            LOGIN_LOCK[ip] = now + LOGIN_LOCK_SEC
            LOGIN_FAIL.pop(ip, None)
            return True
        return False

    def _login_ok(self, ip):
        LOGIN_FAIL.pop(ip, None)
        LOGIN_LOCK.pop(ip, None)

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        # v3.6.3：演示访客种 qcd cookie —— 内部导航链接会丢掉 ?demo= 参数，
        # 靠这个 cookie 才能在参数丢失时把人拉回演示模式，而不是落到真实页面。
        # 属性与 qb 保持一致风格（HttpOnly 防止前端脚本误改）。
        _cs = getattr(self, "_demo_cookie_set", None)
        if _cs:
            self.send_header("Set-Cookie", _cs)
            self._demo_cookie_set = None
        elif getattr(self, "_demo_cookie", False):
            self.send_header("Set-Cookie",
                             "qcd=1; Path=/; HttpOnly; SameSite=Lax; Max-Age=1800")
            self._demo_cookie = False
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path, ctype):
        """直接回一个磁盘上的文件（缩略图缓存走这里，省一次内存拷贝）"""
        try:
            with open(path, "rb") as f:
                data = f.read()
        except Exception:
            self._send(404, json.dumps({"error": "不存在"}, ensure_ascii=False))
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "private, max-age=86400")
        self.end_headers()
        self.wfile.write(data)

    def _open_pet_js(self):
        """打开桌宠脚本并返回 (二进制文件对象, 字节数)。

        只 open + fstat，不读正文；打不开/取不到大小时抛出原异常，由调用方
        保持原有 404 语义。fstat 失败时先关掉刚打开的文件，避免泄漏句柄。
        """
        f = open(os.path.join(WEB_DIR, "pet.js"), "rb")
        try:
            size = os.fstat(f.fileno()).st_size
        except Exception:
            f.close()
            raise
        return f, size

    def _stream_pet_js(self, f, size):
        """把已打开的 pet.js 按 PET_JS_CHUNK_BYTES 分块写给客户端。

        内存峰值只有一块（64KB），不再随 40MB 文件大小增长。Content-Length 用
        fstat 得到的 size，并且最多只发 size 字节，保证头部与正文一致。
        客户端断开（BrokenPipe/ConnectionReset）静默收尾；文件被截短或中途读
        失败时断开 keep-alive，避免截断响应污染下一个请求。文件由 with 关闭。
        """
        with f:
            try:
                self.send_response(200)
                self.send_header("Content-Type", "application/javascript; charset=utf-8")
                self.send_header("Content-Length", str(size))
                # v3.7.14：pet.js 是 40MB 品牌资产（base64 内嵌），之前只缓存 1 天——
                # 用户每天第一次打开都要重下 40MB，反馈「刷新变慢」；URL 带 ?v= 版本号，
                # 改文件名里的 v 才会失效，所以直接给 1 年 + immutable。
                self.send_header("Cache-Control", "public, max-age=31536000, immutable")
                self.end_headers()
                left = size
                while left > 0:
                    chunk = f.read(min(PET_JS_CHUNK_BYTES, left))
                    if not chunk:
                        # 文件在发送途中被截短：已经承诺的 Content-Length 发不满，
                        # 不能继续 keep-alive（否则下一响应会被当成本响应正文）。
                        self.close_connection = True
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
            except (BrokenPipeError, ConnectionResetError):
                # 用户关页面/刷新/网络断了：正常现象，静默收尾，不输出 traceback。
                self.close_connection = True
            except OSError as e:
                # 头可能已经发出，不能再改 404；断开连接，别让半截响应污染下一次请求。
                self.close_connection = True
                sys.stderr.write("[pet.js] 流式发送中断：%s\n" % e)

    def _user(self):
        conf = _conf()
        if not _users(conf):
            # v3.7.13：没有可用账号一律视为未登录（旧的「本机 primary」是 fail-open 后门）
            return None
        cookie = self.headers.get("Cookie") or ""
        for part in cookie.split(";"):
            k, _, v = part.strip().partition("=")
            if k == "qb" and v:
                u = _user_by_token(v, conf)
                if u:
                    return u
        return None

    def _cookie_for(self, password, ver=0):
        """拼 qb 这个 cookie 的值（登录 / 改密码 / 踢设备后重签都用它）

        单独抽出来的原因：这几个地方属性必须完全一致，抄错一个（比如漏了
        HttpOnly）就会静悄悄降低安全性。HTTPS 下才加 Secure，否则本地 HTTP
        调试会登不上。
        """
        c = "qb=%s; Path=/; HttpOnly; SameSite=Lax; Max-Age=2592000" % _token(password, ver)
        if self._is_https():
            c += "; Secure"
        return c

    def _login_page(self, bad=False):
        html = LOGIN_HTML.replace("{{ERR}}",
                                  '<div class="err">密码不对</div>' if bad else "")
        self._send(200, html, "text/html; charset=utf-8")

    def _setup_page(self, err=""):
        self._send(200, _setup_html(err), "text/html; charset=utf-8")

    def _can_write(self, me, act=None):
        """写操作：主账号全权；子账号按 ops 逐项开关；同时需服务端显式开启
        （本机开发实例默认关闭，避免 token 轮换互踢）"""
        if not me or os.environ.get("QC_ALLOW_WRITE") != "1":
            return False
        if me.get("primary"):
            return True
        ops = me.get("ops") or {}
        if act is None:
            return any(ops.get(k) for k in OPS_KEYS)
        return bool(ops.get(act))

    def _ops_state(self, me, adv):
        cfg = acct.get(adv)
        if not cfg:
            return {"error": "未知账户"}
        if me.get("scope") and adv not in me["scope"]:
            return {"error": "无权限"}
        aw, aerr = qc_ops.awemes(adv)
        perms = {k: self._can_write(me, k) for k in OPS_KEYS}
        # v3.5.6：快照过期先轻量刷新，否则被关掉的账户看到的是两天前的名单
        plans = _plans_fresh(adv, cfg["short"])
        live = _today_by_plan(adv)
        for p in plans:
            d = live.get(p["ad_id"]) or {}
            p["t_cost"] = d.get("cost")
            p["t_gmv"] = d.get("gmv")
            p["t_roi"] = d.get("roi")
        return {
            "adv": adv, "short": cfg["short"],
            "awemes": aw, "aweme_err": aerr,
            "plans": plans,
            "live_at": time.strftime("%H:%M", time.localtime(OPS_LIVE.get(adv, {}).get("at") or 0))
                       if OPS_LIVE.get(adv) else "",
            "log": _visible_logs(me, adv),
            "suffixes": acct.suffixes(),
            # v3.5.1：该账户自带的计划名默认后缀（建计划页拿它当默认值）
            "suffix": cfg.get("suffix") or "",
            "can_write": any(perms.values()),
            "perms": perms,
            "primary": bool(me.get("primary")),
            "viewer": me.get("name"),
        }

    def _demo(self, path, qs, mode):
        """演示模式：只吐内置假数据，不碰任何真实接口 / 真实账户

        ?demo=1    主账号视角（看全部演示账户）
        ?demo=sub  子账号视角（只看前两个演示账户，无权限项灰掉）
        用途：给客户演示、录屏、发短视频截图；数据全是编造的，无泄漏风险。
        """
        D = _demo_load("demo_board.json")
        if not D:
            return False
        sub = (mode == "sub")

        # v3.6.3：进过演示页就种一个 qcd cookie（30 分钟）。
        # 原因：页面里「整体看板 / 推商品 / 直播 / 账号设置 / 批量操作」这些导航
        # 是写死的 /、/?page=live、/ops、/admin，点一下就丢掉 demo 参数，
        # 落到真实的登录态页面上 —— 演示时真实账户名、达人昵称、抖音号全露出来。
        # 有了这个 cookie，服务端可以在参数丢失时把人拉回演示模式。
        self._demo_cookie = True
        du = {"name": "演示子账号" if sub else "演示账号",
              "scope": [a["adv"] for a in (D.get("accounts") or [])[:2]] if sub else None,
              "hide_balance": False, "primary": not sub,
              "ops": {k: (not sub) for k in OPS_KEYS}}

        # v3.6.3：「退出演示」按钮只给已登录的**真主账号**看。
        # 客户拿链接来看演示时没有 qb 登录 cookie → 按钮不出现，页面干净。
        # 判断放这里（handler 有 self），_demo_inject 只是模块级函数，拿不到 self。
        try:
            _real = self._user()
            _owner = bool(_real and _real.get("primary"))
        except Exception:
            _owner = False

        if path in ("/", "/index.html"):
            try:
                html = open(os.path.join(WEB_DIR, "index.html"), encoding="utf-8").read()
            except Exception as e:
                self._send(500, "页面文件缺失：%s" % e, "text/plain; charset=utf-8")
                return True
            self._send(200, _demo_inject(html, mode, _owner), "text/html; charset=utf-8")
            return True

        if path == "/ops":
            try:
                html = open(os.path.join(WEB_DIR, "ops.html"), encoding="utf-8").read()
            except Exception as e:
                self._send(500, "页面文件缺失：%s" % e, "text/plain; charset=utf-8")
                return True
            self._send(200, _demo_inject(html.replace("{{NAME}}", du["name"]), mode, _owner),
                       "text/html; charset=utf-8")
            return True

        if path == "/admin":
            # v3.6.3 修订：账号设置页**要能演示**（用户明确要求）。
            # 原来这里是「演示模式不开放账号设置」的说明页，录视频时设置页完全没法拍。
            # 现在照常返回 admin.html，只是 /api/admin/state 换成本地编造的假配置
            # （演示账户1~5 + 演示子账号），一律不读 board.json。
            # 只在 qcd 兜底里仍然特殊处理：没带 demo 参数时拉回 /?demo=1（见 do_GET 开头）。
            try:
                html = open(os.path.join(WEB_DIR, "admin.html"), encoding="utf-8").read()
            except Exception as e:
                self._send(500, "页面文件缺失：%s" % e, "text/plain; charset=utf-8")
                return True
            self._send(200, _demo_inject(html, mode, _owner), "text/html; charset=utf-8")
            return True

        if path == "/api/admin/state":
            # 演示版设置页数据：全部编造，与真实 board.json 无关
            self._send(200, json.dumps(_demo_admin_state(), ensure_ascii=False))
            return True

        if path == "/gongan.png":
            try:
                self._send(200, open(os.path.join(WEB_DIR, "gongan.png"), "rb").read(),
                           "image/png")
            except Exception:
                self._send(404, "Not Found", "text/plain; charset=utf-8")
            return True

        if path in ("/favicon.ico", "/logo.png", "/logo.svg"):
            # 同上（演示模式分支）：一律回猫图，别再回那个橙球矢量图
            cands = ([("logo.ico", "image/x-icon")] if path == "/favicon.ico" else []) + \
                    [("logo.png", "image/png"), ("logo.svg", "image/svg+xml")]
            for fn, ct in cands:
                p = os.path.join(WEB_DIR, fn)
                if os.path.exists(p):
                    self._send(200, open(p, "rb").read(), ct)
                    return True
            self._send(204, b"", "image/x-icon")
            return True

        if path == "/api/ping":
            self._send(200, json.dumps({"ok": True}))
            return True

        if path == "/api/board":
            rng = (qs.get("range", ["today"])[0] or "today").lower()
            rg = _range(rng)
            j = json.loads(json.dumps(D))          # 深拷贝，别改到磁盘上那份
            j["range"] = {"key": rg["key"], "label": rg["label"], "single": rg["single"],
                          "start": rg["start_s"], "end": rg["end_s"]}
            j["updated"] = time.strftime("%H:%M:%S")
            j["day"] = datetime.date.today().strftime("%Y-%m-%d")
            if not rg["single"]:
                pts = []
                ds_list = rg["days"]
                for i, ds in enumerate(ds_list):
                    cell = (j.get("daily") or [{}])[min(i, len(j.get("daily") or [{}]) - 1)]
                    c = cell.get("cost") or 0
                    g = cell.get("gmv") or 0
                    ng = cell.get("net_gmv") or 0
                    pts.append({"label": ds[5:], "full": ds, "cost": c, "gmv": g,
                                "roi": round(g / c, 2) if c else 0,
                                "net_gmv": ng, "net_roi": round(ng / c, 2) if c else 0,
                                "net_orders": cell.get("net_orders") or 0,
                                "pay_orders": cell.get("pay_orders") or 0,
                                "gmv_7d": cell.get("gmv_7d") or 0, "roi_7d": cell.get("roi_7d") or 0,
                                "orders_7d": cell.get("orders_7d") or 0})
                j["curve"] = {"kind": "day", "dates": ds_list, "points": pts}
            v = _view(j, du)
            # 演示模式：子账号不给导出入口；主账号用演示数据里预置的导出状态
            v["export"] = None if sub else D.get("export")
            self._send(200, json.dumps(v, ensure_ascii=False))
            return True

        if path == "/api/live":
            # 直播板块（v3.5.2 演示补齐）：假数据直接吐 demo_live.json
            L = _demo_load("demo_live.json") or {"rows": [], "errors": []}
            L = json.loads(json.dumps(L))
            rng = (qs.get("range", ["d7"])[0] or "d7").lower()
            rg = _range(rng)
            L["range"] = {"key": rg["key"], "label": rg["label"], "single": rg["single"],
                          "start": rg["start_s"], "end": rg["end_s"]}
            L["updated"] = time.strftime("%H:%M:%S")
            L.setdefault("errors", [])
            self._send(200, json.dumps(L, ensure_ascii=False))
            return True

        if path == "/api/product":
            P = _demo_load("demo_product.json") or {"rows": [], "errors": [], "covered": 0}
            P = json.loads(json.dumps(P))
            P.setdefault("errors", [])
            self._send(200, json.dumps(P, ensure_ascii=False))
            return True

        if path == "/api/audit/reasons":
            # 演示不给拒审理由（避免编造具体违规内容），前端会显示「平台未返回具体理由」
            self._send(200, json.dumps({"map": {}, "errors": []}, ensure_ascii=False))
            return True

        if path == "/api/plan/materials":
            # 演示：编几条假素材（不碰真实接口）；指标也造齐，演示时 7 列都有值
            # qs 是 _demo() 的入参，这里别再 urlparse 一次（原来误写成 u.query，NameError）
            d_from = (qs.get("from", [""])[0] or "").strip()
            d_to = (qs.get("to", [""])[0] or "").strip()
            demo_mats = [
                {"material_id": "9000000000000000001", "item_id": "9000000000000000010",
                 "title": "演示素材 · 商品挂车视频", "status": "DELIVERY_OK", "audit": "PASS",
                 "stats": {"show": 12557, "click": 641, "cvr": 5.1, "cost": 1286.4,
                           "net_gmv": 3968.2, "net_roi": 2.18, "net_orders": 42,
                           "gmv": 4102.5}},
                {"material_id": "9000000000000000002", "item_id": "9000000000000000011",
                 "title": "演示素材 · 达人出镜视频", "status": "DELIVERY_OK", "audit": "REJECT",
                 "stats": {"show": 8097, "click": 458, "cvr": 5.7, "cost": 902.1,
                           "net_gmv": 2415.6, "net_roi": 1.92, "net_orders": 27,
                           "gmv": 2480.0}},
                {"material_id": "9000000000000000003", "item_id": "9000000000000000012",
                 "title": "演示素材 · 口播讲解", "status": "DELIVERY_OK", "audit": "PASS",
                 "stats": {"show": 1232, "click": 100, "cvr": 8.1, "cost": 168.9,
                           "net_gmv": 452.3, "net_roi": 2.01, "net_orders": 8,
                           "gmv": 470.0}},
                {"material_id": "9000000000000000004", "item_id": "9000000000000000013",
                 "title": "演示素材 · 场景实拍（区间内无消耗）", "status": "DELIVERY_OK", "audit": "PASS",
                 "stats": {"show": 0, "click": 0, "cvr": 0, "cost": 0,
                           "net_gmv": 0, "net_roi": 0, "net_orders": 0, "gmv": 0}},
            ]
            self._send(200, json.dumps({"ok": True, "msg": "", "materials": demo_mats,
                                        "range": {"from": d_from or "—", "to": d_to or d_from or "—"}},
                                       ensure_ascii=False))
            return True

        if path == "/pet.js":
            # 宠物只是图片资源，无数据泄漏；演示页也要能玩
            try:
                f, size = self._open_pet_js()
            except Exception:
                self._send(404, "{}")
                return True
            self._stream_pet_js(f, size)
            return True

        if path == "/api/ops/state":
            O = _demo_load("demo_ops.json") or {}
            if not O:
                self._send(503, json.dumps({"error": "演示数据缺失"}, ensure_ascii=False))
                return True
            st = dict(O)
            st["viewer"] = du["name"]
            st["primary"] = not sub
            # v3.6.3 修订：演示模式要给「看得到但点不动」的效果 ——
            # 原来把 can_write / perms 全设 False，前端直接把按钮灰掉、点不了，
            # 录制视频时建计划/改计划/授权/转乘方全都没法演示。
            # 现在给 True：按钮可点、表单可填、弹窗能演示；真正的写请求由
            # do_POST 顶部统一拦成 403「演示模式只读」，碰不到线上。
            st["can_write"] = True
            st["perms"] = {k: True for k in OPS_KEYS}
            st["demo"] = True
            self._send(200, json.dumps(st, ensure_ascii=False))
            return True

        # ── v3.6.3：演示模式「不漏接口」兜底 ─────────────────────────────
        # 原来只实现了 board / live / product / audit / materials / ops/state，
        # 前端还会打 trend / export / ops/log / ops/to_cf* / ops/adjust 等。
        # 这些没被 _demo() 接住，就会落到后面的「未登录 → 302 跳 /login」，
        # 浏览器跟着跳到真实页面 —— 演示时点几下就把真实账户/达人/抖音号全露出来。
        # 现在：凡 /api/ 一律在演示分支内终结，绝不放行到真实链路。
        if path.startswith("/api/"):

            # 单计划趋势：造一条平滑曲线，不读真实归档（读归档等于泄漏真实计划 id）
            if path == "/api/plan/trend":
                try:
                    days = int((qs.get("days", ["30"])[0] or "30"))
                except Exception:
                    days = 30
                days = max(1, min(days, 90))
                pts = []
                base = 800.0
                for i in range(days):
                    d = (datetime.date.today() - datetime.timedelta(days=days - 1 - i))
                    cost = round(base * (1 + 0.35 * ((i * 7) % 11) / 10.0), 2)
                    net = round(cost * (1.9 + 0.5 * ((i * 5) % 7) / 7.0), 2)
                    pts.append({"date": d.strftime("%Y-%m-%d"), "cost": cost,
                                "net_gmv": net,
                                "net_roi": round(net / cost, 2) if cost else 0,
                                "net_orders": int(net / 32) or 1})
                self._send(200, json.dumps(
                    {"ok": True, "ad_id": (qs.get("ad", [""])[0] or ""),
                     "name": "演示计划 · 近 %d 天" % days, "days": days,
                     "points": pts, "budget": 2000, "goal": 1.9,
                     "demo": True}, ensure_ascii=False))
                return True

            # 操作日志：给几条编造记录，时间递推
            if path == "/api/ops/log":
                now = time.time()
                rows = []
                for i, (kind, txt) in enumerate([
                        ("budget", "预算 2000 → 2500"),
                        ("roi", "ROI 目标 1.9 → 2.1"),
                        ("pause", "暂停投放"),
                        ("enable", "开启投放")]):
                    rows.append({"adv": 9000000000000001, "short": "演示账户1",
                                 "kind": kind, "detail": txt, "result": "ok",
                                 "at": time.strftime("%Y-%m-%d %H:%M:%S",
                                                     time.localtime(now - i * 3600)),
                                 "who": du["name"]})
                self._send(200, json.dumps({"log": rows, "demo": True},
                                           ensure_ascii=False))
                return True

            # 导出：演示不生成真实文件
            if path == "/api/export":
                self._send(200, json.dumps(
                    {"ok": False, "error": "演示模式不提供导出（数据为虚构）",
                     "demo": True}, ensure_ascii=False))
                return True

            # 转乘方相关：只回空列表 / 可转 0 条
            if path == "/api/ops/to_cf_check":
                self._send(200, json.dumps({"ok": True, "plans": [], "count": 0,
                                            "demo": True}, ensure_ascii=False))
                return True
            if path == "/api/ops/to_cf_list":
                self._send(200, json.dumps({"ok": True, "plans": [], "count": 0,
                                            "demo": True}, ensure_ascii=False))
                return True

            # 素材封面 / 视频 / 添加或删除素材：演示一律给空，不去碰真实接口
            if path in ("/api/mat/cover", "/api/mat/video"):
                self._send(204, b"", "image/png")
                return True

            # v3.7.0 直播间列表 / 直播大屏 / 调控任务：演示用编造的直播间
            if path == "/api/rooms":
                D = _demo_load("demo_rooms.json") or {"rooms": [], "errors": []}
                D = json.loads(json.dumps(D))
                D["viewer"] = {"name": du["name"], "restricted": sub, "primary": not sub}
                D["updated"] = time.strftime("%H:%M:%S")
                self._send(200, json.dumps(D, ensure_ascii=False))
                return True
            if path == "/api/room/screen":
                S2 = _demo_load("demo_screen.json") or {}
                S2 = json.loads(json.dumps(S2))
                S2["perms"] = {k: True for k in OPS_KEYS}
                S2["can_write"] = True
                S2["demo"] = True
                self._send(200, json.dumps(S2, ensure_ascii=False))
                return True
            if path == "/api/room/tasks":
                self._send(200, json.dumps({"ok": True, "tasks": [], "count": 0,
                                            "demo": True}, ensure_ascii=False))
                return True

            # v3.7.8：演示模式补齐 v3.7.7 新功能的只读演示数据。
            # 此前这些新接口在演示模式会落到下面统一 403，演示站上挂素材/分时/
            # 台账/评论全是一片空白，用户反馈「演示版没跟着更新」。
            if path == "/api/plan/material/aweme":
                vids = []
                for i in range(21):
                    vids.append({
                        "item_id": "9000000000000%03d" % (600 + i),
                        "video_id": "v90000000000%03d" % i,
                        "title": "演示视频 %02d · 本计划达人首页作品" % (i + 1),
                        "url": "", "cover": "/logo.png", "like": 120 + i * 7,
                        "view": 3200 + i * 137, "image_mode": i % 3,
                        "product_id": 9000000000000301,
                        "product_ids": [9000000000000301],
                    })
                self._send(200, json.dumps({
                    "ok": True, "msg": "",
                    "adv": 9000000000000001,
                    "ad_id": (qs.get("ad_id", ["9000000000000001"])[0] or ""),
                    "aweme": {"aweme_id": "9000000000000101",
                              "show_id": "9000000000000101",
                              "name": "演示达人A"},
                    "videos": vids, "pages": 1, "demo": True,
                    "filtered": True, "product_ids": [9000000000000301],
                    "note": "只显示本计划绑定商品的挂车视频（本计划 1 个商品）；"
                            "本地上传 / 素材库不受此限制"},
                    ensure_ascii=False))
                return True
            if path == "/api/plan/hourly":
                day = (qs.get("day", [""])[0] or "").strip()[:10] or \
                    time.strftime("%Y-%m-%d")
                hours = []
                for h in range(9, 17):
                    cost = round(180 * (0.6 + 0.7 * ((h * 3) % 7) / 7.0), 2)
                    hours.append({"h": h, "cost": cost,
                                  "gmv": round(cost * 2.4, 2),
                                  "net_gmv": round(cost * 2.1, 2),
                                  "net_orders": max(1, int(cost / 46)),
                                  "pay_orders": max(1, int(cost / 38))})
                tot = {"cost": round(sum(x["cost"] for x in hours), 2),
                       "gmv": round(sum(x["gmv"] for x in hours), 2),
                       "net_gmv": round(sum(x["net_gmv"] for x in hours), 2),
                       "net_orders": sum(x["net_orders"] for x in hours),
                       "pay_orders": sum(x["pay_orders"] for x in hours)}
                tot["net_roi"] = (round(tot["net_gmv"] / tot["cost"], 2)
                                  if tot["cost"] else 0.0)
                self._send(200, json.dumps({
                    "ok": True,
                    "ad": str(qs.get("ad", ["9000000000000001"])[0] or ""),
                    "adv": 9000000000000001, "name": "演示计划 · 今天分时",
                    "scene": "cf", "day": day, "hours": hours, "total": tot,
                    "is_live": True, "anchor_name": "演示达人A",
                    "anchor_show": "9000000000000101", "partial_hour": True,
                    "as_of": int(time.time()), "errors": [], "source": "demo",
                    "note": "演示数据（虚构）", "demo": True},
                    ensure_ascii=False))
                return True
            if path == ("/api/live" + "/ct"):
                # v3.7.9 demo 补丁：演示台账读内存任务（含演示访客新建/修改的任务）
                tasks = _demo_all_tasks()
                self._send(200, json.dumps({
                    "ok": True, "adv": 9000000000000001, "tasks": tasks,
                    "errors": [], "plans": [], "total": len(tasks),
                    "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "fetched_at": time.strftime("%H:%M:%S"),
                    "sum": {"boost_cost": 0.0, "mat_cost": 113.5,
                            "budget": 600.0, "gmv": 214.0, "orders": 3},
                    "demo": True}, ensure_ascii=False))
                return True
            if path == "/api/comment/list":
                now = time.time()
                cm = []
                for i in range(5):
                    cm.append({
                        "comment_id": "9000000000000%03d" % (700 + i),
                        "create_time": time.strftime(
                            "%Y-%m-%d %H:%M:%S", time.localtime(now - i * 900)),
                        "content": "演示评论 %d：这是虚构数据，真实评论不会展示在这里。"
                                   % (i + 1),
                        "like_count": 3 + i, "reply_count": i % 2,
                        "hide_status": "HIDE" if i == 4 else "NORMAL",
                        "emotion": "POSITIVE" if i % 3 == 0 else "NEUTRAL",
                        "aweme_name": "演示达人A",
                        "aweme_id": "9000000000000101",
                        "item_title": "演示视频 · 直播间切片",
                    })
                self._send(200, json.dumps({
                    "ok": True, "comments": cm, "count": len(cm),
                    "at": time.strftime("%H:%M:%S"), "demo": True},
                    ensure_ascii=False))
                return True

            # 其余写接口（adjust/create/auth/uni_auth/to_cf/material/add|remove）
            if path == "/api/plan/control/detail":
                # v3.7.9 demo 补丁：演示模式的「任务详情」读内存任务（含模拟修改）
                tid_q = (qs.get("task_id", [""])[0] or "").strip()
                tk = _demo_task_by_id(tid_q) or _demo_task_by_id("9000000000000501")
                tk = json.loads(json.dumps(tk, ensure_ascii=False, default=str))
                tk.setdefault("status_label", tk.get("status_name") or "调控中")
                tk.setdefault("smart_bid_type", "SMART_BID_CUSTOM")
                tk.setdefault("external_action", "")
                tk.setdefault("external_action_name", "直播间成交")
                tk.setdefault("roi2_goal", 1.3)
                tk.setdefault("bid", 0.0)
                tk.setdefault("material_list", [])
                tk.setdefault("material_ids",
                              [m.get("material_id")
                               for m in (tk.get("material_list") or []) if isinstance(m, dict)])
                tk.setdefault("room_info", {})
                tk.setdefault("metrics", {})
                self._send(200, json.dumps({
                    "ok": True, "task": tk,
                    "room_material_id": (tk.get("room_info") or {}).get("room_id") or "",
                    "daily_total_budget": None, "can_add_budget": None,
                    "max_extra_budget": None, "source": "demo",
                    "fetched_at": time.strftime("%H:%M:%S"),
                    "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "demo": True}, ensure_ascii=False))
                return True
            # 与任何未知 /api/ 路径：演示模式统一 403 只读
            self._send(403, json.dumps(
                {"ok": False, "error": "演示模式只读，不能执行写操作",
                 "demo": True}, ensure_ascii=False))
            return True

        return False

    def do_GET(self):
        u = urlparse(self.path)
        path = u.path
        self._demo_cookie = False       # 每次请求重置（_send 里据此决定是否种 qcd）

        # v3.6.3：演示会话兜底（这一条是「演示页漏真实数据」的根治点）
        # 页面里的导航链接是写死的 /、/?page=live、/ops、/admin，点一下就丢 demo 参数。
        # 若浏览器带着演示 cookie（qcd）却请求一个没 demo 的页面，说明是演示过程中
        # 点导航走丢了 —— 直接 302 拉回对应的演示地址，绝不落到真实登录态页面。
        _ck = self.headers.get("Cookie") or ""
        _indemo = any((p0.strip().split("=")[0] == "qcd" and p0.strip().endswith("=1"))
                      for p0 in _ck.split(";") if p0.strip())
        if _indemo and _demo_enabled() and not path.startswith("/api/"):
            _q0 = parse_qs(u.query)
            _m0 = (_q0.get("demo", [""])[0] or "").lower()
            if _m0 not in ("1", "sub") and path not in (
                    "/demo", "/demo/", "/login", "/favicon.ico", "/logo.png",
                    "/logo.svg", "/apple-touch-icon.png", "/pet.js", "/robots.txt",
                    "/gongan.png", "/ai", "/ai.js", "/ai.css"):
                # 保留原页码参数（page=live/product），其余不传，避免把真实参数带过去
                keep = (_q0.get("page", [""])[0] or "").strip().lower()
                loc = "/?demo=1" + ("&page=" + keep if keep in ("live", "product") else "")
                _dk = os.environ.get("QC_DEMO_KEY") or ""
                if _dk:
                    loc += "&k=" + _dk
                self.send_response(302)
                self.send_header("Location", loc)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return

        # v3.5.6 演示模式的入口与访问控制
        #   /demo            → 跳 /?demo=1（好记的短链）
        #   /demo?k=xxxx     → 带口令，口令对了才放行（口令存环境变量 QC_DEMO_KEY）
        #   配了 QC_DEMO_KEY 却没带或带错 → 404（不告诉对方「有这个东西」）
        if path in ("/demo", "/demo/"):
            if not _demo_enabled():
                # 客户部署没开演示闸 → 当作不存在（不暴露有这个东西）
                self._send(404, "Not Found", "text/plain; charset=utf-8")
                return
            q = parse_qs(u.query)
            key = os.environ.get("QC_DEMO_KEY") or ""
            got = (q.get("k", [""])[0] or "")
            if key and got != key:
                self._send(404, "Not Found", "text/plain; charset=utf-8")
                return
            sub = (q.get("mode", [""])[0] or "") == "sub"
            loc = "/?demo=sub" if sub else "/?demo=1"
            if key:
                loc += "&k=" + key
            self.send_response(302)
            self.send_header("Location", loc)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        # 演示页禁止被搜索引擎收录（对外发链接前先堵掉爬虫）
        if path == "/robots.txt":
            self._send(200, "User-agent: *\nDisallow: /demo\nDisallow: /?demo=\n"
                            "Disallow: /api/\nDisallow: /admin\n",
                       "text/plain; charset=utf-8")
            return

        # 演示模式：?demo=1 / ?demo=sub —— 内网演示、录屏、截图专用，返回的全是编造数据
        _qs = parse_qs(u.query)
        _dm = (_qs.get("demo", [""])[0] or "").lower()
        # v3.8.x AI 解读/起卦：演示会话（?demo=1、qcd cookie 或 X-QC-Demo）不得读取
        # 真实 AI 配置/历史/卦例记录 —— 一律 404，不落到真实登录态或真实状态目录。
        # `/ai` 页面在演示模式下也视为不存在（演示站不展示 AI 设置/历史）。
        if path in ("/ai", "/ai.js", "/ai.css") or path.startswith("/api/ai/") or \
                path.startswith("/api/divination/"):
            if _dm in ("1", "sub") or _indemo or (self.headers.get("X-QC-Demo") or ""):
                self._send(404, json.dumps(
                    {"ok": False, "error": {"code": "not_found", "message": "Not Found"}},
                    ensure_ascii=False))
                return
            # v3.8.x：路由/鉴权/CSRF/降级全部收敛在 ai_http（未登录 API 返回 JSON 401）。
            import ai_http
            ai_http.handle_get(self, u, me=self._user())
            return
        if _dm in ("1", "sub") and _demo_enabled():
            # 口令只管「页面」入口；/api/ 由页面里的 fetch 自动带 demo 参数，
            # 不再校验 k（否则前端每个请求都要自己拼口令，容易漏）。
            if not path.startswith("/api/"):
                _dk = os.environ.get("QC_DEMO_KEY") or ""
                if _dk and (_qs.get("k", [""])[0] or "") != _dk:
                    self._send(404, "Not Found", "text/plain; charset=utf-8")
                    return
            if self._demo(path, _qs, _dm):
                return

        if path == "/gongan.png":
            # 公安备案徽标（登录页页脚也用，必须在登录校验之前放行）
            try:
                self._send(200, open(os.path.join(WEB_DIR, "gongan.png"), "rb").read(),
                           "image/png")
            except Exception:
                self._send(404, "Not Found", "text/plain; charset=utf-8")
            return
        if path == "/setup":
            if not _needs_setup(_conf()):
                self.send_response(302)
                self.send_header("Location", "/login")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self._setup_page()
            return
        if path == "/login":
            if _needs_setup(_conf()):
                self.send_response(302)
                self.send_header("Location", "/setup")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self._login_page()
            return
        if path == "/feishu/event":
            # 健康检查（飞书用 POST，浏览器可 GET 验证公网可达）
            self._send(200, "feishu event endpoint ok · " + time.strftime("%Y-%m-%d %H:%M:%S"),
                       "text/plain; charset=utf-8")
            return
        if path in ("/favicon.ico", "/logo.svg", "/logo.png", "/apple-touch-icon.png"):
            # 品牌 logo：一律用 web/logo.png（真实猫咪图）。
            # v3.6.2：`/logo.svg` 以前回的是自绘「橙色丸子」矢量图 —— 那是错形象，
            # 浏览器把 favicon 和 svg 分别缓存在本地（不吃 no-store），所以换文件也
            # 清不掉，用户每次看到的都是那个橙球。现在统一回猫图，并让页面用
            # /logo.png?v=xxx 的新地址取图标，强制浏览器重新拉一次。
            # `/favicon.ico` 优先回真正的 ico（有些浏览器只认这个路径的 ico 格式）。
            cands = ([("logo.ico", "image/x-icon")] if path == "/favicon.ico" else []) + \
                    [("logo.png", "image/png"), ("logo.svg", "image/svg+xml")]
            for fn, ct in cands:
                p = os.path.join(WEB_DIR, fn)
                if os.path.exists(p):
                    try:
                        blob = open(p, "rb").read()
                    except Exception:
                        continue
                    # _send 已带 Cache-Control: no-store，图标每次重取（几十 KB，可接受），
                    # 换图后即生效，不会被浏览器长期钉在旧图标上
                    self._send(200, blob, ct)
                    return
            self._send(204, b"", "image/x-icon")
            return

        if path == "/pet.js":
            # 网页宠物：独立 JS（懒加载），不再内联进 index.html，避免 38MB 首屏
            # v3.7.15：登录页也要显示宠物，所以必须在登录校验之前放行——
            # 未登录访问 /login 时浏览器会拉这个文件，放到 me=self._user() 之后
            # 会被 302 到 /login，登录页就永远等不到 window.YourCat。
            # 40MB 资产不整文件读入内存：_open_pet_js + _stream_pet_js 分块发送。
            try:
                f, size = self._open_pet_js()
            except Exception as e:
                self._send(404, "pet.js 缺失：%s" % e, "text/plain; charset=utf-8")
                return
            self._stream_pet_js(f, size)
            return

        me = self._user()
        if not me:
            self.send_response(302)
            self.send_header("Location", "/login")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if path == "/":
            try:
                html = open(os.path.join(WEB_DIR, "index.html"), encoding="utf-8").read()
            except Exception as e:
                self._send(500, "页面文件缺失：%s" % e, "text/plain; charset=utf-8")
                return
            self._send(200, html, "text/html; charset=utf-8")
            return

        if path == "/admin":
            if not me.get("primary"):
                self._send(403, "只有主账号可以进入设置页", "text/plain; charset=utf-8")
                return
            try:
                html = open(os.path.join(WEB_DIR, "admin.html"), encoding="utf-8").read()
            except Exception as e:
                self._send(500, "页面文件缺失：%s" % e, "text/plain; charset=utf-8")
                return
            self._send(200, html, "text/html; charset=utf-8")
            return

        if path == "/api/admin/state":
            if not me.get("primary"):
                self._send(403, json.dumps({"error": "无权限"}, ensure_ascii=False))
                return
            self._send(200, json.dumps(_admin_state(_conf()), ensure_ascii=False))
            return

        if path == "/api/plan/trend":
            # v3.6.1 单条计划趋势：纯读本地归档，不调千川接口（零限频风险）
            qs = parse_qs(u.query)
            ad = (qs.get("ad", [""])[0] or "").strip()
            if not re.match(r"^\d{6,25}$", ad):
                self._send(400, json.dumps({"ok": False, "error": "计划 id 不合法"},
                                           ensure_ascii=False))
                return
            try:
                days = int((qs.get("days", ["30"])[0] or "30"))
            except Exception:
                days = 30
            # v3.7.6：前端可带 adv（直播列表行里有），归档查不到时兜底
            adv = (qs.get("adv", [""])[0] or "").strip()
            if adv and not re.match(r"^\d{6,25}$", adv):
                adv = ""
            payload = plan_trend(ad, days, adv_hint=adv)
            # 权限：子账号只能看自己 scope 内的账户
            if me.get("scope") and payload.get("adv"):
                try:
                    if int(payload["adv"]) not in me["scope"]:
                        self._send(403, json.dumps({"ok": False, "error": "无权限"},
                                                   ensure_ascii=False))
                        return
                except Exception:
                    pass
            self._send(200, json.dumps(payload, ensure_ascii=False, default=str))
            return

        if path == "/api/plan/hourly":
            # v3.7.4 单条计划的**分时**曲线（抽屉区间选「今天/昨天/分时」时用）
            # 这是唯一会调千川接口的趋势分支：单计划单账户单 topic，一次 1 页。
            # 结果进内存缓存 120s，连点同一条计划不重复打接口。
            qs = parse_qs(u.query)
            ad = (qs.get("ad", [""])[0] or "").strip()
            if not re.match(r"^\d{6,25}$", ad):
                self._send(400, json.dumps({"ok": False, "error": "计划 id 不合法"},
                                           ensure_ascii=False))
                return
            day = (qs.get("day", [""])[0] or "").strip()[:10]
            # v3.7.6：前端可带 adv（live 列表行里有），解析不到账户时兜底用；
            # 带 adv 时也照样过一遍权限校验（下面统一用 payload["adv"]）
            adv = (qs.get("adv", [""])[0] or "").strip()
            if adv and not re.match(r"^\d{6,25}$", adv):
                adv = ""
            try:
                payload = plan_hourly(ad, day, adv_hint=adv)
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)[:150]},
                                          ensure_ascii=False))
                return
            # 权限：子账号只能看自己 scope 内的账户。
            # v3.7.6：错误响应现在也可能带 adv/name（直播计划的分时不可用提示），
            # 所以权限判断挪到 ok 之前，别在错误分支漏掉越权。
            if me.get("scope") and payload.get("adv"):
                try:
                    if int(payload["adv"]) not in me["scope"]:
                        self._send(403, json.dumps({"ok": False, "error": "无权限"},
                                                   ensure_ascii=False))
                        return
                except Exception:
                    pass
            if not payload.get("ok"):
                self._send(200, json.dumps(payload, ensure_ascii=False, default=str))
                return
            self._send(200, json.dumps(payload, ensure_ascii=False, default=str))
            return

        if path == "/api/board":
            qs = parse_qs(u.query)
            force = qs.get("force", ["0"])[0] == "1"
            rng = (qs.get("range", ["today"])[0] or "today").lower()
            src = (qs.get("src", [""])[0] or "").lower()
            data, err = get_data(force=force, rng=rng, src=src)
            if data is None:
                self._send(503, json.dumps({"error": err or "暂无数据"}, ensure_ascii=False))
                return
            v = _view(data, me)
            v["export"] = _export_state()
            self._send(200, json.dumps(v, ensure_ascii=False))
            return

        if path == "/api/audit/reasons":
            # 素材拒审理由（v3.5）：懒加载，只在打开「素材审核」tab 时请求。
            # 参数：adv=1,2,3 & ids=ad1,ad2,ad3 —— 也可以不传 adv，用全部可见账户
            qs = parse_qs(u.query)
            ids = [x for x in (qs.get("ids", [""])[0] or "").split(",") if x.strip().isdigit()]
            if not ids:
                self._send(400, json.dumps({"error": "缺少 ids"}, ensure_ascii=False))
                return
            advs_raw = (qs.get("adv", [""])[0] or "").strip()
            if advs_raw:
                want = [int(x) for x in advs_raw.split(",") if x.strip().isdigit()]
            else:
                want = [int(a["adv"]) for a in _accounts()]
            # 子账号只能查自己范围内的
            scope = me.get("scope")
            if scope is not None:
                want = [a for a in want if a in set(scope)]
            if not want:
                self._send(403, json.dumps({"error": "无权限"}, ensure_ascii=False))
                return
            # 每个 ad_id 只用它的所属账户查（前端传的是本账户的 ids）
            adv = want[0] if advs_raw else 0
            try:
                import audit as _au
                if adv:
                    pairs = [(adv, x) for x in ids]
                else:
                    pairs = [(a, x) for a in want for x in ids]
                res = _au.reasons(pairs)
                self._send(200, json.dumps(res, ensure_ascii=False))
            except Exception as e:
                self._send(500, json.dumps({"error": str(e)[:120]}, ensure_ascii=False))
            return

        if path == "/api/plan/materials":
            # 点计划展开素材明细（v3.5.3 / v3.5.4 补指标）：素材 + 审核 + 素材级数据
            qs = parse_qs(u.query)
            adv_raw = (qs.get("adv", [""])[0] or "").strip()
            ad_raw = (qs.get("ad_id", [""])[0] or "").strip()
            if not adv_raw or not ad_raw.isdigit():
                self._send(400, json.dumps({"error": "缺少 adv/ad_id"}, ensure_ascii=False))
                return
            adv = int(adv_raw); ad_id = int(ad_raw)
            d_from = (qs.get("from", [""])[0] or "").strip()
            d_to = (qs.get("to", [""])[0] or "").strip()
            if not (d_from and d_to):
                # 没传就用今天（素材指标只在区间内有消耗时返回，前端会带上当前区间）
                d_from = d_from or time.strftime("%Y-%m-%d")
                d_to = d_to or d_from
            scope = me.get("scope")
            if scope is not None and adv not in set(scope):
                self._send(403, json.dumps({"error": "无权限"}, ensure_ascii=False))
                return
            try:
                import video as _vid
                # v3.7.7：按计划类型选素材字段组（商品计划才带展示/点击/转化率）
                r = _vid.materials(adv, ad_id, start_date=d_from, end_date=d_to,
                                   product_plan=_plan_product_kind(ad_id, adv_hint=str(adv)))
                r["range"] = {"from": d_from, "to": d_to}
                self._send(200, json.dumps(r, ensure_ascii=False))
            except Exception as e:
                self._send(500, json.dumps({"error": str(e)[:120]}, ensure_ascii=False))
            return

        if path == "/api/video/aweme/list":
            # v3.7.3 批量挂素材用：拉某个抖音号首页的视频（只读）
            me = self._user()
            if not me:
                self._send(403, json.dumps({"ok": False, "error": "未登录"}, ensure_ascii=False))
                return
            q = parse_qs(u.query)
            adv = int((q.get("adv", ["0"])[0] or 0) or 0)
            aweme = str(q.get("aweme_id", [""])[0] or "").strip()
            pages = int((q.get("pages", ["2"])[0] or 2) or 2)
            if not adv or not aweme.isdigit():
                self._send(400, json.dumps({"ok": False, "msg": "需要 adv 和数字 aweme_id"},
                                           ensure_ascii=False))
                return
            if me.get("scope") and adv not in me["scope"]:
                self._send(403, json.dumps({"ok": False, "msg": "无权限"}, ensure_ascii=False))
                return
            try:
                import video as _vid
                r = _vid.list_videos(adv, int(aweme), pages=min(5, max(1, pages)))
                self._send(200, json.dumps(r, ensure_ascii=False, default=str))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "msg": str(e)[:120]},
                                           ensure_ascii=False))
            return

        if path == "/api/plan/material/aweme":
            # v3.7.7 免 uid 挂素材：adv + ad_id → 自动解析计划对应达人 → 列首页视频。
            # 用户反馈「计划本身就对应着达人」，前端不再显示/要求填达人 uid。
            # 只读（ad/detail + file/video/aweme/get），不写任何东西。
            me = self._user()
            if not me:
                self._send(403, json.dumps({"ok": False, "msg": "未登录"}, ensure_ascii=False))
                return
            q = parse_qs(u.query)
            adv_raw = (q.get("adv", ["0"])[0] or "0").strip()
            ad_raw = (q.get("ad_id", ["0"])[0] or "0").strip()
            if not adv_raw.isdigit() or not ad_raw.isdigit():
                self._send(400, json.dumps(
                    {"ok": False, "msg": "需要 adv 和数字 ad_id"}, ensure_ascii=False))
                return
            adv, ad_id = int(adv_raw), int(ad_raw)
            if me.get("scope") and adv not in me["scope"]:
                self._send(403, json.dumps({"ok": False, "msg": "无权限"}, ensure_ascii=False))
                return
            try:
                pages = int((q.get("pages", ["2"])[0] or 2) or 2)
            except Exception:
                pages = 2
            try:
                import video as _vid
                r = _vid.aweme_videos(adv, ad_id, pages=min(3, max(1, pages)))
                self._send(200, json.dumps(r, ensure_ascii=False, default=str))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "msg": str(e)[:120],
                                            "videos": []}, ensure_ascii=False))
            return

        if path == "/api/video/parse":
            # v3.7.3 批量挂素材用：粘链接/分享文案 → 19 位视频 id（只读，纯本地正则）
            q = parse_qs(u.query)
            text = str(q.get("text", [""])[0] or "")
            try:
                import video as _vid
                ids = _vid.items_from(text) if text.strip() else []
                self._send(200, json.dumps({"ids": [str(x) for x in ids]},
                                           ensure_ascii=False))
            except Exception as e:
                self._send(500, json.dumps({"ids": [], "error": str(e)[:100]},
                                           ensure_ascii=False))
            return

        if path == "/api/mat/cover":
            # v3.5.8 素材封面代理（支持缩略图）
            # 千川素材接口**不返回视频直链**，只给 cover_image.image_url（带签名的
            # 第三方 CDN 地址，x-expires 会过期）。前端 <img> 直连理论上可行
            # （实测该图床不校验 Referer），但签名过期后会裂图，且没有 CORS。
            # 所以还是服务端转一次，顺带把缩略图生成 + 缓存也做了。
            # 只允许转发千川/巨量的图床域名，且必须是 https，避免被当成开放代理。
            #
            # ?w=72  生成宽 72px 的缩略图（素材表里的小方块用），落盘缓存。
            #        原图 260KB 一张，素材表一屏 6 张就是 1.5MB，手机上很卡。
            qs = parse_qs(u.query)
            src = (qs.get("u", [""])[0] or "").strip()
            try:
                want_w = int(qs.get("w", ["0"])[0] or 0)
            except Exception:
                want_w = 0
            want_w = max(0, min(640, want_w))
            ALLOW = ("creativityeco.com", "bytedance.com", "byteimg.com",
                     "douyinpic.com", "snssdk.com", "pstatp.com")
            from urllib.parse import urlparse as _up
            try:
                pu = _up(src)
            except Exception:
                pu = None
            host = (pu.netloc or "").lower() if pu else ""
            ok_host = bool(host) and any(host == d or host.endswith("." + d) for d in ALLOW)
            if not (src.startswith("https://") and ok_host):
                self._send(400, json.dumps({"error": "不允许的图片地址"}, ensure_ascii=False))
                return

            # 缓存 key：URL 去掉签名参数后的路径 + 宽度。签名会变（每次接口返回不同），
            # 但同一张图的内容不变，所以用「路径」而不是完整 URL 做 key 才能命中。
            ck = None
            if want_w:
                import hashlib as _hl
                base = (pu.path or "") if pu else src
                ck = os.path.join(_mat_cache_dir(), "c%03d_%s.jpg" % (
                    want_w, _hl.md5(base.encode("utf-8")).hexdigest()[:24]))
                try:
                    if os.path.getsize(ck) > 200:
                        self._send_file(ck, "image/jpeg")
                        return
                except Exception:
                    pass

            try:
                import urllib.request as _urq
                req = _urq.Request(src, headers={
                    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                                  "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36",
                    "Referer": "https://qianchuan.jinritemai.com/",
                })
                with _urq.urlopen(req, timeout=12) as resp:
                    data = resp.read(8 * 1024 * 1024)     # 8MB 上限，封面图足够
                    ctype = resp.headers.get("Content-Type") or "image/jpeg"
            except Exception as e:
                self._send(502, json.dumps({"error": "取封面失败：%s" % str(e)[:60]},
                                           ensure_ascii=False))
                return

            # 要缩略图就现缩；PIL 缺失 / 缩失败就原样返回大图（前端照样能显示，只是慢）
            if want_w and data:
                try:
                    import io as _io
                    from PIL import Image as _Img
                    im = _Img.open(_io.BytesIO(data))
                    im = im.convert("RGB")
                    if im.width > want_w:
                        h = max(1, round(im.height * want_w / float(im.width)))
                        im = im.resize((want_w, h), _Img.LANCZOS)
                    buf = _io.BytesIO()
                    im.save(buf, "JPEG", quality=82, optimize=True)
                    data = buf.getvalue()
                    ctype = "image/jpeg"
                    if ck:
                        try:
                            os.makedirs(os.path.dirname(ck), exist_ok=True)
                            tmp = ck + ".tmp"
                            with open(tmp, "wb") as f:
                                f.write(data)
                            os.replace(tmp, ck)
                        except Exception:
                            pass
                except Exception as e:
                    sys.stderr.write("[cover] 缩略图失败，回原图：%s\n" % e)

            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            # 签名会过期，但短期缓存能省很多重复请求
            self.send_header("Cache-Control", "private, max-age=1800")
            self.end_headers()
            self.wfile.write(data)
            return

        if path == "/api/mat/video":
            # v3.5.8 素材视频流代理（让素材表能悬浮直接播放，而不是只给封面）
            #
            # 播放地址：https://aweme.snssdk.com/aweme/v1/play/?video_id=<vid>&ratio=720p&line=0
            #   实测：无需任何鉴权，302 跳到带签名的 douyinvod CDN，返 video/mp4。
            #   video_id 就是素材接口 video_material.video_id 那个字段。
            #
            # 为什么必须服务端代理，不能让浏览器直连：
            #   ① CDN **只在 Referer 为空时放行**。带任意来源域（含 127.0.0.1）= 403。
            #      前端 `<video referrerpolicy=no-referrer>` 理论上可行，但实测
            #      仍然 MEDIA_ERR_SRC_NOT_SUPPORTED（另有 CORS/重定向链的问题），
            #      而且这个行为随时可能被字节改掉，不可依赖。
            #   ② 浏览器拿不到 CORS 头，<video> 跨域加载会被拦。
            #   ③ 走代理还能把 Range 请求透传给 CDN，视频可以拖动进度条。
            #
            # 体积实测（同一条 15 秒视频）：360p/480p/1080p 都是 4.4MB，720p 5.3MB。
            # 阿里云 2 核 2G 小机器，带宽是唯一的成本，所以：
            #   - 默认 480p（体积最小，手机上看素材判断内容是够的）
            #   - 加 Cache-Control 让浏览器自己缓存，同一条看两遍不会走第二遍网络
            qs = parse_qs(u.query)
            vid = (qs.get("v", [""])[0] or "").strip()
            ratio = (qs.get("r", ["480p"])[0] or "480p").strip()
            # video_id 只允许 [A-Za-z0-9_-]，防止被拼出别的上游地址
            if not re.match(r"^[A-Za-z0-9_-]{8,80}$", vid or ""):
                self._send(400, json.dumps({"error": "视频 ID 不合法"}, ensure_ascii=False))
                return
            if ratio not in ("360p", "480p", "540p", "720p", "1080p"):
                ratio = "480p"
            play = ("https://aweme.snssdk.com/aweme/v1/play/?video_id=%s&ratio=%s&line=0"
                    % (vid, ratio))
            try:
                import urllib.request as _urq
                hdrs = {
                    "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
                                  "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 "
                                  "Mobile/15E148 Safari/604.1",
                    # Referer 留空是**故意**的：CDN 带 Referer 一律 403
                }
                rng = (self.headers.get("Range") or "").strip()
                if rng:
                    hdrs["Range"] = rng          # 透传 Range，视频才能拖动
                req = _urq.Request(play, headers=hdrs)
                resp = _urq.urlopen(req, timeout=25)
            except Exception as e:
                self._send(502, json.dumps({"error": "取视频失败：%s" % str(e)[:60]},
                                           ensure_ascii=False))
                return

            try:
                self.send_response(resp.status if resp.status in (200, 206) else 200)
                self.send_header("Content-Type", "video/mp4")
                cl = resp.headers.get("Content-Length")
                if cl:
                    self.send_header("Content-Length", cl)
                    clen = int(cl)
                else:
                    # 无 Content-Length 时不能 keep-alive，否则浏览器会一直等
                    clen = None
                    self.send_header("Connection", "close")
                self.send_header("Accept-Ranges", "bytes")
                cr = resp.headers.get("Content-Range")
                if cr:
                    self.send_header("Content-Range", cr)
                # 同一条视频看两遍不重复走网络；1 小时够用
                self.send_header("Cache-Control", "private, max-age=3600")
                self.end_headers()
                sent = 0
                while True:
                    chunk = resp.read(64 * 1024)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    sent += len(chunk)
                    # Range 请求只发一段，按 Content-Length 收手
                    if clen is not None and sent >= clen:
                        break
            except (BrokenPipeError, ConnectionResetError):
                pass          # 用户拖进度条/关页面，正常现象
            except Exception as e:
                sys.stderr.write("[video] 流式转发中断：%s\n" % e)
            finally:
                try:
                    resp.close()
                except Exception:
                    pass
            return

        if path == "/api/product":
            # 商品维度（仅乘方侧）：全域报表没有商品维度
            qs = parse_qs(u.query)
            rng = (qs.get("range", ["today"])[0] or "today").lower()
            force = (qs.get("force", ["0"])[0] == "1")
            data, err = _product_get(rng, force=force)
            if data is None:
                self._send(503, json.dumps({"error": err or "暂无数据"}, ensure_ascii=False))
                return
            # v3.7.5 深拷贝：下面要按子账号 scope 裁剪、写 viewer，直接改会污染
            # PRODUCT_CACHE 里那份（子账号先请求 → 主账号 15 分钟内只看到子账号行）
            data = json.loads(json.dumps(data))
            scope = me.get("scope")
            if scope is not None:
                allow = set(scope)
                data["rows"] = [r for r in data.get("rows") or [] if r.get("adv") in allow]
            data["viewer"] = {"name": me.get("name") or "",
                              "restricted": scope is not None,
                              "primary": bool(me.get("primary"))}
            self._send(200, json.dumps(data, ensure_ascii=False))
            return

        if path == "/api/live":
            # 直播板块：抖音号级表（一个抖音号 = 一条直播计划，见 live.py 结构说明）
            qs = parse_qs(u.query)
            rng = (qs.get("range", ["today"])[0] or "today").lower()
            data, err = _live_get(rng)
            if data is None:
                self._send(503, json.dumps({"error": err or "暂无数据"}, ensure_ascii=False))
                return
            # v3.7.5 深拷贝：下面按 scope 裁剪会原地改 LIVE_CACHE 里那份
            data = json.loads(json.dumps(data))
            # 按子账号 scope 裁剪
            scope = me.get("scope")
            if scope is not None:
                allow = set(scope)
                data["rows"] = [r for r in data.get("rows") or [] if r.get("adv") in allow]
                data["errors"] = [e for e in data.get("errors") or []
                                  if True]      # 错误信息不含账户敏感信息，全给
            data["viewer"] = {"name": me.get("name") or "",
                              "restricted": scope is not None,
                              "primary": bool(me.get("primary"))}
            self._send(200, json.dumps(data, ensure_ascii=False))
            return

        if path == "/api/live/hourly":
            # v3.7.4 乘方直播「按小时」消耗曲线（计划级）
            # ⚠️ 只覆盖乘方：全域直播官方没有小时维度（只有 stat_time_day）
            qs = parse_qs(u.query)
            adv_raw = (qs.get("adv", [""])[0] or "").strip()
            day = (qs.get("day", [""])[0] or "").strip()[:10]
            if not adv_raw.isdigit():
                self._send(400, json.dumps({"error": "缺少 adv"}, ensure_ascii=False))
                return
            adv = int(adv_raw)
            scope = me.get("scope")
            if scope is not None and adv not in set(scope):
                self._send(403, json.dumps({"error": "无权限"}, ensure_ascii=False))
                return
            if not re.match(r"^\d{4}-\d{2}-\d{2}$", day or ""):
                day = time.strftime("%Y-%m-%d")
            try:
                import live as _live
                res = _live.hourly_cf(adv, day)
                self._send(200, json.dumps(res, ensure_ascii=False))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "points": [],
                                            "error": str(e)[:140]}, ensure_ascii=False))
            return

        if path == "/api/comment/list":
            # v3.7.3 直播间评论（含回复数/点赞/情感/隐藏状态）
            qs = parse_qs(u.query)
            adv_raw = (qs.get("adv", [""])[0] or "").strip()
            if not adv_raw.isdigit():
                self._send(400, json.dumps({"error": "缺少 adv"}, ensure_ascii=False))
                return
            adv = int(adv_raw)
            scope = me.get("scope")
            if scope is not None and adv not in set(scope):
                self._send(403, json.dumps({"error": "无权限"}, ensure_ascii=False))
                return
            day = (qs.get("day", [""])[0] or "").strip()[:10]
            if not re.match(r"^\d{4}-\d{2}-\d{2}$", day or ""):
                day = time.strftime("%Y-%m-%d")
            try:
                import extra as _ex
                res = _ex.comment_list(adv, day, day,
                                       page=int((qs.get("page", ["1"])[0] or "1")),
                                       size=min(int((qs.get("size", ["20"])[0] or "20")), 50),
                                       ad_id=(qs.get("ad_id", [""])[0] or "").strip() or None,
                                       level=(qs.get("level", [""])[0] or "").strip() or None,
                                       hide=(qs.get("hide", [""])[0] or "").strip() or None,
                                       reply=(qs.get("reply", [""])[0] or "").strip() or None)
                self._send(200, json.dumps(res, ensure_ascii=False, default=str))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)[:140],
                                            "comments": []}, ensure_ascii=False))
            return

        if path == "/api/comment/terms":
            # v3.7.3 屏蔽词（⚠️ aweme_id 要 show_id 不是 uid）
            qs = parse_qs(u.query)
            adv_raw = (qs.get("adv", [""])[0] or "").strip()
            if not adv_raw.isdigit():
                self._send(400, json.dumps({"error": "缺少 adv"}, ensure_ascii=False))
                return
            adv = int(adv_raw)
            scope = me.get("scope")
            if scope is not None and adv not in set(scope):
                self._send(403, json.dumps({"error": "无权限"}, ensure_ascii=False))
                return
            aw = (qs.get("aweme_id", [""])[0] or "").strip()
            if not aw:
                self._send(400, json.dumps({"ok": False, "error": "缺少 aweme_id（抖音号）",
                                            "terms": []}, ensure_ascii=False))
                return
            try:
                import extra as _ex
                res = _ex.terms_list(adv, aweme_id=aw,
                                     page=int((qs.get("page", ["1"])[0] or "1")))
                self._send(200, json.dumps(res, ensure_ascii=False, default=str))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)[:140],
                                            "terms": []}, ensure_ascii=False))
            return

        if path == "/api/plan/health":
            # v3.7.3 计划体检：学习期 + 成本保障 + 审核建议（三个答案合成一次请求）
            qs = parse_qs(u.query)
            adv_raw = (qs.get("adv", [""])[0] or "").strip()
            ad_raw = (qs.get("ad_id", [""])[0] or "").strip()
            if not adv_raw.isdigit() or not re.match(r"^\d{6,25}$", ad_raw or ""):
                self._send(400, json.dumps({"error": "缺少 adv/ad_id"}, ensure_ascii=False))
                return
            adv = int(adv_raw)
            scope = me.get("scope")
            if scope is not None and adv not in set(scope):
                self._send(403, json.dumps({"error": "无权限"}, ensure_ascii=False))
                return
            try:
                import extra as _ex
                out = {"ok": True, "ad_id": ad_raw}
                lr = _ex.learning(adv, [ad_raw])
                out["learning"] = (lr.get("items") or [{}])[0] if lr.get("ok") else {
                    "status": "", "label": "查询失败", "msg": lr.get("msg")}
                cr = _ex.compensate(adv, [ad_raw])
                out["compensate"] = (cr.get("items") or [{}])[0] if cr.get("ok") else {
                    "status": "", "label": "查询失败", "msg": cr.get("msg")}
                sr = _ex.suggestion(adv, int(ad_raw))
                out["suggest"] = sr.get("items") or []
                out["suggest_err"] = "" if sr.get("ok") else sr.get("msg")
                self._send(200, json.dumps(out, ensure_ascii=False, default=str))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)[:140]},
                                           ensure_ascii=False))
            return

        if path == "/api/plan/control/detail":
            # v3.7.9 调控任务单独查看：平台没有 detail 接口（251 篇官方文档核对），
            # ops.ct_detail 用 control_task/list + filtering.search_keyword 精确过滤。
            qs = parse_qs(u.query)
            adv_raw = (qs.get("adv", [""])[0] or "").strip()
            ad_raw = (qs.get("ad_id", [""])[0] or "").strip()
            tid = (qs.get("task_id", [""])[0] or "").strip()
            scene_q = (qs.get("scene", [""])[0] or "").strip().upper()
            # v3.7.9：前端老详情入口只带 adv/ad_id/scene（不带 task_id），
            # 这时返回该 scene 最新一条；带 task_id 则精确查这一条。
            if not adv_raw.isdigit() or not re.match(r"^\d{6,25}$", ad_raw or "") or \
                    not (tid.isdigit() or scene_q):
                self._send(400, json.dumps(
                    {"ok": False, "code": "BAD_PARAM",
                     "error": "缺少 adv/ad_id，且需要 task_id 或 scene"}, ensure_ascii=False))
                return
            adv = int(adv_raw)
            scope = me.get("scope")
            if scope is not None and adv not in set(scope):
                self._send(403, json.dumps({"error": "无权限"}, ensure_ascii=False))
                return
            try:
                res = qc_ops.ct_detail(
                    adv, int(ad_raw), (tid if tid.isdigit() else ""),
                    scene=scene_q or None,
                    marketing_goal=(qs.get("marketing_goal", [""])[0] or "").upper() or None)
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "code": "INTERNAL",
                                            "error": str(e)[:140]}, ensure_ascii=False))
                return
            self._send(200, json.dumps(res, ensure_ascii=False, default=str))
            return

        if path == "/api/mat/labels":
            # v3.7.3 素材标签：低效 + 首发（一次给一组 material_id，返回两个集合）
            qs = parse_qs(u.query)
            adv_raw = (qs.get("adv", [""])[0] or "").strip()
            if not adv_raw.isdigit():
                self._send(400, json.dumps({"error": "缺少 adv"}, ensure_ascii=False))
                return
            adv = int(adv_raw)
            scope = me.get("scope")
            if scope is not None and adv not in set(scope):
                self._send(403, json.dumps({"error": "无权限"}, ensure_ascii=False))
                return
            ids = [x for x in (qs.get("ids", [""])[0] or "").split(",") if x.strip()]
            if not ids:
                self._send(400, json.dumps({"ok": False, "error": "缺少 ids"},
                                           ensure_ascii=False))
                return
            try:
                import extra as _ex
                ef = _ex.efficiency(adv, ids)
                og = _ex.original(adv, ids)
                self._send(200, json.dumps({
                    "ok": True,
                    "inefficient": ef.get("ids") or [],
                    "original": og.get("ids") or [],
                    "errors": [x for x in (ef.get("msg"), og.get("msg")) if x],
                }, ensure_ascii=False, default=str))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)[:140]},
                                           ensure_ascii=False))
            return

        if path == "/api/ops/logs":
            """v3.7.3 操作日志（平台侧）：谁改了什么，追溯用。

            ⚠️ 实测结论（2026-12-05 线上逐个试过）：`object_type=ACCOUNT` 永远返回
               `code=0 / logs=[]`，1/3/7/30 天都一样，带不带 object_id 都一样——
               **平台只给按计划查的明细**。所以这里改成「按计划并行聚合」：
               取账户快照里消耗靠前的 N 条计划，各查一次再合并倒序。
               代价：N 次请求（默认 8），每次 1 次接口调用，已加 20 分钟结果缓存。
               想查某一条计划的完整日志，前端传 ad_id 精确查（单次请求）。
            """
            qs = parse_qs(u.query)
            adv_raw = (qs.get("adv", [""])[0] or "").strip()
            if not adv_raw.isdigit():
                self._send(400, json.dumps({"error": "缺少 adv"}, ensure_ascii=False))
                return
            adv = int(adv_raw)
            scope = me.get("scope")
            if scope is not None and adv not in set(scope):
                self._send(403, json.dumps({"error": "无权限"}, ensure_ascii=False))
                return
            try:
                days = int((qs.get("days", ["7"])[0] or "7"))
            except Exception:
                days = 7
            days = max(1, min(days, 30))     # 日志接口 30 天窗口，再长没意义
            st = time.strftime("%Y-%m-%d", time.localtime(time.time() - 86400 * (days - 1)))
            en = time.strftime("%Y-%m-%d")
            ad_raw = (qs.get("ad_id", [""])[0] or "").strip()
            try:
                import extra as _ex
                if ad_raw:
                    # 单计划精确查：一次请求，给全量字段
                    res = _ex.op_logs(adv, st + " 00:00:00", en + " 23:59:59",
                                      page=1, size=20,
                                      object_type="AD", object_id=ad_raw)
                    res["mode"] = "single"
                    res["scanned"] = 1
                    self._send(200, json.dumps(res, ensure_ascii=False, default=str))
                    return
                # 账户级：按计划聚合（平台账户级恒空，只能这样拿）
                ck = _log_cache_path(adv, days)
                cached = _cache_read(ck, 1200)      # 20 分钟
                if cached is not None:
                    self._send(200, json.dumps(cached, ensure_ascii=False, default=str))
                    return
                aids = _top_plan_ids(adv, limit=8)
                if not aids:
                    self._send(200, json.dumps(
                        {"ok": True, "logs": [], "count": 0, "mode": "agg",
                         "scanned": 0, "hint": "账户还没有计划快照，先等一轮巡检"},
                        ensure_ascii=False))
                    return
                merged, errs = [], []
                # 8 条计划串行要 8~9 秒，用户等不了。并发 4 路压到 2~3 秒。
                # 每路 1 次接口调用，4 路并发不会打满 40100 频控（单接口 10 QPS）。
                from concurrent.futures import ThreadPoolExecutor

                def _one(aid):
                    try:
                        r = _ex.op_logs(adv, st + " 00:00:00", en + " 23:59:59",
                                        page=1, size=20,
                                        object_type="AD", object_id=str(aid))
                        if r.get("ok"):
                            return r.get("logs") or []
                        if r.get("code") not in (0, None):
                            errs.append("%s:%s" % (aid, str(r.get("msg"))[:40]))
                    except Exception as e:
                        errs.append("%s:%s" % (aid, str(e)[:40]))
                    return []

                try:
                    with ThreadPoolExecutor(max_workers=4) as pool:
                        for part in pool.map(_one, aids):
                            merged.extend(part)
                except Exception as e:
                    errs.append("pool:%s" % str(e)[:40])
                merged.sort(key=lambda x: str(x.get("create_time") or ""), reverse=True)
                # 同一操作会被多个计划各记一条（批量调计划），这里合并：
                # 用户要看的是「谁在什么时候改了什么」，不是 N 条一模一样的。
                dedup, seen = [], {}
                for x in merged:
                    key = "%s|%s|%s" % (x.get("create_time"), x.get("operator_name"),
                                        "".join(x.get("content_log") or [])[:120])
                    if key in seen:
                        seen[key]["_n"] = seen[key].get("_n", 1) + 1
                        continue
                    x["_n"] = 1
                    seen[key] = x
                    dedup.append(x)
                out = {"ok": True, "logs": dedup[:120], "count": len(merged),
                       "shown": len(dedup),
                       "mode": "agg", "scanned": len(aids),
                       "errors": errs[:4],
                       "hint": ("平台账户级日志接口恒空，已按近 5 天真实消耗前 %d 条计划聚合；"
                                "同一个操作命中多条计划时合成一条（后面括号写命中数）。"
                                "要看单条计划全量日志，点计划进抽屉查" % len(aids))}
                _cache_write(ck, out)
                self._send(200, json.dumps(out, ensure_ascii=False, default=str))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)[:140],
                                            "logs": []}, ensure_ascii=False))
            return

        if path == "/api/plan/quota":
            # v3.7.3 在投计划配额：还能建几条
            qs = parse_qs(u.query)
            adv_raw = (qs.get("adv", [""])[0] or "").strip()
            if not adv_raw.isdigit():
                self._send(400, json.dumps({"error": "缺少 adv"}, ensure_ascii=False))
                return
            adv = int(adv_raw)
            scope = me.get("scope")
            if scope is not None and adv not in set(scope):
                self._send(403, json.dumps({"error": "无权限"}, ensure_ascii=False))
                return
            try:
                import extra as _ex
                self._send(200, json.dumps(_ex.quota(adv), ensure_ascii=False,
                                           default=str))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)[:140]},
                                           ensure_ascii=False))
            return

        if path == "/api/live/ct":
            # v3.7.3 调控任务台账（对标千川后台计划详情「调控」页）
            # 与 /api/room/tasks 的区别：那边是「一条计划」，这边是「整个账户」
            # 下所有乘方直播计划的调控任务合并一张表 —— 用户就是照后台那张表看的。
            # ⚠️ v3.7.7：前端抽屉实际走 /api/room/tasks（本路由在 index.html 里
            #    零调用），这里是账户级视图的备用接口；数据组装统一收口到
            #    模块级 live_ct()，路由只做参数/权限校验。
            qs = parse_qs(u.query)
            adv_raw = (qs.get("adv", [""])[0] or "").strip()
            if not adv_raw.isdigit():
                self._send(400, json.dumps({"error": "缺少 adv"}, ensure_ascii=False))
                return
            adv = int(adv_raw)
            scope = me.get("scope")
            if scope is not None and adv not in set(scope):
                self._send(403, json.dumps({"error": "无权限"}, ensure_ascii=False))
                return
            try:
                days = int((qs.get("days", ["30"])[0] or "30"))
            except Exception:
                days = 30
            self._send(200, json.dumps(live_ct(adv, days), ensure_ascii=False))
            return

        if path == "/api/video/lib":
            # v3.7.3 千川素材库视频（用户明确要的：现在只能挂抖音主页视频，
            # 素材库素材挂不上）。只读列表，带封面/时长/文件名，够选就行。
            qs = parse_qs(u.query)
            adv_raw = (qs.get("adv", [""])[0] or "").strip()
            if not adv_raw.isdigit():
                self._send(400, json.dumps({"error": "缺少 adv"}, ensure_ascii=False))
                return
            adv = int(adv_raw)
            scope = me.get("scope")
            if scope is not None and adv not in set(scope):
                self._send(403, json.dumps({"error": "无权限"}, ensure_ascii=False))
                return
            try:
                page = int((qs.get("page", ["1"])[0] or "1"))
            except Exception:
                page = 1
            page = max(1, page)
            kw = (qs.get("kw", [""])[0] or "").strip()
            try:
                import video as _vid
                res = _vid.lib_videos(adv, page=page, size=30, keyword=kw)
                self._send(200, json.dumps(res, ensure_ascii=False, default=str))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)[:140],
                                            "videos": []}, ensure_ascii=False))
            return

        if path == "/api/rooms":
            # v3.7.0 直播间列表（直播间维度 · 全流量口径，含自然流量）
            qs = parse_qs(u.query)
            day = (qs.get("day", [""])[0] or "").strip()[:10]
            if not re.match(r"^\d{4}-\d{2}-\d{2}$", day or ""):
                day = time.strftime("%Y-%m-%d")
            force = (qs.get("force", [""])[0] or "") == "1"
            # force=1 只是「立刻安排重建」，不等它（30 秒会把浏览器拖死）
            data, err = _rooms_get(day, force=force)
            if data is None:
                self._send(503, json.dumps({"error": err or "暂无数据"}, ensure_ascii=False))
                return
            scope = me.get("scope")
            out = json.loads(json.dumps(data, ensure_ascii=False))
            if scope is not None:
                allow = set(scope)
                out["rooms"] = [r for r in out.get("rooms") or [] if r.get("adv") in allow]
            out["viewer"] = {"name": me.get("name") or "",
                             "restricted": scope is not None,
                             "primary": bool(me.get("primary"))}
            self._send(200, json.dumps(out, ensure_ascii=False))
            return

        if path == "/api/room/screen":
            # v3.7.0 直播大屏（一个直播间一屏）：概览/流量来源/商品/画像/小时曲线
            qs = parse_qs(u.query)
            adv_raw = (qs.get("adv", [""])[0] or "").strip()
            room_raw = (qs.get("room", [""])[0] or "").strip()
            # v3.7.4：前端把直播间列表行里的开播日/抖音号一起传进来。
            # 详情接口偶发 50000（重试 4 次都不行）时靠这两个兜底，
            # 否则评论区会按「今天」去拉，整块空。
            day_raw = (qs.get("day", [""])[0] or "").strip()[:10]
            show_raw = (qs.get("show", [""])[0] or "").strip()
            if not adv_raw.isdigit() or not room_raw.isdigit():
                self._send(400, json.dumps({"error": "缺少 adv/room"}, ensure_ascii=False))
                return
            adv = int(adv_raw)
            scope = me.get("scope")
            if scope is not None and adv not in set(scope):
                self._send(403, json.dumps({"error": "无权限"}, ensure_ascii=False))
                return
            if not acct.get(adv):
                self._send(400, json.dumps({"error": "未知账户"}, ensure_ascii=False))
                return
            try:
                import live_room as _lr
                out = _lr.screen(adv, int(room_raw), day=day_raw, show_id=show_raw)
                out["acct"] = (acct.get(adv) or {}).get("short") or ""
                out["perms"] = {k: self._can_write(me, k) for k in OPS_KEYS}
                out["can_write"] = any(out["perms"].values())
                self._send(200, json.dumps(out, ensure_ascii=False))
            except Exception as e:
                self._send(500, json.dumps({"error": str(e)[:140]}, ensure_ascii=False))
            return

        if path == "/api/room/tasks":
            # v3.7.0 某条直播计划下的调控任务（起量 / 追投）列表
            qs = parse_qs(u.query)
            adv_raw = (qs.get("adv", [""])[0] or "").strip()
            ad_raw = (qs.get("ad_id", [""])[0] or "").strip()
            scene = (qs.get("scene", ["SMART_BOOST"])[0] or "SMART_BOOST").upper()
            if not adv_raw.isdigit() or not ad_raw.isdigit():
                self._send(400, json.dumps({"error": "缺少 adv/ad_id"}, ensure_ascii=False))
                return
            adv = int(adv_raw)
            scope = me.get("scope")
            if scope is not None and adv not in set(scope):
                self._send(403, json.dumps({"error": "无权限"}, ensure_ascii=False))
                return
            if scene not in ("SMART_BOOST", "MATERIAL_ADD_BUDGET"):
                self._send(400, json.dumps({"error": "scene 不合法"}, ensure_ascii=False))
                return
            cfg = acct.get(adv) or {}
            try:
                st = time.strftime("%Y-%m-%d", time.localtime(time.time() - 86400 * 6))
                res = qc_ops.ct_list(adv, int(ad_raw), scene,
                                     st + " 00:00:00",
                                     time.strftime("%Y-%m-%d") + " 23:59:59",
                                     cfg.get("short") or "")
                self._send(200, json.dumps(res, ensure_ascii=False))
            except Exception as e:
                self._send(500, json.dumps({"error": str(e)[:140]}, ensure_ascii=False))
            return

        if path == "/api/export":
            # 导出：可选 日期区间 / 账户 / 格式。台账按「日期 × 账户 × 内容指纹」记账，
            # 所以反复点不会重复下载，被 T+7 改过的才会再给一次
            if not me.get("primary"):
                self._send(403, json.dumps({"error": "只有主账号可以导出"}, ensure_ascii=False))
                return
            qs = parse_qs(u.query)
            mode = (qs.get("mode", ["incr"])[0] or "incr").lower()
            fmt = (qs.get("fmt", ["raw"])[0] or "raw").lower()
            d0 = (qs.get("from", [""])[0] or "").strip()
            d1 = (qs.get("to", [""])[0] or "").strip()
            advs_raw = (qs.get("advs", [""])[0] or "").strip()
            idx = _daily_index()
            all_acc = _all_advs()
            if advs_raw:
                sel = [a for a in advs_raw.split(",") if a in set(all_acc)]
                if not sel:                       # 传了但一个都不认识 → 当全选
                    sel = list(all_acc)
            else:
                sel = list(all_acc)
            subset = set(sel) != set(all_acc)

            dates = sorted(idx)
            if d0:
                dates = [x for x in dates if x >= d0]
            if d1:
                dates = [x for x in dates if x <= d1]
            picked_custom = bool(d0 or d1 or advs_raw)
            if mode == "incr" and not picked_custom:
                keep = set(_pending_dates(idx))
                dates = [x for x in dates if x in keep]
            if not dates:
                if picked_custom:
                    span = "%s ~ %s" % (sorted(idx)[0], sorted(idx)[-1]) if idx else "无"
                    msg = "所选范围内没有归档数据。目前归档：%s" % span
                else:
                    msg = "没有新增数据"
                self._send(200, json.dumps({"ok": False, "msg": msg,
                                            "state": _export_state()}, ensure_ascii=False))
                return

            blob, subset = _build_export_zip(dates, sel, fmt)
            fn = "qcdata_%s-%s%s%s.zip" % (
                dates[0].replace("-", ""), dates[-1].replace("-", ""),
                "_table" if fmt == "csv" else "", "_sub" if subset else "")
            self._send(200, blob, "application/zip",
                       {"Content-Disposition": 'attachment; filename="%s"' % fn})

            led = _ledger()
            exp = led.get("exported") or {}
            for d in dates:
                if d in idx:
                    exp[d] = {"h": _finger(idx[d]), "advs": sel}
            now_s = time.strftime("%Y-%m-%d %H:%M:%S")
            led["exported"] = exp
            led["last"] = now_s
            led["history"] = ((led.get("history") or [])[-19:] +
                              [{"at": now_s, "days": len(dates), "mode": mode, "fmt": fmt,
                                "range": [dates[0], dates[-1]], "accts": len(sel)}])
            _ledger_save(led)
            return

        if path == "/api/ping":
            self._send(200, json.dumps({"ok": True}))
            return

        if path == "/ops":
            try:
                html = open(os.path.join(WEB_DIR, "ops.html"), encoding="utf-8").read()
            except Exception as e:
                self._send(500, "页面文件缺失：%s" % e, "text/plain; charset=utf-8")
                return
            self._send(200, html.replace("{{NAME}}", me.get("name") or ""),
                       "text/html; charset=utf-8")
            return

        if path == "/api/ops/state":
            qs = parse_qs(u.query)
            try:
                adv = int((qs.get("adv") or ["0"])[0])
            except Exception:
                adv = 0
            st = self._ops_state(me, adv)
            self._send(200 if "error" not in st else 403,
                       json.dumps(st, ensure_ascii=False))
            return

        if path == "/api/ops/log":
            qs = parse_qs(u.query)
            try:
                adv = int((qs.get("adv") or ["0"])[0]) or None
            except Exception:
                adv = None
            # 子账号只能看自己名下账户、且不含主账号操作的记录
            if adv and me.get("scope") and adv not in me["scope"]:
                self._send(403, json.dumps({"log": [], "error": "无权限"}, ensure_ascii=False))
                return
            if not me.get("primary") and not adv:
                adv = None
                rows = [r for r in _visible_logs(me, None, 400)
                        if me.get("scope") and int(r.get("adv") or 0) in me["scope"]]
            else:
                rows = _visible_logs(me, adv, 100)
            self._send(200, json.dumps({"log": rows[:100],
                                        "primary": bool(me.get("primary"))},
                                       ensure_ascii=False))
            return

        self._send(404, json.dumps({"error": "not found"}))

    def do_POST(self):
        u = urlparse(self.path)

        # v3.6.3 演示开关：仅当 QC_DEMO_ENABLE=1 时才生效（正式客户环境不设此变量，
        # 接口直接 404，页面上也不会有这个卡片）。只有主账号能用。
        if u.path == "/api/demo/switch":
            if not _demo_enabled():
                self._send(404, "Not Found", "text/plain; charset=utf-8")
                return
            me = self._user()
            if not me or not me.get("primary"):
                self._send(403, json.dumps({"ok": False, "error": "只有主账号可以切换演示模式"},
                                           ensure_ascii=False))
                return
            want = (parse_qs(u.query).get("on", [""])[0] or "") == "1"
            if want:
                self._demo_cookie_set = "qcd=1; Path=/; SameSite=Lax; Max-Age=1800"
            else:
                self._demo_cookie_set = "qcd=; Path=/; SameSite=Lax; Max-Age=0"
            self._send(200, json.dumps({"ok": True, "demo": want, "demo_enabled": True},
                                       ensure_ascii=False))
            return

        if u.path == "/feishu/event":
            # 飞书事件订阅回调：必须在 3 秒内应答，处理逻辑全在后台线程
            try:
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else b"{}"
                import feishu_bot
                code, payload = feishu_bot.handle_event(raw)
            except Exception as e:
                sys.stderr.write("[feishu] %s\n" % e)
                code, payload = 200, {"code": 0}
            self._send(code, json.dumps(payload, ensure_ascii=False))
            return

        if u.path == "/feishu/card":
            # v3.8.0 飞书卡片按钮回调：解密/验签/challenge/dispatch 都在
            # feishu_card.handle_callback 里，这里只做「永远 200 + JSON」兜底，
            # 不让任何异常变成 500（否则飞书会重试、用户看到报错）。
            code, payload = 200, {"toast": {"type": "error",
                                            "content": "卡片回调暂不可用"}}
            try:
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else b"{}"
                import feishu_card
                code, payload = feishu_card.handle_callback(raw, self.headers)
            except ImportError:
                sys.stderr.write("[feishu/card] 缺少 feishu_card.py\n")
            except Exception as e:
                sys.stderr.write("[feishu/card] %s\n" % e)
                payload = {"toast": {"type": "error",
                                     "content": "卡片回调处理失败"}}
            if not isinstance(code, int):
                code = 200
            self._send(code, json.dumps(payload, ensure_ascii=False, default=str))
            return

        # v3.5.6 安全兜底：演示模式（?demo=1 / ?demo=sub）一律不许写。
        # 原来 GET 侧靠 _demo() 拦，但 do_POST 完全没判断 —— 演示页上的按钮
        # 只要带了 demo 参数也会真的去改线上预算/建计划，这是唯一的写穿风险。
        _dq = parse_qs(u.query)
        _dmode = (_dq.get("demo", [""])[0] or "").lower()
        # v3.6.3：演示模式现在给「假权限」（按钮可点），所以写拦截必须更铁。
        # 除了 URL 里的 demo 参数 / X-QC-Demo 头，再加一条 qcd cookie 判定 ——
        # 万一哪个 POST 是 form 提交或老式 XHR（不走被包装的 fetch），
        # 参数丢了但 cookie 还在，也会被这里拦住，不会穿到线上。
        _ckd = self.headers.get("Cookie") or ""
        _qcookie = any((p0.strip().split("=")[0] == "qcd" and p0.strip().endswith("=1"))
                       for p0 in _ckd.split(";") if p0.strip())
        # v3.8.x AI/起卦：演示会话的写请求一律 404（先于 _demo_write 模拟，避免演示层
        # 记成成功而读路径却是 404）。带 demo 参数 / X-QC-Demo / qcd cookie 任一即拦截。
        if u.path.startswith("/api/ai/") or u.path.startswith("/api/divination/"):
            if _dmode in ("1", "sub") or (self.headers.get("X-QC-Demo") or "") or _qcookie:
                self._send(404, json.dumps(
                    {"ok": False, "error": {"code": "not_found", "message": "Not Found"}},
                    ensure_ascii=False))
                return
        if _dmode in ("1", "sub") or (self.headers.get("X-QC-Demo") or "") or \
                (_qcookie and _demo_enabled()):
            n = int(self.headers.get("Content-Length") or 0)
            try:
                raw = self.rfile.read(n) if n else b"{}"
            except Exception:
                raw = b"{}"
            # v3.7.9 demo 补丁：演示站上的写动作一律「模拟成功」——只写内存覆盖层，
            # 绝不触碰线上接口，所以不会真的花钱/改数据；但演示版能完整走一遍新功能。
            # 登录/退出/改密的 POST 仍保持只读拦截（演示会话本来就不需要登录）。
            if u.path.startswith("/api/") and u.path not in (
                    "/api/login", "/api/logout", "/api/passwd"):
                try:
                    body = json.loads(raw.decode("utf-8") or "{}")
                    if not isinstance(body, dict):
                        body = {}
                except Exception:
                    body = {}
                try:
                    code, payload = _demo_write(u.path, body)
                except Exception as e:
                    code, payload = 200, {"ok": True, "demo": True,
                                          "msg": "演示模式：操作已模拟（%s）"
                                                 % str(e)[:60]}
                self._send(code, json.dumps(payload, ensure_ascii=False, default=str))
                return
            self._send(403, json.dumps(
                {"ok": False, "error": "演示模式只读，不能执行写操作",
                 "demo": True}, ensure_ascii=False))
            return

        # v3.8.x AI 解读与六爻/奇门：鉴权/CSRF/模块开关/归属全部在 ai_http。
        if u.path.startswith("/api/ai/") or u.path.startswith("/api/divination/"):
            import ai_http
            ai_http.handle_post(self, u, me=self._user())
            return

        if u.path in ("/api/plan/control", "/api/plan/control/update"):
            # v3.7.9 直播调控 · 创建 / 编辑（**花钱的写接口**）
            # 语义层在 ops.control / ops.ct_update，这里只做鉴权、二次确认、参数透传。
            me = self._user()
            if not me:
                self._send(403, json.dumps({"ok": False, "code": "UNAUTHORIZED",
                                            "error": "未登录"}, ensure_ascii=False))
                return
            n = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
            except Exception:
                self._send(400, json.dumps({"ok": False, "code": "BAD_JSON",
                                            "error": "格式错误"}, ensure_ascii=False))
                return
            try:
                adv = int(body.get("adv") or 0)
            except Exception:
                adv = 0
            cfg = acct.get(adv)
            if not cfg:
                self._send(400, json.dumps({"ok": False, "code": "BAD_ADV",
                                            "error": "未知账户"}, ensure_ascii=False))
                return
            if me.get("scope") and adv not in me["scope"]:
                self._send(403, json.dumps({"ok": False, "code": "FORBIDDEN",
                                            "error": "无权限"}, ensure_ascii=False))
                return
            if not self._can_write(me, "adjust"):
                self._send(403, json.dumps(
                    {"ok": False, "code": "FORBIDDEN",
                     "error": "当前账号没有「调计划」权限"}, ensure_ascii=False))
                return
            who = me.get("name") or ""
            confirmed = str(body.get("confirm") or "") in ("1", "true", "True", "yes")
            if u.path == "/api/plan/control":
                if not confirmed:
                    self._send(400, json.dumps(
                        {"ok": False, "code": "CONFIRM_REQUIRED",
                         "error": "新建调控任务会花钱，请带 confirm=1"}, ensure_ascii=False))
                    return
                res = qc_ops.control(
                    adv, cfg["short"], body.get("ad_id"),
                    body.get("scene") or "",
                    budget=body.get("budget"), duration=body.get("duration"),
                    material_ids=body.get("material_ids"),
                    roi2_goal=body.get("roi2_goal"), bid=body.get("bid"),
                    external_action=body.get("external_action"),
                    smart_bid_type=body.get("smart_bid_type"),
                    name=body.get("name"), who=who,
                    mode=body.get("mode"),
                    optimize_goal=body.get("optimize_goal"),
                    roi_goal=body.get("roi_goal"),
                    daily_budget=body.get("daily_budget"),
                    total_budget=body.get("total_budget"),
                    material_type=body.get("material_type"),
                    target_audience=body.get("target_audience"),
                    room_material_id=body.get("room_material_id"),
                    deep_external_action=body.get("deep_external_action"),
                    parent_budget=body.get("parent_budget"))
                if res.get("ok"):
                    # 台账立即能看到今天新建的任务（清直播/调控列表缓存）
                    _rooms_clear_tasks()
                    res["cache_cleared"] = True
                self._send(200, json.dumps(res, ensure_ascii=False, default=str))
                return
            # ---- 编辑 / 暂停开启关停 ----
            # 前端契约：mode='update'（改设置，需 confirm）| 'status'（暂停/开启/关停，
            # 带 opt_type=PAUSE/ENABLE/DISABLE）。同时兼容老写法 action=暂停 等。
            mode_s = str(body.get("mode") or "").strip().lower()
            if mode_s == "status":
                action = str(body.get("opt_type") or body.get("action") or "").strip()
                if not action:
                    self._send(400, json.dumps(
                        {"ok": False, "code": "BAD_PARAM",
                         "error": "status 模式需要 opt_type=PAUSE/ENABLE/DISABLE"},
                        ensure_ascii=False))
                    return
            elif mode_s in ("update", "edit"):
                action = "update"
            else:
                action = str(body.get("action") or body.get("opt_type")
                             or "update").strip()
            is_status = action.upper() in ("PAUSE", "ENABLE", "DISABLE", "DELETE") or \
                action in ("暂停", "开启", "恢复", "关停", "结束", "手动结束", "删除",
                           "stop_control", "stop_smart_control", "停止控量", "停止一键控量")
            # 改预算/改设置要二次确认；纯状态/停止不强制
            if not is_status and not confirmed:
                self._send(400, json.dumps(
                    {"ok": False, "code": "CONFIRM_REQUIRED",
                     "error": "修改调控任务设置会花钱，请带 confirm=1"}, ensure_ascii=False))
                return
            res = qc_ops.ct_update(
                adv, body.get("ad_id"), body.get("task_id"),
                action=action, scene=body.get("scene"),
                name=body.get("name"), budget=body.get("budget"),
                roi_goal=body.get("roi_goal"), roi2_goal=body.get("roi2_goal"),
                material_ids=body.get("material_ids"),
                duration=body.get("duration"), bid=body.get("bid"),
                target_audience=body.get("target_audience"),
                external_action=body.get("external_action"),
                deep_external_action=body.get("deep_external_action"),
                smart_bid_type=body.get("smart_bid_type"),
                material_type=body.get("material_type"),
                who=who, short=cfg["short"])
            if res.get("ok"):
                _rooms_clear_tasks()
                res["cache_cleared"] = True
            self._send(200, json.dumps(res, ensure_ascii=False, default=str))
            return

        if u.path == "/api/plan/material/add":
            # v3.5.6 计划行内加素材：粘链接/视频id → 解析 → 幂等挂上 → 回读确认
            me = self._user()
            if not me:
                self._send(403, json.dumps({"ok": False, "error": "未登录"}, ensure_ascii=False))
                return
            n = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
            except Exception:
                self._send(400, json.dumps({"ok": False, "error": "格式错误"}, ensure_ascii=False))
                return
            if not isinstance(body, dict):
                self._send(400, json.dumps({"ok": False, "error": "格式错误"}, ensure_ascii=False))
                return
            try:
                adv = int(body.get("adv") or 0)
                ad_id = int(body.get("ad_id") or 0)
            except (TypeError, ValueError):
                adv = ad_id = 0
            text = str(body.get("text") or "").strip()
            # v3.7.12：推商品计划「挂选中的视频」逐条带 {item_id, product_id}。
            # 只认这个结构：item_id 为正整数、product_id 缺省/0 或非负整数（0 由
            # video.add 回落到计划默认商品）。校验后只透传这两个字段，坏结构 400，
            # 不把未经校验的 dict 交给下游，也不让 TypeError 冒成 500。
            raw_items = body.get("items")
            item_pairs = []
            if raw_items is not None:
                if not isinstance(raw_items, list):
                    self._send(400, json.dumps(
                        {"ok": False, "error": "items 必须是列表"}, ensure_ascii=False))
                    return
                for x in raw_items:
                    if not isinstance(x, dict) or set(x) - {"item_id", "product_id"}:
                        self._send(400, json.dumps(
                            {"ok": False, "error": "items 格式错误"}, ensure_ascii=False))
                        return
                    iid = x.get("item_id")
                    pid = x.get("product_id")
                    if pid is None:
                        pid = 0
                    if isinstance(iid, bool) or not isinstance(iid, int) or iid <= 0 or \
                            isinstance(pid, bool) or not isinstance(pid, int) or pid < 0:
                        self._send(400, json.dumps(
                            {"ok": False, "error": "items 格式错误"}, ensure_ascii=False))
                        return
                    item_pairs.append({"item_id": iid, "product_id": pid})
            # v3.7.3：也支持直接传已解析好的 id（前端批量/单条预览后确认时用）
            raw_item_ids = body.get("item_ids")
            raw_video_ids = body.get("video_ids")
            if (raw_item_ids is not None and not isinstance(raw_item_ids, list)) or \
                    (raw_video_ids is not None and not isinstance(raw_video_ids, list)):
                self._send(400, json.dumps(
                    {"ok": False, "error": "参数格式错误"}, ensure_ascii=False))
                return
            try:
                item_ids = [int(x) for x in (raw_item_ids or []) if str(x).isdigit()]
            except (TypeError, ValueError):
                self._send(400, json.dumps(
                    {"ok": False, "error": "参数格式错误"}, ensure_ascii=False))
                return
            video_ids = [str(x) for x in (raw_video_ids or []) if x]
            if not adv or not ad_id or (not text and not item_ids and not video_ids
                                         and not item_pairs):
                self._send(400, json.dumps({"ok": False, "error": "缺少参数"}, ensure_ascii=False))
                return
            if me.get("scope") and adv not in me["scope"]:
                self._send(403, json.dumps({"ok": False, "error": "无权限"}, ensure_ascii=False))
                return
            if not self._can_write(me, "adjust"):
                self._send(403, json.dumps({"ok": False, "error": "没有「调计划」权限"},
                                           ensure_ascii=False))
                return
            try:
                import video as _vid
                if not item_ids and not video_ids and not item_pairs:
                    item_ids = _vid.items_from(text)
                if not item_ids and not video_ids and not item_pairs:
                    self._send(200, json.dumps(
                        {"ok": False, "error": "没能从这段内容里认出视频 id（粘整段分享文案或视频链接都行）"},
                        ensure_ascii=False))
                    return
                # v3.7.3：传了 video_ids 就走本地上传口径，否则走首页视频口径
                # v3.7.12：items 以 item_pairs 交给 video.add 按每条商品分组；
                # 旧调用不带 items 时保持原来的 kwargs 形状，完全向后兼容。
                kw = {"aweme_ids": item_ids, "video_ids": video_ids}
                if item_pairs:
                    kw["item_pairs"] = item_pairs
                res = _vid.add(adv, ad_id, **kw)
                self._send(200, json.dumps({"ok": True, "result": res}, ensure_ascii=False,
                                           default=str))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)[:120]},
                                           ensure_ascii=False))
            return

        if u.path == "/api/plan/material/targets":
            # v3.7.3 挂素材用计划清单：商品 + 直播两路都拉（带 is_live 标记）
            me = self._user()
            if not me:
                self._send(403, json.dumps({"ok": False, "error": "未登录"}, ensure_ascii=False))
                return
            n = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
            except Exception:
                body = {}
            adv = int(body.get("adv") or 0)
            if not adv:
                self._send(400, json.dumps({"ok": False, "error": "缺少 adv"}, ensure_ascii=False))
                return
            if me.get("scope") and adv not in me["scope"]:
                self._send(403, json.dumps({"ok": False, "error": "无权限"}, ensure_ascii=False))
                return
            try:
                import ops as _ops
                res = _ops.material_targets(adv)
                self._send(200, json.dumps(res, ensure_ascii=False))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)[:120]},
                                           ensure_ascii=False))
            return

        if u.path == "/api/plan/material/add_batch":
            # v3.7.3 批量挂素材：一次挂多个计划（**串行 + 间隔 + 逐条回读**）
            me = self._user()
            if not me:
                self._send(403, json.dumps({"ok": False, "error": "未登录"}, ensure_ascii=False))
                return
            n = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
            except Exception:
                self._send(400, json.dumps({"ok": False, "error": "格式错误"}, ensure_ascii=False))
                return
            adv = int(body.get("adv") or 0)
            targets = [t for t in (body.get("targets") or []) if t and t.get("ad_id")]
            item_ids = [int(x) for x in (body.get("item_ids") or []) if str(x).isdigit()]
            video_ids = [str(x) for x in (body.get("video_ids") or []) if x]
            video_cover_ids = [str(x) for x in (body.get("video_cover_ids") or []) if x]
            if not adv or not targets or (not item_ids and not video_ids):
                self._send(400, json.dumps({"ok": False, "error": "缺少参数"}, ensure_ascii=False))
                return
            if len(targets) > 50:
                self._send(400, json.dumps({"ok": False, "error": "一次最多 50 条计划"},
                                           ensure_ascii=False))
                return
            if me.get("scope") and adv not in me["scope"]:
                self._send(403, json.dumps({"ok": False, "error": "无权限"}, ensure_ascii=False))
                return
            if not self._can_write(me, "adjust"):
                self._send(403, json.dumps({"ok": False, "error": "没有「调计划」权限"},
                                           ensure_ascii=False))
                return
            try:
                import video as _vid
                res = _vid.add_batch(adv, targets, aweme_ids=item_ids, video_ids=video_ids,
                                     video_cover_ids=video_cover_ids)
                self._send(200, json.dumps(res, ensure_ascii=False, default=str))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)[:120]},
                                           ensure_ascii=False))
            return

        if u.path == "/api/comment/hide":
            # v3.7.3 隐藏评论（写操作）
            me = self._user()
            if not me:
                self._send(403, json.dumps({"ok": False, "error": "未登录"},
                                           ensure_ascii=False))
                return
            n = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
            except Exception:
                self._send(400, json.dumps({"ok": False, "error": "格式错误"},
                                           ensure_ascii=False))
                return
            adv = int(body.get("adv") or 0)
            ids = body.get("comment_ids") or []
            if not adv or not ids:
                self._send(400, json.dumps({"ok": False, "error": "缺少参数"},
                                           ensure_ascii=False))
                return
            if me.get("scope") and adv not in me["scope"]:
                self._send(403, json.dumps({"ok": False, "error": "无权限"},
                                           ensure_ascii=False))
                return
            if not self._can_write(me, "adjust"):
                self._send(403, json.dumps({"ok": False, "error": "没有「调计划」权限"},
                                           ensure_ascii=False))
                return
            try:
                import extra as _ex
                res = _ex.comment_hide(adv, ids)
                self._send(200, json.dumps(res, ensure_ascii=False, default=str))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)[:140]},
                                           ensure_ascii=False))
            return

        if u.path == "/api/comment/reply":
            # v3.7.3 回复评论（写操作，二次确认在前端）
            me = self._user()
            if not me:
                self._send(403, json.dumps({"ok": False, "error": "未登录"},
                                           ensure_ascii=False))
                return
            n = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
            except Exception:
                self._send(400, json.dumps({"ok": False, "error": "格式错误"},
                                           ensure_ascii=False))
                return
            adv = int(body.get("adv") or 0)
            ids = body.get("comment_ids") or []
            text = str(body.get("text") or "").strip()
            if not adv or not ids:
                self._send(400, json.dumps({"ok": False, "error": "缺少参数"},
                                           ensure_ascii=False))
                return
            if me.get("scope") and adv not in me["scope"]:
                self._send(403, json.dumps({"ok": False, "error": "无权限"},
                                           ensure_ascii=False))
                return
            if not self._can_write(me, "adjust"):
                self._send(403, json.dumps({"ok": False, "error": "没有「调计划」权限"},
                                           ensure_ascii=False))
                return
            try:
                import extra as _ex
                res = _ex.comment_reply(adv, ids, text)
                self._send(200, json.dumps(res, ensure_ascii=False, default=str))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)[:140]},
                                           ensure_ascii=False))
            return

        if u.path == "/api/comment/terms":
            # v3.7.3 批量添加屏蔽词（写操作）
            me = self._user()
            if not me:
                self._send(403, json.dumps({"ok": False, "error": "未登录"},
                                           ensure_ascii=False))
                return
            n = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
            except Exception:
                self._send(400, json.dumps({"ok": False, "error": "格式错误"},
                                           ensure_ascii=False))
                return
            adv = int(body.get("adv") or 0)
            terms = body.get("terms") or []
            if not adv or not terms:
                self._send(400, json.dumps({"ok": False, "error": "缺少参数"},
                                           ensure_ascii=False))
                return
            if me.get("scope") and adv not in me["scope"]:
                self._send(403, json.dumps({"ok": False, "error": "无权限"},
                                           ensure_ascii=False))
                return
            if not self._can_write(me, "adjust"):
                self._send(403, json.dumps({"ok": False, "error": "没有「调计划」权限"},
                                           ensure_ascii=False))
                return
            try:
                import extra as _ex
                res = _ex.terms_add(adv, terms)
                self._send(200, json.dumps(res, ensure_ascii=False, default=str))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)[:140]},
                                           ensure_ascii=False))
            return

        if u.path == "/api/plan/material/upload":
            # v3.7.3 本地上传视频：multipart/form-data（手拼 boundary，Python 3.13 已删 cgi）
            n_up = int(self.headers.get("Content-Length") or 0)
            if n_up <= 0:
                self._send(400, json.dumps({"ok": False, "error": "缺少 Content-Length"},
                                           ensure_ascii=False))
                return
            if n_up > MAX_UPLOAD_BYTES:
                self._send(413, json.dumps({"ok": False, "error": "文件太大，上限 200MB"},
                                           ensure_ascii=False))
                return
            me = self._user()
            if not me:
                self._send(403, json.dumps({"ok": False, "error": "未登录"}, ensure_ascii=False))
                return
            if not self._can_write(me, "adjust"):
                self._send(403, json.dumps({"ok": False, "error": "没有「调计划」权限"},
                                           ensure_ascii=False))
                return
            try:
                fields, files = _parse_multipart(self)
            except Exception as e:
                self._send(400, json.dumps({"ok": False, "error": "解析上传失败：%s"
                                            % str(e)[:100]}, ensure_ascii=False))
                return
            adv = int(fields.get("adv") or 0)
            if not adv:
                self._send(400, json.dumps({"ok": False, "error": "缺少 adv"}, ensure_ascii=False))
                return
            if me.get("scope") and adv not in me["scope"]:
                self._send(403, json.dumps({"ok": False, "error": "无权限"}, ensure_ascii=False))
                return
            f = files.get("video_file") or {}
            if not f.get("data"):
                self._send(400, json.dumps({"ok": False, "error": "没收到视频文件"},
                                           ensure_ascii=False))
                return
            try:
                import video as _vid
                res = _vid.upload_video(adv, file_bytes=f["data"],
                                        filename=f.get("filename") or "upload.mp4")
                self._send(200, json.dumps(res, ensure_ascii=False, default=str))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)[:120]},
                                           ensure_ascii=False))
            return

        if u.path == "/api/plan/material/remove":
            # 计划行内删素材（v3.5.3）
            me = self._user()
            if not me:
                self._send(403, json.dumps({"ok": False, "error": "未登录"}, ensure_ascii=False))
                return
            n = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
            except Exception:
                self._send(400, json.dumps({"ok": False, "error": "格式错误"}, ensure_ascii=False))
                return
            adv = int(body.get("adv") or 0)
            ad_id = int(body.get("ad_id") or 0)
            item_ids = [int(x) for x in (body.get("item_ids") or []) if x]
            if not adv or not ad_id or not item_ids:
                self._send(400, json.dumps({"ok": False, "error": "缺少参数"}, ensure_ascii=False))
                return
            if me.get("scope") and adv not in me["scope"]:
                self._send(403, json.dumps({"ok": False, "error": "无权限"}, ensure_ascii=False))
                return
            try:
                import video as _vid
                res = _vid.remove(adv, ad_id, item_ids)
                self._send(200, json.dumps({"ok": res.get("ok"), "result": res}, ensure_ascii=False))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)[:120]}, ensure_ascii=False))
            return

        if u.path == "/api/accounts/save":
            me = self._user()
            if not me or not me.get("primary"):
                self._send(403, json.dumps({"error": "只有主账号可以改账户"}, ensure_ascii=False))
                return
            n = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
            except Exception:
                self._send(400, json.dumps({"error": "格式错误"}, ensure_ascii=False))
                return
            try:
                ok, res = _save_account(body)
            except Exception as e:
                ok, res = False, "保存失败：%s" % str(e)[:120]
            self._send(200 if ok else 400,
                       json.dumps({"ok": ok, "result": res, "error": None if ok else res},
                                  ensure_ascii=False, default=str))
            return

        if u.path == "/api/admin/suffixes":
            me = self._user()
            if not me or not me.get("primary"):
                self._send(403, json.dumps({"error": "无权限"}, ensure_ascii=False))
                return
            n = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
            except Exception:
                self._send(400, json.dumps({"error": "格式错误"}, ensure_ascii=False))
                return
            try:
                sfx = acct.set_suffixes(body.get("suffixes") or [])
                self._send(200, json.dumps({"ok": True, "suffixes": sfx},
                                           ensure_ascii=False))
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)[:120]},
                                           ensure_ascii=False))
            return

        if u.path == "/api/admin/feishu-quiet":
            # 飞书推送静默时段（仅主账号）。存 board.json 的 feishu_quiet；
            # run_hourly.sh / run_budget.sh / feishu_notify 每轮现读，改完不用重启。
            me = self._user()
            if not me or not me.get("primary"):
                self._send(403, json.dumps({"ok": False, "error": "无权限"}, ensure_ascii=False))
                return
            n = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
            except Exception:
                self._send(400, json.dumps({"ok": False, "error": "格式错误"}, ensure_ascii=False))
                return
            start = quiet_hours.parse_hm(body.get("start"))
            end = quiet_hours.parse_hm(body.get("end"))
            if start is None or end is None:
                self._send(400, json.dumps({"ok": False,
                                            "error": "时间格式要是 HH:MM（例如 00:00、07:30）"},
                                           ensure_ascii=False))
                return
            p0 = body.get("p0_bypass", True)
            val = {"start": quiet_hours.hm(start), "end": quiet_hours.hm(end),
                   "p0_bypass": p0 if isinstance(p0, bool) else True}
            try:
                conf = _conf()
                conf["feishu_quiet"] = val
                _save_conf(conf)
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": str(e)[:120]},
                                           ensure_ascii=False))
                return
            self._send(200, json.dumps({"ok": True, "feishu_quiet": val}, ensure_ascii=False))
            return

        if u.path == "/api/admin/save":
            me = self._user()
            if not me or not me.get("primary"):
                self._send(403, json.dumps({"error": "无权限"}, ensure_ascii=False))
                return
            n = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
            except Exception:
                self._send(400, json.dumps({"error": "格式错误"}, ensure_ascii=False))
                return
            ok, msg = _save_user(body)
            self._send(200 if ok else 400,
                       json.dumps({"ok": ok, "error": msg}, ensure_ascii=False))
            return

        if u.path == "/api/admin/password":
            # v3.6.1 主账号改密码。仅主账号；改完立刻用新密码重签 cookie，
            # 否则用户自己下一秒就被踢回登录页（体验上像"改密码把账号改坏了"）。
            me = self._user()
            if not me or not me.get("primary"):
                self._send(403, json.dumps({"ok": False, "error": "仅主账号可以修改密码"},
                                           ensure_ascii=False))
                return
            n = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
            except Exception:
                self._send(400, json.dumps({"ok": False, "error": "格式错误"}, ensure_ascii=False))
                return
            old = str(body.get("old") or "")
            new = str(body.get("new") or "")
            conf = _conf()
            cur = str(conf.get("password") or "")
            # ① 先校验旧密码：防"偷到一个 cookie 就能改密码"
            if not old or not _pw_eq(old, cur):
                self._send(400, json.dumps({"ok": False, "error": "旧密码不对"},
                                           ensure_ascii=False))
                time.sleep(0.6)      # 轻微延迟，压一下在线暴力试旧密码
                return
            # ② 新密码规则
            if len(new) < 8:
                self._send(400, json.dumps({"ok": False, "error": "新密码至少 8 位"},
                                           ensure_ascii=False))
                return
            if new == cur:
                self._send(400, json.dumps({"ok": False, "error": "新密码不能与旧密码相同"},
                                           ensure_ascii=False))
                return
            # ③ 不能撞上任何子账号密码：_find_user 是遍历比对，撞了会登成错误的身份
            for su in (conf.get("users") or []):
                if su.get("password") and _pw_eq(new, su["password"]):
                    self._send(400, json.dumps(
                        {"ok": False, "error": "不能与子账号「%s」的密码相同" % (su.get("name") or "")},
                        ensure_ascii=False))
                    return
            # ④ 落盘（_save_conf 自带 .bak 备份 + chmod 600 + 原子替换）
            conf["password"] = new
            pv = int(conf.get("pw_ver") or 0)
            try:
                _save_conf(conf)
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": "写配置失败：%s" % str(e)[:80]},
                                           ensure_ascii=False))
                return
            try:
                qc_ops.log("password", "-", "", "改主账号密码（其他设备全部下线）",
                           {"code": 0, "message": ""}, n_ok=1, who=me.get("name") or "")
            except Exception:
                pass
            # ⑤ 重签自己的 cookie（用新密码 + 当前 pw_ver）
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            body_out = json.dumps({"ok": True, "msg": "密码已更新，其他设备需要重新登录"},
                                  ensure_ascii=False).encode("utf-8")
            self.send_header("Content-Length", str(len(body_out)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Set-Cookie", self._cookie_for(new, pv))
            self.end_headers()
            self.wfile.write(body_out)
            return

        if u.path == "/api/admin/logout-all":
            # v3.6.1 让其他设备全部下线：pw_ver + 1，密码不动。
            # 所有旧 cookie 立刻失效；本机这次请求重签一个新 cookie 保住自己。
            me = self._user()
            if not me or not me.get("primary"):
                self._send(403, json.dumps({"ok": False, "error": "仅主账号可以操作"},
                                           ensure_ascii=False))
                return
            conf = _conf()
            pv = int(conf.get("pw_ver") or 0) + 1
            conf["pw_ver"] = pv
            try:
                _save_conf(conf)
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "error": "写配置失败：%s" % str(e)[:80]},
                                           ensure_ascii=False))
                return
            try:
                qc_ops.log("logout_all", "-", "", "其他设备全部下线（会话版本号 → %d）" % pv,
                           {"code": 0, "message": ""}, n_ok=1, who=me.get("name") or "")
            except Exception:
                pass
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            body_out = json.dumps({"ok": True, "msg": "其他设备已全部下线", "ver": pv},
                                  ensure_ascii=False).encode("utf-8")
            self.send_header("Content-Length", str(len(body_out)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Set-Cookie", self._cookie_for(conf.get("password") or "", pv))
            self.end_headers()
            self.wfile.write(body_out)
            return

        if u.path.startswith("/api/ops/"):
            me = self._user()
            if not me:
                self._send(403, json.dumps({"ok": False, "error": "未登录"}, ensure_ascii=False))
                return
            n = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
            except Exception:
                self._send(400, json.dumps({"ok": False, "error": "格式错误"}, ensure_ascii=False))
                return
            try:
                adv = int(body.get("adv") or 0)
            except Exception:
                adv = 0
            cfg = acct.get(adv)
            if not cfg:
                self._send(400, json.dumps({"ok": False, "error": "未知账户"}, ensure_ascii=False))
                return
            if me.get("scope") and adv not in me["scope"]:
                self._send(403, json.dumps({"ok": False, "error": "无权限"}, ensure_ascii=False))
                return
            act = u.path.rsplit("/", 1)[-1]
            if act not in ("auth", "create", "adjust", "uni_auth",
                           "to_cf_check", "to_cf", "to_cf_list",
                           "live_control", "live_task_status", "live_task_budget"):
                self._send(404, "{}")
                return
            # 转乘方 / 直播调控 都归到「调计划」权限（它们改的都是花钱的事）
            perm_act = {"uni_auth": "auth",
                        "to_cf_check": "adjust", "to_cf": "adjust",
                        "to_cf_list": "adjust",
                        "live_control": "adjust", "live_task_status": "adjust",
                        "live_task_budget": "adjust"}.get(act, act)
            if not self._can_write(me, perm_act):
                self._send(403, json.dumps(
                    {"ok": False, "error": "当前账号没有「%s」权限" % {"auth": "授权达人", "create": "建计划", "adjust": "调计划"}[perm_act]},
                    ensure_ascii=False))
                return

            if act == "to_cf_list":
                # 转乘方 · 可升级计划列表（只读）
                res = qc_ops.list_uni_plans(adv, cfg["short"])
                self._send(200, json.dumps(res, ensure_ascii=False))
                return

            if act == "live_control":
                # v3.7.0 直播调控 · 创建（**花钱**）：一键起量 / 素材追投
                scene = str(body.get("scene") or "").upper()
                ad_raw = str(body.get("ad_id") or "").strip()
                if not ad_raw.isdigit():
                    self._send(400, json.dumps({"ok": False, "error": "缺少 ad_id"},
                                               ensure_ascii=False))
                    return
                # 花钱动作必须二次确认：前端传 confirm=1 且金额与预算一致
                if str(body.get("confirm") or "") != "1":
                    self._send(400, json.dumps(
                        {"ok": False, "error": "缺少二次确认（confirm=1）"},
                        ensure_ascii=False))
                    return
                res = qc_ops.control(
                    adv, cfg["short"], int(ad_raw), scene,
                    budget=body.get("budget"),
                    duration=body.get("duration"),
                    material_ids=body.get("material_ids"),
                    roi2_goal=body.get("roi2_goal"),
                    bid=body.get("bid"),
                    external_action=body.get("external_action"),
                    smart_bid_type=body.get("smart_bid_type"),
                    name=body.get("name"),
                    who=me.get("name") or "",
                    # v3.7.9：语义层字段（mode/优化目标/定向/一键控量…），
                    # 老前端不传也不受影响。
                    mode=body.get("mode"),
                    optimize_goal=body.get("optimize_goal"),
                    roi_goal=body.get("roi_goal"),
                    daily_budget=body.get("daily_budget"),
                    total_budget=body.get("total_budget"),
                    material_type=body.get("material_type"),
                    target_audience=body.get("target_audience"),
                    room_material_id=body.get("room_material_id"),
                    deep_external_action=body.get("deep_external_action"),
                    parent_budget=body.get("parent_budget"))
                _rooms_clear_tasks()
                self._send(200, json.dumps(res, ensure_ascii=False))
                return

            if act == "live_task_status":
                # v3.7.0 调控任务：暂停 / 开启 / 结束 / 删除
                res = qc_ops.ct_status(adv, body.get("task_ids"),
                                       str(body.get("opt") or "").upper(),
                                       who=me.get("name") or "", short=cfg["short"])
                _rooms_clear_tasks()
                self._send(200, json.dumps(res, ensure_ascii=False))
                return

            if act == "live_task_budget":
                # v3.7.0 调控任务：改预算
                res = qc_ops.ct_budget(adv, body.get("task_id"), body.get("budget"),
                                       who=me.get("name") or "", short=cfg["short"])
                _rooms_clear_tasks()
                self._send(200, json.dumps(res, ensure_ascii=False))
                return

            if act == "to_cf_check":
                # 转乘方 · 体检（第一段）：只读，不改任何东西
                res = qc_ops.check_to_cf(adv, cfg["short"],
                                         body.get("ad_ids") or [],
                                         body.get("roi_goal"),
                                         me.get("name") or "")
                self._send(200, json.dumps(res, ensure_ascii=False))
                return

            if act == "to_cf":
                # 转乘方 · 执行（第三段）：不可逆，调用方必须已经做过预览+二次确认
                lst = body.get("ad_id_list") or []
                if not lst:
                    self._send(400, json.dumps(
                        {"ok": False, "error": "没有要升级的计划"}, ensure_ascii=False))
                    return
                res = qc_ops.to_cf(adv, cfg["short"], lst, me.get("name") or "")
                self._send(200, json.dumps(res, ensure_ascii=False))
                return

            if act == "uni_auth":
                # 补第二步「全域投放授权」：只做了抖音号授权的号，前端可单独补
                ids = [str(x) for x in (body.get("aweme_ids") or []) if str(x).isdigit()]
                if not ids:
                    self._send(400, json.dumps(
                        {"ok": False, "error": "缺少 aweme_ids"}, ensure_ascii=False))
                    return
                res = qc_ops.apply_uni(adv, ids,
                                       body.get("goal") or "VIDEO_PROM_GOODS")
                okn = sum(1 for v in res.values() if v[0])
                qc_ops.log("auth", adv, cfg["short"],
                           "补全域投放授权 %d 个" % len(ids),
                           {"code": 0, "message": ""},
                           n_ok=okn, n_fail=len(ids) - okn, who=me.get("name") or "")
                self._send(200, json.dumps({"ok": True, "result": res}, ensure_ascii=False))
                return

            if act == "auth":
                res = qc_ops.batch_auth(adv, cfg["short"], body.get("items") or [],
                                        me.get("name") or "")
            elif act == "create":
                pid = str(body.get("product_id") or "").strip()
                scene = (body.get("scene") or "uni").lower()
                goal = body.get("marketing_goal") or "VIDEO_PROM_GOODS"
                # 直播计划不需要商品 ID（商品投放才要）
                if goal != "LIVE_PROM_GOODS" and not pid.isdigit():
                    self._send(400, json.dumps(
                        {"ok": False, "error": "商品 ID 必须是纯数字"}, ensure_ascii=False))
                    return
                if scene == "cf":
                    # 乘方计划：商品与直播是**两个不同接口**，按 marketing_goal 分流
                    res = qc_ops.create_plans_overall(
                        adv, cfg["short"], pid, body.get("items") or [],
                        me.get("name") or "", goal, scene="cf")
                elif goal == "LIVE_PROM_GOODS":
                    # v3.7.4 全域 · 直播：走 uni_aweme/ad/create/
                    # （官方 doc_id=LONG_ID）。与乘方直播的区别：
                    # 抖音号必填、不支持放量。原来这里一律落到 create_plans()
                    # 那是商品全域的接口，传直播参数会 40000。
                    res = qc_ops.create_plans_overall(
                        adv, cfg["short"], pid, body.get("items") or [],
                        me.get("name") or "", goal, scene="uni")
                else:
                    res = qc_ops.create_plans(adv, cfg["short"], pid, body.get("items") or [],
                                              me.get("name") or "")
            else:
                if body.get("action") == "roi":
                    res = qc_ops.adjust_roi(adv, cfg["short"], body.get("ad_ids") or [],
                                            body.get("mode") or "abs", body.get("value"),
                                            me.get("name") or "")
                else:
                    res = qc_ops.adjust(adv, cfg["short"], body.get("ad_ids") or [],
                                        body.get("action"),
                                        body.get("budget"), me.get("name") or "")
            self._send(200, json.dumps({"ok": True, "result": res}, ensure_ascii=False))
            return

        if u.path == "/setup":
            conf = _conf()
            if not _needs_setup(conf):
                self.send_response(302)
                self.send_header("Location", "/login")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n).decode("utf-8", "ignore") if n > 0 else ""
            form = parse_qs(raw)
            pw = (form.get("password") or [""])[0].strip()
            pw2 = (form.get("password2") or [""])[0].strip()
            err = ""
            if len(pw) < 8:
                err = "密码至少 8 位"
            elif pw != pw2:
                err = "两次输入的密码不一致"
            else:
                for su in (conf.get("users") or []):
                    sp = su.get("password") or ""
                    if sp and not _is_placeholder_password(sp) and _pw_eq(pw, sp):
                        err = "不能与子账号「%s」的密码相同" % (su.get("name") or "子账号")
                        break
            if err:
                self._setup_page(err)
                return
            conf["password"] = pw
            if not str(conf.get("owner_name") or "").strip():
                conf["owner_name"] = "主账号"
            try:
                _save_conf(conf)
            except Exception as e:
                self._setup_page("保存配置失败，请检查 board.json 写权限：%s" % str(e)[:120])
                return
            try:
                qc_ops.log("password", "-", "", "首次设置主账号密码",
                           {"code": 0, "message": ""}, n_ok=1,
                           who=conf.get("owner_name") or "主账号")
            except Exception:
                pass
            pv = max(0, int(conf.get("pw_ver") or 0))
            self.send_response(302)
            self.send_header("Location", "/")
            self.send_header("Set-Cookie", self._cookie_for(pw, pv))
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if u.path != "/login":
            self._send(404, "{}")
            return

        # 还没设置主密码时，/login 不显示登录页，直接去首次设置
        if _needs_setup(_conf()):
            self.send_response(302)
            self.send_header("Location", "/setup")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        # 暴力破解防护：同一来源连续失败过多直接拒绝
        ip = self._client_ip()
        blocked, left = self._login_blocked(ip)
        if blocked:
            mins = max(1, int((left + 59) // 60))
            html = LOGIN_HTML.replace(
                "{{ERR}}",
                '<div class="err">密码错误次数过多，请 %d 分钟后再试</div>' % mins)
            self._send(200, html, "text/html; charset=utf-8")
            return

        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n).decode("utf-8", "ignore")
        pw = (parse_qs(raw).get("password") or [""])[0]
        conf = _conf()
        u = _find_user(pw, conf) if pw else None
        if u:
            self._login_ok(ip)
            # 签发必须用该账号当前的 pw_ver：logout-all 会把版本号 +1，
            # 写死 0 会让主子账号登出后的重新登录立刻被判未登录。
            c = self._cookie_for(pw, u.get("pw_ver") or 0)
            self.send_response(302)
            self.send_header("Location", "/")
            self.send_header("Set-Cookie", c)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if self._login_fail(ip):
            html = LOGIN_HTML.replace(
                "{{ERR}}",
                '<div class="err">密码错误次数过多，已锁定 %d 分钟</div>' % (LOGIN_LOCK_SEC // 60))
            self._send(200, html, "text/html; charset=utf-8")
            return
        self._login_page(bad=True)


LOGIN_HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>登录 · 油墩子千川投放助手</title>
<link rel="icon" href="/logo.png?v=20261204b" type="image/png">
<style>
*{box-sizing:border-box}
html{color-scheme:light}
body{margin:0;min-height:100vh;min-height:100svh;display:flex;align-items:center;justify-content:center;
padding:28px 16px 72px;overflow-x:hidden;color:#16202f;-webkit-font-smoothing:antialiased;
font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;
background-color:#e9eef6;
background-image:radial-gradient(1000px 560px at 8% -10%,rgba(176,208,245,.72),rgba(176,208,245,0) 62%),
radial-gradient(860px 500px at 100% 0%,rgba(206,211,245,.55),rgba(206,211,245,0) 60%),
radial-gradient(620px 480px at 0% 104%,rgba(215,242,74,.18),rgba(215,242,74,0) 66%),
linear-gradient(180deg,#e6edf7 0%,#eef2f8 38%,#f1f4f9 100%);
background-attachment:fixed}
::selection{background:rgba(215,242,74,.8);color:#16202f}
.box{position:relative;width:min(396px,100%);padding:38px 34px 32px;border-radius:28px;overflow:hidden;
border:1px solid rgba(255,255,255,.12);
background:radial-gradient(360px 240px at 100% 0%,rgba(215,242,74,.18),rgba(215,242,74,0) 68%),
radial-gradient(300px 240px at 0% 100%,rgba(47,123,245,.28),rgba(47,123,245,0) 72%),
linear-gradient(155deg,#29384d 0%,#1b2433 58%,#17202d 100%);
box-shadow:0 30px 80px rgba(20,32,52,.34),0 8px 24px rgba(20,32,52,.18)}
.box::before{content:"";position:absolute;left:34px;top:0;width:54px;height:4px;border-radius:0 0 999px 999px;
background:linear-gradient(90deg,#e4ff5c,#c3e234);box-shadow:0 0 18px rgba(215,242,74,.45)}
.logo{text-align:center;margin-bottom:18px}
.logo img{width:76px;height:76px;border-radius:22px;display:inline-block;
box-shadow:0 0 0 1px rgba(255,255,255,.18),0 0 0 6px rgba(255,255,255,.06),0 16px 32px rgba(0,0,0,.36)}
h1{font-size:21px;line-height:1.3;margin:0 0 6px;font-weight:700;letter-spacing:.4px;text-align:center;color:#f5f7fb}
p.sub{margin:0 0 24px;font-size:12.5px;line-height:1.5;letter-spacing:.6px;text-align:center;color:#a9b8cc}
.box input{display:block;width:100%;height:48px;padding:0 16px;border-radius:14px;border:1px solid #fff;
background:#f7f9fc;color:#14181c;font-family:inherit;font-size:16px;line-height:1.2;outline:none;caret-color:#14181c;
transition:border-color .18s,box-shadow .18s,background-color .18s}
.box input:hover{border-color:#fff;background:#fff}
.box input::placeholder{color:#5f6e86;opacity:1}
.box input:focus{border-color:#d7f24a;background:#fff;box-shadow:0 0 0 4px rgba(215,242,74,.24)}
.box input:-webkit-autofill,.box input:-webkit-autofill:hover,.box input:-webkit-autofill:focus{
-webkit-text-fill-color:#14181c;box-shadow:0 0 0 1000px #f7f9fc inset;transition:background-color 600000s 0s,color 600000s 0s}
.box button{display:block;width:100%;height:48px;margin-top:16px;padding:0 20px;border-radius:999px;
border:1px solid #a9c41c;background:#d7f24a;color:#14181c;font-family:inherit;font-size:15px;font-weight:700;
letter-spacing:2px;cursor:pointer;
box-shadow:inset 0 0 0 1px rgba(20,28,45,.14),0 10px 24px rgba(140,170,25,.28);
transition:background-color .15s,border-color .15s,box-shadow .15s,transform .08s}
.box button:hover{background:#e4ff5c;border-color:#94ae12;
box-shadow:inset 0 0 0 1px rgba(20,28,45,.14),0 12px 28px rgba(140,170,25,.34)}
.box button:active{transform:translateY(1px);box-shadow:inset 0 0 0 1px rgba(20,28,45,.14),0 4px 12px rgba(140,170,25,.22)}
.box button:focus-visible{outline:2px solid #f5f7fb;outline-offset:3px}
.err{position:relative;margin-top:14px;padding:10px 12px 10px 36px;border-radius:12px;
font-size:12.5px;line-height:1.6;color:#ffc9c4;background:rgba(255,93,93,.14);border:1px solid rgba(255,120,114,.34)}
.err::before{content:"!";position:absolute;left:12px;top:50%;width:16px;height:16px;margin-top:-8px;
border-radius:50%;background:#ff8d86;color:#2a1214;font-size:11px;line-height:16px;font-weight:800;text-align:center}
body>div[style*="position:fixed"]{color:#46546b!important;padding:10px 14px calc(12px + env(safe-area-inset-bottom))!important;
font-size:11.5px!important;line-height:1.9;
background:linear-gradient(180deg,rgba(238,242,248,0),rgba(238,242,248,.88) 46%)}
body>div[style*="position:fixed"] a{color:#3e4858!important;text-decoration:none!important;white-space:nowrap!important}
body>div[style*="position:fixed"] a:hover{color:#1b2433!important;text-decoration:underline!important;text-underline-offset:3px}
body>div[style*="position:fixed"] a:focus-visible{outline:2px solid #1b2433;outline-offset:2px;border-radius:4px}
body>div[style*="position:fixed"] span{white-space:nowrap}
@media (max-width:520px){
body{align-items:flex-start;padding:clamp(28px,8vh,72px) 14px 96px}
.box{padding:32px 24px 28px;border-radius:24px}
.box::before{left:24px}
.logo{margin-bottom:16px}
.logo img{width:64px;height:64px;border-radius:19px}
h1{font-size:20px}
p.sub{margin-bottom:20px}
}
@media (max-height:620px){
body{align-items:flex-start;padding-top:20px;padding-bottom:96px}
}
@media (prefers-reduced-motion:reduce){
.box input,.box button{transition:none}
}
</style></head><body>
<form class="box" method="post" action="/login">
  <div class="logo"><img src="/logo.png" alt="油墩子"></div>
  <h1>油墩子千川投放助手</h1>
  <p class="sub">请输入访问密码</p>
  <input type="password" name="password" placeholder="密码" autofocus autocomplete="current-password">
  <button type="submit">进入</button>
  {{ERR}}
</form>
<div style="position:fixed;left:0;right:0;bottom:0;text-align:center;font-size:11.5px;color:#5b6472;padding:10px 12px">
  <span style="margin-left:10px">© 2026 油墩子千川投放助手</span>
</div>
<script>
/* 登录页的油墩子宠物：pet.js 有 40MB，懒加载，别阻塞登录表单。
   服务端已把 /pet.js 放到登录校验之前，所以未登录也能拉到。
   主页里关掉宠物（localStorage pet_on=0）的用户，登录页也不再打扰他。 */
(function(){
  var greeted = false;
  function petOn(){
    try{ return localStorage.getItem('pet_on') !== '0'; }catch(e){ return true; }
  }
  function ready(){
    if(greeted) return; greeted = true;             // onload 和轮询可能同时触发，只问一次好
    // pet.js 加载后 1.2 秒会自己弹一句时段问候（"下午好，继续加油"），立刻 say 会被它盖掉；
    // 所以延到 1.5 秒再问，登录页上看到的就是这句。失败静默，不影响登录。
    setTimeout(function(){
      try{ window.YourCat.say('你好呀，我是油墩子 🐱', 3200); }catch(e){}
    }, 1500);
    // 登录页的 button{width:100%} 会串到宠物自带的 #yc-toggle（它只定位、没写宽度），
    // 变成一条横贯页脚的按钮压住备案号；登录页本来也不需要这个开关，直接藏掉。
    try{
      var hide = document.createElement('style');
      hide.id = 'yc-pet-login-css';
      hide.textContent = '#yc-toggle{display:none!important}';
      document.head.appendChild(hide);
    }catch(e){}
    // 窄屏：右下角默认位置会压住输入框/备案号，缩到 0.72 并抬高到页脚上方。
    // 这段 style 必须等 pet.js 注入完再 append，靠文档顺序盖过它自己的尺寸样式。
    if(window.innerWidth < 520){
      try{
        var st = document.createElement('style');
        st.id = 'yc-pet-mobile';
        st.textContent = '#yc-cat{transform:scale(.72);transform-origin:bottom right;right:12px;bottom:64px}';
        document.head.appendChild(st);
      }catch(e){}
    }
  }
  function load(){
    if(!petOn()) return;                            // 和主页开关行为一致
    if(window.YourCat){ ready(); return; }
    if(document.getElementById('yc-pet-js')) return; // 已注入（onload 还没到）
    var s = document.createElement('script');
    s.src = '/pet.js?v=353'; s.async = true; s.id = 'yc-pet-js';  // ⚠️ 必须带版本号，跟 index.html 一致
    s.onload = ready;
    s.onerror = function(){};                       // 加载失败静默，登录页照常可用
    document.body.appendChild(s);
    var n = 0;                                      // onload 不触发时兜底轮询，最多 10 秒
    var timer = setInterval(function(){
      if(window.YourCat){ clearInterval(timer); ready(); }
      else if(++n > 100){ clearInterval(timer); }
    }, 100);
  }
  if('requestIdleCallback' in window){ requestIdleCallback(load, {timeout: 1500}); }
  else{ setTimeout(load, 1200); }
})();
</script>
</body></html>"""


def _setup_html(err=""):
    """首次部署设置密码页：复用登录页的样式/宠物/页脚，只换标题、说明和表单。"""
    html = LOGIN_HTML
    html = html.replace("<title>登录 · 油墩子千川投放助手</title>",
                        "<title>首次设置 · 油墩子千川投放助手</title>", 1)
    html = html.replace('action="/login"', 'action="/setup"', 1)
    html = html.replace('<p class="sub">请输入访问密码</p>',
                        '<p class="sub">首次使用，请设置访问密码</p>', 1)
    old_input = ('  <input type="password" name="password" placeholder="密码" '
                 'autofocus autocomplete="current-password">')
    new_input = ('  <input type="password" name="password" placeholder="设置密码（至少 8 位）" '
                 'autofocus autocomplete="new-password">\n'
                 '  <input type="password" name="password2" placeholder="再输入一次密码" '
                 'autocomplete="new-password" style="margin-top:12px">')
    html = html.replace(old_input, new_input, 1)
    html = html.replace('<button type="submit">进入</button>',
                        '<button type="submit">设置并进入</button>', 1)
    err_html = ('<div class="err">%s</div>' % _html.escape(str(err))) if err else ""
    html = html.replace("{{ERR}}", err_html, 1)
    return html


def main():
    _brand_guard()
    if len(sys.argv) > 1 and sys.argv[1] == "--refresh-plans":
        # 一次性补全所有账户的计划快照（部署后跑一遍，名字立刻生效）
        for c in _accounts():
            n = _refresh_plans(c["adv"], 10, 0)
            print("%-10s %s 条" % (c.get("short") or c["adv"], n))
        return
    conf = _conf()
    port = int(os.environ.get("QC_BOARD_PORT") or conf.get("port") or 8899)
    host = os.environ.get("QC_BOARD_HOST") or "0.0.0.0"
    if _needs_setup(conf):
        print("⚠️  尚未设置访问密码：首次打开页面会显示『首次设置』，设置后即可使用。")
        print("    请部署后尽快打开完成设置，避免他人抢先设置主密码。")
    else:
        for u in _users(conf):
            sc = "全部账户" if not u["scope"] else "%d 个账户" % len(u["scope"])
            print("   账号 %s → %s%s" % (u["name"], sc, "（隐藏余额）" if u["hide_balance"] else ""))
    print("看板启动：http://127.0.0.1:%d/" % port)
    _cache_load()                    # 重启后先接手盘上的今日快照
    _warm_async("today", False)      # 立刻在后台刷新一次，别让第一个访问者等
    # v3.7.0 直播间快照预热：这活要 25~30 秒，绝不能等用户第一眼来触发
    try:
        _rooms_warm_async(time.strftime("%Y-%m-%d"))
    except Exception:
        pass
    # v3.7.4：昨天/前天的直播间也预热（用户报「看昨天刷很久还不显示」）
    try:
        threading.Thread(target=_rooms_warm_loop, daemon=True).start()
    except Exception:
        pass
    try:
        threading.Thread(target=_warm_loop, daemon=True).start()
    except Exception:
        pass
    # v3.7.4：直播区间预热（昨天/近 7 天/近 30 天/前天）
    # 用户报「看昨天要刷新很久」——因为原来只预热 today，其它区间永远冷启动。
    try:
        threading.Thread(target=_live_warm_loop, daemon=True).start()
    except Exception:
        pass
    srv = ThreadingHTTPServer((host, port), Handler)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
