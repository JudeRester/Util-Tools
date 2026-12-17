"""
Utility Toolkit - Single Instance Lock Manager (단일 인스턴스 잠금 관리자)

Windows 명명된 세마포어로 앱이 하나만 실행되게 하고, 두 번째 실행은 명명된 이벤트("창 열기")로 첫 번째 인스턴스에
메인 창을 열거나 앞으로 가져오라고 알린 뒤 끝난다.

인스턴스 이름 분리: 환경 변수 UTILTOOLS_INSTANCE_NAME 이 있으면 세마포어와 "창 열기" 이벤트 이름 둘 다에 같은 접미사를 붙인다.
테스트(UTILTOOLS_TEST_MODE=1)에서는 접미사가 반드시 있어야 하며(scripts/env_isolation.py 가 자동으로 정한다),
없으면 실행 중인 실제 앱과 이름이 겹치지 않도록 예외를 던진다.
"""
import ctypes
import os
import re
import sys
import threading
import time
from typing import Callable, Optional

BASE_SEMAPHORE_NAME = "Local\\UtilTools_SingleInstance_Semaphore"
BASE_OPEN_EVENT_NAME = "Local\\UtilTools_OpenMainWindow_Event"
SEMAPHORE_NAME = BASE_SEMAPHORE_NAME   # 하위 호환(접미사 없는 실제 앱 이름)
ENV_INSTANCE_NAME = "UTILTOOLS_INSTANCE_NAME"
ENV_TEST_MODE = "UTILTOOLS_TEST_MODE"
ERROR_ALREADY_EXISTS = 183
EVENT_MODIFY_STATE = 0x0002
SYNCHRONIZE = 0x00100000
WAIT_OBJECT_0 = 0
ASFW_ANY = 0xFFFFFFFF

# 재시작으로 띄워진 새 프로세스임을 알리는 환경 변수 (services/system_service.restart_app 이 설정)
ENV_RESTARTING = "UTILTOOLS_RESTARTING"
# 재시작 시 기존 프로세스가 세마포어를 놓을 때까지 기다리는 최대 시간(초)
RESTART_WAIT_SECONDS = 20.0

_SUFFIX_RE = re.compile(r"[^A-Za-z0-9_.-]")


class InstanceNameError(RuntimeError):
    pass


def instance_suffix(environ: Optional[dict] = None) -> str:
    environ = os.environ if environ is None else environ
    raw = (environ.get(ENV_INSTANCE_NAME) or "").strip()
    suffix = _SUFFIX_RE.sub("_", raw)[:64]
    if not suffix and environ.get(ENV_TEST_MODE) == "1":
        raise InstanceNameError(
            f"{ENV_TEST_MODE}=1 에서는 {ENV_INSTANCE_NAME} 가 필요합니다(실제 앱의 단일 인스턴스 이름과 겹치지 않게 하기 위함). "
            "scripts/env_isolation.bootstrap() 을 먼저 호출하세요.")
    return suffix


def semaphore_name(suffix: Optional[str] = None) -> str:
    suffix = instance_suffix() if suffix is None else suffix
    return f"{BASE_SEMAPHORE_NAME}_{suffix}" if suffix else BASE_SEMAPHORE_NAME


def open_event_name(suffix: Optional[str] = None) -> str:
    suffix = instance_suffix() if suffix is None else suffix
    return f"{BASE_OPEN_EVENT_NAME}_{suffix}" if suffix else BASE_OPEN_EVENT_NAME


def _kernel32():
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateSemaphoreW.restype = ctypes.c_void_p
    k.CreateSemaphoreW.argtypes = [ctypes.c_void_p, ctypes.c_long, ctypes.c_long, ctypes.c_wchar_p]
    k.CreateEventW.restype = ctypes.c_void_p
    k.CreateEventW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_wchar_p]
    k.OpenEventW.restype = ctypes.c_void_p
    k.OpenEventW.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_wchar_p]
    k.SetEvent.argtypes = [ctypes.c_void_p]
    k.WaitForSingleObject.restype = ctypes.c_uint32
    k.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    k.CloseHandle.argtypes = [ctypes.c_void_p]
    return k


