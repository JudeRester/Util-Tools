# 텔레그램 릴레이 API 계약서 (서버 구현자용)

이 문서는 **VM 에서 구현할 릴레이 서버**와 **UtilTools PC 모듈** 사이의 계약이다.
릴레이 코드는 이 저장소에 두지 않는다. 이 문서가 양쪽이 지켜야 할 유일한 기준이다.

버전: contract v1

---

## 1. 배치와 연결

```
PC 앱 ──► http://127.0.0.1:3421 (SSH -L 터널) ──► VM 릴레이 (127.0.0.1:3421) ──MTProto──► 텔레그램
```

- 릴레이는 **반드시 `127.0.0.1` 에만 바인딩**한다. 외부 인터페이스(0.0.0.0)에 열지 않는다.
- 접근 통제 1차: SSH 공개키 인증(기존 RDP 터널에 `-L 3421:localhost:3421` 한 줄 추가).
- 접근 통제 2차: 아래 Bearer 토큰. 같은 PC 의 다른 프로세스가 로컬 포트를 두드리는 것을 막는다.
- 포트 3421 은 기본값이며 양쪽 설정으로 바꿀 수 있어야 한다.

---

## 2. 인증

- 모든 HTTP 요청과 WebSocket 핸드셰이크에 헤더:
  ```
  Authorization: Bearer <token>
  ```
- 토큰은 VM 설정 파일(또는 환경변수)에 두고, 같은 값을 PC 모듈 설정에 입력한다.
- 토큰 불일치/누락: HTTP `401`. 토큰은 **로그에 남기지 않는다**(양쪽 공통).
- `api_id` / `api_hash`(my.telegram.org 발급)는 **VM 에만** 보관한다. PC 로 내려보내지 않는다.
- 텔레그램 로그인 세션(`.session`)은 **VM 에만** 저장하고 파일 권한을 600 으로 제한한다.

---

## 3. 공통 규약

- 모든 본문은 JSON(UTF-8). 응답 `Content-Type: application/json`.
- 성공 응답은 `200`, 본문은 아래 각 엔드포인트의 형태.
- 실패 응답 공통 형태:
  ```json
  { "ok": false, "error": "<code>", "message": "<사람이 읽을 설명>" }
  ```
- 성공 응답은 엔드포인트별 필드를 주며, 가능하면 `"ok": true` 를 함께 준다.
- 시각은 모두 **Unix epoch 초(정수, UTC)**. 표시 변환은 PC 가 한다.
- `chat_id` 는 텔레그램 쪽 정수 ID 를 **문자열**로 표현한다(자리수 큼, JS 정밀도 보호).

### 에러 코드 목록
| code | 의미 | HTTP |
|---|---|---|
| `unauthorized` | 토큰 불일치/누락 | 401 |
| `not_logged_in` | 텔레그램 미로그인 상태에서 데이터 요청 | 409 |
| `login_code_invalid` | 인증 코드 틀림 | 400 |
| `login_password_required` | 2FA 비밀번호 필요 | 409 |
| `login_password_invalid` | 2FA 비밀번호 틀림 | 400 |
| `flood_wait` | 텔레그램 레이트리밋. `retry_after`(초) 포함 | 429 |
| `chat_not_allowed` | 봇 1:1 이 아닌 대상에 접근/전송 시도 | 403 |
| `bad_request` | 파라미터 오류 | 400 |
| `internal` | 서버 내부 오류 | 500 |

---

## 4. 봇 필터링 규칙 (핵심)

- 릴레이가 노출하는 대화는 **상대가 봇(`User.bot == True`)인 1:1 대화뿐**이다.
- 개인(사람) 1:1, 그룹, 슈퍼그룹, 채널은 **목록·조회·전송 어디에도 노출하지 않는다.**
- `/api/history`, `/api/send`, WebSocket 푸시 모두 이 규칙을 서버에서 강제한다.
  규칙 밖 `chat_id` 요청은 `chat_not_allowed`(403).

---

## 5. HTTP 엔드포인트

### GET `/api/status`
로그인/연결 상태.
```json
{ "ok": true, "logged_in": true, "connected": true,
  "me": { "id": "123456789", "username": "myname", "first_name": "..." } }
```
- 미로그인: `logged_in: false`, `me: null`. 이 경우에도 `200`.

### POST `/api/login/start`
```json
// 요청
{ "phone": "+821012345678" }
// 응답
{ "ok": true, "phone_code_hash": "<hash>" }
```
- 텔레그램이 코드(앱/문자)를 보낸다. 서버는 `phone_code_hash` 를 보관하거나 그대로 반환한다.

### POST `/api/login/confirm`
```json
// 요청 (password 는 2FA 사용 시에만)
{ "phone": "+821012345678", "code": "12345", "password": "..." }
// 응답
{ "ok": true, "logged_in": true,
  "me": { "id": "123456789", "username": "myname", "first_name": "..." } }
```
- 2FA 필요: `login_password_required`(409). PC 가 비밀번호를 받아 재호출.
- 성공하면 `.session` 저장. 이후 재시작해도 로그인 유지.

### POST `/api/logout`
```json
{ "ok": true, "logged_in": false }
```
- 세션 파기.

