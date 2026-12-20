"""ЛР3: внутренняя валюта (кредиты) и книга учёта при доке (escrow биржи).

Кредиты — не деньги, а внутренние права на приоритет: ими оплачиваются
уступки очереди и компенсации при вытеснении. Штрафы уходят в фонд биржи,
поэтому экономика остаётся замкнутой: сумма всех счетов постоянна (I9).
"""
from __future__ import annotations

FUND = "fund"


def gini(xs):
    xs = sorted(xs)
    n, s = len(xs), sum(xs)
    if n == 0 or s == 0:
        return 0.0
    return (2 * sum((i + 1) * x for i, x in enumerate(xs)) - (n + 1) * s) / (n * s)


class Ledger:
    def __init__(self, init: float = 100.0, debt_limit: float = 50.0):
        self.b = {}
        self.init = float(init)
        self.debt_limit = float(debt_limit)
        self.turnover = 0.0
        self.n_transfers = 0
        self.fines = 0.0

    def open(self, ids):
        for i in ids:
            self.b.setdefault(i, self.init)

    def open_fund(self):
        self.b.setdefault(FUND, 0.0)

    def balance(self, cid):
        return self.b.get(cid, 0.0 if cid == FUND else self.init)

    def can_pay(self, cid, amount):
        return self.balance(cid) - amount >= -self.debt_limit

    def transfer(self, src, dst, amount):
        """Атомарный перевод; False, если плательщик не проходит по лимиту долга."""
        amount = round(float(amount), 2)
        if amount <= 0 or src == dst or not self.can_pay(src, amount):
            return False
        self.b[src] = round(self.balance(src) - amount, 2)
        self.b[dst] = round(self.balance(dst) + amount, 2)
        self.turnover = round(self.turnover + amount, 2)
        self.n_transfers += 1
        return True

    def fine(self, cid, amount):
        """Штраф в фонд биржи (не больше, чем позволяет лимит долга)."""
        self.open_fund()
        amount = round(min(float(amount), max(0.0, self.balance(cid) + self.debt_limit)), 2)
        if amount <= 0:
            return 0.0
        self.b[cid] = round(self.balance(cid) - amount, 2)
        self.b[FUND] = round(self.balance(FUND) + amount, 2)
        self.fines = round(self.fines + amount, 2)
        return amount

    def total(self):
        return round(sum(self.b.values()), 2)

    def expected_total(self):
        n = len([k for k in self.b if k != FUND])
        return round(self.init * n, 2)