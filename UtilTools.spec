# -*- mode: python ; coding: utf-8 -*-
"""
Util-Tools PyInstaller Specification File
- Mode: Standalone Directory (--onedir) for instant startup (<0.5s) & zero extraction overhead
- Bundled: Web UI, Multilingual-E5 ONNX Model, Icons, Example Templates, Native C++ DLLs
- Console: False (Windowless Tray Application)
"""
import os
import sys
from PyInstaller.utils.hooks import collect_all

block_cipher = None

# 빌드 프로파일 (build.bat --profile full|lite 가 UTILTOOLS_BUILD_PROFILE 을 설정한다)
# 포함할 서비스, 제외할 패키지/데이터는 build_profiles.json 과 modules/*/manifest.json 에서 계산한다.
_SPEC_DIR = os.path.abspath(SPECPATH)
sys.path.insert(0, os.path.join(_SPEC_DIR, 'scripts'))
import build_profile
PROFILE = build_profile.spec_inputs(_SPEC_DIR)
EXCLUDED_PACKAGES = set(PROFILE['exclude_packages'])


def collect_optional(package):
    """프로파일에서 제외한 패키지는 수집하지 않는다."""
    if package in EXCLUDED_PACKAGES:
        return [], [], []
    return collect_all(package)


# Collect ONNX Runtime & Tokenizers native binaries and data files
onnx_datas, onnx_binaries, onnx_hidden = collect_optional('onnxruntime')
tok_datas, tok_binaries, tok_hidden = collect_optional('tokenizers')
webview_datas, webview_binaries, webview_hidden = collect_all('webview')
pythonnet_datas, pythonnet_binaries, pythonnet_hidden = collect_all('pythonnet')
winocr_datas, winocr_binaries, winocr_hidden = collect_optional('winocr')
winrt_datas, winrt_binaries, winrt_hidden = collect_optional('winrt')

# Static Bundled Assets (read via sys._MEIPASS / core.paths.BUNDLE_DIR)
added_datas = [
    ('web', 'web'),
    ('utiltools.ico', '.'),
    ('templates', 'templates'),
    ('modules', 'modules'),
    ('models', 'models'),  # exclude_data 에 models 가 있으면 아래 필터에서 빠진다
] + onnx_datas + tok_datas + webview_datas + pythonnet_datas + winocr_datas + winrt_datas

# Hidden dynamic imports required at runtime
hidden_imports = [
    'pystray._win32',
    'bottle',
    'PIL',
    'PIL.Image',
    'PIL.ImageDraw',
    'openpyxl',
    'numpy',
    'core',
    'core.paths',
    'core.tray',
    'core.logger',
    'core.single_instance',
    'core.edge_widget',
    'core.rpc',
    'core.rpc_webview',
    'core.app_mode',
    'core.window_manager',
    'core.hang_watchdog',
    'core.webview_orphans',
    'core.webview_flags',
    'core.storage_migration',
    'core.lazy',
    'core.lifecycle',
    'core.dialogs',
    'core.http_security',
    'core.http_server',
    'core.modules',
    'core.fullscreen_guard',
    'services',
    'websocket',
    'winocr',
    'winrt.windows.media.ocr',
    'winrt.windows.globalization',
    'winrt.windows.storage.streams',
    'winrt.windows.graphics.imaging',
]
# 프로파일에서 뺀 패키지(winocr, winrt.* 등)는 hidden import 에서도 뺀다
hidden_imports = [h for h in hidden_imports if h.split('.')[0] not in EXCLUDED_PACKAGES]
hidden_imports += PROFILE['services'] + onnx_hidden + tok_hidden + webview_hidden + pythonnet_hidden + winocr_hidden + winrt_hidden


a = Analysis(
    ['main.py'],
    pathex=['.'],
    binaries=onnx_binaries + tok_binaries + webview_binaries + pythonnet_binaries + winocr_binaries + winrt_binaries,
    datas=added_datas,
    hiddenimports=hidden_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['matplotlib', 'scipy', 'torch', 'pandas', 'IPython', 'pytest', 'unittest', 'tkinter', '_tkinter',
              'eel', 'gevent', 'geventwebsocket', 'bottle_websocket', 'greenlet', 'zope.event', 'zope.interface'] + sorted(EXCLUDED_PACKAGES),
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

# 프로파일에서 뺀 모듈의 매니페스트/패널/스크립트와 제외 데이터를 번들에서 제거한다
a.datas = [d for d in a.datas if not build_profile.is_excluded_path(d[0], PROFILE['exclude_prefixes'])]

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='UtilTools',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='utiltools.ico'
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name=PROFILE['dist_name']
)
