"""
services/telegram_service.py - 텔레그램 릴레이 클라이언트 서비스

VM 에서 돌아가는 텔레그램 릴레이 서버(contract v1)에 SSH -L 터널 경유로 접속한다.
PC 는 텔레그램 서버에 직접 연결하지 않고, 오직 http://127.0.0.1:<port> 로 릴레이에 요청한다.

- 설정(릴레이 URL / WebSocket URL / 토큰)은 core.paths.TELEGRAM_CONFIG_PATH(= DATA_DIR/telegram_config.json)에 평문 JSON 으로 둔다.
- 모든 HTTP 요청과 WebSocket 핸드셰이크에 Authorization: Bearer <token> 헤더를 붙인다.
- 토큰은 로그에 절대 남기지 않는다.
- 노출 대상은 릴레이가 1:1 봇 대화로 제한한다. 클라이언트는 받은 그대로 전달한다.
- 실시간 수신은 WebSocket 푸시를 우선 쓰고, 끊기면 프론트가 활성 탭에서 15초 폴링으로 대체한다.
  WebSocket 으로 들어온 프레임은 rpc.emit 으로 프론트에 전달한다.
- (contract v1.1) 미디어는 누를 때만 GET /api/media 로 받는다.
  사진 미리보기는 이미지 형식만 data URL 로 돌려주고, 저장은 저장 대화상자로 고른 경로에 백그라운드로 스트리밍한다
  (진행/완료는 rpc.emit). 받은 파일은 실행하지 않으며, 이 세션에서 저장한 파일만 탐색기에서 위치를 열 수 있다.
- (contract v1.2) 스레드 모드 봇은 토픽 단위로 history/send 하고, 토픽 목록·생성은 /api/topics 로 한다.
  WebSocket 의 topic_update 프레임은 on_telegram_topic_update 로 프론트에 전달한다.
"""
import base64
import itertools
import json
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from core import rpc
from core.paths import TELEGRAM_CONFIG_PATH
import core.logger as logger

try:
    import websocket  # websocket-client
except Exception:  # noqa: BLE001
    websocket = None


_DEFAULT_HTTP_URL = "http://127.0.0.1:3421"
_DEFAULT_WS_URL = "ws://127.0.0.1:3421/ws"

# 프론트로 보내는 푸시 이벤트 이름 (manifest 의 frontend.events 와 일치해야 한다)
EVENT_MESSAGE = "on_telegram_message"
EVENT_DIALOG_UPDATE = "on_telegram_dialog_update"
EVENT_WS_STATE = "on_telegram_ws_state"
EVENT_MEDIA_PROGRESS = "on_telegram_media_progress"
EVENT_MEDIA_DONE = "on_telegram_media_done"
EVENT_TOPIC_UPDATE = "on_telegram_topic_update"

# 미디어
MEDIA_READ_TIMEOUT = 60                 # 청크 사이 최대 대기(초). 계약 v1.1
PREVIEW_MAX_BYTES = 10 * 1024 * 1024    # 미리보기(data URL)로 넘길 최대 크기
PREVIEW_MIME = {"image/jpeg", "image/png", "image/gif", "image/webp", "image/bmp"}
_CHUNK = 64 * 1024


# ---------------------------------------------------------------------------
# 설정
# ---------------------------------------------------------------------------
def _default_config():
    return {"relay_url": _DEFAULT_HTTP_URL, "ws_url": _DEFAULT_WS_URL, "token": ""}


def load_telegram_config():
    conf = _default_config()
    try:
        with open(TELEGRAM_CONFIG_PATH, "r", encoding="utf-8") as f:
            saved = json.load(f)
        if isinstance(saved, dict):
            for key in ("relay_url", "ws_url", "token"):
                if isinstance(saved.get(key), str):
                    conf[key] = saved[key]
    except FileNotFoundError:
        pass
    except Exception as exc:  # noqa: BLE001
        logger.log_event("warn", "Telegram", f"설정을 읽지 못했습니다: {exc}")
    return conf


