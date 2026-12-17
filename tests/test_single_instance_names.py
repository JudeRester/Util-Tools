"""tests/test_single_instance_names.py: 인스턴스 이름 분리(세마포어 + "창 열기" 이벤트)와 이벤트 신호 왕복 (실제 Windows 커널 객체)."""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "scripts"))
import env_isolation
env_isolation.bootstrap()

import os
import sys
import threading
import time
import unittest
import uuid

from core import single_instance as si


def unique_suffix():
    return "unit-" + uuid.uuid4().hex[:12]


class TestNames(unittest.TestCase):
    def test_env_isolation_sets_a_test_instance_name(self):
        self.assertTrue(os.environ.get(si.ENV_INSTANCE_NAME, "").startswith("test-"))
        self.assertNotEqual(si.semaphore_name(), si.BASE_SEMAPHORE_NAME)
        self.assertNotEqual(si.open_event_name(), si.BASE_OPEN_EVENT_NAME)

    def test_same_suffix_is_applied_to_both_names(self):
        sem, evt = si.semaphore_name("abc"), si.open_event_name("abc")
        self.assertEqual((sem, evt), (si.BASE_SEMAPHORE_NAME + "_abc", si.BASE_OPEN_EVENT_NAME + "_abc"))
        manager = si.SingleInstanceManager()
        suffix = si.instance_suffix()
        self.assertTrue(manager.name.endswith("_" + suffix))
        self.assertTrue(manager.event_name.endswith("_" + suffix))

    def test_no_suffix_means_the_real_app_names(self):
        env = {}
        self.assertEqual(si.instance_suffix(env), "")
        self.assertEqual(si.semaphore_name(""), si.BASE_SEMAPHORE_NAME)
        self.assertEqual(si.open_event_name(""), si.BASE_OPEN_EVENT_NAME)
        self.assertEqual(si.SEMAPHORE_NAME, si.BASE_SEMAPHORE_NAME)

    def test_test_mode_without_a_suffix_is_refused(self):
        with self.assertRaises(si.InstanceNameError):
            si.instance_suffix({si.ENV_TEST_MODE: "1"})
        with self.assertRaises(si.InstanceNameError):
            si.instance_suffix({si.ENV_TEST_MODE: "1", si.ENV_INSTANCE_NAME: "   "})

    def test_suffix_is_sanitized_and_bounded(self):
        self.assertEqual(si.instance_suffix({si.ENV_INSTANCE_NAME: "a b\\c/d:e"}), "a_b_c_d_e")
        self.assertEqual(len(si.instance_suffix({si.ENV_INSTANCE_NAME: "x" * 200})), 64)

    def test_names_never_collide_with_the_running_app(self):
        """테스트 프로세스의 세마포어를 잡아도 실제 앱 이름(접미사 없음)의 세마포어와는 별개다."""
        manager = si.SingleInstanceManager()
        self.assertTrue(manager.acquire())
        self.addCleanup(manager.release)
        self.assertNotEqual(manager.name, si.BASE_SEMAPHORE_NAME)


@unittest.skipUnless(sys.platform == "win32", "Windows 전용")
class TestOpenEvent(unittest.TestCase):
    def make(self, suffix):
        manager = si.SingleInstanceManager(si.semaphore_name(suffix), si.open_event_name(suffix))
        self.addCleanup(manager.release)
        return manager

    def test_second_instance_signals_the_first(self):
        suffix = unique_suffix()
        first, second = self.make(suffix), self.make(suffix)
        self.assertTrue(first.acquire())
        calls = []
        got = threading.Event()
        self.assertTrue(first.start_open_listener(lambda: (calls.append(1), got.set()), poll_ms=50))
        self.assertFalse(second.acquire())
        self.assertTrue(second.activate_existing_window())
        self.assertTrue(got.wait(3))
        self.assertTrue(second.signal_existing())
        deadline = time.time() + 3
        while len(calls) < 2 and time.time() < deadline:
            time.sleep(0.02)
        self.assertEqual(len(calls), 2)

    def test_signal_without_a_listener_returns_false(self):
        self.assertFalse(self.make(unique_suffix()).signal_existing())

    def test_other_instance_names_do_not_receive_the_signal(self):
        a, b = self.make(unique_suffix()), self.make(unique_suffix())
        got = threading.Event()
        a.acquire()
        a.start_open_listener(got.set, poll_ms=50)
        self.assertFalse(b.signal_existing())
        self.assertFalse(got.wait(0.3))

    def test_release_stops_the_listener_and_frees_both_names(self):
        suffix = unique_suffix()
        first = self.make(suffix)
        first.acquire()
        first.start_open_listener(lambda: None, poll_ms=50)
        listener = first._listener
        first.release()
        self.assertFalse(listener.is_alive())
        self.assertFalse(self.make(suffix).signal_existing())
        successor = self.make(suffix)
        self.assertTrue(successor.acquire())

    def test_callback_errors_do_not_stop_the_listener(self):
        suffix = unique_suffix()
        first, second = self.make(suffix), self.make(suffix)
        first.acquire()
        calls = []

        def flaky():
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("first call fails")
        first.start_open_listener(flaky, poll_ms=50)
        second.signal_existing()
        time.sleep(0.3)
        second.signal_existing()
        deadline = time.time() + 3
        while len(calls) < 2 and time.time() < deadline:
            time.sleep(0.02)
        self.assertEqual(len(calls), 2)

    def test_listener_starts_only_once(self):
        first = self.make(unique_suffix())
        first.acquire()
        self.assertTrue(first.start_open_listener(lambda: None))
        self.assertFalse(first.start_open_listener(lambda: None))


if __name__ == "__main__":
    unittest.main()
