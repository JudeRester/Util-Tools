"""
tests/test_env_isolation.py
scripts/env_isolation.py 와 core.paths 의 테스트 격리 보호 장치 검증.

각 검증은 별도 프로세스에서 실행한다. 격리 상태(환경 변수, sqlite3 보호 장치, core.paths 임포트 여부)는
프로세스 전역이므로 테스트 러너 프로세스를 오염시키지 않기 위해서다.
"""
import json
import os
import subprocess
import sys
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_ROOT, "scripts"))
import env_isolation  # noqa: E402

env_isolation.bootstrap()

ROOT_DIR = _ROOT
SCRIPTS_DIR = os.path.join(_ROOT, "scripts")


def run_child(code, extra_env=None, clean_isolation_env=True):
    """격리 환경 변수가 없는 깨끗한 자식 프로세스에서 code 를 실행한다."""
    env = dict(os.environ)
    if clean_isolation_env:
        env.pop("UTILTOOLS_APP_DIR", None)
        env.pop("UTILTOOLS_TEST_MODE", None)
    env.update(extra_env or {})
    env["PYTHONIOENCODING"] = "utf-8"
    prelude = f"import sys; sys.path.insert(0, {ROOT_DIR!r}); sys.path.insert(0, {SCRIPTS_DIR!r})\n"
    return subprocess.run(
        [sys.executable, "-c", prelude + code],
        cwd=ROOT_DIR, env=env, capture_output=True, text=True, encoding="utf-8", timeout=60,
    )


class TestRunnerIsIsolated(unittest.TestCase):
    """이 테스트 프로세스 자체가 격리되어 있는지 확인한다."""

    def test_core_paths_points_to_temp_dir(self):
        import tempfile
        import core.paths as paths
        tmp = os.path.realpath(tempfile.gettempdir())
        for value in (paths.APP_DIR, paths.DATA_DIR, paths.DB_PATH, paths.EMAILS_DIR,
                      paths.APP_SETTINGS_PATH, paths.CALENDAR_CONFIG_PATH):
            self.assertTrue(os.path.realpath(value).startswith(tmp), value)
        real_data = os.path.realpath(os.path.join(ROOT_DIR, "data"))
        self.assertFalse(os.path.realpath(paths.DB_PATH).startswith(real_data))

    def test_read_only_bundle_paths_still_use_project_assets(self):
        import core.paths as paths
        self.assertEqual(os.path.realpath(paths.WEB_DIR), os.path.realpath(os.path.join(ROOT_DIR, "web")))
        self.assertEqual(os.path.realpath(paths.TEMPLATES_DIR), os.path.realpath(os.path.join(ROOT_DIR, "templates")))

    def test_real_database_cannot_be_opened(self):
        import sqlite3
        real_db = os.path.join(ROOT_DIR, "data", "app.db")
        with self.assertRaises(RuntimeError):
            sqlite3.connect(real_db)
        with self.assertRaises(RuntimeError):
            sqlite3.connect(real_db + "-wal")
        with self.assertRaises(RuntimeError):
            sqlite3.connect("file:" + real_db.replace("\\", "/") + "?mode=ro", uri=True)

    def test_isolated_and_memory_databases_still_work(self):
        import sqlite3
        import core.paths as paths
        sqlite3.connect(":memory:").close()
        os.makedirs(paths.DATA_DIR, exist_ok=True)
        conn = sqlite3.connect(paths.DB_PATH)
        conn.execute("CREATE TABLE IF NOT EXISTS t (x)")
        conn.close()


class TestBootstrapBehavior(unittest.TestCase):
    def test_bootstrap_redirects_paths_and_cleans_up(self):
        code = (
            "import env_isolation, json, os\n"
            "app_dir = env_isolation.bootstrap()\n"
            "assert env_isolation.bootstrap() == app_dir\n"
            "import core.paths as p\n"
            "print(json.dumps({'app_dir': app_dir, 'db': p.DB_PATH, 'data': p.DATA_DIR, 'exists': os.path.isdir(app_dir)}))\n"
        )
        result = run_child(code)
        self.assertEqual(result.returncode, 0, result.stderr)
        info = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertTrue(info["exists"])
        self.assertTrue(info["db"].startswith(info["app_dir"]))
        self.assertTrue(info["data"].startswith(info["app_dir"]))
        self.assertFalse(os.path.exists(info["app_dir"]), "프로세스 종료 후 임시 디렉토리가 삭제되어야 한다")

    def test_child_inherits_parent_dir_and_does_not_delete_it(self):
        parent_dir = env_isolation.isolated_app_dir()
        code = (
            "import env_isolation, json\n"
            "print(json.dumps({'app_dir': env_isolation.bootstrap()}))\n"
        )
        result = run_child(code, clean_isolation_env=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout.strip().splitlines()[-1])["app_dir"], parent_dir)
        self.assertTrue(os.path.isdir(parent_dir), "자식 프로세스가 부모의 임시 디렉토리를 삭제하면 안 된다")

    def test_bootstrap_rejects_core_paths_imported_before(self):
        code = (
            "import core.paths\n"  # 격리 전에 실제 경로로 임포트
            "import env_isolation\n"
            "try:\n"
            "    env_isolation.bootstrap()\n"
            "except RuntimeError as e:\n"
            "    print('REJECTED')\n"
            "else:\n"
            "    print('ACCEPTED')\n"
        )
        result = run_child(code)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("REJECTED", result.stdout)

    def test_bootstrap_rejects_override_outside_temp(self):
        code = (
            "import env_isolation\n"
            "try:\n"
            "    env_isolation.bootstrap()\n"
            "except RuntimeError:\n"
            "    print('REJECTED')\n"
            "else:\n"
            "    print('ACCEPTED')\n"
        )
        result = run_child(code, extra_env={"UTILTOOLS_APP_DIR": ROOT_DIR})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("REJECTED", result.stdout)


class TestCorePathsGuard(unittest.TestCase):
    def test_test_mode_without_override_is_rejected(self):
        result = run_child("import core.paths\n", extra_env={"UTILTOOLS_TEST_MODE": "1"})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("UTILTOOLS_APP_DIR", result.stderr)

    def test_test_mode_with_override_outside_temp_is_rejected(self):
        result = run_child(
            "import core.paths\n",
            extra_env={"UTILTOOLS_TEST_MODE": "1", "UTILTOOLS_APP_DIR": ROOT_DIR},
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("임시 디렉토리", result.stderr)

    def test_normal_mode_keeps_project_paths(self):
        code = "import core.paths as p, json; print(json.dumps({'app': p.APP_DIR, 'db': p.DB_PATH}))\n"
        result = run_child(code)
        self.assertEqual(result.returncode, 0, result.stderr)
        info = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertEqual(os.path.realpath(info["app"]), os.path.realpath(ROOT_DIR))
        self.assertEqual(os.path.realpath(info["db"]), os.path.realpath(os.path.join(ROOT_DIR, "data", "app.db")))


if __name__ == "__main__":
    unittest.main()