### GET `/api/dialogs`
봇 1:1 대화 목록(최근 활동 순).
```json
{ "ok": true, "dialogs": [
  { "chat_id": "987654321",
    "username": "some_bot",
    "title": "Some Bot",
    "unread": 2,
    "last_message": { "id": 456, "text": "...", "date": 1734400000, "out": false } }
] }
```
- `out`: 내가 보낸 메시지면 `true`.
- `last_message` 가 없으면 `null`.

### GET `/api/history?chat=<chat_id>&limit=<n>&before_id=<id?>`
한 봇 대화의 메시지(과거로 페이지네이션).
```json
{ "ok": true, "chat_id": "987654321", "messages": [
  { "id": 455, "text": "이전 메시지", "date": 1734399000, "out": true },
  { "id": 456, "text": "최근 메시지", "date": 1734400000, "out": false, "buttons": [
      [ { "text": "확인", "data": "ok" } ] ] }
] }
```
- `limit` 기본 30, 최대 100.
- `before_id` 주면 그 id 보다 이전 메시지(더 과거)로 페이지네이션.
- 메시지는 **id 오름차순**(오래된 → 최신)으로 정렬해 준다.
- 텍스트 외 미디어는 1차에서 본문 없이 `"text"` 에 `"[사진]"` 같은 플레이스홀더로 표기(서버 재량, PC 는 그대로 표시).
- 봇 인라인 키보드가 있으면 `buttons`(2차원 배열) 포함. 1차 PC UI 는 표시만 하고 누르기는 2차.

### POST `/api/send`
```json
// 요청
{ "chat_id": "987654321", "text": "보낼 내용" }
// 응답
{ "ok": true, "message": { "id": 457, "text": "보낼 내용", "date": 1734400100, "out": true } }
```
- 대상이 봇 1:1 이 아니면 `chat_not_allowed`(403).

---

## 6. WebSocket 푸시

### 연결
```
ws://127.0.0.1:3421/ws
Authorization: Bearer <token>
```
- 핸드셰이크에 토큰 헤더. 실패 시 거부.
- PC 는 연결되면 푸시를 쓰고, 끊기면 재연결 + 그동안은 `/api/dialogs` 폴링으로 대체한다.

### 서버 → PC 메시지 (JSON 텍스트 프레임)
새 메시지 도착(봇 1:1 만):
```json
{ "type": "message",
  "chat_id": "987654321",
  "message": { "id": 458, "text": "새 메시지", "date": 1734400200, "out": false },
  "unread": 3 }
```
읽음/안읽음 변화 등 상태 갱신(선택):
```json
{ "type": "dialog_update", "chat_id": "987654321", "unread": 0 }
```
연결 확인용 핑(선택): 서버가 주기적으로 `{ "type": "ping" }`, PC 는 WebSocket pong 또는 무시.

### PC → 서버 메시지
- 1차에서는 없음(구독은 연결 자체로 전체 봇 대화). 필요 시 2차에서 추가.

---

## 7. 레이트리밋 / 안정성

- 텔레그램 `FloodWaitError` 발생 시 해당 요청에 `flood_wait`(429) + `retry_after` 초.
- 릴레이는 세션 끊김 시 자동 재연결(Telethon 기본). `/api/status` 로 상태 확인 가능.
- 자동 대량 전송 금지. 사람이 직접 조작하는 용도.

---

## 8. 설정 값 (양쪽이 공유해야 하는 것)

| 항목 | 보관 위치 | 비고 |
|---|---|---|
| `api_id`, `api_hash` | VM 전용 | PC 에 내려보내지 않음 |
| 릴레이 토큰 | VM + PC | 같은 값 |
| 릴레이 URL | PC | 기본 `http://127.0.0.1:3421` |
| WebSocket URL | PC | 기본 `ws://127.0.0.1:3421/ws` |
| 터널 포트 | SSH 배치 | 기본 3421 |
| `.session` | VM 전용 | 파일 권한 600 |

---

## 9. 서버 구현자 체크리스트

- [ ] Telethon 로그인 플로우(코드/2FA) 구현, `.session` 저장(권한 600).
- [ ] `127.0.0.1` 바인딩. Bearer 토큰 검사 미들웨어. 토큰 로그 미출력.
- [ ] 봇 1:1 필터링을 목록/조회/전송/푸시 전부에 강제.
- [ ] 위 HTTP 엔드포인트 6종 + WebSocket `/ws`.
- [ ] `chat_id` 문자열화, 시각 epoch 초(UTC), 에러 코드 표.
- [ ] `FloodWaitError → flood_wait(429, retry_after)`.
- [ ] systemd 로 상시 기동(세션 유지). SSH 배치에 `-L 3421:localhost:3421` 추가 안내.

---

## 10. PC 모듈 쪽 (이 저장소에서 구현)

- `modules/telegram/`(manifest, panel.html, modals.html, telegram.js), `services/telegram_service.py`.
- 위 계약의 클라이언트. 설정(URL/WS/토큰)은 `core.paths.TELEGRAM_CONFIG_PATH`(= `DATA_DIR/telegram_config.json`).
- 푸시 우선 + 폴링 대체(활성 탭에서 15초). 알림 기본 OFF, 탭 배지만.
- UI 에서 `alert/confirm/prompt` 금지, 토큰 로그 미출력.
