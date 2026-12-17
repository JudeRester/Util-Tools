"""
tests/test_webview_orphans.py: core/webview_orphans.py
- 일치 규칙(정규화된 --user-data-dir 정확 일치), 고아 판정, 종료 폴백(가짜 프로세스 목록)
- 실제 WebView2: 호스트를 강제 종료해 남은 브라우저 프로세스를 정리하고, 다른 프로필의 살아 있는 WebView2 는 건드리지 않는지
"""
import os as _os
import sys as _sys
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _os.path.join(_ROOT, "scripts"))
import env_isolation
env_isolation.bootstrap()

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from core import webview_orphans as wo

PROFILE = os.path.join(tempfile.gettempdir(), "ut-orphan-profile", "webview_profile")


def wv(pid, ppid, udd, kind=None):
    cmd = f'"C:\\Program Files (x86)\\Microsoft\\EdgeWebView\\Application\\msedgewebview2.exe" --embedded-browser-webview=1 --user-data-dir="{udd}" --noerrdialogs'
    if kind:
        cmd += f" --type={kind}"
    return {"pid": pid, "ppid": ppid, "name": "msedgewebview2.exe", "cmdline": cmd}


def other(pid, ppid=1, name="python.exe"):
    return {"pid": pid, "ppid": ppid, "name": name, "cmdline": ""}


class TestMatching(unittest.TestCase):
    def test_user_data_dir_parsing(self):
        self.assertEqual(wo.user_data_dir('x --user-data-dir="C:\\A B\\EBWebView" --y'), "C:\\A B\\EBWebView")
        self.assertEqual(wo.user_data_dir("x --user-data-dir=C:\\A\\EBWebView --y"), "C:\\A\\EBWebView")
        self.assertEqual(wo.user_data_dir('x --USER-DATA-DIR="C:\\A"'), "C:\\A")
        self.assertIsNone(wo.user_data_dir("x --other=1"))
        self.assertIsNone(wo.user_data_dir(""))

    def test_exact_normalized_match_only(self):
        for udd in (os.path.join(PROFILE, "EBWebView"), PROFILE, PROFILE.upper(), PROFILE.replace("\\", "/") + "/EBWebView",
                    PROFILE + "\\", os.path.join(PROFILE, "x", "..", "EBWebView")):
            self.assertTrue(wo.uses_profile(wv(1, 2, udd), PROFILE), udd)
        for udd in (PROFILE + "2", PROFILE + "2\\EBWebView", os.path.dirname(PROFILE), os.path.join(PROFILE, "EBWebView", "Default"),
                    os.path.join(os.path.dirname(PROFILE), "browser_profile")):
            self.assertFalse(wo.uses_profile(wv(1, 2, udd), PROFILE), udd)

    def test_only_msedgewebview2_is_considered(self):
        proc = wv(1, 2, PROFILE)
        proc["name"] = "msedge.exe"
        self.assertFalse(wo.uses_profile(proc, PROFILE))
        proc["name"] = "MsEdgeWebView2.EXE"
        self.assertTrue(wo.uses_profile(proc, PROFILE))


class TestFindOrphans(unittest.TestCase):
    def test_browser_of_a_dead_host_is_an_orphan_root_and_its_children_are_not_listed(self):
        udd = os.path.join(PROFILE, "EBWebView")
        procs = [wv(100, 9999, udd), wv(101, 100, udd, "renderer"), wv(102, 100, udd, "gpu-process")]
        self.assertEqual(wo.find_orphans(procs, PROFILE), [100])

    def test_browser_of_a_live_host_is_left_alone(self):
        udd = os.path.join(PROFILE, "EBWebView")
        procs = [other(50), wv(100, 50, udd), wv(101, 100, udd, "renderer")]
        self.assertEqual(wo.find_orphans(procs, PROFILE), [])

    def test_children_whose_browser_already_died_are_roots(self):
        udd = os.path.join(PROFILE, "EBWebView")
        self.assertEqual(wo.find_orphans([wv(101, 100, udd, "renderer"), wv(102, 100, udd, "utility")], PROFILE), [101, 102])

    def test_other_profiles_and_processes_are_never_selected(self):
        procs = [wv(200, 9999, "C:\\Users\\x\\AppData\\Local\\Microsoft\\Edge\\User Data"),
                 wv(201, 9999, os.path.join(PROFILE + "_other", "EBWebView")),
                 other(202, 9999, "msedge.exe"), other(203, 9999)]
        self.assertEqual(wo.find_orphans(procs, PROFILE), [])

    def test_cleanup_kills_each_root_once(self):
        udd = os.path.join(PROFILE, "EBWebView")
        procs = [wv(100, 9999, udd), wv(101, 100, udd, "renderer"), wv(300, 9998, udd)]
        killed = []
        self.assertEqual(wo.cleanup_orphans(PROFILE, lister=lambda: procs, killer=lambda pid: killed.append(pid) or True), [100, 300])
        self.assertEqual(killed, [100, 300])

    def test_failed_kills_are_not_reported(self):
        procs = [wv(100, 9999, PROFILE)]
        self.assertEqual(wo.cleanup_orphans(PROFILE, lister=lambda: procs, killer=lambda pid: False), [])


