"""
tests/test_rpc_seam.py
core.rpc 이음새 단위 테스트(가짜 어댑터).

핵심 검증:
- rpc.expose / rpc.http_route / rpc.emit 의 레지스트리 및 어댑터 위임 동작
- 기본 어댑터는 WebviewAdapter 이고, Eel 어댑터 값은 거부한다(Task 19 에서 Eel 제거)
WebviewAdapter 자체의 emit/디스패처 동작은 tests/test_rpc_webview.py 가 검증한다.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

import bottle  # noqa: E402

import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "scripts"))
import env_isolation  # core/services 임포트보다 먼저 호출: 실제 data/app.db 보호
env_isolation.bootstrap()
from core import rpc  # noqa: E402


class FakeAdapter(rpc.RpcAdapter):
    name = "fake"

    def __init__(self):
        self.exposed = {}
        self.routes = []
        self.emitted = []
        self.slept = []
        self.emit_result = True
        self.emit_error = None

    def init(self, web_dir):
        self.web_dir = web_dir

    def expose(self, name, func):
        self.exposed[name] = func

    def emit(self, name, args):
        if self.emit_error:
            raise self.emit_error
        self.emitted.append((name, tuple(args)))
        return self.emit_result

    def sleep(self, seconds):
        self.slept.append(seconds)

    def http_route(self, path, methods, options):
        def decorator(func):
            self.routes.append((path, tuple(methods), dict(options), func))
            return func
        return decorator

    def start(self, page, **options):
        self.started = (page, options)

    def show(self, page):
        self.shown = page


class _RpcStateMixin:
    """전역 rpc 레지스트리/어댑터를 테스트마다 격리하고 복원한다."""

    def setUp(self):
        self._saved = (dict(rpc._exposed), list(rpc._http_routes), rpc._adapter)
        self.adapter = FakeAdapter()
        rpc._reset_state_for_tests(self.adapter)

    def tearDown(self):
        exposed, routes, adapter = self._saved
        rpc._reset_state_for_tests(adapter)
        rpc._exposed.update(exposed)
        rpc._http_routes.extend(routes)


class TestExpose(_RpcStateMixin, unittest.TestCase):
    def test_expose_plain_and_alias_and_call_form(self):
        @rpc.expose
        def plain_fn():
            return 1

        @rpc.expose("aliased")
        def original():
            return 2

        @rpc.expose()
        def call_form():
            return 3

        self.assertEqual(sorted(self.adapter.exposed), ["aliased", "call_form", "plain_fn"])
        self.assertEqual(plain_fn(), 1)  # 데코레이터는 원 함수를 그대로 반환
        self.assertEqual(original(), 2)

    def test_exposed_functions_reports_module(self):
        @rpc.expose
        def reported():
            pass

        self.assertEqual(rpc.exposed_functions()["reported"], __name__)

    def test_duplicate_name_is_rejected_and_first_definition_kept(self):
        @rpc.expose
        def dup():
            return "first"

        with self.assertRaises(ValueError):
            @rpc.expose("dup")
            def other():
                return "second"

        self.assertEqual(self.adapter.exposed["dup"](), "first")

    def test_non_callable_is_rejected(self):
        with self.assertRaises(TypeError):
            rpc.expose(123)

    def test_adapter_failure_rolls_back_registration(self):
        def broken_expose(name, func):
            raise RuntimeError("boom")

        self.adapter.expose = broken_expose
        with self.assertRaises(RuntimeError):
            @rpc.expose
            def failing():
                pass

        self.assertNotIn("failing", rpc.exposed_functions())

    def test_set_adapter_replays_registrations(self):
        @rpc.expose
        def replayed():
            pass

        @rpc.http_route("/replay", method="POST")
        def replay_route():
            pass

        new_adapter = FakeAdapter()
        rpc.set_adapter(new_adapter)
        self.assertIn("replayed", new_adapter.exposed)
        self.assertEqual([(r[0], r[1]) for r in new_adapter.routes], [("/replay", ("POST",))])


class TestEmitAndSleep(_RpcStateMixin, unittest.TestCase):
    def test_emit_forwards_name_and_args(self):
        self.assertTrue(rpc.emit("on_x", 1, "two", {"k": 3}))
        self.assertEqual(self.adapter.emitted, [("on_x", (1, "two", {"k": 3}))])

    def test_emit_returns_adapter_result(self):
        self.adapter.emit_result = False
        self.assertFalse(rpc.emit("on_x"))

    def test_emit_never_raises(self):
        self.adapter.emit_error = RuntimeError("socket closed")
        self.assertFalse(rpc.emit("on_x", 1))

    def test_sleep_is_delegated(self):
        rpc.sleep(0.002)
        self.assertEqual(self.adapter.slept, [0.002])


class TestHttpRoute(_RpcStateMixin, unittest.TestCase):
    def test_default_method_is_get_and_function_is_returned(self):
        @rpc.http_route("/api/a")
        def handler():
            return "ok"

        self.assertEqual(handler(), "ok")
        path, methods, options, _ = self.adapter.routes[0]
        self.assertEqual((path, methods, options), ("/api/a", ("GET",), {}))

    def test_methods_are_normalized(self):
        @rpc.http_route("/api/b", method=["post", "options"])
        def handler():
            pass

        self.assertEqual(self.adapter.routes[0][1], ("POST", "OPTIONS"))

    def test_http_routes_listing(self):
        @rpc.http_route("/api/c", method="DELETE")
        def handler():
            pass

        self.assertEqual(
            rpc.http_routes(),
            [{"path": "/api/c", "methods": ["DELETE"], "module": __name__}],
        )

    def test_http_error_and_static_file(self):
        err = rpc.http_error(404, "not found")
        self.assertIsInstance(err, bottle.HTTPError)
        self.assertEqual(err.status_code, 404)

        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "a.txt").write_text("hello", encoding="utf-8")
            resp = rpc.static_file("a.txt", root=tmp)
            self.assertEqual(resp.status_code, 200)
            body = resp.body
            try:
                self.assertEqual(body.read(), b"hello")
            finally:
                body.close()  # Windows에서는 열린 핸들이 있으면 임시 폴더를 삭제할 수 없다
            missing = rpc.static_file("missing.txt", root=tmp)
            self.assertEqual(missing.status_code, 404)


class TestDefaultAdapter(unittest.TestCase):
    def setUp(self):
        self._saved = (dict(rpc._exposed), list(rpc._http_routes), rpc._adapter, os.environ.get(rpc.ADAPTER_ENV))
        self.addCleanup(self._restore)

    def _restore(self):
        exposed, routes, adapter, env = self._saved
        rpc._reset_state_for_tests(adapter)
        rpc._exposed.update(exposed)
        rpc._http_routes.extend(routes)
        if env is None:
            os.environ.pop(rpc.ADAPTER_ENV, None)
        else:
            os.environ[rpc.ADAPTER_ENV] = env

    def test_default_adapter_is_webview2(self):
        from core.rpc_webview import WebviewAdapter
        for value in (None, "", "webview2", " WebView2 "):
            with self.subTest(value=value):
                if value is None:
                    os.environ.pop(rpc.ADAPTER_ENV, None)
                else:
                    os.environ[rpc.ADAPTER_ENV] = value
                rpc._reset_state_for_tests(None)
                self.assertEqual(rpc.adapter_name(), "webview2")
                self.assertIsInstance(rpc.get_adapter(), WebviewAdapter)
                rpc.get_adapter().dispatcher.stop()

    def test_eel_adapter_value_is_rejected(self):
        os.environ[rpc.ADAPTER_ENV] = "eel"
        rpc._reset_state_for_tests(None)
        with self.assertRaises(ValueError):
            rpc.get_adapter()
        self.assertNotIn("core.rpc_eel", sys.modules)


if __name__ == "__main__":
    unittest.main()
