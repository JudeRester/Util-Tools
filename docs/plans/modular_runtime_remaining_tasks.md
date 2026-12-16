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
