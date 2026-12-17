"""
core/storage_migration.py - Eel(Chrome 프로필) → webview2(WebView2 프로필) localStorage 이전

localStorage 는 브라우저 프로필 안에 있어서(BROWSER_PROFILE_DIR, WEBVIEW_PROFILE_DIR) 모드를 바꾸면 보이지 않는다.
백엔드에 사본이 없는 값(JS 러너 코드, Markdown 내용, Mermaid 코드, 위젯 메모, 화면 배치 등)을 옮기기 위해:

  1. Eel 모드: web/js/app.js 가 시작할 때와 창이 가려질 때 localStorage 전체를 export_local_storage() 로 보낸다.
     DATA_DIR/webview_migration/localstorage_export.json 에 원자적으로 쓴다.
  2. webview2 모드: 내보낸 파일이 있고 아직 가져오지 않았으면 core/http_server.py 가 /eel.js(브리지) 앞에
     window.__UT_LS_IMPORT 를 붙인다. 브리지는 앱 코드보다 먼저 실행되어 비어 있는 키만 채우고(이미 있는 값은 덮어쓰지 않는다)
     mark_local_storage_imported() 로 완료를 기록한다. 이후에는 붙이지 않는다.

한계: 이 버전의 Eel 모드를 한 번도 실행하지 않고 webview2 로 바로 바꾸면 옮길 데이터가 없다. 가져온 뒤 Eel 모드에서 바꾼 값은
다시 옮기지 않는다(한 번만 가져온다). 릴리스 노트에 적는다.
"""
from __future__ import annotations

import datetime
import json
import os
import threading
from typing import Any, Dict, Optional

from core.paths import DATA_DIR

MIGRATION_DIR = os.path.join(DATA_DIR, "webview_migration")
EXPORT_PATH = os.path.join(MIGRATION_DIR, "localstorage_export.json")
IMPORTED_PATH = os.path.join(MIGRATION_DIR, "localstorage_imported.json")
FORMAT_VERSION = 1
MAX_EXPORT_BYTES = 50 * 1024 * 1024    # 브라우저 localStorage 한도(origin 당 약 5~10MB)보다 넉넉한 상한
MAX_KEY_LENGTH = 1024

_lock = threading.Lock()


class StorageMigrationError(ValueError):
    pass


def _now() -> str:
    return datetime.datetime.now().isoformat(timespec="seconds")


def _atomic_write(path: str, data: Dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)


def _read(path: str) -> Optional[Dict[str, Any]]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def validate_items(items: Any) -> Dict[str, str]:
    """localStorage 스냅샷은 {문자열: 문자열} 이어야 한다."""
    if not isinstance(items, dict):
        raise StorageMigrationError("items 는 객체여야 합니다")
    clean: Dict[str, str] = {}
    for key, value in items.items():
        if not isinstance(key, str) or not key or len(key) > MAX_KEY_LENGTH:
            raise StorageMigrationError(f"잘못된 키: {key!r}")
        if not isinstance(value, str):
            raise StorageMigrationError(f"값은 문자열이어야 합니다: {key}")
        clean[key] = value
    return clean


def save_export(items: Any, origin: str = "") -> Dict[str, Any]:
    """Eel 모드 스냅샷을 저장한다. 같은 내용이면 다시 쓰지 않는다."""
    clean = validate_items(items)
    size = sum(len(k) + len(v) for k, v in clean.items()) * 2
    if size > MAX_EXPORT_BYTES:
        raise StorageMigrationError(f"localStorage 가 너무 큽니다({size} bytes)")
    with _lock:
        current = _read(EXPORT_PATH)
        if current and current.get("items") == clean:
            return {"written": False, "keys": len(clean)}
        _atomic_write(EXPORT_PATH, {"version": FORMAT_VERSION, "exported_at": _now(), "origin": str(origin or ""), "items": clean})
    return {"written": True, "keys": len(clean)}


def load_export() -> Optional[Dict[str, Any]]:
    data = _read(EXPORT_PATH)
    if not data or data.get("version") != FORMAT_VERSION:
        return None
    try:
        data["items"] = validate_items(data.get("items"))
    except StorageMigrationError:
        return None
    return data


def import_done() -> bool:
    return _read(IMPORTED_PATH) is not None


def pending_import() -> Optional[Dict[str, str]]:
    """아직 가져오지 않은 스냅샷이 있으면 그 items, 없으면 None."""
    if import_done():
        return None
    data = load_export()
    if not data or not data["items"]:
        return None
    return data["items"]


def bridge_prefix() -> str:
    """/eel.js 앞에 붙일 스크립트. 가져올 것이 없으면 빈 문자열."""
    items = pending_import()
    if not items:
        return ""
    # 외부 JS 파일로 서빙되지만 HTML 에 인라인될 때도 안전하도록 < 를 이스케이프한다(</script> 방지)
    payload = json.dumps(items, ensure_ascii=True, separators=(",", ":")).replace("<", "\\u003c")
    return "window.__UT_LS_IMPORT=" + payload + ";\n"


def mark_imported(applied: Any = 0, skipped: Any = 0) -> Dict[str, Any]:
    with _lock:
        export = load_export() or {}
        record = {"imported_at": _now(), "applied": int(applied or 0), "skipped": int(skipped or 0),
                  "export_exported_at": export.get("exported_at"), "export_keys": len(export.get("items") or {})}
        _atomic_write(IMPORTED_PATH, record)
    return record
