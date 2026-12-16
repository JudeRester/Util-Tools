"""tests/test_window_manager.py: core/window_manager.py 를 가짜 webview 모듈로 검증한다(실제 창 동작은 scripts/test_app_webview2_functional.py)."""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "scripts"))
import env_isolation
env_isolation.bootstrap()

import os
import threading
import unittest

from core import window_manager as wmod
from core.paths import DATA_DIR, WEBVIEW_PROFILE_DIR


class FakeEvent:
    def __init__(self):
        self.handlers = []

    def __iadd__(self, handler):
        self.handlers.append(handler)
        return self

    def fire(self):
        for handler in list(self.handlers):
            handler()


class FakeWindow:
    def __init__(self, webview, title, kwargs):
        self.webview = webview
        self.title = title
        self.kwargs = kwargs
        self.events = type("E", (), {})()
        self.events.closed = FakeEvent()
        self.alive = True
        self.actions = []

    def destroy(self):
        if self.alive:
            self.alive = False
            self.webview.windows.remove(self)
            self.events.closed.fire()

    def restore(self):
        self._act("restore")

    def show(self):
        self._act("show")

    def _act(self, name):
        if not self.alive:
            raise RuntimeError("closed")
        self.actions.append(name)


class FakeWebview:
    def __init__(self):
        self.windows = []
        self.created = []
        self.started = None
        self.settings = {"REMOTE_DEBUGGING_PORT": None}

    def create_window(self, title, **kwargs):
        window = FakeWindow(self, title, kwargs)
        self.windows.append(window)
        self.created.append(window)
        return window

    def start(self, **kwargs):
        self.started = kwargs


class Case(unittest.TestCase):
    def setUp(self):
        self.webview = FakeWebview()
        self.attached = []
        self.api = object()
        self.wm = wmod.WindowManager("http://127.0.0.1:18760/index.html", self.api,
                                     lambda w, name: self.attached.append((name, w)), webview_module=self.webview)

    def mains(self):
        return [w for w in self.webview.windows if w.title == wmod.MAIN_TITLE]

    def anchors(self):
        return [w for w in self.webview.windows if w.title == wmod.ANCHOR_TITLE]


class TestMainWindow(Case):
    def test_show_main_creates_one_window_with_the_shared_api_and_attaches_it(self):
        window = self.wm.show_main()
        self.assertEqual(self.mains(), [window])
        self.assertIs(window.kwargs["js_api"], self.api)
        self.assertEqual(window.kwargs["url"], "http://127.0.0.1:18760/index.html")
        self.assertEqual(self.attached, [("main", window)])

    def test_show_main_again_restores_instead_of_creating_a_second_window(self):
        first = self.wm.show_main()
        second = self.wm.show_main()
        self.assertIs(first, second)
        self.assertEqual(len(self.mains()), 1)
        self.assertEqual(first.actions, ["restore", "show"])

    def test_closed_main_is_recreated_on_demand(self):
        first = self.wm.show_main()
        first.destroy()
        self.assertIsNone(self.wm.main_window)
        second = self.wm.show_main()
        self.assertIsNot(first, second)
        self.assertEqual(self.mains(), [second])
        self.assertEqual(self.wm.main_created_count, 2)

    def test_main_that_dies_during_show_is_replaced(self):
        first = self.wm.show_main()
        first.alive = False                      # 파괴됐지만 closed 이벤트가 아직 안 옴
        second = self.wm.show_main()
        self.assertIsNot(first, second)
        self.assertIs(self.wm.main_window, second)

    def test_concurrent_show_main_never_creates_two_windows(self):
        barrier = threading.Barrier(8)

        def go():
            barrier.wait()
            self.wm.show_main()
        threads = [threading.Thread(target=go) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(self.webview.created), 1)

    def test_stale_closed_event_does_not_clear_the_new_window(self):
        first = self.wm.show_main()
        first.alive = False
        second = self.wm.show_main()
        first.events.closed.fire()               # 늦게 도착한 첫 창의 closed
        self.assertIs(self.wm.main_window, second)


