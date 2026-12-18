"""
tests/test_frontend_webview_bridge.py
webview2 모드의 프런트엔드 경로를 헤드리스 Chrome 으로 검증한다.

  실제 index.html + 실제 core/http_server.py(`/eel.js` = web/js/eel_bridge.js) + 실제 WebviewAdapter/PushDispatcher/UnifiedApi
  + 실제 서비스를 쓰고, pywebview 만 가짜로 바꾼다(scripts/frontend_harness.py 의 FAKE_PYWEBVIEW_JS).
  가짜 pywebview 는 pywebview.api.<fn> 호출을 서버로 보내고, 서버가 evaluate_js 한 스크립트를 받아 실행한다.

확인하는 것
  1. eel_bridge.js 가 module_loader.js 의 eel._exposed_functions Proxy 와 app.js 의 getHttpSessionToken() 호출을 그대로 소화한다.
  2. rpc.emit 배치가 순서대로 전달되고, 핸들러 등록 전 푸시는 버퍼링 후 재생되며, 지연 로드 모듈의 푸시도 받는다.
Chrome/Edge 가 없으면 건너뛴다.
"""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "scripts"))
import env_isolation
env_isolation.bootstrap()

import json
import unittest

from frontend_harness import FrontendHarness, find_browser

EMIT = "fetch('/__sim/emit', {method: 'POST', body: JSON.stringify(%s)}).then(r => r.text())"


