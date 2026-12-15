"""
scripts/new_module.py
새 기능 모듈의 골격을 만든다.

    python scripts/new_module.py todo --label "할 일" --icon "✅" --group workspace --description "간단한 할 일 목록"
    python scripts/new_module.py todo --label "할 일" --depends notes --no-frontend
    python scripts/new_module.py todo --label "할 일" --dry-run

만들어지는 파일
- modules/<id>/manifest.json
- services/<id>_service.py              (--no-backend 로 생략)
- web/modules/<id>/panel.html           (--no-frontend 로 생략)
- web/js/<id>.js                        (--no-frontend 로 생략)
이미 있는 파일이 하나라도 있으면 아무것도 만들지 않고 종료한다(덮어쓰기 없음).
생성 후 check_module 로 정합성을 검사한다. 새 RPC 를 추가했으므로
`python scripts/rpc_contract.py --update-snapshot` 으로 계약 스냅샷을 갱신해야 한다.
"""
import argparse
import json
import os
import re
import sys
from typing import Dict, List, Optional, Sequence

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
sys.path.insert(0, os.path.join(_ROOT, "scripts"))

import env_isolation  # core/services 임포트 전에 호출: 실제 data/app.db 보호
env_isolation.bootstrap()

import core.modules as modules_mod  # noqa: E402
import check_module  # noqa: E402

ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")
GROUPS = {"main": "main", "workspace": "workspace", "viewer": "viewer", "none": None}


class NewModuleError(Exception):
    pass


def _next_order(root: str) -> int:
    specs, _ = modules_mod.discover(os.path.join(root, "modules"))
    orders = [s.order for s in specs.values() if not s.core and s.order < 900]
    return (max(orders) if orders else 100) + 10


def build_files(root: str, module_id: str, label: str, icon: str, group: Optional[str], description: str,
                depends: Sequence[str], order: int, backend: bool, frontend: bool) -> Dict[str, str]:
    """{상대경로: 내용} 을 만든다. 디스크에는 쓰지 않는다."""
    manifest: Dict = {
        "id": module_id,
        "label": label,
        "icon": icon,
        "description": description,
        "group": group,
        "core": False,
        "default_enabled": True,
        "order": order,
        "depends": list(depends),
        "optional_depends": [],
        "backend": {"services": [f"services.{module_id}_service"] if backend else []},
        "frontend": {},
        "widget_tab": None,
        "packages": [],
        "backup": [],
    }
    files: Dict[str, str] = {}
    if frontend:
        manifest["frontend"] = {
            "tab": module_id,
            "scripts": [f"{module_id}.js"],
            "panel": f"modules/{module_id}/panel.html",
            "modals": None,
            "events": [],
            "nav": {"title": label, "desc": description or label, "trigger_label": label},
        }
        files[f"web/modules/{module_id}/panel.html"] = (
            f"<!-- {label} 탭 -->\n"
            f'<section id="tab-{module_id}" class="tab-pane">\n'
            f'    <div id="{module_id}-root">\n'
            f"        <h2>{label}</h2>\n"
            + (f'        <button class="form-btn add-btn" id="{module_id}-ping-btn">확인</button>\n'
               f'        <pre id="{module_id}-output"></pre>\n' if backend else "") +
            f"    </div>\n"
            f"</section>\n")
        files[f"web/js/{module_id}.js"] = (
            f"/**\n * {label} 프런트엔드.\n * 패널이 로드된 뒤 실행된다. DOMContentLoaded 리스너는 로드 직후 호출된다.\n */\n"
            f"document.addEventListener('DOMContentLoaded', () => {{\n"
            f"    const button = document.getElementById('{module_id}-ping-btn');\n"
            f"    const output = document.getElementById('{module_id}-output');\n"
            f"    if (!button || !output) return;\n"
            f"    button.addEventListener('click', async () => {{\n"
            f"        const res = await window.eel.{module_id}_ping()();\n"
            f"        output.textContent = JSON.stringify(res, null, 2);\n"
            f"    }});\n"
            f"}});\n")
    if backend:
        files[f"services/{module_id}_service.py"] = (
            f'"""\n{label} 백엔드 서비스 (services/{module_id}_service.py)\n"""\n\n'
            f"from core import rpc\n\n\n"
            f"def init():\n"
            f'    """앱 시작 시 한 번 호출된다(선택). 여러 번 호출돼도 안전해야 한다."""\n\n\n'
            f"def shutdown():\n"
            f'    """앱 종료 시 호출된다(선택)."""\n\n\n'
            f"@rpc.expose\n"
            f"def {module_id}_ping():\n"
            f'    """모듈 동작 확인용 예시 RPC. 필요 없으면 지운다."""\n'
            f'    return {{"status": "success", "data": "{module_id}"}}\n')
    files[f"modules/{module_id}/manifest.json"] = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
    return files


