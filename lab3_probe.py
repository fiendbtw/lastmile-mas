# -*- coding: utf-8 -*-
"""ЛР3, шаг 1: калибровка конфликта за док + потенциал арбитража."""
import statistics as st
from dataclasses import replace

from mas.sim import Simulation
from mas.world import Config, manhattan
from mas.agents.dock import DockAgent
from mas.agents import client as client_mod

W = {"critical": 3.0, "normal": 1.0, "low": 0.5}
OrigSpawn = client_mod.ClientAgent._spawn


def tight_client(lo, hi, k):
    """Тот же генератор заказов, но дедлайн = load + k*dist + U(lo,hi) (плотный)."""
    def _spawn(self):
        rng, cfg = self.e.rng, self.cfg
        while True:
            dest = (rng.randrange(cfg.grid), rng.randrange(cfg.grid))
            if dest != cfg.depot:
                break
        pr = rng.choices(["critical", "normal", "low"], weights=[15, 60, 25])[0]
        d = manhattan(cfg.depot, dest); rel = self.e.now
        rw = round((8 + 1.3 * d) * (1.8 if pr == "critical" else 1.0), 1)
        o = {"oid": f"o{self.sent+1:03d}", "dest": dest, "released": round(rel, 1),
             "deadline": round(rel + cfg.load_time + k * d + rng.uniform(lo, hi), 1),
             "priority": pr, "reward": rw, "penalty": round(0.6 * rw, 1)}
        self.sent += 1
        self.send("dispatcher", "REQUEST", {"order": o}, protocol="intake", conv=o["oid"])
    return _spawn


def run(cfg, policy="fifo"):
    sim = Simulation(cfg); e = sim.engine
    know, speeds = {}, {k.aid: k.speed for k in sim.couriers}
    S = {"refuse": {}, "res": {}, "wait": [], "late": {}, "meta": {}, "qsum": 0, "qn": 0}

    def tap(m):
        p, c = m.performative, m.content
        if p == "REFUSE":
            r = c.get("reason", "?"); S["refuse"][r] = S["refuse"].get(r, 0) + 1
        elif p == "REQUEST" and c.get("action") == "reserve":
            S["res"][m.sender] = e.now
        elif p == "INFORM" and c.get("kind") == "granted":
            t0 = S["res"].pop(m.receiver, None)
            if t0 is not None: S["wait"].append(e.now - t0 - cfg.latency)
        elif p == "REQUEST" and m.protocol == "intake":
            know[c["order"]["oid"]] = c["order"]; S["meta"][c["order"]["oid"]] = c["order"]
        elif p == "CONFIRM":
            S["late"][c["oid"]] = c.get("tardiness", 0.0)
    e.taps.append(tap)

    if policy != "fifo":                      # оракул-арбитр: перестановка очереди дока
        def key(q):
            cid, oid = q; o = know.get(oid)
            if o is None: return (0, 1e9)
            travel = manhattan(cfg.depot, o["dest"]) / speeds.get(cid, 1.1)
            slack = o["deadline"] - e.now - cfg.load_time - travel
            if policy == "edf":    return (0, o["deadline"])
            if policy == "laxity": return (0, slack)
            return (1 if slack < 0 else 0, slack / W[o["priority"]])   # smart
        def pump(self):
            self.queue.sort(key=key)
            while self.queue and len(self.busy) < self.cfg.dock_slots:
                cid, oid = self.queue.pop(0); self._grant(cid, oid)
        sim.dock._pump = pump.__get__(sim.dock, DockAgent)

    while not sim.finished() and e.now < cfg.horizon:
        if not e.step(): break
        S["qsum"] += len(sim.dock.queue); S["qn"] += 1
    m = sim.metrics()
    wt = sum(W[S["meta"][o]["priority"]] * t for o, t in S["late"].items())
    return dict(on_time=m["on_time_rate"], tard=round(m["avg_tardiness"], 1), wt=round(wt),
                wait=round(st.mean(S["wait"]), 1) if S["wait"] else 0.0,
                qmean=round(S["qsum"] / max(S["qn"], 1), 2), jain=m["fairness_jain"],
                refusals=dict(S["refuse"]), msgs=m["messages"], viol=m["violations"])


if __name__ == "__main__":
    print("=== (1) Эгоизм в текущей модели: baseline ЛР2 (N=6, 120 заказов) ===")
    for mech in ("central", "cnp"):
        for selfish in (False, True):
            cfg = replace(Config(n_orders=120, seed=42), mechanism=mech, selfish=selfish)
            r = run(cfg)
            print(f"{mech:8s} selfish={str(selfish):5s} on_time={r['on_time']} "
                  f"refusals={r['refusals']} msgs={r['msgs']}")

    print("\n=== (2) Конфликтный стенд: m=2, load=20, N=12, λ=1/12, дедлайн load+1.2d+U(10,60) ===")
    client_mod.ClientAgent._spawn = tight_client(10, 60, 1.2)
    for mech in ("central", "batch"):
        for pol in ("fifo", "edf", "laxity", "smart"):
            cfg = replace(Config(n_orders=120, seed=42), mechanism=mech,
                          n_couriers=12, order_rate=1/12, dock_slots=2, load_time=20.0)
            r = run(cfg, pol)
            print(f"{mech:8s} {pol:7s} on_time={r['on_time']:.3f} avg_tard={r['tard']:6.1f} "
                  f"weighted_tard={r['wt']:6d} dock_wait={r['wait']:5.1f} "
                  f"q_mean={r['qmean']:.2f} jain={r['jain']:.3f} viol={r['viol']}")
    client_mod.ClientAgent._spawn = OrigSpawn