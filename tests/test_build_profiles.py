"""tests/test_build_profiles.py: 빌드 프로파일 계산과 UtilTools.spec 연결 검증 (PyInstaller 없이 스텁으로 실행)."""
import os as _os
import sys as _sys
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _os.path.join(_ROOT, "scripts"))
import env_isolation
env_isolation.bootstrap()

import json
import os
import shutil
import tempfile
import types
import unittest

import build_profile as bp


def write(root, rel, text):
    path = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def manifest(module_id, **kw):
    data = {"id": module_id, "label": module_id, "group": "viewer", "core": False, "default_enabled": True, "order": 100,
            "depends": [], "optional_depends": [], "backend": {"services": []}, "frontend": {}, "packages": [], "backup": []}
    data.update(kw)
    return data


class TempProject(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="buildprof-")
        self.addCleanup(shutil.rmtree, self.root, True)

    def module(self, module_id, service_source=None, **kw):
        services = []
        if service_source is not None:
            write(self.root, f"services/{module_id}_service.py", service_source)
            services = [f"services.{module_id}_service"]
        kw.setdefault("backend", {"services": services})
        write(self.root, f"modules/{module_id}/manifest.json", json.dumps(manifest(module_id, **kw)))

    def profiles(self, **profiles):
        write(self.root, "build_profiles.json", json.dumps({"keep_packages": ["numpy"], "profiles": {"full": {}, **profiles}}))


class TestPlan(TempProject):
    def test_full_profile_includes_everything_and_excludes_nothing(self):
        self.module("core1", core=True)
        self.module("a", "x = 1\n", packages=["pkg_a"])
        self.profiles()
        result = bp.plan(self.root, "full")
        self.assertEqual(result["included"], ["core1", "a"])
        self.assertEqual((result["exclude_packages"], result["exclude_prefixes"], result["problems"]), ([], [], []))
        self.assertEqual(result["dist_name"], "UtilTools")

    def test_excluded_module_cascades_to_required_dependents(self):
        self.module("core1", core=True)
        self.module("emails")
        self.module("ai", depends=["emails"])
        self.module("soft", optional_depends=["emails"])
        self.profiles(lite={"exclude_modules": ["emails"]})
        result = bp.plan(self.root, "lite")
        self.assertEqual(result["included"], ["core1", "soft"])
        self.assertEqual(result["cascaded_exclude"], ["ai"])
        self.assertEqual(result["dist_name"], "UtilTools-lite")

    def test_packages_excluded_only_when_no_remaining_module_needs_them(self):
        self.module("core1", core=True)
        self.module("a", packages=["shared", "only_a", "numpy"])
        self.module("b", packages=["shared"])
        self.profiles(lite={"exclude_modules": ["a"]})
        self.assertEqual(bp.plan(self.root, "lite")["exclude_packages"], ["only_a"])

    def test_prefixes_cover_manifest_panel_and_exclusive_scripts_only(self):
        self.module("core1", core=True)
        self.module("a", frontend={"tab": "a", "scripts": ["a.js", "shared.js"], "panel": "modules/a/panel.html"})
        self.module("b", frontend={"tab": "b", "scripts": ["shared.js"], "panel": "modules/b/panel.html"})
        self.profiles(lite={"exclude_modules": ["a"], "exclude_data": ["models"]})
        prefixes = bp.plan(self.root, "lite")["exclude_prefixes"]
        self.assertEqual(prefixes, ["modules/a/", "web/modules/a/", "web/js/a.js", "models/"])
        self.assertTrue(bp.is_excluded_path("modules/a/manifest.json", prefixes))
        self.assertTrue(bp.is_excluded_path("web\\modules\\a\\panel.html", prefixes))
        self.assertTrue(bp.is_excluded_path("models/x/model.onnx", prefixes))
        self.assertTrue(bp.is_excluded_path("web/js/a.js", prefixes))
        self.assertFalse(bp.is_excluded_path("web/js/a.jsx", prefixes))
        self.assertFalse(bp.is_excluded_path("modules/ab/manifest.json", prefixes))
        self.assertFalse(bp.is_excluded_path("web/js/shared.js", prefixes))
        self.assertFalse(bp.is_excluded_path("modules/b/manifest.json", prefixes))

    def test_remaining_service_importing_an_excluded_package_is_a_problem(self):
        self.module("core1", core=True)
        self.module("heavy", packages=["heavy_pkg"])
        self.module("user", "try:\n    import heavy_pkg\nexcept ImportError:\n    heavy_pkg = None\n")
        self.module("lazyuser", "def f():\n    import heavy_pkg\n")
        self.profiles(lite={"exclude_modules": ["heavy"]})
        problems = bp.plan(self.root, "lite")["problems"]
        self.assertEqual(len(problems), 1)
        self.assertIn("user_service", problems[0])
        with self.assertRaises(bp.BuildProfileError):
            bp.spec_inputs(self.root, "lite")

    def test_invalid_profiles_are_rejected(self):
        self.module("core1", core=True)
        self.module("a")
        for profiles in ({"x": {"exclude_modules": ["ghost"]}}, {"x": {"exclude_modules": ["core1"]}},
                         {"x": {"exclude_modules": "a"}}):
            self.profiles(**profiles)
            with self.assertRaises(bp.BuildProfileError, msg=profiles):
                bp.plan(self.root, "x")
        with self.assertRaises(bp.BuildProfileError):
            bp.plan(self.root, "missing")


