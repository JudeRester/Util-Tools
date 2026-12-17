# 이슈 #1 후속 작업 메모 (Task 13~19)

Phase A~B(Task 1~12, v0.24.0)는 `develop` 에 병합됐다. 아래는 Eel 제거 단계(Phase C)에서 지킬 조건이다.
상세 계획과 진행 현황은 GitHub 이슈 #1 을 따른다.

## Task 13. PoC 게이트 (완료)
결과와 계획 변경 사항은 `docs/plans/webview2_poc_report.md` 에 있다. 재현: `python scripts/poc/run_poc.py`.
측정 항목: js_api 대용량 페이로드, `evaluate_js` 처리량, 파일 대화상자 백엔드(스레드/STA), `private_mode=False` + `storage_path`, 앵커 창 비용(프로세스/메모리), gevent 제거, 미디어 GET 인증 방식.
결과는 `docs/plans/webview2_poc_report.md` 에 쓴다.

## Task 15 호환 조건
`web/js/module_loader.js` 의 `installEarlyEventBuffer()` 는 `eel._exposed_functions` 에 `Proxy` 를 설치한다.
핸들러가 등록되기 전에 도착한 푸시를 버퍼에 쌓았다가 `eel.expose(...)` 로 이름이 등록되면 재생한다.
`eel_bridge.js` 는 `_exposed_functions` 접근(`in` 검사, 대입, 호출)이 같은 의미로 동작하게 만들어야 한다.

## Task 16 완료 조건
- 재시작·종료 시 기존 메인 창이 닫히고 창이 중복되지 않는다.
- 메인 창을 닫아도(위젯 활성/비활성 모두) 앱이 유지된다.
- 단일 인스턴스 재실행은 기존 창을 복원/포커스한다.
- 종료 후 `msedgewebview2.exe` 가 남지 않는다.

## 공통
- `--mode=eel|webview2` 듀얼 런처는 회귀 게이트 통과 전까지 유지하고, 통과하면 Task 19 에서 Eel 과 gevent 계열을 함께 삭제한다.
- 모든 테스트와 스크립트는 `scripts/env_isolation.py` 의 `bootstrap()` 으로 실제 `data/` 를 보호한다.

## Task 14 (완료)
- `core/http_security.py`: 로컬 HTTP 라우트 공용 정책. 루프백, Host(정확한 호스트명과 포트), `Sec-Fetch-Site`(same-origin/none), 변경 요청은 `X-UtilTools-Token`, 미디어 GET 은 HttpOnly + SameSite=Strict 세션 쿠키. Eel 과 webview2 양쪽에서 같은 코드를 쓴다.
- 세션 쿠키는 페이지(`/`, `*.html`) 응답에만 `SessionCookiePlugin`(bottle 플러그인)이 붙인다. `rpc.http_plugin()` 으로 등록하면 어댑터가 바뀌어도 다시 설치된다. 이전에는 `X-UtilTools-Token` 이 OCR 에만 있었고 whisper 업로드와 모든 미디어 GET 은 Host/Sec-Fetch-Site 검사만 했다.
- 토큰은 RPC `get_session_token()` 으로 받고(`getHttpSessionToken()` 헬퍼, `web/js/app.js`), `get_ocr_session_token()` 은 같은 값을 돌려준다.
- `core/http_server.py`: webview2 모드용 스레드 WSGI 서버. `rpc` 에 등록된 라우트와 플러그인을 재생하고 `/eel.js` 는 `web/js/eel_bridge.js`(Task 15)로 서빙한다. 포트는 마지막 포트(`app_settings.json` 의 `http_port`) → `18760` 대역 40개 → OS 지정 순서다. 대역은 개발 서버가 흔히 쓰는 `3000/5000/8000/8080` 을 피했다.
- Eel 모드의 포트 선택(`8000` 부터 탐색)은 바꾸지 않았다. 바꾸면 Chrome 프로필의 localStorage origin 이 달라져 기존 사용자 데이터가 사라지고, 이전 경로(Task 17)가 아직 없다. Eel 모드는 `main.py` 가 `http_security.set_server_port()` 로 포트만 알려 준다.
- 정책을 이전보다 엄격하게 바꾼 곳: `Host` 를 `startswith` 대신 정확한 호스트명으로 비교(`localhost.evil.com` 차단), 포트 비교, `Sec-Fetch-Site: same-site` 거부, OCR 썸네일(이전에는 검사 없음)과 미리보기와 whisper 오디오에 쿠키 요구.

## Task 15 (완료)
- `core/rpc_webview.py`: `WebviewAdapter`(`UTILTOOLS_RPC_ADAPTER=webview2`), `UnifiedApi`(`build_api(EdgeWidgetApi(...))` 로 위젯 API 합성), `PushDispatcher`(16ms 배치, 창별 전송 스레드, 창 닫힘 시 자동 해제).
- `web/js/eel_bridge.js`: `/eel.js` 로 서빙되는 Eel 호환 브리지. `module_loader.js` 의 `_exposed_functions` Proxy, `app.js` 의 `getHttpSessionToken()` 를 그대로 소화한다(테스트로 확인).
- 실제 WebView2 창 2개로 확인한 것: 두 창 모두 브리지 동작, `rpc.emit` 100건이 두 창 모두에 순서대로 도착, 전송 중 메인 창을 닫아도 pywebview 오류 로그 0건, 위젯은 계속 수신, 마지막 창이 닫히면 `rpc.emit` 이 `False`.
- 아직 `main.py` 는 Eel 로만 시작한다. `--mode=webview2` 진입점과 창 수명은 Task 16 이다.

