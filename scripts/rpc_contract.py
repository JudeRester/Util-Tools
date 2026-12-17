"""
Util-Tools - RPC 계약(Contract) 정적 수집기
=============================================================================
Python 백엔드와 JavaScript 프론트엔드 사이의 호출 표면을 코드 실행 없이 정적으로 수집하고,
기준선(tests/rpc_contract_snapshot.json)과 비교합니다.

수집 항목:
1. python_exposed : Python 측 RPC 공개 함수 (@eel.expose / @rpc.expose)
2. python_pushes  : Python -> JS 푸시 호출 (eel.on_x(...) / rpc.emit('on_x', ...))
3. js_referenced  : JS 측 eel.<fn> 참조 (호출 및 typeof/존재 검사 포함)
4. js_handlers    : JS 측 푸시 수신 핸들러 (eel.expose(fn, 'name'))

불일치(drift) 분류:
- 게이트 대상(신규 발생 시 실패)
  * js_calls_without_python_expose : JS가 참조하지만 Python에 공개되지 않은 함수
  * python_pushes_without_js_handler : Python이 푸시하지만 JS 수신 핸들러가 없는 이벤트
  * duplicate_python_exposes : 같은 이름의 중복 공개 (Eel은 나중 정의로 조용히 덮어씀)
- 참고용
  * js_handlers_without_python_push, python_exposed_unused_by_js

사용법:
  python scripts/rpc_contract.py                    # 리포트 출력
  python scripts/rpc_contract.py --check            # 기준선과 비교 (불일치 시 종료 코드 1)
  python scripts/rpc_contract.py --update-snapshot  # 의도된 변경 후 기준선 갱신
  python scripts/rpc_contract.py --json             # 수집 결과를 JSON으로 출력
=============================================================================
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SNAPSHOT_PATH = PROJECT_ROOT / "tests" / "rpc_contract_snapshot.json"
SNAPSHOT_VERSION = 1

# Python 스캔 제외 디렉토리 (벤치마크/테스트/스크래치는 RPC 표면이 아님)
PY_EXCLUDE_DIRS = {
    ".git", "__pycache__", "venv", "env", ".venv", "build", "dist", "data", "models",
    "emails", ".agents", "scratch", "scripts", "tests", "docs", "web", "templates",
}
PY_SUFFIXES = {".py", ".pyw"}

# 웹 스캔 제외 파일: eel_bridge.js 는 webview2 모드의 eel 런타임 자체다(Eel 이 생성하는 /eel.js 와 같은 위치). 동적 eel[name] 을 쓴다.
WEB_EXCLUDE_FILES = {"eel_bridge.js"}

# RPC 모듈 별칭 (core.rpc 도입 이후에도 같은 수집기가 동작하도록 두 이름을 모두 인식)
RPC_MODULE_NAMES = {"eel", "rpc"}

# eel 모듈의 런타임 API (푸시 호출이 아님)
EEL_RUNTIME_ATTRS = {
    "init", "start", "show", "sleep", "spawn", "expose", "btl", "set_host",
    "register_eel_routes", "exposed_functions", "exposed_javascript_functions",
}

# JS 측 eel 런타임 속성 (공개 함수 참조가 아님)
JS_RUNTIME_ATTRS = {"expose"}

JS_REF_RE = re.compile(r"(?<![\w$/.])(?:window\.)?eel\.([A-Za-z_$][\w$]*)")
JS_EXPOSE_RE = re.compile(
    r"(?<![\w$/.])(?:window\.)?eel\.expose\(\s*([A-Za-z_$][\w$]*)\s*(?:,\s*(['\"])([\w$]+)\2)?"
)
# eel[name] 처럼 이름이 변수인 접근만 동적 접근이다. eel['expose'] 같은 문자열 리터럴 인덱스는 정적 참조로 본다.
JS_DYNAMIC_RE = re.compile(r"(?<![\w$/.])(?:window\.)?eel\[(?!['\"])")


# ---------------------------------------------------------------------------
# 파일 탐색
# ---------------------------------------------------------------------------
def _iter_python_files(root: Path) -> Iterable[Path]:
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in PY_EXCLUDE_DIRS]
        for name in sorted(filenames):
            if Path(name).suffix in PY_SUFFIXES:
                yield Path(dirpath) / name


def _iter_web_files(root: Path) -> Iterable[Path]:
    web = root / "web"
    if not web.is_dir():
        return
    for dirpath, _dirnames, filenames in os.walk(web):
        for name in sorted(filenames):
            if name.endswith(".min.js") or name in WEB_EXCLUDE_FILES:
                continue
            if name.endswith((".js", ".html")):
                yield Path(dirpath) / name


def _rel(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


# 이음새 구현은 RPC 표면의 '사용처'가 아니라 구현이다.
#  - core/rpc.py, core/rpc_<adapter>.py : eel.expose(name)(func), getattr(eel, "_websockets") 같은 코드
#  - core/modules.py : 비활성 모듈의 이름을 동적으로 읽어 rpc.expose(name)(stub) 으로 등록하는 코드
# 이런 코드가 공개/푸시로 오탐되므로 수집에서 제외한다.
_SEAM_FILE_RE = re.compile(r"^core/(rpc(_\w+)?|modules)\.py$")


def _is_seam_file(rel: str) -> bool:
    return bool(_SEAM_FILE_RE.match(rel))


# ---------------------------------------------------------------------------
# Python 수집 (AST)
# ---------------------------------------------------------------------------
def _is_rpc_attr(node: ast.AST, attr: Optional[str] = None) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id in RPC_MODULE_NAMES
        and (attr is None or node.attr == attr)
    )


def _const_str(node: Optional[ast.AST]) -> Optional[str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _decorator_exposed_name(func_name: str, decorator: ast.AST) -> Optional[str]:
    """@eel.expose / @eel.expose('alias') / @rpc.expose(...) 형태에서 공개 이름을 반환."""
    if isinstance(decorator, ast.Call):
        if _is_rpc_attr(decorator.func, "expose"):
            alias = _const_str(decorator.args[0]) if decorator.args else None
            if alias is None:
                for kw in decorator.keywords:
                    if kw.arg == "name":
                        alias = _const_str(kw.value)
            return alias or func_name
        return None
    if _is_rpc_attr(decorator, "expose"):
        return func_name
    return None


def _add(bucket: Dict[str, List[str]], name: str, file_rel: str) -> None:
    bucket.setdefault(name, []).append(file_rel)


def collect_python(root: Path) -> Dict[str, Any]:
    exposed: Dict[str, List[str]] = {}
    pushes: Dict[str, List[str]] = {}
    errors: List[str] = []

    for path in _iter_python_files(root):
        rel = _rel(path, root)
        if _is_seam_file(rel):
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
        except (SyntaxError, UnicodeDecodeError) as exc:
            errors.append(f"{rel}: {exc}")
            continue

        decorator_calls = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for dec in node.decorator_list:
                    name = _decorator_exposed_name(node.name, dec)
                    if name:
                        _add(exposed, name, rel)
                    if isinstance(dec, ast.Call):
                        decorator_calls.add(id(dec))

        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or id(node) in decorator_calls:
                continue
            func = node.func

            # 프로그래밍 방식 공개: eel.expose(func) / eel.expose(func, 'alias')
            if _is_rpc_attr(func, "expose") and node.args and isinstance(node.args[0], ast.Name):
                alias = _const_str(node.args[1]) if len(node.args) > 1 else None
                _add(exposed, alias or node.args[0].id, rel)
                continue

            # eel.on_x(...) 직접 푸시 (런타임 API 제외)
            if (
                isinstance(func, ast.Attribute)
                and isinstance(func.value, ast.Name)
                and func.value.id == "eel"
                and func.attr not in EEL_RUNTIME_ATTRS
            ):
                _add(pushes, func.attr, rel)
                continue

            # rpc.emit('on_x', ...) 푸시
            if _is_rpc_attr(func, "emit") and node.args:
                event = _const_str(node.args[0])
                if event:
                    _add(pushes, event, rel)
                continue

            # hasattr(eel, 'on_x') / getattr(eel, 'on_x', None) 존재 검사형 푸시
            if (
                isinstance(func, ast.Name)
                and func.id in ("hasattr", "getattr")
                and len(node.args) >= 2
                and isinstance(node.args[0], ast.Name)
                and node.args[0].id == "eel"
            ):
                probe = _const_str(node.args[1])
                if probe and probe not in EEL_RUNTIME_ATTRS:
                    _add(pushes, probe, rel)

    return {"exposed": exposed, "pushes": pushes, "errors": errors}


# ---------------------------------------------------------------------------
# JavaScript 수집 (주석/문자열 마스킹 후 정규식)
# ---------------------------------------------------------------------------
# 직전 토큰이 이 문자들이면 '/'는 나눗셈이 아니라 정규식 리터럴의 시작이다.
_REGEX_PRECEDERS = set("(,=:[!&|?{};+-*%<>~^")
_REGEX_KEYWORDS = {"return", "typeof", "case", "in", "of", "delete", "void", "throw", "else", "do", "new"}


def _regex_allowed_at(src: str, pos: int) -> bool:
    """src[pos]의 '/'가 정규식 리터럴 시작인지 직전 유효 문자로 판정한다."""
    j = pos - 1
    while j >= 0 and src[j] in " \t\r\n":
        j -= 1
    if j < 0:
        return True
    ch = src[j]
    if ch in _REGEX_PRECEDERS:
        return True
    if ch.isalnum() or ch in "_$":
        k = j
        while k >= 0 and (src[k].isalnum() or src[k] in "_$"):
            k -= 1
        return src[k + 1:j + 1] in _REGEX_KEYWORDS
    return False


def _skip_regex_literal(src: str, pos: int) -> int:
    """src[pos]가 정규식 리터럴의 여는 '/'일 때, 닫는 '/' 다음 위치(플래그 제외)를 반환한다."""
    n = len(src)
    i = pos + 1
    in_class = False
    while i < n:
        c = src[i]
        if c == "\n":
            return i  # 닫히지 않은 경우 줄 끝에서 복구
        if c == "\\":
            i += 2
            continue
        if c == "[":
            in_class = True
        elif c == "]":
            in_class = False
        elif c == "/" and not in_class:
            return i + 1
        i += 1
    return n


def mask_js(src: str) -> str:
    """주석, 문자열, 정규식 리터럴 내용을 공백으로 치환해 코드 위치만 남긴다 (줄 번호/길이 보존)."""
    out: List[str] = []
    i, n = 0, len(src)
    state: Optional[str] = None  # None | "'" | '"' | "`" | "//" | "/*"
    # 템플릿 리터럴의 ${ ... } 표현식 내부 중괄호 깊이 스택 (중첩 템플릿 지원)
    tpl_stack: List[int] = []
    while i < n:
        c = src[i]
        nxt = src[i + 1] if i + 1 < n else ""
        if state is None:
            if tpl_stack:
                if c == "{":
                    tpl_stack[-1] += 1
                elif c == "}":
                    tpl_stack[-1] -= 1
                    if tpl_stack[-1] == 0:
                        tpl_stack.pop()
                        state = "`"  # 표현식이 끝나 바깥 템플릿 문자열로 복귀
                        out.append(" ")
                        i += 1
                        continue
            if c == "/" and nxt == "/":
                state = "//"
                out.append("  ")
                i += 2
                continue
            if c == "/" and nxt == "*":
                state = "/*"
                out.append("  ")
                i += 2
                continue
            if c == "/" and _regex_allowed_at(src, i):
                end = _skip_regex_literal(src, i)
                out.append("/" + " " * max(0, end - i - 1))
                i = end
                continue
            if c in "'\"`":
                state = c
            out.append(c)
            i += 1
        elif state == "//":
            if c == "\n":
                state = None
                out.append("\n")
            else:
                out.append(" ")
            i += 1
        elif state == "/*":
            if c == "*" and nxt == "/":
                state = None
                out.append("  ")
                i += 2
                continue
            out.append("\n" if c == "\n" else " ")
            i += 1
        else:  # 문자열/템플릿 리터럴
            if c == "\\":
                out.append(" \n" if nxt == "\n" else "  ")
                i += 2
                continue
            if state == "`" and c == "$" and nxt == "{":
                tpl_stack.append(1)
                state = None  # ${ ... } 내부는 코드로 취급
                out.append("  ")
                i += 2
                continue
            if c == state:
                state = None
                out.append(c)
                i += 1
                continue
            if c == "\n" and state in ("'", '"'):
                state = None  # 닫히지 않은 문자열(정규식 리터럴 등)은 줄 끝에서 복구
                out.append("\n")
                i += 1
                continue
            out.append("\n" if c == "\n" else " ")
            i += 1
    return "".join(out)


def collect_js(root: Path) -> Dict[str, Any]:
    referenced: Dict[str, List[str]] = {}
    handlers: Dict[str, List[str]] = {}
    dynamic: List[str] = []
    errors: List[str] = []

    for path in _iter_web_files(root):
        rel = _rel(path, root)
        try:
            text = path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError as exc:
            errors.append(f"{rel}: {exc}")
            continue

        # HTML은 주석/문자열 구분 없이 원문 스캔, JS는 마스킹 후 스캔
        code = text if path.suffix == ".html" else mask_js(text)

        # 핸들러 이름은 문자열 인자를 읽어야 하므로 원문에서도 확인하되, 주석 구간은 마스크 결과와 대조한다.
        for match in JS_EXPOSE_RE.finditer(code if path.suffix == ".html" else _unmask_expose_args(text, code)):
            handler = match.group(3) or match.group(1)
            _add(handlers, handler, rel)

        for match in JS_REF_RE.finditer(code):
            name = match.group(1)
            if name in JS_RUNTIME_ATTRS or name.startswith("_"):
                continue
            _add(referenced, name, rel)

        if JS_DYNAMIC_RE.search(code):
            dynamic.append(rel)

    return {"referenced": referenced, "handlers": handlers, "dynamic": sorted(set(dynamic)), "errors": errors}


def _unmask_expose_args(original: str, masked: str) -> str:
    """eel.expose( 호출 위치(마스크 기준, 즉 주석 밖)만 원문으로 복원한 텍스트를 만든다."""
    pieces: List[str] = []
    cursor = 0
    for match in re.finditer(r"(?<![\w$/.])(?:window\.)?eel\.expose\(", masked):
        start = match.start()
        end = min(len(original), match.end() + 120)
        pieces.append(" " * (start - cursor))
        pieces.append(original[start:end])
        cursor = end
    pieces.append(" " * max(0, len(original) - cursor))
    return "".join(pieces)


# ---------------------------------------------------------------------------
# 계약 조립 및 분석
# ---------------------------------------------------------------------------
def _sorted_unique(bucket: Dict[str, List[str]]) -> Dict[str, List[str]]:
    return {name: sorted(set(files)) for name, files in sorted(bucket.items())}


def collect_contract(root: Path = PROJECT_ROOT) -> Dict[str, Any]:
    py = collect_python(root)
    js = collect_js(root)
    return {
        "version": SNAPSHOT_VERSION,
        "python_exposed": _sorted_unique(py["exposed"]),
        "python_pushes": _sorted_unique(py["pushes"]),
        "js_referenced": _sorted_unique(js["referenced"]),
        "js_handlers": _sorted_unique(js["handlers"]),
        "js_dynamic_access": js["dynamic"],
        "errors": sorted(py["errors"] + js["errors"]),
        # 중복 공개 탐지를 위해 원본(중복 보존) 횟수를 별도로 보관
        "_python_exposed_counts": {name: len(files) for name, files in sorted(py["exposed"].items())},
    }


def analyze(contract: Dict[str, Any]) -> Dict[str, Any]:
    exposed = set(contract["python_exposed"])
    pushes = set(contract["python_pushes"])
    referenced = set(contract["js_referenced"])
    handlers = set(contract["js_handlers"])
    counts = contract.get("_python_exposed_counts", {})

    return {
        # 게이트 대상
        "js_calls_without_python_expose": sorted(referenced - exposed),
        "python_pushes_without_js_handler": sorted(pushes - handlers),
        "duplicate_python_exposes": sorted(name for name, c in counts.items() if c > 1),
        # 참고용
        "js_handlers_without_python_push": sorted(handlers - pushes),
        "python_exposed_unused_by_js": sorted(exposed - referenced),
    }


GATING_CATEGORIES = (
    "js_calls_without_python_expose",
    "python_pushes_without_js_handler",
    "duplicate_python_exposes",
)


def public_contract(contract: Dict[str, Any]) -> Dict[str, Any]:
    """스냅샷에 저장/비교할 공개 필드만 추린다."""
    return {k: v for k, v in contract.items() if not k.startswith("_")}


def build_snapshot(contract: Dict[str, Any]) -> Dict[str, Any]:
    drift = analyze(contract)
    return {
        "contract": public_contract(contract),
        "known_drift": {key: drift[key] for key in GATING_CATEGORIES},
    }


def load_snapshot(path: Path = SNAPSHOT_PATH) -> Optional[Dict[str, Any]]:
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def write_snapshot(contract: Dict[str, Any], path: Path = SNAPSHOT_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(build_snapshot(contract), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def compare_with_snapshot(contract: Dict[str, Any], snapshot: Dict[str, Any]) -> List[str]:
    """기준선과 현재 계약의 차이를 사람이 읽을 수 있는 문장으로 반환 (빈 목록이면 일치)."""
    problems: List[str] = []
    current = public_contract(contract)
    base = snapshot["contract"]

    for section in ("python_exposed", "python_pushes", "js_referenced", "js_handlers"):
        cur, old = current[section], base.get(section, {})
        added = sorted(set(cur) - set(old))
        removed = sorted(set(old) - set(cur))
        moved = sorted(name for name in set(cur) & set(old) if cur[name] != old[name])
        if added:
            problems.append(f"[{section}] 추가됨: {', '.join(added)}")
        if removed:
            problems.append(f"[{section}] 제거됨: {', '.join(removed)}")
        if moved:
            problems.append(f"[{section}] 정의 파일 변경: {', '.join(moved)}")

    if current["js_dynamic_access"] != base.get("js_dynamic_access", []):
        problems.append("[js_dynamic_access] 동적 eel[...] 접근 파일 목록이 변경됨")
    if current["errors"]:
        problems.append(f"[errors] 수집 오류: {current['errors']}")

    drift = analyze(contract)
    for key in GATING_CATEGORIES:
        new_items = sorted(set(drift[key]) - set(snapshot.get("known_drift", {}).get(key, [])))
        if new_items:
            problems.append(f"[drift:{key}] 신규 불일치: {', '.join(new_items)}")
    return problems


# ---------------------------------------------------------------------------
# 리포트
# ---------------------------------------------------------------------------
def _print_list(title: str, items: List[str], limit: int = 60) -> None:
    print(f"  {title} ({len(items)})")
    for item in items[:limit]:
        print(f"    - {item}")
    if len(items) > limit:
        print(f"    ... 외 {len(items) - limit}건")


def print_report(contract: Dict[str, Any]) -> None:
    drift = analyze(contract)
    print("=" * 68)
    print("  RPC 계약 리포트")
    print("=" * 68)
    print(f"  Python 공개 함수      : {len(contract['python_exposed'])}")
    print(f"  Python -> JS 푸시     : {len(contract['python_pushes'])}")
    print(f"  JS 참조 (eel.<fn>)    : {len(contract['js_referenced'])}")
    print(f"  JS 푸시 수신 핸들러   : {len(contract['js_handlers'])}")
    if contract["js_dynamic_access"]:
        print(f"  동적 eel[...] 접근    : {', '.join(contract['js_dynamic_access'])}")
    if contract["errors"]:
        _print_list("수집 오류", contract["errors"])
    print("-" * 68)
    print("  [게이트 대상 불일치]")
    for key in GATING_CATEGORIES:
        _print_list(key, drift[key])
    print("  [참고용]")
    _print_list("js_handlers_without_python_push", drift["js_handlers_without_python_push"])
    _print_list("python_exposed_unused_by_js", drift["python_exposed_unused_by_js"])
    print("=" * 68)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Python <-> JS RPC 계약 정적 수집기")
    parser.add_argument("--check", action="store_true", help="기준선과 비교하고 차이가 있으면 종료 코드 1")
    parser.add_argument("--update-snapshot", action="store_true", help="현재 계약으로 기준선을 갱신")
    parser.add_argument("--json", action="store_true", help="수집 결과를 JSON으로 출력")
    args = parser.parse_args(argv)

    contract = collect_contract()

    if args.update_snapshot:
        write_snapshot(contract)
        print(f"기준선 갱신: {SNAPSHOT_PATH.relative_to(PROJECT_ROOT).as_posix()}")
        return 0

    if args.json:
        print(json.dumps(public_contract(contract), ensure_ascii=False, indent=2, sort_keys=True))
        return 0

    print_report(contract)

    if args.check:
        snapshot = load_snapshot()
        if snapshot is None:
            print("기준선 파일이 없습니다. --update-snapshot 으로 먼저 생성하세요.")
            return 1
        problems = compare_with_snapshot(contract, snapshot)
        if problems:
            print("\n기준선과 차이가 있습니다:")
            for line in problems:
                print(f"  * {line}")
            return 1
        print("\n기준선과 일치합니다.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
