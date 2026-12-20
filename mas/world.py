"""Конфигурация мира и общие примитивы."""
from __future__ import annotations
from dataclasses import dataclass


def manhattan(a, b) -> float:
    return abs(a[0] - b[0]) + abs(a[1] - b[1])


PRIORITY_RANK = {"critical": 0, "normal": 1, "low": 2}


@dataclass
class Config:
    seed: int = 42
    grid: int = 24                 # город: сетка grid x grid
    n_couriers: int = 6
    dock_slots: int = 2            # дефицитный ресурс (ЛР3)
    n_orders: int = 60
    order_rate: float = 1 / 12.0   # пуассоновский поток, заказов/сек
    horizon: float = 7200.0        # предохранитель для headless
    load_time: float = 20.0        # длительность погрузки в слоте
    latency: float = 0.5           # задержка доставки сообщений
    bid_timeout: float = 3.0       # окно сбора заявок CNP
    eta_timeout: float = 1.0       # ожидание ответа сервиса ETA (ЛР4)
    mechanism: str = "cnp"         # "central" | "cnp" | "ssi" | "batch" (ЛР2)
    batch_window: float = 5.0      # ЛР2: окно накопления пакета для batch
    selfish: bool = False          # эгоистичные курьеры (ЛР3)
    cost_per_cell: float = 0.35    # денежная стоимость пути курьера
    grace: float = 15.0            # запас watchdog'а дока

    @property
    def depot(self):
        return (self.grid // 2, self.grid // 2)