"""
scripts/poc/run_poc.py
Task 13 PoC 전체 시나리오를 차례로 실행하고 결과를 scratch/poc/results.json 에 모은다.

    python scripts/poc/run_poc.py [시나리오 이름 ...]

각 시나리오는 별도 프로세스다. 끝난 뒤 6초 기다려 그 프로세스가 만든 msedgewebview2.exe 가 남았는지 PID 로 확인한다
(다른 앱의 WebView2 프로세스는 건드리지 않는다). 임시 저장소는 매번 새로 만들고 지운다.
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
import poc_common as common  # noqa: E402

POC = os.path.join(HERE, "webview_poc.py")
OUT_DIR = os.path.join(ROOT, "scratch", "poc")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def run(name, *args, timeout=150):
    cmd = [sys.executable, POC, "--scenario", name, *map(str, args)]
    started = time.time()
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                          env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    line = next((l for l in proc.stdout.splitlines() if l.startswith(common.RESULT_PREFIX)), None)
    result = json.loads(line[len(common.RESULT_PREFIX):]) if line else {"error": "no result", "stdout": proc.stdout[-2000:], "stderr": proc.stderr[-2000:]}
    result["exit_code"] = proc.returncode
    result["wall_seconds"] = round(time.time() - started, 1)
    return result


def residual(result, wait=6):
    pids = set(result.get("tree_pids_at_exit") or [])
    if not pids:
        return None
    time.sleep(wait)
    alive = [p for p in common.list_processes() if p["ProcessId"] in pids and str(p["Name"]).lower() == "msedgewebview2.exe"]
    return [p["ProcessId"] for p in alive]


def main():
    wanted = set(sys.argv[1:])
    os.makedirs(OUT_DIR, exist_ok=True)
    results = {}

    def want(name):
        return not wanted or name in wanted

    def record(key, result):
        result["residual_webview2_pids"] = residual(result)
        results[key] = result
        print(f"[{key}] exit={result.get('exit_code')} wall={result.get('wall_seconds')}s residual={result['residual_webview2_pids']}", flush=True)

    if want("payload"):
        record("payload", run("payload"))
    if want("eval_js"):
        record("eval_js", run("eval_js"))
    if want("dialog"):
        for variant in ("wv_thread", "tk_thread", "wv_jsapi", "tk_jsapi"):
            record(f"dialog:{variant}", run("dialog", "--variant", variant, "--watchdog", 60, timeout=90))
    if want("lifetime"):
        for variant in ("main_only", "anchor_hidden", "anchor_recreate"):
            record(f"lifetime:{variant}", run("lifetime", "--variant", variant, "--watchdog", 60, timeout=90))
    if want("media"):
        record("media", run("media"))
    if want("storage"):
        port_a, port_b = free_port(), free_port()
        cases = [
            ("persist_same_port", dict(private=0, ports=(port_a, port_a, port_a), storage=True)),
            ("persist_changed_port", dict(private=0, ports=(port_a, port_b), storage=True)),
            ("private_default_same_port", dict(private=None, ports=(port_a, port_a), storage=False)),
            ("private_true_with_storage_path", dict(private=1, ports=(port_a, port_a), storage=True)),
        ]
        for name, case in cases:
            storage = tempfile.mkdtemp(prefix="poc-storage-") if case["storage"] else None
            runs = []
            try:
                for phase, port in zip(["set"] + ["get"] * (len(case["ports"]) - 1), case["ports"]):
                    args = ["--phase", phase, "--port", port, "--watchdog", 60]
                    if case["private"] is not None:
                        args += ["--private", case["private"]]
                    if storage:
                        args += ["--storage", storage]
                    result = run("storage", *args, timeout=90)
                    runs.append({"phase": phase, "port": port, "page": result.get("page"), "storage_after": result.get("storage_dir_after_exit"),
                                 "exit_code": result.get("exit_code")})
                    time.sleep(2)
            finally:
                if storage:
                    shutil.rmtree(storage, ignore_errors=True)
            results[f"storage:{name}"] = {"runs": runs}
            print(f"[storage:{name}] " + json.dumps([(r['phase'], (r['page'] or {}).get('localStorage'), (r['page'] or {}).get('indexedDB')) for r in runs]), flush=True)

    path = os.path.join(OUT_DIR, "results.json" if not wanted else "results_partial.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)
    print("saved", path)


if __name__ == "__main__":
    main()
