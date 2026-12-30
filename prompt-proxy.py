#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
本地转发代理 —— 给「模型选型评测台」用
作用：1) 绕开浏览器跨域（CORS）限制；2) 把生成的图片取回来存成缩略图；3) Key 只留本机，不上公网。
用法：python3 prompt-proxy.py                （默认 http://127.0.0.1:8787）
      python3 prompt-proxy.py 8790           （换端口）
      python3 prompt-proxy.py --allow-any    （允许转发到任意 https 主机，给自定义供应商用）
零依赖，只用 Python 标准库。
"""

import base64
import json
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ARGS = [a for a in sys.argv[1:] if not a.startswith("--")]
FLAGS = [a for a in sys.argv[1:] if a.startswith("--")]
PORT = int(ARGS[0]) if ARGS else 8787
ALLOW_ANY = "--allow-any" in FLAGS

# 默认只允许转发到这几家，避免被当成任意网站的中转（SSRF）
ALLOW_HOSTS = {
    "ark.cn-beijing.volces.com",       # 火山方舟
    "dashscope.aliyuncs.com",          # 阿里云百炼
    "api.openai.com",                  # OpenAI 兼容兜底
    "api.deepseek.com",
    "open.bigmodel.cn",
    "api.moonshot.cn",
}
# 取图域名（各家结果图都放在自家对象存储里）
ALLOW_FETCH_SUFFIX = (".volces.com", ".aliyuncs.com", ".myqcloud.com", ".openai.com")
MAX_FETCH_BYTES = 12 * 1024 * 1024


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # 静音默认日志
        pass

    def _send(self, code, payload):
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self._cors()
        self.end_headers()
        self.wfile.write(raw)

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Max-Age", "86400")

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self._cors()
        self.end_headers()

    def do_GET(self):
        path = urllib.parse.urlparse(self.path)
        if path.path.rstrip("/") in ("/health", ""):
            self._send(200, {
                "ok": True, "service": "eval-bench-proxy", "port": PORT,
                "allow_any": ALLOW_ANY,
            })
            return
        if path.path.rstrip("/") == "/fetch":
            self._fetch(path)
            return
        self._send(404, {"ok": False, "error": "not found"})

    def _fetch(self, parsed):
        qs = urllib.parse.parse_qs(parsed.query)
        url = (qs.get("url") or [""])[0]
        host = (urllib.parse.urlparse(url).hostname or "").lower()
        if not url.startswith(("http://", "https://")) or not host:
            self._send(400, {"ok": False, "error": "bad url"})
            return
        if host in ("localhost", "127.0.0.1", "0.0.0.0", "169.254.169.254") or host.startswith("10."):
            self._send(403, {"ok": False, "error": "host blocked"})
            return
        if not (host in ALLOW_HOSTS or host.endswith(ALLOW_FETCH_SUFFIX) or ALLOW_ANY):
            self._send(403, {"ok": False, "error": "fetch host not allowed: %s" % host})
            return
        try:
            req = urllib.request.Request(url, method="GET", headers={"User-Agent": "eval-bench/1.0"})
            with urllib.request.urlopen(req, timeout=60) as resp:
                raw = resp.read(MAX_FETCH_BYTES)
                ctype = resp.headers.get("Content-Type", "image/png")
            self._send(200, {
                "ok": True,
                "contentType": ctype,
                "bytes": len(raw),
                "b64": base64.b64encode(raw).decode("ascii"),
            })
        except Exception as exc:
            self._send(200, {"ok": False, "error": str(exc)})

    def do_POST(self):
        if self.path.rstrip("/") != "/relay":
            self._send(404, {"ok": False, "error": "not found"})
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            url = payload["url"]
            method = (payload.get("method") or "POST").upper()
            headers = payload.get("headers") or {}
            body = payload.get("body")
            timeout = float(payload.get("timeout") or 240)
        except Exception as exc:
            self._send(400, {"ok": False, "error": "bad request: %s" % exc})
            return

        host = (urllib.parse.urlparse(url).hostname or "").lower()
        if not ALLOW_ANY and host not in ALLOW_HOSTS:
            self._send(403, {
                "ok": False,
                "error": "host not allowed: %s（自定义供应商请用 python3 prompt-proxy.py --allow-any 启动）" % host,
            })
            return

        data = None
        if body is not None and method != "GET":
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers.setdefault("Content-Type", "application/json")

        req = urllib.request.Request(url, data=data, method=method)
        for key, value in headers.items():
            req.add_header(key, value)

        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                text = resp.read().decode("utf-8", "replace")
                self._send(200, {"ok": True, "status": resp.status, "text": text})
        except urllib.error.HTTPError as exc:
            text = exc.read().decode("utf-8", "replace")
            self._send(200, {"ok": True, "status": exc.code, "text": text})
        except (socket.timeout, TimeoutError):
            self._send(200, {"ok": False, "status": 504, "error": "上游超时（%.0fs）" % timeout, "text": ""})
        except Exception as exc:
            self._send(200, {"ok": False, "status": 502, "error": str(exc), "text": ""})


if __name__ == "__main__":
    print("=" * 56)
    print("  模型选型评测台 · 本地转发代理已启动")
    print("  地址：http://127.0.0.1:%d" % PORT)
    print("  健康检查：http://127.0.0.1:%d/health" % PORT)
    print("  任意主机转发：%s" % ("已开启" if ALLOW_ANY else "关闭（自定义供应商需 --allow-any）"))
    print("  保持这个窗口开着，页面才能跑模型；Ctrl+C 关闭")
    print("=" * 56)
    try:
        ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
    except KeyboardInterrupt:
        print("\n已关闭。")
