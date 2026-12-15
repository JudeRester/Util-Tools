"""
core/modules.py - 기능 모듈 매니페스트 로더

각 기능은 `modules/<id>/manifest.json` 으로 자신을 기술한다. 로더는 매니페스트를 읽고, 설정(app_settings.json 의
"modules" 맵)에 따라 활성 모듈을 결정하고, 의존성 순서대로 백엔드 서비스를 임포트한다.
활성이 아닌 모듈의 서비스는 임포트하지 않으므로 해당 패키지(whisper, winocr 등)도 로드되지 않는다.

매니페스트 필드:
  id (필수)            디렉토리 이름과 같아야 한다
  label (필수)         화면 표시 이름
  icon                 탭 아이콘
  description          설명
  group                탭 그룹: "main" | "workspace" | "viewer" | null(탭 없음)
  core                 true 이면 항상 로드되며 비활성화할 수 없다
  default_enabled      설정에 항목이 없을 때의 활성 여부 (기본 true)
  order                같은 우선순위 안에서의 로드 순서 (기본 100)
  depends              필수 의존 모듈 id 목록. 비활성/실패한 의존 모듈이 있으면 이 모듈도 로드하지 않는다
  optional_depends     있으면 활용하는 모듈 id 목록. 로드 순서에는 영향을 주지 않는다
  backend.services     임포트할 서비스 모듈 이름 목록 (예: ["services.notes_service"])
  frontend             {tab, scripts[], panel, modals, events[]} (프론트 모듈 로더가 사용)
  widget_tab           위젯 탭 id 또는 null
  backup               백업 대상 목록. 항목: {key, label, icon, type(sqlite|json), table|filename, order}
                       활성 모듈의 항목만 services/backup_service 의 DATA_REGISTRY 가 된다
  packages             배포 빌드에서 필요한 외부 패키지 이름 목록

오류 처리:
  - 코어 모듈의 매니페스트 오류나 임포트 실패는 예외를 던진다 (앱을 시작할 수 없다).
  - 기능 모듈은 오류를 기록하고 건너뛴다. 하나의 모듈 문제가 앱 전체를 막지 않는다.
  - 비활성/실패 모듈의 RPC 함수 이름은 `module_disabled` 오류를 반환하는 스텁으로 등록한다.
"""
from __future__ import annotations

import ast
import importlib
import importlib.util
import json
import os
import sys
import threading
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

from core import rpc
from core.paths import APP_SETTINGS_EXAMPLE_PATH, APP_SETTINGS_PATH, MODULES_DIR

MANIFEST_FILENAME = "manifest.json"
VALID_GROUPS = (None, "main", "workspace", "viewer")
SETTINGS_KEY = "modules"


class ModuleConfigError(Exception):
    """코어 모듈의 매니페스트/로딩 오류 또는 의존성 순환처럼 앱을 시작할 수 없는 오류."""


@dataclass(frozen=True)
class ModuleSpec:
    id: str
    label: str
    icon: str = ""
    description: str = ""
    group: Optional[str] = None
    core: bool = False
    default_enabled: bool = True
    order: int = 100
    depends: Tuple[str, ...] = ()
    optional_depends: Tuple[str, ...] = ()
    services: Tuple[str, ...] = ()
    frontend: Dict[str, Any] = field(default_factory=dict)
    widget_tab: Optional[str] = None
    backup: Tuple[Dict[str, Any], ...] = ()
    packages: Tuple[str, ...] = ()
    path: str = ""


# ---------------------------------------------------------------------------
# 매니페스트 읽기/검증
# ---------------------------------------------------------------------------
def _str_list(value: Any, field_name: str, errors: List[str]) -> Tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        errors.append(f"'{field_name}' 는 문자열 목록이어야 합니다")
        return ()
    return tuple(value)


def _parse_backup(value: Any, errors: List[str]) -> Tuple[Dict[str, Any], ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        errors.append("'backup' 은 객체 목록이어야 합니다")
        return ()
    entries: List[Dict[str, Any]] = []
    for index, item in enumerate(value):
        prefix = f"backup[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{prefix} 는 객체여야 합니다")
            continue
        key, kind = item.get("key"), item.get("type")
        if not isinstance(key, str) or not key:
            errors.append(f"{prefix}.key 가 필요합니다")
        if not isinstance(item.get("label"), str) or not item.get("label"):
            errors.append(f"{prefix}.label 이 필요합니다")
        if kind not in ("sqlite", "json"):
            errors.append(f"{prefix}.type 은 sqlite 또는 json 이어야 합니다")
        elif kind == "sqlite" and not isinstance(item.get("table"), str):
            errors.append(f"{prefix}.table 이 필요합니다")
        elif kind == "json" and not isinstance(item.get("filename"), str):
            errors.append(f"{prefix}.filename 이 필요합니다")
        order = item.get("order", 100)
        if not isinstance(order, int) or isinstance(order, bool):
            errors.append(f"{prefix}.order 는 정수여야 합니다")
        entries.append(dict(item))
    return tuple(entries)


