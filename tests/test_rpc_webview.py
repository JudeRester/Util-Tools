"""
tests/test_rpc_webview.py
core/rpc_webview.py: 배치 디스패처(창 여러 개, 창 닫힘, 막힌 창), UnifiedApi 합성, 어댑터 선택.
pywebview 창은 가짜 창으로 대체한다. 실제 pywebview 와의 동작은 scripts/test_webview_adapter_functional.py 가 확인한다.
"""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "scripts"))
import env_isolation
env_isolation.bootstrap()

import datetime
import json
import os
import threading
import time
import unittest

from core import rpc
from core import rpc_webview as rw

PREFIX = f"window.{rw.DISPATCH_FUNCTION}&&window.{rw.DISPATCH_FUNCTION}("


class FakeEvent:
    def __init__(self):
        self.handlers = []

    def __iadd__(self, handler):
        self.handlers.append(handler)
        return self

    def fire(self):
        for handler in list(self.handlers):
            handler()


class FakeEvents:
    def __init__(self):
        self.closed = FakeEvent()


class FakeWindow:
    """pywebview Window 의 evaluate_js/events.closed 만 흉내 낸다."""

    def __init__(self, name="w", block=None, fail_when_destroyed=True):
        self.name = name
        self.scripts = []
        self.events = FakeEvents()
        self.destroyed = False
        self.block = block
        self.fail_when_destroyed = fail_when_destroyed
        self.calls = 0

    def evaluate_js(self, script):
        self.calls += 1
        if self.block is not None:
            self.block.wait(30)
        if self.destroyed and self.fail_when_destroyed:
            raise RuntimeError("window destroyed")
        self.scripts.append(script)

    def destroy(self):
        self.destroyed = True
        self.events.closed.fire()

    def received(self):
        events = []
        for script in list(self.scripts):
            assert script.startswith(PREFIX) and script.endswith(")"), script[:80]
            events.extend(json.loads(script[len(PREFIX):-1]))
        return events


def wait_until(predicate, timeout=5.0, interval=0.01):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False


class DispatcherCase(unittest.TestCase):
    def setUp(self):
        self.errors = []
        self._old_hook = threading.excepthook
        threading.excepthook = lambda args: self.errors.append(args)
        self.addCleanup(setattr, threading, "excepthook", self._old_hook)
        self.dispatcher = rw.PushDispatcher(batch_interval=0.01)
        self.addCleanup(self.dispatcher.stop)

    def assertNoThreadErrors(self):
        self.assertEqual([(e.thread.name if e.thread else "?", repr(e.exc_value)) for e in self.errors], [])


