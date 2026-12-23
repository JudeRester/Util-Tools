"""
scripts/test_app_webview2_functional.py
실제 앱(`python main.py --mode=webview2`)을 띄워 Task 16 완료 조건을 확인한다.

  격리: 임시 APP_DIR(UTILTOOLS_APP_DIR), 별도 인스턴스 이름(UTILTOOLS_INSTANCE_NAME, 세마포어와 "창 열기" 이벤트 모두).
        실행 중인 실제 앱과 data/app.db 는 건드리지 않는다. 창 개수는 이 스크립트가 띄운 프로세스 트리의 창만 센다.
  조작: 테스트 모드 전용 WebView2 원격 디버깅(UTILTOOLS_WEBVIEW_DEBUG_PORT)으로 페이지 JS 를 실행하고(restart_app, shutdown_app),
        메인 창 닫기는 WM_CLOSE 로 한다.

시나리오
  1. 시작: 메인 창 1개 + 위젯 1개, eel 미로드, 브리지/RPC/모듈 동작
  1b. 파일 대화상자(WinForms): 페이지에서 RPC 로 연 열기/폴더 대화상자가 앱 프로세스에 제목대로 뜨고, 열려 있는 동안에도
      다른 RPC 가 응답하며, 닫으면 cancelled 를 돌려준다(tkinter 미사용)
  2. 두 번째 실행: 바로 끝나고 메인 창이 늘지 않음
  3. 메인 창 닫기: 앱 유지(위젯이 수명 소유자) → 두 번째 실행이 메인 창을 다시 만듦
  4. 재시작(restart_app): 기존 프로세스 종료 후 새 프로세스. 어느 순간에도 메인 창 2개 이상 없음, 같은 포트, localStorage 유지
  5. 위젯 끄고 종료(shutdown_app) → 다시 시작: 위젯 없음, 숨김 앵커로 앱 유지, 메인 닫기 후 재생성.
     시작 전에 Eel 모드 스냅샷을 두면 새 앱이 빈 키만 가져오고 완료를 기록한다(localStorage 이전)
  6. 종료: 프로세스와 그 프로세스의 msedgewebview2.exe 가 모두 사라짐. 정상 종료에서는 WebView2 강제 종료 폴백이 쓰이지 않음
  7. 고아 정리: WebView2 를 멈추게(일시 정지) 한 뒤 앱만 강제 종료 → 다음 시작 때 남은 WebView2 가 정리되고 앱이 정상 동작
종료 코드 0 통과, 1 실패. 마지막 줄 `RESULT {json}`.

패키징 검증: UTILTOOLS_E2E_EXE=<dist\\UtilTools\\UtilTools.exe> 를 주면 main.py 대신 그 exe 를 띄운다(같은 시나리오).
"""
import ctypes
import ctypes.wintypes as wt
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import env_isolation  # noqa: E402

APP_DIR = env_isolation.bootstrap(prefix="utiltools-e2e-")
sys.path.insert(0, ROOT)
from core.paths import APP_SETTINGS_PATH, WIDGET_CONFIG_PATH  # noqa: E402

APP_EXE = os.environ.get("UTILTOOLS_E2E_EXE", "").strip()
APP_PROCESS_NAME = os.path.basename(APP_EXE).lower() if APP_EXE else "python.exe"


def expected_module_count():
    """소스 실행은 23개. exe 는 빌드 프로필마다 다르므로 번들에 들어간 manifest 수를 기준으로 한다."""
    if not APP_EXE:
        return 23
    modules_dir = os.path.join(os.path.dirname(APP_EXE), "_internal", "modules")
    return sum(1 for name in os.listdir(modules_dir) if os.path.isfile(os.path.join(modules_dir, name, "manifest.json")))

MAIN_TITLE = "Utility Toolkit"
WIDGET_TITLE = "UtilTools_EdgeWidget"
ANCHOR_TITLE = "UtilTools_LifetimeAnchor"

checks = []
known_pids = set()
procs = []
logs = []
user32 = ctypes.windll.user32
WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)


def check(name, ok, detail=""):
    checks.append({"name": name, "ok": bool(ok), "detail": str(detail)[:300]})
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail != "" else ""), flush=True)
    return ok


