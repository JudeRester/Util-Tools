"""
tests/test_http_server.py
core/http_server.py(webview2 모드 서버)와, 같은 라우트가 이 서버에서 OCR/Whisper 인증 정책대로 동작하는지 검증한다.
실제 HTTP 로 확인하고 저장소/DB 는 격리된 임시 경로만 쓴다. Eel 쪽 동일 정책은 scripts/test_rpc_seam_functional.py 가 검증한다.
"""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "scripts"))
import env_isolation
env_isolation.bootstrap()

import http.client
import json
import os
import shutil
import socket
import tempfile
import unittest

from core import http_security as hs
from core import http_server as hsrv
from core.http_server import HttpServer, PortUnavailableError
import services.ocr_service as ocr_service  # noqa: F401  (라우트 등록)
import services.whisper_service as whisper_service  # noqa: F401
import services.system_service as system_service

PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360f8cfc0f01f0005000201a5f645400000000049454e44ae426082")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def make_wav(frames=8000):
    import struct
    data = b"\x00\x00" * frames
    return (b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, 8000, 16000, 2, 16)
            + b"data" + struct.pack("<I", len(data)) + data)


class TempDirCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="httpsrv-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.web = os.path.join(self.tmp, "web")
        os.makedirs(os.path.join(self.web, "js"))
        with open(os.path.join(self.web, "index.html"), "w", encoding="utf-8") as f:
            f.write("<html>index</html>")
        with open(os.path.join(self.web, "js", "app.js"), "w", encoding="utf-8") as f:
            f.write("var a = 1;")
        with open(os.path.join(self.tmp, "secret.txt"), "w", encoding="utf-8") as f:
            f.write("outside web dir")
        self.settings = os.path.join(self.tmp, "app_settings.json")

    def server(self, **kw):
        kw.setdefault("port_start", free_port())
        kw.setdefault("port_span", 1)
        srv = HttpServer(web_dir=self.web, settings_path=self.settings, **kw)
        self.addCleanup(srv.stop)
        return srv


