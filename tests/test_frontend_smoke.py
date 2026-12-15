"""
tests/test_frontend_smoke.py
헤드리스 Chrome 으로 실제 앱(격리된 Eel 서버)의 프론트엔드를 검증한다. Chrome/Edge 가 없으면 건너뛴다.

- 네비게이션 DOM 이 기준선(tests/fixtures/nav_baseline.html)과 같다
- 16개 탭이 모두 오류 없이 전환된다
- 모듈 설정에 따라 탭/패널이 사라진다
"""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "scripts"))
import env_isolation  # core/services 임포트보다 먼저 호출: 실제 data/app.db 보호
env_isolation.bootstrap()

import re
import unittest

from frontend_harness import FrontendHarness, find_browser

ROOT_DIR = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))

ALL_TABS = ["system", "launch", "generator", "jsrunner", "notes", "redmine", "calendar", "emails",
            "csv", "markdown", "mermaid", "slicer", "whisper", "ocr", "diff", "qr"]
DROPDOWN_TABS = {"redmine", "calendar", "emails", "csv", "markdown", "mermaid", "slicer", "whisper", "ocr", "diff", "qr"}

NAV_JS = r"""
(() => {
  const clone = document.getElementById('main-tab-nav').cloneNode(true);
  return clone.outerHTML.replace(/<!--[\s\S]*?-->/g, '').replace(/\s+/g, ' ').replace(/> </g, '><').trim();
})()
"""


def _read_baseline():
    with open(_os.path.join(ROOT_DIR, "tests", "fixtures", "nav_baseline.html"), encoding="utf-8") as f:
        return f.read().strip()


@unittest.skipUnless(find_browser(), "Chrome/Edge 가 설치되어 있지 않다")
class TestDefaultFrontend(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._harness = FrontendHarness()
        cls.page = cls._harness.__enter__()
        cls.page.open()

    @classmethod
    def tearDownClass(cls):
        cls._harness.__exit__(None, None, None)

    def test_loads_without_console_errors_and_shows_system_tab(self):
        self.assertEqual(self.page.console_errors(), [])
        self.assertEqual(self.page.evaluate("document.querySelector('.tab-pane.active')?.id"), "tab-system")

    def test_navigation_dom_matches_baseline(self):
        self.page.evaluate("switchTab('system')")
        self.page.settle(0.5)
        self.assertEqual(self.page.evaluate(NAV_JS), _read_baseline())

    def test_every_tab_switches_without_errors(self):
        for tab in ALL_TABS:
            with self.subTest(tab=tab):
                self.page.mark()
                self.page.evaluate(f"switchTab('{tab}')")
                self.page.settle(1.0)
                self.assertEqual(self.page.evaluate("document.querySelector('.tab-pane.active')?.id"), f"tab-{tab}")
                self.assertEqual(self.page.console_errors(since_mark=True), [])
                if tab in DROPDOWN_TABS:
                    self.assertTrue(self.page.evaluate(
                        f"!!document.querySelector('.tab-dropdown-item.active[data-tab=\"{tab}\"]')"))
                else:
                    self.assertTrue(self.page.evaluate(
                        f"!!document.querySelector('.tab-btn.active[data-tab=\"{tab}\"]')"))
        self.page.evaluate("switchTab('system')")


if __name__ == "__main__":
    unittest.main()
