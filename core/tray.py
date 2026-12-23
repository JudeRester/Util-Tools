"""
시스템 트레이(System Tray) & 윈도우 생명주기 관리 모듈
"""
import os
import threading
from PIL import Image, ImageDraw
import pystray
from core.paths import ICON_PATH, BUNDLE_DIR


_tray_instance = None


def show_tray_notification(title: str, message: str):
    """트레이 아이콘을 통한 Windows 시스템 OS 알림 전송"""
    global _tray_instance
    if _tray_instance and _tray_instance.tray_icon:
        try:
            _tray_instance.tray_icon.notify(message, title)
            return True
        except Exception as e:
            print(f"[TrayManager] 알림 전송 실패: {e}")
    return False


def get_tray_instance():
    """트레이 관리자 전역 싱글톤 인스턴스 반환"""
    global _tray_instance
    return _tray_instance


def build_handle_size_menu_items(make_action, is_checked):
    """HANDLE_PRESETS 순서에 맞춰 핸들 크기 선택 메뉴 항목 생성"""
    from core.edge_widget import HANDLE_PRESETS
    return tuple(
        pystray.MenuItem(
            preset["label"],
            make_action(key),
            checked=is_checked(key),
            radio=True,
        )
        for key, preset in HANDLE_PRESETS.items()
    )


class TrayManager:
    def __init__(self, base_dir=None, on_exit=None, edge_manager=None, window_manager=None):
        global _tray_instance
        _tray_instance = self
        self.base_dir = base_dir or BUNDLE_DIR
        self.on_exit = on_exit
        self.edge_manager = edge_manager
        self.window_manager = window_manager   # core.window_manager.WindowManager
        self.ico_file = ICON_PATH
        self.tray_icon = None

    def get_tray_image(self):
        """트레이 아이콘 이미지 로드 (utiltools.ico 우선 -> 실패 시 기본 이미지 생성)"""
        if os.path.exists(self.ico_file):
            try:
                return Image.open(self.ico_file)
            except Exception as e:
                print(f"utiltools.ico 로드 실패, 기본 이미지 사용: {e}")

        # Fallback 기본 이미지 생성 (64x64 보라색 둥근 사각형 + 렌치 심볼 느낌)
        width, height = 64, 64
        img = Image.new('RGBA', (width, height), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.rounded_rectangle([4, 4, width - 4, height - 4], radius=14, fill="#4f46e5", outline="#818cf8", width=2)
        draw.ellipse([18, 18, width - 18, height - 18], fill="#10b981")
        draw.ellipse([26, 26, width - 26, height - 26], fill="#ffffff")
        return img

    def open_or_show_window(self):
        """메인 창 열기/앞으로 가져오기 (WindowManager)."""
        if self.window_manager is None:
            return
        try:
            self.window_manager.show_main()
        except Exception as e:
            print(f"[TrayManager] 메인 창 열기 실패: {e}")

    def on_tray_show(self, icon, item):
        """트레이 메뉴: 창 열기"""
        self.open_or_show_window()

    def on_tray_quit(self, icon=None, item=None):
        """트레이 메뉴: 프로그램 완전 종료"""
        self.request_shutdown()

    def request_shutdown(self):
        """애플리케이션 전역 안전 종료 요청 (os._exit 배제 및 이벤트 루프 정상 회수)"""
        try:
            if self.tray_icon:
                self.tray_icon.stop()
        except Exception:
            pass

        if self.on_exit:
            try:
                self.on_exit()
            except Exception as e:
                print(f"[TrayManager] on_exit callback exception: {e}")

    def start(self):
        """트레이 아이콘 메시지 루프를 백그라운드로 비차단 시작 (HTTP 서버는 main.py 가 시작한다)"""
        # 1. 시스템 트레이 메뉴 구성
        def _get_edge_mgr():
            if self.edge_manager:
                return self.edge_manager
            try:
                from core.edge_widget import get_edge_widget_manager
                return get_edge_widget_manager()
            except Exception:
                return None

        def _make_size_action(key):
            def _action(icon, item):
                mgr = _get_edge_mgr()
                if mgr:
                    mgr.set_handle_size(key)
            return _action

        def _is_size_checked(key):
            def _checked(item):
                mgr = _get_edge_mgr()
                return bool(mgr and mgr.config.handle_size == key)
            return _checked

        size_menu = pystray.Menu(*build_handle_size_menu_items(_make_size_action, _is_size_checked))

        menu = pystray.Menu(
            pystray.MenuItem("🛠️ 도구 모음 열기", self.on_tray_show, default=True),
            pystray.MenuItem("📏 핸들 크기", size_menu),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("🚪 완전히 종료", self.on_tray_quit)
        )

        tray_image = self.get_tray_image()
        self.tray_icon = pystray.Icon(
            "UtilityToolkit",
            tray_image,
            "Utility Toolkit (유틸리티 도구 모음)",
            menu=menu
        )

        # 2. 백그라운드 스레드에서 트레이 아이콘 메시지 루프 실행 (Non-blocking)
        self.tray_thread = threading.Thread(target=self.tray_icon.run, name="PystrayLoopThread", daemon=True)
        self.tray_thread.start()
