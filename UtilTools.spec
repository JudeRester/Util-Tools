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

# Collect ONNX Runtime & Tokenizers native binaries and data files
onnx_datas, onnx_binaries, onnx_hidden = collect_all('onnxruntime')
tok_datas, tok_binaries, tok_hidden = collect_all('tokenizers')
webview_datas, webview_binaries, webview_hidden = collect_all('webview')
pythonnet_datas, pythonnet_binaries, pythonnet_hidden = collect_all('pythonnet')
winocr_datas, winocr_binaries, winocr_hidden = collect_all('winocr')
winrt_datas, winrt_binaries, winrt_hidden = collect_all('winrt')

# Static Bundled Assets (read via sys._MEIPASS / core.paths.BUNDLE_DIR)
added_datas = [
    ('web', 'web'),
    ('utiltools.ico', '.'),
    ('templates', 'templates'),
    ('modules', 'modules'),
    ('models', 'models'),
] + onnx_datas + tok_datas + webview_datas + pythonnet_datas + winocr_datas + winrt_datas

# Hidden dynamic imports required at runtime
hidden_imports = [
    'pystray._win32',
    'engineio.async_drivers.threading',
    'bottle',
    'bottle_websocket',
    'tkinter',
    'tkinter.filedialog',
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
    'core.rpc_eel',
    'core.lazy',
    'core.lifecycle',
    'core.dialogs',
    'core.modules',
    'core.fullscreen_guard',
    'services',
    'services.db_service',
    'services.system_service',
    'services.shortcuts_service',
    'services.quick_launch_service',
    'services.generator_service',
    'services.dialog_service',
    'services.notes_service',
    'services.calendar_service',
    'services.diagram_service',
    'services.settings_service',
    'services.backup_service',
    'services.ai_search_service',
    'services.csv_service',
    'services.markdown_service',
    'services.email_service',
    'services.mock_data_service',
    'services.redmine_service',
    'services.image_service',
    'services.whisper_service',
    'services.ocr_service',
    'services.diff_service',
    'services.qr_service',
    'services.imap_service',
    'services.stock_service',
    'websocket',
    'winocr',
    'winrt.windows.media.ocr',
    'winrt.windows.globalization',
    'winrt.windows.storage.streams',
    'winrt.windows.graphics.imaging',
] + onnx_hidden + tok_hidden + webview_hidden + pythonnet_hidden + winocr_hidden + winrt_hidden


a = Analysis(
    ['main.py'],
    pathex=['.'],
    binaries=onnx_binaries + tok_binaries + webview_binaries + pythonnet_binaries + winocr_binaries + winrt_binaries,
    datas=added_datas,
    hiddenimports=hidden_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['matplotlib', 'scipy', 'torch', 'pandas', 'IPython', 'pytest', 'unittest'],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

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
    name='UtilTools'
)
