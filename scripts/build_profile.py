"""
scripts/build_profile.py
빌드 프로파일(build_profiles.json)과 모듈 매니페스트로 PyInstaller 입력을 계산한다.

    python scripts/build_profile.py lite            # 포함/제외 요약
    python scripts/build_profile.py lite --json     # 기계 판독용
    python scripts/build_profile.py lite --check    # 정합성 검사만 (오류 시 종료 코드 1)

UtilTools.spec 은 환경 변수 UTILTOOLS_BUILD_PROFILE (기본 full) 로 프로파일을 고르고
이 모듈의 spec_inputs() 결과를 사용한다. build.bat --profile full|lite 가 환경 변수를 설정한다.

규칙
- 핵심 모듈은 뺄 수 없다.
- 뺀 모듈에 필수 의존하는 모듈(전이적)도 함께 뺀다.
- 제외 패키지 = 뺀 모듈의 packages - 남은 모듈의 packages - keep_packages.
- 남은 모듈의 서비스가 제외 패키지를 모듈 최상위에서 임포트하면 오류다(번들에 없어서 시작 때 실패한다).
"""
import ast
import json
import os
import sys
from typing import Any, Dict, List, Optional, Sequence

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
sys.path.insert(0, os.path.join(_ROOT, "scripts"))



def _modules():
    """core.modules 를 처음 쓸 때 임포트한다. UtilTools.spec 이 이 모듈을 임포트해도 부작용이 없게 하려는 것이다."""
    import core.modules as modules_mod
    return modules_mod

PROFILES_FILE = "build_profiles.json"
DEFAULT_PROFILE = "full"


class BuildProfileError(Exception):
    pass


def load_profiles(root: str = _ROOT) -> Dict[str, Any]:
    path = os.path.join(root, PROFILES_FILE)
    try:
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
    except (OSError, ValueError) as exc:
        raise BuildProfileError(f"{PROFILES_FILE} 를 읽을 수 없습니다: {exc}")
    if not isinstance(data.get("profiles"), dict) or DEFAULT_PROFILE not in data["profiles"]:
        raise BuildProfileError(f"{PROFILES_FILE} 에 '{DEFAULT_PROFILE}' 프로파일이 필요합니다")
    return data


