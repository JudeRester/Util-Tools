"""
Utility Toolkit - Application Entry Point (메인 진입점)

  python main.py      pywebview(WebView2) 메인 창 + 위젯, core/http_server.py (Eel 모드는 Task 19 에서 제거)
"""
import os
import sys

# 실행 모드(webview2 하나)는 다른 core/services 모듈보다 먼저 확인한다. --mode=eel 같은 제거된 값은 여기서 오류로 끝난다.
from core import app_mode
APP_MODE = app_mode.select_mode(sys.argv[1:])

from core import rpc

from core.paths import WEB_DIR, BUNDLE_DIR, WEBVIEW_PROFILE_DIR
import core.logger
import core.lifecycle
import core.http_security
import core.modules
from core.single_instance import ENV_RESTARTING, RESTART_WAIT_SECONDS

module_registry = None


def bootstrap():
    """로거, RPC 어댑터, 모듈(서비스 임포트와 @rpc.expose 등록)을 준비한다. 여러 번 불러도 한 번만 실행한다.

    PyInstaller 는 동적 임포트를 따라가지 못하므로 모듈 서비스는 UtilTools.spec 의 hidden_imports 에도 있어야 한다.
    """
    global module_registry
    if module_registry is None:
        core.logger.setup_logger()
        rpc.init(WEB_DIR)
        module_registry = core.modules.load_modules()
    return module_registry


from core.tray import TrayManager


def app_cleanup():
    """애플리케이션 정상 종료 시 리소스 정리 및 SQLite WAL 체크포인트 병합"""
    try:
        from services.db_service import get_db_connection
        from core.paths import DATA_DIR
        import shutil

        # 0. 백그라운드 데몬/워커/스트리밍 정리 (init 의 역순, 블로킹하지 않음)
        #    체크포인트 이전에 쓰기 주체를 먼저 멈춘다.
        core.lifecycle.shutdown_services()

        # 1. SQLite WAL 체크포인트 강제 실행 (모든 트랜잭션을 본 DB 파일에 병합)
        conn = get_db_connection()
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
            conn.commit()
            core.logger.log_info("Lifecycle", "SQLite WAL 체크포인트(TRUNCATE) 완료: app.db 병합됨")
        except Exception as e:
            core.logger.log_error("Lifecycle", f"WAL 체크포인트 오류: {e}", exc=e)
        finally:
            conn.close()

        # 2. 세션 임시 첨부파일 디렉토리 정리
        temp_att_dir = os.path.join(DATA_DIR, "temp_attachments")
        if os.path.exists(temp_att_dir):
            try:
                shutil.rmtree(temp_att_dir, ignore_errors=True)
            except Exception:
                pass

        # 3. 단일 인스턴스 세마포어 해제
        try:
            from core.single_instance import get_single_instance
            get_single_instance().release()
        except Exception:
            pass

        core.logger.log_info("Lifecycle", "[Lifecycle] Utility Toolkit 정상 종료 완료")
    except Exception as ex:
        core.logger.log_error("Lifecycle", f"종료 정리 중 예외 발생: {ex}", exc=ex)


def cleanup_webview_orphans():
    """WEBVIEW_PROFILE_DIR 을 쓰는데 호스트가 없는 msedgewebview2.exe 를 종료한다 (core/webview_orphans.py)."""
    try:
        from core import webview_orphans
        killed = webview_orphans.cleanup_orphans(WEBVIEW_PROFILE_DIR)
        if killed:
            core.logger.log_warn("Lifecycle", f"[Lifecycle] 남아 있던 WebView2 프로세스 정리: {killed}")
    except Exception as e:
        core.logger.log_warn("Lifecycle", f"[Lifecycle] WebView2 고아 프로세스 정리 실패: {e}")


def main():
    bootstrap()
    # 0. 중복 실행 방지: Windows Named Semaphore 락 획득 검사
    from core.single_instance import get_single_instance
    single_inst = get_single_instance()
    # 재시작으로 기동된 경우 이전 프로세스의 종료 정리가 끝날 때까지 기다린다.
    restarting = os.environ.pop(ENV_RESTARTING, None) == "1"
    if not single_inst.acquire(wait_seconds=RESTART_WAIT_SECONDS if restarting else 0.0):
        core.logger.log_warn("Lifecycle", "[Lifecycle] 프로그램이 이미 실행 중입니다. 기존 인스턴스를 활성화하고 프로세스를 종료합니다.")
        single_inst.activate_existing_window()
        sys.exit(0)

    # 이 앱의 WebView2 프로필을 쓰는 고아 프로세스 정리. 단일 인스턴스 잠금을 얻은 뒤에만 한다.
    # 새 WebView2 가 남아 있는(멈췄을 수 있는) 이전 브라우저 프로세스에 붙지 않게 창을 만들기 전에 정리한다.
    cleanup_webview_orphans()

    core.logger.log_info("Lifecycle", f"[Lifecycle] 실행 모드: {APP_MODE} (RPC 어댑터: {rpc.adapter_name()}, eel 로드됨: {'eel' in sys.modules})")
    run_webview2(single_inst)


