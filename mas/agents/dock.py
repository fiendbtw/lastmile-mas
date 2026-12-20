"""Дефицитный ресурс: m погрузочных слотов хаба.

ЛР1: FIFO-очередь + watchdog — базовая дисциплина «до».
ЛР3: биржа слотов (Dock Exchange), три режима:
  fifo    — как в ЛР1 (baseline «до»);
  arbiter — приоритетная очередь по правилу арбитра (по ДАННЫМ ИЗ СООБЩЕНИЙ курьеров);
  market  — сначала двусторонний торг курьеров (протокол neg), при провале —
            арбитраж с вытеснением и ОБЯЗАТЕЛЬНОЙ компенсацией в кредитах.

Док — владелец ресурса, арбитр и биржа (escrow): ведёт книгу кредитов,
применяет санкции (штраф в фонд + бан на выкуп) и сообщает инциденты брокеру
доверия. Истинное состояние курьеров ему неизвестно — только заявленные оценки.

Начальное распределение прав на очередь (ЛР3/E2, проверка теоремы Коуза):
  fifo       — по времени прибытия (как в ЛР1);
  random     — случайная перестановка (собственный RNG, не трогает поток заказов);
  reputation — по репутации участника.
Каждое изменение состояния слота объявляется в аудит: grant / release /
slot_timeout / slot_revoked (отзыв гранта при гонке «отмена ↔ грант»).
"""
import random

from ..core import Agent
from ..credits import Ledger
from ..negotiation import PROTOCOL, rule_key, entry_wait_cost