class TestRepositoryProfiles(unittest.TestCase):
    def test_full_includes_every_module_and_all_services_of_the_old_spec(self):
        result = bp.plan(_ROOT, "full")
        self.assertEqual(len(result["included"]), 23)
        self.assertEqual(result["problems"], [])
        self.assertEqual(len(result["services"]), 25)

    def test_lite_drops_heavy_modules_and_has_no_conflicts(self):
        result = bp.plan(_ROOT, "lite")
        self.assertEqual(result["problems"], [])
        for module_id in ("ai_search", "whisper", "ocr"):
            self.assertNotIn(module_id, result["included"])
        self.assertIn("emails", result["included"])
        for package in ("onnxruntime", "tokenizers", "faster_whisper", "ctranslate2", "winocr", "winrt"):
            self.assertIn(package, result["exclude_packages"])
        self.assertNotIn("numpy", result["exclude_packages"])
        self.assertNotIn("websocket", result["exclude_packages"])

    def test_lite_startup_loads_without_the_excluded_modules(self):
        """제외 모듈 디렉터리가 없는 modules 폴더로도 로더가 정상 동작한다."""
        import core.modules as modules_mod
        result = bp.plan(_ROOT, "lite")
        tmp = tempfile.mkdtemp(prefix="litemods-")
        self.addCleanup(shutil.rmtree, tmp, True)
        for module_id in result["included"]:
            shutil.copytree(os.path.join(_ROOT, "modules", module_id), os.path.join(tmp, module_id))
        specs, invalid = modules_mod.discover(tmp)
        self.assertEqual(invalid, {})
        resolution = modules_mod.resolve(specs, {})
        # 옵트인 모듈(default_enabled=false, 예: telegram)은 번들에 들어가도 기본으로는 꺼져 있다
        expected = [m for m in result["included"] if specs[m].default_enabled]
        self.assertEqual(sorted(resolution.enabled), sorted(expected))
        self.assertIn("telegram", result["included"])
        self.assertNotIn("telegram", resolution.enabled)


