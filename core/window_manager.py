"""
core/window_manager.py - webview2 모드의 창 생성과 수명

  메인 창      닫으면 파괴한다(렌더러 메모리 해제). 트레이/위젯/두 번째 실행이 show_main() 을 부르면 다시 만든다.
               이미 있으면 복원하고 앞으로 가져온다. 메인 창은 언제나 최대 1개다.
  수명 소유자  pywebview 는 마지막 창이 닫히면 GUI 루프를 끝낸다. 위젯 창이 있으면 위젯이 앱 수명을 유지하고,
               위젯이 꺼져 있거나 만들지 못했으면 숨김 앵커 창을 하나 둔다(Task 13 PoC 5절: 프로세스 1개, 약 55MB).
  종료/재시작  shutdown() 이 메인과 앵커를 파괴하고 이후 show_main() 을 막는다. 위젯은 EdgeWidgetManager.destroy() 가 닫는다.
               main.py 는 창을 모두 닫은 뒤에 세마포어를 놓으므로, 재시작으로 뜬 새 프로세스가 창을 만들 때 기존 창은 이미 없다.
  저장소       private_mode=False + storage_path=DATA_DIR/webview_profile. private_mode=True 와 storage_path 를 함께 쓰면
               종료 때 그 폴더가 지워지므로(PoC 4절) 막는다.

모든 창은 같은 js_api(UnifiedApi)를 쓰고, 만들 때마다 RPC 어댑터에 push 대상으로 붙인다(창이 닫히면 자동으로 빠진다).
"""
from __future__ import annotations

import logging
import os
import threading
from typing import Any, Callable, Dict, Optional

_log = logging.getLogger("UtilTools.WindowManager")

MAIN_TITLE = "Utility Toolkit"
ANCHOR_TITLE = "UtilTools_LifetimeAnchor"
MAIN_SIZE = (960, 680)
MAIN_MIN_SIZE = (720, 480)
ENV_TEST_MODE = "UTILTOOLS_TEST_MODE"
ENV_DEBUG_PORT = "UTILTOOLS_WEBVIEW_DEBUG_PORT"   # 테스트 전용: WebView2 원격 디버깅 포트(CDP)
ENV_BROWSER_DEBUG_PORT = "UTILTOOLS_BROWSER_DEBUG_PORT"   # 테스트 전용: Eel 모드 Chrome 창의 원격 디버깅 포트


def test_debug_port(env_name: str) -> Optional[int]:
    """UTILTOOLS_TEST_MODE=1 일 때만 env_name 의 포트를 돌려준다. 운영에서는 항상 None."""
    raw = os.environ.get(env_name, "").strip()
    if not raw or os.environ.get(ENV_TEST_MODE) != "1":
        return None
    return int(raw)


def configure_webview_debug_port(webview_module) -> Optional[int]:
    port = test_debug_port(ENV_DEBUG_PORT)
    settings = getattr(webview_module, "settings", None)
    if port is not None and settings is not None:
        settings["REMOTE_DEBUGGING_PORT"] = port
    return port


class WindowManagerError(RuntimeError):
    pass


def _closed_event(window: Any):
    events = getattr(window, "events", None)
    return getattr(events, "closed", None)