class SingleInstanceManager:
    """Windows 명명된 세마포어 기반 단일 인스턴스 잠금과 "창 열기" 이벤트."""

    def __init__(self, name: Optional[str] = None, event_name: Optional[str] = None):
        self.name = name or semaphore_name()
        self.event_name = event_name or open_event_name()
        self.handle = None
        self.is_already_running = False
        self._event_handle = None
        self._listener: Optional[threading.Thread] = None
        self._stop = threading.Event()

    # -- 잠금 -------------------------------------------------------------
    def _try_acquire(self) -> bool:
        """True: 이 프로세스가 첫 인스턴스(잠금 획득). False: 이미 다른 인스턴스가 실행 중."""
        if sys.platform != "win32":
            return True
        try:
            kernel32 = _kernel32()
            handle = kernel32.CreateSemaphoreW(None, 1, 1, self.name)
            last_error = ctypes.get_last_error()
            if last_error == ERROR_ALREADY_EXISTS:
                self.is_already_running = True
                if handle:
                    kernel32.CloseHandle(handle)
                return False
            self.handle = handle
            return True
        except Exception as e:
            print(f"[SingleInstance] 세마포어 생성 실패: {e}", file=sys.stderr)
            return True

    def acquire(self, wait_seconds: float = 0.0, poll_interval: float = 0.1) -> bool:
        """잠금을 얻는다. wait_seconds > 0 이면 그 시간 동안 다시 시도한다(재시작 핸드오프)."""
        deadline = time.monotonic() + max(0.0, wait_seconds)
        while True:
            if self._try_acquire():
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(poll_interval)

    # -- "창 열기" 이벤트 (첫 인스턴스 쪽) ----------------------------------------
    def start_open_listener(self, on_open: Callable[[], None], poll_ms: int = 500) -> bool:
        """명명된 자동 리셋 이벤트를 만들고, 신호가 오면 on_open() 을 부르는 스레드를 시작한다."""
        if sys.platform != "win32" or self._listener is not None:
            return False
        kernel32 = _kernel32()
        handle = kernel32.CreateEventW(None, 0, 0, self.event_name)
        if not handle:
            return False
        self._event_handle = handle
        self._stop.clear()

        def run():
            while not self._stop.is_set():
                result = kernel32.WaitForSingleObject(handle, poll_ms)
                if result == WAIT_OBJECT_0 and not self._stop.is_set():
                    try:
                        on_open()
                    except Exception as exc:  # noqa: BLE001
                        print(f"[SingleInstance] 창 열기 처리 실패: {exc}", file=sys.stderr)

        self._listener = threading.Thread(target=run, name="UtilToolsOpenWindowListener", daemon=True)
        self._listener.start()
        return True

    def stop_open_listener(self) -> None:
        self._stop.set()
        listener, self._listener = self._listener, None
        if listener is not None and listener is not threading.current_thread():
            listener.join(timeout=2)
        handle, self._event_handle = self._event_handle, None
        if handle and sys.platform == "win32":
            try:
                _kernel32().CloseHandle(handle)
            except Exception:
                pass

    # -- 두 번째 인스턴스 쪽 ------------------------------------------------------
    def signal_existing(self) -> bool:
        """실행 중인 인스턴스의 "창 열기" 이벤트에 신호를 보낸다. 이벤트가 없으면(이전 버전 앱) False."""
        if sys.platform != "win32":
            return False
        try:
            kernel32 = _kernel32()
            handle = kernel32.OpenEventW(EVENT_MODIFY_STATE | SYNCHRONIZE, 0, self.event_name)
            if not handle:
                return False
            try:
                # 첫 인스턴스가 자기 창을 앞으로 가져올 수 있도록 포그라운드 권한을 넘긴다.
                try:
                    ctypes.windll.user32.AllowSetForegroundWindow(ASFW_ANY)
                except Exception:
                    pass
                return bool(kernel32.SetEvent(handle))
            finally:
                kernel32.CloseHandle(handle)
        except Exception as e:
            print(f"[SingleInstance] 창 열기 신호 실패: {e}", file=sys.stderr)
            return False

    def activate_existing_window(self):
        """이미 실행 중인 인스턴스의 메인 창을 열거나 앞으로 가져온다.

        "창 열기" 이벤트를 먼저 쓰고, 이벤트가 없는 이전 버전 앱이면 창 제목으로 찾는다.
        """
        if sys.platform != "win32":
            return False
        if self.signal_existing():
            return True
        try:
            user32 = ctypes.windll.user32
            hwnd = user32.FindWindowW(None, "Utility Toolkit") or user32.FindWindowW(None, "Util-Tools")
            if hwnd:
                SW_RESTORE = 9
                user32.ShowWindow(hwnd, SW_RESTORE)
                user32.SetForegroundWindow(hwnd)
                return True
            MB_ICONINFORMATION = 0x40
            MB_SETFOREGROUND = 0x10000
            user32.MessageBoxW(
                0,
                "Util-Tools가 이미 백그라운드(시스템 트레이)에서 실행 중입니다.\n\n작업 표시줄 오른쪽 아래 트레이 아이콘을 눌러 창을 열 수 있습니다.",
                "Util-Tools 실행 중",
                MB_ICONINFORMATION | MB_SETFOREGROUND
            )
            return True
        except Exception as e:
            print(f"[SingleInstance] 창 활성화 실패: {e}", file=sys.stderr)
            return False

    def release(self):
        """"창 열기" 리스너를 멈추고 세마포어를 놓는다."""
        self.stop_open_listener()
        if self.handle and sys.platform == "win32":
            try:
                _kernel32().CloseHandle(self.handle)
            except Exception:
                pass
        self.handle = None


# 프로세스 전역 인스턴스
_instance_manager = None


def get_single_instance() -> SingleInstanceManager:
    global _instance_manager
    if _instance_manager is None:
        _instance_manager = SingleInstanceManager()
    return _instance_manager
