"""
scripts/test_rpc_seam_functional.py
core.rpc 이음새 + Eel 어댑터 End-to-End 기능 검증 (브라우저/GUI 없이 실제 Eel 서버 기동)

검증 항목:
1. 서비스 모듈 임포트 후 rpc 레지스트리와 eel 등록 상태 일치 (공개 함수 / HTTP 라우트)
2. HTTP 라우트 응답 (ocr/whisper 라우트가 rpc.http_route 로 등록되어 서비스됨)
3. WebSocket 클라이언트가 rpc.expose 함수를 호출하고 응답을 받음 (JS -> Python)
4. 백그라운드 스레드에서 rpc.emit 한 푸시를 WebSocket 클라이언트가 수신 (Python -> JS)
5. 푸시에 대한 JS 응답이 Eel 내부 저장소에 남지 않음
6. 클라이언트가 모두 종료된 뒤 rpc.emit 이 블로킹 없이 False 반환

실행: python scripts/test_rpc_seam_functional.py
"""
import json
import os
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

import env_isolation  # core/services 임포트보다 먼저 호출: 실제 data/app.db 보호
env_isolation.bootstrap()
from core import rpc  # noqa: E402
from core.paths import WEB_DIR  # noqa: E402

rpc.init(WEB_DIR)

# main.py 와 동일한 방식으로 서비스 모듈을 임포트해 @rpc.expose / @rpc.http_route 를 등록한다
import core.logger  # noqa: E402,F401
import services.system_service  # noqa: E402,F401
import services.ocr_service  # noqa: E402,F401
import services.whisper_service  # noqa: E402,F401
import services.notes_service  # noqa: E402,F401

import bottle  # noqa: E402
import eel  # noqa: E402
import websocket  # noqa: E402  (websocket-client)

EXPECTED_ROUTES = {
    ("/api/ocr/thumb/<thumb_id:int>", "GET"),
    ("/api/ocr/source/<source_id>/preview", "GET"),
    ("/api/ocr/source", "POST"),
    ("/api/ocr/source", "OPTIONS"),
    ("/api/ocr/source/<source_id>", "DELETE"),
    ("/api/whisper/audio/<audio_id:int>", "GET"),
    ("/api/whisper/upload", "POST"),
    ("/api/whisper/upload", "OPTIONS"),
}

PUSH_NAME = "on_whisper_progress"  # web/js/whisper.js 에서 eel.expose 로 등록되는 핸들러

results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    badge = "PASS" if ok else "FAIL"
    suffix = f"  ({detail})" if detail else ""
    print(f"[{badge}] {name}{suffix}", flush=True)


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def http_status(url, method="GET", data=None, headers=None):
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status
    except urllib.error.HTTPError as e:
        return e.code


def page_session_cookie(base):
    """index.html 응답의 Set-Cookie 에서 세션 쿠키('이름=값')를 꺼낸다."""
    try:
        with urllib.request.urlopen(f"{base}/index.html", timeout=5) as resp:
            for value in resp.headers.get_all("Set-Cookie") or []:
                if value.startswith("ut_sid="):
                    return value.split(";", 1)[0]
    except Exception:
        pass
    return None


def wait_until(predicate, timeout=5.0, interval=0.02):
    deadline = time.perf_counter() + timeout
    while time.perf_counter() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False


