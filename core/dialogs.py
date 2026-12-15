"""
core/dialogs.py - 네이티브 파일/폴더 선택 대화상자 단일 진입점

서비스 모듈은 tkinter 를 직접 임포트하지 않고 이 모듈의 함수만 사용한다.
백엔드를 교체할 수 있어, WebView2 전환 시 서비스 코드를 바꾸지 않고 pywebview 대화상자 등으로 바꿀 수 있다.

API (tkinter 의 filedialog 와 같은 인자/반환 규약):
    open_file(title, filetypes, initialdir)                      -> str          취소 시 ""
    open_files(title, filetypes, initialdir)                     -> tuple[str]   취소 시 ()
    save_file(title, initialfile, defaultextension, filetypes, initialdir) -> str 취소 시 ""
    pick_folder(title, initialdir)                               -> str          취소 시 ""

filetypes 는 tkinter 형식인 [(설명, 패턴), ...] 이다. 패턴은 "*.png" 또는 "*.png;*.jpg" 또는 "*.png *.jpg".
"""
from __future__ import annotations

import threading
from typing import List, Optional, Sequence, Tuple

FileTypes = Optional[Sequence[Tuple[str, str]]]


class DialogBackend:
    """대화상자 백엔드 인터페이스."""

    name = "base"

    def open_file(self, title: str, filetypes: FileTypes, initialdir: Optional[str]) -> str:
        raise NotImplementedError

    def open_files(self, title: str, filetypes: FileTypes, initialdir: Optional[str]) -> Tuple[str, ...]:
        raise NotImplementedError

    def save_file(self, title: str, initialfile: str, defaultextension: str,
                  filetypes: FileTypes, initialdir: Optional[str]) -> str:
        raise NotImplementedError

    def pick_folder(self, title: str, initialdir: Optional[str]) -> str:
        raise NotImplementedError


def _options(**kwargs) -> dict:
    """비어 있는 선택 인자는 tkinter 에 넘기지 않는다 (기본값 유지)."""
    return {key: value for key, value in kwargs.items() if value not in (None, "", ())}


class TkinterBackend(DialogBackend):
    """호출한 스레드에서 숨김 최상위 Tk 루트를 만들어 대화상자를 연다. 루트는 항상 파괴한다."""

    name = "tkinter"

    @staticmethod
    def _run(call):
        import tkinter as tk  # 함수 본문 임포트: PyInstaller 정적 분석에 잡히고, 사용하지 않으면 로드되지 않는다
        from tkinter import filedialog

        root = tk.Tk()
        try:
            root.withdraw()
            root.attributes("-topmost", True)
            return call(filedialog, root)
        finally:
            root.destroy()

    def open_file(self, title, filetypes, initialdir):
        opts = _options(title=title, filetypes=filetypes, initialdir=initialdir)
        return self._run(lambda fd, root: fd.askopenfilename(parent=root, **opts))

    def open_files(self, title, filetypes, initialdir):
        opts = _options(title=title, filetypes=filetypes, initialdir=initialdir)
        return tuple(self._run(lambda fd, root: fd.askopenfilenames(parent=root, **opts)) or ())

    def save_file(self, title, initialfile, defaultextension, filetypes, initialdir):
        opts = _options(title=title, initialfile=initialfile, defaultextension=defaultextension,
                        filetypes=filetypes, initialdir=initialdir)
        return self._run(lambda fd, root: fd.asksaveasfilename(parent=root, **opts))

    def pick_folder(self, title, initialdir):
        opts = _options(title=title, initialdir=initialdir)
        return self._run(lambda fd, root: fd.askdirectory(parent=root, **opts))


_lock = threading.Lock()
_backend: Optional[DialogBackend] = None


def get_backend() -> DialogBackend:
    global _backend
    with _lock:
        if _backend is None:
            _backend = TkinterBackend()
        return _backend


def set_backend(backend: Optional[DialogBackend]) -> None:
    """백엔드를 교체한다. None 이면 다음 사용 시 기본(tkinter) 백엔드로 돌아간다."""
    global _backend
    with _lock:
        _backend = backend


def open_file(title: str = "", filetypes: FileTypes = None, initialdir: Optional[str] = None) -> str:
    return get_backend().open_file(title, filetypes, initialdir) or ""


def open_files(title: str = "", filetypes: FileTypes = None, initialdir: Optional[str] = None) -> Tuple[str, ...]:
    return tuple(get_backend().open_files(title, filetypes, initialdir) or ())


def save_file(title: str = "", initialfile: str = "", defaultextension: str = "",
              filetypes: FileTypes = None, initialdir: Optional[str] = None) -> str:
    return get_backend().save_file(title, initialfile, defaultextension, filetypes, initialdir) or ""


def pick_folder(title: str = "", initialdir: Optional[str] = None) -> str:
    return get_backend().pick_folder(title, initialdir) or ""
