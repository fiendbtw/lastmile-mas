"""Курьер: двухуровневое поведение.

Делиберативный слой: участвовать ли в торгах, какая ставка (локальная полезность).
Реактивный слой: FSM исполнения IDLE -> TO_DEPOT -> WAIT_SLOT -> LOADING -> TO_CUSTOMER.
Истинное состояние (pos, заряд...) — приватно; диспетчер знает лишь то, что курьер сообщил.
"""
from ..core import Agent
from ..world import manhattan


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
    def _profitable(self, order):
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
        self.send("dock", "REQUEST", {"action": "reserve", "oid": self.order["oid"]},
                  protocol="dock", conv=self.order["oid"])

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
        trip_cost = self.cfg.cost_per_cell * (self.distance - self._trip0)
        self.profit += o["reward"] - trip_cost - (o["penalty"] if late > 0 else 0.0)
        self.n_delivered += 1
        self.n_on_time += int(late == 0)
        self.send("dispatcher", "INFORM", {"kind": "delivered", "oid": o["oid"]},
                  protocol="exec")
        self.order = None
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
            if self.cfg.selfish and not self._profitable(order):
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
            if self.cfg.selfish and not self._profitable(order):
                self.send("dispatcher", "REFUSE",
                          {"oid": order["oid"], "reason": "unprofitable"},
                          protocol=msg.protocol, conv=msg.conv)
                return
            self.send("dispatcher", "AGREE", {"oid": order["oid"]},
                      protocol=msg.protocol, conv=msg.conv)
            self._accept(order)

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
                self.order = None
                self._gen += 1
                self.leg = None
                self._set_status("IDLE")