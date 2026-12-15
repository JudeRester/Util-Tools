"""
core/lifecycle.py - 서비스 수명 주기(init/shutdown) 호출

서비스 모듈은 임포트만으로 스레드를 띄우거나 DB/디렉토리를 만들지 않는다. 그런 작업은 모듈이 제공하는
`init()` 에서 수행하고, 종료 시 `shutdown()` 으로 정리한다. 이 모듈은 그 훅을 정해진 순서로 호출한다.

규약:
- `init()` 은 멱등해야 한다. 두 번 호출해도 스레드나 리소스가 중복 생성되지 않는다.
- `shutdown()` 은 블로킹하지 않는다. 스레드 종료를 신호하고 반환한다.
- 두 함수는 모듈에 없어도 된다. 없으면 건너뛴다.

Task 6 의 모듈 로더가 도입되기 전까지 `main.py` 가 이 모듈로 명시적으로 호출한다.
"""
from __future__ import annotations

import importlib
import sys
from typing import Iterable, List

# init 순서. shutdown 은 역순으로 호출한다.
# DB 를 가장 먼저 초기화하고, DB 를 읽는 데몬/워커는 그 뒤에 기동한다.
LIFECYCLE_MODULES = (
    "services.db_service",
    "services.whisper_service",
    "services.ocr_service",
    "services.calendar_service",
    "services.imap_service",
    "services.stock_service",
)


def _log(level: str, message: str, exc: BaseException = None) -> None:
    try:
        import core.logger as logger
        if level == "error":
            logger.log_error("Lifecycle", message, exc=exc)
        else:
            logger.log_info("Lifecycle", message)
    except Exception:
        pass


def init_services(modules: Iterable[str] = LIFECYCLE_MODULES) -> List[str]:
    """각 모듈의 init() 을 순서대로 호출한다. 초기화한 모듈 이름 목록을 반환한다.

    init() 이 실패하면 예외를 그대로 전파한다. 임포트 시점에 실행되던 기존 동작(실패 시 앱이 기동하지 않음)과 같다.
    """
    initialized: List[str] = []
    for name in modules:
        module = importlib.import_module(name)
        hook = getattr(module, "init", None)
        if not callable(hook):
            continue
        try:
            hook()
        except Exception as exc:
            _log("error", f"{name}.init() 실패: {exc}", exc=exc)
            raise
        initialized.append(name)
        _log("info", f"{name}.init() 완료")
    return initialized


def shutdown_services(modules: Iterable[str] = LIFECYCLE_MODULES) -> List[str]:
    """각 모듈의 shutdown() 을 init 의 역순으로 호출한다. 실패는 기록만 하고 다음 모듈을 계속 정리한다."""
    stopped: List[str] = []
    for name in reversed(list(modules)):
        module = sys.modules.get(name)
        if module is None:  # 로드되지 않은 모듈은 정리할 것이 없다
            continue
        hook = getattr(module, "shutdown", None)
        if not callable(hook):
            continue
        try:
            hook()
            stopped.append(name)
        except Exception as exc:
            _log("error", f"{name}.shutdown() 실패: {exc}", exc=exc)
    return stopped
