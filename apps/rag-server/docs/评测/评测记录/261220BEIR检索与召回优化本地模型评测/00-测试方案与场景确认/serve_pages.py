#!/usr/bin/env python3
# ruff: noqa: RUF001, RUF002, RUF003
"""本地报告页静态服务 + 评测 API 代理（供 monitor.html 创建/轮询真实本地 run；token 不暴露到页面）。"""
from __future__ import annotations

import argparse
import functools
import json
import sys
import urllib.parse
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx

API = "http://localhost:3101/api/internal/agent-eval"


def token() -> str:
    sys.path.insert(0, "/Users/jaytu/agent-server/apps/rag-server/src")
    from rag_server.settings import get_settings

    return get_settings().agent_internal_token


class Handler(SimpleHTTPRequestHandler):
    def log_message(self, fmt: str, *args: Any) -> None:  # quieter
        pass

    def _json(self, obj: Any, status: int = 200) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        if self.path != "/api/create":
            self._json({"error": "not found"}, 404)
            return
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            self._json({"error": "invalid json"}, 400)
            return
        try:
            h = {"X-Agent-Token": token(), "Content-Type": "application/json"}
            r = httpx.post(f"{API}/runs", headers=h, json=payload, timeout=60)
            self._json({"status": r.status_code, "data": r.json().get("data") if r.headers.get("content-type", "").startswith("application/json") else r.text[:1000]}, 200)
        except Exception as exc:
            self._json({"error": f"{type(exc).__name__}: {exc}"}, 500)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/runs":
            try:
                h = {"X-Agent-Token": token()}
                r = httpx.get(f"{API}/runs", headers=h, params={"limit": 100}, timeout=20)
                self._json(r.json(), r.status_code)
            except Exception as exc:
                self._json({"error": str(exc)}, 500)
            return
        if parsed.path.startswith("/api/run/"):
            rid = parsed.path.rsplit("/", 1)[-1]
            try:
                h = {"X-Agent-Token": token()}
                r = httpx.get(f"{API}/runs/{rid}", headers=h, timeout=60)
                data = r.json().get("data") or {}
                self._json({"status": r.status_code, "data": {"run": data.get("run")}}, 200)
            except Exception as exc:
                self._json({"error": str(exc)}, 500)
            return
        return super().do_GET()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pages", required=True)
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args()
    handler = functools.partial(Handler, directory=args.pages)
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), handler)
    print(f"serving {args.pages} on http://127.0.0.1:{args.port}", flush=True)
    srv.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
