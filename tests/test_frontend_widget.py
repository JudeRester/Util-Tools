"""
tests/test_frontend_widget.py
퀵 위젯(widget.html)의 탭이 모듈 매니페스트(widget_tab)를 따르는지 헤드리스 Chrome 으로 검증한다.
Chrome/Edge 가 없으면 건너뛴다. (pywebview 가 없으므로 창 크기 조절 같은 네이티브 동작은 검증 대상이 아니다.)
"""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "scripts"))
import env_isolation  # core/services 임포트보다 먼저 호출: 실제 data/app.db 보호
env_isolation.bootstrap()

import unittest

from frontend_harness import FrontendHarness, find_browser

READY = "document.querySelectorAll('.wtab-btn').length > 0 && window.WidgetModules !== undefined"
TABS_JS = "Array.from(document.querySelectorAll('.wtab-btn')).map(b => b.dataset.tab)"
PANES_JS = "Array.from(document.querySelectorAll('.wtab-content')).map(p => p.id)"
ACTIVE_TAB_JS = "document.querySelector('.wtab-btn.active')?.dataset.tab"
ACTIVE_PANE_JS = "document.querySelector('.wtab-content.active')?.id"


def open_widget(page):
    page.open("widget.html", ready=READY)
    page.settle(1.2)  # get_modules 응답과 탭 정리가 끝날 때까지


@unittest.skipUnless(find_browser(), "Chrome/Edge 가 설치되어 있지 않다")
class TestWidgetAllEnabled(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._harness = FrontendHarness()
        cls.page = cls._harness.__enter__()
        open_widget(cls.page)

    @classmethod
    def tearDownClass(cls):
        cls._harness.__exit__(None, None, None)

    def test_all_four_tabs_are_present_and_launch_is_active(self):
        self.assertEqual(self.page.evaluate(TABS_JS), ["launch", "memo", "system", "stock"])
        self.assertEqual(self.page.evaluate(PANES_JS), ["wtab-launch", "wtab-memo", "wtab-system", "wtab-stock"])
        self.assertEqual(self.page.evaluate(ACTIVE_TAB_JS), "launch")
        self.assertEqual(self.page.evaluate(ACTIVE_PANE_JS), "wtab-launch")

    def test_tab_switching_still_works(self):
        for tab in ("memo", "system", "stock", "launch"):
            self.page.evaluate(f"document.querySelector('.wtab-btn[data-tab=\"{tab}\"]').click()")
            self.page.settle(0.4)
            self.assertEqual(self.page.evaluate(ACTIVE_PANE_JS), f"wtab-{tab}")


@unittest.skipUnless(find_browser(), "Chrome/Edge 가 설치되어 있지 않다")
class TestWidgetWithDisabledModules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._harness = FrontendHarness(modules={"launch": False, "stock": False})
        cls.page = cls._harness.__enter__()
        open_widget(cls.page)

    @classmethod
    def tearDownClass(cls):
        cls._harness.__exit__(None, None, None)

    def test_tabs_of_disabled_modules_are_removed(self):
        self.assertEqual(self.page.evaluate(TABS_JS), ["memo", "system"])
        self.assertEqual(self.page.evaluate(PANES_JS), ["wtab-memo", "wtab-system"])

    def test_active_tab_moves_to_the_first_remaining_tab(self):
        self.assertEqual(self.page.evaluate(ACTIVE_TAB_JS), "memo")
        self.assertEqual(self.page.evaluate(ACTIVE_PANE_JS), "wtab-memo")

    def test_remaining_tabs_still_switch(self):
        self.page.evaluate("document.querySelector('.wtab-btn[data-tab=\"system\"]').click()")
        self.page.settle(0.4)
        self.assertEqual(self.page.evaluate(ACTIVE_PANE_JS), "wtab-system")


@unittest.skipUnless(find_browser(), "Chrome/Edge 가 설치되어 있지 않다")
class TestWidgetWithNoOptionalModules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._harness = FrontendHarness(modules={"launch": False, "notes": False, "stock": False})
        cls.page = cls._harness.__enter__()
        open_widget(cls.page)

    @classmethod
    def tearDownClass(cls):
        cls._harness.__exit__(None, None, None)

    def test_system_is_the_only_tab_left_and_becomes_active(self):
        self.assertEqual(self.page.evaluate(TABS_JS), ["system"])
        self.assertEqual(self.page.evaluate(ACTIVE_PANE_JS), "wtab-system")


if __name__ == "__main__":
    unittest.main()