def parse_manifest(data: Any, expected_id: str, path: str = "") -> Tuple[Optional[ModuleSpec], List[str]]:
    """매니페스트 dict 를 검증해 ModuleSpec 으로 변환한다. 반환: (spec 또는 None, 오류 목록)."""
    errors: List[str] = []
    if not isinstance(data, dict):
        return None, ["매니페스트의 최상위 값은 객체여야 합니다"]

    module_id = data.get("id")
    if not isinstance(module_id, str) or not module_id:
        errors.append("'id' 가 필요합니다")
    elif module_id != expected_id:
        errors.append(f"'id'({module_id}) 가 디렉토리 이름({expected_id}) 과 다릅니다")
    label = data.get("label")
    if not isinstance(label, str) or not label:
        errors.append("'label' 이 필요합니다")
    group = data.get("group")
    if group not in VALID_GROUPS:
        errors.append(f"'group' 은 {VALID_GROUPS} 중 하나여야 합니다")
    order = data.get("order", 100)
    if not isinstance(order, int) or isinstance(order, bool):
        errors.append("'order' 는 정수여야 합니다")
        order = 100
    for key in ("core", "default_enabled"):
        if key in data and not isinstance(data[key], bool):
            errors.append(f"'{key}' 는 true/false 여야 합니다")
    backend = data.get("backend", {})
    if not isinstance(backend, dict):
        errors.append("'backend' 는 객체여야 합니다")
        backend = {}
    frontend = data.get("frontend", {})
    if not isinstance(frontend, dict):
        errors.append("'frontend' 는 객체여야 합니다")
        frontend = {}
    widget_tab = data.get("widget_tab")
    if widget_tab is not None and not isinstance(widget_tab, str):
        errors.append("'widget_tab' 은 문자열 또는 null 이어야 합니다")
        widget_tab = None

    depends = _str_list(data.get("depends"), "depends", errors)
    optional = _str_list(data.get("optional_depends"), "optional_depends", errors)
    services = _str_list(backend.get("services"), "backend.services", errors)
    backup = _parse_backup(data.get("backup"), errors)
    packages = _str_list(data.get("packages"), "packages", errors)
    if module_id in depends:
        errors.append("자기 자신에 의존할 수 없습니다")

    if errors:
        return None, errors
    return ModuleSpec(
        id=module_id, label=label, icon=str(data.get("icon", "")), description=str(data.get("description", "")),
        group=group, core=bool(data.get("core", False)), default_enabled=bool(data.get("default_enabled", True)),
        order=order, depends=depends, optional_depends=optional, services=services, frontend=frontend,
        widget_tab=widget_tab, backup=backup, packages=packages, path=path,
    ), []


def discover(modules_dir: str = MODULES_DIR) -> Tuple[Dict[str, ModuleSpec], Dict[str, List[str]]]:
    """modules_dir 아래의 모든 매니페스트를 읽는다. 반환: ({id: spec}, {id: 오류 목록})."""
    specs: Dict[str, ModuleSpec] = {}
    invalid: Dict[str, List[str]] = {}
    if not os.path.isdir(modules_dir):
        return specs, invalid
    for entry in sorted(os.listdir(modules_dir)):
        manifest_path = os.path.join(modules_dir, entry, MANIFEST_FILENAME)
        if not os.path.isfile(manifest_path):
            continue
        try:
            with open(manifest_path, "r", encoding="utf-8-sig") as f:
                data = json.load(f)
        except (OSError, ValueError) as exc:
            invalid[entry] = [f"매니페스트를 읽을 수 없습니다: {exc}"]
            continue
        spec, errors = parse_manifest(data, entry, manifest_path)
        if errors:
            invalid[entry] = errors
        else:
            specs[spec.id] = spec
    return specs, invalid


