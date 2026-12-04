# -*- coding: utf-8 -*-
"""Линейка громкости deluxeZ (v1.1).

Строка в правой колонке панели, сразу после «Терминала»: трек-пилюля,
шарик-ползунок и подпись «🔊 N%». Всё рисуется QPainter-ом (STYLE.md:
никаких PNG), цвета и размеры берутся из theme.py (блок VOL_*).

Системная громкость — через pycaw (Windows Core Audio). Любая ошибка COM
гасится: линейка продолжает жить как индикатор сохранённого значения.

Виджет — обычный дочерний QWidget. Панель (ui.Island) сама задаёт ему
геометрию строки и показывает только в развёрнутом виде.
"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
    QWheelEvent,
)
from PySide6.QtWidgets import QWidget

import theme as T
from settings import Settings


class SystemVolume:
    """Бэкенд системной громкости: pycaw + COM (главный поток Qt).

    Поддерживает оба API pycaw:
      * новый  — AudioUtilities.GetSpeakers() возвращает AudioDevice
                 со свойством volume_percent;
      * старый — GetSpeakers() возвращает IMMDevice, который нужно
                 активировать в IAudioEndpointVolume через cast().

    При сбое (нет звукового устройства, COM не инициализирован, устройство
    переключили) метод возвращает None/False и при следующем вызове
    конечная точка создаётся заново.
    """

    def __init__(self) -> None:
        self._endpoint = None      # AudioDevice или POINTER(IAudioEndpointVolume)
        self._legacy = False       # True — старый API (cast)
        self.available = self._init_endpoint()

    # ------------------------------------------------------------------
    #  Инициализация COM и конечной точки
    # ------------------------------------------------------------------

    def _init_endpoint(self) -> bool:
        try:
            import comtypes

            # Поток Qt обычно уже инициализирован — повторный вызов
            # безопасен, а в «чистом» потоке спасает от CO_E_NOTINITIALIZED.
            try:
                comtypes.CoInitializeEx(comtypes.COINIT_APARTMENTTHREADED)
            except Exception:
                pass

            from pycaw.pycaw import AudioUtilities

            device = AudioUtilities.GetSpeakers()
            if device is None:
                return False

            if hasattr(device, "volume_percent"):
                # Новый pycaw: AudioDevice с готовым свойством громкости.
                self._endpoint = device
                self._legacy = False
            else:
                # Старый pycaw: активируем интерфейс вручную.
                from ctypes import POINTER, cast

                from pycaw.pycaw import IAudioEndpointVolume

                iface = device.Activate(
                    IAudioEndpointVolume._iid_, comtypes.CLSCTX_ALL, None
                )
                self._endpoint = cast(iface, POINTER(IAudioEndpointVolume))
                self._legacy = True
            return True
        except Exception:
            self._endpoint = None
            return False

    # ------------------------------------------------------------------
    #  Чтение и установка мастер-громкости
    # ------------------------------------------------------------------

    def get_master_volume(self) -> int | None:
        """Текущая громкость 0..100 или None, если бэкенд недоступен."""
        if self._endpoint is None and not self._init_endpoint():
            return None
        try:
            if self._legacy:
                scalar = self._endpoint.GetMasterVolumeLevelScalar()
            else:
                scalar = self._endpoint.volume_percent / 100.0
            return int(round(max(0.0, min(1.0, float(scalar))) * 100.0))
        except Exception:
            # Устройство могли переключить/отключить — переподключимся позже.
            self._endpoint = None
            return None

    def set_master_volume(self, percent: int) -> bool:
        """Установить мастер-громкость (0..100). True — успех."""
        if self._endpoint is None and not self._init_endpoint():
            return False
        value = max(0.0, min(100.0, float(percent)))
        try:
            if self._legacy:
                self._endpoint.SetMasterVolumeLevelScalar(value / 100.0, None)
            else:
                self._endpoint.volume_percent = value
            return True
        except Exception:
            self._endpoint = None
            return False


class VolumeSlider(QWidget):
    """Строка линейки громкости: трек, шарик-ползунок, подпись «🔊 N%».

    Управление:
      * drag шарика / клик по треку — прыжок к значению и перетаскивание;
      * колесо мыши над строкой — ±VOL_WHEEL_STEP (5%) на шаг;
      * каждое действие пользователя уходит в системную громкость
        (set_master_volume) и запоминается как last_volume в settings.ini
        (с debounce);
      * внешние изменения громкости (Fn-клавиши, микшер) виджет только
        отображает — в last_volume они не пишутся.

    Раз в VOL_SYNC_MS виджет сверяется с системной громкостью: если её
    изменили вне панели, шкала «догоняет» реальность.
    """

    # Сигнал для внешних потребителей: пользователь изменил громкость.
    valueChanged = Signal(int)

    # Пауза перед записью last_volume: не дёргаем диск на каждом шаге drag.
    SAVE_DEBOUNCE_MS = 600

    def __init__(
        self,
        parent: QWidget | None = None,
        settings: Settings | None = None,
    ) -> None:
        super().__init__(parent)
        self._settings = settings
        self._backend = SystemVolume()
        self._value = float(self._initial_value())
        # Последнее значение, заданное ПОЛЬЗОВАТЕЛЕМ (drag/клик/колесо).
        # Именно оно уходит в last_volume: внешние изменения громкости
        # (Fn-клавиши, микшер) настройки не перезаписывают.
        self._user_value: int | None = None
        self._dragging = False

        # Панель не должна терять «неактивируемость»: фокус не забираем.
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMouseTracking(True)
        self.setMinimumSize(120, T.VOL_ROW_H)
        # Родитель (Island) полупрозрачный: дочерний виджет не должен
        # рисовать собственный фон, иначе за треком появится прямоугольник.
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAutoFillBackground(False)

        # Шрифт подписи: 12 px, семейства из theme.py, табличные цифры.
        self._font = QFont()
        self._font.setFamilies(list(T.FONT_FAMILIES))
        self._font.setPixelSize(T.VOL_FONT_SIZE)
        if T.USE_TABULAR_NUMBERS:
            self._font.setFeature(QFont.Tag("tnum"), 1)

        # Периодическая сверка с системой (только когда строка видима).
        self._sync_timer = QTimer(self)
        self._sync_timer.setInterval(T.VOL_SYNC_MS)
        self._sync_timer.timeout.connect(self._sync_with_system)
        self._sync_timer.start()

        # Отложенная запись last_volume в settings.ini.
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(self.SAVE_DEBOUNCE_MS)
        self._save_timer.timeout.connect(self._save_now)

    # ------------------------------------------------------------------
    #  Публичное API
    # ------------------------------------------------------------------

    def value(self) -> int:
        """Текущая громкость 0..100."""
        return int(round(self._value))

    def set_value(self, percent: int, apply_system: bool = True) -> None:
        """Установить значение программно (по умолчанию — и в системе)."""
        self._apply(float(percent), apply_system=apply_system, user=True)

    # ------------------------------------------------------------------
    #  Состояние
    # ------------------------------------------------------------------

    def _initial_value(self) -> int:
        """Старт: системная громкость; если COM недоступен — last_volume."""
        system = self._backend.get_master_volume()
        if system is not None:
            return system
        if self._settings is not None and 0 <= self._settings.last_volume <= 100:
            return self._settings.last_volume
        return 50

    def _apply(self, value: float, apply_system: bool, user: bool) -> None:
        """Общее ядро изменения: клип 0..100, система, перерисовка, save."""
        value = max(0.0, min(100.0, float(value)))
        changed = abs(value - self._value) >= 0.5
        self._value = value
        if apply_system:
            self._backend.set_master_volume(int(round(value)))
        if changed:
            self.update()
            self.valueChanged.emit(int(round(value)))
        if user:
            # Запоминаем именно значение пользователя: внешние изменения
            # (Fn-клавиши, микшер) в last_volume попадать не должны.
            self._user_value = int(round(value))
            self._schedule_save()

    def _sync_with_system(self) -> None:
        """Громкость могли изменить вне панели — догоняем отображение."""
        if self._dragging or not self.isVisible():
            return
        system = self._backend.get_master_volume()
        if system is None or abs(system - self._value) < 1.0:
            return
        self._apply(float(system), apply_system=False, user=False)

    # ------------------------------------------------------------------
    #  Сохранение last_volume в settings.ini
    # ------------------------------------------------------------------

    def _schedule_save(self) -> None:
        self._save_timer.start()

    def _save_now(self) -> None:
        """Записать last_volume (Settings.save тихо переживает ошибки)."""
        self._save_timer.stop()
        if self._settings is None or self._user_value is None:
            return
        self._settings.last_volume = self._user_value
        self._user_value = None
        self._settings.save()

    # ------------------------------------------------------------------
    #  Геометрия строки
    # ------------------------------------------------------------------

    def _track_rect(self) -> QRectF:
        """Трек-пилюля: слева отступ под шарик, справа — зона подписи."""
        pad = T.VOL_KNOB_SIZE / 2.0 + 1.0
        right_edge = float(self.width()) - (T.VOL_TEXT_W + T.VOL_TEXT_GAP)
        width = max(16.0, right_edge - pad)
        top = (float(self.height()) - T.VOL_TRACK_H) / 2.0
        return QRectF(pad, top, width, float(T.VOL_TRACK_H))

    def _value_at(self, x: float) -> float:
        """Процент по x-координате внутри трека (клип 0..100)."""
        track = self._track_rect()
        if track.width() <= 0.0:
            return self._value
        ratio = (x - track.left()) / track.width()
        return max(0.0, min(100.0, ratio * 100.0))

    # ------------------------------------------------------------------
    #  Мышь: drag, клик по треку, колесо
    # ------------------------------------------------------------------

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            # Клик по треку — прыжок к значению и сразу начало drag.
            self._dragging = True
            self._apply(
                self._value_at(event.position().x()),
                apply_system=True,
                user=True,
            )
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._dragging:
            self._apply(
                self._value_at(event.position().x()),
                apply_system=True,
                user=True,
            )
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._dragging = False
            # Перетаскивание закончилось — фиксируем last_volume сразу.
            self._save_now()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:
        # Колесо над строкой: ±5% на «щелчок» (120 единиц дельты).
        delta = event.angleDelta().y()
        if delta == 0:
            event.ignore()
            return
        steps = delta / 120.0
        self._apply(
            self._value + steps * T.VOL_WHEEL_STEP,
            apply_system=True,
            user=True,
        )
        event.accept()

    # ------------------------------------------------------------------
    #  Отрисовка (только QPainter, без PNG)
    # ------------------------------------------------------------------

    def paintEvent(self, event) -> None:  # noqa: ANN001 — стандартная сигнатура Qt
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        track = self._track_rect()
        radius = float(T.VOL_TRACK_RADIUS)
        value = max(0.0, min(100.0, self._value))

        # Трек: пилюля #2A2A30, высота 6 px, скругление 3 px.
        track_path = QPainterPath()
        track_path.addRoundedRect(track, radius, radius)
        painter.fillPath(track_path, QColor(T.VOL_TRACK_BG))

        # Заполнение: градиент #A78BFA → #EF4444, когда громкость > 80%.
        if value > 0.0:
            fill_width = max(track.height(), track.width() * value / 100.0)
            fill_rect = QRectF(track.left(), track.top(), fill_width, track.height())
            gradient = QLinearGradient(track.left(), 0.0, track.right(), 0.0)
            gradient.setColorAt(0.0, QColor(T.VOL_FILL_LOW))
            if value > T.VOL_HIGH_PERCENT:
                gradient.setColorAt(1.0, QColor(T.VOL_FILL_HIGH))
            else:
                # До порога красный не показываем — чуть светлее фиолетового.
                gradient.setColorAt(1.0, QColor(T.VOL_FILL_LOW).lighter(118))
            fill_path = QPainterPath()
            fill_path.addRoundedRect(fill_rect, radius, radius)
            painter.fillPath(fill_path, gradient)

        # Шарик: круг #E0E0E0 12 px с мягкой тенью (радиальный градиент).
        knob_radius = T.VOL_KNOB_SIZE / 2.0
        center = QPointF(
            track.left() + track.width() * value / 100.0,
            track.center().y(),
        )
        shadow_radius = knob_radius * 2.0
        shadow_center = center + QPointF(0.0, 1.0)
        shadow = QRadialGradient(shadow_center, shadow_radius)
        shadow.setColorAt(
            knob_radius / shadow_radius,
            QColor(0, 0, 0, int(255 * T.VOL_KNOB_SHADOW_ALPHA)),
        )
        shadow.setColorAt(1.0, QColor(0, 0, 0, 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(shadow))
        painter.drawEllipse(shadow_center, shadow_radius, shadow_radius)
        painter.setBrush(QColor(T.VOL_KNOB))
        painter.drawEllipse(center, knob_radius, knob_radius)

        # Подпись «🔊 N%» справа: 12 px, #E0E0E0.
        painter.setFont(self._font)
        painter.setPen(QPen(QColor(T.VOL_TEXT)))
        painter.drawText(
            QRectF(
                float(self.width()) - T.VOL_TEXT_W,
                0.0,
                float(T.VOL_TEXT_W),
                float(self.height()),
            ),
            int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
            f"\U0001F50A {int(round(value))}%",
        )
        painter.end()
