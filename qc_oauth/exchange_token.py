#!/usr/bin/env python3
"""用回调拿到的 code 换 access_token，并列出可授权的广告主账户"""
import json, os, sys, time, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CFG = os.path.join(HERE, "app.json")          # {"app_id":..,"secret":..}
CODE = os.path.join(HERE, "auth_code.json")
TOKEN = os.path.join(HERE, "token.json")

BASE = "https://ad.oceanengine.com/open_api"


def post(path, payload):
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode())


def get(path, params):
    from urllib.parse import urlencode
    url = BASE + path + "?" + urlencode(params)
    with urllib.request.urlopen(url, timeout=30) as r:
        return json.loads(r.read().decode())


def load(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def main():
    cfg = load(CFG)
    rec = load(CODE)
    print("使用 code:", rec["code"][:24], "...")

    d = post("/oauth2/access_token/", {
        "app_id": cfg["app_id"],
        "secret": cfg["secret"],
        "grant_type": "auth_code",
        "auth_code": rec["code"],
    })
    print("换 token 返回 code =", d.get("code"), d.get("message"))
    if d.get("code") != 0:
        print(json.dumps(d, ensure_ascii=False, indent=2))
        sys.exit(1)

    data = d["data"]
    data["_obtained_at"] = int(time.time())
    data["_app_id"] = cfg["app_id"]
    with open(TOKEN, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print("access_token 已保存，有效期", data.get("expires_in"), "秒")
    print("refresh_token 有效期", data.get("refresh_token_expires_in"), "秒")

    ids = data.get("advertiser_ids") or []
    print("本次授权账户数:", len(ids))
    print(ids)


if __name__ == "__main__":
    main()
