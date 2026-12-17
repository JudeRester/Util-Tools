"""
core/lifecycle.py - 서비스 수명 주기(init/shutdown) 호출

서비스 모듈은 임포트만으로 스레드를 띄우거나 DB/디렉토리를 만들지 않는다. 그런 작업은 모듈이 제공하는
`init()` 에서 수행하고, 종료 시 `shutdown()` 으로 정리한다. 이 모듈은 그 훅을 정해진 순서로 호출한다.

규약:
- `init()` 은 멱등해야 한다. 두 번 호출해도 스레드나 리소스가 중복 생성되지 않는다.
- `shutdown()` 은 블로킹하지 않는다. 스레드 종료를 신호하고 반환한다.
- 두 함수는 모듈에 없어도 된다. 없으면 건너뛴다.

호출 대상과 순서는 core.modules 의 로더가 결정한다(코어 모듈 먼저, 의존성 순서). shutdown 은 역순이다.
"""
from __future__ import annotations

import importlib
import sys
import threading
from typing import Callable, Iterable, List, Optional


def _resolve_modules(modules: Optional[Iterable[str]]) -> List[str]:
    """명시한 서비스 이름 목록, 없으면 모듈 로더가 로드한 서비스를 로드 순서대로 사용한다."""
    if modules is not None:
        return list(modules)
    import core.modules as module_loader
    return list(module_loader.load_modules().loaded_services)


def _log(level: str, message: str, exc: BaseException = None) -> None:
    try:
        import core.logger as logger
        if level == "error":
            logger.log_error("Lifecycle", message, exc=exc)
        else:
            logger.log_info("Lifecycle", message)
    except Exception:
        pass


def init_services(modules: Optional[Iterable[str]] = None) -> List[str]:
    """각 모듈의 init() 을 순서대로 호출한다. 초기화한 모듈 이름 목록을 반환한다.

    init() 이 실패하면 예외를 그대로 전파한다. 임포트 시점에 실행되던 기존 동작(실패 시 앱이 기동하지 않음)과 같다.
    """
    initialized: List[str] = []
    for name in _resolve_modules(modules):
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


def shutdown_services(modules: Optional[Iterable[str]] = None) -> List[str]:
    """각 모듈의 shutdown() 을 init 의 역순으로 호출한다. 실패는 기록만 하고 다음 모듈을 계속 정리한다."""
    stopped: List[str] = []
    for name in reversed(_resolve_modules(modules)):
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


def run_once(func: Callable[[], None], wait_timeout: float = 60.0) -> Callable[[], None]:
    """func 를 최초 1회만 실행하는 함수를 돌려준다(스레드 안전). func 가 예외를 던져도 다시 실행하지 않는다.

    종료 처리는 트레이 on_exit 와 main() 의 finally 양쪽에서 불린다. 재시작 중에는 세마포어가 먼저 풀려
    새 프로세스가 DB 를 열기 시작하므로, 두 번째 실행이 wal_checkpoint/임시 폴더 삭제를 되풀이하면 안 된다.

    다른 스레드의 두 번째 호출은 첫 실행이 끝날 때까지(최대 wait_timeout 초) 기다렸다가 돌아온다.
    그래야 main() 이 webview.start() 반환 직후 프로세스를 끝내 버려 진행 중인 정리(WAL 체크포인트, 세마포어 해제)가
    잘리지 않는다. 같은 스레드에서 다시 부르면(재진입) 기다리지 않고 바로 돌아온다.
    """
    lock = threading.Lock()
    done = threading.Event()
    state = {"started": False, "owner": None}

    def wrapper() -> None:
        with lock:
            first = not state["started"]
            if first:
                state["started"] = True
                state["owner"] = threading.get_ident()
            owner = state["owner"]
        if not first:
            if owner != threading.get_ident():
                done.wait(wait_timeout)
            return
        try:
            func()
        finally:
            done.set()

    return wrapper
