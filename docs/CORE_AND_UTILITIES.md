# 🛠️ 코어 시스템 및 유틸리티 아키텍처 (Core System & Utilities Architecture)

Util-Tools는 무창(Windowless) 백그라운드 상주, 시스템 트레이 연동, 메모리 자동 회수, 일정 동기화, 빠른 실행, 그리고 자바스크립트 샌드박스를 통합 지원하는 견고한 데스크톱 런타임 프레임워크를 기반으로 동작합니다.

---

## 1. 🏛️ 애플리케이션 생명주기 및 시스템 트레이

```mermaid
stateDiagram-v2
    [*] --> WindowlessLauncher : run.pyw 더블클릭 (pythonw.exe)
    
    state WindowlessLauncher {
        [*] --> CheckSingleInstance : 싱글 인스턴스 검사
        CheckSingleInstance --> InitTray : pystray 시스템 트레이 초기화
        InitTray --> StartEelServer : core/http_server.py 기동 (Eel 서버는 Task 19 에서 제거)
    }
    
    WindowlessLauncher --> HiddenState : 트레이 상주 (검은색 콘솔 창 0)
    
    HiddenState --> WindowActive : 트레이 더블클릭 / 열기
    WindowActive --> HiddenState : 창 닫기(X) / 최소화 -> 트레이 숨김 & RAM 자동 회수
    WindowActive --> Shutdown : 트레이 [🚪 완전히 종료] 클릭
    HiddenState --> Shutdown : 트레이 [🚪 완전히 종료] 클릭
    
    Shutdown --> [*] : WAL Checkpoint 병합 & 프로세스 완전 종료
```

### 1-1. 무창(Windowless) 백그라운드 실행 (`run.pyw`)
- 검은색 CMD 프롬프트 창이 일체 표시되지 않는 `pythonw.exe` 런처를 제공합니다.
- 사용자가 창을 닫더라도 프로세스가 꺼지지 않고 시스템 트레이로 숨겨져 백그라운드 동기화(Redmine, 캘린더 등)를 지속합니다.

### 1-2. 중앙 트레이 관리자 (`core/tray.py`)
- Windows 알림 영역(트레이)에 고해상도 다크 테마 아이콘(`utiltools.ico`) 상주.
- **메뉴 구성**:
  - `🛠️ 도구 모음 열기 (기본값 / 더블클릭)`
  - `📏 핸들 크기` 서브메뉴 (`build_handle_size_menu_items`로 `HANDLE_PRESETS` 순서에 맞춰 동적 생성: `기본 HUD (30×102)`, `슬림 아이콘 (24×82)`, `미니 링 (18×64)`, `스틱 바 (12×68)` 라디오 선택)
  - `🚪 완전히 종료`

### 1-3. 웹 UI 기반 백엔드 프로세스 제어 및 즉시 재시작(Hot Reload) (`services/system_service.py`)
- **도입 배경**: 백엔드 Python 코드(`.py`) 수정 시 프로세스를 재시동하기 위해 "웹 창 닫기 ➔ 트레이 우클릭 ➔ 종료 ➔ 재실행"을 거치던 2레벨 뎁스의 조작 번거로움을 웹 UI 상에서 직접 제어하도록 개선.
- **제어 인터페이스**:
  - **상단 헤더 네비게이션 (`.nav-system-power-group`)**: 모든 탭에서 접근 가능한 `[🔄 재시작]` 및 `[🚪 종료]` 버튼 상시 노출.
  - **시스템 & 네트워크 탭 (`#system-power-card`)**: 프로세스 제어 메인 카드 제공.
  - **비차단 인레이어 확인 모달 (`showAppConfirm`)**: 비동기 확인을 거쳐 실수로 인한 프로세스 종료를 방지.
- **안전한 프로세스 종료 및 핸들 인계 파이프라인**:
  1. 클라이언트에 200 OK 응답 우선 반환 (0.3초 지연 비동기 스레드 위임).
  2. **SQLite WAL 동기화**: `PRAGMA wal_checkpoint(TRUNCATE)`를 실행하여 미반영 트랜잭션 로그를 본 DB에 플러시.
  3. **단일 인스턴스 락 해제**: Windows 명명된 세마포어(`UtilTools_SingleInstance_Semaphore`) 핸들을 명시적으로 닫아 재시작 시 신규 프로세스의 싱글턴 충돌 방지.
  4. **트레이 아이콘 스레드 정지**: `TrayManager.tray_icon.stop()` 호출로 백그라운드 알림 영역 리소스 해제.
  5. **프로세스 분기**:
     - 완전 종료(`shutdown_app`): `os._exit(0)`으로 프로세스 클린 종료.
     - 즉시 재시작(`restart_app`): `subprocess.Popen([sys.executable, 'run.pyw' 또는 'main.py'])`으로 독립된 자식 프로세스를 분기한 후 부모 프로세스 종료.

### 1-4. 독립 애플리케이션 브라우저 프로파일 격리 (`data/browser_profile`, Task 19 이후 사용 안 함 — 현재는 `data/webview_profile`, 1-15 참고)
- **문제 정의**: Eel 브라우저 구동 시 기본 사용자 데이터 디렉토리 인자가 생략될 경우, Chrome 마스터 프로세스가 사용자의 기본 프로파일(`%LOCALAPPDATA%\Google\Chrome\User Data\Default`)을 점유하고 `--disable-extensions`를 적용하여 사용자의 일상 브라우저 확장프로그램 인증 세션이 만료되는 결함이 발생.
- **엔지니어링 격리 조치**:
  - [`core.paths.BROWSER_PROFILE_DIR`](../core/paths.py) (`data/browser_profile`)를 신설.
  - [`core/tray.py`](../core/tray.py) 및 [`main.py`](../main.py)의 Eel 브라우저 런처 옵션에 `--user-data-dir` 및 `--no-first-run` 인자를 주입하여 시스템/개인 Chrome 프로파일과의 상호 간섭을 물리적으로 차단.

### 1-5. 데스크톱 UI 런타임 현대화 로드맵 (내장 Edge WebView2 전환 계획)
- **현행 외부 브라우저(Eel)의 구조적 한계**:
  - Python 백엔드 프로세스와 Chrome 브라우저가 물리적으로 분리되어 있어, 세마포어 중복 실행 감지 시 윈도우 전면 활성화를 위해 Win32 `EnumWindows` 창 역추적 및 `Alt` 키 시뮬레이션 트릭(`SetForegroundWindow` 보안 정책 우회)에 의존.
- **전환 목표 및 기대 효과**:
  - OS 내장 Microsoft Edge WebView2(Chromium Evergreen 런타임)로 전환하여 Python 프로세스가 단일 네이티브 윈도우(`HWND`)를 직접 소유.
  - 5ms 이내 창 포커스 전환 및 프로세스 종료 시 자식 렌더러의 동시 소멸(Zero Orphaned Process) 달성.
