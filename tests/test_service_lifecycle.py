"""
tests/test_service_lifecycle.py
서비스 모듈의 임포트 부작용 제거와 init()/shutdown() 수명 주기 검증.

- 프로세스 전역 상태(스레드, 환경 변수, sys.modules)를 검증하는 항목은 별도 프로세스에서 실행한다.
  각 자식 프로세스는 env_isolation.bootstrap() 으로 자신만의 임시 APP_DIR 을 만든다.
- 이 파일 자체도 env_isolation 으로 격리되어 실제 data/app.db 를 열 수 없다.
"""
import ast
import json
import os
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SCRIPTS = os.path.join(_ROOT, "scripts")
sys.path.insert(0, _SCRIPTS)
sys.path.insert(0, _ROOT)
import env_isolation  # noqa: E402

env_isolation.bootstrap()

HEAVY_PACKAGES = ["av", "ctranslate2", "faster_whisper", "sherpa_onnx", "winocr", "winrt"]
DAEMON_THREAD_NAMES = ("CalendarReminderDaemon", "ImapPollingDaemon", "WhisperWorker")


def run_child(code, timeout=120):
    """깨끗한 환경의 자식 프로세스에서 실행한다. 자식은 자신의 임시 APP_DIR 을 만들고 종료 시 삭제한다."""
    env = dict(os.environ)
    env.pop("UTILTOOLS_APP_DIR", None)
    env.pop("UTILTOOLS_TEST_MODE", None)
    env["PYTHONIOENCODING"] = "utf-8"
    prelude = f"import sys; sys.path.insert(0, {_ROOT!r}); sys.path.insert(0, {_SCRIPTS!r})\n"
    result = subprocess.run(
        [sys.executable, "-c", prelude + code],
        cwd=_ROOT, env=env, capture_output=True, text=True, encoding="utf-8", timeout=timeout,
    )
    if result.returncode != 0:
        raise AssertionError(f"자식 프로세스 실패 (exit={result.returncode})\n{result.stderr[-2000:]}")
    return json.loads(result.stdout.strip().splitlines()[-1])


class TestImportHasNoSideEffects(unittest.TestCase):
    def test_importing_all_services_starts_nothing_and_creates_nothing(self):
        info = run_child("""
import env_isolation, glob, importlib, json, os, sys, threading
env_isolation.bootstrap()
import core.paths as p
before = {t.ident for t in threading.enumerate()}
for path in sorted(glob.glob(os.path.join(p.BUNDLE_DIR, "services", "*.py"))):
    name = os.path.basename(path)[:-3]
    if name != "__init__":
        importlib.import_module("services." + name)
started = sorted(t.name for t in threading.enumerate() if t.ident not in before)
print(json.dumps({
    "started_threads": started,
    "db_exists": os.path.exists(p.DB_PATH),
    "audio_dir": os.path.exists(p.AUDIO_DIR),
    "whisper_models_dir": os.path.exists(p.WHISPER_MODELS_DIR),
    "ocr_dir": os.path.exists(p.OCR_DIR),
    "heavy_loaded": [m for m in %r if m in sys.modules],
}))
""" % (HEAVY_PACKAGES,))
        self.assertEqual(info["started_threads"], [], "임포트만으로 스레드가 기동되면 안 된다")
        self.assertFalse(info["db_exists"], "임포트만으로 DB 파일이 생성되면 안 된다")
        self.assertFalse(info["audio_dir"])
        self.assertFalse(info["whisper_models_dir"])
        self.assertFalse(info["ocr_dir"])
        self.assertEqual(info["heavy_loaded"], [], "무거운 패키지는 첫 사용 시점까지 로드되지 않아야 한다")

    def test_get_db_connection_initializes_on_first_use(self):
        info = run_child("""
import env_isolation, json, os
env_isolation.bootstrap()
import core.paths as p
import services.db_service as db
existed_before = os.path.exists(p.DB_PATH)
conn = db.get_db_connection()
tables = conn.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0]
conn.close()
print(json.dumps({"existed_before": existed_before, "exists_after": os.path.exists(p.DB_PATH), "tables": tables}))
""")
        self.assertFalse(info["existed_before"])
        self.assertTrue(info["exists_after"])
        self.assertGreater(info["tables"], 10)


