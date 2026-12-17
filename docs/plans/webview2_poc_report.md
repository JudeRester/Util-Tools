# Task 13 PoC 보고서: pywebview/WebView2 로 Eel 대체

- 환경: Windows, Python 3.14.4, pywebview 6.2.1, pythonnet 3.1.0, WebView2 Evergreen 런타임 159.x, Bottle 0.13.4
- 방법: `scripts/poc/webview_poc.py` 가 시나리오 하나를 별도 프로세스로 실행하고, `scripts/poc/run_poc.py` 가 전체를 돌려 결과를 모은다(`python scripts/poc/run_poc.py`). 앱 코드를 임포트하지 않고 저장소는 임시 폴더다. 프로세스 계측은 PoC 프로세스의 자손만 센다.
- 모든 시나리오에서 `gevent` 임포트를 막은 채(`sys.modules["gevent"] = None`) 실행했고 오류가 없었다.
- 아래 수치는 한 대의 PC에서 한 번 측정한 값이다. 절대값이 아니라 크기와 경향으로 읽는다.

## 결론

PoC 게이트를 통과한다. Task 14 이후로 진행하되, 아래 "계획에 반영할 변경"을 따른다.

| 항목 | 결과 | 판정 |
|---|---|---|
| js_api 대용량 페이로드 | 20MB 까지 정상. 1MB 는 약 60ms | 통과 (1MB 초과 데이터는 HTTP 경로 권장) |
| `evaluate_js` 푸시 | 작은 호출 400~760회/초, 큰 페이로드 약 25MB/초, 유실/오류 0 | 통과 (이벤트 합치기 필요) |
| 파일 대화상자 | webview/Tk 모두 워커 스레드와 js_api 스레드에서 열리고 닫힘 | 통과 (선택 동작은 실화면 확인 필요) |
| `private_mode=False` + `storage_path` | 유지됨. 단 origin(포트 포함)이 같아야 함 | 조건부 통과 (포트 고정 필요) |
| 숨김 앵커 창 | 앱 유지, 메인 재생성 0.3~0.4초. 런타임은 계속 상주 | 통과 |
| gevent 제거 | 스레드 WSGI(Bottle)로 동시 요청 처리, gevent 없이 동작 | 통과 |
| 미디어 GET 인증 | `Sec-Fetch-Site`, 쿠키, Host 헤더 모두 사용 가능 | 통과 |
| 종료 후 잔존 | 확인한 5개 실행(payload, lifetime 3개, media)에서 6초 뒤 자손 `msedgewebview2.exe` 0개 | 통과 (나머지 실행은 미확인) |

## 1. js_api 와 fetch 페이로드

JS→Python(`echo_len`), Python→JS(`make`), 같은 크기의 `fetch` POST/GET 을 비교했다(ms, 두 번째 전체 실행 기준).

| 크기 | js_api JS→Py | js_api Py→JS | fetch 업로드 | fetch 다운로드 |
|---|---|---|---|---|
| 1KB | 9 | 4 | 8 | 8 |
| 100KB | 137 (첫 실행 8) | 35 | 55 | 11 |
| 1MB | 57 | 62 | 61 | 24 |
| 5MB | 97 | 260 | 214 | 72 |
| 20MB | 358 | 1002 | 861 | 144 |

- 작은 js_api 호출(`echo_len('ping')`)의 평균 왕복은 약 3ms 였다(200회 평균, 두 번 실행해 2.8ms 와 3.0ms).
- 행 1000개 목록은 약 20ms, 20000개는 약 130ms.
- 100KB 의 137ms 는 첫 실행에서 8ms 였으므로 일회성 지터로 본다.
- Python→JS 는 js_api 보다 `fetch` 다운로드가 빠르다(5MB 에서 약 3.6배, 20MB 에서 약 7배).

판단: 일반 RPC(수십 KB 이하)는 js_api 로 충분하다. 1MB 이상을 Python→JS 로 보내는 경우(이미지, 큰 목록)는 HTTP 경로를 쓴다. `core/rpc` 에는 큰 응답을 경고하는 로그 임계값(예: 1MB)을 둔다.

## 2. `evaluate_js` 푸시 처리량

| 호출 수 | 페이로드 | 스레드 | 초당 호출 | MB/초 | 유실 |
|---|---|---|---|---|---|
| 1000 | 100B | 1 | 413 | 0.04 | 0 |
| 1000 | 10KB | 1 | 415 | 3.95 | 0 |
| 200 | 200KB | 1 | 134 | 25.6 | 0 |
| 200 | 1MB | 1 | 25 | 24.3 | 0 |
| 2000 | 1KB | 4 | 763 | 0.73 | 0 |

