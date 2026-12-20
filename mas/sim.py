"""Сборка МАС, метрики, снапшоты для UI и Runner (ЛР1 + метрики ЛР2 + биржа ЛР3)."""
from __future__ import annotations

import time
from dataclasses import replace

from .core import Engine
from .world import Config
from .agents import (EnvAgent, ClientAgent, CourierAgent, DispatcherAgent,
                     DockAgent, MonitorAgent, TrustAgent)


class Simulation:
    def __init__(self, cfg: Config, trace_path: str | None = None):
        self.cfg = cfg
        e = self.engine = Engine(cfg.seed, cfg.latency, trace_path)

        self.env = EnvAgent("env", e, cfg); e.register(self.env)
        self.monitor = MonitorAgent("monitor", e, cfg); e.register(self.monitor)
        e.taps.append(self.monitor.audit)
        self.trust = TrustAgent("trust", e, cfg); e.register(self.trust)
        self.dispatcher = DispatcherAgent("dispatcher", e, cfg); e.register(self.dispatcher)
        self.dock = DockAgent("dock", e, cfg); e.register(self.dock)
        self.client = ClientAgent("client", e, cfg); e.register(self.client)

        self.couriers = []
        for i in range(cfg.n_couriers):
            speed = round(e.rng.uniform(0.8, 1.4), 2)
            k = CourierAgent(f"courier-{i + 1}", e, cfg, speed)
            e.register(k, roles=("courier",))
            self.couriers.append(k)

        if cfg.dock_mechanism != "fifo":       # ЛР3: биржа слотов
            self.dock.init_credits([k.aid for k in self.couriers])

    def finished(self) -> bool:
        return (self.client.sent >= self.cfg.n_orders
                and self.dispatcher.delivered >= self.client.sent)

    def metrics(self) -> dict:
        d, mon = self.dispatcher, self.monitor
        late = d.tardiness
        on_time = sum(1 for x in late if x == 0)
        counts = [k.n_delivered for k in self.couriers]
        s = sum(counts)
        jain = (s * s / (len(counts) * sum(c * c for c in counts))) if s > 0 else 1.0
        return {
            "mechanism": d.mechanism, "seed": self.cfg.seed,
            "orders_generated": self.client.sent,
            "delivered": d.delivered,
            "undelivered": self.client.sent - d.delivered,
            "on_time_rate": round(on_time / d.delivered, 3) if d.delivered else None,
            "avg_tardiness": round(sum(late) / len(late), 1) if late else 0.0,
            "max_tardiness": round(max(late), 1) if late else 0.0,
            "total_distance": round(sum(k.distance for k in self.couriers), 1),
            "makespan": round(self.engine.now, 1),
            "messages": self.engine.msg_count,
            "messages_by_performative": dict(mon.perf_counts),
            "avg_coordination_time": (round(sum(d.coord_times) / len(d.coord_times), 2)
                                      if d.coord_times else None),
            "fairness_jain": round(jain, 3),
            "violations": len(mon.violations),
            "profits": {k.aid: round(k.profit, 1) for k in self.couriers},
            # ---- паспорт стоимости координации (ЛР2) ----
            "coord_bytes": mon.bytes_total,
            "bytes_by_performative": dict(mon.bytes_by_perf),
            "msgs_per_delivered": (round(self.engine.msg_count / d.delivered, 2)
                                   if d.delivered else None),
            "bytes_per_delivered": (round(mon.bytes_total / d.delivered, 1)
                                    if d.delivered else None),
            "dispatcher_share": (round(mon.dispatcher_touched / self.engine.msg_count, 3)
                                 if self.engine.msg_count else None),
            "races": mon.races,
            "requeues": d.requeues,
            "avg_attempts": (round(sum(mon.attempts.values()) / len(mon.attempts), 3)
                             if mon.attempts else None),
            "avg_cfp_rounds": (round(sum(mon.cfp_rounds.values()) / len(mon.cfp_rounds), 3)
                               if mon.cfp_rounds else None),
            "avg_assign_delay": (round(sum(d.assign_delays) / len(d.assign_delays), 2)
                                 if d.assign_delays else None),
            "avg_belief_age": (round(sum(d.belief_ages) / len(d.belief_ages), 2)
                               if d.belief_ages else None),
        }

    def snapshot(self) -> dict:
        e, d = self.engine, self.dispatcher
        orders = [{"oid": o["oid"], "dest": o["dest"],
                   "priority": o["priority"], "state": o["state"]}
                  for o in d.orders.values() if o["state"] != "DELIVERED"]
        return {
            "now": round(e.now, 1),
            "cfg": {"grid": self.cfg.grid, "depot": self.cfg.depot,
                    "n_orders": self.cfg.n_orders, "dock_slots": self.cfg.dock_slots},
            "mechanism": d.mechanism,
            "dock_mechanism": self.cfg.dock_mechanism,
            "finished": self.finished(),
            "couriers": [{"id": k.aid, "pos": k.pos_at(e.now), "status": k.status,
                          "order": k.order["oid"] if k.order else None,
                          "profit": round(k.profit, 1), "delivered": k.n_delivered,
                          "credits": round(k.credits, 1),
                          "selfish": k.selfish,
                          "reputation": round(d.reputation.get(k.aid, 0.5), 2)}
                         for k in self.couriers],
            "orders": orders,
            "dock": {"slots": self.cfg.dock_slots,
                     "busy": list(self.dock.busy),
                     "queue": [q["cid"] for q in self.dock.queue],
                     "neg": self.dock.neg,
                     "deals": self.dock.deals,
                     "sanctions": self.dock.sanctions},
            "kpi": self.metrics(),
            "messages": list(e.recent)[-80:],
            "violations": self.monitor.violations[-10:],
        }


class Runner:
    """Шагает симуляцию по настенному времени; вызывается из обработчика /api/state."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.speed = 8.0
        self.playing = False
        self._rebuild()

    def _rebuild(self):
        self.sim = Simulation(self.cfg)
        self._sim0 = 0.0
        self._wall = time.perf_counter()

    def tick(self):
        if self.playing and not self.sim.finished():
            target = self._sim0 + (time.perf_counter() - self._wall) * self.speed
            self.sim.engine.run_until(target, max_events=20_000)

    def command(self, action: str, **kw):
        if action == "play":
            self._sim0 = self.sim.engine.now
            self._wall = time.perf_counter()
            self.playing = True
        elif action == "pause":
            self.tick()
            self.playing = False
        elif action == "speed":
            self.tick()
            self.speed = float(kw.get("value", 8.0))
            self._sim0 = self.sim.engine.now
            self._wall = time.perf_counter()
        elif action == "mechanism":
            self.sim.dispatcher.mechanism = kw["value"]   # применяется к новым заказам
        elif action == "env":                              # задел ЛР4: отказ сервиса ETA
            self.sim.env.up = bool(kw["value"])
        elif action == "restart":
            self.cfg = replace(self.cfg,
                               seed=int(kw.get("seed", self.cfg.seed)),
                               mechanism=kw.get("mechanism", self.cfg.mechanism),
                               dock_mechanism=kw.get("dock", self.cfg.dock_mechanism))
            was = self.playing
            self._rebuild()
            self.playing = was
        return {"ok": True}