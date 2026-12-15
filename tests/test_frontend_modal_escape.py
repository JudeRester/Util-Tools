"""
tests/test_frontend_modal_escape.py
Esc 키로 최상단 모달을 닫는 동작(web/js/app.js closeTopmostModalOnEscape)을 헤드리스 Chrome 으로 검증한다.
Chrome/Edge 가 없으면 건너뛴다.

모달마다 여는/닫는 클래스가 다르다(show 또는 active). 그래서 열 때는 두 클래스를 모두 주고,
"닫힘"은 각 모달의 닫기 버튼 클릭 횟수(스파이)로 판정한다.
"""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "scripts"))
import env_isolation
env_isolation.bootstrap()

import unittest

from frontend_harness import FrontendHarness, find_browser

PRESS_ESC = "document.body.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true, cancelable: true}))"
EXCLUDED = ("app-dialog-modal", "eml-progress-modal")
SPY_SCRIPT = """(() => {
    window.__escClicks = {};
    document.querySelectorAll('.modal-overlay').forEach(el => {
        el.querySelectorAll('.modal-close-btn').forEach(btn => {
            if (btn.__escSpy) return;
            btn.__escSpy = true;
            btn.addEventListener('click', () => { window.__escClicks[el.id] = (window.__escClicks[el.id] || 0) + 1; }, true);
        });
    });
    return true;
})()"""


@unittest.skipUnless(find_browser(), "Chrome/Edge 가 설치되어 있지 않다")
class TestModalEscape(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._harness = FrontendHarness()
        cls.page = cls._harness.__enter__()
        cls.page.open()
        cls.page.evaluate("Promise.all(AppModules.modules().map(m => AppModules.ensureLoaded(m.id))).then(() => true)", timeout=120)
        cls.page.evaluate(SPY_SCRIPT)

    @classmethod
    def tearDownClass(cls):
        cls._harness.__exit__(None, None, None)

    def setUp(self):
        self.page.evaluate("(() => { document.querySelectorAll('.modal-overlay').forEach(el => { "
                           "el.classList.remove('show', 'active'); el.style.zIndex = ''; }); "
                           "window.__escClicks = {}; return true; })()")
        self.page.mark()

    def open_modal(self, modal_id):
        self.page.evaluate(f"(() => {{ const el = document.getElementById('{modal_id}'); "
                           f"el.style.display = ''; el.classList.add('show', 'active'); return true; }})()")

    def press_escape(self):
        self.page.evaluate(PRESS_ESC)
        self.page.settle(0.3)

    def clicks(self, modal_id):
        return self.page.evaluate(f"window.__escClicks['{modal_id}'] || 0")

    def test_every_closable_modal_gets_its_close_button_clicked(self):
        ids = self.page.evaluate("Array.from(document.querySelectorAll('.modal-overlay')).map(el => el.id)")
        ids = [i for i in ids if i not in EXCLUDED]
        self.assertGreaterEqual(len(ids), 18)
        wrong = {}
        for modal_id in ids:
            self.page.evaluate("window.__escClicks = {}; true")
            self.open_modal(modal_id)
            self.press_escape()
            total = self.page.evaluate("Object.values(window.__escClicks).reduce((a, b) => a + b, 0)")
            if self.clicks(modal_id) != 1 or total != 1:
                wrong[modal_id] = self.page.evaluate("window.__escClicks")
            self.page.evaluate(f"document.getElementById('{modal_id}').classList.remove('show', 'active'); true")
        self.assertEqual(wrong, {})
        self.assertEqual(self.page.console_errors(since_mark=True), [])

    def test_real_close_handlers_hide_the_modal(self):
        """실제 열기/닫기 함수를 쓰는 모달은 Esc 로 화면에서 사라진다."""
        self.page.evaluate("openModuleManager().then(() => true)")
        self.page.wait_for("document.querySelectorAll('.module-row').length > 0")
        self.press_escape()
        self.assertEqual(self.page.evaluate("getComputedStyle(document.getElementById('module-manager-modal')).display"), "none")
        self.page.evaluate("openBackupModal().then(() => true)")
        self.page.wait_for("getComputedStyle(document.getElementById('backup-modal')).display !== 'none'")
        self.press_escape()
        self.assertEqual(self.page.evaluate("getComputedStyle(document.getElementById('backup-modal')).display"), "none")

    def test_only_the_topmost_modal_closes_per_press(self):
        order = self.page.evaluate("Array.from(document.querySelectorAll('.modal-overlay')).map(el => el.id)")
        lower, upper = "module-manager-modal", "backup-modal"
        self.assertLess(order.index(lower), order.index(upper))
        self.open_modal(lower)
        self.open_modal(upper)
        self.press_escape()
        self.assertEqual((self.clicks(upper), self.clicks(lower)), (1, 0))
        self.page.evaluate(f"document.getElementById('{upper}').classList.remove('show', 'active'); true")
        self.press_escape()
        self.assertEqual((self.clicks(upper), self.clicks(lower)), (1, 1))

    def test_higher_z_index_wins_over_dom_order(self):
        lower, upper = "module-manager-modal", "backup-modal"
        self.open_modal(lower)
        self.open_modal(upper)
        self.page.evaluate(f"document.getElementById('{lower}').style.zIndex = '99999'; true")
        self.press_escape()
        self.assertEqual((self.clicks(lower), self.clicks(upper)), (1, 0))

    def test_confirm_dialog_consumes_escape_and_leaves_modal_open(self):
        self.open_modal("module-manager-modal")
        self.page.evaluate("(() => { window.__confirmResult = 'pending'; "
                           "showAppConfirm('테스트', {title: 't'}).then(v => { window.__confirmResult = v; }); return true; })()")
        self.page.wait_for("document.getElementById('app-dialog-modal').classList.contains('show')")
        self.press_escape()
        self.page.wait_for("window.__confirmResult !== 'pending'")
        self.assertIs(self.page.evaluate("window.__confirmResult"), False)
        self.assertFalse(self.page.evaluate("document.getElementById('app-dialog-modal').classList.contains('show')"))
        self.assertEqual(self.clicks("module-manager-modal"), 0)
        self.press_escape()
        self.assertEqual(self.clicks("module-manager-modal"), 1)

    def test_progress_modal_is_never_closed_and_blocks_closing_others(self):
        self.open_modal("module-manager-modal")
        self.page.evaluate("document.getElementById('eml-progress-modal').classList.add('show', 'active'); true")
        self.press_escape()
        self.assertEqual(self.clicks("module-manager-modal"), 0)
        self.assertTrue(self.page.evaluate("document.getElementById('eml-progress-modal').classList.contains('show')"))

    def test_escape_without_open_modal_is_harmless(self):
        self.press_escape()
        self.assertEqual(self.page.evaluate("Object.keys(window.__escClicks).length"), 0)
        self.assertEqual(self.page.console_errors(since_mark=True), [])

    def test_modal_without_close_button_is_left_alone(self):
        self.page.evaluate("""(() => {
            const el = document.createElement('div');
            el.id = 'esc-test-no-close'; el.className = 'modal-overlay show';
            el.innerHTML = '<div class="modal-card">no close button</div>';
            document.body.appendChild(el);
            return true;
        })()""")
        self.press_escape()
        self.assertEqual(self.page.evaluate("getComputedStyle(document.getElementById('esc-test-no-close')).display"), "flex")
        self.page.evaluate("document.getElementById('esc-test-no-close').remove(); true")


if __name__ == "__main__":
    unittest.main()
