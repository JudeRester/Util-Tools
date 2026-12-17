"""
scripts/test_webview_adapter_functional.py
실제 pywebview/WebView2 창 두 개(메인 index.html, 위젯 widget.html)에서 webview2 어댑터를 검증한다.

  실제 HttpServer(`/eel.js` = eel_bridge.js), WebviewAdapter + 위젯 API(EdgeWidgetApi)를 합친 UnifiedApi,
  PushDispatcher, 실제 서비스를 쓴다. 격리된 임시 APP_DIR 만 사용하고 실행 중인 앱/실제 data 는 건드리지 않는다.

확인하는 것
  1. 두 창 모두에서 eel 브리지가 동작하고(`eel.get_session_token()()`), rpc.emit 이 두 창 모두에 순서대로 전달된다.
  2. emit 이 쏟아지는 도중 메인 창을 닫아도 오류가 없고, 위젯 창은 계속 받으며, 닫힌 뒤에는 메인으로 더 보내지 않는다.
  3. 마지막 창까지 닫히면 rpc.emit 이 False 를 돌려주고 예외가 없다.

종료 코드: 0 통과, 1 실패, 3 WebView2 를 쓸 수 없어 건너뜀. 마지막 줄에 `RESULT {json}` 을 출력한다.
"""
import json
import logging
import os
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, ROOT)
os.environ["UTILTOOLS_RPC_ADAPTER"] = "webview2"

import env_isolation  # noqa: E402
env_isolation.bootstrap()

checks = []
thread_errors = []
webview_log_errors = []


def check(name, ok, detail=""):
    checks.append({"name": name, "ok": bool(ok), "detail": str(detail)})
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""), flush=True)


def wait_until(predicate, timeout=15.0, interval=0.05):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if predicate():
                return True
        except Exception:
            pass
        time.sleep(interval)
    return False


class _CaptureHandler(logging.Handler):
    def emit(self, record):
        if record.levelno >= logging.ERROR:
            webview_log_errors.append(record.getMessage()[:200])


def main():
    try:
        import webview
    except Exception as exc:  # noqa: BLE001
        print(f"SKIP pywebview 를 가져올 수 없다: {exc}")
        return 3

    threading.excepthook = lambda args: thread_errors.append(f"{args.thread.name if args.thread else '?'}: {args.exc_value!r}")
    logging.getLogger("pywebview").addHandler(_CaptureHandler())

    from core import rpc
    from core.paths import WEB_DIR
    from core.http_server import HttpServer
    from core.edge_widget import EdgeWidgetApi, EdgeWidgetManager
    import core.modules as modules
    import services.db_service as db

    rpc.init(WEB_DIR)
    registry = modules.load_modules()
    db.init()
    adapter = rpc.get_adapter()
    check("어댑터가 webview2 로 선택됨", rpc.adapter_name() == "webview2")

    server = HttpServer(web_dir=WEB_DIR)
    server.start()
    api = adapter.build_api(EdgeWidgetApi(EdgeWidgetManager()))
    check("UnifiedApi 에 rpc 함수와 위젯 API 가 모두 있음",
          all(hasattr(api, n) for n in ("get_modules", "get_session_token", "expand", "get_state")),
          f"{len(adapter.function_names())}개 rpc 함수")

    main_window = webview.create_window("ut-main", url=server.url("index.html"), js_api=api, width=900, height=600)
    widget_window = webview.create_window("ut-widget", url=server.url("widget.html"), js_api=api, width=380, height=300)
    main_loaded, widget_loaded = threading.Event(), threading.Event()
    main_window.events.loaded += main_loaded.set
    widget_window.events.loaded += widget_loaded.set
    adapter.attach_window(main_window, "main")
    adapter.attach_window(widget_window, "widget")

    def js(window, script, timeout=15):
        return window.evaluate_js(script)

    def worker():
        try:
            run_checks(main_window, widget_window, main_loaded, widget_loaded, adapter, rpc, js)
        except Exception as exc:  # noqa: BLE001
            check("검증 중 예외 없음", False, repr(exc))
        finally:
            for window in list(webview.windows):
                try:
                    window.destroy()
                except Exception:
                    pass

    threading.Thread(target=worker, daemon=True, name="functional-worker").start()
    webview.start(gui="edgechromium", debug=False)

    check("처리되지 않은 스레드 예외 없음", not thread_errors, thread_errors[:3])
    try:
        server.stop()
    except Exception:
        pass
    adapter.dispatcher.stop()
    failed = [c for c in checks if not c["ok"]]
    print("RESULT " + json.dumps({"checks": checks, "failed": len(failed), "webview_log_errors": webview_log_errors[:5],
                                  "modules": len(registry.loaded_services)}, ensure_ascii=False), flush=True)
    return 1 if failed else 0


