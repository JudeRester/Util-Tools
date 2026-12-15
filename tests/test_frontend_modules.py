"""
tests/test_frontend_modules.py
프론트엔드 모듈 로더(web/js/module_loader.js)를 헤드리스 Chrome 으로 검증한다. Chrome/Edge 가 없으면 건너뛴다.

- 지연 로드(패널 조각과 스크립트는 처음 열 때 한 번만), 늦은 DOMContentLoaded 리스너 실행
- 로드 중 다른 탭으로 이동하는 경합
- 푸시 이벤트의 버퍼링과 재생
- 모듈 비활성화 시 네비게이션/패널 제거와 초기 탭 대체
"""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "scripts"))
import env_isolation  # core/services 임포트보다 먼저 호출: 실제 data/app.db 보호
env_isolation.bootstrap()

import json
import unittest

from frontend_harness import FrontendHarness, find_browser

ACTIVE_PANE = "document.querySelector('.tab-pane.active')?.id"


def count_requests(page, fragment):
    return sum(1 for url in page.network_requests() if fragment in url)


@unittest.skipUnless(find_browser(), "Chrome/Edge 가 설치되어 있지 않다")
class TestLazyLoading(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._harness = FrontendHarness()
        cls.page = cls._harness.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls._harness.__exit__(None, None, None)

    def setUp(self):
        self.page.open()
        self.page.reset_to_system_tab()
        self.page.open()

    def test_get_modules_describes_every_module(self):
        info = self.page.evaluate("eel.get_modules()().then(r => ({status: r.status, count: r.data.length, "
                                  "diff: r.data.find(m => m.id === 'diff')}))")
        self.assertEqual(info["status"], "success")
        self.assertEqual(info["count"], 22)
        self.assertEqual(info["diff"]["state"], "enabled")
        self.assertEqual(info["diff"]["frontend"]["panel"], "modules/diff/panel.html")

    def test_pilot_modules_are_not_loaded_until_opened(self):
        self.assertFalse(self.page.evaluate("!!document.getElementById('tab-diff') || !!document.getElementById('tab-qr')"))
        for fragment in ("diff_checker.js", "qr_toolkit.js", "jsqr.min.js", "qrcode.min.js", "modules/diff/panel.html", "modules/qr/panel.html"):
            self.assertEqual(count_requests(self.page, fragment), 0, fragment)
        self.assertEqual(self.page.evaluate("typeof initDiffChecker"), "undefined")

    def test_opening_a_lazy_tab_loads_panel_and_scripts_once(self):
        self.page.mark()
        self.page.evaluate("switchTab('diff')")
        self.page.wait_for(f"{ACTIVE_PANE} === 'tab-diff'")
        self.page.wait_for("typeof initDiffChecker === 'function'")
        self.assertEqual(count_requests(self.page, "modules/diff/panel.html"), 1)
        self.assertEqual(count_requests(self.page, "js/diff_checker.js"), 1)
        self.assertTrue(self.page.evaluate("!!document.getElementById('diff-orig-text')"))

        self.page.evaluate("switchTab('system')")
        self.page.evaluate("switchTab('diff')")
        self.page.settle(0.8)
        self.assertEqual(self.page.evaluate(ACTIVE_PANE), "tab-diff")
        self.assertEqual(count_requests(self.page, "modules/diff/panel.html"), 1, "다시 열어도 조각을 다시 받지 않는다")
        self.assertEqual(count_requests(self.page, "js/diff_checker.js"), 1)
        self.assertEqual(self.page.console_errors(since_mark=True), [])

    def test_lazy_tab_with_several_scripts_loads_them_in_order(self):
        self.page.evaluate("switchTab('qr')")
        self.page.wait_for(f"{ACTIVE_PANE} === 'tab-qr'")
        self.page.wait_for("typeof initQrToolkit === 'function' && typeof jsQR === 'function' && typeof QRCode !== 'undefined'")
        for name in ("jsqr.min.js", "qrcode.min.js", "qr_toolkit.js"):
            self.assertEqual(count_requests(self.page, "js/" + name), 1, name)
        self.assertEqual(self.page.console_errors(), [])

    def test_dropdown_click_on_lazy_item_activates_tab_and_label(self):
        self.page.evaluate("document.querySelector('.tab-dropdown-item[data-tab=\"diff\"]').click()")
        self.page.wait_for(f"{ACTIVE_PANE} === 'tab-diff'")
        label = self.page.evaluate("document.getElementById('viewer-diagram-label').textContent")
        self.assertEqual(label, "텍스트 Diff 비교")
        self.assertTrue(self.page.evaluate("document.getElementById('viewer-diagram-tab-btn').classList.contains('active')"))
        self.assertTrue(self.page.evaluate("document.querySelector('.tab-dropdown-item[data-tab=\"diff\"]').classList.contains('active')"))

    def test_switching_away_while_a_tab_is_loading_does_not_steal_focus(self):
        self.page.evaluate("switchTab('qr'); switchTab('system');")
        self.page.settle(2.0)
        self.assertEqual(self.page.evaluate(ACTIVE_PANE), "tab-system")
        self.assertEqual(self.page.console_errors(), [])

    def test_failed_load_shows_error_and_can_be_retried(self):
        result = self.page.evaluate("""
(async () => {
  AppModules._setModules(AppModules.modules().concat([{
    id: 'broken', label: 'Broken', icon: '', group: null, enabled: true,
    frontend: {tab: 'broken', scripts: [], panel: 'modules/does-not-exist/panel.html', events: []}}]));
  let firstError = null;
  try { await AppModules.ensureLoaded('broken'); } catch (e) { firstError = String(e.message); }
  const retryable = !AppModules._state.loading.has('broken');
  return {firstError, retryable};
})()
""")
        self.assertIn("패널 조각을 불러오지 못했습니다", result["firstError"])
        self.assertTrue(result["retryable"], "실패한 로드는 다음 시도에서 다시 수행되어야 한다")


@unittest.skipUnless(find_browser(), "Chrome/Edge 가 없다")
class TestLateDomContentLoaded(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._harness = FrontendHarness()
        cls.page = cls._harness.__enter__()
        cls.page.open()

    @classmethod
    def tearDownClass(cls):
        cls._harness.__exit__(None, None, None)

    def test_listener_registered_by_a_lazy_script_runs_after_load(self):
        result = self.page.evaluate("""
(async () => {
  const code = "window.__late = (window.__late || 0); document.addEventListener('DOMContentLoaded', () => { window.__late += 1; });";
  const url = URL.createObjectURL(new Blob([code], {type: 'text/javascript'}));
  await AppModules.loadScript(url);
  return {late: window.__late, collectorCleared: AppModules._state.lateListeners === null};
})()
""")
        self.assertEqual(result["late"], 1, "지연 로드된 스크립트의 DOMContentLoaded 리스너는 로드 직후 한 번 실행된다")
        self.assertTrue(result["collectorCleared"])

    def test_two_scripts_each_get_their_own_listeners_run_once(self):
        result = self.page.evaluate("""
(async () => {
  window.__order = [];
  const mk = (id) => URL.createObjectURL(new Blob([`document.addEventListener('DOMContentLoaded', () => window.__order.push('${id}'));`], {type: 'text/javascript'}));
  await Promise.all([AppModules.loadScript(mk('a')), AppModules.loadScript(mk('b'))]);
  return window.__order;
})()
""")
        self.assertEqual(result, ["a", "b"])

    def test_same_script_is_loaded_only_once(self):
        result = self.page.evaluate("""
(async () => {
  window.__count = 0;
  const url = URL.createObjectURL(new Blob(["window.__count += 1;"], {type: 'text/javascript'}));
  await Promise.all([AppModules.loadScript(url), AppModules.loadScript(url)]);
  await AppModules.loadScript(url);
  return window.__count;
})()
""")
        self.assertEqual(result, 1)

    def test_listener_error_does_not_break_other_listeners(self):
        result = self.page.evaluate("""
(async () => {
  window.__after = 0;
  const code = "document.addEventListener('DOMContentLoaded', () => { throw new Error('boom'); }); document.addEventListener('DOMContentLoaded', () => { window.__after += 1; });";
  await AppModules.loadScript(URL.createObjectURL(new Blob([code], {type: 'text/javascript'})));
  return window.__after;
})()
""")
        self.assertEqual(result, 1)


@unittest.skipUnless(find_browser(), "Chrome/Edge 가 없다")
class TestEventBuffering(unittest.TestCase):
    """모듈이 로드되기 전에 도착한 백엔드 푸시 이벤트를 놓치지 않는다."""

    @classmethod
    def setUpClass(cls):
        cls._harness = FrontendHarness()
        cls.page = cls._harness.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls._harness.__exit__(None, None, None)

    def setUp(self):
        self.page.open()
        self.page.reset_to_system_tab()
        self.page.open()

    SETUP_JS = """
(() => {
  window.__got = [];
  const script = "function onFake(p) { window.__got.push(p); } window.eel['expose'](onFake, 'on_fake_event'); window.__fakeLoads = (window.__fakeLoads || 0) + 1;";
  const panel = "<section id=\\"tab-fake\\" class=\\"tab-pane\\"><div id=\\"fake-root\\"></div></section>";
  const mod = {id: 'fake', label: 'Fake', icon: '', group: null, enabled: true,
    frontend: {tab: 'fake', events: ['on_fake_event'],
      panel: URL.createObjectURL(new Blob([panel], {type: 'text/html'})),
      scripts: [URL.createObjectURL(new Blob([script], {type: 'text/javascript'}))]}};
  AppModules._setModules(AppModules.modules().concat([mod]));
  AppModules._registerManagedEvents([mod]);
  return true;
})()
"""

    def test_events_before_module_load_are_buffered_loaded_and_replayed_in_order(self):
        self.page.evaluate(self.SETUP_JS)
        self.page.evaluate("[1, 2, 3].forEach(n => eel._exposed_functions['on_fake_event']({n}))")
        self.page.wait_for("window.__got.length === 3")
        self.assertEqual(self.page.evaluate("window.__got.map(p => p.n)"), [1, 2, 3])
        self.assertEqual(self.page.evaluate("window.__fakeLoads"), 1, "모듈은 한 번만 로드된다")
        self.assertTrue(self.page.evaluate("!!document.getElementById('fake-root')"), "이벤트로 로드해도 패널이 마운트된다")
        self.assertEqual(self.page.evaluate(ACTIVE_PANE), "tab-system", "이벤트로 로드해도 활성 탭은 바뀌지 않는다")

        self.page.evaluate("eel._exposed_functions['on_fake_event']({n: 4})")
        self.assertEqual(self.page.evaluate("window.__got.map(p => p.n)"), [1, 2, 3, 4])
        self.assertEqual(self.page.evaluate("window.__fakeLoads"), 1)

    def test_buffer_keeps_only_the_most_recent_events(self):
        self.page.evaluate(self.SETUP_JS)
        self.page.evaluate("for (let n = 1; n <= 250; n++) eel._exposed_functions['on_fake_event']({n})")
        self.page.wait_for("window.__got.length === 200")
        got = self.page.evaluate("window.__got.map(p => p.n)")
        self.assertEqual((got[0], got[-1]), (51, 250))

    def test_module_with_a_static_handler_is_not_intercepted(self):
        result = self.page.evaluate("""
(() => {
  window.__static = [];
  eel['expose'](function onStatic(p) { window.__static.push(p); }, 'on_static_event');
  AppModules._registerManagedEvents([{id: 'staticmod', enabled: true, frontend: {events: ['on_static_event']}}]);
  eel._exposed_functions['on_static_event']({n: 1});
  return {got: window.__static.length, managed: AppModules._events.has('on_static_event')};
})()
""")
        self.assertEqual(result, {"got": 1, "managed": False})

    def test_unmanaged_expose_calls_still_work(self):
        result = self.page.evaluate("""
(() => {
  window.__plain = 0;
  eel['expose'](function plainHandler() { window.__plain += 1; }, 'on_plain_event');
  eel._exposed_functions['on_plain_event']();
  return window.__plain;
})()
""")
        self.assertEqual(result, 1)


@unittest.skipUnless(find_browser(), "Chrome/Edge 가 없다")
class TestDisabledModules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._harness = FrontendHarness(
            modules={"diff": False, "qr": False, "csv": False},
            app_settings={"active_tab_id": "diff"})
        cls.page = cls._harness.__enter__()
        cls.page.open()

    @classmethod
    def tearDownClass(cls):
        cls._harness.__exit__(None, None, None)

    def test_disabled_tabs_are_absent_from_navigation_and_dom(self):
        for tab in ("diff", "qr", "csv"):
            self.assertFalse(self.page.evaluate(f"!!document.querySelector('[data-tab=\"{tab}\"]')"), tab)
            self.assertFalse(self.page.evaluate(f"!!document.getElementById('tab-{tab}')"), tab)
        for tab in ("markdown", "ocr", "redmine", "system"):
            self.assertTrue(self.page.evaluate(f"!!document.querySelector('[data-tab=\"{tab}\"]')"), tab)

    def test_saved_active_tab_of_a_disabled_module_falls_back_to_first_tab(self):
        self.assertEqual(self.page.evaluate(ACTIVE_PANE), "tab-system")

    def test_switching_to_a_disabled_tab_is_ignored(self):
        self.page.evaluate("switchTab('diff')")
        self.page.settle(0.5)
        self.assertEqual(self.page.evaluate(ACTIVE_PANE), "tab-system")
        self.assertFalse(self.page.evaluate("AppModules.isTabEnabled('diff')"))
        self.assertTrue(self.page.evaluate("AppModules.isTabEnabled('markdown')"))

    def test_backend_returns_module_disabled_for_the_disabled_modules_rpc(self):
        result = self.page.evaluate("eel.compute_text_diff('a', 'b', {})()")
        self.assertEqual((result["code"], result["module"]), ("module_disabled", "diff"))

    def test_page_loads_without_console_errors(self):
        self.assertEqual(self.page.console_errors(), [])


@unittest.skipUnless(find_browser(), "Chrome/Edge 가 없다")
class TestWholeGroupDisabled(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        viewers = ["csv", "markdown", "mermaid", "slicer", "whisper", "ocr", "diff", "qr"]
        cls._harness = FrontendHarness(modules={m: False for m in viewers})
        cls.page = cls._harness.__enter__()
        cls.page.open()

    @classmethod
    def tearDownClass(cls):
        cls._harness.__exit__(None, None, None)

    def test_dropdown_group_without_items_is_not_rendered(self):
        self.assertFalse(self.page.evaluate("!!document.getElementById('viewer-diagram-dropdown')"))
        self.assertTrue(self.page.evaluate("!!document.getElementById('workspace-dropdown')"))

    def test_remaining_tabs_still_switch(self):
        self.page.mark()
        for tab in ("launch", "notes", "calendar", "emails", "redmine", "system"):
            self.page.evaluate(f"switchTab('{tab}')")
            self.page.settle(0.6)
            self.assertEqual(self.page.evaluate(ACTIVE_PANE), f"tab-{tab}", tab)
        self.assertEqual(self.page.console_errors(since_mark=True), [])


if __name__ == "__main__":
    unittest.main()
