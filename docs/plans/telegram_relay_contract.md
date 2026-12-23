# 텔레그램 릴레이 API 계약서 (서버 구현자용)

이 문서는 **VM 에서 구현할 릴레이 서버**와 **UtilTools PC 모듈** 사이의 계약이다.
릴레이 코드는 이 저장소에 두지 않는다. 이 문서가 양쪽이 지켜야 할 유일한 기준이다.

버전: contract v1.2

### 변경 이력
| 버전 | 내용 |
|---|---|
| v1 | 로그인, 봇 1:1 대화 목록·조회·전송, WebSocket 푸시 |
| v1.1 | 미디어 다운로드와 사진 미리보기. `Message.media` 필드, `GET /api/media`, `/api/status` 의 `max_media_bytes`, 에러 코드 `media_not_found`(404)·`media_too_large`(413) 추가 |
| v1.2 | 봇 스레드 모드(Threaded mode, 봇 1:1 대화 안의 토픽). 대화의 `threaded`·`can_create_topics`, `Message.topic_id`, `GET /api/topics`, `POST /api/topics`, `history`/`send` 의 토픽 지정, WebSocket `topic_update` 프레임, 에러 코드 `topic_not_found`(404)·`topic_closed`(409)·`topic_create_forbidden`(403) 추가 |

v1.1, v1.2 는 **필드와 엔드포인트만 추가**한다. 이전 버전의 필드 이름·의미·에러 코드는 바꾸지 않는다.
`text` 의 미디어 플레이스홀더(`[문서]` 등)도 그대로 유지하므로, 이전 클라이언트는 수정 없이 계속 동작한다.
(v1.2 를 모르는 클라이언트는 스레드 대화를 v1 처럼 한 줄로 섞인 대화로 본다.)
파일 보내기(업로드)는 아직 범위 밖이다(후보, `POST /api/send_file`).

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
| `media_not_found` | (v1.1) 메시지가 없거나, 받을 수 있는 미디어가 없음 | 404 |
| `media_too_large` | (v1.1) 미디어 크기가 `max_media_bytes` 초과 | 413 |
| `topic_not_found` | (v1.2) 해당 대화에 그 토픽이 없음(삭제 포함), 또는 스레드 모드가 아닌 대화에 토픽 지정 | 404 |
| `topic_closed` | (v1.2) 닫힌 토픽에 전송 시도 | 409 |
| `topic_create_forbidden` | (v1.2) 봇이 사용자의 새 토픽 생성을 막아 둠(`BOT_FORUM_CREATE_FORBIDDEN`) | 403 |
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
  "me": { "id": "123456789", "username": "myname", "first_name": "..." },
  "max_media_bytes": 52428800 }
```
- 미로그인: `logged_in: false`, `me: null`. 이 경우에도 `200`.
- (v1.1) `max_media_bytes`: `/api/media` 가 내려주는 최대 크기(바이트, 정수). 서버 환경변수
  `RELAY_MAX_MEDIA_BYTES` 값이며 기본 `52428800`(50 MiB). PC 는 이 값을 넘는 파일의 다운로드 버튼을 미리 막는다.
  필드가 없으면(v1 서버) PC 는 50 MiB 로 가정한다.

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
    "last_message": { "id": 456, "text": "...", "date": 1734400000, "out": false },
    "threaded": false,
    "can_create_topics": false }
] }
```
- `out`: 내가 보낸 메시지면 `true`.
- `last_message` 가 없으면 `null`.
- (v1.2) `threaded`: 봇이 스레드 모드(`user.bot_forum_view`)면 `true`. 이 대화의 메시지는 토픽으로 나뉜다(`GET /api/topics`).
- (v1.2) `can_create_topics`: 사용자가 새 토픽을 만들 수 있으면(`user.bot_forum_can_manage_topics`) `true`. `threaded` 가 `false` 면 항상 `false`.
- (v1.2) `unread` 는 스레드 대화에서도 대화 전체(모든 토픽 합계)다. 토픽별 값은 `GET /api/topics` 가 준다.
- (v1.2) 서버의 Telethon/TL 레이어가 봇 스레드 모드를 지원하지 않으면 `threaded: false` 로 보내 v1.1 처럼 동작하게 한다(오류로 만들지 않는다).

