"""tests/test_http_server_drain.py: 본문을 읽지 않고 거부한 POST 도 클라이언트가 응답을 받는다(Windows RST 방지)."""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "scripts"))
import env_isolation
env_isolation.bootstrap()

import http.client
import io
import os
import shutil
import socket
import tempfile
import unittest

from core import http_server as hsrv
from core.http_server import HttpServer
import services.ocr_service  # noqa: F401  (거부 응답을 내는 실제 라우트)
import services.whisper_service  # noqa: F401


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class TestCountingInput(unittest.TestCase):
    def test_reads_are_bounded_by_content_length(self):
        body = hsrv._CountingInput(io.BytesIO(b"abcdefXYZ"), 6)
        self.assertEqual(body.read(4), b"abcd")
        self.assertEqual(body.read(), b"ef")
        self.assertEqual(body.read(), b"")
        self.assertEqual(body.remaining, 0)

    def test_drain_reads_the_rest_up_to_the_limit(self):
        stream = io.BytesIO(b"x" * 1000)
        body = hsrv._CountingInput(stream, 1000)
        body.read(10)
        body.drain(10_000)
        self.assertEqual((body.remaining, stream.tell()), (0, 1000))

    def test_drain_skips_bodies_over_the_limit(self):
        stream = io.BytesIO(b"x" * 1000)
        body = hsrv._CountingInput(stream, 1000)
        body.drain(100)
        self.assertEqual(stream.tell(), 0)

    def test_readline_and_iteration(self):
        body = hsrv._CountingInput(io.BytesIO(b"a\nb\nc"), 5)
        self.assertEqual(list(body), [b"a\n", b"b\n", b"c"])


class TestRejectedPostsGetTheirResponse(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="drain-")
        with open(os.path.join(cls.tmp, "index.html"), "w", encoding="utf-8") as f:
            f.write("<html></html>")
        cls.srv = HttpServer(web_dir=cls.tmp, settings_path=os.path.join(cls.tmp, "s.json"), port_start=free_port(), port_span=1)
        cls.port = cls.srv.start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.stop()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def post(self, path, body, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            h = {"Host": f"127.0.0.1:{self.port}", "Content-Type": "application/octet-stream"}
            h.update(headers or {})
            conn.request("POST", path, body=body, headers=h)
            resp = conn.getresponse()
            resp.read()
            return resp.status
        finally:
            conn.close()

    def test_many_rejected_uploads_all_receive_403(self):
        for size in (71, 4096, 300_000):
            for _ in range(40 if size < 100_000 else 10):
                self.assertEqual(self.post("/api/ocr/source", b"p" * size, {"X-UtilTools-Token": "wrong"}), 403, size)
                self.assertEqual(self.post("/api/whisper/upload", b"a" * size), 403, size)

    def test_rejected_by_the_global_guard_also_receive_403(self):
        for _ in range(40):
            self.assertEqual(self.post("/api/ocr/source", b"p" * 2048, {"Sec-Fetch-Site": "cross-site"}), 403)

    def test_server_keeps_working_after_a_body_larger_than_the_drain_limit(self):
        old = hsrv.MAX_DRAIN_BYTES
        hsrv.MAX_DRAIN_BYTES = 1000
        try:
            try:
                self.post("/api/whisper/upload", b"z" * 200_000)
            except (ConnectionError, OSError):
                pass   # 상한을 넘는 본문은 읽지 않고 닫으므로 연결이 끊길 수 있다
        finally:
            hsrv.MAX_DRAIN_BYTES = old
        self.assertEqual(self.post("/api/whisper/upload", b"a" * 10), 403)


if __name__ == "__main__":
    unittest.main()
