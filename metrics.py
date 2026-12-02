"""Сбор метрик: CPU, GPU, RAM, сеть. Слой отображения сюда не лезет."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import time
from dataclasses import dataclass

import psutil


@dataclass
class Metrics:
    cpu: float = 0.0
    gpu: float = 0.0
    ram: float = 0.0
    net: float = 0.0            # байт/с

    cpu_ok: bool = True
    gpu_ok: bool = True
    net_ok: bool = True

    ram_used_gb: float = 0.0
    ram_total_gb: float = 0.0


# ---------------------------------------------------------------------------
#  GPU через PDH (Performance Data Helper): тот же источник, что у диспетчера
#  задач. Без внешних зависимостей и без прав администратора.
# ---------------------------------------------------------------------------

PDH_FMT_DOUBLE = 0x00000200
PDH_FMT_NOCAP100 = 0x00008000

PDH_MORE_DATA = 0x800007D2
ERROR_SUCCESS = 0


class PDH_FMT_COUNTERVALUE_ITEM_DOUBLE(ctypes.Structure):
    _fields_ = [
        ("szName", ctypes.c_wchar_p),
        ("status", ctypes.c_uint),
        ("value", ctypes.c_double),
    ]


class _PdhError(RuntimeError):
    pass


class GpuReader:
    """Средняя загрузка 3D-движка GPU, как в диспетчере задач."""

    _paths = (
        r"\GPU Engine(*engtype_3D)\Utilization Percentage",
        r"\GPU Engine(*)\Utilization Percentage",
    )

    def __init__(self) -> None:
        self._pdh = ctypes.WinDLL("pdh.dll")
        self._query = ctypes.c_void_p()
        self._counter = ctypes.c_void_p()
        self._ok = False
        self._start()

    def _start(self) -> None:
        pdh = self._pdh
        # !!! Без явных restype ctypes принимает возвращаемое значение как int
        # и режет 32-битный статус. PDH_MORE_DATA = 0x800007D2 не влезает —
        # становится отрицательным, и «нужно больше данных» теряется.
        # Дальше мы ищем «>= 0» и получаем вечный None, хотя данных полно.
        pdh.PdhOpenQueryW.restype = ctypes.c_uint32
        pdh.PdhAddEnglishCounterW.restype = ctypes.c_uint32
        pdh.PdhCollectQueryData.restype = ctypes.c_uint32
        pdh.PdhGetFormattedCounterArrayW.restype = ctypes.c_uint32
        pdh.PdhCloseQuery.restype = ctypes.c_uint32

        status = pdh.PdhOpenQueryW(None, None, ctypes.byref(self._query))
        if status != ERROR_SUCCESS:
            return

        for path in self._paths:
            counter = ctypes.c_void_p()
            if self._pdh.PdhAddEnglishCounterW(
                self._query, path, None, ctypes.byref(counter)
            ) == ERROR_SUCCESS:
                self._counter = counter
                self._ok = True
                break

        if self._ok:
            self._pdh.PdhCollectQueryData(self._query)

    @property
    def available(self) -> bool:
        return self._ok

    def sample(self) -> float | None:
        if not self._ok:
            return None

        pdh = self._pdh
        if pdh.PdhCollectQueryData(self._query) != ERROR_SUCCESS:
            self._ok = False
            return None

        size = ctypes.c_ulong(0)
        count = ctypes.c_ulong(0)
        status = pdh.PdhGetFormattedCounterArrayW(
            self._counter,
            PDH_FMT_DOUBLE | PDH_FMT_NOCAP100,
            ctypes.byref(size),
            ctypes.byref(count),
            None,
        )
        # «Нет данных» (первый замер) — тоже не ошибка, просто подождать.
        if status not in (ERROR_SUCCESS, PDH_MORE_DATA) or size.value == 0:
            return None

        buffer = ctypes.create_string_buffer(size.value)
        status = pdh.PdhGetFormattedCounterArrayW(
            self._counter,
            PDH_FMT_DOUBLE | PDH_FMT_NOCAP100,
            ctypes.byref(size),
            ctypes.byref(count),
            buffer,
        )
        if status != ERROR_SUCCESS:
            return None

        total = 0.0
        items = ctypes.cast(
            ctypes.addressof(buffer),
            ctypes.POINTER(PDH_FMT_COUNTERVALUE_ITEM_DOUBLE),
        )
        for i in range(count.value):
            total += float(items[i].value)

        return min(100.0, max(0.0, total))

    def close(self) -> None:
        if self._query.value:
            self._pdh.PdhCloseQuery(self._query)


class Sampler:
    """Собирает метрики. Вызывать sample() периодически, ~2 раза в секунду."""

    def __init__(self) -> None:
        self._gpu = GpuReader()
        self._gpu_ema: float | None = None
        self._net_prev = self._read_net_bytes()
        self._net_time = time.perf_counter()
        self._net_ema = 0.0

        # Первый вызов cpu_percent() возвращает 0 и запускает отсчёт.
        psutil.cpu_percent(interval=None)
        self._last = Metrics()

    # ---- сеть -------------------------------------------------------------

    @staticmethod
    def _read_net_bytes() -> int:
        total = 0
        try:
            stats = psutil.net_io_counters(pernic=True)
        except Exception:
            return 0
        for name, io in stats.items():
            if name.lower() in ("loopback pseudo-interface 1", "loopback"):
                continue
            total += io.bytes_recv
        return total

    # ---- RAM --------------------------------------------------------------

    @staticmethod
    def _read_ram() -> tuple[float, float, float]:
        mem = psutil.virtual_memory()
        total = mem.total / (1024 ** 3)
        used = mem.used / (1024 ** 3)
        pct = (used / total * 100.0) if total > 0 else 0.0
        return pct, used, total

    # ---- главный метод ----------------------------------------------------

    def sample(self) -> Metrics:
        m = Metrics()
        m.cpu = psutil.cpu_percent(interval=None)
        m.cpu_ok = True

        ram, used, total = self._read_ram()
        m.ram = ram
        m.ram_used_gb = used
        m.ram_total_gb = total

        gpu = self._gpu.sample()
        if gpu is None:
            m.gpu_ok = False
            m.gpu = self._last.gpu
        else:
            self._gpu_ema = gpu if self._gpu_ema is None else self._gpu_ema * 0.35 + gpu * 0.65
            m.gpu = self._gpu_ema

        now = time.perf_counter()
        dt = max(0.05, now - self._net_time)
        current = self._read_net_bytes()
        instant = max(0, current - self._net_prev) / dt
        self._net_ema = self._net_ema * 0.4 + instant * 0.6
        m.net = self._net_ema
        m.net_ok = True
        self._net_prev = current
        self._net_time = now

        self._last = m
        return m

    def close(self) -> None:
        self._gpu.close()
