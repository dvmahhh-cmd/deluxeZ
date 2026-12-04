"""Слой отображения deluxeZ.

Свёрнуто — горизонтальная капсула 260x48, развёрнуто — панель 260x220.
Всё рисуется QPainter-ом вручную, поэтому окно полупрозрачное (per-pixel alpha),
со скруглением и градиентом; системная рамка отсутствует.

Логика метрик живёт в metrics.py, настройки — в settings.py, стиль — в theme.py.
"""

from __future__ import annotations

import math
import os
import shutil
import time

from PySide6.QtCore import (
    Property,
    QDateTime,
    QEasingCurve,
    QEvent,
    QFileInfo,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
)
from PySide6.QtGui import (
    QCursor,
    QColor,
    QFont,
    QFontDatabase,
    QFontMetrics,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFileIconProvider,
    QLineEdit,
    QMenu,
    QToolTip,
    QWidget,
)

import theme as T
from microphone import GlobalHotkey, MicController, MicWatcher, VK_T
from metrics import Sampler
from settings import (
    MAX_FAVORITES,
    Settings,
    is_autostart_enabled,
    normalize_time,
    set_autostart,
)
from zdelux_terminal import (
    TERMINAL_TARGET,
    ZdeluxTerminalWindow,
    paint_terminal_glyph,
)


FONT_FAMILY = "Segoe UI"

# Быстрые пути: название для строки и то, что отдаём в os.startfile.
# «Этот компьютер» открывается через shell-пространство имён Проводника.
QUICK_ITEMS: tuple[tuple[str, str], ...] = (
    ("Этот компьютер", "shell:::{20D04FE0-3AEA-1069-A2D8-08002B30309D}"),
    ("Рабочий стол", os.path.expanduser("~\\Desktop")),
    ("Загрузки", os.path.expanduser("~\\Downloads")),
    ("Документы", os.path.expanduser("~\\Documents")),
    # Системная утилита: путь собираем от SystemRoot, иконку берём из exe.
    ("Диспетчер задач", os.path.join(
        os.environ.get("SystemRoot", r"C:\Windows"), "System32", "Taskmgr.exe",
    )),
    # Не путь, а команда показать окно Zdelux Terminal (Ctrl+Alt+T).
    ("Терминал", TERMINAL_TARGET),
)


def init_font_family() -> str:
    """Inter/Manrope, если установлены, иначе Segoe UI."""
    global FONT_FAMILY
    families = set(QFontDatabase.families())
    for name in T.FONT_FAMILIES:
        if name in families:
            FONT_FAMILY = name
            break
    else:
        FONT_FAMILY = "Segoe UI"
    return FONT_FAMILY


def color(hex_value: str, alpha: float = 1.0) -> QColor:
    c = QColor(hex_value)
    c.setAlphaF(max(0.0, min(1.0, alpha)))
    return c


def font(size: float, bold: bool = False, tracking: float = 0.0) -> QFont:
    f = QFont(FONT_FAMILY)
    f.setPointSizeF(size)
    f.setWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Normal)
    # Вертикальный хинтинг выравнивает штрихи по пикселям: мелкий текст
    # остаётся резким, но без «лесенки» полного хинтинга.
    f.setHintingPreference(QFont.HintingPreference.PreferVerticalHinting)
    # Табличные цифры: «1» и «8» одной ширины, число не дёргается.
    # Именно QFont.Tag: со строкой PySide6 бросает исключение на каждом кадре.
    if T.USE_TABULAR_NUMBERS:
        f.setFeature(QFont.Tag("tnum"), 1)
    if tracking:
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, tracking)
    return f


def fmt_int(value: float) -> str:
    return f"{int(round(value))}%"


def fmt_speed(value: float) -> str:
    if value < 1024:
        text = f"{int(value)} Б/с"
    elif value < 1024 ** 2:
        kb = value / 1024
        text = f"{kb:.0f} КБ/с" if kb >= 100 else f"{kb:.1f} КБ/с"
    else:
        mb = value / 1024 ** 2
        text = f"{mb:.0f} МБ/с" if mb >= 100 else f"{mb:.1f} МБ/с"
    return text.replace(".", ",")


def app_display_name(path: str) -> str:
    """Имя приложения: FileDescription из ресурса exe, иначе имя файла.

    «chrome.exe» -> «Google Chrome», «Steam.EXE» -> «Steam».
    """
    stem = os.path.splitext(os.path.basename(path))[0]
    try:
        import ctypes
        import struct

        version = ctypes.WinDLL("version")
        version.GetFileVersionInfoSizeW.restype = ctypes.c_uint32
        version.GetFileVersionInfoSizeW.argtypes = [
            ctypes.c_wchar_p,
            ctypes.POINTER(ctypes.c_ulong),
        ]
        size = version.GetFileVersionInfoSizeW(path, None)
        if not size:
            return stem

        buffer = ctypes.create_string_buffer(size)
        if not version.GetFileVersionInfoW(path, 0, size, buffer):
            return stem

        value = ctypes.c_void_p()
        length = ctypes.c_uint()
        if not version.VerQueryValueW(
            buffer,
            "\\VarFileInfo\\Translation",
            ctypes.byref(value),
            ctypes.byref(length),
        ) or not value.value or length.value < 4:
            return stem

        language, codepage = struct.unpack("<HH", ctypes.string_at(value.value, 4))
        key = f"\\StringFileInfo\\{language:04x}{codepage:04x}\\FileDescription"
        if not version.VerQueryValueW(
            buffer, key, ctypes.byref(value), ctypes.byref(length)
        ) or not value.value:
            return stem

        text = ctypes.wstring_at(value.value, length.value).strip("\x00 \t\r\n")
        return text or stem
    except Exception:
        return stem


class _IconCache:
    """Иконки приложений из оболочки Windows с кэшем по пути."""

    # Оболочка отдаёт готовые размеры 16/32/48/256. Берём максимальный и
    # уменьшаем сами — иначе 32px значок растягивается в «мыло».
    SHELL_SIZE = 256

    def __init__(self) -> None:
        self._provider = QFileIconProvider()
        self._cache: dict[tuple[str, str], QPixmap] = {}

    def _shell_icon(self, key: tuple[str, str], icon) -> QPixmap:
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        pixmap = icon.pixmap(QSize(self.SHELL_SIZE, self.SHELL_SIZE))
        if pixmap.isNull():
            pixmap = QPixmap(self.SHELL_SIZE, self.SHELL_SIZE)
            pixmap.fill(Qt.GlobalColor.transparent)
        self._cache[key] = pixmap
        return pixmap

    def pixmap(self, path: str, box: int, dpr: float) -> QPixmap:
        info = QFileInfo(path)
        icon_path = path
        # Оболочка для .lnk отдаёт иконку самого ярлыка (синий квадрат со
        # стрелкой), а не программы. Раскрываем ярлык и берём иконку цели.
        if info.isSymLink():
            target = info.symLinkTarget()
            if target and QFileInfo(target).exists():
                icon_path = target

        icon = self._provider.icon(QFileInfo(icon_path))
        return self._shell_icon((path.lower(), "app"), icon)

    def folder(self, box: int, dpr: float) -> QPixmap:
        """Системная иконка папки (одна на все быстрые пути)."""
        icon = self._provider.icon(QFileIconProvider.IconType.Folder)
        return self._shell_icon(("::folder", "folder"), icon)


class _TimeLineEdit(QLineEdit):
    """Поле «HH:mm»: Qt не рисует placeholder, когда задана маска, — рисуем сами."""

    PLACEHOLDER = "HH:mm"

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if any(ch.isdigit() for ch in self.text()):
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        painter.setFont(self.font())
        painter.setPen(QPen(color(T.TEXT_SECONDARY, 0.70)))
        painter.drawText(
            self.rect(),
            int(Qt.AlignmentFlag.AlignCenter),
            self.PLACEHOLDER,
        )
        painter.end()


