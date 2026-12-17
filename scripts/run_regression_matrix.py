"""
scripts/run_regression_matrix.py - 이슈 #1 회귀 매트릭스 일괄 실행 (Task 18)

    python scripts/run_regression_matrix.py              # 클립보드를 건드리지 않는 항목 전부
    python scripts/run_regression_matrix.py --with-paste # 실제 Ctrl+V 붙여넣기 확인 포함(클립보드 내용이 바뀐다)
    python scripts/run_regression_matrix.py --out docs/plans/regression_matrix_result.md

항목
  1. 프런트엔드 테스트(헤드리스 Chrome) 8개 파일 × 서버 모드 2개(Eel 서버 / webview2 HttpServer+브리지)
  2. 실제 앱 기능 매트릭스(scripts/test_app_module_matrix.py): Eel, webview2 각각 모든 탭/위젯 탭
  3. 실제 앱 webview2 E2E(scripts/test_app_webview2_functional.py)
  4. Eel 서버 기능 스크립트(scripts/test_rpc_seam_functional.py)
  5. (선택) 실제 붙여넣기(scripts/test_webview_paste_functional.py)
모두 격리된 임시 APP_DIR 에서 실행한다. 실행 중에 테스트 창이 화면에 뜬다.
"""
import argparse
import os
import re
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FRONTEND = ["tests.test_frontend_smoke", "tests.test_frontend_modules", "tests.test_frontend_widget",
            "tests.test_frontend_module_manager", "tests.test_frontend_modal_escape", "tests.test_frontend_http_auth",
            "tests.test_frontend_storage_migration", "tests.test_frontend_webview_bridge"]


def run(cmd, env_extra=None, timeout=1800):
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    env.update(env_extra or {})
    started = time.time()
    proc = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    return proc.returncode, proc.stdout + proc.stderr, round(time.time() - started)


def unittest_summary(output):
    ran = re.search(r"^Ran (\d+) tests?", output, re.M)
    failed = re.search(r"^FAILED \((.*)\)", output, re.M)
    return f"{ran.group(1) if ran else '?'}건, " + (f"실패 {failed.group(1)}" if failed else "통과")


def script_summary(output):
    line = next((l for l in reversed(output.splitlines()) if l.startswith("RESULT ")), "")
    m = re.search(r'"failed": (\d+), "total": (\d+)', line)
    if m:
        return f"{int(m.group(2)) - int(m.group(1))}/{m.group(2)} 통과"
    m = re.search(r'"failed": (\d+)', line)
    if m:
        return "통과" if m.group(1) == "0" else f"실패 {m.group(1)}"
    tail = next((l for l in reversed(output.splitlines()) if re.search(r"\d+/\d+", l)), "")
    return tail.strip() or "결과 줄 없음"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--with-paste", action="store_true")
    parser.add_argument("--out", default=None)
    args = parser.parse_args()
    rows = []

    for mode in ("eel", "bridge"):
        code, out, secs = run([sys.executable, "-m", "unittest", *FRONTEND], {"UTILTOOLS_HARNESS_MODE": mode})
        rows.append((f"프런트엔드 테스트 8개 파일 (하니스 서버: {mode})", code, unittest_summary(out), secs))
        print(rows[-1], flush=True)

    code, out, secs = run([sys.executable, "scripts/test_app_module_matrix.py", "--out", "docs/plans/regression_matrix_app.md"])
    rows.append(("실제 앱 기능 매트릭스 (Eel, webview2)", code, script_summary(out) + " (표: docs/plans/regression_matrix_app.md)", secs))
    print(rows[-1], flush=True)

    code, out, secs = run([sys.executable, "scripts/test_app_webview2_functional.py"])
    rows.append(("실제 앱 webview2 E2E", code, script_summary(out), secs))
    print(rows[-1], flush=True)

    code, out, secs = run([sys.executable, "scripts/test_rpc_seam_functional.py"])
    rows.append(("Eel 서버 기능 스크립트", code, script_summary(out), secs))
    print(rows[-1], flush=True)

    if args.with_paste:
        code, out, secs = run([sys.executable, "scripts/test_webview_paste_functional.py"])
        rows.append(("실제 Ctrl+V 붙여넣기 (webview2)", code, script_summary(out), secs))
        print(rows[-1], flush=True)

    ok = all(code == 0 for _, code, _, _ in rows)
    md = ["# 회귀 매트릭스 실행 결과 (scripts/run_regression_matrix.py)", "", f"실행: {time.strftime('%Y-%m-%d %H:%M:%S')}", "",
          "| 항목 | 결과 | 요약 | 시간(초) |", "|---|---|---|---|"]
    md += [f"| {name} | {'통과' if code == 0 else '실패'} | {summary} | {secs} |" for name, code, summary, secs in rows]
    md += ["", f"판정: {'모두 통과' if ok else '실패 있음'}", ""]
    text = "\n".join(md)
    if args.out:
        with open(os.path.join(ROOT, args.out), "w", encoding="utf-8") as f:
            f.write(text)
    print(text)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
