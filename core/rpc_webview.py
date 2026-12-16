"""
core/rpc_webview.py - webview2 모드 RPC 어댑터 (pywebview + WebView2)

Eel 대신 pywebview 의 js_api(JS → Python)와 evaluate_js(Python → JS)를 쓴다. Eel 의 gevent/웹소켓은 필요 없다.

  JS → Python   UnifiedApi: @rpc.expose 함수 전체 + 위젯 API(EdgeWidgetApi 등)를 한 객체로 합쳐 모든 창의 js_api 로 쓴다.
                web/js/eel_bridge.js 가 `eel.<fn>(...)()` 호출을 `pywebview.api.<fn>(...)` 로 바꿔 준다.
  Python → JS   PushDispatcher: rpc.emit 을 큐에 넣고 짧은 간격으로 묶어(배치) 붙어 있는 모든 창에 evaluate_js 한다.
                창마다 전송 스레드가 따로 있어서, 느리거나 막힌 창이 다른 창과 rpc.emit 호출자를 막지 않는다.

Task 13 PoC(docs/plans/webview2_poc_report.md 2절): evaluate_js 는 호출당 1~2ms, 초당 수백 회가 한계라 이벤트를 묶는다.
pywebview 의 evaluate_js 는 닫힌 창에서는 예외 대신 로그만 남기고 None 을 돌려주거나, 아직 준비되지 않은 창에서는
최대 20초 막힌다. 그래서 창이 닫히면(closed 이벤트) 그 창의 전송 스레드와 대기 중인 배치를 버린다.

창 생성과 수명은 core/window_manager.py(Task 16)가 맡는다. 이 어댑터는 창을 attach_window() 로 받기만 한다.
이 모듈은 core.logger 를 임포트하지 않는다(core.logger 가 rpc.emit 을 쓰므로 순환을 피한다). 로그는 logging(debug 이상)이다.
"""
from __future__ import annotations

import collections
import json
import logging
import threading
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence

from core.rpc import RpcAdapter

_log = logging.getLogger("UtilTools.RpcWebview")

BATCH_INTERVAL_SECONDS = 0.016        # 한 배치로 모으는 시간(약 1프레임)
MAX_BATCH_BYTES = 256 * 1024          # 한 번의 evaluate_js 스크립트 크기 상한(넘으면 나눈다)
MAX_PENDING_EVENTS = 10000            # 디스패처 큐 상한(넘으면 오래된 것부터 버린다)
MAX_PENDING_SCRIPTS_PER_WINDOW = 2000  # 창별 전송 대기 스크립트 상한
DISPATCH_FUNCTION = "__ut_dispatch"   # web/js/eel_bridge.js 가 정의하는 JS 함수


def _json_default(value: Any) -> Any:
    """JSON 으로 만들 수 없는 값(set, bytes, datetime 등)을 안전하게 바꾼다."""
    if isinstance(value, (set, frozenset, tuple)):
        return list(value)
    if isinstance(value, (bytes, bytearray)):
        return None
    try:
        return str(value)
    except Exception:
        return None


def build_dispatch_script(events: Sequence[Sequence[Any]]) -> str:
    """[(name, args), ...] 를 한 번에 JS 로 전달하는 스크립트. 브리지가 없는 페이지에서는 아무 일도 하지 않는다."""
    payload = json.dumps([[name, list(args)] for name, args in events], ensure_ascii=True,
                         separators=(",", ":"), default=_json_default)
    return f"window.{DISPATCH_FUNCTION}&&window.{DISPATCH_FUNCTION}({payload})"


# ---------------------------------------------------------------------------
# 창별 전송
# ---------------------------------------------------------------------------
class WindowSink:
    """창 하나에 스크립트를 순서대로 보내는 전송 스레드. evaluate_js 가 막혀도 이 스레드만 막힌다."""

    def __init__(self, window: Any, name: str, max_pending: int = MAX_PENDING_SCRIPTS_PER_WINDOW):
        self.window = window
        self.name = name
        self.max_pending = max_pending
        self._pending: collections.deque = collections.deque()
        self._cond = threading.Condition()
        self._closed = False
        self.dropped = 0
        self.sent = 0
        self.failures = 0
        self._thread = threading.Thread(target=self._run, name=f"UtilToolsPush-{name}", daemon=True)
        self._thread.start()

    @property
    def closed(self) -> bool:
        return self._closed

    def enqueue(self, script: str) -> bool:
        with self._cond:
            if self._closed:
                return False
            if len(self._pending) >= self.max_pending:
                self._pending.popleft()
                self.dropped += 1
            self._pending.append(script)
            self._cond.notify()
            return True

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._pending.clear()
            self._cond.notify_all()

    def _run(self) -> None:
        while True:
            with self._cond:
                while not self._pending and not self._closed:
                    self._cond.wait()
                if self._closed:
                    return
                script = self._pending.popleft()
            try:
                self.window.evaluate_js(script)
                self.sent += 1
            except Exception as exc:  # noqa: BLE001  닫히는 중인 창/준비 안 된 창의 예외는 배치 하나를 버리는 것으로 끝낸다
                self.failures += 1
                if not self._closed:
                    _log.debug("push to %s failed: %s", self.name, exc)


