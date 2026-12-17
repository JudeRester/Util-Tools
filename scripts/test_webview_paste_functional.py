"""
scripts/test_webview_paste_functional.py
webview2 모드에서 실제 Ctrl+V 붙여넣기(이미지 → OCR 탭, 텍스트 → 입력란)가 멈추지 않는지 확인한다.

배경: WebView2 159 의 스레드 풀 클립보드 읽기(NonBlockingOsClipboardReads)와 Somansa Privacy-i 의 클립보드 후킹이 만나
WebView2 브라우저 프로세스가 클립보드를 연 채 멈췄다(core/webview_flags.py). 앱은 이 기능을 끄고 시작한다.
이 스크립트는 환경 변수를 직접 설정하지 않고 앱 기본 경로로 띄워, 앱이 플래그를 넣는지와 붙여넣기 결과를 함께 본다.

주의: 실행하면 현재 클립보드 내용이 테스트 이미지/텍스트로 바뀐다. 그래서 unittest discover 에 넣지 않는다.
격리: 임시 APP_DIR, 별도 인스턴스 이름. 실행 중인 실제 앱과 data 는 건드리지 않는다.
종료 코드 0 통과, 1 실패. 마지막 줄 `RESULT {json}`.
"""
import ctypes
import ctypes.wintypes as wt
import json
import os
import re
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
_argv = sys.argv
sys.argv = [sys.argv[0]]
import test_app_webview2_functional as e2e  # noqa: E402  (격리 APP_DIR, 앱 실행/CDP/창 도우미)
sys.argv = _argv
from PIL import Image, ImageDraw, ImageFont  # noqa: E402

ROUNDS = 3
u = ctypes.windll.user32
u.GetOpenClipboardWindow.restype = wt.HWND
check = e2e.check


def clip_holder_pid():
    h = u.GetOpenClipboardWindow()
    if not h:
        return None
    pid = wt.DWORD()
    u.GetWindowThreadProcessId(h, ctypes.byref(pid))
    return pid.value


def set_clipboard(mode, path=""):
    r = subprocess.run(["powershell", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-File",
                        os.path.join(ROOT, "scripts", "clipboard_set.ps1"), mode, path],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    return r.stdout.strip()


def cdp_send(path_part, calls, timeout=15):
    import websocket
    t = e2e.target(path_part)
    ws = websocket.create_connection(t["webSocketDebuggerUrl"], timeout=timeout, suppress_origin=True)
    try:
        for i, (method, params) in enumerate(calls, start=1):
            ws.send(json.dumps({"id": i, "method": method, "params": params}))
            deadline = time.time() + timeout
            while time.time() < deadline:
                if json.loads(ws.recv()).get("id") == i:
                    break
    finally:
        ws.close()


def ctrl_v():
    base = {"modifiers": 2, "key": "v", "code": "KeyV", "windowsVirtualKeyCode": 86, "nativeVirtualKeyCode": 86}
    cdp_send("/index.html", [
        ("Input.dispatchKeyEvent", {"type": "rawKeyDown", "key": "Control", "code": "ControlLeft", "windowsVirtualKeyCode": 17, "modifiers": 2}),
        ("Input.dispatchKeyEvent", dict(base, type="rawKeyDown")),
        ("Input.dispatchKeyEvent", dict(base, type="keyUp")),
        ("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Control", "code": "ControlLeft", "windowsVirtualKeyCode": 17, "modifiers": 0}),
    ])


def snip_png(path):
    img = Image.new("RGB", (1200, 500), "white")
    d = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("malgun.ttf", 34)
    except Exception:
        font = ImageFont.load_default()
    for i in range(8):
        d.text((30, 25 + i * 56), f"Snip {i}: 붙여넣기 OCR 테스트 0123456789", fill="black", font=font)
    img.save(path)


def app_tree():
    app = set(e2e.alive_app_pids())
    return app | {p["ProcessId"] for p in e2e.list_processes() if p["ParentProcessId"] in app}


def clipboard_stuck(seconds=6.0, limit=4.0):
    """seconds 동안 앱(또는 그 WebView2)이 클립보드를 limit 초 넘게 계속 쥐고 있으면 그 PID."""
    deadline = time.time() + seconds
    held_since = None
    tree = app_tree()
    while time.time() < deadline:
        holder = clip_holder_pid()
        if holder in tree:
            held_since = held_since or time.time()
            if time.time() - held_since > limit:
                return holder
        else:
            held_since = None
        time.sleep(0.3)
    return None


