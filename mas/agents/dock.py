"""Дефицитный ресурс: m погрузочных слотов хаба. FIFO-очередь + watchdog."""
from ..core import Agent


class DockAgent(Agent):
    def __init__(self, aid, engine, cfg):
        super().__init__(aid, engine)
        self.cfg = cfg
        self.busy = {}     # courier -> поколение гранта (для watchdog)
        self.queue = []    # [(courier, oid)]
        self._gen = 0

    def _grant(self, cid, oid):
        self._gen += 1
        g = self._gen
        self.busy[cid] = g
        self.send(cid, "INFORM", {"kind": "granted"}, protocol="dock", conv=oid)
        self.after(self.cfg.load_time + self.cfg.grace, self._watchdog, cid, g)

    def _watchdog(self, cid, g):
        if self.busy.get(cid) == g:      # слот не освобождён вовремя — принудительно
            del self.busy[cid]
            self.send("monitor", "INFORM", {"kind": "slot_timeout", "courier": cid},
                      protocol="audit")
            self._pump()

    def _pump(self):
        while self.queue and len(self.busy) < self.cfg.dock_slots:
            cid, oid = self.queue.pop(0)
            self._grant(cid, oid)

    def handle(self, msg):
        p, c = msg.performative, msg.content
        if p == "REQUEST" and c.get("action") == "reserve":
            if msg.sender in self.busy or any(q[0] == msg.sender for q in self.queue):
                return                   # идемпотентность повторного запроса
            if len(self.busy) < self.cfg.dock_slots:
                self._grant(msg.sender, c.get("oid", "-"))
            else:
                self.queue.append((msg.sender, c.get("oid", "-")))
        elif p == "INFORM" and c.get("kind") == "release":
            if self.busy.pop(msg.sender, None) is not None:
                self._pump()
        elif p == "CANCEL":
            self.queue = [q for q in self.queue if q[0] != msg.sender]
            if self.busy.pop(msg.sender, None) is not None:
                self._pump()