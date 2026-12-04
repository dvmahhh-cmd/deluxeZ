"""Глобальные горячие клавиши deluxeZ (Win32 RegisterHotKey, ctypes).

RegisterHotKey(None, ...) привязывает клавишу к потоку, поэтому хоткей
работает и когда панель свёрнута в трей: Qt продолжает крутить цикл
сообщений, а WM_HOTKEY приходит в него через native event filter.

Модуль не привязан к конкретным комбинациям: только регистрация клавиши
и приём WM_HOTKEY. Комбинации (id + VK) задаёт вызывающий код.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes

from PySide6.QtCore import QAbstractNativeEventFilter

# Win32: горячая клавиша.
WM_HOTKEY = 0x0312
VK_T = 0x54                   # клавиша T (терминал, Ctrl+Alt+T)
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_NOREPEAT = 0x4000         # иначе автоповтор при удержании дёргает действие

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


class GlobalHotkey(QAbstractNativeEventFilter):
    """Одна глобальная комбинация на весь стол.

    callback вызывается из главного потока Qt при приходе WM_HOTKEY
    с нашим id.
    """

    def __init__(
        self,
        callback,
        hotkey_id: int,
        vk: int,
        modifiers: int = MOD_CONTROL | MOD_ALT | MOD_NOREPEAT,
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
