"""Настройки deluxeZ.

Формат файла не меняется: %LOCALAPPDATA%\\PCIsland\\settings.ini,
тот же, что читала C#-версия, поэтому перенос безопасен. Папка PCIsland
оставлена как есть, чтобы не потерять уже сохранённые настройки.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field


def app_folder() -> str:
    base = os.environ.get("LOCALAPPDATA")
    if not base:
        base = os.path.expanduser("~")
    return os.path.join(base, "PCIsland")


def settings_path() -> str:
    return os.path.join(app_folder(), "settings.ini")


# Сколько приложений влезает в ряд 260 px при минимальной иконке 24 px.
MAX_FAVORITES = 6

# Сколько команд терминала хранить в settings.ini.
MAX_TERM_HISTORY = 50


def normalize_time(value: str) -> str | None:
    """Привести ручное время к «HH:mm».

    Пустая строка (нет цифр) — это «системное время», возвращается "".
    Неполное или недопустимое время (25:00, 12:7, 99:99) — None.
    """
    digits = "".join(ch for ch in value if ch.isdigit())
    if not digits:
        return ""
    if len(digits) != 4:
        return None
    hours = int(digits[:2])
    minutes = int(digits[2:])
    if hours > 23 or minutes > 59:
        return None
    return f"{hours:02d}:{minutes:02d}"


@dataclass
class Settings:
    interval: int = 1000       # мс, период опроса метрик
    opacity: float = 0.96      # прозрачность окна
    accent: str = "#ffffff"    # оставлено для совместимости со старым файлом
    favorites: list[str] = field(default_factory=list)   # пути к приложениям
    custom_time: str = ""      # ручное время «HH:mm»; пусто — системное
    last_volume: int = 50      # громкость 0..100, сохранённая линейкой
    # История команд Zdelux Terminal (последняя — самая свежая).
    terminal_history: list[str] = field(default_factory=list)

    @staticmethod
    def load() -> "Settings":
        s = Settings()
        try:
            with open(settings_path(), "r", encoding="utf-8-sig") as fh:
                for raw in fh:
                    line = raw.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    key, _, value = line.partition("=")
                    key = key.strip().lower()
                    value = value.strip()
                    if key == "interval":
                        try:
                            s.interval = int(value)
                        except ValueError:
                            pass
                    elif key == "opacity":
                        try:
                            s.opacity = float(value.replace(",", "."))
                        except ValueError:
                            pass
                    elif key == "accent":
                        s.accent = value
                    elif key == "custom_time":
                        s.custom_time = normalize_time(value) or ""
                    elif key == "last_volume":
                        try:
                            s.last_volume = max(0, min(100, int(value)))
                        except ValueError:
                            pass
                    elif key == "term_history":
                        # История терминала: одна команда на строку файла.
                        if value:
                            s.terminal_history.append(value)
                    elif key == "app":
                        s.add_favorite(value, save=False)
        except (OSError, UnicodeDecodeError):
            pass

        s.interval = max(300, min(5000, s.interval))
        s.opacity = max(0.3, min(1.0, s.opacity))
        return s

    # ---- любимые приложения ----------------------------------------------

    def add_favorite(self, path: str, save: bool = True) -> bool:
        """Добавить путь. Повторы и несуществующие файлы отбрасываются."""
        path = path.strip().strip('"')
        if not path:
            return False
        path = os.path.normpath(path)
        if not os.path.exists(path):
            return False
        key = path.lower()
        if any(existing.lower() == key for existing in self.favorites):
            return False
        if len(self.favorites) >= MAX_FAVORITES:
            return False
        self.favorites.append(path)
        if save:
            self.save()
        return True

    def remove_favorite(self, index: int) -> None:
        if 0 <= index < len(self.favorites):
            del self.favorites[index]
            self.save()

    def save_terminal_history(self, history: list[str]) -> None:
        """Запомнить историю команд терминала и сразу сохранить на диск.

        Пустые строки отбрасываются, хвост обрезается до MAX_TERM_HISTORY.
        """
        trimmed = [cmd for cmd in history if cmd.strip()][-MAX_TERM_HISTORY:]
        if trimmed != self.terminal_history:
            self.terminal_history = trimmed
        self.save()

    def save(self) -> None:
        """Тихо сохраняет; при ошибке записи ничего не ломает."""
        try:
            os.makedirs(app_folder(), exist_ok=True)
            lines = [
                "# deluxeZ: настройки, читаются при запуске.",
                "# interval - период обновления, мс (300-5000)",
                "# opacity  - прозрачность окна, 0.3 .. 1.0",
                "# custom_time - ручное время HH:mm; нет строки — системное",
                "# last_volume - громкость 0..100 после последнего изменения",
                "# app      - любимое приложение, можно несколько строк",
                "",
                f"interval={self.interval}",
                f"opacity={self.opacity:g}",
                f"accent={self.accent}",
                f"last_volume={self.last_volume}",
            ]
            if self.custom_time:
                lines.append(f"custom_time={self.custom_time}")
            lines.extend(f"term_history={cmd}" for cmd in self.terminal_history)
            lines.extend(f"app={path}" for path in self.favorites)
            text = "\r\n".join(lines) + "\r\n"
            with open(settings_path(), "w", encoding="utf-8", newline="") as fh:
                fh.write(text)
        except OSError:
            pass


AUTOSTART_NAME = "deluxeZ"
AUTOSTART_LEGACY_NAME = "PC Island"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def _query_run_value(key, name: str) -> str:
    import winreg

    try:
        value, _ = winreg.QueryValueEx(key, name)
    except FileNotFoundError:
        return ""
    return str(value)


def _delete_run_value(key, name: str) -> None:
    import winreg

    try:
        winreg.DeleteValue(key, name)
    except FileNotFoundError:
        pass


def migrate_names() -> None:
    """Перенести старый ключ автозапуска «PC Island» на «deluxeZ»."""
    import winreg

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            RUN_KEY,
            0,
            winreg.KEY_READ | winreg.KEY_SET_VALUE,
        ) as key:
            legacy = _query_run_value(key, AUTOSTART_LEGACY_NAME)
            if not legacy:
                return
            if not _query_run_value(key, AUTOSTART_NAME):
                winreg.SetValueEx(
                    key, AUTOSTART_NAME, 0, winreg.REG_SZ, legacy
                )
            _delete_run_value(key, AUTOSTART_LEGACY_NAME)
    except OSError:
        pass


def is_autostart_enabled() -> bool:
    """Автозапуск: ключ в HKCU\\...\\Run (без прав администратора)."""
    import winreg

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ
        ) as key:
            return bool(
                _query_run_value(key, AUTOSTART_NAME)
                or _query_run_value(key, AUTOSTART_LEGACY_NAME)
            )
    except OSError:
        return False


def set_autostart(enabled: bool, command: str) -> bool:
    """Включает/выключает автозапуск. Возвращает фактическое состояние."""
    import winreg

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE
        ) as key:
            if enabled:
                winreg.SetValueEx(key, AUTOSTART_NAME, 0, winreg.REG_SZ, command)
                _delete_run_value(key, AUTOSTART_LEGACY_NAME)
            else:
                _delete_run_value(key, AUTOSTART_NAME)
                _delete_run_value(key, AUTOSTART_LEGACY_NAME)
    except OSError:
        pass
    return is_autostart_enabled()


def autostart_value() -> str:
    import winreg

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ
        ) as key:
            return _query_run_value(key, AUTOSTART_NAME) or _query_run_value(
                key, AUTOSTART_LEGACY_NAME
            )
    except OSError:
        return ""


def current_command() -> str:
    """Команда запуска текущего процесса: pythonw.exe "…\\main.py"."""
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    if not os.path.exists(pythonw):
        pythonw = sys.executable
    main_py = os.path.join(os.path.dirname(os.path.abspath(__file__)), "main.py")
    return f'"{pythonw}" "{main_py}"'


def autostart_points_to(command: str) -> bool:
    value = autostart_value().strip().strip('"').lower()
    target = command.strip().strip('"').lower()
    return bool(value) and value == target


# ---------------------------------------------------------------------------
#  Ярлык в меню «Пуск» — чтобы виджет можно было запускать руками,
#  как обычная программа.
# ---------------------------------------------------------------------------
def _start_menu_folder() -> str:
    return os.path.join(
        os.environ.get("APPDATA", os.path.expanduser("~")),
        "Microsoft",
        "Windows",
        "Start Menu",
        "Programs",
    )


def start_menu_link() -> str:
    return os.path.join(_start_menu_folder(), "deluxeZ.lnk")


def legacy_start_menu_link() -> str:
    return os.path.join(_start_menu_folder(), "PC Island.lnk")


def create_shortcut(link_path: str, target: str, arguments: str = "",
                    workdir: str = "", icon: str = "") -> bool:
    """Создать .lnk через WScript.Shell без сторонних библиотек."""
    import subprocess

    os.makedirs(os.path.dirname(link_path), exist_ok=True)
    target_q = target.replace("'", "''")
    link_q = link_path.replace("'", "''")
    args_q = arguments.replace("'", "''")
    work_q = (workdir or "").replace("'", "''")
    icon_q = (icon or "").replace("'", "''")

    script = (
        "$ErrorActionPreference='Stop';"
        f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{link_q}');"
        f"$s.TargetPath='{target_q}';"
        f"$s.Arguments='{args_q}';"
    )
    if work_q:
        script += f"$s.WorkingDirectory='{work_q}';"
    if icon_q:
        script += f"$s.IconLocation='{icon_q}';"
    script += "$s.Save();"

    try:
        completed = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-WindowStyle", "Hidden",
                "-Command", script,
            ],
            capture_output=True,
            timeout=20,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return completed.returncode == 0 and os.path.exists(link_path)
    except Exception:
        return False
