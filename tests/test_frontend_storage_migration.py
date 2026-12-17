"""
tests/test_frontend_storage_migration.py
localStorage 이전을 헤드리스 Chrome 으로 확인한다.
  - Eel 모드(실제 Eel 서버): app.js 가 localStorage 를 내보내 DATA_DIR/webview_migration/localstorage_export.json 에 쓴다.
  - webview2 모드(실제 HttpServer + 브리지, 가짜 pywebview): 앱 코드보다 먼저 빈 키만 채우고, 기존 값은 두고, 한 번만 가져온다.
Chrome/Edge 가 없으면 건너뛴다.
"""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "scripts"))
import env_isolation
env_isolation.bootstrap()

import json
import os
import time
import unittest

from frontend_harness import FrontendHarness, find_browser
from core import storage_migration as sm


def wait_file(path, predicate=lambda d: True, timeout=15):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            if predicate(data):
                return data
        except (OSError, ValueError):
            pass
        time.sleep(0.2)
    return None


def clean():
    for path in (sm.EXPORT_PATH, sm.IMPORTED_PATH):
        if os.path.exists(path):
            os.remove(path)


@unittest.skipUnless(find_browser(), "Chrome/Edge 가 설치되어 있지 않다")
class TestEelModeExport(unittest.TestCase):
    """Eel 모드 전용 동작이라 하니스 모드(UTILTOOLS_HARNESS_MODE)와 관계없이 Eel 서버로 띄운다."""

    @classmethod
    def setUpClass(cls):
        clean()
        cls._harness = FrontendHarness(bridge=False)
        cls.page = cls._harness.__enter__()
        cls.page.open()

    @classmethod
    def tearDownClass(cls):
        cls._harness.__exit__(None, None, None)
        clean()

    def test_export_runs_on_load(self):
        data = wait_file(sm.EXPORT_PATH, timeout=20)
        self.assertIsNotNone(data, "시작 후 내보내기 파일이 생기지 않았다")
        self.assertEqual(data["version"], sm.FORMAT_VERSION)
        self.assertTrue(data["origin"].startswith("http://127.0.0.1:"))

    def test_export_contains_current_values_and_only_rewrites_on_change(self):
        self.page.evaluate("localStorage.setItem('md_viewer_content', '# Eel 내용 😀'); localStorage.setItem('js_runner_code', 'let x = 1;'); true")
        self.page.evaluate("exportLocalStorageForMigration().then(() => true)")
        data = wait_file(sm.EXPORT_PATH, lambda d: d["items"].get("md_viewer_content") == "# Eel 내용 😀")
        self.assertIsNotNone(data)
        self.assertEqual(data["items"]["js_runner_code"], "let x = 1;")
        self.assertIsNone(self.page.evaluate("exportLocalStorageForMigration()"))   # 바뀐 게 없으면 보내지 않는다

    def test_eel_mode_is_not_the_bridge(self):
        self.assertFalse(self.page.evaluate("!!(window.eel && window.eel.__isBridge)"))


@unittest.skipUnless(find_browser(), "Chrome/Edge 가 설치되어 있지 않다")
class TestWebview2Import(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        clean()
        cls._harness = FrontendHarness(bridge=True)
        cls.page = cls._harness.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls._harness.__exit__(None, None, None)
        clean()

    def test_import_fills_only_missing_keys_before_app_code_and_happens_once(self):
        # 1) 이미 webview2 에서 쓰던 값이 하나 있다
        self.page.open()
        self.assertFalse(self.page.evaluate("window.__UT_LS_IMPORT_RESULT !== undefined"))
        self.page.evaluate("localStorage.setItem('notes_sort_option', 'webview-value'); localStorage.removeItem('md_viewer_content'); true")
        # 2) Eel 모드에서 내보낸 스냅샷이 생긴다
        sm.save_export({"notes_sort_option": "eel-value", "md_viewer_content": "# Eel 에서 온 문서", "js_runner_code": "let fromEel = 1;"},
                       "http://localhost:8000")
        # 3) 다시 열면 브리지가 앱보다 먼저 채운다
        self.page.open()
        self.assertEqual(self.page.evaluate("window.__UT_LS_IMPORT_RESULT"), {"applied": 2, "skipped": 1})
        self.assertEqual(self.page.evaluate("localStorage.getItem('notes_sort_option')"), "webview-value")
        self.assertEqual(self.page.evaluate("localStorage.getItem('md_viewer_content')"), "# Eel 에서 온 문서")
        self.assertEqual(self.page.evaluate("localStorage.getItem('js_runner_code')"), "let fromEel = 1;")
        self.assertFalse(self.page.evaluate("'__UT_LS_IMPORT' in window && window.__UT_LS_IMPORT !== undefined"))
        record = wait_file(sm.IMPORTED_PATH)
        self.assertIsNotNone(record, "가져오기 완료 기록이 남지 않았다")
        self.assertEqual((record["applied"], record["skipped"]), (2, 1))
        # 4) 앱 화면이 가져온 값을 쓴다(Markdown 뷰어)
        self.page.evaluate("switchTab('markdown'); true")
        self.page.wait_for("typeof initMarkdownViewer === 'function' || !!document.getElementById('tab-markdown')", timeout=20)
        shown = self.page.wait_for("(() => { const el = document.querySelector('#tab-markdown textarea'); return el && el.value.includes('Eel 에서 온 문서') ? el.value : null; })()", timeout=20)
        self.assertIn("Eel 에서 온 문서", shown)
        # 5) 다시 열어도 한 번만 가져온다
        self.page.evaluate("localStorage.removeItem('js_runner_code'); true")
        self.page.open()
        self.assertFalse(self.page.evaluate("window.__UT_LS_IMPORT_RESULT !== undefined"))
        self.assertIsNone(self.page.evaluate("localStorage.getItem('js_runner_code')"))

    def test_bridge_does_not_export(self):
        self.page.open()
        self.assertIsNone(self.page.evaluate("exportLocalStorageForMigration()"))


if __name__ == "__main__":
    unittest.main()
