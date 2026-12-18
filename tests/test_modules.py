"""
tests/test_modules.py
core.modules 매니페스트 로더 검증.

- 단위 테스트: 임시 매니페스트와 가짜 서비스 모듈로 정렬/순환/연쇄 비활성/실패 격리/스텁을 검증
- 저장소 매니페스트 검증: modules/*/manifest.json 의 정합성
- 통합 테스트: 별도 프로세스에서 실제 서비스를 설정에 따라 로드하고 비활성 모듈의 패키지가 로드되지 않는지 확인
"""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "scripts"))
import env_isolation  # core/services 임포트보다 먼저 호출: 실제 data/app.db 보호
env_isolation.bootstrap()

import glob
import json
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
import uuid

ROOT_DIR = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
SCRIPTS_DIR = _os.path.join(ROOT_DIR, "scripts")
sys.path.insert(0, ROOT_DIR)

from core import modules as M  # noqa: E402
from core import rpc  # noqa: E402


def spec(module_id, **kw):
    data = {"id": module_id, "label": module_id.title(), "group": "main"}
    data.update(kw)
    parsed, errors = M.parse_manifest(data, module_id)
    assert not errors, errors
    return parsed


class TestParseManifest(unittest.TestCase):
    def test_minimal_manifest_gets_defaults(self):
        parsed, errors = M.parse_manifest({"id": "x", "label": "X"}, "x")
        self.assertEqual(errors, [])
        self.assertEqual((parsed.core, parsed.default_enabled, parsed.order, parsed.depends, parsed.services),
                         (False, True, 100, (), ()))

    def test_errors_are_reported_together(self):
        _, errors = M.parse_manifest({"id": "other", "group": "sidebar", "depends": "a", "order": "1",
                                      "backend": {"services": [1]}}, "x")
        joined = "\n".join(errors)
        for needle in ("디렉토리 이름", "label", "group", "depends", "order", "backend.services"):
            self.assertIn(needle, joined)

    def test_self_dependency_is_rejected(self):
        _, errors = M.parse_manifest({"id": "x", "label": "X", "depends": ["x"]}, "x")
        self.assertTrue(any("자기 자신" in e for e in errors))

    def test_top_level_must_be_object(self):
        parsed, errors = M.parse_manifest([], "x")
        self.assertIsNone(parsed)
        self.assertTrue(errors)


class TestBackupEntries(unittest.TestCase):
    def test_valid_entries_are_kept(self):
        parsed, errors = M.parse_manifest({
            "id": "x", "label": "X",
            "backup": [{"key": "a", "label": "A", "type": "sqlite", "table": "t", "order": 5},
                       {"key": "b", "label": "B", "type": "json", "filename": "b.json"}],
        }, "x")
        self.assertEqual(errors, [])
        self.assertEqual([b["key"] for b in parsed.backup], ["a", "b"])

    def test_invalid_entries_are_reported(self):
        _, errors = M.parse_manifest({"id": "x", "label": "X", "backup": [
            {"label": "no key", "type": "sqlite", "table": "t"},
            {"key": "k", "label": "L", "type": "csv"},
            {"key": "s", "label": "L", "type": "sqlite"},
            {"key": "j", "label": "L", "type": "json"},
            {"key": "o", "label": "L", "type": "json", "filename": "f", "order": "1"},
            "text",
        ]}, "x")
        joined = "\n".join(errors)
        for needle in ("backup[0].key", "backup[1].type", "backup[2].table", "backup[3].filename", "backup[4].order", "backup[5]"):
            self.assertIn(needle, joined)

    def test_backup_must_be_a_list(self):
        _, errors = M.parse_manifest({"id": "x", "label": "X", "backup": {"key": "a"}}, "x")
        self.assertTrue(any("'backup'" in e for e in errors))


