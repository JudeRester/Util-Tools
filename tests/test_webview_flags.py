"""tests/test_webview_flags.py: core/webview_flags.py 의 인자 병합과 적용 지점(WindowManager.run, Eel 모드 main)."""
import os as _os
import sys as _sys
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _os.path.join(_ROOT, "scripts"))
import env_isolation
env_isolation.bootstrap()

import os
import re
import unittest

from core import webview_flags as wf

REQ = "--disable-features=ElasticOverscroll,NonBlockingOsClipboardReads"


class TestMerge(unittest.TestCase):
    def test_empty_or_missing_gives_the_required_switch(self):
        for value in (None, "", "   "):
            self.assertEqual(wf.merge_browser_arguments(value), REQ)

    def test_other_arguments_are_kept_in_order(self):
        self.assertEqual(wf.merge_browser_arguments("--foo --bar=1"), "--foo --bar=1 " + REQ)

    def test_existing_disabled_features_are_merged_without_duplicates(self):
        self.assertEqual(wf.merge_browser_arguments("--disable-features=A,NonBlockingOsClipboardReads"),
                         "--disable-features=A,NonBlockingOsClipboardReads,ElasticOverscroll")

    def test_multiple_disable_switches_collapse_into_one(self):
        merged = wf.merge_browser_arguments("--disable-features=A --x --disable-features=B,A")
        self.assertEqual(merged, "--x --disable-features=A,B,ElasticOverscroll,NonBlockingOsClipboardReads")
        self.assertEqual(merged.count("--disable-features="), 1)

    def test_enable_features_is_left_alone(self):
        self.assertEqual(wf.merge_browser_arguments("--enable-features=Foo"), "--enable-features=Foo " + REQ)

    def test_quoted_and_case_variants(self):
        self.assertEqual(wf.merge_browser_arguments('--DISABLE-FEATURES="A,B"'),
                         "--disable-features=A,B,ElasticOverscroll,NonBlockingOsClipboardReads")

    def test_merge_is_idempotent(self):
        once = wf.merge_browser_arguments("--foo --disable-features=A")
        self.assertEqual(wf.merge_browser_arguments(once), once)

    def test_apply_writes_the_environment(self):
        env = {wf.ENV_NAME: "--foo"}
        self.assertEqual(wf.apply(env), "--foo " + REQ)
        self.assertEqual(env[wf.ENV_NAME], "--foo " + REQ)
        self.assertEqual(wf.apply({}), REQ)


class TestApplicationPoints(unittest.TestCase):
    def test_window_manager_run_applies_the_flag_before_webview_start(self):
        from core import window_manager as wmod
        seen = {}

        class FakeWebview:
            settings = {}

            def start(self, **kwargs):
                seen["env"] = os.environ.get(wf.ENV_NAME)

        old = os.environ.pop(wf.ENV_NAME, None)
        try:
            manager = wmod.WindowManager("http://127.0.0.1:1/index.html", object(), lambda w, n: None, webview_module=FakeWebview())
            manager.run(os.path.join(env_isolation.bootstrap(), "data", "wf-profile"))
        finally:
            if old is None:
                os.environ.pop(wf.ENV_NAME, None)
            else:
                os.environ[wf.ENV_NAME] = old
        self.assertIn("NonBlockingOsClipboardReads", seen["env"])
        self.assertIn("ElasticOverscroll", seen["env"])

    def test_main_has_no_second_webview_start_path(self):
        """Eel 모드(main() 안의 webview.start)는 Task 19 에서 제거됐다. 플래그는 WindowManager.run() 한 곳에서만 적용된다."""
        with open(os.path.join(_ROOT, "main.py"), encoding="utf-8") as f:
            source = f.read()
        self.assertNotIn("webview.start(", source)
        self.assertIsNone(re.search(r"^\s*import webview\s*$", source, re.M))


if __name__ == "__main__":
    unittest.main()
