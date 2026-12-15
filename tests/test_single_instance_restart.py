"""
tests/test_single_instance_restart.py
재시작 핸드오프: 새 프로세스가 이전 프로세스의 세마포어 해제를 기다린 뒤 획득하는지 검증한다.
Windows 명명된 세마포어를 사용하므로 테스트마다 고유한 이름을 쓴다 (실제 앱의 세마포어와 충돌하지 않는다).
"""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "scripts"))
import env_isolation  # core/services 임포트보다 먼저 호출: 실제 data/app.db 보호
env_isolation.bootstrap()

import ast
import sys
import threading
import time
import unittest
import uuid
from unittest import mock

ROOT_DIR = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
sys.path.insert(0, ROOT_DIR)

from core.single_instance import (  # noqa: E402
    ENV_RESTARTING, RESTART_WAIT_SECONDS, SingleInstanceManager,
)


def _unique_name():
    return f"Local\\UtilTools_Test_{uuid.uuid4().hex}"


@unittest.skipUnless(sys.platform == "win32", "Windows 명명된 세마포어 전용")
class TestSemaphoreHandoff(unittest.TestCase):
    def test_second_acquire_fails_immediately_without_wait(self):
        name = _unique_name()
        first, second = SingleInstanceManager(name), SingleInstanceManager(name)
        self.assertTrue(first.acquire())
        try:
            t0 = time.monotonic()
            self.assertFalse(second.acquire())
            self.assertLess(time.monotonic() - t0, 0.5)
        finally:
            first.release()

    def test_acquire_with_wait_times_out_if_holder_never_releases(self):
        name = _unique_name()
        first, second = SingleInstanceManager(name), SingleInstanceManager(name)
        self.assertTrue(first.acquire())
        try:
            t0 = time.monotonic()
            self.assertFalse(second.acquire(wait_seconds=0.4, poll_interval=0.05))
            self.assertGreaterEqual(time.monotonic() - t0, 0.35)
        finally:
            first.release()

    def test_acquire_with_wait_succeeds_after_holder_releases(self):
        name = _unique_name()
        old, new = SingleInstanceManager(name), SingleInstanceManager(name)
        self.assertTrue(old.acquire())
        threading.Timer(0.3, old.release).start()
        try:
            self.assertTrue(new.acquire(wait_seconds=5, poll_interval=0.05))
        finally:
            new.release()

    def test_twenty_consecutive_handoffs_never_report_already_running(self):
        """재시작 20회 반복: 이전 프로세스가 임의 지연 후 해제해도 새 프로세스가 항상 획득한다."""
        name = _unique_name()
        holder = SingleInstanceManager(name)
        self.assertTrue(holder.acquire())
        failures = 0
        for i in range(20):
            successor = SingleInstanceManager(name)
            threading.Timer(0.02 + (i % 5) * 0.03, holder.release).start()
            if successor.acquire(wait_seconds=5, poll_interval=0.01):
                holder = successor
            else:
                failures += 1
                holder = SingleInstanceManager(name)
                holder.acquire()
        holder.release()
        self.assertEqual(failures, 0)

    def test_default_wait_budget_covers_slow_shutdown(self):
        self.assertGreaterEqual(RESTART_WAIT_SECONDS, 10.0)


class TestRestartApp(unittest.TestCase):
    """restart_app() 이 환경 변수를 넘기고, 종료 요청보다 먼저 새 프로세스를 띄우는지 확인한다."""

    def _run_restart(self):
        import services.system_service as system_service
        events = []

        class SyncThread:
            def __init__(self, target=None, daemon=None, **_):
                self._target = target

            def start(self):
                self._target()

        fake_tray = mock.Mock()
        fake_tray.request_shutdown.side_effect = lambda: events.append("request_shutdown")

        def fake_popen(cmd, **kwargs):
            events.append("popen")
            fake_popen.kwargs = kwargs
            return mock.Mock()

        with mock.patch.object(system_service.threading, "Thread", SyncThread), \
             mock.patch.object(system_service.time, "sleep"), \
             mock.patch.object(system_service.subprocess, "Popen", side_effect=fake_popen), \
             mock.patch("core.tray.get_tray_instance", return_value=fake_tray):
            result = system_service.restart_app()
        return result, events, fake_popen.kwargs

    def test_restart_spawns_before_shutdown_request_and_flags_the_child(self):
        result, events, popen_kwargs = self._run_restart()
        self.assertEqual(result["status"], "success")
        self.assertEqual(events, ["popen", "request_shutdown"])
        self.assertEqual(popen_kwargs["env"].get(ENV_RESTARTING), "1")

    def test_flag_is_not_set_in_the_parent_environment(self):
        self._run_restart()
        self.assertNotEqual(_os.environ.get(ENV_RESTARTING), "1")


class TestMainRestartWiring(unittest.TestCase):
    def test_main_waits_only_when_restarting(self):
        with open(_os.path.join(ROOT_DIR, "main.py"), encoding="utf-8") as f:
            tree = ast.parse(f.read())
        main_fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
        acquires = [n for n in ast.walk(main_fn)
                    if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "acquire"]
        self.assertEqual(len(acquires), 1)
        self.assertTrue(any(kw.arg == "wait_seconds" for kw in acquires[0].keywords))
        source = ast.unparse(main_fn)
        self.assertIn("ENV_RESTARTING", source)
        self.assertIn("os.environ.pop", source)  # 환경 변수가 자식 프로세스(재시작 체인)로 전파되지 않게 소비한다


if __name__ == "__main__":
    unittest.main()
