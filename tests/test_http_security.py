"""tests/test_http_security.py: core/http_security.py 의 요청 검사와 세션 쿠키 플러그인 (실제 HTTP, 임시 서버)."""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "scripts"))
import env_isolation
env_isolation.bootstrap()

import http.client
import json
import os
import tempfile
import threading
import unittest
from wsgiref.simple_server import make_server

import bottle

from core import http_security as hs
from core.http_server import _QuietHandler, _ThreadedWSGIServer


def build_app():
    app = bottle.Bottle()
    app.install(hs.SessionCookiePlugin())

    def probe(**kw):
        ok, reason = hs.check_request(**kw)
        bottle.response.content_type = "application/json"
        return json.dumps({"ok": ok, "reason": reason})

    app.route("/probe")(lambda: probe())
    app.route("/probe-token", method=["GET", "POST"])(lambda: probe(require_token=True))
    app.route("/probe-cookie")(lambda: probe(require_cookie=True))
    app.route("/page.html")(lambda: "<html></html>")
    app.route("/")(lambda: "<html>root</html>")
    app.route("/api/data")(lambda: "{}")
    app.route("/api/data", method="POST")(lambda: "{}")

    @app.route("/static.html")
    def static_page():
        return bottle.static_file("static.html", root=app.config["root"])

    @app.route("/download.bin")
    def download():
        return bottle.static_file("download.bin", root=app.config["root"])
    return app


class ServerCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="httpsec-")
        with open(os.path.join(cls.tmp, "static.html"), "w", encoding="utf-8") as f:
            f.write("<html>static</html>")
        with open(os.path.join(cls.tmp, "download.bin"), "wb") as f:
            f.write(b"abc")
        cls.app = build_app()
        cls.app.config["root"] = cls.tmp
        cls.server = make_server("127.0.0.1", 0, cls.app, _ThreadedWSGIServer, _QuietHandler)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        hs.set_server_port(self.port)
        self.addCleanup(hs.set_server_port, None)

    def request(self, path, method="GET", headers=None, host=None, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            conn.putheader("Host", host if host is not None else f"127.0.0.1:{self.port}")
            for key, value in (headers or {}).items():
                conn.putheader(key, value)
            conn.putheader("Content-Length", str(len(body or b"")))
            conn.endheaders(body or b"")
            resp = conn.getresponse()
            data = resp.read()
            return resp.status, resp, data
        finally:
            conn.close()

    def probe(self, path="/probe", **kw):
        status, _, data = self.request(path, **kw)
        self.assertEqual(status, 200)
        return json.loads(data)


class TestParseHostHeader(unittest.TestCase):
    def test_parsing(self):
        cases = {
            "localhost:8000": ("localhost", 8000), "127.0.0.1:18760": ("127.0.0.1", 18760), "LOCALHOST": ("localhost", None),
            "[::1]:9000": ("[::1]", 9000), "[::1]": ("[::1]", None), "": ("", None), "host:abc": ("", None),
            "[::1": ("", None), "[::1]x": ("", None), "a:1:2": ("", None),
        }
        for value, expected in cases.items():
            self.assertEqual(hs.parse_host_header(value), expected, value)


class TestCheckRequest(ServerCase):
    def test_allows_loopback_hosts_with_the_server_port(self):
        for host in (f"127.0.0.1:{self.port}", f"localhost:{self.port}", f"[::1]:{self.port}", f"LOCALHOST:{self.port}"):
            self.assertEqual(self.probe(host=host), {"ok": True, "reason": ""}, host)

    def test_rejects_look_alike_and_foreign_hosts(self):
        for host in (f"localhost.evil.com:{self.port}", f"127.0.0.1.evil.com:{self.port}", f"evil.example:{self.port}", "evil.example", ""):
            self.assertEqual(self.probe(host=host)["reason"], "host_not_allowed", host)

    def test_port_must_match_when_server_port_is_known(self):
        self.assertEqual(self.probe(host=f"127.0.0.1:{self.port + 1}")["reason"], "port_mismatch")
        self.assertEqual(self.probe(host="127.0.0.1")["reason"], "port_mismatch")
        hs.set_server_port(None)
        self.assertTrue(self.probe(host="127.0.0.1:1234")["ok"])

    def test_sec_fetch_site_only_same_origin_or_none(self):
        for value, ok in (("same-origin", True), ("none", True), ("same-site", False), ("cross-site", False)):
            result = self.probe(headers={"Sec-Fetch-Site": value})
            self.assertEqual(result["ok"], ok, value)
            if not ok:
                self.assertEqual(result["reason"], "cross_site")

    def test_token_required_only_when_asked(self):
        self.assertTrue(self.probe("/probe")["ok"])
        self.assertEqual(self.probe("/probe-token")["reason"], "bad_token")
        self.assertEqual(self.probe("/probe-token", headers={hs.TOKEN_HEADER: "wrong"})["reason"], "bad_token")
        self.assertEqual(self.probe("/probe-token", headers={hs.TOKEN_HEADER: hs.SESSION_TOKEN[:-1]})["reason"], "bad_token")
        self.assertTrue(self.probe("/probe-token", headers={hs.TOKEN_HEADER: hs.SESSION_TOKEN})["ok"])

    def test_non_ascii_token_header_is_rejected_without_error(self):
        self.assertEqual(self.probe("/probe-token", headers={hs.TOKEN_HEADER: "é".encode("latin-1").decode("latin-1")})["reason"], "bad_token")

    def test_cookie_required_for_media_style_requests(self):
        self.assertEqual(self.probe("/probe-cookie")["reason"], "bad_cookie")
        self.assertEqual(self.probe("/probe-cookie", headers={"Cookie": f"{hs.SESSION_COOKIE_NAME}=nope"})["reason"], "bad_cookie")
        cookie = self.page_cookie()
        self.assertTrue(self.probe("/probe-cookie", headers={"Cookie": cookie})["ok"])

    def test_token_is_not_accepted_as_a_cookie_and_vice_versa(self):
        self.assertEqual(self.probe("/probe-cookie", headers={"Cookie": f"{hs.SESSION_COOKIE_NAME}={hs.SESSION_TOKEN}"})["reason"], "bad_cookie")
        self.assertEqual(self.probe("/probe-token", headers={hs.TOKEN_HEADER: self.page_cookie().split("=", 1)[1]})["reason"], "bad_token")

    def test_host_check_runs_before_token_and_cookie_checks(self):
        result = self.probe("/probe-token", host="evil.example", headers={hs.TOKEN_HEADER: hs.SESSION_TOKEN})
        self.assertEqual(result["reason"], "host_not_allowed")

    def page_cookie(self):
        _, resp, _ = self.request("/page.html")
        for value in resp.msg.get_all("Set-Cookie") or []:
            if value.startswith(hs.SESSION_COOKIE_NAME + "="):
                return value.split(";", 1)[0]
        self.fail("세션 쿠키가 없다")


class TestSessionCookiePlugin(ServerCase):
    def cookies(self, path, **kw):
        _, resp, _ = self.request(path, **kw)
        return resp.msg.get_all("Set-Cookie") or []

    def test_page_responses_get_an_httponly_strict_cookie(self):
        for path in ("/page.html", "/", "/static.html"):
            cookies = self.cookies(path)
            self.assertEqual(len(cookies), 1, path)
            attrs = cookies[0].lower()
            self.assertTrue(attrs.startswith(hs.SESSION_COOKIE_NAME + "="), path)
            self.assertIn("httponly", attrs)
            self.assertIn("samesite=strict", attrs)
            self.assertIn("path=/", attrs)

    def test_non_page_responses_get_no_cookie(self):
        for path in ("/api/data", "/download.bin", "/probe"):
            self.assertEqual(self.cookies(path), [], path)
        self.assertEqual(self.cookies("/api/data", method="POST"), [])

    def test_cookie_value_is_stable_within_the_process(self):
        self.assertEqual(self.cookies("/page.html"), self.cookies("/static.html"))

    def test_cookie_value_differs_from_the_js_readable_token(self):
        value = self.cookies("/page.html")[0].split(";", 1)[0].split("=", 1)[1]
        self.assertNotEqual(value, hs.SESSION_TOKEN)


if __name__ == "__main__":
    unittest.main()
