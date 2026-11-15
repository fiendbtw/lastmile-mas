"""Пассивный аудитор: tap на шине, проверка инвариантов безопасности.

I2: одновременно занятых слотов дока <= dock_slots.
I3: у заказа не более одного активного исполнителя.
Нарушения копились для отчёта ЛР4 (диверсионные испытания).
"""
from ..core import Agent


class MonitorAgent(Agent):
    def __init__(self, aid, engine, cfg):
        super().__init__(aid, engine)
        self.cfg = cfg
        self.perf_counts = {}
        self.violations = []
        self._active = {}   # oid -> courier
        self._dock = set()

    def _viol(self, inv, detail):
        self.violations.append({"t": round(self.e.now, 2),
                                "invariant": inv, "detail": detail})

    def audit(self, msg):
        p, c = msg.performative, msg.content
        self.perf_counts[p] = self.perf_counts.get(p, 0) + 1

        if p == "ACCEPT-PROPOSAL" or (p == "REQUEST" and c.get("action") == "assign"):
            oid = c["order"]["oid"]
            if oid in self._active and self._active[oid] != msg.receiver:
                self._viol("I3", f"заказ {oid} назначен двоим: "
                                 f"{self._active[oid]} и {msg.receiver}")
            self._active[oid] = msg.receiver
        elif p in ("FAILURE", "REFUSE"):
            if self._active.get(c.get("oid")) == msg.sender:
                self._active.pop(c["oid"], None)
        elif p == "INFORM" and c.get("kind") == "delivered":
            self._active.pop(c.get("oid"), None)
        elif p == "CANCEL" and msg.protocol == "exec":
            self._active.pop(c.get("oid"), None)
        elif p == "INFORM" and c.get("kind") == "granted":
            self._dock.add(msg.receiver)
            if len(self._dock) > self.cfg.dock_slots:
                self._viol("I2", f"занято слотов {len(self._dock)} > {self.cfg.dock_slots}")
        elif p == "INFORM" and c.get("kind") == "release":
            self._dock.discard(msg.sender)
        elif p == "CANCEL" and msg.protocol == "dock":
            self._dock.discard(msg.sender)
        elif p == "INFORM" and c.get("kind") == "slot_timeout":
            self._dock.discard(c.get("courier"))