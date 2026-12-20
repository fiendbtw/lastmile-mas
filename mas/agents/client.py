"""Заказчик: пуассоновский поток заказов с дедлайнами и приоритетами."""
from ..core import Agent
from ..world import manhattan


class ClientAgent(Agent):
    def __init__(self, aid, engine, cfg):
        super().__init__(aid, engine)
        self.cfg = cfg
        self.sent = 0
        self.confirmed = 0
        self.after(1.0, self._next)

    def _next(self):
        if self.sent >= self.cfg.n_orders:
            return
        self._spawn()
        self.after(self.e.rng.expovariate(self.cfg.order_rate), self._next)

    def _spawn(self):
        rng, cfg = self.e.rng, self.cfg
        while True:
            dest = (rng.randrange(cfg.grid), rng.randrange(cfg.grid))
            if dest != cfg.depot:
                break
        pr = rng.choices(["critical", "normal", "low"], weights=[15, 60, 25])[0]
        dist = manhattan(cfg.depot, dest)
        released = self.e.now
        # ЛР3: дедлайн параметризован (дефолты 2.2 / 120..360 воспроизводят ЛР2)
        deadline = (released + cfg.load_time + cfg.deadline_k * dist
                    + rng.uniform(*cfg.deadline_slack))
        reward = round((8 + 1.3 * dist) * (1.8 if pr == "critical" else 1.0), 1)
        order = {"oid": f"o{self.sent + 1:03d}", "dest": dest,
                 "released": round(released, 1), "deadline": round(deadline, 1),
                 "priority": pr, "reward": reward, "penalty": round(0.6 * reward, 1)}
        self.sent += 1
        self.send("dispatcher", "REQUEST", {"order": order},
                  protocol="intake", conv=order["oid"])

    def handle(self, msg):
        if msg.performative == "CONFIRM":
            self.confirmed += 1