def scenario(port):
    """Eel 서버 스레드(메인)와 분리된 워커 스레드에서 외부 클라이언트처럼 동작한다."""
    base = f"http://127.0.0.1:{port}"
    try:
        # 2. HTTP 라우트
        check("GET /eel.js 응답", http_status(f"{base}/eel.js") == 200)
        # 미디어 GET 은 세션 쿠키(HttpOnly, 페이지 응답에서 발급)가 있어야 한다. 쿠키 없이는 403, 있으면 존재 여부에 따라 404.
        check("GET /api/ocr/thumb/<id> 쿠키 없음 -> 403", http_status(f"{base}/api/ocr/thumb/999999") == 403)
        check("GET /api/whisper/audio/<id> 쿠키 없음 -> 403", http_status(f"{base}/api/whisper/audio/999999") == 403)
        cookie = page_session_cookie(base)
        check("GET /index.html 이 세션 쿠키를 발급", bool(cookie), cookie or "")
        with_cookie = {"Cookie": cookie} if cookie else {}
        check("GET /api/ocr/thumb/<없는 id> 쿠키 있음 -> 404", http_status(f"{base}/api/ocr/thumb/999999", headers=with_cookie) == 404)
        check("GET /api/whisper/audio/<없는 id> 쿠키 있음 -> 404", http_status(f"{base}/api/whisper/audio/999999", headers=with_cookie) == 404)
        ocr_post = http_status(f"{base}/api/ocr/source", method="POST", data=b"x")
        check("POST /api/ocr/source 토큰 없음 -> 거부(4xx)", 400 <= ocr_post < 500, f"status={ocr_post}")

        # 3. JS -> Python
        ws = websocket.create_connection(f"ws://127.0.0.1:{port}/eel?page=index.html", timeout=5)
        try:
            check("웹소켓 연결이 서버에 등록됨", wait_until(lambda: len(eel._websockets) >= 1))

            ws.send(json.dumps({"call": 4242.5, "name": "get_backend_system_logs", "args": []}))
            reply = None
            for _ in range(50):
                msg = json.loads(ws.recv())
                if msg.get("return") == 4242.5:
                    reply = msg
                    break
            check("rpc.expose 함수 호출 응답(JS->Python)", reply is not None and reply.get("status") == "ok")

            # 4. Python -> JS: 백그라운드 스레드(daemon 스레드와 같은 조건)에서 push
            before_cb = dict(eel._call_return_callbacks)
            before_val = dict(eel._call_return_values)
            emit_state = {}

            def _emit_from_thread():
                t0 = time.perf_counter()
                emit_state["delivered"] = rpc.emit(PUSH_NAME, {"progress": 12.5, "marker": "seam-e2e"})
                emit_state["elapsed"] = time.perf_counter() - t0

            t = threading.Thread(target=_emit_from_thread, daemon=True)
            t.start()
            t.join(5)
            check("백그라운드 스레드의 rpc.emit 이 즉시 반환", emit_state.get("elapsed", 99) < 0.5,
                  f"{emit_state.get('elapsed', 99) * 1000:.1f}ms")
            check("연결된 클라이언트가 있으면 rpc.emit 이 True", emit_state.get("delivered") is True)

            pushed = None
            for _ in range(200):  # 연결 시점의 mock 큐 재전송분을 건너뛰고 대상 호출을 찾는다
                msg = json.loads(ws.recv())
                if msg.get("name") == PUSH_NAME and msg.get("args") and msg["args"][0].get("marker") == "seam-e2e":
                    pushed = msg
                    break
            check("WebSocket 클라이언트가 푸시 수신(Python->JS)", pushed is not None)

            # 5. JS 응답이 Eel 내부 저장소에 남지 않음
            if pushed is not None:
                pending_before_reply = len(eel._call_return_callbacks) - len(before_cb)
                check("응답 대기 콜백이 1건 등록됨", pending_before_reply == 1, f"{pending_before_reply}건")
                ws.send(json.dumps({"return": pushed["call"], "status": "ok", "value": None}))
                consumed = wait_until(lambda: pushed["call"] not in eel._call_return_callbacks)
                check("JS 응답이 콜백으로 소비됨", consumed)
                check("_call_return_values 에 응답이 남지 않음", eel._call_return_values == before_val)
        finally:
            ws.close()

        # 6. 클라이언트 종료 후 emit
        check("클라이언트 종료가 서버에 반영됨", wait_until(lambda: len(eel._websockets) == 0, timeout=5))
        t0 = time.perf_counter()
        delivered = rpc.emit(PUSH_NAME, {"progress": 99})
        elapsed = time.perf_counter() - t0
        check("클라이언트 없음: rpc.emit 이 False 를 반환", delivered is False)
        check("클라이언트 없음: rpc.emit 이 블로킹하지 않음(< 0.1s)", elapsed < 0.1, f"{elapsed * 1000:.1f}ms")
    except Exception as exc:  # 시나리오 자체 오류는 실패로 기록
        check("시나리오 실행 중 예외 없음", False, f"{type(exc).__name__}: {exc}")


def main():
    # 1. 레지스트리 일치
    exposed = rpc.exposed_functions()
    check("rpc 공개 함수 수 == eel 등록 수", set(exposed) == set(eel._exposed_functions),
          f"rpc={len(exposed)}, eel={len(eel._exposed_functions)}")
    check("core.logger 의 get_backend_system_logs 공개", "get_backend_system_logs" in exposed)

    actual_routes = {(r.rule, r.method) for r in bottle.default_app().routes if r.rule.startswith("/api/")}
    check("ocr/whisper HTTP 라우트 8건이 bottle 에 등록됨", EXPECTED_ROUTES <= actual_routes,
          f"누락: {sorted(EXPECTED_ROUTES - actual_routes)}")
    declared = {(r["path"], m) for r in rpc.http_routes() for m in r["methods"]}
    check("rpc.http_routes() 가 기대 라우트를 모두 포함", EXPECTED_ROUTES <= declared,
          f"누락: {sorted(EXPECTED_ROUTES - declared)}")

    port = free_port()
    rpc.start(
        "index.html",
        mode=None,  # 브라우저를 열지 않음
        host="127.0.0.1",
        port=port,
        block=False,
        close_callback=lambda page, sockets: None,  # main.py 와 동일: 창이 닫혀도 서버 유지
    )

    worker = threading.Thread(target=scenario, args=(port,), name="RpcSeamScenario", daemon=True)
    worker.start()
    deadline = time.perf_counter() + 60
    while worker.is_alive() and time.perf_counter() < deadline:
        rpc.sleep(0.01)  # gevent 이벤트 루프에 양보하며 서버가 요청을 처리하게 한다

    if worker.is_alive():
        check("시나리오가 제한 시간(60s) 안에 종료", False)

    failed = [r for r in results if not r[1]]
    print("-" * 60)
    print(f"{len(results) - len(failed)}/{len(results)} 항목 통과")
    # 데몬 스레드(캘린더/IMAP)와 gevent 서버가 남아 있으므로 정상 종료 대신 즉시 종료한다
    sys.stdout.flush()
    os._exit(1 if failed else 0)


if __name__ == "__main__":
    main()
