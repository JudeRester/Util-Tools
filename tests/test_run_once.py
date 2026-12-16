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

    def test_second_caller_on_another_thread_waits_for_the_first_to_finish(self):
        """main() 의 finally 가 정리 도중에 돌아와 프로세스가 끝나 버리면 WAL 체크포인트/세마포어 해제가 잘린다."""
        import time
        started, finished = threading.Event(), []

        def slow():
            started.set()
            time.sleep(0.4)
            finished.append(1)

        fn = run_once(slow)
        first = threading.Thread(target=fn)
        first.start()
        started.wait(2)
        t = time.time()
        fn()                       # 두 번째 호출(다른 스레드): 첫 실행이 끝날 때까지 기다린다
        self.assertEqual(finished, [1])
        self.assertGreater(time.time() - t, 0.2)
        first.join()

    def test_reentrant_call_on_the_same_thread_does_not_deadlock(self):
        calls = []
        holder = {}

        def outer():
            calls.append("outer")
            holder["fn"]()         # 같은 스레드에서 다시 호출
            calls.append("after")

        holder["fn"] = run_once(outer)
        holder["fn"]()
        self.assertEqual(calls, ["outer", "after"])

    def test_waiter_times_out_instead_of_hanging_forever(self):
        import time
        gate = threading.Event()
        fn = run_once(lambda: gate.wait(5), wait_timeout=0.2)
        threading.Thread(target=fn, daemon=True).start()
        time.sleep(0.05)
        t = time.time()
        fn()
        self.assertLess(time.time() - t, 1.5)
        gate.set()

if __name__ == "__main__":
    unittest.main()
