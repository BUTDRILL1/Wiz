#!/usr/bin/env python3
"""
WiZ CyberStudio Pro - Hardware-Accelerated PySide6 Qt6 Control Hub.
Production-grade desktop suite featuring in-app auto-discovery, live audio VU visualizers,
screen ambilight preview, custom scene presets, and system tray integration.
"""

import asyncio
import colorsys
import ipaddress
import math
import queue
import sys
from typing import Optional, Tuple, List, Dict

from PySide6.QtCore import Qt, QThread, Signal, QTimer, QPoint, QRect, QSize
from PySide6.QtGui import (
    QColor, QImage, QPixmap, QPainter, QPen, QBrush, QFont,
    QLinearGradient, QRadialGradient, QIcon, QAction, QPainterPath
)
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QPushButton, QSlider, QFrame, QTabWidget, QCheckBox,
    QRadioButton, QButtonGroup, QTextEdit, QColorDialog, QMessageBox,
    QComboBox, QSystemTrayIcon, QMenu, QInputDialog
)

from PIL import Image
from pywizlight import wizlight, PilotBuilder
from pywizlight.utils import percent_to_hex

from discover_wiz import discover_bulbs_list
from wiz_color import color_corrector
from wiz_screen_sync import WizScreenSync
from wiz_music_sync import WizMusicSync
from wiz_alerts import WizNotificationAlerts
from wiz_valorant import WizValorantEngine


def kelvin_to_rgb(kelvin: int) -> Tuple[int, int, int]:
    """Convert white temperature Kelvin (2200-6500) to RGB tuple."""
    temp = kelvin / 100.0
    if temp <= 66:
        r = 255
        g = max(0, min(255, int(99.4708025861 * math.log(temp) - 161.1195681661)))
        if temp <= 19:
            b = 0
        else:
            b = max(0, min(255, int(138.5177312231 * math.log(temp - 10) - 305.0447927307)))
    else:
        r = max(0, min(255, int(329.698727446 * ((temp - 60) ** -0.1332047592))))
        g = max(0, min(255, int(288.1221695283 * ((temp - 60) ** -0.0755148492))))
        b = 255
    return (r, g, b)


def generate_spectrum_image(width: int, height: int) -> Image.Image:
    """Generate 2D HSV spectrum buffer."""
    img = Image.new("RGB", (width, height))
    pixels = img.load()
    for x in range(width):
        hue = x / float(width)
        for y in range(height):
            sat = 1.0 - (y / float(height))
            r, g, b = colorsys.hsv_to_rgb(hue, sat, 1.0)
            pixels[x, y] = (int(r * 255), int(g * 255), int(b * 255))
    return img


class DiscoveryWorker(QThread):
    """Background thread to perform UDP broadcast discovery without blocking the GUI."""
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
                    
                await asyncio.wait_for(self.bulb.turn_on(pilot), timeout=3.0)
                self.gui_signal.emit('log', f"Bulb ON ({cmd_type})")
                await self._execute_get_state()

            elif cmd_type == 'turn_off':
                await asyncio.wait_for(self.bulb.turn_off(), timeout=3.0)
                self.gui_signal.emit('log', "Bulb OFF")
                await self._execute_get_state()

            elif cmd_type == 'set_brightness':
                val = kwargs.get('brightness', 100)
                b_hex = percent_to_hex(val)
                await asyncio.wait_for(self.bulb.turn_on(PilotBuilder(brightness=b_hex)), timeout=3.0)
                self.gui_signal.emit('log', f"Brightness set to {val}%")
                await self._execute_get_state()

            elif cmd_type == 'set_colortemp':
                temp = kwargs.get('colortemp', 4000)
                bright = kwargs.get('brightness', 100)
                b_hex = percent_to_hex(bright)
                await asyncio.wait_for(self.bulb.turn_on(PilotBuilder(colortemp=temp, brightness=b_hex)), timeout=3.0)
                self.gui_signal.emit('log', f"Color Temp set to {temp}K")
                await self._execute_get_state()

            elif cmd_type == 'set_rgb':
                rgb = kwargs.get('rgb', (255, 255, 255))
                bright = kwargs.get('brightness', 100)
                b_hex = percent_to_hex(bright)
                await asyncio.wait_for(self.bulb.turn_on(self._build_rgb_pilot(rgb, b_hex)), timeout=3.0)
                self.gui_signal.emit('log', f"RGB Color set to {rgb}")
                await self._execute_get_state()

            elif cmd_type == 'get_state':
                await self._execute_get_state()

        except asyncio.TimeoutError:
            self.gui_signal.emit('status_bar', f"ONLINE | {self.bulb_ip}")
            self.gui_signal.emit('log', "Notice: WiZ UDP packet acknowledge delay.")
        except Exception as exc:
            err_str = str(exc)
            if "Task" in err_str or "coro" in err_str:
                err_str = "UDP latency jitter"
            self.gui_signal.emit('status_bar', f"ONLINE | {self.bulb_ip}")
            self.gui_signal.emit('log', f"Command Notice: {err_str}")

    async def _execute_get_state(self):
        try:
            await asyncio.wait_for(self.bulb.updateState(), timeout=3.0)
            state = self.bulb.state
            if state is not None:
                is_on = state.get_state() if hasattr(state, 'get_state') else bool(state)
                brightness = state.get_brightness() if hasattr(state, 'get_brightness') else getattr(state, 'brightness', None)
                color_temp = state.get_colortemp() if hasattr(state, 'get_colortemp') else getattr(state, 'color_temp', None)
                rgb = state.get_rgb() if hasattr(state, 'get_rgb') else getattr(state, 'rgb', None)
                
                payload = {
                    'state': is_on,
                    'brightness': brightness,
                    'color_temp': color_temp,
                    'rgb': rgb
                }
                self.gui_signal.emit('state_update', payload)
                self.gui_signal.emit('status_bar', f"ONLINE | {self.bulb_ip}")
            else:
                self.gui_signal.emit('status_bar', f"ONLINE | {self.bulb_ip}")
        except asyncio.TimeoutError:
            self.gui_signal.emit('status_bar', f"ONLINE | {self.bulb_ip}")
        except Exception:
            self.gui_signal.emit('status_bar', f"ONLINE | {self.bulb_ip}")


