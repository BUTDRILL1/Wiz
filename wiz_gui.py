#!/usr/bin/env python3
"""
Wiz Smart Bulb Controller - Modern Thread-Safe Interface
Sleek dark theme UI with primary native OS color picker, interactive 2D spectrum canvas,
live color preview swatch, debounced slider controls, and thread-isolated network execution.
"""

import asyncio
import colorsys
import ipaddress
import math
import queue
import sys
import threading
import tkinter as tk
from tkinter import colorchooser, messagebox, ttk
from typing import Optional, Tuple
from pywizlight import wizlight, PilotBuilder
from pywizlight.utils import percent_to_hex
from PIL import Image, ImageTk


def kelvin_to_rgb(kelvin: int) -> Tuple[int, int, int]:
    """Convert color temperature in Kelvin (2200-6500) to approximate RGB tuple."""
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
    """Generate a 2D HSV color spectrum PIL Image."""
    img = Image.new("RGB", (width, height))
    pixels = img.load()
    for x in range(width):
        hue = x / float(width)
        for y in range(height):
            sat = 1.0 - (y / float(height))
            r, g, b = colorsys.hsv_to_rgb(hue, sat, 1.0)
            pixels[x, y] = (int(r * 255), int(g * 255), int(b * 255))
    return img


class AsyncNetworkWorker(threading.Thread):
    """Worker thread running an asyncio event loop for thread-isolated socket I/O."""

    def __init__(self, bulb_ip: str, command_queue: queue.Queue, gui_queue: queue.Queue):
        super().__init__(daemon=True)
        self.bulb_ip = bulb_ip
        self.command_queue = command_queue
        self.gui_queue = gui_queue
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self.bulb: Optional[wizlight] = None
        self.running = True

    def run(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self.bulb = wizlight(self.bulb_ip)
        
        # Perform initial state fetch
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
                self.post_gui('log', f"Worker Error: {exc}")

        self.loop.close()

    def post_gui(self, action: str, data: any):
        self.gui_queue.put((action, data))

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
                self.post_gui('log', f"Bulb ON ({cmd_type})")
                await self._execute_get_state()

            elif cmd_type == 'turn_off':
                await asyncio.wait_for(self.bulb.turn_off(), timeout=3.5)
                self.post_gui('log', "Bulb OFF")
                await self._execute_get_state()

            elif cmd_type == 'set_brightness':
                val = kwargs.get('brightness', 100)
                b_hex = percent_to_hex(val)
                await asyncio.wait_for(self.bulb.turn_on(PilotBuilder(brightness=b_hex)), timeout=3.5)
                self.post_gui('log', f"Brightness set to {val}%")
                await self._execute_get_state()

            elif cmd_type == 'set_colortemp':
                temp = kwargs.get('colortemp', 4000)
                bright = kwargs.get('brightness', 100)
                b_hex = percent_to_hex(bright)
                await asyncio.wait_for(self.bulb.turn_on(PilotBuilder(colortemp=temp, brightness=b_hex)), timeout=3.5)
                self.post_gui('log', f"Color Temp set to {temp}K")
                await self._execute_get_state()

            elif cmd_type == 'set_rgb':
                rgb = kwargs.get('rgb', (255, 255, 255))
                bright = kwargs.get('brightness', 100)
                b_hex = percent_to_hex(bright)
                await asyncio.wait_for(self.bulb.turn_on(PilotBuilder(rgb=rgb, brightness=b_hex)), timeout=3.5)
                self.post_gui('log', f"RGB Color set to {rgb}")
                await self._execute_get_state()

            elif cmd_type == 'get_state':
                await self._execute_get_state()

        except asyncio.TimeoutError:
            self.post_gui('status_bar', "Network Timeout: Bulb unreachable")
            self.post_gui('log', "Error: Command timed out. Verify Wi-Fi network.")
        except Exception as exc:
            self.post_gui('status_bar', f"Error: {exc}")
            self.post_gui('log', f"Command Error '{cmd_type}': {exc}")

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
                self.post_gui('state_update', payload)
                self.post_gui('status_bar', f"Connected to {self.bulb_ip}")
            else:
                self.post_gui('status_bar', "Connected (State empty)")
        except asyncio.TimeoutError:
            self.post_gui('status_bar', "Connection Timeout")
        except Exception as exc:
            self.post_gui('status_bar', f"State Update Error: {exc}")


class WizBulbGUI:
    """Modern dark-themed Tkinter GUI for controlling WiZ smart bulbs."""

    def __init__(self, bulb_ip: str):
        self.bulb_ip = self.validate_ip(bulb_ip)
        
        self.command_queue = queue.Queue()
        self.gui_queue = queue.Queue()

        self.root = tk.Tk()
        self.root.title(f"WiZ Controller - {self.bulb_ip}")
        self.root.geometry("500x780")
        self.root.minsize(460, 720)
        self.root.configure(bg="#181825")

        # Control Variables
        self.power_var = tk.BooleanVar(value=True)
        self.brightness_var = tk.IntVar(value=100)
        self.color_temp_var = tk.IntVar(value=4000)
        self.r_var = tk.IntVar(value=255)
        self.g_var = tk.IntVar(value=255)
        self.b_var = tk.IntVar(value=255)

        self.mode_is_rgb = False
        self.debounce_timers = {}

        self.setup_styles()
        self.setup_ui()

        # Start Async Worker Thread
        self.worker = AsyncNetworkWorker(self.bulb_ip, self.command_queue, self.gui_queue)
        self.worker.start()

        self.process_gui_queue()
        self.schedule_periodic_state_poll()

    @staticmethod
    def validate_ip(ip_str: str) -> str:
        try:
            ip = ipaddress.ip_address(ip_str.strip())
            if ip.version != 4:
                raise ValueError("Only IPv4 supported")
            return str(ip)
        except ValueError as err:
            messagebox.showerror("Invalid IP", f"Invalid IPv4 address '{ip_str}': {err}")
            sys.exit(1)

    def setup_styles(self):
        """Configure dark theme TTK styles."""
        self.style = ttk.Style()
        self.style.theme_use("clam")

        # Color Palette
        BG_DARK = "#181825"
        SURFACE = "#1e1e2e"
        SURFACE_LIGHT = "#313244"
        TEXT_PRIMARY = "#cdd6f4"
        TEXT_MUTED = "#a6adc8"
        ACCENT = "#89b4fa"

        self.style.configure(".", background=BG_DARK, foreground=TEXT_PRIMARY, font=("Segoe UI", 10))
        self.style.configure("TFrame", background=BG_DARK)
        self.style.configure("Card.TFrame", background=SURFACE, relief="flat", borderwidth=0)

        self.style.configure("Header.TLabel", background=BG_DARK, foreground=TEXT_PRIMARY, font=("Segoe UI", 16, "bold"))
        self.style.configure("Status.TLabel", background=BG_DARK, foreground=ACCENT, font=("Segoe UI", 9, "italic"))
        self.style.configure("SubHeader.TLabel", background=SURFACE, foreground=TEXT_PRIMARY, font=("Segoe UI", 11, "bold"))
        self.style.configure("Card.TLabel", background=SURFACE, foreground=TEXT_MUTED)

        # Scale Slider Style
        self.style.configure("TScale", background=SURFACE, troughcolor=SURFACE_LIGHT, sliderlength=18)

        # Button Style
        self.style.configure("Accent.TButton", background="#313244", foreground=TEXT_PRIMARY, font=("Segoe UI", 9, "bold"), borderwidth=0, padding=6)
        self.style.map("Accent.TButton", background=[("active", "#45475a")])

        self.style.configure("PrimaryColor.TButton", background="#89b4fa", foreground="#11111b", font=("Segoe UI", 10, "bold"), padding=8)
        self.style.map("PrimaryColor.TButton", background=[("active", "#b4befe")])

        self.style.configure("PowerOn.TButton", background="#a6e3a1", foreground="#11111b", font=("Segoe UI", 10, "bold"), padding=8)
        self.style.map("PowerOn.TButton", background=[("active", "#94e2d5")])

        self.style.configure("PowerOff.TButton", background="#f38ba8", foreground="#11111b", font=("Segoe UI", 10, "bold"), padding=8)
        self.style.map("PowerOff.TButton", background=[("active", "#e78284")])

    def setup_ui(self):
        main_frame = ttk.Frame(self.root, padding="16")
        main_frame.grid(row=0, column=0, sticky="nsew")

        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=1)
        main_frame.columnconfigure(0, weight=1)

        # Top Bar: Title & IP
        top_bar = ttk.Frame(main_frame)
        top_bar.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        top_bar.columnconfigure(0, weight=1)

        title = ttk.Label(top_bar, text="WiZ Smart Control", style="Header.TLabel")
        title.grid(row=0, column=0, sticky="w")

        self.status_lbl = ttk.Label(top_bar, text=f"IP: {self.bulb_ip}", style="Status.TLabel")
        self.status_lbl.grid(row=1, column=0, sticky="w")

        # Power & Live Color Swatch Card
        power_card = ttk.Frame(main_frame, style="Card.TFrame", padding="12")
        power_card.grid(row=1, column=0, sticky="ew", pady=(0, 10))
        power_card.columnconfigure(0, weight=1)

        # Power Toggle Button
        self.power_btn = ttk.Button(power_card, text="🔌 Power: ON", style="PowerOn.TButton", command=self.toggle_power)
        self.power_btn.grid(row=0, column=0, sticky="ew", padx=(0, 10))

        # Live Color Canvas Swatch (Clicking it directly opens system color picker)
        self.swatch_canvas = tk.Canvas(power_card, width=70, height=36, bg="#1e1e2e", highlightthickness=1, highlightbackground="#45475a", cursor="hand2")
        self.swatch_canvas.grid(row=0, column=1)
        self.swatch_rect = self.swatch_canvas.create_rectangle(4, 4, 66, 32, fill="#ffffff", outline="#89b4fa", width=2)
        self.swatch_canvas.bind("<Button-1>", lambda e: self.open_color_picker())

        # Brightness Section
        bright_card = ttk.Frame(main_frame, style="Card.TFrame", padding="12")
        bright_card.grid(row=2, column=0, sticky="ew", pady=(0, 10))
        bright_card.columnconfigure(1, weight=1)

        ttk.Label(bright_card, text="Brightness", style="SubHeader.TLabel").grid(row=0, column=0, sticky="w", pady=(0, 5))
        self.bright_lbl = ttk.Label(bright_card, text="100%", style="Card.TLabel", font=("Segoe UI", 10, "bold"))
        self.bright_lbl.grid(row=0, column=2, sticky="e")

        ttk.Label(bright_card, text="🔆", style="Card.TLabel").grid(row=1, column=0, sticky="w", padx=(0, 5))
        self.bright_scale = ttk.Scale(
            bright_card, from_=0, to=100, orient=tk.HORIZONTAL, variable=self.brightness_var,
            command=lambda v: self.debounce('bright', self.dispatch_brightness, v)
        )
        self.bright_scale.grid(row=1, column=1, columnspan=2, sticky="ew")

        # Color Temperature Section
        temp_card = ttk.Frame(main_frame, style="Card.TFrame", padding="12")
        temp_card.grid(row=3, column=0, sticky="ew", pady=(0, 10))
        temp_card.columnconfigure(1, weight=1)

        ttk.Label(temp_card, text="White Temperature (Kelvin)", style="SubHeader.TLabel").grid(row=0, column=0, sticky="w", pady=(0, 5))
        self.temp_lbl = ttk.Label(temp_card, text="4000K", style="Card.TLabel", font=("Segoe UI", 10, "bold"))
        self.temp_lbl.grid(row=0, column=2, sticky="e")

        ttk.Label(temp_card, text="🌡️", style="Card.TLabel").grid(row=1, column=0, sticky="w", padx=(0, 5))
        self.temp_scale = ttk.Scale(
            temp_card, from_=2200, to=6500, orient=tk.HORIZONTAL, variable=self.color_temp_var,
            command=lambda v: self.debounce('temp', self.dispatch_colortemp, v)
        )
        self.temp_scale.grid(row=1, column=1, columnspan=2, sticky="ew")

        # Color Picker Section (Primary Action: Native OS Color Wheel)
        color_card = ttk.Frame(main_frame, style="Card.TFrame", padding="12")
        color_card.grid(row=4, column=0, sticky="ew", pady=(0, 10))
        color_card.columnconfigure(0, weight=1)

        color_header = ttk.Frame(color_card, style="Card.TFrame")
        color_header.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        color_header.columnconfigure(0, weight=1)

        ttk.Label(color_header, text="RGB Color Selection", style="SubHeader.TLabel").grid(row=0, column=0, sticky="w")

        # Primary Action Button: Open System Color Picker
        sys_picker_btn = ttk.Button(color_card, text="🎨 Open System Color Wheel", style="PrimaryColor.TButton", command=self.open_color_picker)
        sys_picker_btn.grid(row=1, column=0, sticky="ew", pady=(0, 10))

        # Embedded 2D Spectrum Canvas
        self.spectrum_w, self.spectrum_h = 420, 80
        pil_img = generate_spectrum_image(self.spectrum_w, self.spectrum_h)
        self.spectrum_photo = ImageTk.PhotoImage(pil_img)

        self.spectrum_canvas = tk.Canvas(color_card, width=self.spectrum_w, height=self.spectrum_h, bg="#11111b", highlightthickness=1, highlightbackground="#45475a")
        self.spectrum_canvas.grid(row=2, column=0, sticky="ew", pady=2)
        self.spectrum_canvas.create_image(0, 0, anchor="nw", image=self.spectrum_photo)

        self.selector_ring = self.spectrum_canvas.create_oval(
            self.spectrum_w / 2 - 6, self.spectrum_h / 2 - 6,
            self.spectrum_w / 2 + 6, self.spectrum_h / 2 + 6,
            outline="#ffffff", width=2
        )

        self.spectrum_canvas.bind("<Button-1>", self.on_spectrum_click)
        self.spectrum_canvas.bind("<B1-Motion>", self.on_spectrum_click)

        # Numeric RGB Sliders
        rgb_card = ttk.Frame(main_frame, style="Card.TFrame", padding="10")
        rgb_card.grid(row=5, column=0, sticky="ew", pady=(0, 10))
        rgb_card.columnconfigure(1, weight=1)

        # Red
        ttk.Label(rgb_card, text="R", foreground="#f38ba8", style="Card.TLabel", font=("Segoe UI", 9, "bold")).grid(row=0, column=0, sticky="w")
        ttk.Scale(rgb_card, from_=0, to=255, variable=self.r_var, command=lambda v: self.debounce('rgb', self.dispatch_rgb, v)).grid(row=0, column=1, sticky="ew", padx=5)
        self.r_lbl = ttk.Label(rgb_card, text="255", style="Card.TLabel", width=4)
        self.r_lbl.grid(row=0, column=2)

        # Green
        ttk.Label(rgb_card, text="G", foreground="#a6e3a1", style="Card.TLabel", font=("Segoe UI", 9, "bold")).grid(row=1, column=0, sticky="w")
        ttk.Scale(rgb_card, from_=0, to=255, variable=self.g_var, command=lambda v: self.debounce('rgb', self.dispatch_rgb, v)).grid(row=1, column=1, sticky="ew", padx=5)
        self.g_lbl = ttk.Label(rgb_card, text="255", style="Card.TLabel", width=4)
        self.g_lbl.grid(row=1, column=2)

        # Blue
        ttk.Label(rgb_card, text="B", foreground="#89b4fa", style="Card.TLabel", font=("Segoe UI", 9, "bold")).grid(row=2, column=0, sticky="w")
        ttk.Scale(rgb_card, from_=0, to=255, variable=self.b_var, command=lambda v: self.debounce('rgb', self.dispatch_rgb, v)).grid(row=2, column=1, sticky="ew", padx=5)
        self.b_lbl = ttk.Label(rgb_card, text="255", style="Card.TLabel", width=4)
        self.b_lbl.grid(row=2, column=2)

        # Preset Chips
        preset_card = ttk.Frame(main_frame, style="Card.TFrame", padding="10")
        preset_card.grid(row=6, column=0, sticky="ew", pady=(0, 10))
        preset_card.columnconfigure(0, weight=1)

        ttk.Label(preset_card, text="Quick Presets", style="SubHeader.TLabel").grid(row=0, column=0, sticky="w", pady=(0, 6))

        preset_box = ttk.Frame(preset_card, style="Card.TFrame")
        preset_box.grid(row=1, column=0, sticky="ew")

        presets = [
            ("Warm White", lambda: self.apply_temp_preset(2700)),
            ("Daylight", lambda: self.apply_temp_preset(5500)),
            ("Cool White", lambda: self.apply_temp_preset(6500)),
            ("Red", lambda: self.apply_rgb_preset(255, 0, 0)),
            ("Green", lambda: self.apply_rgb_preset(0, 255, 0)),
            ("Blue", lambda: self.apply_rgb_preset(0, 0, 255)),
            ("Purple", lambda: self.apply_rgb_preset(180, 0, 255)),
        ]

        row_idx, col_idx = 0, 0
        for name, cmd in presets:
            btn = ttk.Button(preset_box, text=name, style="Accent.TButton", command=cmd)
            btn.grid(row=row_idx, column=col_idx, padx=2, pady=2, sticky="ew")
            col_idx += 1
            if col_idx > 3:
                col_idx = 0
                row_idx += 1

        # Activity Log Terminal Box
        log_card = ttk.Frame(main_frame, style="Card.TFrame", padding="8")
        log_card.grid(row=7, column=0, sticky="nsew")
        main_frame.rowconfigure(7, weight=1)
        log_card.columnconfigure(0, weight=1)
        log_card.rowconfigure(1, weight=1)

        ttk.Label(log_card, text="Activity Log", style="Card.TLabel", font=("Segoe UI", 9, "bold")).grid(row=0, column=0, sticky="w", pady=(0, 2))
        
        self.log_text = tk.Text(log_card, height=4, bg="#11111b", fg="#a6adc8", insertbackground="#cdd6f4",
                                font=("Consolas", 9), relief="flat", state="disabled")
        self.log_text.grid(row=1, column=0, sticky="nsew")

        scrollbar = ttk.Scrollbar(log_card, orient=tk.VERTICAL, command=self.log_text.yview)
        scrollbar.grid(row=1, column=1, sticky="ns")
        self.log_text.configure(yscrollcommand=scrollbar.set)

    def on_spectrum_click(self, event):
        x = max(0, min(self.spectrum_w - 1, event.x))
        y = max(0, min(self.spectrum_h - 1, event.y))

        self.spectrum_canvas.coords(self.selector_ring, x - 6, y - 6, x + 6, y + 6)

        hue = x / float(self.spectrum_w)
        sat = 1.0 - (y / float(self.spectrum_h))
        r, g, b = colorsys.hsv_to_rgb(hue, sat, 1.0)
        
        r_int, g_int, b_int = int(r * 255), int(g * 255), int(b * 255)
        
        self.mode_is_rgb = True
        self.r_var.set(r_int)
        self.g_var.set(g_int)
        self.b_var.set(b_int)
        self.r_lbl.config(text=str(r_int))
        self.g_lbl.config(text=str(g_int))
        self.b_lbl.config(text=str(b_int))

        if self.power_var.get():
            self.debounce('rgb', self.dispatch_rgb)
        self.update_swatch()

    def update_swatch(self):
        if not self.power_var.get():
            hex_color = "#313244"
        elif self.mode_is_rgb:
            r, g, b = self.r_var.get(), self.g_var.get(), self.b_var.get()
            hex_color = f"#{r:02x}{g:02x}{b:02x}"
        else:
            r, g, b = kelvin_to_rgb(self.color_temp_var.get())
            hex_color = f"#{r:02x}{g:02x}{b:02x}"

        self.swatch_canvas.itemconfig(self.swatch_rect, fill=hex_color)

    def log_status(self, message: str):
        self.log_text.config(state="normal")
        self.log_text.insert(tk.END, f"{message}\n")
        self.log_text.see(tk.END)
        self.log_text.config(state="disabled")

    def debounce(self, key: str, action, *args):
        if key in self.debounce_timers:
            self.root.after_cancel(self.debounce_timers[key])
        self.debounce_timers[key] = self.root.after(100, lambda: action(*args))

    def toggle_power(self):
        new_state = not self.power_var.get()
        self.power_var.set(new_state)

        if new_state:
            self.power_btn.config(text="🔌 Power: ON", style="PowerOn.TButton")
            self.command_queue.put(('turn_on', {
                'brightness': self.brightness_var.get(),
                'colortemp': None if self.mode_is_rgb else self.color_temp_var.get(),
                'rgb': (self.r_var.get(), self.g_var.get(), self.b_var.get()) if self.mode_is_rgb else None
            }))
        else:
            self.power_btn.config(text="🔌 Power: OFF", style="PowerOff.TButton")
            self.command_queue.put(('turn_off', {}))

        self.update_swatch()

    def dispatch_brightness(self, value):
        val = int(float(value))
        self.bright_lbl.config(text=f"{val}%")
        if self.power_var.get():
            self.command_queue.put(('set_brightness', {'brightness': val}))
        self.update_swatch()

    def dispatch_colortemp(self, value):
        self.mode_is_rgb = False
        val = int(float(value))
        self.temp_lbl.config(text=f"{val}K")
        if self.power_var.get():
            self.command_queue.put(('set_colortemp', {'colortemp': val, 'brightness': self.brightness_var.get()}))
        self.update_swatch()

    def dispatch_rgb(self, _=None):
        self.mode_is_rgb = True
        r, g, b = self.r_var.get(), self.g_var.get(), self.b_var.get()
        self.r_lbl.config(text=str(r))
        self.g_lbl.config(text=str(g))
        self.b_lbl.config(text=str(b))
        if self.power_var.get():
            self.command_queue.put(('set_rgb', {'rgb': (r, g, b), 'brightness': self.brightness_var.get()}))
        self.update_swatch()

    def open_color_picker(self):
        """Open system native color picker modal."""
        initial_color = (self.r_var.get(), self.g_var.get(), self.b_var.get())
        chosen = colorchooser.askcolor(color=initial_color, title="Choose WiZ Light Color")
        if chosen and chosen[0]:
            r, g, b = map(int, chosen[0])
            self.apply_rgb_preset(r, g, b)

    def apply_temp_preset(self, temp: int):
        self.mode_is_rgb = False
        self.color_temp_var.set(temp)
        self.temp_lbl.config(text=f"{temp}K")
        if self.power_var.get():
            self.command_queue.put(('set_colortemp', {'colortemp': temp, 'brightness': self.brightness_var.get()}))
        self.update_swatch()

    def apply_rgb_preset(self, r: int, g: int, b: int):
        self.mode_is_rgb = True
        self.r_var.set(r)
        self.g_var.set(g)
        self.b_var.set(b)
        self.r_lbl.config(text=str(r))
        self.g_lbl.config(text=str(g))
        self.b_lbl.config(text=str(b))
        if self.power_var.get():
            self.command_queue.put(('set_rgb', {'rgb': (r, g, b), 'brightness': self.brightness_var.get()}))
        self.update_swatch()

    def process_gui_queue(self):
        while not self.gui_queue.empty():
            try:
                action, data = self.gui_queue.get_nowait()
                if action == 'log':
                    self.log_status(data)
                elif action == 'status_bar':
                    self.status_lbl.config(text=f"IP: {self.bulb_ip} | {data}")
                elif action == 'state_update':
                    self.update_ui_state(data)
                self.gui_queue.task_done()
            except queue.Empty:
                break

        self.root.after(50, self.process_gui_queue)

    def update_ui_state(self, state: dict):
        if state.get('state') is not None:
            is_on = state['state']
            self.power_var.set(is_on)
            self.power_btn.config(
                text="🔌 Power: ON" if is_on else "🔌 Power: OFF",
                style="PowerOn.TButton" if is_on else "PowerOff.TButton"
            )

        if state.get('brightness') is not None:
            b_val = state['brightness']
            self.brightness_var.set(b_val)
            self.bright_lbl.config(text=f"{b_val}%")

        if state.get('color_temp') is not None and not self.mode_is_rgb:
            t_val = state['color_temp']
            self.color_temp_var.set(t_val)
            self.temp_lbl.config(text=f"{t_val}K")

        if state.get('rgb') is not None:
            r, g, b = state['rgb']
            self.r_var.set(r)
            self.g_var.set(g)
            self.b_var.set(b)
            self.r_lbl.config(text=str(r))
            self.g_lbl.config(text=str(g))
            self.b_lbl.config(text=str(b))

        self.update_swatch()

    def schedule_periodic_state_poll(self):
        if self.power_var.get():
            self.command_queue.put(('get_state', {}))
        self.root.after(8000, self.schedule_periodic_state_poll)

    def run(self):
        self.root.protocol("WM_DELETE_WINDOW", self.on_closing)
        self.log_status(f"GUI Started. Target IP: {self.bulb_ip}")
        self.root.mainloop()

    def on_closing(self):
        self.worker.running = False
        self.command_queue.put(None)
        self.root.destroy()


def main():
    if len(sys.argv) < 2:
        print("Usage: python wiz_gui.py <bulb_ip>", file=sys.stderr)
        print("Example: python wiz_gui.py 192.168.1.10", file=sys.stderr)
        sys.exit(1)

    bulb_ip = sys.argv[1]
    app = WizBulbGUI(bulb_ip)
    app.run()


if __name__ == "__main__":
    main()