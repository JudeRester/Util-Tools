"""tests/test_run_once.py: core.lifecycle.run_once 가 종료 처리를 한 번만 실행하는지 확인한다."""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "scripts"))
import env_isolation
env_isolation.bootstrap()

import threading
import unittest

from core.lifecycle import run_once


class TestRunOnce(unittest.TestCase):
    def test_runs_only_the_first_time(self):
        calls = []
        fn = run_once(lambda: calls.append(1))
        fn()
        fn()
        self.assertEqual(calls, [1])

    def test_concurrent_calls_run_once(self):
        calls = []
        gate = threading.Event()

        def work():
            gate.wait(0.05)
            calls.append(1)

        fn = run_once(work)
        threads = [threading.Thread(target=fn) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(calls, [1])

    def test_failure_is_not_retried(self):
        calls = []

        def boom():
            calls.append(1)
            raise RuntimeError("x")

        fn = run_once(boom)
        with self.assertRaises(RuntimeError):
            fn()
        fn()
        self.assertEqual(calls, [1])

    def test_each_wrapper_has_its_own_state(self):
        a, b = [], []
        fa, fb = run_once(lambda: a.append(1)), run_once(lambda: b.append(1))
        fa(); fb(); fa(); fb()
        self.assertEqual((a, b), ([1], [1]))


if __name__ == "__main__":
    unittest.main()
