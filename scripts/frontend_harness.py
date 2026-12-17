"""
scripts/frontend_harness.py - 헤드리스 Chrome 기반 프론트엔드 검증 하네스

실제 Eel 서버(격리된 임시 APP_DIR)와 설치된 Chrome 을 헤드리스로 실행하고 CDP(Chrome DevTools Protocol)로 제어한다.
UI 동작(탭 전환, 지연 로드, 콘솔 오류, DOM 구조)을 사람이 화면을 보지 않고 자동으로 확인하기 위한 도구다.

  with FrontendHarness(modules={"whisper": False}) as page:
      page.open()                                  # index.html 로드 후 앱 초기화 완료까지 대기
      page.evaluate("document.title")              # 페이지 컨텍스트에서 JS 실행 (await 지원)
      page.console_errors()                        # 로드 이후 발생한 콘솔 오류/예외

서버는 자식 프로세스(`python scripts/frontend_harness.py --serve`)로 실행한다.
환경 변수 UTILTOOLS_APP_DIR 을 상속하므로 실제 사용자 데이터에는 접근하지 않는다.
Chrome 사용자 프로파일도 임시 디렉토리를 쓴다 (사용자의 브라우저와 무관).
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

_SCRIPTS = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_SCRIPTS)
sys.path.insert(0, _SCRIPTS)
sys.path.insert(0, _ROOT)

CHROME_CANDIDATES = (
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
)


def find_browser():
    for path in CHROME_CANDIDATES:
        if os.path.isfile(path):
            return path
    return None


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ---------------------------------------------------------------------------
# 서버 (자식 프로세스 진입점)
# ---------------------------------------------------------------------------
def serve(port):
    import env_isolation
    env_isolation.bootstrap()
    from core import rpc
    from core.paths import WEB_DIR
    rpc.init(WEB_DIR)
    import core.modules as modules
    registry = modules.load_modules()
    import services.db_service as db
    db.init()
    print(f"READY modules={len(registry.loaded_services)}", flush=True)
    rpc.start("index.html", mode=None, host="127.0.0.1", port=port, block=True,
              close_callback=lambda page, sockets: None)


FAKE_PYWEBVIEW_JS = r"""
(function () {
  if (window.__fakePywebview || location.protocol !== 'http:') return;
  window.__fakePywebview = true;
  window.pywebview = { api: {}, _fake: true };
  async function boot() {
    const names = await (await fetch('/__sim/names')).json();
    names.forEach(function (name) {
      window.pywebview.api[name] = function () {
        const args = Array.prototype.slice.call(arguments);
        return fetch('/__sim/call?name=' + encodeURIComponent(name), {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(args)})
          .then(function (r) { return r.json(); })
          .then(function (j) { if (j.error) throw new Error(j.error); return j.value; });
      };
    });
    window.dispatchEvent(new Event('pywebviewready'));
    for (;;) {
      try {
        const scripts = await (await fetch('/__sim/poll')).json();
        scripts.forEach(function (s) { (0, eval)(s); });
      } catch (e) {
        await new Promise(function (r) { setTimeout(r, 200); });
      }
    }
  }
  boot().catch(function (e) { console.warn('fake pywebview boot failed', e); });
})();
"""


def serve_bridge(port):
    """webview2 모드 서버: WebviewAdapter + HttpServer(/eel.js = eel_bridge.js). 실제 pywebview 대신 가짜 창(SimWindow)을 쓴다.

    페이지에는 CDP 로 가짜 pywebview 를 주입한다(FAKE_PYWEBVIEW_JS). pywebview.api 호출은 /__sim/call 로, evaluate_js 는
    /__sim/poll 로 전달된다. 브리지 JS, 모듈 로더, rpc.emit 배치 디스패처, 실제 HttpServer/인증은 운영 코드 그대로다.
    """
    os.environ["UTILTOOLS_RPC_ADAPTER"] = "webview2"
    import env_isolation
    env_isolation.bootstrap()
    from core import rpc
    from core.paths import WEB_DIR
    rpc.init(WEB_DIR)
    import core.modules as modules
    registry = modules.load_modules()
    import services.db_service as db
    db.init()
    import bottle
    from core import http_security
    from core.http_server import HttpServer

    adapter = rpc.get_adapter()
    srv = HttpServer(web_dir=WEB_DIR, port_start=port, port_span=1)
    app = srv.app

    class _Event:
        def __init__(self):
            self.handlers = []

        def __iadd__(self, handler):
            self.handlers.append(handler)
            return self

    class SimWindow:
        def __init__(self):
            self.events = type("Events", (), {})()
            self.events.closed = _Event()
            self.scripts = []
            self.cond = threading.Condition()
            self.total_scripts = 0

        def evaluate_js(self, script):
            with self.cond:
                self.scripts.append(script)
                self.total_scripts += 1
                self.cond.notify_all()

    sim = SimWindow()
    adapter.attach_window(sim, "main")
    from core.edge_widget import EdgeWidgetApi, EdgeWidgetManager
    api = adapter.build_api(EdgeWidgetApi(EdgeWidgetManager()))   # 실제 앱(main.run_webview2)과 같은 합성
    api_names = sorted(n for n in dir(api) if not n.startswith("_") and callable(getattr(api, n)))

    @app.route("/__sim/names")
    def names():
        bottle.response.content_type = "application/json"
        return json.dumps(api_names)

    @app.route("/__sim/call", method="POST")
    def call():
        bottle.response.content_type = "application/json"
        name = bottle.request.query.name
        try:
            result = getattr(api, name)(*json.loads(bottle.request.body.read() or b"[]"))
            return json.dumps({"value": result})
        except Exception as exc:  # noqa: BLE001
            return json.dumps({"error": f"{type(exc).__name__}: {exc}"})

    @app.route("/__sim/poll")
    def poll():
        bottle.response.content_type = "application/json"
        with sim.cond:
            if not sim.scripts:
                sim.cond.wait(0.1)
            scripts, sim.scripts = sim.scripts, []
        return json.dumps(scripts)

    @app.route("/__sim/emit", method="POST")
    def emit():
        body = json.loads(bottle.request.body.read() or b"{}")
        count = int(body.get("count", 1))
        for i in range(count):
            args = [dict(a, n=i) if isinstance(a, dict) and body.get("number") else a for a in body.get("args", [])]
            rpc.emit(body["name"], *args)
        return "ok"

    @app.route("/__sim/stats")
    def stats():
        bottle.response.content_type = "application/json"
        return json.dumps({"scripts": sim.total_scripts, "windows": adapter.dispatcher.live_count()})

    @app.route("/__sim/token")
    def token():
        return http_security.SESSION_TOKEN

    @app.route("/__sim/attach", method="POST")
    def attach():
        adapter.attach_window(sim, "main")
        return "ok"

    @app.route("/__sim/close", method="POST")
    def close():
        for handler in list(sim.events.closed.handlers):
            handler()
        return "ok"

    srv.start()
    print(f"READY modules={len(registry.loaded_services)} port={srv.port}", flush=True)
    threading.Event().wait()


# ---------------------------------------------------------------------------
# CDP 클라이언트
# ---------------------------------------------------------------------------
class CdpSession:
    def __init__(self, ws_url):
        import websocket
        self._ws = websocket.create_connection(ws_url, timeout=30, suppress_origin=True)
        self._next_id = 0
        self.events = []
        self._lock = threading.Lock()

    def send(self, method, params=None, timeout=60):
        with self._lock:
            self._next_id += 1
            msg_id = self._next_id
            self._ws.send(json.dumps({"id": msg_id, "method": method, "params": params or {}}))
            deadline = time.time() + timeout
            while time.time() < deadline:
                self._ws.settimeout(max(0.1, deadline - time.time()))
                try:
                    raw = self._ws.recv()
                except Exception:
                    break
                message = json.loads(raw)
                if message.get("id") == msg_id:
                    if "error" in message:
                        raise RuntimeError(f"CDP {method} 오류: {message['error']}")
                    return message.get("result", {})
                self.events.append(message)
        raise TimeoutError(f"CDP {method} 응답 시간 초과")

    def pump(self, seconds=0.2):
        """대기 중인 이벤트를 수집한다."""
        deadline = time.time() + seconds
        with self._lock:
            while time.time() < deadline:
                self._ws.settimeout(max(0.05, deadline - time.time()))
                try:
                    self.events.append(json.loads(self._ws.recv()))
                except Exception:
                    break

    def close(self):
        try:
            self._ws.close()
        except Exception:
            pass


class Page:
    def __init__(self, cdp, base_url):
        self.cdp = cdp
        self.base_url = base_url
        self._mark = 0

    # -- 기본 동작 ----------------------------------------------------------
    def evaluate(self, expression, timeout=60):
        """표현식을 평가하고 값을 반환한다. Promise 는 완료까지 기다린다."""
        result = self.cdp.send("Runtime.evaluate", {
            "expression": expression, "awaitPromise": True, "returnByValue": True,
        }, timeout=timeout)
        if "exceptionDetails" in result:
            details = result["exceptionDetails"]
            text = details.get("exception", {}).get("description") or details.get("text")
            raise RuntimeError(f"JS 예외: {text}")
        return result.get("result", {}).get("value")

    def wait_for(self, expression, timeout=20, interval=0.1):
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            try:
                last = self.evaluate(expression, timeout=10)
            except RuntimeError:
                last = None
            if last:
                return last
            time.sleep(interval)
        raise TimeoutError(f"조건 시간 초과: {expression} (마지막 값: {last!r})")

    def open(self, path="index.html", ready="window.__appReady === true || document.querySelector('.tab-pane.active') !== null", timeout=30):
        # 이전 로드의 콘솔/네트워크 이벤트가 이번 검증에 섞이지 않게 비운다
        self.cdp.events.clear()
        self._mark = 0
        self.cdp.send("Page.navigate", {"url": f"{self.base_url}/{path}"})
        self.wait_for("document.readyState === 'complete'", timeout=timeout)
        self.wait_for(ready, timeout=timeout)
        self.settle()

    def reset_to_system_tab(self):
        """저장된 활성 탭(app_settings.json)을 system 으로 되돌린다. 다음 open() 이 항상 같은 상태로 시작하게 한다."""
        self.evaluate("saveAppSettingKey('active_tab_id', 'system')")
        self.settle(0.5)

    def settle(self, seconds=0.6):
        self.cdp.pump(seconds)

    # -- 콘솔 ----------------------------------------------------------------
    def mark(self):
        """이후 발생한 콘솔 오류만 보려고 현재 위치를 기록한다."""
        self.cdp.pump(0.2)
        self._mark = len(self.cdp.events)

    def console_errors(self, since_mark=False):
        self.cdp.pump(0.3)
        events = self.cdp.events[self._mark:] if since_mark else self.cdp.events
        errors = []
        for ev in events:
            method, params = ev.get("method"), ev.get("params", {})
            if method == "Runtime.exceptionThrown":
                d = params.get("exceptionDetails", {})
                errors.append("exception: " + (d.get("exception", {}).get("description") or d.get("text", "")))
            elif method == "Runtime.consoleAPICalled" and params.get("type") == "error":
                errors.append("console.error: " + " ".join(str(a.get("value", a.get("description", ""))) for a in params.get("args", [])))
            elif method == "Log.entryAdded" and params.get("entry", {}).get("level") == "error":
                entry = params["entry"]
                errors.append(f"log: {entry.get('text')} {entry.get('url', '')}")
        return errors

    def network_requests(self):
        """Network 이벤트에서 요청 URL 목록을 반환한다."""
        self.cdp.pump(0.2)
        return [ev["params"]["request"]["url"] for ev in self.cdp.events
                if ev.get("method") == "Network.requestWillBeSent"]


HARNESS_MODE_ENV = "UTILTOOLS_HARNESS_MODE"   # eel(기본) | bridge: bridge 인자를 주지 않은 하니스의 서버 모드


def harness_mode() -> str:
    return "bridge" if os.environ.get(HARNESS_MODE_ENV, "eel").strip().lower() == "bridge" else "eel"


class FrontendHarness:
    def __init__(self, modules=None, app_settings=None, bridge=None):
        self.modules = modules or {}
        self.app_settings = app_settings or {}
        if bridge is None:
            bridge = os.environ.get(HARNESS_MODE_ENV, "eel").strip().lower() == "bridge"
        self.bridge = bridge
        self._server = None
        self._chrome = None
        self._profile = None
        self._cdp = None

    def __enter__(self):
        browser = find_browser()
        if not browser:
            raise RuntimeError("Chrome/Edge 를 찾을 수 없습니다")
        import env_isolation
        app_dir = env_isolation.bootstrap()
        settings = dict(self.app_settings)
        settings["modules"] = self.modules
        with open(os.path.join(app_dir, "app_settings.json"), "w", encoding="utf-8") as f:
            json.dump(settings, f, ensure_ascii=False)

        self.port = free_port()
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        self._server = subprocess.Popen(
            [sys.executable, os.path.join(_SCRIPTS, "frontend_harness.py"), "--serve", "--port", str(self.port)] + (["--bridge"] if self.bridge else []),
            cwd=_ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
        self._server_log = []
        threading.Thread(target=self._drain, daemon=True).start()
        self._wait_http(f"http://127.0.0.1:{self.port}/index.html", 60)

        debug_port = free_port()
        self._profile = tempfile.mkdtemp(prefix="harness-chrome-")
        self._chrome = subprocess.Popen([
            browser, "--headless=new", f"--remote-debugging-port={debug_port}", f"--user-data-dir={self._profile}",
            "--no-first-run", "--no-default-browser-check", "--disable-gpu", "--disable-extensions",
            "--window-size=1366,900", "--remote-allow-origins=*", "about:blank"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        ws_url = self._wait_target(debug_port)
        self._cdp = CdpSession(ws_url)
        for domain in ("Runtime", "Page", "Log", "Network"):
            self._cdp.send(f"{domain}.enable")
        if self.bridge:
            self._cdp.send("Page.addScriptToEvaluateOnNewDocument", {"source": FAKE_PYWEBVIEW_JS})
        return Page(self._cdp, f"http://127.0.0.1:{self.port}")

    def _drain(self):
        for line in self._server.stdout:
            self._server_log.append(line.rstrip())

    @staticmethod
    def _wait_http(url, timeout):
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(url, timeout=2) as resp:
                    if resp.status == 200:
                        return
            except Exception:
                time.sleep(0.2)
        raise TimeoutError(f"서버가 응답하지 않습니다: {url}")

    @staticmethod
    def _wait_target(debug_port, timeout=30):
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{debug_port}/json/list", timeout=2) as resp:
                    for target in json.loads(resp.read()):
                        if target.get("type") == "page":
                            return target["webSocketDebuggerUrl"]
            except Exception:
                pass
            time.sleep(0.2)
        raise TimeoutError("Chrome 디버깅 대상을 찾지 못했습니다")

    def server_log(self):
        return "\n".join(self._server_log[-60:])

    def __exit__(self, *exc):
        if self._cdp:
            self._cdp.close()
        for proc in (self._chrome, self._server):
            if proc and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(10)
                except subprocess.TimeoutExpired:
                    proc.kill()
        if self._profile:
            shutil.rmtree(self._profile, ignore_errors=True)
        return False


if __name__ == "__main__":
    if "--serve" in sys.argv:
        port_arg = int(sys.argv[sys.argv.index("--port") + 1])
        (serve_bridge if "--bridge" in sys.argv else serve)(port_arg)