def run_webview2(single_inst):
    """core/http_server.py + pywebview 메인 창/위젯 (core/window_manager.py)."""
    from core.http_server import HttpServer
    from core.window_manager import WindowManager
    from core.edge_widget import EdgeWidgetApi, EdgeWidgetManager
    from core.hang_watchdog import HangWatchdog, native_hwnd
    from core.paths import DATA_DIR

    core.lifecycle.init_services()

    adapter = rpc.get_adapter()
    server = HttpServer(web_dir=WEB_DIR)
    port = server.start()
    core.logger.log_info("Lifecycle", f"[Lifecycle] HTTP 서버 시작: 127.0.0.1:{port}")

    edge_manager = EdgeWidgetManager()
    try:
        stock_service = module_registry.service("services.stock_service")  # stock 모듈이 꺼져 있으면 None
        if stock_service is not None:
            stock_service.init_stock_service(edge_manager)
    except Exception as e:
        core.logger.log_warn("Lifecycle", f"Stock service initialization notice: {e}")

    # 모든 창이 같은 js_api 를 쓴다: @rpc.expose 함수 전체 + 위젯 API
    api = adapter.build_api(EdgeWidgetApi(edge_manager))
    window_manager = WindowManager(server.url("index.html"), api, adapter.attach_window)
    tray_holder = {}

    # 멈춤 진단: 메인/위젯이 공유하는 UI 스레드가 멈추면 모든 스레드 스택을 data/logs/hang_*.txt 에 남긴다
    watchdog = HangWatchdog(os.path.join(DATA_DIR, "logs"),
                            lambda: [native_hwnd(w) for w in (window_manager.main_window, edge_manager.window) if w is not None])

    def _shutdown_all():
        watchdog.stop()
        # 1) 창을 모두 닫는다(메인, 앵커, 위젯). 재시작 시 새 프로세스는 세마포어를 얻은 뒤에 창을 만들므로 창이 겹치지 않는다.
        window_manager.shutdown()
        try:
            edge_manager.destroy()
        except Exception:
            pass
        tray = tray_holder.get("tray")
        if tray is not None and tray.tray_icon is not None:
            try:
                tray.tray_icon.stop()
            except Exception:
                pass
        # 2) 포트를 먼저 놓는다. 새 프로세스가 같은 포트(같은 localStorage origin)를 다시 쓰게 하려는 것이다.
        try:
            server.stop()
        except Exception:
            pass
        adapter.dispatcher.stop()
        # 3) 이 프로세스의 WebView2 가 스스로 끝나기를 잠시 기다리고, 남은 것만 종료한다(폴백).
        #    세마포어를 놓기 전에 해야 재시작으로 뜬 새 앱이 이전 브라우저 프로세스에 붙지 않는다.
        try:
            from core import webview_orphans
            leftover = webview_orphans.cleanup_after_exit(WEBVIEW_PROFILE_DIR)
            if leftover:
                core.logger.log_warn("Lifecycle", f"[Lifecycle] 종료 후 남은 WebView2 프로세스 정리: {leftover}")
        except Exception as e:
            core.logger.log_warn("Lifecycle", f"[Lifecycle] WebView2 종료 정리 실패: {e}")
        # 4) 서비스 종료, WAL 체크포인트, 세마포어 해제
        app_cleanup()

    shutdown_all = core.lifecycle.run_once(_shutdown_all)

    tray_manager = TrayManager(BUNDLE_DIR, on_exit=shutdown_all, edge_manager=edge_manager, window_manager=window_manager)
    tray_holder["tray"] = tray_manager
    tray_manager.start()

    if edge_manager.config.enabled:
        try:
            widget = edge_manager.create_window(port, js_api=api)
            window_manager.set_widget(widget)
            edge_manager.start_guard()
        except Exception as e:
            core.logger.log_error("Lifecycle", f"위젯 창 생성 실패: {e}", exc=e)
            window_manager.set_widget(None)
    window_manager.ensure_lifetime_owner()   # 위젯이 없으면 숨김 앵커 창이 앱 수명을 유지한다
    window_manager.show_main()

    # 두 번째 실행이 보낸 "창 열기" 신호를 받으면 메인 창을 열거나 앞으로 가져온다
    single_inst.start_open_listener(window_manager.show_main)
    watchdog.start()

    try:
        window_manager.run(WEBVIEW_PROFILE_DIR)
    finally:
        shutdown_all()


if __name__ == '__main__':
    main()

