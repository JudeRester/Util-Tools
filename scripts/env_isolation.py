"""
scripts/env_isolation.py - 테스트/검증 실행 환경 격리

테스트와 검증 스크립트가 사용자의 실제 데이터(data/app.db, app_settings.json, emails/ 등)에
읽기/쓰기하지 않도록 쓰기 경로를 임시 디렉토리로 재지정한다.

사용법: core 또는 services 를 임포트하기 전에 한 번 호출한다.

    import env_isolation
    env_isolation.bootstrap()

동작:
1. 임시 디렉토리를 만들어 UTILTOOLS_APP_DIR 로 지정한다. core.paths 의 APP_DIR 이 이 경로가 되며
   DATA_DIR, DB_PATH, EMAILS_DIR, app_settings.json, calendar_config.json 이 모두 이 아래로 이동한다.
   (읽기 전용 번들 자원인 web/, templates/, models/ 는 그대로 사용한다.)
2. UTILTOOLS_TEST_MODE=1 을 지정한다. core.paths 는 테스트 모드에서 재지정이 없거나 임시 디렉토리 밖이면 예외를 던진다.
3. sqlite3.connect 를 감싸 프로젝트의 실제 data/ 아래 데이터베이스를 여는 시도를 차단한다.
   경로 설정이 어긋나더라도 실제 DB 에 연결하지 못하게 하는 마지막 안전장치다.
4. 이미 core.paths 가 임포트된 상태라면 그 값이 격리 경로와 같은지 검사한다.
5. 프로세스 종료 시 임시 디렉토리를 삭제한다. 자식 프로세스는 환경 변수를 상속해 같은 디렉토리를 재사용하며 삭제하지 않는다.
"""
import atexit
import os
import shutil
import sqlite3
import sys
import tempfile
from typing import Optional

ENV_APP_DIR = "UTILTOOLS_APP_DIR"
ENV_TEST_MODE = "UTILTOOLS_TEST_MODE"
ENV_INSTANCE_NAME = "UTILTOOLS_INSTANCE_NAME"   # 단일 인스턴스 세마포어/"창 열기" 이벤트 이름 접미사(core/single_instance.py)

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REAL_DATA_DIR = os.path.join(PROJECT_ROOT, "data")

_state = {"dir": None, "tripwire": False}


def _under(path: str, parent: str) -> bool:
    try:
        return os.path.commonpath([os.path.realpath(path), os.path.realpath(parent)]) == os.path.realpath(parent)
    except ValueError:  # 서로 다른 드라이브
        return False


def isolated_app_dir() -> Optional[str]:
    """bootstrap() 으로 지정된 격리 APP_DIR. 아직 격리 전이면 None."""
    return _state["dir"]


def is_isolated() -> bool:
    return _state["dir"] is not None


def _verify_core_paths(app_dir: str) -> None:
    paths = sys.modules.get("core.paths")
    if paths is None:
        return
    if os.path.realpath(paths.APP_DIR) != os.path.realpath(app_dir):
        raise RuntimeError(
            "core.paths 가 격리 설정 이전에 임포트되어 실제 경로를 가리키고 있습니다 "
            f"(APP_DIR={paths.APP_DIR}). env_isolation.bootstrap() 을 core/services 임포트보다 먼저 호출하세요."
        )


def _install_sqlite_tripwire() -> None:
    """프로젝트의 실제 data/ 아래 SQLite 파일을 여는 연결 시도를 차단한다."""
    if _state["tripwire"]:
        return
    original_connect = sqlite3.connect

    def guarded_connect(database, *args, **kwargs):
        if isinstance(database, (str, bytes, os.PathLike)):
            raw = os.fsdecode(database)
            if raw.startswith("file:"):
                raw = raw[len("file:"):].split("?", 1)[0]
                if raw.startswith("///"):
                    raw = raw[3:]
            if raw and raw != ":memory:" and _under(os.path.abspath(raw), REAL_DATA_DIR):
                raise RuntimeError(
                    f"[env_isolation] 실제 사용자 DB 접근을 차단했습니다: {raw}. "
                    "테스트는 격리된 임시 APP_DIR 의 DB 만 사용해야 합니다."
                )
        return original_connect(database, *args, **kwargs)

    sqlite3.connect = guarded_connect
    _state["tripwire"] = True


def bootstrap(prefix: str = "utiltools-test-") -> str:
    """쓰기 경로를 임시 디렉토리로 격리한다. 여러 번 호출해도 같은 디렉토리를 반환한다."""
    if _state["dir"]:
        return _state["dir"]

    tmp_root = tempfile.gettempdir()
    existing = os.environ.get(ENV_APP_DIR, "").strip()
    if existing:
        if not _under(existing, tmp_root) or not os.path.isdir(existing):
            raise RuntimeError(f"{ENV_APP_DIR}={existing} 는 시스템 임시 디렉토리 아래의 기존 디렉토리가 아닙니다.")
        app_dir = os.path.abspath(existing)  # 부모 프로세스가 만든 디렉토리 재사용 (삭제는 부모가 담당)
    else:
        app_dir = tempfile.mkdtemp(prefix=prefix)
        atexit.register(shutil.rmtree, app_dir, ignore_errors=True)

    os.environ[ENV_APP_DIR] = app_dir
    os.environ[ENV_TEST_MODE] = "1"
    # 실행 중인 실제 앱과 단일 인스턴스 이름(세마포어, "창 열기" 이벤트)이 겹치지 않게 한다.
    if not os.environ.get(ENV_INSTANCE_NAME, "").strip():
        os.environ[ENV_INSTANCE_NAME] = "test-" + os.path.basename(app_dir).replace(prefix, "")[:40]
    _verify_core_paths(app_dir)
    _install_sqlite_tripwire()
    _state["dir"] = app_dir
    return app_dir
