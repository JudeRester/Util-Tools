"""
tests/test_dialogs.py
core.dialogs(대화상자 단일 진입점)와 이를 사용하는 서비스 함수 검증. 실제 대화상자 창은 띄우지 않는다.
"""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "scripts"))
import env_isolation  # core/services 임포트보다 먼저 호출: 실제 data/app.db 보호
env_isolation.bootstrap()

import ast
import glob
import sys
import types
import unittest
from unittest import mock

ROOT_DIR = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
sys.path.insert(0, ROOT_DIR)

from core import dialogs  # noqa: E402


class FakeBackend(dialogs.DialogBackend):
    name = "fake"

    def __init__(self, **returns):
        self.returns = returns
        self.calls = []

    def open_file(self, title, filetypes, initialdir):
        self.calls.append(("open_file", title, filetypes, initialdir))
        return self.returns.get("open_file", "")

    def open_files(self, title, filetypes, initialdir):
        self.calls.append(("open_files", title, filetypes, initialdir))
        return self.returns.get("open_files", ())

    def save_file(self, title, initialfile, defaultextension, filetypes, initialdir):
        self.calls.append(("save_file", title, initialfile, defaultextension, filetypes, initialdir))
        return self.returns.get("save_file", "")

    def pick_folder(self, title, initialdir):
        self.calls.append(("pick_folder", title, initialdir))
        return self.returns.get("pick_folder", "")


class BackendSwapMixin:
    def setUp(self):
        self._previous = dialogs._backend

    def tearDown(self):
        dialogs.set_backend(self._previous)

    def use(self, backend):
        dialogs.set_backend(backend)
        return backend


class TestPublicApi(BackendSwapMixin, unittest.TestCase):
    def test_arguments_are_forwarded(self):
        backend = self.use(FakeBackend(open_file="a.png", pick_folder="C:/x", save_file="out.csv",
                                       open_files=("a", "b")))
        types_ = [("Images", "*.png")]
        self.assertEqual(dialogs.open_file("t", types_, "C:/d"), "a.png")
        self.assertEqual(dialogs.open_files("t2"), ("a", "b"))
        self.assertEqual(dialogs.save_file("t3", "f.csv", ".csv", types_), "out.csv")
        self.assertEqual(dialogs.pick_folder("t4"), "C:/x")
        self.assertEqual(backend.calls[0], ("open_file", "t", types_, "C:/d"))
        self.assertEqual(backend.calls[2], ("save_file", "t3", "f.csv", ".csv", types_, None))

    def test_cancel_values_are_normalized(self):
        class Cancelling(FakeBackend):
            def open_file(self, *a): return None
            def open_files(self, *a): return None
            def save_file(self, *a): return None
            def pick_folder(self, *a): return None

        self.use(Cancelling())
        self.assertEqual(dialogs.open_file(), "")
        self.assertEqual(dialogs.open_files(), ())
        self.assertEqual(dialogs.save_file(), "")
        self.assertEqual(dialogs.pick_folder(), "")

class TestServicesUseDialogs(BackendSwapMixin, unittest.TestCase):
    def test_dialog_service_success_cancel_and_error(self):
        import services.dialog_service as svc

        self.use(FakeBackend(pick_folder="C:/Users/x/Docs", open_file="C:/p/app.exe",
                             open_files=("C:/a.mp3", "C:/b.wav")))
        self.assertEqual(svc.select_folder_dialog(),
                         {"status": "success", "path": _os.path.normpath("C:/Users/x/Docs")})
        self.assertEqual(svc.select_file_dialog()["path"], _os.path.normpath("C:/p/app.exe"))
        self.assertEqual(svc.select_audio_files_dialog()["paths"],
                         [_os.path.normpath("C:/a.mp3"), _os.path.normpath("C:/b.wav")])

        self.use(FakeBackend())
        self.assertEqual(svc.select_folder_dialog(), {"status": "cancelled", "path": ""})
        self.assertEqual(svc.select_audio_files_dialog(), {"status": "cancelled", "paths": []})

        class Broken(FakeBackend):
            def pick_folder(self, *a):
                raise RuntimeError("no display")

        self.use(Broken())
        result = svc.select_folder_dialog()
        self.assertEqual(result["status"], "error")
        self.assertIn("no display", result["message"])

    def test_email_import_dialogs_report_cancel(self):
        import services.email_service as email_service
        self.use(FakeBackend())
        self.assertFalse(email_service.import_eml_files_dialog()["success"])
        self.assertFalse(email_service.import_eml_folder_dialog()["success"])

    def test_save_dialogs_return_cancelled_without_writing(self):
        import services.markdown_service as markdown_service
        import services.qr_service as qr_service
        self.use(FakeBackend())
        self.assertEqual(markdown_service.save_markdown_to_file("# x", "a.md")["status"], "cancelled")
        self.assertEqual(qr_service.save_qr_image_dialog("data:image/png;base64,AAAA", "q.png")["status"], "cancelled")


    def test_default_backend_is_winforms(self):
        dialogs.set_backend(None)
        self.assertEqual(dialogs.get_backend().name, "winforms")