def run_checks(main_window, widget_window, main_loaded, widget_loaded, adapter, rpc, js):
    check("메인 창 로드", main_loaded.wait(60))
    check("위젯 창 로드", widget_loaded.wait(60))
    for label, window in (("메인", main_window), ("위젯", widget_window)):
        check(f"{label}: eel 브리지 로드", wait_until(lambda w=window: js(w, "!!(window.eel && window.eel.__isBridge)") is True))
        js(window, "window.__tok = null; eel.get_session_token()().then(t => { window.__tok = t; })")
        check(f"{label}: eel.get_session_token()() 가 pywebview.api 를 거쳐 동작", wait_until(lambda w=window: isinstance(js(w, "window.__tok"), str) and len(js(w, "window.__tok")) == 32))
        js(window, "window.__probe = []; eel.expose(function on_probe(n) { window.__probe.push(n); }, 'on_probe'); true")

    from core import http_security
    check("메인/위젯이 같은 세션 토큰을 받음",
          js(main_window, "window.__tok") == js(widget_window, "window.__tok") == http_security.SESSION_TOKEN)
    check("위젯 창: 위젯 API(pywebview.api.get_state)도 호출됨",
          js(widget_window, "typeof pywebview.api.get_state") == "function" and js(widget_window, "typeof pywebview.api.get_modules") == "function")

    check("두 창이 push 대상으로 붙어 있음", adapter.dispatcher.live_count() == 2)
    for i in range(100):
        rpc.emit("on_probe", i)
    for label, window in (("메인", main_window), ("위젯", widget_window)):
        ok = wait_until(lambda w=window: js(w, "window.__probe.length") == 100)
        check(f"{label}: push 100건 수신", ok, js(window, "window.__probe.length"))
        check(f"{label}: push 순서 유지", js(window, "window.__probe") == list(range(100)))

    # 메인 창을 닫는 동안에도 계속 emit 한다
    stop = threading.Event()
    emitted = {"count": 0, "results": []}

    def producer():
        n = 1000
        while not stop.is_set():
            emitted["results"].append(rpc.emit("on_probe", n))
            n += 1
            emitted["count"] += 1
            time.sleep(0.002)
    producer_thread = threading.Thread(target=producer, name="producer", daemon=True)
    producer_thread.start()
    time.sleep(0.3)
    errors_before = len(webview_log_errors)
    main_window.destroy()
    closed_ok = wait_until(lambda: adapter.dispatcher.live_count() == 1, timeout=15)
    check("메인 창이 닫히면 push 대상에서 빠짐", closed_ok, f"live={adapter.dispatcher.live_count()}")
    time.sleep(0.5)
    check("닫힌 뒤에도 emit 은 위젯이 있어 True", emitted["results"][-1] is True)
    widget_before = js(widget_window, "window.__probe.length")
    time.sleep(0.5)
    widget_after = js(widget_window, "window.__probe.length")
    check("메인 창이 닫힌 뒤에도 위젯은 계속 받음", widget_after > widget_before, f"{widget_before} -> {widget_after}")
    stop.set()
    producer_thread.join(timeout=5)
    time.sleep(0.5)
    race_errors = len(webview_log_errors) - errors_before
    check("닫는 도중과 이후 pywebview 오류 로그가 거의 없음(닫히는 순간 경합 최대 1건 허용)", race_errors <= 1, f"{race_errors}건 {webview_log_errors[errors_before:errors_before + 2]}")

    # 닫힌 뒤 일정 시간 동안은 오류 로그가 더 늘지 않아야 한다
    settled = len(webview_log_errors)
    for i in range(50):
        rpc.emit("on_probe", 5000 + i)
    time.sleep(1.0)
    check("메인 창이 닫힌 뒤 emit 으로 새 오류 로그가 생기지 않음", len(webview_log_errors) == settled, webview_log_errors[settled:settled + 2])

    widget_window.destroy()
    check("마지막 창이 닫히면 push 대상이 0", wait_until(lambda: adapter.dispatcher.live_count() == 0, timeout=15))
    check("대상이 없으면 rpc.emit 이 False", rpc.emit("on_probe", 1) is False)


if __name__ == "__main__":
    sys.exit(main())
