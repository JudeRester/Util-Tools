"""
core/dialogs.py - 파일 열기/저장, 폴더 선택 대화상자 단일 API

백엔드: pythonnet(pywebview 가 이미 번들) 의 Windows Forms 대화상자. tkinter 를 쓰지 않는다.
  open_file / open_files   System.Windows.Forms.OpenFileDialog (.Title, .Filter, .Multiselect)
  save_file                System.Windows.Forms.SaveFileDialog (.Title, .FileName, .DefaultExt, 덮어쓰기 확인)
  pick_folder              pywebview 의 OpenFolderDialog(Vista IFileDialog + FOS_PICKFOLDERS, 제목 지원).
                           .NET Framework 4.8 의 FolderBrowserDialog 는 예전 트리 대화상자이고 제목을 바꿀 수 없어서 쓰지 않는다.
대화상자는 매번 새 STA 스레드에서 연다(WinForms 대화상자는 STA 가 필요하다). 호출 스레드(js_api 스레드, Eel 서버 스레드)는
대화상자가 닫힐 때까지 기다린다. 앞에 보이도록 화면 밖이 아닌 위치에 투명한 TopMost 소유자 창을 둔다(이전 tkinter 백엔드와 같은 방식).
한 번에 하나만 연다(동시에 요청되면 앞의 대화상자가 닫힌 뒤 연다).

API (호출 23곳과 같은 인자):
    open_file(title, filetypes, initialdir)                      -> str          취소 시 ""
    open_files(title, filetypes, initialdir)                     -> tuple[str]   취소 시 ()
    save_file(title, initialfile, defaultextension, filetypes, initialdir) -> str 취소 시 ""
    pick_folder(title, initialdir)                               -> str          취소 시 ""

filetypes 는 [(설명, 패턴), ...] 목록. 패턴은 "*.png", "*.png;*.jpg", "*.png *.jpg" 를 모두 받는다.
반환 경로는 Windows 형식(역슬래시)이다.
"""
from __future__ import annotations

import os
import re
import threading
from typing import Callable, List, Optional, Sequence, Tuple

FileTypes = Optional[Sequence[Tuple[str, str]]]


class DialogUnavailableError(RuntimeError):
    """대화상자 백엔드를 쓸 수 없다(.NET/WinForms 를 불러오지 못함)."""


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


# ---------------------------------------------------------------------------
# 인자 변환 (WinForms 없이 테스트할 수 있게 분리)
# ---------------------------------------------------------------------------
def split_patterns(pattern) -> List[str]:
    if isinstance(pattern, (list, tuple)):
        items = [str(p) for p in pattern]
    else:
        items = re.split(r"[;\s]+", str(pattern or ""))
    return [p.strip() for p in items if p and p.strip()]


def to_filter(filetypes: FileTypes) -> str:
    """[(설명, 패턴)] → WinForms Filter 문자열 "설명|*.a;*.b|모든 파일|*.*". 설명의 '|' 는 지운다."""
    parts = []
    for item in filetypes or ():
        if not item:
            continue
        label, pattern = (item[0], item[1]) if len(item) >= 2 else (item[0], item[0])
        patterns = split_patterns(pattern)
        if not patterns:
            continue
        label = str(label or "").replace("|", " ").strip() or ";".join(patterns)
        parts.append(f"{label}|{';'.join(patterns)}")
    return "|".join(parts)


def normalize_ext(ext: Optional[str]) -> str:
    return (ext or "").strip().lstrip("*").lstrip(".")


def existing_dir(path: Optional[str]) -> Optional[str]:
    return path if path and os.path.isdir(path) else None


