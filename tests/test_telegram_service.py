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
_mock = {"status": 200, "body": {"ok": True}, "requests": []}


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
        payload = json.dumps(_mock["body"]).encode("utf-8")
        self.send_response(_mock["status"])
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    do_GET = _record_and_reply
    do_POST = _record_and_reply


class TelegramServiceTest(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