class TestSortAndResolve(unittest.TestCase):
    def test_dependencies_come_first_and_core_before_features(self):
        specs = {s.id: s for s in (
            spec("feature_b", depends=["feature_a"], order=10),
            spec("feature_a", order=50),
            spec("core_x", core=True, order=90),
        )}
        self.assertEqual(M.sort_modules(specs), ["core_x", "feature_a", "feature_b"])

    def test_order_then_id_is_deterministic(self):
        specs = {s.id: s for s in (spec("b", order=1), spec("a", order=1), spec("c", order=0))}
        self.assertEqual(M.sort_modules(specs), ["c", "a", "b"])

    def test_cycle_is_rejected(self):
        specs = {s.id: s for s in (spec("a", depends=["b"]), spec("b", depends=["c"]), spec("c", depends=["a"]))}
        with self.assertRaises(M.ModuleConfigError) as ctx:
            M.sort_modules(specs)
        self.assertIn("순환", str(ctx.exception))

    def test_unknown_dependency_is_rejected(self):
        with self.assertRaises(M.ModuleConfigError):
            M.sort_modules({"a": spec("a", depends=["ghost"])})

    def test_default_is_all_enabled(self):
        specs = {s.id: s for s in (spec("a"), spec("b"))}
        result = M.resolve(specs, {})
        self.assertEqual(result.enabled, ["a", "b"])
        self.assertEqual(result.disabled, {})

    def test_override_disables_and_cascades_to_dependents(self):
        specs = {s.id: s for s in (spec("emails"), spec("ai_search", depends=["emails"]), spec("other"))}
        result = M.resolve(specs, {"emails": False})
        self.assertEqual(result.enabled, ["other"])
        self.assertIn("ai_search", result.disabled)
        self.assertIn("emails", result.disabled["ai_search"])

    def test_core_module_cannot_be_disabled(self):
        specs = {s.id: s for s in (spec("db", core=True), spec("feat"))}
        result = M.resolve(specs, {"db": False})
        self.assertIn("db", result.enabled)
        self.assertTrue(any("비활성화할 수 없습니다" in w for w in result.warnings))

    def test_default_enabled_false_and_unknown_ids(self):
        specs = {s.id: s for s in (spec("a", default_enabled=False), spec("b"))}
        result = M.resolve(specs, {"ghost": True})
        self.assertEqual(result.enabled, ["b"])
        self.assertTrue(any("ghost" in w for w in result.warnings))
        self.assertEqual(M.resolve(specs, {"a": True}).enabled, ["a", "b"])

    def test_optional_dependency_does_not_force_order_or_enablement(self):
        specs = {s.id: s for s in (spec("emails", optional_depends=["ai_search"], order=1), spec("ai_search", order=2))}
        self.assertEqual(M.sort_modules(specs), ["emails", "ai_search"])
        self.assertEqual(M.resolve(specs, {"ai_search": False}).enabled, ["emails"])


class FakeAdapter(rpc.RpcAdapter):
    name = "fake"

    def __init__(self):
        self.exposed = {}

    def init(self, web_dir): pass
    def expose(self, name, func): self.exposed[name] = func
    def emit(self, name, args): return False
    def sleep(self, seconds): pass
    def http_route(self, path, methods, options): return lambda f: f
    def start(self, page, **options): pass
    def show(self, page): pass


class TempWorld:
    """임시 modules 디렉토리와 가짜 서비스 패키지를 만든다."""

    def __init__(self):
        self.root = tempfile.mkdtemp(prefix="modules-test-")
        self.modules_dir = _os.path.join(self.root, "modules")
        self.pkg = "fakesvc_" + uuid.uuid4().hex[:8]
        self.pkg_dir = _os.path.join(self.root, self.pkg)
        _os.makedirs(self.modules_dir)
        _os.makedirs(self.pkg_dir)
        open(_os.path.join(self.pkg_dir, "__init__.py"), "w").close()
        sys.path.insert(0, self.root)
        self.created = []

    def service(self, name, body):
        with open(_os.path.join(self.pkg_dir, name + ".py"), "w", encoding="utf-8") as f:
            f.write(textwrap.dedent(body))
        return f"{self.pkg}.{name}"

    def manifest(self, module_id, services=(), **kw):
        data = {"id": module_id, "label": module_id, "backend": {"services": list(services)}}
        data.update(kw)
        d = _os.path.join(self.modules_dir, module_id)
        _os.makedirs(d, exist_ok=True)
        with open(_os.path.join(d, "manifest.json"), "w", encoding="utf-8") as f:
            json.dump(data, f)

    def cleanup(self):
        sys.path.remove(self.root)
        for name in [n for n in sys.modules if n == self.pkg or n.startswith(self.pkg + ".")]:
            del sys.modules[name]
        shutil.rmtree(self.root, ignore_errors=True)


