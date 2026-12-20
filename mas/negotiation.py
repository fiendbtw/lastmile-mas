"""ЛР3: протокол переговоров «уступи позицию в очереди за компенсацию».

Модель торга — поочерёдные предложения (alternating offers, Рубинштейн):
покупатель (challenger) и продавец (holder) обмениваются предложениями цены
в кредитах, каждый со своей ПРИВАТНОЙ резервной ценой и тактикой уступок.
Резервная цена = стоимость ожидания одного лишнего цикла погрузки:
    wait_cost = penalty * (P(просрочка | +load) - P(просрочка | сейчас)) + time_value * load
где P — сглаженная (логистическая) оценка риска просрочки с неопределённостью sigma.
Зона соглашения (ZOPA) непуста <=> wait_cost(challenger) > wait_cost(holder):
обмен эффективен ровно тогда, когда ожидающий теряет больше уступающего.
"""
from __future__ import annotations

import math

PROTOCOL = "neg"
PRIORITY_W = {"critical": 3.0, "normal": 1.0, "low": 0.5}


def late_risk(finish, deadline, sigma):
    """Сглаженная вероятность просрочки: 0.5 ровно на дедлайне."""
    x = (finish - deadline) / max(sigma, 1e-6)
    if x > 40:
        return 1.0
    if x < -40:
        return 0.0
    return 1.0 / (1.0 + math.exp(-x))


def wait_cost(penalty, finish_now, deadline, sigma, load_time, time_value):
    """Приватная резервная цена: во что обходится один лишний цикл ожидания."""
    dp = (late_risk(finish_now + load_time, deadline, sigma)
          - late_risk(finish_now, deadline, sigma))
    return round(penalty * dp + time_value * load_time, 2)


def concession(tactic, r, rounds):
    """Доля пути от стартовой позиции к резервной цене (0..1)."""
    f = min(1.0, max(0.0, r / max(1, rounds)))
    if tactic == "boulware":       # держит позицию, уступает в самом конце
        return f ** 2.5
    if tactic == "conceder":       # уступает сразу
        return 1.0 - (1.0 - f) ** 2.5
    return f                       # linear


def buyer_offer(reservation, r, rounds, tactic, budget, open_frac=0.25):
    """Покупатель: старт с доли своей оценки, подъём к резервной цене."""
    start = open_frac * reservation
    price = start + (reservation - start) * concession(tactic, r, rounds)
    return round(max(0.0, min(price, budget)), 2)


def seller_ask(reservation, r, rounds, tactic, margin=0.8):
    """Продавец: старт с (1+margin)*оценки, спуск к резервной цене."""
    start = reservation * (1.0 + margin)
    return round(start - (start - reservation) * concession(tactic, r, rounds), 2)


def rule_key(entry, now, cfg):
    """Правило приоритезации арбитра: меньше ключ — раньше слот.

    smart: фильтр выполнимости + срочность, взвешенная приоритетом и репутацией
    (rep_weight=0 — репутация не влияет, как в шаге 2).
    """
    finish = now + cfg.load_time + entry["travel"]
    slack = entry["deadline"] - finish
    if cfg.arbiter_rule == "edf":
        return (0, entry["deadline"])
    if cfg.arbiter_rule == "laxity":
        return (0, slack)
    w = PRIORITY_W.get(entry["priority"], 1.0)
    w *= 1.0 + cfg.rep_weight * (entry.get("rep", 0.5) - 0.5)
    return (1 if slack < 0 else 0, slack / max(w, 0.1))


def entry_wait_cost(entry, now, cfg):
    """Оценка арбитра (по заявленным данным) + старение прав за время в очереди."""
    finish = now + cfg.load_time + entry["travel"]
    return round(wait_cost(entry["penalty"], finish, entry["deadline"],
                           cfg.risk_sigma, cfg.load_time, cfg.time_value)
                 + cfg.neg_aging * max(0.0, now - entry["ts"]), 2)