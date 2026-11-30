#!/usr/bin/env python3
"""
WiZ Studio - Sleek Dark-Glass PySide6 Control Hub.
Features multi-interface auto-discovery, beat-predictive strobe & audio visualizer,
bezel-weighted screen ambilight, Valorant HUD sync, LED color calibration, and system tray.
"""

import asyncio
import colorsys
import ipaddress
import math
import queue
import sys
import time
from typing import Optional, Tuple

from PySide6.QtCore import Qt, QThread, Signal, QTimer, QRect, QRectF
from PySide6.QtGui import (
    QColor, QImage, QPixmap, QPainter, QPen, QFont,
    QLinearGradient, QIcon, QAction, QPainterPath
)
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout,
    QLabel, QPushButton, QSlider, QFrame, QStackedWidget, QCheckBox,
    QButtonGroup, QTextEdit, QColorDialog, QComboBox, QSystemTrayIcon,
    QMenu, QInputDialog, QSizePolicy
)

from pywizlight import wizlight, PilotBuilder
from pywizlight.utils import percent_to_hex

from discover_wiz import discover_bulbs_list
from wiz_app_shortcut import ensure_desktop_integration
from wiz_color import color_corrector
from wiz_screen_sync import WizScreenSync
from wiz_music_sync import WizMusicSync
from wiz_alerts import WizNotificationAlerts
from wiz_valorant import WizValorantEngine

UI_FONT = "Inter Variable"
MONO_FONT = "JetBrains Mono"


def kelvin_to_rgb(kelvin: int) -> Tuple[int, int, int]:
    """Convert white temperature Kelvin (2200-6500) to approximate sRGB tuple."""
    temp = kelvin / 100.0
    if temp <= 66:
        r = 255
        g = max(0, min(255, int(99.4708025861 * math.log(temp) - 161.1195681661)))
        b = 0 if temp <= 19 else max(0, min(255, int(138.5177312231 * math.log(temp - 10) - 305.0447927307)))
    else:
        r = max(0, min(255, int(329.698727446 * ((temp - 60) ** -0.1332047592))))
        g = max(0, min(255, int(288.1221695283 * ((temp - 60) ** -0.0755148492))))
        b = 255
    return (r, g, b)


def generate_spectrum_image(width: int, height: int) -> QImage:
    """Generate 2D HSV spectrum QImage without Pillow."""
    buf = bytearray(width * height * 3)
    idx = 0
    for y in range(height):
        sat = 1.0 - (y / float(height))
        for x in range(width):
            hue = x / float(width)
            r, g, b = colorsys.hsv_to_rgb(hue, sat, 1.0)
            buf[idx] = int(r * 255)
            buf[idx + 1] = int(g * 255)
            buf[idx + 2] = int(b * 255)
            idx += 3
    return QImage(bytes(buf), width, height, width * 3, QImage.Format_RGB888).copy()


class DiscoveryWorker(QThread):
    """Background thread for UDP broadcast discovery."""
    bulbs_discovered = Signal(list)

    def run(self):
        try:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            bulbs = loop.run_until_complete(discover_bulbs_list(wait_time=1.0))
            ip_list = [b.ip for b in bulbs]
            loop.close()
            self.bulbs_discovered.emit(ip_list)
        except Exception:
            self.bulbs_discovered.emit([])


class QtNetworkWorker(QThread):
    """Worker thread managing asyncio WiZ pilot and state commands."""
    gui_signal = Signal(str, object)

    def __init__(self, bulb_ip: str, command_queue: queue.Queue):
        super().__init__()
        self.bulb_ip = bulb_ip
        self.command_queue = command_queue
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self.bulb: Optional[wizlight] = None
        self.running = True

    def switch_bulb(self, new_ip: str):
        self.bulb_ip = new_ip
        if self.loop is not None:
            self.command_queue.put(('switch_bulb', {'ip': new_ip}))

    def run(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self.bulb = wizlight(self.bulb_ip)
        self.loop.run_until_complete(self._execute_get_state())

        while self.running:
            try:
                task = self.command_queue.get(timeout=0.2)
                if task is None:
                    break
                cmd_type, kwargs = task
                self.loop.run_until_complete(self._process_command(cmd_type, kwargs))
                self.command_queue.task_done()
            except queue.Empty:
                continue
            except Exception as exc:
                self.gui_signal.emit('log', f"Worker Error: {exc}")

        self.loop.close()

    @staticmethod
    def _build_rgb_pilot(rgb: Tuple[int, int, int], b_hex: int) -> PilotBuilder:
        r_o, g_o, b_o, c_o, w_o = color_corrector.map_rgb(*rgb)
        if c_o > 0 or w_o > 0:
            return PilotBuilder(rgbww=(r_o, g_o, b_o, c_o, w_o), brightness=b_hex)
        return PilotBuilder(rgb=(r_o, g_o, b_o), brightness=b_hex)

    async def _process_command(self, cmd_type: str, kwargs: dict):
        try:
            if cmd_type == 'switch_bulb':
                self.bulb_ip = kwargs.get('ip', self.bulb_ip)
                self.bulb = wizlight(self.bulb_ip)
                return
            if cmd_type == 'turn_on':
                brightness = kwargs.get('brightness', 100)
                b_hex = percent_to_hex(brightness)
                colortemp = kwargs.get('colortemp')
                rgb = kwargs.get('rgb')
                if rgb:
                    pilot = self._build_rgb_pilot(rgb, b_hex)
                elif colortemp:
                    pilot = PilotBuilder(colortemp=colortemp, brightness=b_hex)
                else:
                    pilot = PilotBuilder(brightness=b_hex)
                await asyncio.wait_for(self.bulb.turn_on(pilot), timeout=1.5)
                self.gui_signal.emit('status_bar', f"ONLINE · {self.bulb_ip}")
                self.gui_signal.emit('log', f"Bulb ON ({self.bulb_ip})")

            elif cmd_type == 'turn_off':
                await asyncio.wait_for(self.bulb.turn_off(), timeout=1.5)
                self.gui_signal.emit('status_bar', f"ONLINE · {self.bulb_ip}")
                self.gui_signal.emit('log', f"Bulb OFF ({self.bulb_ip})")

            elif cmd_type == 'set_brightness':
                val = kwargs.get('brightness', 100)
                b_hex = percent_to_hex(val)
                await asyncio.wait_for(self.bulb.turn_on(PilotBuilder(brightness=b_hex)), timeout=1.5)
                self.gui_signal.emit('status_bar', f"ONLINE · {self.bulb_ip}")
                self.gui_signal.emit('log', f"Brightness -> {val}%")

            elif cmd_type == 'set_colortemp':
                temp = kwargs.get('colortemp', 4000)
                bright = kwargs.get('brightness', 100)
                b_hex = percent_to_hex(bright)
                await asyncio.wait_for(self.bulb.turn_on(PilotBuilder(colortemp=temp, brightness=b_hex)), timeout=1.5)
                self.gui_signal.emit('status_bar', f"ONLINE · {self.bulb_ip}")
                self.gui_signal.emit('log', f"Color Temp -> {temp}K")

            elif cmd_type == 'set_rgb':
                rgb = kwargs.get('rgb', (255, 255, 255))
                bright = kwargs.get('brightness', 100)
                b_hex = percent_to_hex(bright)
                await asyncio.wait_for(self.bulb.turn_on(self._build_rgb_pilot(rgb, b_hex)), timeout=1.5)
                self.gui_signal.emit('status_bar', f"ONLINE · {self.bulb_ip}")
                self.gui_signal.emit('log', f"RGB -> {rgb}")

            elif cmd_type == 'get_state':
                await self._execute_get_state()

        except asyncio.TimeoutError:
            self.gui_signal.emit('status_bar', f"TIMEOUT · {self.bulb_ip}")
            self.gui_signal.emit('log', f"Timeout reaching {self.bulb_ip}")
        except Exception as e:
            err_str = str(e)
            if "broadcast" in err_str.lower() or "cancel" in err_str.lower():
                err_str = "UDP latency jitter"
            self.gui_signal.emit('log', f"Notice: {err_str}")

    async def _execute_get_state(self):
        try:
            await asyncio.wait_for(self.bulb.updateState(), timeout=1.5)
            state = self.bulb.state
            if state is not None:
                is_on = state.get_state() if hasattr(state, 'get_state') else bool(state)
                pilot_res = getattr(state, 'pilotResult', None) or {}
                if 'dimming' in pilot_res and pilot_res['dimming'] is not None:
                    brightness = max(0, min(100, int(pilot_res['dimming'])))
                else:
                    raw_b = state.get_brightness() if hasattr(state, 'get_brightness') else None
                    brightness = max(0, min(100, round(raw_b * 100 / 255))) if raw_b is not None else None
                color_temp = state.get_colortemp() if hasattr(state, 'get_colortemp') else getattr(state, 'color_temp', None)
                rgb = state.get_rgb() if hasattr(state, 'get_rgb') else getattr(state, 'rgb', None)
                self.gui_signal.emit('state_update', {
                    'state': is_on,
                    'brightness': brightness,
                    'color_temp': color_temp,
                    'rgb': rgb
                })
            self.gui_signal.emit('status_bar', f"ONLINE · {self.bulb_ip}")
        except Exception:
            self.gui_signal.emit('status_bar', f"OFFLINE · {self.bulb_ip}")


class AudioVisualizerWidget(QWidget):
    """Real-time oscilloscope waveform and 3-band spectrum monitor."""

    def __init__(self, music_sync: WizMusicSync, parent=None):
        super().__init__(parent)
        self.music_sync = music_sync
        self.setFixedHeight(124)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.update)
        self.timer.start(33)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        w, h = self.width(), self.height()
        painter.setBrush(QColor("#141416"))
        painter.setPen(QPen(QColor(255, 255, 255, 18), 1))
        painter.drawRoundedRect(QRectF(0.5, 0.5, w - 1, h - 1), 12, 12)

        telemetry = self.music_sync.get_telemetry()
        if not telemetry['running']:
            painter.setPen(QColor("#8e8e93"))
            painter.setFont(QFont(UI_FONT, 10))
            painter.drawText(self.rect(), Qt.AlignCenter, "Enable Music Sync to view live waveform & spectrum")
            return

        bass, mid, high = telemetry['smooth']
        is_beat = telemetry['is_beat']
        theme_name = telemetry['theme'].upper()
        r, g, b = telemetry['rgb']
        waveform = telemetry.get('waveform', [])

        wave_w = max(80, w - 150)
        wave_h = 46
        wave_cy = 32

        if waveform and len(waveform) > 1:
            dx = wave_w / float(len(waveform) - 1)
            path = QPainterPath()
            y0 = max(8.0, min(wave_cy + wave_h / 2.0, wave_cy - waveform[0] * (wave_h / 2.0) * 1.8))
            path.moveTo(16.0, y0)
            for i in range(1, len(waveform)):
                px = 16.0 + i * dx
                py = max(8.0, min(wave_cy + wave_h / 2.0, wave_cy - waveform[i] * (wave_h / 2.0) * 1.8))
                path.lineTo(px, py)

            painter.setBrush(Qt.NoBrush)
            painter.setPen(QPen(QColor(r, g, b, 55), 4))
            painter.drawPath(path)
            painter.setPen(QPen(QColor(max(60, r), max(60, g), max(60, b), 235), 1.8))
            painter.drawPath(path)

        bar_w = (wave_w - 20) / 3.0
        by = h - 24
        bands_data = [
            ("BASS", bass, QColor("#ff453a"), QColor("#ff375f")),
            ("MID", mid, QColor("#0a84ff"), QColor("#5e5ce6")),
            ("HIGH", high, QColor("#30d158"), QColor("#64d2ff")),
        ]
        for i, (lbl, val, c_top, c_bot) in enumerate(bands_data):
            bx = 16.0 + i * (bar_w + 10.0)
            bh = max(3.0, min(30.0, val * 45.0))
            painter.setBrush(QColor("#242426"))
            painter.setPen(Qt.NoPen)
            painter.drawRoundedRect(QRectF(bx, by - 30.0, bar_w, 30.0), 4, 4)

            grad = QLinearGradient(bx, by - bh, bx, by)
            grad.setColorAt(0.0, c_top)
            grad.setColorAt(1.0, c_bot)
            painter.setBrush(grad)
            painter.drawRoundedRect(QRectF(bx, by - bh, bar_w, bh), 4, 4)

            painter.setPen(QColor("#8e8e93"))
            painter.setFont(QFont(UI_FONT, 8, QFont.DemiBold))
            painter.drawText(QRect(int(bx), h - 19, int(bar_w), 14), Qt.AlignCenter, lbl)

        beat_x = w - 68
        beat_y = h // 2 - 8
        if is_beat:
            painter.setBrush(QColor(r, g, b, 70))
            painter.setPen(Qt.NoPen)
            painter.drawEllipse(beat_x - 24, beat_y - 24, 48, 48)
            painter.setBrush(QColor("#ffffff"))
            painter.drawEllipse(beat_x - 16, beat_y - 16, 32, 32)
        else:
            painter.setBrush(QColor(r, g, b))
            painter.setPen(QPen(QColor(255, 255, 255, 35), 1))
            painter.drawEllipse(beat_x - 15, beat_y - 15, 30, 30)

        painter.setPen(QColor("#8e8e93"))
        painter.setFont(QFont(UI_FONT, 8, QFont.DemiBold))
        painter.drawText(QRect(w - 132, h - 21, 128, 15), Qt.AlignCenter, theme_name)