class TestImportHasNoSideEffects(unittest.TestCase):
    """UtilTools.spec 이 PyInstaller 프로세스에서 build_profile 을 임포트해도 격리/DB 래핑 같은 부작용이 없어야 한다."""

    def test_import_and_spec_inputs_do_not_bootstrap_or_touch_data_dir(self):
        import subprocess
        code = (
            "import os, sys, json\n"
            "sys.path.insert(0, os.path.join(%r, 'scripts'))\n"
            "import build_profile\n"
            "assert 'env_isolation' not in sys.modules, 'env_isolation imported'\n"
            "assert not any(m.startswith('core') for m in sys.modules), 'core imported at import time'\n"
            "import sqlite3; original = sqlite3.connect\n"
            "before = sorted(os.listdir(%r)) if os.path.isdir(%r) else None\n"
            "result = build_profile.spec_inputs(%r, 'lite')\n"
            "assert sqlite3.connect is original, 'sqlite3.connect was wrapped'\n"
            "assert 'env_isolation' not in sys.modules\n"
            "after = sorted(os.listdir(%r)) if os.path.isdir(%r) else None\n"
            "assert before == after, (before, after)\n"
            "print('ok', len(result['included']))\n"
        ) % (_ROOT, os.path.join(_ROOT, "data"), os.path.join(_ROOT, "data"), _ROOT, os.path.join(_ROOT, "data"), os.path.join(_ROOT, "data"))
        env = {k: v for k, v in os.environ.items() if not k.startswith("UTILTOOLS_")}
        proc = subprocess.run([_sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8", env=env, cwd=_ROOT)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("ok 20", proc.stdout)


class TestSpecWiring(unittest.TestCase):
    """UtilTools.spec 을 PyInstaller 스텁으로 실행해 프로파일 값이 연결되는지 확인한다."""

    def run_spec(self, profile):
        collected, captured = [], {}

        def collect_all(name):
            collected.append(name)
            return [], [], []

        class Stub:
            def __init__(self, *args, **kwargs):
                self.args, self.kwargs = args, kwargs
                self.pure, self.zipped_data, self.scripts = [], [], []
                self.binaries, self.zipfiles = [], []
                self.datas = [("modules/ocr/manifest.json", "x", "DATA"), ("modules/diff/manifest.json", "x", "DATA"),
                              ("web/js/ocr_service_panel.js", "x", "DATA"), ("models/m.onnx", "x", "DATA"),
                              ("web/modules/whisper/panel.html", "x", "DATA"), ("web/js/diff_checker.js", "x", "DATA")]
                captured.setdefault(type(self).__name__, []).append(self)

        namespace = {n: type(n, (Stub,), {}) for n in ("Analysis", "PYZ", "EXE", "COLLECT")}
        namespace["SPECPATH"] = _ROOT
        namespace["__name__"] = "spec"
        hooks = types.ModuleType("PyInstaller.utils.hooks")
        hooks.collect_all = collect_all
        saved = {k: _sys.modules.get(k) for k in ("PyInstaller", "PyInstaller.utils", "PyInstaller.utils.hooks")}
        _sys.modules["PyInstaller"] = types.ModuleType("PyInstaller")
        _sys.modules["PyInstaller.utils"] = types.ModuleType("PyInstaller.utils")
        _sys.modules["PyInstaller.utils.hooks"] = hooks
        old_env = os.environ.get("UTILTOOLS_BUILD_PROFILE")
        os.environ["UTILTOOLS_BUILD_PROFILE"] = profile
        try:
            with open(os.path.join(_ROOT, "UtilTools.spec"), encoding="utf-8") as f:
                exec(compile(f.read(), "UtilTools.spec", "exec"), namespace)
        finally:
            for k, v in saved.items():
                if v is None:
                    _sys.modules.pop(k, None)
                else:
                    _sys.modules[k] = v
            if old_env is None:
                os.environ.pop("UTILTOOLS_BUILD_PROFILE", None)
            else:
                os.environ["UTILTOOLS_BUILD_PROFILE"] = old_env
        return collected, captured

    def test_full_profile_collects_everything(self):
        collected, captured = self.run_spec("full")
        for name in ("onnxruntime", "tokenizers", "winocr", "winrt", "webview", "pythonnet"):
            self.assertIn(name, collected)
        analysis = captured["Analysis"][0]
        self.assertIn("services.whisper_service", analysis.kwargs["hiddenimports"])
        for name in ("winocr", "winrt.windows.media.ocr", "winrt.windows.graphics.imaging"):
            self.assertIn(name, analysis.kwargs["hiddenimports"])
        self.assertEqual(len(analysis.datas), 6)
        self.assertEqual(captured["COLLECT"][0].kwargs["name"], "UtilTools")

    def test_lite_profile_drops_packages_services_and_data(self):
        collected, captured = self.run_spec("lite")
        for name in ("onnxruntime", "tokenizers", "winocr", "winrt"):
            self.assertNotIn(name, collected)
        self.assertIn("webview", collected)
        analysis = captured["Analysis"][0]
        hidden = analysis.kwargs["hiddenimports"]
        for dotted in ("services.whisper_service", "services.ocr_service", "services.ai_search_service"):
            self.assertNotIn(dotted, hidden)
        for dotted in ("services.email_service", "services.diff_service", "services.db_service", "services.system_service"):
            self.assertIn(dotted, hidden)
        for name in ("winocr", "winrt.windows.media.ocr", "winrt.windows.globalization",
                     "winrt.windows.storage.streams", "winrt.windows.graphics.imaging"):
            self.assertNotIn(name, hidden)
        for name in ("numpy", "websocket", "core.modules", "pystray._win32"):
            self.assertIn(name, hidden)
        self.assertIn("onnxruntime", analysis.kwargs["excludes"])
        self.assertEqual(sorted(d[0] for d in analysis.datas), ["modules/diff/manifest.json", "web/js/diff_checker.js", "web/js/ocr_service_panel.js"])
        self.assertEqual(captured["COLLECT"][0].kwargs["name"], "UtilTools-lite")


if __name__ == "__main__":
    unittest.main()
