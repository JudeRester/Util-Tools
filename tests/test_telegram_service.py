"""tests/test_telegram_service.py: services/telegram_service.py 계약 동작(격리 APP_DIR).

실제 VM 릴레이 없이, 로컬 목(mock) HTTP 서버를 띄워 다음을 확인한다.
- 설정 저장/조회(토큰은 공개 설정에서 빠지고 token_set 로만 노출)
- 모든 요청에 Authorization: Bearer <token> 헤더가 붙는다
- 에러 응답(JSON error/message, flood_wait 의 retry_after)이 그대로 전달된다
- 각 RPC 가 계약대로 메서드/경로/본문을 보낸다
WebSocket 수신 루프는 이 테스트 범위 밖(설정 변경 시 재시작만 호출된다).
"""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "scripts"))
import env_isolation
env_isolation.bootstrap()

import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

import core.paths as paths
from services import telegram_service as tg


# 목 릴레이가 다음 요청에 돌려줄 응답과, 받은 요청 기록
# raw 가 있으면 JSON 대신 {status, headers, body(bytes), declared_length?} 로 그대로 응답한다(/api/media 용).
_mock = {"status": 200, "body": {"ok": True}, "requests": [], "raw": None}


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _record_and_reply(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8") if length else ""
        _mock["requests"].append({
            "method": self.command,
            "path": self.path,
            "auth": self.headers.get("Authorization"),
            "body": json.loads(raw) if raw else None,
        })
        if _mock["raw"] is not None:
            spec = _mock["raw"]
            body = spec.get("body", b"")
            self.send_response(spec.get("status", 200))
            for key, value in spec.get("headers", {}).items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(spec.get("declared_length", len(body))))
            self.end_headers()
            self.wfile.write(body)
            return
        payload = json.dumps(_mock["body"]).encode("utf-8")
        self.send_response(_mock["status"])
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    do_GET = _record_and_reply
    do_POST = _record_and_reply


class _RelayBase(unittest.TestCase):
    """목 릴레이 서버와 격리된 설정을 준비한다."""

    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), _Handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.thread.join(3)

    def setUp(self):
        _mock["status"] = 200
        _mock["body"] = {"ok": True}
        _mock["raw"] = None
        _mock["requests"].clear()
        if os.path.exists(paths.TELEGRAM_CONFIG_PATH):
            os.remove(paths.TELEGRAM_CONFIG_PATH)
        self.addCleanup(lambda: os.path.exists(paths.TELEGRAM_CONFIG_PATH) and os.remove(paths.TELEGRAM_CONFIG_PATH))
        # WS 재시작이 실제 스레드를 띄우지 않도록 막는다(설정 저장 경로에서 호출됨)
        self._orig_restart = tg._restart_ws
        tg._restart_ws = lambda: None
        self.addCleanup(lambda: setattr(tg, "_restart_ws", self._orig_restart))
        # 목 서버를 가리키도록 설정 저장
        self.base = f"http://127.0.0.1:{self.port}"
        tg.telegram_save_config(self.base, f"ws://127.0.0.1:{self.port}/ws", "secret-token")
        _mock["requests"].clear()