class ScreenPreviewWidget(QWidget):
    """Real-time ambient color and spatial edge preview."""

    def __init__(self, screen_sync: WizScreenSync, parent=None):
        super().__init__(parent)
        self.screen_sync = screen_sync
        self.setFixedHeight(84)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.update)
        self.timer.start(50)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        w, h = self.width(), self.height()
        painter.setBrush(QColor("#141416"))
        painter.setPen(QPen(QColor(255, 255, 255, 18), 1))
        painter.drawRoundedRect(QRectF(0.5, 0.5, w - 1, h - 1), 12, 12)

        telemetry = self.screen_sync.get_telemetry()
        if not telemetry['running']:
            painter.setPen(QColor("#8e8e93"))
            painter.setFont(QFont(UI_FONT, 10))
            painter.drawText(self.rect(), Qt.AlignCenter, "Enable Screen Match to preview ambient color")
            return

        r, g, b = telemetry['rgb']
        region = telemetry['region'].replace('_', ' ').upper()
        gy = (h - 48) // 2

        painter.setBrush(QColor(r, g, b))
        painter.setPen(QPen(QColor(255, 255, 255, 45), 1))
        painter.drawRoundedRect(QRectF(18, gy, 72, 48), 10, 10)

        painter.setPen(QColor("#f5f5f7"))
        painter.setFont(QFont(MONO_FONT, 11, QFont.DemiBold))
        painter.drawText(106, gy + 20, f"#{r:02X}{g:02X}{b:02X}  ({r}, {g}, {b})")
        painter.setPen(QColor("#8e8e93"))
        painter.setFont(QFont(UI_FONT, 9))
        painter.drawText(106, gy + 39, f"Zone: {region}")


class ValorantStatusWidget(QWidget):
    """Real-time Valorant telemetry & HUD pulse monitor."""

    def __init__(self, valo_engine: WizValorantEngine, parent=None):
        super().__init__(parent)
        self.valo_engine = valo_engine
        self.setFixedHeight(88)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.update)
        self.timer.start(33)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        w, h = self.width(), self.height()
        painter.setBrush(QColor("#141416"))
        painter.setPen(QPen(QColor(255, 255, 255, 18), 1))
        painter.drawRoundedRect(QRectF(0.5, 0.5, w - 1, h - 1), 12, 12)

        telemetry = self.valo_engine.get_telemetry()
        if not telemetry['running']:
            painter.setPen(QColor("#8e8e93"))
            painter.setFont(QFont(UI_FONT, 10))
            painter.drawText(self.rect(), Qt.AlignCenter, "Enable Valorant Engine to monitor live HUD telemetry")
            return

        r, g, b = telemetry['rgb']
        status = telemetry['status']
        agent = telemetry['agent']
        fps = telemetry['fps']
        spike_rem = telemetry['spike_remaining']

        status_colors = {
            "IDLE": QColor("#0a84ff"),
            "DAMAGE": QColor("#ff453a"),
            "LOW HP": QColor("#ff453a"),
            "KILL": QColor("#ff9f0a"),
            "SPIKE": QColor("#ff9f0a"),
            "PING": QColor("#64d2ff"),
        }
        sy = (h - 52) // 2
        painter.setBrush(QColor(r, g, b))
        painter.setPen(QPen(QColor(255, 255, 255, 45), 1))
        painter.drawRoundedRect(QRectF(18, sy, 52, 52), 10, 10)

        painter.setPen(status_colors.get(status, QColor("#f5f5f7")))
        painter.setFont(QFont(UI_FONT, 11, QFont.Bold))
        painter.drawText(84, sy + 18, status)

        painter.setPen(QColor("#8e8e93"))
        painter.setFont(QFont(UI_FONT, 9))
        sub = f"Spike: {spike_rem}s" if spike_rem is not None else "Live UDP telemetry active"
        painter.drawText(84, sy + 36, f"{agent} · {fps} FPS · {sub}")


