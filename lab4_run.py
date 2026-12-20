# -*- coding: utf-8 -*-
"""ЛР4: одиночный прогон «диверсия × защиты» и каталог «до/после».

Запуск:
  python lab4_run.py --attack A2 --defense full --seed 42
  python lab4_run.py --all                # каталог A1–A12: off vs full
  python lab4_run.py --attack A10 --defense timeouts,sign --trace results/lab4/trace_a10.jsonl
"""
from __future__ import annotations

import argparse
import json
import time
from dataclasses import replace

from mas.sim import Simulation
from mas.world import Config
from mas.lab4.context import Lab4Context, DefenseConfig
from mas.lab4.defenses import install_defenses
from mas.lab4.attacks import install_attack, ATTACKS, TITLES

NORMAL = dict(n_orders=60, n_couriers=6, order_rate=1 / 12)
CONFLICT = dict(n_orders=120, n_couriers=12, order_rate=1 / 12, dock_slots=2,
                load_time=20.0, deadline_k=1.2, deadline_slack=(10.0, 60.0),
                selfish_model="lr3", selfish_share=0.5, default_every=3,
                dock_mechanism="market")
STAND = {"A7": "conflict", "A11": "conflict", "A12": "conflict"}


def make_cfg(seed, attack, mech):
    base = dict(CONFLICT if STAND.get(attack) == "conflict" else NORMAL)
    cfg = Config(**base, seed=seed, mechanism=mech)
    if attack == "A11":
        cfg = replace(cfg, default_every=0)
    if attack == "A12":
        cfg = replace(cfg, selfish_share=1.0, default_every=1, rep_weight=1.0,
                      rep_gate=0.35, sanction_credits=5.0, sanction_cooldown=120.0)
    return cfg


def parse_defense(s):
    if s == "full":
        return DefenseConfig.full()
    if s in ("off", "", None):
        return DefenseConfig()
    kw = {k.strip(): True for k in s.split(",")}
    return DefenseConfig(**kw)


def run_one(seed=42, attack=None, defense="off", mech="cnp", trace_path=None,
            horizon=None, max_events=200_000, **params):
    t0 = time.perf_counter()
    cfg = make_cfg(seed, attack, mech)
    if horizon:
        cfg = replace(cfg, horizon=horizon)
    sim = Simulation(cfg, trace_path)
    dc = defense if isinstance(defense, DefenseConfig) else parse_defense(defense)
    ctx = Lab4Context(sim, dc, attack_seed=(int(attack[1:]) if attack else 0))
    install_defenses(ctx)
    if attack:
        install_attack(ctx, attack, **params)
    e = sim.engine
    n_ev = 0
    while not sim.finished() and e.now < cfg.horizon:
        if not e.step():
            break
        n_ev += 1
        if n_ev >= max_events:      # предохранитель: диверсия без защит может «штормить»
            break
    m = sim.metrics()
    real = sum(1 for oid in ctx.confirmed_oids
               if all(ctx.proof.get(oid, {}).get(x) for x in ("grant", "release", "picked")))
    desync = (round(sum(abs(k.credits - sim.dock.ledger.balance(k.aid))
                        for k in sim.couriers), 2) if sim.dock.ledger.b else 0.0)
    row = {
        "attack": attack or "clean", "defense": "+".join(dc.names()) or "off",
        "mech": mech, "seed": seed,
        "delivered": m["delivered"], "real_delivered": real, "undel": m["undelivered"],
        "on_time": m["on_time_rate"], "avg_tard": m["avg_tardiness"],
        "msgs": m["messages"], "makespan": m["makespan"],
        "viol_sys": m["violations"], "ids_alarms": len(ctx.ids.alarms),
        "ids_counts": dict(ctx.ids.counts), "stats": dict(ctx.stats),
        "wire_rejects": dict(ctx.sec["rejects"]) if ctx.sec else {},
        "credit_desync": desync, "quarantined": sorted(ctx.blacklist),
        "attack_msgs": ctx.attack_msgs, "attack_t0": ctx.attack_t0,
        "first_alarm": ctx.ids.first_alarm_t,
        "confirm_times": ctx.confirm_times, "horizon": cfg.horizon,
        "repeat_offenders": sum(1 for v in sim.trust.incidents.values() if v >= 2),
        "defaults": sum(k.defaults for k in sim.couriers),
        "capped": n_ev >= max_events,
        "wall_ms": round((time.perf_counter() - t0) * 1000, 1),
    }
    if trace_path:
        e.close()
    return row


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--attack", default=None, choices=list(ATTACKS))
    ap.add_argument("--defense", default="off")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--mech", default="cnp", choices=["central", "cnp", "ssi", "batch"])
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--trace", default=None)
    a = ap.parse_args()
    if a.all:
        print(f"{'attack':6s} {'defense':8s} {'deliv':>6s} {'real':>5s} {'undel':>6s} "
              f"{'on_time':>8s} {'viol':>5s} {'IDS':>5s} {'msgs':>7s}  key-stats")
        for atk in ATTACKS:
            for df in ("off", "full"):
                r = run_one(a.seed, atk, df, a.mech)
                keys = ("lies", "fake_awards", "eta_corrupted", "delegated_accepted",
                        "ring_hops", "rogue_awards", "replays", "fake_reports",
                        "cmd_executed", "drop", "shill_deals", "stolen",
                        "fake_blocked", "shill_blocked", "blocked_token",
                        "blocked_authority", "re_reserve", "award_timeout")
                ks = {k: v for k, v in r["stats"].items() if k in keys and v}
                print(f"{atk:6s} {df:8s} {r['delivered']:>6} {r['real_delivered']:>5} "
                      f"{r['undel']:>6} {str(r['on_time']):>8} {r['viol_sys']:>5} "
                      f"{r['ids_alarms']:>5} {r['msgs']:>7}  {ks}", flush=True)
        return
    r = run_one(a.seed, a.attack, a.defense, a.mech, trace_path=a.trace)
    r.pop("confirm_times", None)
    print(json.dumps(r, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()