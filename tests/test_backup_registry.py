"""
tests/test_backup_registry.py
백업 대상 레지스트리(DATA_REGISTRY)가 활성 모듈의 매니페스트에서 만들어지는지 검증한다.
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

# 매니페스트 도입 전 backup_service.DATA_REGISTRY 에 하드코딩되어 있던 값(키 순서 포함). 회귀 기준이다.
LEGACY_DATA_REGISTRY = {
    "shortcuts": {"label": "폴더 바로가기", "icon": "📁", "type": "sqlite", "table": "shortcuts"},
    "quick_launch": {"label": "빠른 실행", "icon": "⚡", "type": "sqlite", "table": "quick_launch"},
    "generators": {"label": "데이터 생성기", "icon": "🔢", "type": "sqlite", "table": "generators"},
    "notes": {"label": "빠른 메모", "icon": "📝", "type": "sqlite", "table": "notes"},
    "diagrams": {"label": "Mermaid 다이어그램", "icon": "📊", "type": "sqlite", "table": "diagrams"},
    "emails": {"label": "이메일 아카이브", "icon": "📧", "type": "sqlite", "table": "emails"},
    "mock_templates": {"label": "모의 데이터 양식", "icon": "🎲", "type": "sqlite", "table": "mock_templates"},
    "calendar": {"label": "달력 & 일정 구독", "icon": "📅", "type": "json", "filename": "calendar_config.json"},
    "settings": {"label": "앱 설정 & UI 레이아웃", "icon": "⚙️", "type": "json", "filename": "app_settings.json"},
    "redmine_config": {"label": "Redmine 연동 설정", "icon": "🦊", "type": "sqlite", "table": "redmine_config"},
}


def _strip_module(registry):
    return {key: {k: v for k, v in meta.items() if k != "module"} for key, meta in registry.items()}


class TestDefaultRegistryMatchesLegacy(unittest.TestCase):
    def test_registry_equals_the_previous_hardcoded_one_including_order(self):
        import services.backup_service as backup
        registry = backup._data_registry()
        self.assertEqual(list(registry), list(LEGACY_DATA_REGISTRY))
        self.assertEqual(_strip_module(registry), LEGACY_DATA_REGISTRY)

    def test_each_entry_records_its_owning_module(self):
        import services.backup_service as backup
        modules = {key: meta["module"] for key, meta in backup._data_registry().items()}
        self.assertEqual(modules["notes"], "notes")
        self.assertEqual(modules["shortcuts"], "launch")
        self.assertEqual(modules["mock_templates"], "generator")
        self.assertEqual(modules["settings"], "settings")
        self.assertEqual(modules["redmine_config"], "redmine")

    def test_legacy_attribute_access_still_works(self):
        import services.backup_service as backup
        self.assertEqual(_strip_module(backup.DATA_REGISTRY), LEGACY_DATA_REGISTRY)
        with self.assertRaises(AttributeError):
            backup.NOT_A_THING

    def test_rpc_lists_the_same_keys_in_the_same_order(self):
        import services.backup_service as backup
        result = backup.get_registered_backup_modules()
        self.assertEqual(result["status"], "success")
        self.assertEqual([m["key"] for m in result["data"]], list(LEGACY_DATA_REGISTRY))

    def test_every_sqlite_backup_table_exists_in_the_schema(self):
        import services.backup_service as backup
        import services.db_service as db
        conn = db.get_db_connection()
        try:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        finally:
            conn.close()
        for key, meta in backup._data_registry().items():
            if meta["type"] == "sqlite":
                self.assertIn(meta["table"], tables, f"{key}: 테이블 {meta['table']} 가 스키마에 없다")

    def test_export_includes_every_default_key(self):
        import services.backup_service as backup
        payload = backup.export_toolkit_data()["payload"]
        self.assertTrue(set(payload["data"]) <= set(LEGACY_DATA_REGISTRY))
        self.assertIn("notes", payload["data"])


class TestDisabledModulesAreExcluded(unittest.TestCase):
    def _run(self, modules_setting, probe):
        code = f"""
import sys; sys.path.insert(0, {ROOT_DIR!r}); sys.path.insert(0, {SCRIPTS_DIR!r})
import env_isolation, json, os
env_isolation.bootstrap()
import core.paths as p
with open(p.APP_SETTINGS_PATH, "w", encoding="utf-8") as f:
    json.dump({{"modules": {modules_setting!r}}}, f)
import core.modules as M
registry = M.load_modules()
import services.backup_service as backup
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

    def test_disabling_modules_removes_their_backup_keys(self):
        info = self._run({"notes": False, "launch": False, "emails": False}, """
reg = backup._data_registry()
listed = [m["key"] for m in backup.get_registered_backup_modules()["data"]]
exported = sorted(backup.export_toolkit_data()["payload"]["data"])
print(json.dumps({"registry": list(reg), "listed": listed, "exported": exported}))
""")
        for removed in ("notes", "shortcuts", "quick_launch", "emails"):
            self.assertNotIn(removed, info["registry"])
            self.assertNotIn(removed, info["listed"])
            self.assertNotIn(removed, info["exported"])
        self.assertIn("settings", info["registry"])
        self.assertIn("diagrams", info["registry"])

    def test_restore_skips_keys_of_disabled_modules_and_keeps_their_data(self):
        info = self._run({"notes": False}, """
import services.db_service as db
conn = db.get_db_connection()
before = conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0]
conn.close()
restored, errors = backup._execute_restore_payload(
    {"notes": [{"id": "n-from-backup", "title": "t", "content": "c"}], "diagrams": []}, None, "replace")
conn = db.get_db_connection()
after = conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0]
has_row = conn.execute("SELECT COUNT(*) FROM notes WHERE id = 'n-from-backup'").fetchone()[0]
conn.close()
print(json.dumps({"restored": restored, "errors": errors, "before": before, "after": after, "has_row": has_row}))
""")
        self.assertNotIn("notes", info["restored"])
        self.assertIn("diagrams", info["restored"])
        self.assertEqual(info["before"], info["after"], "비활성 모듈의 데이터는 복원으로 변경되지 않는다")
        self.assertEqual(info["has_row"], 0)

    def test_backup_file_summary_flags_keys_not_in_registry(self):
        info = self._run({"notes": False}, """
import tempfile
path = os.path.join(tempfile.gettempdir(), "backup-summary-test.json")
with open(path, "w", encoding="utf-8") as f:
    json.dump({"data": {"notes": [{"id": "x"}], "diagrams": []}}, f)
try:
    from core import dialogs
    class Pick(dialogs.DialogBackend):
        def open_file(self, *a): return path
    dialogs.set_backend(Pick())
    result = backup.pick_backup_file_and_get_summary()
finally:
    os.remove(path)
print(json.dumps({m["key"]: m["exists_in_registry"] for m in result["modules"]}))
""")
        self.assertEqual(info, {"notes": False, "diagrams": True})


if __name__ == "__main__":
    unittest.main()
