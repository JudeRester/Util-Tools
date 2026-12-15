"""
scripts/check_module.py
모듈 매니페스트와 실제 파일의 정합성을 검사한다.

    python scripts/check_module.py              # 전체 모듈
    python scripts/check_module.py diff qr      # 지정한 모듈만(의존 관계 검사는 전체 기준)

검사 항목
- 매니페스트 문법(core.modules.parse_manifest 와 동일 규칙)
- depends / optional_depends 가 존재하는 모듈을 가리키는지, 순환 의존이 없는지
- 핵심 모듈이 기능 모듈에 의존하지 않는지
- backend.services 의 파일(services/*.py) 존재
- frontend.scripts(web/js), panel/modals(web/) 파일 존재, 패널 루트 id 가 tab-<tab> 인지
- 탭 id, 백업 key 의 중복, 서로 다른 모듈이 같은 RPC 이름을 expose 하는지
종료 코드: 오류가 있으면 1, 없으면 0 (경고만 있으면 0).
"""
import os
import re
import sys
from typing import Dict, List, Optional, Sequence, Tuple

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
sys.path.insert(0, os.path.join(_ROOT, "scripts"))

import env_isolation  # core/services 임포트 전에 호출: 실제 data/app.db 보호
env_isolation.bootstrap()

import core.modules as modules_mod  # noqa: E402

MODULE_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")


def _service_path(root: str, dotted: str) -> str:
    return os.path.join(root, *dotted.split(".")) + ".py"


def check_modules(root: str = _ROOT, only: Optional[Sequence[str]] = None) -> Tuple[List[str], List[str]]:
    """(errors, warnings) 를 돌려준다. only 가 있으면 해당 모듈에 대한 항목만 보고한다."""
    errors: List[str] = []
    warnings: List[str] = []
    modules_dir = os.path.join(root, "modules")
    web_dir = os.path.join(root, "web")

    specs, invalid = modules_mod.discover(modules_dir)

    def wanted(module_id: str) -> bool:
        return not only or module_id in only

    if only:
        for module_id in only:
            if module_id not in specs and module_id not in invalid:
                errors.append(f"[{module_id}] 모듈을 찾을 수 없습니다 ({os.path.join('modules', module_id, 'manifest.json')})")

    for module_id, problems in invalid.items():
        if wanted(module_id):
            for problem in problems:
                errors.append(f"[{module_id}] 매니페스트: {problem}")
    for entry in sorted(os.listdir(modules_dir)) if os.path.isdir(modules_dir) else []:
        full = os.path.join(modules_dir, entry)
        if not os.path.isdir(full) or entry.startswith(("_", ".")) or entry == "__pycache__":
            continue
        if not wanted(entry):
            continue
        if not os.path.isfile(os.path.join(full, modules_mod.MANIFEST_FILENAME)):
            errors.append(f"[{entry}] manifest.json 이 없습니다")
        if not MODULE_ID_PATTERN.match(entry):
            errors.append(f"[{entry}] 모듈 id 는 소문자로 시작하는 소문자/숫자/밑줄이어야 합니다")

    # 의존 관계
    for spec in specs.values():
        if not wanted(spec.id):
            continue
        for dep in spec.depends:
            if dep not in specs:
                errors.append(f"[{spec.id}] depends 의 '{dep}' 모듈이 없습니다")
            elif spec.core and not specs[dep].core:
                errors.append(f"[{spec.id}] 핵심 모듈은 기능 모듈 '{dep}' 에 의존할 수 없습니다")
        for dep in spec.optional_depends:
            if dep not in specs:
                errors.append(f"[{spec.id}] optional_depends 의 '{dep}' 모듈이 없습니다")
    try:
        modules_mod.sort_modules({k: v for k, v in specs.items() if all(d in specs for d in v.depends)})
    except modules_mod.ModuleConfigError as exc:
        errors.append(f"의존 관계: {exc}")

    # 파일 존재
    for spec in specs.values():
        if not wanted(spec.id):
            continue
        for dotted in spec.services:
            if not os.path.isfile(_service_path(root, dotted)):
                errors.append(f"[{spec.id}] 서비스 파일이 없습니다: {dotted}")
        fe = spec.frontend or {}
        for script in fe.get("scripts", []) or []:
            if not os.path.isfile(os.path.join(web_dir, "js", script)):
                errors.append(f"[{spec.id}] 스크립트가 없습니다: web/js/{script}")
        for key in ("panel", "modals"):
            rel = fe.get(key)
            if rel and not os.path.isfile(os.path.join(web_dir, *rel.split("/"))):
                errors.append(f"[{spec.id}] frontend.{key} 파일이 없습니다: web/{rel}")
        tab = fe.get("tab")
        if tab and not fe.get("panel") and not spec.core:
            warnings.append(f"[{spec.id}] frontend.tab 은 있지만 panel 이 없습니다 (정적 index.html 에 패널이 있어야 합니다)")
        panel = fe.get("panel")
        if tab and panel:
            panel_path = os.path.join(web_dir, *panel.split("/"))
            if os.path.isfile(panel_path):
                with open(panel_path, encoding="utf-8-sig") as f:
                    if not re.search(r'id\s*=\s*["\']tab-%s["\']' % re.escape(tab), f.read()):
                        errors.append(f"[{spec.id}] 패널에 id=\"tab-{tab}\" 요소가 없습니다: web/{panel}")
        if fe.get("tab") and fe.get("nav") is None and spec.group:
            warnings.append(f"[{spec.id}] frontend.nav 가 없어 탭 버튼이 만들어지지 않을 수 있습니다")

    # 중복
    tabs: Dict[str, str] = {}
    backup_keys: Dict[str, str] = {}
    for spec in specs.values():
        tab = (spec.frontend or {}).get("tab")
        if tab:
            if tab in tabs and (wanted(spec.id) or wanted(tabs[tab])):
                errors.append(f"탭 id '{tab}' 가 '{tabs[tab]}' 와 '{spec.id}' 에서 중복됩니다")
            tabs.setdefault(tab, spec.id)
        for entry in spec.backup:
            key = entry.get("key")
            if key in backup_keys and (wanted(spec.id) or wanted(backup_keys[key])):
                errors.append(f"백업 key '{key}' 가 '{backup_keys[key]}' 와 '{spec.id}' 에서 중복됩니다")
            backup_keys.setdefault(key, spec.id)

    exposed: Dict[str, str] = {}
    for spec in specs.values():
        for dotted in spec.services:
            path = _service_path(root, dotted)
            if not os.path.isfile(path):
                continue
            for name in modules_mod.scan_exposed_names(path):
                if name in exposed and exposed[name] != spec.id and (wanted(spec.id) or wanted(exposed[name])):
                    errors.append(f"RPC '{name}' 이 모듈 '{exposed[name]}' 과 '{spec.id}' 에서 중복 expose 됩니다")
                exposed.setdefault(name, spec.id)
    return errors, warnings


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    only = [a for a in args if not a.startswith("-")]
    errors, warnings = check_modules(_ROOT, only or None)
    for message in warnings:
        print(f"경고: {message}")
    for message in errors:
        print(f"오류: {message}")
    total = len(modules_mod.discover(os.path.join(_ROOT, "modules"))[0])
    print(f"모듈 {total}개 검사: 오류 {len(errors)}, 경고 {len(warnings)}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
