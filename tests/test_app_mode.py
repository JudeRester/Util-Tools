"""tests/test_app_mode.py: --mode 파싱(webview2 하나, eel 은 제거)과, main.py 가 eel/gevent 를 임포트하지 않는지(별도 프로세스)."""
import os as _os
import sys as _sys
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _os.path.join(_ROOT, "scripts"))
import env_isolation
env_isolation.bootstrap()

import json
import os
import subprocess
import sys
import unittest

from core import app_mode


class TestParseMode(unittest.TestCase):
    def test_argument_forms_and_precedence(self):
        env = {app_mode.ENV_ADAPTER: "eel"}   # 환경 변수에 남은 옛 값보다 명령행이 우선한다
        self.assertEqual(app_mode.parse_mode(["--mode=webview2"], env), "webview2")
        self.assertEqual(app_mode.parse_mode(["--mode", "webview2"], env), "webview2")
        self.assertEqual(app_mode.parse_mode(["--mode=WebView2 "], {}), "webview2")
        self.assertEqual(app_mode.parse_mode([], {app_mode.ENV_ADAPTER: "webview2"}), "webview2")
        self.assertEqual(app_mode.parse_mode([], {}), "webview2")
        self.assertEqual(app_mode.parse_mode([], {app_mode.ENV_ADAPTER: "  "}), "webview2")

    def test_removed_eel_mode_explains_itself(self):
        for argv, env in ((["--mode=eel"], {}), (["--other", "--mode", "EEL"], {}), ([], {app_mode.ENV_ADAPTER: "eel"})):
            with self.assertRaises(app_mode.ModeError, msg=(argv, env)) as ctx:
                app_mode.parse_mode(argv, env)
            self.assertIn("제거", str(ctx.exception))

    def test_invalid_values_are_rejected(self):
        for argv, env in ((["--mode=chrome"], {}), (["--mode"], {}), (["--mode="], {}), ([], {app_mode.ENV_ADAPTER: "x"})):
            with self.assertRaises(app_mode.ModeError, msg=(argv, env)):
                app_mode.parse_mode(argv, env)

    def test_apply_sets_the_adapter_variable(self):
        env = {}
        self.assertEqual(app_mode.apply_mode("webview2", env), "webview2")
        self.assertEqual(env, {app_mode.ENV_ADAPTER: "webview2"})

    def test_env_name_matches_core_rpc(self):
        from core import rpc
        self.assertEqual(app_mode.ENV_ADAPTER, rpc.ADAPTER_ENV)

    def test_app_mode_imports_only_the_standard_library(self):
        with open(os.path.join(_ROOT, "core", "app_mode.py"), encoding="utf-8") as f:
            source = f.read()
        self.assertNotIn("import core", source)
        self.assertNotIn("from core", source)


PROBE = r"""
import json, sys
sys.argv = ["main.py"] + ARGS
sys.path.insert(0, ROOT)
import main
before = "eel" in sys.modules
main.bootstrap()
from core import rpc
print("PROBE " + json.dumps({"mode": main.APP_MODE, "adapter": rpc.adapter_name(), "eel_before_bootstrap": before,
                             "eel_after_bootstrap": "eel" in sys.modules, "gevent": "gevent" in sys.modules,
                             "services": len(main.module_registry.loaded_services)}))
"""


def probe(args, extra_env=None):
    env = {k: v for k, v in os.environ.items() if k != app_mode.ENV_ADAPTER}
    env.update(extra_env or {})
    env["PYTHONIOENCODING"] = "utf-8"
    code = PROBE.replace("ARGS", json.dumps(args)).replace("ROOT", repr(_ROOT))
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8",
                          errors="replace", env=env, cwd=_ROOT, timeout=180)
    line = next((l for l in proc.stdout.splitlines() if l.startswith("PROBE ")), None)
    if line is None:
        raise AssertionError(f"probe failed (exit {proc.returncode}):\n{proc.stdout[-2000:]}\n{proc.stderr[-3000:]}")
    return json.loads(line[6:])


class TestMainImportsByMode(unittest.TestCase):
    def test_webview2_mode_never_imports_eel_or_gevent(self):
        result = probe(["--mode=webview2"])
        self.assertEqual((result["mode"], result["adapter"]), ("webview2", "webview2"))
        self.assertFalse(result["eel_before_bootstrap"])
        self.assertFalse(result["eel_after_bootstrap"])
        self.assertFalse(result["gevent"])
        self.assertGreater(result["services"], 20)

    def test_webview2_mode_from_the_environment(self):
        result = probe([], {app_mode.ENV_ADAPTER: "webview2"})
        self.assertEqual(result["adapter"], "webview2")
        self.assertFalse(result["eel_after_bootstrap"])

    def test_default_mode_is_webview2_and_never_imports_eel(self):
        result = probe([])
        self.assertEqual((result["mode"], result["adapter"]), ("webview2", "webview2"))
        self.assertFalse(result["eel_after_bootstrap"])
        self.assertFalse(result["gevent"])

    def test_eel_mode_is_removed(self):
        """Task 19: --mode=eel 은 이유를 알려 주며 바로 실패한다(eel 을 임포트하지 않는다)."""
        code = ("import sys; sys.argv=['main.py','--mode=eel']; sys.path.insert(0, %r)\n"
                "try:\n    import main\nexcept Exception as e:\n    print('PROBE', type(e).__name__, 'eel' in sys.modules)\n") % _ROOT
        env = {k: v for k, v in os.environ.items() if k != app_mode.ENV_ADAPTER}
        env["PYTHONIOENCODING"] = "utf-8"
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8",
                              errors="replace", env=env, cwd=_ROOT, timeout=120)
        self.assertIn("PROBE ModeError False", proc.stdout, proc.stderr[-2000:])

    def test_importing_main_has_no_module_loading_side_effects(self):
        """모드 선택 전에 서비스가 임포트되면 어댑터가 잘못 정해진다. main 임포트만으로는 모듈을 로드하지 않아야 한다."""
        code = ("import sys; sys.argv=['main.py','--mode=webview2']; sys.path.insert(0, %r); import main; "
                "print('PROBE', main.module_registry is None, any(m.startswith('services.') for m in sys.modules))") % _ROOT
        env = {k: v for k, v in os.environ.items() if k != app_mode.ENV_ADAPTER}
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8",
                              errors="replace", env=env, cwd=_ROOT, timeout=120)
        self.assertIn("PROBE True False", proc.stdout, proc.stderr[-2000:])


if __name__ == "__main__":
    unittest.main()
