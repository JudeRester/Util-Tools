"""tests/test_hang_watchdog.py: core/hang_watchdog.py (가짜 창 상태로 UI 멈춤 덤프, faulthandler 정지 덤프)."""
import os as _os
import sys as _sys
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _os.path.join(_ROOT, "scripts"))
import env_isolation
env_isolation.bootstrap()

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from core.hang_watchdog import HangWatchdog, native_hwnd


class TestHangWatchdog(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="hangdog-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.state = {"hung": False}

    def make(self, **kw):
        dog = HangWatchdog(self.dir, lambda: [111, None], hung_seconds=0.3, poll_seconds=0.05, stall_seconds=30,
                           is_hung=lambda h: self.state["hung"], **kw)
        self.addCleanup(dog.stop)
        return dog

    def wait(self, predicate, timeout=5):
        deadline = time.time() + timeout
        while time.time() < deadline and not predicate():
            time.sleep(0.02)
        return predicate()

    def test_no_dump_while_responsive_and_stall_file_removed_on_stop(self):
        dog = self.make()
        dog.start()
        time.sleep(0.5)
        dog.stop()
        self.assertEqual(dog.dumps, [])
        self.assertEqual(os.listdir(self.dir), [])

    def test_ui_hang_writes_all_thread_stacks(self):
        dog = self.make()
        dog.start()
        self.state["hung"] = True
        self.assertTrue(self.wait(lambda: dog.dumps))
        with open(dog.dumps[0], encoding="utf-8") as f:
            text = f.read()
        self.assertIn("UI 스레드 응답 없음", text)
        self.assertIn("UtilToolsHangWatchdog", text)
        self.assertIn("Thread 0x", text)
        self.assertIn("File ", text)

    def test_dumps_per_episode_are_capped_and_reset_after_recovery(self):
        dog = self.make(max_dumps=2)
        dog.start()
        self.state["hung"] = True
        self.assertTrue(self.wait(lambda: len(dog.dumps) >= 2))
        time.sleep(0.8)
        self.assertEqual(len(dog.dumps), 2)
        self.state["hung"] = False
        time.sleep(0.2)
        self.state["hung"] = True
        self.assertTrue(self.wait(lambda: len(dog.dumps) >= 3))

    def test_short_hang_below_threshold_is_ignored(self):
        dog = self.make()
        dog.start()
        self.state["hung"] = True
        time.sleep(0.15)
        self.state["hung"] = False
        time.sleep(0.4)
        self.assertEqual(dog.dumps, [])

    def test_hwnd_errors_do_not_kill_the_watchdog(self):
        dog = HangWatchdog(self.dir, lambda: (_ for _ in ()).throw(RuntimeError("x")), poll_seconds=0.05)
        self.addCleanup(dog.stop)
        dog.start()
        time.sleep(0.3)
        self.assertTrue(dog._thread.is_alive())

    def test_native_hwnd_handles_missing_and_dotnet_like_handles(self):
        class H:
            def ToInt64(self):
                return 4242
        self.assertEqual(native_hwnd(type("W", (), {"native": type("N", (), {"Handle": H()})()})()), 4242)
        self.assertIsNone(native_hwnd(object()))
        self.assertIsNone(native_hwnd(type("W", (), {"native": None})()))

    def test_gil_stall_is_dumped_by_faulthandler_without_the_gil(self):
        """Python 이 GIL 을 놓지 않으면 감시 스레드도 못 돈다. faulthandler 의 C 스레드가 대신 덤프해야 한다."""
        code = (
            "import sys, time, ctypes; sys.path.insert(0, %r)\n"
            "from core.hang_watchdog import HangWatchdog\n"
            "dog = HangWatchdog(%r, lambda: [], stall_seconds=1.0, poll_seconds=0.1)\n"
            "dog.start(); time.sleep(0.3)\n"
            "def hog():\n"
            "    t = time.monotonic()\n"
            "    while time.monotonic() - t < 3.0: pass\n"
            "import sys as _s; _s.setswitchinterval(100)\n"   # 이 스레드가 GIL 을 넘기지 않게 한다
            "hog()\n"
            "_s.setswitchinterval(0.005); dog.stop(); print('DONE')\n"
        ) % (_ROOT, self.dir)
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        self.assertIn("DONE", proc.stdout, proc.stderr)
        files = [f for f in os.listdir(self.dir) if f.startswith("hang_stall_")]
        self.assertEqual(len(files), 1, os.listdir(self.dir))
        with open(os.path.join(self.dir, files[0]), encoding="utf-8") as f:
            text = f.read()
        self.assertIn("hog", text)


if __name__ == "__main__":
    unittest.main()
