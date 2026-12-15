# 기능 모듈 가이드

Util-Tools 의 기능은 `modules/<id>/manifest.json` 으로 선언한 모듈 단위로 켜고 끄고 추가하고 뺀다.
런타임 구현은 `core/modules.py`(백엔드)와 `web/js/module_loader.js`(프런트엔드)다.

## 구조

| 위치 | 역할 |
|---|---|
| `modules/<id>/manifest.json` | 모듈 선언. 디렉터리 이름이 `id` 와 같아야 한다 |
| `services/<서비스>.py` | 백엔드 서비스. `@rpc.expose` 로 프런트엔드에 노출한다 |
| `web/modules/<id>/panel.html` | 탭 패널 조각. 루트 요소는 `id="tab-<tab>"` |
| `web/modules/<id>/modals.html` | 모달 조각(선택). `#module-modals` 에 붙는다 |
| `web/js/<스크립트>.js` | 프런트엔드 스크립트. 패널 로드 후 처음 열 때 한 번 로드된다 |

모듈은 두 종류다. 핵심 모듈(`"core": true`: database, settings, dialogs, system, backup)은 항상 켜져 있고 끌 수 없다. 기능 모듈은 설정으로 켜고 끈다. 핵심 모듈은 기능 모듈에 의존할 수 없다.

## 새 모듈 만들기

```
python scripts/new_module.py todo --label "할 일" --icon "✅" --group workspace --description "간단한 할 일 목록"
python scripts/rpc_contract.py --update-snapshot     # 새 RPC 를 계약 스냅샷에 반영
python scripts/check_module.py todo                  # 정합성 검사
```

옵션: `--depends a,b`(필수 의존), `--order N`, `--no-backend`, `--no-frontend`, `--dry-run`. 이미 있는 파일은 덮어쓰지 않고 중단한다.
생성된 서비스에는 예시 RPC `<id>_ping` 이 있다. 필요 없으면 서비스, 패널, 스크립트에서 함께 지운다.

## 매니페스트 필드

```json
{
  "id": "todo",
  "label": "할 일",
  "icon": "✅",
  "description": "간단한 할 일 목록",
  "group": "workspace",
  "core": false,
  "default_enabled": true,
  "order": 250,
  "depends": ["notes"],
  "optional_depends": [],
  "backend": { "services": ["services.todo_service"] },
  "frontend": {
    "tab": "todo",
    "scripts": ["todo.js"],
    "panel": "modules/todo/panel.html",
    "modals": null,
    "events": [],
    "nav": { "title": "할 일", "desc": "간단한 할 일 목록", "trigger_label": "할 일" }
  },
  "widget_tab": null,
  "packages": [],
  "backup": []
}
```

| 필드 | 설명 |
|---|---|
| `group` | `main`(상단 탭), `workspace`/`viewer`(드롭다운), `null`(탭 없음) |
| `default_enabled` | 설정에 값이 없을 때의 기본 상태 |
| `order` | 같은 그룹 안의 정렬과 로드 우선순위. 기본 100 |
| `depends` | 필수 의존. 꺼지거나 로드에 실패하면 이 모듈도 로드되지 않는다. 끄면 의존자가 함께 꺼지고 켜면 필요한 모듈이 함께 켜진다 |
| `optional_depends` | 선택 의존. 로드 순서와 활성 여부에 영향을 주지 않는다 |
| `backend.services` | 로드할 서비스 모듈. 서비스에 `init()`/`shutdown()` 이 있으면 시작/종료 때 호출된다 |
| `frontend.tab` | 탭 id. 패널 루트 id 는 `tab-<tab>` |
| `frontend.scripts` | `web/js/` 아래 스크립트. 나열한 순서대로 한 개씩 로드한다 |
| `frontend.events` | 이 모듈이 받는 백엔드 푸시 이벤트 이름. 스크립트 로드 전에 온 이벤트는 버퍼에 쌓았다가 다시 전달한다 |
| `frontend.eager` | `true` 면 탭을 열기 전에 로드한다(현재 `ai_search` 만 사용) |
| `frontend.nav` | 탭 버튼의 제목, 설명, 트리거 이름. `header_button` 으로 헤더 버튼도 만들 수 있다 |
| `widget_tab` | 위젯 창에서 이 모듈이 맡는 탭 id. 꺼진 모듈의 위젯 탭은 숨겨진다 |
| `packages` | 이 모듈만 쓰는 Python 패키지. 빌드 프로파일이 사용한다 |
| `backup` | 백업 대상: `key`, `label`, `icon`, `type`(`sqlite`/`json`), `table` 또는 `filename`, `order`. 복원 SQL 은 `backup_service` 가 가진다 |

## 켜기/끄기

- 앱의 시스템 탭 → "기능 관리"에서 바꾼다. 값은 `app_settings.json` 의 `modules` 에 기본값과 다른 항목만 저장된다. 적용은 재시작 후다.
- 끈 모듈의 RPC 는 `module_disabled` 오류를 돌려주고, 탭 버튼과 패널은 만들어지지 않으며, 백업 목록에서도 빠진다.
- 핵심 모듈 로드 실패는 시작을 중단한다. 기능 모듈 로드 실패는 로그에 남기고 건너뛴다. 이때 이 모듈에 필수 의존하는 모듈도 함께 건너뛴다.

## 모듈 빼기

1. 시스템 탭의 "기능 관리"에서 끄면 코드는 그대로 두고 비활성화만 된다.
2. 코드까지 없애려면 `modules/<id>/`, 매니페스트가 가리키는 서비스, 스크립트, `web/modules/<id>/` 를 지운다. 이 모듈에 의존하는 모듈이 있으면 먼저 정리한다.
3. `python scripts/check_module.py` 와 `python scripts/rpc_contract.py --update-snapshot` 을 실행한다.

## 검사

- `python scripts/check_module.py [id ...]`: 매니페스트 문법, 의존 관계(없는 모듈, 순환, 핵심→기능), 서비스/스크립트/패널 파일 존재, 패널 루트 id, 탭 id/백업 key/RPC 이름 중복. 오류가 있으면 종료 코드 1.
- `python scripts/verify_integrity.py` 의 6단계가 같은 검사를 실행한다.
- 테스트: `tests/test_modules.py`, `tests/test_module_settings.py`, `tests/test_module_tools.py`.

## 주의

- 서비스는 임포트할 때 부작용(DB 열기, 스레드 시작, 디렉터리 생성)이 없어야 한다. 그런 작업은 멱등한 `init()` 에 둔다.
- 무거운 서드파티 모듈은 `core/lazy.py` 의 `LazyImport` 로 지연 임포트한다.
- 경로는 `core.paths` 에서만 가져온다.
- 모달은 `.tab-pane` 안이 아니라 `modals.html` 로 분리한다(`#module-modals` 에 붙는다).
- 네이티브 `alert/confirm/prompt` 대신 `showAppConfirm`/`showToast` 를 쓴다.
