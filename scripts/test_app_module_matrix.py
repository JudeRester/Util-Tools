"""
scripts/test_app_module_matrix.py
실제 앱을 Eel 모드와 webview2 모드로 각각 띄워 모든 기능 탭(과 위젯 탭)을 열고 결과를 비교한다(회귀 매트릭스).

  python scripts/test_app_module_matrix.py                 # 두 모드
  python scripts/test_app_module_matrix.py --mode webview2 # 한 모드만
  python scripts/test_app_module_matrix.py --out docs/plans/regression_matrix_app.md

탭마다 확인: 패널이 활성화됨, 모듈 스크립트가 로드됨(AppModules 상태), 그동안 생긴 브라우저 콘솔 오류/예외.
모드 전체: get_modules 로 모듈 22개가 실패 없이 로드됨, 앱 로그 Traceback.
판정: webview2 에서만 생긴 콘솔 오류가 있으면 회귀(실패). 두 모드에 똑같이 있는 오류는 기존 동작으로 기록만 한다.

격리: 임시 APP_DIR, 별도 인스턴스 이름. 원격 디버깅(CDP)은 테스트 모드에서만 열린다
(Eel 의 Chrome: UTILTOOLS_BROWSER_DEBUG_PORT, WebView2: UTILTOOLS_WEBVIEW_DEBUG_PORT).
종료 코드 0 통과, 1 실패. 마지막 줄 `RESULT {json}`.
"""
import argparse
import json
import os
import subprocess
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
_argv = sys.argv
sys.argv = [sys.argv[0]]
import test_app_webview2_functional as e2e  # noqa: E402  (격리 APP_DIR, 프로세스/창 도우미)
sys.argv = _argv

TAB_SETTLE_SECONDS = 2.5


class Cdp:
    """한 페이지에 계속 붙어 콘솔 오류/예외를 모은다."""

    def __init__(self, port, path_part, timeout=60):
        import websocket
        deadline = time.time() + timeout
        target = None
        while time.time() < deadline and target is None:
            try:
                import urllib.request
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=3) as resp:
                    target = next((t for t in json.loads(resp.read()) if t.get("type") == "page" and path_part in t.get("url", "")), None)
            except Exception:
                pass
            if target is None:
                time.sleep(0.5)
        if target is None:
            raise RuntimeError(f"CDP 대상 없음: {path_part}")
        self.url = target["url"]
        self.ws = websocket.create_connection(target["webSocketDebuggerUrl"], timeout=60, suppress_origin=True)
        self._id = 0
        self.events = []
        self._lock = threading.Lock()
        for domain in ("Runtime", "Log"):
            self.send(f"{domain}.enable")

    def send(self, method, params=None, timeout=30):
        with self._lock:
            self._id += 1
            msg_id = self._id
            self.ws.send(json.dumps({"id": msg_id, "method": method, "params": params or {}}))
            deadline = time.time() + timeout
            while time.time() < deadline:
                self.ws.settimeout(max(0.1, deadline - time.time()))
                message = json.loads(self.ws.recv())
                if message.get("id") == msg_id:
                    return message.get("result", {})
                self.events.append(message)
        raise TimeoutError(method)

    def eval(self, expression, timeout=30):
        result = self.send("Runtime.evaluate", {"expression": expression, "awaitPromise": True, "returnByValue": True}, timeout)
        if "exceptionDetails" in result:
            raise RuntimeError(result["exceptionDetails"].get("exception", {}).get("description") or result["exceptionDetails"].get("text"))
        return result.get("result", {}).get("value")

    def pump(self, seconds):
        deadline = time.time() + seconds
        with self._lock:
            while time.time() < deadline:
                self.ws.settimeout(max(0.05, deadline - time.time()))
                try:
                    self.events.append(json.loads(self.ws.recv()))
                except Exception:
                    break

    def errors_since(self, mark):
        out = []
        for ev in self.events[mark:]:
            method, params = ev.get("method"), ev.get("params", {})
            if method == "Runtime.exceptionThrown":
                d = params.get("exceptionDetails", {})
                out.append("exception: " + (d.get("exception", {}).get("description") or d.get("text", "")).splitlines()[0])
            elif method == "Runtime.consoleAPICalled" and params.get("type") == "error":
                out.append("console.error: " + " ".join(str(a.get("value", a.get("description", ""))) for a in params.get("args", []))[:300])
            elif method == "Log.entryAdded" and params.get("entry", {}).get("level") == "error":
                entry = params["entry"]
                out.append(f"log: {entry.get('text', '')[:200]} {entry.get('url', '')}".strip())
        return out

    def close(self):
        try:
            self.ws.close()
        except Exception:
            pass