class TestInitAndShutdown(unittest.TestCase):
    def test_init_starts_workers_and_is_idempotent_and_shutdown_stops_them(self):
        info = run_child("""
import env_isolation, json, os, threading, time
env_isolation.bootstrap()
import core.lifecycle as lc
import core.paths as p
names = %r

def alive():
    return sorted(t.name for t in threading.enumerate() if t.name in names)

before = alive()
init_first = lc.init_services()
after_first = alive()
init_second = lc.init_services()          # 멱등: 스레드가 중복 생성되면 안 된다
after_second = alive()
state = {
    "db": os.path.exists(p.DB_PATH),
    "audio_dir": os.path.isdir(p.AUDIO_DIR),
    "whisper_models_dir": os.path.isdir(p.WHISPER_MODELS_DIR),
    "ocr_thumbs_dir": os.path.isdir(p.OCR_THUMBS_DIR),
}
stopped = lc.shutdown_services()
deadline = time.time() + 8
while time.time() < deadline and alive():
    time.sleep(0.1)
print(json.dumps({
    "before": before, "init_first": init_first, "after_first": after_first,
    "init_second": init_second, "after_second": after_second, "state": state,
    "stopped": stopped, "after_shutdown": alive(),
}))
""" % (list(DAEMON_THREAD_NAMES),))
        self.assertEqual(info["before"], [])
        self.assertEqual(info["after_first"], sorted(DAEMON_THREAD_NAMES))
        self.assertEqual(info["after_second"], info["after_first"], "init() 를 다시 호출해도 스레드 수가 늘면 안 된다")
        self.assertEqual(info["init_first"][0], "services.db_service", "DB 가 가장 먼저 초기화되어야 한다")
        self.assertEqual(info["init_first"], info["init_second"])
        for key, value in info["state"].items():
            self.assertTrue(value, f"init 후 {key} 가 준비되어야 한다")
        self.assertEqual(info["stopped"][0], "services.stock_service", "shutdown 은 init 의 역순이어야 한다")
        self.assertEqual(info["after_shutdown"], [], "shutdown 후 데몬/워커 스레드가 종료되어야 한다")