class TestCleanupAfterExit(unittest.TestCase):
    def test_nothing_to_do_when_webview_already_exited(self):
        killed = []
        result = wo.cleanup_after_exit(PROFILE, owner_pid=10, lister=lambda: [other(10)], killer=killed.append, sleep=lambda s: None)
        self.assertEqual((result, killed), ([], []))

    def test_waits_and_does_not_kill_when_webview_exits_in_time(self):
        udd = os.path.join(PROFILE, "EBWebView")
        snapshots = [[other(10), wv(100, 10, udd)], [other(10), wv(100, 10, udd)], [other(10)]]
        calls = {"n": 0}

        def lister():
            snap = snapshots[min(calls["n"], len(snapshots) - 1)]
            calls["n"] += 1
            return snap
        killed = []
        result = wo.cleanup_after_exit(PROFILE, owner_pid=10, wait_seconds=5, lister=lister, killer=killed.append, sleep=lambda s: None)
        self.assertEqual((result, killed), ([], []))

    def test_kills_only_our_leftover_after_the_wait(self):
        udd = os.path.join(PROFILE, "EBWebView")
        procs = [other(10), wv(100, 10, udd), wv(101, 100, udd, "renderer"), other(20), wv(200, 20, udd)]
        killed = []
        t = time.monotonic()
        result = wo.cleanup_after_exit(PROFILE, owner_pid=10, wait_seconds=0.3, poll_seconds=0.05, lister=lambda: procs,
                                       killer=lambda pid: killed.append(pid) or True)
        self.assertGreaterEqual(time.monotonic() - t, 0.25)
        self.assertEqual((result, killed), ([100], [100]))     # 다른 호스트(20)의 브라우저(200)는 건드리지 않는다


PROBE_HOST = r"""
import sys, time, webview
w = webview.create_window("orphan-host", html="<h1>host</h1>")
webview.start(private_mode=False, storage_path=sys.argv[1])
"""


def suspend(pid):
    import ctypes
    PROCESS_SUSPEND_RESUME = 0x0800
    handle = ctypes.windll.kernel32.OpenProcess(PROCESS_SUSPEND_RESUME, False, pid)
    if handle:
        try:
            ctypes.windll.ntdll.NtSuspendProcess(handle)
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)


def webview_pids(profile_dir):
    return sorted(p["pid"] for p in wo.list_processes() if wo.uses_profile(p, profile_dir))


@unittest.skipUnless(sys.platform == "win32", "Windows 전용")
class TestRealWebView2(unittest.TestCase):
    def start_host(self, profile):
        proc = subprocess.Popen([sys.executable, "-c", PROBE_HOST, profile], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: (proc.poll() is None and subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True), proc.wait(10)))
        deadline = time.time() + 60
        while time.time() < deadline and not webview_pids(profile):
            time.sleep(0.5)
        return proc

    def test_orphan_is_cleaned_and_a_live_app_with_another_profile_is_untouched(self):
        root = tempfile.mkdtemp(prefix="ut-orphan-")
        self.addCleanup(shutil.rmtree, root, True)
        orphan_profile, live_profile = os.path.join(root, "a", "webview_profile"), os.path.join(root, "b", "webview_profile")
        orphan_host = self.start_host(orphan_profile)
        live_host = self.start_host(live_profile)
        self.assertTrue(webview_pids(orphan_profile), "WebView2 가 뜨지 않았다")
        live_before = webview_pids(live_profile)
        self.assertTrue(live_before)

        # 실제 사례처럼 WebView2 가 멈춘 상태를 만든다(일시 정지). 정상 WebView2 는 호스트가 죽으면 1초 안에 스스로 끝나므로
        # 멈춘 경우에만 고아로 남는다. 그다음 호스트만 강제 종료(/T 없음)한다.
        for pid in webview_pids(orphan_profile):
            suspend(pid)
        subprocess.run(["taskkill", "/PID", str(orphan_host.pid), "/F"], capture_output=True)
        orphan_host.wait(10)
        time.sleep(1.0)
        self.assertTrue(webview_pids(orphan_profile), "고아가 남지 않아 시나리오를 만들 수 없다")

        # 살아 있는 앱의 프로필로 정리하면 아무것도 하지 않는다
        self.assertEqual(wo.cleanup_orphans(live_profile), [])
        killed = wo.cleanup_orphans(orphan_profile)
        self.assertTrue(killed)
        deadline = time.time() + 10
        while time.time() < deadline and webview_pids(orphan_profile):
            time.sleep(0.3)
        self.assertEqual(webview_pids(orphan_profile), [])
        self.assertEqual(webview_pids(live_profile), live_before)
        self.assertIsNone(live_host.poll())


if __name__ == "__main__":
    unittest.main()
