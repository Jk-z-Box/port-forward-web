import http.client
import io
import json
import tempfile
import threading
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

import deploy
import web_auth
from portforwarder import web_server


class AccountTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.etc = Path(temp.name)
        self.path = self.etc/"web.account"
        self.login = dict(username="operator", password="local-test-password")
        with patch("sys.stdin", io.StringIO(self.login["password"]+"\n")):
            creds = deploy.setup_account(self.etc, Namespace(web_username="operator", web_password_stdin=True))
        web_auth.save(self.path, creds)
        self.assertNotIn(self.login["password"], self.path.read_text())
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        args = Namespace(account_file=self.path, host="127.0.0.1", port=0, secure_cookie=False)
        self.server = web_server(args)
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(self.server.shutdown)

    def req(self, path, body=None, cookie="", headers=None):
        c = http.client.HTTPConnection(*self.server.server_address, timeout=6)
        h = {"Cookie":cookie,"Content-Type":"application/json","X-PFW":"1"}
        h.update(headers or {})
        c.request("POST" if body is not None else "GET", path,
                  json.dumps(body) if body is not None else None, h)
        r = c.getresponse()
        data = r.read()
        self.assertIsNone(r.getheader("WWW-Authenticate"))
        c.close()
        return r.status, r.getheader("Set-Cookie", ""), data

    def session(self):
        status, cookie, _ = self.req("/api/login", self.login)
        self.assertEqual(status, 200)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        self.assertIn("Max-Age=28800", cookie)
        return cookie.split(";")[0]

    def test_logout_and_protection(self):
        self.assertIn(b'id="login"', self.req("/")[2])
        self.assertEqual(self.req("/api/state", headers={"Authorization":"Basic eA=="})[0],401)
        self.assertEqual(self.req("/api/login",self.login,headers={"X-PFW":""})[0],403)
        self.assertEqual(self.req("/api/login",dict(self.login,password="bad"))[0],401)
        cookie = self.session()
        self.assertIn(b'id="groups"', self.req("/",cookie=cookie)[2])
        self.assertEqual(self.req("/api/logout",{},cookie,{"Sec-Fetch-Site":"cross-site"})[0],403)
        self.assertIn("Max-Age=0",self.req("/api/logout",{},cookie)[1])
        self.assertEqual(self.req("/api/state",cookie=cookie)[0],401)
        self.assertIn("Secure",self.req("/api/login",self.login,headers={"Origin":"https://localhost"})[1])

    def test_web_change_revokes_every_session(self):
        first,second = self.session(),self.session()
        change = dict(username="renamed",password="new-local-test-password",current_password="bad")
        self.assertEqual(self.req("/api/account",change,first)[0],403)
        change["current_password"]=self.login["password"]
        self.assertEqual(self.req("/api/account",change,first)[0],200)
        for cookie in first,second:
            self.assertEqual(self.req("/api/state",cookie=cookie)[0],401)
        self.assertEqual(self.req("/api/login",self.login)[0],401)
        self.login=dict(username=change["username"],password=change["password"])
        self.session()

    def test_menu_reset_and_expiry(self):
        cookie = self.session()
        with patch("sys.stdin.isatty",return_value=True), patch("builtins.input",return_value="reset"), \
                patch("getpass.getpass",return_value=""), patch("deploy.os.chown"):
            deploy.change_account(self.etc)
        self.assertEqual(self.req("/api/state",cookie=cookie)[0],401)
        self.login["username"]="reset"
        with patch("web_auth.TTL",0):
            status, expired, _=self.req("/api/login",self.login)
        self.assertEqual(status,200)
        self.assertEqual(self.req("/api/state",cookie=expired.split(";")[0])[0],401)

    def test_prompt_and_mismatch(self):
        with patch("sys.stdin.isatty",return_value=True), patch("builtins.input",return_value="first"):
            with patch("getpass.getpass",side_effect=["first-password","mistake"]):
                with self.assertRaises(ValueError):
                    deploy.prompt_account()
            with patch("getpass.getpass",return_value="first-password"):
                self.assertEqual(deploy.prompt_account()["username"],"first")
