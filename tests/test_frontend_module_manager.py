"""
tests/test_frontend_module_manager.py
기능 관리 UI(web/js/module_manager.js)를 헤드리스 Chrome 으로 검증한다. Chrome/Edge 가 없으면 건너뛴다.
저장 결과는 격리된 APP_DIR 의 app_settings.json 으로만 확인한다(실제 data/ 는 건드리지 않는다).
"""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "scripts"))
import env_isolation
env_isolation.bootstrap()

import json
import os
import unittest

from frontend_harness import FrontendHarness, find_browser

MODAL_ACTIVE = "document.getElementById('module-manager-modal').classList.contains('active')"


def settings_path():
    return os.path.join(env_isolation.bootstrap(), "app_settings.json")


def read_modules_setting():
    with open(settings_path(), encoding="utf-8") as f:
        return json.load(f).get("modules", {})


def reset_settings():
    with open(settings_path(), "w", encoding="utf-8") as f:
        json.dump({"modules": {}}, f)


@unittest.skipUnless(find_browser(), "Chrome/Edge 가 설치되어 있지 않다")
class TestModuleManagerUi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._harness = FrontendHarness()
        cls.page = cls._harness.__enter__()
        cls.page.open()
        cls.modules = cls.page.evaluate("eel.get_modules()().then(r => r.data)")

    @classmethod
    def tearDownClass(cls):
        cls._harness.__exit__(None, None, None)

    def setUp(self):
        reset_settings()
        self.page.open()
        self.page.reset_to_system_tab()
        self.page.open()
        self.page.mark()

    def open_manager(self):
        self.page.evaluate("openModuleManager()")
        self.page.wait_for(f"{MODAL_ACTIVE} && document.querySelectorAll('.module-row').length > 0")

    def row(self, module_id):
        return f"document.querySelector('.module-row[data-module-id=\"{module_id}\"]')"

    def toggle(self, module_id):
        self.page.evaluate(f"{self.row(module_id)}.querySelector('.module-toggle').click()")

    def test_button_exists_in_system_tab_and_lists_every_module(self):
        self.assertTrue(self.page.evaluate("!!document.getElementById('module-manager-btn')"))
        self.open_manager()
        self.assertEqual(self.page.evaluate("document.querySelectorAll('.module-row').length"), len(self.modules))
        self.assertFalse(self.page.evaluate("document.getElementById('module-manager-restart-btn').disabled === false"))
        self.assertFalse(self.page.evaluate("document.getElementById('module-manager-banner').style.display !== 'none'"))

    def test_core_modules_are_locked(self):
        self.open_manager()
        core_ids = [m["id"] for m in self.modules if m["core"]]
        self.assertTrue(core_ids)
        for module_id in core_ids:
            self.assertTrue(self.page.evaluate(f"{self.row(module_id)}.querySelector('.module-toggle').disabled"), module_id)
        self.toggle(core_ids[0])
        self.page.settle(0.5)
        self.assertEqual(read_modules_setting(), {})

    def test_disabling_a_leaf_module_saves_and_requires_restart(self):
        leaf = next(m["id"] for m in self.modules if not m["core"] and m["enabled"] and not m["dependents"])
        self.open_manager()
        self.toggle(leaf)
        self.page.wait_for(f"{self.row(leaf)}.dataset.changed === '1'")
        self.assertEqual(read_modules_setting(), {leaf: False})
        self.assertEqual(self.page.evaluate(f"{self.row(leaf)}.dataset.on"), "0")
        self.assertTrue(self.page.evaluate("document.getElementById('module-manager-banner').style.display !== 'none'"))
        self.assertFalse(self.page.evaluate("document.getElementById('module-manager-restart-btn').disabled"))
        self.assertIn("재시작", self.page.evaluate(f"{self.row(leaf)}.textContent"))

    def test_toggling_back_removes_the_stored_override(self):
        leaf = next(m["id"] for m in self.modules if not m["core"] and m["enabled"] and not m["dependents"])
        self.open_manager()
        self.toggle(leaf)
        self.page.wait_for(f"{self.row(leaf)}.dataset.changed === '1'")
        self.toggle(leaf)
        self.page.wait_for(f"{self.row(leaf)}.dataset.changed === '0'")
        self.assertEqual(read_modules_setting(), {})
        self.assertTrue(self.page.evaluate("document.getElementById('module-manager-restart-btn').disabled"))

    def _module_with_dependents(self):
        by_id = {m["id"]: m for m in self.modules}
        for m in self.modules:
            deps = [d for d in m["dependents"] if not by_id[d]["core"] and by_id[d]["enabled"]]
            if not m["core"] and m["enabled"] and deps:
                return m["id"], deps
        self.skipTest("의존자가 있는 기능 모듈이 없다")

    def test_disabling_a_required_module_asks_and_cascades(self):
        module_id, dependents = self._module_with_dependents()
        self.open_manager()
        self.toggle(module_id)
        self.page.wait_for("document.getElementById('app-dialog-modal').classList.contains('show')")
        self.page.evaluate("document.getElementById('dialog-confirm-btn').click()")
        self.page.wait_for(f"{self.row(module_id)}.dataset.changed === '1'")
        saved = read_modules_setting()
        self.assertIs(saved.get(module_id), False)
        for dep in dependents:
            self.assertIs(saved.get(dep), False, dep)
            self.assertEqual(self.page.evaluate(f"{self.row(dep)}.dataset.on"), "0", dep)

    def test_cancelling_the_cascade_prompt_changes_nothing(self):
        module_id, _ = self._module_with_dependents()
        self.open_manager()
        self.toggle(module_id)
        self.page.wait_for("document.getElementById('app-dialog-modal').classList.contains('show')")
        self.page.evaluate("document.getElementById('dialog-cancel-btn').click()")
        self.page.settle(0.6)
        self.assertEqual(read_modules_setting(), {})
        self.assertTrue(self.page.evaluate(f"{self.row(module_id)}.querySelector('.module-toggle').checked"))
        self.assertEqual(self.page.evaluate(f"{self.row(module_id)}.dataset.on"), "1")

    def test_close_button_hides_the_modal_and_no_console_errors(self):
        self.open_manager()
        self.page.evaluate("closeModuleManager()")
        self.assertFalse(self.page.evaluate(MODAL_ACTIVE))
        self.assertEqual(self.page.console_errors(since_mark=True), [])

    def test_manager_does_not_use_native_dialogs(self):
        import re
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "web", "js", "module_manager.js"), encoding="utf-8") as f:
            source = f.read()
        self.assertIsNone(re.search(r"(?<![\w.])(alert|confirm|prompt)\(", source))


if __name__ == "__main__":
    unittest.main()
