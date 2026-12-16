"""
scripts/poc/webview_poc.py
Task 13 PoC: pywebview/WebView2 로 Eel 을 대체할 수 있는지 측정한다. 프로세스 하나가 시나리오 하나를 실행한다.

    python scripts/poc/webview_poc.py --scenario payload
    python scripts/poc/run_poc.py                # 전체 시나리오 + 잔존 프로세스 검사

앱 코드를 임포트하지 않고 실제 data/ 를 건드리지 않는다(저장소는 임시 폴더). 결과는 `POC_RESULT {json}` 한 줄로 낸다.
"""
import argparse
import importlib.metadata
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import poc_common as common  # noqa: E402  (gevent 차단 포함)

import bottle  # noqa: E402
import webview  # noqa: E402

T0 = time.time()
RESULT = {"python": sys.version.split()[0], "pywebview": importlib.metadata.version("pywebview")}
DONE = threading.Event()
LOADED = threading.Event()
WATCHDOG_SECONDS = 90


def watchdog(seconds):
    def run():
        time.sleep(seconds)
        RESULT["timeout"] = True
        common.emit_result(RESULT)
        os._exit(2)
    threading.Thread(target=run, daemon=True).start()


def page(body, script):
    return ("<!doctype html><html><head><meta charset='utf-8'></head><body>" + body + "<script>" + script + "</script></body></html>")


def serve_pages(pages, extra=None):
    app = bottle.Bottle()
    for route, html in pages.items():
        app.route(route)(lambda html=html: html)
    if extra:
        extra(app)
    return common.start_wsgi(app)


# ---------------------------------------------------------------------------
# 1) js_api / fetch 페이로드
# ---------------------------------------------------------------------------
PAYLOAD_JS = """
const withTimeout = (p, ms) => Promise.race([p, new Promise((_, rej) => setTimeout(() => rej(new Error('timeout')), ms))]);
async function timed(fn) { const t = performance.now(); try { const v = await withTimeout(fn(), 60000); return {ms: +(performance.now() - t).toFixed(1), v}; } catch (e) { return {ms: +(performance.now() - t).toFixed(1), error: String(e)}; } }
async function run() {
  const out = {sizes: {}, rows: {}};
  for (const n of [1024, 102400, 1048576, 5242880, 20971520]) {
    const s = 'x'.repeat(n); const row = {};
    let r = await timed(() => pywebview.api.echo_len(s)); row.js_to_py_ms = r.ms; row.js_to_py_ok = r.v === n; if (r.error) row.js_to_py_error = r.error;
    r = await timed(() => pywebview.api.make(n)); row.py_to_js_ms = r.ms; row.py_to_js_ok = !!r.v && r.v.length === n; if (r.error) row.py_to_js_error = r.error;
    r = await timed(async () => (await (await fetch('/api/up', {method: 'POST', body: s})).text())); row.fetch_up_ms = r.ms; row.fetch_up_ok = r.v === String(n);
    r = await timed(async () => (await (await fetch('/api/down?n=' + n)).text()).length); row.fetch_down_ms = r.ms; row.fetch_down_ok = r.v === n;
    out.sizes[n] = row;
  }
  for (const n of [1000, 20000]) {
    const r = await timed(() => pywebview.api.make_rows(n)); out.rows[n] = {ms: r.ms, ok: Array.isArray(r.v) && r.v.length === n, error: r.error};
  }
  const t = performance.now(); let c = 0;
  for (let i = 0; i < 200; i++) { await pywebview.api.echo_len('ping'); c++; }
  out.small_call_avg_ms = +((performance.now() - t) / c).toFixed(3);
  await pywebview.api.report(JSON.stringify(out));
}
window.addEventListener('pywebviewready', run);
"""


class PayloadApi:
    def echo_len(self, s):
        return len(s)

    def make(self, n):
        return "y" * n

    def make_rows(self, n):
        return [{"id": i, "subject": "subject %d" % i, "from": "a@b.c", "date": "2026-01-01", "size": i * 3} for i in range(n)]

    def report(self, s):
        RESULT["page"] = json.loads(s)
        DONE.set()