class LoaderTestCase(unittest.TestCase):
    def setUp(self):
        self._saved = (dict(rpc._exposed), list(rpc._http_routes), rpc._adapter)
        self.adapter = FakeAdapter()
        rpc._reset_state_for_tests(self.adapter)
        self.world = TempWorld()
        self.addCleanup(self._restore)

    def _restore(self):
        self.world.cleanup()
        exposed, routes, adapter = self._saved
        rpc._reset_state_for_tests(adapter)
        rpc._exposed.update(exposed)
        rpc._http_routes.extend(routes)

    def basic_world(self):
        w = self.world
        db = w.service("db_svc", "from core import rpc\n@rpc.expose\ndef db_ping():\n    return 'db'\n")
        feat = w.service("feat_svc", "from core import rpc\n@rpc.expose\ndef feat_call():\n    return 'feat'\n"
                                     "@rpc.expose('feat_alias')\ndef feat_other():\n    return 'x'\n")
        w.manifest("database", [db], core=True, order=1)
        w.manifest("feature", [feat], order=10, depends=["database"])
        return db, feat


class TestLoading(LoaderTestCase):
    def test_enabled_modules_are_imported_in_dependency_order(self):
        db, feat = self.basic_world()
        registry = M.build_registry(self.world.modules_dir, overrides={}).load()
        self.assertEqual(registry.loaded_services, [db, feat])
        self.assertEqual(registry.module_of_service(feat), "feature")
        self.assertIsNotNone(registry.service(feat))
        self.assertIn("feat_call", rpc.exposed_functions())

    def test_disabled_module_is_not_imported_and_gets_stubs(self):
        db, feat = self.basic_world()
        registry = M.build_registry(self.world.modules_dir, overrides={"feature": False}).load()
        self.assertNotIn(feat, sys.modules)
        self.assertEqual(registry.loaded_services, [db])
        self.assertIsNone(registry.service(feat))
        for name in ("feat_call", "feat_alias"):
            self.assertIn(name, rpc.exposed_functions(), f"{name} 스텁이 등록되어야 한다")
        result = self.adapter.exposed["feat_call"]("arg", k=1)
        self.assertEqual((result["code"], result["module"], result["success"]), ("module_disabled", "feature", False))
        self.assertEqual(result["status"], "error")

    def test_import_failure_in_feature_module_is_isolated(self):
        w = self.world
        db = w.service("db_svc", "from core import rpc\n@rpc.expose\ndef db_ping():\n    pass\n")
        bad = w.service("bad_svc", "from core import rpc\n@rpc.expose\ndef bad_call():\n    pass\nimport missing_package_xyz\n")
        dep = w.service("dep_svc", "from core import rpc\n@rpc.expose\ndef dep_call():\n    pass\n")
        w.manifest("database", [db], core=True, order=1)
        w.manifest("broken", [bad], order=10)
        w.manifest("dependent", [dep], order=20, depends=["broken"])
        registry = M.build_registry(w.modules_dir, overrides={}).load()
        self.assertIn("broken", registry.failed)
        self.assertIn("ModuleNotFoundError", registry.failed["broken"])
        self.assertIn("dependent", registry.failed)
        self.assertEqual(registry.loaded_services, [db])
        self.assertFalse(registry.is_enabled("broken"))
        self.assertIn("dep_call", rpc.exposed_functions())  # 의존 모듈 실패로 로드되지 않은 모듈도 스텁 제공
        self.assertEqual(self.adapter.exposed["dep_call"]()["code"], "module_disabled")

    def test_core_import_failure_is_fatal(self):
        w = self.world
        bad = w.service("bad_core", "import missing_package_xyz\n")
        w.manifest("database", [bad], core=True)
        with self.assertRaises(M.ModuleConfigError):
            M.build_registry(w.modules_dir, overrides={}).load()

    def test_broken_core_manifest_is_fatal_but_broken_feature_manifest_is_skipped(self):
        w = self.world
        w.manifest("database", [], core=True)
        d = _os.path.join(w.modules_dir, "weird")
        _os.makedirs(d)
        with open(_os.path.join(d, "manifest.json"), "w") as f:
            f.write("{not json")
        registry = M.build_registry(w.modules_dir, overrides={})
        self.assertIn("weird", registry.invalid)
        self.assertNotIn("weird", registry.specs)

        d2 = _os.path.join(w.modules_dir, "corebroken")
        _os.makedirs(d2)
        with open(_os.path.join(d2, "manifest.json"), "w") as f:
            json.dump({"id": "corebroken", "core": True}, f)  # label 누락
        with self.assertRaises(M.ModuleConfigError):
            M.build_registry(w.modules_dir, overrides={})

    def test_module_depending_on_invalid_module_is_pruned(self):
        w = self.world
        w.manifest("database", [], core=True)
        d = _os.path.join(w.modules_dir, "weird")
        _os.makedirs(d)
        with open(_os.path.join(d, "manifest.json"), "w") as f:
            f.write("{bad")
        w.manifest("needs_weird", [], depends=["weird"])
        registry = M.build_registry(w.modules_dir, overrides={})
        self.assertNotIn("needs_weird", registry.specs)
        self.assertIn("needs_weird", registry.invalid)

    def test_backup_registry_uses_only_enabled_modules_sorted_by_entry_order(self):
        w = self.world
        w.manifest("database", [], core=True, order=1)
        w.manifest("alpha", [], order=10, backup=[
            {"key": "late", "label": "L", "type": "sqlite", "table": "late", "order": 90},
            {"key": "dup", "label": "from alpha", "type": "sqlite", "table": "a", "order": 50}])
        w.manifest("beta", [], order=20, backup=[
            {"key": "early", "label": "E", "type": "json", "filename": "e.json", "order": 10},
            {"key": "dup", "label": "from beta", "type": "sqlite", "table": "b", "order": 50}])
        w.manifest("gamma", [], order=30, backup=[{"key": "gone", "label": "G", "type": "sqlite", "table": "g"}])
        registry = M.build_registry(w.modules_dir, overrides={"gamma": False}).load()
        backup = registry.backup_registry()
        self.assertEqual(list(backup), ["early", "dup", "late"])
        self.assertEqual(backup["dup"]["label"], "from alpha")  # 중복 key 는 먼저 온 모듈 우선
        self.assertEqual(backup["early"]["module"], "beta")
        self.assertEqual(backup["early"]["filename"], "e.json")
        self.assertNotIn("order", backup["early"])
        self.assertNotIn("gone", backup)

    def test_failed_module_is_excluded_from_backup_registry(self):
        w = self.world
        bad = w.service("bad_svc", "import missing_package_xyz\n")
        w.manifest("database", [], core=True, order=1)
        w.manifest("broken", [bad], order=10, backup=[{"key": "k", "label": "K", "type": "sqlite", "table": "k"}])
        registry = M.build_registry(w.modules_dir, overrides={}).load()
        self.assertEqual(registry.backup_registry(), {})

    def test_describe_reports_state_for_the_settings_ui(self):
        self.basic_world()
        registry = M.build_registry(self.world.modules_dir, overrides={"feature": False}).load()
        info = {m["id"]: m for m in registry.describe()}
        self.assertEqual(info["database"]["state"], "enabled")
        self.assertEqual(info["feature"]["state"], "disabled")
        self.assertFalse(info["feature"]["enabled"])
        self.assertEqual(info["database"]["dependents"], ["feature"])

    def test_load_modules_is_cached_per_process(self):
        self.basic_world()
        M._reset_for_tests()
        try:
            first = M.load_modules(self.world.modules_dir, overrides={})
            self.assertIs(M.load_modules(self.world.modules_dir, overrides={}), first)
            self.assertIs(M.get_registry(), first)
        finally:
            M._reset_for_tests()


