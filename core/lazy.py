"""
core/lazy.py - 지연 임포트 프록시

무거운 외부 패키지(av, ctranslate2, faster_whisper, sherpa_onnx, winocr, winrt 등)를 서비스 모듈 임포트 시점이 아니라
처음 사용하는 시점에 불러온다. 모듈 전역 이름은 그대로 유지되므로 사용처 코드와
`unittest.mock.patch("services.xxx.WhisperModel")` 같은 패치 대상 경로는 변경되지 않는다.

사용법 (로더 함수 안에 실제 import 문을 둔다):

    def _load_av():
        import av
        return av

    av = LazyImport(_load_av, "av")
    av.open(path)          # 이 시점에 처음 임포트

로더에 import 문을 직접 쓰는 이유: PyInstaller 는 문자열 기반 importlib.import_module("av") 를 정적 분석으로 찾지 못해
배포 빌드에서 패키지가 누락된다. 함수 본문의 import 문은 정적 분석에 잡힌다.

밑줄(_)로 시작하는 이름은 대상으로 전달하지 않는다. 공개 API 만 프록시한다.

임포트 실패는 캐시하지 않는다. 설치 오류가 수정되면 다음 접근에서 다시 시도한다.
"""
from __future__ import annotations

import threading
from typing import Any, Callable, Dict, List, Optional

_UNSET = object()
_registry: List["LazyImport"] = []
_registry_lock = threading.Lock()


class LazyImport:
    """첫 속성 접근 또는 호출 시 대상을 불러오는 투명 프록시 (모듈, 클래스, 함수에 사용)."""

    def __init__(self, loader: Callable[[], Any], name: str):
        self._loader = loader
        self._name = name
        self._target = _UNSET
        self._lock = threading.Lock()
        with _registry_lock:
            _registry.append(self)

    @property
    def is_loaded(self) -> bool:
        return self._target is not _UNSET

    def _resolve(self) -> Any:
        target = self._target
        if target is _UNSET:
            with self._lock:
                if self._target is _UNSET:
                    self._target = self._loader()
                target = self._target
        return target

    def __getattr__(self, attr: str) -> Any:
        # 밑줄로 시작하는 이름은 대상에 전달하지 않는다. mock.patch/inspect/copy 같은 도구가
        # __wrapped__, _is_coroutine_marker 등을 탐색하다가 무거운 임포트를 일으키는 것을 막는다.
        if attr.startswith("_"):
            raise AttributeError(attr)
        return getattr(self._resolve(), attr)

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        target = self._resolve()
        # 빈 **kwargs 도 일부 C 확장(WinRT 프로젝션의 생성자 등)은 "keyword arguments not supported" 로 거부한다.
        # 키워드 인자가 있을 때만 전달해 직접 호출(Language("en-US"))과 같은 호출 형태를 유지한다.
        if kwargs:
            return target(*args, **kwargs)
        return target(*args)

    def __repr__(self) -> str:
        state = "loaded" if self.is_loaded else "not loaded"
        return f"<LazyImport {self._name} ({state})>"


def registered() -> List[LazyImport]:
    """지금까지 생성된 모든 LazyImport."""
    with _registry_lock:
        return list(_registry)


def resolve_all() -> Dict[str, Optional[str]]:
    """등록된 모든 프록시를 실제로 불러와 설치 상태를 점검한다.

    반환값: {이름: None(성공) 또는 오류 문자열}. 무결성 검증에서 의존 패키지 누락을 찾는 용도다.
    """
    results: Dict[str, Optional[str]] = {}
    for proxy in registered():
        try:
            proxy._resolve()
            results[proxy._name] = None
        except Exception as exc:  # ImportError 외에 네이티브 DLL 로딩 오류(OSError 등)도 포함
            results[proxy._name] = f"{type(exc).__name__}: {exc}"
    return results