def scenario_payload(args):
    def extra(app):
        @app.post("/api/up")
        def up():
            return str(len(bottle.request.body.read()))

        @app.get("/api/down")
        def down():
            return "z" * int(bottle.request.query.n)

    server, port = serve_pages({"/": page("payload", PAYLOAD_JS)}, extra)
    window = webview.create_window("poc-payload", url=f"http://127.0.0.1:{port}/", js_api=PayloadApi(), width=500, height=300)
    window.events.loaded += lambda: RESULT.setdefault("startup_ms", round((time.time() - T0) * 1000))

    def worker():
        DONE.wait(80)
        RESULT["tree"] = common.measure_tree("payload")
        window.destroy()
    threading.Thread(target=worker, daemon=True).start()
    start_webview(args)


# ---------------------------------------------------------------------------
# 2) evaluate_js 처리량 (백엔드 → 프런트 푸시)
# ---------------------------------------------------------------------------
EVAL_JS = """
window.__count = 0; window.__bytes = 0;
window.__recv = function (i, p) { window.__count++; window.__bytes += p.length; };
window.__stats = function () { return {count: window.__count, bytes: window.__bytes}; };
window.__reset = function () { window.__count = 0; window.__bytes = 0; };
"""


def scenario_eval_js(args):
    server, port = serve_pages({"/": page("eval", EVAL_JS)})
    window = webview.create_window("poc-eval", url=f"http://127.0.0.1:{port}/", width=500, height=300)
    window.events.loaded += LOADED.set

    def push(count, payload_len, threads=1):
        window.evaluate_js("__reset()")
        payload = "p" * payload_len
        script = "__recv(%d, " + json.dumps(payload) + ")"
        errors = []

        def run(offset, n):
            for i in range(n):
                try:
                    window.evaluate_js(script % (offset + i))
                except Exception as exc:  # noqa: BLE001
                    errors.append(str(exc))

        per = count // threads
        workers = [threading.Thread(target=run, args=(k * per, per)) for k in range(threads)]
        t = time.perf_counter()
        for w in workers:
            w.start()
        for w in workers:
            w.join()
        elapsed = time.perf_counter() - t
        stats = window.evaluate_js("__stats()")
        return {"calls": per * threads, "payload_bytes": payload_len, "threads": threads, "seconds": round(elapsed, 3),
                "calls_per_sec": round(per * threads / elapsed, 1), "mb_per_sec": round(per * threads * payload_len / 1048576 / elapsed, 2),
                "received": stats["count"], "errors": len(errors), "first_error": errors[0] if errors else None}

    def worker():
        LOADED.wait(30)
        time.sleep(0.5)
        results = []
        for count, size, threads in [(1000, 100, 1), (1000, 10_000, 1), (200, 200_000, 1), (200, 1_000_000, 1), (2000, 1000, 4)]:
            results.append(push(count, size, threads))
        t = time.perf_counter()
        for _ in range(200):
            window.evaluate_js("1+1")
        RESULT["roundtrip_ms_avg"] = round((time.perf_counter() - t) / 200 * 1000, 3)
        RESULT["pushes"] = results
        window.destroy()
    threading.Thread(target=worker, daemon=True).start()
    start_webview(args)


# ---------------------------------------------------------------------------
# 3) 파일 대화상자 (워커 스레드/STA)
# ---------------------------------------------------------------------------
class DialogApi:
    def open_wv(self):
        return run_dialog("wv")

    def open_tk(self):
        return run_dialog("tk")

    def report(self, s):
        DONE.set()


def run_dialog(kind):
    info = {"kind": kind, "thread": threading.current_thread().name, "is_main_thread": threading.current_thread() is threading.main_thread()}
    closed = {}
    closer = threading.Thread(target=lambda: closed.update(found=common.close_native_dialogs(os.getpid())), daemon=True)
    closer.start()
    t = time.time()
    try:
        if kind == "wv":
            dialog_type = webview.FileDialog.OPEN if hasattr(webview, "FileDialog") else webview.OPEN_DIALOG
            info["value"] = repr(webview.windows[0].create_file_dialog(dialog_type))
        else:
            import tkinter as tk
            from tkinter import filedialog
            root = tk.Tk()
            root.withdraw()
            root.attributes("-topmost", True)
            try:
                info["value"] = repr(filedialog.askopenfilename(parent=root))
            finally:
                root.destroy()
        info["ok"] = True
    except Exception as exc:  # noqa: BLE001
        info["ok"] = False
        info["exception"] = f"{type(exc).__name__}: {exc}"
    info["seconds"] = round(time.time() - t, 2)
    closer.join(2)
    info["dialog_windows_found"] = closed.get("found")
    RESULT["dialog"] = info
    return info["ok"]