class TestLifetimeOwner(Case):
    def test_widget_owns_the_lifetime_and_no_anchor_is_created(self):
        widget = self.webview.create_window("UtilTools_EdgeWidget")
        self.wm.set_widget(widget)
        self.wm.ensure_lifetime_owner()
        self.assertEqual(self.anchors(), [])
        self.assertIn(("widget", widget), self.attached)

    def test_without_widget_a_hidden_anchor_is_created_once(self):
        self.wm.set_widget(None)
        self.wm.ensure_lifetime_owner()
        self.wm.ensure_lifetime_owner()
        anchors = self.anchors()
        self.assertEqual(len(anchors), 1)
        self.assertTrue(anchors[0].kwargs["hidden"])
        self.assertNotIn("js_api", anchors[0].kwargs)
        self.assertNotIn(("anchor", anchors[0]), self.attached)

    def test_main_close_keeps_the_app_alive_with_widget_or_anchor(self):
        for has_widget in (True, False):
            with self.subTest(widget=has_widget):
                self.setUp()
                widget = self.webview.create_window("UtilTools_EdgeWidget") if has_widget else None
                self.wm.set_widget(widget)
                self.wm.ensure_lifetime_owner()
                self.wm.show_main().destroy()
                self.assertGreaterEqual(len(self.webview.windows), 1)   # GUI 루프가 끝나지 않는다

    def test_unexpected_widget_close_creates_an_anchor(self):
        widget = self.webview.create_window("UtilTools_EdgeWidget")
        self.wm.set_widget(widget)
        self.wm.ensure_lifetime_owner()
        self.wm.show_main()
        widget.destroy()
        self.assertEqual(len(self.anchors()), 1)

    def test_widget_close_during_shutdown_does_not_create_an_anchor(self):
        widget = self.webview.create_window("UtilTools_EdgeWidget")
        self.wm.set_widget(widget)
        self.wm.shutdown()
        widget.destroy()
        self.assertEqual(self.anchors(), [])


class TestShutdown(Case):
    def test_shutdown_closes_main_and_anchor_and_blocks_new_windows(self):
        self.wm.set_widget(None)
        self.wm.ensure_lifetime_owner()
        self.wm.show_main()
        self.wm.shutdown()
        self.assertEqual(self.webview.windows, [])
        self.assertIsNone(self.wm.show_main())
        self.assertEqual(self.mains(), [])
        self.assertTrue(self.wm.closing)

    def test_shutdown_is_idempotent_and_tolerates_destroy_errors(self):
        window = self.wm.show_main()
        window.destroy = lambda: (_ for _ in ()).throw(RuntimeError("boom"))
        self.wm.shutdown()
        self.wm.shutdown()
        self.assertIsNone(self.wm.main_window)

    def test_restart_scenario_old_windows_are_gone_before_the_new_process_shows_main(self):
        """재시작: 기존 프로세스가 shutdown() 으로 창을 닫은 뒤에만 새 프로세스가 메인을 만든다(창 중복 없음)."""
        widget = self.webview.create_window("UtilTools_EdgeWidget")
        self.wm.set_widget(widget)
        self.wm.show_main()
        self.wm.shutdown()
        widget.destroy()
        self.assertEqual(self.webview.windows, [])
        successor = wmod.WindowManager("http://127.0.0.1:18760/index.html", self.api, lambda w, n: None, webview_module=self.webview)
        successor.show_main()
        self.assertEqual(len(self.mains()), 1)


class TestStartOptions(Case):
    def test_options_use_persistent_storage(self):
        options = self.wm.start_options(WEBVIEW_PROFILE_DIR)
        self.assertEqual(options, {"gui": "edgechromium", "private_mode": False, "storage_path": WEBVIEW_PROFILE_DIR, "debug": False})

    def test_private_mode_with_storage_path_is_refused(self):
        with self.assertRaises(wmod.WindowManagerError):
            self.wm.start_options(WEBVIEW_PROFILE_DIR, private_mode=True)
        with self.assertRaises(wmod.WindowManagerError):
            self.wm.start_options("")

    def test_profile_dir_is_under_data_dir(self):
        self.assertEqual(os.path.dirname(WEBVIEW_PROFILE_DIR), DATA_DIR)
        self.assertEqual(os.path.basename(WEBVIEW_PROFILE_DIR), "webview_profile")

    def test_run_creates_the_profile_dir_and_starts_webview(self):
        target = os.path.join(DATA_DIR, "wm-test-profile")
        self.wm.run(target)
        self.assertTrue(os.path.isdir(target))
        self.assertEqual(self.webview.started["storage_path"], target)
        self.assertFalse(self.webview.started["private_mode"])

    def test_debug_port_only_in_test_mode(self):
        old = {k: os.environ.get(k) for k in (wmod.ENV_DEBUG_PORT, wmod.ENV_TEST_MODE)}
        try:
            os.environ[wmod.ENV_DEBUG_PORT] = "19555"
            self.assertEqual(self.wm.configure_debug_port(), 19555)
            self.assertEqual(self.webview.settings["REMOTE_DEBUGGING_PORT"], 19555)
            self.webview.settings["REMOTE_DEBUGGING_PORT"] = None
            os.environ[wmod.ENV_TEST_MODE] = "0"
            self.assertIsNone(self.wm.configure_debug_port())
            self.assertIsNone(self.webview.settings["REMOTE_DEBUGGING_PORT"])
        finally:
            for key, value in old.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


if __name__ == "__main__":
    unittest.main()