class TestPushDispatcher(DispatcherCase):
    def test_emit_without_windows_returns_false_and_drops(self):
        self.assertFalse(self.dispatcher.emit("evt", [1]))
        window = FakeWindow()
        self.dispatcher.attach(window, "main")
        time.sleep(0.1)
        self.assertEqual(window.received(), [])   # 창이 붙기 전의 이벤트는 보내지 않는다(Eel 과 같다)

    def test_events_are_batched_and_keep_order(self):
        window = FakeWindow()
        self.dispatcher.attach(window, "main")
        for i in range(300):
            self.assertTrue(self.dispatcher.emit("progress", [i, "x"]))
        self.assertTrue(wait_until(lambda: len(window.received()) == 300))
        received = window.received()
        self.assertEqual([e[1][0] for e in received], list(range(300)))
        self.assertTrue(all(e[0] == "progress" for e in received))
        self.assertLess(len(window.scripts), 60)      # 300건을 수십 번 이하의 evaluate_js 로 보냈다
        self.assertNoThreadErrors()

    def test_every_attached_window_receives_every_event(self):
        main, widget = FakeWindow("main"), FakeWindow("widget")
        self.dispatcher.attach(main, "main")
        self.dispatcher.attach(widget, "widget")
        for i in range(50):
            self.dispatcher.emit("evt", [i])
        self.assertTrue(wait_until(lambda: len(main.received()) == 50 and len(widget.received()) == 50))
        self.assertEqual(main.received(), widget.received())
        self.assertEqual(self.dispatcher.live_count(), 2)
        self.assertNoThreadErrors()

    def test_closed_main_window_is_dropped_and_widget_keeps_receiving(self):
        main, widget = FakeWindow("main"), FakeWindow("widget")
        self.dispatcher.attach(main, "main")
        self.dispatcher.attach(widget, "widget")
        self.dispatcher.emit("evt", ["before"])
        self.assertTrue(wait_until(lambda: len(main.received()) == 1 and len(widget.received()) == 1))

        main.destroy()
        self.assertEqual(self.dispatcher.live_count(), 1)
        main_calls = main.calls
        for i in range(100):
            self.assertTrue(self.dispatcher.emit("evt", [i]))     # 위젯이 남아 있으므로 True
        self.assertTrue(wait_until(lambda: len(widget.received()) == 101))
        self.assertEqual(main.calls, main_calls)                   # 닫힌 창으로는 더 보내지 않는다
        self.assertNoThreadErrors()

    def test_emit_returns_false_after_the_last_window_closes(self):
        window = FakeWindow()
        self.dispatcher.attach(window, "main")
        window.destroy()
        self.assertFalse(self.dispatcher.emit("evt", [1]))
        self.assertEqual(self.dispatcher.live_count(), 0)
        self.assertNoThreadErrors()

    def test_window_destroyed_just_before_the_closed_event_does_not_raise(self):
        """창은 이미 파괴됐는데 closed 이벤트가 아직 오지 않은 짧은 구간(evaluate_js 가 예외를 던진다)."""
        main, widget = FakeWindow("main"), FakeWindow("widget")
        self.dispatcher.attach(main, "main")
        self.dispatcher.attach(widget, "widget")
        main.destroyed = True            # closed 이벤트는 아직 발생하지 않음
        for i in range(20):
            self.dispatcher.emit("evt", [i])
        self.assertTrue(wait_until(lambda: len(widget.received()) == 20))
        self.assertTrue(wait_until(lambda: any(s.failures for s in self.dispatcher.sinks() if s.window is main)))
        main.events.closed.fire()
        self.assertEqual(self.dispatcher.live_count(), 1)
        self.assertNoThreadErrors()

    def test_destroying_a_window_while_events_are_streaming(self):
        main, widget = FakeWindow("main"), FakeWindow("widget")
        self.dispatcher.attach(main, "main")
        self.dispatcher.attach(widget, "widget")
        stop = threading.Event()

        def producer():
            i = 0
            while not stop.is_set():
                self.dispatcher.emit("tick", [i])
                i += 1
                time.sleep(0.001)
        thread = threading.Thread(target=producer)
        thread.start()
        time.sleep(0.15)
        main.destroy()
        time.sleep(0.15)
        stop.set()
        thread.join()
        self.assertTrue(wait_until(lambda: len(widget.received()) > 20))
        self.assertNoThreadErrors()

    def test_a_blocked_window_does_not_block_other_windows_or_emit(self):
        gate = threading.Event()
        stuck, healthy = FakeWindow("stuck", block=gate), FakeWindow("healthy")
        self.dispatcher.attach(stuck, "stuck")
        self.dispatcher.attach(healthy, "healthy")
        started = time.time()
        for i in range(100):
            self.dispatcher.emit("evt", [i])
        self.assertLess(time.time() - started, 0.5)
        self.assertTrue(wait_until(lambda: len(healthy.received()) == 100))
        gate.set()
        self.assertTrue(wait_until(lambda: len(stuck.received()) == 100))
        self.assertNoThreadErrors()

    def test_pending_scripts_per_window_are_capped(self):
        gate = threading.Event()
        dispatcher = rw.PushDispatcher(batch_interval=0.001, max_batch_bytes=1, sink_max_pending=5)
        self.addCleanup(dispatcher.stop)
        stuck = FakeWindow("stuck", block=gate)
        dispatcher.attach(stuck, "stuck")
        for i in range(60):
            dispatcher.emit("evt", [i])
            time.sleep(0.003)
        sink = dispatcher.sinks()[0]
        self.assertTrue(wait_until(lambda: sink.dropped > 0))
        gate.set()
        self.assertNoThreadErrors()

    def test_pending_events_are_capped(self):
        dispatcher = rw.PushDispatcher(batch_interval=10, max_pending=50)
        self.addCleanup(dispatcher.stop)
        dispatcher.attach(FakeWindow(), "main")
        for i in range(120):
            dispatcher.emit("evt", [i])
        self.assertEqual(dispatcher.dropped_events, 70)

    def test_large_batches_are_split_but_nothing_is_lost(self):
        dispatcher = rw.PushDispatcher(batch_interval=0.01, max_batch_bytes=2000)
        self.addCleanup(dispatcher.stop)
        window = FakeWindow()
        dispatcher.attach(window, "main")
        for i in range(40):
            dispatcher.emit("chunk", [i, "y" * 500])
        self.assertTrue(wait_until(lambda: len(window.received()) == 40))
        self.assertGreater(len(window.scripts), 5)
        self.assertEqual([e[1][0] for e in window.received()], list(range(40)))
        self.assertTrue(all(len(s) < 5000 for s in window.scripts))

    def test_a_single_oversized_event_is_still_delivered(self):
        dispatcher = rw.PushDispatcher(batch_interval=0.01, max_batch_bytes=100)
        self.addCleanup(dispatcher.stop)
        window = FakeWindow()
        dispatcher.attach(window, "main")
        dispatcher.emit("big", ["z" * 10000])
        self.assertTrue(wait_until(lambda: len(window.received()) == 1))

    def test_scripts_are_ascii_json_safe_for_any_payload(self):
        window = FakeWindow()
        self.dispatcher.attach(window, "main")
        nasty = 'q"uote\\slash\nnew\u2028line</script>한글😀\x00'
        self.dispatcher.emit("evt", [nasty, {"set": {1, 2}, "when": datetime.datetime(2026, 1, 2, 3, 4), "raw": b"\xff", "obj": object()}])
        self.assertTrue(wait_until(lambda: len(window.received()) == 1))
        self.assertTrue(window.scripts[0].isascii())
        name, args = window.received()[0]
        self.assertEqual(args[0], nasty)
        self.assertEqual(sorted(args[1]["set"]), [1, 2])
        self.assertEqual(args[1]["when"], "2026-01-02 03:04:00")
        self.assertIsNone(args[1]["raw"])
        self.assertIsInstance(args[1]["obj"], str)

    def test_emit_never_blocks_the_caller(self):
        gate = threading.Event()
        self.dispatcher.attach(FakeWindow("stuck", block=gate), "stuck")
        started = time.time()
        for i in range(2000):
            self.dispatcher.emit("evt", [i, "x" * 100])
        self.assertLess(time.time() - started, 1.0)
        gate.set()

    def test_stop_ends_threads_and_further_emits_are_refused(self):
        window = FakeWindow()
        self.dispatcher.attach(window, "main")
        self.dispatcher.emit("evt", [1])
        self.assertTrue(wait_until(lambda: len(window.received()) == 1))
        threads = [t for t in threading.enumerate() if t.name.startswith("UtilToolsPush")]
        self.assertTrue(threads)
        self.dispatcher.stop()
        self.assertFalse(self.dispatcher.emit("evt", [2]))
        self.assertTrue(wait_until(lambda: not any(t.is_alive() for t in threads)))

    def test_attach_same_window_twice_keeps_one_sink(self):
        window = FakeWindow()
        self.dispatcher.attach(window, "main")
        self.dispatcher.attach(window, "main")
        self.dispatcher.emit("evt", [1])
        self.assertTrue(wait_until(lambda: len(window.received()) == 1))
        time.sleep(0.1)
        self.assertEqual(len(window.received()), 1)

    def test_window_without_events_attribute_is_accepted(self):
        class Bare:
            def __init__(self):
                self.scripts = []

            def evaluate_js(self, script):
                self.scripts.append(script)
        bare = Bare()
        self.dispatcher.attach(bare, "bare")
        self.dispatcher.emit("evt", [1])
        self.assertTrue(wait_until(lambda: len(bare.scripts) == 1))
        self.dispatcher.detach(bare)
        self.assertEqual(self.dispatcher.live_count(), 0)