- 단순 `evaluate_js("1+1")` 왕복은 평균 약 1~2ms. 호출은 JS 실행이 끝날 때까지 막힌다.
- 4개 스레드에서 동시에 호출해도 오류와 유실이 없었다.

판단: 초당 수백 건을 넘는 이벤트(진행률, 로그 스트림)는 한 번에 한 건씩 보내면 병목이 된다. `rpc.emit` 의 webview 어댑터는 큐와 단일 디스패처 스레드를 두고, 짧은 간격(예: 16ms) 안의 이벤트를 한 번의 `evaluate_js` 로 묶는다. 1MB 급 데이터를 푸시하지 않고, 필요하면 알림만 보내고 HTTP 로 가져오게 한다.

## 3. 파일 대화상자

대화상자를 연 뒤 이 프로세스의 `#32770` 창에 `WM_CLOSE` 를 보내 닫았다(취소 경로). 네 조합 모두 호출이 돌아왔고 메인 창이 살아 있었다.

| 조합 | 호출 스레드 | 결과 | 반환 값(취소) |
|---|---|---|---|
| webview `create_file_dialog`, 워커 스레드 | 메인 아님 | 정상 | `None` |
| Tk `askopenfilename`, 워커 스레드 | 메인 아님 | 정상 | `''` |
| webview, js_api 호출 스레드 | 메인 아님 | 정상 | `None` |
| Tk, js_api 호출 스레드 | 메인 아님 | 정상 | `''` |

- 이 PoC 로 확인하지 못한 것: 실제로 파일을 골랐을 때의 반환 값, 대화상자가 메인 창 앞에 뜨는지와 모달 동작. 실화면 검수 항목이다.
- `create_file_dialog` 는 `title` 을 지원하지 않는다(pywebview 6.2.1). 제목이 필요한 호출은 Tk 백엔드가 낫다.

판단: `core/dialogs.py` 의 백엔드 이음새를 유지한다. 현재 호출 23곳이 모두 `title` 을 넘기므로 "제목이 필요하면 Tk" 로 나누지 않는다. Task 17 에서 `pythonnet` WinForms 대화상자(`.Title` 지원), `title` 없는 `create_file_dialog` 통일, Tk 유지 중 하나로 확정한다.

## 4. 저장소 지속성

| 설정 | 두 번째 실행의 localStorage / IndexedDB |
|---|---|
| `private_mode=False` + `storage_path`, 같은 포트 | 유지 (3회 연속 확인) |
| 같은 설정, 포트가 바뀜 | 사라짐 |
| 기본값(`private_mode=True`), `storage_path` 없음 | 사라짐 |
| `private_mode=True` + `storage_path` | 사라짐, 그리고 `storage_path` 폴더가 종료 때 삭제됨 |

- 저장소 프로필 크기는 실행 후 약 11~13MB(파일 150~180개).
- localStorage 와 IndexedDB 는 origin 별이라 `http://127.0.0.1:<포트>` 의 포트가 바뀌면 이전 값이 보이지 않는다. 현재 Eel 은 `8000~8049` 중 빈 포트를 고른다.

판단:
1. 항상 `private_mode=False` 로 시작하고, `private_mode=True` 와 `storage_path` 조합은 코드에서 금지한다(폴더가 지워진다).
2. 저장소 위치는 `core/paths.py` 의 `DATA_DIR` 아래 `DATA_DIR/webview_profile` 로 한다. 기존 `BROWSER_PROFILE_DIR`(`DATA_DIR/browser_profile`)과 같은 부모이고 `.gitignore` 의 `/data/` 에 포함된다.
3. 포트를 고정한다. 마지막으로 쓴 포트(`app_settings.json` 의 `http_port`)를 먼저 시도하고, 쓸 수 없으면 개발 서버와 겹치지 않는 `18760` 대역(40개)을, 그것도 안 되면 OS 지정 포트를 쓴다(Task 14 에서 구현). 포트가 바뀌면 localStorage 가 사라지므로 Task 17 의 내보내기/복원이 보험이 된다.

## 5. 창 수명과 앵커 창 비용

| 상태 | 프로세스(WebView2) | 작업 집합(WebView2 합계) |
|---|---|---|
| 메인 창 1개 | 6 | 약 377MB |
| 메인 + 숨김 앵커 | 7 | 약 432MB |
| 앵커만 남음(메인 파괴 후) | 6 | 약 380MB |
| 메인 재생성(앵커 유지) | 7 | 약 429MB |

