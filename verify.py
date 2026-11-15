"""Автоматическая проверка корректности МАС LastMile (запуск: python verify.py).

Проверки:
  1. Детерминизм: один seed -> идентичные метрики.
  2. Полнота: все заказы доставлены, каждый ровно один раз (CONFIRM).
  3. Инварианты I2/I3: прямая проверка состояний на каждом шаге + аудит Monitor.
  4. Отказоустойчивость: недоступность сервиса ETA -> fallback-заявки, все доставлены.
  5. Эгоистичные курьеры: система завершается без нарушений.
  6. Свойство механизмов: CNP дороже по сообщениям, чем central.
"""
from __future__ import annotations

import json
from collections import Counter
from dataclasses import replace

from mas.sim import Simulation
from mas.world import Config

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
    i3_ok, max_dock = True, 0
    e = sim.engine
    while not sim.finished() and e.now < cfg.horizon:
        if not e.step():
            break
        max_dock = max(max_dock, len(sim.dock.busy))
        held = [k.order["oid"] for k in sim.couriers if k.order]
        if len(held) != len(set(held)):
            i3_ok = False
    return sim, confirms, degraded, i3_ok, max_dock


def main():
    base = Config(n_orders=60)

    for mech in ("central", "cnp"):
        cfg = replace(base, mechanism=mech)
        a = run(cfg)[0].metrics()
        b = run(cfg)[0].metrics()
        check(f"детерминизм ({mech})",
              json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True))

    total = bad = 0
    for seed in (1, 7, 42):
        for mech in ("central", "cnp"):
            for n in (4, 6, 10):
                cfg = replace(base, seed=seed, mechanism=mech, n_couriers=n)
                sim, confirms, _, i3_ok, max_dock = run(cfg)
                m = sim.metrics()
                ok = (m["undelivered"] == 0 and m["violations"] == 0 and i3_ok
                      and max_dock <= cfg.dock_slots
                      and all(v == 1 for v in confirms.values())
                      and len(confirms) == cfg.n_orders)
                total += 1
                bad += (not ok)
                if not ok:
                    print("   problem:", seed, mech, n,
                          m["undelivered"], m["violations"], i3_ok, max_dock)
    check(f"полнота + I2/I3 + одиночная доставка ({total} прогонов)", bad == 0,
          f"проблемных: {bad}")

    sim, confirms, degraded, i3_ok, _ = run(replace(base, mechanism="cnp"), env_up=False)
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