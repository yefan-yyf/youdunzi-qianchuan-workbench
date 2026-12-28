#!/usr/bin/env python3
"""千川 OAuth 回调接收器：本地监听 127.0.0.1:8765，把 code 落盘"""
import json, os, sys, time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse, parse_qs

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "auth_code.json")

PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>授权完成</title>
<style>body{font-family:-apple-system,"PingFang SC",sans-serif;display:flex;align-items:center;
justify-content:center;height:100vh;margin:0;background:#f5f6f8;color:#1f2329}
.box{background:#fff;padding:48px 56px;border-radius:16px;box-shadow:0 8px 32px rgba(0,0,0,.08);text-align:center}
h1{font-size:22px;margin:0 0 12px;color:#00a870}code{background:#f2f3f5;padding:4px 10px;border-radius:6px;
font-size:13px;word-break:break-all}p{color:#646a73;font-size:14px;line-height:1.7;margin:8px 0 0}</style></head>
<body><div class="box"><h1>✅ 授权成功</h1>
<p>授权码已保存到本机，可以关闭本页回到对话。</p>
<p><code>__CODE__</code></p></div></body></html>"""

ERR_PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>授权失败</title></head>
<body style="font-family:-apple-system,sans-serif;padding:60px"><h1>未收到授权码</h1>
<p>__MSG__</p></body></html>"""


class H(BaseHTTPRequestHandler):
    def _send(self, body, code=200):
        b = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        code = (q.get("code") or q.get("auth_code") or [""])[0]
        state = (q.get("state") or [""])[0]
        allp = {k: (v[0] if v else "") for k, v in q.items()}
        print(f"[{time.strftime('%H:%M:%S')}] {u.path} args={list(allp)} code={code[:20]}...", flush=True)

        if u.path.rstrip("/") not in ("/callback", ""):
            self._send(ERR_PAGE.replace("__MSG__", "路径不对，请用 /callback"))
            return
        if not code:
            self._send(ERR_PAGE.replace("__MSG__", "URL 里既没有 code 也没有 auth_code 参数。收到的参数：" + ", ".join(allp)))
            return

        rec = {"code": code, "state": state, "params": allp, "ts": int(time.time())}
        with open(OUT, "w", encoding="utf-8") as f:
            json.dump(rec, f, ensure_ascii=False, indent=2)
        print(f"  → 已写入 {OUT}", flush=True)
        self._send(PAGE.replace("__CODE__", code))

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
    print(f"回调接收器启动: http://127.0.0.1:{port}/callback", flush=True)
    HTTPServer(("127.0.0.1", port), H).serve_forever()
