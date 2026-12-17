"""
core/webview_flags.py - WebView2 브라우저 인자(환경 변수 WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS) 보정

NonBlockingOsClipboardReads 를 끈다.
  WebView2 159 는 Windows 클립보드 읽기를 스레드 풀에서 한다(Chromium issue 458194647, 기능 NonBlockingOsClipboardReads).
  이 PC 의 Somansa Privacy-i(PIProtectorAPI64.dll, 6.0.31671)가 WebView2 브라우저 프로세스에 주입되어 클립보드 API 를 후킹하는데,
  스레드 풀 작업자 스레드에서 잡은 잠금을 놓지 않아 클립보드를 연 스레드가 영원히 멈춘다. 그 결과 앱의 RPC 응답이 끊기고
  시스템 전체 클립보드가 잠긴다(실화면 검수에서 OCR 화면에 Win+Shift+S 이미지를 붙여넣을 때 발생).
  같은 격리 테스트에서 이 기능을 끄면 이미지/텍스트 붙여넣기 6/6, 끄지 않으면 첫 이미지 붙여넣기에서 멈춤(2회 반복 확인).
  Edge 브라우저 159 에서는 평소 문제가 없었다(사용자 확인).

ElasticOverscroll 은 pywebview 가 기본으로 끄는 기능이다. 환경 변수의 --disable-features 와 pywebview 의 인자가 어떻게 합쳐지는지
보장되지 않으므로 같은 스위치에 함께 넣는다(측정: 브라우저/렌더러 명령줄에 하나의 --disable-features 로 반영됨).

이 모듈은 표준 라이브러리만 쓴다. 이미 설정된 환경 변수 값의 다른 인자와 기능 목록은 보존한다.
"""
from __future__ import annotations

import os
from typing import List, MutableMapping, Optional, Sequence

ENV_NAME = "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"
REQUIRED_DISABLED_FEATURES = ("ElasticOverscroll", "NonBlockingOsClipboardReads")
_SWITCH = "--disable-features="


def merge_browser_arguments(existing: Optional[str], required: Sequence[str] = REQUIRED_DISABLED_FEATURES) -> str:
    """existing 의 다른 인자는 순서대로 두고, --disable-features 들을 하나로 합친 뒤 required 를 더한다(중복 제거)."""
    others: List[str] = []
    features: List[str] = []
    for token in (existing or "").split():
        if token.lower().startswith(_SWITCH):
            for name in token[len(_SWITCH):].strip('"').split(","):
                name = name.strip()
                if name and name not in features:
                    features.append(name)
        else:
            others.append(token)
    for name in required:
        if name not in features:
            features.append(name)
    return " ".join(others + [_SWITCH + ",".join(features)])


def apply(environ: Optional[MutableMapping[str, str]] = None) -> str:
    """WebView2 를 만들기 전에(webview.start 전에) 호출한다. 결과 값을 돌려준다."""
    environ = os.environ if environ is None else environ
    value = merge_browser_arguments(environ.get(ENV_NAME))
    environ[ENV_NAME] = value
    return value
