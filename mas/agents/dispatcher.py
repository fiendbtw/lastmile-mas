"""Диспетчер-фасилитатор: реестр заказов + четыре сменных механизма (ЛР2)
и защита от голодания «непопулярных» заказов (ЛР3).

Механизмы распределения (ЛР2):
  central — жадное назначение по убеждениям (beliefs), по одному заказу;
  cnp     — параллельный Contract Net;
  ssi     — последовательный однолотовый аукцион;
  batch   — окно накопления Δ + точное назначение (венгерский алгоритм).

ЛР3: эгоисты отказываются от невыгодных заказов («снятие сливок»). Без защиты
заказ вечно переадресуется одному и тому же ближайшему эгоисту (livelock).
Введены два явных правила (включаются starve_guard при selfish_model="lr3"):
  1) персональный отвод: отказавшийся курьер исключается из кандидатов по этому
     заказу на refuse_cooldown секунд (в batch — запретительная стоимость пары);
  2) эскалация вознаграждения (surge) по двум независимым триггерам:
     а) refuse_round отказов по заказу; б) surge_after секунд ожидания в NEW.
     Надбавка растёт до subsidy_max, круг отводов обнуляется.
В режиме ЛР1/ЛР2 отказов «unprofitable» не возникает и защита неактивна,
поэтому поведение и трафик совпадают с ЛР2 бит-в-бит.

Диспетчер НЕ знает истинного состояния курьеров — только их сообщения.
"""
from ..core import Agent
from ..world import manhattan, PRIORITY_RANK
from ..allocation import solve_assignment

MECHANISMS = ("central", "cnp", "ssi", "batch")
BIG = 1e6


