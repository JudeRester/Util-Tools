"""
tests/test_rpc_contract.py
Python <-> JS RPC 계약 수집기(scripts/rpc_contract.py) 단위 테스트 및 기준선 비교 테스트.

- 수집기 단위 테스트: 임시 디렉토리에 합성 소스를 만들어 수집 규칙을 검증
- 기준선 테스트: 현재 저장소의 RPC 표면이 tests/rpc_contract_snapshot.json 과 일치하는지 검증
  (의도된 변경이면 `python scripts/rpc_contract.py --update-snapshot` 으로 기준선을 갱신)
"""
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "scripts"))

import rpc_contract as rc  # noqa: E402


def _write(root: Path, rel: str, content: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(content), encoding="utf-8")


class TestMaskJs(unittest.TestCase):
    def test_length_and_lines_preserved(self):
        src = "const a = 'x';\n// eel.hidden()\n/* eel.hidden2() */\nconst b = `t\n${1}`;\n"
        masked = rc.mask_js(src)
        self.assertEqual(len(masked), len(src))
        self.assertEqual(masked.count("\n"), src.count("\n"))

    def test_comments_and_strings_are_blanked(self):
        src = "// eel.a()\n/* eel.b() */\nconst s = 'eel.c()';\nconst d = \"eel.d()\";\neel.real();\n"
        masked = rc.mask_js(src)
        self.assertNotIn("eel.a", masked)
        self.assertNotIn("eel.b", masked)
        self.assertNotIn("eel.c", masked)
        self.assertNotIn("eel.d", masked)
        self.assertIn("eel.real", masked)

    def test_regex_literal_with_backtick_does_not_hide_following_code(self):
        src = "const re = /`([^`]+)`/g;\neel.after_regex();\n"
        self.assertIn("eel.after_regex", rc.mask_js(src))

    def test_division_is_not_regex(self):
        src = "const x = total / count;\neel.after_division();\nconst y = a / b;\n"
        self.assertIn("eel.after_division", rc.mask_js(src))

    def test_nested_template_expression_keeps_code_visible(self):
        src = "const h = `<a>${cond ? `<b>${eel.inside_tpl}</b>` : 'x'}</a>`;\neel.after_tpl();\n"
        masked = rc.mask_js(src)
        self.assertIn("eel.inside_tpl", masked)
        self.assertIn("eel.after_tpl", masked)

    def test_template_text_with_quotes_does_not_break_state(self):
        src = "const h = `<div class=\"a\">it's</div>`;\neel.after_quotes();\n"
        self.assertIn("eel.after_quotes", rc.mask_js(src))