def _save_telegram_config(conf):
    os.makedirs(os.path.dirname(TELEGRAM_CONFIG_PATH), exist_ok=True)
    tmp_path = f"{TELEGRAM_CONFIG_PATH}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(conf, f, indent=2, ensure_ascii=False)
    os.replace(tmp_path, TELEGRAM_CONFIG_PATH)


def _normalize_url(raw, default):
    url = str(raw or "").strip()
    if not url:
        return default
    return url.rstrip("/")


def _public_config(conf=None):
    """토큰을 뺀, 프론트에 넘겨도 되는 설정(토큰 설정 여부만 알림)."""
    conf = conf or load_telegram_config()
    return {
        "relay_url": conf.get("relay_url", _DEFAULT_HTTP_URL),
        "ws_url": conf.get("ws_url", _DEFAULT_WS_URL),
        "token_set": bool(str(conf.get("token") or "").strip()),
    }


# ---------------------------------------------------------------------------
# HTTP 호출
# ---------------------------------------------------------------------------
def _request(method, path, body=None, params=None, timeout=15.0):
    """릴레이에 JSON 요청. (data, error_dict) 를 돌려준다. error_dict 는 {error, message, retry_after?, http}."""
    conf = load_telegram_config()
    base = _normalize_url(conf.get("relay_url"), _DEFAULT_HTTP_URL)
    token = str(conf.get("token") or "").strip()

    clean_path = path if path.startswith("/") else f"/{path}"
    url = f"{base}{clean_path}"
    if params:
        qs = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        if qs:
            url = f"{url}?{qs}"

    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    payload = None
    if body is not None:
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=payload, headers=headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace").strip()
            return (json.loads(raw) if raw else {}), None
    except urllib.error.HTTPError as exc:
        return None, _parse_error(exc)
    except urllib.error.URLError as exc:
        return None, {"error": "connect_failed",
                      "message": f"릴레이에 연결하지 못했습니다. 터널과 릴레이 상태를 확인해 주세요. ({exc.reason})"}
    except Exception as exc:  # noqa: BLE001
        return None, {"error": "internal", "message": str(exc)}


def _parse_error(http_error):
    detail = {}
    try:
        detail = json.loads(http_error.read().decode("utf-8", errors="replace"))
    except Exception:  # noqa: BLE001
        detail = {}
    if not isinstance(detail, dict):
        detail = {}
    out = {
        "error": detail.get("error") or f"http_{http_error.code}",
        "message": detail.get("message") or f"HTTP {http_error.code}",
        "http": http_error.code,
    }
    for key in _ERROR_EXTRA_KEYS:
        if key in detail:
            out[key] = detail[key]
    return out


# 실패 응답에서 그대로 넘기는 추가 필드: flood_wait 의 retry_after, POST /api/topics 부분 실패의 topic(v1.2)
_ERROR_EXTRA_KEYS = ("retry_after", "topic")


def _fail(err):
    """에러 dict 을 프론트 공통 실패 응답으로."""
    out = {"ok": False, "error": err.get("error", "internal"), "message": err.get("message", "")}
    for key in _ERROR_EXTRA_KEYS:
        if key in err:
            out[key] = err[key]
    return out


# ---------------------------------------------------------------------------
# RPC: 설정
# ---------------------------------------------------------------------------
@rpc.expose
def telegram_get_config():
    return {"ok": True, "config": _public_config()}


@rpc.expose
def telegram_save_config(relay_url, ws_url, token):
    conf = load_telegram_config()
    conf["relay_url"] = _normalize_url(relay_url, _DEFAULT_HTTP_URL)
    conf["ws_url"] = _normalize_url(ws_url, _DEFAULT_WS_URL)
    # 토큰: 빈 문자열이 오면 지운 것으로 본다. None 이면 기존 값 유지.
    if token is not None:
        conf["token"] = str(token).strip()
    try:
        _save_telegram_config(conf)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": "save_failed", "message": str(exc)}
    logger.log_event("info", "Telegram", "릴레이 설정을 저장했습니다.")
    _restart_ws()
    return {"ok": True, "config": _public_config(conf)}


