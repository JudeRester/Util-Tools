"""tests/test_module_tools.py: scripts/new_module.py 와 scripts/check_module.py 검증 (임시 디렉터리만 사용)."""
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
import unittest

import check_module
import new_module


def write(root, rel, text):
    path = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def manifest(module_id, **overrides):
    data = {"id": module_id, "label": module_id, "group": "viewer", "core": False, "default_enabled": True, "order": 100,
            "depends": [], "optional_depends": [], "backend": {"services": []}, "frontend": {}, "backup": []}
    data.update(overrides)
    return data


class TempRoot(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="modtools-")
        self.addCleanup(shutil.rmtree, self.root, True)

    def add_module(self, module_id, **overrides):
        write(self.root, f"modules/{module_id}/manifest.json", json.dumps(manifest(module_id, **overrides)))

    def check(self, only=None):
        return check_module.check_modules(self.root, only)

    def exists(self, rel):
        return os.path.exists(os.path.join(self.root, *rel.split("/")))


class TestRealRepository(unittest.TestCase):
    def test_repository_modules_have_no_errors(self):
        errors, _ = check_module.check_modules(_ROOT)
        self.assertEqual(errors, [])

    def test_unknown_module_name_is_reported(self):
        errors, _ = check_module.check_modules(_ROOT, ["no_such_module"])
        self.assertEqual(len(errors), 1)


class TestNewModule(TempRoot):
    def test_creates_a_valid_full_module(self):
        self.add_module("base")
        created = new_module.create_module(self.root, "todo", "할 일", "✅", "workspace", "목록", ["base"])
        self.assertEqual(sorted(created), sorted([
            "modules/todo/manifest.json", "services/todo_service.py", "web/modules/todo/panel.html", "web/js/todo.js"]))
        for rel in created:
            self.assertTrue(self.exists(rel), rel)
        errors, warnings = self.check(["todo"])
        self.assertEqual((errors, warnings), ([], []))
        with open(os.path.join(self.root, "modules", "todo", "manifest.json"), encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(data["depends"], ["base"])
        self.assertEqual(data["frontend"]["tab"], "todo")
        self.assertEqual(data["backend"]["services"], ["services.todo_service"])

    def test_generated_service_is_importable_and_exposes_ping(self):
        new_module.create_module(self.root, "todo", "할 일")
        import core.modules as m
        self.assertEqual(m.scan_exposed_names(os.path.join(self.root, "services", "todo_service.py")), ["todo_ping"])
        with open(os.path.join(self.root, "services", "todo_service.py"), encoding="utf-8") as f:
            compile(f.read(), "todo_service.py", "exec")

    def test_backend_only_and_frontend_only(self):
        new_module.create_module(self.root, "be", "백엔드", frontend=False)
        new_module.create_module(self.root, "fe", "프런트", backend=False)
        self.assertFalse(self.exists("web/js/be.js"))
        self.assertFalse(self.exists("services/fe_service.py"))
        self.assertEqual(self.check(), ([], []))

    def test_default_order_follows_the_highest_feature_order(self):
        self.add_module("a", order=250)
        self.add_module("stock", order=900)
        new_module.create_module(self.root, "todo", "할 일")
        with open(os.path.join(self.root, "modules", "todo", "manifest.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["order"], 260)

    def test_dry_run_writes_nothing(self):
        created = new_module.create_module(self.root, "todo", "할 일", dry_run=True)
        self.assertTrue(created)
        self.assertFalse(self.exists("modules/todo/manifest.json"))
        self.assertFalse(self.exists("services/todo_service.py"))

    def test_refuses_to_overwrite_and_leaves_existing_files_alone(self):
        write(self.root, "services/todo_service.py", "KEEP")
        with self.assertRaises(new_module.NewModuleError):
            new_module.create_module(self.root, "todo", "할 일")
        with open(os.path.join(self.root, "services", "todo_service.py"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "KEEP")
        self.assertFalse(self.exists("modules/todo/manifest.json"))

    def test_invalid_arguments_are_rejected(self):
        for kwargs in ({"module_id": "Bad-Id"}, {"module_id": "1abc"}, {"module_id": "ok", "group": "nope"},
                       {"module_id": "ok", "label": " "}, {"module_id": "ok", "depends": ["ghost"]}):
            args = {"module_id": "ok", "label": "L"}
            args.update(kwargs)
            with self.assertRaises(new_module.NewModuleError, msg=kwargs):
                new_module.create_module(self.root, **args)
        self.assertFalse(self.exists("modules"))

    def test_existing_module_directory_is_rejected(self):
        self.add_module("todo")
        with self.assertRaises(new_module.NewModuleError):
            new_module.create_module(self.root, "todo", "할 일")


class TestCheckModule(TempRoot):
    def test_missing_files_are_reported(self):
        self.add_module("m", backend={"services": ["services.m_service"]},
                        frontend={"tab": "m", "scripts": ["m.js"], "panel": "modules/m/panel.html", "modals": "modules/m/modals.html",
                                  "nav": {"title": "m", "desc": "m", "trigger_label": "m"}})
        errors, _ = self.check()
        text = "\n".join(errors)
        for needle in ("services.m_service", "web/js/m.js", "frontend.panel", "frontend.modals"):
            self.assertIn(needle, text)

    def test_panel_root_id_must_match_tab(self):
        self.add_module("m", frontend={"tab": "m", "panel": "modules/m/panel.html", "nav": {"title": "m", "desc": "m", "trigger_label": "m"}})
        write(self.root, "web/modules/m/panel.html", '<section id="tab-other" class="tab-pane"></section>')
        errors, _ = self.check()
        self.assertTrue(any('id="tab-m"' in e for e in errors), errors)

    def test_dependency_problems(self):
        self.add_module("a", depends=["ghost"])
        self.add_module("c1", depends=["c2"])
        self.add_module("c2", depends=["c1"])
        self.add_module("base", core=True)
        self.add_module("feat")
        self.add_module("coreuser", core=True, depends=["feat"])
        errors, _ = self.check()
        text = "\n".join(errors)
        self.assertIn("'ghost'", text)
        self.assertIn("핵심 모듈은 기능 모듈", text)
        self.assertTrue(any("의존 관계" in e for e in errors), errors)

    def test_duplicates_are_reported(self):
        for module_id in ("a", "b"):
            self.add_module(module_id, backend={"services": [f"services.{module_id}_service"]},
                            frontend={"tab": "same", "nav": {"title": "x", "desc": "x", "trigger_label": "x"}},
                            backup=[{"key": "k", "label": "k", "type": "json", "filename": "k.json"}])
            write(self.root, f"services/{module_id}_service.py", "from core import rpc\n@rpc.expose\ndef shared_name():\n    pass\n")
        errors, _ = self.check()
        text = "\n".join(errors)
        self.assertIn("탭 id 'same'", text)
        self.assertIn("백업 key 'k'", text)
        self.assertIn("RPC 'shared_name'", text)

    def test_invalid_manifest_and_missing_manifest(self):
        write(self.root, "modules/bad/manifest.json", "{ not json")
        os.makedirs(os.path.join(self.root, "modules", "empty"))
        errors, _ = self.check()
        text = "\n".join(errors)
        self.assertIn("[bad]", text)
        self.assertIn("[empty] manifest.json 이 없습니다", text)

    def test_only_filter_limits_reports(self):
        self.add_module("good")
        self.add_module("bad", depends=["ghost"])
        self.assertEqual(self.check(["good"])[0], [])
        self.assertTrue(self.check(["bad"])[0])


if __name__ == "__main__":
    unittest.main()