class TestCollector(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_python_expose_forms(self):
        _write(self.root, "services/a_service.py", """
            import eel
            from core import rpc

            @eel.expose
            def plain_fn():
                pass

            @eel.expose("aliased_name")
            def original_name():
                pass

            @rpc.expose
            def via_rpc():
                pass

            def programmatic():
                pass

            eel.expose(programmatic, "prog_alias")
        """)
        exposed = rc.collect_contract(self.root)["python_exposed"]
        self.assertEqual(
            sorted(exposed),
            ["aliased_name", "plain_fn", "prog_alias", "via_rpc"],
        )
        self.assertEqual(exposed["plain_fn"], ["services/a_service.py"])

    def test_python_push_forms_and_runtime_attrs_excluded(self):
        _write(self.root, "services/push_service.py", """
            import eel
            from core import rpc

            def run():
                eel.on_direct({"a": 1})
                rpc.emit("on_emitted", 1)
                if hasattr(eel, "on_probed"):
                    pass
                eel.sleep(0.1)
                eel.start("index.html")
                eel.init("web")
        """)
        pushes = rc.collect_contract(self.root)["python_pushes"]
        self.assertEqual(sorted(pushes), ["on_direct", "on_emitted", "on_probed"])

    def test_excluded_python_dirs_are_ignored(self):
        _write(self.root, "scripts/bench.py", "import eel\n@eel.expose\ndef bench_only():\n    pass\n")
        _write(self.root, "tests/t.py", "import eel\n@eel.expose\ndef test_only():\n    pass\n")
        self.assertEqual(rc.collect_contract(self.root)["python_exposed"], {})

    def test_rpc_seam_files_are_not_scanned(self):
        # 이음새 구현은 eel.expose(name)(func), getattr(eel, "_websockets") 같은 코드를 포함한다
        _write(self.root, "core/rpc.py", "def expose(f):\n    return f\n")
        _write(self.root, "core/rpc_eel.py", """
            import eel

            def expose(name, func):
                eel.expose(name)(func)

            def has_client():
                return bool(getattr(eel, "_websockets", None))
        """)
        contract = rc.collect_contract(self.root)
        self.assertEqual(contract["python_exposed"], {})
        self.assertEqual(contract["python_pushes"], {})

    def test_module_loader_dynamic_stub_registration_is_not_scanned(self):
        _write(self.root, "core/modules.py", """
            from core import rpc

            def register(names):
                for name in names:
                    rpc.expose(name)(lambda *a, **k: None)
        """)
        self.assertEqual(rc.collect_contract(self.root)["python_exposed"], {})

    def test_other_core_files_are_scanned(self):
        _write(self.root, "core/logger.py", """
            from core import rpc

            @rpc.expose
            def get_backend_system_logs():
                pass

            def send():
                rpc.emit("on_backend_log", 1)
        """)
        contract = rc.collect_contract(self.root)
        self.assertEqual(sorted(contract["python_exposed"]), ["get_backend_system_logs"])
        self.assertEqual(sorted(contract["python_pushes"]), ["on_backend_log"])

    def test_js_references_and_handlers(self):
        _write(self.root, "web/js/feature.js", """
            // eel.commented_out() 는 무시되어야 한다
            const msg = 'eel.in_string 은 무시';
            async function load() {
                if (window.eel && typeof eel.checked_only === 'function') {
                    const r = await eel.called_fn(1)();
                    const w = await window.eel.windowed_fn()();
                }
            }
            function on_progress(p) {}
            eel.expose(on_progress, 'on_progress_event');
            function on_plain(p) {}
            window.eel.expose(on_plain);
        """)
        _write(self.root, "web/index.html", '<script src="/eel.js"></script>\n')
        contract = rc.collect_contract(self.root)
        self.assertEqual(
            sorted(contract["js_referenced"]),
            ["called_fn", "checked_only", "windowed_fn"],
        )
        self.assertEqual(sorted(contract["js_handlers"]), ["on_plain", "on_progress_event"])

    def test_min_js_is_ignored(self):
        _write(self.root, "web/js/lib.min.js", "eel.should_be_ignored();")
        self.assertEqual(rc.collect_contract(self.root)["js_referenced"], {})

    def test_dynamic_access_is_reported(self):
        _write(self.root, "web/js/dyn.js", "const f = eel[name];\n")
        self.assertEqual(rc.collect_contract(self.root)["js_dynamic_access"], ["web/js/dyn.js"])

    def test_literal_bracket_access_is_not_dynamic(self):
        _write(self.root, "web/js/lit.js", "const f = window.eel['expose'];\nconst g = eel[\"expose\"];\n")
        self.assertEqual(rc.collect_contract(self.root)["js_dynamic_access"], [])

    def test_syntax_error_is_reported(self):
        _write(self.root, "services/broken.py", "def broken(:\n")
        errors = rc.collect_contract(self.root)["errors"]
        self.assertEqual(len(errors), 1)
        self.assertTrue(errors[0].startswith("services/broken.py"))


class TestAnalyze(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_drift_categories(self):
        _write(self.root, "services/a.py", """
            import eel

            @eel.expose
            def used():
                pass

            @eel.expose
            def unused():
                pass

            def push():
                eel.on_has_handler(1)
                eel.on_no_handler(1)
        """)
        _write(self.root, "web/js/a.js", """
            eel.used();
            eel.missing_in_python();
            function on_has_handler() {}
            eel.expose(on_has_handler);
            function on_orphan() {}
            eel.expose(on_orphan);
        """)
        drift = rc.analyze(rc.collect_contract(self.root))
        self.assertEqual(drift["js_calls_without_python_expose"], ["missing_in_python"])
        self.assertEqual(drift["python_pushes_without_js_handler"], ["on_no_handler"])
        self.assertEqual(drift["js_handlers_without_python_push"], ["on_orphan"])
        self.assertEqual(drift["python_exposed_unused_by_js"], ["unused"])
        self.assertEqual(drift["duplicate_python_exposes"], [])

    def test_duplicate_expose_detected_across_files(self):
        _write(self.root, "services/a.py", "import eel\n@eel.expose\ndef same_name():\n    pass\n")
        _write(self.root, "services/b.py", "import eel\n@eel.expose\ndef same_name():\n    pass\n")
        drift = rc.analyze(rc.collect_contract(self.root))
        self.assertEqual(drift["duplicate_python_exposes"], ["same_name"])

    def test_snapshot_comparison_detects_changes(self):
        _write(self.root, "services/a.py", "import eel\n@eel.expose\ndef one():\n    pass\n")
        baseline = rc.build_snapshot(rc.collect_contract(self.root))
        self.assertEqual(rc.compare_with_snapshot(rc.collect_contract(self.root), baseline), [])

        _write(self.root, "services/a.py", "import eel\n@eel.expose\ndef two():\n    pass\n")
        problems = rc.compare_with_snapshot(rc.collect_contract(self.root), baseline)
        joined = "\n".join(problems)
        self.assertIn("추가됨: two", joined)
        self.assertIn("제거됨: one", joined)

    def test_new_drift_is_flagged_even_if_listed_surface_matches(self):
        _write(self.root, "services/a.py", "import eel\n@eel.expose\ndef one():\n    pass\n")
        baseline = rc.build_snapshot(rc.collect_contract(self.root))
        _write(self.root, "web/js/a.js", "eel.not_exposed();\n")
        problems = rc.compare_with_snapshot(rc.collect_contract(self.root), baseline)
        self.assertTrue(any("js_calls_without_python_expose" in p for p in problems))


class TestRepositoryContract(unittest.TestCase):
    """현재 저장소의 RPC 표면이 기준선과 일치하는지 검증한다."""

    @classmethod
    def setUpClass(cls):
        cls.contract = rc.collect_contract()
        cls.snapshot = rc.load_snapshot()

    def test_snapshot_exists(self):
        self.assertIsNotNone(
            self.snapshot,
            "기준선이 없습니다. `python scripts/rpc_contract.py --update-snapshot` 으로 생성하세요.",
        )

    def test_no_collection_errors(self):
        self.assertEqual(self.contract["errors"], [])

    def test_contract_matches_snapshot(self):
        if self.snapshot is None:
            self.skipTest("기준선 없음")
        problems = rc.compare_with_snapshot(self.contract, self.snapshot)
        self.assertEqual(problems, [], "RPC 표면 변경 감지:\n" + "\n".join(problems))

    def test_no_js_call_to_unexposed_python_function(self):
        drift = rc.analyze(self.contract)
        self.assertEqual(drift["js_calls_without_python_expose"], [])

    def test_no_duplicate_python_exposes(self):
        drift = rc.analyze(self.contract)
        self.assertEqual(drift["duplicate_python_exposes"], [])


if __name__ == "__main__":
    unittest.main()