def scenario():
    os.environ.pop("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", None)   # 앱이 스스로 플래그를 넣는지 본다
    os.environ["UTILTOOLS_WEBVIEW_DEBUG_PORT"] = str(e2e.DEBUG_PORT)
    e2e.launch("paste")
    check("앱 시작", e2e.wait_until(lambda: len(e2e.app_windows(e2e.MAIN_TITLE)) == 1, timeout=60))
    check("브리지 준비", e2e.js_ready("/index.html"))
    app = e2e.alive_app_pids()
    browsers = [p for p in e2e.list_processes() if p["ParentProcessId"] in app and str(p["Name"]).lower() == "msedgewebview2.exe"]
    cmd = subprocess.run(["powershell", "-NoProfile", "-Command", f"(Get-CimInstance Win32_Process -Filter 'ProcessId={browsers[0]['ProcessId']}').CommandLine"],
                         capture_output=True, text=True, encoding="utf-8", errors="replace").stdout if browsers else ""
    switches = re.findall(r"--disable-features=\S+", cmd)
    check("WebView2 명령줄에 NonBlockingOsClipboardReads 비활성화", any("NonBlockingOsClipboardReads" in s for s in switches), switches)
    check("pywebview 기본(ElasticOverscroll)도 유지", any("ElasticOverscroll" in s for s in switches), switches)

    time.sleep(3)
    ready = e2e.wait_until(lambda: (e2e.cdp_eval("/index.html", "switchTab('ocr'); true", timeout=5) and False) or
                           e2e.cdp_eval("/index.html", "currentActiveTab === 'ocr' && typeof handleOcrBinaryUpload === 'function' && !!ocrState.sessionToken", timeout=5),
                           timeout=60, interval=1.0)
    check("OCR 탭 준비", ready)
    png = os.path.join(e2e.APP_DIR, "snip.png")
    snip_png(png)

    ok_images = 0
    for i in range(ROUNDS):
        set_clipboard("image", png)
        before = e2e.cdp_eval("/index.html", "ocrState.sourceId || ''", timeout=10)
        e2e.cdp_eval("/index.html", "document.activeElement && document.activeElement.blur && document.activeElement.blur(); true", timeout=10)
        try:
            ctrl_v()
        except Exception as exc:
            check(f"이미지 붙여넣기 {i + 1}: 키 입력 전달", False, repr(exc))
            break
        stuck = clipboard_stuck()
        if stuck:
            check(f"이미지 붙여넣기 {i + 1}: 클립보드가 잠기지 않음", False, f"PID {stuck} 가 클립보드를 쥐고 멈춤")
            return
        changed = e2e.wait_until(lambda: (e2e.cdp_eval("/index.html", "ocrState.sourceId || ''", timeout=5) or "") not in ("", before), timeout=20)
        ok_images += 1 if changed else 0
    check(f"이미지 붙여넣기 → OCR {ROUNDS}회 모두 처리", ok_images == ROUNDS, f"{ok_images}/{ROUNDS}")

    e2e.cdp_eval("/index.html", "(() => { let t = document.getElementById('ut-paste-probe'); if (!t) { t = document.createElement('textarea'); "
                 "t.id = 'ut-paste-probe'; t.style.cssText = 'position:fixed;top:5px;left:5px;z-index:99999'; document.body.appendChild(t); } return true; })()", timeout=10)
    ok_text = 0
    for i in range(ROUNDS):
        set_clipboard("text")
        e2e.cdp_eval("/index.html", "(() => { const t = document.getElementById('ut-paste-probe'); t.value = ''; t.focus(); return true; })()", timeout=10)
        ctrl_v()
        stuck = clipboard_stuck(seconds=4.0, limit=3.0)
        if stuck:
            check(f"텍스트 붙여넣기 {i + 1}: 클립보드가 잠기지 않음", False, f"PID {stuck}")
            return
        value = e2e.cdp_eval("/index.html", "document.getElementById('ut-paste-probe').value", timeout=10) or ""
        ok_text += 1 if "paste-text-ok" in value else 0
    check(f"텍스트 붙여넣기 {ROUNDS}회 모두 입력됨", ok_text == ROUNDS, f"{ok_text}/{ROUNDS}")

    before = set(e2e.alive_app_pids())
    try:
        e2e.cdp_eval("/index.html", "eel.shutdown_app()().then(r => r.status)", timeout=10)
    except Exception:
        pass
    check("종료", e2e.wait_until(lambda: not (set(e2e.alive_app_pids()) & before), timeout=40))


def main():
    try:
        scenario()
    except Exception as exc:  # noqa: BLE001
        check("시나리오가 예외 없이 끝남", False, repr(exc))
    finally:
        e2e.cleanup()
        time.sleep(1)
        check("테스트 후 클립보드가 풀려 있음", clip_holder_pid() is None)
    failed = [c for c in e2e.checks if not c["ok"]]
    print("RESULT " + json.dumps({"failed": len(failed), "total": len(e2e.checks), "failures": failed}, ensure_ascii=False), flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