def wait_until(predicate, timeout=30.0, interval=0.1):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            last = predicate()
            if last:
                return last
        except Exception:
            pass
        time.sleep(interval)
    return last


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ---------------------------------------------------------------------------
# 프로세스/창
# ---------------------------------------------------------------------------
def list_processes():
    cmd = "Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name | ConvertTo-Json -Compress"
    out = subprocess.run(["powershell", "-NoProfile", "-Command", cmd], capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
    data = json.loads(out)
    return data if isinstance(data, list) else [data]


def refresh_known(processes=None):
    """이 스크립트가 띄운 앱과 그 자손(재시작으로 뜬 새 앱 포함)을 추적한다."""
    processes = processes if processes is not None else list_processes()
    changed = True
    while changed:
        changed = False
        for p in processes:
            if p["ParentProcessId"] in known_pids and p["ProcessId"] not in known_pids and str(p["Name"]).lower() == APP_PROCESS_NAME:
                known_pids.add(p["ProcessId"])
                changed = True
    return processes


def alive_app_pids():
    processes = refresh_known()
    alive = {p["ProcessId"] for p in processes}
    return sorted(pid for pid in known_pids if pid in alive)


def windows_of(pids, title, visible_only=True):
    found = []

    def cb(hwnd, _):
        owner = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value in pids and (not visible_only or user32.IsWindowVisible(hwnd)):
            buf = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, buf, 256)
            if buf.value == title:
                found.append(hwnd)
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return found


def app_windows(title, visible_only=True):
    return windows_of(set(alive_app_pids()), title, visible_only)


def suspend(pid):
    PROCESS_SUSPEND_RESUME = 0x0800
    handle = ctypes.windll.kernel32.OpenProcess(PROCESS_SUSPEND_RESUME, False, pid)
    if handle:
        try:
            ctypes.windll.ntdll.NtSuspendProcess(handle)
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)


def launch(label):
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    log_path = os.path.join(APP_DIR, f"{label}.log")
    log = open(log_path, "w", encoding="utf-8")
    if APP_EXE:
        cmd, cwd = [APP_EXE], os.path.dirname(APP_EXE)
    else:
        cmd, cwd = [sys.executable, os.path.join(ROOT, "main.py"), "--mode=webview2"], ROOT
    proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=log, stderr=subprocess.STDOUT)
    procs.append(proc)
    logs.append(log_path)
    known_pids.add(proc.pid)
    return proc


def read_logs():
    text = []
    for path in logs:
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                text.append(f.read())
        except OSError:
            pass
    return "\n".join(text)


# ---------------------------------------------------------------------------
# CDP
# ---------------------------------------------------------------------------
DEBUG_PORT = free_port()


def targets():
    with urllib.request.urlopen(f"http://127.0.0.1:{DEBUG_PORT}/json/list", timeout=3) as resp:
        return [t for t in json.loads(resp.read()) if t.get("type") == "page"]


def target(path_part):
    return next((t for t in targets() if path_part in t.get("url", "")), None)


def cdp_eval(path_part, expression, timeout=20):
    import websocket
    t = wait_until(lambda: target(path_part), timeout=timeout)
    if not t:
        raise RuntimeError(f"CDP 대상 없음: {path_part}")
    ws = websocket.create_connection(t["webSocketDebuggerUrl"], timeout=timeout, suppress_origin=True)
    try:
        ws.send(json.dumps({"id": 1, "method": "Runtime.evaluate",
                            "params": {"expression": expression, "awaitPromise": True, "returnByValue": True}}))
        deadline = time.time() + timeout
        while time.time() < deadline:
            msg = json.loads(ws.recv())
            if msg.get("id") == 1:
                result = msg.get("result", {})
                if "exceptionDetails" in result:
                    raise RuntimeError(result["exceptionDetails"].get("exception", {}).get("description") or result["exceptionDetails"].get("text"))
                return result.get("result", {}).get("value")
    finally:
        ws.close()
    raise TimeoutError(expression)


def js_ready(path_part):
    return wait_until(lambda: cdp_eval(path_part, "!!(window.eel && window.eel.__isBridge && document.readyState === 'complete')", timeout=5), timeout=40)


# ---------------------------------------------------------------------------
# 시나리오
# ---------------------------------------------------------------------------
class MainWindowMonitor:
    """재시작 동안 메인 창 개수를 50ms 마다 기록한다(창 중복 검사)."""

    def __init__(self):
        self.max_count = 0
        self.samples = 0
        self._stop = threading.Event()
        self._pids = set()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        last_refresh = 0
        while not self._stop.is_set():
            if time.time() - last_refresh > 0.5:
                try:
                    self._pids = set(alive_app_pids())
                except Exception:
                    pass
                last_refresh = time.time()
            count = len(windows_of(set(known_pids), MAIN_TITLE))
            self.max_count = max(self.max_count, count)
            self.samples += 1
            time.sleep(0.05)

    def start(self):
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._thread.join(2)