# ---------------------------------------------------------------------------
# RPC: 로그인
# ---------------------------------------------------------------------------
@rpc.expose
def telegram_status():
    data, err = _request("GET", "/api/status")
    if err:
        return _fail(err)
    return data


@rpc.expose
def telegram_login_start(phone):
    data, err = _request("POST", "/api/login/start", body={"phone": str(phone or "").strip()})
    if err:
        return _fail(err)
    return data


@rpc.expose
def telegram_login_confirm(phone, code=None, password=None):
    body = {"phone": str(phone or "").strip()}
    if code is not None and str(code).strip():
        body["code"] = str(code).strip()
    if password is not None and str(password) != "":
        body["password"] = str(password)
    data, err = _request("POST", "/api/login/confirm", body=body)
    if err:
        return _fail(err)
    _restart_ws()
    return data


@rpc.expose
def telegram_logout():
    data, err = _request("POST", "/api/logout")
    if err:
        return _fail(err)
    return data


# ---------------------------------------------------------------------------
# RPC: 대화 / 메시지
# ---------------------------------------------------------------------------
@rpc.expose
def telegram_dialogs():
    data, err = _request("GET", "/api/dialogs")
    if err:
        return _fail(err)
    return data


def _topic_id(value):
    """토픽 ID 를 정수로. None/빈 값이면 None(토픽 지정 없음 = v1 동작)."""
    if value is None or str(value).strip() == "":
        return None
    return int(value)


@rpc.expose
def telegram_history(chat_id, limit=30, before_id=None, topic_id=None):
    params = {"chat": str(chat_id or "").strip(), "limit": int(limit) if limit else 30}
    if before_id is not None:
        params["before_id"] = int(before_id)
    topic = _topic_id(topic_id)
    if topic is not None:
        params["topic"] = topic
    data, err = _request("GET", "/api/history", params=params)
    if err:
        return _fail(err)
    return data


@rpc.expose
def telegram_send(chat_id, text, topic_id=None):
    body = {"chat_id": str(chat_id or "").strip(), "text": str(text if text is not None else "")}
    topic = _topic_id(topic_id)
    if topic is not None:
        body["topic_id"] = topic
    data, err = _request("POST", "/api/send", body=body)
    if err:
        return _fail(err)
    return data


# ---------------------------------------------------------------------------
# 스레드 모드 토픽 (contract v1.2)
# ---------------------------------------------------------------------------
@rpc.expose
def telegram_topics(chat_id, limit=50, offset=None):
    """스레드 모드 봇의 토픽 목록. offset 은 이전 응답의 next_offset 을 그대로 넘긴다."""
    params = {"chat": str(chat_id or "").strip(), "limit": int(limit) if limit else 50}
    if isinstance(offset, dict):
        for key in ("offset_date", "offset_id", "offset_topic"):
            if offset.get(key) is not None:
                params[key] = int(offset[key])
    data, err = _request("GET", "/api/topics", params=params)
    if err:
        return _fail(err)
    return data


@rpc.expose
def telegram_create_topic(chat_id, text, title=""):
    """새 토픽을 만들고 첫 메시지를 보낸다. 부분 실패(토픽만 생성)면 ok:false 와 topic 이 함께 온다."""
    body = {"chat_id": str(chat_id or "").strip(), "text": str(text if text is not None else "")}
    clean_title = str(title or "").strip()
    if clean_title:
        body["title"] = clean_title
    data, err = _request("POST", "/api/topics", body=body)
    if err:
        return _fail(err)
    return data


