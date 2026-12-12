#!/usr/bin/env python3
import argparse
import asyncio
import web_auth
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

def web_server(args):
    sessions = web_auth.Sessions(Path(args.account_file))
    page = (ROOT / "index.html").read_bytes().replace(b"{{VERSION}}", VERSION.encode())
    login = (ROOT / "login.html").read_bytes().replace(b"{{VERSION}}", VERSION.encode())
    class Handler(BaseHTTPRequestHandler):
        timeout = 15

        def reply(self, code, content, mime="application/json", session=None):
            self.send_response(code)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            if session is not None:
                secure = args.secure_cookie or self.headers.get("Origin", "").startswith("https://")
                self.send_header("Set-Cookie", web_auth.cookie(session, secure))
            self.end_headers()
            self.wfile.write(content)

        def handle_api(self):
            key = web_auth.token(self.headers.get("Cookie", ""))
            username = sessions.current(key)
            if self.command == "GET" and self.path == "/":
                return self.reply(200, page if username else login, "text/html; charset=utf-8")
            health = self.command == "GET" and self.path == "/health"
            if not username and not health and not (self.path == "/api/login" and self.command == "POST"):
                return self.reply(401, b'{"error":"Login required"}')
            try:
                body = {}
                if self.command == "GET":
                    if self.path != "/api/state" and not health:
                        return self.reply(404,b"{}", "application/json")
                else:
                    # Browsers cannot set this header cross-origin without a CORS preflight.
                    if self.headers.get("X-PFW") != "1" or self.headers.get("Sec-Fetch-Site") == "cross-site":
                        return self.reply(403, b"{}")
                    if self.headers.get_content_type() != "application/json":
                        return self.reply(415,b"{}", "application/json")
                    if self.command == "DELETE" and not self.path.startswith("/api/groups/"):
                        return self.reply(404,b"{}", "application/json")
                    if self.command == "POST" and self.path not in ("/api/login","/api/logout","/api/account","/api/groups","/api/rules","/api/rules/toggle","/api/rules/delete","/api/rules/replace","/api/save"):
                        return self.reply(404,b"{}", "application/json")
                    n = int(self.headers.get("Content-Length","0"))
                    if not 0 <= n < LIMIT // 2:
                        return self.reply(413,b"{}", "application/json")
                    body = json.loads(self.rfile.read(n) or b"{}")
                    if not isinstance(body, dict):
                        return self.reply(400, b"{}")
                    if self.path == "/api/logout":
                        sessions.logout(key)
                        return self.reply(200, b"{}", session="")
                    if self.path in ("/api/login", "/api/account"):
                        code, value = sessions.authenticate(self.client_address[0], key, body, self.path == "/api/account")
                        if code != 200:
                            return self.reply(code, json.dumps({"error": value}).encode())
                        return self.reply(200, b"{}", session=value)
                with socket.socket(socket.AF_UNIX) as sock:
                    sock.settimeout(15)
                    sock.connect(args.control)
                    sock.sendall(json.dumps(["/api/state" if health else self.path,body]).encode() + b"\n")
                    with sock.makefile("rb") as stream:
                        result = json.loads(stream.readline())
                if health:
                    return self.reply(200 if "runtime" in result else 503, b'{"service":"pfw"}')
                if self.path == "/api/state":
                    result["username"] = username
                self.reply(409 if "error" in result else 200, json.dumps(result).encode())
            except ValueError as exc:
                self.reply(400, json.dumps({"error":str(exc)}).encode())
            except OSError:
                self.reply(503, b'{"error":"Service unavailable"}')
        do_GET = do_POST = do_DELETE = handle_api
    class Server(ThreadingHTTPServer):
        address_family = socket.AF_INET6 if ":" in args.host else socket.AF_INET
    return Server((args.host,args.port),Handler)

if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--version", action="version", version=VERSION)
    p.add_argument("--web", action="store_true")
    p.add_argument("--config", default="/etc/port-forward-web/config.json")
    p.add_argument("--control", default="/run/port-forward-web/control.sock")
    p.add_argument("--account-file", default="/etc/port-forward-web/web.account")
    p.add_argument("--secure-cookie", action="store_true", default=os.getenv("PFW_SECURE_COOKIE") == "1")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8080)
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO)
    if args.web:
        with web_server(args) as server:
            server.serve_forever()
    else:
        asyncio.run(engine(args))
