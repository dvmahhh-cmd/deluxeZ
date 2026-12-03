"""Управление микрофоном deluxeZ (v1.1).

Три независимые части:
  * MicController — системный мьют через pycaw (IAudioEndpointVolume.SetMute);
  * MicWatcher    — кто сейчас держит микрофон, по ConsentStore в реестре;
  * GlobalHotkey  — Ctrl+Alt+M через Win32 RegisterHotKey (ctypes, без pywin32).

Все вызовы — быстрые (один COM-вызов / чтение пары ключей реестра),
поэтому работают в главном потоке Qt и не блокируют интерфейс.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import winreg

from PySide6.QtCore import QAbstractNativeEventFilter

# HKCU\...\ConsentStore\microphone\NonPackaged\<путь с '#>\
# Именно сюда Windows пишет, какое приложение последним трогало микрофон.
CONSENT_KEY = (
    r"Software\Microsoft\Windows\CurrentVersion"
    r"\CapabilityAccessManager\ConsentStore\microphone"
)

# Win32: горячая клавиша.
WM_HOTKEY = 0x0312
VK_M = 0x4D
VK_T = 0x54
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_NOREPEAT = 0x4000          # иначе автоповтор при удержании дёргает тумблер

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.RegisterHotKey.argtypes = [
    ctypes.wintypes.HWND,
    ctypes.c_int,
    ctypes.wintypes.UINT,
    ctypes.wintypes.UINT,
]
_user32.RegisterHotKey.restype = ctypes.wintypes.BOOL
_user32.UnregisterHotKey.argtypes = [ctypes.wintypes.HWND, ctypes.c_int]
_user32.UnregisterHotKey.restype = ctypes.wintypes.BOOL


class MicController:
    """Системный мьют микрофона.

    pycaw может отсутствовать — тогда available == False, а get_muted()
    возвращает None: интерфейс продолжает работать, просто без мьюта.
    """

    def __init__(self) -> None:
        self._volume = None
        try:
            import comtypes  # noqa: F401 (нужен до pycaw)
        except ImportError:
            return
        try:
            comtypes.CoInitialize()
            from comtypes import CLSCTX_ALL, POINTER, cast
            from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
        except Exception:
            return

        try:
            device = AudioUtilities.GetMicrophone()
            volume = getattr(device, "EndpointVolume", None)
            if volume is None:
                # Старые сборки pycaw: устройство надо активировать вручную.
                raw = getattr(device, "_dev", device)
                interface = raw.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
                volume = cast(interface, POINTER(IAudioEndpointVolume))
            self._volume = volume
        except Exception:
            self._volume = None

    @property
    def available(self) -> bool:
        return self._volume is not None

    def get_muted(self) -> bool | None:
        """Текущее состояние из системы; None — прочитать не удалось."""
        if self._volume is None:
            return None
        try:
            return bool(self._volume.GetMute())
        except Exception:
            return None

    def set_muted(self, muted: bool) -> bool:
        """Поставить мьют. False — pycaw недоступен или вызов упал."""
        if self._volume is None:
            return False
        try:
            self._volume.SetMute(int(bool(muted)), None)
            return True
        except Exception:
            return False


class MicWatcher:
    """Ищет процесс из белого списка, который прямо сейчас держит микрофон.

    Ключи в реестре названы путём с '#' вместо '\\', например
    'C:#Program Files#Discord#Discord.exe'. LastUsedTimeStop == 0 означает,
    что запись ещё «открыта» — приложение держит микрофон.
    """

    def __init__(self, whitelist: tuple[str, ...] = ()) -> None:
        self._whitelist = {name.lower() for name in whitelist}

    def holder(self) -> str | None:
        """Имя exe (как в реестре) или None, если микрофон никто не держит."""
        path = CONSENT_KEY + r"\NonPackaged"
        try:
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, path)
        except OSError:
            return None
        try:
            count = winreg.QueryInfoKey(key)[0]
            for index in range(count):
                name = winreg.EnumKey(key, index)
                exe = name.rsplit("#", 1)[-1]
                if self._whitelist and exe.lower() not in self._whitelist:
                    continue
                try:
                    with winreg.OpenKey(key, name) as item:
                        stop = winreg.QueryValueEx(item, "LastUsedTimeStop")[0]
                except OSError:
                    continue
                if stop == 0:
                    return exe
        except OSError:
            return None
        finally:
            winreg.CloseKey(key)
        return None


class GlobalHotkey(QAbstractNativeEventFilter):
    """Глобальный хоткей Ctrl+Alt+M на весь стол.

    RegisterHotKey(None, ...) привязывает клавишу к потоку, поэтому
    работает и когда панель свёрнута в трей: Qt продолжает крутить
    цикл сообщений, а WM_HOTKEY приходит в него.
    """

    def __init__(
        self,
        callback,
        hotkey_id: int = 0xB001,
        modifiers: int = MOD_CONTROL | MOD_ALT | MOD_NOREPEAT,
        vk: int = VK_M,
    ) -> None:
        super().__init__()
        self._callback = callback
        self._id = hotkey_id
        self._modifiers = modifiers
        self._vk = vk
        self._registered = False
        try:
            self._registered = bool(
                _user32.RegisterHotKey(None, self._id, self._modifiers, self._vk)
            )
        except Exception:
            self._registered = False

    @property
    def registered(self) -> bool:
        return self._registered

    def nativeEventFilter(self, event_type, message) -> bool:
        try:
            kind = bytes(event_type)
            if kind in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
                msg = ctypes.wintypes.MSG.from_address(int(message))
                if msg.message == WM_HOTKEY and int(msg.wParam) == self._id:
                    self._callback()
                    return True
        except Exception:
            pass
        return False

    def close(self) -> None:
        if self._registered:
            try:
                _user32.UnregisterHotKey(None, self._id)
            except Exception:
                pass
            self._registered = False