"""Single administrator, salted credentials and revocable in-memory sessions."""
import hashlib
import hmac
import json
import secrets
import threading
import time
from http.cookies import CookieError, SimpleCookie

from state import atomic

TTL = 8 * 3600
COOKIE = "pfw_session"
ROUNDS = 600000


def account(username, password=None, previous=None):
    if not isinstance(username, str) or not username.strip().isprintable() or not 1 <= len(username.strip()) <= 64:
        raise ValueError("用户名需为 1 至 64 个可打印字符")
    if password is None and previous:
        return dict(previous, username=username.strip(), revision=secrets.token_hex(16))
    if not isinstance(password, str) or not 12 <= len(password) <= 256 or not password.strip():
        raise ValueError("密码需为 12 至 256 个字符，不能全为空格")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, ROUNDS)
    return dict(username=username.strip(), salt=salt.hex(), digest=digest.hex(),
                rounds=ROUNDS, revision=secrets.token_hex(16))


def save(path, record):
    atomic(path, json.dumps(record, ensure_ascii=False).encode())


def verify(record, password):
    if not isinstance(password, str) or len(password) > 256:
        return False
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(record["salt"]), record["rounds"])
    return hmac.compare_digest(record["digest"], digest.hex())


def token(header):
    try:
        jar = SimpleCookie(header)
        return jar[COOKIE].value if COOKIE in jar else ""
    except CookieError:
        return ""


def cookie(value, secure):
    flags = "; Path=/; HttpOnly; SameSite=Strict; Max-Age=" + str(TTL if value else 0)
    return COOKIE + "=" + value + flags + ("; Secure" if secure else "")


class Sessions:
    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.sessions = {}
        self.failures = {}
        self.record()

    def record(self):
        return json.loads(self.path.read_bytes())

    def current(self, key):
        with self.lock:
            record = self.record()
            if self.valid(key, record):
                return record["username"]
            return None

    def valid(self, key, record):
        expires, revision = self.sessions.get(key, (0, None))
        return expires > time.monotonic() and revision == record["revision"]

    def logout(self, key):
        with self.lock:
            self.sessions.pop(key, None)

    def authenticate(self, address, key, body, change=False):
        with self.lock:
            now = time.monotonic()
            record = self.record()
            if change and not self.valid(key, record):
                return 401, "请重新登录"
            self.failures = {ip: pair for ip, pair in self.failures.items() if pair[1] > now}
            count, until = self.failures.get(address, (0, now + 60))
            if count >= 8:
                return 429, "尝试次数过多，请稍后再试"
            field = "current_password" if change else "password"
            if not verify(record, body.get(field)) or (not change and body.get("username") != record["username"]):
                self.failures[address] = (count + 1, until)
                return (403, "当前密码不正确") if change else (401, "用户名或密码错误")
            self.failures.pop(address, None)
            if change:
                updated = account(body.get("username"), body.get("password") or None, record)
                save(self.path, updated)
                self.sessions.clear()
                return 200, ""
            self.sessions = {k: v for k, v in self.sessions.items() if v[0] > now}
            self.sessions.pop(key, None)
            if len(self.sessions) >= 32:
                self.sessions.pop(next(iter(self.sessions)))
            value = secrets.token_urlsafe(32)
            self.sessions[value] = (now + TTL, record["revision"])
            return 200, value