class WindowManager:
    def __init__(self, main_url: str, js_api: Any, attach: Callable[[Any, str], None],
                 webview_module: Any = None, main_title: str = MAIN_TITLE, main_size=MAIN_SIZE):
        if webview_module is None:
            import webview as webview_module  # noqa: N813
        self.webview = webview_module
        self.main_url = main_url
        self.js_api = js_api
        self._attach = attach
        self.main_title = main_title
        self.main_size = main_size
        self._lock = threading.RLock()
        self._main: Optional[Any] = None
        self._anchor: Optional[Any] = None
        self._widget: Optional[Any] = None
        self._closing = False
        self.main_created_count = 0

    # -- 상태 -------------------------------------------------------------
    @property
    def main_window(self) -> Optional[Any]:
        return self._main

    @property
    def anchor_window(self) -> Optional[Any]:
        return self._anchor

    @property
    def closing(self) -> bool:
        return self._closing

    # -- 메인 창 ----------------------------------------------------------
    def _create_main_locked(self) -> Any:
        width, height = self.main_size
        window = self.webview.create_window(
            self.main_title, url=self.main_url, js_api=self.js_api,
            width=width, height=height, min_size=MAIN_MIN_SIZE, background_color="#0f0f1a", text_select=True)
        self._main = window
        self.main_created_count += 1
        closed = _closed_event(window)
        if closed is not None:
            closed += lambda *a, **k: self._on_main_closed(window)
        self._attach(window, "main")
        return window

    def _on_main_closed(self, window: Any) -> None:
        with self._lock:
            if self._main is window:
                self._main = None

    def show_main(self) -> Optional[Any]:
        """메인 창이 없으면 만들고, 있으면 복원해서 앞으로 가져온다. 종료 중이면 아무것도 하지 않는다."""
        with self._lock:
            if self._closing:
                return None
            window = self._main
            if window is None:
                return self._create_main_locked()
        for action in ("restore", "show"):
            try:
                getattr(window, action)()
            except Exception as exc:  # noqa: BLE001  닫히는 중인 창이면 새로 만든다
                _log.debug("main window %s failed: %s", action, exc)
                with self._lock:
                    if self._main is window:
                        self._main = None
                    if self._closing:
                        return None
                    return self._create_main_locked()
        return window

    # -- 수명 소유자 ------------------------------------------------------
    def set_widget(self, window: Optional[Any]) -> None:
        """위젯 창(앱 수명 소유자)을 알린다. None 이면 위젯 없이 동작하므로 앵커를 만든다."""
        with self._lock:
            self._widget = window
            if window is not None:
                self._attach(window, "widget")
                closed = _closed_event(window)
                if closed is not None:
                    closed += lambda *a, **k: self._on_widget_closed(window)

    def _on_widget_closed(self, window: Any) -> None:
        with self._lock:
            if self._widget is window:
                self._widget = None
            if not self._closing:
                # 위젯이 예기치 않게 닫혀도 앱(트레이)이 살아 있게 한다. 메인 창이 마지막 창이면 곧바로 앵커를 둔다.
                self._ensure_anchor_locked()

    def _ensure_anchor_locked(self) -> Any:
        if self._anchor is None:
            self._anchor = self.webview.create_window(ANCHOR_TITLE, html="<!doctype html><title>anchor</title>",
                                                      hidden=True, width=200, height=100)
            closed = _closed_event(self._anchor)
            anchor = self._anchor
            if closed is not None:
                closed += lambda *a, **k: self._on_anchor_closed(anchor)
        return self._anchor

    def _on_anchor_closed(self, window: Any) -> None:
        with self._lock:
            if self._anchor is window:
                self._anchor = None

    def ensure_lifetime_owner(self) -> None:
        with self._lock:
            if self._widget is None:
                self._ensure_anchor_locked()

    # -- 종료 -------------------------------------------------------------
    def shutdown(self) -> None:
        """메인 창과 앵커를 파괴한다. 여러 번 불러도 된다. 이후 show_main() 은 아무것도 하지 않는다."""
        with self._lock:
            self._closing = True
            windows = [w for w in (self._main, self._anchor) if w is not None]
            self._main = None
            self._anchor = None
        for window in windows:
            try:
                window.destroy()
            except Exception as exc:  # noqa: BLE001
                _log.debug("destroy failed: %s", exc)

    # -- GUI 루프 ---------------------------------------------------------
    @staticmethod
    def start_options(storage_path: str, private_mode: bool = False, debug: bool = False) -> Dict[str, Any]:
        if private_mode and storage_path:
            raise WindowManagerError("private_mode=True 와 storage_path 를 함께 쓰면 종료 때 저장소 폴더가 삭제된다")
        if not storage_path:
            raise WindowManagerError("storage_path 가 필요하다(DATA_DIR/webview_profile)")
        return {"gui": "edgechromium", "private_mode": bool(private_mode), "storage_path": storage_path, "debug": bool(debug)}

    def configure_debug_port(self) -> Optional[int]:
        """테스트 모드에서만 WebView2 원격 디버깅 포트를 연다(UTILTOOLS_WEBVIEW_DEBUG_PORT). 운영에서는 항상 끈다."""
        return configure_webview_debug_port(self.webview)

    def run(self, storage_path: str, debug: bool = False) -> None:
        """메인 스레드에서 호출한다. 모든 창이 닫힐 때까지 막힌다."""
        options = self.start_options(storage_path, private_mode=False, debug=debug)
        os.makedirs(storage_path, exist_ok=True)
        self.configure_debug_port()
        from core import webview_flags
        webview_flags.apply()   # NonBlockingOsClipboardReads 끄기(붙여넣기 멈춤 방지, core/webview_flags.py)
        self.webview.start(**options)