# ---------------------------------------------------------------------------
# Windows Forms 백엔드
# ---------------------------------------------------------------------------
class WinFormsBackend(DialogBackend):
    name = "winforms"

    def __init__(self):
        self._lock = threading.Lock()
        self._wf = None

    # -- .NET 준비 --------------------------------------------------------
    def _forms(self):
        if self._wf is None:
            try:
                # pywebview 가 pythonnet 런타임과 System.Windows.Forms 참조를 준비한다(이미 불러왔으면 그대로 쓴다).
                import webview.platforms.winforms  # noqa: F401
                import System.Windows.Forms as WinForms
                from System.Threading import ApartmentState, Thread, ThreadStart
            except Exception as exc:  # noqa: BLE001
                raise DialogUnavailableError(f"Windows Forms 대화상자를 불러오지 못했습니다: {exc}") from exc
            self._wf = (WinForms, ApartmentState, Thread, ThreadStart)
        return self._wf

    def _run_sta(self, body: Callable):
        """body(WinForms, owner) 를 새 STA 스레드에서 실행하고 결과를 돌려준다. 예외는 호출 스레드로 다시 던진다."""
        WinForms, ApartmentState, Thread, ThreadStart = self._forms()
        result = {}

        def run():
            owner = None
            try:
                owner = self._make_owner(WinForms)
                result["value"] = body(WinForms, owner)
            except BaseException as exc:  # noqa: BLE001
                result["error"] = exc
            finally:
                if owner is not None:
                    try:
                        owner.Close()
                        owner.Dispose()
                    except Exception:
                        pass

        with self._lock:
            thread = Thread(ThreadStart(run))
            thread.SetApartmentState(ApartmentState.STA)
            thread.IsBackground = True
            thread.Start()
            thread.Join()
        if "error" in result:
            raise result["error"]
        return result.get("value")

    @staticmethod
    def _anchor_point():
        """대화상자를 띄울 기준 위치: 지금 앞에 있는 창(보통 앱 창)의 가운데, 없으면 마우스 위치."""
        try:
            import ctypes
            import ctypes.wintypes as wt
            user32 = ctypes.windll.user32
            hwnd = user32.GetForegroundWindow()
            rect = wt.RECT()
            if hwnd and user32.GetWindowRect(hwnd, ctypes.byref(rect)) and rect.right > rect.left:
                return (rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2
            point = wt.POINT()
            if user32.GetCursorPos(ctypes.byref(point)):
                return point.x, point.y
        except Exception:
            pass
        return 200, 200

    def _make_owner(self, WinForms):
        from System.Drawing import Point, Size
        x, y = self._anchor_point()
        owner = WinForms.Form()
        owner.Text = "UtilTools_DialogOwner"
        owner.FormBorderStyle = getattr(WinForms.FormBorderStyle, "None")
        owner.ShowInTaskbar = False
        owner.StartPosition = WinForms.FormStartPosition.Manual
        owner.Size = Size(1, 1)
        owner.Location = Point(int(x), int(y))
        # Opacity 를 1 미만으로 하면 layered 창이 되어 WS_EX_TOPMOST 가 유지되지 않았다(측정). 불투명 1x1 px 로 두고, 대화상자가 그 위를 덮는다.
        owner.TopMost = True
        owner.Show()
        # TopMost 속성이 핸들에 반영되지 않는 경우를 대비해 한 번 더 적용한다.
        try:
            import ctypes
            HWND_TOPMOST, SWP_NOMOVE, SWP_NOSIZE, SWP_NOACTIVATE = -1, 0x0002, 0x0001, 0x0010
            ctypes.windll.user32.SetWindowPos(ctypes.c_void_p(int(owner.Handle.ToInt64())), ctypes.c_void_p(HWND_TOPMOST), 0, 0, 0, 0,
                                              SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
        except Exception:
            pass
        owner.Activate()
        return owner

    # -- 대화상자 ---------------------------------------------------------
    @staticmethod
    def _configure_file_dialog(dialog, title, filetypes, initialdir):
        if title:
            dialog.Title = title
        filter_text = to_filter(filetypes)
        if filter_text:
            dialog.Filter = filter_text
            dialog.FilterIndex = 1
        directory = existing_dir(initialdir)
        if directory:
            dialog.InitialDirectory = directory
        dialog.RestoreDirectory = True   # 프로세스 현재 디렉터리를 바꾸지 않는다

    def open_file(self, title, filetypes, initialdir):
        def body(WinForms, owner):
            dialog = WinForms.OpenFileDialog()
            try:
                self._configure_file_dialog(dialog, title, filetypes, initialdir)
                dialog.Multiselect = False
                dialog.CheckFileExists = True
                if dialog.ShowDialog(owner) == WinForms.DialogResult.OK:
                    return str(dialog.FileName)
                return ""
            finally:
                dialog.Dispose()
        return self._run_sta(body) or ""

    def open_files(self, title, filetypes, initialdir):
        def body(WinForms, owner):
            dialog = WinForms.OpenFileDialog()
            try:
                self._configure_file_dialog(dialog, title, filetypes, initialdir)
                dialog.Multiselect = True
                dialog.CheckFileExists = True
                if dialog.ShowDialog(owner) == WinForms.DialogResult.OK:
                    return tuple(str(p) for p in dialog.FileNames)
                return ()
            finally:
                dialog.Dispose()
        return tuple(self._run_sta(body) or ())

    def save_file(self, title, initialfile, defaultextension, filetypes, initialdir):
        def body(WinForms, owner):
            dialog = WinForms.SaveFileDialog()
            try:
                self._configure_file_dialog(dialog, title, filetypes, initialdir)
                ext = normalize_ext(defaultextension)
                if ext:
                    dialog.DefaultExt = ext
                dialog.AddExtension = True
                dialog.OverwritePrompt = True
                if initialfile:
                    dialog.FileName = os.path.basename(str(initialfile))
                if dialog.ShowDialog(owner) == WinForms.DialogResult.OK:
                    return str(dialog.FileName)
                return ""
            finally:
                dialog.Dispose()
        return self._run_sta(body) or ""

    def pick_folder(self, title, initialdir):
        def body(WinForms, owner):
            from webview.platforms.winforms import OpenFolderDialog
            chosen = OpenFolderDialog.show(owner, existing_dir(initialdir), False, title or None)
            return str(chosen[0]) if chosen else ""
        return self._run_sta(body) or ""


_lock = threading.Lock()
_backend: Optional[DialogBackend] = None


def get_backend() -> DialogBackend:
    global _backend
    with _lock:
        if _backend is None:
            _backend = WinFormsBackend()
        return _backend


def set_backend(backend: Optional[DialogBackend]) -> None:
    """백엔드를 바꾼다. None 이면 다음 호출 때 기본(WinForms) 백엔드를 다시 만든다."""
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
