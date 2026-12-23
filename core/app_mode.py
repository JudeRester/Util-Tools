"""
core/app_mode.py - 실행 모드 확인

실행 모드는 webview2 하나다(Eel 모드는 Task 19 에서 제거). 이 모듈은 기존 바로가기/재시작 인자 호환을 위해 남겨 둔다.
  - `--mode=webview2` 와 `UTILTOOLS_RPC_ADAPTER=webview2` 는 그대로 받는다.
  - `--mode=eel` 등 다른 값은 ModeError(무엇이 바뀌었는지 알려 준다).
main.py 가 다른 core/services 모듈보다 먼저 호출해 UTILTOOLS_RPC_ADAPTER 를 정한다. 표준 라이브러리만 임포트한다.
"""
from __future__ import annotations

import os
from typing import Optional, Sequence

ENV_ADAPTER = "UTILTOOLS_RPC_ADAPTER"   # core.rpc.ADAPTER_ENV 와 같은 이름(여기서 core.rpc 를 임포트하지 않으려고 중복 정의)
MODES = ("webview2",)
DEFAULT_MODE = "webview2"
REMOVED_MODES = {"eel": "Eel 모드는 제거되었습니다. --mode 인자 없이 실행하세요."}


class ModeError(ValueError):
    pass


def _normalize(value: str, source: str) -> str:
    mode = (value or "").strip().lower()
    if mode in REMOVED_MODES:
        raise ModeError(f"{source}={value!r}: {REMOVED_MODES[mode]}")
    if mode not in MODES:
        raise ModeError(f"{source} 값은 {'|'.join(MODES)} 여야 합니다: {value!r}")
    return mode


def parse_mode(argv: Sequence[str], environ: Optional[dict] = None) -> str:
    environ = os.environ if environ is None else environ
    args = list(argv)
    for index, arg in enumerate(args):
        if arg.startswith("--mode="):
            return _normalize(arg.split("=", 1)[1], "--mode")
        if arg == "--mode":
            if index + 1 >= len(args):
                raise ModeError("--mode 다음에 값이 필요합니다 (webview2)")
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