class TelegramServiceTest(_RelayBase):
    # ---- 설정 ----------------------------------------------------------
    def test_public_config_hides_token(self):
        res = tg.telegram_get_config()
        self.assertTrue(res["ok"])
        self.assertEqual(res["config"]["relay_url"], self.base)
        self.assertTrue(res["config"]["token_set"])
        self.assertNotIn("token", res["config"])

    def test_empty_token_keeps_existing(self):
        # token=None 이면 기존 토큰 유지
        tg.telegram_save_config(self.base, f"ws://127.0.0.1:{self.port}/ws", None)
        with open(paths.TELEGRAM_CONFIG_PATH, encoding="utf-8") as f:
            saved = json.load(f)
        self.assertEqual(saved["token"], "secret-token")

    # ---- 인증 헤더 -----------------------------------------------------
    def test_all_requests_carry_bearer_token(self):
        tg.telegram_status()
        tg.telegram_dialogs()
        tg.telegram_send("111", "hi")
        for req in _mock["requests"]:
            self.assertEqual(req["auth"], "Bearer secret-token")

    # ---- 각 엔드포인트 계약 --------------------------------------------
    def test_status_calls_get_api_status(self):
        _mock["body"] = {"ok": True, "logged_in": True, "connected": True,
                         "me": {"id": "9", "username": "bot", "first_name": "B"}}
        res = tg.telegram_status()
        self.assertTrue(res["logged_in"])
        self.assertEqual(_mock["requests"][0]["method"], "GET")
        self.assertEqual(_mock["requests"][0]["path"], "/api/status")

    def test_login_start_posts_phone(self):
        _mock["body"] = {"ok": True, "phone_code_hash": "abc"}
        res = tg.telegram_login_start("+8210")
        self.assertEqual(res["phone_code_hash"], "abc")
        self.assertEqual(_mock["requests"][0]["method"], "POST")
        self.assertEqual(_mock["requests"][0]["path"], "/api/login/start")
        self.assertEqual(_mock["requests"][0]["body"], {"phone": "+8210"})

    def test_login_confirm_with_code_only(self):
        _mock["body"] = {"ok": True, "logged_in": True, "me": {"id": "9"}}
        tg.telegram_login_confirm("+8210", "123", None)
        body = _mock["requests"][0]["body"]
        self.assertEqual(body, {"phone": "+8210", "code": "123"})

    def test_login_confirm_password_step_omits_code(self):
        _mock["body"] = {"ok": True, "logged_in": True, "me": {"id": "9"}}
        tg.telegram_login_confirm("+8210", None, "pw")
        body = _mock["requests"][0]["body"]
        self.assertEqual(body, {"phone": "+8210", "password": "pw"})

    def test_history_params_and_clamp_passthrough(self):
        _mock["body"] = {"ok": True, "chat_id": "5", "messages": []}
        tg.telegram_history("5", 30, before_id=40)
        path = _mock["requests"][0]["path"]
        self.assertIn("chat=5", path)
        self.assertIn("limit=30", path)
        self.assertIn("before_id=40", path)

    def test_send_posts_chat_and_text(self):
        _mock["body"] = {"ok": True, "message": {"id": 1, "text": "hi", "date": 0, "out": True}}
        res = tg.telegram_send("5", "hi")
        self.assertTrue(res["ok"])
        self.assertEqual(_mock["requests"][0]["path"], "/api/send")
        self.assertEqual(_mock["requests"][0]["body"], {"chat_id": "5", "text": "hi"})

    # ---- 에러 전달 -----------------------------------------------------
    def test_not_logged_in_error_passthrough(self):
        _mock["status"] = 409
        _mock["body"] = {"ok": False, "error": "not_logged_in", "message": "로그인이 필요합니다."}
        res = tg.telegram_dialogs()
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"], "not_logged_in")
        self.assertEqual(res["message"], "로그인이 필요합니다.")

    def test_flood_wait_includes_retry_after(self):
        _mock["status"] = 429
        _mock["body"] = {"ok": False, "error": "flood_wait", "message": "대기", "retry_after": 17}
        res = tg.telegram_send("5", "hi")
        self.assertEqual(res["error"], "flood_wait")
        self.assertEqual(res["retry_after"], 17)

    def test_password_required_error_passthrough(self):
        _mock["status"] = 409
        _mock["body"] = {"ok": False, "error": "login_password_required", "message": "2FA"}
        res = tg.telegram_login_confirm("+8210", "123", None)
        self.assertEqual(res["error"], "login_password_required")


