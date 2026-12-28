#!/usr/bin/env python3
"""飞书私聊发送（纯 HTTP，不依赖 lark-cli、不依赖任何第三方库）

用法：
  python3 notify.py              # 发送 monitor/msg_files.json 里列出的全部消息
  python3 notify.py --selftest   # 只验证 app_id/app_secret 能否换到 token
  python3 notify.py --dry        # 只打印内容，不真的发送

退出码：0 全部成功 / 2 有失败 / 1 配置或数据异常
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
SNAP_DIR = os.path.join(HERE, "monitor")
MSG_LIST = os.path.join(SNAP_DIR, "msg_files.json")
CFG = os.path.join(os.path.dirname(HERE), "config", "feishu.json")
BASE = "https://open.feishu.cn/open-apis"

# 消息清单超过这个秒数就认为不是本轮产物，拒绝发送，避免重复推旧数据
MAX_AGE = 900
# token 失效类错误码，命中后重换一次再试
TOKEN_ERR = (99991661, 99991663)


def post(url, payload, token=None):
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if token:
        headers["Authorization"] = "Bearer " + token
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers)
    try:
        return json.loads(urllib.request.urlopen(req, timeout=30).read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return {"code": -e.code, "msg": e.read().decode("utf-8", "ignore")[:300]}
    except Exception as e:
        return {"code": -1, "msg": str(e)[:300]}


def load_cfg():
    if not os.path.exists(CFG):
        sys.exit("缺少配置文件：%s（参考 config/feishu.json.example）" % CFG)
    with open(CFG, encoding="utf-8") as f:
        cfg = json.load(f)
    for k in ("app_id", "app_secret", "open_id"):
        v = (cfg.get(k) or "").strip()
        if not v or v.startswith("填"):
            sys.exit("配置项 %s 未填写：%s" % (k, CFG))
    return cfg


def tenant_token(cfg):
    r = post(BASE + "/auth/v3/tenant_access_token/internal",
             {"app_id": cfg["app_id"], "app_secret": cfg["app_secret"]})
    tok = r.get("tenant_access_token")
    if r.get("code") != 0 or not tok:
        raise RuntimeError("换 tenant_access_token 失败 code=%s msg=%s"
                           % (r.get("code"), r.get("msg")))
    return tok


def send_text(tok, open_id, text):
    return post(BASE + "/im/v1/messages?receive_id_type=open_id",
                {"receive_id": open_id,
                 "msg_type": "text",
                 "content": json.dumps({"text": text}, ensure_ascii=False)},
                token=tok)


def _main():
    args = set(sys.argv[1:])
    cfg = load_cfg()

    if "--selftest" in args:
        try:
            tok = tenant_token(cfg)
        except RuntimeError as e:
            print("✗ %s" % e, file=sys.stderr)
            print("  请检查 feishu.json 的 app_id / app_secret，"
                  "或到飞书开放平台确认应用已开启「以应用身份发消息」权限。", file=sys.stderr)
            return 1
        print("凭据可用：已换到 tenant_access_token（长度 %d），app_id=%s，open_id=%s"
              % (len(tok), cfg["app_id"], cfg["open_id"]))
        return 0

    if not os.path.exists(MSG_LIST):
        sys.exit("没有消息清单：%s（先跑 monitor_multi.py）" % MSG_LIST)

    age = time.time() - os.path.getmtime(MSG_LIST)
    if age > MAX_AGE:
        sys.exit("消息清单已过期 %.0f 秒（上限 %d），本轮可能被并发锁跳过，不发送旧数据"
                 % (age, MAX_AGE))

    with open(MSG_LIST, encoding="utf-8") as f:
        files = json.load(f)
    files = [p for p in files if os.path.exists(p)]
    if not files:
        sys.exit("消息清单里的文件都不存在：%s" % MSG_LIST)

    if "--dry" in args:
        for i, fp in enumerate(files, 1):
            with open(fp, encoding="utf-8") as f:
                print("[DRY %d] %s\n%s\n" % (i, os.path.basename(fp), f.read().strip()))
        return 0

    try:
        tok = tenant_token(cfg)
    except RuntimeError as e:
        print("✗ %s" % e, file=sys.stderr)
        return 1
    ok = fail = 0
    for i, fp in enumerate(files, 1):
        with open(fp, encoding="utf-8") as f:
            text = f.read().strip()
        if not text:
            print("[SKIP %d] %s 内容为空" % (i, os.path.basename(fp)))
            continue
        r = send_text(tok, cfg["open_id"], text)
        if r.get("code") == 0:
            ok += 1
            print("[OK %d] %s -> %s" % (i, os.path.basename(fp),
                                        (r.get("data") or {}).get("message_id", "")))
        elif r.get("code") in TOKEN_ERR:
            try:
                tok = tenant_token(cfg)
            except RuntimeError as e:
                fail += 1
                print("[FAIL %d] %s -> 重换 token 失败：%s" % (i, os.path.basename(fp), e))
                continue
            r2 = send_text(tok, cfg["open_id"], text)
            if r2.get("code") == 0:
                ok += 1
                print("[OK %d] %s -> 换 token 后重试成功" % (i, os.path.basename(fp)))
            else:
                fail += 1
                print("[FAIL %d] %s -> code=%s msg=%s"
                      % (i, os.path.basename(fp), r2.get("code"), r2.get("msg")))
        else:
            fail += 1
            print("[FAIL %d] %s -> code=%s msg=%s"
                  % (i, os.path.basename(fp), r.get("code"), r.get("msg")))
        time.sleep(1.5)

    print("pushed ok=%d fail=%d" % (ok, fail))
    return 0 if fail == 0 else 2


def main():
    try:
        return _main()
    except RuntimeError as e:
        print("✗ %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
