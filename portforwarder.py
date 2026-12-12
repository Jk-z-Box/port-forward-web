#!/usr/bin/env python3
import argparse
import asyncio
import base64
import hmac
import json
import logging
import os
import signal
import socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from state import State

ROOT = Path(__file__).resolve().parent
VERSION = (ROOT / "VERSION").read_text().strip()
LIMIT = 262144

async def engine(args):
    state = State(args.config)
    await state.restore()
    lock = asyncio.Lock()
    async def request(reader, writer):
        try:
            line = await asyncio.wait_for(reader.readline(), 10)
            route, body = json.loads(line)
            async with lock:
                if route == "/api/state":
                    result = state.state()
                else:
                    await state.change(route, body)
                    result = {"ok": True}
        except Exception as exc:
            result = {"error": str(exc)}
        try:
            writer.write(json.dumps(result).encode() + b"\n")
            await writer.drain()
        finally:
            writer.close()
    os.umask(0o077)
    if os.path.lexists(args.control):
        os.unlink(args.control)
    server = await asyncio.start_unix_server(request, args.control, limit=LIMIT)
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    async with server:
        await stop.wait()
    for listener in state.active.values():
        listener.close()

def web(args):
    secret = Path(args.password_file).read_text().strip()
    if len(secret) < 16:
        raise ValueError("Web password file is missing or too short")
    auth = "Basic " + base64.b64encode(("admin:" + secret).encode()).decode()
    page = (ROOT / "index.html").read_bytes().replace(b"{{VERSION}}", VERSION.encode())
    class Handler(BaseHTTPRequestHandler):
        def reply(self, code, content, mime):
            self.send_response(code)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            if code == 401:
                self.send_header("WWW-Authenticate", 'Basic realm="PFW"')
            self.end_headers()
            self.wfile.write(content)

        def handle_api(self):
            if not hmac.compare_digest(self.headers.get("Authorization","").encode(), auth.encode()):
                return self.reply(401, b"Authentication required", "text/plain")
            if self.command == "GET" and self.path == "/":
                return self.reply(200, page, "text/html; charset=utf-8")
            try:
                body = {}
                if self.command == "GET":
                    if self.path != "/api/state":
                        return self.reply(404,b"{}", "application/json")
                else:
                    if self.headers.get_content_type() != "application/json":
                        return self.reply(415,b"{}", "application/json")
                    if self.command == "DELETE" and not self.path.startswith("/api/groups/"):
                        return self.reply(404,b"{}", "application/json")
                    if self.command == "POST" and self.path not in ("/api/groups","/api/rules","/api/rules/toggle","/api/rules/delete","/api/rules/replace","/api/save"):
                        return self.reply(404,b"{}", "application/json")
                    n = int(self.headers.get("Content-Length","0"))
                    if not 0 <= n < LIMIT // 2:
                        return self.reply(413,b"{}", "application/json")
                    body = json.loads(self.rfile.read(n) or b"{}")
                with socket.socket(socket.AF_UNIX) as sock:
                    sock.settimeout(15)
                    sock.connect(args.control)
                    sock.sendall(json.dumps([self.path,body]).encode() + b"\n")
                    with sock.makefile("rb") as stream:
                        result = json.loads(stream.readline())
                self.reply(409 if "error" in result else 200, json.dumps(result).encode(),"application/json")
            except (OSError, ValueError) as exc:
                self.reply(503, json.dumps({"error":str(exc)}).encode(), "application/json")
        do_GET = do_POST = do_DELETE = handle_api
    class Server(ThreadingHTTPServer):
        address_family = socket.AF_INET6 if ":" in args.host else socket.AF_INET
    with Server((args.host,args.port),Handler) as server:
        server.serve_forever()

if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--version", action="version", version=VERSION)
    p.add_argument("--web", action="store_true")
    p.add_argument("--config", default="/etc/port-forward-web/config.json")
    p.add_argument("--control", default="/run/port-forward-web/control.sock")
    p.add_argument("--password-file", default="/etc/port-forward-web/web.password")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8080)
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO)
    if args.web:
        web(args)
    else:
        asyncio.run(engine(args))
