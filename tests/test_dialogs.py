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

    def test_default_backend_is_tkinter(self):
        dialogs.set_backend(None)
        self.assertEqual(dialogs.get_backend().name, "tkinter")


def _fake_tkinter(ask_results, raise_on=None):
    """tkinter/filedialog 대역. 호출 기록과 루트 수명 주기를 남긴다."""
    log = {"roots": [], "asks": []}

    class FakeRoot:
        def __init__(self):
            self.events = ["created"]
            log["roots"].append(self)

        def withdraw(self): self.events.append("withdraw")
        def attributes(self, *a): self.events.append(("attributes",) + a)
        def destroy(self): self.events.append("destroy")

    tk = types.ModuleType("tkinter")
    tk.Tk = FakeRoot
    fd = types.ModuleType("tkinter.filedialog")

    def make(name):
        def ask(**kwargs):
            log["asks"].append((name, kwargs))
            if raise_on == name:
                raise RuntimeError("dialog failed")
            return ask_results.get(name, "")
        return ask

    for name in ("askopenfilename", "askopenfilenames", "asksaveasfilename", "askdirectory"):
        setattr(fd, name, make(name))
    tk.filedialog = fd
    return tk, fd, log


class TestTkinterBackend(unittest.TestCase):
    def _backend(self, results, raise_on=None):
        tk, fd, log = _fake_tkinter(results, raise_on)
        patcher = mock.patch.dict(sys.modules, {"tkinter": tk, "tkinter.filedialog": fd})
        patcher.start()
        self.addCleanup(patcher.stop)
        return dialogs.TkinterBackend(), log

    def test_open_file_passes_only_given_options_and_cleans_up_root(self):
        backend, log = self._backend({"askopenfilename": "C:/a.png"})
        types_ = [("Images", "*.png")]
        self.assertEqual(backend.open_file("제목", types_, None), "C:/a.png")
        name, kwargs = log["asks"][0]
        self.assertEqual(name, "askopenfilename")
        self.assertEqual(kwargs["title"], "제목")
        self.assertEqual(kwargs["filetypes"], types_)
        self.assertNotIn("initialdir", kwargs)
        self.assertIs(kwargs["parent"], log["roots"][0])
        self.assertEqual(log["roots"][0].events,
                         ["created", "withdraw", ("attributes", "-topmost", True), "destroy"])

    def test_root_is_destroyed_even_if_dialog_raises(self):
        backend, log = self._backend({}, raise_on="askdirectory")
        with self.assertRaises(RuntimeError):
            backend.pick_folder("t", None)
        self.assertEqual(log["roots"][0].events[-1], "destroy")

    def test_open_files_returns_tuple_and_empty_on_cancel(self):
        backend, _ = self._backend({"askopenfilenames": ["a", "b"]})
        self.assertEqual(backend.open_files("t", None, None), ("a", "b"))
        backend2, _ = self._backend({"askopenfilenames": ""})
        self.assertEqual(backend2.open_files("t", None, None), ())

    def test_save_file_options(self):
        backend, log = self._backend({"asksaveasfilename": "C:/o.xlsx"})
        result = backend.save_file("저장", "f.xlsx", ".xlsx", [("Excel", "*.xlsx")], "C:/dir")
        self.assertEqual(result, "C:/o.xlsx")
        kwargs = log["asks"][0][1]
        self.assertEqual((kwargs["initialfile"], kwargs["defaultextension"], kwargs["initialdir"]),
                         ("f.xlsx", ".xlsx", "C:/dir"))

    def test_each_call_uses_a_fresh_root(self):
        backend, log = self._backend({"askdirectory": "C:/x"})
        backend.pick_folder("a", None)
        backend.pick_folder("b", None)
        self.assertEqual(len(log["roots"]), 2)
        self.assertTrue(all(r.events[-1] == "destroy" for r in log["roots"]))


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


class TestNoDirectTkinterUsage(unittest.TestCase):
    """tkinter 직접 사용은 core/dialogs.py 한 곳으로 제한한다."""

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

    def test_services_and_core_do_not_import_tkinter(self):
        offenders = {}
        for pattern in ("services/*.py", "core/*.py", "main.py"):
            for path in glob.glob(_os.path.join(ROOT_DIR, pattern)):
                rel = _os.path.relpath(path, ROOT_DIR).replace("\\", "/")
                if rel == "core/dialogs.py":
                    continue
                imports = self._tkinter_imports(path)
                if imports:
                    offenders[rel] = imports
        self.assertEqual(offenders, {})

    def test_dialogs_module_imports_tkinter_lazily(self):
        with open(_os.path.join(ROOT_DIR, "core", "dialogs.py"), encoding="utf-8") as f:
            tree = ast.parse(f.read())
        top_level = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
        for node in top_level:
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""]
            self.assertFalse(any(n.split(".")[0] == "tkinter" for n in names), "tkinter 는 사용 시점에만 임포트한다")


if __name__ == "__main__":
    unittest.main()