class Widgetish:
    """EdgeWidgetApi 처럼 메서드를 가진 일반 객체."""

    def expand(self):
        return {"state": "expanded"}

    def get_state(self):
        return {"state": "collapsed"}

    def _private(self):
        return 1


class TestComposeApi(unittest.TestCase):
    def test_functions_and_extra_objects_become_methods(self):
        def get_modules():
            return {"status": "success"}

        def echo(a, b=2):
            """doc"""
            return [a, b]

        api = rw.compose_api({"get_modules": get_modules, "echo": echo}, Widgetish())
        self.assertEqual(api.get_modules(), {"status": "success"})
        self.assertEqual(api.echo(1), [1, 2])
        self.assertEqual(api.echo(1, 3), [1, 3])
        self.assertEqual(api.expand(), {"state": "expanded"})
        public = [n for n in dir(api) if not n.startswith("_")]
        self.assertEqual(sorted(public), ["echo", "expand", "get_modules", "get_state"])
        self.assertEqual(api.echo.__doc__, "doc")

    def test_name_collision_is_an_error(self):
        with self.assertRaises(ValueError):
            rw.compose_api({"expand": lambda: 1}, Widgetish())

    def test_results_that_are_not_json_serializable_are_converted(self):
        api = rw.compose_api({"f": lambda: {"d": datetime.date(2026, 1, 2), "s": {3, 4}, "b": b"x"}})
        result = api.f()
        json.dumps(result)
        self.assertEqual(result["d"], "2026-01-02")
        self.assertEqual(sorted(result["s"]), [3, 4])

    def test_json_serializable_results_are_returned_unchanged(self):
        payload = {"a": [1, 2, {"b": None}]}
        api = rw.compose_api({"f": lambda: payload})
        self.assertIs(api.f(), payload)

    def test_exceptions_propagate_to_pywebview(self):
        def boom():
            raise RuntimeError("nope")
        api = rw.compose_api({"boom": boom})
        with self.assertRaises(RuntimeError):
            api.boom()

    def test_api_is_a_plain_object_pywebview_can_introspect(self):
        import inspect
        api = rw.compose_api({"f": lambda x: x})
        self.assertTrue(inspect.ismethod(getattr(api, "f")))
        self.assertEqual(list(inspect.signature(api.f).parameters), ["args"])


