"""Автоматическая проверка корректности МАС LastMile (запуск: python verify.py).

Проверки ЛР1 + новое в ЛР2:
  1. Детерминизм: один seed -> идентичные метрики (все 4 механизма).
  2. Полнота: все заказы доставлены, каждый ровно один раз (CONFIRM).
  3. Инварианты I2/I3: прямая проверка состояний + аудит Monitor.
  4. Отказоустойчивость: недоступность ETA -> fallback-заявки, все доставлены.
  5. Эгоистичные курьеры: завершение без нарушений.
  6. Свойство механизмов: CNP дороже по сообщениям, чем central.
  7. Венгерский алгоритм: совпадение с полным перебором на случайных матрицах.
  8. SSI: одновременно открыт не более одного аукциона.
  9. Batch: учёт обязательств исключает гонки назначения (races == 0).
"""
from __future__ import annotations

import itertools
import json
import random
from collections import Counter
from dataclasses import replace

from mas.sim import Simulation
from mas.world import Config
from mas.allocation import solve_assignment
from mas.agents.dispatcher import MECHANISMS

FAILS: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))
    if not ok:
        FAILS.append(name)


def run(cfg: Config, env_up: bool = True):
    sim = Simulation(cfg)
    sim.env.up = env_up
    confirms: Counter = Counter()
    degraded = 0

    def tap(m):
        nonlocal degraded
        if m.performative == "CONFIRM":
            confirms[m.content["oid"]] += 1
        elif m.performative == "PROPOSE" and m.content.get("degraded"):
            degraded += 1

    sim.engine.taps.append(tap)
    i3_ok, max_dock, max_auctions = True, 0, 0
    e = sim.engine
    while not sim.finished() and e.now < cfg.horizon:
        if not e.step():
            break
        max_dock = max(max_dock, len(sim.dock.busy))
        max_auctions = max(max_auctions, len(sim.dispatcher.auctions))
        held = [k.order["oid"] for k in sim.couriers if k.order]
        if len(held) != len(set(held)):
            i3_ok = False
    return sim, confirms, degraded, i3_ok, max_dock, max_auctions


def check_hungarian():
    rng = random.Random(123)
    cases = bad = 0
    for n in range(1, 5):
        for m in range(n, 6):
            for _ in range(25):
                a = [[rng.uniform(0, 100) for _ in range(m)] for _ in range(n)]
                pairs = solve_assignment(a)
                got = sum(a[i][j] for i, j in pairs)
                best = min(sum(a[i][p[i]] for i in range(n))
                           for p in itertools.permutations(range(m), n))
                cases += 1
                if len(pairs) != n or abs(got - best) > 1e-9:
                    bad += 1
    check("венгерский алгоритм == полный перебор", bad == 0,
          f"{cases} случайных матриц, ошибок: {bad}")


def main():
    check_hungarian()
    base = Config(n_orders=60)

    for mech in MECHANISMS:
        cfg = replace(base, mechanism=mech)
        a = run(cfg)[0].metrics()
        b = run(cfg)[0].metrics()
        check(f"детерминизм ({mech})",
              json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True))

    total = bad = 0
    for seed in (1, 7, 42):
        for mech in MECHANISMS:
            for n in (4, 6, 10):
                cfg = replace(base, seed=seed, mechanism=mech, n_couriers=n)
                sim, confirms, _, i3_ok, max_dock, max_auct = run(cfg)
                m = sim.metrics()
                ok = (m["undelivered"] == 0 and m["violations"] == 0 and i3_ok
                      and max_dock <= cfg.dock_slots
                      and all(v == 1 for v in confirms.values())
                      and len(confirms) == cfg.n_orders)
                if mech == "ssi":
                    ok = ok and max_auct <= 1
                if mech == "batch":
                    ok = ok and m["races"] == 0
                total += 1
                bad += (not ok)
                if not ok:
                    print("   problem:", seed, mech, n,
                          m["undelivered"], m["violations"], i3_ok, max_dock,
                          max_auct, m["races"])
    check(f"полнота + I2/I3 + одиночная доставка + свойства SSI/batch ({total} прогонов)",
          bad == 0, f"проблемных: {bad}")

    sim, confirms, degraded, i3_ok, *_ = run(replace(base, mechanism="cnp"), env_up=False)
    m = sim.metrics()
    check("отказ ETA: все доставлены", m["undelivered"] == 0 and m["violations"] == 0)
    check("отказ ETA: использован fallback", degraded > 0, f"degraded-заявок: {degraded}")

    sim, *_ = run(replace(base, mechanism="cnp", selfish=True))
    m = sim.metrics()
    check("эгоистичные курьеры: завершение без нарушений",
          m["undelivered"] == 0 and m["violations"] == 0)

    mc = run(replace(base, mechanism="central"))[0].metrics()["messages"]
    mk = run(replace(base, mechanism="cnp"))[0].metrics()["messages"]
    check("CNP дороже по сообщениям (ожидаемо)", mk > mc, f"central={mc}, cnp={mk}")

    print()
    if FAILS:
        print(f"ИТОГ: {len(FAILS)} проверок провалено: {FAILS}")
        raise SystemExit(1)
    print("ИТОГ: все проверки пройдены")


if __name__ == "__main__":
    main()