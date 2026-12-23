# 텔레그램 모듈 설계 (issue #1 과 별개, 신규 브랜치)

## 상태: 완료 (contract v1.2, 실사용 확인)
| 범위 | 계약 | PC 커밋 | 실사용 확인 |
|---|---|---|---|
| 로그인, 봇 1:1 대화 확인/전송, WebSocket 푸시 + 15초 폴링 | v1 | `abfc8de` | 대화 목록·배지·송수신 |
| 미디어 카드, 사진 미리보기, 저장 대화상자 다운로드, 50 MiB 한도 | v1.1 | `c5951cb` | - |
| 봇 스레드 모드(토픽 목록·열기·답장·새 스레드) | v1.2 | `8f5fc45`, `d9285b8` | 기존 스레드 답장, 제목 있는 새 스레드 |

- 연결: PC `127.0.0.1:3421` → NSSM 서비스 `TunnelTelegram`(SSH `-L`, VM 계정 `tgrelay`, RDP 터널과 분리) → VM 릴레이.
- 새 스레드는 PC 가 항상 `title` 을 보낸다(비면 첫 메시지 앞 40자). 서버의 제목 없는 생성 경로도 서버 커밋 1b1bc20 에서 고쳐졌다(같은 규칙으로 임시 제목 + `title_missing`).
- General 토픽은 봇에 따라 목록에 없을 수 있다(텔레그램이 삭제 상태로 반환). PC 는 General 없이도 목록·답장·새 스레드가 동작한다(화면 테스트 8단계).
- 남은 후보(범위 밖): 파일 보내기(`POST /api/send_file`), 읽음 처리 API, 봇 인라인 버튼 누르기, 토픽 이름 바꾸기·닫기·삭제.

## 목표
UtilTools 안에서 텔레그램 데스크톱/웹 설치 없이 **정해 둔 대화의 메시지 확인과 전송**을 한다.
업무 중 주의를 덜 뺏기도록 화면과 알림을 최소화한다.

## 전체 구조

```
회사 PC (UtilTools / modules.telegram)
   │  http://127.0.0.1:<로컬포트>   ← SSH 정방향 터널(-L) 안
   ▼
SSH 터널  (기존 RDP 리버스 터널 배치에 -L 한 줄 추가)
   ▼
VM (192.168.0.34, Ubuntu, Python 3.12.3)
   telegram_relay (Python, 127.0.0.1 바인딩)  ──MTProto──►  텔레그램 서버
       └ Telethon + 세션 파일(.session) 은 VM 에만 저장
```

- PC 앱은 **텔레그램 서버에 직접 연결하지 않는다.** 오직 `http://127.0.0.1:<포트>` 로 릴레이에 요청한다.
- 암호화와 접근 통제는 **SSH 공개키 인증**(기존 터널)이 담당한다. 릴레이는 `127.0.0.1` 에만 바인딩하므로
  외부에 포트를 열지 않고 라우터 포트포워딩도 건드리지 않는다.
- 릴레이 토큰은 **보조 방어선**이다. 같은 PC 의 다른 프로세스가 로컬 포트를 두드리는 것을 막는다.

### 선택한 방식 (사용자 합의)
- 방식 2: SSH 정방향 터널(`-L`). 외부 포트 공개(방식 1)는 쓰지 않는다.
- 로그인 세션은 **VM 에만** 둔다. PC 에는 릴레이 주소/토큰만 저장한다.
- 노출 대상은 **상대가 봇인 1:1 대화만**. 사람 1:1/그룹/채널은 제외(서버가 강제).
- 실시간 푸시는 **WebSocket 포함**. PC 는 푸시 우선 + 폴링 대체.
- 릴레이 서버 코드는 **이 저장소에 두지 않는다.** 이 저장소에는 PC 모듈과 계약서(`telegram_relay_contract.md`)만 둔다.
- 토큰 등 민감값은 기존 redmine/stock 과 동일하게 **평문 JSON(`DATA_DIR`)**. 과한 암호화는 하지 않고, 로그에 토큰을 남기지 않는 것만 지킨다.
- `api_id`/`api_hash`(my.telegram.org) 와 `.session` 은 **VM 전용**. PC 로 내려보내지 않는다.

### 기존 RDP 터널 배치에 추가할 한 줄
```bat
set TG_PORT=3421
...
"%SSH%" -p %SSH_PORT% -N ^
  -o StrictHostKeyChecking=accept-new ^
  -o ExitOnForwardFailure=yes ^
  -o ServerAliveInterval=30 -o ServerAliveCountMax=3 ^
  -R %RPORT%:localhost:%LOCAL_PORT% ^
  -L %TG_PORT%:localhost:%TG_PORT% ^     ← 추가: PC 127.0.0.1:3421 → VM 127.0.0.1:3421
  %USER%@%HOST%
```
- `-R` = 바깥→PC(RDP), `-L` = PC→VM(텔레그램). 한 SSH 연결에 둘 다 가능.
- VM 릴레이는 `127.0.0.1:3421` 로 띄운다(외부 비노출). 포트는 netstat 상 미사용인 3421 을 기본값으로.

## 범위

