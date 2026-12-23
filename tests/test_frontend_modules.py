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
        self.assertEqual(info["count"], 23)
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



CORE_STARTUP_SCRIPTS = {"module_loader.js", "console.js", "drag_drop.js", "system.js", "module_manager.js", "backup.js", "app.js"}
EAGER_SCRIPTS = {"ai_search.js"}
LAZY_TABS = ["launch", "generator", "jsrunner", "notes", "redmine", "calendar", "emails", "csv", "markdown",
             "mermaid", "slicer", "whisper", "ocr", "diff", "qr"]


def _manifests():
    import glob
    import json as _json
    root = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
    result = {}
    for path in glob.glob(_os.path.join(root, "modules", "*", "manifest.json")):
        with open(path, encoding="utf-8") as f:
            data = _json.load(f)
        result[data["id"]] = data
    return result, root


def _modal_ids(root, fragment):
    import re
    with open(_os.path.join(root, "web", *fragment.split("/")), encoding="utf-8") as f:
        return re.findall(r'<div id="([^"]+)" class="modal-overlay', f.read())


def _script_requests(page):
    return [url.split("/js/")[-1] for url in page.network_requests() if "/js/" in url and url.endswith(".js")]


def _push(page, name, *args):
    """Python 이 JS 함수를 호출하는 것과 같은 경로(eel.js 의 websocket onmessage)로 호출을 주입한다."""
    import json as _json
    message = _json.dumps({"call": 424242.5, "name": name, "args": list(args)})
    # webview2 모드(브리지)는 백엔드 evaluate_js 가 부르는 진입점 __ut_dispatch 를, Eel 모드는 websocket onmessage 를 쓴다.
    return page.evaluate(
        f"(window.eel && window.eel.__isBridge) ? window.__ut_dispatch([[{_json.dumps(name)}, {_json.dumps(list(args))}]]) "
        f": eel._websocket.onmessage({{data: {_json.dumps(message)}}}), true")