class SpectrumWidget(QWidget):
    """Responsive rounded 2D HSV interactive spectrum picker."""
    colorPicked = Signal(int, int, int)

    def __init__(self, width=520, height=84, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(height)
        self.setFixedHeight(height)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setCursor(Qt.CrossCursor)
        self.norm_pos = (0.5, 0.5)
        self.pixmap_bg = QPixmap.fromImage(generate_spectrum_image(width, height))

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()

        clip = QPainterPath()
        clip.addRoundedRect(QRectF(0, 0, w, h), 10, 10)
        painter.setClipPath(clip)
        painter.drawPixmap(self.rect(), self.pixmap_bg)
        painter.setClipping(False)

        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(QColor(255, 255, 255, 28), 1))
        painter.drawRoundedRect(QRectF(0.5, 0.5, w - 1, h - 1), 10, 10)

        x = int(self.norm_pos[0] * (w - 1))
        y = int(self.norm_pos[1] * (h - 1))
        painter.setPen(QPen(QColor(0, 0, 0, 140), 3))
        painter.drawEllipse(x - 7, y - 7, 14, 14)
        painter.setPen(QPen(QColor("#ffffff"), 2))
        painter.drawEllipse(x - 7, y - 7, 14, 14)

    def mousePressEvent(self, event):
        self._handle_mouse(event)

    def mouseMoveEvent(self, event):
        self._handle_mouse(event)

    def _handle_mouse(self, event):
        pos = event.position().toPoint()
        w = max(2, self.width())
        h = max(2, self.height())
        nx = max(0.0, min(1.0, pos.x() / float(w - 1)))
        ny = max(0.0, min(1.0, pos.y() / float(h - 1)))
        self.norm_pos = (nx, ny)
        self.update()

        r, g, b = colorsys.hsv_to_rgb(nx, 1.0 - ny, 1.0)
        self.colorPicked.emit(int(r * 255), int(g * 255), int(b * 255))