def _wait_until(predicate, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


class TestWhisperWorker(unittest.TestCase):
    def setUp(self):
        from services.whisper_service import WhisperWorker
        self.worker = WhisperWorker()

    def tearDown(self):
        self.worker.stop(join_timeout=3)

    def test_constructing_does_not_start_a_thread(self):
        self.assertIsNone(self.worker._worker_thread)

    def test_start_is_idempotent(self):
        self.worker.start()
        first = self.worker._worker_thread
        self.worker.start()
        self.assertIs(self.worker._worker_thread, first)
        self.assertTrue(first.is_alive())
        self.assertEqual(first.name, "WhisperWorker")

    def test_enqueue_starts_worker_if_init_was_not_called(self):
        processed = threading.Event()
        seen = []

        def fake_process(run_id):
            seen.append(run_id)
            processed.set()

        with mock.patch.object(type(self.worker), "_process_run", side_effect=fake_process):
            self.worker.enqueue_run(123)
            self.assertTrue(processed.wait(5), "init() 없이도 enqueue_run 이 워커를 기동해야 한다")
        self.assertEqual(seen, [123])
        self.assertTrue(self.worker._worker_thread.is_alive())

    def test_stop_ends_the_thread_and_it_can_be_restarted(self):
        self.worker.start()
        thread = self.worker._worker_thread
        self.worker.stop(join_timeout=3)
        self.assertFalse(thread.is_alive())
        self.worker.start()
        self.assertTrue(self.worker._worker_thread.is_alive())
        self.assertIsNot(self.worker._worker_thread, thread)

    def test_stop_without_start_is_a_noop(self):
        self.worker.stop()


class TestCalendarDaemon(unittest.TestCase):
    def tearDown(self):
        import services.calendar_service as cal
        cal.stop_calendar_reminder_daemon()
        _wait_until(lambda: not any(t.name == "CalendarReminderDaemon" for t in threading.enumerate()), 5)

    @staticmethod
    def _count():
        return sum(1 for t in threading.enumerate() if t.name == "CalendarReminderDaemon")

    def test_init_is_idempotent_and_shutdown_stops(self):
        import services.calendar_service as cal
        self.assertEqual(self._count(), 0)
        cal.init()
        cal.init()
        self.assertEqual(self._count(), 1)
        cal.shutdown()
        self.assertTrue(_wait_until(lambda: self._count() == 0, 5), "shutdown 후 데몬 스레드가 종료되어야 한다")

    def test_restart_right_after_stop_does_not_leave_two_daemons(self):
        import services.calendar_service as cal
        cal.init()
        cal.shutdown()
        cal.init()  # 이전 스레드가 아직 종료되기 전에 재기동
        self.assertTrue(_wait_until(lambda: self._count() == 1, 5), f"데몬이 정확히 1개여야 한다: {self._count()}")
        time.sleep(1.5)
        self.assertEqual(self._count(), 1)


class TestImapDaemon(unittest.TestCase):
    def tearDown(self):
        import services.imap_service as imap
        imap.stop_imap_polling_daemon()
        _wait_until(lambda: not any(t.name == "ImapPollingDaemon" for t in threading.enumerate()), 5)

    @staticmethod
    def _count():
        return sum(1 for t in threading.enumerate() if t.name == "ImapPollingDaemon")

    def test_init_is_idempotent_and_shutdown_stops_immediately(self):
        import services.imap_service as imap
        self.assertEqual(self._count(), 0)
        imap.init()
        imap.init()
        self.assertEqual(self._count(), 1)
        imap.shutdown()
        self.assertTrue(_wait_until(lambda: self._count() == 0, 3), "정지 신호 후 30초 대기를 기다리지 않고 종료되어야 한다")

    def test_restart_after_stop(self):
        import services.imap_service as imap
        imap.init()
        imap.shutdown()
        imap.init()
        self.assertTrue(_wait_until(lambda: self._count() == 1, 3))


class TestLazyDependenciesWorkThroughProxy(unittest.TestCase):
    """지연 임포트 프록시를 거쳐도 실제 패키지가 직접 임포트했을 때와 같이 동작하는지 확인한다.

    프록시가 호출 형태를 바꾸면 C 확장에서만 드러나는 오류가 생긴다.
    (예: 빈 **kwargs 를 전달하면 WinRT Language 생성자가 TypeError 를 던진다.)
    """

    def test_winrt_language_and_ocr_engine(self):
        try:
            import winrt.windows.globalization  # noqa: F401
            import winrt.windows.media.ocr  # noqa: F401
        except ImportError:
            self.skipTest("winrt 미설치")
        from services import ocr_service
        lang = ocr_service.Language("en-US")  # 위치 인자만으로 호출
        self.assertEqual(lang.language_tag, "en-US")
        self.assertIsInstance(ocr_service.OcrEngine.is_language_supported(lang), bool)
        self.assertIsNotNone(ocr_service.OcrEngine.available_recognizer_languages)
        self.assertEqual(getattr(ocr_service.OcrEngine, "no_such_attribute", "default"), "default")

    def test_ocr_language_resolution_runs_end_to_end_without_type_error(self):
        try:
            import winrt.windows.globalization  # noqa: F401
        except ImportError:
            self.skipTest("winrt 미설치")
        from services import ocr_service
        for requested in ("en", "ko"):  # Language("en-US") / Language("ko-KR") 호출 경로
            tag = ocr_service._resolve_win_language_tag(requested)
            self.assertTrue(tag.lower().startswith(requested))

    def test_av_ctranslate2_and_faster_whisper_names(self):
        try:
            import av  # noqa: F401
            import ctranslate2  # noqa: F401
            import faster_whisper  # noqa: F401
        except ImportError:
            self.skipTest("whisper 의존성 미설치")
        from services import whisper_service
        self.assertGreater(whisper_service.av.time_base, 0)
        self.assertIsInstance(whisper_service.ctranslate2.get_cuda_device_count(), int)
        self.assertTrue(callable(whisper_service.decode_audio))
        self.assertTrue(callable(whisper_service.WhisperModel))
        self.assertTrue(callable(whisper_service.sherpa_onnx.OfflineSpeakerDiarizationConfig))


class TestMainCleanupWiring(unittest.TestCase):
    """main.app_cleanup() 이 shutdown 훅을 호출하고 격리된 DB 에서 체크포인트까지 완료하는지 확인한다.

    main.main() 은 사용자 앱과 단일 인스턴스 세마포어를 공유하므로 호출하지 않는다.
    main 모듈은 임포트 시 core.logger.setup_logger() 로 stdout 을 교체하므로 결과는 파일로 전달한다.
    """

    def test_app_cleanup_stops_workers_and_leaves_isolated_db_consistent(self):
        import tempfile
        fd, result_path = tempfile.mkstemp(prefix="lifecycle-result-", suffix=".json")
        os.close(fd)
        try:
            code = """
import env_isolation, json, os, threading, time
env_isolation.bootstrap()
import main
import core.lifecycle as lc
import core.paths as p
names = %r

def alive():
    return sorted(t.name for t in threading.enumerate() if t.name in names)

lc.init_services()
running = alive()
main.app_cleanup()
deadline = time.time() + 8
while time.time() < deadline and alive():
    time.sleep(0.1)
result = {"running": running, "after_cleanup": alive(), "db_exists": os.path.exists(p.DB_PATH),
          "wal_empty": (not os.path.exists(p.DB_PATH + "-wal")) or os.path.getsize(p.DB_PATH + "-wal") == 0}
open(%r, "w", encoding="utf-8").write(json.dumps(result))
""" % (list(DAEMON_THREAD_NAMES), result_path)
            env = dict(os.environ)
            env.pop("UTILTOOLS_APP_DIR", None)
            env.pop("UTILTOOLS_TEST_MODE", None)
            env["PYTHONIOENCODING"] = "utf-8"
            prelude = f"import sys; sys.path.insert(0, {_ROOT!r}); sys.path.insert(0, {_SCRIPTS!r})\n"
            proc = subprocess.run([sys.executable, "-c", prelude + code], cwd=_ROOT, env=env,
                                  capture_output=True, text=True, encoding="utf-8", timeout=120)
            self.assertEqual(proc.returncode, 0, proc.stderr[-2000:])
            with open(result_path, encoding="utf-8") as f:
                info = json.load(f)
        finally:
            os.unlink(result_path)
        self.assertEqual(info["running"], sorted(DAEMON_THREAD_NAMES))
        self.assertEqual(info["after_cleanup"], [])
        self.assertTrue(info["db_exists"])
        self.assertTrue(info["wal_empty"], "WAL 체크포인트(TRUNCATE) 후 -wal 파일이 비어 있어야 한다")


class TestMainOrdering(unittest.TestCase):
    """main.py 가 단일 인스턴스 검사 이후에만 서비스를 초기화하는지 정적으로 확인한다."""

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(_ROOT, "main.py"), encoding="utf-8") as f:
            cls.tree = ast.parse(f.read())

    @staticmethod
    def _calls(node, attr):
        return [n for n in ast.walk(node)
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == attr]

    def test_init_services_is_called_after_single_instance_acquire(self):
        # main() 이 단일 인스턴스 잠금을 얻은 뒤 run_webview2() 를 부르고, 서비스 초기화는 run_webview2() 안에서만 한다
        functions = {n.name: n for n in self.tree.body if isinstance(n, ast.FunctionDef)}
        main_fn, run_fn = functions["main"], functions["run_webview2"]
        acquire = self._calls(main_fn, "acquire")
        run_calls = [n for n in ast.walk(main_fn) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                     and n.func.id == "run_webview2"]
        self.assertEqual(len(acquire), 1)
        self.assertEqual(len(run_calls), 1)
        self.assertLess(acquire[0].lineno, run_calls[0].lineno)
        self.assertEqual(self._calls(main_fn, "init_services"), [])
        self.assertEqual(len(self._calls(run_fn, "init_services")), 1)

    def test_no_service_hook_runs_at_import_time(self):
        module_level = [n for n in self.tree.body if not isinstance(n, (ast.FunctionDef, ast.ClassDef))]
        offenders = []
        for node in module_level:
            for call in self._calls(node, "init_services"):
                offenders.append(call.lineno)
        self.assertEqual(offenders, [])

    def test_cleanup_uses_shutdown_hooks(self):
        cleanup = next(n for n in self.tree.body if isinstance(n, ast.FunctionDef) and n.name == "app_cleanup")
        self.assertEqual(len(self._calls(cleanup, "shutdown_services")), 1)
        self.assertEqual(self._calls(cleanup, "stop_streaming"), [], "주식 스트리밍 종료는 stock_service.shutdown() 훅이 담당한다")


if __name__ == "__main__":
    unittest.main()