@unittest.skipUnless(find_browser(), "Chrome/Edge 가 없다")
class TestTelegramModule(unittest.TestCase):
    """옵트인 모듈(telegram): 활성화하면 탭/패널/모달/스크립트가 오류 없이 마운트된다."""

    @classmethod
    def setUpClass(cls):
        cls._harness = FrontendHarness(
            modules={"telegram": True},
            app_settings={"active_tab_id": "system"})
        cls.page = cls._harness.__enter__()
        cls.page.open()

    @classmethod
    def tearDownClass(cls):
        cls._harness.__exit__(None, None, None)

    def test_disabled_by_default_but_enabled_here(self):
        self.assertTrue(self.page.evaluate("AppModules.isTabEnabled('telegram')"))

    def test_opening_tab_mounts_panel_modal_and_runs_init_without_console_errors(self):
        self.page.mark()
        self.page.evaluate("switchTab('telegram')")
        self.page.wait_for(f"{ACTIVE_PANE} === 'tab-telegram'", timeout=30)
        self.page.wait_for("typeof initTelegramTab === 'function'", timeout=10)
        self.page.settle(0.8)
        self.assertTrue(self.page.evaluate("!!document.getElementById('tab-telegram')"))
        self.assertTrue(self.page.evaluate("!!document.querySelector('#module-modals > #tg-logout-modal')"))
        # 백엔드 릴레이가 없으므로 설정 뷰로 떨어지며, 그 과정에서 콘솔 오류가 없어야 한다
        self.assertEqual(self.page.console_errors(since_mark=True), [])

    def test_push_handlers_are_registered(self):
        self.page.evaluate("switchTab('telegram')")
        self.page.wait_for(f"{ACTIVE_PANE} === 'tab-telegram'", timeout=30)
        for name in ("on_telegram_message", "on_telegram_dialog_update", "on_telegram_ws_state",
                     "on_telegram_media_progress", "on_telegram_media_done", "on_telegram_topic_update"):
            self.assertEqual(
                self.page.evaluate(f"typeof (window.eel._exposed_functions['{name}'])"), "function", name)

    def test_media_messages_render_cards_with_limits(self):
        self.page.evaluate("switchTab('telegram')")
        self.page.wait_for(f"{ACTIVE_PANE} === 'tab-telegram'", timeout=30)
        self.page.wait_for("typeof tgOpenDialog === 'function'", timeout=10)
        self.page.evaluate("tgOpenDialog('55'); true")
        self.page.settle(0.8)
        self.page.mark()
        push = ("m => eel._exposed_functions['on_telegram_message']"
                "({chat_id: '55', unread: 0, message: m})")
        self.page.evaluate(f"""(() => {{ const p = {push};
            p({{id: 1, text: '[사진] 풍경', date: 1734400000, out: false,
                media: {{type: 'photo', downloadable: true, file_name: null, mime: 'image/jpeg', size: 2048, caption: '풍경'}}}});
            p({{id: 2, text: '[문서]', date: 1734400001, out: false,
                media: {{type: 'document', downloadable: true, file_name: '<b>보고서</b>.pdf', mime: 'application/pdf', size: 120345, caption: null}}}});
            p({{id: 3, text: '[문서]', date: 1734400002, out: false,
                media: {{type: 'document', downloadable: true, file_name: 'big.iso', mime: null, size: 60 * 1024 * 1024, caption: null}}}});
            p({{id: 4, text: '[위치]', date: 1734400003, out: false,
                media: {{type: 'location', downloadable: false, file_name: null, mime: null, size: null, caption: null}}}});
            return true; }})()""")
        card = "document.querySelector('#tg-messages .tg-media[data-msg=\"{}\"]')"
        self.assertTrue(self.page.evaluate("!!" + card.format(1) + "?.querySelector('.tg-media-preview-btn')"))
        self.assertTrue(self.page.evaluate("!!" + card.format(1) + "?.querySelector('.tg-media-save-btn')"))
        self.assertIn("풍경", self.page.evaluate(card.format(1) + ".closest('.tg-msg').textContent"))
        self.assertNotIn("[사진]", self.page.evaluate(card.format(1) + ".closest('.tg-msg').textContent"))
        # 파일 이름은 텍스트로만(HTML 로 해석하지 않음), 문서에는 미리보기 버튼이 없다
        self.assertEqual(self.page.evaluate(card.format(2) + ".querySelector('.tg-media-name').textContent"), "<b>보고서</b>.pdf")
        self.assertFalse(self.page.evaluate("!!" + card.format(2) + ".querySelector('b')"))
        self.assertFalse(self.page.evaluate("!!" + card.format(2) + ".querySelector('.tg-media-preview-btn')"))
        # 한도(기본 50 MB) 초과: 버튼 없이 안내만
        self.assertFalse(self.page.evaluate("!!" + card.format(3) + ".querySelector('button')"))
        self.assertIn("50 MB", self.page.evaluate(card.format(3) + ".querySelector('.tg-media-note').textContent"))
        # 받을 수 없는 미디어(위치): 버튼 없음
        self.assertFalse(self.page.evaluate("!!" + card.format(4) + ".querySelector('button')"))
        self.assertEqual(self.page.console_errors(since_mark=True), [])

    def test_preview_and_save_flows(self):
        self.page.evaluate("switchTab('telegram')")
        self.page.wait_for(f"{ACTIVE_PANE} === 'tab-telegram'", timeout=30)
        self.page.wait_for("typeof tgOpenDialog === 'function'", timeout=10)
        self.page.evaluate("tgOpenDialog('66'); true")
        self.page.settle(0.8)
        self.page.mark()
        # RPC 대역: 미리보기는 1x1 PNG, 저장은 시작 응답 후 완료 이벤트
        self.page.evaluate("""(() => {
            window.__tgOrig = {p: eel.telegram_media_preview, d: eel.telegram_media_download};
            const png = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==';
            eel.telegram_media_preview = () => () => Promise.resolve({ok: true, data_url: png, mime: 'image/png', size: 68});
            eel.telegram_media_download = () => () => Promise.resolve({ok: true, status: 'started', download_id: 'dlX', path: 'C:\\\\t\\\\a.jpg'});
            eel._exposed_functions['on_telegram_message']({chat_id: '66', unread: 0, message:
                {id: 9, text: '[사진]', date: 1734400000, out: false,
                 media: {type: 'photo', downloadable: true, file_name: null, mime: 'image/jpeg', size: 68, caption: null}}});
            return true; })()""")
        card = "document.querySelector('#tg-messages .tg-media[data-msg=\"9\"]')"
        try:
            self.page.evaluate(card + ".querySelector('.tg-media-preview-btn').click(); true")
            self.page.wait_for("!!" + card + ".querySelector('.tg-media-preview img')", timeout=10)
            self.assertFalse(self.page.evaluate("!!" + card + ".querySelector('.tg-media-preview-btn')"))

            self.page.evaluate(card + ".querySelector('.tg-media-save-btn').click(); true")
            self.page.wait_for(card + ".querySelector('.tg-media-status').textContent.includes('받는 중')", timeout=10)
            self.page.evaluate("eel._exposed_functions['on_telegram_media_progress']({download_id: 'dlX', received: 34, total: 68}); true")
            self.assertIn("50%", self.page.evaluate(card + ".querySelector('.tg-media-status').textContent"))
            self.page.evaluate("eel._exposed_functions['on_telegram_media_done']({download_id: 'dlX', ok: true, path: 'C:\\\\t\\\\a.jpg', size: 68}); true")
            self.page.wait_for("!!" + card + ".querySelector('.tg-media-reveal-btn')", timeout=10)
            self.assertIn("저장했습니다", self.page.evaluate(card + ".querySelector('.tg-media-status').textContent"))
            self.assertEqual(self.page.console_errors(since_mark=True), [])
        finally:
            self.page.evaluate("eel.telegram_media_preview = __tgOrig.p; eel.telegram_media_download = __tgOrig.d; true")

    def test_text_selection_policy(self):
        """기본은 선택 가능, 조작 요소(버튼, 탭, 클릭 항목, 툴바)는 선택 안 됨. Markdown 미리보기와 텔레그램 본문은 드래그로 선택된다."""
        sel = "(el => el && getComputedStyle(el).userSelect)"
        # 조작 요소
        for q in (".tab-btn", "#tab-btn-wrapper .tab-btn .tab-label", "button", "nav"):
            self.assertEqual(self.page.evaluate(f"{sel}(document.querySelector('{q}'))"), "none", q)
        self.assertEqual(_drag_select(self.page, "#tab-btn-wrapper .tab-btn .tab-label"), "")
        self.page.evaluate("switchTab('markdown')")
        self.page.wait_for(f"{ACTIVE_PANE} === 'tab-markdown'", timeout=30)
        self.page.evaluate("(() => { document.getElementById('markdown-editor-input').value = '**굵게** 본문'; renderMarkdown(); return true; })()")
        self.page.wait_for("!!document.querySelector('#markdown-preview-output strong')", timeout=10)
        self.page.evaluate("document.querySelector('#markdown-preview-output strong').id = 'sel-probe-strong'; true")
        self.assertNotEqual(self.page.evaluate(f"{sel}(document.getElementById('markdown-preview-output'))"), "none")
        self.assertNotEqual(self.page.evaluate(f"{sel}(document.getElementById('sel-probe-strong'))"), "none")
        self.assertEqual(self.page.evaluate(f"{sel}(document.querySelector('.md-mode-btn'))"), "none")
        self.page.settle(0.4)
        expected = self.page.evaluate("document.getElementById('sel-probe-strong').textContent")
        self.assertTrue(expected)
        self.assertEqual(_drag_select(self.page, "#sel-probe-strong"), expected)

        self.page.evaluate("switchTab('telegram')")
        self.page.wait_for(f"{ACTIVE_PANE} === 'tab-telegram'", timeout=30)
        self.page.wait_for("typeof tgOpenDialog === 'function'", timeout=10)
        self.page.evaluate("tgOpenDialog('88'); true")
        self.page.settle(0.5)
        self.page.evaluate("eel._exposed_functions['on_telegram_message']({chat_id: '88', unread: 0, message: "
                           "{id: 5, text: '복사할 문장', date: 1734400000, out: false}}); true")
        self.page.wait_for("!!document.querySelector('#tg-messages .tg-msg[data-id=\"5\"]')", timeout=10)
        self.assertNotEqual(self.page.evaluate(f"{sel}(document.querySelector('#tg-messages .tg-msg[data-id=\"5\"]'))"), "none")
        self.assertEqual(self.page.evaluate(f"{sel}(document.querySelector('#tg-messages .tg-msg[data-id=\"5\"] .tg-msg-time'))"), "none")
        # 실제 마우스 드래그로 선택된다(릴레이가 없어 설정 화면이 떠 있으므로 대화 화면을 보이게 한 뒤 확인)
        self.page.evaluate("document.querySelectorAll('#tab-telegram .tg-view').forEach(v => v.classList.toggle('active', v.id === 'tg-view-chat')); true")
        self.page.settle(0.3)
        self.assertEqual(_drag_select(self.page, "#tg-messages .tg-msg[data-id=\"5\"]"), "복사할 문장")

    def test_threaded_bot_topics_flow(self):
        self.page.evaluate("switchTab('telegram')")
        self.page.wait_for(f"{ACTIVE_PANE} === 'tab-telegram'", timeout=30)
        self.page.wait_for("typeof tgOpenTopic === 'function'", timeout=10)
        self.page.mark()
        self.page.evaluate(THREAD_STUBS)
        ev = self.page.evaluate
        wait = self.page.wait_for
        try:
            ev("tgRefreshDialogs(); true")
            wait("!!document.querySelector('#tg-dialogs .tg-dialog[data-chat=\"77\"] .tg-thread-tag')")

            # 1) 스레드 봇을 열면 토픽 목록: 고정 먼저, 토픽별 안 읽은 수, 새 스레드 버튼, 입력은 "새 스레드로 보냄"
            ev("tgOpenDialog('77'); true")
            wait("document.querySelectorAll('#tg-messages .tg-topic').length === 3")
            self.assertEqual(ev(TOPIC_ORDER), [120, 130, 1])
            self.assertEqual(ev("document.querySelector('.tg-topic[data-topic=\"120\"] .tg-badge').textContent"), "2")
            self.assertTrue(ev("!!document.querySelector('#tg-conv-head .tg-topic-new')"))
            self.assertFalse(ev("document.getElementById('tg-compose-input').disabled"))
            self.assertIn("새 스레드", ev("document.getElementById('tg-compose-input').placeholder"))

            # 2) 열리지 않은 토픽에 온 푸시: 그 토픽 안 읽은 수만 오르고 순서가 바뀐다
            ev(PUSH % ("77", 130, 1, 601, "닫힌 쪽 새 소식", 1734400600, "false", 130))
            wait("document.querySelector('.tg-topic[data-topic=\"130\"] .tg-badge')?.textContent === '1'")
            self.assertEqual(ev(TOPIC_ORDER), [120, 130, 1])

            # 3) 토픽 열기: 그 토픽 history, 보내기는 topic_id 로, 같은 토픽 푸시는 바로 붙는다
            ev("tgOpenTopic(120); true")
            wait("!!Array.from(document.querySelectorAll('#tg-messages .tg-msg')).find(m => m.textContent.includes('토픽 120 메시지'))")
            self.assertIn(["history", "77", 120], ev("__calls"))
            self.assertTrue(ev("!!document.querySelector('#tg-conv-head .tg-topic-back')"))
            ev("document.getElementById('tg-compose-input').value = '토픽에 답장'; tgSendAction(); true")
            wait("__calls.some(c => c[0] === 'send')")
            self.assertIn(["send", "77", "토픽에 답장", 120], ev("__calls"))
            wait("Array.from(document.querySelectorAll('#tg-messages .tg-msg.out')).some(m => m.textContent.includes('토픽에 답장'))")
            before = ev("document.querySelectorAll('#tg-messages .tg-msg').length")
            ev(PUSH % ("77", 120, 0, 602, "바로 붙는 푸시", 1734400700, "false", 120))
            wait(f"document.querySelectorAll('#tg-messages .tg-msg').length === {before + 1}")

            # 4) 닫힌 토픽은 입력을 막고, topic_update 로 다시 열리면 풀린다. 열린 토픽이 삭제되면 목록으로
            ev("tgOpenTopic(130); true")
            wait("document.getElementById('tg-compose-input').disabled === true")
            self.assertIn("닫힌", ev("document.getElementById('tg-compose-input').placeholder"))
            ev("eel._exposed_functions['on_telegram_topic_update']({chat_id: '77', deleted: false, "
               "topic: {topic_id: 130, title: '닫힌 작업', general: false, closed: false, pinned: false, unread: 0, "
               "icon_emoji: '📝', icon_color: 0, last_message: null}}); true")
            wait("document.getElementById('tg-compose-input').disabled === false")
            ev("eel._exposed_functions['on_telegram_topic_update']({chat_id: '77', deleted: true, topic: {topic_id: 130}}); true")
            wait("document.querySelectorAll('#tg-messages .tg-topic').length === 2")
            self.assertEqual(ev(TOPIC_ORDER), [120, 1])

            # 5) 목록에서 보낸 메시지는 새 스레드가 되고, 그 스레드를 연다. 제목은 첫 메시지 앞부분으로 채운다
            ev("document.getElementById('tg-compose-input').value = '새 스레드 첫 글\\n둘째 줄'; tgSendAction(); true")
            wait("__calls.some(c => c[0] === 'history' && c[2] === 140)")
            self.assertIn(["create", "77", "새 스레드 첫 글\n둘째 줄", "새 스레드 첫 글"], ev("__calls"))
            long_text = "가" * 50
            ev(f"tgBackToTopics(); document.getElementById('tg-compose-input').value = '{long_text}'; tgSendAction(); true")
            wait("__calls.some(c => c[0] === 'history' && c[2] === 141)")
            self.assertIn(["create", "77", long_text, "가" * 40 + "…"], ev("__calls"))

            # 6) 새 스레드 모달: 제목과 첫 메시지
            ev("tgOpenTopicModal(); document.getElementById('tg-topic-title').value = '모달 제목'; "
               "document.getElementById('tg-topic-text').value = '모달 첫 글'; tgCreateTopicConfirm(); true")
            wait("__calls.some(c => c[0] === 'create' && c[3] === '모달 제목')")
            wait("!document.getElementById('tg-topic-modal').classList.contains('show')")

            # 7) 사용자 생성을 막은 봇: 새 스레드 버튼 없음, 목록에서는 입력 불가, General 에서는 그 토픽으로 보낸다
            ev("tgOpenDialog('78'); true")
            wait("document.querySelectorAll('#tg-messages .tg-topic').length === 1")
            self.assertFalse(ev("!!document.querySelector('#tg-conv-head .tg-topic-new')"))
            self.assertTrue(ev("document.getElementById('tg-compose-input').disabled"))
            ev("tgOpenTopic(1); true")
            wait("document.getElementById('tg-compose-input').disabled === false")
            ev("document.getElementById('tg-compose-input').value = '일반 글'; tgSendAction(); true")
            wait("__calls.some(c => c[0] === 'send' && c[1] === '78')")
            self.assertIn(["send", "78", "일반 글", 1], ev("__calls"))

            # 8) General 이 없는 봇: 목록은 있는 토픽만, 목록에서 보낸 글은 새 스레드, 토픽을 열면 그 토픽으로 보낸다
            ev("tgOpenDialog('79'); true")
            wait("document.querySelectorAll('#tg-messages .tg-topic').length === 2")
            self.assertEqual(ev(TOPIC_ORDER), [210, 220])
            self.assertIn("새 스레드", ev("document.getElementById('tg-compose-input').placeholder"))
            ev("tgOpenTopic(220); true")
            wait("document.getElementById('tg-compose-input').disabled === false")
            ev("document.getElementById('tg-compose-input').value = 'B 에 답장'; tgSendAction(); true")
            wait("__calls.some(c => c[0] === 'send' && c[1] === '79')")
            self.assertIn(["send", "79", "B 에 답장", 220], ev("__calls"))
            self.assertEqual(self.page.console_errors(since_mark=True), [])
        finally:
            ev("Object.keys(__tgOrig2).forEach(n => { eel[n] = __tgOrig2[n]; }); true")


