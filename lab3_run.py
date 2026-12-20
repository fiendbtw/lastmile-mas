# -*- coding: utf-8 -*-
"""ЛР3: сравнение дисциплин дока «до/после» на конфликтном стенде.

Стенд: док — узкое место (m=2, погрузка 20 с, N=12 курьеров, λ=1/12),
дедлайны плотные (load + 1.2*dist + U(10,60)) — ожидание слота стало дорогим.

Абляция («до» → «после»):
  fifo             — дисциплина ЛР1/ЛР2 (baseline);
  arbiter          — приоритетная очередь арбитра;
  market           — торг курьеров + арбитраж с компенсацией;
  market+trust     — то же + репутационный допуск, санкции и реабилитация.

Запуск:
  python lab3_run.py
  python lab3_run.py --all
  python lab3_run.py --selfish-share 1.0 --default-every 2 --sanction 60
  python lab3_run.py --selfish-share 1.0 --no-guard      # «до»: защита от голодания выключена
"""
from __future__ import annotations

import argparse
import statistics as st
from dataclasses import replace

from mas.sim import Simulation
from mas.world import Config
from mas.credits import gini
from mas.negotiation import PRIORITY_W

CONFLICT = dict(n_orders=120, n_couriers=12, order_rate=1 / 12, dock_slots=2,
                load_time=20.0, deadline_k=1.2, deadline_slack=(10.0, 60.0))

# (имя, dock_mechanism, arbiter_rule, репутация+санкции)
DISCIPLINES = [("fifo", "fifo", "smart", False),
               ("arbiter", "arbiter", "smart", False),
               ("market", "market", "smart", False),
               ("market+trust", "market", "smart", True)]