class TestConversion(unittest.TestCase):
    def test_patterns_accept_semicolons_spaces_and_sequences(self):
        self.assertEqual(dialogs.split_patterns("*.json;*.zip"), ["*.json", "*.zip"])
        self.assertEqual(dialogs.split_patterns("*.eml *.msg"), ["*.eml", "*.msg"])
        self.assertEqual(dialogs.split_patterns(("*.a", "*.b")), ["*.a", "*.b"])
        self.assertEqual(dialogs.split_patterns(" ; "), [])

    def test_filter_string_for_real_call_sites(self):
        self.assertEqual(dialogs.to_filter([("JSON 백업 파일 (*.json)", "*.json"), ("모든 파일 (*.*)", "*.*")]),
                         "JSON 백업 파일 (*.json)|*.json|모든 파일 (*.*)|*.*")
        self.assertEqual(dialogs.to_filter([("Email Messages", "*.eml *.msg"), ("All Files", "*.*")]),
                         "Email Messages|*.eml;*.msg|All Files|*.*")
        self.assertEqual(dialogs.to_filter([("a|b", "*.x")]), "a b|*.x")
        self.assertEqual(dialogs.to_filter([("", "*.x")]), "*.x|*.x")
        self.assertEqual(dialogs.to_filter(None), "")
        self.assertEqual(dialogs.to_filter([("empty", "")]), "")

    def test_every_call_site_filter_converts(self):
        """서비스 23곳의 filetypes 리터럴을 모두 변환해 본다(형식이 바뀌면 여기서 잡힌다)."""
        count = 0
        for path in glob.glob(_os.path.join(ROOT_DIR, "services", "*.py")):
            with open(path, encoding="utf-8-sig") as f:
                tree = ast.parse(f.read())
            for node in ast.walk(tree):
                if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and isinstance(node.func.value, ast.Name) and node.func.value.id == "dialogs"):
                    continue
                count += 1
                kw = {k.arg: k.value for k in node.keywords}
                self.assertIn("title", kw, f"{path}:{node.lineno} 에 title 이 없다")
                if "filetypes" in kw:
                    try:
                        value = ast.literal_eval(kw["filetypes"])
                    except ValueError:
                        continue   # f-string 등 동적 값
                    text = dialogs.to_filter(value)
                    self.assertTrue(text, f"{path}:{node.lineno}")
                    self.assertEqual(len(text.split("|")) % 2, 0)
        self.assertEqual(count, 23)

    def test_extension_and_directory_helpers(self):
        self.assertEqual(dialogs.normalize_ext(".json"), "json")
        self.assertEqual(dialogs.normalize_ext("*.png"), "png")
        self.assertEqual(dialogs.normalize_ext(""), "")
        self.assertEqual(dialogs.existing_dir(ROOT_DIR), ROOT_DIR)
        self.assertIsNone(dialogs.existing_dir(_os.path.join(ROOT_DIR, "no_such_dir_xyz")))


