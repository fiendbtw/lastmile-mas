"""Дискретно-событийное ядро и шина сообщений.

Никаких готовых MAS-фреймворков: событийный цикл, адресация, доставка
и трассировка сообщений реализованы вручную (требование ТЗ ЛР1).
"""
from __future__ import annotations

import heapq
import itertools
import json
import random
from collections import deque
from dataclasses import dataclass
from typing import Callable, Optional


@dataclass
class Message:
    """FIPA-ACL-подобное сообщение."""
    sender: str
    receiver: str            # id агента, "@роль" (multicast) или "*" (broadcast)
    performative: str        # CFP, PROPOSE, REFUSE, ACCEPT-PROPOSAL, ...
    content: dict
    protocol: str = "-"
    conv: str = "-"          # conversation id (обычно oid заказа)
    ts: float = 0.0          # логическое время отправки
    mid: int = 0

    def to_dict(self) -> dict:
        return {"mid": self.mid, "ts": round(self.ts, 2),
                "sender": self.sender, "receiver": self.receiver,
                "performative": self.performative, "protocol": self.protocol,
                "conv": self.conv, "content": self.content}


class Engine:
    """Событийный цикл + асинхронная шина с задержкой доставки."""

    def __init__(self, seed: int = 42, latency: float = 0.5,
                 trace_path: Optional[str] = None):
        self.now = 0.0
        self.latency = latency
        self.rng = random.Random(seed)          # детерминизм: один seed = один прогон
        self.agents: dict[str, "Agent"] = {}
        self.roles: dict[str, list[str]] = {}
        self.taps: list[Callable] = []          # пассивный аудит (Monitor), сообщения не считает
        self.msg_count = 0
        self.recent: deque = deque(maxlen=400)  # хвост трассы для UI
        self._q: list = []
        self._seq = itertools.count()
        self._trace = open(trace_path, "w", encoding="utf-8") if trace_path else None

    def register(self, agent: "Agent", roles: tuple[str, ...] = ()):
        self.agents[agent.aid] = agent
        for r in roles:
            self.roles.setdefault(r, []).append(agent.aid)

    # ---- события ----
    def schedule(self, delay: float, fn: Callable, *args, **kwargs):
        heapq.heappush(self._q, (self.now + delay, next(self._seq), fn, args, kwargs))

    def step(self) -> bool:
        if not self._q:
            return False
        t, _, fn, args, kwargs = heapq.heappop(self._q)
        self.now = t
        fn(*args, **kwargs)
        return True

    def run_until(self, t: float, max_events: int = 100_000):
        n = 0
        while self._q and self._q[0][0] <= t and n < max_events:
            self.step()
            n += 1

    # ---- сообщения ----
    def send(self, msg: Message):
        msg.ts = self.now
        msg.mid = next(self._seq)
        self.msg_count += 1
        d = msg.to_dict()
        self.recent.append(d)
        if self._trace:
            self._trace.write(json.dumps(d, ensure_ascii=False) + "\n")
        for tap in self.taps:                   # аудит видит сообщение в момент отправки
            tap(msg)
        if msg.receiver == "*":
            targets = [a for a in self.agents if a != msg.sender]
        elif msg.receiver.startswith("@"):
            targets = list(self.roles.get(msg.receiver[1:], []))
        else:
            targets = [msg.receiver]
        for rid in targets:
            self.schedule(self.latency, self._deliver, rid, msg)

    def _deliver(self, rid: str, msg: Message):
        ag = self.agents.get(rid)
        if ag is not None and ag.alive:
            ag.handle(msg)

    def close(self):
        if self._trace:
            self._trace.close()
            self._trace = None


class Agent:
    """Базовый агент: только локальное состояние, всё остальное — сообщения."""

    def __init__(self, aid: str, engine: Engine):
        self.aid = aid
        self.e = engine
        self.alive = True

    def send(self, to: str, perf: str, content: dict | None = None,
             protocol: str = "-", conv: str = "-"):
        self.e.send(Message(self.aid, to, perf, content or {}, protocol, conv))

    def after(self, delay: float, fn: Callable, *args, **kwargs):
        self.e.schedule(delay, fn, *args, **kwargs)

    def handle(self, msg: Message):
        pass