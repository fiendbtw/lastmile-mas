# -*- coding: utf-8 -*-
"""Автоматическая верификация ЛР3: инварианты биржи, живость, сдерживание,
защита от голодания, изоляция ЛР2.

Запуск:  python verify_lab3.py
"""
from __future__ import annotations

from dataclasses import replace

from mas.world import Config
from mas.sim import Simulation
from lab3_run import run_one, make_cfg


class Args:
    seed = 42
    tactic = "linear"
    rounds = 4
    aging = 0.0
    gate = "value"
    selfish_share = 0.5
    default_every = 3
    sanction = 15.0
    cooldown = 120.0
    sanction_all = False
    starve_guard = True


def check(name, ok, detail=""):
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))
    return bool(ok)


def main():
    results = []

    # 1. Детерминизм биржи
    a = Args()
    cfg = make_cfg("central", "market+trust", "market", "smart", True, a)
    r1, r2 = run_one(cfg, "market+trust"), run_one(cfg, "market+trust")
    same = {k: v for k, v in r1.items() if k != "violations"} == \
           {k: v for k, v in r2.items() if k != "violations"}
    results.append(check("детерминизм market+trust", same))

    # 2. Инварианты I2/I3/I9–I12 и полнота доставок (24 прогона)
    problems = []
    for mech in ("central", "batch"):
        for name, dm, rule, tr in (("fifo", "fifo", "smart", False),
                                   ("arbiter", "arbiter", "smart", False),
                                   ("market", "market", "smart", False),
                                   ("market+trust", "market", "smart", True)):
            for seed in (1, 42, 7):
                aa = Args(); aa.seed = seed
                r = run_one(make_cfg(mech, name, dm, rule, tr, aa), name)
                if r["viol"] or r["undel"]:
                    problems.append((mech, name, seed, r["viol"], r["undel"],
                                     r["violations"][:2]))
    results.append(check("инварианты + полнота (24 прогона)", not problems,
                       f"проблемных: {len(problems)}" + (f" {problems[:2]}" if problems else "")))

    # 3. Сдерживание санкцией
    aa = Args(); aa.sanction = 0.0; aa.sanction_all = True
    r_free = run_one(make_cfg("central", "market", "market", "smart", False, aa), "market")
    aa2 = Args(); aa2.sanction = 60.0; aa2.sanction_all = True
    r_fine = run_one(make_cfg("central", "market", "market", "smart", False, aa2), "market")
    results.append(check("санкции сдерживают дефолты",
                       r_free["defaults"] > 0 and r_fine["defaults"] == 0,
                       f"штраф 0 → дефолтов {r_free['defaults']}; "
                       f"штраф 60 → {r_fine['defaults']}, сдержано {r_fine['deterred']}"))

    # 4. Репутационный механизм
    aa3 = Args(); aa3.sanction = 0.0
    r_rep = run_one(make_cfg("central", "market+trust", "market", "smart", True, aa3),
                    "market+trust")
    results.append(check("репутационный механизм работает",
                       r_rep["sanctions"] > 0 and r_rep["rep_mean"] is not None,
                       f"санкций {r_rep['sanctions']}, средняя репутация {r_rep['rep_mean']}"))

    # 5. Изоляция ЛР2
    base = replace(Config(n_orders=120, seed=42), mechanism="central")

    def run_plain(c):
        sim = Simulation(c); e = sim.engine
        while not sim.finished() and e.now < c.horizon:
            if not e.step():
                break
        return sim.metrics()

    m0 = run_plain(base)
    m1 = run_plain(replace(base, selfish_model="lr1", rep_weight=1.0, rep_gate=0.5,
                           sanction_credits=50.0, sanction_cooldown=300.0,
                           default_every=2, selfish_share=0.5, neg_rounds=8))
    results.append(check("изоляция ЛР2 (fifo не затронут параметрами ЛР3)", m0 == m1))

    # 6. Живость биржи в перегрузе
    aa4 = Args(); aa4.seed = 3
    cfg4 = replace(make_cfg("central", "market+trust", "market", "smart", True, aa4),
                   order_rate=1 / 6, horizon=14400.0)
    r4 = run_one(cfg4, "market+trust")
    results.append(check("живость при перегрузе λ=1/6",
                       r4["undel"] == 0 and r4["viol"] == 0,
                       f"доставлено {120 - r4['undel']}/120, нарушений {r4['viol']}"))

    # 7. Регресс дефекта аудитора: гонка «отмена ↔ грант» не даёт ложных I2
    aa5 = Args(); aa5.selfish_share = 1.0; aa5.default_every = 2; aa5.sanction = 0.0
    aa5.sanction_all = True
    bad7 = []
    for seed in (1, 42, 7, 13):
        aa5.seed = seed
        r = run_one(make_cfg("central", "market", "market", "smart", False, aa5), "market")
        if any(v["invariant"] == "I2" for v in r["violations"]):
            bad7.append(seed)
    results.append(check("нет ложных I2 при массовых дефолтах (4 seed)", not bad7,
                       f"проблемные seeds: {bad7}" if bad7 else "отзыв гранта объявляется явно"))

    # 8. Защита от голодания: 100% эгоистов, оба механизма распределения
    aa6 = Args(); aa6.selfish_share = 1.0; aa6.default_every = 0
    bad8 = []
    for mech in ("central", "batch"):
        for seed in (42, 7):
            aa6.seed = seed
            r = run_one(make_cfg(mech, "market+trust", "market", "smart", True, aa6),
                        "market+trust")
            if r["undel"] or r["subsidy"] <= 0:
                bad8.append((mech, seed, r["undel"], r["subsidy"]))
    results.append(check("голодание вылечено (100% эгоистов, central+batch)", not bad8,
                       f"проблемные: {bad8}" if bad8 else "все заказы доставлены, надбавка назначена"))

    # 9. «До/после» для защиты: без неё шторм отказов и недоставленные заказы
    aa7 = Args(); aa7.selfish_share = 1.0; aa7.default_every = 0; aa7.starve_guard = False
    r_off = run_one(make_cfg("central", "fifo", "fifo", "smart", False, aa7), "fifo")
    aa8 = Args(); aa8.selfish_share = 1.0; aa8.default_every = 0
    r_on = run_one(make_cfg("central", "fifo", "fifo", "smart", False, aa8), "fifo")
    results.append(check("защита от голодания даёт эффект (до/после)",
                       r_off["refusals"] > 10 * max(1, r_on["refusals"])
                       and r_on["undel"] == 0,
                       f"без защиты: отказов {r_off['refusals']}, недоставлено {r_off['undel']}, "
                       f"сообщений {r_off['msgs']}; с защитой: отказов {r_on['refusals']}, "
                       f"недоставлено {r_on['undel']}, сообщений {r_on['msgs']}"))

    print("\nИТОГ:", "все проверки пройдены" if all(results) else "ЕСТЬ ПАДЕНИЯ — см. выше")


if __name__ == "__main__":
    main()