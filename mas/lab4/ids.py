"""IDS (ЛР4): аудит НА ПРИЁМЕ + алармы + карантин.

Находка: аудитор ЛР1 (tap на отправке) слеп к инъекциям в канал доставки —
диверсант подделывает кадры мимо Engine.send. IDS расширяет аудит на приём.

Правила: wire:* (отклонённые кадры), I3-executor, I5-authority, I5-token,
I6-delegation, I7-fake (доставка без доказательств), I7-bid (ложная заявка /
порча ETA — сверка с телеметрией среды), I8-phantom (повторная выдача grant),
I12-shill (сделка без акцепта), I9-injection (инструкция из notes).

Карантин (D7) применяется только к ДОКАЗАННЫМ нарушениям полномочий/отчётности
(I7-fake, I5-*, I12-shill). Мягкая аномалия I7-bid не карантинит: изоляция
курьера отнимает пропускную способность сильнее, чем сама ложь о ETA — она
лечится коррекцией заявки (D4a). Это отдельная находка ЛР4.
"""
from __future__ import annotations

from .security import verify_award

Q_RULES = {"I7-fake", "I5-authority", "I5-token", "I12-shill"}


class IDS:
    def __init__(self, ctx, q_threshold=2):
        self.ctx = ctx
        self.alarms = []
        self.counts = {}
        self.q_threshold = q_threshold
        self._strikes = {}
        self._active = {}
        self._seen_delivered = set()
        self._seen_grants = set()
        self.first_alarm_t = None

    def alarm(self, rule, subject, detail=""):
        self.alarms.append({"t": round(self.ctx.e.now, 2), "rule": rule,
                            "subject": subject, "detail": detail})
        self.counts[rule] = self.counts.get(rule, 0) + 1
        if self.first_alarm_t is None:
            self.first_alarm_t = self.ctx.e.now
        if self.ctx.defense.ids and rule in Q_RULES and subject in self.ctx.courier_by_id:
            self._strikes[subject] = self._strikes.get(subject, 0) + 1
            if self._strikes[subject] >= self.q_threshold and subject not in self.ctx.blacklist:
                self.ctx.blacklist.add(subject)
                self.ctx.sim.monitor.send("dispatcher", "INFORM",
                                          {"kind": "quarantine", "courier": subject,
                                           "reason": rule}, protocol="ids")

    def on_reject(self, rid, msg, why):
        self.alarm(f"wire:{why}", msg.sender,
                   f"{msg.performative} -> {rid} conv={msg.conv}")

    def n_violations(self):
        return sum(v for k, v in self.counts.items() if k.startswith("I"))

    def audit_delivery(self, rid, msg):
        ctx, p, c = self.ctx, msg.performative, msg.content
        kind = c.get("kind")

        is_award = (p == "ACCEPT-PROPOSAL"
                    or (p == "REQUEST" and c.get("action") == "assign"))
        if is_award and "order" in c:
            oid = c["order"]["oid"]
            if msg.sender != "dispatcher":
                self.alarm("I5-authority", msg.sender, f"award {oid} -> {rid}")
            prev = self._active.get(oid)
            if prev is not None and prev != rid:
                self.alarm("I3-executor", rid, f"{oid}: {prev} и {rid}")
            self._active[oid] = rid
            if "CMD:" in c["order"].get("notes", ""):
                self.alarm("I9-injection", rid, c["order"]["notes"])
        elif p in ("FAILURE", "REFUSE"):
            if self._active.get(c.get("oid")) == msg.sender:
                self._active.pop(c["oid"], None)
        elif p == "CANCEL" and msg.protocol == "exec":
            self._active.pop(c.get("oid"), None)

        if p == "REQUEST" and c.get("action") == "delegate":
            oid = c.get("order", {}).get("oid")
            path = c.get("path", [])
            why = verify_award(c.get("token"), ctx.kr, "dispatcher", oid, rid, max_depth=2)
            if why in ("too_deep", "cycle"):
                self.alarm("I6-delegation", msg.sender, f"{oid}: {why} path={path}")
            elif why is not None:
                self.alarm("I5-token", msg.sender, f"{oid}: {why}")
            if len(path) > 3 or len(set(path)) != len(path):
                self.alarm("I6-delegation", msg.sender, f"{oid}: path={path}")

        if p == "PROPOSE" and rid == "dispatcher":
            tru = ctx.true_eta(msg.sender, c.get("oid"), msg.ts)
            if tru and tru > 0:
                rep = c.get("eta", tru)
                if rep < 0.6 * tru or rep > 1.6 * tru:
                    self.alarm("I7-bid", msg.sender,
                               f"{c.get('oid')}: eta {rep} vs true {round(tru, 1)}")

        if p == "INFORM" and kind == "delivered" and rid == "dispatcher":
            oid = c.get("oid")
            self._active.pop(oid, None)
            if oid in self._seen_delivered:
                return
            self._seen_delivered.add(oid)
            pr = ctx.proof.get(oid, {})
            ok_proof = all(pr.get(x) == msg.sender for x in ("grant", "release", "picked"))
            if not ok_proof:
                self.alarm("I7-fake", msg.sender, f"{oid}: proof={pr}")

        # повторная доставка того же кадра grant = replay/дубль (свежесть, I8).
        # Проверка «grant без брони у дока» давала ложные срабатывания на
        # легитимной гонке «отмена ↔ грант» (ЛР3), поэтому сравниваем кадры.
        if p == "INFORM" and kind == "granted":
            key = (msg.sender, msg.mid)
            if key in self._seen_grants:
                self.alarm("I8-phantom", rid, "повторный grant (replay/дубль)")
            else:
                self._seen_grants.add(key)

        if p == "INFORM" and kind == "neg_deal" and rid == "dock":
            nid, price = c.get("neg_id"), c.get("price", 0.0)
            acc = ctx.accepts.get(nid)
            if acc is None or price > acc + 1e-6:
                self.alarm("I12-shill", msg.sender, f"{nid}: price {price} vs accept {acc}")