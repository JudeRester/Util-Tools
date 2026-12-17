"""
core/rpc_eel.py - core.rpc의 Eel 어댑터

프로젝트에서 `import eel`은 이 파일에만 둔다. Eel 제거 시 이 파일을 삭제하고
WebView2 어댑터로 교체한다.

Eel 동작에 대한 전제 (eel 0.18.2 소스 기준):
- eel.init()은 JS 파일의 eel.expose(...)를 스캔해 같은 이름의 Python 측 함수를 만든다.
  클라이언트가 연결되기 전에는 호출이 _mock_queue에 쌓이고, 연결 후에는 연결된 웹소켓으로 즉시 전송된다.
- eel.<js_fn>(...)이 반환하는 함수를 인자 없이 호출하면 JS 응답을 최대 _js_result_timeout(기본 10초)
  기다린다. 연결된 창이 없을 때 이 호출은 10초 동안 스레드를 붙잡는다.
- 반환 함수를 호출하지 않으면 JS 응답이 _call_return_values에 남고(누수),
  연결된 클라이언트가 없는데 콜백을 등록하면 _call_return_callbacks에 남는다(누수).
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Sequence

import eel

from core.rpc import RpcAdapter


def _discard_result(*_args: Any) -> None:
    """JS 응답 값을 소비만 하고 버린다 (Eel이 응답을 보관하지 않도록 콜백으로 등록)."""


class EelAdapter(RpcAdapter):
    name = "eel"

    def init(self, web_dir: str) -> None:
        eel.init(web_dir)

    def expose(self, name: str, func: Callable[..., Any]) -> None:
        eel.expose(name)(func)

    def emit(self, name: str, args: Sequence[Any]) -> bool:
        push = getattr(eel, name, None)
        if push is None:
            return False

        # 연결된 웹소켓이 있을 때만 응답 콜백을 등록한다.
        # 없으면 응답이 오지 않으므로 콜백이 영구히 남는다.
        has_client = bool(getattr(eel, "_websockets", None))
        pending = push(*args)  # 전송(또는 연결 전 큐 적재)만 수행하고 응답은 기다리지 않는다
        if has_client and callable(pending):
            pending(_discard_result)
        return has_client

    def sleep(self, seconds: float) -> None:
        eel.sleep(seconds)

    def http_route(self, path: str, methods: List[str], options: Dict[str, Any]) -> Callable[[Callable], Callable]:
        return eel.btl.route(path, method=methods, **options)

    def http_plugin(self, plugin: Any) -> None:
        eel.btl.install(plugin)

    def start(self, page: str, **options: Any) -> None:
        try:
            eel.start(page, **options)
        except EnvironmentError:
            # 브라우저(chrome) 미설치 시 edge -> 시스템 기본 브라우저 순으로 대체
            try:
                eel.start(page, **{**options, "mode": "edge"})
            except Exception:
                eel.start(page, **{**options, "mode": "default"})

    def show(self, page: str) -> None:
        eel.show(page)