class WizCyberStudioQt(QMainWindow):
    """Main macOS / Isle Dark-Glass GUI Hub for WiZ Smart Bulbs."""

    def __init__(self, bulb_ip: Optional[str] = None):
        super().__init__()
        self.bulb_ip = bulb_ip if bulb_ip else "192.168.1.10"
        self.command_queue = queue.Queue()

        self.screen_sync = WizScreenSync(self.bulb_ip)
        self.music_sync = WizMusicSync(self.bulb_ip)
        self.alerts = WizNotificationAlerts(self.bulb_ip)
        self.valorant_engine = WizValorantEngine(self.bulb_ip, agent="Sage", preset="competitive")

        self.setWindowTitle(f"WiZ Studio — {self.bulb_ip}")
        self.resize(820, 620)
        self.setMinimumSize(740, 560)

        self.power_state = True
        self.brightness_val = 100
        self.latency_fps_val = 50
        self.color_temp_val = 4000
        self.rgb_val = (255, 255, 255)
        self.mode_is_rgb = False
        self.debounce_timers = {}
        self._ignore_polls_until = 0.0

        self.custom_scenes = {
            "Neon": ("rgb", (255, 0, 128), 100),
            "Cinema": ("temp", 2400, 40),
            "Daylight": ("temp", 5000, 95),
            "Night": ("temp", 2200, 15),
            "Violet": ("rgb", (130, 0, 255), 85),
        }

        self.setup_stylesheet()
        self.setup_ui()
        self.setup_tray_icon()

        self.worker = QtNetworkWorker(self.bulb_ip, self.command_queue)
        self.worker.gui_signal.connect(self.handle_gui_signal)
        self.worker.start()

        self.discovery_worker = DiscoveryWorker()
        self.discovery_worker.bulbs_discovered.connect(self.on_discovery_results)

        self.poll_timer = QTimer(self)
        self.poll_timer.timeout.connect(self.schedule_periodic_state_poll)
        self.poll_timer.start(8000)

        if bulb_ip is None:
            self.start_network_discovery()

    def setup_stylesheet(self):
        self.setStyleSheet(f"""
            QMainWindow {{
                background-color: #0b0b0d;
            }}
            QWidget {{
                color: #f5f5f7;
                font-family: '{UI_FONT}', 'Inter', 'SF Pro Display', 'Segoe UI', sans-serif;
                font-size: 13px;
            }}
            QFrame#Sidebar {{
                background-color: #121214;
                border-right: 1px solid rgba(255, 255, 255, 0.07);
            }}
            QFrame#Card {{
                background-color: #1c1c1e;
                border: 1px solid rgba(255, 255, 255, 0.07);
                border-radius: 14px;
            }}
            QFrame#SubCard {{
                background-color: #141416;
                border: 1px solid rgba(255, 255, 255, 0.06);
                border-radius: 12px;
            }}
            QLabel#SectionTitle {{
                color: #8e8e93;
                font-size: 11px;
                font-weight: 600;
            }}
            QLabel#PageTitle {{
                color: #ffffff;
                font-size: 18px;
                font-weight: 700;
            }}
            QLabel#ValueBadge {{
                color: #ebebf5;
                font-family: '{MONO_FONT}', 'Consolas', monospace;
                font-size: 12px;
                font-weight: 600;
            }}
            QPushButton {{
                background-color: #2c2c2e;
                color: #f5f5f7;
                border: none;
                border-radius: 9px;
                padding: 7px 14px;
                font-weight: 600;
            }}
            QPushButton:hover {{
                background-color: #3a3a3c;
            }}
            QPushButton:pressed {{
                background-color: #48484a;
            }}
            QPushButton:checked {{
                background-color: #0a84ff;
                color: #ffffff;
            }}
            QPushButton#NavBtn {{
                background-color: transparent;
                color: #98989d;
                text-align: left;
                padding: 9px 12px;
                border-radius: 9px;
                font-size: 13px;
                font-weight: 600;
            }}
            QPushButton#NavBtn:hover {{
                background-color: rgba(255, 255, 255, 0.06);
                color: #ffffff;
            }}
            QPushButton#NavBtn:checked {{
                background-color: rgba(10, 132, 255, 0.18);
                color: #0a84ff;
            }}
            QPushButton#PrimaryBtn {{
                background-color: #0a84ff;
                color: #ffffff;
            }}
            QPushButton#PrimaryBtn:hover {{
                background-color: #409cff;
            }}
            QPushButton#PowerOnBtn {{
                background-color: rgba(48, 209, 88, 0.18);
                color: #30d158;
                border: 1px solid rgba(48, 209, 88, 0.35);
                border-radius: 10px;
                font-weight: 700;
            }}
            QPushButton#PowerOnBtn:hover {{
                background-color: rgba(48, 209, 88, 0.28);
            }}
            QPushButton#PowerOffBtn {{
                background-color: #2c2c2e;
                color: #98989d;
                border: 1px solid rgba(255, 255, 255, 0.08);
                border-radius: 10px;
                font-weight: 700;
            }}
            QPushButton#PowerOffBtn:hover {{
                background-color: #3a3a3c;
                color: #ffffff;
            }}
            QPushButton#AlertBtn {{
                background-color: rgba(255, 159, 10, 0.16);
                color: #ff9f0a;
                border: 1px solid rgba(255, 159, 10, 0.30);
            }}
            QPushButton#AlertBtn:hover {{
                background-color: rgba(255, 159, 10, 0.26);
            }}
            QSlider::groove:horizontal {{
                height: 5px;
                background: #2c2c2e;
                border-radius: 2px;
            }}
            QSlider::sub-page:horizontal {{
                background: #0a84ff;
                border-radius: 2px;
            }}
            QSlider::handle:horizontal {{
                background: #ffffff;
                width: 16px;
                height: 16px;
                margin: -6px 0;
                border-radius: 8px;
            }}
            QComboBox {{
                background-color: #2c2c2e;
                border: 1px solid rgba(255, 255, 255, 0.08);
                border-radius: 8px;
                padding: 5px 10px;
                color: #f5f5f7;
                font-weight: 600;
            }}
            QComboBox::drop-down {{
                border: none;
                width: 18px;
            }}
            QComboBox QAbstractItemView {{
                background-color: #1c1c1e;
                color: #f5f5f7;
                selection-background-color: #0a84ff;
                border: 1px solid rgba(255, 255, 255, 0.12);
            }}
            QCheckBox {{
                spacing: 8px;
                color: #ebebf5;
                font-weight: 500;
            }}
            QCheckBox::indicator {{
                width: 18px;
                height: 18px;
                border-radius: 5px;
                background-color: #2c2c2e;
                border: 1px solid rgba(255, 255, 255, 0.14);
            }}
            QCheckBox::indicator:checked {{
                background-color: #0a84ff;
                border-color: #0a84ff;
            }}
            QTextEdit {{
                background-color: #141416;
                color: #98989d;
                font-family: '{MONO_FONT}', 'Consolas', monospace;
                font-size: 12px;
                border: 1px solid rgba(255, 255, 255, 0.07);
                border-radius: 12px;
                padding: 8px;
            }}
        """)

    def _make_card(self) -> Tuple[QFrame, QVBoxLayout]:
        card = QFrame(self)
        card.setObjectName("Card")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(10)
        return card, lay

    def _section_label(self, text: str) -> QLabel:
        lbl = QLabel(text, self)
        lbl.setObjectName("SectionTitle")
        return lbl

    def _value_label(self, text: str) -> QLabel:
        lbl = QLabel(text, self)
        lbl.setObjectName("ValueBadge")
        return lbl

    def setup_ui(self):
        root = QWidget(self)
        self.setCentralWidget(root)
        root_layout = QHBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # ── Left Sidebar ──
        sidebar = QFrame(self)
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(210)
        sb_layout = QVBoxLayout(sidebar)
        sb_layout.setContentsMargins(14, 18, 14, 16)
        sb_layout.setSpacing(10)

        brand_lbl = QLabel("WiZ Studio", self)
        brand_lbl.setStyleSheet("font-size: 17px; font-weight: 700; color: #ffffff;")
        sb_layout.addWidget(brand_lbl)

        self.status_badge = QLabel(f"ONLINE · {self.bulb_ip}", self)
        self.status_badge.setStyleSheet(f"color: #30d158; font-family: '{MONO_FONT}', monospace; font-size: 11px; font-weight: 600;")
        sb_layout.addWidget(self.status_badge)

        dev_row = QHBoxLayout()
        dev_row.setSpacing(6)
        self.bulb_combo = QComboBox(self)
        self.bulb_combo.setEditable(True)
        self.bulb_combo.addItem(self.bulb_ip)
        self.bulb_combo.currentTextChanged.connect(self.on_bulb_ip_changed)
        dev_row.addWidget(self.bulb_combo, 1)

        self.scan_btn = QPushButton("Scan", self)
        self.scan_btn.setFixedWidth(54)
        self.scan_btn.setStyleSheet("padding: 5px 8px; font-size: 12px;")
        self.scan_btn.clicked.connect(self.start_network_discovery)
        dev_row.addWidget(self.scan_btn)
        sb_layout.addLayout(dev_row)

        sb_layout.addSpacing(6)

        # Navigation items
        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        nav_items = [
            ("Controls", 0),
            ("Music Sync", 1),
            ("Screen Match", 2),
            ("Valorant", 3),
            ("Calibration", 4),
            ("Telemetry", 5),
        ]
        for title, idx in nav_items:
            btn = QPushButton(title, self)
            btn.setObjectName("NavBtn")
            btn.setCheckable(True)
            if idx == 0:
                btn.setChecked(True)
            btn.clicked.connect(lambda _, i=idx: self.pages.setCurrentIndex(i))
            self.nav_group.addButton(btn, idx)
            sb_layout.addWidget(btn)

        sb_layout.addStretch()

        credit_lbl = QLabel(
            'Developed &amp; packaged by<br>'
            '<a href="https://github.com/BUTDRILL1" style="color: #0a84ff; text-decoration: none; font-weight: 600;">@BUTDRILL1 (GitHub)</a>',
            self,
        )
        credit_lbl.setAlignment(Qt.AlignCenter)
        credit_lbl.setOpenExternalLinks(True)
        credit_lbl.setStyleSheet("color: #8e8e93; font-size: 11px; padding-bottom: 2px;")
        sb_layout.addWidget(credit_lbl)

        # Pinned Bulb Power & Live Swatch Pod
        pod = QFrame(self)
        pod.setObjectName("Card")
        pod_layout = QHBoxLayout(pod)
        pod_layout.setContentsMargins(10, 10, 10, 10)
        pod_layout.setSpacing(8)

        self.swatch_box = QLabel(self)
        self.swatch_box.setFixedSize(34, 34)
        self.swatch_box.setCursor(Qt.PointingHandCursor)
        self.swatch_box.mousePressEvent = lambda e: self.open_color_picker()
        pod_layout.addWidget(self.swatch_box)

        self.power_btn = QPushButton("Power ON", self)
        self.power_btn.setObjectName("PowerOnBtn")
        self.power_btn.setMinimumHeight(34)
        self.power_btn.clicked.connect(self.toggle_power)
        pod_layout.addWidget(self.power_btn, 1)

        sb_layout.addWidget(pod)
        root_layout.addWidget(sidebar)

        # ── Right Content Stack ──
        self.pages = QStackedWidget(self)
        root_layout.addWidget(self.pages, 1)

        self.tab_controls = QWidget()
        self.tab_music = QWidget()
        self.tab_screen = QWidget()
        self.tab_valorant = QWidget()
        self.tab_advanced = QWidget()
        self.tab_logs = QWidget()

        for page in (
            self.tab_controls,
            self.tab_music,
            self.tab_screen,
            self.tab_valorant,
            self.tab_advanced,
            self.tab_logs,
        ):
            self.pages.addWidget(page)

        self.setup_tab_controls()
        self.setup_tab_music()
        self.setup_tab_screen()
        self.setup_tab_valorant()
        self.setup_tab_advanced()
        self.setup_tab_logs()
        self.update_swatch()

    def _page_layout(self, widget: QWidget, title: str, right_widget: Optional[QWidget] = None) -> QVBoxLayout:
        lay = QVBoxLayout(widget)
        lay.setContentsMargins(22, 18, 22, 18)
        lay.setSpacing(12)
        hdr = QHBoxLayout()
        t_lbl = QLabel(title, self)
        t_lbl.setObjectName("PageTitle")
        hdr.addWidget(t_lbl)
        hdr.addStretch()
        if right_widget is not None:
            hdr.addWidget(right_widget)
        lay.addLayout(hdr)
        return lay

    def setup_tab_controls(self):
        wheel_btn = QPushButton("Color Wheel", self)
        wheel_btn.setObjectName("PrimaryBtn")
        wheel_btn.clicked.connect(self.open_color_picker)
        layout = self._page_layout(self.tab_controls, "Studio Controls", wheel_btn)

        # Brightness & White Temp Card
        sliders_card, sliders_lay = self._make_card()

        b_hdr = QHBoxLayout()
        b_hdr.addWidget(self._section_label("BRIGHTNESS"))
        b_hdr.addStretch()
        self.bright_lbl_1 = self._value_label("100%")
        b_hdr.addWidget(self.bright_lbl_1)
        sliders_lay.addLayout(b_hdr)

        self.bright_slider_1 = QSlider(Qt.Horizontal, self)
        self.bright_slider_1.setRange(0, 100)
        self.bright_slider_1.setValue(100)
        self.bright_slider_1.valueChanged.connect(self.sync_brightness_from_slider)
        sliders_lay.addWidget(self.bright_slider_1)

        t_hdr = QHBoxLayout()
        t_hdr.addWidget(self._section_label("WHITE TEMPERATURE"))
        t_hdr.addStretch()
        self.temp_lbl = self._value_label("4000K")
        t_hdr.addWidget(self.temp_lbl)
        sliders_lay.addLayout(t_hdr)

        self.temp_slider = QSlider(Qt.Horizontal, self)
        self.temp_slider.setRange(2200, 6500)
        self.temp_slider.setValue(4000)
        self.temp_slider.valueChanged.connect(lambda v: self.debounce('temp', self.dispatch_colortemp, v))
        sliders_lay.addWidget(self.temp_slider)
        layout.addWidget(sliders_card)

        # Spectrum Card
        spec_card, spec_lay = self._make_card()
        spec_lay.addWidget(self._section_label("COLOR SPECTRUM"))
        self.spectrum_widget = SpectrumWidget(width=560, height=88, parent=self)
        self.spectrum_widget.colorPicked.connect(self.apply_spectrum_rgb)
        spec_lay.addWidget(self.spectrum_widget)
        layout.addWidget(spec_card)

        # Custom Scenes Card
        scene_card, scene_lay = self._make_card()
        s_hdr = QHBoxLayout()
        s_hdr.addWidget(self._section_label("SCENES"))
        s_hdr.addStretch()
        save_btn = QPushButton("+ Save Current", self)
        save_btn.setStyleSheet("padding: 4px 10px; font-size: 12px;")
        save_btn.clicked.connect(self.save_custom_scene_dialog)
        s_hdr.addWidget(save_btn)
        scene_lay.addLayout(s_hdr)

        self.scene_row = QHBoxLayout()
        self.scene_row.setSpacing(6)
        self.refresh_scene_buttons()
        scene_lay.addLayout(self.scene_row)
        layout.addWidget(scene_card)
        layout.addStretch()

    def refresh_scene_buttons(self):
        while self.scene_row.count():
            item = self.scene_row.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for name, data in self.custom_scenes.items():
            btn = QPushButton(name, self)
            btn.clicked.connect(lambda _, s=data: self.apply_scene_data(s))
            self.scene_row.addWidget(btn)

    def apply_scene_data(self, scene_data: tuple):
        mode, val, bright = scene_data
        self.sync_brightness_from_slider(bright)
        if mode == "rgb":
            self.apply_rgb_preset(val[0], val[1], val[2])
        else:
            self.apply_temp_preset(val)

    def save_custom_scene_dialog(self):
        name, ok = QInputDialog.getText(self, "Save Custom Scene", "Scene name:")
        if ok and name.strip():
            key = name.strip()
            if self.mode_is_rgb:
                self.custom_scenes[key] = ("rgb", self.rgb_val, self.brightness_val)
            else:
                self.custom_scenes[key] = ("temp", self.color_temp_val, self.brightness_val)
            self.refresh_scene_buttons()
            self.log_status(f"Saved scene: {key}")

    def setup_tab_music(self):
        self.music_chk = QCheckBox("Enable Music Sync", self)
        self.music_chk.toggled.connect(self.on_music_sync_toggle)
        layout = self._page_layout(self.tab_music, "Music Beat Sync", self.music_chk)

        self.audio_visualizer = AudioVisualizerWidget(self.music_sync, self)
        layout.addWidget(self.audio_visualizer)

        # Source + Intensity Row
        row_top = QHBoxLayout()
        row_top.setSpacing(10)

        src_card, src_lay = self._make_card()
        src_lay.addWidget(self._section_label("INPUT SOURCE"))
        self.audio_group = QButtonGroup(self)
        self.audio_group.setExclusive(True)
        src_row = QHBoxLayout()
        src_row.setSpacing(6)
        self.radio_sys = QPushButton("System", self)
        self.radio_sys.setCheckable(True)
        self.radio_sys.setChecked(True)
        self.radio_mic = QPushButton("Mic", self)
        self.radio_mic.setCheckable(True)
        self.audio_group.addButton(self.radio_sys)
        self.audio_group.addButton(self.radio_mic)
        self.audio_group.buttonClicked.connect(self.on_audio_source_change)
        src_row.addWidget(self.radio_sys)
        src_row.addWidget(self.radio_mic)
        src_lay.addLayout(src_row)
        row_top.addWidget(src_card, 1)

        int_card, int_lay = self._make_card()
        int_lay.addWidget(self._section_label("INTENSITY"))
        self.strobe_group = QButtonGroup(self)
        self.strobe_group.setExclusive(True)
        int_row = QHBoxLayout()
        int_row.setSpacing(6)
        self.radio_low = QPushButton("Low", self)
        self.radio_low.setCheckable(True)
        self.radio_def = QPushButton("Default", self)
        self.radio_def.setCheckable(True)
        self.radio_def.setChecked(True)
        self.radio_high = QPushButton("High", self)
        self.radio_high.setCheckable(True)
        for b in (self.radio_low, self.radio_def, self.radio_high):
            self.strobe_group.addButton(b)
            int_row.addWidget(b)
        self.strobe_group.buttonClicked.connect(self.on_strobe_preset_change)
        int_lay.addLayout(int_row)
        row_top.addWidget(int_card, 1)

        layout.addLayout(row_top)

        # Themes Card
        theme_card, theme_lay = self._make_card()
        theme_lay.addWidget(self._section_label("THEME"))
        theme_row = QHBoxLayout()
        theme_row.setSpacing(6)
        themes = [("Rainbow", "rainbow"), ("Club", "club"), ("Strobe", "strobe"), ("Fire", "fire"), ("Ocean", "ocean"), ("Sesh", "sesh")]
        self.theme_btns = {}
        for label, key in themes:
            btn = QPushButton(label, self)
            btn.setCheckable(True)
            btn.clicked.connect(lambda _, k=key: self.on_theme_select(k))
            theme_row.addWidget(btn)
            self.theme_btns[key] = btn
        self.theme_btns['rainbow'].setChecked(True)
        theme_lay.addLayout(theme_row)
        layout.addWidget(theme_card)

        # FPS + Brightness + Flash Alert Card
        sync_card, sync_lay = self._make_card()

        l_hdr = QHBoxLayout()
        l_hdr.addWidget(self._section_label("SYNC RATE"))
        l_hdr.addStretch()
        self.latency_lbl_music = self._value_label("50 FPS (20 ms)")
        l_hdr.addWidget(self.latency_lbl_music)
        sync_lay.addLayout(l_hdr)

        self.latency_slider_music = QSlider(Qt.Horizontal, self)
        self.latency_slider_music.setRange(4, 100)
        self.latency_slider_music.setValue(50)
        self.latency_slider_music.valueChanged.connect(self.on_latency_knob_change)
        sync_lay.addWidget(self.latency_slider_music)

        b_hdr = QHBoxLayout()
        b_hdr.addWidget(self._section_label("BRIGHTNESS"))
        b_hdr.addStretch()
        self.bright_lbl_3 = self._value_label("100%")
        b_hdr.addWidget(self.bright_lbl_3)
        sync_lay.addLayout(b_hdr)

        self.bright_slider_3 = QSlider(Qt.Horizontal, self)
        self.bright_slider_3.setRange(0, 100)
        self.bright_slider_3.setValue(100)
        self.bright_slider_3.valueChanged.connect(self.sync_brightness_from_slider)
        sync_lay.addWidget(self.bright_slider_3)

        alert_row = QHBoxLayout()
        self.alerts_chk_music = QCheckBox("Notification Flash Alerts", self)
        self.alerts_chk_music.setChecked(True)
        self.alerts_chk_music.toggled.connect(self.on_alerts_toggle)
        alert_row.addWidget(self.alerts_chk_music)
        alert_row.addStretch()
        test_btn = QPushButton("Test Flash", self)
        test_btn.setObjectName("AlertBtn")
        test_btn.clicked.connect(self.trigger_test_alert)
        alert_row.addWidget(test_btn)
        sync_lay.addLayout(alert_row)

        layout.addWidget(sync_card)
        layout.addStretch()

    def setup_tab_screen(self):
        self.screen_chk = QCheckBox("Enable Screen Match", self)
        self.screen_chk.toggled.connect(self.on_screen_sync_toggle)
        layout = self._page_layout(self.tab_screen, "Screen Ambilight", self.screen_chk)

        self.screen_preview = ScreenPreviewWidget(self.screen_sync, self)
        layout.addWidget(self.screen_preview)

        # Clean Grid Zone Selector
        spatial_card, spatial_lay = self._make_card()
        spatial_lay.addWidget(self._section_label("CAPTURE ZONE"))

        grid = QGridLayout()
        grid.setSpacing(8)
        zones = [
            ("Top Left", "top_left", 0, 0),
            ("Top Center", "top_center", 0, 1),
            ("Top Right", "top_right", 0, 2),
            ("Left Edge", "mid_left", 1, 0),
            ("Full Screen", "full_screen", 1, 1),
            ("Right Edge", "mid_right", 1, 2),
        ]
        self.spatial_btns = {}
        for title, region_id, r, c in zones:
            btn = QPushButton(title, self)
            btn.setCheckable(True)
            btn.setMinimumHeight(38)
            btn.clicked.connect(lambda _, s=region_id: self.on_spatial_select(s))
            grid.addWidget(btn, r, c)
            self.spatial_btns[region_id] = btn

        self.active_spatial = 'full_screen'
        self.update_spatial_ui()
        spatial_lay.addLayout(grid)
        layout.addWidget(spatial_card)

        # Shared Sync Controls
        sync_card, sync_lay = self._make_card()

        l_hdr = QHBoxLayout()
        l_hdr.addWidget(self._section_label("SYNC RATE"))
        l_hdr.addStretch()
        self.latency_lbl = self._value_label("50 FPS (20 ms)")
        l_hdr.addWidget(self.latency_lbl)
        sync_lay.addLayout(l_hdr)

        self.latency_slider = QSlider(Qt.Horizontal, self)
        self.latency_slider.setRange(4, 100)
        self.latency_slider.setValue(50)
        self.latency_slider.valueChanged.connect(self.on_latency_knob_change)
        sync_lay.addWidget(self.latency_slider)

        b_hdr = QHBoxLayout()
        b_hdr.addWidget(self._section_label("BRIGHTNESS"))
        b_hdr.addStretch()
        self.bright_lbl_2 = self._value_label("100%")
        b_hdr.addWidget(self.bright_lbl_2)
        sync_lay.addLayout(b_hdr)

        self.bright_slider_2 = QSlider(Qt.Horizontal, self)
        self.bright_slider_2.setRange(0, 100)
        self.bright_slider_2.setValue(100)
        self.bright_slider_2.valueChanged.connect(self.sync_brightness_from_slider)
        sync_lay.addWidget(self.bright_slider_2)

        alert_row = QHBoxLayout()
        self.alerts_chk = QCheckBox("Notification Flash Alerts", self)
        self.alerts_chk.setChecked(True)
        self.alerts_chk.toggled.connect(self.on_alerts_toggle)
        alert_row.addWidget(self.alerts_chk)
        alert_row.addStretch()
        test_btn = QPushButton("Test Flash", self)
        test_btn.setObjectName("AlertBtn")
        test_btn.clicked.connect(self.trigger_test_alert)
        alert_row.addWidget(test_btn)
        sync_lay.addLayout(alert_row)

        layout.addWidget(sync_card)
        layout.addStretch()

    def setup_tab_valorant(self):
        self.valo_chk = QCheckBox("Enable Valorant Engine", self)
        self.valo_chk.toggled.connect(self.on_valorant_toggle)
        layout = self._page_layout(self.tab_valorant, "Valorant Telemetry", self.valo_chk)

        self.valo_status_widget = ValorantStatusWidget(self.valorant_engine, self)
        layout.addWidget(self.valo_status_widget)

        cfg_card, cfg_lay = self._make_card()

        sel_row = QHBoxLayout()
        sel_row.setSpacing(12)

        ag_col = QVBoxLayout()
        ag_col.addWidget(self._section_label("AGENT PROFILE"))
        self.valo_agent_combo = QComboBox(self)
        for agent in self.valorant_engine.AGENT_PROFILES.keys():
            self.valo_agent_combo.addItem(agent)
        self.valo_agent_combo.setCurrentText("Sage")
        self.valo_agent_combo.currentTextChanged.connect(self.on_valo_agent_changed)
        ag_col.addWidget(self.valo_agent_combo)
        sel_row.addLayout(ag_col, 1)

        md_col = QVBoxLayout()
        md_col.addWidget(self._section_label("PERFORMANCE"))
        self.valo_preset_combo = QComboBox(self)
        self.valo_preset_combo.addItem("Competitive (30 FPS)", "competitive")
        self.valo_preset_combo.addItem("Ultra (50 FPS)", "ultra")
        self.valo_preset_combo.addItem("Chill (15 FPS)", "chill")
        self.valo_preset_combo.currentIndexChanged.connect(self.on_valo_preset_changed)
        md_col.addWidget(self.valo_preset_combo)
        sel_row.addLayout(md_col, 1)

        cfg_lay.addLayout(sel_row)
        cfg_lay.addWidget(self._section_label("REACTIVE TRIGGERS"))

        grid = QGridLayout()
        grid.setSpacing(8)
        self.valo_damage_chk = QCheckBox("Damage Vignette Flash", self)
        self.valo_damage_chk.setChecked(True)
        self.valo_damage_chk.toggled.connect(lambda c: setattr(self.valorant_engine, 'enable_damage_flash', c))
        grid.addWidget(self.valo_damage_chk, 0, 0)

        self.valo_hp_chk = QCheckBox("Low Health Warning", self)
        self.valo_hp_chk.setChecked(True)
        self.valo_hp_chk.toggled.connect(lambda c: setattr(self.valorant_engine, 'enable_hp_monitor', c))
        grid.addWidget(self.valo_hp_chk, 0, 1)

        self.valo_minimap_chk = QCheckBox("Minimap Scanner", self)
        self.valo_minimap_chk.setChecked(True)
        self.valo_minimap_chk.toggled.connect(lambda c: setattr(self.valorant_engine, 'enable_minimap_scanner', c))
        grid.addWidget(self.valo_minimap_chk, 1, 0)

        self.valo_kill_chk = QCheckBox("Elimination Gold Flash", self)
        self.valo_kill_chk.setChecked(True)
        self.valo_kill_chk.toggled.connect(lambda c: setattr(self.valorant_engine, 'enable_kill_flash', c))
        grid.addWidget(self.valo_kill_chk, 1, 1)

        self.valo_spike_chk = QCheckBox("Spike 45s Countdown Strobe", self)
        self.valo_spike_chk.setChecked(True)
        self.valo_spike_chk.toggled.connect(lambda c: setattr(self.valorant_engine, 'enable_spike_strobe', c))
        grid.addWidget(self.valo_spike_chk, 2, 0, 1, 2)
        cfg_lay.addLayout(grid)

        b_hdr = QHBoxLayout()
        b_hdr.addWidget(self._section_label("BRIGHTNESS"))
        b_hdr.addStretch()
        self.bright_lbl_4 = self._value_label("100%")
        b_hdr.addWidget(self.bright_lbl_4)
        cfg_lay.addLayout(b_hdr)

        self.bright_slider_4 = QSlider(Qt.Horizontal, self)
        self.bright_slider_4.setRange(0, 100)
        self.bright_slider_4.setValue(100)
        self.bright_slider_4.valueChanged.connect(self.sync_brightness_from_slider)
        cfg_lay.addWidget(self.bright_slider_4)

        self.valo_calib_btn = QPushButton("Auto-Calibrate Viewport", self)
        self.valo_calib_btn.clicked.connect(self.on_valo_calibrate_clicked)
        cfg_lay.addWidget(self.valo_calib_btn)

        layout.addWidget(cfg_card)
        layout.addStretch()

    def setup_tab_advanced(self):
        self.cal_enable_chk = QCheckBox("Enable LED Calibration", self)
        self.cal_enable_chk.setChecked(color_corrector.enabled)
        self.cal_enable_chk.toggled.connect(self.on_color_calibration_change)
        layout = self._page_layout(self.tab_advanced, "Color Calibration", self.cal_enable_chk)

        cal_card, cal_lay = self._make_card()
        cal_lay.setSpacing(7)

        self.cal_sliders = {}
        self.cal_labels = {}
        specs = [
            ("gamma", "GAMMA", 100, 300, 220, lambda v: f"{v / 100.0:.2f}"),
            ("r_gain", "RED CHANNEL", 40, 120, 100, lambda v: f"{v}%"),
            ("g_gain", "GREEN CHANNEL", 40, 120, 82, lambda v: f"{v}%"),
            ("b_gain", "BLUE CHANNEL", 40, 120, 88, lambda v: f"{v}%"),
            ("rgbw_blend", "RGBW WHITE BLEND", 0, 100, 65, lambda v: f"{v}%"),
            ("white_warmth", "WHITE BALANCE", 0, 100, 50, lambda v: f"{100 - v}% Cool · {v}% Warm"),
        ]

        for key, title, lo, hi, default, fmt in specs:
            hdr = QHBoxLayout()
            hdr.addWidget(self._section_label(title))
            hdr.addStretch()
            val_lbl = self._value_label(fmt(default))
            hdr.addWidget(val_lbl)
            cal_lay.addLayout(hdr)

            slider = QSlider(Qt.Horizontal, self)
            slider.setRange(lo, hi)
            slider.setValue(default)
            slider.valueChanged.connect(self.on_color_calibration_change)
            cal_lay.addWidget(slider)

            self.cal_sliders[key] = (slider, fmt)
            self.cal_labels[key] = val_lbl

        reset_row = QHBoxLayout()
        reset_row.addStretch()
        reset_btn = QPushButton("Reset Defaults", self)
        reset_btn.clicked.connect(self.reset_color_calibration)
        reset_row.addWidget(reset_btn)
        cal_lay.addLayout(reset_row)

        layout.addWidget(cal_card)
        layout.addStretch()

    def on_color_calibration_change(self, _=None):
        color_corrector.enabled = self.cal_enable_chk.isChecked()
        color_corrector.gamma = self.cal_sliders["gamma"][0].value() / 100.0
        color_corrector.r_gain = self.cal_sliders["r_gain"][0].value() / 100.0
        color_corrector.g_gain = self.cal_sliders["g_gain"][0].value() / 100.0
        color_corrector.b_gain = self.cal_sliders["b_gain"][0].value() / 100.0
        color_corrector.rgbw_blend = self.cal_sliders["rgbw_blend"][0].value() / 100.0
        color_corrector.white_warmth = self.cal_sliders["white_warmth"][0].value() / 100.0

        for key, (slider, fmt) in self.cal_sliders.items():
            self.cal_labels[key].setText(fmt(slider.value()))

        if self.power_state and self.mode_is_rgb and not self.music_chk.isChecked() and not self.screen_chk.isChecked():
            self.debounce('cal_rgb', self.dispatch_rgb, None)

    def reset_color_calibration(self):
        color_corrector.reset_defaults()
        defaults = {
            "gamma": 220,
            "r_gain": 100,
            "g_gain": 82,
            "b_gain": 88,
            "rgbw_blend": 65,
            "white_warmth": 50,
        }
        self.cal_enable_chk.blockSignals(True)
        self.cal_enable_chk.setChecked(True)
        self.cal_enable_chk.blockSignals(False)
        for key, val in defaults.items():
            slider, _ = self.cal_sliders[key]
            slider.blockSignals(True)
            slider.setValue(val)
            slider.blockSignals(False)
        self.on_color_calibration_change()

    def setup_tab_logs(self):
        clear_btn = QPushButton("Clear", self)
        clear_btn.clicked.connect(lambda: self.log_text.clear())
        layout = self._page_layout(self.tab_logs, "Telemetry Logs", clear_btn)

        self.log_text = QTextEdit(self)
        self.log_text.setReadOnly(True)
        layout.addWidget(self.log_text, 1)

    def setup_tray_icon(self):
        self.tray_icon = QSystemTrayIcon(self)
        icon_pixmap = QPixmap(32, 32)
        icon_pixmap.fill(Qt.transparent)
        p = QPainter(icon_pixmap)
        p.setRenderHint(QPainter.Antialiasing)
        p.setBrush(QColor("#0a84ff"))
        p.setPen(Qt.NoPen)
        p.drawEllipse(2, 2, 28, 28)
        p.setPen(QColor("#ffffff"))
        p.setFont(QFont(UI_FONT, 12, QFont.Bold))
        p.drawText(icon_pixmap.rect(), Qt.AlignCenter, "W")
        p.end()

        icon = QIcon(icon_pixmap)
        self.tray_icon.setIcon(icon)
        self.setWindowIcon(icon)

        tray_menu = QMenu()
        show_action = QAction("Show WiZ Studio", self)
        show_action.triggered.connect(self.showNormal)
        tray_menu.addAction(show_action)

        power_action = QAction("Toggle Power", self)
        power_action.triggered.connect(self.toggle_power)
        tray_menu.addAction(power_action)

        tray_menu.addSeparator()
        quit_action = QAction("Exit", self)
        quit_action.triggered.connect(self.force_exit)
        tray_menu.addAction(quit_action)

        self.tray_icon.setContextMenu(tray_menu)
        self.tray_icon.activated.connect(self.on_tray_activated)
        self.tray_icon.show()

    def on_tray_activated(self, reason):
        if reason == QSystemTrayIcon.DoubleClick:
            if self.isVisible():
                self.hide()
            else:
                self.showNormal()
                self.activateWindow()

    def start_network_discovery(self):
        self.scan_btn.setEnabled(False)
        self.scan_btn.setText("...")
        self.status_badge.setText("SCANNING...")
        self.log_status("Scanning local network for WiZ bulbs...")
        self.discovery_worker.start()

    def on_discovery_results(self, ips: list):
        self.scan_btn.setEnabled(True)
        self.scan_btn.setText("Scan")

        if ips:
            self.bulb_combo.blockSignals(True)
            self.bulb_combo.clear()
            for ip in ips:
                self.bulb_combo.addItem(ip)
            self.bulb_combo.blockSignals(False)
            self.log_status(f"Discovered {len(ips)} bulb(s): {', '.join(ips)}")
            self.on_bulb_ip_changed(ips[0])
        else:
            self.log_status("No bulbs discovered via broadcast; enter IP manually.")
            self.status_badge.setText(f"ONLINE · {self.bulb_ip}")

    def on_bulb_ip_changed(self, new_ip_text: str):
        ip_clean = new_ip_text.strip()
        try:
            ip_obj = ipaddress.ip_address(ip_clean)
            if ip_obj.version != 4:
                return
            self.bulb_ip = str(ip_obj)
            self.setWindowTitle(f"WiZ Studio — {self.bulb_ip}")
            self.status_badge.setText(f"CONNECTING · {self.bulb_ip}")

            self.worker.switch_bulb(self.bulb_ip)
            self.screen_sync.set_bulb_ip(self.bulb_ip)
            self.music_sync.set_bulb_ip(self.bulb_ip)
            self.alerts.set_bulb_ip(self.bulb_ip)
            self.valorant_engine.set_bulb_ip(self.bulb_ip)

            self.command_queue.put(('get_state', {}))
            self.log_status(f"Target bulb -> {self.bulb_ip}")
        except Exception:
            pass

    def on_spatial_select(self, region_id):
        self.active_spatial = region_id
        self.screen_sync.set_capture_region(region_id)
        self.update_spatial_ui()
        self.log_status(f"Capture zone -> {region_id.upper()}")

    def update_spatial_ui(self):
        for k, btn in self.spatial_btns.items():
            btn.setChecked(k == self.active_spatial)

    def on_latency_knob_change(self, fps_val: int):
        self.latency_fps_val = fps_val
        sec = 1.0 / fps_val
        ms_val = round(sec * 1000.0)
        text = f"{fps_val} FPS ({ms_val} ms)"

        if hasattr(self, 'latency_lbl'):
            self.latency_lbl.setText(text)
            self.latency_slider.blockSignals(True)
            self.latency_slider.setValue(fps_val)
            self.latency_slider.blockSignals(False)

        if hasattr(self, 'latency_lbl_music'):
            self.latency_lbl_music.setText(text)
            self.latency_slider_music.blockSignals(True)
            self.latency_slider_music.setValue(fps_val)
            self.latency_slider_music.blockSignals(False)

        self.screen_sync.set_interval(sec)
        self.music_sync.set_interval(sec)

    def _apply_brightness_ui(self, val: int):
        val = max(0, min(100, int(val)))
        self.brightness_val = val
        for slider, lbl in [
            (getattr(self, 'bright_slider_1', None), getattr(self, 'bright_lbl_1', None)),
            (getattr(self, 'bright_slider_2', None), getattr(self, 'bright_lbl_2', None)),
            (getattr(self, 'bright_slider_3', None), getattr(self, 'bright_lbl_3', None)),
            (getattr(self, 'bright_slider_4', None), getattr(self, 'bright_lbl_4', None)),
        ]:
            if slider:
                slider.blockSignals(True)
                slider.setValue(val)
                slider.blockSignals(False)
            if lbl:
                lbl.setText(f"{val}%")

        self.screen_sync.set_brightness(val)
        self.music_sync.set_brightness(val)
        self.valorant_engine.set_brightness(val)

    def sync_brightness_from_slider(self, val: int):
        self._apply_brightness_ui(val)
        self.debounce('bright', self.dispatch_brightness, self.brightness_val)

    def on_alerts_toggle(self, checked: bool):
        for attr in ('alerts_chk', 'alerts_chk_music'):
            chk = getattr(self, attr, None)
            if chk:
                chk.blockSignals(True)
                chk.setChecked(checked)
                chk.blockSignals(False)

    def handle_gui_signal(self, action: str, data: object):
        if action == 'log':
            self.log_status(str(data))
        elif action == 'status_bar':
            txt = str(data)
            self.status_badge.setText(txt)
            col = "#30d158" if txt.startswith("ONLINE") else "#ff9f0a"
            self.status_badge.setStyleSheet(f"color: {col}; font-family: '{MONO_FONT}', monospace; font-size: 11px; font-weight: 600;")
        elif action == 'state_update':
            self.update_ui_state(dict(data))

    def get_selected_preset_key(self) -> str:
        if self.radio_high.isChecked():
            return "high"
        if self.radio_low.isChecked():
            return "low"
        return "default"

    def get_selected_source_key(self) -> str:
        return "mic" if self.radio_mic.isChecked() else "system"

    def on_screen_sync_toggle(self, checked: bool):
        if checked:
            self._set_power_btn_ui(True)
            if self.music_chk.isChecked():
                self.music_chk.setChecked(False)
                self.music_sync.stop()
            if hasattr(self, 'valo_chk') and self.valo_chk.isChecked():
                self.valo_chk.setChecked(False)
                self.valorant_engine.stop()
            preset = self.get_selected_preset_key()
            self.screen_sync.set_preset(preset)
            self.screen_sync.set_brightness(self.brightness_val)
            self.screen_sync.set_interval(1.0 / self.latency_fps_val)
            self.screen_sync.start()
            self.log_status(f"Screen Match ON [{preset.upper()} · {self.latency_fps_val} FPS]")
        else:
            self.screen_sync.stop()
            self.log_status("Screen Match OFF")

    def on_music_sync_toggle(self, checked: bool):
        if checked:
            self._set_power_btn_ui(True)
            if self.screen_chk.isChecked():
                self.screen_chk.setChecked(False)
                self.screen_sync.stop()
            if hasattr(self, 'valo_chk') and self.valo_chk.isChecked():
                self.valo_chk.setChecked(False)
                self.valorant_engine.stop()
            src = self.get_selected_source_key()
            preset = self.get_selected_preset_key()
            self.music_sync.set_source(src)
            self.music_sync.set_preset(preset)
            self.music_sync.set_brightness(self.brightness_val)
            self.music_sync.set_interval(1.0 / self.latency_fps_val)
            self.music_sync.start()
            self.log_status(f"Music Sync ON [{src.upper()} · {preset.upper()} · {self.latency_fps_val} FPS]")
        else:
            self.music_sync.stop()
            self.log_status("Music Sync OFF")

    def on_valorant_toggle(self, checked: bool):
        if checked:
            self._set_power_btn_ui(True)
            if self.screen_chk.isChecked():
                self.screen_chk.setChecked(False)
                self.screen_sync.stop()
            if self.music_chk.isChecked():
                self.music_chk.setChecked(False)
                self.music_sync.stop()
            agent = self.valo_agent_combo.currentText()
            self.valorant_engine.set_bulb_ip(self.bulb_ip)
            self.valorant_engine.set_agent(agent)
            self.valorant_engine.set_brightness(self.brightness_val)
            self.valorant_engine.start()
            self.log_status(f"Valorant Engine ON [{agent}]")
        else:
            self.valorant_engine.stop()
            self.log_status("Valorant Engine OFF")

    def on_valo_agent_changed(self, agent_name: str):
        self.valorant_engine.set_agent(agent_name)
        self.log_status(f"Valorant Agent -> {agent_name}")

    def on_valo_preset_changed(self, index: int):
        preset_key = self.valo_preset_combo.currentData()
        if preset_key:
            self.valorant_engine.set_preset(preset_key)
            self.log_status(f"Valorant Mode -> {preset_key.upper()}")

    def on_valo_calibrate_clicked(self):
        if self.valorant_engine.auto_calibrate_display():
            self.log_status(f"Viewport calibrated: {self.valorant_engine.vp_width}x{self.valorant_engine.vp_height}")
        else:
            self.log_status("Calibration completed with defaults.")

    def on_audio_source_change(self):
        src = self.get_selected_source_key()
        self.music_sync.set_source(src)
        if self.music_chk.isChecked():
            self.music_sync.stop()
            self.music_sync.start()
        self.log_status(f"Audio Source -> {src.upper()}")

    def on_strobe_preset_change(self):
        preset = self.get_selected_preset_key()
        self.screen_sync.set_preset(preset)
        self.music_sync.set_preset(preset)
        self.log_status(f"Intensity -> {preset.upper()}")

    def on_theme_select(self, theme_key: str):
        for k, btn in self.theme_btns.items():
            btn.setChecked(k == theme_key)
        self.music_sync.set_theme(theme_key)
        self.log_status(f"Theme -> {theme_key.upper()}")

    def trigger_test_alert(self):
        if hasattr(self, 'alerts_chk') and not self.alerts_chk.isChecked():
            self.log_status("Notification Flash Alerts disabled.")
            return
        active_syncs = []
        if self.screen_chk.isChecked():
            active_syncs.append(self.screen_sync)
        if self.music_chk.isChecked():
            active_syncs.append(self.music_sync)
        preset = self.get_selected_preset_key()
        self.log_status(f"Flash Alert [{preset.upper()}]")
        self.alerts.trigger_alert_async(preset=preset, active_sync_objects=active_syncs)

    def apply_spectrum_rgb(self, r: int, g: int, b: int):
        self.mode_is_rgb = True
        self.rgb_val = (r, g, b)
        if self.power_state:
            self.debounce('rgb', self.dispatch_rgb)
        self.update_swatch()

    def update_swatch(self):
        if not self.power_state:
            hex_color = "#2c2c2e"
        elif self.mode_is_rgb:
            r, g, b = self.rgb_val
            hex_color = f"#{r:02x}{g:02x}{b:02x}"
        else:
            r, g, b = kelvin_to_rgb(self.color_temp_val)
            hex_color = f"#{r:02x}{g:02x}{b:02x}"
        self.swatch_box.setStyleSheet(
            f"background-color: {hex_color}; border: 1px solid rgba(255,255,255,0.22); border-radius: 9px;"
        )

    def log_status(self, message: str):
        self.log_text.append(message)

    def debounce(self, key: str, action, *args):
        if key in self.debounce_timers:
            self.debounce_timers[key].stop()
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(lambda: action(*args))
        timer.start(100)
        self.debounce_timers[key] = timer

    def _set_power_btn_ui(self, is_on: bool):
        self.power_state = bool(is_on)
        self.power_btn.setText("Power ON" if self.power_state else "Power OFF")
        self.power_btn.setObjectName("PowerOnBtn" if self.power_state else "PowerOffBtn")
        self.style().unpolish(self.power_btn)
        self.style().polish(self.power_btn)
        self.update_swatch()

    def _cancel_pending_commands(self):
        for t in self.debounce_timers.values():
            t.stop()
        self.debounce_timers.clear()

        kept = []
        while True:
            try:
                item = self.command_queue.get_nowait()
            except queue.Empty:
                break
            if item is None or item[0] == 'switch_bulb':
                kept.append(item)
            self.command_queue.task_done()
        for item in kept:
            self.command_queue.put(item)

    def toggle_power(self, checked: bool = False):
        self._cancel_pending_commands()
        self._ignore_polls_until = time.monotonic() + 2.5
        target_on = not self.power_state

        if target_on:
            self._set_power_btn_ui(True)
            self.command_queue.put(('turn_on', {
                'brightness': self.brightness_val,
                'colortemp': None if self.mode_is_rgb else self.color_temp_val,
                'rgb': self.rgb_val if self.mode_is_rgb else None
            }))
        else:
            if self.music_chk.isChecked():
                self.music_chk.setChecked(False)
            if self.screen_chk.isChecked():
                self.screen_chk.setChecked(False)
            if hasattr(self, 'valo_chk') and self.valo_chk.isChecked():
                self.valo_chk.setChecked(False)
            self.music_sync.stop()
            self.screen_sync.stop()
            self.valorant_engine.stop()

            self._set_power_btn_ui(False)
            self.command_queue.put(('turn_off', {}))

    def dispatch_brightness(self, value):
        self.brightness_val = value
        if self.power_state:
            self._ignore_polls_until = time.monotonic() + 1.5
            self.command_queue.put(('set_brightness', {'brightness': value}))
        self.update_swatch()

    def dispatch_colortemp(self, value):
        self.mode_is_rgb = False
        self.color_temp_val = value
        self.temp_lbl.setText(f"{value}K")
        if self.power_state:
            self._ignore_polls_until = time.monotonic() + 1.5
            self.command_queue.put(('set_colortemp', {'colortemp': value, 'brightness': self.brightness_val}))
        self.update_swatch()

    def dispatch_rgb(self, _=None):
        self.mode_is_rgb = True
        r, g, b = self.rgb_val
        if self.power_state:
            self._ignore_polls_until = time.monotonic() + 1.5
            self.command_queue.put(('set_rgb', {'rgb': (r, g, b), 'brightness': self.brightness_val}))
        self.update_swatch()

    def open_color_picker(self):
        color = QColorDialog.getColor(QColor(*self.rgb_val), self, "Choose Light Color")
        if color.isValid():
            self.apply_rgb_preset(color.red(), color.green(), color.blue())

    def apply_temp_preset(self, temp: int):
        self.mode_is_rgb = False
        self.color_temp_val = temp
        self.temp_slider.blockSignals(True)
        self.temp_slider.setValue(temp)
        self.temp_slider.blockSignals(False)
        self.temp_lbl.setText(f"{temp}K")
        if self.power_state:
            self._ignore_polls_until = time.monotonic() + 1.5
            self.command_queue.put(('set_colortemp', {'colortemp': temp, 'brightness': self.brightness_val}))
        self.update_swatch()

    def apply_rgb_preset(self, r: int, g: int, b: int):
        self.mode_is_rgb = True
        self.rgb_val = (r, g, b)
        if self.power_state:
            self._ignore_polls_until = time.monotonic() + 1.5
            self.command_queue.put(('set_rgb', {'rgb': (r, g, b), 'brightness': self.brightness_val}))
        self.update_swatch()

    def update_ui_state(self, state: dict):
        if time.monotonic() < self._ignore_polls_until:
            return

        if state.get('state') is not None:
            self._set_power_btn_ui(state['state'])

        if state.get('brightness') is not None:
            self._apply_brightness_ui(state['brightness'])

        if state.get('color_temp') is not None and not self.mode_is_rgb:
            self.color_temp_val = state['color_temp']
            self.temp_slider.blockSignals(True)
            self.temp_slider.setValue(self.color_temp_val)
            self.temp_slider.blockSignals(False)
            self.temp_lbl.setText(f"{self.color_temp_val}K")

        if state.get('rgb') is not None:
            self.rgb_val = state['rgb']

        self.update_swatch()

    def schedule_periodic_state_poll(self):
        if time.monotonic() < self._ignore_polls_until:
            return
        if self.power_state and not self.screen_chk.isChecked() and not self.music_chk.isChecked():
            self.command_queue.put(('get_state', {}))

    def _shutdown_workers(self):
        self.screen_sync.stop()
        self.music_sync.stop()
        self.valorant_engine.stop()
        if hasattr(self, 'discovery_worker') and self.discovery_worker.isRunning():
            self.discovery_worker.quit()
            self.discovery_worker.wait(300)
        if hasattr(self, 'worker') and self.worker.isRunning():
            self.worker.running = False
            self.command_queue.put(None)
            self.worker.wait(400)

    def force_exit(self):
        self._shutdown_workers()
        QApplication.quit()

    def closeEvent(self, event):
        self._shutdown_workers()
        event.accept()


def main():
    bulb_ip = sys.argv[1] if len(sys.argv) > 1 else None
    ensure_desktop_integration()
    app = QApplication(sys.argv)
    app.setApplicationName("wiz-studio")
    app.setDesktopFileName("wiz-studio")
    window = WizCyberStudioQt(bulb_ip)
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