# ---------------------------------------------------------------------------
# 배치 디스패처
# ---------------------------------------------------------------------------
class PushDispatcher:
    def __init__(self, batch_interval: float = BATCH_INTERVAL_SECONDS, max_batch_bytes: int = MAX_BATCH_BYTES,
                 max_pending: int = MAX_PENDING_EVENTS, sink_max_pending: int = MAX_PENDING_SCRIPTS_PER_WINDOW):
        self.batch_interval = batch_interval
        self.max_batch_bytes = max_batch_bytes
        self.max_pending = max_pending
        self.sink_max_pending = sink_max_pending
        self._events: collections.deque = collections.deque()
        self._sinks: Dict[int, WindowSink] = {}
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._stopped = False
        self._thread: Optional[threading.Thread] = None
        self.dropped_events = 0
        self.batches = 0

    # -- 창 ---------------------------------------------------------------
    def attach(self, window: Any, name: str = "window") -> None:
        key = id(window)
        with self._lock:
            if key in self._sinks and not self._sinks[key].closed:
                return
            self._sinks[key] = WindowSink(window, name, self.sink_max_pending)
        self._subscribe_closed(window)

    def _subscribe_closed(self, window: Any) -> None:
        events = getattr(window, "events", None)
        closed = getattr(events, "closed", None)
        if closed is None:
            return
        try:
            closed += lambda *a, **k: self.detach(window)
        except Exception:  # noqa: BLE001
            _log.debug("closed 이벤트를 구독하지 못했다", exc_info=True)

    def detach(self, window: Any) -> None:
        with self._lock:
            sink = self._sinks.pop(id(window), None)
        if sink is not None:
            sink.close()

    def live_count(self) -> int:
        with self._lock:
            return sum(1 for s in self._sinks.values() if not s.closed)

    def sinks(self) -> List[WindowSink]:
        with self._lock:
            return list(self._sinks.values())

    # -- 이벤트 -----------------------------------------------------------
    def emit(self, name: str, args: Sequence[Any]) -> bool:
        """큐에 넣고 바로 돌아온다. 붙어 있는 창이 없으면 False(이벤트는 버린다. Eel 과 같다)."""
        with self._cond:
            if self._stopped or not any(not s.closed for s in self._sinks.values()):
                return False
            if len(self._events) >= self.max_pending:
                self._events.popleft()
                self.dropped_events += 1
            self._events.append((name, tuple(args)))
            self._ensure_thread()
            self._cond.notify()
            return True

    def _ensure_thread(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._run, name="UtilToolsPushDispatcher", daemon=True)
            self._thread.start()

    def _run(self) -> None:
        while True:
            with self._cond:
                while not self._events and not self._stopped:
                    self._cond.wait()
                if self._stopped:
                    return
            time.sleep(self.batch_interval)  # 같은 구간에 들어오는 이벤트를 모은다
            with self._cond:
                if self._stopped:
                    return
                batch = list(self._events)
                self._events.clear()
                sinks = [s for s in self._sinks.values() if not s.closed]
            if not batch or not sinks:
                continue
            try:
                scripts = list(self._scripts(batch))
            except Exception:  # noqa: BLE001
                _log.exception("push 배치를 만들지 못했다")
                continue
            self.batches += len(scripts)
            for sink in sinks:
                for script in scripts:
                    sink.enqueue(script)

    def _scripts(self, batch: Sequence[Sequence[Any]]) -> Iterable[str]:
        """배치를 크기 상한 안에서 나눈다. 이벤트 하나가 상한을 넘으면 그것만 단독으로 보낸다."""
        chunk: List[Sequence[Any]] = []
        size = 0
        for event in batch:
            piece = len(json.dumps([event[0], list(event[1])], ensure_ascii=True, separators=(",", ":"), default=_json_default))
            if chunk and size + piece > self.max_batch_bytes:
                yield build_dispatch_script(chunk)
                chunk, size = [], 0
            chunk.append(event)
            size += piece
        if chunk:
            yield build_dispatch_script(chunk)

    def stop(self) -> None:
        with self._cond:
            self._stopped = True
            sinks = list(self._sinks.values())
            self._sinks.clear()
            self._events.clear()
            self._cond.notify_all()
        for sink in sinks:
            sink.close()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2)