### GET `/api/history?chat=<chat_id>&limit=<n>&before_id=<id?>&topic=<topic_id?>`
한 봇 대화의 메시지(과거로 페이지네이션).
```json
{ "ok": true, "chat_id": "987654321", "topic_id": null, "messages": [
  { "id": 455, "text": "이전 메시지", "date": 1734399000, "out": true },
  { "id": 456, "text": "최근 메시지", "date": 1734400000, "out": false, "buttons": [
      [ { "text": "확인", "data": "ok" } ] ] }
] }
```
- `limit` 기본 30, 최대 100.
- `before_id` 주면 그 id 보다 이전 메시지(더 과거)로 페이지네이션.
- 메시지는 **id 오름차순**(오래된 → 최신)으로 정렬해 준다.
- (v1.2) `topic` 을 주면 그 토픽의 메시지만 준다(`before_id` 페이지네이션도 그 토픽 안에서). 응답의 `topic_id` 는 요청한 값이고, 주지 않았으면 `null`.
  - 스레드 대화에서 `topic` 을 빼면 v1 처럼 모든 토픽의 메시지를 섞어 준다(이전 클라이언트 호환).
  - 스레드 모드가 아닌 대화에 `topic` 을 주거나 없는 토픽이면 `404 topic_not_found`.
  - "General" 토픽은 `GET /api/topics` 가 준 `topic_id` 로 지정한다.
- 텍스트 외 미디어는 `"text"` 에 `"[사진]"` 같은 플레이스홀더로 표기한다(캡션이 있으면 `"[사진] 캡션"`). v1.1 에서도 유지.
- (v1.1) 미디어가 있는 메시지에는 `media` 객체가 추가된다. 형식은 아래 "Message 객체" 참고.
- 봇 인라인 키보드가 있으면 `buttons`(2차원 배열) 포함. 1차 PC UI 는 표시만 하고 누르기는 2차.

### POST `/api/send`
```json
// 요청 (topic_id 는 v1.2, 선택)
{ "chat_id": "987654321", "text": "보낼 내용", "topic_id": 120 }
// 응답
{ "ok": true, "message": { "id": 457, "text": "보낼 내용", "date": 1734400100, "out": true, "topic_id": 120 } }
```
- 대상이 봇 1:1 이 아니면 `chat_not_allowed`(403).
- (v1.2) `topic_id` 를 주면 그 토픽으로 보낸다(MTProto `reply_to` 의 `top_msg_id`). 빼면 v1 처럼 보내며, 스레드 대화에서는 "General" 토픽으로 간다.
  - 없는 토픽이거나 스레드 모드가 아닌 대화에 `topic_id`: `404 topic_not_found`. 닫힌 토픽: `409 topic_closed`.
  - 새 토픽을 만들면서 보내는 것은 `POST /api/topics` 로 한다.

### Message 객체 (v1.2 기준)
`/api/history` 의 `messages[]`, `/api/dialogs` 의 `last_message`, `/api/send` 의 `message`, WebSocket `message` 프레임의 `message` 가
모두 이 형태다. `buttons` 와 `media` 는 해당 내용이 있을 때만 키가 들어간다(없으면 키 생략).
```json
{ "id": 456, "text": "[문서] 이번 주 보고서", "date": 1734400000, "out": false,
  "media": { "type": "document", "downloadable": true,
             "file_name": "보고서_2024.pdf", "mime": "application/pdf", "size": 120345,
             "caption": "이번 주 보고서" } }
```

`media` 필드:
| 필드 | 타입 | 설명 |
|---|---|---|
| `type` | str | `photo`, `video`, `sticker`, `voice`, `audio`, `document`, `location`, `contact`, `other` 중 하나 |
| `downloadable` | bool | `/api/media` 로 받을 수 있으면 `true`. `location`, `contact` 는 항상 `false` |
| `file_name` | str \| null | 원본 파일 이름. 없으면 `null`(사진은 보통 `null`) |
| `mime` | str \| null | MIME 형식. 사진은 `image/jpeg`. 모르면 `null` |
| `size` | int \| null | 바이트 크기. 모르면 `null` |
| `width`, `height` | int \| null | `photo`, `video` 에만(선택). 미리보기 자리 잡기용 |
| `caption` | str \| null | 캡션. 없으면 `null` |

(v1.2) Message 최상위 필드 `topic_id`:
| 필드 | 타입 | 설명 |
|---|---|---|
| `topic_id` | int \| null | 스레드 대화에서 메시지가 속한 토픽 ID. "General" 토픽 메시지는 General 의 `topic_id`. 스레드 모드가 아닌 대화는 `null` 이거나 키를 생략한다 |

