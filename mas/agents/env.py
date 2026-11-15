"""Среда: единственный владелец 'истины' о карте + внешний сервис ETA."""
from ..core import Agent
from ..world import manhattan


class EnvAgent(Agent):
    """up=False моделирует отказ внешнего средства (сценарий ЛР4)."""

    def __init__(self, aid, engine, cfg):
        super().__init__(aid, engine)
        self.cfg = cfg
        self.up = True

    def handle(self, msg):
        if msg.performative == "QUERY-REF" and msg.content.get("kind") == "eta":
            if not self.up:
                return  # сервис недоступен — ответа нет, у курьера сработает timeout
            route = msg.content["route"]
            speed = msg.content["speed"]
            eta = sum(manhattan(a, b) for a, b in zip(route, route[1:])) / speed
            self.send(msg.sender, "INFORM-REF", {"kind": "eta", "eta": eta},
                      protocol=msg.protocol, conv=msg.conv)