def create_module(root: str, module_id: str, label: str, icon: str = "🧩", group: str = "workspace",
                  description: str = "", depends: Sequence[str] = (), order: Optional[int] = None,
                  backend: bool = True, frontend: bool = True, dry_run: bool = False) -> List[str]:
    if not ID_PATTERN.match(module_id or ""):
        raise NewModuleError("모듈 id 는 소문자로 시작하는 소문자/숫자/밑줄이어야 합니다")
    if group not in GROUPS:
        raise NewModuleError(f"group 은 {sorted(GROUPS)} 중 하나여야 합니다")
    if not label.strip():
        raise NewModuleError("label 이 필요합니다")
    specs, _ = modules_mod.discover(os.path.join(root, "modules"))
    for dep in depends:
        if dep not in specs:
            raise NewModuleError(f"depends 의 '{dep}' 모듈이 없습니다")
    files = build_files(root, module_id, label.strip(), icon, GROUPS[group], description, depends,
                        order if order is not None else _next_order(root), backend, frontend)
    existing = [rel for rel in files if os.path.exists(os.path.join(root, *rel.split("/")))]
    if existing:
        raise NewModuleError("이미 존재하는 파일이 있어 만들지 않습니다: " + ", ".join(existing))
    if os.path.isdir(os.path.join(root, "modules", module_id)):
        raise NewModuleError(f"modules/{module_id} 디렉터리가 이미 있습니다")
    if not dry_run:
        for rel, content in files.items():
            path = os.path.join(root, *rel.split("/"))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8", newline="\n") as f:
                f.write(content)
    return list(files)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="새 기능 모듈 골격 생성")
    parser.add_argument("id")
    parser.add_argument("--label", required=True)
    parser.add_argument("--icon", default="🧩")
    parser.add_argument("--group", default="workspace", choices=sorted(GROUPS))
    parser.add_argument("--description", default="")
    parser.add_argument("--depends", default="", help="쉼표로 구분한 모듈 id")
    parser.add_argument("--order", type=int, default=None)
    parser.add_argument("--no-backend", action="store_true")
    parser.add_argument("--no-frontend", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    depends = [d.strip() for d in args.depends.split(",") if d.strip()]
    try:
        created = create_module(_ROOT, args.id, args.label, args.icon, args.group, args.description, depends,
                                args.order, not args.no_backend, not args.no_frontend, args.dry_run)
    except NewModuleError as exc:
        print(f"오류: {exc}")
        return 1
    print(("생성 예정:" if args.dry_run else "생성됨:"))
    for rel in created:
        print(f"  {rel}")
    if args.dry_run:
        return 0
    errors, warnings = check_module.check_modules(_ROOT, [args.id])
    for message in warnings + errors:
        print(message)
    if errors:
        return 1
    print("다음 단계: python scripts/rpc_contract.py --update-snapshot")
    return 0


if __name__ == "__main__":
    sys.exit(main())