# ---------------------------------------------------------------------------
# 미디어 (contract v1.1)
# ---------------------------------------------------------------------------
_WIN_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)}
_BAD_NAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_download_ids = itertools.count(1)
_saved_paths = set()          # 이 세션에서 저장을 마친 파일(탐색기 열기 허용 목록)
_saved_lock = threading.Lock()
_dl_stop = threading.Event()


def safe_filename(name, fallback="telegram_file"):
    """Windows 에 저장할 수 있는 파일 이름으로 정리한다(서버가 보낸 이름도 믿지 않는다)."""
    name = os.path.basename(str(name or "").replace("\\", "/"))
    name = _BAD_NAME_CHARS.sub("_", name).strip().rstrip(". ")
    if not name:
        name = fallback
    stem, ext = os.path.splitext(name)
    if stem.upper() in _WIN_RESERVED:
        name = f"_{stem}{ext}"
    if len(name) > 180:
        stem, ext = os.path.splitext(name)
        name = stem[: 180 - len(ext)] + ext
    return name


def _open_media(chat_id, msg_id):
    """GET /api/media 응답을 연다. (응답 객체, None) 또는 (None, 에러 dict). 호출자가 응답을 닫는다."""
    conf = load_telegram_config()
    base = _normalize_url(conf.get("relay_url"), _DEFAULT_HTTP_URL)
    token = str(conf.get("token") or "").strip()
    qs = urllib.parse.urlencode({"chat": str(chat_id or "").strip(), "msg": str(msg_id or "").strip()})
    headers = {"Accept": "*/*"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(f"{base}/api/media?{qs}", headers=headers, method="GET")
    try:
        return urllib.request.urlopen(req, timeout=MEDIA_READ_TIMEOUT), None
    except urllib.error.HTTPError as exc:
        return None, _parse_error(exc)
    except urllib.error.URLError as exc:
        return None, {"error": "connect_failed",
                      "message": f"릴레이에 연결하지 못했습니다. 터널과 릴레이 상태를 확인해 주세요. ({exc.reason})"}
    except Exception as exc:  # noqa: BLE001
        return None, {"error": "internal", "message": str(exc)}


def _content_length(resp):
    try:
        value = resp.headers.get("Content-Length")
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


@rpc.expose
def telegram_media_preview(chat_id, msg_id):
    """사진 미리보기: 이미지 형식만 data URL 로 돌려준다."""
    resp, err = _open_media(chat_id, msg_id)
    if err:
        return _fail(err)
    try:
        mime = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if mime not in PREVIEW_MIME:
            return {"ok": False, "error": "not_previewable", "message": "미리보기를 지원하지 않는 형식입니다. 저장해서 확인해 주세요."}
        expected = _content_length(resp)
        if expected is not None and expected > PREVIEW_MAX_BYTES:
            return {"ok": False, "error": "preview_too_large", "message": "미리보기로 열기에는 큰 파일입니다. 저장해서 확인해 주세요."}
        data = resp.read(PREVIEW_MAX_BYTES + 1)
        if len(data) > PREVIEW_MAX_BYTES:
            return {"ok": False, "error": "preview_too_large", "message": "미리보기로 열기에는 큰 파일입니다. 저장해서 확인해 주세요."}
        if expected is not None and len(data) != expected:
            return {"ok": False, "error": "incomplete", "message": "전송이 중간에 끊겼습니다. 다시 시도해 주세요."}
        return {"ok": True, "mime": mime, "size": len(data),
                "data_url": f"data:{mime};base64," + base64.b64encode(data).decode("ascii")}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": "incomplete", "message": f"미리보기를 받지 못했습니다: {exc}"}
    finally:
        resp.close()


def _emit(name, payload):
    try:
        rpc.emit(name, payload)
    except Exception:  # noqa: BLE001
        pass


def _remove_quietly(path):
    try:
        if os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


def _download_worker(download_id, chat_id, msg_id, target):
    part = target + ".part"
    done = {"download_id": download_id, "chat_id": str(chat_id), "msg_id": str(msg_id)}
    resp, err = _open_media(chat_id, msg_id)
    if err:
        payload = dict(done)
        payload.update(_fail(err))
        _emit(EVENT_MEDIA_DONE, payload)
        return
    try:
        total = _content_length(resp)
        received = 0
        last_emit = 0.0
        with open(part, "wb") as f:
            while True:
                if _dl_stop.is_set():
                    raise RuntimeError("앱 종료로 다운로드를 중단했습니다.")
                chunk = resp.read(_CHUNK)
                if not chunk:
                    break
                f.write(chunk)
                received += len(chunk)
                now = time.monotonic()
                if now - last_emit >= 0.25:
                    last_emit = now
                    _emit(EVENT_MEDIA_PROGRESS, {"download_id": download_id, "received": received, "total": total})
        if total is not None and received != total:
            raise RuntimeError("전송이 중간에 끊겼습니다. 다시 시도해 주세요.")
        os.replace(part, target)
        with _saved_lock:
            _saved_paths.add(os.path.normcase(os.path.abspath(target)))
        _emit(EVENT_MEDIA_PROGRESS, {"download_id": download_id, "received": received, "total": total})
        _emit(EVENT_MEDIA_DONE, dict(done, ok=True, path=target, size=received))
        logger.log_event("info", "Telegram", f"미디어 저장 완료: {os.path.basename(target)} ({received} bytes)")
    except Exception as exc:  # noqa: BLE001
        _remove_quietly(part)
        message = str(exc)
        if not isinstance(exc, RuntimeError):
            message = f"파일을 받지 못했습니다: {exc}"
        _emit(EVENT_MEDIA_DONE, dict(done, ok=False, error="download_failed", message=message))
    finally:
        resp.close()


@rpc.expose
def telegram_media_download(chat_id, msg_id, suggested_name=""):
    """저장 대화상자로 경로를 고른 뒤 백그라운드로 받는다. 진행/완료는 이벤트로 알린다."""
    from core import dialogs
    fallback = f"telegram_{str(chat_id).strip()}_{str(msg_id).strip()}"
    name = safe_filename(suggested_name, fallback)
    ext = os.path.splitext(name)[1]
    try:
        path = dialogs.save_file(
            title="텔레그램 파일 저장",
            initialfile=name,
            defaultextension=ext,
            filetypes=[("기본 확장자", f"*{ext}"), ("모든 파일", "*.*")] if ext else [("모든 파일", "*.*")],
        )
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": "dialog_failed", "message": f"저장 대화상자를 열지 못했습니다: {exc}"}
    if not path:
        return {"ok": True, "status": "cancelled"}
    path = os.path.normpath(path)
    download_id = f"dl{next(_download_ids)}"
    _dl_stop.clear()
    threading.Thread(target=_download_worker, args=(download_id, chat_id, msg_id, path),
                     name=f"TelegramMedia-{download_id}", daemon=True).start()
    return {"ok": True, "status": "started", "download_id": download_id, "path": path}


@rpc.expose
def telegram_reveal_file(path):
    """이 세션에서 저장한 파일의 위치를 탐색기에서 연다(파일을 실행하지 않는다)."""
    target = os.path.abspath(str(path or ""))
    with _saved_lock:
        allowed = os.path.normcase(target) in _saved_paths
    if not allowed or not os.path.isfile(target):
        return {"ok": False, "error": "not_allowed", "message": "이 세션에서 저장한 파일만 열 수 있습니다."}
    try:
        subprocess.Popen(["explorer", "/select,", target])
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": "internal", "message": str(exc)}
    return {"ok": True}


# ---------------------------------------------------------------------------
# WebSocket 푸시 수신
# ---------------------------------------------------------------------------
_ws_app = None
_ws_thread = None
_ws_stop = threading.Event()
_ws_lock = threading.Lock()


def _emit_ws_state(connected):
    try:
        rpc.emit(EVENT_WS_STATE, {"connected": bool(connected)})
    except Exception:  # noqa: BLE001
        pass


def _on_ws_message(_ws, raw):
    try:
        frame = json.loads(raw)
    except Exception:  # noqa: BLE001
        return
    ftype = frame.get("type")
    if ftype == "ping":
        return
    if ftype == "message":
        rpc.emit(EVENT_MESSAGE, {
            "chat_id": frame.get("chat_id"),
            "message": frame.get("message"),
            "unread": frame.get("unread"),
            "topic_id": frame.get("topic_id"),          # v1.2 (스레드가 아니면 None)
            "topic_unread": frame.get("topic_unread"),  # v1.2
        })
    elif ftype == "dialog_update":
        rpc.emit(EVENT_DIALOG_UPDATE, {
            "chat_id": frame.get("chat_id"),
            "unread": frame.get("unread"),
        })
    elif ftype == "topic_update":
        rpc.emit(EVENT_TOPIC_UPDATE, {
            "chat_id": frame.get("chat_id"),
            "topic": frame.get("topic"),
            "deleted": bool(frame.get("deleted")),
        })


def _ws_loop():
    """끊기면 백오프로 재연결. 프론트는 끊긴 동안 폴링으로 대체한다."""
    backoff = 2
    while not _ws_stop.is_set():
        conf = load_telegram_config()
        ws_url = _normalize_url(conf.get("ws_url"), _DEFAULT_WS_URL)
        token = str(conf.get("token") or "").strip()
        if websocket is None or not token:
            # 라이브러리 없거나 토큰 미설정이면 WS 를 쓰지 않는다(폴링으로 동작).
            if _ws_stop.wait(5):
                return
            continue

        headers = [f"Authorization: Bearer {token}"]
        closed = threading.Event()

        def on_open(_ws):
            _emit_ws_state(True)

        def on_close(_ws, *_args):
            closed.set()
            _emit_ws_state(False)

        def on_error(_ws, _err):
            closed.set()

        global _ws_app
        app = websocket.WebSocketApp(
            ws_url, header=headers,
            on_message=_on_ws_message, on_open=on_open, on_close=on_close, on_error=on_error,
        )
        with _ws_lock:
            _ws_app = app
        try:
            app.run_forever(ping_interval=35, ping_timeout=10)
        except Exception:  # noqa: BLE001
            pass
        with _ws_lock:
            _ws_app = None

        if _ws_stop.is_set():
            return
        if _ws_stop.wait(backoff):
            return
        backoff = min(backoff * 2, 30)


def _start_ws():
    global _ws_thread
    if _ws_thread and _ws_thread.is_alive():
        return
    _ws_stop.clear()
    _ws_thread = threading.Thread(target=_ws_loop, name="TelegramWS", daemon=True)
    _ws_thread.start()


def _stop_ws():
    _ws_stop.set()
    with _ws_lock:
        if _ws_app is not None:
            try:
                _ws_app.close()
            except Exception:  # noqa: BLE001
                pass


def _restart_ws():
    """설정이 바뀌면 WS 를 끊고 새 설정으로 다시 연결한다."""
    with _ws_lock:
        app = _ws_app
    if app is not None:
        try:
            app.close()
        except Exception:  # noqa: BLE001
            pass
    _start_ws()


# ---------------------------------------------------------------------------
# 수명 주기 훅
# ---------------------------------------------------------------------------
def init():
    """서비스 수명 주기 훅 (멱등): WebSocket 수신 루프 기동."""
    _start_ws()


def shutdown():
    """서비스 수명 주기 훅: WebSocket 수신 루프와 진행 중인 다운로드에 종료 신호 (블로킹하지 않음)."""
    _dl_stop.set()
    _stop_ws()
