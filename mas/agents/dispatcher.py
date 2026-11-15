"""Диспетчер-фасилитатор: реестр заказов + два сменных механизма распределения.

Важно: диспетчер НЕ знает истинного состояния курьеров — только их сообщения
(убеждения beliefs могут устаревать; гонки разрешаются через FAILURE/REFUSE).
"""
from ..core import Agent
from ..world import manhattan, PRIORITY_RANK


class DispatcherAgent(Agent):
    def __init__(self, aid, engine, cfg):
        super().__init__(aid, engine)
        self.cfg = cfg
        self.mechanism = cfg.mechanism
        self.orders = {}        # oid -> заказ + state/assigned
        self.beliefs = {}       # cid -> {status, pos, speed, ts}
        self.auctions = {}      # oid -> {bids, refused, started}
        self.pending = []
        self.reputation = {}
        self.coord_times = []   # CNP: время CFP -> award
        self.tardiness = []
        self.delivered = 0

    # ---------- реестр ----------
    def _register(self, order):
        o = dict(order)
        o.update(state="NEW", assigned=None)
        self.orders[o["oid"]] = o
        self.pending.append(o["oid"])
        self.after(0.0, self._pump)

    def _sorted_pending(self):
        return sorted(self.pending,
                      key=lambda oid: (PRIORITY_RANK[self.orders[oid]["priority"]],
                                       self.orders[oid]["released"]))

    @staticmethod
    def _payload(o):
        return {k: o[k] for k in
                ("oid", "dest", "released", "deadline", "priority", "reward", "penalty")}

    # ---------- механизм 1: централизованная жадная диспетчеризация ----------
    def _try_central(self, o):
        cands = [cid for cid, b in self.beliefs.items() if b["status"] == "IDLE"]
        if not cands:
            return
        def cost(cid):
            b = self.beliefs[cid]
            return (manhattan(b["pos"], self.cfg.depot)
                    + manhattan(self.cfg.depot, o["dest"])) / b["speed"]
        cid = min(cands, key=lambda c: (cost(c), c))
        o["state"] = "OFFERED"
        o["assigned"] = cid
        self.pending.remove(o["oid"])
        self.send(cid, "REQUEST", {"action": "assign", "order": self._payload(o)},
                  protocol="assign", conv=o["oid"])

    # ---------- механизм 2: Contract Net (FIPA), реализован вручную ----------
    def _announce(self, o):
        o["state"] = "ANNOUNCED"
        if o["oid"] in self.pending:
            self.pending.remove(o["oid"])
        self.auctions[o["oid"]] = {"bids": {}, "refused": set(), "started": self.e.now}
        self.send("@courier", "CFP", {"order": self._payload(o)},
                  protocol="cnp", conv=o["oid"])
        self.after(self.cfg.bid_timeout, self._close, o["oid"])

    def _close(self, oid):
        a = self.auctions.pop(oid, None)
        if a is None:
            return  # аукцион уже закрыт досрочно (все ответили)
        o = self.orders[oid]
        if a["bids"]:
            cid = min(a["bids"], key=lambda c: (a["bids"][c], c))
            o["state"] = "ASSIGNED"
            o["assigned"] = cid
            self.coord_times.append(self.e.now - a["started"])
            self.send(cid, "ACCEPT-PROPOSAL", {"order": self._payload(o)},
                      protocol="cnp", conv=oid)
            for other in a["bids"]:
                if other != cid:
                    self.send(other, "REJECT-PROPOSAL", {"oid": oid},
                              protocol="cnp", conv=oid)
        else:
            o["state"] = "NEW"
            o["assigned"] = None
            self.pending.append(oid)
            self.after(5.0, self._pump)  # повтор; риск голодания — материал ЛР3

    def _pump(self):
        for oid in self._sorted_pending():
            o = self.orders[oid]
            if self.mechanism == "central":
                self._try_central(o)
            elif oid not in self.auctions and o["state"] == "NEW":
                self._announce(o)

    def _requeue(self, oid, delay=0.5):
        o = self.orders.get(oid)
        if o and o["state"] in ("ASSIGNED", "OFFERED"):
            o["state"] = "NEW"
            o["assigned"] = None
            self.pending.append(oid)
            self.after(delay, self._pump)

    def _delivered(self, msg):
        o = self.orders.get(msg.content["oid"])
        if not o or o["state"] == "DELIVERED":
            return
        o["state"] = "DELIVERED"
        o["delivered_at"] = msg.ts
        late = max(0.0, msg.ts - o["deadline"])
        self.tardiness.append(late)
        self.delivered += 1
        self.send("client", "CONFIRM",
                  {"oid": o["oid"], "at": msg.ts, "tardiness": round(late, 1)},
                  protocol="intake", conv=o["oid"])
        self.send("trust", "INFORM",
                  {"kind": "outcome", "courier": msg.sender,
                   "oid": o["oid"], "on_time": late == 0}, protocol="trust")
        self.after(0.0, self._pump)

    # ---------- входящие ----------
    def handle(self, msg):
        p, c = msg.performative, msg.content

        if p == "REQUEST" and "order" in c:                 # от клиента
            self._register(c["order"])

        elif p == "PROPOSE":
            a = self.auctions.get(msg.conv)
            if a is not None:
                a["bids"][msg.sender] = c["bid"]
                if len(a["bids"]) + len(a["refused"]) >= self.cfg.n_couriers:
                    self._close(msg.conv)

        elif p == "REFUSE" and msg.protocol == "cnp":
            a = self.auctions.get(msg.conv)
            if a is not None:
                a["refused"].add(msg.sender)
                if len(a["bids"]) + len(a["refused"]) >= self.cfg.n_couriers:
                    self._close(msg.conv)

        elif p in ("FAILURE", "REFUSE"):                    # гонка/эгоизм при назначении
            if self.orders.get(c.get("oid"), {}).get("assigned") == msg.sender:
                self._requeue(c["oid"])

        elif p == "AGREE":
            o = self.orders.get(c["oid"])
            if o:
                o["state"] = "ASSIGNED"

        elif p == "INFORM" and msg.protocol == "exec":
            kind = c.get("kind")
            if kind == "status":
                self.beliefs[msg.sender] = {"status": c["status"],
                                            "pos": tuple(c["pos"]),
                                            "speed": c.get("speed", 1.0), "ts": msg.ts}
                self.after(0.0, self._pump)
            elif kind == "picked":
                o = self.orders.get(c["oid"])
                if o:
                    o["state"] = "PICKED"
            elif kind == "delivered":
                self._delivered(msg)

        elif p == "INFORM" and msg.protocol == "trust":
            self.reputation = c.get("scores", {})