def scenario_dialog(args):
    variant = args.variant  # wv_thread, tk_thread, wv_jsapi, tk_jsapi
    kind = variant.split("_")[0]
    via_api = variant.endswith("jsapi")
    script = "window.addEventListener('pywebviewready', async () => { try { await pywebview.api.open_%s(); } catch (e) {} await pywebview.api.report('{}'); });" % kind
    server, port = serve_pages({"/": page("dialog", script if via_api else "")})
    window = webview.create_window("poc-dialog", url=f"http://127.0.0.1:{port}/", js_api=DialogApi(), width=500, height=300)
    window.events.loaded += LOADED.set

    def worker():
        LOADED.wait(30)
        time.sleep(0.5)
        if via_api:
            DONE.wait(30)
        else:
            run_dialog(kind)
        RESULT["window_alive_after_dialog"] = bool(webview.windows)
        window.destroy()
    threading.Thread(target=worker, daemon=True).start()
    start_webview(args)


# ---------------------------------------------------------------------------
# 4) 저장소 지속성 (private_mode / storage_path / 포트 변화)
# ---------------------------------------------------------------------------
STORAGE_JS = """
window.addEventListener('pywebviewready', async () => {
  const phase = '__PHASE__'; const out = {phase, origin: location.origin};
  if (phase === 'set') {
    localStorage.setItem('poc_key', 'value-1'); document.cookie = 'poc_c=1; max-age=600; path=/';
    await new Promise(res => { const r = indexedDB.open('pocdb', 1); r.onupgradeneeded = () => r.result.createObjectStore('s'); r.onsuccess = () => { const tx = r.result.transaction('s', 'readwrite'); tx.objectStore('s').put('idb-1', 'k'); tx.oncomplete = () => res(); }; });
  }
  out.localStorage = localStorage.getItem('poc_key'); out.cookie = document.cookie.includes('poc_c=1');
  out.indexedDB = await new Promise(res => { const r = indexedDB.open('pocdb', 1); r.onupgradeneeded = () => r.result.createObjectStore('s'); r.onsuccess = () => { const g = r.result.transaction('s').objectStore('s').get('k'); g.onsuccess = () => res(g.result || null); g.onerror = () => res(null); }; });
  await pywebview.api.report(JSON.stringify(out));
});
"""


class ReportApi:
    def report(self, s):
        RESULT["page"] = json.loads(s)
        DONE.set()


def dir_stats(path):
    if not path or not os.path.isdir(path):
        return {"exists": False}
    total, files = 0, 0
    for base, _, names in os.walk(path):
        for n in names:
            files += 1
            try:
                total += os.path.getsize(os.path.join(base, n))
            except OSError:
                pass
    return {"exists": True, "files": files, "mb": round(total / 1048576, 2)}