class _FakeDialogs:
    """core.dialogs 백엔드 대역: save_file 이 정해 둔 경로를 돌려준다."""

    def __init__(self, path):
        self.path = path
        self.calls = []

    def save_file(self, title, initialfile, defaultextension, filetypes, initialdir):
        self.calls.append(initialfile)
        return self.path


class TelegramMediaTest(_RelayBase):
    """contract v1.1: /api/media 미리보기, 저장, 파일 이름, 탐색기 열기 허용 목록."""

    def setUp(self):
        super().setUp()
        import tempfile
        from core import dialogs
        self.tmp = tempfile.mkdtemp(prefix="tg-media-")
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.events = []
        self.done = threading.Event()

        def fake_emit(name, *args):
            self.events.append((name, args[0] if args else None))
            if name == tg.EVENT_MEDIA_DONE:
                self.done.set()
            return True

        orig_emit = tg.rpc.emit
        tg.rpc.emit = fake_emit
        self.addCleanup(lambda: setattr(tg.rpc, "emit", orig_emit))
        self.addCleanup(lambda: dialogs.set_backend(None))
        self.dialogs = dialogs

    def _download(self, target_name="저장.bin", suggested=""):
        target = os.path.join(self.tmp, target_name)
        fake = _FakeDialogs(target)
        self.dialogs.set_backend(fake)
        res = tg.telegram_media_download("5", "77", suggested)
        return res, target, fake

    def _done_payload(self):
        self.assertTrue(self.done.wait(10), "완료 이벤트가 오지 않았다")
        return [p for n, p in self.events if n == tg.EVENT_MEDIA_DONE][-1]

    # ---- 미리보기 ------------------------------------------------------
    def test_preview_returns_data_url_for_images(self):
        _mock["raw"] = {"headers": {"Content-Type": "image/png"}, "body": b"\x89PNG-fake"}
        res = tg.telegram_media_preview("5", "77")
        self.assertTrue(res["ok"])
        self.assertTrue(res["data_url"].startswith("data:image/png;base64,"))
        req = _mock["requests"][0]
        self.assertEqual(req["auth"], "Bearer secret-token")
        self.assertIn("/api/media?", req["path"])
        self.assertIn("chat=5", req["path"])
        self.assertIn("msg=77", req["path"])

    def test_preview_refuses_non_image_types(self):
        _mock["raw"] = {"headers": {"Content-Type": "image/svg+xml"}, "body": b"<svg/>"}
        self.assertEqual(tg.telegram_media_preview("5", "77")["error"], "not_previewable")

    def test_media_errors_pass_through(self):
        for status, code in ((413, "media_too_large"), (404, "media_not_found"), (403, "chat_not_allowed")):
            _mock["status"] = status
            _mock["body"] = {"ok": False, "error": code, "message": code}
            with self.subTest(code=code):
                self.assertEqual(tg.telegram_media_preview("5", "77")["error"], code)

    # ---- 저장 ----------------------------------------------------------
    def test_download_streams_to_chosen_path_and_allows_reveal(self):
        payload = os.urandom(200 * 1024)
        _mock["raw"] = {"headers": {"Content-Type": "application/pdf"}, "body": payload}
        res, target, fake = self._download("보고서.pdf", "보고서.pdf")
        self.assertEqual(res["status"], "started")
        self.assertEqual(fake.calls, ["보고서.pdf"])
        done = self._done_payload()
        self.assertTrue(done["ok"], done)
        with open(target, "rb") as f:
            self.assertEqual(f.read(), payload)
        self.assertFalse(os.path.exists(target + ".part"))
        self.assertIn(tg.EVENT_MEDIA_PROGRESS, [n for n, _ in self.events])
        # 이 세션에서 저장한 파일만 허용(탐색기 실행은 막는다)
        orig_popen = tg.subprocess.Popen
        launched = []
        tg.subprocess.Popen = lambda args, **kw: launched.append(args)
        try:
            self.assertTrue(tg.telegram_reveal_file(target)["ok"])
            self.assertEqual(tg.telegram_reveal_file(os.path.join(self.tmp, "other.txt"))["error"], "not_allowed")
        finally:
            tg.subprocess.Popen = orig_popen
        self.assertEqual(launched, [["explorer", "/select,", os.path.abspath(target)]])

    def test_truncated_download_fails_and_leaves_no_file(self):
        _mock["raw"] = {"headers": {"Content-Type": "application/zip"}, "body": b"x" * 1000, "declared_length": 5000}
        res, target, _ = self._download("cut.zip")
        self.assertEqual(res["status"], "started")
        done = self._done_payload()
        self.assertFalse(done["ok"])
        self.assertFalse(os.path.exists(target))
        self.assertFalse(os.path.exists(target + ".part"))

    def test_download_error_before_streaming(self):
        _mock["status"] = 413
        _mock["body"] = {"ok": False, "error": "media_too_large", "message": "too big"}
        _, target, _ = self._download("big.bin")
        done = self._done_payload()
        self.assertFalse(done["ok"])
        self.assertEqual(done["error"], "media_too_large")
        self.assertFalse(os.path.exists(target))

    def test_cancelled_dialog_does_not_request(self):
        self.dialogs.set_backend(_FakeDialogs(""))
        self.assertEqual(tg.telegram_media_download("5", "77", "a.txt")["status"], "cancelled")
        self.assertEqual(_mock["requests"], [])

    # ---- 파일 이름 ------------------------------------------------------
    def test_safe_filename(self):
        self.assertEqual(tg.safe_filename("..\\..\\evil.exe"), "evil.exe")
        self.assertEqual(tg.safe_filename('a<b>:c"|?*.txt'), "a_b__c____.txt")
        self.assertEqual(tg.safe_filename("CON.txt"), "_CON.txt")
        self.assertEqual(tg.safe_filename("", "fallback"), "fallback")
        self.assertEqual(tg.safe_filename("name. "), "name")


