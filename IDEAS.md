# DeluxeZ Ideas & Roadmap

## v1.0 (Released ✅)
- Live system monitoring (CPU, GPU, RAM, Network)
- Hover-expand design (capsule → panel)
- App launcher with native icons
- Quick access to folders + Task Manager
- Disk C: indicator with color-coded bar
- Manual clock setting
- Premium dark UI with press animations
- Tray integration and autostart
- Draggable capsule

## v1.1 (In Progress 🚧)
### 1. Smart Screenshot Mode
- **Pain:** Panel overlaps screen in screenshots for README/demos.
- **Feature:** Hotkey Ctrl+Alt+S + checkbox "Hide panel on screenshot".
- **Tech:** subprocess(ms-screenclip:), QTimer fade logic.

### 2. Zdelux Terminal (Custom PowerShell Wrapper)
- **Pain:** Ugly system terminal breaks immersion; need powerful CLI without alt-tabbing.
- **Feature:** Embedded terminal widget using PowerShell backend, branded as "Zdelux Terminal".
- **UI:** Dark graphite bg, monospace font, purple prompt (❯), no system chrome.
- **Tech:** QPlainTextEdit + subprocess.Popen(powershell) + custom styling.

## Отменено / Не подошло ❌
### Contextual Mic Control / Call HUD
- **Pain:** Hating to alt-tab out of games to mute mic during calls.
- **Feature:** Global hotkey Ctrl+Alt+M + contextual UI section (appears ONLY when mic is active).
- **Tech:** pycaw, win32api, Registry ConsentStore polling.
- **Почему отменено:** UI создавал визуальный шум, нарушал минимализм интерфейса.

## Future / Inbox 💡
- Now Playing (current track display)
- Notebook mode (battery, temps, brightness for laptops)
- Customizable hotkeys in settings.ini
- Macro support for app launcher