- **백로그 관리**:
  - 상세한 4단계 무회귀 전환 로드맵 및 DoD는 [GitHub Issue #1](https://github.com/JudeRester/Util-Tools/issues/1)에 공식 백로그로 등록 및 관리 중.

### 1-6. 프론트엔드 통신 이음새 (`core/rpc.py`; Eel 어댑터 `core/rpc_eel.py` 는 Task 19 에서 제거, 1-19)
- **목적**: 서비스 모듈이 `eel`을 직접 임포트하지 않고 `core.rpc` API만 사용하도록 하여, 전송 계층(현재 Eel, 이후 WebView2)을 어댑터 교체로 바꿀 수 있게 한다. Task 19 이후 어댑터는 `core/rpc_webview.py` 하나이고, 저장소 어디에서도 `eel` 패키지를 임포트하지 않는다.
- **API**:

| API | 역할 | 기존 코드 |
|---|---|---|
| `@rpc.expose` / `@rpc.expose("alias")` | JS에서 호출하는 Python 함수 공개 | `@eel.expose` |
| `rpc.emit(name, *args)` | Python -> JS 푸시. 반환값 `True`는 연결된 클라이언트에 전송을 요청했다는 의미 | `eel.on_x(...)()` |
| `rpc.sleep(seconds)` | 이벤트 루프에 양보하는 sleep | `eel.sleep` |
| `@rpc.http_route(path, method=...)` | 바이너리 스트리밍/업로드용 HTTP 라우트 | `@eel.btl.route` |
| `rpc.http_error`, `rpc.static_file` | 라우트 응답 헬퍼 | `eel.btl.HTTPError`, `eel.btl.static_file` |
| `rpc.init`, `rpc.start`, `rpc.show` | 서버 기동과 창 표시 (브라우저 대체 순서 chrome -> edge -> default는 Eel 어댑터가 처리) | `eel.init`, `eel.start`, `eel.show` |

- **`rpc.emit`의 동작**:
  - 호출 스레드를 JS 응답 대기로 붙잡지 않는다. Eel에서 `eel.on_x(...)()`처럼 반환 함수를 호출하면 연결된 창이 없을 때 최대 10초(`_js_result_timeout`) 동안 블로킹된다. 창을 닫고 트레이에 상주하는 동안 IMAP 폴링이나 로그 전송이 이 경로를 지나므로 어댑터는 반환 함수를 호출하지 않는다.
  - 연결된 클라이언트가 있을 때만 응답 소비용 콜백을 등록하고, 없을 때는 아무 상태도 남기지 않는다. (JS 응답이 Eel 내부 딕셔너리에 누적되지 않도록 하기 위함)
  - 핸들러가 없거나 전송에 실패하면 예외 없이 `False`를 반환한다.
  - JS가 푸시를 처리했는지는 확인하지 않는다. 처리 결과가 필요한 경우에는 JS에서 Python 함수를 호출하는 방향으로 설계한다.
- **RPC 계약 검증**:
  - `python scripts/rpc_contract.py --check`: Python 공개 함수, 푸시, JS 참조, JS 수신 핸들러를 정적으로 수집해 `tests/rpc_contract_snapshot.json`과 비교한다. RPC 표면을 의도적으로 바꾼 경우 `--update-snapshot`으로 기준선을 갱신한다.
  - `python -m unittest tests.test_rpc_contract tests.test_rpc_seam`: 수집기와 이음새 단위 테스트.
  - (Task 19 에서 삭제) `python scripts/test_rpc_seam_functional.py`: 브라우저 없이 Eel 서버를 띄워 HTTP 라우트, WebSocket RPC, 백그라운드 스레드 푸시, 클라이언트 종료 후 `emit`의 비블로킹 동작을 검증한다.

### 1-7. 서비스 수명 주기 (`core/lifecycle.py`, `core/lazy.py`)
- **규칙**: `services/*.py`는 임포트만으로 스레드를 띄우거나 DB/디렉토리를 만들지 않는다. 그런 작업은 모듈의 `init()`에서 수행하고 종료 시 `shutdown()`으로 정리한다. `init()`은 멱등이어야 하고 `shutdown()`은 블로킹하지 않는다.

| 모듈 | `init()` | `shutdown()` |
|---|---|---|
| `db_service` | `init_db()`: 스키마 생성, 1회성 JSON 마이그레이션, 중단된 전사 작업을 `FAILED/INTERRUPTED`로 변경 | 없음 |
| `whisper_service` | 데이터/모델/오디오 디렉토리 생성, 전사 워커 스레드(`WhisperWorker`) 기동 | 워커 종료 신호 |
| `ocr_service` | OCR 데이터/썸네일 디렉토리 생성 | 없음 |
| `calendar_service` | 캘린더 알림 감시 데몬 기동 | 데몬 정지 |
| `imap_service` | IMAP 폴링 데몬 기동 | 데몬 정지 (30초 대기 중이어도 즉시 종료) |
| `stock_service` | 없음 (`init_stock_service(edge_manager)`는 `main()`이 별도로 호출) | 시세 스트리밍 종료 |

- **호출 시점**: `main.main()`이 단일 인스턴스 검사를 통과한 뒤 `core.lifecycle.init_services()`를 호출한다. `app_cleanup()`은 가장 먼저 `shutdown_services()`(init의 역순)를 호출하고 그다음 WAL 체크포인트를 수행한다. 순서는 `LIFECYCLE_MODULES`에 있다.
- **배경**: 이전에는 임포트 시점에 `init_db()`와 데몬 기동이 실행되어, 두 번째 실행이 단일 인스턴스 검사 전에 `init_db()`를 실행했다. `init_db()`에는 `PENDING/TRANSCRIBING/DIARIZING/ALIGNING` 상태의 전사 작업을 `FAILED`로 바꾸는 쿼리가 있으므로, 이미 실행 중인 앱의 진행 중 작업이 중단 처리될 수 있었다.
- **DB 지연 초기화**: `get_db_connection()`은 `init_db()`가 아직 실행되지 않았다면 첫 사용 시점에 실행한다. `init()` 호출 순서에 의존하지 않고, 스크립트와 테스트가 `init()` 없이 서비스 함수를 호출해도 테이블이 준비된다.
- **지연 임포트 (`core/lazy.py`)**: 무거운 패키지(`whisper_service`의 `av`, `ctranslate2`, `faster_whisper`, `sherpa_onnx`, `ocr_service`의 `winocr`, `winrt`)는 `LazyImport` 프록시로 두고 처음 사용할 때 불러온다. 모듈 전역 이름은 그대로라서 사용처 코드와 `mock.patch("services.whisper_service.WhisperModel")` 경로는 변하지 않는다.
  - 원래 임포트 순서를 유지한 채 한 번에 불러온다(네이티브 DLL 로딩 순서에 민감한 패키지).
  - 로더 함수 본문에 실제 `import` 문을 둔다. 문자열 기반 `importlib.import_module`은 PyInstaller 정적 분석에 잡히지 않아 배포 빌드에서 패키지가 빠진다.
  - 밑줄(`_`)로 시작하는 이름은 대상으로 전달하지 않는다. `mock.patch`/`inspect`의 탐색 접근이 무거운 임포트를 일으키는 것을 막는다.
  - 키워드 인자가 없으면 `target(*args)`로만 호출한다. 빈 `**kwargs`를 전달하면 WinRT 프로젝션의 `Language("en-US")`가 `keyword arguments not supported`로 실패한다.
  - `scripts/verify_integrity.py` 2단계가 `core.lazy.resolve_all()`로 의존 패키지를 실제로 불러와 설치 상태를 점검하고, 임포트만으로 스레드나 DB 파일이 생기면 실패한다.

### 1-8. 테스트와 검증 스크립트의 데이터 격리 (`scripts/env_isolation.py`)
- **목적**: 테스트가 사용자의 실제 `data/app.db`, `app_settings.json`, `emails/` 등에 읽거나 쓰지 않게 한다. 앱이 실행 중일 때 같은 DB를 대상으로 서비스를 임포트하면 앞서 설명한 `init_db()`의 작업 상태 변경과 데몬 동작이 실제 데이터에 영향을 줄 수 있다.
- **사용법**: `core` 또는 `services`를 임포트하기 전에 호출한다. `tests/*.py`, `scripts/test_*.py`, `scripts/benchmark_*.py`, `scripts/verify_integrity.py`가 이미 포함한다.

```python
import env_isolation   # scripts/ 안에서는 그대로, tests/ 에서는 sys.path 에 scripts/ 를 추가한 뒤
env_isolation.bootstrap()
```

- **동작**:
  - 임시 디렉토리를 만들어 `UTILTOOLS_APP_DIR`로 지정한다. `core.paths.APP_DIR`이 이 경로가 되어 `DATA_DIR`, `DB_PATH`, `EMAILS_DIR`, `app_settings.json`, `calendar_config.json`이 모두 이 아래로 이동한다. `web/`, `templates/`, `models/`는 읽기 전용이라 그대로 사용한다.
  - `UTILTOOLS_TEST_MODE=1`을 지정한다. `core.paths`는 이 모드에서 재지정이 없거나 임시 디렉토리 밖이면 예외를 던진다.
  - `sqlite3.connect`를 감싸 프로젝트의 실제 `data/` 아래 DB를 여는 시도를 차단한다.
  - `core.paths`가 이미 실제 경로로 임포트된 상태라면 `bootstrap()`이 예외를 던진다.
  - 프로세스 종료 시 임시 디렉토리를 삭제한다. 자식 프로세스는 환경 변수를 상속해 같은 디렉토리를 재사용하며 삭제하지 않는다.
- **제약**: 임시 `APP_DIR`에는 Whisper 모델 같은 대용량 파일이 없다. 모델이 필요한 테스트는 `WhisperModel` 등을 모킹해야 한다.

### 1-9. 파일/폴더 선택 대화상자 (`core/dialogs.py`)
- 서비스는 `tkinter`를 직접 임포트하지 않고 `core.dialogs`만 사용한다. `tkinter` 임포트는 `core/dialogs.py`의 백엔드 메서드 안에만 있다.
- API는 tkinter `filedialog`와 같은 인자를 쓴다. 취소하면 빈 문자열(`open_files`는 빈 튜플)을 반환한다.

| 함수 | 대체한 호출 |
|---|---|
| `open_file(title, filetypes, initialdir)` | `askopenfilename` |
| `open_files(title, filetypes, initialdir)` | `askopenfilenames` |
| `save_file(title, initialfile, defaultextension, filetypes, initialdir)` | `asksaveasfilename` |
| `pick_folder(title, initialdir)` | `askdirectory` |

- 적용 범위는 10개 서비스(`backup`, `csv`, `dialog`, `diff`, `email`, `image`, `markdown`, `mock_data`, `ocr`, `qr`)의 23곳이다.
- 백엔드는 `dialogs.set_backend()`로 교체한다. 현재는 호출한 스레드에서 숨김 최상위 `Tk` 루트를 만들고 항상 파괴하는 `TkinterBackend`만 있다. WebView2 전환(Task 17)에서 PoC 결과에 따라 다른 백엔드를 추가한다.

### 1-10. 기능 모듈 매니페스트와 로더 (`modules/*/manifest.json`, `core/modules.py`)
- **구조**: 각 기능은 `modules/<id>/manifest.json`으로 자신을 기술한다. 로더(`core.modules.load_modules()`)가 매니페스트와 `app_settings.json`의 `"modules"` 맵을 읽어 활성 모듈을 결정하고, 의존성 순서대로 백엔드 서비스를 임포트한다. `main.py`의 정적 `import services.*` 24줄은 로더 호출로 대체되었다.
- **분류**: 코어 5개(`database`, `settings`, `dialogs`, `system`, `backup`)는 항상 로드되고 비활성화할 수 없다. 기능 모듈 17개는 설정으로 끌 수 있다.

| 그룹 | 모듈 |
|---|---|
| 주 탭 | `launch`, `generator`(데이터 생성과 Mock Data Studio), `jsrunner`(백엔드 없음), `notes` |
| 워크스페이스 | `redmine`, `calendar`, `emails`, `ai_search` |
| 뷰어 | `csv`, `markdown`, `mermaid`, `slicer`, `whisper`, `ocr`, `diff`, `qr` |
| 위젯 | `stock` |

- **설정 예**: `app_settings.json`에 `{"modules": {"whisper": false, "ocr": false}}`를 두면 두 모듈의 서비스와 해당 패키지(`av`, `ctranslate2`, `winocr` 등)가 로드되지 않는다. 항목이 없으면 매니페스트의 `default_enabled`(기본 true)를 따른다. 변경은 재시작 후 적용된다.
- **의존성**: `depends`의 모듈이 비활성이면 그 모듈에 의존하는 모듈도 비활성이 된다(예: `emails`를 끄면 `ai_search`도 꺼진다). `optional_depends`는 로드 순서와 활성 여부에 영향을 주지 않는다. 순환이나 알 수 없는 의존 모듈은 오류다.
- **오류 처리**: 코어 모듈의 매니페스트 오류나 임포트 실패는 앱을 시작하지 않는다. 기능 모듈은 오류를 기록하고 건너뛰며, 그 모듈에 의존하는 모듈도 건너뛴다. 임포트 실패(예: `winrt` 미설치)가 앱 전체를 막지 않는다.
- **비활성 모듈의 RPC**: 서비스를 임포트하지 않고 AST로 `@rpc.expose` 함수 이름을 읽어, `{"status": "error", "success": false, "code": "module_disabled", "module": "<id>"}`를 반환하는 스텁으로 등록한다. 프론트엔드의 호출이 JS `TypeError`가 아니라 오류 응답을 받는다.
- **초기화/종료 순서**: `core.lifecycle`의 `init_services()`/`shutdown_services()`가 로더가 로드한 서비스 순서를 쓴다(코어 먼저, 의존성 순서, 같은 순위는 `order`와 id 순). 종료는 역순이다.
- **`describe()`**: 로드 결과를 `{id, label, state(enabled/disabled/failed), reason, depends, dependents, ...}`로 반환한다. 프론트 모듈 로더와 기능 관리 화면이 사용할 예정이다.
- **백업 대상**: 각 매니페스트의 `backup` 항목(`key`, `label`, `icon`, `type`(`sqlite`/`json`), `table` 또는 `filename`, `order`)이 `services/backup_service.py`의 백업 대상 레지스트리(`DATA_REGISTRY`)가 된다. 활성 모듈의 항목만 포함하므로 비활성 모듈의 키는 내보내기 목록과 복원 대상에서 빠지고, 백업 파일을 불러올 때 `exists_in_registry: false`로 표시된다. 비활성 모듈의 데이터는 삭제하지 않는다. 복원용 `INSERT` 쿼리는 테이블 스키마와 함께 중앙(`backup_service`/`db_service`)에 남아 있다.
- **배포**: `modules/`는 `UtilTools.spec`의 `datas`에 포함된다. 서비스 모듈은 문자열로 임포트되어 PyInstaller 정적 분석에 잡히지 않으므로 서비스 목록은 `hidden_imports`에 둔다.

### 1-11. 프론트엔드 모듈 로더 (`web/js/module_loader.js`, `AppModules`)
- **구성**: `web/index.html`은 코어 셸만 가진다. 상단 네비게이션 틀, `system` 탭, `backup`/`app-dialog` 모달, 콘솔과 토스트, 코어 스크립트 6개(`module_loader`, `console`, `drag_drop`, `system`, `backup`, `app`)다. 기능 모듈 15개의 패널은 `web/modules/<id>/panel.html`, 모달은 `web/modules/<id>/modals.html`로 분리되어 있다.
- **탭 네비게이션 생성**: 부팅 시 `eel.get_modules()`로 모듈 상태를 받아 주 탭 버튼, 업무/뷰어 드롭다운, 헤더 버튼(AI 검색)을 만든다. 비활성 모듈은 표시하지 않고, 항목이 없는 드롭다운 그룹은 렌더링하지 않는다. 표시 문구(`label`, `tooltip`, `title`, `desc`, `trigger_label`, `header_button`)는 매니페스트의 `frontend.nav`에 있다. 생성 결과는 이전 정적 마크업과 구조가 같다(`tests/fixtures/nav_baseline.html`로 검증, HTML 주석은 비교에서 제외).
- **지연 로드**: `frontend.panel`/`frontend.modals`가 있는 모듈은 탭을 처음 열 때 패널과 모달 조각을 마운트하고 스크립트를 불러온다. 한 번 불러온 뒤에는 다시 요청하지 않는다. 시작 시 요청되는 스크립트는 코어 6개와 eager 모듈뿐이다.
  - 스크립트는 한 번에 하나씩 순서대로 실행한다. `frontend.scripts`의 항목은 `web/js/` 아래 파일 이름이며 `blob:`/`http(s):`/`/`로 시작하면 그대로 쓴다.
  - 로드에 실패하면 토스트로 알리고, 다음 시도에서 다시 불러온다. 로드 중 다른 탭으로 이동해도 늦게 끝난 로드가 활성 탭을 바꾸지 않는다.
  - `frontend.eager: true`인 모듈은 부팅 시 로드한다. 탭이 없고 전역 단축키를 등록하는 `ai_search`(Ctrl+K)가 해당한다.
- **늦은 `DOMContentLoaded`**: 브라우저는 이미 DOM이 준비된 뒤 등록된 `DOMContentLoaded` 리스너를 호출하지 않는다. 로더는 지연 스크립트가 로드되는 동안 등록된 리스너를 모아 로드 직후 실행한다. 기존 스크립트를 수정하지 않고 지연 로드할 수 있다.
- **푸시 이벤트**: 매니페스트의 `frontend.events`에 있는 이벤트는 코어가 먼저 수신한다. 핸들러가 없으면 버퍼에 쌓고(최대 200건, 넘으면 오래된 것부터 버림) 모듈을 불러온 뒤 핸들러가 등록되면 순서대로 재생한다. 이벤트로 모듈을 불러와도 활성 탭은 바뀌지 않는다. 예: 캘린더 탭을 열기 전에 도착한 일정 알림도 토스트로 표시된다.
  - `eel.js`는 `이름 in eel._exposed_functions`가 거짓이면 호출을 응답 없이 버린다. 트레이 상주 중 쌓인 푸시는 창이 처음 연결될 때 바로 재전송되므로, 모듈 목록을 받기 전에 도착하면 유실된다. 로더는 `eel._exposed_functions`를 Proxy로 감싸 핸들러가 없는 이름의 호출을 버퍼링하고, `eel.expose`로 핸들러가 등록되면 재생한다. 이 설치는 `module_loader.js`가 로드되는 즉시 이뤄진다.
  - Eel은 `eel.init()` 때 JS 소스에서 `eel.expose(` 호출 패턴을 정적으로 스캔해 Python 쪽 함수 이름을 만든다. 로더는 `eel['expose']` 표기로만 참조해서 스캔 대상에 잘못된 이름을 만들지 않는다.
- **모달 루트**: 지연 로드 모듈의 모달은 `.tab-pane` 안이 아니라 `#module-modals`에 마운트한다. 탭을 전환해도 모달이 가려지지 않는다.
- **비활성 탭**: `switchTab()`은 비활성/미등록 탭을 무시하고, 저장된 활성 탭이 비활성 모듈이면 첫 활성 탭으로 대체한다. 비활성 모듈의 RPC는 `module_disabled` 오류 객체를 반환한다.
- **공용 헬퍼**: 모듈들이 공유하는 `escapeHtml`, `escapeHtmlAttr`, `escapeJsString`은 `app.js`(셸)에 있다. 이전에는 `escapeHtmlAttr`가 `email_viewer.js`에만 정의되어 `generator`가 `emails` 모듈에 숨은 의존성을 갖고 있었다. 모듈 간 호출(예: `ocr` -> `createNoteWithContent`)은 모두 `typeof ... === 'function'` 가드 뒤에 있어 대상 모듈이 로드되지 않았거나 비활성이어도 건너뛴다.
- **위젯**: `web/js/widget_modules.js`가 `widget.html`의 탭을 매니페스트의 `widget_tab`에 맞춘다. 비활성 모듈의 탭 버튼과 패널을 제거하고, 활성 탭이 제거되면 남은 첫 탭을 연다.
- **검증**: `scripts/frontend_harness.py`가 격리된 앱 서버(Task 19 이후 HttpServer + WebviewAdapter + 가짜 pywebview 만, 이전에는 Eel 서버)와 헤드리스 Chrome(임시 프로파일)을 CDP로 제어한다. `python -m unittest tests.test_frontend_smoke tests.test_frontend_modules tests.test_frontend_widget`는 Chrome/Edge가 없으면 건너뛴다.

### 1-12. 기능 관리 (`web/js/module_manager.js`, `save_module_settings`)
- **위치**: `system` 탭의 "기능 관리" 버튼 → `#module-manager-modal`. 핵심 모듈은 스위치가 잠겨 있다.
- **저장**: `eel.save_module_settings({id: bool})` 이 `app_settings.json` 의 `modules` 항목에 기본값과 다른 값만 저장한다(기본값으로 되돌리면 항목이 지워진다). 다른 설정 키는 보존된다.
- **의존 관계**: 계산은 백엔드 `core.modules.plan_overrides` 가 한다. 끄면 전이적 의존자가 함께 꺼지고, 켜면 필요한 모듈이 함께 켜진다. 연쇄 변경이 있으면 UI 가 `showAppConfirm` 으로 먼저 확인한다.
- **거부**: 알 수 없는 id, 불리언이 아닌 값, 핵심 모듈 끄기, 충돌하는 요청은 `invalid_module_settings` 로 거부하고 파일을 바꾸지 않는다.
- **적용 시점**: 재시작 후 적용된다. 응답의 `pending_restart`(`required`, `will_enable`, `will_disable`, `enabled_after`)로 "재시작 필요" 배지와 "지금 재시작" 버튼을 표시한다.
- **테스트**: `tests/test_module_settings.py`(백엔드), `tests/test_frontend_module_manager.py`(헤드리스 Chrome).
- **모달 Esc 닫기**: `web/js/app.js` 의 전역 `Escape` 리스너가 열려 있는 `.modal-overlay` 중 최상단 1개(z-index가 높은 순, 같으면 DOM 에서 나중 것)의 `.modal-close-btn` 을 클릭한다. `#app-dialog-modal` 이 열려 있거나(자체 핸들러가 Esc 를 처리) `#eml-progress-modal` 이 열려 있으면 아무것도 닫지 않는다. 닫기 버튼이 없는 모달은 건드리지 않는다. 테스트: `tests/test_frontend_modal_escape.py`.

### 1-13. 로컬 HTTP 인증과 서버 (`core/http_security.py`, `core/http_server.py`)
- **정책(`http_security.check_request`)**: 연결 상대가 루프백, `Host` 가 `127.0.0.1`/`localhost`/`[::1]` 중 하나(접두사 비교가 아니라 호스트명 전체 비교)이고 포트가 서버 포트와 같음, `Sec-Fetch-Site` 가 있으면 `same-origin`/`none` 만 허용. 변경 요청(OCR 업로드/삭제, Whisper 업로드)은 `X-UtilTools-Token` 헤더, 미디어 GET(OCR 썸네일/미리보기, Whisper 오디오)은 세션 쿠키 `ut_sid`(HttpOnly, SameSite=Strict)를 추가로 요구한다.
- **세션 쿠키**: 페이지(`/`, `*.html`) 응답에만 `SessionCookiePlugin` 이 붙인다. `bottle.static_file` 이 반환하는 응답에서도 유지되도록 훅 대신 플러그인을 쓴다. 쿠키 값과 JS 가 읽는 토큰(`get_session_token()`)은 서로 다른 값이다.
- **다른 사이트의 요청**: 단순 POST 는 서버까지 도달하므로 토큰이 필수이고, 쿠키는 다른 사이트 요청에 실리지 않는다(Task 13 PoC 7절).
- **`core/http_server.py`(webview2 모드)**: `rpc` 에 등록된 라우트/플러그인을 재생하는 스레드 WSGI(Bottle) 서버. 모든 요청에 루프백/Host/포트 검사를 걸고, `.html/.js/.css/.json` 은 `Cache-Control: no-cache`(영속 프로필의 오래된 캐시 방지), `/eel.js` 는 `web/js/eel_bridge.js`(Task 15)로 서빙한다. HTTP/1.0 이라 연결당 스레드가 요청 후 끝난다. `SO_REUSEADDR` 를 꺼서 이미 쓰는 포트에 중복 바인딩되지 않는다.
- **포트**: 마지막 포트(`app_settings.json` 의 `http_port`) → `18760` 대역 40개 → OS 지정. localStorage/IndexedDB 는 origin(포트 포함)별이라 같은 포트를 최대한 재사용한다. (Eel 모드의 `8000`~ 포트 선택은 Task 19 에서 제거)
- **테스트**: `tests/test_http_security.py`, `tests/test_http_server.py`(OCR/Whisper 라우트 정책 포함), `tests/test_frontend_http_auth.py`(HttpServer + 브리지 + 헤드리스 Chrome), `scripts/test_rpc_seam_functional.py`.

### 1-14. webview2 RPC 어댑터와 Eel 호환 브리지 (`core/rpc_webview.py`, `web/js/eel_bridge.js`)
- **어댑터 선택**: 환경 변수 `UTILTOOLS_RPC_ADAPTER`(Task 19 이후 `webview2` 만, 비어 있으면 `webview2`, `eel` 은 `ValueError`)로 정한다. 서비스를 임포트하기 전에 정해야 한다. 알 수 없는 값은 `ValueError`.
- **JS → Python**: `WebviewAdapter.build_api(*extra)` 가 `@rpc.expose` 함수 전체와 위젯 API(`EdgeWidgetApi`) 같은 추가 객체의 공개 메서드를 한 객체(`UnifiedApi`)로 합친다. 이 객체를 모든 창의 `js_api` 로 쓴다. 이름이 겹치면 `ValueError`. JSON 으로 만들 수 없는 반환값(날짜, set, bytes)은 문자열/목록/`null` 로 바꾼다.
- **`/eel.js` = `eel_bridge.js`**: `core/http_server.py` 가 노출된 RPC 이름 목록(`window.__UT_RPC_NAMES`)을 앞에 붙여 서빙한다. 브리지는 로드 시점에 `eel.<fn>` 스텁을 만들어 `typeof eel.x === 'function'` 검사가 Eel 과 같게 동작하고, `eel.<fn>(...)()` 를 `pywebview.api.<fn>(...)` 로 바꾼다(준비될 때까지 대기, 콜백 형태 지원). `eel.expose` 와 `eel._exposed_functions` 는 Eel 과 같은 의미다. `module_loader.js` 의 `installEarlyEventBuffer()` 가 `_exposed_functions` 를 Proxy 로 바꿔도 브리지는 푸시마다 테이블을 다시 읽고 `name in table` 로 확인한 뒤 호출하므로 버퍼링과 재생이 그대로 동작한다. 계약 스캐너(`scripts/rpc_contract.py`)는 이 파일을 제외한다(eel 런타임 자체).
- **Python → JS(`rpc.emit`)**: `PushDispatcher` 가 이벤트를 큐에 넣고 약 16ms 동안 모아 `window.__ut_dispatch([[name, args], ...])` 한 번으로 보낸다(스크립트당 최대 256KB, 넘으면 나눈다). 창마다 전송 스레드(`WindowSink`)가 따로 있어 느리거나 막힌 창이 다른 창과 호출자를 막지 않는다. 큐 상한(전체 10000건, 창별 2000개)을 넘으면 오래된 것부터 버린다.
- **창 닫힘**: `attach_window()` 로 붙인 창은 `events.closed` 에서 자동으로 빠진다. 파괴된 직후 `closed` 이벤트 전에 보낸 스크립트가 실패해도 그 배치만 버리고 예외를 밖으로 내지 않는다. 붙은 창이 없으면 `rpc.emit` 이 `False` 를 돌려준다(Eel 과 같다).
- **창 생성/수명**: `start`/`show` 는 `NotImplementedError`. Task 16 의 `core/window_manager.py` 가 맡는다.
- **테스트**: `tests/test_rpc_webview.py`(디스패처, 가짜 창), `tests/test_frontend_webview_bridge.py`(헤드리스 Chrome + 실제 HttpServer/브리지/어댑터, pywebview 만 가짜), `scripts/test_webview_adapter_functional.py`(실제 WebView2 창 2개: 메인과 위젯, 전송 중 메인 닫기).

### 1-15. 실행 모드, 창 수명, 단일 인스턴스 (`core/app_mode.py`, `core/window_manager.py`, `core/single_instance.py`)
- **실행 모드**: `python main.py`(webview2, 기본, Task 18 에서 전환) / `--mode=eel` 은 Task 19 에서 제거되어 `ModeError`(이유 안내)로 끝난다. `main.py` 는 다른 core/services 보다 먼저 `app_mode.select_mode()` 로 `UTILTOOLS_RPC_ADAPTER` 를 정하고, 로거/`rpc.init()`/`load_modules()` 는 `bootstrap()` 에서 그 뒤에 실행한다. webview2 모드에서는 `eel` 과 `gevent` 가 임포트되지 않는다(`tests/test_app_mode.py` 가 별도 프로세스로 확인). 재시작은 같은 argv 로 새 프로세스를 띄우므로 모드가 유지된다.
- **webview2 시작 순서**: 서비스 init → `core/http_server.py`(포트: 마지막 포트 → `18760` 대역) → 위젯(설정 `enabled` 일 때) → 앵커(위젯이 없을 때) → 메인 창 → "창 열기" 리스너 → `webview.start(private_mode=False, storage_path=DATA_DIR/webview_profile)`.
- **창 수명(`WindowManager`)**: 메인 창은 닫으면 파괴하고 `show_main()`(트레이, 위젯의 `open_main_window`, 두 번째 실행)이 다시 만든다. 이미 있으면 복원해서 앞으로 가져온다. 메인 창은 최대 1개다. 위젯 창이 앱 수명을 유지하고, 위젯이 꺼져 있거나 예기치 않게 닫히면 숨김 앵커 창(`UtilTools_LifetimeAnchor`)을 둔다. `private_mode=True` 와 `storage_path` 를 함께 쓰는 조합은 예외로 막는다.
- **종료/재시작 순서(webview2)**: 메인/앵커/위젯 창 닫기 → 트레이 아이콘 정지 → HTTP 서버 정지(포트 반환) → push 디스패처 정지 → 서비스 종료, WAL 체크포인트, 세마포어 해제. 재시작으로 뜬 새 프로세스는 세마포어를 얻은 뒤에 창을 만들므로 기존 창과 겹치지 않고 같은 포트를 다시 쓴다.
- **`run_once`**: 종료 처리는 트레이 `on_exit` 와 `main()` 의 `finally` 양쪽에서 불린다. 두 번째 호출(다른 스레드)은 첫 실행이 끝날 때까지 최대 60초 기다린다. 이전에는 바로 돌아와 `webview.start()` 반환 직후 프로세스가 끝나면서 진행 중인 WAL 체크포인트/세마포어 해제가 잘릴 수 있었다(Eel 모드 포함).
- **단일 인스턴스**: 세마포어 `Local\UtilTools_SingleInstance_Semaphore` 와 "창 열기" 자동 리셋 이벤트 `Local\UtilTools_OpenMainWindow_Event`. 두 번째 실행은 `AllowSetForegroundWindow` 후 이벤트에 신호를 보내고 끝난다. 이벤트가 없으면(이전 버전 앱, Eel 모드) 예전처럼 창 제목으로 찾는다. Eel 모드는 리스너를 시작하지 않으므로 동작이 바뀌지 않았다.
- **인스턴스 이름 분리**: `UTILTOOLS_INSTANCE_NAME` 의 접미사를 세마포어와 이벤트 이름 둘 다에 붙인다. `scripts/env_isolation.bootstrap()` 이 테스트마다 `test-...` 이름을 정하고, `UTILTOOLS_TEST_MODE=1` 인데 이름이 없으면 예외를 던진다(실행 중인 실제 앱과 겹치지 않게).
- **테스트 전용 원격 디버깅**: `UTILTOOLS_WEBVIEW_DEBUG_PORT` 는 `UTILTOOLS_TEST_MODE=1` 일 때만 WebView2 원격 디버깅(CDP)을 연다. 운영에서는 항상 꺼져 있다.
- **테스트**: `tests/test_app_mode.py`, `tests/test_window_manager.py`, `tests/test_single_instance_names.py`, `tests/test_run_once.py`, `scripts/test_app_webview2_functional.py`(실제 앱 E2E: 시작, 두 번째 실행, 메인 닫기/재생성, 재시작 중 창 중복 없음, 같은 포트와 localStorage 유지, 위젯 끄기와 앵커, 종료 후 WebView2 잔존 0).

### 1-16. 멈춤 진단과 WebView2 고아 프로세스 정리 (`core/hang_watchdog.py`, `core/webview_orphans.py`)
- **배경**: webview2 모드 실화면 검수에서 OCR 화면 붙여넣기 중 앱이 멈췄다. 메인/위젯이 공유하는 UI 스레드가 멈췄고, 앱을 닫은 뒤에도 그 앱의 WebView2 브라우저 프로세스가 멈춘 채 클립보드를 연 상태로 남아 시스템 전체의 복사/붙여넣기가 막혔다. 근본 원인과 해결은 아래 "붙여넣기 멈춤 원인" 항목에 있다.
- **멈춤 감시(`HangWatchdog`, webview2 모드)**: 메인/위젯 창이 5초 넘게 응답 없음이면 모든 스레드의 Python 스택을 `data/logs/hang_ui_*.txt` 에 쓴다. Python 전체가 멈추면(GIL 을 놓지 않음) 감시 스레드가 하트비트로 미루던 `faulthandler.dump_traceback_later` 가 20초 뒤 GIL 없이 `data/logs/hang_stall_*.txt` 에 쓴다. 멈춤 한 번에 최대 3번만 쓴다.
- **고아 정리 대상**: `msedgewebview2.exe` 중 명령줄 `--user-data-dir` 를 정규화한 경로가 `WEBVIEW_PROFILE_DIR` 또는 `WEBVIEW_PROFILE_DIR\EBWebView` 와 정확히 같은 것만(접두사 비교 아님). Edge 브라우저와 다른 앱의 WebView2 는 대상이 아니다.
- **시작 시**: `single_instance.acquire()` 성공 뒤에만. 부모(호스트)가 살아 있지 않은 것만 프로세스 트리째 종료한다. 부모가 살아 있으면(재시작 중 종료되고 있는 이전 앱 등) 건드리지 않는다. webview2 모드는 창을 만들기 전에 동기로(새 WebView2 가 같은 프로필의 멈춘 브라우저에 붙지 않게), Eel 모드는 백그라운드로 실행한다.
- **종료 시(폴백)**: 창을 모두 닫은 뒤, 이 프로세스가 띄운 WebView2 가 스스로 끝나기를 최대 3초 기다리고 남은 것만 종료한다. 정상 종료에서는 약 1.6초 안에 스스로 끝난다(측정). 세마포어를 놓기 전에 실행하므로 재시작으로 뜬 새 앱이 이전 브라우저 프로세스에 붙지 않는다.
- **알게 된 것**: 정상 WebView2 는 호스트가 죽으면 1초 안에 스스로 끝난다. 남는 것은 브라우저 프로세스 자체가 멈춘 경우다.
- **붙여넣기 멈춤 원인(확정)**: 멈춘 WebView2 브라우저 프로세스의 클립보드 스레드가 `PIProtectorAPI64.dll`(Somansa Privacy-i 6.0.31671, 개인정보 보호 에이전트가 주입) 안의 critical section 을 기다리고 있었고, 그 잠금은 Chromium 스레드 풀 작업자 스레드가 쥔 채(재진입 3회) 놓지 않았다. WebView2 159 는 클립보드 읽기를 스레드 풀에서 한다(Chromium issue 458194647, 기능 `NonBlockingOsClipboardReads`). 같은 PC 의 Chrome 158(Eel 모드)과 Edge 브라우저 159 에서는 문제가 없었다. Privacy-i 는 `python.exe` 에는 주입되지 않는다.
- **해결(`core/webview_flags.py`)**: WebView2 를 만들기 전에 `WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS` 에 `--disable-features=ElasticOverscroll,NonBlockingOsClipboardReads` 를 합친다(기존 값의 다른 인자와 기능은 보존, `--disable-features` 는 하나로 합침). webview2 모드는 `WindowManager.run()`, Eel 모드는 위젯용 `webview.start()` 앞에서 적용한다. 격리 재현에서 플래그가 없으면 첫 이미지 붙여넣기에 멈추고(2회), 있으면 이미지/텍스트 붙여넣기가 모두 처리됐다(2회, 각 3/3).
- **회귀 확인**: `python scripts/test_webview_paste_functional.py`(실제 Ctrl+V: 이미지 → OCR, 텍스트 → 입력란). 실행하면 클립보드 내용이 바뀌므로 `unittest discover` 에는 넣지 않았다. Chromium 이 이 기능 스위치를 없애면 이 스크립트가 실패한다. 그때는 OCR 탭의 Ctrl+V/붙여넣기 버튼을 `keydown` 에서 막고 Python `PIL.ImageGrab.grabclipboard()` 로 읽는 우회(남은 작업 문서의 Option A)를 적용한다.
- **테스트**: `tests/test_hang_watchdog.py`, `tests/test_webview_orphans.py`(실제 WebView2 를 일시 정지시켜 고아를 만들고, 다른 프로필의 살아 있는 앱은 건드리지 않는지 확인), `scripts/test_app_webview2_functional.py` 7단계.

### 1-17. 파일 대화상자 백엔드 (`core/dialogs.py`, Windows Forms)
- **결정**: tkinter 를 빼고 pythonnet(pywebview 가 이미 번들) 의 Windows Forms 대화상자를 쓴다. 호출 23곳이 모두 넘기는 `title` 이 그대로 표시된다. `UtilTools.spec` 의 hidden import 에서 `tkinter` 를 빼고 `excludes` 에 `tkinter`, `_tkinter` 를 넣었다.
- **대응**: `open_file`/`open_files` → `OpenFileDialog`(`Multiselect`), `save_file` → `SaveFileDialog`(`FileName`=initialfile, `DefaultExt`, `AddExtension`, `OverwritePrompt`), `pick_folder` → pywebview 의 `OpenFolderDialog`(Vista `IFileDialog` + `FOS_PICKFOLDERS`, 제목 지원). pywebview 가 불러오는 런타임은 .NET Framework 4.8 이고, 여기의 `FolderBrowserDialog` 는 예전 트리 대화상자라 제목을 바꿀 수 없어 쓰지 않는다. `filetypes` 의 패턴은 `;`/공백 구분을 모두 받아 WinForms `Filter` 로 바꾼다(`to_filter`). `RestoreDirectory=True` 로 프로세스 현재 디렉터리를 바꾸지 않는다.
- **스레드/앞 표시**: 대화상자마다 새 STA 스레드에서 열고 호출 스레드는 닫힐 때까지 기다린다(한 번에 하나). 앞 창(보통 앱 창) 가운데에 불투명 1x1 px TopMost 소유자 창을 두고 그 소유로 연다. `Opacity` 를 1 미만으로 하면 layered 창이 되어 `WS_EX_TOPMOST` 가 남지 않았다(측정). 또 Windows 는 포그라운드가 아닌 프로세스의 창을 TopMost 로 올리지 않는다(`SetWindowPos` 는 성공을 돌려줘도 무시). 실제 앱에서는 사용자가 방금 앱 창을 눌렀으므로 해당하지 않는다.
- **반환 경로**: Windows 형식(`C:\...`). 이전 tkinter 는 `C:/...` 였다. 서비스 코드에서 `/` 로 경로를 나누는 곳은 없다.
- **테스트**: `tests/test_dialogs.py`(변환, 호출 23곳의 filetypes 변환, tkinter 미사용, 실제 대화상자 11개: 제목 표시, 경로 입력, 취소, 여러 파일, 기본 확장자, 초기 이름, 덮어쓰기 확인, 폴더, 작업자 스레드, 직렬화), `scripts/test_app_webview2_functional.py` 1b(실제 앱에서 RPC 로 연 대화상자, 열려 있는 동안 다른 RPC 응답).

### 1-18. localStorage 이전 (Eel → webview2, `core/storage_migration.py`)
- **이유**: localStorage 는 브라우저 프로필 안에 있어서(`data/browser_profile`, `data/webview_profile`) 모드를 바꾸면 보이지 않는다. 백엔드에 사본이 없는 값(JS 러너 코드, Markdown 내용, Mermaid 코드, 위젯 메모, 화면 배치, 캘린더 캐시 등, 약 40개 키)을 옮긴다. 키 목록을 고정하지 않고 origin 의 localStorage 전체를 옮긴다.
- **내보내기(Eel 모드, Task 19 에서 제거)**: `web/js/app.js` 가 시작 3초 뒤, 30초마다, 창이 가려지거나 닫힐 때 `export_local_storage(items, origin)` 을 부른다. 내용이 바뀌었을 때만 보낸다. `data/webview_migration/localstorage_export.json` 에 원자적으로 쓴다(값은 문자열만, 상한 50MB).
- **가져오기(webview2 모드)**: 스냅샷이 있고 아직 가져오지 않았으면 `core/http_server.py` 가 `/eel.js` 앞에 `window.__UT_LS_IMPORT` 를 붙인다(`<` 는 `\u003c` 로 이스케이프). 브리지는 앱 스크립트보다 먼저 실행되어 **비어 있는 키만** 채우고(이미 있는 값은 덮어쓰지 않음) `mark_local_storage_imported(applied, skipped)` 로 `localstorage_imported.json` 을 남긴다. 이후에는 붙이지 않는다.
- **한계(릴리스 노트에 적는다)**: 이 버전의 Eel 모드를 한 번도 실행하지 않고 webview2 로 바로 바꾸면 옮길 데이터가 없다. 한 번 가져온 뒤 Eel 모드에서 바꾼 값은 다시 옮기지 않는다. webview2 → Eel 방향은 옮기지 않는다.
- **테스트**: `tests/test_storage_migration.py`, `tests/test_frontend_storage_migration.py`(Task 19 이후 가져오기만: 브리지에서 빈 키만 채우기/한 번만 가져오기/Markdown 뷰어 표시), `scripts/test_app_webview2_functional.py` 5단계(실제 WebView2 앱).

---

### 1-19. Eel 제거 (Task 19)
- **제거**: `core/rpc_eel.py`, `main.py` 의 Eel 경로(Chrome/Edge 앱 창, `8000`~ 포트 탐색, `data/browser_profile`), `core/tray.py` 의 Eel 서버 스레드와 `start_options`, `--mode=eel`, `UTILTOOLS_RPC_ADAPTER=eel`, `UTILTOOLS_BROWSER_DEBUG_PORT`, Eel 모드의 localStorage 내보내기(`web/js/app.js`, `export_local_storage` RPC), 하니스 Eel 서버(`FrontendHarness(bridge=False)`, `UTILTOOLS_HARNESS_MODE`), `scripts/test_rpc_seam_functional.py`, requirements 의 `eel`, spec 의 `core.rpc_eel`/`bottle_websocket`/`engineio`.
- **남긴 것**: JS 전역 이름 `eel`, `/eel.js` 경로, `web/js/eel_bridge.js`(모든 화면 코드가 `eel.<fn>(...)()` 로 부른다. 이름을 바꾸면 화면 코드 전체가 바뀌므로 범위 밖). `--mode=webview2` 인자(기존 바로가기·재시작 인자 호환). 이미 만들어진 localStorage 내보내기 파일의 가져오기. `bottle`(core/http_server.py 가 쓴다. 이전에는 eel 의존성으로 설치되었으므로 requirements 에 직접 적었다).
- **패키징**: spec 의 `excludes` 에 `eel`, `gevent`, `geventwebsocket`, `bottle_websocket`, `greenlet`, `zope.event`, `zope.interface` 를 넣어 개발 환경에 남아 있어도 번들에 들어가지 않게 했다.
- **사용자 데이터**: `data/browser_profile`(Eel 시절 Chrome 프로필)은 앱이 더 이상 쓰지 않는다. 자동으로 지우지 않는다.
- **검증**: `tests/test_app_mode.py`(`--mode=eel` 은 `ModeError`, `eel`/`gevent` 미임포트), `tests/test_rpc_seam.py`·`tests/test_rpc_webview.py`(기본 어댑터 webview2, `eel` 거부). 회귀 매트릭스(`scripts/run_regression_matrix.py`)는 webview2 하나만 실행하고, 기능 매트릭스는 webview2 콘솔 오류를 모두 실패로 본다.


## 2. ⚡ 메모리 최적화 및 유휴 자원 자동 회수 엔진

백그라운드 상주 프로그램으로서 메모리 누수 방지와 자원 효율성을 유지합니다:

1. **V8 힙 메모리 엄격 제한**:
   - Eel(Chrome/Edge) 프로세스 구동 시 `--js-flags=--max-old-space-size=128` 파라미터를 적용하여 브라우저 엔진의 불필요한 메모리 확장을 제한.
2. **Windows WorkingSet 유휴 메모리 자동 회수**:
   - 창이 최소화되거나 트레이로 숨겨질 때 Windows API `psapi.EmptyWorkingSet(handle)`을 호출하여 사용하지 않는 페이지를 OS로 반환.
3. **유휴 시 CPU 사용 최소화**:
   - 주기적 폴링 타이머 외에는 스레드가 대기 상태를 유지하여 배터리 소모를 줄입니다.

---

## 3. 📅 구글 캘린더, 로컬 캐싱 및 백그라운드 일정 알림 (`services/calendar_service.py`)

- **비공개 주소 실시간 파싱**: 구글 캘린더의 비공개 iCal 웹 주소(`https://calendar.google.com/calendar/ical/.../basic.ics`) 및 웹 링크(`?cid=`, `webcal://`)를 자동 정규화하여 파싱.
- **로컬 타임존 기준 오늘 날짜 산출**: UTC 오프셋으로 인한 날짜 밀림을 방지하고 로컬 타임존 기준으로 오늘(Today)을 계산.
- **2중 로컬 캐싱 및 선 캐시 렌더링**:
  - 프론트엔드 `localStorage`와 백엔드 SQLite `calendar_events_cache` 테이블에 구독별 일정 스냅샷을 캐싱하여 탭 진입 시 네트워크 대기 없이 기존 일정을 먼저 렌더링한 뒤 백그라운드에서 최신 ICS를 동기화.
- **개별 일정 알림 및 30초 감시 데몬 (`CalendarReminderDaemon`)**:
  - 아젠다 카드별 알림 드롭다운으로 사전 알림 시간(`reminder_minutes`, 기본 10분 전)을 SQLite `calendar_reminders`에 영구 저장.
  - 모듈 로드 시 자동 기동되는 `CalendarReminderDaemon`이 30초 주기로 활성 알림을 검사하여 조건 도달 시 Windows 트레이 알림 + `eel.on_calendar_reminder_triggered` 차임벨/토스트를 발송하고 `is_notified=1`로 갱신.
- **설정 보관**: `calendar_config.json`에 구독 주소 및 자동 갱신 주기(`auto_refresh_minutes`) 보관.

---

## 4. ⚡ 빠른 실행(Quick Launch) & 폴더 바로가기 (Quick Access Hub)

- **단일 탭 통합 (`tab-launch`)**: 두 기능 모두 '외부 리소스 및 실행 런처'라는 공통 목적을 공유하므로, 상단 `⚡ 빠른 실행` 단일 탭 내에서 상/하 듀얼 섹션으로 통합 제공됩니다.
- **상단 섹션: 폴더 바로가기 (`shortcuts`)**:
  - 자주 접근하는 프로젝트 디렉토리를 파일 탐색기에서 열기.
  - 상단 인라인 바를 통해 **선택한 폴더 위치에서 PowerShell, CMD, VS Code 터미널 실행**.
- **하단 섹션: 프로그램 & 도구 빠른 실행 (`quick_launch`)**:
  - 개발 서버 구동 스크립트(`.bat`), 데스크톱 실행 파일(`.exe`), 웹 관리자 페이지(URL), SSH 접속 명령어를 실행.
  - 전용 [⚙️ 편집] 모달을 통한 실시간 추가/수정/삭제 및 마우스 드래그 앤 드롭 카드 순서 변경 (`order_index`).

---

## 5. 🧪 자바스크립트 샌드박스 플레이그라운드 (`web/js/js_runner.js`)

- RunJS / JSFiddle 스타일의 경량 코드 샌드박스.
- `AsyncFunction` 런타임 격리를 통해 최신 비동기 문법(`await fetch()`, `Promise` 등) 지원.
- `console.log`, `console.warn`, `console.error` 출력을 실시간 캡처하여 하단 인터랙티브 콘솔에 포맷팅 렌더링.
- `Ctrl + Enter` 실행 및 코드 자동 영구 저장.

---

## 6. 🔢 커스텀 데이터 생성기 스튜디오 (`generators`) & 빠른 메모 (`notes`) & QR 도구 (`qr_toolkit`)

- **커스텀 데이터 생성기 (`services/generator_service.py`, `web/js/generator.js`)**:
  - 사용자가 직접 JavaScript 스크립트를 작성하여 고유 번호, 테스트 코드, 식별자 생성기를 확장 가능.
  - **동적 실행 파라미터(`variables_json`) 및 입력 모달**: 텍스트(`text`), 숫자(`number`), 선택(`select`), **여러 줄 텍스트(`textarea`, 줄바꿈 보존)** 타입을 정의하면 실행 시 동적 입력 모달을 렌더링하고 스크립트 컨텍스트에 파라미터로 주입.
- **빠른 메모 (`services/notes_service.py`, `web/js/notes.js`)**:
  - 보관함/카테고리 관리(`note_categories` 테이블, 기본 4종: 전체/스크래치패드/업무/개인), 4종 정렬, 상단 고정(Pin), `localStorage` 동기화 및 에디터 내 `Tab` / `Shift+Tab` 다중 행 들여쓰기/내어쓰기 지원.
- **QR 코드 도구 (`services/qr_service.py`, `web/js/qr_toolkit.js`)**:
  - 클라이언트 사이드 QR 스캔(`jsqr.min.js`: 카메라/클립보드/이미지 파일) 및 생성(`qrcode.min.js`), 포맷 자동 판별(`url`, `wifi`, `email`, `tel`, `vcard`, `text`), 외부 URL 실행, PNG 로컬 저장 및 SQLite `qr_history` 이력 보관.

---

## 7. 🧭 상단 내비게이션 및 도메인 그룹화 아키텍처

상단 내비게이션 바는 화면 공간을 효율적으로 활용하고 도메인별 응집도를 높이기 위해 2대 통합 드롭다운 그룹 구조를 채택하고 있습니다:

1. **💼 업무 & 협업 (Workplace & Collaboration)**:
   - 🦊 **Redmine**: 프로젝트 일감 관리, 진행률/상태 인라인 갱신, 위키 뷰어/에디터
   - 📅 **달력 & 일정**: Google Calendar 및 iCal(ICS) 실시간 구독, 로컬 캐시 선렌더링 및 개별 일정 알림 데몬
   - 📧 **이메일 아카이브**: 3,100+건 EML 보관, IMAP 단방향 누적 동기화(OAuth2/App PW), 스레드 타임라인, 외부 이미지 차단 가드
2. **📊 뷰어 / 다이어그램 (File Viewers & Visualization Studio)**:
   - 📋 **CSV 뷰어**: 인코딩/구분자 자동 감지, 테이블 열람 및 Markdown/JSON/SQL 변환
   - 📝 **Markdown 뷰어**: GFM 실시간 에디터, GitHub Alerts, 태스크 체크박스 동기화
   - 📊 **다이어그램**: Mermaid 3-Pane 분할 레이아웃(목록/에디터/뷰포트), 수정(Update), 줌/팬 및 이미지 내보내기
   - ✂️ **이미지 슬라이서**: Pillow 기반 다중 절단선 분할, 여백 감지 및 ZIP/폴더 일괄 저장
   - 🎙️ **음성 전사 & 화자 분리**: `faster-whisper` STT & `sherpa-onnx` 오프라인 화자 분리, Range 206 스트리밍
   - 📷 **OCR 텍스트 추출**: Windows Media OCR 네이티브 문자 인식 & HTML5 캔버스 ROI 추출
   - 🔀 **텍스트 Diff 비교**: Myers 알고리즘 행/단어 단위 인라인 diff 및 동기화 스크롤
   - 📱 **QR 코드 도구**: 카메라/캡처/파일 QR 스캔 및 생성, PNG 저장, SQLite 이력 관리
3. **온디맨드 지연 로딩 & 탭 영속화 (`web/js/app.js`)**:
   - 각 기능 화면은 최초 열람 시점에만 초기화(On-demand Initializing)되어 초기 구동 메모리를 절감합니다.
   - 마지막으로 사용자가 작업 중이던 활성 탭은 `app_settings.json`에 영구 기록되어 앱 재시작 시 자동으로 복원됩니다.

---

## 8. 📌 데스크톱 엣지 퀵 위젯, 주식/환율 스트리밍 & 전체화면 가드 (Edge Quick Widget & FullscreenGuard)

화면 전환 없이 빠른 실행, 퀵 메모, **실시간 주식 & 환율 모니터링**, 시스템 제어를 지원하는 데스크톱 상주형 플로팅 위젯 시스템입니다.

```mermaid
stateDiagram-v2
    [*] --> COLLAPSED : 창 생성 (기본값 24×82 슬림 아이콘, CPU/RAM 2초 폴링)
    
    COLLAPSED --> EXPANDING : 250ms Hover Dwell 만료 / 클릭
    EXPANDING --> EXPANDED : FixPoint 동적 앵커 확장 (380×620)
    
    EXPANDED --> COLLAPSED : 마우스 이탈 (400ms 대기) / 패널 ✕ 클릭
    EXPANDED --> PINNED : 📌 고정 버튼 클릭
    PINNED --> EXPANDED : 📌 고정 해제
    
    COLLAPSED --> SUPPRESSED : FullscreenGuard 전체화면 감지 (폴링 중단)
    EXPANDED --> SUPPRESSED : FullscreenGuard 전체화면 감지 (축소 및 폴링 중단)
    PINNED --> SUPPRESSED : FullscreenGuard 전체화면 감지 (폴링 중단)
    
    SUPPRESSED --> COLLAPSED : 전체화면 종료 (SW_SHOWNOACTIVATE 비탈취 복원, 폴링 재개)
```

### 8-1. pywebview 하이브리드 아키텍처 및 동적 리사이징 (`core/edge_widget.py`)
- **WebView2 단일 브리지**(Task 19 이전에는 Eel-pywebview 병렬): 메인 창과 pywebview 위젯 창이 동일한 백엔드 포트를 공유하며, `<script src="/eel.js"></script>`를 통해 24개 서비스의 RPC를 그대로 재사용합니다.
- **단일 HWND 생명주기 관리**: 창을 파괴하고 다시 생성하지 않고, 단일 OS 네이티브 창의 크기를 `resize(width, height, fix_point)`로 전환합니다.
- **수직/수평 FixPoint 동적 앵커**:
  - 수평 앵커: 우측 엣지(`FixPoint.EAST`, 좌측으로 확장) / 좌측 엣지(`FixPoint.WEST`, 우측으로 확장).
  - 수직 앵커: 화면 하단 작업영역 이탈 시 `FixPoint.SOUTH`(위쪽으로 확장), 여유 시 `FixPoint.NORTH`(아래쪽으로 확장).
  - `handle_anchor_y` 복원: 확장 후 축소 시 사용자가 배치한 원래 Y 좌표 위치로 복귀합니다.

### 8-2. 플러시 엣지 탭, 실시간 CPU/RAM 게이지 & 4종 핸들 프리셋
- **플러시 엣지 탭 디자인**:
  - Windows WinForms WebView2의 데스크톱 투명화 한계를 해결하기 위해 `border-radius: 0`을 적용하여 윈도우 사각 캔버스를 채우는 화면 가장자리 밀착형 직각 도크 탭 구조를 채택했습니다.
  - `background_color="#1e1e2d"` 설정을 통해 윈도우 기본 캔버스와 웹 UI 테마 배경색을 일치시켜 렌더링 간 색상 불일치 및 잔여물 노출을 제거했습니다.
- **4종 동적 핸들 프리셋 (`HANDLE_PRESETS`)**:
  | 프리셋 키 | 표시 명칭 | 모드 (`mode`) | 규격 (폭 × 높이) | 게이지 및 시각 구성 |
  | :--- | :--- | :---: | :---: | :--- |
  | `default` | **기본 HUD** | `hud` | **30px × 102px** | `CPU`/`RAM` 라벨, 24px 원형 SVG 링 게이지 + 내부 백분율 숫자, 중앙 3점 그립 |
  | `slim` | **슬림 아이콘 (기본값)** | `icon` | **24px × 82px** | 18px 원형 SVG 링 게이지 + 내부 CPU/RAM 아이콘, 중앙 3점 그립 |
  | `compact` | **미니 링** | `ring` | **18px × 64px** | 13px 원형 SVG 링 게이지, 중앙 가로 그립 바 |
  | `stick` | **스틱 바** | `stick` | **12px × 68px** | 4px × 20px 수직 스틱 바 2종(CPU/RAM), 중앙 6px 그립 바 |
- **실시간 CPU/RAM 메트릭 렌더링 & 조건부 폴링 (`web/js/widget.js`)**:
  - **임계치 색상 (`getMetricColor`)**: 정상 구간은 CPU `#818cf8`, RAM `#2dd4bf`로 표시하며, 65% 이상은 `#f59e0b`(주의), 85% 이상은 `#ef4444`(경고)로 전환합니다. 핸들 툴팁(`title`)에도 `CPU {n}% · RAM {n}%`를 실시간 반영합니다.
  - **워밍업 및 2초 조건부 폴링 (`warmupMetricPolling`, `syncMetricPolling`)**: 초기 로드 시 즉시 1회 및 350ms 후 1회 측정해 초기값 공백을 줄이고, 위젯이 `COLLAPSED` 상태이거나 `EXPANDED` 상태에서 시스템 탭(`wtab-system`)이 활성화된 경우에만 2초 주기로 `eel.get_system_metrics()`를 호출합니다. 전체화면 억제(`SUPPRESSED`)나 다른 탭(빠른 실행, 메모, 주식) 열람 중에는 폴링을 중단합니다.
- **2중 런타임 제어 & 영속화**:
  - 위젯 헤더 우측의 `📏` 팝오버 메뉴 및 시스템 트레이 우클릭 `📏 핸들 크기` 서브메뉴(`core/tray.py` `build_handle_size_menu_items` 동적 생성)에서 실시간으로 전환할 수 있습니다.
  - 엣지 방향(`edge`), Y축 위치 비율(`offset_ratio`), 대상 모니터(`device_name`), 활성화 여부(`enabled`), 선택된 크기(`handle_size`)는 `data/widget_config.json`에 저장되며, 유효하지 않은 프리셋 키가 기록된 경우 기본값 `slim`으로 안전 폴백합니다.

### 8-3. 상호작용 제어 및 제스처 중재 (`web/js/widget.js`)
- **250ms Hover Dwell**: 마우스가 핸들에 진입했을 때 250ms 동안 머무를 경우에만 확장을 개시하여 작업 중 스쳐 지나가는 마우스에 의한 의도치 않은 팝업을 방어합니다.
- **네이티브 드래그 위임**: `.pywebview-drag-region`을 통해 Windows OS 네이티브 윈도우 드래그 메커니즘을 사용하며, 드래그 중에는 호버 팝업이 전면 차단됩니다.
- **400ms 제스처 쿨다운**: 핸들 드래그 이동을 마친 직후 400ms 동안 호버 확장을 일시 억제하여 불필요한 자동 팝업을 방지합니다.
- **150ms Settle Debounce**: 윈도우 이동 정지 후 150ms 시점에 현재 모니터 작업영역(`rcWork`) 기준 가장 가까운 화면 가장자리로 자동 스냅(Nearest-Edge Snap)됩니다.

### 8-4. FullscreenGuard 전체화면 감지 및 No-Activate 복원 (`core/fullscreen_guard.py`)
- **Win32 SetWinEventHook 전용 스레드**: 전용 메시지 펌프(`GetMessage`) 루프에서 `EVENT_SYSTEM_FOREGROUND` 이벤트를 실시간 감지합니다.
- **500ms Fallback 폴링**: 이벤트 누락을 대비하여 500ms 주기 저빈도 타이머로 상태 일관성을 교차 검증합니다.
- **다중 모니터 `_fullscreen_hwnd` 추적 & 상태 전파**: 포그라운드가 다른 모니터로 이동하더라도, 기존 모니터에 전체화면 앱(게임, 동영상)이 유지되고 있으면 위젯을 숨김(`SUPPRESSED`) 상태로 유지하고 `_notify_client_state`를 통해 프론트엔드에 `SUPPRESSED`/`COLLAPSED` 전이를 통지해 불필요한 메트릭 폴링을 중단합니다.
- **포커스 비탈취 복원 (`SW_SHOWNOACTIVATE`)**: 전체화면이 종료되어 위젯이 복원될 때 `user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)`를 사용하여 활성 창의 키보드/마우스 포커스를 가로채지 않고 비활성 상태로 조용히 화면에 복귀합니다.

### 8-5. 퀵 위젯 시스템 제어 및 비차단 인레이어 모달 (`web/widget.html`, `web/js/widget.js`)
- **시스템 전원 제어 그리드 (`system-power-grid`)**:
  - `[📊 시스템]` 탭 리소스 모니터링 하단에 `[🔄 앱 재시작]` 및 `[🚪 완전 종료]` 2열 제어 버튼 배치.
  - 각각 `eel.restart_app()` 및 `eel.shutdown_app()`과 비동기 바인딩되어 메인 창을 열지 않고도 엣지 패널에서 백엔드 핫 리로드 또는 시스템 트레이 프로세스 완전 종료 가능.
- **비차단 인레이어 확인 모달 (`showWidgetConfirm`)**:
  - 브라우저 네이티브 블로킹 팝업(`confirm`)을 배제하고, 위젯 패널 내부에 `widget-modal-overlay`와 블러 백드롭(`backdrop-filter: blur(4px)`) 기반의 비동기 모달 다이얼로그 구동.
  - **모달 오픈 중 자동 축소 방어 (`isModalOpen`)**: 사용자가 확인 모달을 열람 중일 때 마우스 포인터가 패널 영역을 벗어나더라도 400ms 자동 닫힘 타이머를 취소하여 모달이 예기치 않게 닫히는 현상을 방지.

### 8-6. 실시간 주식 & 환율 모니터링 탭 (`services/stock_service.py`, `web/widget.html`, `web/js/widget.js`)
퀵 위젯의 4번째 탭(`📈 주식`)은 관심 종목 시세, 환율, 손익분기/목표 매도가, 단타·스윙 추세 신호를 실시간으로 집계합니다.

- **연결 모드 2원화 (`local` vs `relay`)**:
  - **로컬 직접 연결 (`local`)**: Toss Open API OAuth2 토큰 발급 후 `websocket-client` 기반 WebSocket(`wss://openapi-ws.tossinvest.com/ws/v1`) 스트리밍과 적응형 REST 폴링 Fail-Safe(`X-RateLimit-*`, HTTP 429/403 쿨다운)로 시세를 수신합니다.
  - **개인 Relay 서버 모드 (`relay`)**: 다중 PC 환경에서 1개의 중앙 릴레이 서버(`GET /api/snapshot`, `POST /api/watchlist`, `WSS /ws/stream`)를 통해 Toss WS/REST 세션을 공유합니다.
- **환율 티커 & 종목 유니버스**:
  - USD/KRW(Toss Open API + `open.er-api.com` Fallback) 및 JPY(100)/KRW 환율을 60초 TTL 캐시(`fx_cache`)로 표시합니다.
  - 상장 종목 마스터(`data/stock_master.json`)를 동기화하여 연관도 순 종목 검색 및 그룹별 추가/삭제 시 WebSocket 구독을 동적 갱신합니다.
- **전일 정규장 마감 종가 정합성 & 커스텀 그룹/드래그 정렬**:
  - 시간외 거래에 의한 등락률 왜곡을 방지하기 위해 Naver(국내)·Yahoo(미국) 정규장 종가를 1차 조회하고 Toss API를 Fallback으로 병합합니다(Toss API 쿼터 소모 최소화).
  - 멀티 탭 커스텀 그룹(`groups`, `active_group_id`)과 플로팅 드래그 카드, 드롭 플레이스홀더, `requestAnimationFrame` 경계 자동 스크롤 기반의 카드 순서 변경을 지원합니다.
- **수수료 반영 손익분기/목표 매도가 & 5단계 추세 지표**:
  - 매수(0.1%) / 매도(0.10206%) 분리 수수료 공식을 적용하여 프리셋(`0.5%`, `1%`, `2%`, `3%`, `5%`) 및 사용자 지정 수익률 기준 최소 수익 매도가를 현재가 좌측에 표시합니다.
  - 종목명 좌측에 **단타 추세(1분봉 EMA5/EMA20)**, 티커 좌측에 **스윙 추세(일봉 MA5/MA20)** 5단계 아이콘(`🚀`/`📈`/`➖`/`📉`/`🔻`/`·`)과 상세 툴팁을 렌더링하며, 백엔드 백필 스레드와 캐시 경합 시 재진입 데드락을 방지하기 위해 `_cache_lock`에 `threading.RLock()`을 사용합니다.

---

## 9. 📜 전역 시스템 로깅 파이프라인 및 백그라운드 예외 크래시 방어 (`core/logger.py`)

애플리케이션 전역의 표준 출력, 표준 에러, 비즈니스 이벤트 및 백그라운드 스레드 예외를 단일 인터셉터로 통합 수집하고 프론트엔드 실시간 전파 및 프로세스 크래시를 방어하는 중앙 로깅 인프라입니다.

```mermaid
flowchart TD
    subgraph Sources ["로그 발생원 (Log Sources)"]
        P["print(...) 표준 출력"]
        SE["sys.stderr 에러 출력"]
        EX["threading.excepthook (스레드 미처리 예외)"]
        APP["core.logger.log_info/warn/error/success"]
    end

    subgraph CoreLogger ["core/logger.py 중앙 엔진"]
        Redir["LogStreamRedirector (개행 버퍼링 + 태그 추출)"]
        Hook["_thread_excepthook (스택 트레이스 포맷팅)"]
        Buffer["메모리 링 버퍼 (deque maxlen=1000)"]
        ReentryGuard["_local.active (재진입 무한루프 차단)"]
    end

    subgraph Output ["출력 및 전파 (Dispatch)"]
        Term["_orig_stdout (터미널 콘솔 스트림 유지)"]
        UI["Eel on_backend_log (📜 시스템 로그 탭 실시간 브로드캐스트)"]
    end

    P --> Redir
    SE --> Redir
    EX --> Hook
    APP --> Buffer
    Hook --> Buffer
    Redir --> ReentryGuard --> Buffer
    Buffer --> Term
    Buffer --> UI
```

### 9-1. `LogStreamRedirector` (표준 스트림 인터셉터)
- **도입 목적**: `run.pyw` 무콘솔(`pythonw.exe`) 환경에서 발생하는 `print()` 및 라이브러리 표준 출력의 유실을 방지하고 프론트엔드 UI로 통합 전송.
- **라인 단위 버퍼링**: `io.StringIO` 기반으로 청크 스트림을 수집하고 개행(`\n`) 단위로 분할하여 온전한 로그 라인 생성.
- **카테고리 태그 자동 파싱**: `[WhisperWorker] STT 시작...`, `[SherpaDiarization] ...`과 같이 `[Tag]` 형태로 시작하는 레거시 로그 문자열을 자동 감지하여 카테고리(`category`)와 본문(`message`)으로 정규화.
- **스레드 로컬 재진입 락 (`_local.active`)**: `LogStreamRedirector` 내부에서 `log_event()`를 호출할 때 다시 `print()`가 유발되어 발생하는 상호 재귀 호출(Infinite Recursion) 및 데드락을 원천 차단.

### 9-2. 백그라운드 스레드 크래시 방어 (`threading.excepthook`)
- **Python 3.8+ 전역 스레드 예외 훅 등록**: 워커 스레드나 비동기 데몬 스레드에서 캐치되지 않은 치명적 예외(`Unhandled Exception`)가 발생하더라도 메인 프로세스가 강제 종료되는 것을 방지.
- **스택 트레이스 보존**: 스레드 이름(`Thread:<name>`)과 `traceback.format_exception` 결과 전문을 `error` 레벨로 안전하게 링 버퍼에 보관하고 UI 시스템 로그에 노출.

### 9-3. 하이브리드 자동화 검증 하네스 (`scripts/test_logging_crash_guard_functional.py`)
- `print()` 출력 캡처, 태그 파싱, `sys.stderr` 포획 100% 검증.
- 백그라운드 스레드 고의 발생 예외 캡처 및 프로세스 생존 런타임 검증.
- WhisperWorker 큐 예외 격리 및 CUDA OOM 시 CPU(int8) 자동 폴백 복구 시뮬레이션 통과.
