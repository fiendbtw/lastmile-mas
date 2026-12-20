"""Курьер: двухуровневое поведение.

Делиберативный слой: участвовать ли в торгах, какая ставка (локальная полезность),
стоит ли выкупать позицию в очереди дока (ЛР3: протокол neg), стоит ли срывать
сделку (ЛР3: дефолт и сдерживание санкцией).
Реактивный слой: FSM исполнения IDLE -> TO_DEPOT -> WAIT_SLOT -> LOADING -> TO_CUSTOMER.
Истинное состояние (pos, скорость, себестоимость, ценность времени) — приватно;
диспетчер и док знают лишь то, что курьер сообщил.
"""
from ..core import Agent
from ..world import manhattan
from ..negotiation import (PROTOCOL as NEG, wait_cost, buyer_offer, seller_ask,
                           late_risk)


class CourierAgent(Agent):
    def __init__(self, aid, engine, cfg, speed):
        super().__init__(aid, engine)
        self.cfg = cfg
        self.speed = speed
        self.pos = cfg.depot
        self.status = "IDLE"
        self.leg = None            # ((x0,y0),(x1,y1),t0,t1) — для интерполяции в UI
        self.order = None
        self.profit = 0.0
        self.distance = 0.0
        self.n_delivered = 0
        self.n_on_time = 0
        self._gen = 0              # поколение: отмена инвалидирует старые таймеры
        self._trip0 = 0.0
        self._bid_ctx = {}         # conv -> order, пока ждём ETA от env
        self.credits = cfg.credits_init   # ЛР3: баланс внутренней валюты
        self._neg = None           # ЛР3: контекст активных переговоров
        self._queue_t0 = None      # ЛР3: момент запроса слота (для старения прав)
        # ЛР3: приватная ценность времени (у быстрого курьера час дороже);
        # доку она неизвестна — арбитр считает по средней cfg.time_value
        self.time_value = cfg.time_value * speed
        # ---- ЛР3: гетерогенная экономика и эгоизм (детерминированно по индексу) ----
        idx = int(aid.rsplit("-", 1)[-1]) if "-" in aid else 1
        u = ((idx * 37) % 100) / 100.0
        self.econ_u = u
        self.selfish = cfg.selfish or (idx <= int(round(cfg.selfish_share * cfg.n_couriers)))
        self.cost_cell = (cfg.cost_per_cell * (1.0 + cfg.cost_spread * (u - 0.5))
                          if cfg.selfish_model == "lr3" else cfg.cost_per_cell)
        self.theta = cfg.selfish_theta * (0.5 + u)   # резервная полезность эгоиста
        self._deals_bought = 0
        self.defaults = 0
        self.deterred = 0
        self.after(0.0, self._set_status, "IDLE")

    # ---------- движение ----------
    def _go(self, to, on_arrive):
        d = manhattan(self.pos, to)
        t = d / self.speed
        self.distance += d
        self.leg = (self.pos, to, self.e.now, self.e.now + t)
        self.after(max(t, 1e-6), self._arrive, self._gen, to, on_arrive)

    def _arrive(self, gen, to, on_arrive):
        if gen != self._gen or not self.alive:
            return
        self.pos = to
        self.leg = None
        on_arrive()

    def pos_at(self, t):
        """Позиция на момент t (L-образный путь) — только для визуализации."""
        if not self.leg:
            return self.pos
        (x0, y0), (x1, y1), t0, t1 = self.leg
        if t >= t1:
            return (x1, y1)
        if t <= t0:
            return (x0, y0)
        dx, dy = x1 - x0, y1 - y0
        adx, ady = abs(dx), abs(dy)
        d = (t - t0) / (t1 - t0) * (adx + ady)
        if d <= adx:
            return (x0 + (d if dx > 0 else -d), y0)
        return (x1, y0 + ((d - adx) if dy > 0 else -(d - adx)))

    def _set_status(self, s):
        self.status = s
        self.send("dispatcher", "INFORM",
                  {"kind": "status", "status": s, "pos": self.pos, "speed": self.speed},
                  protocol="exec")

    # ---------- торги ----------
    def _expected_profit(self, order):
        """ЛР3: ожидаемая прибыль с учётом приватной себестоимости и риска просрочки."""
        route = [self.pos, self.cfg.depot, tuple(order["dest"])]
        dist = sum(manhattan(a, b) for a, b in zip(route, route[1:]))
        finish = self.e.now + dist / self.speed + self.cfg.load_time
        risk = late_risk(finish, order["deadline"], self.cfg.risk_sigma)
        return order["reward"] - self.cost_cell * dist - order["penalty"] * risk

    def _profitable(self, order):
        if self.cfg.selfish_model == "lr3":
            # «снятие сливок»: берём заказ, только если он покрывает резервную полезность
            return self._expected_profit(order) >= self.theta
        route = [self.pos, self.cfg.depot, tuple(order["dest"])]
        cost = self.cfg.cost_per_cell * sum(
            manhattan(a, b) for a, b in zip(route, route[1:]))
        return order["reward"] >= 1.15 * cost

    def _place_bid(self, conv, order, eta, degraded):
        self.send("dispatcher", "PROPOSE",
                  {"oid": order["oid"], "bid": round(eta + self.cfg.load_time, 2),
                   "eta": round(eta, 2), "degraded": degraded},
                  protocol="cnp", conv=conv)

    def _eta_timeout(self, conv):
        order = self._bid_ctx.pop(conv, None)
        if order is not None and self.status == "IDLE":
            route = [self.pos, self.cfg.depot, tuple(order["dest"])]
            eta = sum(manhattan(a, b) for a, b in zip(route, route[1:])) / self.speed
            self._place_bid(conv, order, eta, degraded=True)  # fallback без сервиса ETA

    # ---------- исполнение ----------
    def _accept(self, order):
        self.order = dict(order)
        self._gen += 1
        self._trip0 = self.distance
        self._set_status("TO_DEPOT")
        self._go(self.cfg.depot, self._at_depot)

    def _at_depot(self):
        self._set_status("WAIT_SLOT")
        content = {"action": "reserve", "oid": self.order["oid"]}
        if self.cfg.dock_mechanism != "fifo":
            o = self.order            # ЛР3: публичные поля заказа + заявленная оценка пути
            content.update(order={"deadline": o["deadline"], "priority": o["priority"],
                                  "penalty": o["penalty"]},
                           travel=round(self._travel_left(), 2))
        self._queue_t0 = self.e.now
        self.send("dock", "REQUEST", content, protocol="dock", conv=self.order["oid"])

    def _loaded(self, gen):
        if gen != self._gen or self.order is None:
            return
        self.send("dock", "INFORM", {"kind": "release"},
                  protocol="dock", conv=self.order["oid"])
        self.send("dispatcher", "INFORM", {"kind": "picked", "oid": self.order["oid"]},
                  protocol="exec")
        self._set_status("TO_CUSTOMER")
        self._go(tuple(self.order["dest"]), self._deliver)

    def _deliver(self):
        o = self.order
        late = max(0.0, self.e.now - o["deadline"])
        trip_cost = self.cost_cell * (self.distance - self._trip0)
        self.profit += o["reward"] - trip_cost - (o["penalty"] if late > 0 else 0.0)
        self.n_delivered += 1
        self.n_on_time += int(late == 0)
        self.send("dispatcher", "INFORM", {"kind": "delivered", "oid": o["oid"]},
                  protocol="exec")
        self.order = None
        self._set_status("IDLE")

    # ---------- ЛР3: биржа слотов (переговоры об уступке очереди) ----------
    def _travel_left(self):
        """Приватная оценка оставшегося пути до заказчика, с."""
        return manhattan(self.cfg.depot, tuple(self.order["dest"])) / self.speed

    def _my_wait_cost(self):
        """Приватная резервная цена: цена одного лишнего цикла ожидания слота."""
        o = self.order
        finish = self.e.now + self.cfg.load_time + self._travel_left()
        aging = self.cfg.neg_aging * max(0.0, self.e.now - (self._queue_t0 or self.e.now))
        return round(wait_cost(o["penalty"], finish, o["deadline"], self.cfg.risk_sigma,
                               self.cfg.load_time, self.time_value) + aging, 2)

    def _neg_budget(self):
        return max(0.0, self.credits + self.cfg.debt_limit)

    def _neg_open(self, c):
        nid = c["neg_id"]
        if self.order is None or self.status != "WAIT_SLOT":
            self.send("dock", "INFORM", {"kind": "neg_fail", "neg_id": nid, "rounds": 0},
                      protocol=NEG, conv=nid)
            return
        self._neg = {"id": nid, "peer": c["peer"], "role": c["role"],
                     "res": self._my_wait_cost(), "r": 0}
        if c["role"] == "challenger":
            price = buyer_offer(self._neg["res"], 0, self.cfg.neg_rounds,
                                self.cfg.neg_tactic, self._neg_budget(),
                                open_frac=self.cfg.buyer_open * (0.4 if self.selfish else 1.0))
            self._neg["r"] = 1
            self.send(c["peer"], "PROPOSE-OFFER",
                      {"neg_id": nid, "price": price, "round": 1}, protocol=NEG, conv=nid)

    def _neg_on_offer(self, msg):
        """Продавец (holder): принять предложение или сделать встречное."""
        n, c = self._neg, msg.content
        if n is None or c.get("neg_id") != n["id"] or n["role"] != "holder":
            return
        r = c.get("round", n["r"])
        n["r"] = r
        margin = self.cfg.seller_margin * (1.8 if self.selfish else 1.0)
        ask = seller_ask(n["res"], r, self.cfg.neg_rounds, self.cfg.neg_tactic, margin=margin)
        if c["price"] >= ask - 1e-9:
            self.send(msg.sender, "ACCEPT-OFFER", {"neg_id": n["id"], "price": c["price"]},
                      protocol=NEG, conv=n["id"])
            self.send("dock", "INFORM", {"kind": "neg_deal", "neg_id": n["id"],
                                         "price": c["price"], "rounds": r},
                      protocol=NEG, conv=n["id"])
            self._neg = None
        elif r >= self.cfg.neg_rounds:
            self.send(msg.sender, "REJECT-OFFER", {"neg_id": n["id"]}, protocol=NEG, conv=n["id"])
            self.send("dock", "INFORM", {"kind": "neg_fail", "neg_id": n["id"], "rounds": r},
                      protocol=NEG, conv=n["id"])
            self._neg = None
        else:
            self.send(msg.sender, "COUNTER-OFFER",
                      {"neg_id": n["id"], "price": ask, "round": r}, protocol=NEG, conv=n["id"])

    def _neg_on_counter(self, msg):
        """Покупатель (challenger): принять встречную цену или уступить дальше."""
        n, c = self._neg, msg.content
        if n is None or c.get("neg_id") != n["id"] or n["role"] != "challenger":
            return
        ask, r = c["price"], c.get("round", n["r"])
        if ask <= min(n["res"], self._neg_budget()) + 1e-9:
            self.send(msg.sender, "ACCEPT-OFFER", {"neg_id": n["id"], "price": ask},
                      protocol=NEG, conv=n["id"])
            return                       # о сделке доку сообщает продавец
        if r >= self.cfg.neg_rounds:
            self.send(msg.sender, "REJECT-OFFER", {"neg_id": n["id"]}, protocol=NEG, conv=n["id"])
            self.send("dock", "INFORM", {"kind": "neg_fail", "neg_id": n["id"], "rounds": r},
                      protocol=NEG, conv=n["id"])
            self._neg = None
            return
        price = buyer_offer(n["res"], r + 1, self.cfg.neg_rounds, self.cfg.neg_tactic,
                            self._neg_budget(),
                            open_frac=self.cfg.buyer_open * (0.4 if self.selfish else 1.0))
        n["r"] = r + 1
        self.send(msg.sender, "PROPOSE-OFFER",
                  {"neg_id": n["id"], "price": price, "round": r + 1}, protocol=NEG, conv=n["id"])

    def _neg_on_accept(self, msg):
        n, c = self._neg, msg.content
        if n is None or c.get("neg_id") != n["id"]:
            return
        if n["role"] == "holder":        # покупатель принял мою цену — оформляю сделку
            self.send("dock", "INFORM", {"kind": "neg_deal", "neg_id": n["id"],
                                         "price": c["price"], "rounds": n["r"]},
                      protocol=NEG, conv=n["id"])
        self._neg = None

    # ---------- ЛР3: дефолт по сделке и сдерживание санкцией ----------
    def _maybe_default(self):
        """Эгоист срывает выкупленную сделку, если штраф не съедает выгоду."""
        if not self.selfish or self.cfg.default_every <= 0 or self.order is None:
            return
        if self._deals_bought % self.cfg.default_every != 0:
            return
        gain = 0.5 * self.order["reward"]        # выгода «сбросить» заказ и взять новый
        if self.cfg.sanction_credits >= gain:    # сдерживание: наказание дороже выгоды
            self.deterred += 1
            return
        oid = self.order["oid"]
        self.defaults += 1
        self.send("dispatcher", "FAILURE", {"oid": oid, "reason": "default"}, protocol="exec")
        self.send("dock", "INFORM", {"kind": "default", "oid": oid},
                  protocol="dock", conv=oid)
        self.send("dock", "CANCEL", {"action": "cancel"}, protocol="dock")
        self.order = None
        self._neg = None
        self._gen += 1
        self.leg = None
        self._set_status("IDLE")

    # ---------- входящие ----------
    def handle(self, msg):
        p, c = msg.performative, msg.content

        if p == "CFP":
            order = c["order"]
            if self.status != "IDLE" or self.order is not None:
                self.send("dispatcher", "REFUSE", {"oid": order["oid"], "reason": "busy"},
                          protocol="cnp", conv=msg.conv)
                return
            if self.selfish and not self._profitable(order):
                self.send("dispatcher", "REFUSE",
                          {"oid": order["oid"], "reason": "unprofitable"},
                          protocol="cnp", conv=msg.conv)
                return
            self._bid_ctx[msg.conv] = order
            self.send("env", "QUERY-REF",
                      {"kind": "eta",
                       "route": [self.pos, self.cfg.depot, order["dest"]],
                       "speed": self.speed},
                      protocol="eta", conv=msg.conv)
            self.after(self.cfg.eta_timeout, self._eta_timeout, msg.conv)

        elif p == "INFORM-REF" and c.get("kind") == "eta":
            order = self._bid_ctx.pop(msg.conv, None)
            if order is not None and self.status == "IDLE":
                self._place_bid(msg.conv, order, c["eta"], degraded=False)

        elif p in ("ACCEPT-PROPOSAL", "REQUEST") and "order" in c:
            order = c["order"]
            if self.status != "IDLE" or self.order is not None:
                self.send("dispatcher", "FAILURE", {"oid": order["oid"], "reason": "busy"},
                          protocol=msg.protocol, conv=msg.conv)
                return
            if self.selfish and not self._profitable(order):
                self.send("dispatcher", "REFUSE",
                          {"oid": order["oid"], "reason": "unprofitable"},
                          protocol=msg.protocol, conv=msg.conv)
                return
            self.send("dispatcher", "AGREE", {"oid": order["oid"]},
                      protocol=msg.protocol, conv=msg.conv)
            self._accept(order)

        elif p == "INFORM" and c.get("kind") == "credits":
            self.credits = c["balance"]          # ЛР3: баланс приходит адресно от биржи

        elif p == "INFORM" and c.get("kind") == "transfer":
            self.credits = c["balance"]
            if c.get("reason") == "deal" and c.get("from") == self.aid:
                self._deals_bought += 1
                self._maybe_default()

        elif p == "INFORM" and c.get("kind") == "sanction":
            self.credits = c["balance"]

        elif p == "INFORM" and c.get("kind") == "neg_open":
            self._neg_open(c)

        elif p == "PROPOSE-OFFER":
            self._neg_on_offer(msg)

        elif p == "COUNTER-OFFER":
            self._neg_on_counter(msg)

        elif p in ("ACCEPT-OFFER", "REJECT-OFFER"):
            self._neg_on_accept(msg)

        elif p == "INFORM" and c.get("kind") == "neg_close":
            self._neg = None

        elif p == "INFORM" and c.get("kind") == "granted":
            if self.order is None or self.status != "WAIT_SLOT":
                # грант пришёл после отмены — немедленно освобождаем слот
                self.send("dock", "INFORM", {"kind": "release"},
                          protocol="dock", conv=msg.conv)
                return
            self._set_status("LOADING")
            self.after(self.cfg.load_time, self._loaded, self._gen)

        elif p == "CANCEL":
            if (self.order and self.order["oid"] == c.get("oid")
                    and self.status in ("TO_DEPOT", "WAIT_SLOT")):
                self.send("dock", "CANCEL", {"action": "cancel"}, protocol="dock")
                self._neg = None
                self.order = None
                self._gen += 1
                self.leg = None
                self._set_status("IDLE")