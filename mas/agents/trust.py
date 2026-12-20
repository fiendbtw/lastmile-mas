"""Брокер доверия: репутация, инциденты, реабилитация (ЛР1 + ЛР3).

ЛР1/ЛР2: репутация = сглаженная доля выполнений в срок (оценка Лапласа),
публикуется диспетчеру. Поведение в режиме dock_mechanism="fifo" не изменено.

ЛР3: дополнительно ведётся EWMA-репутация r_i ∈ [0,1]:
    успех:  r ← r + α·(1 − r);   просрочка: r ← r + α·(0 − r);
    инцидент (дефолт по сделке, удержание слота): r ← max(0, r − penalty).
Реабилитация естественная: вклад инцидента затухает как (1−α)^k за k успешных
доставок. Репутация публикуется бирже (доку) и влияет на допуск и арбитраж.
"""
from ..core import Agent


class TrustAgent(Agent):
    def __init__(self, aid, engine, cfg=None):
        super().__init__(aid, engine)
        self.cfg = cfg
        self.n = {}
        self.ok = {}
        self.r = {}            # ЛР3: EWMA-репутация
        self.incidents = {}

    def _cfg(self, name, default):
        return getattr(self.cfg, name, default) if self.cfg is not None else default

    def _publish(self):
        scores = {c: (self.ok[c] + 1) / (self.n[c] + 2) for c in self.n}
        self.send("dispatcher", "INFORM",
                  {"kind": "reputation", "scores": scores}, protocol="trust")
        if self._cfg("dock_mechanism", "fifo") != "fifo":
            self.send("dock", "INFORM",
                      {"kind": "reputation", "scores": dict(self.r)}, protocol="trust")

    def handle(self, msg):
        if msg.performative != "INFORM":
            return
        c = msg.content
        kind = c.get("kind")

        if kind == "outcome":
            cid = c["courier"]
            self.n[cid] = self.n.get(cid, 0) + 1
            self.ok[cid] = self.ok.get(cid, 0) + int(c["on_time"])
            a = self._cfg("rep_alpha", 0.2)
            prev = self.r.get(cid, 0.5)
            target = 1.0 if c["on_time"] else 0.0
            self.r[cid] = round(prev + a * (target - prev), 4)
            self._publish()

        elif kind == "incident":                     # ЛР3: дефолт / удержание слота
            cid = c["courier"]
            self.incidents[cid] = self.incidents.get(cid, 0) + 1
            prev = self.r.get(cid, 0.5)
            self.r[cid] = round(max(0.0, prev - self._cfg("rep_penalty", 0.35)), 4)
            self._publish()