# ---------------------------------------------------------------------------
# 의존성 정렬과 활성 모듈 결정
# ---------------------------------------------------------------------------
def sort_modules(specs: Dict[str, ModuleSpec]) -> List[str]:
    """필수 의존 모듈이 먼저 오도록 정렬한다. 코어, order, id 순으로 결정적이다. 순환이면 ModuleConfigError."""
    for spec in specs.values():
        for dep in spec.depends:
            if dep not in specs:
                raise ModuleConfigError(f"'{spec.id}' 의 의존 모듈 '{dep}' 를 찾을 수 없습니다")

    def priority(module_id: str):
        spec = specs[module_id]
        return (0 if spec.core else 1, spec.order, module_id)

    remaining = {module_id: set(spec.depends) for module_id, spec in specs.items()}
    ordered: List[str] = []
    while remaining:
        ready = sorted((m for m, deps in remaining.items() if not deps), key=priority)
        if not ready:
            cycle = ", ".join(sorted(remaining))
            raise ModuleConfigError(f"모듈 의존성에 순환이 있습니다: {cycle}")
        chosen = ready[0]
        ordered.append(chosen)
        del remaining[chosen]
        for deps in remaining.values():
            deps.discard(chosen)
    return ordered


class ModuleSettingsError(ValueError):
    """사용자가 요청한 모듈 설정 변경이 규칙에 맞지 않을 때(코어 비활성화, 의존성 충돌 등)."""


def _transitive(specs: Dict[str, ModuleSpec], module_id: str, forward: bool) -> List[str]:
    """forward=True 이면 module_id 가 필요로 하는 모듈 전체, False 이면 module_id 를 필요로 하는 모듈 전체."""
    seen: List[str] = []
    stack = [module_id]
    while stack:
        current = stack.pop()
        if forward:
            neighbors = specs[current].depends
        else:
            neighbors = tuple(m for m, s in specs.items() if current in s.depends)
        for neighbor in neighbors:
            if neighbor not in seen and neighbor != module_id:
                seen.append(neighbor)
                stack.append(neighbor)
    return seen


def plan_overrides(specs: Dict[str, ModuleSpec], current: Optional[Dict[str, Any]],
                   requested: Dict[str, Any]) -> Dict[str, Any]:
    """모듈 활성 설정 변경 요청을 검증하고 의존성 연쇄를 반영한 최종 설정을 계산한다.

    - requested 는 {모듈 id: 활성 여부} 의 부분 맵이다. current(저장된 설정) 위에 적용한다.
    - 코어 모듈은 끌 수 없고, 알 수 없는 id 와 bool 이 아닌 값은 거부한다.
    - 켜는 모듈이 필요로 하는 모듈은 함께 켠다(auto_enabled). 끄는 모듈에 의존하는 모듈은 함께 끈다(auto_disabled).
    - 같은 요청에서 A 를 켜면서 A 가 필요로 하는 B 를 끄면 충돌이므로 거부한다.
    - 반환하는 overrides 는 기본값과 다른 항목만 담는다. specs 에 없는 기존 키는 그대로 보존한다.
    """
    current = current if isinstance(current, dict) else {}
    if not isinstance(requested, dict):
        raise ModuleSettingsError("변경 요청은 {모듈 id: true/false} 형식이어야 합니다")
    for module_id, value in requested.items():
        if module_id not in specs:
            raise ModuleSettingsError(f"알 수 없는 모듈입니다: {module_id}")
        if not isinstance(value, bool):
            raise ModuleSettingsError(f"'{module_id}' 의 값은 true/false 여야 합니다")
        if specs[module_id].core and value is False:
            raise ModuleSettingsError(f"코어 모듈 '{module_id}' 는 비활성화할 수 없습니다")

    def effective(module_id: str) -> bool:
        spec = specs[module_id]
        if spec.core:
            return True
        value = current.get(module_id, spec.default_enabled)
        return value if isinstance(value, bool) else spec.default_enabled

    desired = {module_id: effective(module_id) for module_id in specs}
    for module_id, value in requested.items():
        desired[module_id] = value

    for module_id, value in requested.items():
        if value is True:
            for dep in _transitive(specs, module_id, forward=True):
                if requested.get(dep) is False:
                    raise ModuleSettingsError(f"'{module_id}' 는 '{dep}' 가 필요하므로 함께 끌 수 없습니다")

    auto_enabled: List[str] = []
    auto_disabled: List[str] = []
    for module_id, value in requested.items():
        if value is True:
            for dep in _transitive(specs, module_id, forward=True):
                if not desired[dep]:
                    desired[dep] = True
                    auto_enabled.append(dep)
        else:
            for dependent in _transitive(specs, module_id, forward=False):
                if desired[dependent]:
                    desired[dependent] = False
                    auto_disabled.append(dependent)

    overrides = {key: value for key, value in current.items() if key not in specs}  # 알 수 없는 기존 키 보존
    for module_id, spec in specs.items():
        if spec.core:
            continue
        if desired[module_id] != spec.default_enabled:
            overrides[module_id] = desired[module_id]
    return {"overrides": overrides, "auto_enabled": sorted(set(auto_enabled)), "auto_disabled": sorted(set(auto_disabled)),
            "desired": desired}