def run_one(cfg, disc="—") -> dict:
    sim = Simulation(cfg)
    e = sim.engine
    meta, late, rel, picked, res_t, waits = {}, {}, {}, {}, {}, []
    refusals = 0

    def tap(m):
        nonlocal refusals
        p, c = m.performative, m.content
        if p == "REQUEST" and m.protocol == "intake":
            meta[c["order"]["oid"]] = c["order"]
            rel[c["order"]["oid"]] = e.now
        elif p == "CONFIRM":
            late[c["oid"]] = c.get("tardiness", 0.0)
        elif p == "REFUSE" and c.get("reason") == "unprofitable":
            refusals += 1
        elif p == "INFORM" and c.get("kind") == "picked":
            picked.setdefault(c["oid"], e.now)
        elif p == "REQUEST" and c.get("action") == "reserve":
            res_t[m.sender] = e.now
        elif p == "INFORM" and c.get("kind") == "granted":
            t0 = res_t.pop(m.receiver, None)
            if t0 is not None:
                waits.append(e.now - t0 - cfg.latency)

    e.taps.append(tap)
    while not sim.finished() and e.now < cfg.horizon:
        if not e.step():
            break
    m = sim.metrics()
    d, dsp = sim.dock, sim.dispatcher
    wt_pen = sum(meta[o]["penalty"] * t for o, t in late.items())
    wt_pri = sum(PRIORITY_W[meta[o]["priority"]] * t for o, t in late.items())
    cheap = sorted(meta, key=lambda o: meta[o]["reward"])[:max(1, len(meta) // 4)]
    delays = sorted(picked[o] - rel[o] for o in cheap if o in picked)
    starve = round(delays[int(0.95 * (len(delays) - 1))], 1) if delays else None
    cheap_undel = sum(1 for o in cheap if o not in late)
    credits = ([d.ledger.balance(k.aid) for k in sim.couriers] if d.ledger.b
               else [cfg.credits_init] * cfg.n_couriers)
    reps = list(sim.trust.r.values())
    deals = d.deals + d.forced
    return {
        "disc": disc, "mech": cfg.mechanism, "seed": cfg.seed,
        "on_time": m["on_time_rate"], "avg_tard": m["avg_tardiness"],
        "wt_pen": round(wt_pen, 1), "wt_pri": round(wt_pri, 1),
        "undel": m["undelivered"], "starve95": starve, "cheap_und": cheap_undel,
        "refusals": refusals, "subsidy": dsp.subsidies, "escal": dsp.escalations,
        "dock_wait": round(st.mean(waits), 1) if waits else 0.0,
        "conflicts": d.conflicts, "deals": d.deals, "forced": d.forced,
        "failed": d.failed, "blocked_b": d.blocked_budget, "blocked_r": d.blocked_rep,
        "revoked": d.revoked,
        "deal_rate": round(deals / d.conflicts, 3) if d.conflicts else None,
        "rounds": round(st.mean(d.rounds), 2) if d.rounds else None,
        "defaults": sum(k.defaults for k in sim.couriers),
        "deterred": sum(k.deterred for k in sim.couriers),
        "sanctions": d.sanctions, "fines": d.fines,
        "rep_mean": round(st.mean(reps), 3) if reps else None,
        "credits_gini": round(gini(credits), 3),
        "profit_gini": round(gini([k.profit for k in sim.couriers]), 3),
        "jain": m["fairness_jain"], "msgs": m["messages"], "viol": m["violations"],
        "violations": list(sim.monitor.violations),
        "credits_total": d.ledger.total() if d.ledger.b else None,
        "credits_expected": d.ledger.expected_total() if d.ledger.b else None,
    }


COLS = ["on_time", "wt_pen", "wt_pri", "undel", "cheap_und", "starve95", "refusals",
        "subsidy", "deals", "defaults", "deterred", "sanctions",
        "credits_gini", "jain", "msgs", "viol"]


def make_cfg(base, name, dm, rule, trust, a):
    cfg = replace(Config(**CONFLICT), mechanism=base, seed=a.seed,
                  dock_mechanism=dm, arbiter_rule=rule, neg_gate=a.gate,
                  neg_tactic=a.tactic, neg_rounds=a.rounds, neg_aging=a.aging,
                  selfish_model="lr3", selfish_share=a.selfish_share,
                  default_every=a.default_every, starve_guard=a.starve_guard)
    if trust:
        cfg = replace(cfg, rep_weight=1.0, rep_gate=0.35,
                      sanction_credits=a.sanction, sanction_cooldown=a.cooldown)
    elif a.sanction_all:
        cfg = replace(cfg, sanction_credits=a.sanction, sanction_cooldown=a.cooldown)
    return cfg


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--mech", default="central", choices=["central", "cnp", "ssi", "batch"])
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--tactic", default="linear", choices=["linear", "boulware", "conceder"])
    ap.add_argument("--rounds", type=int, default=4)
    ap.add_argument("--aging", type=float, default=0.0)
    ap.add_argument("--gate", default="value", choices=["value", "rule"])
    ap.add_argument("--selfish-share", type=float, default=0.0)
    ap.add_argument("--default-every", type=int, default=0)
    ap.add_argument("--sanction", type=float, default=15.0)
    ap.add_argument("--cooldown", type=float, default=120.0)
    ap.add_argument("--sanction-all", action="store_true")
    ap.add_argument("--no-guard", dest="starve_guard", action="store_false",
                    help="выключить защиту от голодания (отвод + surge)")
    ap.set_defaults(starve_guard=True)
    a = ap.parse_args()
    mechs = ["central", "batch"] if a.all else [a.mech]
    for mech in mechs:
        print(f"\n=== Конфликтный стенд: {mech}, seed={a.seed}, "
              f"эгоисты={a.selfish_share:.0%}, дефолт каждый {a.default_every}-й выкуп, "
              f"штраф={a.sanction}, бан={a.cooldown}с, защита={a.starve_guard} ===")
        rows = [run_one(make_cfg(mech, name, dm, rule, tr, a), name)
                for name, dm, rule, tr in DISCIPLINES]
        hdr = f"{'discipline':14s}" + "".join(f"{k:>11s}" for k in COLS)
        print(hdr)
        print("-" * len(hdr))
        for r in rows:
            print(f"{r['disc']:14s}" + "".join(
                f"{('—' if r[k] is None else r[k]):>11}" for k in COLS))
        bad = [r["disc"] for r in rows if r["credits_total"] is not None
               and abs(r["credits_total"] - r["credits_expected"]) > 1e-6]
        print("I9 (сохранение кредитов):", "НАРУШЕН " + str(bad) if bad else "ok")
        allv = [v for r in rows for v in r["violations"]]
        print("Инварианты I2/I3/I9–I12:", "ok" if not allv else f"НАРУШЕНЫ: {allv[:5]}")
        print("Отзывов гранта (гонка отмена↔грант):",
              {r["disc"]: r["revoked"] for r in rows})


if __name__ == "__main__":
    main()