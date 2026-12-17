"""
core/app_mode.py - 실행 모드(--mode=eel|webview2) 선택

main.py 가 다른 core/services 모듈보다 먼저 호출한다. RPC 어댑터는 처음 rpc.expose 가 불릴 때(서비스 임포트 시) 정해지므로,
그 전에 UTILTOOLS_RPC_ADAPTER 를 설정해야 webview2 모드에서 eel 이 임포트되지 않는다.
이 모듈은 표준 라이브러리만 임포트한다.

우선순위: 명령행 --mode → 환경 변수 UTILTOOLS_RPC_ADAPTER → 기본값 webview2(Task 18 에서 전환, Eel 은 --mode=eel 로 Task 19 까지 남긴다).
재시작(restart_app)은 같은 argv 와 환경으로 새 프로세스를 띄우므로 모드가 유지된다.
"""
from __future__ import annotations

import os
from typing import Optional, Sequence

ENV_ADAPTER = "UTILTOOLS_RPC_ADAPTER"   # core.rpc.ADAPTER_ENV 와 같은 이름(여기서 core.rpc 를 임포트하지 않으려고 중복 정의)
MODES = ("eel", "webview2")
DEFAULT_MODE = "webview2"


class ModeError(ValueError):
    pass


def _normalize(value: str, source: str) -> str:
    mode = (value or "").strip().lower()
    if mode not in MODES:
        raise ModeError(f"{source} 값은 {'|'.join(MODES)} 중 하나여야 합니다: {value!r}")
    return mode


def parse_mode(argv: Sequence[str], environ: Optional[dict] = None) -> str:
    environ = os.environ if environ is None else environ
    args = list(argv)
    for index, arg in enumerate(args):
        if arg.startswith("--mode="):
            return _normalize(arg.split("=", 1)[1], "--mode")
        if arg == "--mode":
            if index + 1 >= len(args):
                raise ModeError("--mode 다음에 값이 필요합니다 (eel|webview2)")
            return _normalize(args[index + 1], "--mode")
    env_value = environ.get(ENV_ADAPTER, "")
    if env_value.strip():
        return _normalize(env_value, ENV_ADAPTER)
    return DEFAULT_MODE


def apply_mode(mode: str, environ: Optional[dict] = None) -> str:
    environ = os.environ if environ is None else environ
    mode = _normalize(mode, "mode")
    environ[ENV_ADAPTER] = mode
    return mode


def select_mode(argv: Sequence[str]) -> str:
    """argv/환경에서 모드를 정하고 환경 변수에 반영한다."""
    return apply_mode(parse_mode(argv))
