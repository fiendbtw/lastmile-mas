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
    selfish: bool = False          # эгоистичные курьеры (ЛР1/ЛР2: все)
    cost_per_cell: float = 0.35    # денежная стоимость пути курьера
    grace: float = 15.0            # запас watchdog'а дока
    # ---- ЛР3: конфликт за док, переговоры, арбитраж, кредиты ----
    dock_mechanism: str = "fifo"   # "fifo" (ЛР1) | "arbiter" | "market"
    arbiter_rule: str = "smart"    # "edf" | "laxity" | "smart"
    rights: str = "fifo"           # ЛР3/E2: начальные права на очередь: fifo|random|reputation
    neg_rounds: int = 4            # максимум раундов торга
    neg_tactic: str = "linear"     # "boulware" | "conceder" | "linear"
    credits_init: float = 100.0    # начальный бюджет кредитов у каждого курьера
    debt_limit: float = 50.0       # предел долга (отрицательного баланса)
    time_value: float = 0.05       # ценность секунды простоя, кредитов/с
    risk_sigma: float = 15.0       # неопределённость времени доставки, с
    neg_aging: float = 0.0         # старение прав: кредитов/с ожидания в очереди
    neg_gate: str = "value"        # когда открывать торг: "rule" | "value"
    deadline_k: float = 2.2        # множитель расстояния в дедлайне (ЛР2: 2.2)
    deadline_slack: tuple = (120.0, 360.0)   # запас дедлайна, с (ЛР2: 120..360)
    # ---- ЛР3: конфликт интересов, репутация, санкции ----
    selfish_model: str = "lr1"     # "lr1" (как в ЛР1/ЛР2) | "lr3" (калиброванная)
    selfish_share: float = 0.0     # доля эгоистов (первые k курьеров)
    selfish_theta: float = 8.0     # базовая резервная полезность эгоиста
    cost_spread: float = 0.6       # разброс себестоимости клетки между курьерами
    seller_margin: float = 0.8     # наценка продавца в торге (эгоист ×1.8)
    buyer_open: float = 0.25       # стартовая доля оценки покупателя (эгоист ×0.4)
    rep_weight: float = 0.0        # вес репутации в правиле арбитра
    rep_gate: float = 0.0          # минимальная репутация для выкупа приоритета
    rep_alpha: float = 0.2         # сглаживание репутации (EWMA) = скорость реабилитации
    rep_penalty: float = 0.35      # падение репутации за инцидент
    sanction_credits: float = 0.0  # штраф в кредитах за дефолт/удержание слота
    sanction_cooldown: float = 0.0    # бан на выкуп приоритета, с
    default_every: int = 0         # каждый k-й выкуп эгоиста срывается (0 = выкл)
    # ---- ЛР3: защита от голодания «непопулярных» заказов ----
    starve_guard: bool = True      # включать отвод отказавшихся + эскалацию (surge)
    refuse_cooldown: float = 30.0  # отвод курьера по заказу после отказа «невыгодно», с
    refuse_round: int = 6          # столько отказов по заказу → надбавка
    surge_after: float = 90.0      # столько секунд ожидания → надбавка (страховка)
    subsidy_step: float = 5.0      # шаг надбавки к вознаграждению
    subsidy_max: float = 60.0      # потолок надбавки на заказ

    @property
    def depot(self):
        return (self.grid // 2, self.grid // 2)