- 메인 창만 있는 상태에서 메인을 파괴하면 `webview.start()` 가 반환한다(앱 종료).
- 숨김 앵커가 있으면 메인을 파괴해도 `webview.start()` 가 계속 막혀 있고, 앵커를 파괴해야 반환한다.
- 앵커가 있는 상태에서 메인을 다시 만들면 약 0.3~0.4초 만에 로드됐다. 두 번째 메인을 파괴해도 `start()` 는 계속 막혀 있다.
- 앵커 창이 추가하는 비용은 프로세스 1개, 약 55MB. 메인을 파괴해도 WebView2 런타임(프로세스 6개, 약 380MB)은 남는다.

판단: 위젯이 활성이면 위젯 창이 앱 수명을 유지하므로 앵커가 필요 없다(같은 원리라 별도 비용이 없다). 위젯이 비활성일 때만 숨김 앵커를 만든다. 메인 창을 파괴해도 메모리는 크게 줄지 않으므로(런타임이 남음) 파괴의 이점은 렌더러 메모리 해제 정도다. 위젯이 수명 소유자일 때 메인을 닫는 시나리오는 이 PoC 가 직접 검증하지 않았고, Task 16 에서 확인한다.

## 6. gevent 제거와 동시 요청

- `gevent` 를 임포트하지 못하게 막은 프로세스에서 Bottle 앱을 스레드 WSGI 서버(`ThreadingMixIn`)로 띄워 pywebview 창과 함께 동작시켰다. 오류가 없었다.
- 12개 동시 요청(그중 3개는 각 2초 지연)이 2.0초에 끝나 병렬 처리됨을 확인했다.
- 처음 측정은 요청 URL 이 같아서 6초가 걸렸다. Chromium 의 HTTP 캐시가 같은 URL 요청을 직렬화한 것이다. 서버 문제가 아니었고 URL 을 달리하면 해소됐다.
- 오디오 `Range` 요청(206)과 이미지 GET 이 정상 동작했다.
- 이 서버는 `wsgiref`(HTTP/1.0)이므로 요청마다 연결을 새로 연다. Task 14 에서 HTTP/1.0 을 유지하기로 했다. 루프백 연결 비용이 작고, keep-alive 로 바꾸면 유휴 연결 하나가 스레드 하나를 붙잡기 때문이다.

판단: webview 모드에는 gevent 가 필요 없다. `rpc.emit` 이 Eel 의 웹소켓 대신 `evaluate_js` 를 쓰고, `@rpc.http_route` 는 스레드 WSGI 서버의 Bottle 라우트로 옮긴다. `rpc.sleep` 은 `time.sleep` 이면 된다.

## 7. 미디어 GET 과 요청 인증

같은 출처 페이지(`http://127.0.0.1:<포트>`)와 다른 사이트 페이지(`http://localhost:<다른 포트>`)에서 같은 서버로 요청을 보내 서버가 받은 헤더를 기록했다.

| 요청 | Sec-Fetch-Site | 쿠키(HttpOnly, SameSite=Strict) | 비고 |
|---|---|---|---|
| `<img>` 같은 출처 | same-origin | 전달됨 | `Sec-Fetch-Dest: image` |
| `<audio>` 같은 출처 | same-origin | 전달됨 | `Range: bytes=0-` 사용 |
| fetch GET/POST 같은 출처 | same-origin | 전달됨 | POST 는 `Origin` 도 전달 |
| `<img>`, `<audio>` 다른 사이트 | cross-site | 전달 안 됨 | 요청은 서버에 도착 |
| fetch GET(no-cors) 다른 사이트 | cross-site | 전달 안 됨 | 요청은 서버에 도착 |
| 단순 POST(no-cors) 다른 사이트 | cross-site | 전달 안 됨 | 요청이 서버에 도착. `Origin: http://localhost:<포트>` |
| 커스텀 토큰 헤더 POST 다른 사이트 | cross-site | 전달 안 됨 | 사전 요청(OPTIONS)만 도착, 본 요청은 가지 않음 |
| 브라우저가 아닌 클라이언트 | 헤더 없음 | 없음 | `Host` 를 `evil.example` 로 위조 가능 |