# 스레드 흐름 테스트용 RPC 대역(contract v1.2 응답 형태)
def _drag_select(page, selector):
    """selector 첫 텍스트 노드 위를 실제 마우스(CDP Input)로 드래그하고 선택된 문자열을 돌려준다."""
    box = page.evaluate("(() => { const el = document.querySelector('" + selector.replace("'", "\\'") + "'); "
                        "const r = document.createRange(); r.selectNodeContents(el.firstChild); const b = r.getBoundingClientRect(); "
                        "getSelection().removeAllRanges(); return [b.left, b.top, b.right, b.bottom]; })()")
    y = (box[1] + box[3]) / 2
    page.cdp.send("Input.dispatchMouseEvent", {"type": "mousePressed", "x": box[0] + 1, "y": y, "button": "left", "clickCount": 1})
    page.cdp.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": box[2] - 1, "y": y, "button": "left"})
    page.cdp.send("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": box[2] - 1, "y": y, "button": "left", "clickCount": 1})
    return page.evaluate("getSelection().toString()")


THREAD_STUBS = r"""(() => {
    window.__tgOrig2 = {};
    ['telegram_dialogs', 'telegram_topics', 'telegram_history', 'telegram_send', 'telegram_create_topic']
        .forEach(n => { __tgOrig2[n] = eel[n]; });
    window.__calls = [];
    const topic = (id, title, extra) => Object.assign({topic_id: id, title, general: false, closed: false, pinned: false,
        unread: 0, icon_emoji: null, icon_color: 0, last_message: null}, extra || {});
    const lm = (id, text, date, tid) => ({id, text, date, out: false, topic_id: tid});
    const dialogs = [
        {chat_id: '77', title: 'Thread Bot', username: 'tbot', unread: 3, last_message: null, threaded: true, can_create_topics: true},
        {chat_id: '78', title: 'Locked Bot', username: 'lbot', unread: 0, last_message: null, threaded: true, can_create_topics: false},
        {chat_id: '79', title: 'No General Bot', username: 'ngbot', unread: 0, last_message: null, threaded: true, can_create_topics: true},
    ];
    const topics = {
        '77': [topic(120, '번역', {pinned: true, unread: 2, icon_color: 7322096, last_message: lm(461, '최근', 1734400300, 120)}),
               topic(130, '닫힌 작업', {closed: true, icon_emoji: '📝', last_message: lm(300, 'old', 1734300000, 130)}),
               topic(1, 'General', {general: true})],
        '78': [topic(1, 'General', {general: true})],
        // General 이 삭제되어 목록에 없는 봇(실제 서버 상태, ForumTopicDeleted(id=1))
        '79': [topic(210, '작업 A', {last_message: lm(800, 'a', 1734400800, 210)}), topic(220, '작업 B')],
    };
    let nextId = 140;
    eel.telegram_dialogs = () => () => Promise.resolve({ok: true, dialogs: JSON.parse(JSON.stringify(dialogs))});
    eel.telegram_topics = (chat) => () => { __calls.push(['topics', chat]);
        return Promise.resolve({ok: true, chat_id: chat, topics: JSON.parse(JSON.stringify(topics[chat])), next_offset: null}); };
    eel.telegram_history = (chat, limit, before, tid) => () => { __calls.push(['history', chat, tid]);
        return Promise.resolve({ok: true, chat_id: chat, topic_id: tid,
            messages: [{id: 461, text: '토픽 ' + tid + ' 메시지', date: 1734400300, out: false, topic_id: tid}]}); };
    eel.telegram_send = (chat, text, tid) => () => { __calls.push(['send', chat, text, tid]);
        return Promise.resolve({ok: true, message: {id: 500 + __calls.length, text, date: 1734400400, out: true, topic_id: tid}}); };
    eel.telegram_create_topic = (chat, text, title) => () => { __calls.push(['create', chat, text, title]);
        const t = topic(nextId++, title || '새 스레드');
        topics[chat].unshift(t);
        return Promise.resolve({ok: true, topic: t, message: {id: 700, text, date: 1734400500, out: true, topic_id: t.topic_id}}); };
    return true;
})()"""
TOPIC_ORDER = "Array.from(document.querySelectorAll('#tg-messages .tg-topic')).map(e => Number(e.dataset.topic))"
PUSH = ("eel._exposed_functions['on_telegram_message']({chat_id: '%s', unread: 5, topic_id: %d, topic_unread: %d, "
        "message: {id: %d, text: '%s', date: %d, out: %s, topic_id: %d}}); true")