### 1차 (구현 대상)
- 로그인: 전화번호 → 인증 코드 → (2FA 비밀번호). VM 릴레이가 Telethon 세션을 생성/저장.
- **봇 1:1 대화만** 표시. 서버가 필터링하므로 PC 에 선택 화면이 필요 없다.
- 메시지 조회(텍스트 위주), 메시지 전송.
- WebSocket 푸시로 새 메시지 수신. 끊기면 활성 탭 폴링(15초)으로 대체.
- 안 읽은 수 표시(탭 배지). 팝업/소리/위젯 깜빡임 없음(기본값 OFF, 설정에서 켜기).
- 릴레이 설정: 릴레이 URL(기본 `http://127.0.0.1:3421`), WebSocket URL(기본 `ws://127.0.0.1:3421/ws`), 토큰.

### 1차 제외 (나중)
- 파일/사진/스티커 전송(업로드). v1.2 후보(`POST /api/send_file`).
- (v1.1 에서 추가됨) 파일 다운로드와 사진 미리보기는 누를 때만 받는다. 계약서 `GET /api/media` 참고.
- 음성/영상 통화, 채널 탐색, 연락처 관리.
- 봇 인라인 키보드 버튼 누르기(1차는 표시만).

## PC 쪽 (이 저장소)

### 모듈: `modules/telegram/`
기존 모듈(redmine)과 같은 구성:
- `manifest.json`: `id=telegram`, `core=false`, `default_enabled=false`(옵트인), `group=workspace`,
  `backend.services=["services.telegram_service"]`, `frontend.tab/panel/modals/scripts`,
  `backup`: **빈 배열**(설정/토큰을 백업에 포함하지 않음).
- `panel.html`, `modals.html`, `telegram.js`.

### 서비스: `services/telegram_service.py`
- redmine/stock 릴레이와 같은 HTTP JSON 호출 패턴(`urllib.request`, `Authorization: Bearer <token>`).
- `@rpc.expose` 함수: `telegram_get_config`, `telegram_save_config`, `telegram_login_start`,
  `telegram_login_confirm`, `telegram_dialogs`, `telegram_history`, `telegram_send`, `telegram_status`.
- 설정 저장 위치: `core.paths` 에 `TELEGRAM_CONFIG_PATH = os.path.join(DATA_DIR, "telegram_config.json")` 추가.
  (경로는 반드시 core.paths 에서만 가져온다 — GEMINI.md 규칙)
- 토큰 등 민감값 저장: **평문 JSON**(기존 redmine/stock 과 동일). 로그에 토큰 미출력.

### UI 규칙
- `alert/confirm/prompt` 금지. 모달/토스트로 대체.
- 중립적 표현.

## VM 쪽 릴레이 서비스 (이 저장소 밖, 서버에서 구현)
릴레이 코드는 이 저장소에 두지 않는다. 서버 구현의 기준은 `docs/plans/telegram_relay_contract.md`(계약서)다.
요약:
- Telethon 로그인/세션 관리, **봇 1:1 대화만** 노출.
- `127.0.0.1` 바인딩, Bearer 토큰 검사, `.session` 권한 600.
- HTTP 엔드포인트 6종 + WebSocket `/ws`. systemd 상시 기동.
- `api_id`/`api_hash` 는 VM 환경변수/설정에만.

## API 요약 (상세는 계약서)
엔드포인트 요청/응답 JSON, WebSocket 형식, 에러 코드는 `docs/plans/telegram_relay_contract.md`(contract v1)를 기준으로 한다.
- HTTP: `/api/status`, `/api/login/start`, `/api/login/confirm`, `/api/logout`, `/api/dialogs`, `/api/history`, `/api/send`.
- WebSocket: `/ws` (새 메시지 푸시).
- 모든 요청에 `Authorization: Bearer <token>`. `/api/dialogs` 는 **봇 1:1 대화만** 반환.

## 보안 정리
- SSH 공개키 인증이 1차 방어선(터널 자체). 릴레이는 외부 미노출.
- 릴레이 토큰이 2차 방어선(로컬 포트 접근 통제).
- 세션 파일은 VM 에만. 유출 시 계정 탈취와 동일하므로 권한 제한.
- 자동 대량 전송 금지(계정 제한 위험). 사람이 직접 조작하는 용도.
- 회사 보안 정책 준수는 사용자 책임 범위. (앱은 정식 기능만 제공)

## 결정 완료 (사용자 합의)
1. 릴레이 서버 코드 위치: **이 저장소 밖**(서버에서 구현). 이 저장소에는 PC 모듈 + 계약서만.
2. 토큰/민감값 저장: **평문 JSON**(기존 redmine/stock 과 동일). 로그에 토큰 미출력.
3. 노출 대화: **봇 1:1 대화만**. 서버가 필터링 → PC 선택 화면 불필요.
4. 실시간 수신: **WebSocket 포함**. 푸시 우선 + 폴링 대체(활성 탭 15초).
5. `api_id`/`api_hash`: 서버에서 발급·보관. PC 로 전달 안 함.

## 결정 완료 (구현 기준)
- 폴링 주기: **기본 15초**, 활성 탭에서만.
- `telegram_config`: **백업 대상에 포함하지 않음**(manifest 의 `backup` 비움). 토큰은 백업으로도 빠진다.

## 진행 순서
1. 이 문서 리뷰/확정.
2. 신규 브랜치 `feature/telegram-relay-module` (issue #1 과 분리; 커밋 꼬리표는 해당 작업 기준으로 결정).
3. VM 릴레이 PoC: 로그인 + 대화 목록 + 전송만. 터널로 PC 에서 `curl` 확인.
4. PC 모듈/서비스 구현 + 테스트.
5. 실화면 확인.
