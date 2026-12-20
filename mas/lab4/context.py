"""Контекст ЛР4: связывает симуляцию, защиты, IDS и диверсии.

Порядок обёрток канала (важно):
  1) sniffer (IDS-аудит на приёме + перехват кадров для replay) — ближе всего к агенту;
  2) install_security (подпись/верификация) — если D1/D2 включены;
  3) FaultBus (дефекты канала) — снаружи: «канал → верификация → агент».
Инъекции диверсанта идут через ctx.entry (верифицированный вход), минуя FaultBus.
"""
from __future__ import annotations
import copy
import random
from dataclasses import dataclass

from ..world import manhattan
from .security import KeyRing, install_security
from .faultbus import install_sniffer
from .ids import IDS


@dataclass
class DefenseConfig:
    sign: bool = False             # D1+D2: HMAC-подписи + anti-replay (аутсайдер)
    authority: bool = False        # D6: award только от диспетчера (подпись != полномочие)
    tokens: bool = False           # D3: capability-токены делегирования (I5/I6)
    eta_sanity: bool = False       # D4a: сверка ETA/заявок с локальной моделью
    delivery_proof: bool = False   # D4b: доказательство доставки (грант+погрузка+пик)
    deal_check: bool = False       # D5: цена сделки = акцептованная (анти-shill)
    strike_memory: bool = False    # D5b: персистентная память инцидентов (анти-whitewash)
    timeouts: bool = False         # D8: watchdog назначения/гранта + ретрансмиты
    notes_guard: bool = False      # D9: notes — данные, не инструкции (анти-инъекция)
    ids: bool = False              # D7: авто-карантин по алармам IDS

    @staticmethod
    def full():
        return DefenseConfig(**{k: True for k in DefenseConfig.__dataclass_fields__})

    def names(self):
        return [k for k, v in self.__dict__.items() if v]


class Lab4Context:
    def __init__(self, sim, defense: DefenseConfig, attack_seed: int = 0):
        self.sim, self.e, self.cfg = sim, sim.engine, sim.cfg
        self.defense = defense
        self.kr = KeyRing()
        self.rng = random.Random(sim.cfg.seed * 1_000_003 + attack_seed)
        self.orders_meta = {}      # oid -> заказ (публично из intake)
        self.announced = {}        # oid -> payload из CFP (знания диверсанта)
        self.proof = {}            # oid -> {grant, release, picked}
        self.accepts = {}          # neg_id -> акцептованная цена
        self.confirm_times = []
        self.confirmed_oids = []
        self.captures = []         # перехваченные granted/transfer (для replay)
        self.blacklist = set()     # карантин (IDS -> диспетчер)
        self.stats = {}
        self.attack_msgs = 0
        self.attack_t0 = None
        self.attack_name = None
        self.sec = None
        self.ids = IDS(self)
        self.courier_by_id = {k.aid: k for k in sim.couriers}

        self.e.taps.append(self._tap_send)
        install_sniffer(self.e, self._sniff)
        self.entry = self.e._deliver
        if defense.sign:
            self.sec = install_security(self.e, self.kr, ttl=30.0,
                                        on_reject=self.ids.on_reject)
            self.entry = self.sec["deliver"]

    def bump(self, key, n=1):
        self.stats[key] = self.stats.get(key, 0) + n

    def _tap_send(self, msg):
        p, c = msg.performative, msg.content
        kind = c.get("kind")
        if p == "REQUEST" and msg.protocol == "intake":
            self.orders_meta[c["order"]["oid"]] = c["order"]
        elif p == "CFP":
            self.announced[msg.conv] = c["order"]
        elif p == "INFORM" and kind == "granted":
            self.proof.setdefault(msg.conv, {})["grant"] = msg.receiver
        elif p == "INFORM" and kind == "release":
            self.proof.setdefault(msg.conv, {})["release"] = msg.sender
        elif p == "INFORM" and kind == "picked":
            self.proof.setdefault(c["oid"], {})["picked"] = msg.sender
        elif p == "ACCEPT-OFFER":
            self.accepts[c["neg_id"]] = c["price"]
        elif p == "CONFIRM":
            self.confirm_times.append(self.e.now)
            self.confirmed_oids.append(c["oid"])

    def _sniff(self, rid, msg):
        kind = msg.content.get("kind")
        if kind in ("granted", "transfer") and msg.receiver == rid:
            self.captures.append(copy.deepcopy(msg))
            if len(self.captures) > 60:
                self.captures.pop(0)
        self.ids.audit_delivery(rid, msg)

    def true_eta(self, cid, oid, t):
        """Истинное ETA (привилегия аудитора: телеметрия среды)."""
        k = self.courier_by_id.get(cid)
        o = self.orders_meta.get(oid)
        if k is None or o is None:
            return None
        pos = k.pos_at(t)
        return (manhattan(pos, self.cfg.depot)
                + manhattan(self.cfg.depot, tuple(o["dest"]))) / k.speed