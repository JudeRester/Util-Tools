"""
core/webview_orphans.py - 이 앱의 WebView2 프로필을 쓰는 msedgewebview2.exe 정리

호스트(앱) 프로세스가 비정상 종료되면 WebView2 브라우저 프로세스가 남을 수 있다. 남은 프로세스가 멈춰 있으면
클립보드를 연 채로 붙잡아 시스템 전체의 복사/붙여넣기가 막히고(실제로 발생), 같은 프로필로 새로 뜬 앱이 그 프로세스에
붙어 함께 멈출 수 있다. 그래서 두 시점에 정리한다.

  시작 시   단일 인스턴스 잠금을 얻은 뒤에만. 이 앱의 프로필(WEBVIEW_PROFILE_DIR)을 쓰고, 부모(호스트)가 살아 있지 않은
            프로세스만 프로세스 트리째 종료한다. 부모가 살아 있으면(재시작 중 종료되고 있는 이전 앱 등) 건드리지 않는다.
  종료 시   창을 모두 닫은 뒤 이 프로세스가 띄운 WebView2 가 스스로 끝나기를 최대 EXIT_WAIT_SECONDS 기다리고,
            그래도 남은 것만 종료한다(폴백). 정상 종료에서는 약 1.6초 안에 스스로 끝난다(측정). 세마포어를 놓기 전에 실행하므로
            재시작으로 뜬 새 앱이 이전 브라우저 프로세스에 붙지 않는다.

일치 조건: 프로세스 이름이 msedgewebview2.exe 이고 명령줄의 --user-data-dir 를 정규화한 경로가
WEBVIEW_PROFILE_DIR 또는 WEBVIEW_PROFILE_DIR\\EBWebView 와 정확히 같아야 한다(접두사 비교 아님). Edge 브라우저나 다른 앱의
WebView2 는 경로가 달라 대상이 아니다.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from typing import Callable, Dict, Iterable, List, Optional, Sequence

EXE_NAME = "msedgewebview2.exe"
EXIT_WAIT_SECONDS = 3.0
POLL_SECONDS = 0.5
CREATE_NO_WINDOW = 0x08000000

_UDD_RE = re.compile(r'--user-data-dir=(?:"([^"]*)"|(\S+))', re.IGNORECASE)

Process = Dict[str, object]   # {"pid": int, "ppid": int, "name": str, "cmdline": str}


def _norm(path: str) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(path.strip().strip('"'))))


def profile_paths(profile_dir: str) -> set:
    return {_norm(profile_dir), _norm(os.path.join(profile_dir, "EBWebView"))}


def user_data_dir(cmdline: str) -> Optional[str]:
    match = _UDD_RE.search(cmdline or "")
    if not match:
        return None
    return match.group(1) if match.group(1) is not None else match.group(2)


def uses_profile(proc: Process, profile_dir: str) -> bool:
    if str(proc.get("name", "")).lower() != EXE_NAME:
        return False
    udd = user_data_dir(str(proc.get("cmdline") or ""))
    return udd is not None and _norm(udd) in profile_paths(profile_dir)


def is_browser_process(proc: Process) -> bool:
    """브라우저(최상위) 프로세스는 --type= 이 없다. 렌더러/GPU/유틸리티는 --type=... 이 있다."""
    return "--type=" not in str(proc.get("cmdline") or "")


# ---------------------------------------------------------------------------
# 프로세스 목록/종료 (테스트에서 바꿔 끼울 수 있다)
# ---------------------------------------------------------------------------
def list_processes() -> List[Process]:
    """모든 프로세스의 pid/ppid/name 과 msedgewebview2.exe 의 명령줄."""
    script = ("$ErrorActionPreference='SilentlyContinue';"
              "Get-CimInstance Win32_Process | ForEach-Object { [pscustomobject]@{pid=$_.ProcessId; ppid=$_.ParentProcessId; "
              "name=$_.Name; cmdline=$(if ($_.Name -eq 'msedgewebview2.exe') { $_.CommandLine } else { '' })} } | ConvertTo-Json -Compress")
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=30, creationflags=CREATE_NO_WINDOW).stdout
        data = json.loads(out) if out.strip() else []
    except Exception:
        return []
    items = data if isinstance(data, list) else [data]
    return [{"pid": int(p["pid"]), "ppid": int(p["ppid"] or 0), "name": str(p.get("name") or ""), "cmdline": str(p.get("cmdline") or "")}
            for p in items if p and p.get("pid") is not None]


def kill_tree(pid: int) -> bool:
    try:
        result = subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=15,
                                creationflags=CREATE_NO_WINDOW)
        return result.returncode == 0
    except Exception:
        return False


# ---------------------------------------------------------------------------
# 대상 선택
# ---------------------------------------------------------------------------
def find_orphans(processes: Sequence[Process], profile_dir: str) -> List[int]:
    """프로필이 일치하고 부모가 살아 있지 않은 프로세스. 같은 트리의 자식은 부모(브라우저)를 종료하면 함께 끝나므로 뿌리만 고른다."""
    alive = {p["pid"] for p in processes}
    # 부모가 살아 있으면 건너뛴다: 살아 있는 호스트의 브라우저이거나, 살아 있는 브라우저의 자식(뿌리를 종료하면 같이 끝난다)이다.
    return sorted(p["pid"] for p in processes if uses_profile(p, profile_dir) and p["ppid"] not in alive)


def owned_by(processes: Sequence[Process], profile_dir: str, owner_pid: int) -> List[int]:
    """owner_pid 가 직접 띄운, 프로필이 일치하는 WebView2 프로세스(브라우저)."""
    return sorted(p["pid"] for p in processes if uses_profile(p, profile_dir) and p["ppid"] == owner_pid)


# ---------------------------------------------------------------------------
# 정리
# ---------------------------------------------------------------------------
def cleanup_orphans(profile_dir: str, lister: Callable[[], List[Process]] = None,
                    killer: Callable[[int], bool] = None) -> List[int]:
    """시작 시 정리. 반드시 단일 인스턴스 잠금을 얻은 뒤에 호출한다. 종료한 뿌리 PID 목록을 돌려준다."""
    lister = lister or list_processes
    killer = killer or kill_tree
    killed = []
    for pid in find_orphans(lister(), profile_dir):
        if killer(pid):
            killed.append(pid)
    return killed


def cleanup_after_exit(profile_dir: str, owner_pid: Optional[int] = None, wait_seconds: float = EXIT_WAIT_SECONDS,
                       poll_seconds: float = POLL_SECONDS, lister: Callable[[], List[Process]] = None,
                       killer: Callable[[int], bool] = None, sleep: Callable[[float], None] = time.sleep) -> List[int]:
    """종료 시 폴백. 이 프로세스가 띄운 WebView2 가 wait_seconds 안에 스스로 끝나지 않으면 종료한다."""
    owner_pid = os.getpid() if owner_pid is None else owner_pid
    lister = lister or list_processes
    killer = killer or kill_tree
    deadline = time.monotonic() + max(0.0, wait_seconds)
    remaining = owned_by(lister(), profile_dir, owner_pid)
    while remaining and time.monotonic() < deadline:
        sleep(poll_seconds)
        remaining = owned_by(lister(), profile_dir, owner_pid)
    killed = []
    for pid in remaining:
        if killer(pid):
            killed.append(pid)
    return killed
