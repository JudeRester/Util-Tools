"""
tests/test_frontend_storage_migration.py
Eel 시절 localStorage 내보내기 파일을 webview2(실제 HttpServer + 브리지, 가짜 pywebview)가 가져오는지 헤드리스 Chrome 으로 확인한다.
앱 코드보다 먼저 빈 키만 채우고, 기존 값은 두고, 한 번만 가져온다. (Eel 모드의 내보내기는 Task 19 에서 제거)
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

    def test_export_code_is_gone(self):
        """Eel 모드의 localStorage 내보내기(app.js)는 Task 19 에서 제거됐다."""
        self.page.open()
        self.assertEqual(self.page.evaluate("typeof exportLocalStorageForMigration"), "undefined")
        self.assertEqual(self.page.evaluate("typeof eel.export_local_storage"), "undefined")


if __name__ == "__main__":
    unittest.main()
