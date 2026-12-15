"""
tests/test_core_lazy.py
core.lazy.LazyImport 지연 임포트 프록시 단위 테스트.
"""
import sys
import threading
import time
import types
import unittest
from unittest import mock

import os as _os
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

from core import lazy  # noqa: E402
from core.lazy import LazyImport  # noqa: E402


class TestLazyImport(unittest.TestCase):
    def test_loader_is_not_called_on_creation(self):
        calls = []
        proxy = LazyImport(lambda: calls.append(1) or object(), "x")
        self.assertEqual(calls, [])
        self.assertFalse(proxy.is_loaded)

    def test_first_attribute_access_loads_once(self):
        calls = []
        module = types.SimpleNamespace(value=42, other="o")

        def loader():
            calls.append(1)
            return module

        proxy = LazyImport(loader, "x")
        self.assertEqual(proxy.value, 42)
        self.assertEqual(proxy.other, "o")
        self.assertEqual(calls, [1])
        self.assertTrue(proxy.is_loaded)

    def test_call_is_forwarded_for_classes_and_functions(self):
        class Engine:
            def __init__(self, name):
                self.name = name

        proxy = LazyImport(lambda: Engine, "Engine")
        self.assertEqual(proxy("ko").name, "ko")
        func_proxy = LazyImport(lambda: (lambda a, b=2: a + b), "fn")
        self.assertEqual(func_proxy(1), 3)
        self.assertEqual(func_proxy(1, b=5), 6)

    def test_missing_attribute_raises_attribute_error_so_getattr_default_works(self):
        proxy = LazyImport(lambda: types.SimpleNamespace(), "x")
        self.assertEqual(getattr(proxy, "max_image_dimension", 2600), 2600)

    def test_underscore_probing_does_not_trigger_load(self):
        calls = []
        proxy = LazyImport(lambda: calls.append(1) or object(), "x")
        self.assertIsNone(getattr(proxy, "__wrapped__", None))
        self.assertIsNone(getattr(proxy, "_is_coroutine_marker", None))  # inspect/mock 이 탐색하는 이름
        self.assertFalse(hasattr(proxy, "__deepcopy__"))
        self.assertEqual(calls, [])
        self.assertFalse(proxy.is_loaded)

    def test_concurrent_first_access_loads_once(self):
        calls = []

        def slow_loader():
            calls.append(1)
            time.sleep(0.05)
            return types.SimpleNamespace(v=1)

        proxy = LazyImport(slow_loader, "x")
        results = []
        threads = [threading.Thread(target=lambda: results.append(proxy.v)) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(5)
        self.assertEqual(results, [1] * 8)
        self.assertEqual(len(calls), 1)

    def test_failed_load_is_not_cached(self):
        attempts = []

        def flaky():
            attempts.append(1)
            if len(attempts) == 1:
                raise ImportError("missing dll")
            return types.SimpleNamespace(ok=True)

        proxy = LazyImport(flaky, "x")
        with self.assertRaises(ImportError):
            proxy.ok
        self.assertFalse(proxy.is_loaded)
        self.assertTrue(proxy.ok)
        self.assertEqual(len(attempts), 2)

    def test_repr_shows_state(self):
        proxy = LazyImport(lambda: types.SimpleNamespace(v=1), "pkg.thing")
        self.assertIn("not loaded", repr(proxy))
        proxy.v
        self.assertIn("loaded", repr(proxy))
        self.assertNotIn("not loaded", repr(proxy))

    def test_mock_patch_replaces_module_level_proxy(self):
        """services.xxx.WhisperModel 같은 모듈 전역 프록시를 mock.patch 로 대체할 수 있어야 한다."""
        host = types.ModuleType("fake_service")
        host.Model = LazyImport(lambda: (_ for _ in ()).throw(AssertionError("must not load")), "Model")
        host.build = lambda: host.Model("tiny")  # 모듈 전역 이름을 호출 시점에 조회

        with mock.patch.object(host, "Model", side_effect=lambda size: f"patched-{size}"):
            self.assertEqual(host.build(), "patched-tiny")
        self.assertIsInstance(host.Model, LazyImport)  # 복원 확인


class TestRegistry(unittest.TestCase):
    def test_registered_and_resolve_all_report_failures(self):
        good = LazyImport(lambda: object(), "good")
        bad = LazyImport(lambda: (_ for _ in ()).throw(ImportError("no module named bad")), "bad")
        with mock.patch.object(lazy, "_registry", [good, bad]):
            self.assertEqual(lazy.registered(), [good, bad])
            results = lazy.resolve_all()
        self.assertIsNone(results["good"])
        self.assertIn("ImportError", results["bad"])
        self.assertIn("no module named bad", results["bad"])

    def test_new_proxies_are_registered(self):
        before = len(lazy.registered())
        proxy = LazyImport(lambda: object(), "registered-one")
        self.assertIn(proxy, lazy.registered())
        self.assertEqual(len(lazy.registered()), before + 1)


if __name__ == "__main__":
    unittest.main()