class TestSettingsOverrides(unittest.TestCase):
    def test_reads_modules_map(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _os.path.join(tmp, "s.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"console_height": 1, "modules": {"whisper": False}}, f)
            self.assertEqual(M.read_enabled_overrides(path), {"whisper": False})

    def test_missing_invalid_or_malformed_settings_give_empty_map(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(M.read_enabled_overrides(_os.path.join(tmp, "none.json")), {})
            bad = _os.path.join(tmp, "bad.json")
            with open(bad, "w") as f:
                f.write("{oops")
            self.assertEqual(M.read_enabled_overrides(bad), {})
            wrong = _os.path.join(tmp, "wrong.json")
            with open(wrong, "w") as f:
                json.dump({"modules": ["x"]}, f)
            self.assertEqual(M.read_enabled_overrides(wrong), {})


class TestRepositoryManifests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.specs, cls.invalid = M.discover(M.MODULES_DIR)

    def test_all_manifests_are_valid(self):
        self.assertEqual(self.invalid, {})
        self.assertEqual(len(self.specs), len(glob.glob(_os.path.join(M.MODULES_DIR, "*", "manifest.json"))))

    def test_dependencies_resolve_without_cycles_and_database_loads_first(self):
        order = M.sort_modules(self.specs)
        self.assertEqual(order[0], "database")
        self.assertEqual(set(order[:5]), {"database", "settings", "dialogs", "system", "backup"})

    def test_every_service_belongs_to_exactly_one_module(self):
        owners = {}
        for spec_ in self.specs.values():
            for service in spec_.services:
                owners.setdefault(service, []).append(spec_.id)
        on_disk = {"services." + _os.path.basename(p)[:-3] for p in glob.glob(_os.path.join(ROOT_DIR, "services", "*_service.py"))}
        self.assertEqual(set(owners), on_disk)
        self.assertEqual({k: v for k, v in owners.items() if len(v) > 1}, {})

    def test_declared_frontend_scripts_exist(self):
        for spec_ in self.specs.values():
            for script in spec_.frontend.get("scripts", []):
                self.assertTrue(_os.path.isfile(_os.path.join(ROOT_DIR, "web", "js", script)), f"{spec_.id}: {script}")

    def test_declared_events_match_the_rpc_contract_snapshot(self):
        with open(_os.path.join(ROOT_DIR, "tests", "rpc_contract_snapshot.json"), encoding="utf-8") as f:
            handlers = set(json.load(f)["contract"]["js_handlers"])
        declared = {e for s in self.specs.values() for e in s.frontend.get("events", [])}
        self.assertEqual(declared, handlers - {"on_backend_log"})  # on_backend_log 는 셸(console.js)이 처리

    def test_backup_keys_are_unique_across_modules(self):
        keys = [b["key"] for s in self.specs.values() for b in s.backup]
        self.assertEqual(len(keys), len(set(keys)))

    def test_core_modules_are_the_expected_set(self):
        core = {m for m, s in self.specs.items() if s.core}
        self.assertEqual(core, {"database", "settings", "dialogs", "system", "backup"})

    def test_tab_panels_exist_in_index_html_or_in_the_declared_fragment(self):
        with open(_os.path.join(ROOT_DIR, "web", "index.html"), encoding="utf-8") as f:
            html = f.read()
        for spec_ in self.specs.values():
            tab = spec_.frontend.get("tab")
            if not tab:
                continue
            panel = spec_.frontend.get("panel")
            if panel:
                self.assertNotIn(f'id="tab-{tab}"', html, f"{spec_.id}: 지연 로드 모듈의 패널이 index.html 에도 남아 있다")
                path = _os.path.join(ROOT_DIR, "web", *panel.split("/"))
                self.assertTrue(_os.path.isfile(path), f"{spec_.id}: 패널 조각 {panel} 이 없다")
                with open(path, encoding="utf-8") as f:
                    self.assertIn(f'id="tab-{tab}"', f.read(), f"{spec_.id}: 조각에 tab-{tab} 패널이 없다")
            else:
                self.assertIn(f'id="tab-{tab}"', html, f"{spec_.id}: tab-{tab} 패널이 index.html 에 없다")

    def test_scripts_of_lazy_modules_are_not_statically_loaded(self):
        with open(_os.path.join(ROOT_DIR, "web", "index.html"), encoding="utf-8") as f:
            html = f.read()
        for spec_ in self.specs.values():
            if spec_.frontend.get("panel"):
                for script in spec_.frontend.get("scripts", []):
                    self.assertNotIn(f'src="js/{script}"', html, f"{spec_.id}: {script} 가 정적으로도 로드된다")

    def test_modal_fragments_exist_and_are_not_duplicated_in_index_html(self):
        import re
        with open(_os.path.join(ROOT_DIR, "web", "index.html"), encoding="utf-8") as f:
            html = f.read()
        seen = {}
        for spec_ in self.specs.values():
            modals = spec_.frontend.get("modals")
            if not modals:
                continue
            path = _os.path.join(ROOT_DIR, "web", *modals.split("/"))
            self.assertTrue(_os.path.isfile(path), f"{spec_.id}: 모달 조각 {modals} 이 없다")
            with open(path, encoding="utf-8") as f:
                ids = re.findall(r'<div id="([^"]+)" class="modal-overlay', f.read())
            self.assertTrue(ids, f"{spec_.id}: 모달 조각에 modal-overlay 가 없다")
            for modal_id in ids:
                self.assertNotIn(f'id="{modal_id}"', html, f"{spec_.id}: #{modal_id} 가 index.html 에도 남아 있다")
                self.assertNotIn(modal_id, seen, f"#{modal_id} 가 {seen.get(modal_id)} 와 {spec_.id} 에 중복 선언")
                seen[modal_id] = spec_.id

    def test_only_core_scripts_remain_static_in_index_html(self):
        import re
        with open(_os.path.join(ROOT_DIR, "web", "index.html"), encoding="utf-8") as f:
            static = set(re.findall(r'<script src="js/([^"]+)"', f.read()))
        core_scripts = {"module_loader.js", "console.js", "drag_drop.js", "app.js", "module_manager.js"}
        for spec_ in self.specs.values():
            if spec_.core:
                core_scripts.update(spec_.frontend.get("scripts", []))
        self.assertEqual(static, core_scripts)

    def test_eager_modules_are_limited_to_the_global_shortcut_provider(self):
        eager = sorted(s.id for s in self.specs.values() if s.frontend.get("eager"))
        self.assertEqual(eager, ["ai_search"])

    def test_nav_labels_are_declared_for_every_tab_module(self):
        for spec_ in self.specs.values():
            if spec_.frontend.get("tab"):
                nav = spec_.frontend.get("nav") or {}
                key = "label" if spec_.group == "main" else "title"
                self.assertTrue(nav.get(key), f"{spec_.id}: frontend.nav.{key} 가 필요하다")


class TestRealLoadInSubprocess(unittest.TestCase):
    """실제 서비스를 별도 프로세스에서 설정에 따라 로드한다 (각 자식은 자신의 임시 APP_DIR 을 사용)."""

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
from core import rpc
exposed = rpc.exposed_functions()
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

    def test_default_loads_every_service(self):
        info = self._run({}, "print(json.dumps({'loaded': len(registry.loaded_services), 'failed': registry.failed, 'disabled': registry.disabled}))")
        self.assertEqual(info["loaded"], 24)
        self.assertEqual(info["failed"], {})
        # 옵트인 모듈(telegram)만 기본값으로 꺼져 있다
        self.assertEqual(sorted(info["disabled"]), ["telegram"])

    def test_disabling_whisper_and_ocr_skips_their_services_and_packages(self):
        info = self._run({"whisper": False, "ocr": False}, """
from services import db_service  # 코어는 계속 로드된다
import services.dialog_service
print(json.dumps({
    'loaded': registry.loaded_services,
    'whisper_loaded': 'services.whisper_service' in sys.modules,
    'ocr_loaded': 'services.ocr_service' in sys.modules,
    'heavy': [m for m in ('av', 'ctranslate2', 'faster_whisper', 'sherpa_onnx', 'winocr', 'winrt') if m in sys.modules],
    'stub_names': sorted(n for n in ('start_transcription_run', 'recognize_ocr_source') if n in exposed),
}))
""")
        self.assertNotIn("services.whisper_service", info["loaded"])
        self.assertNotIn("services.ocr_service", info["loaded"])
        self.assertFalse(info["whisper_loaded"])
        self.assertFalse(info["ocr_loaded"])
        self.assertEqual(info["heavy"], [])
        self.assertEqual(info["stub_names"], ["recognize_ocr_source", "start_transcription_run"])
        self.assertEqual(info["loaded"].count("services.db_service"), 1)

    def test_disabling_emails_cascades_to_ai_search_and_keeps_the_rest(self):
        info = self._run({"emails": False}, "print(json.dumps({'disabled': sorted(registry.disabled), 'loaded': registry.loaded_services}))")
        self.assertEqual(info["disabled"], ["ai_search", "emails", "telegram"])
        self.assertNotIn("services.email_service", info["loaded"])
        self.assertNotIn("services.ai_search_service", info["loaded"])
        self.assertIn("services.notes_service", info["loaded"])

    def test_core_module_cannot_be_disabled_from_settings(self):
        info = self._run({"database": False, "system": False}, "print(json.dumps({'loaded': registry.loaded_services, 'warnings': registry.warnings}))")
        self.assertIn("services.db_service", info["loaded"])
        self.assertIn("services.system_service", info["loaded"])
        self.assertTrue(any("database" in w for w in info["warnings"]))

    def test_disabled_rpc_stub_returns_module_disabled(self):
        info = self._run({"notes": False}, """
from core import rpc
import eel
result = eel._exposed_functions['get_notes']()
print(json.dumps(result))
""")
        self.assertEqual(info["code"], "module_disabled")
        self.assertEqual(info["module"], "notes")


if __name__ == "__main__":
    unittest.main()
