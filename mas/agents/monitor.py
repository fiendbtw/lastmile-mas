"""Пассивный аудитор: tap на шине, инварианты + телеметрия координации (ЛР2).

I2: одновременно занятых слотов дока <= dock_slots.
I3: у заказа не более одного активного исполнителя.
Новое в ЛР2 («паспорт стоимости координации»): байты трафика (суммарно и по
перформативам), доля диспетчера в трафике, гонки назначения (FAILURE busy),
попытки назначения на заказ, раунды CFP на заказ.
"""
import json

from ..core import Agent


class MonitorAgent(Agent):
    def __init__(self, aid, engine, cfg):
        super().__init__(aid, engine)
        self.cfg = cfg
        self.perf_counts = {}
        self.violations = []
        self._active = {}
        self._dock = set()
        # телеметрия ЛР2
        self.bytes_total = 0
        self.bytes_by_perf = {}
        self.dispatcher_touched = 0
        self.races = 0          # FAILURE reason=busy
        self.attempts = {}      # oid -> число назначений
        self.cfp_rounds = {}    # conv -> число объявлений CFP

    def _viol(self, inv, detail):
        self.violations.append({"t": round(self.e.now, 2),
                                "invariant": inv, "detail": detail})

    def audit(self, msg):
        p, c = msg.performative, msg.content
        self.perf_counts[p] = self.perf_counts.get(p, 0) + 1
        size = len(json.dumps(msg.to_dict(), ensure_ascii=False).encode("utf-8"))
        self.bytes_total += size
        self.bytes_by_perf[p] = self.bytes_by_perf.get(p, 0) + size
        if msg.sender == "dispatcher" or msg.receiver == "dispatcher":
            self.dispatcher_touched += 1
        if p == "FAILURE" and c.get("reason") == "busy":
            self.races += 1
        if p == "CFP":
            self.cfp_rounds[msg.conv] = self.cfp_rounds.get(msg.conv, 0) + 1

        if p == "ACCEPT-PROPOSAL" or (p == "REQUEST" and c.get("action") == "assign"):
            oid = c["order"]["oid"]
            self.attempts[oid] = self.attempts.get(oid, 0) + 1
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