## Task 16 (완료)
- `python main.py --mode=webview2` 로 실제 앱이 뜬다. Eel 모드(기본)는 그대로다.
- 실제 앱 E2E(`scripts/test_app_webview2_functional.py`) 37개 항목 통과: 메인 1개 + 위젯 1개로 시작, eel 미로드(시작 로그), 두 번째 실행 시 창이 늘지 않음, 메인을 닫아도 앱 유지(위젯/앵커가 수명 소유자), 두 번째 실행이 메인을 다시 만듦, 재시작 동안 메인 창이 2개 이상인 순간 없음(50ms 간격 47표본), 재시작 후 같은 포트(18760)와 localStorage 유지, 위젯을 끄면 숨김 앵커 1개, 종료 6초 후 WebView2 잔존 0, 앱 로그에 Traceback 없음.
- 인스턴스 이름 분리는 세마포어와 "창 열기" 이벤트 둘 다에 적용했다.
- 남은 것: 파일 대화상자 백엔드 확정과 localStorage 내보내기/복원(Task 17). 지금 webview2 모드의 파일 대화상자는 Tk 백엔드 그대로이고, Eel(Chrome 프로필)의 localStorage 는 webview2 프로필로 옮겨지지 않는다.

## 붙여넣기 멈춤 대응 (Task 16 이후 실화면 검수)
- 원인: Somansa Privacy-i(PIProtectorAPI64.dll)의 클립보드 후킹 + WebView2 159 의 스레드 풀 클립보드 읽기(`NonBlockingOsClipboardReads`) 교착. 자세한 내용은 `docs/CORE_AND_UTILITIES.md` 1-16.
- 적용: `core/webview_flags.py` 로 이 기능을 끈다(두 모드). 안전망: 멈춤 감시(`core/hang_watchdog.py`), 고아 WebView2 정리(`core/webview_orphans.py`).
- 보류(Option A): OCR 탭에서 `keydown` Ctrl+V 와 붙여넣기 버튼을 `e.preventDefault()` 로 막고 Python `PIL.ImageGrab.grabclipboard()` 로 읽는 우회. Chromium 이 스위치를 없애거나 `scripts/test_webview_paste_functional.py` 가 실패하면 적용한다.
- IT/보안 담당에 Privacy-i 와 WebView2 의 교착을 알리고 업데이트 또는 `msedgewebview2.exe` 예외를 요청하는 것이 근본 해결이다.

## Task 17 (완료)
- 대화상자: pythonnet Windows Forms 백엔드로 확정했고 tkinter 의존성을 제거했다(`docs/CORE_AND_UTILITIES.md` 1-17).
- localStorage 이전: Eel 모드에서 내보내고 webview2 첫 실행 때 빈 키만 가져온다(같은 문서 1-18).

### 릴리스 노트 초안 (webview2 모드 관련)
- Eel 모드에서 쓰던 브라우저 저장값(JS 러너 코드, Markdown/Mermaid 편집 내용, 위젯 메모, 화면 배치 등)은 이 버전을 Eel 모드로 한 번 실행하면 내보내지고, webview2 모드를 처음 실행할 때 옮겨진다. 이 버전의 Eel 모드를 거치지 않고 바로 webview2 로 바꾸면 옮겨지지 않는다.
- 옮기기는 한 번만 한다. webview2 에 이미 있는 값은 덮어쓰지 않는다.
- 파일 대화상자가 Windows 기본 대화상자(WinForms)로 바뀌었다. 반환 경로가 역슬래시 형식이다.
- 이 PC 의 Privacy-i 와 WebView2 159 의 클립보드 교착을 피하려고 WebView2 기능 `NonBlockingOsClipboardReads` 를 끈다.

## Task 18 (완료)
- 회귀 매트릭스: `docs/plans/regression_matrix.md`(범위, 실화면 확인, 의도한 모드 차이), 최근 결과 `docs/plans/regression_matrix_result.md`, 탭별 표 `docs/plans/regression_matrix_app.md`. 실행: `python scripts/run_regression_matrix.py --with-paste`.
- 기본 실행 모드를 webview2 로 바꿨다. Eel 모드는 `--mode=eel` 로 Task 19 까지 남긴다.
- 릴리스 노트 추가: 이 버전을 처음부터 webview2(기본)로 실행하면 Eel 저장값이 옮겨지지 않는다. 옮기려면 한 번 `--mode=eel` 로 실행한 뒤 다시 실행한다.

## Task 16 메모 (사용자 지시 반영)
- WebView2 프로필 폴더는 `DATA_DIR/webview_profile`(`core/paths.py`) 로 둔다. 기존 `BROWSER_PROFILE_DIR` 및 `.gitignore` 의 `/data/` 와 맞춘다.

## Task 17 메모 (사용자 지시 반영)
- 파일 대화상자 호출 23곳이 모두 `title` 을 넘긴다. Task 17 에서 아래 중 하나로 확정해 적용한다: (a) `pythonnet` WinForms 대화상자(`.Title` 지원), (b) `title` 없이 `create_file_dialog` 로 통일, (c) Tk 유지. 실화면에서 파일 선택, 모달 동작, 제목 표시를 확인한 뒤 정한다.
