"""
core/http_server.py - webview2 모드용 로컬 HTTP 서버

Eel 이 하던 정적 파일 서빙과 @rpc.http_route 라우트를 gevent 없이 스레드 WSGI(Bottle)로 제공한다.
Task 13 PoC(docs/plans/webview2_poc_report.md)에서 gevent 차단 상태로 동시 요청과 Range 응답이 동작함을 확인했다.

- 라우트/플러그인은 core.rpc 에 등록된 것을 그대로 재생한다(서비스 코드는 모드를 모른다).
- 모든 요청에 루프백/Host/포트 검사(core.http_security)를 건다. 쿠키/토큰 검사는 라우트가 건다.
- `/eel.js` 는 web/js/eel_bridge.js 로 서빙한다(Task 15 에서 추가). 아직 없으면 404.
- 포트: 마지막으로 쓴 포트(app_settings.json 의 http_port) → 18760.. 대역 → OS 지정 순서로 바인딩한다.
  localStorage/IndexedDB 는 origin(포트 포함)별이라 포트가 바뀌면 사라진다(PoC 4절). 그래서 같은 포트를 최대한 다시 쓴다.
"""
from __future__ import annotations

import json
import os
import threading
from socketserver import ThreadingMixIn
from typing import Iterator, Optional
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

import bottle

from core import http_security, rpc
from core.paths import APP_SETTINGS_PATH, WEB_DIR

DEFAULT_PORT_START = 18760     # 개발 서버가 흔히 쓰는 8000/3000/5000/8080 대역을 피한다
DEFAULT_PORT_SPAN = 40
SETTINGS_KEY = "http_port"
BRIDGE_FILENAME = "eel_bridge.js"
NO_CACHE_SUFFIXES = (".html", ".htm", ".js", ".css", ".json")
MAX_DRAIN_BYTES = 8 * 1024 * 1024   # 읽지 않은 요청 본문을 응답 후 버리는 상한(넘으면 그냥 닫는다)


# ---------------------------------------------------------------------------
# 포트 선택/저장
# ---------------------------------------------------------------------------
def _valid_port(value) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 1024 <= value <= 65535 else None


def read_saved_port(settings_path: str = APP_SETTINGS_PATH) -> Optional[int]:
    try:
        with open(settings_path, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return _valid_port(data.get(SETTINGS_KEY)) if isinstance(data, dict) else None


def save_port(port: int, settings_path: str = APP_SETTINGS_PATH) -> bool:
    """app_settings.json 에 마지막 포트를 병합 저장한다. 기존 파일을 읽을 수 없으면 덮어쓰지 않는다."""
    data = {}
    if os.path.exists(settings_path):
        try:
            with open(settings_path, "r", encoding="utf-8-sig") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return False
        if not isinstance(data, dict):
            return False
    if data.get(SETTINGS_KEY) == port:
        return True
    data[SETTINGS_KEY] = port
    tmp = settings_path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, settings_path)
        return True
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return False


def port_candidates(saved: Optional[int] = None, start: int = DEFAULT_PORT_START, span: int = DEFAULT_PORT_SPAN) -> Iterator[int]:
    """시도 순서: 저장된 포트, start..start+span-1, 마지막으로 0(OS 지정)."""
    seen = set()
    for port in [saved, *range(start, start + span)]:
        if port is not None and port not in seen:
            seen.add(port)
            yield port
    yield 0


# ---------------------------------------------------------------------------
# 스레드 WSGI 서버
# ---------------------------------------------------------------------------
class _ThreadedWSGIServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True
    allow_reuse_address = False   # Windows 에서 SO_REUSEADDR 은 같은 포트에 중복 바인딩을 허용하므로 끈다
    request_queue_size = 64


class _QuietHandler(WSGIRequestHandler):
    def log_message(self, *args, **kwargs):
        pass


class PortUnavailableError(OSError):
    pass


class _CountingInput:
    """wsgi.input 을 감싸 읽은 바이트 수를 센다."""

    def __init__(self, stream, length: int):
        self._stream = stream
        self.remaining = max(0, length)

    def read(self, size: int = -1) -> bytes:
        if self.remaining <= 0:
            return b""
        size = self.remaining if size is None or size < 0 else min(size, self.remaining)
        data = self._stream.read(size)
        self.remaining -= len(data)
        return data

    def readline(self, size: int = -1) -> bytes:
        if self.remaining <= 0:
            return b""
        size = self.remaining if size is None or size < 0 else min(size, self.remaining)
        data = self._stream.readline(size)
        self.remaining -= len(data)
        return data

    def readlines(self, hint: int = -1):
        return list(iter(self.readline, b""))

    def __iter__(self):
        return iter(self.readline, b"")

    def drain(self, limit: int) -> None:
        while 0 < self.remaining <= limit:
            if not self.read(min(65536, self.remaining)):
                break


