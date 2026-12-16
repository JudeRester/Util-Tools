"""
core/rpc.py - 프론트엔드 통신 이음새(seam)

서비스 모듈이 프론트엔드와 주고받는 모든 경로를 이 모듈 하나로 모은다.
서비스는 `eel`을 직접 임포트하지 않고 아래 API만 사용한다.

  @rpc.expose              JS에서 호출하는 Python 함수 공개 (JS: eel.<fn>(...)())
  rpc.emit(name, *args)    Python -> JS 푸시 (연결된 클라이언트가 없어도 블로킹하지 않음)
  rpc.sleep(seconds)       이벤트 루프에 양보하는 sleep
  @rpc.http_route(path)    바이너리 스트리밍/업로드용 HTTP 라우트
  rpc.http_error / rpc.static_file   HTTP 응답 헬퍼
  rpc.init / rpc.start / rpc.show    프론트엔드 서버와 창의 기동/표시

실제 전송 방식은 어댑터가 담당한다. 현재 기본 어댑터는 Eel(core/rpc_eel.py)이며,
이후 WebView2 어댑터로 교체하더라도 서비스 코드는 변경하지 않는다.

주의: 이 모듈은 core.logger를 임포트하지 않는다. core.logger가 rpc.emit을 호출하므로
임포트하면 순환 참조와 로그 재귀가 발생한다. 진단 메시지는 표준 logging(debug)만 사용한다.
"""
from __future__ import annotations

import logging
import os
import threading
from typing import Any, Callable, Dict, List, Optional, Sequence, Union

import bottle

_log = logging.getLogger("UtilTools.RPC")

HttpMethods = Union[str, Sequence[str]]


class RpcAdapter:
    """전송 계층 어댑터 인터페이스. 구현체는 모든 메서드를 제공해야 한다."""

    name = "base"

    def init(self, web_dir: str) -> None:
        raise NotImplementedError

    def expose(self, name: str, func: Callable[..., Any]) -> None:
        raise NotImplementedError

    def emit(self, name: str, args: Sequence[Any]) -> bool:
        """연결된 클라이언트에 푸시를 보냈으면 True. 블로킹하지 않아야 한다."""
        raise NotImplementedError

    def sleep(self, seconds: float) -> None:
        raise NotImplementedError

    def http_route(self, path: str, methods: List[str], options: Dict[str, Any]) -> Callable[[Callable], Callable]:
        raise NotImplementedError

    def http_plugin(self, plugin: Any) -> None:
        """모든 HTTP 라우트에 적용되는 bottle 플러그인(api=2)을 설치한다. 지원하지 않는 어댑터는 무시해도 된다."""

    def start(self, page: str, **options: Any) -> None:
        raise NotImplementedError

    def show(self, page: str) -> None:
        raise NotImplementedError


_lock = threading.RLock()
_adapter: Optional[RpcAdapter] = None
_exposed: Dict[str, Dict[str, Any]] = {}
_http_routes: List[Dict[str, Any]] = []
_http_plugins: List[Any] = []


# ---------------------------------------------------------------------------
# 어댑터 관리
# ---------------------------------------------------------------------------
ADAPTER_ENV = "UTILTOOLS_RPC_ADAPTER"   # "eel"(기본) 또는 "webview2". 서비스를 임포트하기 전에 정해야 한다(--mode 가 설정한다)


def _create_default_adapter() -> RpcAdapter:
    mode = (os.environ.get(ADAPTER_ENV) or "eel").strip().lower()
    if mode == "webview2":
        from core.rpc_webview import WebviewAdapter  # 지연 임포트: eel/pywebview 는 필요할 때만
        return WebviewAdapter()
    if mode != "eel":
        raise ValueError(f"{ADAPTER_ENV} 는 eel 또는 webview2 여야 한다: {mode!r}")
    from core.rpc_eel import EelAdapter  # 지연 임포트: eel 없이도 이 모듈을 임포트할 수 있게 한다
    return EelAdapter()


def get_adapter() -> RpcAdapter:
    """현재 어댑터를 돌려준다. 아직 없으면 환경 변수(UTILTOOLS_RPC_ADAPTER)에 따라 만든다(기본 Eel)."""
    global _adapter
    with _lock:
        if _adapter is None:
            _adapter = _create_default_adapter()
        return _adapter


def set_adapter(adapter: RpcAdapter, replay: bool = True) -> None:
    """어댑터를 교체한다. replay=True이면 이미 공개된 함수와 라우트를 새 어댑터에 다시 등록한다."""
    global _adapter
    with _lock:
        _adapter = adapter
        if not replay:
            return
        for name, entry in _exposed.items():
            adapter.expose(name, entry["func"])
        for route in _http_routes:
            adapter.http_route(route["path"], list(route["methods"]), dict(route["options"]))(route["func"])
        for plugin in _http_plugins:
            adapter.http_plugin(plugin)


def adapter_name() -> str:
    return get_adapter().name


def _reset_state_for_tests(adapter: Optional[RpcAdapter] = None) -> None:
    """테스트 전용: 레지스트리를 비우고 어댑터를 지정한다."""
    global _adapter
    with _lock:
        _exposed.clear()
        _http_routes.clear()
        _adapter = adapter


