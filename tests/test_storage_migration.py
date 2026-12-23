"""tests/test_storage_migration.py: core/storage_migration.py, RPC, /eel.js 앞붙임 (격리 APP_DIR)."""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "scripts"))
import env_isolation
env_isolation.bootstrap()

import http.client
import json
import os
import shutil
import socket
import tempfile
import unittest

from core import storage_migration as sm


def clean():
    for path in (sm.EXPORT_PATH, sm.IMPORTED_PATH, sm.EXPORT_PATH + ".tmp"):
        if os.path.exists(path):
            os.remove(path)


class Base(unittest.TestCase):
    def setUp(self):
        clean()
        self.addCleanup(clean)


class TestExport(Base):
    def test_save_and_load_roundtrip(self):
        items = {"md_viewer_content": "# 제목\n본문 😀", "js_runner_code": "console.log(1)", "empty": ""}
        self.assertEqual(sm.save_export(items, "http://localhost:8000"), {"written": True, "keys": 3})
        data = sm.load_export()
        self.assertEqual(data["items"], items)
        self.assertEqual(data["origin"], "http://localhost:8000")
        self.assertEqual(data["version"], sm.FORMAT_VERSION)
        self.assertFalse(os.path.exists(sm.EXPORT_PATH + ".tmp"))

    def test_same_content_is_not_rewritten(self):
        sm.save_export({"a": "1"})
        mtime = os.stat(sm.EXPORT_PATH).st_mtime_ns
        self.assertEqual(sm.save_export({"a": "1"}), {"written": False, "keys": 1})
        self.assertEqual(os.stat(sm.EXPORT_PATH).st_mtime_ns, mtime)
        self.assertTrue(sm.save_export({"a": "2"})["written"])

    def test_invalid_items_are_rejected_and_nothing_is_written(self):
        for items in ([], "x", {"a": 1}, {"": "x"}, {"k" * 2000: "x"}, {1: "x"}, None):
            with self.assertRaises(sm.StorageMigrationError, msg=repr(items)):
                sm.save_export(items)
        self.assertFalse(os.path.exists(sm.EXPORT_PATH))

    def test_size_cap(self):
        old = sm.MAX_EXPORT_BYTES
        sm.MAX_EXPORT_BYTES = 100
        try:
            with self.assertRaises(sm.StorageMigrationError):
                sm.save_export({"a": "x" * 200})
        finally:
            sm.MAX_EXPORT_BYTES = old

    def test_corrupt_or_foreign_files_are_ignored(self):
        os.makedirs(sm.MIGRATION_DIR, exist_ok=True)
        for content in ("{ not json", "[1]", json.dumps({"version": 99, "items": {"a": "b"}}), json.dumps({"version": 1, "items": {"a": 1}})):
            with open(sm.EXPORT_PATH, "w", encoding="utf-8") as f:
                f.write(content)
            self.assertIsNone(sm.load_export(), content)
            self.assertIsNone(sm.pending_import())
            self.assertEqual(sm.bridge_prefix(), "")


class TestImportState(Base):
    def test_nothing_pending_without_export(self):
        self.assertIsNone(sm.pending_import())
        self.assertEqual(sm.bridge_prefix(), "")

    def test_pending_until_marked_then_never_again(self):
        sm.save_export({"md_viewer_content": "x"})
        self.assertEqual(sm.pending_import(), {"md_viewer_content": "x"})
        prefix = sm.bridge_prefix()
        self.assertTrue(prefix.startswith("window.__UT_LS_IMPORT="))
        self.assertTrue(prefix.endswith(";\n"))
        self.assertEqual(json.loads(prefix[len("window.__UT_LS_IMPORT="):-2]), {"md_viewer_content": "x"})
        record = sm.mark_imported(1, 0)
        self.assertEqual((record["applied"], record["skipped"], record["export_keys"]), (1, 0, 1))
        self.assertTrue(sm.import_done())
        self.assertIsNone(sm.pending_import())
        self.assertEqual(sm.bridge_prefix(), "")
        sm.save_export({"md_viewer_content": "newer"})   # 가져온 뒤 Eel 에서 바뀌어도 다시 가져오지 않는다
        self.assertEqual(sm.bridge_prefix(), "")

    def test_empty_export_is_not_pending(self):
        sm.save_export({})
        self.assertIsNone(sm.pending_import())

    def test_prefix_is_ascii_safe_javascript(self):
        tricky = {"k": '</script><script>alert(1)</script>\u2028\u2029"\\한글'}
        sm.save_export(tricky)
        prefix = sm.bridge_prefix()
        self.assertTrue(prefix.isascii())
        self.assertNotIn("</script>", prefix)
        self.assertEqual(json.loads(prefix[len("window.__UT_LS_IMPORT="):-2]), tricky)

    def test_mark_accepts_odd_counts(self):
        self.assertEqual(sm.mark_imported(None, "3")["skipped"], 3)


class TestRpc(Base):
    def test_mark_rpc_and_export_rpc_removed(self):
        import services.settings_service as ss
        # Eel 모드의 내보내기 RPC 는 Task 19 에서 제거. 이미 있는 내보내기 파일은 계속 가져올 수 있다.
        self.assertFalse(hasattr(ss, "export_local_storage"))
        sm.save_export({"a": "1"}, "http://localhost:8000")
        self.assertEqual(sm.load_export()["items"], {"a": "1"})
        self.assertEqual(ss.mark_local_storage_imported(1, 0)["status"], "success")
        self.assertTrue(sm.import_done())


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class TestBridgePrefix(Base):
    def setUp(self):
        super().setUp()
        from core.http_server import HttpServer
        self.web = tempfile.mkdtemp(prefix="lsweb-")
        self.addCleanup(shutil.rmtree, self.web, True)
        os.makedirs(os.path.join(self.web, "js"))
        with open(os.path.join(self.web, "js", "eel_bridge.js"), "w", encoding="utf-8") as f:
            f.write("/*bridge*/")
        self.srv = HttpServer(web_dir=self.web, settings_path=os.path.join(self.web, "s.json"), port_start=free_port(), port_span=1)
        self.port = self.srv.start()
        self.addCleanup(self.srv.stop)

    def eel_js(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("GET", "/eel.js", headers={"Host": f"127.0.0.1:{self.port}"})
        body = conn.getresponse().read().decode("ascii")
        conn.close()
        return body

    def test_prefix_only_while_pending(self):
        self.assertNotIn("__UT_LS_IMPORT", self.eel_js())
        sm.save_export({"md_viewer_content": "from eel"})
        body = self.eel_js()
        self.assertIn('window.__UT_LS_IMPORT={"md_viewer_content":"from eel"};', body)
        self.assertTrue(body.endswith("/*bridge*/"))
        self.assertLess(body.index("__UT_RPC_NAMES"), body.index("__UT_LS_IMPORT"))
        sm.mark_imported(1, 0)
        self.assertNotIn("__UT_LS_IMPORT", self.eel_js())


if __name__ == "__main__":
    unittest.main()
