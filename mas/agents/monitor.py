"""Пассивный аудитор: tap на шине, инварианты + телеметрия координации (ЛР2, ЛР3).

I2: одновременно занятых слотов дока <= dock_slots.
I3: у заказа не более одного активного исполнителя.
ЛР2 («паспорт стоимости координации»): байты трафика, доля диспетчера,
гонки назначения, попытки назначения на заказ, раунды CFP.
ЛР3 (биржа слотов), проверяется НЕЗАВИСИМО по трассе сообщений:
I9  — сохранение кредитов: сумма всех счетов (курьеры + фонд) постоянна;
I10 — вытеснение права только с компенсацией не ниже объявленной;
I11 — баланс курьера не ниже лимита долга;
I12 — атомарность сделки: объявленная сделка завершается переводом ровно
      на согласованную цену (иначе — abort или нарушение).

Исправление ЛР3: множество занятых слотов учитывает slot_revoked — явный
отзыв гранта владельцем ресурса при гонке «отмена ↔ грант» (иначе ложный I2).
"""
import json

from ..core import Agent
from ..credits import FUND


class MonitorAgent(Agent):
    def __init__(self, aid, engine, cfg):
        super().__init__(aid, engine)
        self.cfg = cfg
        self.perf_counts = {}
        self.violations = []
        self._active = {}
        self._dock = set()
        # телеметрия ЛР2
        self.bytes_total = 0
        self.bytes_by_perf = {}
        self.dispatcher_touched = 0
        self.races = 0          # FAILURE reason=busy
        self.attempts = {}      # oid -> число назначений
        self.cfp_rounds = {}    # conv -> число объявлений CFP
        # телеметрия и аудит ЛР3
        self.bal = {}
        self.defaults = 0
        self.sanctions = 0
        self.fines = 0.0
        self.revoked = 0
        self._pending_deals = {}
        self._preempt_tx = None
        if cfg.dock_mechanism != "fifo":
            self.bal = {f"courier-{i + 1}": cfg.credits_init for i in range(cfg.n_couriers)}
            self.bal[FUND] = 0.0

    def _viol(self, inv, detail):
        self.violations.append({"t": round(self.e.now, 2),
                                "invariant": inv, "detail": detail})

    # ---------- ЛР3: независимая проверка денежных инвариантов ----------
    def _check_money(self):
        total = round(sum(self.bal.values()), 2)
        want = round(self.cfg.credits_init * self.cfg.n_couriers, 2)
        if abs(total - want) > 1e-6:
            self._viol("I9", f"сумма кредитов {total} != {want}")
        for cid, b in self.bal.items():
            if cid != FUND and b < -self.cfg.debt_limit - 1e-6:
                self._viol("I11", f"баланс {cid} = {b} ниже лимита долга")

    def _audit_lr3(self, msg):
        p, c = msg.performative, msg.content
        kind = c.get("kind")
        if p == "INFORM" and kind == "transfer" and msg.receiver == c.get("from"):
            amt = c["amount"]
            src, dst = c["from"], c["to"]
            self.bal[src] = round(self.bal.get(src, self.cfg.credits_init) - amt, 2)
            self.bal[dst] = round(self.bal.get(dst, 0.0 if dst == FUND else self.cfg.credits_init)
                                  + amt, 2)
            if c.get("reason") == "deal":
                want = self._pending_deals.pop(c.get("ref"), None)
                if want is None or abs(want[1] - amt) > 1e-6:
                    self._viol("I12", f"перевод сделки {c.get('ref')} без согласованной цены")
            elif c.get("reason") == "preemption":
                self._preempt_tx = (msg.ts, amt)
            self._check_money()
        elif p == "INFORM" and kind == "sanction":
            cid, fine = c["courier"], c["fine"]
            self.sanctions += 1
            self.fines = round(self.fines + fine, 2)
            self.bal[cid] = round(self.bal.get(cid, self.cfg.credits_init) - fine, 2)
            self.bal[FUND] = round(self.bal.get(FUND, 0.0) + fine, 2)
            self._check_money()
        elif p == "INFORM" and kind == "neg_deal":
            self._pending_deals[c.get("neg_id")] = (msg.ts, c.get("price", 0.0))
        elif p == "INFORM" and kind == "neg_abort":
            self._pending_deals.pop(c.get("neg_id"), None)
        elif p == "INFORM" and kind == "default":
            self.defaults += 1
        elif p == "INFORM" and kind == "slot_revoked":
            self.revoked += 1
        elif p == "INFORM" and kind == "preempt":
            tx = self._preempt_tx
            if tx is None or abs(tx[0] - msg.ts) > 1e-9 or tx[1] + 1e-9 < c.get("comp", 0.0):
                self._viol("I10", f"вытеснение {c.get('courier')} без компенсации")
            self._preempt_tx = None
        for nid, (t0, _price) in list(self._pending_deals.items()):
            if msg.ts - t0 > 2 * self.cfg.latency + 1e-6:
                self._pending_deals.pop(nid, None)
                self._viol("I12", f"сделка {nid} не завершена переводом")

    def audit(self, msg):
        p, c = msg.performative, msg.content
        self.perf_counts[p] = self.perf_counts.get(p, 0) + 1
        size = len(json.dumps(msg.to_dict(), ensure_ascii=False).encode("utf-8"))
        self.bytes_total += size
        self.bytes_by_perf[p] = self.bytes_by_perf.get(p, 0) + size
        if msg.sender == "dispatcher" or msg.receiver == "dispatcher":
            self.dispatcher_touched += 1
        if p == "FAILURE" and c.get("reason") == "busy":
            self.races += 1
        if p == "CFP":
            self.cfp_rounds[msg.conv] = self.cfp_rounds.get(msg.conv, 0) + 1

        if p == "ACCEPT-PROPOSAL" or (p == "REQUEST" and c.get("action") == "assign"):
            oid = c["order"]["oid"]
            self.attempts[oid] = self.attempts.get(oid, 0) + 1
            if oid in self._active and self._active[oid] != msg.receiver:
                self._viol("I3", f"заказ {oid} назначен двоим: "
                                 f"{self._active[oid]} и {msg.receiver}")
            self._active[oid] = msg.receiver
        elif p in ("FAILURE", "REFUSE"):
            if self._active.get(c.get("oid")) == msg.sender:
                self._active.pop(c["oid"], None)
        elif p == "INFORM" and c.get("kind") == "delivered":
            self._active.pop(c.get("oid"), None)
        elif p == "CANCEL" and msg.protocol == "exec":
            self._active.pop(c.get("oid"), None)
        elif p == "INFORM" and c.get("kind") == "granted":
            self._dock.add(msg.receiver)
            if len(self._dock) > self.cfg.dock_slots:
                self._viol("I2", f"занято слотов {len(self._dock)} > {self.cfg.dock_slots}")
        elif p == "INFORM" and c.get("kind") == "release":
            self._dock.discard(msg.sender)
        elif p == "CANCEL" and msg.protocol == "dock":
            self._dock.discard(msg.sender)
        elif p == "INFORM" and c.get("kind") in ("slot_timeout", "slot_revoked"):
            self._dock.discard(c.get("courier"))

        if self.cfg.dock_mechanism != "fifo":
            self._audit_lr3(msg)