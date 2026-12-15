"""
tests/test_module_settings.py
기능 모듈 켜기/끄기 설정: plan_overrides(검증과 의존성 연쇄), pending_restart, save_module_settings RPC.
RPC 검증은 설정 파일을 쓰므로 별도 프로세스(각자 임시 APP_DIR)에서 실행한다.
"""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "scripts"))
import env_isolation  # core/services 임포트보다 먼저 호출: 실제 data/app.db 보호
env_isolation.bootstrap()

import json
import subprocess
import sys
import unittest

ROOT_DIR = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
SCRIPTS_DIR = _os.path.join(ROOT_DIR, "scripts")
sys.path.insert(0, ROOT_DIR)

from core import modules as M  # noqa: E402


def spec(module_id, **kw):
    data = {"id": module_id, "label": module_id}
    data.update(kw)
    parsed, errors = M.parse_manifest(data, module_id)
    assert not errors, errors
    return parsed


def sample_specs():
    return {s.id: s for s in (
        spec("database", core=True, order=1),
        spec("emails", order=10),
        spec("ai_search", order=20, depends=["emails"]),
        spec("reports", order=30, depends=["ai_search"]),   # 2단계 의존
        spec("notes", order=40),
        spec("opt_in", order=50, default_enabled=False),
    )}


class TestPlanOverrides(unittest.TestCase):
    def plan(self, current, requested):
        return M.plan_overrides(sample_specs(), current, requested)

    def test_no_change_keeps_defaults_and_stores_nothing(self):
        result = self.plan({}, {})
        self.assertEqual(result["overrides"], {})
        self.assertEqual((result["auto_enabled"], result["auto_disabled"]), ([], []))

    def test_disabling_stores_only_non_default_values(self):
        self.assertEqual(self.plan({}, {"notes": False})["overrides"], {"notes": False})

    def test_reenabling_removes_the_entry(self):
        self.assertEqual(self.plan({"notes": False}, {"notes": True})["overrides"], {})

    def test_enabling_a_default_off_module_is_stored(self):
        self.assertEqual(self.plan({}, {"opt_in": True})["overrides"], {"opt_in": True})

    def test_disabling_cascades_to_all_transitive_dependents(self):
        result = self.plan({}, {"emails": False})
        self.assertEqual(result["overrides"], {"emails": False, "ai_search": False, "reports": False})
        self.assertEqual(result["auto_disabled"], ["ai_search", "reports"])

    def test_enabling_pulls_in_all_transitive_requirements(self):
        current = {"emails": False, "ai_search": False, "reports": False}
        result = self.plan(current, {"reports": True})
        self.assertEqual(result["overrides"], {})
        self.assertEqual(result["auto_enabled"], ["ai_search", "emails"])

    def test_partial_enable_keeps_the_rest_disabled(self):
        current = {"emails": False, "ai_search": False, "reports": False}
        result = self.plan(current, {"emails": True})
        self.assertEqual(result["overrides"], {"ai_search": False, "reports": False})

    def test_conflicting_request_is_rejected(self):
        with self.assertRaises(M.ModuleSettingsError) as ctx:
            self.plan({}, {"ai_search": True, "emails": False})
        self.assertIn("emails", str(ctx.exception))

    def test_core_module_cannot_be_disabled(self):
        with self.assertRaises(M.ModuleSettingsError):
            self.plan({}, {"database": False})
        self.assertEqual(self.plan({}, {"database": True})["overrides"], {})  # 켜는 요청은 무해

    def test_unknown_id_and_non_bool_are_rejected(self):
        with self.assertRaises(M.ModuleSettingsError):
            self.plan({}, {"ghost": False})
        with self.assertRaises(M.ModuleSettingsError):
            self.plan({}, {"notes": "no"})
        with self.assertRaises(M.ModuleSettingsError):
            self.plan({}, {"notes": 0})
        with self.assertRaises(M.ModuleSettingsError):
            self.plan({}, ["notes"])

    def test_unknown_existing_keys_are_preserved(self):
        result = self.plan({"removed_module": False}, {"notes": False})
        self.assertEqual(result["overrides"], {"removed_module": False, "notes": False})

    def test_malformed_current_values_fall_back_to_defaults(self):
        self.assertEqual(self.plan({"notes": "off"}, {"emails": False})["overrides"],
                         {"emails": False, "ai_search": False, "reports": False})

    def test_desired_state_is_reported_for_every_module(self):
        desired = self.plan({}, {"emails": False})["desired"]
        self.assertEqual(desired["emails"], False)
        self.assertEqual(desired["database"], True)
        self.assertEqual(desired["opt_in"], False)