판단:
1. 미디어 GET(`/api/whisper/audio/*`, `/api/ocr/thumb/*`, `/api/ocr/source/*/preview`): 페이지 응답에서 HttpOnly + SameSite=Strict 세션 쿠키를 발급하고 쿠키를 요구한다. 쿠키는 같은 출처 미디어 요청에 실려 가고 다른 사이트 요청에는 실리지 않는다. 보조로 `Sec-Fetch-Site` 가 있으면 `same-origin`(또는 `none`)만 허용한다.
2. POST/DELETE: 다른 사이트의 단순 POST 가 서버까지 도달하므로 `X-UtilTools-Token` 헤더 검증이 반드시 필요하다. 커스텀 헤더를 쓰면 브라우저가 사전 요청에서 막는다.
3. 모든 요청: 연결 상대가 루프백인지와 `Host` 가 `127.0.0.1:<포트>`/`localhost:<포트>` 인지 검사한다(`Host` 위조와 DNS 재바인딩 방어).
4. 한계: 같은 PC 의 다른 프로세스는 페이지를 받아 쿠키와 토큰을 얻을 수 있다. 루프백 검증은 원격 공격을 막지만 로컬 악성 프로세스는 막지 못한다. 이 점은 현재 Eel 과 같은 수준이다.
5. `whisper` 업로드에는 토큰 검증이 없었다. Task 14 에서 `X-UtilTools-Token` 을 요구하도록 맞췄다.

## 8. 종료와 잔존 프로세스

종료 직전에 WebView2 자손 PID 를 기록한 5개 실행(payload, lifetime 3개, media)에서 종료 6초 뒤 그 PID 가 하나도 남지 않았다. eval_js, dialog, storage 실행은 PID 를 기록하지 않아 확인하지 않았다. 다른 앱의 WebView2 는 건드리지 않았다.

## 9. 시작 시간

프로세스 시작부터 첫 페이지 `loaded` 까지 약 2.5~3.0초(WebView2 초기화 포함, 빈 페이지). 현재 Eel+Chrome 시작 시간과의 비교는 측정하지 않았다.

## 계획에 반영할 변경

1. Task 14 `core/http_server.py`: 스레드 WSGI(Bottle), 쿠키 + `Sec-Fetch-Site` + Host + 루프백 검증, POST/DELETE 토큰 검증, whisper 라우트에도 토큰 적용. 포트는 마지막 포트 우선, 그다음 `18760` 대역(구현 완료. 정책은 Eel 과 webview2 양쪽에서 같은 `core/http_security.py` 를 쓴다).
2. Task 15 webview 어댑터: `rpc.emit` 은 큐와 디스패처로 이벤트를 묶는다. 1MB 초과 응답은 로그로 경고한다. `eel_bridge.js` 는 `installEarlyEventBuffer()` 의 `Proxy` 와 호환되어야 한다.
3. Task 16 `window_manager`: `private_mode=False` 고정, `private_mode=True` + `storage_path` 금지, 프로필 폴더는 `DATA_DIR/webview_profile`. 위젯 비활성일 때만 숨김 앵커를 만든다. 위젯이 수명 소유자일 때 메인을 닫는 경우와 재시작/종료 시 창 중복 없음을 이 단계에서 검증한다.
4. `core/dialogs.py`: 호출 23곳이 모두 `title` 을 넘긴다(Task 14 에서 AST 로 확인). 따라서 "제목이 필요하면 Tk" 규칙은 사실상 전부 Tk 를 쓰는 것과 같다. Task 17 에서 `pythonnet` WinForms 대화상자(`.Title` 지원), `title` 없이 `create_file_dialog` 로 통일, Tk 유지 중 하나로 확정해 적용한다. 실화면에서 파일 선택, 모달 동작, 제목 표시를 확인한 뒤 정한다.
5. Task 17: 포트가 바뀌면 localStorage 가 사라진다는 점을 릴리스 노트와 내보내기/복원 설계에 반영한다.

## 이 PoC 가 확인하지 못한 것

- 실제 파일 선택 결과와 대화상자의 앞 표시/모달 동작.
- 위젯이 수명 소유자일 때 메인 창을 닫는 경우(앵커 창으로만 같은 원리를 확인했다).
- PyInstaller 로 만든 exe 에서의 동작(이 환경에 PyInstaller 가 없다).
- 현재 Eel+Chrome 구성과의 메모리/시작 시간 비교.
- 다른 Windows 버전과 WebView2 런타임 버전.
- 앱의 실제 서비스(OCR 업로드, Whisper 오디오 등)를 통한 종단 간 동작. 이는 Task 14~18 에서 다룬다.
