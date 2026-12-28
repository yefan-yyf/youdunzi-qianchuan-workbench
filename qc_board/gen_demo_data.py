#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""演示数据生成器：把真实看板导出整体「变形」成脱敏假数据。

思路（比手写生成器快且全）：
  拿真实 /api/board + /api/live 的 JSON 导出 →
  ① 账户名→演示账户N、达人名→达人NN（同一人全局一致）
  ② 所有金额/单数统一 ×0.37（等比缩放，合计=分项之和天然成立，ROI 不变）
  ③ ≥13 位数字 ID → 9000000000xxxxxx 占位
  ④ 日期整体平移到「截止今天」
这样乘方/环比/直播/分时**全字段自动覆盖**，不用一个个猜。

用法：
  python3 gen_demo_data.py /path/to/board_export.json [/path/to/live_export.json]
产出（写到本脚本同目录）：demo_board.json / demo_live.json / demo_product.json
"""
import json
import os
import re
import sys
import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
K = 0.37                     # 金额/单数缩放系数（等比，保内部一致）
MONEY = {"cost", "gmv", "net_gmv", "gmv_7d", "overall_cost", "commission",
         "value", "amount", "budget", "bal", "main", "uni_cost", "cf_cost"}
COUNTS = {"net_orders", "pay_orders", "orders_7d", "n_on", "n_live",
          "net_orders_sum", "days_ok", "covered"}

ACC_MAP = {}      # real adv -> 演示账户N
NAME_MAP = {}     # real 昵称 -> 达人NN
SEQ = {"acc": 0, "nick": 0, "id": 0}


FAKE_ADV = {}     # real adv(int/str) -> 900000000000000N（和 demo_ops.json 对齐）


def fake_acc(adv):
    key = str(adv)
    if key not in ACC_MAP:
        SEQ["acc"] += 1
        ACC_MAP[key] = "演示账户%d" % SEQ["acc"]
        FAKE_ADV[key] = 9000000000000000 + SEQ["acc"]
    return ACC_MAP[key]


def adv_of(adv):
    fake_acc(adv)
    return FAKE_ADV[str(adv)]


def fake_nick(name):
    name = (name or "").strip()
    if not name:
        return ""
    if name not in NAME_MAP:
        SEQ["nick"] += 1
        NAME_MAP[name] = "达人%02d" % SEQ["nick"]
        NAME_MAP_real[name] = NAME_MAP[name]     # walk() 里字符串替换要用
    return NAME_MAP[name]


def fake_id(s):
    SEQ["id"] += 1
    return "9000000000%06d" % SEQ["id"]


def shift_dates(obj, delta):
    """把 YYYY-MM-DD 日期整体平移 delta 天（只动键名/字符串里的日期）"""
    if delta == 0:
        return obj
    def mv(m):
        d = datetime.date.fromisoformat(m.group(0))
        return (d + datetime.timedelta(days=delta)).isoformat()
    if isinstance(obj, str):
        return re.sub(r"\d{4}-\d{2}-\d{2}", mv, obj)
    if isinstance(obj, list):
        return [shift_dates(x, delta) for x in obj]
    if isinstance(obj, dict):
        return {shift_dates(k, delta) if isinstance(k, str) else k:
                shift_dates(v, delta) for k, v in obj.items()}
    return obj


def fix_str(v):
    """字符串脱敏：名字替换（长度降序防子串误伤）、长数字 ID→占位、去 emoji"""
    s = v
    merged = dict(NAME_MAP_real)
    merged.update({k: vv for k, vv in ACC_MAP_real.items() if k not in merged})
    for real in sorted(merged, key=len, reverse=True):
        s = s.replace(real, merged[real])
    def _id(m):
        return m.group(0) if m.group(0).startswith("20") else fake_id(m.group(0))
    s = re.sub(r"\d{13,}", _id, s)
    s = re.sub(r"[\U0001F000-\U0001FAFF☀-➿️]", "", s)
    return s


def walk(o):
    """递归变形：名字→假名、ID→占位、金额单数→缩放"""
    if isinstance(o, dict):
        out = {}
        for k, v in o.items():
            # 键也可能是真 adv / 真日期区间（day_by_adv 的键就是 adv）
            if isinstance(k, str) and re.fullmatch(r"\d{13,}", k):
                k = str(adv_of(k))
            if isinstance(v, bool):
                out[k] = v
            elif isinstance(v, int) and abs(v) >= 10 ** 12:
                out[k] = adv_of(v) if k == "adv" else int(fake_id(str(v)))
            elif isinstance(v, (int, float)):
                if k in MONEY:
                    out[k] = round(float(v) * K, 2)
                elif k in COUNTS:
                    out[k] = int(round(float(v) * K))
                else:
                    out[k] = v                      # roi/警戒线/小时等不动
            elif isinstance(v, str):
                out[k] = fix_str(v)
            else:
                out[k] = walk(v)
        return out
    if isinstance(o, list):
        return [walk(x) for x in o]
    if isinstance(o, str):
        return fix_str(o)          # errors 这类「字符串列表」的元素走这里
    return o


ACC_MAP_real = {}     # real 名 -> 演示账户N（字符串替换用）
NAME_MAP_real = {}    # real 昵称 -> 达人NN


STOPWORDS = {"直播全域投放", "全域推广", "乘方", "直播", "测试", "新素材", "返场",
             "转乘方", "乘方测试", "直播测试", "商品", "推广", "投放"}


def harvest_nicks(o):
    """从计划名（日期_昵称_后缀）里把昵称挖出来，进映射表"""
    if isinstance(o, str):
        for m in re.finditer(r"\d{4}-\d{2}-\d{2}_([^_]+)", o):
            tok = m.group(1).strip()
            if re.search(r"[\u4e00-\u9fff]", tok) and tok not in STOPWORDS and 1 < len(tok) <= 8:
                fake_nick(tok)
    elif isinstance(o, list):
        for x in o:
            harvest_nicks(x)
    elif isinstance(o, dict):
        for v in o.values():
            harvest_nicks(v)


def collect_names(board, live):
    """先扫一遍建立映射（保证 board/live 里同人同名）"""
    for a in (board.get("accounts") or []):
        real = a.get("short") or a.get("alias") or ""
        fake = fake_acc(a.get("adv"))
        if real:
            ACC_MAP_real[real] = fake
        if a.get("alias") and a.get("alias") != real:
            ACC_MAP_real[a["alias"]] = fake
    for p in (board.get("plans") or []):
        nm = p.get("aweme_name") or p.get("nick") or ""
        if nm:
            fake_nick(nm)
    for r in ((live or {}).get("rows") or []):
        if r.get("anchor_name"):
            fake_nick(r["anchor_name"])
        if r.get("acct"):
            ACC_MAP_real.setdefault(r["acct"], fake_acc(r.get("adv")))
    # 计划名里的昵称（日期_昵称_后缀）也挖出来
    harvest_nicks(board)
    harvest_nicks(live)


def main():
    bp = sys.argv[1] if len(sys.argv) > 1 else "/tmp/b2.json"
    lp = sys.argv[2] if len(sys.argv) > 2 else "/tmp/l.json"
    board = json.load(open(bp, encoding="utf-8"))
    live = json.load(open(lp, encoding="utf-8")) if os.path.exists(lp) else {"rows": []}

    # 日期平移：让最后一个日期 = 今天
    dates = [d.get("date") for d in (board.get("daily") or []) if d.get("date")]
    delta = 0
    if dates:
        last = datetime.date.fromisoformat(sorted(dates)[-1])
        delta = (datetime.date.today() - last).days
    board = shift_dates(board, delta)
    live = shift_dates(live, delta)

    # 只留 5 个账户（够演示）——优先留有直播行的，直播板块才不空
    accs = board.get("accounts") or []
    live_advs = {str(r.get("adv")) for r in ((live or {}).get("rows") or [])}
    accs = sorted(accs, key=lambda a: (str(a.get("adv")) not in live_advs))
    keep = {str(a.get("adv")) for a in accs[:5]}
    board["accounts"] = accs[:5]
    collect_names(board, live)
    board["plans"] = [p for p in (board.get("plans") or []) if str(p.get("adv")) in keep]
    for k in ("day_by_adv", "day_by_adv_sc"):
        if isinstance(board.get(k), dict):
            board[k] = {a: v for a, v in board[k].items() if a in keep}
    board["audits"] = [x for x in (board.get("audits") or []) if str(x.get("adv")) in keep]
    board["guards"] = [x for x in (board.get("guards") or []) if str(x.get("adv")) in keep]

    demo_board = walk(board)
    # 余额：换成干净的假值（main 是格式化字符串，单独给）
    for i, a in enumerate(demo_board.get("accounts") or []):
        a["bal"] = {"kind": "cash", "value": round((12600 - i * 2100) * 1.0, 2),
                    "main": "{:,}".format(12600 - i * 2100)}
    # 计划名里残留的「计划·真ID末6位」换成假的
    def _fix_plan_name(o):
        if isinstance(o, str):
            return re.sub(r"计划·\d{6}", lambda m: "计划·" + m.group(0)[-6:].replace(
                m.group(0)[3:], fake_id("x")[-6:]), o)
        if isinstance(o, list):
            return [_fix_plan_name(x) for x in o]
        if isinstance(o, dict):
            return {k: _fix_plan_name(v) for k, v in o.items()}
        return o
    demo_board = _fix_plan_name(demo_board)
    demo_board["errors"] = []      # 真实导出的报错（频控之类）别带进演示
    demo_board["errors"] = []      # 真实导出的报错（频控之类）别带进演示
    demo_board["day"] = datetime.date.today().isoformat()
    demo_board["export"] = {"last": None, "pending_days": 0}   # 演示不带真实导出台账

    live_rows = [r for r in (live.get("rows") or []) if str(r.get("adv")) in keep]
    demo_live = walk({"rows": live_rows, "errors": [], "range": live.get("range") or {}})

    # 商品维度：按演示账户造 10 行（字段和 /api/product 一致）
    prod_rows = []
    base = [(LONG_ID, 0), (3800000000000000001, 1), (LONG_ID, 1),
            (LONG_ID, 2), (LONG_ID, 2), (LONG_ID, 3),
            (LONG_ID, 3), (LONG_ID, 4), (LONG_ID, 4),
            (LONG_ID, 0)]
    for pid, ai in base:
        if ai >= len(demo_board.get("accounts") or []):
            continue
        a = demo_board["accounts"][ai]
        prod_rows.append({
            "product_id": "9000000000%06d" % (200001 + len(prod_rows)), "acct": a["short"], "adv": a["adv"],
            "cost": round(a.get("cost", 0) * 0.31, 2),
            "net_gmv": round(a.get("net_gmv", 0) * 0.31, 2),
            "net_orders": int((a.get("net_orders") or 0) * 0.31),
            "net_roi": a.get("net_roi") or 0, "days": {},
        })
    demo_prod = {"rows": prod_rows, "errors": [], "covered": len(demo_board.get("accounts") or [])}

    # 直播行：抖音号/uid 用占位（11 位的 show_id 正则截不到）
    for i, r in enumerate(demo_live.get("rows") or []):
        r["anchor_show"] = "dy%06d" % (100001 + i)
        r["anchor_uid"] = 9000000000001000 + i
        if not r.get("acct") and r.get("adv"):
            r["acct"] = ACC_MAP.get(str(r["adv"]), "演示账户1")

    for name, obj in (("demo_board.json", demo_board),
                      ("demo_live.json", demo_live),
                      ("demo_product.json", demo_prod)):
        fp = os.path.join(HERE, name)
        with open(fp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False)
        print("%s  %d bytes" % (name, os.path.getsize(fp)))
    print("账户映射:", ACC_MAP_real)
    print("达人映射:", NAME_MAP_real)
    print("日期平移:", delta, "天")


if __name__ == "__main__":
    main()
