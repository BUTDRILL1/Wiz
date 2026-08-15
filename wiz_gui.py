#!/usr/bin/env python3
"""WiZ CyberStudio - Hardware-Accelerated PySide6 Qt6 Control Hub."""

import asyncio
import colorsys
import ipaddress
import math
import queue
import sys
from typing import Optional, Tuple

from PySide6.QtCore import Qt, QThread, Signal, QTimer, QPoint
from PySide6.QtGui import QColor, QImage, QPixmap, QPainter, QPen, QFont
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QPushButton, QSlider, QFrame, QTabWidget, QCheckBox,
    QRadioButton, QButtonGroup, QTextEdit, QColorDialog, QMessageBox
)

from PIL import Image
from pywizlight import wizlight, PilotBuilder
from pywizlight.utils import percent_to_hex

from wiz_screen_sync import WizScreenSync
from wiz_music_sync import WizMusicSync
from wiz_alerts import WizNotificationAlerts


def kelvin_to_rgb(kelvin: int) -> Tuple[int, int, int]:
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
    img = Image.new("RGB", (width, height))
    pixels = img.load()
    for x in range(width):
        hue = x / float(width)
        for y in range(height):
            sat = 1.0 - (y / float(height))
            r, g, b = colorsys.hsv_to_rgb(hue, sat, 1.0)
            pixels[x, y] = (int(r * 255), int(g * 255), int(b * 255))
    return img


class QtNetworkWorker(QThread):
    gui_signal = Signal(str, object)

    def __init__(self, bulb_ip: str, command_queue: queue.Queue):
        super().__init__()
        self.bulb_ip = bulb_ip
        self.command_queue = command_queue
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self.bulb: Optional[wizlight] = None
        self.running = True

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

    async def _process_command(self, cmd_type: str, kwargs: dict):
        try:
            if cmd_type == 'turn_on':
                brightness = kwargs.get('brightness', 100)
                b_hex = percent_to_hex(brightness)
                colortemp = kwargs.get('colortemp')
                rgb = kwargs.get('rgb')
                
                if rgb:
                    pilot = PilotBuilder(rgb=rgb, brightness=b_hex)
                elif colortemp:
                    pilot = PilotBuilder(colortemp=colortemp, brightness=b_hex)
                else:
                    pilot = PilotBuilder(brightness=b_hex)
                    
                await asyncio.wait_for(self.bulb.turn_on(pilot), timeout=3.5)
                self.gui_signal.emit('log', f"Bulb ON ({cmd_type})")
                await self._execute_get_state()

            elif cmd_type == 'turn_off':
                await asyncio.wait_for(self.bulb.turn_off(), timeout=3.5)
                self.gui_signal.emit('log', "Bulb OFF")
                await self._execute_get_state()

            elif cmd_type == 'set_brightness':
                val = kwargs.get('brightness', 100)
                b_hex = percent_to_hex(val)
                await asyncio.wait_for(self.bulb.turn_on(PilotBuilder(brightness=b_hex)), timeout=3.5)
                self.gui_signal.emit('log', f"Brightness set to {val}%")
                await self._execute_get_state()

            elif cmd_type == 'set_colortemp':
                temp = kwargs.get('colortemp', 4000)
                bright = kwargs.get('brightness', 100)
                b_hex = percent_to_hex(bright)
                await asyncio.wait_for(self.bulb.turn_on(PilotBuilder(colortemp=temp, brightness=b_hex)), timeout=3.5)
                self.gui_signal.emit('log', f"Color Temp set to {temp}K")
                await self._execute_get_state()

            elif cmd_type == 'set_rgb':
                rgb = kwargs.get('rgb', (255, 255, 255))
                bright = kwargs.get('brightness', 100)
                b_hex = percent_to_hex(bright)
                await asyncio.wait_for(self.bulb.turn_on(PilotBuilder(rgb=rgb, brightness=b_hex)), timeout=3.5)
                self.gui_signal.emit('log', f"RGB Color set to {rgb}")
                await self._execute_get_state()

            elif cmd_type == 'get_state':
                await self._execute_get_state()

        except asyncio.TimeoutError:
            self.gui_signal.emit('status_bar', "Network Timeout")
            self.gui_signal.emit('log', "Error: Connection timed out.")
        except Exception as exc:
            self.gui_signal.emit('status_bar', f"Error: {exc}")
            self.gui_signal.emit('log', f"Command Error: {exc}")

    async def _execute_get_state(self):
        try:
            await asyncio.wait_for(self.bulb.updateState(), timeout=3.5)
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
                self.gui_signal.emit('status_bar', "ONLINE")
        except asyncio.TimeoutError:
            self.gui_signal.emit('status_bar', "TIMEOUT")
        except Exception as exc:
            self.gui_signal.emit('status_bar', "OFFLINE")