class TestNoTkinter(unittest.TestCase):
    """tkinter 의존성이 없다: 서비스, core(대화상자 포함), main 어디에서도 임포트하지 않는다."""

    @staticmethod
    def _tkinter_imports(path):
        with open(path, encoding="utf-8-sig") as f:
            tree = ast.parse(f.read())
        found = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                found += [a.name for a in node.names if a.name.split(".")[0] == "tkinter"]
            elif isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "tkinter":
                found.append(node.module)
        return found

    def test_no_module_imports_tkinter(self):
        offenders = {}
        for pattern in ("services/*.py", "core/*.py", "main.py"):
            for path in glob.glob(_os.path.join(ROOT_DIR, pattern)):
                imports = self._tkinter_imports(path)
                if imports:
                    offenders[_os.path.relpath(path, ROOT_DIR)] = imports
        self.assertEqual(offenders, {})

    def test_spec_excludes_tkinter(self):
        with open(_os.path.join(ROOT_DIR, "UtilTools.spec"), encoding="utf-8") as f:
            spec = f.read()
        self.assertNotIn("'tkinter.filedialog'", spec)
        self.assertIn("'tkinter'", spec[spec.index("excludes="):spec.index("excludes=") + 300])


# ---------------------------------------------------------------------------
# 실제 Windows Forms 대화상자 (화면에 잠깐 뜬다)
# ---------------------------------------------------------------------------
import ctypes  # noqa: E402
import ctypes.wintypes as wt  # noqa: E402
import os  # noqa: E402
import shutil  # noqa: E402
import tempfile  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402

user32 = ctypes.windll.user32 if sys.platform == "win32" else None
WM_SETTEXT, WM_CLOSE, BM_CLICK = 0x000C, 0x0010, 0x00F5
ENUM = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM) if sys.platform == "win32" else None


def _text(hwnd):
    buf = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, buf, 512)
    return buf.value


def _class(hwnd):
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def find_dialog(title, timeout=15):
    """이 프로세스의 보이는 #32770 대화상자 중 제목이 title 인 것."""
    pid = os.getpid()
    deadline = time.time() + timeout
    while time.time() < deadline:
        found = []

        def cb(hwnd, _):
            owner = wt.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
            if owner.value == pid and user32.IsWindowVisible(hwnd) and _class(hwnd) == "#32770" and _text(hwnd) == title:
                found.append(hwnd)
            return True
        user32.EnumWindows(ENUM(cb), 0)
        if found:
            return found[0]
        time.sleep(0.1)
    return None


def descendants(hwnd):
    found = []

    def cb(child, _):
        found.append(child)
        return True
    user32.EnumChildWindows(hwnd, ENUM(cb), 0)
    return found


FILENAME_EDIT_IDS = (1001, 1148, 1152)   # 공용 대화상자의 파일 이름/폴더 입력란 컨트롤 ID


def filename_edit(dialog):
    """파일 이름/폴더 입력란. 주소 표시줄(숨겨진 Edit)과 구분하려고 보이는 Edit 중 컨트롤 ID 로 먼저 고른다.

    EnumChildWindows 의 순서는 고정이 아니라서 "콤보 박스 안의 첫 Edit" 으로 고르면 숨겨진 주소 표시줄 Edit 이 잡히기도 했다.
    """
    edits = [c for c in descendants(dialog) if _class(c) == "Edit" and user32.IsWindowVisible(c)]
    for edit in edits:
        if user32.GetDlgCtrlID(edit) in FILENAME_EDIT_IDS or user32.GetDlgCtrlID(user32.GetParent(edit)) in FILENAME_EDIT_IDS:
            return edit
    for edit in edits:
        if _class(user32.GetParent(edit)) == "ComboBox" and _class(user32.GetParent(user32.GetParent(edit))) != "ComboBoxEx32":
            return edit
    return edits[0] if edits else None


def own_dialogs():
    pid = os.getpid()
    found = []

    def cb(hwnd, _):
        owner = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and user32.IsWindowVisible(hwnd) and _class(hwnd) == "#32770":
            found.append(hwnd)
        return True
    user32.EnumWindows(ENUM(cb), 0)
    return found


