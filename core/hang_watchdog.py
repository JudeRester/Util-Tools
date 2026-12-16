"""
core/hang_watchdog.py - webview2 모드 멈춤 진단

메인/위젯 창은 한 UI 스레드를 공유한다. 이 스레드가 멈추면 앱 전체가 "응답 없음"이 된다.
원인을 남기기 위해 두 가지를 감시하고, 걸리면 모든 스레드의 Python 스택을 DATA_DIR/logs/hang_*.txt 에 쓴다.

  1. UI 스레드 멈춤: 감시 창(메인/위젯)이 IsHungAppWindow 를 HUNG_SECONDS 이상 계속 돌려주면 덤프한다.
  2. Python 전체 멈춤(GIL 을 누가 놓지 않는 경우): 감시 스레드가 하트비트로 faulthandler.dump_traceback_later 를 계속 미룬다.
     하트비트가 STALL_SECONDS 동안 돌지 못하면 GIL 없이 도는 faulthandler 의 C 스레드가 덤프한다.
한 번의 멈춤마다 최대 MAX_DUMPS 번까지만 쓴다. 감시는 앱 동작을 바꾸지 않는다.
"""
from __future__ import annotations

import ctypes
import datetime
import faulthandler
import os
import sys
import threading
import time
from typing import Callable, Iterable, Optional

HUNG_SECONDS = 5.0
STALL_SECONDS = 20.0
POLL_SECONDS = 1.0
MAX_DUMPS = 3


class HangWatchdog:
    def __init__(self, log_dir: str, hwnds: Callable[[], Iterable[int]], hung_seconds: float = HUNG_SECONDS,
                 stall_seconds: float = STALL_SECONDS, poll_seconds: float = POLL_SECONDS, max_dumps: int = MAX_DUMPS,
                 is_hung: Optional[Callable[[int], bool]] = None):
        self.log_dir = log_dir
        self._hwnds = hwnds
        self.hung_seconds = hung_seconds
        self.stall_seconds = stall_seconds
        self.poll_seconds = poll_seconds
        self.max_dumps = max_dumps
        self._is_hung = is_hung or (lambda h: bool(ctypes.windll.user32.IsHungAppWindow(h)))
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._stall_file = None
        self.dumps = []

    # -- 파일 -------------------------------------------------------------
    def _path(self, kind: str) -> str:
        os.makedirs(self.log_dir, exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        return os.path.join(self.log_dir, f"hang_{kind}_{stamp}_{os.getpid()}.txt")

    def dump(self, reason: str) -> str:
        path = self._path("ui")
        with open(path, "w", encoding="utf-8") as f:
            f.write(f"{datetime.datetime.now().isoformat()} {reason}\n")
            f.write(f"threads: {', '.join(t.name for t in threading.enumerate())}\n\n")
            f.flush()
            faulthandler.dump_traceback(file=f, all_threads=True)
        self.dumps.append(path)
        return path

    def _arm_stall_dump(self) -> None:
        if self._stall_file is None:
            self._stall_file = open(self._path("stall"), "w", encoding="utf-8")
            self._stall_file.write("Python 이 멈췄을 때 faulthandler 가 아래에 모든 스레드 스택을 쓴다. 비어 있으면 멈춤이 없었다.\n")
            self._stall_file.flush()
        faulthandler.dump_traceback_later(self.stall_seconds, repeat=False, file=self._stall_file, exit=False)

    # -- 감시 -------------------------------------------------------------
    def _run(self) -> None:
        hung_since = None
        dumped_this_episode = 0
        while not self._stop.wait(self.poll_seconds):
            self._arm_stall_dump()
            try:
                hung = any(self._is_hung(h) for h in self._hwnds() if h)
            except Exception:
                hung = False
            if not hung:
                hung_since, dumped_this_episode = None, 0
                continue
            hung_since = hung_since or time.monotonic()
            if time.monotonic() - hung_since >= self.hung_seconds and dumped_this_episode < self.max_dumps:
                try:
                    self.dump(f"UI 스레드 응답 없음 {time.monotonic() - hung_since:.1f}s")
                except Exception as exc:  # noqa: BLE001
                    print(f"[HangWatchdog] 덤프 실패: {exc}", file=sys.stderr)
                dumped_this_episode += 1
                hung_since = time.monotonic()   # 다음 덤프는 다시 hung_seconds 뒤

    def start(self) -> None:
        if self._thread is not None:
            return
        self._arm_stall_dump()
        self._thread = threading.Thread(target=self._run, name="UtilToolsHangWatchdog", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        try:
            faulthandler.cancel_dump_traceback_later()
        except Exception:
            pass
        thread, self._thread = self._thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2)
        stall, self._stall_file = self._stall_file, None
        if stall is not None:
            try:
                stall.close()
                if os.path.getsize(stall.name) < 200:   # 안내 문구만 있으면(멈춤 없음) 지운다
                    os.remove(stall.name)
            except OSError:
                pass


def native_hwnd(window) -> Optional[int]:
    """pywebview 창의 HWND. 아직 만들어지지 않았거나 닫혔으면 None."""
    try:
        native = getattr(window, "native", None)
        handle = getattr(native, "Handle", None) if native is not None else None
        if handle is None:
            return None
        return int(handle.ToInt64()) if hasattr(handle, "ToInt64") else int(handle)
    except Exception:
        return None