def _str_list(value: Any, name: str) -> List[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise BuildProfileError(f"{name} 은 문자열 배열이어야 합니다")
    return list(value)


def _top_level_imports(path: str) -> List[str]:
    """모듈 최상위(함수/클래스 밖, try/if 포함)에서 임포트하는 최상위 패키지 이름."""
    with open(path, encoding="utf-8-sig") as f:
        tree = ast.parse(f.read(), filename=path)
    found: List[str] = []

    def visit(statements) -> None:
        for node in statements:
            if isinstance(node, ast.Import):
                found.extend(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                found.append(node.module.split(".")[0])
            elif isinstance(node, (ast.Try, ast.If, ast.With)):
                for field in ("body", "orelse", "finalbody"):
                    visit(getattr(node, field, []) or [])
                for handler in getattr(node, "handlers", []) or []:
                    visit(handler.body)

    visit(tree.body)
    return found


def plan(root: str = _ROOT, profile_name: str = DEFAULT_PROFILE) -> Dict[str, Any]:
    data = load_profiles(root)
    if profile_name not in data["profiles"]:
        raise BuildProfileError(f"알 수 없는 프로파일 '{profile_name}' (사용 가능: {', '.join(sorted(data['profiles']))})")
    profile = data["profiles"][profile_name]
    requested = _str_list(profile.get("exclude_modules"), f"{profile_name}.exclude_modules")
    exclude_data = _str_list(profile.get("exclude_data"), f"{profile_name}.exclude_data")
    keep_packages = set(_str_list(data.get("keep_packages"), "keep_packages"))

    specs, invalid = _modules().discover(os.path.join(root, "modules"))
    if invalid:
        raise BuildProfileError("매니페스트 오류: " + "; ".join(f"{k}: {', '.join(v)}" for k, v in invalid.items()))
    for module_id in requested:
        if module_id not in specs:
            raise BuildProfileError(f"exclude_modules 의 '{module_id}' 모듈이 없습니다")
        if specs[module_id].core:
            raise BuildProfileError(f"핵심 모듈 '{module_id}' 는 뺄 수 없습니다")

    excluded = set(requested)
    changed = True
    while changed:
        changed = False
        for spec in specs.values():
            if spec.id not in excluded and any(dep in excluded for dep in spec.depends):
                excluded.add(spec.id)
                changed = True
    order = _modules().sort_modules(specs)
    included = [m for m in order if m not in excluded]
    cascaded = [m for m in order if m in excluded and m not in requested]

    used_packages = {p for m in included for p in specs[m].packages}
    exclude_packages = sorted({p for m in excluded for p in specs[m].packages} - used_packages - keep_packages)

    used_scripts = {s for m in included for s in (specs[m].frontend.get("scripts") or [])}
    prefixes: List[str] = []
    for module_id in order:
        if module_id not in excluded:
            continue
        prefixes += [f"modules/{module_id}/", f"web/modules/{module_id}/"]
        for script in specs[module_id].frontend.get("scripts") or []:
            if script not in used_scripts:
                prefixes.append(f"web/js/{script}")
    prefixes += [f"{d.strip('/').replace(chr(92), '/')}/" for d in exclude_data]

    services: List[str] = []
    for module_id in included:
        for dotted in specs[module_id].services:
            if dotted not in services:
                services.append(dotted)

    problems: List[str] = []
    excluded_pkg_set = set(exclude_packages)
    for dotted in services:
        path = os.path.join(root, *dotted.split(".")) + ".py"
        if not os.path.isfile(path):
            problems.append(f"서비스 파일이 없습니다: {dotted}")
            continue
        for package in _top_level_imports(path):
            if package in excluded_pkg_set:
                problems.append(f"{dotted} 가 제외된 패키지 '{package}' 를 최상위에서 임포트합니다")

    return {
        "profile": profile_name,
        "description": profile.get("description", ""),
        "included": included,
        "requested_exclude": requested,
        "cascaded_exclude": cascaded,
        "services": services,
        "exclude_packages": exclude_packages,
        "exclude_data": exclude_data,
        "exclude_prefixes": prefixes,
        "problems": problems,
        "dist_name": "UtilTools" if profile_name == DEFAULT_PROFILE else f"UtilTools-{profile_name}",
    }


def is_excluded_path(dest: str, prefixes: Sequence[str]) -> bool:
    """PyInstaller datas 의 목적지 경로가 제외 대상인지. 끝이 / 인 항목은 디렉터리 접두사, 아니면 파일 정확 일치."""
    normalized = dest.replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    for prefix in prefixes:
        if prefix.endswith("/"):
            if normalized.startswith(prefix) or normalized == prefix.rstrip("/"):
                return True
        elif normalized == prefix:
            return True
    return False


def spec_inputs(root: str = _ROOT, profile_name: Optional[str] = None) -> Dict[str, Any]:
    """UtilTools.spec 이 쓰는 값. 문제가 있으면 BuildProfileError 로 빌드를 중단한다."""
    name = profile_name or os.environ.get("UTILTOOLS_BUILD_PROFILE") or DEFAULT_PROFILE
    result = plan(root, name)
    if result["problems"]:
        raise BuildProfileError("; ".join(result["problems"]))
    return result


def main(argv: Optional[Sequence[str]] = None) -> int:
    import env_isolation  # core 임포트 전에 호출: 실제 data/app.db 보호 (CLI 실행에서만)
    env_isolation.bootstrap()
    args = list(sys.argv[1:] if argv is None else argv)
    flags = {a for a in args if a.startswith("--")}
    names = [a for a in args if not a.startswith("--")]
    name = names[0] if names else DEFAULT_PROFILE
    try:
        result = plan(_ROOT, name)
    except BuildProfileError as exc:
        print(f"오류: {exc}")
        return 1
    if "--json" in flags:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif "--check" not in flags:
        print(f"프로파일: {result['profile']} - {result['description']}")
        print(f"포함 모듈 {len(result['included'])}개: {', '.join(result['included'])}")
        if result["requested_exclude"] or result["cascaded_exclude"]:
            print(f"제외 요청: {', '.join(result['requested_exclude']) or '-'}")
            print(f"연쇄 제외: {', '.join(result['cascaded_exclude']) or '-'}")
        print(f"제외 패키지: {', '.join(result['exclude_packages']) or '-'}")
        print(f"제외 데이터: {', '.join(result['exclude_data']) or '-'}")
        print(f"출력 폴더: dist/{result['dist_name']}")
    for problem in result["problems"]:
        print(f"오류: {problem}")
    return 1 if result["problems"] else 0


if __name__ == "__main__":
    sys.exit(main())