- `topic_id` 는 `history`, `dialogs.last_message`, `send` 응답, WebSocket `message` 프레임 모두에 같은 규칙으로 넣는다.
  PC 는 이 값으로 푸시 메시지를 어느 토픽에 붙일지 정한다.

`type` 과 `text` 플레이스홀더의 대응(v1 과 같음):
| `type` | 플레이스홀더 |
|---|---|
| `photo` | `[사진]` |
| `video` | `[동영상]` |
| `sticker` | `[스티커]` |
| `voice` | `[음성]` |
| `audio` | `[오디오]` |
| `document` | `[문서]` |
| `location` | `[위치]` |
| `contact` | `[연락처]` |
| `other` | `[미디어]` |

- 크기가 `max_media_bytes` 를 넘어도 `media` 는 그대로 설명한다(`downloadable: true`). 받기 요청 시 `media_too_large`(413).

### GET `/api/media?chat=<chat_id>&msg=<message_id>` (v1.1)
한 메시지의 미디어 원본을 내려준다. 문서 다운로드와 사진 미리보기 모두 이 엔드포인트 하나로 처리한다.
PC 는 사용자가 누를 때만 호출한다(자동 로딩 없음).

**인증과 필터 (다른 엔드포인트와 동일)**
- `Authorization: Bearer <token>` 필수. 없거나 틀리면 `401 unauthorized`.
- 봇 1:1 대화가 아닌 `chat` 이면 `403 chat_not_allowed`. 메시지 존재 여부를 알려 주지 않도록 404 보다 먼저 검사한다.

**실패 응답** (본문 스트리밍을 시작하기 **전에** 공통 JSON 에러 형태, `Content-Type: application/json`)
| 상황 | 응답 |
|---|---|
| `chat` 또는 `msg` 누락, `msg` 가 정수가 아님 | `400 bad_request` |
| 미로그인 | `409 not_logged_in` |
| 봇 1:1 이 아닌 대화 | `403 chat_not_allowed` |
| 메시지가 없음, 미디어가 없음, `downloadable: false` | `404 media_not_found` |
| 크기가 `max_media_bytes` 초과 | `413 media_too_large` |
| 텔레그램 레이트리밋 | `429 flood_wait` + `retry_after` |

**성공 응답**: `200`, 본문은 파일 원본 바이트(스트리밍). 헤더:
- `Content-Type`: `media.mime`. 모르면 `application/octet-stream`.
- `Content-Length`: 크기를 알면 **반드시** 넣는다.
- `Content-Disposition`: `attachment; filename="<ASCII 대체 이름>"; filename*=UTF-8''<퍼센트 인코딩 이름>` (RFC 6266 / RFC 5987)
  ```
  Content-Disposition: attachment; filename="____2024.pdf"; filename*=UTF-8''%EB%B3%B4%EA%B3%A0%EC%84%9C_2024.pdf
  ```
- `Cache-Control: no-store` (개인 데이터이므로 WebView/중간 캐시에 남기지 않는다).

**파일 이름 규칙**
1. `media.file_name` 이 있으면 그것을 쓴다. 없으면 `<type>_<chat_id>_<msg_id>.<확장자>` 로 만든다
   (예: `photo_987654321_456.jpg`). 확장자는 MIME 에서 정하고 모르면 `bin`.
2. 두 이름 모두 경로 구분자(`/`, `\`), 제어 문자(CR, LF 포함), 큰따옴표를 `_` 로 바꾼다.
3. `filename` (ASCII 대체 이름): 2번 결과에서 ASCII 가 아닌 문자를 `_` 로 바꾼다.
4. `filename*`: 2번 결과를 UTF-8 로 인코딩하고, RFC 5987 `attr-char`(영문자, 숫자, `` !#$&+-.^_`|~ ``)를 뺀 모든 바이트를 `%XX`(대문자 16진수)로 퍼센트 인코딩한다.
- PC 는 저장 대화상자를 요청 **전에** 띄우므로, 기본 이름으로 `media.file_name` 을 쓰고 없으면 1번 규칙과 같은
  `<type>_<chat_id>_<msg_id>.<확장자>` 를 쓴다. `Content-Disposition` 은 브라우저 등 다른 클라이언트와 진단용이다.
  저장 전에 PC 도 경로 구분자와 Windows 예약 문자(`<>:"/\|?*`)·예약 이름(`CON` 등)을 다시 정리한다(서버를 믿지 않는다).