@dataclass
class Resolution:
    order: List[str]
    enabled: List[str]
    disabled: Dict[str, str]  # id -> 사유
    warnings: List[str]


def resolve(specs: Dict[str, ModuleSpec], overrides: Optional[Dict[str, Any]] = None) -> Resolution:
    """설정 오버라이드를 적용해 활성 모듈을 결정한다.

    - 코어 모듈은 오버라이드와 관계없이 항상 활성이다 (비활성 시도는 경고).
    - 필수 의존 모듈이 비활성이면 그 모듈에 의존하는 모듈도 비활성이 된다 (연쇄).
    - 설정에 항목이 없으면 default_enabled 를 따른다. 알 수 없는 id 는 경고만 남기고 무시한다.
    """
    overrides = overrides if isinstance(overrides, dict) else {}
    warnings: List[str] = []
    order = sort_modules(specs)

    for module_id in overrides:
        if module_id not in specs:
            warnings.append(f"설정의 알 수 없는 모듈 '{module_id}' 를 무시합니다")

    enabled: List[str] = []
    disabled: Dict[str, str] = {}
    for module_id in order:
        spec = specs[module_id]
        requested = overrides.get(module_id, spec.default_enabled)
        if spec.core:
            if module_id in overrides and overrides[module_id] is False:
                warnings.append(f"코어 모듈 '{module_id}' 는 비활성화할 수 없습니다")
            enabled.append(module_id)
            continue
        if requested is False:
            disabled[module_id] = "설정에서 비활성화됨"
            continue
        blocked = [dep for dep in spec.depends if dep in disabled or dep not in enabled]
        if blocked:
            disabled[module_id] = f"필수 의존 모듈이 비활성: {', '.join(blocked)}"
            warnings.append(f"'{module_id}' 를 비활성화합니다 ({disabled[module_id]})")
            continue
        enabled.append(module_id)
    return Resolution(order=order, enabled=enabled, disabled=disabled, warnings=warnings)


