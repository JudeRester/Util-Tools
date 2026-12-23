"""
core/http_security.py - 로컬 HTTP 라우트 공용 인증 정책

core/http_server.py(bottle 기반 스레드 WSGI 서버)의 모든 라우트가 이 정책을 쓴다.

  요청 공통   연결 상대가 루프백, Host 가 127.0.0.1/localhost/[::1] 중 하나이고 포트가 서버 포트와 같음
              (서버 포트를 아직 모르면 포트는 비교하지 않는다), Sec-Fetch-Site 가 있으면 same-origin/none 만 허용
  변경 요청   POST/DELETE 등: X-UtilTools-Token 헤더(세션 토큰) 필수
  미디어 GET  <img>/<audio> 는 헤더를 보낼 수 없으므로 HttpOnly + SameSite=Strict 세션 쿠키 필수

세션 쿠키는 페이지(.html, /) 응답에만 붙는다(SessionCookiePlugin). 토큰은 JS 가 RPC(get_session_token)로 받는다.
Task 13 PoC(docs/plans/webview2_poc_report.md 7절): 같은 출처 미디어 요청에는 쿠키가 실리고 다른 사이트 요청에는 실리지 않는다.
다른 사이트의 단순 POST 는 서버까지 도달하므로 변경 요청에는 반드시 토큰 검사를 건다.
"""
from __future__ import annotations

import functools
import secrets
import threading
from typing import Optional, Tuple

import bottle

from core import rpc

TOKEN_HEADER = "X-UtilTools-Token"
SESSION_COOKIE_NAME = "ut_sid"

# 프로세스마다 새로 만든다. 토큰은 JS 가 읽는 값, 쿠키 값은 JS 가 읽을 수 없는 HttpOnly 값이다.
SESSION_TOKEN = secrets.token_hex(16)
_SESSION_COOKIE_VALUE = secrets.token_urlsafe(24)

LOOPBACK_ADDRESSES = frozenset({"127.0.0.1", "::1", "::ffff:127.0.0.1", "localhost"})
ALLOWED_HOSTNAMES = frozenset({"127.0.0.1", "localhost", "[::1]"})
ALLOWED_FETCH_SITES = frozenset({"same-origin", "none"})

_lock = threading.Lock()
_server_port: Optional[int] = None


def set_server_port(port: Optional[int]) -> None:
    """이 프로세스의 HTTP 서버 포트. Host 헤더의 포트 검사에 쓴다. None 이면 포트를 비교하지 않는다."""
    global _server_port
    with _lock:
        _server_port = int(port) if port else None


def get_server_port() -> Optional[int]:
    return _server_port


def parse_host_header(value: str) -> Tuple[str, Optional[int]]:
    """'localhost:8000' -> ('localhost', 8000), '[::1]:8000' -> ('[::1]', 8000). 형식이 이상하면 ('', None)."""
    value = (value or "").strip().lower()
    if not value:
        return "", None
    if value.startswith("["):
        end = value.find("]")
        if end == -1:
            return "", None
        host, rest = value[:end + 1], value[end + 1:]
        if not rest:
            return host, None
        if not rest.startswith(":"):
            return "", None
        port_text = rest[1:]
    else:
        host, sep, port_text = value.partition(":")
        if not sep:
            return host, None
    if not port_text.isdigit():
        return "", None
    return host, int(port_text)


def _constant_time_equal(a: str, b: str) -> bool:
    return secrets.compare_digest((a or "").encode("utf-8"), (b or "").encode("utf-8"))


def _header(name: str) -> str:
    """요청 헤더. bottle 은 UTF-8 이 아닌 바이트가 있는 헤더를 읽을 때 예외를 던지므로 빈 값으로 취급한다."""
    try:
        return bottle.request.headers.get(name, "") or ""
    except Exception:
        return ""


def _cookie(name: str) -> str:
    try:
        return bottle.request.get_cookie(name) or ""
    except Exception:
        return ""


def check_request(require_token: bool = False, require_cookie: bool = False) -> Tuple[bool, str]:
    """현재 bottle 요청을 검사한다. (허용 여부, 거부 사유 코드)."""
    req = bottle.request
    if req.environ.get("REMOTE_ADDR", "") not in LOOPBACK_ADDRESSES:
        return False, "remote_not_loopback"
    host, port = parse_host_header(_header("Host"))
    if host not in ALLOWED_HOSTNAMES:
        return False, "host_not_allowed"
    expected = _server_port
    if expected is not None and port != expected:
        return False, "port_mismatch"
    site = _header("Sec-Fetch-Site")
    if site and site not in ALLOWED_FETCH_SITES:
        return False, "cross_site"
    if require_token and not _constant_time_equal(_header(TOKEN_HEADER), SESSION_TOKEN):
        return False, "bad_token"
    if require_cookie and not _constant_time_equal(_cookie(SESSION_COOKIE_NAME), _SESSION_COOKIE_VALUE):
        return False, "bad_cookie"
    return True, ""


def is_safe_request(require_token: bool = False, require_cookie: bool = False) -> bool:
    return check_request(require_token=require_token, require_cookie=require_cookie)[0]


# ---------------------------------------------------------------------------
# 세션 쿠키 발급 (페이지 응답에만)
# ---------------------------------------------------------------------------
def _is_page_request() -> bool:
    req = bottle.request
    if req.method != "GET":
        return False
    path = req.path or ""
    return path in ("", "/") or path.lower().endswith((".html", ".htm"))


def set_session_cookie(target) -> None:
    target.set_cookie(SESSION_COOKIE_NAME, _SESSION_COOKIE_VALUE, httponly=True, samesite="Strict", path="/")


class SessionCookiePlugin:
    """페이지(GET /, *.html) 응답에 세션 쿠키를 붙이는 bottle 플러그인(api=2).

    bottle.static_file 처럼 HTTPResponse 를 반환하는 라우트는 after_request 훅에서 건 쿠키가 응답 객체 교체 때 사라지므로,
    훅 대신 플러그인으로 반환값에 직접 건다. 웹소켓 같은 비페이지 라우트는 건드리지 않는다.
    """

    name = "utiltools_session_cookie"
    api = 2

    def apply(self, callback, route):
        @functools.wraps(callback)
        def wrapper(*args, **kwargs):
            result = callback(*args, **kwargs)
            try:
                if _is_page_request():
                    set_session_cookie(result if isinstance(result, bottle.BaseResponse) else bottle.response)
            except Exception:
                pass  # 쿠키 발급 실패가 페이지 응답을 막으면 안 된다
            return result
        return wrapper


_plugin = rpc.http_plugin(SessionCookiePlugin())