class Island(QWidget):
    # Геометрия развёрнутой панели (внутренние координаты, px).
    # Панель широкая, в две колонки:
    #   левая  — метрики, приложения, диск C:, микрофон;
    #   правая — «Быстрый доступ» и меню настроек.
    MIC_ROW_TOP = 258           # постоянная строка микрофона (левая колонка)
    MENU_DIVIDER_TOP = 210      # разделитель над меню (правая колонка)
    MENU_TOP = 215              # меню настроек (правая колонка)
    MENU_ROW_H = 18
    METRICS_TOP = 38
    METRIC_ROW_H = 24
    APPS_TOP = 144              # верх ряда любимых приложений
    APPS_DIVIDER_TOP = 138      # разделитель под метриками
    TOOLTIP_TOP = 182           # строка тултипа под иконками
    DISK_DIVIDER_TOP = 204      # разделитель над блоком диска
    QUICK_CAPTION_TOP = 38      # заголовок «Быстрый доступ» (правая колонка)
    QUICK_TOP = 56              # первая строка быстрых путей
    QUICK_ROW_H = 24
    DISK_TOP = 214              # полоса заполненности диска
    DISK_TEXT_TOP = 224         # подпись «… ГБ свободно / … ГБ»

    def __init__(self, sampler: Sampler) -> None:
        super().__init__(None)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setMouseTracking(True)
        self.setWindowTitle("deluxeZ")

        init_font_family()

        self.settings = Settings.load()
        ensure_start_menu_shortcut()
        self.sampler = sampler
        self.metrics = sampler.sample()

        # --- состояние окна ---
        self.expanded = False
        self.progress = 0.0            # 0 = свёрнуто, 1 = развёрнуто
        self.hover_row = -1
        self.hover_app = -1            # индекс любимого приложения под курсором
        self.hover_plus = False        # курсор на кнопке «＋»
        self.hover_quick = -1          # строка «Быстрого доступа» под курсором
        self.hover_disk = False        # курсор на индикаторе диска
        self.hover_gear = False        # курсор на шестерёнке ручного времени
        self.hover_mic_toggle = False  # курсор на тумблере микрофона
        self._cursor_pointer = False
        self._dragging = False
        self._drag_offset = QPoint()
        self._press_pos = QPoint()
        self._left_at: float | None = None
        self._pos_saved = QPoint()
        self._modal_open = False       # открыт диалог выбора файла
        self._menu_open = False        # открыто контекстное меню
        self._icons = _IconCache()
        self._term_icons: dict[tuple[int, float], QPixmap] = {}  # глиф терминала
        self._names: dict[str, str] = {}

        # --- диск C: ---
        self.disk_total = 0
        self.disk_free = 0
        self.disk_percent = 0.0

        # --- часы в свёрнутой капсуле ---
        self.clock_text = QDateTime.currentDateTime().toString("HH:mm")
        self._custom_base: int | None = None    # ручное время в минутах от 00:00
        self._custom_anchor = 0.0               # time.monotonic() в момент установки
        self._editing = False
        self._committing = False
        self._ignore_finish = False
        self.time_edit: QLineEdit | None = None

        # --- сглаженные значения полос ---
        self.value = {"cpu": 0.0, "gpu": 0.0, "ram": 0.0, "net": 0.0}
        self.target = dict(self.value)

        # --- автозапуск ---
        self.autostart = is_autostart_enabled()

        # --- микрофон (v1.1) ---
        self.mic = MicController()
        self.mic_watcher = MicWatcher(T.MIC_WHITELIST)
        self.mic_holder: str | None = None    # exe, который держит микрофон
        self._mic_toggle = 0.0                # позиция шарика: 0 = выкл, 1 = вкл

        # Реальное состояние системы главнее сохранённого в settings.ini.
        saved_muted = bool(self.settings.mic_muted)
        system_muted = self.mic.get_muted()
        if system_muted is not None:
            self.settings.mic_muted = system_muted
            if system_muted != saved_muted:
                self.settings.save()
        self.mic_muted = bool(self.settings.mic_muted)
        self._mic_toggle = 0.0 if self.mic_muted else 1.0

        self._toggle_anim = QPropertyAnimation(self, b"micToggle", self)
        self._toggle_anim.setDuration(T.MIC_TOGGLE_MS)
        self._toggle_anim.setEasingCurve(QEasingCurve.Type.OutBack)

        # --- таймеры ---
        self.sample_timer = QTimer(self)
        self.sample_timer.setInterval(self.settings.interval)
        self.sample_timer.timeout.connect(self._sample)
        self.sample_timer.start()

        self.pointer_timer = QTimer(self)
        self.pointer_timer.setInterval(40)
        self.pointer_timer.timeout.connect(self._poll_pointer)
        self.pointer_timer.start()

        # Заполненность диска меняется медленно — хватает раза в 5 секунд.
        self.disk_timer = QTimer(self)
        self.disk_timer.setInterval(5000)
        self.disk_timer.timeout.connect(self._sample_disk)
        self.disk_timer.start()
        self._sample_disk()

        # Часы: раз в минуту. Системные — с ближайшего начала минуты,
        # ручные — ровно через 60 с после установки.
        self.clock_timer = QTimer(self)
        self.clock_timer.setInterval(60000)
        self.clock_timer.timeout.connect(self._update_clock)
        self._apply_custom_time(self.settings.custom_time, save=False)

        # Микрофон: отдельный опрос ConsentStore раз в секунду + хоткей.
        self.mic_timer = QTimer(self)
        self.mic_timer.setInterval(T.MIC_POLL_MS)
        self.mic_timer.timeout.connect(self._poll_microphone)
        self.mic_timer.start()
        self._poll_microphone()

        self.hotkey = GlobalHotkey(self._toggle_mute_hotkey)
        # Ctrl+Alt+T — показать/скрыть окно терминала. Отдельный id и VK,
        # фильтр тот же: оба хоткея приходят WM_HOTKEY в цикл Qt.
        self.term_hotkey = GlobalHotkey(
            self._toggle_terminal_hotkey, hotkey_id=0xB002, vk=VK_T
        )
        self._terminal: ZdeluxTerminalWindow | None = None
        app = QApplication.instance()
        if app is not None:
            app.installNativeEventFilter(self.hotkey)
            app.installNativeEventFilter(self.term_hotkey)
            app.aboutToQuit.connect(self._release_microphone)

        self.anim = QVariantAnimation(self)
        self.anim.setDuration(T.FADE_MS)
        self.anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.anim.valueChanged.connect(self._on_anim)

        # --- анимация нажатия: 0 = отпущено, 1 = вдавлено ---
        self._press_element: tuple[str, int] | None = None
        self._press_value = 0.0
        self._press_anim = QPropertyAnimation(self, b"pressValue", self)
        self._press_anim.finished.connect(self._on_press_finished)

        self.setGeometry(self._initial_geometry(expanded=False))
        self.setWindowOpacity(self.settings.opacity)

    # ------------------------------------------------------------------
    #  Свойство для QPropertyAnimation (Qt не умеет анимировать поля Python)
    # ------------------------------------------------------------------

    def _get_press_value(self) -> float:
        return self._press_value

    def _set_press_value(self, value: float) -> None:
        self._press_value = float(value)
        self.update()

    pressValue = Property(float, _get_press_value, _set_press_value)

    # ------------------------------------------------------------------
    #  Свойство анимации тумблера микрофона
    # ------------------------------------------------------------------

    def _get_mic_toggle(self) -> float:
        return self._mic_toggle

    def _set_mic_toggle(self, value: float) -> None:
        self._mic_toggle = float(value)
        self.update()

    micToggle = Property(float, _get_mic_toggle, _set_mic_toggle)

    # ------------------------------------------------------------------
    #  Геометрия и позиционирование
    # ------------------------------------------------------------------

    def _initial_geometry(self, expanded: bool):
        from PySide6.QtCore import QRect

        screen = QApplication.primaryScreen().availableGeometry()
        width = T.EXPANDED_WIDTH if expanded else T.COLLAPSED_WIDTH
        height = T.EXPANDED_HEIGHT if expanded else T.COLLAPSED_HEIGHT
        x = screen.left() + (screen.width() - width) // 2
        y = screen.top() + 1
        # Горизонтальный центр капсулы — якорь: панель растёт в ширину
        # симметрично от него, поэтому окно при раскрытии не «съезжает».
        self._center_x = float(x + width / 2.0)
        return QRect(x, y, width, height)

    def _apply_geometry(self) -> None:
        """Пересчитать размер окна: панель растёт В ШИРИНУ и в высоту
        одновременно, горизонтальный центр остаётся на месте."""
        if not hasattr(self, "progress"):
            return
        p = self.progress
        width = T.COLLAPSED_WIDTH + (T.EXPANDED_WIDTH - T.COLLAPSED_WIDTH) * p
        height = T.COLLAPSED_HEIGHT + (T.EXPANDED_HEIGHT - T.COLLAPSED_HEIGHT) * p
        x = int(round(self._center_x - width / 2.0))
        self.setGeometry(x, self.geometry().y(), int(round(width)), int(round(height)))

    def _on_anim(self, value) -> None:
        self.progress = float(value)
        self._apply_geometry()
        self.update()

    # ------------------------------------------------------------------
    #  Две колонки развёрнутой панели
    # ------------------------------------------------------------------

    def _columns(self) -> tuple[float, float, float]:
        """(x левой колонки, x правой колонки, ширина колонки) для текущей ширины окна."""
        left = float(T.PANEL_MARGIN_X)
        inner = float(self.width()) - left * 2.0
        col_w = (inner - float(T.COLUMN_GAP)) / 2.0
        return left, left + col_w + float(T.COLUMN_GAP), col_w

    def _left_column(self) -> tuple[float, float]:
        """(x, ширина) левой колонки: метрики, приложения, диск, микрофон."""
        left, _, col_w = self._columns()
        return left, col_w

    def _right_column(self) -> tuple[float, float]:
        """(x, ширина) правой колонки: «Быстрый доступ» и меню настроек."""
        _, right, col_w = self._columns()
        return right, col_w

    # ------------------------------------------------------------------
    #  Любимые приложения
    # ------------------------------------------------------------------

    @property
    def favorites(self) -> list[str]:
        return self.settings.favorites

    def _app_rects(self) -> list[QRectF]:
        """Квадраты ряда: приложения + кнопка «＋» в конце.

        Пока приложений мало, иконка ровно 36 px. Если их много — ряд
        аккуратно сжимается до 24 px, чтобы всё влезло без прокрутки.
        Ряд живёт в левой колонке широкой панели.
        """
        left, inner = self._left_column()
        count = len(self.favorites) + 1          # последний — «＋»
        gap = float(T.APP_GAP)

        size = float(T.APP_ICON_SIZE)
        if count > 1:
            fit = (inner - gap * (count - 1)) / count
            size = max(float(T.APP_ICON_MIN), min(size, fit))
        size = float(int(size))

        total = size * count + gap * (count - 1)
        x = left + max(0.0, (inner - total) / 2.0)
        top = float(self.APPS_TOP)
        return [
            QRectF(x + index * (size + gap), top, size, size)
            for index in range(count)
        ]

    def _app_at(self, point: QPointF) -> tuple[int, bool]:
        """(индекс приложения, курсор на «＋»)."""
        rects = self._app_rects()
        for index, rect in enumerate(rects[:-1]):
            if rect.contains(point):
                return index, False
        if rects and rects[-1].contains(point):
            return -1, True
        return -1, False

    def _app_name(self, path: str) -> str:
        name = self._names.get(path)
        if name is None:
            name = app_display_name(path)
            self._names[path] = name
        return name

    def _launch_app(self, index: int) -> None:
        if not (0 <= index < len(self.favorites)):
            return
        try:
            os.startfile(self.favorites[index])   # ShellExecute: exe, lnk, bat
        except OSError:
            pass

    def _add_app(self) -> None:
        if len(self.favorites) >= MAX_FAVORITES:
            return

        # Пока открыт диалог, панель не должна сворачиваться под курсором.
        self._modal_open = True
        self._left_at = None
        try:
            path, _ = QFileDialog.getOpenFileName(
                None,
                "Добавить приложение",
                os.path.expanduser("~"),
                "Программы (*.exe *.lnk *.bat *.cmd);;Все файлы (*.*)",
            )
        finally:
            self._modal_open = False
            self._left_at = None
            self._animate_to(1.0)

        if path and self.settings.add_favorite(path):
            self.update()

    def _remove_app(self, index: int) -> None:
        self.settings.remove_favorite(index)
        self.hover_app = -1
        self.hover_plus = False
        self.update()

    # ------------------------------------------------------------------
    #  Быстрый доступ
    # ------------------------------------------------------------------

    def _quick_rects(self) -> list[QRectF]:
        """Строки списка быстрых путей (для наведения и кликов).

        Список живёт в правой колонке широкой панели."""
        left, inner = self._right_column()
        return [
            QRectF(left - 6.0, self.QUICK_TOP + i * self.QUICK_ROW_H,
                   inner + 12.0, self.QUICK_ROW_H)
            for i in range(len(QUICK_ITEMS))
        ]

    def _quick_at(self, point: QPointF) -> int:
        for index, rect in enumerate(self._quick_rects()):
            if rect.contains(point):
                return index
        return -1

    def _open_quick(self, index: int) -> None:
        if not (0 <= index < len(QUICK_ITEMS)):
            return
        target = QUICK_ITEMS[index][1]
        if target == TERMINAL_TARGET:
            # Строка «Терминал» открывает плавающее окно, а не путь.
            self._toggle_terminal()
            return
        try:
            os.startfile(target)
        except OSError:
            pass

    def _disk_rect(self) -> QRectF:
        """Полоса заполненности диска C: — в левой колонке."""
        left, inner = self._left_column()
        return QRectF(
            left,
            float(self.DISK_TOP),
            inner,
            float(T.DISK_BAR_HEIGHT),
        )

    def _disk_at(self, point: QPointF) -> bool:
        """Наведение на полосу или подпись диска (для предупреждения)."""
        block = QRectF(
            self._disk_rect().left(),
            self.DISK_TOP - 2,
            self._disk_rect().width(),
            self.DISK_TEXT_TOP + 14 - (self.DISK_TOP - 2),
        )
        return block.contains(point)

    def _disk_label(self) -> str:
        free = self.disk_free / 1024.0 ** 3
        total = self.disk_total / 1024.0 ** 3
        return f"{free:.0f} ГБ свободно из {total:.0f} ГБ"

    def _disk_color(self) -> str:
        if self.disk_percent > 90.0:
            return T.DISK_RED
        if self.disk_percent >= 70.0:
            return T.DISK_YELLOW
        return T.DISK_GREEN

    # ------------------------------------------------------------------
    #  Микрофон (v1.1)
    # ------------------------------------------------------------------

    def _mic_row_rect(self) -> QRectF:
        """Постоянная строка «Микрофон [тумблер]» — низ левой колонки."""
        left, inner = self._left_column()
        top = float(self.MIC_ROW_TOP)
        return QRectF(left, top, inner, T.MIC_ROW_H)

    def _mic_toggle_rect(self) -> QRectF:
        row = self._mic_row_rect()
        x = row.right() - T.MIC_TOGGLE_W
        y = row.center().y() - T.MIC_TOGGLE_H / 2.0
        return QRectF(x, y, T.MIC_TOGGLE_W, T.MIC_TOGGLE_H)

    def _mic_toggle_at(self, point: QPointF) -> bool:
        if self.progress < 0.9:
            return False
        return self._mic_toggle_rect().adjusted(-4, -4, 4, 4).contains(point)

    def _poll_microphone(self) -> None:
        """Раз в секунду: какой процесс держит микрофон — для подписи."""
        try:
            holder = self.mic_watcher.holder()
        except Exception:
            holder = None
        if holder == self.mic_holder:
            return
        self.mic_holder = holder
        if not holder:
            self.hover_mic_toggle = False
        self.update()

    def _animate_mic_toggle(self, target: float) -> None:
        anim = self._toggle_anim
        anim.stop()
        anim.setStartValue(float(self._mic_toggle))
        anim.setEndValue(float(target))
        anim.start()

    def _set_muted(self, muted: bool) -> None:
        """Единая точка смены мьюта: тумблер, хоткей и settings.ini."""
        muted = bool(muted)
        if muted == self.mic_muted:
            return
        if not self.mic.set_muted(muted):
            # Система не приняла (нет pycaw / устройство занято) — UI не врёт.
            return
        self.mic_muted = muted
        self._animate_mic_toggle(0.0 if muted else 1.0)
        self.settings.mic_muted = muted
        self.settings.save()
        self.update()

    def _toggle_mute_hotkey(self) -> None:
        self._set_muted(not self.mic_muted)

    def _toggle_terminal(self) -> None:
        """Окно терминала создаётся при первом открытии и дальше переиспользуется."""
        if self._terminal is None:
            self._terminal = ZdeluxTerminalWindow(self.settings)
        self._terminal.toggle()

    def _toggle_terminal_hotkey(self) -> None:
        self._toggle_terminal()

    def _release_microphone(self) -> None:
        self.hotkey.close()
        self.term_hotkey.close()
        if self._terminal is not None:
            self._terminal.shutdown()

    def _draw_mic_glyph(
        self,
        painter: QPainter,
        rect: QRectF,
        muted: bool,
        tint: str = T.TEXT_PRIMARY,
    ) -> None:
        """Иконка микрофона: капсула + дуга + ножка, без PNG."""
        side = min(rect.width(), rect.height())
        if side < 4.0:
            return
        x = rect.center().x() - side / 2.0
        y = rect.top() + (rect.height() - side) / 2.0

        painter.save()
        pen = QPen(color(tint))
        pen.setWidthF(1.5)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        cx = x + side / 2.0
        # Капсула.
        cap_w = side * 0.34
        cap_h = side * 0.50
        cap = QRectF(cx - cap_w / 2.0, y + side * 0.06, cap_w, cap_h)
        painter.drawRoundedRect(cap, cap_w / 2.0, cap_w / 2.0)

        # Дуга-подкова снизу.
        radius = side * 0.33
        arc_center = QPointF(cx, y + side * 0.42)
        painter.drawArc(
            QRectF(
                arc_center.x() - radius,
                arc_center.y() - radius,
                radius * 2.0,
                radius * 2.0,
            ),
            0,
            -180 * 16,
        )

        # Ножка.
        painter.drawLine(
            QPointF(cx, arc_center.y() + radius),
            QPointF(cx, y + side * 0.92),
        )

        # Перечёркивание для мьюта.
        if muted:
            painter.drawLine(
                QPointF(x + side * 0.12, y + side * 0.88),
                QPointF(x + side * 0.88, y + side * 0.12),
            )
        painter.restore()

    def _draw_mic_toggle(self, painter: QPainter) -> None:
        rect = self._mic_toggle_rect()
        radius = rect.height() / 2.0

        pill = QPainterPath()
        pill.addRoundedRect(rect, radius, radius)
        track = QColor(T.MIC_TOGGLE_TRACK)
        if self.hover_mic_toggle:
            track = track.lighter(118)
        painter.fillPath(pill, track)

        knob = float(T.MIC_TOGGLE_KNOB)
        travel = rect.width() - knob - T.MIC_TOGGLE_PAD * 2.0
        pos = rect.left() + T.MIC_TOGGLE_PAD + travel * self._mic_toggle
        top = rect.top() + (rect.height() - knob) / 2.0

        off = QColor(T.MIC_KNOB_OFF)
        on = QColor(T.MIC_KNOB_ON)
        t = max(0.0, min(1.0, self._mic_toggle))
        knob_color = QColor(
            int(off.red() + (on.red() - off.red()) * t),
            int(off.green() + (on.green() - off.green()) * t),
            int(off.blue() + (on.blue() - off.blue()) * t),
        )

        painter.save()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(knob_color)
        painter.drawEllipse(QRectF(pos, top, knob, knob))
        painter.restore()

    def _draw_microphone(self, painter: QPainter) -> None:
        row = self._mic_row_rect()
        toggle = self._mic_toggle_rect()

        painter.save()

        # Иконка.
        icon_side = float(T.MIC_ICON_SIZE)
        icon_rect = QRectF(
            row.left(),
            row.center().y() - icon_side / 2.0,
            icon_side,
            icon_side,
        )
        self._draw_mic_glyph(painter, icon_rect, self.mic_muted)

        # Подпись «Микрофон · процесс».
        text_left = icon_rect.right() + 7.0
        dot_space = T.MIC_DOT_SIZE + 10.0 if not self.mic_muted else 4.0
        text_right = toggle.left() - dot_space
        text = (
            f"Микрофон · {self.mic_holder}"
            if self.mic_holder
            else "Микрофон"
        )
        text_font = font(T.FONT_SIZE_BODY, tracking=T.FONT_TRACKING_BODY)
        metrics = QFontMetrics(text_font)
        text = metrics.elidedText(
            text, Qt.TextElideMode.ElideRight, int(max(12.0, text_right - text_left))
        )
        painter.setFont(text_font)
        painter.setPen(QPen(color(T.TEXT_SECONDARY)))
        painter.drawText(
            QRectF(text_left, row.top(), text_right - text_left, row.height()),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            text,
        )

        # Красная точка: только когда микрофон НЕ замьючен.
        if not self.mic_muted:
            dot_size = float(T.MIC_DOT_SIZE)
            dot = QRectF(
                toggle.left() - dot_size - 6.0,
                row.center().y() - dot_size / 2.0,
                dot_size,
                dot_size,
            )
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color(T.MIC_DOT_COLOR))
            painter.drawEllipse(dot)

        self._draw_mic_toggle(painter)
        painter.restore()

    # ------------------------------------------------------------------
    #  Метрики
    # ------------------------------------------------------------------

    def _sample(self) -> None:
        self.metrics = self.sampler.sample()
        m = self.metrics
        self.target = {
            "cpu": _clamp(m.cpu),
            "gpu": _clamp(m.gpu),
            "ram": _clamp(m.ram),
            "net": _clamp(min(100.0, m.net / 1024.0 ** 2)),
        }

    def _tick(self) -> None:
        # Плавная интерполяция значений ~200 мс.
        step = 1.0 - 0.70 ** (40.0 / 16.0)
        for key in self.value:
            cur = self.value[key]
            tgt = self.target[key]
            self.value[key] = tgt if abs(tgt - cur) < 0.1 else cur + (tgt - cur) * step

    def _sample_disk(self) -> None:
        try:
            usage = shutil.disk_usage("C:\\")
        except OSError:
            return
        if usage.total <= 0:
            return
        self.disk_total = usage.total
        self.disk_free = usage.free
        self.disk_percent = usage.used / usage.total * 100.0

    @staticmethod
    def _ms_to_next_minute() -> int:
        """Сколько миллисекунд до начала следующей минуты (+20 мс запаса)."""
        now = QDateTime.currentDateTime()
        return 60000 - (now.time().msecsSinceStartOfDay() % 60000) + 20

    def _clock_minutes(self) -> int:
        """Минуты от 00:00: системные или ручные, идущие вперёд."""
        if self._custom_base is not None:
            elapsed = int(max(0.0, time.monotonic() - self._custom_anchor) // 60)
            return (self._custom_base + elapsed) % (24 * 60)
        now = QDateTime.currentDateTime().time()
        return now.hour() * 60 + now.minute()

    def _clock_text_now(self) -> str:
        total = self._clock_minutes()
        return f"{total // 60:02d}:{total % 60:02d}"

    def _refresh_clock(self) -> None:
        self.clock_text = self._clock_text_now()
        self.update()

    def _next_clock_delay(self) -> int:
        """Миллисекунды до следующей минуты (системной или ручной)."""
        if self._custom_base is None:
            return self._ms_to_next_minute()
        elapsed_ms = (time.monotonic() - self._custom_anchor) * 1000.0
        remainder = elapsed_ms % 60000.0
        return max(20, int(60000.0 - remainder) + 20)

    def _restart_clock_timer(self) -> None:
        self.clock_timer.start(self._next_clock_delay())

    def _apply_custom_time(self, value: str, save: bool) -> None:
        """Сохранить и применить ручное время; "" — вернуть системное."""
        normalized = normalize_time(value) or ""
        self.settings.custom_time = normalized
        if normalized:
            hours, minutes = normalized.split(":")
            self._custom_base = int(hours) * 60 + int(minutes)
            self._custom_anchor = time.monotonic()
        else:
            self._custom_base = None
            self._custom_anchor = 0.0
        if save:
            self.settings.save()
        self._refresh_clock()
        if hasattr(self, "clock_timer"):
            self._restart_clock_timer()

    def _update_clock(self) -> None:
        self._refresh_clock()
        # Тик мог прийти на несколько мс раньше границы минуты — тогда
        # досыпаем остаток, а не ждём ещё целую минуту со старым временем.
        self.clock_timer.start(self._next_clock_delay())

    # ------------------------------------------------------------------
    #  Ручное время: шестерёнка и inline-поле
    # ------------------------------------------------------------------

    def _gear_rect(self) -> QRectF:
        metrics = QFontMetrics(
            font(T.FONT_SIZE_SMALL, bold=True, tracking=T.FONT_TRACKING_TITLE)
        )
        x = T.PANEL_MARGIN_X + metrics.horizontalAdvance("deluxeZ") + T.GEAR_GAP
        return QRectF(x, 9.0, T.GEAR_SIZE, T.GEAR_SIZE)

    def _gear_at(self, point: QPointF) -> bool:
        if self._editing or self.progress < 0.9:
            return False
        return self._gear_rect().adjusted(-2.0, -2.0, 2.0, 2.0).contains(point)

    def _time_edit_geometry(self) -> tuple[int, int, int, int]:
        left = T.PANEL_MARGIN_X
        right = self.width() - T.PANEL_MARGIN_X
        metrics = QFontMetrics(font(T.FONT_SIZE_SMALL, bold=True))
        clock_left = right - metrics.horizontalAdvance(self.clock_text)
        width = int(min(T.TIME_EDIT_WIDTH, max(80, clock_left - left - 8)))
        return (left, T.TIME_EDIT_TOP, width, T.TIME_EDIT_HEIGHT)

    def _open_time_editor(self) -> None:
        if self._editing:
            return
        self._animate_to(1.0)

        if self.time_edit is None:
            edit = _TimeLineEdit(self)
            # Qt называет это setInputMask; маска ровно как в ТЗ.
            edit.setInputMask("99:99")
            edit.setPlaceholderText("HH:mm")
            edit.setFont(font(T.TIME_EDIT_FONT_SIZE))
            edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
            edit.setStyleSheet(
                "QLineEdit {"
                f" background: {T.TIME_EDIT_BG};"
                f" color: {T.TIME_EDIT_TEXT};"
                " border: 1px solid rgba(255,255,255,0.12);"
                f" border-radius: {T.TIME_EDIT_RADIUS}px;"
                " padding: 0 6px;"
                " selection-background-color: rgba(255,255,255,0.28);"
                "}"
            )
            edit.returnPressed.connect(self._on_time_return)
            edit.editingFinished.connect(self._on_time_editing_finished)
            edit.installEventFilter(self)
            self.time_edit = edit

        edit = self.time_edit
        edit.setGeometry(*self._time_edit_geometry())
        edit.setText(self.settings.custom_time)
        edit.setCursorPosition(len(edit.text()))
        self._editing = True
        self._left_at = None
        edit.show()
        edit.raise_()
        self.activateWindow()
        self.raise_()
        edit.setFocus(Qt.FocusReason.MouseFocusReason)
        edit.selectAll()
        self.update()

    def _hide_time_editor(self) -> None:
        self._editing = False
        if self.time_edit is not None:
            self.time_edit.hide()
            self.time_edit.clearFocus()
        self.update()

    def _on_time_return(self) -> None:
        # Enter также даёт editingFinished — не закрываем поле дважды.
        self._ignore_finish = True
        QTimer.singleShot(0, self._reset_ignore_finish)
        self._commit_time_editor(keep_on_error=True)

    def _reset_ignore_finish(self) -> None:
        self._ignore_finish = False

    def _on_time_editing_finished(self) -> None:
        if self._ignore_finish:
            self._ignore_finish = False
            return
        if self._editing:
            self._commit_time_editor(keep_on_error=False)

    def eventFilter(self, watched, event) -> bool:
        """Enter/Escape ловим сами: с маской пустое поле не даёт returnPressed."""
        if watched is self.time_edit and event.type() == QEvent.Type.KeyPress:
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._ignore_finish = True
                QTimer.singleShot(0, self._reset_ignore_finish)
                self._commit_time_editor(keep_on_error=True)
                return True
            if event.key() == Qt.Key.Key_Escape:
                self._hide_time_editor()
                return True
        return super().eventFilter(watched, event)

    def _commit_time_editor(self, keep_on_error: bool) -> None:
        if not self._editing or self._committing or self.time_edit is None:
            return
        self._committing = True
        try:
            value = normalize_time(self.time_edit.text())
            if value is None:
                QToolTip.showText(QCursor.pos(), "Неверный формат", self)
                if keep_on_error:
                    self.time_edit.setFocus(Qt.FocusReason.OtherFocusReason)
                    self.time_edit.selectAll()
                else:
                    self._hide_time_editor()
                return
            # "" — пусто: ключ custom_time удаляется, часы снова системные.
            self._apply_custom_time(value, save=True)
            self._hide_time_editor()
        finally:
            self._committing = False

    def _draw_gear(self, painter: QPainter, rect: QRectF) -> None:
        """Шестерёнка линиями, с тем же press-эффектом, что у кнопок."""
        progress = self._press_factor(("gear", -1))
        target = self._press_rect(rect, progress)

        pen = QPen(
            color(
                T.TEXT_SECONDARY,
                T.GEAR_ALPHA_HOVER if self.hover_gear else T.GEAR_ALPHA,
            )
        )
        pen.setWidthF(T.GEAR_LINE_WIDTH)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.save()
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        center = target.center()
        radius = target.width() / 2.0
        ring = radius * 0.52
        hub = radius * 0.16
        tooth_out = radius * 0.94

        painter.drawEllipse(center, ring, ring)
        painter.drawEllipse(center, hub, hub)
        for index in range(8):
            angle = math.pi / 4.0 * index + math.pi / 8.0
            direction = QPointF(math.cos(angle), math.sin(angle))
            painter.drawLine(
                center + direction * (ring * 0.92),
                center + direction * tooth_out,
            )
        painter.restore()

    # ------------------------------------------------------------------
    #  Наведение и раскрытие
    # ------------------------------------------------------------------

    def _poll_pointer(self) -> None:
        self._tick()

        # Диалог, меню или ввод времени открыты — не трогаем состояние панели.
        if self._modal_open or self._menu_open or self._editing:
            self.update()
            return

        pos = self.mapFromGlobal(QCursor.pos())
        point = QPointF(pos)
        inside = QRectF(0, 0, self.width(), self.height()).adjusted(-2, -2, 2, 2).contains(
            point
        )

        if self._dragging:
            self.update()
            return

        if inside:
            self._left_at = None
            # Раскрытие — только по клику (см. mouseReleaseEvent): наведение
            # не должно раскрывать панель в важный момент. Курсор-рука на
            # капсуле подсказывает, что по ней можно нажать.
            if self.progress > 0.5:
                app_index, plus = self._app_at(point)
                row = self._menu_row_at(point)
                quick = self._quick_at(point)
                disk = self._disk_at(point)
                gear = self._gear_at(point)
                mic_toggle = self._mic_toggle_at(point)
                state = (app_index, plus, row, quick, disk, gear, mic_toggle)
                if state != (
                    self.hover_app,
                    self.hover_plus,
                    self.hover_row,
                    self.hover_quick,
                    self.hover_disk,
                    self.hover_gear,
                    self.hover_mic_toggle,
                ):
                    self.hover_app = app_index
                    self.hover_plus = plus
                    self.hover_row = row
                    self.hover_quick = quick
                    self.hover_disk = disk
                    self.hover_gear = gear
                    self.hover_mic_toggle = mic_toggle
                    self.update()
                self._set_pointer_cursor(quick >= 0 or gear or mic_toggle)
            else:
                self._set_pointer_cursor(True)
        else:
            self._set_pointer_cursor(False)
            if self.progress > 0.5 and self._left_at is None:
                self._left_at = time.monotonic()
            elif (self._left_at is not None
                  and (time.monotonic() - self._left_at) * 1000 >= T.AUTO_COLLAPSE_DELAY_MS):
                self._left_at = None
                self.hover_row = -1
                self.hover_app = -1
                self.hover_plus = False
                self.hover_quick = -1
                self.hover_disk = False
                self.hover_gear = False
                self.hover_mic_toggle = False
                self._animate_to(0.0)
        self.update()

    def _set_pointer_cursor(self, enabled: bool) -> None:
        if enabled == self._cursor_pointer:
            return
        self._cursor_pointer = enabled
        if enabled:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            self.unsetCursor()

    def _animate_to(self, target: float) -> None:
        if abs(self.progress - target) < 0.001:
            return
        self.anim.stop()
        self.anim.setStartValue(float(self.progress))
        self.anim.setEndValue(float(target))
        self.anim.setDuration(T.FADE_MS if target > 0 else int(T.FADE_MS * 0.8))
        self.anim.start()
        self.expanded = target > 0

    # ------------------------------------------------------------------
    #  Эффект нажатия
    # ------------------------------------------------------------------

    def _animate_press(self, target: float, duration: int, easing) -> None:
        """Плавно ведёт pressValue к target; старт всегда от текущего значения,
        поэтому быстрые клики не дают скачков и мерцания."""
        anim = self._press_anim
        anim.stop()
        anim.setEasingCurve(easing)
        anim.setDuration(duration)
        anim.setStartValue(float(self._press_value))
        anim.setEndValue(float(target))
        anim.start()

    def _on_press_finished(self) -> None:
        # Возврат доехал до нуля — элемент больше не «вдавлен».
        if self._press_value <= 0.001:
            self._press_element = None

    def _press_factor(self, element: tuple[str, int]) -> float:
        if self._press_element != element:
            return 0.0
        # OutBack немного перелетает за ноль — оставляем место для «пружины».
        return max(-0.2, min(1.0, self._press_value))

    def _press_rect(self, rect: QRectF, progress: float) -> QRectF:
        """Сжать к центру и сдвинуть вниз — эффект вдавливания."""
        if progress == 0.0:
            return rect
        scale = 1.0 - (1.0 - T.PRESS_SCALE) * progress
        width = rect.width() * scale
        height = rect.height() * scale
        return QRectF(
            rect.center().x() - width / 2.0,
            rect.center().y() - height / 2.0 + T.PRESS_OFFSET * progress,
            width,
            height,
        )

    def _element_at(self, point: QPointF) -> tuple[str, int] | None:
        """Какой интерактивный элемент под точкой (для press effect)."""
        if self.progress < 0.9:
            return None
        if self._gear_at(point):
            return ("gear", -1)
        index, plus = self._app_at(point)
        if plus:
            return ("plus", -1)
        if index >= 0:
            return ("app", index)
        quick = self._quick_at(point)
        if quick >= 0:
            return ("quick", quick)
        row = self._menu_row_at(point)
        if row >= 0:
            return ("row", row)
        return None

    # ------------------------------------------------------------------
    #  Мышь: перетаскивание и клики
    # ------------------------------------------------------------------

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            # Клик мимо поля завершает ввод: панель не забирает фокус сама.
            if self._editing and self.time_edit is not None:
                if not self.time_edit.geometry().contains(event.position().toPoint()):
                    self._commit_time_editor(keep_on_error=False)

            self._dragging = True
            self._press_pos = event.position().toPoint()
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

            # Вдавливаем элемент, если попали в него.
            self._press_element = self._element_at(event.position())
            if self._press_element is not None:
                self._animate_press(
                    1.0, T.PRESS_DOWN_MS, QEasingCurve.Type.OutCubic
                )

            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._dragging:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            # Якорь раскрытия едет вместе с окном, иначе панель «прыгнет».
            self._center_x = self.frameGeometry().center().x()
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._dragging = False
            moved = (event.position().toPoint() - self._press_pos).manhattanLength()

            # Сначала запускаем пружинистый возврат, и только потом действие —
            # так эффект остаётся видимым даже для «Закрыть».
            if self._press_element is not None:
                self._animate_press(0.0, T.PRESS_UP_MS, QEasingCurve.Type.OutBack)

            if moved < 4 and self.progress < 0.9:
                # Клик по свёрнутой (или сворачивающейся) капсуле раскрывает
                # панель. Наведение больше не раскрывает: случайный пролёт
                # курсора не должен выводить окно поверх игры в важный момент.
                self._animate_to(1.0)
            elif moved < 4 and self.progress >= 0.9:
                app_index, plus = self._app_at(event.position())
                quick_index = self._quick_at(event.position())
                if self._gear_at(event.position()):
                    self._open_time_editor()
                elif self._mic_toggle_at(event.position()):
                    self._set_muted(not self.mic_muted)
                elif plus:
                    self._add_app()
                elif app_index >= 0:
                    self._launch_app(app_index)
                elif quick_index >= 0:
                    self._open_quick(quick_index)
                else:
                    self._click_row(self._menu_row_at(event.position()))
            elif moved >= 4:
                self._remember_position()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def contextMenuEvent(self, event) -> None:
        """Правый клик по иконке — убрать приложение из любимых."""
        if self.progress < 0.9:
            return
        index, _ = self._app_at(QPointF(event.pos()))
        if index < 0:
            return

        menu = QMenu(self)
        menu.setStyleSheet(
            "QMenu { background: #1c1c1f; color: #f2f2f2;"
            " border: 1px solid rgba(255,255,255,0.12); padding: 4px; }"
            "QMenu::item { padding: 5px 12px; border-radius: 5px; }"
            "QMenu::item:selected { background: rgba(255,255,255,0.10); }"
        )
        action = menu.addAction(f"Удалить «{self._app_name(self.favorites[index])}»")

        self._menu_open = True
        try:
            chosen = menu.exec(event.globalPos())
        finally:
            self._menu_open = False
            self._left_at = None
            menu.deleteLater()

        if chosen is action:
            self._remove_app(index)

    def _remember_position(self) -> None:
        geo = self.frameGeometry()
        self._pos_saved = geo.topLeft()
        # Якорь раскрытия — горизонтальный центр окна: после перетаскивания
        # панель должна расти в ширину от нового места, а не от старого.
        self._center_x = float(geo.center().x())

    def _menu_row_at(self, point: QPointF) -> int:
        """Строка меню настроек под курсором; меню живёт в правой колонке."""
        top = self.MENU_TOP
        if self.progress < 0.9 or point.y() < top:
            return -1
        right_x, right_inner = self._right_column()
        if not (right_x - 6.0 <= point.x() <= right_x + right_inner + 6.0):
            return -1
        row = int((point.y() - top) // self.MENU_ROW_H)
        return row if 0 <= row < 4 else -1

    def _click_row(self, row: int) -> None:
        if row < 0:
            return
        if row == 0:
            order = (1000, 500, 2000, 5000)
            try:
                index = order.index(int(self.settings.interval))
            except ValueError:
                index = 0
            self.settings.interval = order[(index + 1) % len(order)]
            self.sample_timer.setInterval(self.settings.interval)
            self.settings.save()
        elif row == 1:
            order = (0.96, 1.0, 0.85, 0.7)
            try:
                index = order.index(round(self.settings.opacity, 2))
            except ValueError:
                index = 0
            self.settings.opacity = order[(index + 1) % len(order)]
            self.setWindowOpacity(self.settings.opacity)
            self.settings.save()
        elif row == 2:
            command = autostart_command()
            self.autostart = set_autostart(not self.autostart, command)
        elif row == 3:
            QApplication.quit()
        self.update()

    # ------------------------------------------------------------------
    #  Отрисовка
    # ------------------------------------------------------------------

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        # Иконки приложений приходят крупными и уменьшаются до 36 px —
        # без сглаживания они выглядят пиксельными.
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        radius = (
            T.COLLAPSED_RADIUS
            + (T.EXPANDED_RADIUS - T.COLLAPSED_RADIUS) * self.progress
        )
        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)

        self._draw_background(painter, path, rect)
        self._draw_content(painter)
        painter.end()

    def _draw_background(self, painter: QPainter, path: QPainterPath, rect: QRectF) -> None:
        gradient = QLinearGradient(0, 0, 0, rect.height())
        gradient.setColorAt(0.0, QColor(T.BG_GRADIENT_TOP))
        gradient.setColorAt(1.0, QColor(T.BG_GRADIENT_BOTTOM))
        painter.fillPath(path, gradient)

        painter.save()
        painter.setClipPath(path)

        # Верхняя кромка: 1px белая линия, повторяющая скругление.
        painter.fillRect(
            QRectF(0, 0, rect.width(), T.TOP_EDGE_THICKNESS),
            color(T.TOP_EDGE_COLOR, T.TOP_EDGE_ALPHA),
        )

        # Мягкий внутренний блик сверху.
        glow = QLinearGradient(0, 0, 0, 14)
        glow.setColorAt(0.0, color(T.SOFT_HIGHLIGHT_COLOR, T.SOFT_HIGHLIGHT_ALPHA * 2))
        glow.setColorAt(1.0, color(T.SOFT_HIGHLIGHT_COLOR, 0.0))
        painter.fillRect(QRectF(0, 0, rect.width(), 14), glow)

        painter.restore()

    def _draw_content(self, painter: QPainter) -> None:
        p = self.progress
        if p < 0.98:
            painter.setOpacity(1.0 - p)
            self._draw_collapsed(painter)
        if p > 0.02:
            painter.setOpacity(p)
            self._draw_expanded(painter)
        painter.setOpacity(1.0)

    # ---- свёрнутый вид ----

    def _draw_collapsed(self, painter: QPainter) -> None:
        m = self.metrics
        # Капсула всегда 260 px и центрирована в окне: при раскрытии окно
        # растёт в ширину, а свёрнутый вид угасает на своём месте.
        y = T.COLLAPSED_HEIGHT / 2.0
        offset = (float(self.width()) - float(T.COLLAPSED_WIDTH)) / 2.0
        left = offset + float(T.COLLAPSED_MARGIN_X)
        right = offset + float(T.COLLAPSED_WIDTH) - T.COLLAPSED_MARGIN_X

        # Часы: тот же шрифт, что у цифр метрик, по правому краю.
        clock_font = font(T.COLLAPSED_VALUE_SIZE, bold=True)
        clock_width = float(
            QFontMetrics(clock_font).horizontalAdvance(self.clock_text)
        )
        clock_left = right - clock_width

        divider_x = clock_left - T.COLLAPSED_CLOCK_DIVIDER_GAP
        metrics_right = divider_x - T.COLLAPSED_CLOCK_METRICS_GAP
        group = max(1.0, (metrics_right - left) / 3.0)
        content = max(1.0, group - 4.0)

        items = (
            ("CPU", fmt_int(m.cpu) if m.cpu_ok else "—"),
            ("GPU", fmt_int(m.gpu) if m.gpu_ok else "—"),
            ("RAM", fmt_int(m.ram)),
        )

        label_font = font(T.COLLAPSED_LABEL_SIZE)
        value_font = clock_font
        label_metrics = QFontMetrics(label_font)
        value_metrics = QFontMetrics(value_font)
        align = int(Qt.AlignmentFlag.AlignVCenter)

        for i, (label, value) in enumerate(items):
            x = left + i * group
            box = QRectF(x + 2.0, y - 8.0, content, 16.0)
            painter.setFont(label_font)
            painter.setPen(QPen(color(T.TEXT_SECONDARY)))
            painter.drawText(
                box,
                align | int(Qt.AlignmentFlag.AlignLeft),
                label,
            )

            painter.setFont(value_font)
            painter.setPen(QPen(color(T.TEXT_PRIMARY)))
            label_width = float(label_metrics.horizontalAdvance(label))
            value_width = float(value_metrics.horizontalAdvance(value))
            # Обычно «57%» встаёт с запасом. «100%» шире на 9 px — сжимаем
            # только это значение по горизонтали, высота шрифта не меняется.
            limit = box.left() + label_width + 2.0
            if box.right() - value_width < limit:
                scale = max(0.5, (box.right() - limit) / max(1.0, value_width))
                painter.save()
                painter.translate(box.right(), 0.0)
                painter.scale(scale, 1.0)
                painter.translate(-box.right(), 0.0)
                painter.drawText(
                    box,
                    align | int(Qt.AlignmentFlag.AlignRight),
                    value,
                )
                painter.restore()
            else:
                painter.drawText(
                    box,
                    align | int(Qt.AlignmentFlag.AlignRight),
                    value,
                )

        # Разделители между группами метрик.
        for i in range(1, 3):
            x = left + i * group
            painter.fillRect(
                QRectF(x, y - 8.0, 1, 16),
                color(T.DIVIDER_COLOR, T.DIVIDER_ALPHA),
            )

        # Тонкая черта перед часами.
        painter.fillRect(
            QRectF(divider_x, y - 8.0, 1, 16),
            color(T.DIVIDER_COLOR, T.COLLAPSED_CLOCK_DIVIDER_ALPHA),
        )

        # Мини-иконка микрофона перед временем: перечёркнута, если замьючен.
        icon_side = float(T.MIC_MIN_ICON)
        self._draw_mic_glyph(
            painter,
            QRectF(
                divider_x + 1.0,
                y - icon_side / 2.0,
                icon_side,
                icon_side,
            ),
            self.mic_muted,
            T.TEXT_SECONDARY if self.mic_muted else T.TEXT_PRIMARY,
        )

        # Время по правому краю, по вертикальному центру.
        painter.setFont(clock_font)
        painter.setPen(QPen(color(T.TEXT_PRIMARY)))
        painter.drawText(
            QRectF(clock_left, y - 8.0, clock_width, 16.0),
            int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
            self.clock_text,
        )

    # ---- развёрнутый вид ----

    def _draw_expanded(self, painter: QPainter) -> None:
        m = self.metrics
        # Заголовок — на всю ширину панели, контент — в две колонки.
        left = float(T.PANEL_MARGIN_X)
        inner = float(self.width()) - left * 2.0
        l_col, r_col, col_w = self._columns()

        # Заголовок, шестерёнка ручного времени и часы.
        if not self._editing:
            painter.setFont(
                font(
                    T.FONT_SIZE_SMALL,
                    bold=True,
                    tracking=T.FONT_TRACKING_TITLE,
                )
            )
            painter.setPen(QPen(color(T.TEXT_PRIMARY)))
            painter.drawText(
                QRectF(left, 10, inner * 0.6, 16),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                "deluxeZ",
            )
            self._draw_gear(painter, self._gear_rect())

        painter.setFont(font(T.FONT_SIZE_SMALL, bold=True))
        painter.setPen(QPen(color(T.TEXT_SECONDARY)))
        painter.drawText(
            QRectF(left + inner * 0.4, 10, inner * 0.6, 16),
            int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
            self.clock_text,
        )

        rows = (
            ("CPU", fmt_int(m.cpu) if m.cpu_ok else "—", self.value["cpu"], m.cpu_ok),
            ("GPU", fmt_int(m.gpu) if m.gpu_ok else "—", self.value["gpu"], m.gpu_ok),
            ("RAM", fmt_int(m.ram), self.value["ram"], True),
            ("Сеть", fmt_speed(m.net), self.value["net"], True),
        )

        for i, (label, value, level, ok) in enumerate(rows):
            top = self.METRICS_TOP + i * self.METRIC_ROW_H
            painter.setFont(
                font(T.FONT_SIZE_LABEL, tracking=T.FONT_TRACKING_LABEL)
            )
            painter.setPen(QPen(color(T.TEXT_SECONDARY)))
            painter.drawText(
                QRectF(l_col, top, col_w * 0.5, 18),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                label,
            )
            painter.setFont(font(T.FONT_SIZE_VALUE, bold=True))
            painter.setPen(QPen(color(T.TEXT_PRIMARY if ok else T.TEXT_SECONDARY)))
            painter.drawText(
                QRectF(l_col + col_w * 0.4, top, col_w * 0.6, 18),
                int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                value,
            )
            self._draw_bar(
                painter,
                QRectF(l_col, top + 18.5, col_w, T.BAR_HEIGHT),
                level,
                ok,
            )

        # Разделитель под метриками и ряд любимых приложений (левая колонка).
        painter.fillRect(
            QRectF(l_col, self.APPS_DIVIDER_TOP, col_w, 1),
            color(T.DIVIDER_COLOR, T.DIVIDER_ALPHA),
        )
        self._draw_apps(painter)

        # Низ левой колонки: разделитель, диск C: и строка микрофона.
        painter.fillRect(
            QRectF(l_col, self.DISK_DIVIDER_TOP, col_w, 1),
            color(T.DIVIDER_COLOR, T.DIVIDER_ALPHA),
        )
        self._draw_disk(painter, l_col, col_w)
        self._draw_microphone(painter)

        # Правая колонка: «Быстрый доступ», разделитель и меню настроек.
        self._draw_quick(painter, r_col, col_w)
        painter.fillRect(
            QRectF(r_col, self.MENU_DIVIDER_TOP, col_w, 1),
            color(T.DIVIDER_COLOR, T.DIVIDER_ALPHA),
        )
        self._draw_menu(painter, r_col, col_w)

        self._draw_tooltip(painter)

    def _draw_apps(self, painter: QPainter) -> None:
        """Ряд иконок любимых приложений и кнопка «＋» в конце."""
        rects = self._app_rects()
        if not rects:
            return

        radius = min(float(T.APP_RADIUS), rects[0].width() / 2.0)
        dpr = self.devicePixelRatioF()

        for index, rect in enumerate(rects[:-1]):
            progress = self._press_factor(("app", index))
            target = self._press_rect(rect, progress)

            clip = QPainterPath()
            clip.addRoundedRect(target, radius, radius)
            painter.save()
            painter.setClipPath(clip)
            # Размер кэша берём от исходного квадрата, чтобы не извлекать
            # иконку заново на каждом кадре анимации.
            pixmap = self._icons.pixmap(self.favorites[index], int(rect.width()), dpr)
            painter.drawPixmap(self._fit_rect(target, pixmap), pixmap, QRectF(pixmap.rect()))
            if progress > 0.0:
                painter.fillRect(
                    target, color(T.TEXT_PRIMARY, T.PRESS_ICON_ALPHA * progress)
                )
            painter.restore()

        add_rect = rects[-1]
        hovered = self.hover_plus
        progress = self._press_factor(("plus", -1))
        target = self._press_rect(add_rect, progress)

        base_alpha = T.ADD_BG_ALPHA_HOVER if hovered else T.ADD_BG_ALPHA
        alpha = base_alpha + (T.PRESS_ADD_ALPHA - base_alpha) * max(0.0, progress)

        background = QPainterPath()
        background.addRoundedRect(target, radius, radius)
        painter.fillPath(background, color(T.TEXT_PRIMARY, alpha))

        pen = QPen(
            color(
                T.TEXT_PRIMARY,
                T.ADD_GLYPH_ALPHA_HOVER if hovered else T.ADD_GLYPH_ALPHA,
            )
        )
        pen.setWidthF(1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        center = target.center()
        arm = target.width() * 0.18
        painter.drawLine(
            QPointF(center.x() - arm, center.y()),
            QPointF(center.x() + arm, center.y()),
        )
        painter.drawLine(
            QPointF(center.x(), center.y() - arm),
            QPointF(center.x(), center.y() + arm),
        )

    def _terminal_icon(self, box: int, dpr: float) -> QPixmap:
        """Иконка строки «Терминал»: рисуем глиф QPainter, кэш по (box, dpr)."""
        key = (box, round(dpr, 3))
        cached = self._term_icons.get(key)
        if cached is not None:
            return cached
        side = max(1, int(round(box * dpr)))
        pixmap = QPixmap(side, side)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.scale(dpr, dpr)
        paint_terminal_glyph(
            painter, QRectF(0.0, 0.0, float(box), float(box)), T.TEXT_PRIMARY
        )
        painter.end()
        self._term_icons[key] = pixmap
        return pixmap

    def _draw_quick(self, painter: QPainter, left: int, inner: int) -> None:
        """Заголовок и строки быстрого доступа (пути, диспетчер, терминал)."""
        painter.setFont(
            font(
                T.FONT_SIZE_SMALL,
                bold=True,
                tracking=T.FONT_TRACKING_CAPTION,
            )
        )
        painter.setPen(QPen(color(T.TEXT_SECONDARY)))
        painter.drawText(
            QRectF(left, self.QUICK_CAPTION_TOP, inner, 16),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            "Быстрый доступ",
        )

        dpr = self.devicePixelRatioF()
        box = float(T.QUICK_ICON_SIZE)
        folder = self._icons.folder(int(box), dpr)

        for index, (label, target) in enumerate(QUICK_ITEMS):
            # Три вида иконок: терминал рисуем сами (QPainter), у exe-строк
            # (диспетчер задач) иконка из файла, у путей — папка.
            if target == TERMINAL_TARGET:
                icon = self._terminal_icon(int(box), dpr)
            elif target.lower().endswith(".exe"):
                icon = self._icons.pixmap(target, int(box), dpr)
            else:
                icon = folder
            top = self.QUICK_TOP + index * self.QUICK_ROW_H
            progress = self._press_factor(("quick", index))
            hovered = index == self.hover_quick

            if hovered or progress > 0.001:
                base = T.QUICK_HOVER_ALPHA if hovered else 0.0
                alpha = base + (T.PRESS_HIGHLIGHT_ALPHA - base) * max(0.0, progress)
                hint = QPainterPath()
                hint.addRoundedRect(
                    QRectF(
                        left - 6,
                        top + 2,
                        inner + 12,
                        self.QUICK_ROW_H - 4,
                    ),
                    6,
                    6,
                )
                painter.fillPath(hint, color(T.ROW_HOVER_COLOR, alpha))

            shift = T.PRESS_TEXT_OFFSET * max(0.0, progress)

            icon_rect = QRectF(
                left,
                top + (self.QUICK_ROW_H - box) / 2.0 + shift,
                box,
                box,
            )
            painter.drawPixmap(
                self._fit_rect(icon_rect, icon), icon, QRectF(icon.rect())
            )

            text_left = left + box + T.QUICK_ICON_GAP
            painter.setFont(
                font(T.FONT_SIZE_BODY, tracking=T.FONT_TRACKING_BODY)
            )
            painter.setPen(QPen(color(T.TEXT_PRIMARY)))
            painter.drawText(
                QRectF(
                    text_left,
                    top + shift,
                    left + inner - text_left - 18,
                    self.QUICK_ROW_H,
                ),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                label,
            )

            painter.setFont(font(T.FONT_SIZE_BODY))
            painter.setPen(QPen(color(T.TEXT_SECONDARY, T.QUICK_ARROW_ALPHA)))
            painter.drawText(
                QRectF(left + inner - 16, top + shift, 18, self.QUICK_ROW_H),
                int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                "→",
            )

    def _draw_disk(self, painter: QPainter, left: int, inner: int) -> None:
        """Полоса заполненности диска C: и подпись со свободным местом."""
        bar = self._disk_rect()
        radius = bar.height() / 2.0

        track = QPainterPath()
        track.addRoundedRect(bar, radius, radius)
        painter.fillPath(track, QColor(T.BAR_TRACK))

        percent = max(0.0, min(100.0, self.disk_percent))
        if percent > 0.0:
            fill_rect = QRectF(
                bar.left(),
                bar.top(),
                max(bar.height(), bar.width() * percent / 100.0),
                bar.height(),
            )
            fill = QPainterPath()
            fill.addRoundedRect(fill_rect, radius, radius)
            painter.fillPath(fill, QColor(self._disk_color()))

        painter.setFont(font(T.FONT_SIZE_SMALL))
        painter.setPen(QPen(color(T.TEXT_SECONDARY)))
        painter.drawText(
            QRectF(left, self.DISK_TEXT_TOP, inner, 14),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            self._disk_label(),
        )
        painter.setPen(QPen(color(T.TEXT_SECONDARY, 0.72)))
        painter.drawText(
            QRectF(left, self.DISK_TEXT_TOP, inner, 14),
            int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
            "Диск C:",
        )

    @staticmethod
    def _fit_rect(rect: QRectF, pixmap: QPixmap) -> QRectF:
        """Вписать картинку в квадрат, сохранив пропорции."""
        if pixmap.isNull() or pixmap.width() <= 0 or pixmap.height() <= 0:
            return rect
        ratio = min(rect.width() / pixmap.width(), rect.height() / pixmap.height())
        width = pixmap.width() * ratio
        height = pixmap.height() * ratio
        return QRectF(
            rect.center().x() - width / 2.0,
            rect.center().y() - height / 2.0,
            width,
            height,
        )

    def _tooltip_text(self) -> str:
        if self.hover_plus:
            return "Добавить приложение"
        if 0 <= self.hover_app < len(self.favorites):
            return self._app_name(self.favorites[self.hover_app])
        return ""

    def _draw_tooltip(self, painter: QPainter) -> None:
        if self.progress < 0.95:
            return

        if self.hover_disk and self.disk_percent > T.DISK_WARN_PERCENT:
            # Мало места: подсказка над полосой диска (диск — в левой колонке).
            text = "Мало свободного места"
            metrics = QFontMetrics(font(T.FONT_SIZE_SMALL))
            width = float(metrics.horizontalAdvance(text) + 16)
            col_left, col_inner = self._left_column()
            left = col_left + (col_inner - width) / 2.0
            top = float(self.DISK_TOP - T.TOOLTIP_HEIGHT - 4)
        else:
            text = self._tooltip_text()
            if not text:
                return

            rects = self._app_rects()
            anchor = rects[-1] if self.hover_plus else rects[max(0, self.hover_app)]

            metrics = QFontMetrics(font(T.FONT_SIZE_SMALL))
            width = float(metrics.horizontalAdvance(text) + 16)
            left = anchor.center().x() - width / 2.0
            left = max(6.0, min(left, self.width() - width - 6.0))
            top = float(self.TOOLTIP_TOP)

        box = QRectF(left, top, width, float(T.TOOLTIP_HEIGHT))
        background = QPainterPath()
        background.addRoundedRect(box, float(T.TOOLTIP_RADIUS), float(T.TOOLTIP_RADIUS))
        painter.fillPath(background, color(T.TOOLTIP_BG, T.TOOLTIP_BG_ALPHA))

        painter.setFont(font(T.FONT_SIZE_SMALL))
        painter.setPen(QPen(color(T.TEXT_PRIMARY)))
        painter.drawText(box, int(Qt.AlignmentFlag.AlignCenter), text)

    def _draw_bar(self, painter: QPainter, rect: QRectF, percent: float, enabled: bool) -> None:
        radius = rect.height() / 2.0
        track = QPainterPath()
        track.addRoundedRect(rect, radius, radius)
        painter.fillPath(track, QColor(T.BAR_TRACK))

        if not enabled or percent <= 0.2:
            return

        width = max(rect.height(), rect.width() * min(100.0, percent) / 100.0)
        fill_rect = QRectF(rect.left(), rect.top(), width, rect.height())
        fill = QPainterPath()
        fill.addRoundedRect(fill_rect, radius, radius)

        gradient = QLinearGradient(fill_rect.left(), 0, fill_rect.right(), 0)
        gradient.setColorAt(0.0, QColor(T.BAR_FILL_TOP))
        gradient.setColorAt(1.0, QColor(T.BAR_FILL_BOTTOM))
        painter.fillPath(fill, gradient)

    def _draw_menu(self, painter: QPainter, left: int, inner: int) -> None:
        labels = [
            f"Обновление: {self._interval_label()}",
            f"Прозрачность: {int(round(self.settings.opacity * 100))}%",
            f"Автозапуск: {'включён' if self.autostart else 'выключен'}",
            "Выход",
        ]

        for i, text in enumerate(labels):
            top = self.MENU_TOP + i * self.MENU_ROW_H
            progress = self._press_factor(("row", i))
            hovered = i == self.hover_row

            if hovered or progress > 0.001:
                base = T.ROW_HOVER_ALPHA if hovered else 0.0
                alpha = base + (T.PRESS_HIGHLIGHT_ALPHA - base) * max(0.0, progress)
                hint = QPainterPath()
                hint.addRoundedRect(
                    QRectF(left - 6, top + 1, inner + 12, self.MENU_ROW_H - 2), 6, 6
                )
                painter.fillPath(hint, color(T.ROW_HOVER_COLOR, alpha))

            shift = T.PRESS_TEXT_OFFSET * max(0.0, progress)
            painter.setFont(
                font(T.FONT_SIZE_BODY, tracking=T.FONT_TRACKING_BODY)
            )
            painter.setPen(QPen(color(T.TEXT_PRIMARY)))
            painter.drawText(
                QRectF(left, top + shift, inner, self.MENU_ROW_H),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                text,
            )

    def _interval_label(self) -> str:
        ms = int(self.settings.interval)
        return f"{ms / 1000:g} с".replace(".", ",")

    # ------------------------------------------------------------------
    #  Жизненный цикл
    # ------------------------------------------------------------------

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            if self._editing:
                self._hide_time_editor()
            else:
                QApplication.quit()
        else:
            super().keyPressEvent(event)


def _clamp(value: float) -> float:
    return max(0.0, min(100.0, float(value)))


def autostart_command() -> str:
    """Команда для ключа автозапуска: pythonw.exe "…\\main.py"."""
    import os
    import sys

    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'

    pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    if not os.path.exists(pythonw):
        pythonw = sys.executable
    main_py = os.path.join(os.path.dirname(os.path.abspath(__file__)), "main.py")
    return f'"{pythonw}" "{main_py}"'


def ensure_start_menu_shortcut() -> None:
    """Ярлык в «Пуск», чтобы виджет запускался как обычная программа."""
    import os
    import sys

    from settings import (
        create_shortcut,
        legacy_start_menu_link,
        start_menu_link,
    )

    link = start_menu_link()
    legacy = legacy_start_menu_link()
    if not os.path.exists(link) and os.path.exists(legacy):
        try:
            os.replace(legacy, link)
        except OSError:
            pass
    if os.path.exists(link):
        return

    main_py = os.path.join(os.path.dirname(os.path.abspath(__file__)), "main.py")
    pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    if not os.path.exists(pythonw):
        pythonw = sys.executable
    create_shortcut(
        link,
        target=pythonw,
        arguments=f'"{main_py}"',
        workdir=os.path.dirname(main_py),
    )
