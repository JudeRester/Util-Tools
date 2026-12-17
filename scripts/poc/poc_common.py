"""
scripts/poc/poc_common.py
Task 13 PoC 공용 도구. 앱 코드(core/services)를 임포트하지 않으며 실제 data/ 를 건드리지 않는다.
- 프로세스 트리 계측(PowerShell CIM): 이 프로세스의 자손만 센다. 다른 앱의 msedgewebview2.exe 는 세지도 건드리지도 않는다.
- 창 열거/WM_CLOSE: 이 프로세스가 만든 네이티브 대화상자를 자동으로 닫는다.
- 스레드 WSGI(Bottle) 서버: gevent 없이 동작하는지 확인하는 용도.
"""
import ctypes
import ctypes.wintypes as wt
import json
import os
import subprocess
import sys
import threading
import time
from socketserver import ThreadingMixIn
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

# gevent 가 어디서든 임포트되면 즉시 실패하게 막는다(제거 가능성 검증).
sys.modules["gevent"] = None

RESULT_PREFIX = "POC_RESULT "


def emit_result(data):
    print(RESULT_PREFIX + json.dumps(data, ensure_ascii=False), flush=True)


# ---------------------------------------------------------------------------
# 프로세스 계측
# ---------------------------------------------------------------------------
def list_processes():
    command = ("Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name,WorkingSetSize | "
               "ConvertTo-Json -Compress")
    out = subprocess.run(["powershell", "-NoProfile", "-Command", command], capture_output=True, text=True,
                         encoding="utf-8", errors="replace").stdout
    data = json.loads(out)
    return data if isinstance(data, list) else [data]


def descendants(root_pid, processes=None):
    processes = processes if processes is not None else list_processes()
    children = {}
    for p in processes:
        children.setdefault(p["ParentProcessId"], []).append(p)
    found, stack = [], [root_pid]
    while stack:
        for child in children.get(stack.pop(), []):
            found.append(child)
            stack.append(child["ProcessId"])
    return found


def measure_tree(label=""):
    """현재 프로세스와 자손의 개수/작업 집합(MB). WebView2 프로세스는 따로 센다."""
    processes = list_processes()
    me = os.getpid()
    mine = next((p for p in processes if p["ProcessId"] == me), None)
    tree = descendants(me, processes)
    webview = [p for p in tree if str(p["Name"]).lower() == "msedgewebview2.exe"]
    return {
        "label": label,
        "python_ws_mb": round((mine or {}).get("WorkingSetSize", 0) / 1048576, 1),
        "descendant_count": len(tree),
        "webview2_count": len(webview),
        "webview2_ws_mb": round(sum(p["WorkingSetSize"] for p in webview) / 1048576, 1),
        "other_descendants": sorted({p["Name"] for p in tree if p not in webview and p["Name"].lower() not in ("powershell.exe", "conhost.exe")}),
        "webview2_pids": [p["ProcessId"] for p in webview],
    }


# ---------------------------------------------------------------------------
# 네이티브 창
# ---------------------------------------------------------------------------
user32 = ctypes.windll.user32
WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
WM_CLOSE = 0x0010


def windows_of_pid(pid):
    found = []

    def callback(hwnd, _):
        owner = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and user32.IsWindowVisible(hwnd):
            cls, title = ctypes.create_unicode_buffer(256), ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, cls, 256)
            user32.GetWindowTextW(hwnd, title, 256)
            found.append({"hwnd": hwnd, "class": cls.value, "title": title.value})
        return True

    user32.EnumWindows(WNDENUMPROC(callback), 0)
    return found


def close_native_dialogs(pid, wait_seconds=2.5, deadline=10.0):
    """이 프로세스의 '#32770'(공용 대화상자) 창을 찾아 WM_CLOSE 를 보낸다. 찾은 창 정보를 돌려준다."""
    time.sleep(wait_seconds)
    start = time.time()
    while time.time() - start < deadline:
        dialogs = [w for w in windows_of_pid(pid) if w["class"] == "#32770"]
        if dialogs:
            for w in dialogs:
                user32.PostMessageW(w["hwnd"], WM_CLOSE, 0, 0)
            return [{"class": w["class"], "title": w["title"]} for w in dialogs]
        time.sleep(0.3)
    return []


# ---------------------------------------------------------------------------
# 스레드 WSGI 서버
# ---------------------------------------------------------------------------
class _ThreadedServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True


class _QuietHandler(WSGIRequestHandler):
    def log_message(self, *args, **kwargs):
        pass


def start_wsgi(app, host="127.0.0.1", port=0):
    server = make_server(host, port, app, _ThreadedServer, _QuietHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1]