class _RpcStateMixin:
    def setUp(self):
        self._saved = (dict(rpc._exposed), list(rpc._http_routes), rpc._adapter)
        self.adapter = rw.WebviewAdapter(rw.PushDispatcher(batch_interval=0.01))
        self.addCleanup(self.adapter.dispatcher.stop)
        rpc._reset_state_for_tests(self.adapter)

    def tearDown(self):
        exposed, routes, adapter = self._saved
        rpc._reset_state_for_tests(adapter)
        rpc._exposed.update(exposed)
        rpc._http_routes.extend(routes)


class TestWebviewAdapter(_RpcStateMixin, unittest.TestCase):
    def test_expose_registers_functions_and_build_api_uses_them(self):
        @rpc.expose
        def alpha():
            return "a"

        @rpc.expose("beta_alias")
        def beta():
            return "b"

        self.assertEqual(self.adapter.function_names(), ["alpha", "beta_alias"])
        api = self.adapter.build_api(Widgetish())
        self.assertEqual((api.alpha(), api.beta_alias(), api.expand()), ("a", "b", {"state": "expanded"}))

    def test_set_adapter_replays_existing_registrations(self):
        @rpc.expose
        def gamma():
            return "g"
        other = rw.WebviewAdapter(rw.PushDispatcher())
        self.addCleanup(other.dispatcher.stop)
        rpc.set_adapter(other)
        self.assertEqual(other.function_names(), ["gamma"])

    def test_rpc_emit_goes_to_attached_windows(self):
        window = FakeWindow()
        self.adapter.attach_window(window, "main")
        self.assertTrue(rpc.emit("on_something", 1, {"a": 2}))
        self.assertTrue(wait_until(lambda: len(window.received()) == 1))
        self.assertEqual(window.received()[0], ["on_something", [1, {"a": 2}]])
        window.destroy()
        self.assertFalse(rpc.emit("on_something", 2))

    def test_http_route_and_plugin_are_accepted_without_a_server(self):
        @rpc.http_route("/api/_t")
        def handler():
            return "ok"
        rpc.http_plugin(object())
        self.assertEqual(handler(), "ok")
        rpc._http_plugins[:] = [p for p in rpc._http_plugins if type(p) is not object]

    def test_start_and_show_belong_to_the_window_manager(self):
        with self.assertRaises(NotImplementedError):
            rpc.start("index.html")
        with self.assertRaises(NotImplementedError):
            rpc.show("index.html")

    def test_sleep_blocks_only_the_caller(self):
        started = time.time()
        rpc.sleep(0.05)
        self.assertGreaterEqual(time.time() - started, 0.04)


class TestAdapterSelection(unittest.TestCase):
    def setUp(self):
        self._saved = (dict(rpc._exposed), list(rpc._http_routes), rpc._adapter)
        self._env = os.environ.get(rpc.ADAPTER_ENV)

    def tearDown(self):
        if self._env is None:
            os.environ.pop(rpc.ADAPTER_ENV, None)
        else:
            os.environ[rpc.ADAPTER_ENV] = self._env
        exposed, routes, adapter = self._saved
        rpc._reset_state_for_tests(adapter)
        rpc._exposed.update(exposed)
        rpc._http_routes.extend(routes)

    def test_env_selects_the_webview_adapter(self):
        os.environ[rpc.ADAPTER_ENV] = "webview2"
        rpc._reset_state_for_tests(None)
        self.assertEqual(rpc.adapter_name(), "webview2")
        self.assertIsInstance(rpc.get_adapter(), rw.WebviewAdapter)
        rpc.get_adapter().dispatcher.stop()

    def test_default_is_webview2_and_eel_is_rejected(self):
        for value in (None, "", " WebView2 "):
            if value is None:
                os.environ.pop(rpc.ADAPTER_ENV, None)
            else:
                os.environ[rpc.ADAPTER_ENV] = value
            rpc._reset_state_for_tests(None)
            self.assertEqual(rpc.adapter_name(), "webview2", repr(value))
            rpc.get_adapter().dispatcher.stop()
        for value in ("eel", " EEL "):
            os.environ[rpc.ADAPTER_ENV] = value
            rpc._reset_state_for_tests(None)
            with self.assertRaises(ValueError, msg=repr(value)):
                rpc.get_adapter()

    def test_unknown_value_is_rejected(self):
        os.environ[rpc.ADAPTER_ENV] = "chrome"
        rpc._reset_state_for_tests(None)
        with self.assertRaises(ValueError):
            rpc.get_adapter()


if __name__ == "__main__":
    unittest.main()