def normalize(error):
    """두 모드의 오류를 비교하려고 포트/모드별로 달라지는 부분을 지운다."""
    import re
    error = re.sub(r"http://127\.0\.0\.1:\d+", "http://127.0.0.1:PORT", error)
    error = re.sub(r"http://localhost:\d+", "http://localhost:PORT", error)
    return error


def run_mode(mode):
    port, widget_port = e2e.free_port(), e2e.free_port()
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    env.pop("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", None)
    if mode == "eel":
        env["UTILTOOLS_BROWSER_DEBUG_PORT"] = str(port)
        env["UTILTOOLS_WEBVIEW_DEBUG_PORT"] = str(widget_port)
    else:
        env["UTILTOOLS_WEBVIEW_DEBUG_PORT"] = str(port)
        widget_port = port
    log_path = os.path.join(e2e.APP_DIR, f"matrix_{mode}.log")
    log = open(log_path, "w", encoding="utf-8")
    proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "main.py"), f"--mode={mode}"], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
    e2e.known_pids.add(proc.pid)
    e2e.procs.append(proc)
    e2e.logs.append(log_path)
    report = {"mode": mode, "tabs": {}, "widget_tabs": {}, "modules": None, "problems": []}
    page = widget = None
    try:
        page = Cdp(port, "/index.html", timeout=90)
        e2e.wait_until(lambda: page.eval("!!window.eel && document.readyState === 'complete' && document.querySelectorAll('#tab-btn-wrapper .tab-btn').length > 3", timeout=10), timeout=60)
        time.sleep(3)   # 앱 초기화(저장된 탭 복원 등)
        mods = page.eval("eel.get_modules()().then(r => r.data.map(m => ({id: m.id, state: m.state, tab: m.frontend && m.frontend.tab, enabled: m.enabled})))")
        report["modules"] = {m["id"]: m["state"] for m in mods}
        tabs = [m["tab"] for m in mods if m["enabled"] and m.get("tab")]
        mark = len(page.events)
        report["startup_errors"] = [normalize(e) for e in page.errors_since(0)]
        # 자기 확인: 일부러 낸 콘솔 오류를 실제로 잡는지(오류 0 이 수집 실패 때문이 아님을 보인다)
        probe_mark = len(page.events)
        page.eval("console.error('matrix-self-check'); true")
        page.pump(0.5)
        report["self_check_captured"] = any("matrix-self-check" in e for e in page.errors_since(probe_mark))
        report["adapter"] = page.eval("window.eel && window.eel.__isBridge ? 'bridge' : 'eel.js'")
        for tab in tabs:
            mark = len(page.events)
            page.eval(f"switchTab('{tab}'); true")
            active = e2e.wait_until(lambda: page.eval("(document.querySelector('.tab-pane.active') || {}).id", timeout=10) == f"tab-{tab}", timeout=20)
            page.pump(TAB_SETTLE_SECONDS)
            report["tabs"][tab] = {"active": bool(active), "errors": [normalize(e) for e in page.errors_since(mark)]}
        page.eval("switchTab('system'); true")
        # 위젯
        try:
            widget = Cdp(widget_port, "/widget.html", timeout=30)
            for wtab in widget.eval("Array.from(document.querySelectorAll('.wtab-btn')).map(b => b.dataset.tab)") or []:
                mark = len(widget.events)
                widget.eval(f"document.querySelector('.wtab-btn[data-tab=\"{wtab}\"]').click(); true")
                widget.pump(1.5)
                shown = widget.eval(f"(() => {{ const b = document.querySelector('.wtab-btn[data-tab=\"{wtab}\"]'); return !!b && b.classList.contains('active'); }})()")
                report["widget_tabs"][wtab] = {"active": bool(shown), "errors": [normalize(e) for e in widget.errors_since(mark)]}
        except Exception as exc:  # noqa: BLE001
            report["problems"].append(f"위젯 확인 실패: {exc!r}")
        try:
            page.eval("eel.shutdown_app()().then(r => r.status)", timeout=10)
        except Exception:
            pass
        e2e.wait_until(lambda: proc.poll() is not None, timeout=40)
    except Exception as exc:  # noqa: BLE001
        report["problems"].append(repr(exc))
    finally:
        for c in (page, widget):
            if c:
                c.close()
        if proc.poll() is None:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
        log.close()
    with open(log_path, encoding="utf-8", errors="replace") as f:
        text = f.read()
    report["traceback_in_log"] = "Traceback" in text
    report["log_mode_line"] = next((l for l in text.splitlines() if "실행 모드" in l), "")
    return report


