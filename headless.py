"""Эксперименты без UI: metrics.json + полная трасса JSONL (пригодится в ЛР2 и ЛР4).

Примеры:
    python headless.py --mechanism cnp --seed 42
    python headless.py --compare --seed 42 --orders 120
"""
import argparse
import json
import os
from dataclasses import replace

from mas.sim import Simulation
from mas.world import Config


def run(cfg: Config, out: str) -> dict:
    os.makedirs(out, exist_ok=True)
    tag = f"{cfg.mechanism}_seed{cfg.seed}"
    sim = Simulation(cfg, trace_path=os.path.join(out, f"trace_{tag}.jsonl"))
    e = sim.engine
    while not sim.finished() and e.now < cfg.horizon:
        if not e.step():
            break
    e.close()
    m = sim.metrics()
    with open(os.path.join(out, f"metrics_{tag}.json"), "w", encoding="utf-8") as f:
        json.dump(m, f, ensure_ascii=False, indent=2)
    return m


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--mechanism", choices=["central", "cnp"], default="cnp")
    ap.add_argument("--couriers", type=int, default=6)
    ap.add_argument("--orders", type=int, default=60)
    ap.add_argument("--rate", type=float, default=1 / 12.0)
    ap.add_argument("--out", default="results")
    ap.add_argument("--compare", action="store_true",
                    help="прогнать оба механизма на одном seed и напечатать таблицу")
    a = ap.parse_args()
    cfg = Config(seed=a.seed, mechanism=a.mechanism, n_couriers=a.couriers,
                 n_orders=a.orders, order_rate=a.rate)

    if a.compare:
        ms = {mech: run(replace(cfg, mechanism=mech), a.out)
              for mech in ("central", "cnp")}
        keys = ["delivered", "on_time_rate", "avg_tardiness", "total_distance",
                "makespan", "messages", "avg_coordination_time",
                "fairness_jain", "violations"]
        print(f"\n{'metric':26s} {'central':>12s} {'cnp':>12s}")
        print("-" * 52)
        for k in keys:
            print(f"{k:26s} {str(ms['central'][k]):>12s} {str(ms['cnp'][k]):>12s}")
        print(f"\nФайлы metrics/trace — в папке {a.out}/")
    else:
        m = run(cfg, a.out)
        print(json.dumps(m, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()