def fetch(port, path, method="GET", headers=None, body=None, host=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        h = {"Host": host if host is not None else f"127.0.0.1:{port}"}
        h.update(headers or {})
        conn.request(method, path, body=body, headers=h)
        resp = conn.getresponse()
        return resp.status, resp, resp.read()
    finally:
        conn.close()


class TestPortSelection(TempDirCase):
    def test_candidate_order_and_dedupe(self):
        self.assertEqual(list(hsrv.port_candidates(18762, 18760, 4)), [18762, 18760, 18761, 18763, 0])
        self.assertEqual(list(hsrv.port_candidates(None, 18760, 2)), [18760, 18761, 0])
        self.assertEqual(list(hsrv.port_candidates(18760, 18760, 2)), [18760, 18761, 0])

    def test_default_band_avoids_common_dev_ports(self):
        self.assertGreaterEqual(hsrv.DEFAULT_PORT_START, 18000)
        for common in (3000, 5000, 5173, 8000, 8080, 8888):
            self.assertNotIn(common, range(hsrv.DEFAULT_PORT_START, hsrv.DEFAULT_PORT_START + hsrv.DEFAULT_PORT_SPAN))

    def test_read_and_save_port(self):
        self.assertIsNone(hsrv.read_saved_port(self.settings))
        with open(self.settings, "w", encoding="utf-8") as f:
            json.dump({"theme": "dark", "modules": {"ocr": False}}, f)
        self.assertTrue(hsrv.save_port(18765, self.settings))
        with open(self.settings, encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(data, {"theme": "dark", "modules": {"ocr": False}, "http_port": 18765})
        self.assertEqual(hsrv.read_saved_port(self.settings), 18765)
        self.assertFalse(os.path.exists(self.settings + ".tmp"))

    def test_invalid_saved_values_are_ignored(self):
        for value in (80, 70000, "18760", True, None, 1.5):
            with open(self.settings, "w", encoding="utf-8") as f:
                json.dump({"http_port": value}, f)
            self.assertIsNone(hsrv.read_saved_port(self.settings), repr(value))

    def test_corrupt_settings_file_is_never_overwritten(self):
        with open(self.settings, "w", encoding="utf-8") as f:
            f.write("{ not json")
        self.assertFalse(hsrv.save_port(18765, self.settings))
        with open(self.settings, encoding="utf-8") as f:
            self.assertEqual(f.read(), "{ not json")
        with open(self.settings, "w", encoding="utf-8") as f:
            f.write("[1, 2]")
        self.assertFalse(hsrv.save_port(18765, self.settings))

    def test_save_creates_the_file_when_missing(self):
        self.assertTrue(hsrv.save_port(18770, self.settings))
        self.assertEqual(hsrv.read_saved_port(self.settings), 18770)

    def test_saved_port_is_preferred_then_range_then_os_assigned(self):
        a, b = free_port(), free_port()
        hsrv.save_port(b, self.settings)
        first = self.server(port_start=a, port_span=1)
        self.assertEqual(first.start(), b)

        # 저장된 포트(b)가 사용 중이면 대역(a)을 쓴다
        second = self.server(port_start=a, port_span=1)
        self.assertEqual(second.start(), a)

        # 둘 다 사용 중이면 OS 가 지정한 포트
        third = self.server(port_start=a, port_span=1)
        port = third.start()
        self.assertNotIn(port, (a, b))
        self.assertGreater(port, 1023)

    def test_port_is_saved_and_reused_after_restart(self):
        start = free_port()
        first = self.server(port_start=start, port_span=1)
        self.assertEqual(first.start(), start)
        first.stop()
        self.assertEqual(hsrv.read_saved_port(self.settings), start)
        again = self.server(port_start=start + 7, port_span=1)   # 대역이 달라도 저장된 포트를 먼저 쓴다
        self.assertEqual(again.start(), start)

    def test_second_instance_cannot_steal_a_bound_port(self):
        start = free_port()
        first = self.server(port_start=start, port_span=1)
        first.start()
        with self.assertRaises(OSError):
            import wsgiref.simple_server as ws
            ws.make_server("127.0.0.1", start, lambda e, s: [], hsrv._ThreadedWSGIServer, hsrv._QuietHandler)

    def test_all_candidates_failing_raises(self):
        srv = self.server()
        original = hsrv.make_server

        def failing(*args, **kwargs):
            raise OSError("busy")
        hsrv.make_server = failing
        try:
            with self.assertRaises(PortUnavailableError):
                srv.start()
        finally:
            hsrv.make_server = original


class TestStaticServing(TempDirCase):
    def setUp(self):
        super().setUp()
        self.srv = self.server()
        self.port = self.srv.start()

    def test_serves_index_and_assets_with_cache_headers(self):
        status, resp, body = fetch(self.port, "/")
        self.assertEqual((status, body), (200, b"<html>index</html>"))
        self.assertEqual(resp.getheader("Cache-Control"), "no-cache")
        self.assertEqual(resp.getheader("X-Content-Type-Options"), "nosniff")
        status, resp, body = fetch(self.port, "/js/app.js")
        self.assertEqual((status, body), (200, b"var a = 1;"))
        self.assertEqual(resp.getheader("Cache-Control"), "no-cache")

    def test_missing_file_is_404(self):
        self.assertEqual(fetch(self.port, "/nothing.html")[0], 404)

    def test_path_traversal_is_blocked(self):
        for path in ("/../secret.txt", "/..%2fsecret.txt", "/%2e%2e/secret.txt", "/js/../../secret.txt", "/..%5csecret.txt"):
            status, _, body = fetch(self.port, path)
            self.assertIn(status, (403, 404), path)
            self.assertNotIn(b"outside web dir", body, path)

    def test_eel_js_is_404_until_the_bridge_exists_then_serves_it(self):
        self.assertEqual(fetch(self.port, "/eel.js")[0], 404)
        with open(os.path.join(self.web, "js", hsrv.BRIDGE_FILENAME), "w", encoding="utf-8") as f:
            f.write("window.eel = {};")
        status, resp, body = fetch(self.port, "/eel.js")
        self.assertEqual(status, 200)
        self.assertIn("javascript", resp.getheader("Content-Type"))
        prefix, _, rest = body.partition(b";\n")
        self.assertEqual(rest, b"window.eel = {};")
        self.assertTrue(prefix.startswith(b"window.__UT_RPC_NAMES="))
        names = json.loads(prefix[len(b"window.__UT_RPC_NAMES="):])
        self.assertIn("get_session_token", names)
        self.assertEqual(names, sorted(names))

    def test_page_responses_carry_the_session_cookie_but_assets_do_not(self):
        for path in ("/", "/index.html"):
            cookies = fetch(self.port, path)[1].msg.get_all("Set-Cookie") or []
            self.assertEqual(len(cookies), 1, path)
            self.assertIn("HttpOnly", cookies[0])
            self.assertIn("SameSite=strict", cookies[0])
        self.assertEqual(fetch(self.port, "/js/app.js")[1].msg.get_all("Set-Cookie"), None)

    def test_foreign_host_and_wrong_port_are_rejected_for_every_path(self):
        for path in ("/", "/index.html", "/js/app.js", "/eel.js", "/nothing"):
            self.assertEqual(fetch(self.port, path, host="evil.example")[0], 403, path)
            self.assertEqual(fetch(self.port, path, host=f"127.0.0.1:{self.port + 1}")[0], 403, path)
            self.assertEqual(fetch(self.port, path, host=f"localhost.evil.com:{self.port}")[0], 403, path)
        self.assertEqual(fetch(self.port, "/", host=f"localhost:{self.port}")[0], 200)

    def test_cross_site_fetch_metadata_is_rejected(self):
        self.assertEqual(fetch(self.port, "/", headers={"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(fetch(self.port, "/", headers={"Sec-Fetch-Site": "same-origin"})[0], 200)

    def test_stop_releases_the_port_and_clears_the_security_port(self):
        self.assertEqual(hs.get_server_port(), self.port)
        self.srv.stop()
        self.assertIsNone(hs.get_server_port())
        with socket.socket() as s:
            s.bind(("127.0.0.1", self.port))

    def test_start_is_idempotent_and_url_helper(self):
        self.assertEqual(self.srv.start(), self.port)
        self.assertEqual(self.srv.url("widget.html"), f"http://127.0.0.1:{self.port}/widget.html")
        self.assertEqual(self.srv.url("/index.html"), f"http://127.0.0.1:{self.port}/index.html")

    def test_concurrent_requests_run_in_parallel(self):
        import threading
        import time
        from core import rpc

        @rpc.http_route("/api/_test_slow/<n:int>")
        def slow(n):
            time.sleep(0.5)
            return "ok"
        self.addCleanup(lambda: rpc._http_routes[:] and [rpc._http_routes.remove(r) for r in list(rpc._http_routes) if r["path"].startswith("/api/_test_slow")])
        srv = self.server()
        port = srv.start()
        results = []
        t = time.time()
        threads = [threading.Thread(target=lambda i=i: results.append(fetch(port, f"/api/_test_slow/{i}")[0])) for i in range(6)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        self.assertEqual(results, [200] * 6)
        self.assertLess(time.time() - t, 2.0)


class TestRegisteredRoutesReplay(TempDirCase):
    def test_routes_and_plugins_registered_through_rpc_are_served(self):
        from core import rpc
        saved_routes = list(rpc._http_routes)
        try:
            @rpc.http_route("/api/_test_echo", method=["GET", "POST"])
            def echo():
                return "echo"
            srv = self.server()
            port = srv.start()
            self.assertEqual(fetch(port, "/api/_test_echo")[2], b"echo")
            self.assertEqual(fetch(port, "/api/_test_echo", method="POST", body=b"x")[2], b"echo")
            self.assertEqual(fetch(port, "/api/_test_echo", method="DELETE")[0], 405)
        finally:
            rpc._http_routes[:] = saved_routes

    def test_session_cookie_plugin_is_registered_by_importing_http_security(self):
        from core import rpc
        self.assertTrue(any(isinstance(p, hs.SessionCookiePlugin) for p in rpc.http_registrations()["plugins"]))


class TestServiceRoutesOnThisServer(TempDirCase):
    """OCR/Whisper 라우트의 인증 정책: 미디어 GET=쿠키, 업로드/삭제=토큰."""

    def setUp(self):
        super().setUp()
        self.srv = self.server()
        self.port = self.srv.start()
        _, resp, _ = fetch(self.port, "/index.html")
        self.cookie = (resp.msg.get_all("Set-Cookie") or [""])[0].split(";", 1)[0]
        self.assertTrue(self.cookie.startswith("ut_sid="))
        self.token = {hs.TOKEN_HEADER: hs.SESSION_TOKEN}

    def test_session_token_rpc_returns_the_shared_token(self):
        self.assertEqual(system_service.get_session_token(), hs.SESSION_TOKEN)
        self.assertEqual(ocr_service.get_ocr_session_token(), hs.SESSION_TOKEN)

    # -- OCR ---------------------------------------------------------------
    def test_ocr_thumbnail_needs_the_cookie(self):
        os.makedirs(ocr_service.OCR_THUMBS_DIR, exist_ok=True)
        thumb = os.path.join(ocr_service.OCR_THUMBS_DIR, "thumb_424242.jpg")
        with open(thumb, "wb") as f:
            f.write(b"\xff\xd8\xff\xd9")
        self.addCleanup(lambda: os.path.exists(thumb) and os.remove(thumb))
        self.assertEqual(fetch(self.port, "/api/ocr/thumb/424242")[0], 403)
        self.assertEqual(fetch(self.port, "/api/ocr/thumb/424242", headers={"Cookie": "ut_sid=wrong"})[0], 403)
        self.assertEqual(fetch(self.port, "/api/ocr/thumb/424242", headers={"Cookie": self.cookie})[0], 200)
        self.assertEqual(fetch(self.port, "/api/ocr/thumb/999999", headers={"Cookie": self.cookie})[0], 404)
        self.assertEqual(fetch(self.port, "/api/ocr/thumb/424242", headers={"Cookie": self.cookie, "Sec-Fetch-Site": "cross-site"})[0], 403)

    def test_ocr_preview_needs_the_cookie_and_token_alone_is_not_enough(self):
        src = ocr_service._source_registry.register_blob(PNG, filename="a.png")
        path = f"/api/ocr/source/{src.source_id}/preview"
        self.assertEqual(fetch(self.port, path)[0], 403)
        self.assertEqual(fetch(self.port, path, headers=self.token)[0], 403)
        status, resp, body = fetch(self.port, path, headers={"Cookie": self.cookie})
        self.assertEqual(status, 200)
        self.assertTrue(resp.getheader("Content-Type", "").startswith("image/"))
        self.assertGreater(len(body), 0)

    def test_ocr_upload_and_delete_need_the_token_and_cookie_alone_is_not_enough(self):
        self.assertEqual(fetch(self.port, "/api/ocr/source", "POST", body=PNG)[0], 403)
        self.assertEqual(fetch(self.port, "/api/ocr/source", "POST", {"Cookie": self.cookie}, PNG)[0], 403)
        self.assertEqual(fetch(self.port, "/api/ocr/source", "POST", {hs.TOKEN_HEADER: "wrong"}, PNG)[0], 403)
        self.assertEqual(fetch(self.port, "/api/ocr/source", "POST", {**self.token, "Sec-Fetch-Site": "cross-site"}, PNG)[0], 403)
        src = ocr_service._source_registry.register_blob(PNG, filename="b.png")
        path = f"/api/ocr/source/{src.source_id}"
        self.assertEqual(fetch(self.port, path, "DELETE")[0], 403)
        self.assertEqual(fetch(self.port, path, "DELETE", {"Cookie": self.cookie})[0], 403)
        self.assertIsNotNone(ocr_service._source_registry.get(src.source_id))
        self.assertEqual(fetch(self.port, path, "DELETE", self.token)[0], 200)
        self.assertIsNone(ocr_service._source_registry.get(src.source_id))

    def test_ocr_preflight_is_answered_without_credentials(self):
        self.assertEqual(fetch(self.port, "/api/ocr/source", "OPTIONS")[0], 200)

    # -- Whisper -----------------------------------------------------------
    def test_whisper_upload_needs_the_token(self):
        self.assertEqual(fetch(self.port, "/api/whisper/upload", "POST")[0], 403)
        self.assertEqual(fetch(self.port, "/api/whisper/upload", "POST", {"Cookie": self.cookie})[0], 403)
        self.assertEqual(fetch(self.port, "/api/whisper/upload", "POST", {hs.TOKEN_HEADER: "wrong"})[0], 403)
        self.assertEqual(fetch(self.port, "/api/whisper/upload", "POST", {**self.token, "Sec-Fetch-Site": "cross-site"})[0], 403)
        # 인증 통과 후에는 파일이 없다는 400
        self.assertEqual(fetch(self.port, "/api/whisper/upload", "POST", self.token)[0], 400)
        self.assertEqual(fetch(self.port, "/api/whisper/upload", "OPTIONS")[0], 200)

    def test_whisper_audio_needs_the_cookie_and_supports_range(self):
        from services.db_service import get_db_connection
        wav_path = os.path.join(self.tmp, "sample.wav")
        wav = make_wav()
        with open(wav_path, "wb") as f:
            f.write(wav)
        conn = get_db_connection()
        try:
            cur = conn.execute("INSERT INTO audio_files (file_path, filename, file_size) VALUES (?, ?, ?)", (wav_path, "sample.wav", len(wav)))
            conn.commit()
            audio_id = cur.lastrowid
        finally:
            conn.close()
        path = f"/api/whisper/audio/{audio_id}"
        self.assertEqual(fetch(self.port, path)[0], 403)
        self.assertEqual(fetch(self.port, path, headers=self.token)[0], 403)
        status, resp, body = fetch(self.port, path, headers={"Cookie": self.cookie})
        self.assertEqual((status, len(body)), (200, len(wav)))
        status, resp, body = fetch(self.port, path, headers={"Cookie": self.cookie, "Range": "bytes=0-99"})
        self.assertEqual((status, len(body)), (206, 100))
        self.assertEqual(fetch(self.port, "/api/whisper/audio/987654", headers={"Cookie": self.cookie})[0], 404)


if __name__ == "__main__":
    unittest.main()