class TelegramTopicsTest(_RelayBase):
    """contract v1.2: 스레드 모드 토픽 지정, 토픽 목록/생성, 부분 실패, WebSocket 프레임 전달."""

    def _query(self, req):
        from urllib.parse import parse_qs, urlparse
        return {k: v[0] for k, v in parse_qs(urlparse(req["path"]).query).items()}

    def test_history_with_topic_sends_topic_param(self):
        _mock["body"] = {"ok": True, "chat_id": "5", "topic_id": 120, "messages": []}
        tg.telegram_history("5", 30, None, 120)
        q = self._query(_mock["requests"][0])
        self.assertEqual(q["topic"], "120")
        self.assertNotIn("before_id", q)

    def test_history_without_topic_keeps_v1_request(self):
        _mock["body"] = {"ok": True, "chat_id": "5", "messages": []}
        tg.telegram_history("5", 30, 40, None)
        self.assertNotIn("topic", self._query(_mock["requests"][0]))
        tg.telegram_history("5", 30, None, "")
        self.assertNotIn("topic", self._query(_mock["requests"][1]))

    def test_send_with_and_without_topic(self):
        _mock["body"] = {"ok": True, "message": {"id": 1, "text": "hi", "date": 0, "out": True, "topic_id": 120}}
        tg.telegram_send("5", "hi", 120)
        tg.telegram_send("5", "hi")
        self.assertEqual(_mock["requests"][0]["body"], {"chat_id": "5", "text": "hi", "topic_id": 120})
        self.assertEqual(_mock["requests"][1]["body"], {"chat_id": "5", "text": "hi"})

    def test_topics_request_and_offset_passthrough(self):
        _mock["body"] = {"ok": True, "chat_id": "5", "topics": [], "next_offset": None}
        tg.telegram_topics("5", 50, {"offset_date": 1734300000, "offset_id": 401, "offset_topic": 98})
        req = _mock["requests"][0]
        self.assertEqual(req["method"], "GET")
        self.assertTrue(req["path"].startswith("/api/topics?"))
        self.assertEqual(self._query(req), {"chat": "5", "limit": "50", "offset_date": "1734300000",
                                            "offset_id": "401", "offset_topic": "98"})
        tg.telegram_topics("5")
        self.assertEqual(self._query(_mock["requests"][1]), {"chat": "5", "limit": "50"})

    def test_create_topic_body_and_title_optional(self):
        _mock["body"] = {"ok": True, "topic": {"topic_id": 133}, "message": {"id": 470, "topic_id": 133}}
        tg.telegram_create_topic("5", "첫 메시지", "새 작업")
        tg.telegram_create_topic("5", "첫 메시지", "  ")
        self.assertEqual(_mock["requests"][0]["method"], "POST")
        self.assertEqual(_mock["requests"][0]["path"], "/api/topics")
        self.assertEqual(_mock["requests"][0]["body"], {"chat_id": "5", "text": "첫 메시지", "title": "새 작업"})
        self.assertEqual(_mock["requests"][1]["body"], {"chat_id": "5", "text": "첫 메시지"})

    def test_partial_failure_keeps_topic_on_error_status(self):
        topic = {"topic_id": 133, "title": "새 작업"}
        _mock["status"] = 500
        _mock["body"] = {"ok": False, "error": "internal", "message": "send failed", "topic": topic}
        res = tg.telegram_create_topic("5", "첫 메시지", "새 작업")
        self.assertFalse(res["ok"])
        self.assertEqual(res["topic"], topic)

    def test_partial_failure_keeps_topic_on_200(self):
        topic = {"topic_id": 133, "title": "새 작업"}
        _mock["body"] = {"ok": False, "error": "flood_wait", "message": "wait", "retry_after": 5, "topic": topic}
        res = tg.telegram_create_topic("5", "첫 메시지")
        self.assertFalse(res["ok"])
        self.assertEqual(res["topic"], topic)

    def test_topic_errors_pass_through(self):
        for status, code in ((404, "topic_not_found"), (409, "topic_closed"), (403, "topic_create_forbidden")):
            _mock["status"] = status
            _mock["body"] = {"ok": False, "error": code, "message": code}
            with self.subTest(code=code):
                self.assertEqual(tg.telegram_send("5", "hi", 120)["error"], code)

    def test_ws_frames_forward_topic_fields(self):
        events = []
        orig = tg.rpc.emit
        tg.rpc.emit = lambda name, *args: events.append((name, args[0])) or True
        try:
            tg._on_ws_message(None, json.dumps({"type": "message", "chat_id": "5", "unread": 4, "topic_id": 120,
                                                "topic_unread": 2, "message": {"id": 9, "topic_id": 120}}))
            tg._on_ws_message(None, json.dumps({"type": "message", "chat_id": "6", "unread": 1,
                                                "message": {"id": 3}}))
            tg._on_ws_message(None, json.dumps({"type": "topic_update", "chat_id": "5",
                                                "topic": {"topic_id": 120, "closed": True}, "deleted": False}))
            tg._on_ws_message(None, json.dumps({"type": "topic_update", "chat_id": "5",
                                                "topic": {"topic_id": 99}, "deleted": True}))
        finally:
            tg.rpc.emit = orig
        self.assertEqual(events[0], (tg.EVENT_MESSAGE, {"chat_id": "5", "message": {"id": 9, "topic_id": 120},
                                                        "unread": 4, "topic_id": 120, "topic_unread": 2}))
        self.assertIsNone(events[1][1]["topic_id"])
        self.assertEqual(events[2], (tg.EVENT_TOPIC_UPDATE, {"chat_id": "5", "topic": {"topic_id": 120, "closed": True},
                                                             "deleted": False}))
        self.assertTrue(events[3][1]["deleted"])


if __name__ == "__main__":
    unittest.main()
