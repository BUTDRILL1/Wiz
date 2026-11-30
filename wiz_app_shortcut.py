#!/usr/bin/env python3
"""
Cross-platform desktop app launcher / Start Menu / Applications integration
for Linux (all XDG desktops), Windows 10/11, and macOS.
Uses Python standard library only so it runs anywhere without extra dependencies.
"""

import argparse
import os
from pathlib import Path
import plistlib
import shutil
import struct
import subprocess
import sys
import zlib
from typing import Tuple


APP_NAME = "WiZ Studio"
APP_SLUG = "wiz-studio"
APP_ID = "io.github.butdrill1.wiz-studio"
APP_COMMENT = "Control WiZ smart bulbs with music strobe, screen ambilight, and color calibration"


SVG_ICON = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256">
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#1c1c1e"/>
      <stop offset="100%" stop-color="#0b0b0d"/>
    </linearGradient>
    <linearGradient id="glow" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#0a84ff"/>
      <stop offset="55%" stop-color="#5e5ce6"/>
      <stop offset="100%" stop-color="#30d158"/>
    </linearGradient>
  </defs>
  <rect x="12" y="12" width="232" height="232" rx="54" fill="url(#bg)" stroke="#2c2c2e" stroke-width="6"/>
  <circle cx="128" cy="108" r="54" fill="url(#glow)"/>
  <rect x="104" y="168" width="48" height="14" rx="7" fill="#ebebf5"/>
  <rect x="112" y="188" width="32" height="12" rx="6" fill="#8e8e93"/>