class TestPendingRestart(unittest.TestCase):
    def registry(self, overrides):
        specs = sample_specs()
        return M.ModuleRegistry(specs, M.resolve(specs, overrides), {})

    def test_no_pending_change_when_settings_match_the_loaded_state(self):
        registry = self.registry({"notes": False})
        self.assertEqual(registry.pending_restart({"notes": False})["required"], False)

    def test_reports_modules_that_will_change_on_restart(self):
        registry = self.registry({})
        result = registry.pending_restart({"emails": False, "ai_search": False, "reports": False, "opt_in": True})
        self.assertTrue(result["required"])
        self.assertEqual(result["will_disable"], ["emails", "ai_search", "reports"])
        self.assertEqual(result["will_enable"], ["opt_in"])
        self.assertIn("notes", result["enabled_after"])
        self.assertNotIn("emails", result["enabled_after"])


class TestSaveModuleSettingsRpc(unittest.TestCase):
    def _run(self, probe, initial_modules=None):
        code = f"""
import sys; sys.path.insert(0, {ROOT_DIR!r}); sys.path.insert(0, {SCRIPTS_DIR!r})
import env_isolation, json, os
env_isolation.bootstrap()
import core.paths as p
if {initial_modules!r} is not None:
    with open(p.APP_SETTINGS_PATH, "w", encoding="utf-8") as f:
        json.dump({{"modules": {initial_modules!r}, "console_height": 321}}, f)
import core.modules as M
registry = M.load_modules()
import services.system_service as system
def settings_file():
    with open(p.APP_SETTINGS_PATH, encoding="utf-8") as f:
        return json.load(f)
{probe}
"""
        env = dict(_os.environ)
        env.pop("UTILTOOLS_APP_DIR", None)
        env.pop("UTILTOOLS_TEST_MODE", None)
        env["PYTHONIOENCODING"] = "utf-8"
        proc = subprocess.run([sys.executable, "-c", code], cwd=ROOT_DIR, env=env, capture_output=True,
                              text=True, encoding="utf-8", timeout=180)
        self.assertEqual(proc.returncode, 0, proc.stderr[-2000:])
        return json.loads(proc.stdout.strip().splitlines()[-1])

    def test_get_modules_reports_no_pending_restart_initially(self):
        info = self._run("r = system.get_modules(); print(json.dumps({'status': r['status'], 'pending': r['pending_restart'], 'count': len(r['data'])}))")
        self.assertEqual(info["status"], "success")
        self.assertFalse(info["pending"]["required"])
        self.assertEqual(info["count"], 22)

    def test_save_writes_overrides_merges_with_other_settings_and_marks_restart_required(self):
        info = self._run("""
r = system.save_module_settings({'whisper': False})
state = {m['id']: m['state'] for m in r['data']}
print(json.dumps({'status': r['status'], 'pending': r['pending_restart'], 'file': settings_file(), 'whisper_state_now': state['whisper'],
                  'after': system.get_modules()['pending_restart']}))
""", initial_modules={})
        self.assertEqual(info["status"], "success")
        self.assertEqual(info["file"]["modules"], {"whisper": False})
        self.assertEqual(info["file"]["console_height"], 321, "다른 설정은 유지된다")
        self.assertEqual(info["pending"]["will_disable"], ["whisper"])
        self.assertTrue(info["after"]["required"])
        self.assertEqual(info["whisper_state_now"], "enabled", "재시작 전에는 현재 로드 상태가 바뀌지 않는다")

    def test_cascade_is_reported_and_persisted(self):
        info = self._run("""
r = system.save_module_settings({'emails': False})
print(json.dumps({'auto_disabled': r['auto_disabled'], 'file': settings_file()['modules'], 'will_disable': r['pending_restart']['will_disable']}))
""")
        self.assertEqual(info["auto_disabled"], ["ai_search"])
        self.assertEqual(info["file"], {"emails": False, "ai_search": False})
        self.assertEqual(info["will_disable"], ["emails", "ai_search"])

    def test_enabling_pulls_in_requirements_from_saved_settings(self):
        info = self._run("""
r = system.save_module_settings({'ai_search': True})
print(json.dumps({'auto_enabled': r['auto_enabled'], 'file': settings_file()['modules']}))
""", initial_modules={"emails": False, "ai_search": False})
        self.assertEqual(info["auto_enabled"], ["emails"])
        self.assertEqual(info["file"], {})

    def test_invalid_requests_are_rejected_without_touching_the_file(self):
        info = self._run("""
before = settings_file() if os.path.exists(p.APP_SETTINGS_PATH) else None
results = [system.save_module_settings(c) for c in ({'database': False}, {'ghost': True}, {'notes': 'x'}, {'ai_search': True, 'emails': False})]
after = settings_file() if os.path.exists(p.APP_SETTINGS_PATH) else None
print(json.dumps({'codes': [r.get('code') for r in results], 'status': [r['status'] for r in results],
                  'unchanged': before == after, 'messages': [r['message'] for r in results]}))
""", initial_modules={"notes": False})
        self.assertEqual(info["status"], ["error"] * 4)
        self.assertEqual(info["codes"], ["invalid_module_settings"] * 4)
        self.assertTrue(info["unchanged"])
        self.assertTrue(all(info["messages"]))

if __name__ == "__main__":
    unittest.main()