def compare(reports):
    eel, wv = reports.get("eel"), reports.get("webview2")
    rows, failures = [], []
    for r in reports.values():
        failed = [m for m, s in (r["modules"] or {}).items() if s != "enabled"]
        if r["modules"] is None:
            failures.append(f"[{r['mode']}] 모듈 목록을 받지 못함: {r['problems']}")
        elif failed:
            failures.append(f"[{r['mode']}] 활성이 아닌 모듈: {failed}")
        if not r.get("self_check_captured"):
            failures.append(f"[{r['mode']}] 콘솔 오류 수집 자기 확인 실패")
        expected = "bridge" if r["mode"] == "webview2" else "eel.js"
        if r.get("adapter") != expected:
            failures.append(f"[{r['mode']}] 프런트엔드 RPC 경로가 {r.get('adapter')} (기대 {expected})")
        if r["traceback_in_log"]:
            failures.append(f"[{r['mode']}] 앱 로그에 Traceback")
        failures += [f"[{r['mode']}] {p}" for p in r["problems"]]
    tabs = sorted(set().union(*[set(r["tabs"]) for r in reports.values()]))
    for kind, key in (("탭", "tabs"), ("위젯 탭", "widget_tabs")):
        names = sorted(set().union(*[set(r[key]) for r in reports.values()]))
        for name in names:
            cells = {}
            for mode, r in reports.items():
                info = r[key].get(name)
                cells[mode] = info
                if info is None:
                    failures.append(f"[{mode}] {kind} '{name}' 를 확인하지 못함")
                elif not info["active"]:
                    failures.append(f"[{mode}] {kind} '{name}' 가 활성화되지 않음")
            new_in_wv = []
            if eel and wv and cells.get("eel") and cells.get("webview2"):
                new_in_wv = sorted(set(cells["webview2"]["errors"]) - set(cells["eel"]["errors"]))
                if new_in_wv:
                    failures.append(f"[webview2] {kind} '{name}' 에서만 생긴 오류: {new_in_wv}")
            elif wv and cells.get("webview2") and cells["webview2"]["errors"] and not eel:
                new_in_wv = cells["webview2"]["errors"]
            rows.append((kind, name, cells, new_in_wv))
    return rows, failures


def to_markdown(reports, rows, failures):
    modes = list(reports)
    lines = ["# 실제 앱 기능 매트릭스 (scripts/test_app_module_matrix.py 생성)", "",
             f"생성: {time.strftime('%Y-%m-%d %H:%M:%S')}. 모드: {', '.join(modes)}.", "",
             "| 구분 | 이름 | " + " | ".join(modes) + " | webview2 에서만 생긴 오류 |",
             "|---|---|" + "---|" * len(modes) + "---|"]
    for kind, name, cells, new in rows:
        def cell(info):
            if info is None:
                return "확인 못 함"
            mark = "열림" if info["active"] else "안 열림"
            return f"{mark}, 콘솔 오류 {len(info['errors'])}"
        lines.append(f"| {kind} | {name} | " + " | ".join(cell(cells.get(m)) for m in modes) + f" | {len(new) if new else '-'} |")
    lines += ["", "## 모드별 요약", ""]
    for mode, r in reports.items():
        states = r["modules"] or {}
        lines.append(f"- **{mode}**: 모듈 {len(states)}개 중 활성 {sum(1 for s in states.values() if s == 'enabled')}개, "
                     f"앱 로그 Traceback {'있음' if r['traceback_in_log'] else '없음'}, 시작 시 콘솔 오류 {len(r.get('startup_errors', []))}개, "
                     f"프런트엔드 RPC 경로 {r.get('adapter')}, 콘솔 오류 수집 자기 확인 {'통과' if r.get('self_check_captured') else '실패'}, 로그: `{r.get('log_mode_line', '').split('] ')[-1][:120]}`")
    common = {}
    for kind, name, cells, new in rows:
        for mode in modes:
            for err in (cells.get(mode) or {}).get("errors", []):
                common.setdefault(err, set()).add(f"{mode}:{name}")
    if common:
        lines += ["", "## 기록된 콘솔 오류", ""]
        for err, where in sorted(common.items()):
            lines.append(f"- `{err[:200]}` ({', '.join(sorted(where))})")
    lines += ["", "## 판정", ""]
    lines += [f"- 실패: {f}" for f in failures] or ["- 실패 없음"]
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["eel", "webview2", "both"], default="both")
    parser.add_argument("--out", default=None)
    args = parser.parse_args()
    modes = ["eel", "webview2"] if args.mode == "both" else [args.mode]
    reports = {}
    try:
        for mode in modes:
            print(f"== {mode}", flush=True)
            reports[mode] = run_mode(mode)
            time.sleep(3)
    finally:
        e2e.cleanup()
    rows, failures = compare(reports)
    md = to_markdown(reports, rows, failures)
    if args.out:
        with open(os.path.join(ROOT, args.out) if not os.path.isabs(args.out) else args.out, "w", encoding="utf-8") as f:
            f.write(md)
    print(md)
    print("RESULT " + json.dumps({"failed": len(failures), "failures": failures, "reports": reports}, ensure_ascii=False), flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
