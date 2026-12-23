"""
core/paths.py - Centralized Path Resolution for PyInstaller Bundled & Development Modes
"""
import os
import sys
import tempfile

# 테스트/검증 격리용 환경 변수 (scripts/env_isolation.py 가 설정)
#  - UTILTOOLS_APP_DIR : 쓰기 가능한 사용자 데이터 루트를 이 경로로 재지정한다.
#                        DATA_DIR, DB_PATH, EMAILS_DIR, app_settings.json 등이 모두 이 아래로 이동한다.
#  - UTILTOOLS_TEST_MODE=1 : 테스트 모드. 재지정 없이 실제 사용자 데이터 경로를 쓰려 하면 즉시 예외를 던지고,
#                        재지정 경로가 시스템 임시 디렉토리 밖이면 거부한다.
ENV_APP_DIR = "UTILTOOLS_APP_DIR"
ENV_TEST_MODE = "UTILTOOLS_TEST_MODE"


def _is_under(path: str, parent: str) -> bool:
    try:
        return os.path.commonpath([os.path.realpath(path), os.path.realpath(parent)]) == os.path.realpath(parent)
    except ValueError:  # 서로 다른 드라이브
        return False


def _app_dir_override():
    """격리 환경 변수에 따른 APP_DIR 재지정 경로. 재지정이 없으면 None."""
    override = os.environ.get(ENV_APP_DIR, "").strip()
    test_mode = os.environ.get(ENV_TEST_MODE) == "1"
    if not override:
        if test_mode:
            raise RuntimeError(
                f"{ENV_TEST_MODE}=1 이지만 {ENV_APP_DIR} 가 설정되지 않았습니다. "
                "core.paths 를 임포트하기 전에 scripts/env_isolation.py 의 bootstrap() 을 호출하세요. "
                "(실제 data/app.db 보호)"
            )
        return None
    path = os.path.abspath(override)
    if test_mode and not _is_under(path, tempfile.gettempdir()):
        raise RuntimeError(
            f"{ENV_APP_DIR}={path} 는 시스템 임시 디렉토리({tempfile.gettempdir()}) 아래가 아니므로 테스트 모드에서 거부합니다."
        )
    return path


def get_app_dir() -> str:
    """
    쓰기 가능한 런타임 사용자 데이터 루트 디렉토리
    - 테스트 격리: UTILTOOLS_APP_DIR 가 지정되면 해당 경로 (임시 디렉토리)
    - 패키징 배포 모드 (.exe): UtilTools.exe 실행 파일이 위치한 디렉토리
    - 개발 모드 (python main.py): 프로젝트 루트 디렉토리 (D:\\python)
    """
    override = _app_dir_override()
    if override is not None:
        return override
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def get_bundle_dir() -> str:
    """
    읽기 전용 정적 번들 에셋 루트 디렉토리 (HTML/CSS/JS, AI 모델, 기본 템플릿 등)
    - 패키징 배포 모드 (.exe): sys._MEIPASS 또는 exe 디렉토리
    - 개발 모드 (python main.py): 프로젝트 루트 디렉토리 (D:\\python)
    """
    if getattr(sys, 'frozen', False):
        return getattr(sys, '_MEIPASS', os.path.dirname(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# 1. 애플리케이션 메타데이터
APP_VERSION = "0.26.0"

# 2. 루트 경로 상수
APP_DIR = get_app_dir()
BUNDLE_DIR = get_bundle_dir()

# 3. 읽기 전용 번들 정적 리소스 경로
WEB_DIR = os.path.join(BUNDLE_DIR, "web")
MODELS_DIR = os.path.join(BUNDLE_DIR, "models", "multilingual-e5-small")
ICON_PATH = os.path.join(BUNDLE_DIR, "utiltools.ico")
TEMPLATES_DIR = os.path.join(BUNDLE_DIR, "templates")
MODULES_DIR = os.path.join(BUNDLE_DIR, "modules")

# 3. 쓰기 가능한 런타임 사용자 데이터 경로
DATA_DIR = os.path.join(APP_DIR, "data")
DB_PATH = os.path.join(DATA_DIR, "app.db")
EMAILS_DIR = os.path.join(APP_DIR, "emails")
CALENDAR_CONFIG_PATH = os.path.join(APP_DIR, "calendar_config.json")
CALENDAR_CONFIG_EXAMPLE_PATH = os.path.join(TEMPLATES_DIR, "calendar_config.example.json")
APP_SETTINGS_PATH = os.path.join(APP_DIR, "app_settings.json")
APP_SETTINGS_EXAMPLE_PATH = os.path.join(TEMPLATES_DIR, "app_settings.example.json")
WIDGET_CONFIG_PATH = os.path.join(DATA_DIR, "widget_config.json")
STOCK_CONFIG_PATH = os.path.join(DATA_DIR, "stock_config.json")
STOCK_MASTER_PATH = os.path.join(DATA_DIR, "stock_master.json")
TELEGRAM_CONFIG_PATH = os.path.join(DATA_DIR, "telegram_config.json")   # 텔레그램 릴레이 URL/WS/토큰
WEBVIEW_PROFILE_DIR = os.path.join(DATA_DIR, "webview_profile")   # WebView2 사용자 데이터(localStorage, 쿠키, 캐시)
# (Eel 모드의 Chrome 프로필 DATA_DIR/browser_profile 은 Task 19 에서 쓰지 않게 됐다. 기존 폴더는 지우지 않는다.)
WHISPER_MODELS_DIR = os.path.join(DATA_DIR, "models", "whisper")
DIARIZATION_MODELS_DIR = os.path.join(DATA_DIR, "models", "diarization")
AUDIO_DIR = os.path.join(DATA_DIR, "audio")
OCR_DIR = os.path.join(DATA_DIR, "ocr")
OCR_THUMBS_DIR = os.path.join(OCR_DIR, "thumbnails")