@unittest.skipUnless(find_browser(), "Chrome/Edge 가 설치되어 있지 않다")
class TestBridgeInChrome(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._harness = FrontendHarness(bridge=True)
        cls.page = cls._harness.__enter__()
        cls.page.open()

    @classmethod
    def tearDownClass(cls):
        cls._harness.__exit__(None, None, None)

    def setUp(self):
        self.page.open()
        self.page.mark()

    def emit(self, name, args=None, count=1, number=False):
        self.page.evaluate(EMIT % json.dumps({"name": name, "args": args or [], "count": count, "number": number}))

    # -- 1. 브리지와 기존 프런트엔드 코드의 접점 ----------------------------------------------
    def test_bridge_is_served_as_eel_js_and_creates_stubs_for_exposed_functions(self):
        self.assertTrue(self.page.evaluate("eel.__isBridge === true"))
        self.assertEqual(self.page.evaluate("typeof eel.get_modules"), "function")
        self.assertEqual(self.page.evaluate("typeof eel.get_session_token"), "function")
        self.assertEqual(self.page.evaluate("typeof eel.expose"), "function")
        names = self.page.evaluate("window.__UT_RPC_NAMES")
        self.assertIn("get_modules", names)
        self.assertEqual(names, sorted(names))
        # Eel 처럼 노출되지 않은 이름은 함수가 아니어야 기능 검사(typeof eel.x === 'function')가 맞게 동작한다.
        self.assertEqual(self.page.evaluate("typeof eel.no_such_function_anywhere"), "undefined")
        self.assertEqual(self.page.evaluate("typeof eel.expand"), "undefined")   # 위젯 전용 API 는 메인 창 브리지에 없다

    def test_app_boots_through_the_bridge_without_errors(self):
        self.assertGreater(self.page.evaluate("document.querySelectorAll('#tab-btn-wrapper .tab-btn').length"), 3)
        self.assertEqual(self.page.evaluate("AppModules.modules().length"), 23)
        self.assertEqual(self.page.console_errors(since_mark=True), [])

    def test_module_loader_proxy_is_installed_over_the_bridge_table(self):
        self.assertTrue(self.page.evaluate("eel.__earlyBufferInstalled === true"))
        self.assertTrue(self.page.evaluate("typeof eel._exposedFunctionsRaw === 'object'"))
        self.assertTrue(self.page.evaluate("'some_unregistered_push' in eel._exposed_functions"))   # Proxy: 모든 문자열 이름이 있다
        self.assertTrue(self.page.evaluate("Object.keys(eel._exposedFunctionsRaw).includes('on_backend_log')"))

    def test_get_http_session_token_works_and_is_the_backend_token(self):
        token = self.page.evaluate("getHttpSessionToken()")
        self.assertEqual(len(token), 32)
        self.assertEqual(self.page.evaluate("fetch('/__sim/token').then(r => r.text())"), token)
        self.assertEqual(self.page.evaluate("eel.get_ocr_session_token()()"), token)
        self.assertEqual(self.page.evaluate("getHttpSessionToken()"), token)   # 캐시

    def test_token_obtained_through_the_bridge_authorizes_uploads_on_the_real_http_server(self):
        script = "fetch('/api/whisper/upload', {method: 'POST', headers: %s}).then(r => r.status)"
        self.assertEqual(self.page.evaluate(script % "{}"), 403)
        self.assertEqual(self.page.evaluate("getHttpSessionToken().then(t => " + script % "{'X-UtilTools-Token': t}" + ")"), 400)

    def test_media_requests_get_the_session_cookie_from_the_http_server(self):
        self.assertEqual(self.page.evaluate("fetch('/api/ocr/thumb/999999').then(r => r.status)"), 404)
        self.assertEqual(self.page.evaluate("fetch('/api/ocr/thumb/999999', {credentials: 'omit'}).then(r => r.status)"), 403)

    def test_call_forms_and_errors(self):
        self.assertEqual(self.page.evaluate("eel.get_ocr_session_token()().then(t => t.length)"), 32)
        self.assertEqual(self.page.evaluate("new Promise(res => eel.get_ocr_session_token()(t => res(t.length)))"), 32)
        result = self.page.evaluate("(async () => { try { await eel.get_modules(1, 2, 3)(); return 'resolved'; } catch (e) { return 'rejected:' + e.message; } })()")
        self.assertTrue(result.startswith("rejected:"), result)

    def test_rpc_result_shapes_survive_the_bridge(self):
        res = self.page.evaluate("eel.get_modules()()")
        self.assertEqual(res["status"], "success")
        self.assertEqual(len(res["data"]), 23)
        self.assertIn("pending_restart", res)

    def test_get_modules_through_the_bridge_matches_the_nav(self):
        tabs = self.page.evaluate("Array.from(document.querySelectorAll('[data-tab]')).map(b => b.dataset.tab)")
        enabled = self.page.evaluate("AppModules.modules().filter(m => m.enabled && m.frontend && m.frontend.tab).map(m => m.frontend.tab)")
        for tab in enabled:
            self.assertIn(tab, tabs)

    # -- 2. Python → JS 푸시 --------------------------------------------------------------
    def test_push_for_an_exposed_handler_is_delivered(self):
        self.page.evaluate("(() => { window.__got = []; eel.expose(function on_probe(a, b) { window.__got.push([a, b]); }, 'on_probe'); return true; })()")
        self.emit("on_probe", ["x", {"k": [1, 2]}])
        self.page.wait_for("window.__got.length === 1")
        self.assertEqual(self.page.evaluate("window.__got[0]"), ["x", {"k": [1, 2]}])

    def test_push_before_the_handler_exists_is_buffered_by_the_proxy_and_replayed(self):
        self.emit("on_late_probe", [{"v": 1}])
        self.emit("on_late_probe", [{"v": 2}])
        self.page.settle(0.5)
        self.page.evaluate("(() => { window.__late = []; eel.expose(function on_late_probe(p) { window.__late.push(p.v); }, 'on_late_probe'); return true; })()")
        self.assertEqual(self.page.evaluate("window.__late"), [1, 2])
        self.emit("on_late_probe", [{"v": 3}])
        self.page.wait_for("window.__late.length === 3")

    def test_burst_is_delivered_complete_in_order_and_batched(self):
        self.page.evaluate("(() => { window.__burst = []; eel.expose(function on_burst(p) { window.__burst.push(p.n); }, 'on_burst'); return true; })()")
        before = self.page.evaluate("fetch('/__sim/stats').then(r => r.json())")["scripts"]
        self.emit("on_burst", [{}], count=400, number=True)
        self.page.wait_for("window.__burst.length === 400", timeout=20)
        self.assertEqual(self.page.evaluate("window.__burst"), list(range(400)))
        after = self.page.evaluate("fetch('/__sim/stats').then(r => r.json())")["scripts"]
        self.assertLess(after - before, 100)       # 400건을 evaluate_js 100회 미만으로 보냈다

    def test_handler_exceptions_do_not_stop_later_events(self):
        self.page.evaluate("""(() => {
            window.__after = [];
            eel.expose(function on_boom() { throw new Error('boom'); }, 'on_boom');
            eel.expose(function on_after(n) { window.__after.push(n); }, 'on_after');
            return true; })()""")
        self.emit("on_boom", [])
        self.emit("on_after", [1])
        self.page.wait_for("window.__after.length === 1")

    def test_push_to_a_lazy_module_loads_it_and_replays_through_the_bridge(self):
        """calendar 탭을 열기 전에 온 알림도 받는다(탭을 열지 않은 상태에서 모듈이 로드되어 핸들러가 실행됨)."""
        self.assertFalse(self.page.evaluate("typeof on_calendar_reminder_triggered === 'function'"))
        self.emit("on_calendar_reminder_triggered", [{"title": "bridge-reminder", "reminder_minutes": 5, "time_display": "10:00"}])
        self.page.wait_for("typeof on_calendar_reminder_triggered === 'function'", timeout=20)
        self.page.wait_for("document.body.innerText.includes('bridge-reminder')", timeout=20)
        self.assertNotEqual(self.page.evaluate("document.querySelector('.tab-pane.active').id"), "tab-calendar")

    def test_push_with_non_ascii_and_special_characters_arrives_intact(self):
        self.page.evaluate("(() => { window.__text = null; eel.expose(function on_text(s) { window.__text = s; }, 'on_text'); return true; })()")
        text = 'q"uote\\ new\nline </script> 한글 😀'
        self.emit("on_text", [text])
        self.page.wait_for("window.__text !== null")
        self.assertEqual(self.page.evaluate("window.__text"), text)

    def test_pushes_continue_after_a_page_reload(self):
        self.page.open()
        self.page.evaluate("(() => { window.__again = []; eel.expose(function on_again(n) { window.__again.push(n); }, 'on_again'); return true; })()")
        self.emit("on_again", [7])
        self.page.wait_for("window.__again.length === 1")

    def test_closing_the_only_window_makes_emit_report_no_receiver(self):
        self.assertEqual(self.page.evaluate("fetch('/__sim/stats').then(r => r.json())")["windows"], 1)
        self.page.evaluate("fetch('/__sim/close', {method: 'POST'}).then(r => r.text())")
        self.assertEqual(self.page.evaluate("fetch('/__sim/stats').then(r => r.json())")["windows"], 0)
        self.emit("on_after_close", [1])     # 죽은 창에 보내려다 오류가 나면 서버가 500 을 돌려준다(emit 호출이 예외 없이 끝나야 한다)
        self.page.evaluate("fetch('/__sim/attach', {method: 'POST'}).then(r => r.text())")   # 다른 테스트를 위해 다시 붙인다
        self.assertEqual(self.page.evaluate("fetch('/__sim/stats').then(r => r.json())")["windows"], 1)


if __name__ == "__main__":
    unittest.main()