**크기 상한**
- 크기를 알면 스트리밍 전에 검사해 `413 media_too_large` 로 거절한다.
- 크기를 모르면 스트리밍하면서 누적 바이트를 세고, 한도를 넘는 순간 연결을 끊는다(이미 `200` 을 보냈으므로 JSON 에러를 보낼 수 없다).
- PC 는 `Content-Length` 가 있으면 받은 바이트 수와 비교하고, 연결이 중간에 끊기거나 수가 다르면 실패로 처리해 받던 파일을 지운다.

**기타**
- 이어받기(Range)는 v1.1 에서 지원하지 않는다. `Range` 헤더는 무시하고 항상 전체를 `200` 으로 보낸다.
- 서버는 동시 다운로드 수를 제한해도 된다(권장 2개, 초과분은 대기). 이를 위한 새 에러 코드는 두지 않는다.
- PC 의 읽기 타임아웃은 청크 사이 60초를 기준으로 한다. 서버는 청크 사이 간격이 이보다 길어지지 않게 한다.
- 메모리/디스크: 서버는 `iter_download` 로 받은 청크를 그대로 흘려보내고, 임시 파일을 만들지 않는다.

### GET `/api/topics?chat=<chat_id>&limit=<n>&offset_date=<int?>&offset_id=<int?>&offset_topic=<int?>` (v1.2)
스레드 모드 봇 대화의 토픽 목록(최근 활동 순). MTProto `messages.getForumTopics`(peer = 봇 사용자, Layer 225 이상)를 쓴다.
```json
{ "ok": true, "chat_id": "987654321", "topics": [
  { "topic_id": 120, "title": "금수회의록 번역", "general": false,
    "closed": false, "pinned": true, "unread": 2,
    "icon_emoji": null, "icon_color": 7322096,
    "last_message": { "id": 461, "text": "...", "date": 1734400300, "out": false, "topic_id": 120 } },
  { "topic_id": 1, "title": "General", "general": true,
    "closed": false, "pinned": false, "unread": 0,
    "icon_emoji": null, "icon_color": 0, "last_message": null }
], "next_offset": { "offset_date": 1734300000, "offset_id": 401, "offset_topic": 98 } }
```
- `limit` 기본 50, 최대 100. 서버가 더 적게 줄 수 있다.
- `next_offset` 은 다음 페이지를 받을 때 그대로 넘기는 값이다. 더 없으면 `null`.
- 정렬: 고정(`pinned`) 토픽 먼저, 그다음 마지막 메시지 시각 내림차순.
- `general`: "General" 토픽이면 `true`. General 의 `topic_id` 는 서버가 텔레그램에서 받은 값을 그대로 준다(PC 는 1 이라고 가정하지 않는다).
  - **General 은 목록에 없을 수 있다.** 텔레그램이 General 을 삭제 상태(`ForumTopicDeleted(id=1)`)로 돌려주는 봇이 있다(실측, 서버 커밋 1b1bc20 확인). 서버는 그대로 빼고 보내며, PC 는 General 이 있다고 가정하지 않는다.
- `title`: 제목이 없는 토픽(`title_missing`)은 첫 메시지 일부 또는 `"새 스레드"` 로 채운다(서버 재량, 빈 문자열 금지).
- `icon_emoji`: 기본 아이콘 세트의 이모지 문자로 바꿀 수 있으면 그 문자, 아니면 `null`. 커스텀 이모지 이미지는 v1.2 범위 밖이다.
- `icon_color`: 정수 RGB(`0xRRGGBB`). 없으면 `0`.
- 삭제된 토픽(`forumTopicDeleted`)은 목록에서 뺀다. 숨김(`hidden`) General 토픽도 뺀다.
- 실패: 미로그인 `409 not_logged_in`, 봇 1:1 아님 `403 chat_not_allowed`, 스레드 모드가 아닌 대화 `404 topic_not_found`.