class DispatcherAgent(Agent):
    def __init__(self, aid, engine, cfg):
        super().__init__(aid, engine)
        self.cfg = cfg
        self.mechanism = cfg.mechanism
        self.orders = {}
        self.beliefs = {}
        self.auctions = {}
        self.pending = []
        self.reputation = {}
        self.coord_times = []   # CNP/SSI: время CFP -> award
        self.tardiness = []
        self.delivered = 0
        # телеметрия ЛР2
        self.assign_delays = []
        self._first_award = {}
        self.belief_ages = []
        self.requeues = 0
        self._batch_timer = False
        # ЛР3: защита от голодания
        self.refused = {}       # oid -> {cid: момент отказа «невыгодно»}
        self.subsidies = 0.0    # суммарная надбавка (surge)
        self.n_subsidized = 0   # доставлено заказов с надбавкой
        self.escalations = 0

    # ---------- реестр ----------
    def _register(self, order):
        o = dict(order)
        o.update(state="NEW", assigned=None, bonus=0.0, n_refuse=0, last_surge=self.e.now)
        self.orders[o["oid"]] = o
        self.pending.append(o["oid"])
        self.after(0.0, self._pump)

    def _sorted_pending(self):
        return sorted(self.pending,
                      key=lambda oid: (PRIORITY_RANK[self.orders[oid]["priority"]],
                                       self.orders[oid]["released"]))

    @staticmethod
    def _payload(o):
        p = {k: o[k] for k in
             ("oid", "dest", "released", "deadline", "priority", "reward", "penalty")}
        if o.get("bonus"):
            p["reward"] = round(p["reward"] + o["bonus"], 1)   # ЛР3: надбавка за непопулярность
        return p

    # ---------- ЛР3: отвод отказавшихся и эскалация вознаграждения ----------
    def _guard(self):
        return self.cfg.starve_guard and self.cfg.selfish_model == "lr3"

    def _eligible(self, oid, cid):
        if not self._guard():
            return True
        t = self.refused.get(oid, {}).get(cid)
        return t is None or (self.e.now - t) >= self.cfg.refuse_cooldown

    def _note_refusal(self, oid, cid):
        if not self._guard() or oid not in self.orders:
            return
        o = self.orders[oid]
        self.refused.setdefault(oid, {})[cid] = self.e.now
        o["n_refuse"] = o.get("n_refuse", 0) + 1
        if (len(self.refused[oid]) >= self.cfg.n_couriers
                or o["n_refuse"] >= self.cfg.refuse_round):
            self._escalate(oid)

    def _escalate(self, oid):
        """Надбавка за непопулярность: заказ, который никто не берёт, дорожает."""
        o = self.orders.get(oid)
        if o is None or o["state"] not in ("NEW", "ANNOUNCED", "OFFERED"):
            return
        o["last_surge"] = self.e.now
        if o.get("bonus", 0.0) >= self.cfg.subsidy_max:
            return
        o["bonus"] = round(o.get("bonus", 0.0) + self.cfg.subsidy_step, 1)
        o["n_refuse"] = 0
        self.subsidies = round(self.subsidies + self.cfg.subsidy_step, 1)
        self.escalations += 1
        self.refused.pop(oid, None)

    def _surge_sweep(self):
        """Второй триггер: долгое ожидание в NEW само по себе повышает ставку."""
        for oid in list(self.pending):
            o = self.orders.get(oid)
            if o is None or o["state"] != "NEW":
                continue
            t0 = max(o["released"], o.get("last_surge", o["released"]))
            if self.e.now - t0 >= self.cfg.surge_after:
                self._escalate(oid)

    def _mark_award(self, o, cid):
        """Телеметрия: задержка первого назначения и возраст убеждения."""
        if o["oid"] not in self._first_award:
            self._first_award[o["oid"]] = self.e.now
            self.assign_delays.append(self.e.now - o["released"])
        b = self.beliefs.get(cid)
        if b is not None and self.mechanism in ("central", "batch"):
            self.belief_ages.append(self.e.now - b["ts"])

    # ---------- механизм 1: централизованная жадная диспетчеризация (ЛР1) ----------
    def _try_central(self, o):
        cands = [cid for cid, b in self.beliefs.items()
                 if b["status"] == "IDLE" and self._eligible(o["oid"], cid)]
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
        self._mark_award(o, cid)
        self.send(cid, "REQUEST", {"action": "assign", "order": self._payload(o)},
                  protocol="assign", conv=o["oid"])

    # ---------- механизмы 2/3: Contract Net (параллельный) и SSI ----------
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
            return
        o = self.orders[oid]
        if a["bids"]:
            cid = min(a["bids"], key=lambda c: (a["bids"][c], c))
            o["state"] = "ASSIGNED"
            o["assigned"] = cid
            self.coord_times.append(self.e.now - a["started"])
            self._mark_award(o, cid)
            self.send(cid, "ACCEPT-PROPOSAL", {"order": self._payload(o)},
                      protocol="cnp", conv=oid)
            for other in a["bids"]:
                if other != cid:
                    self.send(other, "REJECT-PROPOSAL", {"oid": oid},
                              protocol="cnp", conv=oid)
            if self.mechanism == "ssi":
                self.after(0.0, self._pump)
        else:
            o["state"] = "NEW"
            o["assigned"] = None
            self.pending.append(oid)
            self.after(5.0, self._pump)

    # ---------- механизм 4: пакетная оптимальная диспетчеризация ----------
    def _batch_tick(self):
        self._batch_timer = False
        if self.mechanism != "batch" or not self.pending:
            return
        occupied = {o["assigned"] for o in self.orders.values()
                    if o["state"] in ("OFFERED", "ASSIGNED", "PICKED") and o["assigned"]}
        idle = sorted(cid for cid, b in self.beliefs.items()
                      if b["status"] == "IDLE" and cid not in occupied)
        jobs = self._sorted_pending()
        if not idle or not jobs:
            return
        cost = [[(manhattan(self.beliefs[cid]["pos"], self.cfg.depot)
                  + manhattan(self.cfg.depot, self.orders[oid]["dest"]))
                 / self.beliefs[cid]["speed"]
                 if self._eligible(oid, cid) else BIG      # ЛР3: отвод отказавшегося
                 for oid in jobs] for cid in idle]
        for i, j in solve_assignment(cost):
            if cost[i][j] >= BIG:
                continue                                   # пара запрещена — заказ ждёт
            cid, oid = idle[i], jobs[j]
            o = self.orders[oid]
            o["state"] = "OFFERED"
            o["assigned"] = cid
            self.pending.remove(oid)
            self._mark_award(o, cid)
            self.send(cid, "REQUEST", {"action": "assign", "order": self._payload(o)},
                      protocol="assign", conv=oid)
        if self.pending:
            self.after(0.0, self._pump)

    def _pump(self):
        if self._guard():
            self._surge_sweep()
        if self.mechanism == "batch":
            if self.pending and not self._batch_timer:
                self._batch_timer = True
                self.after(self.cfg.batch_window, self._batch_tick)
            return
        if self.mechanism == "ssi" and self.auctions:
            return
        for oid in self._sorted_pending():
            o = self.orders[oid]
            if self.mechanism == "central":
                self._try_central(o)
            elif oid not in self.auctions and o["state"] == "NEW":
                self._announce(o)
                if self.mechanism == "ssi":
                    break

    def _requeue(self, oid, delay=0.5):
        o = self.orders.get(oid)
        if o and o["state"] in ("ASSIGNED", "OFFERED"):
            o["state"] = "NEW"
            o["assigned"] = None
            self.pending.append(oid)
            self.requeues += 1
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
        if o.get("bonus"):
            self.n_subsidized += 1
        self.refused.pop(o["oid"], None)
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

        # ЛР3: фиксируем отказ «невыгодно» (отвод + эскалация)
        if p == "REFUSE" and c.get("reason") == "unprofitable":
            self._note_refusal(c.get("oid"), msg.sender)

        if p == "REQUEST" and "order" in c:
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

        elif p in ("FAILURE", "REFUSE"):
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