class DockAgent(Agent):
    def __init__(self, aid, engine, cfg):
        super().__init__(aid, engine)
        self.cfg = cfg
        self.busy = {}       # courier -> поколение гранта (для watchdog)
        self.queue = []      # заявки: dict(cid, oid, deadline, priority, penalty, travel, ts, rep)
        self._gen = 0
        self.ledger = Ledger(cfg.credits_init, cfg.debt_limit)
        self.neg = None      # активные переговоры (не более одних — урок сериализации ЛР2)
        self._neg_seq = 0
        self.rep = {}        # репутация от брокера доверия
        self.banned = {}     # courier -> момент окончания бана
        # отдельный генератор для начального распределения прав:
        # поток заказов и скорости курьеров остаются идентичными между вариантами
        self._rights_rng = random.Random(cfg.seed * 7919 + 13)
        # телеметрия ЛР3
        self.conflicts = 0
        self.deals = 0
        self.forced = 0
        self.failed = 0
        self.blocked_budget = 0
        self.blocked_rep = 0
        self.revoked = 0
        self.rounds = []
        self.neg_durations = []
        self.compensations = 0.0
        self.sanctions = 0
        self.defaults = 0
        self.fines = 0.0

    # ---------- кредиты (escrow) ----------
    def init_credits(self, ids):
        self.ledger.open(ids)
        self.ledger.open_fund()
        for cid in ids:
            self.send(cid, "INFORM", {"kind": "credits", "balance": self.ledger.balance(cid)},
                      protocol="credit")

    def _transfer(self, src, dst, amount, reason, ref="-"):
        if not self.ledger.transfer(src, dst, amount):
            return False
        for cid in (src, dst):
            self.send(cid, "INFORM", {"kind": "transfer", "from": src, "to": dst,
                                      "amount": amount, "reason": reason, "ref": ref,
                                      "balance": self.ledger.balance(cid)}, protocol="credit")
        self.compensations = round(self.compensations + amount, 2)
        return True

    # ---------- репутация, санкции, реабилитация (ЛР3) ----------
    def _reputation(self, cid):
        return self.rep.get(cid, 0.5)

    def _may_buy(self, cid):
        """Допуск к выкупу приоритета: репутационный порог и бан после санкции."""
        if self.banned.get(cid, -1.0) > self.e.now:
            return False
        return self._reputation(cid) >= self.cfg.rep_gate

    def _sanction(self, cid, reason):
        fine = self.ledger.fine(cid, self.cfg.sanction_credits)
        self.fines = round(self.fines + fine, 2)
        self.sanctions += 1
        if self.cfg.sanction_cooldown > 0:
            self.banned[cid] = self.e.now + self.cfg.sanction_cooldown
        self.send(cid, "INFORM", {"kind": "sanction", "courier": cid, "fine": fine,
                                  "reason": reason, "balance": self.ledger.balance(cid)},
                  protocol="credit")
        self.send("trust", "INFORM", {"kind": "incident", "courier": cid, "reason": reason},
                  protocol="trust")
        self.send("monitor", "INFORM", {"kind": "sanction", "courier": cid, "fine": fine,
                                        "reason": reason}, protocol="audit")

    # ---------- слоты (ЛР1) ----------
    def _grant(self, cid, oid):
        self._gen += 1
        g = self._gen
        self.busy[cid] = g
        self.send(cid, "INFORM", {"kind": "granted"}, protocol="dock", conv=oid)
        self.after(self.cfg.load_time + self.cfg.grace, self._watchdog, cid, g)

    def _watchdog(self, cid, g):
        if self.busy.get(cid) == g:      # слот не освобождён вовремя — принудительно
            del self.busy[cid]
            self.send("monitor", "INFORM", {"kind": "slot_timeout", "courier": cid},
                      protocol="audit")
            if self.cfg.dock_mechanism != "fifo":
                self._sanction(cid, "slot_timeout")
            self._pump()

    def _pump(self):
        if self.cfg.dock_mechanism == "arbiter":
            self.queue.sort(key=lambda e: rule_key(e, self.e.now, self.cfg))
        while self.queue and len(self.busy) < self.cfg.dock_slots:
            e = self.queue.pop(0)
            if self.neg and e["cid"] in (self.neg["holder"], self.neg["challenger"]):
                self._close_neg("grant")
            self._grant(e["cid"], e["oid"])
        self._maybe_open_neg()

    def _apply_rights(self):
        """ЛР3/E2: начальное распределение прав на позиции в очереди."""
        if self.cfg.rights == "random":
            self._rights_rng.shuffle(self.queue)
        elif self.cfg.rights == "reputation":
            self.queue.sort(key=lambda e: (-e["rep"], e["ts"]))

    def _enqueue(self, cid, c):
        o = c.get("order", {})
        self.queue.append({"cid": cid, "oid": c.get("oid", "-"),
                           "deadline": o.get("deadline", 1e9),
                           "priority": o.get("priority", "normal"),
                           "penalty": o.get("penalty", 0.0),
                           "travel": c.get("travel", 0.0), "ts": self.e.now,
                           "rep": self._reputation(cid)})
        if len(self.queue) >= 2:
            self.conflicts += 1
        self._apply_rights()
        self._maybe_open_neg()

    def _idx(self, cid):
        for i, e in enumerate(self.queue):
            if e["cid"] == cid:
                return i
        return None

    # ---------- переговоры (ЛР3) ----------
    def neg_timeout(self):
        """Строгий бюджет: все раунды должны успеть (урок ЛР2 про границы таймаутов)."""
        return 2 * self.cfg.latency * self.cfg.neg_rounds + 1.0

    def _candidates(self):
        """Кто имеет право претендовать на выкуп позиции (репутационный допуск)."""
        return [i for i in range(1, len(self.queue)) if self._may_buy(self.queue[i]["cid"])]

    def _maybe_open_neg(self):
        if self.cfg.dock_mechanism != "market" or self.neg is not None:
            return
        if len(self.queue) < 2 or len(self.busy) < self.cfg.dock_slots:
            return                                  # торг нужен только при дефиците
        cand = self._candidates()
        if not cand:
            self.blocked_rep += 1
            return
        if self.cfg.neg_gate == "value":            # есть ли выигрыш от обмена?
            vals = {i: entry_wait_cost(self.queue[i], self.e.now, self.cfg)
                    for i in range(len(self.queue))}
            j = max(cand, key=lambda i: (vals[i], -i))
            if vals[j] <= vals[0] + 1e-9:
                return                              # ZOPA пуста — обмен неэффективен
        else:
            keys = [rule_key(e, self.e.now, self.cfg) for e in self.queue]
            j = min(cand, key=lambda i: (keys[i], i))
            if keys[j] >= keys[0]:
                return                              # арбитр не видит смысла в обмене
        h, c = self.queue[0], self.queue[j]
        self._neg_seq += 1
        nid = f"neg{self._neg_seq}"
        self.neg = {"id": nid, "holder": h["cid"], "challenger": c["cid"],
                    "started": self.e.now, "rounds": 0}
        for cid, role, peer in ((h["cid"], "holder", c["cid"]),
                                (c["cid"], "challenger", h["cid"])):
            self.send(cid, "INFORM", {"kind": "neg_open", "neg_id": nid,
                                      "role": role, "peer": peer},
                      protocol=PROTOCOL, conv=nid)
        self.after(self.neg_timeout(), self._neg_timeout, nid)

    def _close_neg(self, reason):
        n = self.neg
        if n is None:
            return
        self.neg = None
        self.neg_durations.append(round(self.e.now - n["started"], 2))
        for cid in (n["holder"], n["challenger"]):
            self.send(cid, "INFORM", {"kind": "neg_close", "neg_id": n["id"],
                                      "reason": reason}, protocol=PROTOCOL, conv=n["id"])

    def _abort(self, nid, reason):
        self.send("monitor", "INFORM", {"kind": "neg_abort", "neg_id": nid, "reason": reason},
                  protocol="audit")

    def _finish_fail(self, rounds):
        self.failed += 1
        self.rounds.append(rounds)
        self._close_neg("fail")
        self._arbitrate()
        self._maybe_open_neg()

    def _deal(self, price, rounds):
        n = self.neg
        hi, ci = self._idx(n["holder"]), self._idx(n["challenger"])
        if hi is None or ci is None:
            self._abort(n["id"], "gone")
            self._close_neg("gone")
            return
        if not self._may_buy(n["challenger"]):
            self.blocked_rep += 1
            self._abort(n["id"], "reputation")
            self._finish_fail(rounds)
            return
        if not self._transfer(n["challenger"], n["holder"], price, "deal", ref=n["id"]):
            self.blocked_budget += 1
            self._abort(n["id"], "budget")
            self._finish_fail(rounds)
            return
        self.queue[hi], self.queue[ci] = self.queue[ci], self.queue[hi]
        self.deals += 1
        self.rounds.append(rounds)
        self._close_neg("deal")
        self._pump()

    def _arbitrate(self):
        """Арбитраж: вытеснение права только с обязательной компенсацией (I10)."""
        if len(self.queue) < 2:
            return
        cand = self._candidates()
        if not cand:
            return
        keys = [rule_key(e, self.e.now, self.cfg) for e in self.queue]
        j = min(cand, key=lambda i: (keys[i], i))
        if keys[j] >= keys[0]:
            return
        h, c = self.queue[0], self.queue[j]
        comp = entry_wait_cost(h, self.e.now, self.cfg)   # регулируемая цена компенсации
        if not self._transfer(c["cid"], h["cid"], comp, "preemption"):
            self.blocked_budget += 1
            return
        self.send("monitor", "INFORM", {"kind": "preempt", "courier": h["cid"],
                                        "beneficiary": c["cid"], "comp": comp},
                  protocol="audit")
        self.queue[0], self.queue[j] = self.queue[j], self.queue[0]
        self.forced += 1
        self._pump()

    def _neg_timeout(self, nid):
        n = self.neg
        if n is None or n["id"] != nid:
            return
        self._finish_fail(n["rounds"])

    # ---------- входящие ----------
    def handle(self, msg):
        p, c = msg.performative, msg.content
        if p == "REQUEST" and c.get("action") == "reserve":
            if msg.sender in self.busy or self._idx(msg.sender) is not None:
                return                                # идемпотентность повторного запроса
            if self.cfg.dock_mechanism != "fifo":
                self.ledger.open([msg.sender])
            if len(self.busy) < self.cfg.dock_slots:
                self._grant(msg.sender, c.get("oid", "-"))
            else:
                self._enqueue(msg.sender, c)
        elif p == "INFORM" and c.get("kind") == "release":
            if self.busy.pop(msg.sender, None) is not None:
                self._pump()
        elif p == "CANCEL":
            self.queue = [e for e in self.queue if e["cid"] != msg.sender]
            if self.neg and msg.sender in (self.neg["holder"], self.neg["challenger"]):
                self._close_neg("cancel")
            if self.busy.pop(msg.sender, None) is not None:
                # ЛР3: грант выдан до получения отмены (гонка) — слот отозван.
                # Владелец ресурса обязан объявить это аудитору, иначе аудитор
                # считает слот занятым до релиза «фантомного» гранта (ложный I2).
                self.revoked += 1
                if self.cfg.dock_mechanism != "fifo":
                    self.send("monitor", "INFORM",
                              {"kind": "slot_revoked", "courier": msg.sender},
                              protocol="audit")
                self._pump()
        elif p == "INFORM" and c.get("kind") == "reputation":
            self.rep = c.get("scores", {})
        elif p == "INFORM" and c.get("kind") == "default":
            self.defaults += 1                        # ЛР3: срыв выкупленной сделки
            self._sanction(msg.sender, "default")
        elif p == "INFORM" and c.get("kind") == "neg_deal":
            n = self.neg
            if n and c.get("neg_id") == n["id"] and msg.sender == n["holder"]:
                self._deal(c.get("price", 0.0), c.get("rounds", n["rounds"]))
            else:
                self._abort(c.get("neg_id"), "stale")
        elif p == "INFORM" and c.get("kind") == "neg_fail":
            n = self.neg
            if n and c.get("neg_id") == n["id"]:
                self._finish_fail(c.get("rounds", n["rounds"]))