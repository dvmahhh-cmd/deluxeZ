"""Zdelux Terminal (v1.1) — фирменный терминал deluxeZ.

Отдельное плавающее окно без системных рамок: своя шапка с кнопками,
внутри — QPlainTextEdit с PowerShell-бэкендом (subprocess.Popen,
-NoProfile -Command). Каждая команда — отдельный процесс: состояние
оболочки не копится, зато вывод перехватывается полностью и сразу.

Оформление — по STYLE.md и блоку TERM_* в theme.py: графит #1e1e24,
текст #e0e0e0, моноширинный шрифт 13 px, промпт «❯» фиолетовый #a78bfa,
ошибки красные #ef4444 с префиксом [ERROR]. Иконка терминала рисуется
QPainter (рамка-экран + строка промпта + курсор), никаких PNG.

История команд (стрелки вверх/вниз) живёт в settings.ini строками
term_history=... и переживает перезапуск.
"""

from __future__ import annotations

import subprocess

from PySide6.QtCore import QRectF, Qt, QThread, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QPainter,
    QPen,
    QTextCharFormat,
    QTextCursor,
)
from PySide6.QtWidgets import (
    QApplication,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

import settings as S
import theme as T

# Метка строки «Быстрого доступа»: не путь для os.startfile, а команда
# показать/скрыть окно терминала.
TERMINAL_TARGET = "::terminal"


def terminal_font() -> QFont:
    """JetBrains Mono, если установлен, иначе Consolas; 13 px по ТЗ."""
    families = set(QFontDatabase.families())
    name = next((f for f in T.TERM_FONT_FAMILIES if f in families), "Consolas")
    f = QFont(name)
    f.setPixelSize(T.TERM_FONT_SIZE)
    return f


def paint_terminal_glyph(painter: QPainter, rect: QRectF, tint: str) -> None:
    """Иконка терминала: рамка-экран, строка-промпт и курсор. Только QPainter."""
    side = min(rect.width(), rect.height())
    if side < 4.0:
        return
    x = rect.center().x() - side / 2.0
    y = rect.top() + (rect.height() - side) / 2.0

    painter.save()
    pen = QPen(QColor(tint))
    pen.setWidthF(1.5)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    # Рамка-экран со скруглением.
    screen = QRectF(x + side * 0.04, y + side * 0.10, side * 0.92, side * 0.74)
    painter.drawRoundedRect(screen, side * 0.14, side * 0.14)
    # Строка-промпт «>» внутри экрана.
    painter.drawLine(
        screen.left() + side * 0.18, screen.top() + side * 0.22,
        screen.left() + side * 0.34, screen.top() + side * 0.36,
    )
    painter.drawLine(
        screen.left() + side * 0.34, screen.top() + side * 0.36,
        screen.left() + side * 0.18, screen.top() + side * 0.50,
    )
    # Курсор-подчёркивание рядом.
    painter.drawLine(
        screen.left() + side * 0.42, screen.top() + side * 0.50,
        screen.left() + side * 0.62, screen.top() + side * 0.50,
    )
    painter.restore()


class _Reader(QThread):
    """Читает поток процесса (stdout/stderr) и отдаёт строками в виджет."""

    chunk = Signal(str)

    def __init__(self, stream, parent=None) -> None:
        super().__init__(parent)
        self._stream = stream
        self._buf = ""

    def run(self) -> None:  # noqa: D102 — поток живёт, пока живёт процесс
        try:
            while True:
                data = self._stream.readline()
                if not data:
                    break
                self._buf += data.decode("utf-8", errors="replace")
                *lines, self._buf = self._buf.split("\n")
                for line in lines:
                    self.chunk.emit(line.rstrip("\r"))
            if self._buf:
                self.chunk.emit(self._buf)
        except (OSError, ValueError):
            pass  # поток закрылся вместе с процессом — это нормальный выход


class _TerminalView(QPlainTextEdit):
    """Поле вывода и ввода: само печатает символы, само листает историю.

    readOnly=True защищает историю вывода от правки, поэтому каждый
    печатный символ вставляем руками — как в настоящем терминале.
    """

    def __init__(self, owner: "ZdeluxTerminalWindow", parent: QWidget) -> None:
        super().__init__(parent)
        self._owner = owner
        self.setReadOnly(True)
        self.setFrameShape(QPlainTextEdit.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.setUndoRedoEnabled(False)
        self.setFont(terminal_font())
        self.setStyleSheet(
            f"QPlainTextEdit {{ background: {T.TERM_BG}; color: {T.TERM_TEXT};"
            f" border: none; padding: 8px 10px; selection-background-color:"
            f" {T.TERM_PROMPT}; }}"
        )

    # ---- клавиатура ------------------------------------------------------

    def keyPressEvent(self, event) -> None:
        key = event.key()
        modifiers = event.modifiers()
        owner = self._owner

        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            owner.on_enter()
            return
        if key == Qt.Key.Key_Up:
            owner.history_step(-1)
            return
        if key == Qt.Key.Key_Down:
            owner.history_step(1)
            return
        if key == Qt.Key.Key_Backspace:
            owner.backspace()
            return
        if key == Qt.Key.Key_Escape:
            owner.on_escape()
            return
        if key == Qt.Key.Key_C and modifiers & Qt.KeyboardModifier.ControlModifier:
            owner.copy_or_cancel()
            return
        if key == Qt.Key.Key_V and modifiers & Qt.KeyboardModifier.ControlModifier:
            owner.paste_clipboard()
            return
        if key in (
            Qt.Key.Key_Left, Qt.Key.Key_Right,
            Qt.Key.Key_Home, Qt.Key.Key_End,
        ):
            super().keyPressEvent(event)   # курсор в пределах строки ввода
            owner.track_input()
            return

        text = event.text()
        # Печатные символы (исключаем управлящие и служебные).
        if len(text) == 1 and text.isprintable():
            owner.insert_char(text)
            return
        super().keyPressEvent(event)


class _TitleBar(QWidget):
    """Кастомная шапка: иконка, название, кнопки свернуть/закрыть и драг."""

    def __init__(self, owner: "ZdeluxTerminalWindow") -> None:
        super().__init__(owner)
        self._owner = owner
        self._drag_offset = None
        self.setFixedHeight(T.TERM_HEADER_H)
        self.setCursor(Qt.CursorShape.SizeAllCursor)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.fillRect(self.rect(), QColor(T.TERM_HEADER_BG))

        # Иконка терминала слева.
        pad = 10
        side = float(T.TERM_HEADER_H - 16)

        paint_terminal_glyph(
            painter,
            QRectF(pad, (self.height() - side) / 2.0, side, side),
            T.TERM_PROMPT,
        )

        # Название.
        painter.setFont(terminal_font())
        painter.setPen(QColor(T.TERM_TEXT))
        painter.drawText(
            QRectF(pad + side + 8, 0, self.width() - 120, self.height()),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            "Zdelux Terminal",
        )
        # Тонкая линия снизу — граница шапки и вывода.
        painter.fillRect(
            0, self.height() - 1, self.width(), 1, QColor(T.TERM_DIVIDER)
        )
        painter.end()

    # ---- перетаскивание окна за шапку ------------------------------------

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = (
                event.globalPosition().toPoint()
                - self._owner.frameGeometry().topLeft()
            )
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._drag_offset is not None:
            self._owner.move(event.globalPosition().toPoint() - self._drag_offset)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self._drag_offset = None
        super().mouseReleaseEvent(event)


class _HeaderButton(QWidget):
    """Кнопка шапки: глиф «–» или «✕» рисуем линиями QPainter (без PNG)."""

    def __init__(self, glyph: str, parent: QWidget) -> None:
        super().__init__(parent)
        self._glyph = glyph          # "minimize" | "close"
        self._hover = False
        self.setFixedSize(34, T.TERM_HEADER_H)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def enterEvent(self, event) -> None:
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:
        from PySide6.QtCore import QPointF

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if self._hover:
            painter.fillRect(self.rect(), QColor(T.TERM_HEADER_HOVER))

        pen = QPen(QColor(T.TERM_TEXT_MUTED))
        pen.setWidthF(1.4)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)

        cx = self.width() / 2.0
        cy = self.height() / 2.0
        if self._glyph == "minimize":
            # Горизонтальная черта «–».
            painter.drawLine(QPointF(cx - 5, cy), QPointF(cx + 5, cy))
        else:
            # Крестик «✕» двумя линиями.
            painter.drawLine(QPointF(cx - 4, cy - 4), QPointF(cx + 4, cy + 4))
            painter.drawLine(QPointF(cx - 4, cy + 4), QPointF(cx + 4, cy - 4))
        painter.end()


class ZdeluxTerminalWindow(QWidget):
    """Плавающее окно терминала: без рамок, поверх всех окон."""

    PROMPT = "❯ "

    def __init__(self, settings) -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint,
        )
        self.setWindowTitle("Zdelux Terminal")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
        self.setStyleSheet(f"background: {T.TERM_BG};")
        self.settings = settings

        # --- состояние ввода и истории ---
        self._history: list[str] = list(settings.terminal_history)
        self._history_index: int = len(self._history)
        self._input: str = ""
        self._running: bool = False

        # --- процесс и потоки вывода ---
        self._proc: subprocess.Popen[bytes] | None = None
        self._readers: list[_Reader] = []

        # --- разметка: шапка + поле ---
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._header = _TitleBar(self)
        layout.addWidget(self._header)

        # Кнопки шапки: обработчики кликов навешиваем через mouseRelease —
        # у QWidget нет сигнала clicked.
        self._min_btn = _HeaderButton("minimize", self._header)
        self._min_btn.move(self.width() - 68, 0)
        self._min_btn.mouseReleaseEvent = self._on_min_click  # type: ignore[method-assign]
        self._close_btn = _HeaderButton("close", self._header)
        self._close_btn.move(self.width() - 34, 0)
        self._close_btn.mouseReleaseEvent = self._on_close_click  # type: ignore[method-assign]

        self._view = _TerminalView(self, self)
        layout.addWidget(self._view)

        self.resize(T.TERM_WIDTH, T.TERM_HEIGHT)

        # Форматы текста: обычный, промпт, ошибка.
        self._fmt_base = QTextCharFormat()
        self._fmt_base.setForeground(QColor(T.TERM_TEXT))
        self._fmt_prompt = QTextCharFormat()
        self._fmt_prompt.setForeground(QColor(T.TERM_PROMPT))
        self._fmt_prompt.setFontWeight(QFont.Weight.Bold)
        self._fmt_error = QTextCharFormat()
        self._fmt_error.setForeground(QColor(T.TERM_ERROR))

        # Приветствие и первый промпт.
        self._append(
            "Zdelux Terminal · PowerShell · Ctrl+Alt+T — скрыть, Esc — закрыть",
            self._fmt_base,
        )
        self.prompt()

    # ------------------------------------------------------------------
    #  Шапка: кнопки
    # ------------------------------------------------------------------

    def _on_min_click(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.showMinimized()

    def _on_close_click(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.hide()

    def resizeEvent(self, event) -> None:
        # Кнопки шапки прижаты к правому краю при любом размере окна.
        self._min_btn.move(self.width() - 68, 0)
        self._close_btn.move(self.width() - 34, 0)
        super().resizeEvent(event)

    # ------------------------------------------------------------------
    #  Вывод текста
    # ------------------------------------------------------------------

    def _append(self, text: str, fmt: QTextCharFormat) -> None:
        """Дописать строку в конец документа и прокрутить вниз."""
        cursor = self._view.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertBlock()
        cursor.setCharFormat(fmt)
        cursor.insertText(text)
        self._view.setTextCursor(cursor)
        self._view.ensureCursorVisible()

    def prompt(self) -> None:
        """Новая строка ввода: фиолетовый «❯ » и белый курсор после него."""
        cursor = self._view.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertBlock()
        cursor.setCharFormat(self._fmt_prompt)
        cursor.insertText("❯ ")
        cursor.setCharFormat(self._fmt_base)
        self._view.setTextCursor(cursor)
        self._view.ensureCursorVisible()
        self._input = ""

    # ------------------------------------------------------------------
    #  Ввод с клавиатуры (вызывается из _TerminalView)
    # ------------------------------------------------------------------

    def _input_start(self) -> int:
        """Позиция первого символа ввода: начало последней строки + «❯ »."""
        block = self._view.document().lastBlock()
        return block.position() + len(self.PROMPT)

    def insert_char(self, ch: str) -> None:
        cursor = self._view.textCursor()
        # Печатаем только в последней строке: из истории курсор убираем.
        if cursor.block().blockNumber() != self._view.document().blockCount() - 1:
            cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.setCharFormat(self._fmt_base)
        cursor.insertText(ch)
        self._view.setTextCursor(cursor)
        self.track_input()

    def backspace(self) -> None:
        cursor = self._view.textCursor()
        last = self._view.document().blockCount() - 1
        if cursor.block().blockNumber() != last or cursor.positionInBlock() <= 2:
            return  # не трогаем промпт и предыдущие строки
        cursor.deletePreviousChar()
        self._view.setTextCursor(cursor)
        self.track_input()

    def paste_clipboard(self) -> None:
        text = QApplication.clipboard().text()
        if not text:
            return
        for ch in text.replace("\r", ""):
            if ch == "\n":
                self.on_enter()
            elif ch.isprintable():
                self.insert_char(ch)

    def track_input(self) -> None:
        """Синхронизировать self._input с текстом после «❯ » последней строки."""
        last_text = self._view.document().lastBlock().text()
        self._input = last_text[2:] if last_text.startswith("❯ ") else ""

    # ------------------------------------------------------------------
    #  История команд
    # ------------------------------------------------------------------

    def history_step(self, delta: int) -> None:
        """Листать историю: -1 — назад (старее), +1 — вперёд (новее)."""
        if not self._history:
            return
        new_index = self._history_index + delta
        if new_index == len(self._history):
            new_input = ""
        elif 0 <= new_index < len(self._history):
            new_input = self._history[new_index]
        else:
            return
        self._history_index = new_index

        # Заменяем текст ввода в последней строке целиком.
        cursor = self._view.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        start = self._input_start()
        cursor.setPosition(max(start, 0))
        cursor.movePosition(
            QTextCursor.MoveOperation.End, QTextCursor.MoveMode.KeepAnchor
        )
        cursor.setCharFormat(self._fmt_base)
        cursor.insertText(new_input)
        self._view.setTextCursor(cursor)
        self.track_input()

    def _remember(self, cmd: str) -> None:
        cmd = cmd.strip()
        if not cmd:
            return
        if self._history and self._history[-1] == cmd:
            self._history_index = len(self._history)
            return
        self._history.append(cmd)
        del self._history[:-50]          # храним последние 50 команд
        self._history_index = len(self._history)
        self.settings.save_terminal_history(self._history)

    # ------------------------------------------------------------------
    #  Выполнение команд
    # ------------------------------------------------------------------

    def on_enter(self) -> None:
        """Enter: выполнить текущую строку ввода."""
        if self._running:
            return                        # одна команда за раз
        cmd = self._input
        self.track_input()
        cmd = self._input
        self._remember(cmd)
        self._history_index = len(self._history)
        if not cmd.strip():
            self.prompt()
            return
        if not self.execute_command(cmd):
            self.prompt()                 # процесс не стартовал — новый промпт

    def execute_command(self, cmd: str) -> bool:
        """Запустить `powershell -NoProfile -Command cmd`, вывод — в виджет."""
        if self._running:
            return False
        try:
            self._proc = subprocess.Popen(
                ["powershell.exe", "-NoProfile", "-Command", cmd],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=None,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError as exc:
            self._append(f"[ERROR] не удалось запустить PowerShell: {exc}",
                         self._fmt_error)
            self._proc = None
            return False

        self._running = True
        self._readers = []
        self._readers_done = 0
        for stream, fmt in (
            (self._proc.stdout, self._fmt_base),
            (self._proc.stderr, self._fmt_error),
        ):
            reader = _Reader(stream, self)
            reader.chunk.connect(lambda line, f=fmt: self._append(line, f))
            reader.finished.connect(self._on_reader_done)
            self._readers.append(reader)
            reader.start()
        return True

    def _on_reader_done(self) -> None:
        """Считаем завершившиеся потоки; когда все дочитали — гасим команду.

        isRunning() в момент finished() может ещё быть True (гонка Qt),
        поэтому считаем сигналы, а не опрашиваем состояние потоков.
        """
        if not self._running:
            return  # finished приходит от двух потоков — промпт рисуем один раз
        self._readers_done += 1
        if self._readers_done < len(self._readers):
            return
        self._finish_command()

    def _finish_command(self) -> None:
        """Процесс может ещё гаснуть после EOF труб — повторяем проверку."""
        if not self._running:
            return
        proc = self._proc
        if proc is not None and proc.poll() is None:
            QTimer.singleShot(50, self._finish_command)
            return
        self._running = False
        if proc is not None and proc.returncode not in (0, None):
            self._append(f"[ERROR] код завершения: {proc.returncode}",
                         self._fmt_error)
        self._proc = None
        self.prompt()

    def copy_or_cancel(self) -> None:
        """Ctrl+C: копировать выделение, а если его нет — прервать команду."""
        cursor = self._view.textCursor()
        if cursor.hasSelection():
            self._view.copy()
            return
        if self._proc is not None and self._proc.poll() is None:
            self._proc.terminate()
            self._append("[ERROR] команда прервана (Ctrl+C)", self._fmt_error)

    def on_escape(self) -> None:
        """Esc: скрыть окно (процесс доживёт в фоне и допишет вывод)."""
        self.hide()

    # ------------------------------------------------------------------
    #  Жизненный цикл
    # ------------------------------------------------------------------

    def toggle(self) -> None:
        """Показать/скрыть окно (для хоткея Ctrl+Alt+T и кнопки панели)."""
        if self.isVisible():
            self.hide()
        else:
            self.show()
            self.raise_()
            self._view.setFocus()
            self._view.setTextCursor(self._view.textCursor())

    def closeEvent(self, event) -> None:
        # Сохраняем историю и гасим процесс, если окно закрывают совсем.
        self.settings.save_terminal_history(self._history)
        if self._proc is not None and self._proc.poll() is None:
            self._proc.terminate()
        super().closeEvent(event)

    def shutdown(self) -> None:
        """Вызывается при выходе приложения: гасим процесс и потоки-читатели."""
        self.settings.save_terminal_history(self._history)
        if self._proc is not None and self._proc.poll() is None:
            self._proc.terminate()
        self._proc = None
        for reader in self._readers:
            # Поток дочитывает сам, когда процесс закрыл stdout/stderr;
            # ждём недолго, чтобы не держать приложение на выходе.
            if reader.isRunning():
                reader.wait(200)
        self._readers.clear()
        self._running = False