def scenario_storage(args):
    app = bottle.Bottle()
    app.route("/")(lambda: page("storage", STORAGE_JS.replace("__PHASE__", args.phase)))
    server = common.make_server("127.0.0.1", args.port or 0, app, common._ThreadedServer, common._QuietHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    RESULT["port"] = port
    window = webview.create_window("poc-storage", url=f"http://127.0.0.1:{port}/", js_api=ReportApi(), width=500, height=300)

    def worker():
        DONE.wait(40)
        time.sleep(0.5)
        window.destroy()
    threading.Thread(target=worker, daemon=True).start()
    start_webview(args)
    RESULT["storage_dir_after_exit"] = dir_stats(args.storage)


# ---------------------------------------------------------------------------
# 5) 창 수명 / 앵커 창 비용
# ---------------------------------------------------------------------------
def scenario_lifetime(args):
    variant = args.variant  # main_only, anchor_hidden, anchor_recreate
    server, port = serve_pages({"/": page("main window", "")})
    url = f"http://127.0.0.1:{port}/"
    main = webview.create_window("poc-main", url=url, width=500, height=300)
    main.events.loaded += LOADED.set
    anchor = None
    if variant != "main_only":
        anchor = webview.create_window("poc-anchor", html="<html><body></body></html>", hidden=True)
    state = {"start_returned": None}

    def worker():
        LOADED.wait(30)
        time.sleep(2.5)
        RESULT["with_main"] = common.measure_tree("main" if anchor is None else "main+anchor")
        RESULT["windows_before"] = len(webview.windows)
        t = time.time()
        main.destroy()
        if anchor is None:
            return
        time.sleep(3)
        RESULT["start_still_blocking_after_main_destroyed"] = state["start_returned"] is None
        RESULT["windows_after_main_destroyed"] = len(webview.windows)
        RESULT["anchor_only"] = common.measure_tree("anchor only")
        if variant == "anchor_recreate":
            t2 = time.time()
            loaded = threading.Event()
            new_main = webview.create_window("poc-main-2", url=url, width=500, height=300)
            new_main.events.loaded += loaded.set
            RESULT["recreate_loaded"] = loaded.wait(20)
            RESULT["recreate_ms"] = round((time.time() - t2) * 1000)
            time.sleep(1.5)
            RESULT["with_recreated_main"] = common.measure_tree("recreated main + anchor")
            new_main.destroy()
            time.sleep(1.5)
            RESULT["still_blocking_after_second_main_destroyed"] = state["start_returned"] is None
        anchor.destroy()
        RESULT["anchor_destroyed_at_s"] = round(time.time() - t, 2)
    threading.Thread(target=worker, daemon=True).start()
    start_webview(args)
    state["start_returned"] = time.time()
    RESULT["start_returned"] = True


# ---------------------------------------------------------------------------
# 6) 미디어 GET 인증 헤더 / 쿠키 / 스레드 서버 동시성 (gevent 없이)
# ---------------------------------------------------------------------------
PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360f8cfc0f01f0005000201a5f645400000000049454e44ae426082")


def make_wav(seconds=1, rate=8000):
    import struct
    data = b"\x00\x00" * (rate * seconds)
    return (b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16)
            + b"data" + struct.pack("<I", len(data)) + data)


MEDIA_LOG = []
MEDIA_PAGE_JS = """
async function run() {
  const r = {};
  await new Promise(res => { const i = new Image(); i.onload = i.onerror = () => { r.img_loaded = i.complete && i.naturalWidth > 0; res(); }; i.src = '/media/img.png?tag=same-img'; });
  await new Promise(res => { const a = new Audio(); a.onloadedmetadata = () => { r.audio_duration = a.duration; res(); }; a.onerror = () => { r.audio_error = a.error && a.error.code; res(); }; a.src = '/media/a.wav?tag=same-audio'; a.load(); });
  r.fetch_get = (await fetch('/api/get?tag=same-fetch-get', {headers: {'X-UtilTools-Token': 'tok'}})).status;
  r.fetch_post = (await fetch('/api/post?tag=same-fetch-post', {method: 'POST', headers: {'X-UtilTools-Token': 'tok'}, body: 'x'})).status;
  const t = performance.now();
  await Promise.all([...Array(12)].map((_, i) => fetch('/api/slow?tag=conc&i=' + i + '&s=' + (i < 3 ? 2 : 0))));
  r.concurrency_ms = Math.round(performance.now() - t);
  await pywebview.api.report(JSON.stringify(r));
}
window.addEventListener('pywebviewready', run);
"""