def close_own_dialogs():
    for hwnd in own_dialogs():
        user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)


def watchdog(title, cancelled, seconds=20):
    """테스트가 대화상자를 닫지 못하면 seconds 뒤에 그 테스트의 대화상자(제목 일치)만 닫는다. cancelled 가 설정되면 아무것도 안 한다.

    처음에는 시간이 지나면 이 프로세스의 대화상자를 모두 닫게 했는데, 앞 테스트의 감시가 뒤 테스트의 대화상자를 닫아 버려
    저장 대화상자 테스트가 번갈아 실패했다.
    """
    def run():
        if cancelled.wait(seconds):
            return
        for _ in range(3):
            for hwnd in own_dialogs():
                if _text(hwnd) == title or user32.GetWindow(hwnd, 4) in own_dialogs():
                    user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
            time.sleep(0.5)
    threading.Thread(target=run, daemon=True).start()


def wait_ready(dialog, timeout=10):
    """대화상자 컨트롤(파일 이름 입력란, 사용 가능한 확인 버튼)이 다 만들어질 때까지 기다린다."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        ok = user32.GetDlgItem(dialog, 1)
        if filename_edit(dialog) and ok and user32.IsWindowEnabled(ok):
            time.sleep(0.6)   # 셸 보기(폴더 내용)가 채워지는 동안 잠깐 더 기다린다
            return True
        time.sleep(0.1)
    return False


def click_until_closed(dialog, attempts=5):
    """확인 버튼을 눌러 대화상자가 닫힐 때까지(또는 확인 창이 뜰 때까지) 다시 누른다."""
    for _ in range(attempts):
        if not user32.IsWindow(dialog) or not user32.IsWindowVisible(dialog):
            return
        user32.PostMessageW(user32.GetDlgItem(dialog, 1), BM_CLICK, 0, 0)
        deadline = time.time() + 1.5
        while time.time() < deadline:
            if not user32.IsWindow(dialog) or not user32.IsWindowVisible(dialog):
                return
            time.sleep(0.1)


def type_and_accept(dialog, text, attempts=5):
    """파일 이름 입력란에 text 를 넣고 확인 버튼을 누른다. 대화상자가 아직 준비되지 않아 무시되면 닫힐 때까지 다시 한다."""
    wait_ready(dialog)
    for _ in range(attempts):
        if not user32.IsWindow(dialog) or not user32.IsWindowVisible(dialog):
            return
        edit = filename_edit(dialog)
        ok = user32.GetDlgItem(dialog, 1)   # IDOK: 열기/저장/폴더 선택 버튼
        if edit and ok:
            user32.SendMessageW(edit, WM_SETTEXT, 0, ctypes.c_wchar_p(text))
            user32.PostMessageW(ok, BM_CLICK, 0, 0)
        deadline = time.time() + 1.5
        while time.time() < deadline:
            if not user32.IsWindow(dialog) or not user32.IsWindowVisible(dialog):
                return
            if any(user32.GetWindow(w, 4) == dialog for w in own_dialogs()):
                return   # 덮어쓰기 확인처럼 이 대화상자가 띄운 확인 창이 나왔다
            time.sleep(0.1)


@unittest.skipUnless(sys.platform == "win32", "Windows 전용")
class TestWinFormsDialogs(unittest.TestCase):
    def setUp(self):
        self.backend = dialogs.WinFormsBackend()
        self._cancel_watchdogs = threading.Event()
        self.dir = tempfile.mkdtemp(prefix="dlg-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.cwd = os.getcwd()

    def tearDown(self):
        self._cancel_watchdogs.set()
        close_own_dialogs()
        self.assertEqual(os.getcwd(), self.cwd, "대화상자가 현재 디렉터리를 바꿨다")

    def drive(self, title, action):
        """대화상자를 제목으로 찾아 action(hwnd) 을 실행하는 스레드. 찾은 제목을 기록한다."""
        watchdog(title, self._cancel_watchdogs)
        seen = {}

        def run():
            hwnd = find_dialog(title)
            seen["found"] = bool(hwnd)
            if hwnd:
                seen["ready"] = wait_ready(hwnd)
                action(hwnd)
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        return thread, seen

    def file(self, name, content=b"x"):
        path = os.path.join(self.dir, name)
        with open(path, "wb") as f:
            f.write(content)
        return path

    def test_open_file_shows_title_and_returns_the_typed_path(self):
        path = self.file("a 한글.csv")
        title = "열람할 CSV / TSV 데이터 파일 선택"
        thread, seen = self.drive(title, lambda h: type_and_accept(h, path))
        result = self.backend.open_file(title, [("CSV 파일 (*.csv)", "*.csv"), ("모든 파일", "*.*")], self.dir)
        thread.join(5)
        self.assertTrue(seen.get("found"), "제목이 맞는 대화상자가 뜨지 않았다")
        self.assertEqual(os.path.normcase(result), os.path.normcase(path))

    def test_open_file_cancel_returns_empty(self):
        title = "취소 테스트 - 열기"
        thread, seen = self.drive(title, lambda h: user32.PostMessageW(h, WM_CLOSE, 0, 0))
        self.assertEqual(self.backend.open_file(title, None, None), "")
        thread.join(5)
        self.assertTrue(seen.get("found"))

    def test_open_files_returns_multiple(self):
        a, b = self.file("one.eml"), self.file("two.eml")
        title = "가져올 .eml 이메일 파일들을 선택하세요"
        thread, seen = self.drive(title, lambda h: type_and_accept(h, '"one.eml" "two.eml"'))
        result = self.backend.open_files(title, [("Email Messages", "*.eml *.msg"), ("All Files", "*.*")], self.dir)
        thread.join(5)
        self.assertTrue(seen.get("found"))
        self.assertEqual(sorted(os.path.normcase(p) for p in result), sorted(os.path.normcase(p) for p in (a, b)))

    def test_open_files_cancel_returns_empty_tuple(self):
        title = "취소 테스트 - 여러 파일"
        thread, _ = self.drive(title, lambda h: user32.PostMessageW(h, WM_CLOSE, 0, 0))
        self.assertEqual(self.backend.open_files(title, None, None), ())
        thread.join(5)

    def test_save_file_appends_default_extension_and_uses_initial_name(self):
        title = "Markdown 파일 저장"
        target = os.path.join(self.dir, "report")
        thread, seen = self.drive(title, lambda h: type_and_accept(h, target))
        result = self.backend.save_file(title, "초기이름.md", ".md", [("Markdown 문서 (*.md)", "*.md"), ("모든 파일 (*.*)", "*.*")], self.dir)
        thread.join(5)
        self.assertTrue(seen.get("found"))
        self.assertEqual(os.path.normcase(result), os.path.normcase(target + ".md"))

    def test_save_file_shows_the_initial_file_name(self):
        title = "초기 이름 확인 - 저장"
        captured = {}

        def action(h):
            deadline = time.time() + 5
            while time.time() < deadline and not captured.get("name"):
                edit = filename_edit(h)
                captured["name"] = _text(edit) if edit else None
                time.sleep(0.1)
            user32.PostMessageW(h, WM_CLOSE, 0, 0)
        thread, _ = self.drive(title, action)
        self.assertEqual(self.backend.save_file(title, "toolkit_backup.json", ".json", None, self.dir), "")
        thread.join(5)
        self.assertEqual(captured.get("name"), "toolkit_backup.json")

    def test_save_over_existing_file_asks_for_confirmation(self):
        existing = self.file("exists.json")
        title = "덮어쓰기 확인 - 저장"
        state = {}

        def action(h):
            type_and_accept(h, existing)
            deadline = time.time() + 10
            while time.time() < deadline:
                confirms = [w for w in own_dialogs() if w != h and user32.GetWindow(w, 4) == h]   # 저장 대화상자가 소유한 확인 창
                if confirms:
                    state["confirm"] = _text(confirms[0])
                    time.sleep(0.3)
                    TDM_CLICK_BUTTON, IDYES = 0x0400 + 102, 6
                    user32.PostMessageW(confirms[0], TDM_CLICK_BUTTON, IDYES, 0)
                    return
                time.sleep(0.1)
        thread, _ = self.drive(title, action)
        result = self.backend.save_file(title, "", ".json", None, self.dir)
        thread.join(15)
        self.assertIn("confirm", state, "덮어쓰기 확인 창이 뜨지 않았다")
        self.assertEqual(os.path.normcase(result), os.path.normcase(existing))

    def test_pick_folder_shows_title_and_returns_the_folder(self):
        target = os.path.join(self.dir, "대상 폴더")
        os.makedirs(target)
        title = "슬라이스 조각들을 저장할 대상 폴더 선택"
        def action(h):
            click_until_closed(h)
        thread, seen = self.drive(title, action)
        result = self.backend.pick_folder(title, target)
        thread.join(5)
        self.assertTrue(seen.get("found"), "제목이 맞는 폴더 선택 창이 뜨지 않았다")
        self.assertEqual(os.path.normcase(result), os.path.normcase(target))

    def test_pick_folder_cancel_returns_empty(self):
        title = "취소 테스트 - 폴더"
        thread, _ = self.drive(title, lambda h: user32.PostMessageW(h, WM_CLOSE, 0, 0))
        self.assertEqual(self.backend.pick_folder(title, None), "")
        thread.join(5)

    def test_dialog_from_a_worker_thread_and_owner_is_topmost(self):
        """js_api/Eel 서버처럼 일반 작업자 스레드에서 불러도 STA 스레드에서 열리고, 소유자 창이 TopMost 다."""
        title = "작업자 스레드 테스트"
        info = {}

        def action(h):
            owner = user32.GetWindow(h, 4)   # GW_OWNER
            info["owner_topmost"] = bool(user32.GetWindowLongW(owner, -20) & 0x00000008) if owner else None
            info["owner"] = (_class(owner), _text(owner)) if owner else None
            info["dialog_topmost"] = bool(user32.GetWindowLongW(h, -20) & 0x00000008)
            fg_pid = wt.DWORD()
            user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), ctypes.byref(fg_pid))
            info["foreground_is_ours"] = fg_pid.value == os.getpid()
            user32.PostMessageW(h, WM_CLOSE, 0, 0)
        thread, seen = self.drive(title, action)
        out = {}
        worker = threading.Thread(target=lambda: out.setdefault("r", self.backend.open_file(title, None, None)))
        worker.start()
        worker.join(30)
        thread.join(5)
        self.assertTrue(seen.get("found"))
        self.assertEqual(out.get("r"), "")
        self.assertIsNotNone(info.get("owner"), info)
        self.assertEqual(info["owner"][1], "UtilTools_DialogOwner", info)
        # Windows 는 포그라운드가 아닌 프로세스의 창을 TopMost 로 올리지 않는다(SetWindowPos 는 성공을 돌려줘도 무시).
        # 실제 앱에서는 사용자가 방금 앱 창을 눌렀으므로 포그라운드다. 테스트 프로세스가 포그라운드일 때만 TopMost 를 확인한다.
        if info.get("foreground_is_ours"):
            self.assertTrue(info.get("owner_topmost"), info)

    def test_dialogs_are_serialized(self):
        """동시에 두 번 요청되면 하나씩 연다."""
        title = "직렬화 테스트"
        opened = []

        def closer():
            for _ in range(2):
                h = find_dialog(title)
                opened.append((h, time.time()))
                if h:
                    time.sleep(0.3)
                    user32.PostMessageW(h, WM_CLOSE, 0, 0)
                time.sleep(0.5)
        watcher = threading.Thread(target=closer, daemon=True)
        watcher.start()
        results = []
        workers = [threading.Thread(target=lambda: results.append(self.backend.open_file(title, None, None))) for _ in range(2)]
        for w in workers:
            w.start()
        for w in workers:
            w.join(30)
        watcher.join(10)
        self.assertEqual(results, ["", ""])
        self.assertTrue(all(h for h, _ in opened))
        self.assertNotEqual(opened[0][0], opened[1][0])


if __name__ == "__main__":
    unittest.main()
