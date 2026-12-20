"""Дефекты канала и инъекции в канал доставки (противник: подмножество Dolev–Yao).

FaultBus оборачивает Engine._deliver: drop/dup/jitter/tamper с seed-RNG.
Ставится ПОСЛЕ install_security: порядок «канал → верификация → агент».
inject() — инъекция кадра прямо в очередь доставки, МИМО Engine.send:
противник не имеет ключей честных агентов и не пользуется их API.
"""
from __future__ import annotations
import copy


class FaultBus:
    def __init__(self, engine, rng, drop=0.0, dup=0.0, jitter=0.0, tamper=0.0,
                 tamper_fn=None, by=None):
        self.rng = rng
        self.stats = {"drop": 0, "dup": 0, "tamper": 0, "jitter": 0}
        orig = engine._deliver

        def deliver(rid, msg):
            if by is not None and not by(msg):
                orig(rid, msg)
                return
            if rng.random() < drop:
                self.stats["drop"] += 1
                return
            m = msg
            if tamper and rng.random() < tamper:
                m = copy.deepcopy(msg)
                self.stats["tamper"] += 1
                if tamper_fn:
                    tamper_fn(m)
            if dup and rng.random() < dup:
                self.stats["dup"] += 1
                engine.schedule(0.1, orig, rid, copy.deepcopy(m))
            if jitter:
                self.stats["jitter"] += 1
                engine.schedule(rng.uniform(0, jitter), orig, rid, m)
            else:
                orig(rid, m)

        engine._deliver = deliver


def install_sniffer(engine, sink):
    """Перехват кадров на приёме (внутренняя обёртка, под верификацией): sink(rid, msg)."""
    orig = engine._deliver

    def deliver(rid, msg):
        sink(rid, msg)
        orig(rid, msg)

    engine._deliver = deliver


def inject(engine, rid, msg, entry=None, delay=None):
    """Инъекция кадра в канал доставки (спуфинг/replay), мимо Engine.send."""
    d = engine.latency if delay is None else delay
    fn = entry if entry is not None else engine._deliver
    engine.schedule(d, fn, rid, msg)