class _ResultWithDrain:
    def __init__(self, result, body: _CountingInput):
        self._result = result
        self._body = body

    def __iter__(self):
        return iter(self._result)

    def close(self):
        try:
            close = getattr(self._result, "close", None)
            if close is not None:
                close()
        finally:
            # 거부 응답(403/413)처럼 본문을 읽지 않고 끝난 요청은 남은 본문을 읽어 버린다.
            # Windows 는 읽지 않은 데이터가 남은 소켓을 닫으면 RST 를 보내 클라이언트가 응답을 받지 못한다(WinError 10053/10054).
            try:
                self._body.drain(MAX_DRAIN_BYTES)
            except Exception:
                pass


def drain_unread_body(app):
    """요청 본문을 다 읽지 않은 응답 뒤에 남은 본문을 버리는 WSGI 미들웨어."""
    def wrapped(environ, start_response):
        try:
            length = int(environ.get("CONTENT_LENGTH") or 0)
        except ValueError:
            length = 0
        body = _CountingInput(environ["wsgi.input"], length)
        environ["wsgi.input"] = body
        return _ResultWithDrain(app(environ, start_response), body)
    return wrapped


class HttpServer:
    def __init__(self, web_dir: str = WEB_DIR, settings_path: str = APP_SETTINGS_PATH,
                 port_start: int = DEFAULT_PORT_START, port_span: int = DEFAULT_PORT_SPAN):
        self.web_dir = web_dir
        self.settings_path = settings_path
        self.port_start = port_start
        self.port_span = port_span
        self.app = bottle.Bottle()
        self.port: Optional[int] = None
        self._server: Optional[_ThreadedWSGIServer] = None
        self._thread: Optional[threading.Thread] = None
        self._build_app()

    # -- 앱 구성 ----------------------------------------------------------
    def _build_app(self) -> None:
        app = self.app

        @app.hook("before_request")
        def guard():
            ok, reason = http_security.check_request()
            if not ok:
                raise bottle.HTTPError(403, f"Forbidden ({reason})")

        @app.hook("after_request")
        def headers():
            path = (bottle.request.path or "").lower()
            if path in ("", "/") or path.endswith(NO_CACHE_SUFFIXES):
                bottle.response.set_header("Cache-Control", "no-cache")
            bottle.response.set_header("X-Content-Type-Options", "nosniff")

        registrations = rpc.http_registrations()
        for plugin in registrations["plugins"]:
            app.install(plugin)
        for route in registrations["routes"]:
            app.route(route["path"], method=route["methods"], **route["options"])(route["func"])

        @app.route("/eel.js")
        def eel_bridge():
            path = os.path.join(self.web_dir, "js", BRIDGE_FILENAME)
            if not os.path.isfile(path):
                raise bottle.HTTPError(404, f"{BRIDGE_FILENAME} 가 없습니다")
            with open(path, "rb") as f:
                body = f.read()
            # 브리지가 로드 시점에 eel.<fn> 스텁을 만들 수 있도록 노출된 RPC 함수 이름을 앞에 붙인다(Eel 의 /eel.js 와 같은 역할).
            names = json.dumps(sorted(rpc.exposed_functions()), ensure_ascii=True)
            bottle.response.content_type = "application/javascript; charset=utf-8"
            # Eel 모드에서 내보낸 localStorage 가 아직 가져오지 않은 상태면 함께 붙인다(core/storage_migration.py)
            from core import storage_migration
            prefix = f"window.__UT_RPC_NAMES={names};\n" + storage_migration.bridge_prefix()
            return prefix.encode("utf-8") + body

        @app.route("/")
        def index():
            return bottle.static_file("index.html", root=self.web_dir)

        @app.route("/<filepath:path>")
        def static(filepath):
            return bottle.static_file(filepath, root=self.web_dir)

    # -- 수명 -------------------------------------------------------------
    def _bind(self) -> _ThreadedWSGIServer:
        last_error: Optional[Exception] = None
        for port in port_candidates(read_saved_port(self.settings_path), self.port_start, self.port_span):
            try:
                return make_server("127.0.0.1", port, drain_unread_body(self.app), _ThreadedWSGIServer, _QuietHandler)
            except OSError as exc:
                last_error = exc
        raise PortUnavailableError(f"바인딩할 포트가 없습니다: {last_error}")

    def start(self) -> int:
        if self._server is not None:
            return self.port
        server = self._bind()
        self._server = server
        self.port = server.server_address[1]
        http_security.set_server_port(self.port)
        save_port(self.port, self.settings_path)
        self._thread = threading.Thread(target=server.serve_forever, name="UtilToolsHttpServer", daemon=True)
        self._thread.start()
        return self.port

    def stop(self) -> None:
        server, self._server = self._server, None
        if server is None:
            return
        server.shutdown()
        server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)
        self._thread = None
        http_security.set_server_port(None)

    def url(self, page: str = "index.html") -> str:
        if self.port is None:
            raise RuntimeError("서버가 시작되지 않았습니다")
        return f"http://127.0.0.1:{self.port}/{page.lstrip('/')}"
