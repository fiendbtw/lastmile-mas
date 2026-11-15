"""Брокер доверия: репутация = сглаженная доля выполнений в срок (Лаплас)."""
from ..core import Agent


class TrustAgent(Agent):
    def __init__(self, aid, engine):
        super().__init__(aid, engine)
        self.n = {}
        self.ok = {}

    def handle(self, msg):
        if msg.performative == "INFORM" and msg.content.get("kind") == "outcome":
            cid = msg.content["courier"]
            self.n[cid] = self.n.get(cid, 0) + 1
            self.ok[cid] = self.ok.get(cid, 0) + int(msg.content["on_time"])
            scores = {c: (self.ok[c] + 1) / (self.n[c] + 2) for c in self.n}
            self.send("dispatcher", "INFORM",
                      {"kind": "reputation", "scores": scores}, protocol="trust")