# ---------------------------------------------------------------------------
# 비활성 모듈의 RPC 스텁
# ---------------------------------------------------------------------------
def scan_exposed_names(source_path: str) -> List[str]:
    """서비스 소스를 임포트하지 않고 @rpc.expose 로 공개되는 함수 이름을 읽는다."""
    with open(source_path, "r", encoding="utf-8-sig") as f:
        tree = ast.parse(f.read(), filename=source_path)
    names: List[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for dec in node.decorator_list:
            target = dec.func if isinstance(dec, ast.Call) else dec
            is_expose = (isinstance(target, ast.Attribute) and target.attr == "expose"
                         and isinstance(target.value, ast.Name) and target.value.id == "rpc")
            if not is_expose:
                continue
            alias = None
            if isinstance(dec, ast.Call) and dec.args and isinstance(dec.args[0], ast.Constant):
                alias = dec.args[0].value
            names.append(alias or node.name)
    return names


def _make_disabled_stub(module_id: str, reason: str):
    def stub(*_args, **_kwargs):
        return {
            "status": "error",
            "success": False,
            "code": "module_disabled",
            "module": module_id,
            "message": f"'{module_id}' 모듈이 사용할 수 없는 상태입니다 ({reason}). 기능 관리에서 확인하세요.",
        }
    return stub


# ---------------------------------------------------------------------------
# 레지스트리
# ---------------------------------------------------------------------------
class ModuleRegistry:
    def __init__(self, specs: Dict[str, ModuleSpec], resolution: Resolution, invalid: Dict[str, List[str]]):
        self.specs = specs
        self.order = resolution.order
        self.enabled: List[str] = list(resolution.enabled)
        self.disabled: Dict[str, str] = dict(resolution.disabled)
        self.failed: Dict[str, str] = {}
        self.invalid = invalid
        self.warnings: List[str] = list(resolution.warnings)
        self.loaded_services: List[str] = []
        self._service_owner: Dict[str, str] = {}

    # -- 조회 ----------------------------------------------------------------
    def is_enabled(self, module_id: str) -> bool:
        return module_id in self.enabled and module_id not in self.failed

    def module_of_service(self, service_name: str) -> Optional[str]:
        return self._service_owner.get(service_name)

    def service(self, service_name: str):
        """로드된 서비스 모듈을 반환한다. 로드되지 않았으면 None."""
        if service_name in self.loaded_services:
            return sys.modules.get(service_name)
        return None

    def dependents_of(self, module_id: str) -> List[str]:
        return [m for m in self.order if module_id in self.specs[m].depends]

    def pending_restart(self, overrides: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """저장된 설정과 현재 로드 상태의 차이. 재시작해야 적용되는 변경을 알려 준다."""
        if overrides is None:
            overrides = read_enabled_overrides()
        after = set(resolve(self.specs, overrides).enabled)
        now = set(self.enabled)
        will_enable = sorted(after - now, key=self.order.index)
        will_disable = sorted(now - after, key=self.order.index)
        return {
            "required": bool(will_enable or will_disable),
            "will_enable": will_enable,
            "will_disable": will_disable,
            "enabled_after": [m for m in self.order if m in after],
        }

    def backup_registry(self) -> Dict[str, Dict[str, Any]]:
        """활성 모듈의 백업 대상을 {key: meta} 로 반환한다 (entry.order, key 순). 비활성/실패 모듈은 제외한다.

        meta 는 label, icon, type, table|filename 과 소속 module 을 포함한다. 같은 key 가 중복되면 먼저 온 항목만 사용한다.
        """
        entries = []
        for module_id in self.order:
            if not self.is_enabled(module_id):
                continue
            for item in self.specs[module_id].backup:
                entries.append((item.get("order", 100), item["key"], module_id, item))
        registry: Dict[str, Dict[str, Any]] = {}
        for _order, key, module_id, item in sorted(entries, key=lambda x: (x[0], x[1])):
            if key in registry:
                continue
            meta = {k: v for k, v in item.items() if k not in ("key", "order")}
            meta.setdefault("icon", "")
            meta["module"] = module_id
            registry[key] = meta
        return registry

    def describe(self) -> List[Dict[str, Any]]:
        """설정 화면과 프론트 모듈 로더가 쓰는 모듈 목록."""
        result = []
        for module_id in self.order:
            spec = self.specs[module_id]
            if module_id in self.failed:
                state, reason = "failed", self.failed[module_id]
            elif module_id in self.disabled:
                state, reason = "disabled", self.disabled[module_id]
            else:
                state, reason = "enabled", ""
            result.append({
                "id": spec.id, "label": spec.label, "icon": spec.icon, "description": spec.description,
                "group": spec.group, "core": spec.core, "state": state, "reason": reason,
                "enabled": state == "enabled",
                "depends": list(spec.depends), "optional_depends": list(spec.optional_depends),
                "dependents": self.dependents_of(module_id),
                "frontend": spec.frontend, "widget_tab": spec.widget_tab,
            })
        return result

    # -- 로딩 ----------------------------------------------------------------
    def _log(self, level: str, message: str) -> None:
        try:
            import core.logger as logger
            {"info": logger.log_info, "warn": logger.log_warn, "error": logger.log_error}[level]("Modules", message)
        except Exception:
            pass

    def load(self) -> "ModuleRegistry":
        """활성 모듈의 백엔드 서비스를 의존성 순서대로 임포트한다."""
        for module_id in list(self.enabled):
            spec = self.specs[module_id]
            blocked = [d for d in spec.depends if d in self.failed or d in self.disabled]
            if blocked and not spec.core:
                self._mark_failed(module_id, f"필수 의존 모듈 로드 실패: {', '.join(blocked)}")
                continue
            try:
                for service_name in spec.services:
                    importlib.import_module(service_name)
                    self.loaded_services.append(service_name)
                    self._service_owner[service_name] = module_id
            except Exception as exc:  # ImportError 외에 네이티브 DLL 오류 등도 포함
                if spec.core:
                    raise ModuleConfigError(f"코어 모듈 '{module_id}' 를 로드할 수 없습니다: {exc}") from exc
                self._mark_failed(module_id, f"{type(exc).__name__}: {exc}")
        self._register_disabled_stubs()
        for message in self.warnings:
            self._log("warn", message)
        self._log("info", "활성 모듈: " + ", ".join(m for m in self.enabled if m not in self.failed))
        return self

    def _mark_failed(self, module_id: str, reason: str) -> None:
        self.failed[module_id] = reason
        self.warnings.append(f"'{module_id}' 로드 실패: {reason}")
        # 이 모듈의 서비스가 일부만 로드된 경우 init/shutdown 대상에서 제외한다
        owned = [s for s, owner in self._service_owner.items() if owner == module_id]
        for service_name in owned:
            self.loaded_services.remove(service_name)
            del self._service_owner[service_name]

    def _register_disabled_stubs(self) -> None:
        already = set(rpc.exposed_functions())
        for module_id in self.order:
            if module_id in self.failed:
                reason = self.failed[module_id]
            elif module_id in self.disabled:
                reason = self.disabled[module_id]
            else:
                continue
            for service_name in self.specs[module_id].services:
                try:
                    spec = importlib.util.find_spec(service_name)
                    origin = getattr(spec, "origin", None)
                    if not origin or not os.path.isfile(origin):
                        continue
                    for name in scan_exposed_names(origin):
                        if name in already:
                            continue
                        rpc.expose(name)(_make_disabled_stub(module_id, reason))
                        already.add(name)
                except Exception as exc:
                    self._log("warn", f"'{module_id}' 의 비활성 스텁을 등록하지 못했습니다: {exc}")


# ---------------------------------------------------------------------------
# 진입점
# ---------------------------------------------------------------------------
def read_enabled_overrides(settings_path: Optional[str] = None) -> Dict[str, Any]:
    """app_settings.json 의 "modules" 맵을 읽는다. 파일이 없거나 형식이 틀리면 빈 맵."""
    candidates = [settings_path] if settings_path else [APP_SETTINGS_PATH, APP_SETTINGS_EXAMPLE_PATH]
    for path in candidates:
        if path and os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8-sig") as f:
                    data = json.load(f)
                value = data.get(SETTINGS_KEY) if isinstance(data, dict) else None
                return value if isinstance(value, dict) else {}
            except (OSError, ValueError):
                return {}
    return {}


_registry: Optional[ModuleRegistry] = None
_registry_lock = threading.Lock()


def _raw_manifest_is_core(modules_dir: str, module_id: str) -> bool:
    """검증에 실패한 매니페스트라도 원본에 core: true 가 있으면 코어로 취급한다(앱을 시작할 수 없는 오류)."""
    try:
        with open(os.path.join(modules_dir, module_id, MANIFEST_FILENAME), "r", encoding="utf-8-sig") as f:
            data = json.load(f)
        return isinstance(data, dict) and data.get("core") is True
    except (OSError, ValueError):
        return False


def build_registry(modules_dir: str = MODULES_DIR, overrides: Optional[Dict[str, Any]] = None,
                   settings_path: Optional[str] = None) -> ModuleRegistry:
    """매니페스트를 읽어 레지스트리를 만든다 (서비스는 아직 임포트하지 않는다)."""
    specs, invalid = discover(modules_dir)
    broken_core = [m for m in invalid if _raw_manifest_is_core(modules_dir, m)]
    if broken_core:
        raise ModuleConfigError("코어 모듈 매니페스트 오류: " + "; ".join(f"{m}: {invalid[m]}" for m in broken_core))
    if overrides is None:
        overrides = read_enabled_overrides(settings_path)
    # 필수 의존 모듈이 유효하지 않은(깨진) 모듈은 제외한다
    usable = dict(specs)
    pruned = True
    while pruned:
        pruned = False
        for module_id, spec in list(usable.items()):
            if any(dep not in usable for dep in spec.depends):
                invalid.setdefault(module_id, []).append("필수 의존 모듈이 없거나 유효하지 않습니다")
                del usable[module_id]
                pruned = True
    resolution = resolve(usable, overrides)
    return ModuleRegistry(usable, resolution, invalid)


def load_modules(modules_dir: str = MODULES_DIR, overrides: Optional[Dict[str, Any]] = None,
                 settings_path: Optional[str] = None, force: bool = False) -> ModuleRegistry:
    """레지스트리를 만들고 활성 모듈을 로드한다. 프로세스당 한 번만 수행하며 이후에는 같은 객체를 반환한다."""
    global _registry
    with _registry_lock:
        if _registry is None or force:
            registry = build_registry(modules_dir, overrides, settings_path)
            registry.load()
            _registry = registry
        return _registry


def get_registry() -> Optional[ModuleRegistry]:
    return _registry


def _reset_for_tests() -> None:
    global _registry
    with _registry_lock:
        _registry = None
