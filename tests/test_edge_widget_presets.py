"""
tests/test_edge_widget_presets.py
Unit tests for Edge Widget handle presets, config persistence, fullscreen state
notifications, tray menu generation, and system metrics API.
"""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "scripts"))
import env_isolation  # core/services 임포트보다 먼저 호출: 실제 data/app.db 보호
env_isolation.bootstrap()
import core.edge_widget as edge_widget
from core.edge_widget import (
    DEFAULT_HANDLE_PRESET,
    HANDLE_PRESETS,
    EdgeWidgetConfig,
    EdgeWidgetManager,
    WidgetState,
)
from core.tray import build_handle_size_menu_items
from services.system_service import get_system_metrics


class TestEdgeWidgetPresets(unittest.TestCase):
    def test_handle_presets_definitions_and_order(self):
        self.assertEqual(DEFAULT_HANDLE_PRESET, "slim")
        self.assertEqual(list(HANDLE_PRESETS.keys()), ["default", "slim", "compact", "stick"])

        expected = {
            "default": (30, 102, "hud"),
            "slim": (24, 82, "icon"),
            "compact": (18, 64, "ring"),
            "stick": (12, 68, "stick"),
        }
        for key, (w, h, mode) in expected.items():
            preset = HANDLE_PRESETS[key]
            self.assertEqual(preset["width"], w)
            self.assertEqual(preset["height"], h)
            self.assertEqual(preset["mode"], mode)
            self.assertTrue(preset["label"])

    def test_config_roundtrip_and_invalid_fallback(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            cfg_path = os.path.join(tmp_dir, "widget_config.json")
            with (
                mock.patch.object(edge_widget, "DATA_DIR", tmp_dir),
                mock.patch.object(edge_widget, "WIDGET_CONFIG_PATH", cfg_path),
            ):
                for key in ("default", "slim", "compact", "stick"):
                    cfg = EdgeWidgetConfig(edge="left", offset_ratio=0.42, handle_size=key)
                    cfg.save()
                    loaded = EdgeWidgetConfig.load()
                    self.assertEqual(loaded.handle_size, key)
                    self.assertEqual(loaded.edge, "left")
                    self.assertAlmostEqual(loaded.offset_ratio, 0.42, places=4)

                with open(cfg_path, "w", encoding="utf-8") as f:
                    json.dump({"handle_size": "nonexistent_preset"}, f)

                fallback = EdgeWidgetConfig.load()
                self.assertEqual(fallback.handle_size, "slim")

    def test_fullscreen_change_notifies_client_state(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            cfg_path = os.path.join(tmp_dir, "widget_config.json")
            with (
                mock.patch.object(edge_widget, "DATA_DIR", tmp_dir),
                mock.patch.object(edge_widget, "WIDGET_CONFIG_PATH", cfg_path),
            ):
                mgr = EdgeWidgetManager()
                mgr._hwnd = None
                mgr._notify_client_state = mock.MagicMock()

                mgr._handle_fullscreen_change(True)
                self.assertEqual(mgr.state, WidgetState.SUPPRESSED)
                mgr._notify_client_state.assert_called_once_with(WidgetState.SUPPRESSED)

                mgr._notify_client_state.reset_mock()
                mgr._handle_fullscreen_change(False)
                self.assertEqual(mgr.state, WidgetState.COLLAPSED)
                mgr._notify_client_state.assert_called_once_with(WidgetState.COLLAPSED)

                mgr._notify_client_state.reset_mock()
                mgr._handle_fullscreen_change(False)
                self.assertEqual(mgr.state, WidgetState.COLLAPSED)
                mgr._notify_client_state.assert_not_called()

    def test_tray_build_handle_size_menu_items(self):
        selected = []

        def make_action(key):
            return lambda icon=None, item=None: selected.append(key)

        def is_checked(key):
            return lambda item=None: key == "stick"

        items = build_handle_size_menu_items(make_action, is_checked)
        self.assertEqual(len(items), len(HANDLE_PRESETS))
        self.assertEqual(
            [item.text for item in items],
            [preset["label"] for preset in HANDLE_PRESETS.values()],
        )

        checked_flags = [bool(item.checked) for item in items]
        self.assertEqual(checked_flags, [False, False, False, True])

        items[3](None)
        self.assertEqual(selected, ["stick"])

    def test_get_system_metrics_two_calls(self):
        first = get_system_metrics()
        time.sleep(0.05)
        second = get_system_metrics()

        for res in (first, second):
            self.assertEqual(res.get("status"), "success")
            data = res.get("data", {})
            cpu = data.get("cpu_percent")
            mem = data.get("memory_percent")
            self.assertIsInstance(cpu, (int, float))
            self.assertIsInstance(mem, (int, float))
            self.assertGreaterEqual(cpu, 0)
            self.assertLessEqual(cpu, 100)
            self.assertGreaterEqual(mem, 0)
            self.assertLessEqual(mem, 100)


if __name__ == "__main__":
    unittest.main()
