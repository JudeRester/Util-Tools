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

## 빌드 프로파일

`build_profiles.json` 이 프로파일을 정의하고 `scripts/build_profile.py` 가 매니페스트와 합쳐 PyInstaller 입력을 계산한다. `UtilTools.spec` 은 환경 변수 `UTILTOOLS_BUILD_PROFILE`(기본 `full`)로 프로파일을 고른다.

```
build.bat                       # full: 모든 모듈, dist\UtilTools
build.bat --profile lite        # lite: ai_search/whisper/ocr 제외, dist\UtilTools-lite
python scripts/build_profile.py lite          # 포함/제외 요약
python scripts/build_profile.py lite --check  # 정합성 검사만
```

- `exclude_modules`: 뺄 모듈. 이 모듈에 필수 의존하는 모듈(전이적)도 함께 빠진다. 핵심 모듈은 뺄 수 없다.
- `exclude_data`: 번들에서 뺄 최상위 데이터 폴더(예: `models`).
- `keep_packages`(파일 최상위): 제외 계산에서 항상 남기는 패키지(예: `numpy`).
- 제외 패키지는 뺀 모듈의 `packages` 중 남은 모듈이 쓰지 않는 것이다. 매니페스트의 `packages` 를 정확히 적어야 한다.
- 서비스 hidden import 는 남은 모듈의 `backend.services` 에서 만든다. 뺀 모듈의 매니페스트, 패널, 전용 스크립트는 번들에서 제거된다.
- 남은 서비스가 제외 패키지를 모듈 최상위에서 임포트하면 빌드 전에 오류로 막는다. 함수 안의 임포트는 허용한다(`imap_service` 의 `ai_search_service` 임포트는 `try/except` 안에 있어 lite 에서는 경고 로그만 남는다).
- 의존성 설치(`requirements.txt`)는 프로파일과 무관하게 전체를 설치한다. 번들에서만 빠진다.
- 검증: `tests/test_build_profiles.py`(스텁으로 `UtilTools.spec` 실행), `verify_integrity.py` 6단계(모든 프로파일 검사).

## 주의

- 서비스는 임포트할 때 부작용(DB 열기, 스레드 시작, 디렉터리 생성)이 없어야 한다. 그런 작업은 멱등한 `init()` 에 둔다.
- 무거운 서드파티 모듈은 `core/lazy.py` 의 `LazyImport` 로 지연 임포트한다.
- 경로는 `core.paths` 에서만 가져온다.
- 모달은 `.tab-pane` 안이 아니라 `modals.html` 로 분리한다(`#module-modals` 에 붙는다).
- 네이티브 `alert/confirm/prompt` 대신 `showAppConfirm`/`showToast` 를 쓴다.
