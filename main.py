"""Точка входа deluxeZ (Python + PySide6 + pystray).

Виджет живёт в трее: закрытие окна сворачивает его, а не выключает программу.
Выход — только через меню иконки в трее.

Запуск без консоли:
    pythonw.exe main.py
"""

from __future__ import annotations

import ctypes
import os
import sys
import threading
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtCore import QEvent, QObject, Qt, Signal
from PySide6.QtWidgets import QApplication

from metrics import Sampler
from settings import migrate_names
from ui import Island

TRAY_TITLE = "deluxeZ"

APP_FOLDER = os.path.join(
    os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "PCIsland"
)
LOG_PATH = os.path.join(APP_FOLDER, "python-error.log")


def log_exception(where: str) -> None:
    """pythonw не имеет консоли — падения пишем в файл рядом с настройками."""
    try:
        os.makedirs(APP_FOLDER, exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write(f"\n[{where}]\n")
            traceback.print_exc(file=fh)
    except OSError:
        pass


# ---------------------------------------------------------------------------
#  Мост «поток трея -> поток Qt»
#
#  Колбэки pystray выполняются в отдельном потоке, а трогать виджеты Qt можно
#  только из главного. Сигнал, испущенный из чужого потока, Qt доставляет
#  в очередь — это безопасный способ позвать show()/quit().
# ---------------------------------------------------------------------------


class TrayBridge(QObject):
    show_requested = Signal()
    quit_requested = Signal()


# ---------------------------------------------------------------------------
#  Иконка трея: серая капсула на прозрачном фоне, рисуется кодом.
# ---------------------------------------------------------------------------


def tray_image(size: int = 64):
    from PIL import Image, ImageDraw

    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))

    left = max(1, round(size * 0.07))
    right = size - left
    top = max(1, round(size * 0.31))
    bottom = size - top
    radius = max(2, (bottom - top) // 2)

    # Тело капсулы: вертикальный градиент от светлого к тёмно-серому.
    body = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(body)
    height = max(1, bottom - top)
    for i in range(height + 1):
        y = top + i
        t = i / height
        value = int(round(206 - 86 * t))          # 206 -> 120
        draw.line([(left, y), (right, y)], fill=(value, value, value - 2, 255))

    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (left, top, right, bottom), radius=radius, fill=255
    )
    image = Image.composite(body, image, mask)

    # Тонкая светлая кромка — чтобы капсула читалась и на тёмной панели задач.
    edge = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    ImageDraw.Draw(edge).rounded_rectangle(
        (left, top, right, bottom),
        radius=radius,
        outline=(255, 255, 255, 70),
        width=max(1, size // 32),
    )
    return Image.alpha_composite(image, edge)


# ---------------------------------------------------------------------------
#  Трей
# ---------------------------------------------------------------------------


def build_icon(bridge: TrayBridge):
    import pystray

    def on_show(icon=None, item=None) -> None:
        bridge.show_requested.emit()

    def on_exit(icon, item) -> None:
        # Сначала гасим иконку (останавливает свой цикл сообщений),
        # и только потом просим Qt завершиться.
        icon.stop()
        bridge.quit_requested.emit()

    menu = pystray.Menu(
        # default=True: двойной (и одиночный) клик левой кнопкой = «Показать».
        pystray.MenuItem("Показать", on_show, default=True),
        pystray.MenuItem("Выход", on_exit),
    )
    return pystray.Icon("deluxez", tray_image(), TRAY_TITLE, menu)


def start_tray(icon) -> threading.Thread:
    """pystray блокирует вызывающий поток, поэтому ему нужен свой.

    Иначе цикл сообщений иконки займёт главный поток, и Qt-события
    (перерисовка капсулы, таймеры метрик) просто перестанут приходить.
    """

    def loop() -> None:
        try:
            # run() сам вызывает setup() и крутит цикл сообщений — уже в этом потоке.
            icon.run()
        except Exception:
            log_exception("tray loop")

    thread = threading.Thread(target=loop, name="pystray", daemon=True)
    thread.start()
    return thread


# ---------------------------------------------------------------------------
#  «Крестик» и Escape: не выход, а сворачивание в трей
# ---------------------------------------------------------------------------


class CloseToTray(QObject):
    """Перехватывает закрытие окна раньше, чем оно случится."""

    def __init__(self, island: Island, on_hide) -> None:
        super().__init__(island)
        self._island = island
        self._on_hide = on_hide
        island.installEventFilter(self)

    def eventFilter(self, watched, event) -> bool:
        if watched is self._island:
            if event.type() == QEvent.Type.Close:
                # Событие не пропускаем дальше — окно прячется, а не закрывается.
                self._on_hide()
                return True
            if (
                event.type() == QEvent.Type.KeyPress
                and event.key() == Qt.Key.Key_Escape
            ):
                # В ui.py Escape завершает приложение; здесь он сворачивает в трей.
                self._on_hide()
                return True
        return super().eventFilter(watched, event)


# ---------------------------------------------------------------------------
#  Запуск
# ---------------------------------------------------------------------------


def main() -> int:
    migrate_names()
    try:
        # Чёткий текст и корректные размеры в HiDPI.
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass

    app = QApplication(sys.argv)
    app.setApplicationName("deluxeZ")

    sampler = Sampler()
    island = Island(sampler)

    bridge = TrayBridge()
    bridge.show_requested.connect(island.show)
    bridge.show_requested.connect(island.raise_)

    icon = None
    try:
        icon = build_icon(bridge)
    except Exception:
        log_exception("tray init")

    if icon is not None:
        # Окно больше не единственный «якорь» программы: его можно спрятать.
        app.setQuitOnLastWindowClosed(False)
        bridge.quit_requested.connect(app.quit)

        def hide_to_tray() -> None:
            island.hide()

        close_filter = CloseToTray(island, hide_to_tray)  # noqa: F841 (держит ссылку)
        start_tray(icon)

    def shutdown() -> None:
        if icon is not None:
            try:
                icon.stop()
            except Exception:
                pass
        sampler.close()

    app.aboutToQuit.connect(shutdown)

    island.show()
    island.raise_()
    return app.exec()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        log_exception("main")
        raise