class TestEveryModuleIsLazy(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._harness = FrontendHarness()
        cls.page = cls._harness.__enter__()
        cls.manifests, cls.root = _manifests()

    @classmethod
    def tearDownClass(cls):
        cls._harness.__exit__(None, None, None)

    def setUp(self):
        self.page.open()
        self.page.reset_to_system_tab()
        self.page.open()

    def test_only_core_and_eager_scripts_are_requested_at_startup(self):
        self.assertEqual(set(_script_requests(self.page)), CORE_STARTUP_SCRIPTS | EAGER_SCRIPTS)
        self.assertFalse(self.page.evaluate("!!document.querySelector('.tab-pane:not(#tab-system)')"),
                         "system 외의 패널은 처음 열기 전까지 DOM 에 없어야 한다")
        self.assertEqual(self.page.evaluate("document.querySelectorAll('#module-modals > .modal-overlay').length"),
                         len(_modal_ids(self.root, "modules/ai_search/modals.html")))

    def test_every_lazy_tab_mounts_panel_modals_and_scripts_exactly_once(self):
        self.page.mark()
        for tab in LAZY_TABS:
            with self.subTest(tab=tab):
                self.page.evaluate(f"switchTab('{tab}')")
                self.page.wait_for(f"{ACTIVE_PANE} === 'tab-{tab}'", timeout=30)
                self.page.settle(0.8)
                manifest = self.manifests[tab]
                modals = manifest["frontend"].get("modals")
                if modals:
                    for modal_id in _modal_ids(self.root, modals):
                        self.assertTrue(self.page.evaluate(f"!!document.querySelector('#module-modals > #{modal_id}')"),
                                        f"{tab}: #{modal_id} 가 #module-modals 에 마운트되지 않았다")
                        self.assertFalse(self.page.evaluate(f"!!document.querySelector('.tab-pane #{modal_id}')"),
                                         f"{tab}: #{modal_id} 가 .tab-pane 안에 있다")
        requests = _script_requests(self.page)
        for tab in LAZY_TABS:
            for script in self.manifests[tab]["frontend"]["scripts"]:
                self.assertEqual(requests.count(script), 1, f"{tab}: {script} 요청 횟수")
        self.assertEqual(self.page.console_errors(since_mark=True), [])

    def test_modals_survive_tab_switches(self):
        self.page.evaluate("switchTab('launch')")
        self.page.wait_for(f"{ACTIVE_PANE} === 'tab-launch'")
        self.page.evaluate("switchTab('system')")
        self.page.settle(0.5)
        self.assertTrue(self.page.evaluate("!!document.getElementById('shortcuts-modal')"))

    def test_calendar_reminder_shows_a_toast_before_the_calendar_tab_is_ever_opened(self):
        self.assertFalse(self.page.evaluate("!!document.getElementById('tab-calendar')"))
        _push(self.page, "on_calendar_reminder_triggered",
              {"title": "주간 회의", "calendar_name": "팀", "reminder_minutes": 10, "time_display": "10:00"})
        self.page.wait_for("!!Array.from(document.querySelectorAll('#toast-container .toast-card')).find(t => t.textContent.includes('주간 회의'))",
                           timeout=20)
        self.assertEqual(self.page.evaluate(ACTIVE_PANE), "tab-system", "알림으로 모듈이 로드되어도 활성 탭은 바뀌지 않는다")
        self.assertEqual(_script_requests(self.page).count("calendar.js"), 1)
        self.assertTrue(self.page.evaluate("!!document.getElementById('tab-calendar')"))

    def test_burst_of_reminders_before_load_are_all_delivered_once(self):
        for index in range(3):
            _push(self.page, "on_calendar_reminder_triggered",
                  {"title": f"알림-{index}", "reminder_minutes": 5, "time_display": "09:00"})
        self.page.wait_for("document.querySelectorAll('#toast-container .toast-card').length >= 3", timeout=20)
        titles = self.page.evaluate("Array.from(document.querySelectorAll('#toast-container .toast-card')).map(t => t.textContent)")
        for index in range(3):
            self.assertEqual(sum(1 for t in titles if f"알림-{index}" in t), 1, f"알림-{index}")
        self.assertEqual(_script_requests(self.page).count("calendar.js"), 1)

    def test_whisper_progress_push_loads_the_module_and_runs_its_handler(self):
        _push(self.page, "on_whisper_progress", {"run_id": 1, "status": "TRANSCRIBING", "progress": 10, "phase_message": "시작"})
        self.page.wait_for("typeof setTranscribingUiState === 'function'", timeout=20)
        self.assertEqual(_script_requests(self.page).count("whisper.js"), 1)
        self.assertEqual(self.page.evaluate(ACTIVE_PANE), "tab-system")

    def test_push_for_a_name_with_no_handler_yet_is_replayed_when_a_handler_registers(self):
        _push(self.page, "on_replay_demo", {"n": 1})
        _push(self.page, "on_replay_demo", {"n": 2})
        result = self.page.evaluate("""
(() => {
  window.__demo = [];
  eel['expose'](function onReplayDemo(p) { window.__demo.push(p.n); }, 'on_replay_demo');
  return window.__demo;
})()
""")
        self.assertEqual(result, [1, 2])

    def test_pushes_arriving_through_the_transport_before_modules_are_known(self):
        self.page.evaluate(TestEventBuffering.SETUP_JS.replace("AppModules._registerManagedEvents([mod]);", ""))
        _push(self.page, "on_fake_event", {"n": 1})
        _push(self.page, "on_fake_event", {"n": 2})
        self.assertEqual(self.page.evaluate("window.__got.length"), 0)
        self.page.evaluate("AppModules._registerManagedEvents(AppModules.modules().filter(m => m.id === 'fake'))")
        self.page.wait_for("window.__got.length === 2", timeout=20)
        self.assertEqual(self.page.evaluate("window.__got.map(p => p.n)"), [1, 2])

    def test_ai_search_is_available_from_startup_without_visiting_a_tab(self):
        self.assertTrue(self.page.evaluate("!!document.querySelector('.header-ai-btn')"))
        self.assertEqual(self.page.evaluate("typeof openAiSearchModal"), "function")
        press_ctrl_k = "document.dispatchEvent(new KeyboardEvent('keydown', {key: 'k', ctrlKey: true, bubbles: true}))"
        self.page.evaluate(press_ctrl_k)
        self.page.settle(0.6)
        self.assertTrue(self.page.evaluate("document.getElementById('ai-search-modal').classList.contains('show')"))
        self.page.evaluate(press_ctrl_k)  # 다시 누르면 닫힌다 (ai_search.js 의 토글 동작)
        self.page.settle(0.4)
        self.assertFalse(self.page.evaluate("document.getElementById('ai-search-modal').classList.contains('show')"))
        self.assertEqual(self.page.evaluate(ACTIVE_PANE), "tab-system")


@unittest.skipUnless(find_browser(), "Chrome/Edge 가 없다")
class TestOnlyCoreModulesEnabled(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        manifests, _root = _manifests()
        off = {m: False for m, d in manifests.items() if not d["core"]}
        cls._harness = FrontendHarness(modules=off)
        cls.page = cls._harness.__enter__()
        cls.page.open()

    @classmethod
    def tearDownClass(cls):
        cls._harness.__exit__(None, None, None)

    def test_navigation_has_only_the_system_tab(self):
        self.assertEqual(self.page.evaluate("Array.from(document.querySelectorAll('[data-tab]')).map(e => e.dataset.tab)"), ["system"])
        for group in ("workspace-dropdown", "viewer-diagram-dropdown"):
            self.assertFalse(self.page.evaluate(f"!!document.getElementById('{group}')"), group)
        self.assertFalse(self.page.evaluate("!!document.querySelector('.header-ai-btn')"))

    def test_no_module_scripts_or_fragments_are_requested(self):
        self.assertEqual(set(_script_requests(self.page)), CORE_STARTUP_SCRIPTS)
        self.assertEqual([u for u in self.page.network_requests() if "/modules/" in u], [])
        self.assertEqual(self.page.evaluate("document.querySelectorAll('#module-modals > *').length"), 0)

    def test_page_has_no_console_errors_and_shell_features_work(self):
        self.assertEqual(self.page.console_errors(), [])
        self.assertEqual(self.page.evaluate(ACTIVE_PANE), "tab-system")
        self.page.mark()
        self.page.evaluate("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'k', ctrlKey: true, bubbles: true}))")
        self.page.evaluate("showToast('확인', '셸 토스트', 'info')")
        self.page.settle(0.5)
        self.assertEqual(self.page.console_errors(since_mark=True), [])
        self.assertTrue(self.page.evaluate("document.getElementById('toast-container').textContent.includes('셸 토스트')"))

    def test_events_of_disabled_modules_are_ignored_without_errors(self):
        self.page.mark()
        _push(self.page, "on_calendar_reminder_triggered", {"title": "무시", "reminder_minutes": 1})
        self.page.settle(0.6)
        self.assertEqual(self.page.console_errors(since_mark=True), [])
        self.assertEqual(_script_requests(self.page).count("calendar.js"), 0)


if __name__ == "__main__":
    unittest.main()
