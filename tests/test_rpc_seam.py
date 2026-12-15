"""
tests/test_rpc_seam.py
core.rpc 이음새와 Eel 어댑터(core.rpc_eel) 단위 테스트.

핵심 검증:
- rpc.expose / rpc.http_route / rpc.emit 의 레지스트리 및 어댑터 위임 동작
- Eel 어댑터의 emit 은 연결된 클라이언트가 없어도 블로킹하지 않고, JS 응답을 Eel 내부 저장소에 남기지 않는다
"""
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

import bottle  # noqa: E402
import eel  # noqa: E402

import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "scripts"))
import env_isolation  # core/services 임포트보다 먼저 호출: 실제 data/app.db 보호
env_isolation.bootstrap()
from core import rpc  # noqa: E402
from core.rpc_eel import EelAdapter  # noqa: E402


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


class _FakeWebSocket:
    def __init__(self):
        self.sent = []

    def send(self, message):
        self.sent.append(message)


class TestEelAdapterEmit(unittest.TestCase):
    """실제 eel 모듈 상태를 사용해 emit 의 비블로킹/무누수 동작을 검증한다."""

    PUSH_NAME = "on_rpc_seam_test"

    def setUp(self):
        self.adapter = EelAdapter()
        self._saved_ws = list(eel._websockets)
        self._saved_timeout = eel._js_result_timeout
        self._cb_before = dict(eel._call_return_callbacks)
        self._val_before = dict(eel._call_return_values)
        eel._websockets.clear()
        eel._import_js_function(self.PUSH_NAME)  # JS 핸들러가 등록된 상태를 재현

    def tearDown(self):
        eel._websockets[:] = self._saved_ws
        eel._js_result_timeout = self._saved_timeout
        eel._call_return_callbacks.clear()
        eel._call_return_callbacks.update(self._cb_before)
        eel._call_return_values.clear()
        eel._call_return_values.update(self._val_before)
        if hasattr(eel, self.PUSH_NAME):
            delattr(eel, self.PUSH_NAME)

    def test_unknown_handler_returns_false(self):
        self.assertFalse(self.adapter.emit("on_rpc_seam_unknown", (1,)))

    def test_without_client_emit_does_not_block(self):
        eel._js_result_timeout = 300  # ms. 기본값 10000ms 를 줄여 기존 동작과의 차이를 짧게 측정

        # 기존 방식: 반환 함수를 호출하면 JS 응답을 기다리느라 timeout 만큼 붙잡힌다
        t0 = time.perf_counter()
        getattr(eel, self.PUSH_NAME)(1)()
        legacy_elapsed = time.perf_counter() - t0
        self.assertGreaterEqual(legacy_elapsed, 0.2)

        # rpc.emit 경로: 즉시 반환
        t0 = time.perf_counter()
        delivered = self.adapter.emit(self.PUSH_NAME, (1,))
        elapsed = time.perf_counter() - t0
        self.assertFalse(delivered)
        self.assertLess(elapsed, 0.1)

    def test_without_client_leaves_no_pending_state(self):
        self.adapter.emit(self.PUSH_NAME, (1,))
        self.assertEqual(eel._call_return_callbacks, self._cb_before)
        self.assertEqual(eel._call_return_values, self._val_before)

    def test_with_client_sends_and_consumes_reply(self):
        ws = _FakeWebSocket()
        eel._websockets.append(("index.html", ws))

        self.assertTrue(self.adapter.emit(self.PUSH_NAME, ("a", 2)))
        self.assertEqual(len(ws.sent), 1)
        call = json.loads(ws.sent[0])
        self.assertEqual((call["name"], call["args"]), (self.PUSH_NAME, ["a", 2]))

        # 응답 콜백이 1건 등록되고, JS 응답이 오면 소비되어 Eel 저장소에 남지 않는다
        self.assertEqual(len(eel._call_return_callbacks), len(self._cb_before) + 1)
        eel._process_message({"return": call["call"], "status": "ok", "value": None}, ws)
        self.assertEqual(eel._call_return_callbacks, self._cb_before)
        self.assertEqual(eel._call_return_values, self._val_before)

    def test_error_reply_is_consumed_without_error_callback(self):
        ws = _FakeWebSocket()
        eel._websockets.append(("index.html", ws))
        self.adapter.emit(self.PUSH_NAME, (1,))
        call = json.loads(ws.sent[0])
        eel._process_message({"return": call["call"], "status": "error", "error": {}}, ws)
        self.assertEqual(eel._call_return_callbacks, self._cb_before)

    def test_expose_registers_under_given_name(self):
        def sample():
            return 7

        try:
            self.adapter.expose("rpc_seam_sample", sample)
            self.assertIs(eel._exposed_functions["rpc_seam_sample"], sample)
        finally:
            eel._exposed_functions.pop("rpc_seam_sample", None)

    def test_http_route_delegates_to_bottle_with_method_list(self):
        def handler():
            pass

        with mock.patch.object(eel.btl, "route", return_value=lambda f: f) as route:
            result = self.adapter.http_route("/x/<id>", ["POST", "OPTIONS"], {})(handler)
        route.assert_called_once_with("/x/<id>", method=["POST", "OPTIONS"])
        self.assertIs(result, handler)

    def test_start_falls_back_edge_then_default(self):
        calls = []

        def fake_start(page, **options):
            calls.append(options.get("mode"))
            if options.get("mode") in ("chrome", "edge"):
                raise EnvironmentError("no browser")

        with mock.patch.object(eel, "start", side_effect=fake_start):
            self.adapter.start("index.html", mode="chrome", port=0)
        self.assertEqual(calls, ["chrome", "edge", "default"])


class TestDefaultAdapter(unittest.TestCase):
    def test_default_adapter_is_eel(self):
        saved = (dict(rpc._exposed), list(rpc._http_routes), rpc._adapter)
        try:
            rpc._reset_state_for_tests(None)
            self.assertEqual(rpc.adapter_name(), "eel")
            self.assertIsInstance(rpc.get_adapter(), EelAdapter)
        finally:
            exposed, routes, adapter = saved
            rpc._reset_state_for_tests(adapter)
            rpc._exposed.update(exposed)
            rpc._http_routes.extend(routes)


if __name__ == "__main__":
    unittest.main()