class SpectrumWidget(QLabel):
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
    def __init__(self, bulb_ip: str):
        super().__init__()
        self.bulb_ip = self.validate_ip(bulb_ip)

        self.command_queue = queue.Queue()

        self.screen_sync = WizScreenSync(self.bulb_ip)
        self.music_sync = WizMusicSync(self.bulb_ip)
        self.alerts = WizNotificationAlerts(self.bulb_ip)

        self.setWindowTitle(f"WiZ CyberStudio Hub - {self.bulb_ip}")
        self.resize(600, 860)
        self.setMinimumSize(540, 760)

        self.power_state = True
        self.brightness_val = 100
        self.latency_ms_val = 20
        self.color_temp_val = 4000
        self.rgb_val = (255, 255, 255)
        self.mode_is_rgb = False
        self.debounce_timers = {}

        self.setup_stylesheet()
        self.setup_ui()

        self.worker = QtNetworkWorker(self.bulb_ip, self.command_queue)
        self.worker.gui_signal.connect(self.handle_gui_signal)
        self.worker.start()

        self.poll_timer = QTimer(self)
        self.poll_timer.timeout.connect(self.schedule_periodic_state_poll)
        self.poll_timer.start(8000)

    @staticmethod
    def validate_ip(ip_str: str) -> str:
        try:
            ip = ipaddress.ip_address(ip_str.strip())
            if ip.version != 4:
                raise ValueError("Only IPv4 supported")
            return str(ip)
        except ValueError as err:
            QMessageBox.critical(None, "Invalid IP", f"Invalid IPv4 address '{ip_str}': {err}")
            sys.exit(1)

    def setup_stylesheet(self):
        self.setStyleSheet("""
            QMainWindow {
                background-color: #0f0f17;
            }
            QWidget {
                color: #cdd6f4;
                font-family: 'Segoe UI', sans-serif;
                font-size: 13px;
            }
            QFrame#Card {
                background-color: #181824;
                border: 1px solid #2a2a3e;
                border-radius: 10px;
            }
            QTabWidget::pane {
                border: 1px solid #2a2a3e;
                background-color: #181824;
                border-radius: 10px;
            }
            QTabBar::tab {
                background-color: #11111b;
                color: #a6adc8;
                padding: 10px 18px;
                font-weight: bold;
                border-top-left-radius: 8px;
                border-top-right-radius: 8px;
            }
            QTabBar::tab:selected {
                background-color: #181824;
                color: #89b4fa;
                border-bottom: 2px solid #89b4fa;
            }
            QPushButton {
                background-color: #313244;
                color: #cdd6f4;
                border: none;
                border-radius: 6px;
                padding: 8px 14px;
                font-weight: bold;
            }
            QPushButton:hover {
                background-color: #45475a;
            }
            QPushButton#PrimaryBtn {
                background-color: #89b4fa;
                color: #11111b;
            }
            QPushButton#PrimaryBtn:hover {
                background-color: #b4befe;
            }
            QPushButton#PowerOnBtn {
                background-color: #a6e3a1;
                color: #11111b;
            }
            QPushButton#PowerOffBtn {
                background-color: #f38ba8;
                color: #11111b;
            }
            QPushButton#AlertBtn {
                background-color: #f38ba8;
                color: #11111b;
            }
            QSlider::groove:horizontal {
                height: 6px;
                background: #313244;
                border-radius: 3px;
            }
            QSlider::sub-page:horizontal {
                background: #89b4fa;
                border-radius: 3px;
            }
            QSlider::handle:horizontal {
                background: #cdd6f4;
                width: 16px;
                margin-top: -5px;
                margin-bottom: -5px;
                border-radius: 8px;
            }
            QTextEdit {
                background-color: #11111b;
                color: #a6adc8;
                font-family: 'Consolas', monospace;
                border: 1px solid #2a2a3e;
                border-radius: 6px;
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
        main_layout.setContentsMargins(16, 16, 16, 16)
        main_layout.setSpacing(12)

        # Header Bar Card
        header_card = QFrame(self)
        header_card.setObjectName("Card")
        header_layout = QHBoxLayout(header_card)
        header_layout.setContentsMargins(14, 10, 14, 10)

        title_lbl = QLabel("WIZ CYBERSTUDIO QT", self)
        title_lbl.setFont(QFont("Segoe UI", 14, QFont.Bold))
        header_layout.addWidget(title_lbl)

        header_layout.addStretch()

        self.status_badge = QLabel(f"ONLINE | {self.bulb_ip}", self)
        self.status_badge.setStyleSheet("color: #a6e3a1; font-family: Consolas; font-weight: bold;")
        header_layout.addWidget(self.status_badge)

        main_layout.addWidget(header_card)

        # Master Power & Swatch Bar
        power_card = QFrame(self)
        power_card.setObjectName("Card")
        power_layout = QHBoxLayout(power_card)
        power_layout.setContentsMargins(14, 10, 14, 10)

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
        self.tab_logs = QWidget()

        self.tabs.addTab(self.tab_controls, "🎛️ STUDIO CONTROLS")
        self.tabs.addTab(self.tab_music, "🎵 MUSIC BEAT SYNC")
        self.tabs.addTab(self.tab_screen, "🖥️ SCREEN MATCH")
        self.tabs.addTab(self.tab_logs, "📊 TELEMETRY")

        self.setup_tab_controls()
        self.setup_tab_music()
        self.setup_tab_screen()
        self.setup_tab_logs()

    def setup_tab_controls(self):
        layout = QVBoxLayout(self.tab_controls)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        sys_picker_btn = QPushButton("🎨 OPEN SYSTEM COLOR WHEEL", self)
        sys_picker_btn.setObjectName("PrimaryBtn")
        sys_picker_btn.setMinimumHeight(38)
        sys_picker_btn.clicked.connect(self.open_color_picker)
        layout.addWidget(sys_picker_btn)

        sliders_card = QFrame(self)
        sliders_card.setObjectName("Card")
        sliders_layout = QVBoxLayout(sliders_card)
        sliders_layout.setContentsMargins(12, 12, 12, 12)

        # Brightness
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
        spectrum_layout.setContentsMargins(12, 12, 12, 12)
        spectrum_layout.addWidget(QLabel("2D HSV COLOR SPECTRUM", self))

        self.spectrum_widget = SpectrumWidget(width=500, height=75, parent=self)
        self.spectrum_widget.colorPicked.connect(self.apply_spectrum_rgb)
        spectrum_layout.addWidget(self.spectrum_widget)

        layout.addWidget(spectrum_card)

        # Quick Presets Card
        preset_card = QFrame(self)
        preset_card.setObjectName("Card")
        preset_layout = QVBoxLayout(preset_card)
        preset_layout.setContentsMargins(12, 10, 12, 10)
        preset_layout.addWidget(QLabel("QUICK PRESETS", self))

        preset_row = QHBoxLayout()
        presets = [
            ("Warm", lambda: self.apply_temp_preset(2700)),
            ("Daylight", lambda: self.apply_temp_preset(5500)),
            ("Cool", lambda: self.apply_temp_preset(6500)),
            ("Red", lambda: self.apply_rgb_preset(255, 0, 0)),
            ("Green", lambda: self.apply_rgb_preset(0, 255, 0)),
            ("Blue", lambda: self.apply_rgb_preset(0, 0, 255)),
            ("Purple", lambda: self.apply_rgb_preset(180, 0, 255)),
        ]

        for name, cmd in presets:
            btn = QPushButton(name, self)
            btn.clicked.connect(cmd)
            preset_row.addWidget(btn)

        preset_layout.addLayout(preset_row)
        layout.addWidget(preset_card)

    def setup_tab_music(self):
        layout = QVBoxLayout(self.tab_music)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        self.music_chk = QCheckBox("🎵 ENABLE MUSIC BEAT SYNC", self)
        self.music_chk.toggled.connect(self.on_music_sync_toggle)
        layout.addWidget(self.music_chk)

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
        themes = [("Rainbow", "rainbow"), ("Club", "club"), ("Fire", "fire"), ("Ocean", "ocean"), ("Sesh", "sesh")]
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
        self.latency_lbl_music = QLabel("20 ms (50 FPS)", self)
        self.latency_lbl_music.setStyleSheet("color: #a6e3a1; font-weight: bold;")
        l_hdr.addWidget(self.latency_lbl_music)
        shared_layout.addLayout(l_hdr)

        self.latency_slider_music = QSlider(Qt.Horizontal, self)
        self.latency_slider_music.setRange(10, 250)
        self.latency_slider_music.setValue(20)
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

        spatial_card = QFrame(self)
        spatial_card.setObjectName("Card")
        spatial_layout = QVBoxLayout(spatial_card)
        spatial_layout.setContentsMargins(12, 10, 12, 10)
        
        hdr = QLabel("SPATIAL BULB ARRANGEMENT (EDGE SYNC)", self)
        spatial_layout.addWidget(hdr)

        self.spatial_container = QWidget(self)
        self.spatial_container.setFixedSize(500, 300)
        self.spatial_container.setStyleSheet("background-color: #11111b; border: 1px solid #2a2a3e; border-radius: 8px;")

        laptop_lbl = QLabel("LAPTOP", self.spatial_container)
        laptop_lbl.setAlignment(Qt.AlignCenter)
        laptop_lbl.setGeometry(150, 200, 200, 100)
        laptop_lbl.setStyleSheet("background-color: #45475a; color: #11111b; font-weight: bold; font-size: 16px; border-radius: 4px;")

        self.spatial_btns = {}
        def create_spatial_btn(name, id_str, x, y, w, h):
            btn = QPushButton(name, self.spatial_container)
            btn.setGeometry(x, y, w, h)
            btn.setStyleSheet("background-color: #313244; color: #a6adc8; border-radius: 20px; font-weight: bold;")
            btn.clicked.connect(lambda _, s=id_str: self.on_spatial_select(s))
            self.spatial_btns[id_str] = btn

        create_spatial_btn("L", "mid_left", 30, 140, 60, 80)
        create_spatial_btn("TL", "top_left", 60, 30, 80, 50)
        
        create_spatial_btn("TC", "top_center", 200, 20, 100, 40)
        create_spatial_btn("ALL", "full_screen", 200, 120, 100, 40)

        create_spatial_btn("TR", "top_right", 360, 30, 80, 50)
        create_spatial_btn("R", "mid_right", 410, 140, 60, 80)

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
        self.latency_lbl = QLabel("20 ms (50 FPS)", self)
        self.latency_lbl.setStyleSheet("color: #a6e3a1; font-weight: bold;")
        l_hdr.addWidget(self.latency_lbl)
        shared_layout.addLayout(l_hdr)

        self.latency_slider = QSlider(Qt.Horizontal, self)
        self.latency_slider.setRange(10, 250)
        self.latency_slider.setValue(20)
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
        
        # Initial ui color update
        self.update_spatial_ui()

    def on_spatial_select(self, region_id):
        self.active_spatial = region_id
        self.screen_sync.set_capture_region(region_id)
        self.update_spatial_ui()
        self.log_status(f"Bulb spatially anchored to: {region_id.upper()}")

    def update_spatial_ui(self):
        for k, btn in self.spatial_btns.items():
            if k == self.active_spatial:
                btn.setStyleSheet("background-color: #f9e2af; color: #11111b; border-radius: 20px; font-weight: bold; border: 2px solid #ffffff;")
            else:
                btn.setStyleSheet("background-color: #313244; color: #a6adc8; border-radius: 20px; font-weight: bold;")

    def setup_tab_logs(self):
        layout = QVBoxLayout(self.tab_logs)
        layout.setContentsMargins(12, 12, 12, 12)

        self.log_text = QTextEdit(self)
        self.log_text.setReadOnly(True)
        layout.addWidget(self.log_text)

    def on_latency_knob_change(self, ms_val: int):
        self.latency_ms_val = ms_val
        fps = int(1000.0 / ms_val)
        
        if hasattr(self, 'latency_lbl'):
            self.latency_lbl.setText(f"{ms_val} ms ({fps} FPS)")
            self.latency_slider.blockSignals(True)
            self.latency_slider.setValue(ms_val)
            self.latency_slider.blockSignals(False)

        if hasattr(self, 'latency_lbl_music'):
            self.latency_lbl_music.setText(f"{ms_val} ms ({fps} FPS)")
            self.latency_slider_music.blockSignals(True)
            self.latency_slider_music.setValue(ms_val)
            self.latency_slider_music.blockSignals(False)

        sec = ms_val / 1000.0
        self.screen_sync.set_interval(sec)
        self.music_sync.set_interval(sec)

    def sync_brightness_from_slider(self, val: int):
        self.brightness_val = val
        self.bright_lbl_1.setText(f"{val}%")
        self.bright_slider_1.blockSignals(True)
        self.bright_slider_1.setValue(val)
        self.bright_slider_1.blockSignals(False)

        if hasattr(self, 'bright_lbl_2'):
            self.bright_lbl_2.setText(f"{val}%")
            self.bright_slider_2.blockSignals(True)
            self.bright_slider_2.setValue(val)
            self.bright_slider_2.blockSignals(False)
            
        if hasattr(self, 'bright_lbl_3'):
            self.bright_lbl_3.setText(f"{val}%")
            self.bright_slider_3.blockSignals(True)
            self.bright_slider_3.setValue(val)
            self.bright_slider_3.blockSignals(False)

        self.screen_sync.set_brightness(val)
        self.music_sync.set_brightness(val)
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
            preset = self.get_selected_preset_key()
            self.screen_sync.set_preset(preset)
            self.screen_sync.set_brightness(self.brightness_val)
            self.screen_sync.set_interval(self.latency_ms_val / 1000.0)
            self.screen_sync.start()
            self.log_status(f"Screen Ambilight Started [{preset.upper()} Preset | {self.latency_ms_val}ms]")
        else:
            self.screen_sync.stop()
            self.log_status("Screen Ambilight Stopped")

    def on_music_sync_toggle(self, checked: bool):
        if checked:
            if self.screen_chk.isChecked():
                self.screen_chk.setChecked(False)
                self.screen_sync.stop()
            src = self.get_selected_source_key()
            preset = self.get_selected_preset_key()
            self.music_sync.set_source(src)
            self.music_sync.set_preset(preset)
            self.music_sync.set_brightness(self.brightness_val)
            self.music_sync.set_interval(self.latency_ms_val / 1000.0)
            self.music_sync.start()
            self.log_status(f"Music Sync Started [{src.upper()} | {preset.upper()} | {self.latency_ms_val}ms]")
        else:
            self.music_sync.stop()
            self.log_status("Music Sync Stopped")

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
            hex_color = "#313244"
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
            self.power_btn.setText("🔌 POWER: OFF")
            self.power_btn.setObjectName("PowerOffBtn")
            self.command_queue.put(('turn_off', {}))

        self.style().unpolish(self.power_btn)
        self.style().polish(self.power_btn)
        self.update_swatch()

    def dispatch_brightness(self, value):
        self.brightness_val = value
        self.bright_lbl_1.setText(f"{value}%")
        if hasattr(self, 'bright_lbl_2'): self.bright_lbl_2.setText(f"{value}%")
        if hasattr(self, 'bright_lbl_3'): self.bright_lbl_3.setText(f"{value}%")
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
            self.bright_slider_1.setValue(self.brightness_val)
            self.bright_slider_2.setValue(self.brightness_val)
            self.bright_lbl_1.setText(f"{self.brightness_val}%")
            self.bright_lbl_2.setText(f"{self.brightness_val}%")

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

    def closeEvent(self, event):
        self.screen_sync.stop()
        self.music_sync.stop()
        self.worker.running = False
        self.command_queue.put(None)
        event.accept()


def main():
    if len(sys.argv) < 2:
        print("Usage: python wiz_gui.py <bulb_ip>", file=sys.stderr)
        print("Example: python wiz_gui.py 192.168.1.10", file=sys.stderr)
        sys.exit(1)

    bulb_ip = sys.argv[1]
    app = QApplication(sys.argv)
    window = WizCyberStudioQt(bulb_ip)
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()