def second_instance(label):
    proc = launch(label)
    try:
        code = proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        code = None
    return code


def scenario():
    os.environ["UTILTOOLS_WEBVIEW_DEBUG_PORT"] = str(DEBUG_PORT)
    check("격리: 임시 APP_DIR 과 테스트 인스턴스 이름", APP_DIR.startswith(tempfile.gettempdir()) and os.environ.get("UTILTOOLS_INSTANCE_NAME", "").startswith("test-"),
          f"{APP_DIR}, {os.environ.get('UTILTOOLS_INSTANCE_NAME')}")

    # 1. 시작
    launch("app1")
    check("메인 창이 뜬다", wait_until(lambda: len(app_windows(MAIN_TITLE)) == 1, timeout=60), alive_app_pids())
    check("위젯 창이 뜬다", wait_until(lambda: len(app_windows(WIDGET_TITLE)) == 1, timeout=30))
    check("위젯이 있으면 앵커 창은 없다", len(app_windows(ANCHOR_TITLE, visible_only=False)) == 0)
    check("메인 페이지: eel 브리지 준비", js_ready("/index.html"))
    check("위젯 페이지: eel 브리지 준비", js_ready("/widget.html"))
    log_text = wait_until(lambda: "eel" in read_logs() and read_logs(), timeout=10) or read_logs()
    check("webview2 모드에서 eel 이 로드되지 않음(시작 로그)", "webview2" in log_text and "eel 로드됨: False" in log_text,
          next((l for l in log_text.splitlines() if "실행 모드" in l), ""))
    module_count = cdp_eval("/index.html", "eel.get_modules()().then(r => r.data.length)")
    check(f"RPC: get_modules {expected_module_count()}개", module_count == expected_module_count(), module_count)
    check("네비게이션이 그려짐", (cdp_eval("/index.html", "document.querySelectorAll('#tab-btn-wrapper .tab-btn').length") or 0) > 3)
    check("위젯: 위젯 API 와 rpc 함수 모두 호출 가능",
          cdp_eval("/widget.html", "pywebview.api.get_state().then(s => typeof s === 'object')") is True
          and cdp_eval("/widget.html", "eel.get_session_token()().then(t => t.length)") == 32)
    with open(APP_SETTINGS_PATH, encoding="utf-8") as f:
        port_before = json.load(f).get("http_port")
    check("HTTP 포트가 18760 대역이고 저장됨", isinstance(port_before, int) and 18760 <= port_before < 18800, port_before)
    cdp_eval("/index.html", "localStorage.setItem('ut_e2e', 'kept'); true")

    # 1b. 파일 대화상자
    for rpc_name, title in (("select_file_dialog", "실행할 프로그램/파일 선택"), ("select_folder_dialog", "숏컷으로 등록할 폴더 선택")):
        cdp_eval("/index.html", f"window.__dlg = null; eel.{rpc_name}()().then(r => {{ window.__dlg = r; }}); true")
        dialog = wait_until(lambda: (windows_of(set(alive_app_pids()), title, visible_only=True) or [None])[0], timeout=20)
        check(f"대화상자({rpc_name}): 앱 프로세스에 제목대로 뜬다", bool(dialog), title)
        if dialog:
            klass = ctypes.create_unicode_buffer(64)
            user32.GetClassNameW(dialog, klass, 64)
            check(f"대화상자({rpc_name}): Windows 공용 대화상자(#32770)", klass.value == "#32770", klass.value)
            check(f"대화상자({rpc_name}): 열려 있는 동안 다른 RPC 응답", cdp_eval("/index.html", "eel.get_session_token()().then(t => t.length)", timeout=10) == 32)
            user32.PostMessageW(dialog, 0x0010, 0, 0)
        result = wait_until(lambda: cdp_eval("/index.html", "window.__dlg", timeout=5), timeout=20)
        check(f"대화상자({rpc_name}): 닫으면 cancelled", isinstance(result, dict) and result.get("status") == "cancelled", result)
    check("앱 로그에 tkinter 언급 없음", "tkinter" not in read_logs().lower())

    # 2. 두 번째 실행
    code = second_instance("second1")
    check("두 번째 실행은 바로 끝난다", code == 0, code)
    time.sleep(1.0)
    check("두 번째 실행 후에도 메인 창 1개", len(app_windows(MAIN_TITLE)) == 1)

    # 3. 메인 창 닫기 → 앱 유지 → 두 번째 실행으로 다시 열기
    hwnd = app_windows(MAIN_TITLE)[0]
    user32.PostMessageW(hwnd, 0x0010, 0, 0)   # WM_CLOSE
    check("메인 창 닫힘", wait_until(lambda: len(app_windows(MAIN_TITLE)) == 0, timeout=15))
    time.sleep(1.5)
    check("메인 창을 닫아도 앱 프로세스 유지(위젯이 수명 소유자)", len(alive_app_pids()) == 1 and len(app_windows(WIDGET_TITLE)) == 1)
    code = second_instance("second2")
    check("두 번째 실행이 메인 창을 다시 만든다", code == 0 and wait_until(lambda: len(app_windows(MAIN_TITLE)) == 1, timeout=20))
    check("다시 만든 메인 창에서도 브리지 동작", js_ready("/index.html"))
    time.sleep(1.0)
    check("다시 연 뒤에도 메인 창 1개", len(app_windows(MAIN_TITLE)) == 1)

    # 4. 재시작
    old_pids = set(alive_app_pids())
    monitor = MainWindowMonitor()
    monitor.start()
    try:
        cdp_eval("/index.html", "eel.restart_app()().then(r => r.status)", timeout=10)
    except Exception:
        pass   # 재시작으로 연결이 끊길 수 있다
    gone = wait_until(lambda: not (set(alive_app_pids()) & old_pids), timeout=40)
    check("재시작: 기존 프로세스 종료", gone)
    new_pids = wait_until(lambda: [p for p in alive_app_pids() if p not in old_pids], timeout=40)
    check("재시작: 새 프로세스 시작", bool(new_pids), new_pids)
    check("재시작: 새 메인 창 1개", wait_until(lambda: len(app_windows(MAIN_TITLE)) == 1, timeout=60))
    check("재시작 후 브리지 준비", js_ready("/index.html"))
    time.sleep(2.0)
    monitor.stop()
    check("재시작 동안 메인 창이 2개 이상인 순간이 없음", monitor.max_count <= 1, f"최대 {monitor.max_count}, 표본 {monitor.samples}")
    check("재시작 후 위젯 1개", len(app_windows(WIDGET_TITLE)) == 1)
    with open(APP_SETTINGS_PATH, encoding="utf-8") as f:
        port_after = json.load(f).get("http_port")
    check("재시작 후 같은 HTTP 포트", port_after == port_before, f"{port_before} -> {port_after}")
    check("재시작 후 localStorage 유지(같은 origin, 영구 프로필)", cdp_eval("/index.html", "localStorage.getItem('ut_e2e')") == "kept")

    # 5. 위젯 끄고 종료 → 다시 시작
    widget_config = {}
    if os.path.exists(WIDGET_CONFIG_PATH):
        with open(WIDGET_CONFIG_PATH, encoding="utf-8") as f:
            widget_config = json.load(f)
    widget_config["enabled"] = False
    with open(WIDGET_CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(widget_config, f)
    before = set(alive_app_pids())
    try:
        cdp_eval("/index.html", "eel.shutdown_app()().then(r => r.status)", timeout=10)
    except Exception:
        pass
    check("종료(shutdown_app): 프로세스 종료", wait_until(lambda: not (set(alive_app_pids()) & before), timeout=40))
    check("종료 후 메인/위젯 창 없음", not windows_of(set(known_pids), MAIN_TITLE) and not windows_of(set(known_pids), WIDGET_TITLE))

    from core import storage_migration
    storage_migration.save_export({"ut_e2e": "eel-value", "ut_e2e_from_eel": "# Eel 에서 온 값"}, "http://localhost:8000")
    launch("app2")
    check("위젯 꺼짐: 메인 창이 뜬다", wait_until(lambda: len(app_windows(MAIN_TITLE)) == 1, timeout=60))
    js_ready("/index.html")
    check("localStorage 이전: 빈 키는 Eel 값으로 채움", cdp_eval("/index.html", "localStorage.getItem('ut_e2e_from_eel')") == "# Eel 에서 온 값")
    check("localStorage 이전: 이미 있던 값은 유지", cdp_eval("/index.html", "localStorage.getItem('ut_e2e')") == "kept")
    check("localStorage 이전: 완료 기록", wait_until(storage_migration.import_done, timeout=15))
    time.sleep(2.0)
    check("위젯 꺼짐: 위젯 창 없음", len(app_windows(WIDGET_TITLE, visible_only=False)) == 0)
    check("위젯 꺼짐: 숨김 앵커 창 1개", len(app_windows(ANCHOR_TITLE, visible_only=False)) == 1 and len(app_windows(ANCHOR_TITLE)) == 0)
    js_ready("/index.html")
    user32.PostMessageW(app_windows(MAIN_TITLE)[0], 0x0010, 0, 0)
    check("위젯 꺼짐: 메인 창 닫힘", wait_until(lambda: len(app_windows(MAIN_TITLE)) == 0, timeout=15))
    time.sleep(1.5)
    check("위젯 꺼짐: 메인을 닫아도 앱 유지(앵커가 수명 소유자)", len(alive_app_pids()) == 1)
    code = second_instance("second3")
    check("위젯 꺼짐: 두 번째 실행이 메인 창을 다시 만든다", code == 0 and wait_until(lambda: len(app_windows(MAIN_TITLE)) == 1, timeout=20))

    # 6. 종료와 잔존 프로세스
    js_ready("/index.html")
    before = set(alive_app_pids())
    try:
        cdp_eval("/index.html", "eel.shutdown_app()().then(r => r.status)", timeout=10)
    except Exception:
        pass
    check("최종 종료: 프로세스 종료", wait_until(lambda: not (set(alive_app_pids()) & before), timeout=40))
    time.sleep(6)
    residue = [p for p in list_processes() if p["ParentProcessId"] in known_pids and str(p["Name"]).lower() == "msedgewebview2.exe"]
    check("종료 6초 후 앱이 띄운 msedgewebview2.exe 잔존 0", not residue, [p["ProcessId"] for p in residue])
    text = read_logs()
    check("정상 종료에서는 WebView2 강제 종료 폴백이 쓰이지 않음", "종료 후 남은 WebView2" not in text)

    # 7. 멈춘 WebView2 고아 정리
    launch("app3")
    check("고아 시나리오: 앱 시작", wait_until(lambda: len(app_windows(MAIN_TITLE)) == 1, timeout=60))
    js_ready("/index.html")
    host = alive_app_pids()
    stuck = [p["ProcessId"] for p in list_processes() if p["ParentProcessId"] in host and str(p["Name"]).lower() == "msedgewebview2.exe"]
    check("고아 시나리오: 앱의 WebView2 브라우저 확인", bool(stuck), stuck)
    for pid in stuck:
        suspend(pid)
    for pid in host:
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True)
    wait_until(lambda: not alive_app_pids(), timeout=15)
    time.sleep(2)
    alive = {p["ProcessId"] for p in list_processes()}
    check("고아 시나리오: 호스트가 죽어도 멈춘 WebView2 는 남는다", any(pid in alive for pid in stuck))
    launch("app4")
    check("고아 정리 후 새 앱의 메인 창이 뜬다", wait_until(lambda: len(app_windows(MAIN_TITLE)) == 1, timeout=60))
    check("고아 정리 후 새 앱의 브리지 동작", js_ready("/index.html"))
    alive = {p["ProcessId"] for p in list_processes()}
    check("남아 있던 WebView2 가 시작 시 정리됨", not any(pid in alive for pid in stuck), [pid for pid in stuck if pid in alive])
    check("시작 시 정리 로그", "남아 있던 WebView2 프로세스 정리" in read_logs())
    before = set(alive_app_pids())
    try:
        cdp_eval("/index.html", "eel.shutdown_app()().then(r => r.status)", timeout=10)
    except Exception:
        pass
    check("고아 시나리오 후 종료", wait_until(lambda: not (set(alive_app_pids()) & before), timeout=40))

    text = read_logs()
    check("앱 로그에 Traceback 없음", "Traceback" not in text, next((l for l in text.splitlines() if "Error" in l), ""))


def cleanup():
    for pid in alive_app_pids():
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
    for p in list_processes():
        if p["ParentProcessId"] in known_pids and str(p["Name"]).lower() == "msedgewebview2.exe":
            subprocess.run(["taskkill", "/PID", str(p["ProcessId"]), "/T", "/F"], capture_output=True)
    for proc in procs:
        try:
            proc.wait(timeout=5)
        except Exception:
            pass


def main():
    try:
        scenario()
    except Exception as exc:  # noqa: BLE001
        check("시나리오가 예외 없이 끝남", False, repr(exc))
    finally:
        leftover = alive_app_pids()
        if leftover:
            check("테스트가 끝날 때 남은 앱 프로세스 없음", False, leftover)
        cleanup()
    failed = [c for c in checks if not c["ok"]]
    print("RESULT " + json.dumps({"failed": len(failed), "total": len(checks), "app_dir": APP_DIR, "failures": failed}, ensure_ascii=False), flush=True)
    if failed:
        tail = read_logs()[-3000:]
        print("---- app log tail ----\n" + tail)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