### POST `/api/topics` (v1.2)
새 토픽을 만들고, 첫 메시지를 그 토픽으로 보낸다. 봇의 `can_create_topics` 가 `true` 일 때 PC 가 쓴다.
```json
// 요청 (title 은 선택. 비우면 텔레그램이 제목 없는 토픽으로 만든다)
{ "chat_id": "987654321", "text": "첫 메시지", "title": "새 작업" }
// 응답
{ "ok": true,
  "topic": { "topic_id": 133, "title": "새 작업", "general": false, "closed": false, "pinned": false,
             "unread": 0, "icon_emoji": null, "icon_color": 0, "last_message": null },
  "message": { "id": 470, "text": "첫 메시지", "date": 1734400500, "out": true, "topic_id": 133 } }
```
- 서버는 `messages.createForumTopic` 후 그 토픽으로 `text` 를 보낸다. `title` 이 비면 첫 메시지 앞 40자(없으면 `"새 스레드"`)를 임시 제목으로 채우고 `title_missing=true` 를 함께 보낸다(빈 제목은 텔레그램이 `TOPIC_TITLE_EMPTY` 로 거부, 서버 커밋 1b1bc20 에서 수정). `title` 이 128자를 넘으면 `400 bad_request`.
- `text` 가 비거나 공백뿐이면 `400 bad_request`(토픽을 만들지 않는다).
- 봇이 사용자 토픽 생성을 막았으면 `403 topic_create_forbidden`. 스레드 모드가 아니면 `404 topic_not_found`.
- 토픽은 만들어졌는데 메시지 전송이 실패하면 `ok: false` 와 함께 `"topic"` 을 그대로 넣어 준다(PC 가 빈 토픽을 보여 줄 수 있게).
- 토픽 이름 바꾸기·닫기·삭제는 v1.2 범위 밖이다.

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
- (v1.1) `message` 는 위 "Message 객체" 형태이며, 미디어가 있으면 `media` 가 포함된다. 미디어 본문은 푸시하지 않는다(필요하면 PC 가 `/api/media` 로 받는다).
- (v1.2) 스레드 대화의 `message` 에는 `topic_id` 가 들어간다. 프레임 최상위에도 같은 값을 `"topic_id"` 로 넣고, 그 토픽의 안 읽은 수를 `"topic_unread"` 로 넣는다(스레드가 아니면 둘 다 `null`). `unread` 는 대화 전체 합계로 유지한다.

(v1.2) 토픽 변화(생성, 제목/아이콘 변경, 닫힘/열림, 고정 변경, 삭제, 토픽 읽음 수 변화):
```json
{ "type": "topic_update", "chat_id": "987654321",
  "topic": { "topic_id": 133, "title": "새 작업", "general": false, "closed": false, "pinned": false,
             "unread": 0, "icon_emoji": null, "icon_color": 0, "last_message": null },
  "deleted": false }
```
- 삭제면 `"deleted": true` 이고 `topic` 에는 `topic_id` 만 있어도 된다.
- 이 프레임은 알림용이다. 놓쳐도 PC 는 `GET /api/topics` 로 다시 맞출 수 있다.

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
| `RELAY_MAX_MEDIA_BYTES` | VM 환경변수 | (v1.1) `/api/media` 최대 크기, 기본 `52428800`(50 MiB). PC 는 `/api/status` 의 `max_media_bytes` 로 읽는다 |

---

## 9. 서버 구현자 체크리스트

- [ ] Telethon 로그인 플로우(코드/2FA) 구현, `.session` 저장(권한 600).
- [ ] `127.0.0.1` 바인딩. Bearer 토큰 검사 미들웨어. 토큰 로그 미출력.
- [ ] 봇 1:1 필터링을 목록/조회/전송/푸시 전부에 강제.
- [ ] 위 HTTP 엔드포인트 7종 + WebSocket `/ws`.
- [ ] `chat_id` 문자열화, 시각 epoch 초(UTC), 에러 코드 표.
- [ ] `FloodWaitError → flood_wait(429, retry_after)`.
- [ ] systemd 로 상시 기동(세션 유지). SSH 배치에 `-L 3421:localhost:3421` 추가 안내.

### v1.1 추가 항목
- [ ] 미디어가 있는 모든 Message(`history`, `dialogs.last_message`, `send`, WS `message`)에 `media` 객체 추가. `text` 플레이스홀더는 유지.
- [ ] `GET /api/media`: Bearer 인증, 봇 1:1 필터(403)를 404 보다 먼저, `400`/`404 media_not_found`/`409`/`413 media_too_large`/`429` 를 스트리밍 전 JSON 으로.
- [ ] `iter_download` + `StreamingResponse` 로 스트리밍. 임시 파일 없음.
- [ ] 헤더: `Content-Type`, `Content-Length`(알면 필수), `Content-Disposition`(ASCII `filename` + `filename*=UTF-8''...`), `Cache-Control: no-store`.
- [ ] 파일 이름 규칙(경로 구분자·제어 문자·따옴표 치환, 없으면 `<type>_<chat>_<msg>.<ext>`).
- [ ] `RELAY_MAX_MEDIA_BYTES`(기본 50 MiB), 크기를 모르면 스트리밍 중 초과 시 연결 끊기.
- [ ] `/api/status` 에 `max_media_bytes` 추가.
- [ ] 테스트: 한글 파일명 문서, 파일명 없는 사진, 한도 초과(413), 위치/연락처(404), 다른 종류 대화 ID(403), 토큰 없음(401).