# ---------------------------------------------------------------------------
# JS -> Python (RPC)
# ---------------------------------------------------------------------------
def _expose(name: str, func: Callable[..., Any]) -> None:
    with _lock:
        if name in _exposed:
            owner = _exposed[name]["module"]
            raise ValueError(f'Already exposed function with name "{name}" (defined in {owner})')
        _exposed[name] = {"func": func, "module": getattr(func, "__module__", "")}
        try:
            get_adapter().expose(name, func)
        except Exception:
            del _exposed[name]
            raise


def expose(name_or_function: Union[None, str, Callable[..., Any]] = None):
    """JS에서 호출할 수 있게 Python 함수를 공개하는 데코레이터.

    @rpc.expose                 함수 이름으로 공개
    @rpc.expose("alias")        별칭으로 공개
    """
    if name_or_function is None:
        return expose
    if isinstance(name_or_function, str):
        alias = name_or_function

        def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
            _expose(alias, func)
            return func

        return decorator
    if not callable(name_or_function):
        raise TypeError("rpc.expose 대상은 호출 가능한 객체여야 합니다.")
    _expose(name_or_function.__name__, name_or_function)
    return name_or_function


def exposed_functions() -> Dict[str, str]:
    """공개된 함수 이름 -> 정의 모듈 이름."""
    with _lock:
        return {name: entry["module"] for name, entry in _exposed.items()}


# ---------------------------------------------------------------------------
# Python -> JS (푸시)
# ---------------------------------------------------------------------------
def emit(name: str, *args: Any) -> bool:
    """프론트엔드의 `name` 핸들러로 푸시를 보낸다.

    - 호출한 스레드를 JS 응답이 올 때까지 기다리게 하지 않는다.
    - 연결된 클라이언트가 없거나 핸들러가 없으면 예외 없이 False를 반환한다.
    - 반환값 True는 연결된 클라이언트에 전송을 요청했다는 의미이며 JS 처리 완료를 보장하지 않는다.
    """
    try:
        return bool(get_adapter().emit(name, args))
    except Exception:
        _log.debug("rpc.emit 실패: %s", name, exc_info=True)
        return False


def sleep(seconds: float) -> None:
    """이벤트 루프에 양보하는 sleep. 어댑터가 동시성 모델에 맞는 구현을 선택한다."""
    get_adapter().sleep(seconds)


# ---------------------------------------------------------------------------
# HTTP 라우트 (바이너리 스트리밍/업로드)
# ---------------------------------------------------------------------------
def _normalize_methods(method: HttpMethods) -> List[str]:
    if isinstance(method, str):
        return [method.upper()]
    return [m.upper() for m in method]


def http_route(path: str, method: HttpMethods = "GET", **options: Any):
    """HTTP 라우트 등록 데코레이터. 핸들러는 bottle의 request/response를 사용한다."""
    methods = _normalize_methods(method)

    def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        with _lock:
            _http_routes.append({
                "path": path,
                "methods": methods,
                "options": dict(options),
                "func": func,
                "module": getattr(func, "__module__", ""),
            })
        return get_adapter().http_route(path, list(methods), dict(options))(func)

    return decorator


def http_routes() -> List[Dict[str, Any]]:
    """등록된 HTTP 라우트 목록(path, methods, module)."""
    with _lock:
        return [
            {"path": r["path"], "methods": list(r["methods"]), "module": r["module"]}
            for r in _http_routes
        ]


def http_plugin(plugin: Any) -> Any:
    """모든 HTTP 라우트(정적 페이지 포함)에 적용할 bottle 플러그인(api=2)을 등록한다.

    예: 페이지 응답에 세션 쿠키를 붙인다(core/http_security.py). 라우트와 같이 어댑터가 바뀌면 다시 설치된다.
    """
    with _lock:
        if plugin not in _http_plugins:
            _http_plugins.append(plugin)
    get_adapter().http_plugin(plugin)
    return plugin


def http_registrations() -> Dict[str, List[Any]]:
    """등록된 라우트 전체(핸들러 포함)와 플러그인. 자체 HTTP 서버(core/http_server.py)가 재생하는 데 쓴다."""
    with _lock:
        return {
            "routes": [
                {"path": r["path"], "methods": list(r["methods"]), "options": dict(r["options"]), "func": r["func"]}
                for r in _http_routes
            ],
            "plugins": list(_http_plugins),
        }


def http_error(status: int = 500, body: Optional[str] = None, **options: Any) -> bottle.HTTPError:
    """라우트 핸들러가 반환하는 HTTP 오류 응답."""
    return bottle.HTTPError(status, body, **options)


def static_file(filename: str, root: str, **options: Any):
    """root 아래의 파일을 Range(206) 지원 정적 응답으로 반환한다."""
    return bottle.static_file(filename, root=root, **options)


# ---------------------------------------------------------------------------
# 서버/창 수명 주기
# ---------------------------------------------------------------------------
def init(web_dir: str) -> None:
    """프론트엔드 자산 경로를 지정한다. 서비스 모듈 임포트보다 먼저 호출해야 한다."""
    get_adapter().init(web_dir)


def start(page: str, **options: Any) -> None:
    """프론트엔드 서버를 시작하고 창을 연다. 어댑터에 따라 호출이 블로킹될 수 있다."""
    get_adapter().start(page, **options)


def show(page: str) -> None:
    """이미 실행 중인 서버에서 창을 다시 연다."""
    get_adapter().show(page)
