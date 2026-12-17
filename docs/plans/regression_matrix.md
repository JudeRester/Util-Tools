# 이슈 #1 회귀 매트릭스 (Task 18)

목표: 기존 기능이 Eel 모드와 webview2 모드에서 같게 동작함을 보이고, 기본 실행 모드를 webview2 로 바꾼다.
Eel 모드는 `python main.py --mode=eel` 로 Task 19(Eel 삭제) 전까지 남긴다.

## 실행 방법

```
python scripts/run_regression_matrix.py --with-paste --out docs/plans/regression_matrix_result.md
```

`--with-paste` 는 실제 Ctrl+V 확인을 넣는다(클립보드 내용이 바뀐다). 모든 항목은 격리된 임시 APP_DIR 과 별도 인스턴스 이름으로 실행되어
실행 중인 앱과 실제 `data/` 를 건드리지 않는다. 실행 중에 테스트 창(Chrome, WebView2, 위젯, 트레이 아이콘, 파일 대화상자)이 잠깐씩 뜬다.
최근 결과는 `docs/plans/regression_matrix_result.md`, 탭별 표는 `docs/plans/regression_matrix_app.md` 에 생성된다.

## 자동 확인 항목

| 영역 | 확인 방법 | Eel | webview2 |
|---|---|---|---|
| 프런트엔드 전체(지연 로드, push 버퍼링, 모듈 끄기, 위젯 탭, 기능 관리, Esc 닫기, HTTP 인증, localStorage 이전) | `tests/test_frontend_*.py` 8개 파일을 `UTILTOOLS_HARNESS_MODE=eel` / `bridge` 로 각각 실행(헤드리스 Chrome, 실제 서버/서비스) | O | O |
| 모든 기능 탭 16개, 위젯 탭 4개 | `scripts/test_app_module_matrix.py`: 실제 앱에서 탭마다 열림, 콘솔 오류 비교(webview2 에서만 생긴 오류 = 회귀), 모듈 22개 활성, 앱 로그 Traceback. 오류 수집 자기 확인과 RPC 경로(eel.js / 브리지) 확인 포함 | O | O |
| 창 수명, 단일 인스턴스, 재시작/종료, 포트/localStorage 유지, 고아 WebView2 정리, 파일 대화상자, localStorage 이전 | `scripts/test_app_webview2_functional.py`(실제 앱 E2E) | - | O |
| RPC 이음새, HTTP 라우트(쿠키/토큰) | `scripts/test_rpc_seam_functional.py`(Eel 서버), `tests/test_http_server.py`(webview2 서버) | O | O |
| 실제 Ctrl+V(이미지 → OCR, 텍스트) | `scripts/test_webview_paste_functional.py` | - | O |
| RPC 계약(공개 함수, JS 참조, push, HTTP 라우트) | `scripts/rpc_contract.py --check` | 공통 | 공통 |
| 단위/통합 테스트 | `python -m unittest discover -s tests` | 공통 | 공통 |

`-` 는 그 모드에만 있는 동작이라 해당 없음이다(예: Eel 모드의 메인 창은 Chrome 이라 창 수명/대화상자 소유가 다르다).

## 사용자 실화면 확인 (사람이 본 것)

| 날짜 | 확인 내용 | 모드 |
|---|---|---|
| Phase B | 기능 관리 UI, 탭 지연 로드, 위젯 탭, Ctrl+K AI 검색, 재시작 | Eel |
| Task 16 이후 | OCR 화면 Win+Shift+S 이미지 Ctrl+V 와 텍스트 Ctrl+V 멈춤 없음(NonBlockingOsClipboardReads 비활성화 후) | webview2 |
| Task 17 | Eel → webview2 localStorage 이전, WinForms 파일 열기/저장/폴더 선택(제목, 앞 표시, 선택/취소) | webview2 |

## 의도한 모드 차이 (회귀 아님)

| 항목 | Eel | webview2 |
|---|---|---|
| 메인 창 | Chrome/Edge 앱 창(별도 프로세스) | pywebview WebView2 창(앱 프로세스 안), 닫으면 파괴되고 다시 만든다 |
| HTTP 포트 | 8000 부터 빈 포트 | 마지막 포트 → 18760 대역 |
| 브라우저 프로필 | `data/browser_profile` | `data/webview_profile` (localStorage 는 첫 실행 때 한 번 이전) |
| Python → JS push | Eel websocket | `evaluate_js` 배치(16ms) |
| gevent/eel 임포트 | 함 | 하지 않음 |
| WebView2 기능 | 위젯만 WebView2(같은 플래그 적용) | `NonBlockingOsClipboardReads` 비활성화(Privacy-i 교착 회피) |
| 멈춤 감시, 고아 WebView2 정리 | 고아 정리만(백그라운드) | 둘 다 |

파일 대화상자(WinForms), HTTP 인증 정책(쿠키/토큰), 모듈 시스템은 두 모드에서 같은 코드를 쓴다.

## 기본 모드 전환

- `core/app_mode.DEFAULT_MODE = "webview2"`. `python main.py`, `pythonw run.pyw`, 빌드된 exe 가 webview2 로 시작한다.
- `--mode=eel` 로 Eel 모드를 쓸 수 있다. 재시작은 같은 인자로 다시 시작하므로 모드가 유지된다.
- RPC 라이브러리의 자체 기본값(모드 지정 없이 `core.rpc` 만 쓰는 경우, 예: Eel 테스트 하니스)은 Task 19 까지 `eel` 이다. 앱은 `main.py` 가 항상 모드를 먼저 정한다.
- 주의: localStorage 내보내기는 Eel 모드에서만 일어난다. 이 버전을 처음부터 webview2(기본)로 실행하면 이전 Eel 저장값은 옮겨지지 않는다. 옮기려면 한 번 `--mode=eel` 로 실행한 뒤 다시 실행한다(릴리스 노트에 적는다).

## 확인하지 못한 것

- PyInstaller 로 만든 exe 에서의 동작(이 환경에 PyInstaller 가 없다). `UtilTools.spec` 은 스텁으로 연결만 검증했다.
- 다른 PC/다른 WebView2 런타임/보안 소프트웨어 조합.
- 기능별 세부 동작(예: IMAP 실제 동기화, Redmine/캘린더 실제 서버, Whisper 실제 전사)은 탭 열기와 콘솔 오류 비교까지만 자동으로 본다. 서비스 로직 자체는 두 모드에서 같은 Python 코드다.