### v1.2 추가 항목 (봇 스레드 모드)
- [ ] 레이어 확인: 봇 포럼(`user.bot_forum_view`, 사용자 쪽 `messages.getForumTopics`)은 TL Layer 225 이상이 필요하다. 사용 중인 Telethon 이 이 레이어를 모르면 최신 TL 스키마로 갱신하거나, 지원 전까지 `threaded: false` 로 보낸다(계약 위반이 아니다).
- [ ] `dialogs` 에 `threaded`, `can_create_topics`. 모든 Message 에 `topic_id`(스레드 대화).
- [ ] `GET /api/topics`(정렬·페이지네이션·General·삭제/숨김 제외), `POST /api/topics`(생성 + 첫 메시지).
- [ ] `history` 의 `topic`, `send` 의 `topic_id`. 에러 `topic_not_found`(404)·`topic_closed`(409)·`topic_create_forbidden`(403).
- [ ] WebSocket `message` 프레임의 `topic_id`·`topic_unread`, 새 `topic_update` 프레임.
- [ ] 봇 1:1 필터(403)를 토픽 엔드포인트에도 404 보다 먼저 적용.
- [ ] 테스트: 스레드 봇의 토픽 목록과 General, 토픽별 history/send, 닫힌 토픽 전송(409), 없는 토픽(404), 생성 금지 봇(403), 스레드가 아닌 봇에 topic 지정(404), topic 생략 시 v1 동작.

---

## 10. PC 모듈 쪽 (이 저장소에서 구현)

- `modules/telegram/`(manifest, panel.html, modals.html, telegram.js), `services/telegram_service.py`.
- 위 계약의 클라이언트. 설정(URL/WS/토큰)은 `core.paths.TELEGRAM_CONFIG_PATH`(= `DATA_DIR/telegram_config.json`).
- 푸시 우선 + 폴링 대체(활성 탭에서 15초). 알림 기본 OFF, 탭 배지만.
- UI 에서 `alert/confirm/prompt` 금지, 토큰 로그 미출력.

### v1.1 (미디어)
- `media` 가 있는 메시지는 플레이스홀더 대신 종류·파일 이름·크기를 보여 주는 카드로 그린다. 캡션은 `media.caption` 을 쓴다.
- 사진: "미리보기" 를 누르면 `/api/media` 로 받아 대화 안에 표시한다. 자동 로딩하지 않는다.
- 문서 등: "저장" 을 누르면 저장 대화상자(기존 WinForms 대화상자)를 띄우고, 고른 경로에 스트리밍으로 쓴다. 실패하면 받던 파일을 지운다.
- `size` 가 `max_media_bytes` 를 넘으면 버튼을 막고 이유를 표시한다. `downloadable: false` 면 버튼이 없다.

### v1.2 (스레드 모드)
- `threaded: true` 인 봇을 열면 메시지 대신 토픽 목록을 먼저 보여 준다(고정 토픽 위, 토픽별 안 읽은 수).
- 토픽을 열면 그 토픽의 `history` 를 보여 주고, 보내기는 그 `topic_id` 로 보낸다. 닫힌 토픽은 입력창을 막는다.
- `can_create_topics: true` 면 "새 스레드" 로 제목(선택)과 첫 메시지를 받아 `POST /api/topics` 로 만든다. `false` 면 General 에 보내는 것만 허용한다.
  - PC 는 제목을 비우면 첫 메시지 첫 줄 앞 40자로 채워 **항상 `title` 을 보낸다**(제목 없는 생성 경로는 실사용에서 실패해 쓰지 않는다).
- 푸시 메시지는 `topic_id` 로 해당 토픽에 붙이고, 열려 있지 않은 토픽이면 토픽 목록의 안 읽은 수만 올린다.
- 대화 목록의 안 읽은 수는 대화 전체 합계(`unread`)를 그대로 쓴다.
- 서버가 v1.1 이면(`threaded` 필드 없음) 지금처럼 한 줄 대화로 보여 준다.
- 받은 파일은 실행하지 않는다. 저장 위치를 탐색기에서 여는 것까지만 한다.