def scenario_media(args):
    wav = make_wav()
    app = bottle.Bottle()

    def log():
        h = bottle.request.headers
        MEDIA_LOG.append({
            "tag": bottle.request.query.get("tag", ""), "path": bottle.request.path, "method": bottle.request.method,
            "host": h.get("Host"), "origin": h.get("Origin"), "referer": h.get("Referer"),
            "sec_fetch_site": h.get("Sec-Fetch-Site"), "sec_fetch_mode": h.get("Sec-Fetch-Mode"), "sec_fetch_dest": h.get("Sec-Fetch-Dest"),
            "cookie_sent": "sid=" in (h.get("Cookie") or ""), "token": h.get("X-UtilTools-Token"), "range": h.get("Range")})

    @app.route("/")
    def index():
        bottle.response.set_cookie("sid", "secret", httponly=True, samesite="Strict", path="/")
        return page("media", MEDIA_PAGE_JS)

    @app.route("/media/img.png")
    def img():
        log()
        bottle.response.content_type = "image/png"
        return PNG

    @app.route("/media/a.wav")
    def audio():
        log()
        bottle.response.content_type = "audio/wav"
        bottle.response.set_header("Accept-Ranges", "bytes")
        rng = bottle.request.headers.get("Range")
        if rng and rng.startswith("bytes="):
            start_s, _, end_s = rng[6:].partition("-")
            start = int(start_s or 0)
            end = int(end_s) if end_s else len(wav) - 1
            bottle.response.status = 206
            bottle.response.set_header("Content-Range", f"bytes {start}-{end}/{len(wav)}")
            return wav[start:end + 1]
        return wav

    @app.route("/api/get")
    def api_get():
        log()
        return "ok"

    @app.route("/api/post", method=["POST", "OPTIONS"])
    def api_post():
        log()
        return "ok"

    @app.route("/api/slow")
    def slow():
        log()
        time.sleep(float(bottle.request.query.s or 0))
        return "ok"

    server, port = common.start_wsgi(app)
    cross_app = bottle.Bottle()
    cross_js = (
        "const base='http://127.0.0.1:%d';"
        "const i=new Image(); i.src=base+'/media/img.png?tag=cross-img';"
        "const a=new Audio(); a.preload='auto'; a.src=base+'/media/a.wav?tag=cross-audio'; a.load();"
        "fetch(base+'/api/get?tag=cross-fetch-get',{mode:'no-cors'}).catch(()=>{});"
        "fetch(base+'/api/post?tag=cross-fetch-post',{method:'POST',mode:'no-cors',body:'x'}).catch(()=>{});"
        "fetch(base+'/api/post?tag=cross-fetch-token',{method:'POST',headers:{'X-UtilTools-Token':'guess'},body:'x'}).catch(()=>{});"
    ) % port
    cross_app.route("/")(lambda: page("cross-site page", cross_js))
    cross_server, cross_port = common.start_wsgi(cross_app)

    window = webview.create_window("poc-media", url=f"http://127.0.0.1:{port}/", js_api=ReportApi(), width=500, height=300)
    window.events.loaded += LOADED.set

    def worker():
        DONE.wait(60)
        cross = webview.create_window("poc-cross", url=f"http://localhost:{cross_port}/", width=400, height=200)
        time.sleep(4)
        RESULT["cross_window_created"] = cross is not None
        # 브라우저가 아닌 클라이언트(헤더 없음)와 Host 위조
        for tag, headers in (("urllib-plain", {}), ("urllib-evil-host", {"Host": "evil.example"})):
            req = urllib.request.Request(f"http://127.0.0.1:{port}/api/get?tag={tag}", headers=headers)
            try:
                urllib.request.urlopen(req, timeout=5).read()
            except Exception as exc:  # noqa: BLE001
                RESULT.setdefault("probe_errors", {})[tag] = str(exc)
        RESULT["media_log"] = MEDIA_LOG
        RESULT["gevent_in_sys_modules"] = sys.modules.get("gevent") is not None
        RESULT["tree"] = common.measure_tree("media")
        window.destroy()
        cross.destroy()
    threading.Thread(target=worker, daemon=True).start()
    start_webview(args)


# ---------------------------------------------------------------------------
def start_webview(args):
    kwargs = {"gui": "edgechromium", "debug": False}
    if args.private is not None:
        kwargs["private_mode"] = bool(args.private)
    if args.storage:
        kwargs["storage_path"] = args.storage
    webview.start(**kwargs)


SCENARIOS = {
    "payload": scenario_payload, "eval_js": scenario_eval_js, "dialog": scenario_dialog,
    "storage": scenario_storage, "lifetime": scenario_lifetime, "media": scenario_media,
}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenario", required=True, choices=sorted(SCENARIOS))
    parser.add_argument("--variant", default="")
    parser.add_argument("--phase", default="set")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--private", type=int, default=None)
    parser.add_argument("--storage", default=None)
    parser.add_argument("--watchdog", type=int, default=WATCHDOG_SECONDS)
    args = parser.parse_args()
    RESULT.update(scenario=args.scenario, variant=args.variant, private_mode=args.private, storage_path=bool(args.storage))
    watchdog(args.watchdog)
    SCENARIOS[args.scenario](args)
    RESULT["total_seconds"] = round(time.time() - T0, 2)
    RESULT["tree_pids_at_exit"] = RESULT.get("tree", {}).get("webview2_pids", []) or RESULT.get("with_main", {}).get("webview2_pids", [])
    common.emit_result(RESULT)
    os._exit(0)


if __name__ == "__main__":
    main()