</svg>
"""


def _generate_icon_png(size: int = 256) -> bytes:
    """Generate a crisp anti-aliased 256x256 RGBA app icon PNG using pure stdlib."""
    raw_rows = bytearray()
    cx = (size - 1) / 2.0
    cy_bulb = size * 0.42
    r_bulb = size * 0.21
    pad = size * 0.05
    corner = size * 0.21

    for y in range(size):
        raw_rows.append(0)  # PNG filter type 0 (None)
        yn = y / float(size - 1)
        for x in range(size):
            xn = x / float(size - 1)

            # Rounded-square signed distance
            dx = max(abs(x - cx) - (cx - pad - corner), 0.0)
            dy = max(abs(y - cx) - (cx - pad - corner), 0.0)
            dist_bg = (dx * dx + dy * dy) ** 0.5 - corner
            if dist_bg > 0.8:
                raw_rows.extend((0, 0, 0, 0))
                continue

            alpha = 255 if dist_bg < -0.8 else int(max(0.0, min(1.0, 0.5 - dist_bg / 1.6)) * 255)

            # Dark-glass background gradient (#1c1c1e -> #0b0b0d)
            t_bg = (xn + yn) * 0.5
            r = int(28 * (1.0 - t_bg) + 11 * t_bg)
            g = int(28 * (1.0 - t_bg) + 11 * t_bg)
            b = int(30 * (1.0 - t_bg) + 13 * t_bg)

            # Glowing bulb orb (#0a84ff -> #5e5ce6 -> #30d158)
            db = ((x - cx) ** 2 + (y - cy_bulb) ** 2) ** 0.5
            if db < r_bulb + 1.2:
                cov = 1.0 if db < r_bulb - 0.8 else max(0.0, min(1.0, (r_bulb + 0.8 - db) / 1.6))
                tg = max(0.0, min(1.0, ((x - (cx - r_bulb)) + (y - (cy_bulb - r_bulb))) / (4.0 * r_bulb / 1.4)))
                if tg < 0.55:
                    u = tg / 0.55
                    or_c = 10 * (1 - u) + 94 * u
                    og_c = 132 * (1 - u) + 92 * u
                    ob_c = 255 * (1 - u) + 230 * u
                else:
                    u = (tg - 0.55) / 0.45
                    or_c = 94 * (1 - u) + 48 * u
                    og_c = 92 * (1 - u) + 209 * u
                    ob_c = 230 * (1 - u) + 88 * u
                r = int(r * (1 - cov) + or_c * cov)
                g = int(g * (1 - cov) + og_c * cov)
                b = int(b * (1 - cov) + ob_c * cov)

            # Bulb base bars
            if size * 0.655 <= y <= size * 0.710 and abs(x - cx) <= size * 0.095:
                r, g, b = 235, 235, 245
            elif size * 0.735 <= y <= size * 0.782 and abs(x - cx) <= size * 0.062:
                r, g, b = 142, 142, 147

            raw_rows.extend((r, g, b, alpha))

    def _chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(raw_rows), level=9)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


def _png_to_ico(png_bytes: bytes, size: int = 256) -> bytes:
    """Wrap a PNG image into a valid Windows Vista/10/11 .ico container."""
    dim = 0 if size >= 256 else size
    header = struct.pack("<HHH", 0, 1, 1)
    entry = struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(png_bytes), 22)
    return header + entry + png_bytes


def _png_to_icns(png_bytes: bytes) -> bytes:
    """Wrap a 256x256 PNG into a valid macOS .icns ('ic08') container."""
    chunk_len = 8 + len(png_bytes)
    total_len = 8 + chunk_len
    return b"icns" + struct.pack(">I", total_len) + b"ic08" + struct.pack(">I", chunk_len) + png_bytes


def resolve_gui_command() -> Tuple[str, str, Path]:
    """
    Resolve (executable, arguments, working_dir) to launch wiz-gui cleanly
    whether installed via pipx, inside a venv, or run directly from source.
    Note: use os.path.abspath (NOT Path.resolve) on sys.executable so venv
    python symlinks on Linux/macOS stay inside the venv's bin/ directory.
    """
    module_dir = Path(__file__).resolve().parent
    wiz_gui_py = module_dir / "wiz_gui.py"
    py_exe = Path(os.path.abspath(sys.executable))
    exe_dir = py_exe.parent

    if sys.platform == "win32":
        candidates = [
            exe_dir / "wiz-gui.exe",
            Path(sys.prefix) / "Scripts" / "wiz-gui.exe",
            Path.home() / ".local" / "bin" / "wiz-gui.exe",
        ]
        which_hit = shutil.which("wiz-gui")
        if which_hit:
            candidates.insert(0, Path(os.path.abspath(which_hit)))
        for c in candidates:
            if c.is_file():
                return (str(c), "", Path.home())

        pyw = exe_dir / "pythonw.exe"
        py_bin = pyw if pyw.is_file() else py_exe
        return (str(py_bin), f'"{wiz_gui_py}"', module_dir)

    candidates = [
        Path.home() / ".local" / "bin" / "wiz-gui",
        exe_dir / "wiz-gui",
        Path(sys.prefix) / "bin" / "wiz-gui",
    ]
    which_hit = shutil.which("wiz-gui")
    if which_hit:
        candidates.insert(0, Path(os.path.abspath(which_hit)))
    for c in candidates:
        if c.is_file() and os.access(c, os.X_OK):
            return (str(c), "", Path.home())

    return (str(py_exe), str(wiz_gui_py), module_dir)


# ── Linux (XDG Desktop Entry: Arch, Fedora, Ubuntu, Debian, openSUSE, etc.) ──

def _linux_paths() -> Tuple[Path, Path, Path]:
    xdg_data = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
    desktop_file = xdg_data / "applications" / f"{APP_SLUG}.desktop"
    svg_file = xdg_data / "icons" / "hicolor" / "scalable" / "apps" / f"{APP_SLUG}.svg"
    png_file = xdg_data / "icons" / "hicolor" / "256x256" / "apps" / f"{APP_SLUG}.png"
    return desktop_file, svg_file, png_file


def _install_linux() -> Path:
    desktop_file, svg_file, png_file = _linux_paths()
    desktop_file.parent.mkdir(parents=True, exist_ok=True)
    svg_file.parent.mkdir(parents=True, exist_ok=True)
    png_file.parent.mkdir(parents=True, exist_ok=True)

    svg_file.write_text(SVG_ICON, encoding="utf-8")
    png_file.write_bytes(_generate_icon_png(256))

    exe, arg, _ = resolve_gui_command()
    exec_line = f'"{exe}" "{arg}"' if arg else f'"{exe}"'

    content = (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Version=1.0\n"
        f"Name={APP_NAME}\n"
        "GenericName=Smart Bulb Controller\n"
        f"Comment={APP_COMMENT}\n"
        f"Exec={exec_line}\n"
        f"TryExec={exe}\n"
        f"Icon={APP_SLUG}\n"
        "Terminal=false\n"
        "Categories=Utility;AudioVideo;Settings;HardwareSettings;\n"
        f"StartupWMClass={APP_SLUG}\n"
        "Keywords=wiz;light;bulb;led;ambilight;strobe;\n"
    )
    desktop_file.write_text(content, encoding="utf-8")
    desktop_file.chmod(0o755)

    for cmd in (
        ["update-desktop-database", str(desktop_file.parent)],
        ["gtk-update-icon-cache", "-f", "-t", str(svg_file.parents[2])],
    ):
        if shutil.which(cmd[0]):
            subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)

    return desktop_file


def _uninstall_linux() -> list:
    removed = []
    for p in _linux_paths():
        if p.exists():
            p.unlink()
            removed.append(p)
    desktop_dir = _linux_paths()[0].parent
    if shutil.which("update-desktop-database") and desktop_dir.is_dir():
        subprocess.run(["update-desktop-database", str(desktop_dir)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    return removed


# ── Windows 10 / 11 (Start Menu .lnk + .ico) ──

def _windows_paths() -> Tuple[Path, Path]:
    appdata = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
    localappdata = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
    lnk_file = appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs" / f"{APP_NAME}.lnk"
    ico_file = localappdata / APP_SLUG / f"{APP_SLUG}.ico"
    return lnk_file, ico_file


def _install_windows() -> Path:
    lnk_file, ico_file = _windows_paths()
    lnk_file.parent.mkdir(parents=True, exist_ok=True)
    ico_file.parent.mkdir(parents=True, exist_ok=True)
    ico_file.write_bytes(_png_to_ico(_generate_icon_png(256), 256))

    exe, arg, workdir = resolve_gui_command()
    ps_script = (
        "$ws = New-Object -ComObject WScript.Shell; "
        "$sc = $ws.CreateShortcut($env:WIZ_LNK); "
        "$sc.TargetPath = $env:WIZ_TARGET; "
        "if ($env:WIZ_ARGS) { $sc.Arguments = $env:WIZ_ARGS }; "
        "$sc.WorkingDirectory = $env:WIZ_WORKDIR; "
        "$sc.IconLocation = $env:WIZ_ICON; "
        "$sc.Description = $env:WIZ_DESC; "
        "$sc.Save()"
    )
    env = os.environ.copy()
    env.update({
        "WIZ_LNK": str(lnk_file),
        "WIZ_TARGET": exe,
        "WIZ_ARGS": arg,
        "WIZ_WORKDIR": str(workdir),
        "WIZ_ICON": f"{ico_file},0",
        "WIZ_DESC": APP_COMMENT,
    })
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        creationflags=creationflags,
        check=True,
    )
    return lnk_file


def _uninstall_windows() -> list:
    removed = []
    lnk_file, ico_file = _windows_paths()
    for p in (lnk_file, ico_file):
        if p.exists():
            p.unlink()
            removed.append(p)
    if ico_file.parent.is_dir() and not any(ico_file.parent.iterdir()):
        ico_file.parent.rmdir()
    return removed


# ── macOS (~/Applications/WiZ Studio.app bundle + .icns) ──

def _macos_app_path() -> Path:
    return Path.home() / "Applications" / f"{APP_NAME}.app"


def _install_macos() -> Path:
    app_dir = _macos_app_path()
    macos_dir = app_dir / "Contents" / "MacOS"
    res_dir = app_dir / "Contents" / "Resources"
    macos_dir.mkdir(parents=True, exist_ok=True)
    res_dir.mkdir(parents=True, exist_ok=True)

    icns_file = res_dir / f"{APP_SLUG}.icns"
    icns_file.write_bytes(_png_to_icns(_generate_icon_png(256)))

    exe, arg, _ = resolve_gui_command()
    exec_cmd = f'exec "{exe}" "{arg}" "$@"' if arg else f'exec "{exe}" "$@"'
    launcher = macos_dir / "wiz-studio-launcher"
    launcher.write_text(
        "#!/bin/sh\n"
        'export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"\n'
        f"{exec_cmd}\n",
        encoding="utf-8",
    )
    launcher.chmod(0o755)

    plist_data = {
        "CFBundleName": APP_NAME,
        "CFBundleDisplayName": APP_NAME,
        "CFBundleIdentifier": APP_ID,
        "CFBundleVersion": "1.0.1",
        "CFBundleShortVersionString": "1.0.1",
        "CFBundlePackageType": "APPL",
        "CFBundleExecutable": "wiz-studio-launcher",
        "CFBundleIconFile": f"{APP_SLUG}.icns",
        "NSHighResolutionCapable": True,
        "LSUIElement": False,
    }
    with (app_dir / "Contents" / "Info.plist").open("wb") as f:
        plistlib.dump(plist_data, f)

    lsreg = "/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
    if os.path.exists(lsreg):
        subprocess.run([lsreg, "-f", str(app_dir)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)

    return app_dir


def _uninstall_macos() -> list:
    app_dir = _macos_app_path()
    if app_dir.exists():
        shutil.rmtree(app_dir)
        return [app_dir]
    return []


# ── Public API & CLI ──

def install_shortcut() -> Path:
    """Install or update the desktop launcher entry for the current OS."""
    if sys.platform == "win32":
        return _install_windows()
    if sys.platform == "darwin":
        return _install_macos()
    return _install_linux()


def uninstall_shortcut() -> list:
    """Remove the desktop launcher entry and icons for the current OS."""
    if sys.platform == "win32":
        return _uninstall_windows()
    if sys.platform == "darwin":
        return _uninstall_macos()
    return _uninstall_linux()


def ensure_desktop_integration():
    """Silently ensure the OS app-menu launcher exists and points to the active install."""
    try:
        if sys.platform == "win32":
            lnk_file, _ = _windows_paths()
            if not lnk_file.is_file():
                _install_windows()
        elif sys.platform == "darwin":
            if not _macos_app_path().is_dir():
                _install_macos()
        else:
            desktop_file, _, _ = _linux_paths()
            exe, _, _ = resolve_gui_command()
            needs_write = not desktop_file.is_file()
            if not needs_write:
                txt = desktop_file.read_text(encoding="utf-8", errors="ignore")
                if f"TryExec={exe}" not in txt:
                    needs_write = True
            if needs_write:
                _install_linux()
    except Exception:
        pass


def main():
    parser = argparse.ArgumentParser(description="Install or remove WiZ Studio from your OS application menu.")
    parser.add_argument("--uninstall", action="store_true", help="Remove the WiZ Studio shortcut/launcher")
    args = parser.parse_args()

    if args.uninstall:
        removed = uninstall_shortcut()
        if removed:
            for p in removed:
                print(f"Removed: {p}")
        else:
            print("No WiZ Studio shortcut found to remove.")
    else:
        target = install_shortcut()
        print(f"Installed WiZ Studio launcher: {target}")


if __name__ == "__main__":
    main()
