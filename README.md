# deluxeZ

**Minimalist system monitor & launcher for Windows.**

![deluxeZ demo](demo.gif)

<sub>Prefer a still image? [Open screenshot.png](screenshot.png)</sub>

![Version](https://img.shields.io/badge/version-1.1-blue)
![Platform](https://img.shields.io/badge/platform-Windows%2010%20%7C%2011-0078D6)
![Python](https://img.shields.io/badge/python-3.12%2B-3776AB)
![License](https://img.shields.io/badge/license-MIT-green)

deluxeZ is a compact, always-on-top HUD for Windows. A slim capsule at the top of
the screen shows live system stats and expands into a wide two-column control panel
on click. Keep an eye on your PC, launch your favorite apps, jump to common folders,
and tune the system volume without leaving what you are doing.

## Features (v1.1)

- **Live system monitoring** — CPU, GPU (3D engine), RAM, and network throughput,
  refreshed every 0.5 s by default.
- **Click-expand design** — a 260×48 px capsule grows sideways into a 540×312 px
  two-column panel with a smooth animation, and collapses when the cursor leaves.
- **App launcher** — pin up to six `.exe`, `.lnk`, `.bat`, or `.cmd` favorites with
  native Windows icons. Right-click an icon to remove it.
- **Quick access** — one click to This PC, Desktop, Downloads, Documents, Pictures,
  and the built-in terminal.
- **Volume slider** — a QPainter-drawn row in the right column: drag it, click the
  track, or scroll (±5% per step) to set the system volume via pycaw; the last value
  is remembered in `settings.ini`.
- **Zdelux Terminal** — a floating PowerShell window on `Ctrl+Alt+T` (or the
  quick-access row) with command history.
- **Disk C: indicator** — free and total space with a color-coded usage bar
  (green / yellow / red) and a low-space warning.
- **Manual clock** — set any `HH:mm` from the gear icon; the time ticks forward and
  survives restarts.
- **Premium UI** — a dark glass panel drawn with QPainter, tabular digits, crisp
  icons, press animations, and adjustable opacity.
- **Tray and autostart** — lives in the system tray and can start with Windows.
- **Draggable** — place the capsule wherever it suits you.

## Tech stack

| Layer | Technology |
|---|---|
| UI | Python, PySide6 (Qt 6), QPainter |
| Metrics | psutil, Windows PDH performance counters via ctypes |
| Tray | pystray, Pillow |
| Packaging | PyInstaller (single-file Windows build) |

## Installation

### Option 1 — Prebuilt executable

1. Download `deluxeZ.exe` from the [Releases](../../releases/latest) page.
2. Run it. No installer and no administrator rights are required.
3. Windows SmartScreen may warn because the build is not code-signed —
   choose **More info → Run anyway**.

### Option 2 — From source

Requirements: Windows 10/11 and Python 3.12 or newer.

```powershell
git clone https://github.com/<your-username>/deluxeZ.git
cd deluxeZ
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python main.py
```

Use `pythonw main.py` to start without a console window.

### Build your own executable

```powershell
pip install pyinstaller pywin32
pyinstaller --noconsole --onefile --icon=icon.ico --name=deluxeZ `
  --hidden-import=PySide6.QtCore --hidden-import=PySide6.QtGui `
  --hidden-import=PySide6.QtWidgets --hidden-import=pystray `
  --hidden-import=PIL --hidden-import=win32com.shell main.py
```

The result is `dist\deluxeZ.exe`.

## Usage

| Action | Result |
|---|---|
| Click the capsule | Expand the panel |
| Move the cursor away | Collapse the panel |
| Drag the capsule | Reposition it |
| Click an app icon | Launch the app |
| Click **+** | Add a favorite |
| Right-click an icon | Remove it from favorites |
| Drag / click / scroll the volume row | Set the system volume |
| `Ctrl+Alt+T` | Toggle the Zdelux Terminal window |
| Click the gear | Set a manual time (`HH:mm`) |
| Click a menu row | Change refresh rate, opacity, or autostart |
| Tray icon | Show the panel or exit |

Settings are stored in `%LOCALAPPDATA%\PCIsland\settings.ini`. The legacy folder
name is kept so existing configurations keep working; the file holds the refresh
interval, opacity, favorite apps, the optional manual time, and the last volume.

## Roadmap

Shipped in v1.1: wide two-column panel, Zdelux Terminal, volume slider.
Planned next:

- **Notebook** — quick notes inside the panel.
- **Now Playing** — the current media track and playback controls.

## License

Released under the [MIT License](LICENSE).