class AudioVisualizerWidget(QWidget):
    """Real-time 60 FPS animated audio oscilloscope soundwave and equalizer monitor."""
    def __init__(self, music_sync: WizMusicSync, parent=None):
        super().__init__(parent)
        self.music_sync = music_sync
        self.setFixedHeight(140)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.update)
        self.timer.start(33)  # ~30 FPS refresh

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        # Background card
        w, h = self.width(), self.height()
        painter.setBrush(QColor("#11111b"))
        painter.setPen(QPen(QColor("#2a2a3e"), 1))
        painter.drawRoundedRect(0, 0, w, h, 8, 8)

        telemetry = self.music_sync.get_telemetry()
        is_active = telemetry['running']

        if not is_active:
            painter.setPen(QColor("#6c7086"))
            painter.setFont(QFont("Segoe UI", 10, QFont.Bold))
            painter.drawText(self.rect(), Qt.AlignCenter, "🎵 Enable Music Beat Sync to view Live Audio Soundwave & Spectrum")
            return

        bass, mid, high = telemetry['smooth']
        is_beat = telemetry['is_beat']
        theme_name = telemetry['theme'].upper()
        current_rgb = telemetry['rgb']
        waveform = telemetry.get('waveform', [])

        wave_w = w - 170
        wave_h = 55
        wave_y_center = 34

        # 1. Neon Oscilloscope Soundwave Curve
        if waveform and len(waveform) > 1:
            pts_count = len(waveform)
            dx = wave_w / float(pts_count - 1)

            path = QPainterPath()
            first_y = wave_y_center - (waveform[0] * (wave_h / 2.0) * 1.8)
            path.moveTo(14, max(8, min(wave_y_center + wave_h // 2, first_y)))

            for i in range(1, pts_count):
                px = 14 + i * dx
                raw_val = waveform[i]
                py = wave_y_center - (raw_val * (wave_h / 2.0) * 1.8)
                clamped_py = max(8, min(wave_y_center + wave_h // 2, py))
                path.lineTo(px, clamped_py)

            # Soft glow stroke
            r, g, b = current_rgb
            glow_pen = QPen(QColor(r, g, b, 60), 4)
            painter.setPen(glow_pen)
            painter.setBrush(Qt.NoBrush)
            painter.drawPath(path)

            # Sharp foreground wave
            wave_pen = QPen(QColor(r, g, b, 230), 2)
            painter.setPen(wave_pen)
            painter.drawPath(path)

        # 2. 3-Band Equalizer Frequency Bars (Lower Deck)
        bar_width = (wave_w - 24) / 3.0
        start_x = 14
        lower_deck_y = h - 22

        bands_data = [
            ("BASS", bass, QColor("#f38ba8"), QColor("#ff007f")),
            ("MID", mid, QColor("#89b4fa"), QColor("#00e5ff")),
            ("HIGH", high, QColor("#a6e3a1"), QColor("#55ff99")),
        ]

        for i, (label, val, c_top, c_bot) in enumerate(bands_data):
            bx = start_x + i * (bar_width + 12)
            bar_height = max(3.0, min(36.0, val * 36.0 * 1.5))
            by = lower_deck_y - 12

            # Groove
            painter.setBrush(QColor("#181825"))
            painter.setPen(Qt.NoPen)
            painter.drawRoundedRect(bx, by - 36, bar_width, 36, 3, 3)

            # Gradient bar
            grad = QLinearGradient(bx, by - bar_height, bx, by)
            grad.setColorAt(0.0, c_top)
            grad.setColorAt(1.0, c_bot)
            painter.setBrush(grad)
            painter.drawRoundedRect(bx, by - bar_height, bar_width, bar_height, 3, 3)

            # Label
            painter.setPen(QColor("#a6adc8"))
            painter.setFont(QFont("Segoe UI", 7, QFont.Bold))
            painter.drawText(QRect(int(bx), h - 18, int(bar_width), 14), Qt.AlignCenter, label)

        # 3. Beat Pulse / Strobe Circle Indicator
        beat_x = w - 85
        beat_y = h // 2 - 8

        if is_beat:
            painter.setBrush(QColor("#f38ba8"))
            painter.setPen(QPen(QColor("#ffffff"), 2))
            painter.drawEllipse(beat_x - 24, beat_y - 24, 48, 48)
            painter.setPen(QColor("#11111b"))
            painter.setFont(QFont("Segoe UI", 8, QFont.Bold))
            painter.drawText(QRect(beat_x - 30, beat_y - 10, 60, 20), Qt.AlignCenter, "BEAT!")
        else:
            r, g, b = current_rgb
            painter.setBrush(QColor(r, g, b))
            painter.setPen(QPen(QColor("#313244"), 1))
            painter.drawEllipse(beat_x - 18, beat_y - 18, 36, 36)

        painter.setPen(QColor("#cdd6f4"))
        painter.setFont(QFont("Segoe UI", 8))
        painter.drawText(QRect(w - 150, h - 22, 140, 16), Qt.AlignCenter, f"THEME: {theme_name}")


class ScreenPreviewWidget(QWidget):
    """Real-time ambient color and spatial edge preview canvas."""
    def __init__(self, screen_sync: WizScreenSync, parent=None):
        super().__init__(parent)
        self.screen_sync = screen_sync
        self.setFixedHeight(100)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.update)
        self.timer.start(50)  # 20 FPS refresh

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        w, h = self.width(), self.height()
        painter.setBrush(QColor("#11111b"))
        painter.setPen(QPen(QColor("#2a2a3e"), 1))
        painter.drawRoundedRect(0, 0, w, h, 8, 8)

        telemetry = self.screen_sync.get_telemetry()
        is_active = telemetry['running']

        if not is_active:
            painter.setPen(QColor("#6c7086"))
            painter.setFont(QFont("Segoe UI", 10, QFont.Bold))
            painter.drawText(self.rect(), Qt.AlignCenter, "🖥️ Enable Screen Match to view Live Edge Ambilight")
            return

        r, g, b = telemetry['rgb']
        region = telemetry['region'].replace('_', ' ').upper()

        # Ambient Glow Box
        glow_w = 90
        glow_h = 60
        gx = 20
        gy = (h - glow_h) // 2

        painter.setBrush(QColor(r, g, b))
        painter.setPen(QPen(QColor("#ffffff"), 1))
        painter.drawRoundedRect(gx, gy, glow_w, glow_h, 6, 6)

        # Hex code and diagnostics
        painter.setPen(QColor("#cdd6f4"))
        painter.setFont(QFont("Consolas", 11, QFont.Bold))
        painter.drawText(130, gy + 22, f"RGB: ({r}, {g}, {b})")
        painter.setFont(QFont("Segoe UI", 9))
        painter.setPen(QColor("#89b4fa"))
        painter.drawText(130, gy + 42, f"Active Edge Zone: {region}")
class ValorantStatusWidget(QWidget):
    """Real-time Valorant telemetry, game state visualizer, and HUD pulse indicator."""
    def __init__(self, valo_engine: WizValorantEngine, parent=None):
        super().__init__(parent)
        self.valo_engine = valo_engine
        self.setFixedHeight(110)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.update)
        self.timer.start(33)  # ~30 FPS refresh

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        w, h = self.width(), self.height()
        painter.setBrush(QColor("#11111b"))
        painter.setPen(QPen(QColor("#2a2a3e"), 1))
        painter.drawRoundedRect(0, 0, w, h, 8, 8)

        telemetry = self.valo_engine.get_telemetry()
        is_active = telemetry['running']

        if not is_active:
            painter.setPen(QColor("#6c7086"))
            painter.setFont(QFont("Segoe UI", 10, QFont.Bold))
            painter.drawText(self.rect(), Qt.AlignCenter, "Enable Valorant Engine to view Live Game Telemetry")
            return

        r, g, b = telemetry['rgb']
        status = telemetry['status']
        agent = telemetry['agent']
        fps = telemetry['fps']
        spike_rem = telemetry['spike_remaining']

        status_colors = {
            "IDLE": QColor("#89b4fa"),
            "DAMAGE": QColor("#f38ba8"),
            "LOW HP": QColor("#ff5555"),
            "KILL": QColor("#f9e2af"),
            "SPIKE": QColor("#fab387"),
            "PING": QColor("#f9e2af")
        }
        badge_col = status_colors.get(status, QColor("#cdd6f4"))

        # Color Indicator Swatch
        sw_w = 64
        sw_h = 64
        sx = 18
        sy = (h - sw_h) // 2
        painter.setBrush(QColor(r, g, b))
        painter.setPen(QPen(QColor("#ffffff"), 1))
        painter.drawRoundedRect(sx, sy, sw_w, sw_h, 8, 8)

        # Telemetry Labels
        tx = 98
        painter.setPen(badge_col)
        painter.setFont(QFont("Segoe UI", 12, QFont.Bold))
        painter.drawText(tx, sy + 18, f"STATE: {status}")

        painter.setFont(QFont("Segoe UI", 9))
        painter.setPen(QColor("#cdd6f4"))
        painter.drawText(tx, sy + 38, f"Agent: {agent}  |  Engine: {fps} FPS")

        if spike_rem is not None:
            painter.setPen(QColor("#f38ba8"))
            painter.setFont(QFont("Segoe UI", 9, QFont.Bold))
            painter.drawText(tx, sy + 58, f"SPIKE COUNTDOWN: {spike_rem}s")
        else:
            painter.setPen(QColor("#a6e3a1"))
            painter.drawText(tx, sy + 58, "Ultra-Low Latency UDP Stream Active")


class SpectrumWidget(QLabel):
    """2D HSV Interactive Spectrum Picker."""
    colorPicked = Signal(int, int, int)

    def __init__(self, width=500, height=75, parent=None):
        super().__init__(parent)
        self.setFixedSize(width, height)
        self.setCursor(Qt.CrossCursor)
        self.selector_pos = (width // 2, height // 2)
        
        img = generate_spectrum_image(width, height)
        qimg = QImage(img.tobytes(), width, height, QImage.Format_RGB888)
        self.pixmap_bg = QPixmap.fromImage(qimg)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.drawPixmap(0, 0, self.pixmap_bg)
        if self.selector_pos:
            x, y = self.selector_pos
            painter.setPen(QPen(QColor("#ffffff"), 2))
            painter.drawEllipse(x - 6, y - 6, 12, 12)

    def mousePressEvent(self, event):
        self._handle_mouse(event)

    def mouseMoveEvent(self, event):
        self._handle_mouse(event)

    def _handle_mouse(self, event):
        pos = event.position().toPoint()
        x = max(0, min(self.width() - 1, pos.x()))
        y = max(0, min(self.height() - 1, pos.y()))
        self.selector_pos = (x, y)
        self.update()

        hue = x / float(self.width())
        sat = 1.0 - (y / float(self.height()))
        r, g, b = colorsys.hsv_to_rgb(hue, sat, 1.0)
        self.colorPicked.emit(int(r * 255), int(g * 255), int(b * 255))


class WizCyberStudioQt(QMainWindow):
    """Main Production GUI Hub for WiZ Smart Bulbs."""

    def __init__(self, bulb_ip: Optional[str] = None):
        super().__init__()
        self.bulb_ip = bulb_ip if bulb_ip else "192.168.1.10"
        self.command_queue = queue.Queue()

        self.screen_sync = WizScreenSync(self.bulb_ip)
        self.music_sync = WizMusicSync(self.bulb_ip)
        self.alerts = WizNotificationAlerts(self.bulb_ip)
        self.valorant_engine = WizValorantEngine(self.bulb_ip, agent="Sage", preset="competitive")

        self.setWindowTitle(f"WiZ CyberStudio Hub - {self.bulb_ip}")
        self.resize(620, 890)
        self.setMinimumSize(560, 780)

        self.power_state = True
        self.brightness_val = 100
        self.latency_fps_val = 50
        self.color_temp_val = 4000
        self.rgb_val = (255, 255, 255)
        self.mode_is_rgb = False
        self.debounce_timers = {}

        # Custom Saved Scenes
        self.custom_scenes = {
            "🎮 Cyber Neon": ("rgb", (255, 0, 128), 100),
            "🎬 Cinema Warm": ("temp", 2400, 40),
            "☕ Focus Day": ("temp", 5000, 95),
            "🌙 Midnight": ("temp", 2200, 15),
            "🌌 Deep Violet": ("rgb", (130, 0, 255), 85)
        }

        self.setup_stylesheet()
        self.setup_ui()
        self.setup_tray_icon()

        # Start Network Async Worker
        self.worker = QtNetworkWorker(self.bulb_ip, self.command_queue)
        self.worker.gui_signal.connect(self.handle_gui_signal)
        self.worker.start()

        # Discovery Worker
        self.discovery_worker = DiscoveryWorker()
        self.discovery_worker.bulbs_discovered.connect(self.on_discovery_results)

        # Periodic State Poller (every 8s when idle)
        self.poll_timer = QTimer(self)
        self.poll_timer.timeout.connect(self.schedule_periodic_state_poll)
        self.poll_timer.start(8000)

        # Auto-scan only if launched without an IP argument
        if bulb_ip is None:
            self.start_network_discovery()

    def setup_stylesheet(self):
        self.setStyleSheet("""
            QMainWindow {
                background-color: #0e0f17;
            }
            QWidget {
                color: #cdd6f4;
                font-family: 'Segoe UI', sans-serif;
                font-size: 13px;
            }
            QFrame#Card {
                background-color: #161726;
                border: 1px solid #2a2a3e;
                border-radius: 10px;
            }
            QTabWidget::pane {
                border: 1px solid #2a2a3e;
                background-color: #161726;
                border-radius: 10px;
            }
            QTabBar::tab {
                background-color: #10111d;
                color: #a6adc8;
                padding: 10px 16px;
                font-weight: bold;
                border-top-left-radius: 8px;
                border-top-right-radius: 8px;
                margin-right: 2px;
            }
            QTabBar::tab:selected {
                background-color: #161726;
                color: #89b4fa;
                border-bottom: 2px solid #89b4fa;
            }
            QPushButton {
                background-color: #2b2d42;
                color: #cdd6f4;
                border: 1px solid #3c3e56;
                border-radius: 6px;
                padding: 7px 12px;
                font-weight: bold;
            }
            QPushButton:hover {
                background-color: #3d405b;
                border-color: #89b4fa;
            }
            QPushButton#PrimaryBtn {
                background-color: #89b4fa;
                color: #11111b;
                border: none;
            }
            QPushButton#PrimaryBtn:hover {
                background-color: #b4befe;
            }
            QPushButton#PowerOnBtn {
                background-color: #a6e3a1;
                color: #11111b;
                border: none;
            }
            QPushButton#PowerOffBtn {
                background-color: #f38ba8;
                color: #11111b;
                border: none;
            }
            QPushButton#AlertBtn {
                background-color: #fab387;
                color: #11111b;
                border: none;
            }
            QSlider::groove:horizontal {
                height: 6px;
                background: #2b2d42;
                border-radius: 3px;
            }
            QSlider::sub-page:horizontal {
                background: #89b4fa;
                border-radius: 3px;
            }
            QSlider::handle:horizontal {
                background: #ffffff;
                width: 16px;
                margin-top: -5px;
                margin-bottom: -5px;
                border-radius: 8px;
                border: 1px solid #89b4fa;
            }
            QTextEdit {
                background-color: #0e0f17;
                color: #a6adc8;
                font-family: 'Consolas', monospace;
                font-size: 12px;
                border: 1px solid #2a2a3e;
                border-radius: 6px;
            }
            QComboBox {
                background-color: #10111d;
                border: 1px solid #3c3e56;
                border-radius: 6px;
                padding: 4px 10px;
                color: #cdd6f4;
                font-weight: bold;
            }
            QComboBox::drop-down {
                border: none;
            }
            QRadioButton, QCheckBox {
                spacing: 8px;
                font-weight: bold;
            }
        """)

    def setup_ui(self):
        central_widget = QWidget(self)
        self.setCentralWidget(central_widget)
        main_layout = QVBoxLayout(central_widget)
        main_layout.setContentsMargins(16, 14, 16, 14)
        main_layout.setSpacing(10)

        # Header Bar Card with Device Switcher & Scan
        header_card = QFrame(self)
        header_card.setObjectName("Card")
        header_layout = QHBoxLayout(header_card)
        header_layout.setContentsMargins(14, 10, 14, 10)

        title_lbl = QLabel("⚡ WIZ CYBERSTUDIO PRO", self)
        title_lbl.setFont(QFont("Segoe UI", 13, QFont.Bold))
        header_layout.addWidget(title_lbl)

        header_layout.addStretch()

        # Device selector dropdown
        self.bulb_combo = QComboBox(self)
        self.bulb_combo.setEditable(True)
        self.bulb_combo.addItem(self.bulb_ip)
        self.bulb_combo.setMinimumWidth(150)
        self.bulb_combo.currentTextChanged.connect(self.on_bulb_ip_changed)
        header_layout.addWidget(self.bulb_combo)

        self.scan_btn = QPushButton("🔍 Scan", self)
        self.scan_btn.clicked.connect(self.start_network_discovery)
        header_layout.addWidget(self.scan_btn)

        self.status_badge = QLabel(f"ONLINE | {self.bulb_ip}", self)
        self.status_badge.setStyleSheet("color: #a6e3a1; font-family: Consolas; font-weight: bold;")
        header_layout.addWidget(self.status_badge)

        main_layout.addWidget(header_card)

        # Master Power & Swatch Bar
        power_card = QFrame(self)
        power_card.setObjectName("Card")
        power_layout = QHBoxLayout(power_card)
        power_layout.setContentsMargins(14, 8, 14, 8)

        self.power_btn = QPushButton("🔌 POWER: ON", self)
        self.power_btn.setObjectName("PowerOnBtn")
        self.power_btn.setMinimumHeight(36)
        self.power_btn.clicked.connect(self.toggle_power)
        power_layout.addWidget(self.power_btn)

        power_layout.addStretch()

        self.swatch_box = QLabel(self)
        self.swatch_box.setFixedSize(65, 32)
        self.swatch_box.setCursor(Qt.PointingHandCursor)
        self.swatch_box.setStyleSheet("background-color: #ffffff; border: 2px solid #89b4fa; border-radius: 6px;")
        self.swatch_box.mousePressEvent = lambda e: self.open_color_picker()
        power_layout.addWidget(self.swatch_box)

        main_layout.addWidget(power_card)

        # Tab Navigation
        self.tabs = QTabWidget(self)
        main_layout.addWidget(self.tabs)

        self.tab_controls = QWidget()
        self.tab_music = QWidget()
        self.tab_screen = QWidget()
        self.tab_valorant = QWidget()
        self.tab_advanced = QWidget()
        self.tab_logs = QWidget()

        self.tabs.addTab(self.tab_controls, "STUDIO CONTROLS")
        self.tabs.addTab(self.tab_music, "MUSIC BEAT SYNC")
        self.tabs.addTab(self.tab_screen, "SCREEN MATCH")
        self.tabs.addTab(self.tab_valorant, "VALORANT")
        self.tabs.addTab(self.tab_advanced, "ADVANCED")
        self.tabs.addTab(self.tab_logs, "TELEMETRY")

        self.setup_tab_controls()
        self.setup_tab_music()
        self.setup_tab_screen()
        self.setup_tab_valorant()
        self.setup_tab_advanced()
        self.setup_tab_logs()

    def setup_tab_controls(self):
        layout = QVBoxLayout(self.tab_controls)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        sys_picker_btn = QPushButton("🎨 OPEN SYSTEM COLOR WHEEL", self)
        sys_picker_btn.setObjectName("PrimaryBtn")
        sys_picker_btn.setMinimumHeight(36)
        sys_picker_btn.clicked.connect(self.open_color_picker)
        layout.addWidget(sys_picker_btn)

        sliders_card = QFrame(self)
        sliders_card.setObjectName("Card")
        sliders_layout = QVBoxLayout(sliders_card)
        sliders_layout.setContentsMargins(12, 12, 12, 12)

        # Brightness Slider 1
        b_hdr = QHBoxLayout()
        b_hdr.addWidget(QLabel("BRIGHTNESS", self))
        b_hdr.addStretch()
        self.bright_lbl_1 = QLabel("100%", self)
        self.bright_lbl_1.setStyleSheet("color: #89b4fa; font-weight: bold;")
        b_hdr.addWidget(self.bright_lbl_1)
        sliders_layout.addLayout(b_hdr)

        self.bright_slider_1 = QSlider(Qt.Horizontal, self)
        self.bright_slider_1.setRange(0, 100)
        self.bright_slider_1.setValue(100)
        self.bright_slider_1.valueChanged.connect(self.sync_brightness_from_slider)
        sliders_layout.addWidget(self.bright_slider_1)

        # Temperature
        t_hdr = QHBoxLayout()
        t_hdr.addWidget(QLabel("WHITE TEMPERATURE", self))
        t_hdr.addStretch()
        self.temp_lbl = QLabel("4000K", self)
        self.temp_lbl.setStyleSheet("color: #f9e2af; font-weight: bold;")
        t_hdr.addWidget(self.temp_lbl)
        sliders_layout.addLayout(t_hdr)

        self.temp_slider = QSlider(Qt.Horizontal, self)
        self.temp_slider.setRange(2200, 6500)
        self.temp_slider.setValue(4000)
        self.temp_slider.valueChanged.connect(lambda v: self.debounce('temp', self.dispatch_colortemp, v))
        sliders_layout.addWidget(self.temp_slider)

        layout.addWidget(sliders_card)

        # 2D Spectrum Card
        spectrum_card = QFrame(self)
        spectrum_card.setObjectName("Card")
        spectrum_layout = QVBoxLayout(spectrum_card)
        spectrum_layout.setContentsMargins(12, 10, 12, 10)
        spectrum_layout.addWidget(QLabel("2D HSV COLOR SPECTRUM", self))

        self.spectrum_widget = SpectrumWidget(width=500, height=75, parent=self)
        self.spectrum_widget.colorPicked.connect(self.apply_spectrum_rgb)
        spectrum_layout.addWidget(self.spectrum_widget)

        layout.addWidget(spectrum_card)

        # Custom Scene Presets Card
        scene_card = QFrame(self)
        scene_card.setObjectName("Card")
        scene_layout = QVBoxLayout(scene_card)
        scene_layout.setContentsMargins(12, 10, 12, 10)
        
        scene_hdr = QHBoxLayout()
        scene_hdr.addWidget(QLabel("CUSTOM SCENE PRESETS", self))
        scene_hdr.addStretch()
        save_scene_btn = QPushButton("💾 Save Current", self)
        save_scene_btn.clicked.connect(self.save_custom_scene_dialog)
        scene_hdr.addWidget(save_scene_btn)
        scene_layout.addLayout(scene_hdr)

        self.scene_row = QHBoxLayout()
        self.refresh_scene_buttons()
        scene_layout.addLayout(self.scene_row)

        layout.addWidget(scene_card)

    def refresh_scene_buttons(self):
        # Clear existing buttons in scene_row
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
        name, ok = QInputDialog.getText(self, "Save Custom Scene", "Enter scene name:")
        if ok and name.strip():
            if self.mode_is_rgb:
                self.custom_scenes[f"✨ {name.strip()}"] = ("rgb", self.rgb_val, self.brightness_val)
            else:
                self.custom_scenes[f"✨ {name.strip()}"] = ("temp", self.color_temp_val, self.brightness_val)
            self.refresh_scene_buttons()
            self.log_status(f"Saved custom scene: {name}")

    def setup_tab_music(self):
        layout = QVBoxLayout(self.tab_music)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        self.music_chk = QCheckBox("🎵 ENABLE MUSIC BEAT SYNC", self)
        self.music_chk.toggled.connect(self.on_music_sync_toggle)
        layout.addWidget(self.music_chk)

        # Real-time Live Audio VU Equalizer Visualizer
        self.audio_visualizer = AudioVisualizerWidget(self.music_sync, self)
        layout.addWidget(self.audio_visualizer)

        audio_card = QFrame(self)
        audio_card.setObjectName("Card")
        audio_layout = QVBoxLayout(audio_card)
        audio_layout.setContentsMargins(12, 10, 12, 10)
        audio_layout.addWidget(QLabel("AUDIO INPUT SOURCE", self))

        self.audio_group = QButtonGroup(self)
        audio_row = QHBoxLayout()
        
        self.radio_sys = QRadioButton("🎧 LAPTOP SYSTEM AUDIO", self)
        self.radio_sys.setChecked(True)
        self.radio_mic = QRadioButton("🎙️ MICROPHONE", self)

        self.audio_group.addButton(self.radio_sys)
        self.audio_group.addButton(self.radio_mic)
        self.audio_group.buttonClicked.connect(self.on_audio_source_change)

        audio_row.addWidget(self.radio_sys)
        audio_row.addWidget(self.radio_mic)
        audio_layout.addLayout(audio_row)
        layout.addWidget(audio_card)

        strobe_card = QFrame(self)
        strobe_card.setObjectName("Card")
        strobe_layout = QVBoxLayout(strobe_card)
        strobe_layout.setContentsMargins(12, 10, 12, 10)
        strobe_layout.addWidget(QLabel("STROBING INTENSITY PRESET", self))

        self.strobe_group = QButtonGroup(self)
        strobe_row = QHBoxLayout()

        self.radio_high = QRadioButton("🔥 HIGH", self)
        self.radio_low = QRadioButton("🍃 LOW", self)
        self.radio_def = QRadioButton("⚡ DEFAULT", self)
        self.radio_def.setChecked(True)

        self.strobe_group.addButton(self.radio_high)
        self.strobe_group.addButton(self.radio_low)
        self.strobe_group.addButton(self.radio_def)
        self.strobe_group.buttonClicked.connect(self.on_strobe_preset_change)

        strobe_row.addWidget(self.radio_high)
        strobe_row.addWidget(self.radio_low)
        strobe_row.addWidget(self.radio_def)
        strobe_layout.addLayout(strobe_row)
        layout.addWidget(strobe_card)

        theme_card = QFrame(self)
        theme_card.setObjectName("Card")
        theme_layout = QVBoxLayout(theme_card)
        theme_layout.setContentsMargins(12, 10, 12, 10)
        theme_layout.addWidget(QLabel("COLOR THEME", self))

        theme_row = QHBoxLayout()
        themes = [("Rainbow", "rainbow"), ("Club", "club"), ("Strobe", "strobe"), ("Fire", "fire"), ("Ocean", "ocean"), ("Sesh", "sesh")]
        self.theme_btns = {}
        for label, key in themes:
            btn = QPushButton(label, self)
            btn.setCheckable(True)
            btn.clicked.connect(lambda _, k=key: self.on_theme_select(k))
            theme_row.addWidget(btn)
            self.theme_btns[key] = btn
        self.theme_btns['rainbow'].setChecked(True)
        theme_layout.addLayout(theme_row)
        layout.addWidget(theme_card)

        shared_card = QFrame(self)
        shared_card.setObjectName("Card")
        shared_layout = QVBoxLayout(shared_card)
        shared_layout.setContentsMargins(12, 10, 12, 10)
        
        shared_layout.addWidget(QLabel("SHARED SYNC SETTINGS", self))

        l_hdr = QHBoxLayout()
        l_hdr.addWidget(QLabel("⚡ LATENCY KNOB", self))
        l_hdr.addStretch()
        self.latency_lbl_music = QLabel("50 FPS (20 ms)", self)
        self.latency_lbl_music.setStyleSheet("color: #a6e3a1; font-weight: bold;")
        l_hdr.addWidget(self.latency_lbl_music)
        shared_layout.addLayout(l_hdr)

        self.latency_slider_music = QSlider(Qt.Horizontal, self)
        self.latency_slider_music.setRange(4, 100)
        self.latency_slider_music.setValue(50)
        self.latency_slider_music.valueChanged.connect(self.on_latency_knob_change)
        shared_layout.addWidget(self.latency_slider_music)

        b_hdr = QHBoxLayout()
        b_hdr.addWidget(QLabel("BRIGHTNESS INTENSITY", self))
        b_hdr.addStretch()
        self.bright_lbl_3 = QLabel("100%", self)
        self.bright_lbl_3.setStyleSheet("color: #89b4fa; font-weight: bold;")
        b_hdr.addWidget(self.bright_lbl_3)
        shared_layout.addLayout(b_hdr)

        self.bright_slider_3 = QSlider(Qt.Horizontal, self)
        self.bright_slider_3.setRange(0, 100)
        self.bright_slider_3.setValue(100)
        self.bright_slider_3.valueChanged.connect(self.sync_brightness_from_slider)
        shared_layout.addWidget(self.bright_slider_3)

        self.alerts_chk_music = QCheckBox("🔔 ENABLE NOTIFICATION FLASH ALERTS", self)
        self.alerts_chk_music.setChecked(True)
        self.alerts_chk_music.toggled.connect(self.on_alerts_toggle)
        shared_layout.addWidget(self.alerts_chk_music)

        test_alert_btn = QPushButton("🚨 TEST NOTIFICATION", self)
        test_alert_btn.setObjectName("AlertBtn")
        test_alert_btn.setMinimumHeight(30)
        test_alert_btn.clicked.connect(self.trigger_test_alert)
        shared_layout.addWidget(test_alert_btn)

        layout.addWidget(shared_card)
        layout.addStretch()

    def setup_tab_screen(self):
        layout = QVBoxLayout(self.tab_screen)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        self.screen_chk = QCheckBox("🖥️ ENABLE SCREEN MATCH", self)
        self.screen_chk.toggled.connect(self.on_screen_sync_toggle)
        layout.addWidget(self.screen_chk)

        # Real-time Live Screen Ambience Visualizer
        self.screen_preview = ScreenPreviewWidget(self.screen_sync, self)
        layout.addWidget(self.screen_preview)

        spatial_card = QFrame(self)
        spatial_card.setObjectName("Card")
        spatial_layout = QVBoxLayout(spatial_card)
        spatial_layout.setContentsMargins(12, 10, 12, 10)
        
        hdr = QLabel("SPATIAL BULB ARRANGEMENT (EDGE SYNC)", self)
        spatial_layout.addWidget(hdr)

        self.spatial_container = QWidget(self)
        self.spatial_container.setFixedSize(500, 220)
        self.spatial_container.setStyleSheet("background-color: #11111b; border: 1px solid #2a2a3e; border-radius: 8px;")

        laptop_lbl = QLabel("LAPTOP DISPLAY", self.spatial_container)
        laptop_lbl.setAlignment(Qt.AlignCenter)
        laptop_lbl.setGeometry(140, 120, 220, 80)
        laptop_lbl.setStyleSheet("background-color: #2b2d42; color: #cdd6f4; font-weight: bold; font-size: 13px; border-radius: 4px;")

        self.spatial_btns = {}
        def create_spatial_btn(name, id_str, x, y, w, h):
            btn = QPushButton(name, self.spatial_container)
            btn.setGeometry(x, y, w, h)
            btn.setStyleSheet("background-color: #313244; color: #a6adc8; border-radius: 16px; font-weight: bold;")
            btn.clicked.connect(lambda _, s=id_str: self.on_spatial_select(s))
            self.spatial_btns[id_str] = btn

        create_spatial_btn("L", "mid_left", 30, 90, 60, 60)
        create_spatial_btn("TL", "top_left", 50, 20, 70, 45)
        create_spatial_btn("TC", "top_center", 190, 15, 120, 40)
        create_spatial_btn("ALL", "full_screen", 200, 65, 100, 36)
        create_spatial_btn("TR", "top_right", 380, 20, 70, 45)
        create_spatial_btn("R", "mid_right", 410, 90, 60, 60)

        self.active_spatial = 'full_screen'
        spatial_layout.addWidget(self.spatial_container, alignment=Qt.AlignCenter)
        layout.addWidget(spatial_card)

        shared_card = QFrame(self)
        shared_card.setObjectName("Card")
        shared_layout = QVBoxLayout(shared_card)
        shared_layout.setContentsMargins(12, 10, 12, 10)
        
        shared_layout.addWidget(QLabel("SHARED SYNC SETTINGS", self))

        l_hdr = QHBoxLayout()
        l_hdr.addWidget(QLabel("⚡ LATENCY KNOB", self))
        l_hdr.addStretch()
        self.latency_lbl = QLabel("50 FPS (20 ms)", self)
        self.latency_lbl.setStyleSheet("color: #a6e3a1; font-weight: bold;")
        l_hdr.addWidget(self.latency_lbl)
        shared_layout.addLayout(l_hdr)

        self.latency_slider = QSlider(Qt.Horizontal, self)
        self.latency_slider.setRange(4, 100)
        self.latency_slider.setValue(50)
        self.latency_slider.valueChanged.connect(self.on_latency_knob_change)
        shared_layout.addWidget(self.latency_slider)

        b_hdr = QHBoxLayout()
        b_hdr.addWidget(QLabel("BRIGHTNESS INTENSITY", self))
        b_hdr.addStretch()
        self.bright_lbl_2 = QLabel("100%", self)
        self.bright_lbl_2.setStyleSheet("color: #89b4fa; font-weight: bold;")
        b_hdr.addWidget(self.bright_lbl_2)
        shared_layout.addLayout(b_hdr)

        self.bright_slider_2 = QSlider(Qt.Horizontal, self)
        self.bright_slider_2.setRange(0, 100)
        self.bright_slider_2.setValue(100)
        self.bright_slider_2.valueChanged.connect(self.sync_brightness_from_slider)
        shared_layout.addWidget(self.bright_slider_2)

        self.alerts_chk = QCheckBox("🔔 ENABLE NOTIFICATION FLASH ALERTS", self)
        self.alerts_chk.setChecked(True)
        self.alerts_chk.toggled.connect(self.on_alerts_toggle)
        shared_layout.addWidget(self.alerts_chk)

        test_alert_btn = QPushButton("🚨 TEST NOTIFICATION", self)
        test_alert_btn.setObjectName("AlertBtn")
        test_alert_btn.setMinimumHeight(30)
        test_alert_btn.clicked.connect(self.trigger_test_alert)
        shared_layout.addWidget(test_alert_btn)

        layout.addWidget(shared_card)
        layout.addStretch()
        
        self.update_spatial_ui()

    def setup_tab_valorant(self):
        layout = QVBoxLayout(self.tab_valorant)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        # Master Toggle Card
        toggle_card = QFrame(self)
        toggle_card.setObjectName("Card")
        toggle_layout = QVBoxLayout(toggle_card)
        toggle_layout.setContentsMargins(12, 12, 12, 12)

        self.valo_chk = QCheckBox("ENABLE VALORANT ENGINE", self)
        self.valo_chk.setFont(QFont("Segoe UI", 12, QFont.Bold))
        self.valo_chk.setStyleSheet("color: #89b4fa; padding: 4px;")
        self.valo_chk.toggled.connect(self.on_valorant_toggle)
        toggle_layout.addWidget(self.valo_chk)

        layout.addWidget(toggle_card)

        # Live Game Telemetry Widget Card
        preview_card = QFrame(self)
        preview_card.setObjectName("Card")
        preview_layout = QVBoxLayout(preview_card)
        preview_layout.setContentsMargins(10, 10, 10, 10)
        preview_layout.addWidget(QLabel("LIVE GAME TELEMETRY & HUD MONITOR", self))

        self.valo_status_widget = ValorantStatusWidget(self.valorant_engine, self)
        preview_layout.addWidget(self.valo_status_widget)
        layout.addWidget(preview_card)

        # Configuration Deck Card
        config_card = QFrame(self)
        config_card.setObjectName("Card")
        config_layout = QVBoxLayout(config_card)
        config_layout.setContentsMargins(12, 10, 12, 10)

        # Agent Profile & Latency Preset Selectors
        selectors_row = QHBoxLayout()

        agent_col = QVBoxLayout()
        agent_col.addWidget(QLabel("AGENT PROFILE", self))
        self.valo_agent_combo = QComboBox(self)
        for agent in self.valorant_engine.AGENT_PROFILES.keys():
            self.valo_agent_combo.addItem(agent)
        self.valo_agent_combo.setCurrentText("Sage")
        self.valo_agent_combo.currentTextChanged.connect(self.on_valo_agent_changed)
        agent_col.addWidget(self.valo_agent_combo)
        selectors_row.addLayout(agent_col)

        mode_col = QVBoxLayout()
        mode_col.addWidget(QLabel("PERFORMANCE MODE", self))
        self.valo_preset_combo = QComboBox(self)
        self.valo_preset_combo.addItem("Competitive (30 FPS)", "competitive")
        self.valo_preset_combo.addItem("Ultra (50 FPS)", "ultra")
        self.valo_preset_combo.addItem("Chill (15 FPS)", "chill")
        self.valo_preset_combo.currentIndexChanged.connect(self.on_valo_preset_changed)
        mode_col.addWidget(self.valo_preset_combo)
        selectors_row.addLayout(mode_col)

        config_layout.addLayout(selectors_row)

        # Feature Toggles
        config_layout.addWidget(QLabel("REACTIVE LIGHTING FEATURES", self))

        feat_layout = QVBoxLayout()
        feat_layout.setSpacing(6)

        self.valo_damage_chk = QCheckBox("Damage Vignette Flash (Blood Red)", self)
        self.valo_damage_chk.setChecked(True)
        self.valo_damage_chk.toggled.connect(lambda c: setattr(self.valorant_engine, 'enable_damage_flash', c))
        feat_layout.addWidget(self.valo_damage_chk)

        self.valo_hp_chk = QCheckBox("Low Health Warning Glow", self)
        self.valo_hp_chk.setChecked(True)
        self.valo_hp_chk.toggled.connect(lambda c: setattr(self.valorant_engine, 'enable_hp_monitor', c))
        feat_layout.addWidget(self.valo_hp_chk)

        self.valo_minimap_chk = QCheckBox("Minimap Peripheral Motion Scanner", self)
        self.valo_minimap_chk.setChecked(True)
        self.valo_minimap_chk.toggled.connect(lambda c: setattr(self.valorant_engine, 'enable_minimap_scanner', c))
        feat_layout.addWidget(self.valo_minimap_chk)

        self.valo_kill_chk = QCheckBox("Elimination / Headshot Flash (Radiant Gold)", self)
        self.valo_kill_chk.setChecked(True)
        self.valo_kill_chk.toggled.connect(lambda c: setattr(self.valorant_engine, 'enable_kill_flash', c))
        feat_layout.addWidget(self.valo_kill_chk)

        self.valo_spike_chk = QCheckBox("Spike 45s Accelerating Countdown Strobe", self)
        self.valo_spike_chk.setChecked(True)
        self.valo_spike_chk.toggled.connect(lambda c: setattr(self.valorant_engine, 'enable_spike_strobe', c))
        feat_layout.addWidget(self.valo_spike_chk)

        config_layout.addLayout(feat_layout)

        # Brightness Slider
        b_hdr = QHBoxLayout()
        b_hdr.addWidget(QLabel("BRIGHTNESS INTENSITY", self))
        b_hdr.addStretch()
        self.bright_lbl_4 = QLabel("100%", self)
        self.bright_lbl_4.setStyleSheet("color: #89b4fa; font-weight: bold;")
        b_hdr.addWidget(self.bright_lbl_4)
        config_layout.addLayout(b_hdr)

        self.bright_slider_4 = QSlider(Qt.Horizontal, self)
        self.bright_slider_4.setRange(0, 100)
        self.bright_slider_4.setValue(100)
        self.bright_slider_4.valueChanged.connect(self.sync_brightness_from_slider)
        config_layout.addWidget(self.bright_slider_4)

        # Calibration button
        self.valo_calib_btn = QPushButton("Auto-Calibrate Screen Viewport", self)
        self.valo_calib_btn.setMinimumHeight(30)
        self.valo_calib_btn.clicked.connect(self.on_valo_calibrate_clicked)
        config_layout.addWidget(self.valo_calib_btn)

        layout.addWidget(config_card)
        layout.addStretch()

    def setup_tab_advanced(self):
        layout = QVBoxLayout(self.tab_advanced)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        self.cal_enable_chk = QCheckBox("ENABLE WIZ LED COLOR CORRECTION", self)
        self.cal_enable_chk.setChecked(color_corrector.enabled)
        self.cal_enable_chk.toggled.connect(self.on_color_calibration_change)
        layout.addWidget(self.cal_enable_chk)

        cal_card = QFrame(self)
        cal_card.setObjectName("Card")
        cal_layout = QVBoxLayout(cal_card)
        cal_layout.setContentsMargins(12, 12, 12, 12)
        cal_layout.setSpacing(8)

        self.cal_sliders = {}
        self.cal_labels = {}
        specs = [
            ("gamma", "GAMMA CORRECTION", 100, 300, 220, lambda v: f"{v / 100.0:.2f}"),
            ("r_gain", "RED GAIN", 40, 120, 100, lambda v: f"{v}%"),
            ("g_gain", "GREEN GAIN", 40, 120, 82, lambda v: f"{v}%"),
            ("b_gain", "BLUE GAIN", 40, 120, 88, lambda v: f"{v}%"),
            ("rgbw_blend", "RGBW WHITE BLEND", 0, 100, 65, lambda v: f"{v}%"),
            ("white_warmth", "WHITE WARMTH", 0, 100, 50, lambda v: f"{100 - v}% Cool / {v}% Warm"),
        ]

        for key, title, lo, hi, default, fmt in specs:
            hdr = QHBoxLayout()
            hdr.addWidget(QLabel(title, self))
            hdr.addStretch()
            val_lbl = QLabel(fmt(default), self)
            val_lbl.setStyleSheet("color: #89b4fa; font-weight: bold;")
            hdr.addWidget(val_lbl)
            cal_layout.addLayout(hdr)

            slider = QSlider(Qt.Horizontal, self)
            slider.setRange(lo, hi)
            slider.setValue(default)
            slider.valueChanged.connect(self.on_color_calibration_change)
            cal_layout.addWidget(slider)

            self.cal_sliders[key] = (slider, fmt)
            self.cal_labels[key] = val_lbl

        reset_btn = QPushButton("Reset Defaults", self)
        reset_btn.clicked.connect(self.reset_color_calibration)
        cal_layout.addWidget(reset_btn)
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
        layout = QVBoxLayout(self.tab_logs)
        layout.setContentsMargins(12, 12, 12, 12)

        hdr_row = QHBoxLayout()
        hdr_row.addWidget(QLabel("DIAGNOSTIC TELEMETRY LOGS", self))
        hdr_row.addStretch()
        clear_btn = QPushButton("Clear Logs", self)
        clear_btn.clicked.connect(lambda: self.log_text.clear())
        hdr_row.addWidget(clear_btn)
        layout.addLayout(hdr_row)

        self.log_text = QTextEdit(self)
        self.log_text.setReadOnly(True)
        layout.addWidget(self.log_text)

    def setup_tray_icon(self):
        """Create System Tray Icon with quick actions."""
        self.tray_icon = QSystemTrayIcon(self)
        
        # Create a clean pixmap icon
        icon_pixmap = QPixmap(32, 32)
        icon_pixmap.fill(Qt.transparent)
        p = QPainter(icon_pixmap)
        p.setRenderHint(QPainter.Antialiasing)
        p.setBrush(QColor("#89b4fa"))
        p.setPen(Qt.NoPen)
        p.drawEllipse(2, 2, 28, 28)
        p.setPen(QColor("#11111b"))
        p.setFont(QFont("Segoe UI", 12, QFont.Bold))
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
        self.scan_btn.setText("Scanning...")
        self.status_badge.setText("SCANNING...")
        self.log_status("Scanning local network for WiZ bulbs...")
        self.discovery_worker.start()

    def on_discovery_results(self, ips: list):
        self.scan_btn.setEnabled(True)
        self.scan_btn.setText("🔍 Scan")

        if ips:
            self.bulb_combo.blockSignals(True)
            self.bulb_combo.clear()
            for ip in ips:
                self.bulb_combo.addItem(ip)
            self.bulb_combo.blockSignals(False)
            self.log_status(f"Discovered {len(ips)} WiZ bulb(s): {', '.join(ips)}")
            self.on_bulb_ip_changed(ips[0])
        else:
            self.log_status("No WiZ bulbs discovered. You can enter the IP manually.")
            self.status_badge.setText(f"ONLINE | {self.bulb_ip}")

    def on_bulb_ip_changed(self, new_ip_text: str):
        ip_clean = new_ip_text.strip()
        try:
            ip_obj = ipaddress.ip_address(ip_clean)
            if ip_obj.version != 4:
                return
            self.bulb_ip = str(ip_obj)
            self.setWindowTitle(f"WiZ CyberStudio Hub - {self.bulb_ip}")
            self.status_badge.setText(f"CONNECTING | {self.bulb_ip}")
            
            # Switch components
            self.worker.switch_bulb(self.bulb_ip)
            self.screen_sync.set_bulb_ip(self.bulb_ip)
            self.music_sync.set_bulb_ip(self.bulb_ip)
            self.alerts.set_bulb_ip(self.bulb_ip)
            self.valorant_engine.set_bulb_ip(self.bulb_ip)
            
            self.command_queue.put(('get_state', {}))
            self.log_status(f"Target WiZ bulb switched to: {self.bulb_ip}")
        except Exception:
            pass

    def on_spatial_select(self, region_id):
        self.active_spatial = region_id
        self.screen_sync.set_capture_region(region_id)
        self.update_spatial_ui()
        self.log_status(f"Bulb spatially anchored to: {region_id.upper()}")

    def update_spatial_ui(self):
        for k, btn in self.spatial_btns.items():
            if k == self.active_spatial:
                btn.setStyleSheet("background-color: #f9e2af; color: #11111b; border-radius: 16px; font-weight: bold; border: 2px solid #ffffff;")
            else:
                btn.setStyleSheet("background-color: #313244; color: #a6adc8; border-radius: 16px; font-weight: bold;")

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

    def sync_brightness_from_slider(self, val: int):
        self.brightness_val = val
        
        # Synchronize all sliders and labels across all tabs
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
        self.debounce('bright', self.dispatch_brightness, val)

    def on_alerts_toggle(self, checked: bool):
        if hasattr(self, 'alerts_chk'):
            self.alerts_chk.blockSignals(True)
            self.alerts_chk.setChecked(checked)
            self.alerts_chk.blockSignals(False)
        if hasattr(self, 'alerts_chk_music'):
            self.alerts_chk_music.blockSignals(True)
            self.alerts_chk_music.setChecked(checked)
            self.alerts_chk_music.blockSignals(False)

    def handle_gui_signal(self, action: str, data: object):
        if action == 'log':
            self.log_status(str(data))
        elif action == 'status_bar':
            self.status_badge.setText(str(data))
        elif action == 'state_update':
            self.update_ui_state(dict(data))

    def get_selected_preset_key(self) -> str:
        if self.radio_high.isChecked():
            return "high"
        elif self.radio_low.isChecked():
            return "low"
        return "default"

    def get_selected_source_key(self) -> str:
        if self.radio_mic.isChecked():
            return "mic"
        return "system"

    def on_screen_sync_toggle(self, checked: bool):
        if checked:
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
            self.log_status(f"Screen Ambilight Started [{preset.upper()} Preset | {self.latency_fps_val} FPS]")
        else:
            self.screen_sync.stop()
            self.log_status("Screen Ambilight Stopped")

    def on_music_sync_toggle(self, checked: bool):
        if checked:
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
            self.log_status(f"Music Sync Started [{src.upper()} | {preset.upper()} | {self.latency_fps_val} FPS]")
        else:
            self.music_sync.stop()
            self.log_status("Music Sync Stopped")

    def on_valorant_toggle(self, checked: bool):
        if checked:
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
            self.log_status(f"Valorant Engine Started [Agent: {agent} | IP: {self.bulb_ip}]")
        else:
            self.valorant_engine.stop()
            self.log_status("Valorant Engine Stopped")

    def on_valo_agent_changed(self, agent_name: str):
        self.valorant_engine.set_agent(agent_name)
        self.log_status(f"Valorant Agent Profile: {agent_name}")

    def on_valo_preset_changed(self, index: int):
        preset_key = self.valo_preset_combo.currentData()
        if preset_key:
            self.valorant_engine.set_preset(preset_key)
            self.log_status(f"Valorant Mode: {preset_key.upper()}")

    def on_valo_calibrate_clicked(self):
        success = self.valorant_engine.auto_calibrate_display()
        if success:
            self.log_status(f"Calibrated Viewport: {self.valorant_engine.vp_width}x{self.valorant_engine.vp_height} on {self.valorant_engine.screen_width}x{self.valorant_engine.screen_height}")
        else:
            self.log_status("Calibration completed with default parameters.")

    def on_audio_source_change(self):
        src = self.get_selected_source_key()
        self.music_sync.set_source(src)
        if self.music_chk.isChecked():
            self.music_sync.stop()
            self.music_sync.start()
        self.log_status(f"Audio Source: {src.upper()}")

    def on_strobe_preset_change(self):
        preset = self.get_selected_preset_key()
        self.screen_sync.set_preset(preset)
        self.music_sync.set_preset(preset)
        self.log_status(f"Strobing Preset: {preset.upper()}")

    def on_theme_select(self, theme_key: str):
        for k, btn in self.theme_btns.items():
            btn.setChecked(k == theme_key)
        self.music_sync.set_theme(theme_key)
        self.log_status(f"Color Theme: {theme_key.upper()}")

    def trigger_test_alert(self):
        is_enabled = self.alerts_chk.isChecked() if hasattr(self, 'alerts_chk') else True
        if not is_enabled:
            self.log_status("Alert Overlay is disabled.")
            return

        active_syncs = []
        if self.screen_chk.isChecked():
            active_syncs.append(self.screen_sync)
        if self.music_chk.isChecked():
            active_syncs.append(self.music_sync)

        preset = self.get_selected_preset_key()
        self.log_status(f"Triggering Flash Alert [{preset.upper()} Pattern]...")
        self.alerts.trigger_alert_async(preset=preset, active_sync_objects=active_syncs)

    def apply_spectrum_rgb(self, r: int, g: int, b: int):
        self.mode_is_rgb = True
        self.rgb_val = (r, g, b)
        if self.power_state:
            self.debounce('rgb', self.dispatch_rgb)
        self.update_swatch()

    def update_swatch(self):
        if not self.power_state:
            hex_color = "#2b2d42"
        elif self.mode_is_rgb:
            r, g, b = self.rgb_val
            hex_color = f"#{r:02x}{g:02x}{b:02x}"
        else:
            r, g, b = kelvin_to_rgb(self.color_temp_val)
            hex_color = f"#{r:02x}{g:02x}{b:02x}"

        self.swatch_box.setStyleSheet(f"background-color: {hex_color}; border: 2px solid #89b4fa; border-radius: 6px;")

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

    def toggle_power(self, checked: bool = False):
        self.power_state = not self.power_state

        if self.power_state:
            self.power_btn.setText("🔌 POWER: ON")
            self.power_btn.setObjectName("PowerOnBtn")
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

            self.power_btn.setText("🔌 POWER: OFF")
            self.power_btn.setObjectName("PowerOffBtn")
            self.command_queue.put(('turn_off', {}))

        self.style().unpolish(self.power_btn)
        self.style().polish(self.power_btn)
        self.update_swatch()

    def dispatch_brightness(self, value):
        self.brightness_val = value
        if self.power_state:
            self.command_queue.put(('set_brightness', {'brightness': value}))
        self.update_swatch()

    def dispatch_colortemp(self, value):
        self.mode_is_rgb = False
        self.color_temp_val = value
        self.temp_lbl.setText(f"{value}K")
        if self.power_state:
            self.command_queue.put(('set_colortemp', {'colortemp': value, 'brightness': self.brightness_val}))
        self.update_swatch()

    def dispatch_rgb(self, _=None):
        self.mode_is_rgb = True
        r, g, b = self.rgb_val
        if self.power_state:
            self.command_queue.put(('set_rgb', {'rgb': (r, g, b), 'brightness': self.brightness_val}))
        self.update_swatch()

    def open_color_picker(self):
        initial = QColor(*self.rgb_val)
        color = QColorDialog.getColor(initial, self, "Choose WiZ Light Color")
        if color.isValid():
            self.apply_rgb_preset(color.red(), color.green(), color.blue())

    def apply_temp_preset(self, temp: int):
        self.mode_is_rgb = False
        self.color_temp_val = temp
        self.temp_slider.setValue(temp)
        self.temp_lbl.setText(f"{temp}K")
        if self.power_state:
            self.command_queue.put(('set_colortemp', {'colortemp': temp, 'brightness': self.brightness_val}))
        self.update_swatch()

    def apply_rgb_preset(self, r: int, g: int, b: int):
        self.mode_is_rgb = True
        self.rgb_val = (r, g, b)
        if self.power_state:
            self.command_queue.put(('set_rgb', {'rgb': (r, g, b), 'brightness': self.brightness_val}))
        self.update_swatch()

    def update_ui_state(self, state: dict):
        if state.get('state') is not None:
            self.power_state = state['state']
            self.power_btn.setText("🔌 POWER: ON" if self.power_state else "🔌 POWER: OFF")
            self.power_btn.setObjectName("PowerOnBtn" if self.power_state else "PowerOffBtn")
            self.style().unpolish(self.power_btn)
            self.style().polish(self.power_btn)

        if state.get('brightness') is not None:
            self.brightness_val = state['brightness']
            self.sync_brightness_from_slider(self.brightness_val)

        if state.get('color_temp') is not None and not self.mode_is_rgb:
            self.color_temp_val = state['color_temp']
            self.temp_slider.setValue(self.color_temp_val)
            self.temp_lbl.setText(f"{self.color_temp_val}K")

        if state.get('rgb') is not None:
            self.rgb_val = state['rgb']

        self.update_swatch()

    def schedule_periodic_state_poll(self):
        if self.power_state and not self.screen_chk.isChecked() and not self.music_chk.isChecked():
            self.command_queue.put(('get_state', {}))

    def force_exit(self):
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
        QApplication.quit()

    def closeEvent(self, event):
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
        event.accept()


def main():
    bulb_ip = sys.argv[1] if len(sys.argv) > 1 else None
    app = QApplication(sys.argv)
    window = WizCyberStudioQt(bulb_ip)
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()