# ---------------------------------------------------------------------------
# JS → Python: UnifiedApi
# ---------------------------------------------------------------------------
def _serializable(result: Any) -> Any:
    """pywebview 는 반환값을 json.dumps 로 보낸다. 직렬화할 수 없는 값은 Eel 처럼 안전하게 바꾼다."""
    try:
        json.dumps(result)
        return result
    except (TypeError, ValueError):
        return json.loads(json.dumps(result, default=_json_default))


def _method_for(name: str, func: Callable[..., Any]) -> Callable[..., Any]:
    def method(self, *args):
        return _serializable(func(*args))
    method.__name__ = name
    method.__qualname__ = f"UnifiedApi.{name}"
    method.__doc__ = getattr(func, "__doc__", None)
    return method


def _public_methods(obj: Any) -> Dict[str, Callable[..., Any]]:
    methods = {}
    for attr in dir(obj):
        if attr.startswith("_"):
            continue
        value = getattr(obj, attr, None)
        if callable(value) and not isinstance(value, type):
            methods[attr] = value
    return methods


def compose_api(functions: Dict[str, Callable[..., Any]], *extra_objects: Any) -> Any:
    """@rpc.expose 함수와 추가 API 객체(EdgeWidgetApi 등)의 공개 메서드를 한 객체로 합친다.

    pywebview 는 js_api 객체의 공개 메서드를 JS 에 노출한다(`pywebview.api.<name>`). 이름이 겹치면 ValueError.
    """
    namespace: Dict[str, Any] = {"__doc__": "pywebview js_api: rpc.expose 함수 + 위젯 API"}
    owners: Dict[str, str] = {}
    for name, func in functions.items():
        namespace[name] = _method_for(name, func)
        owners[name] = "rpc.expose"
    for obj in extra_objects:
        label = type(obj).__name__
        for name, bound in _public_methods(obj).items():
            if name in owners:
                raise ValueError(f'API 이름 "{name}" 이 {owners[name]} 와 {label} 에서 겹친다')
            namespace[name] = _method_for(name, bound)
            owners[name] = label
    return type("UnifiedApi", (), namespace)()


# ---------------------------------------------------------------------------
# 어댑터
# ---------------------------------------------------------------------------
class WebviewAdapter(RpcAdapter):
    name = "webview2"

    def __init__(self, dispatcher: Optional[PushDispatcher] = None):
        self.web_dir: Optional[str] = None
        self._functions: Dict[str, Callable[..., Any]] = {}
        self._lock = threading.Lock()
        self.dispatcher = dispatcher or PushDispatcher()

    def init(self, web_dir: str) -> None:
        self.web_dir = web_dir

    def expose(self, name: str, func: Callable[..., Any]) -> None:
        with self._lock:
            self._functions[name] = func

    def function_names(self) -> List[str]:
        with self._lock:
            return sorted(self._functions)

    def build_api(self, *extra_objects: Any) -> Any:
        """모든 창이 공유할 js_api 객체. 위젯 창용 EdgeWidgetApi 같은 추가 API 를 같이 합친다."""
        with self._lock:
            functions = dict(self._functions)
        return compose_api(functions, *extra_objects)

    def emit(self, name: str, args: Sequence[Any]) -> bool:
        return self.dispatcher.emit(name, args)

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def http_route(self, path: str, methods: List[str], options: Dict[str, Any]) -> Callable[[Callable], Callable]:
        # 라우트는 core/http_server.py 가 rpc 레지스트리에서 재생한다.
        return lambda func: func

    def http_plugin(self, plugin: Any) -> None:
        pass  # core/http_server.py 가 rpc 레지스트리에서 설치한다.

    def attach_window(self, window: Any, name: str = "window") -> None:
        """push 를 받을 창(메인/위젯)을 등록한다. 창이 닫히면 자동으로 빠진다."""
        self.dispatcher.attach(window, name)

    def detach_window(self, window: Any) -> None:
        self.dispatcher.detach(window)

    def start(self, page: str, **options: Any) -> None:
        raise NotImplementedError("webview2 모드의 창 생성과 수명은 core/window_manager.py(Task 16)가 맡는다")

    def show(self, page: str) -> None:
        raise NotImplementedError("webview2 모드의 창 표시는 core/window_manager.py(Task 16)가 맡는다")
