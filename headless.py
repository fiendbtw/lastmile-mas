"""Эксперименты без UI: metrics.json + полная трасса JSONL.

Примеры (ЛР2):
    python headless.py --mechanism batch --seed 42
    python headless.py --compare --seed 42 --orders 120
"""
import argparse
import json
import os
from dataclasses import replace

from mas.sim import Simulation
from mas.world import Config
from mas.agents.dispatcher import MECHANISMS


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
    ap.add_argument("--mechanism", choices=list(MECHANISMS), default="cnp")
    ap.add_argument("--couriers", type=int, default=6)
    ap.add_argument("--orders", type=int, default=60)
    ap.add_argument("--rate", type=float, default=1 / 12.0)
    ap.add_argument("--window", type=float, default=5.0, help="окно пакета batch, сек")
    ap.add_argument("--bid-timeout", type=float, default=3.0, help="окно заявок CNP/SSI")
    ap.add_argument("--latency", type=float, default=0.5, help="задержка шины")
    ap.add_argument("--dock", type=int, default=2, help="слоты дока")
    ap.add_argument("--out", default="results")
    ap.add_argument("--compare", action="store_true",
                    help="прогнать все механизмы на одном seed и напечатать таблицу")
    a = ap.parse_args()
    cfg = Config(seed=a.seed, mechanism=a.mechanism, n_couriers=a.couriers,
                 n_orders=a.orders, order_rate=a.rate, batch_window=a.window,
                 bid_timeout=a.bid_timeout, latency=a.latency, dock_slots=a.dock)
    if a.compare:
        ms = {mech: run(replace(cfg, mechanism=mech), a.out) for mech in MECHANISMS}
        keys = ["delivered", "on_time_rate", "avg_tardiness", "total_distance",
                "makespan", "messages", "msgs_per_delivered", "bytes_per_delivered",
                "dispatcher_share", "races", "avg_assign_delay", "avg_belief_age",
                "avg_coordination_time", "fairness_jain", "violations"]
        head = "".join(f"{mech:>12s}" for mech in MECHANISMS)
        print(f"\n{'metric':26s}{head}")
        print("-" * (26 + 12 * len(MECHANISMS)))
        for k in keys:
            row = "".join(f"{str(ms[mech][k]):>12s}" for mech in MECHANISMS)
            print(f"{k:26s}{row}")
        print(f"\nФайлы metrics/trace — в папке {a.out}/")
    else:
        m = run(cfg, a.out)
        print(json.dumps(m, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()