"""
tests/test_frontend_http_auth.py
헤드리스 Chrome 에서 Eel 서버(하니스)에 대해 HTTP 인증 정책을 확인한다: 페이지 JS 가 세션 토큰을 받아 업로드를 통과시키고,
미디어 GET 에는 HttpOnly 쿠키가 자동으로 실린다. Chrome/Edge 가 없으면 건너뛴다.
"""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "scripts"))
import env_isolation
env_isolation.bootstrap()

import unittest

from frontend_harness import FrontendHarness, find_browser


@unittest.skipUnless(find_browser(), "Chrome/Edge 가 설치되어 있지 않다")
class TestFrontendHttpAuth(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._harness = FrontendHarness()
        cls.page = cls._harness.__enter__()
        cls.page.open()

    @classmethod
    def tearDownClass(cls):
        cls._harness.__exit__(None, None, None)

    def status(self, script):
        return self.page.evaluate(f"(async () => {{ const r = await {script}; return r.status; }})()")

    def test_helper_returns_the_backend_session_token(self):
        token = self.page.evaluate("getHttpSessionToken()")
        self.assertEqual(len(token), 32)
        self.assertEqual(self.page.evaluate("eel.get_session_token()()"), token)
        self.assertEqual(self.page.evaluate("eel.get_ocr_session_token()()"), token)

    def test_whisper_upload_requires_the_token_header(self):
        self.assertEqual(self.status("fetch('/api/whisper/upload', {method: 'POST'})"), 403)
        self.assertEqual(self.status("fetch('/api/whisper/upload', {method: 'POST', headers: {'X-UtilTools-Token': 'wrong'}})"), 403)
        self.assertEqual(self.status("getHttpSessionToken().then(t => fetch('/api/whisper/upload', {method: 'POST', headers: {'X-UtilTools-Token': t}}))"), 400)

    def test_whisper_js_sends_the_token_header(self):
        source = self.page.evaluate("fetch('/js/whisper.js').then(r => r.text())")
        self.assertIn("getHttpSessionToken()", source)
        self.assertIn("'X-UtilTools-Token': token", source)

    def test_media_requests_carry_the_http_only_cookie(self):
        self.assertNotIn("ut_sid", self.page.evaluate("document.cookie"))
        self.assertEqual(self.status("fetch('/api/ocr/thumb/999999')"), 404)
        self.assertEqual(self.status("fetch('/api/whisper/audio/999999')"), 404)
        self.assertEqual(self.page.evaluate("new Promise(res => { const i = new Image(); i.onerror = () => res('error'); i.onload = () => res('load'); i.src = '/api/ocr/thumb/999999?t=1'; })"), "error")
        log = self.page.network_requests()
        self.assertTrue(any("/api/ocr/thumb/999999?t=1" in url for url in log))

    def test_cookie_less_request_is_rejected_by_the_server(self):
        self.assertEqual(self.status("fetch('/api/ocr/thumb/999999', {credentials: 'omit'})"), 403)
        self.assertEqual(self.status("fetch('/api/whisper/audio/999999', {credentials: 'omit'})"), 403)


if __name__ == "__main__":
    unittest.main()
