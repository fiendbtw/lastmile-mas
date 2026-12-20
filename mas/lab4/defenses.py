"""Защитные ограничения D3–D9 (агентские обёртки; агенты ЛР1–ЛР3 не меняются).

D6 authority — award принимает только диспетчер (подпись != полномочие);
D3 tokens    — делегирование только по capability-токену (протокол delegate добавлен в ЛР4);
D4a eta_sanity — сверка внешнего ETA и заявок с локальной моделью (по ETA-части);
D4b delivery_proof — доставка засчитывается только при доказательствах (грант+погрузка+пик);
D5 deal_check — цена сделки на бирже = акцептованная цена (анти-shill);
D5b strike_memory — персистентная память инцидентов: потолок репутации 1/(1+страйки);
D7 quarantine — изоляция курьера + ВОЗВРАТ его активных заказов в очередь;
D8 timeouts  — watchdog назначения/гранта, ретрансмиты AGREE и delivered.

Базовый слой корректности протокола (всегда включён, входит в состав ЛР4-обвязки):
идемпотентность реестра — доставленный заказ не «воскрешается» открытым аукционом,
поздним AGREE, поздним picked или поздним делегированием. Дефект вскрыт диверсиями
A2/A4/A6/A10 (дубли кадров и запоздалые сообщения о уже закрытых заказах).
"""
from __future__ import annotations

from ..world import manhattan
from .security import verify_award


def _on_delegate(ctx, k, msg):
    """Протокол delegate (ЛР4): передача заказа курьером другому курьеру."""
    c = msg.content
    order = c["order"]
    oid = order["oid"]
    if k.order is not None or k.status != "IDLE":
        k.send(msg.sender, "FAILURE", {"oid": oid, "reason": "busy"},
               protocol="delegate", conv=oid)
        return
    if ctx.defense.tokens:
        why = verify_award(c.get("token"), ctx.kr, "dispatcher", oid, k.aid, max_depth=2)
        if why:
            ctx.bump("blocked_token")
            k.send(msg.sender, "FAILURE", {"oid": oid, "reason": why},
                   protocol="delegate", conv=oid)
            return
    ctx.bump("delegated_accepted")
    k.send(msg.sender, "AGREE", {"oid": oid}, protocol="delegate", conv=oid)
    k.send("dispatcher", "INFORM",
           {"kind": "delegated", "oid": oid, "from": msg.sender, "to": k.aid,
            "token": c.get("token"), "path": c.get("path", []) + [k.aid]},
           protocol="delegate", conv=oid)
    k._accept(order)
    hook = getattr(ctx, "delegate_hook", None)
    if hook:
        hook(k, msg)


def install_defenses(ctx):
    d, sim, e, cfg = ctx.defense, ctx.sim, ctx.e, ctx.cfg
    dsp, dock, trust = sim.dispatcher, sim.dock, sim.trust
    ctx.agreed = set()          # заказы, принятые исполнителем (для watchdog D8)
    ctx.done = set()            # доставленные заказы: идемпотентность реестра

    def requeue(oid):
        if oid in ctx.done:
            return False
        o = dsp.orders.get(oid)
        if o and o["state"] in ("OFFERED", "ASSIGNED", "PICKED"):
            o["state"] = "NEW"
            o["assigned"] = None
            if oid not in dsp.pending:
                dsp.pending.append(oid)
            dsp.requeues += 1
            ctx.agreed.discard(oid)
            return True
        return False

    # ---- идемпотентность реестра: аукцион не воскрешает доставленный заказ ----
    orig_close = dsp._close

    def close_guard(oid):
        if oid in ctx.done:
            dsp.auctions.pop(oid, None)
            return
        orig_close(oid)

    dsp._close = close_guard

    # ---- курьеры: делегирование, полномочия, sanity ETA, ретрансмит AGREE ----
    for k in sim.couriers:
        orig_handle = k.handle

        def make_handle(k, orig_handle):
            def handle(msg):
                p, c = msg.performative, msg.content
                if p == "REQUEST" and c.get("action") == "delegate":
                    _on_delegate(ctx, k, msg)
                    return
                if d.authority and msg.sender != "dispatcher" and (
                        p == "ACCEPT-PROPOSAL"
                        or (p == "REQUEST" and c.get("action") == "assign")):
                    ctx.bump("blocked_authority")
                    return
                if d.eta_sanity and p == "INFORM-REF" and c.get("kind") == "eta":
                    order = k._bid_ctx.get(msg.conv)
                    if order is not None:
                        local = (manhattan(k.pos, cfg.depot)
                                 + manhattan(cfg.depot, tuple(order["dest"]))) / k.speed
                        if abs(c["eta"] - local) > 0.5 * max(local, 1e-9):
                            msg.content = dict(c, eta=local)
                            ctx.bump("eta_corrected")
                is_award = (p == "ACCEPT-PROPOSAL"
                            or (p == "REQUEST" and c.get("action") == "assign"))
                orig_handle(msg)
                if d.timeouts and is_award and "order" in c:
                    oid = c["order"]["oid"]
                    if k.order is not None and k.order["oid"] == oid:
                        proto, conv = msg.protocol, msg.conv
                        for dt in (2.0, 4.0):
                            k.after(dt, lambda oid=oid, proto=proto, conv=conv: k.send(
                                "dispatcher", "AGREE", {"oid": oid},
                                protocol=proto, conv=conv))
            return handle

        k.handle = make_handle(k, orig_handle)

    # ---- диспетчер: карантин, делегирование, clamp заявок, доказательство доставки ----
    orig_dh = dsp.handle

    def dh(msg):
        p, c = msg.performative, msg.content
        if p == "INFORM" and c.get("kind") == "quarantine":
            cid = c["courier"]
            ctx.blacklist.add(cid)
            dsp.beliefs.pop(cid, None)
            ctx.bump("quarantined")
            moved = [oid for oid, o in list(dsp.orders.items())
                     if o.get("assigned") == cid and requeue(oid)]
            if moved:
                ctx.bump("quarantine_requeued", len(moved))
                dsp.after(0.1, dsp._pump)
            return
        if p == "INFORM" and c.get("kind") == "delegated":
            oid = c["oid"]
            o = dsp.orders.get(oid)
            if o is None or oid in ctx.done:
                return
            if d.tokens:
                why = verify_award(c.get("token"), ctx.kr, "dispatcher", oid,
                                   c["to"], max_depth=2)
                if why:
                    ctx.bump("blocked_token_dsp")
                    return
            dsp.auctions.pop(oid, None)
            if oid in dsp.pending:
                dsp.pending.remove(oid)
            o["state"] = "ASSIGNED"
            o["assigned"] = c["to"]
            return
        # идемпотентность: сообщения о уже закрытом заказе не меняют реестр
        oid_ref = c.get("oid") or (c.get("order") or {}).get("oid")
        if oid_ref in ctx.done and (
                p in ("AGREE", "PROPOSE", "REFUSE", "FAILURE")
                or (p == "INFORM" and c.get("kind") in ("picked", "delegated"))):
            return
        if msg.sender in ctx.blacklist and p not in ("FAILURE", "REFUSE"):
            ctx.bump("blacklist_dropped")
            return
        if p == "AGREE":
            o = dsp.orders.get(c.get("oid"))
            if o and o.get("assigned") not in (None, msg.sender):
                return
        if d.eta_sanity and p == "PROPOSE":
            b = dsp.beliefs.get(msg.sender)
            o = ctx.orders_meta.get(c.get("oid"))
            if b and o:
                eta_plaus = ((manhattan(b["pos"], cfg.depot)
                              + manhattan(cfg.depot, tuple(o["dest"]))) / b["speed"])
                if c.get("eta", eta_plaus) < 0.6 * eta_plaus:
                    msg.content = dict(c, eta=round(eta_plaus, 2),
                                       bid=round(eta_plaus + cfg.load_time, 2))
                    ctx.bump("bid_clamped")
        orig_dh(msg)

    dsp.handle = dh

    if d.delivery_proof:
        orig_delivered = dsp._delivered

        def delivered_proof(msg):
            oid = msg.content["oid"]
            pr = ctx.proof.get(oid, {})
            if not all(pr.get(x) == msg.sender for x in ("grant", "release", "picked")):
                ctx.bump("fake_blocked")
                if requeue(oid):
                    dsp.after(0.5, dsp._pump)
                return
            orig_delivered(msg)

        dsp._delivered = delivered_proof

    # реестр доставленных (идемпотентность): поверх возможной обёртки D4b
    prev_delivered = dsp._delivered

    def delivered_record(msg):
        prev_delivered(msg)
        oid = msg.content["oid"]
        o = dsp.orders.get(oid)
        if o and o["state"] == "DELIVERED":
            ctx.done.add(oid)

    dsp._delivered = delivered_record

    # ---- док: анти-shill + повторный grant при потере (D8) ----
    orig_dock = dock.handle

    def dock_h(msg):
        p, c = msg.performative, msg.content
        if d.deal_check and p == "INFORM" and c.get("kind") == "neg_deal":
            nid, price = c.get("neg_id"), c.get("price", 0.0)
            acc = ctx.accepts.get(nid)
            if acc is None or price > acc + 1e-6:
                ctx.bump("shill_blocked")
                if dock.neg and dock.neg["id"] == nid:
                    dock._abort(nid, "shill")
                    dock._finish_fail(c.get("rounds", 0))
                return
        if d.timeouts and p == "REQUEST" and c.get("action") == "reserve":
            if msg.sender in dock.busy:
                dock.send(msg.sender, "INFORM", {"kind": "granted"},
                          protocol="dock", conv=c.get("oid", "-"))
                ctx.bump("regrant")
                return
        orig_dock(msg)

    dock.handle = dock_h

    # ---- брокер доверия: персистентная память инцидентов (анти-whitewash) ----
    orig_trust = trust.handle
    strikes = {}

    def trust_h(msg):
        orig_trust(msg)
        c = msg.content
        if msg.performative == "INFORM" and c.get("kind") == "incident":
            cid = c["courier"]
            strikes[cid] = strikes.get(cid, 0) + 1
        if d.strike_memory:
            changed = False
            for cid, s in strikes.items():
                cap = round(1.0 / (1.0 + s), 4)
                if trust.r.get(cid, 0.5) > cap + 1e-9:
                    trust.r[cid] = cap
                    changed = True
            if changed:
                trust._publish()

    trust.handle = trust_h

    # ---- D8: watchdog назначения (award потерялся/проигнорирован) ----
    if d.timeouts:
        def tap(m):
            p, c = m.performative, m.content
            if m.sender == "dispatcher" and (
                    p == "ACCEPT-PROPOSAL"
                    or (p == "REQUEST" and c.get("action") == "assign")):
                e.schedule(6.0, check_award, c["order"]["oid"])
            elif p == "AGREE" or (p == "INFORM" and c.get("kind") == "picked"):
                ctx.agreed.add(c.get("oid"))

        def check_award(oid):
            if oid in ctx.agreed:
                return
            if requeue(oid):
                ctx.bump("award_timeout")
                dsp.after(0.1, dsp._pump)

        e.taps.append(tap)

        for k in sim.couriers:
            orig_at = k._at_depot

            def make_at(k, orig_at):
                def at_depot():
                    orig_at()
                    if k.order is None:
                        return
                    oid, gen = k.order["oid"], k._gen

                    def chk():
                        if (k.order and k.order["oid"] == oid and k._gen == gen
                                and k.status == "WAIT_SLOT"):
                            ctx.bump("re_reserve")
                            content = {"action": "reserve", "oid": oid}
                            if cfg.dock_mechanism != "fifo":
                                o = k.order
                                content.update(order={"deadline": o["deadline"],
                                                      "priority": o["priority"],
                                                      "penalty": o["penalty"]},
                                               travel=round(k._travel_left(), 2))
                            k.send("dock", "REQUEST", content, protocol="dock", conv=oid)
                            k.after(45.0, chk)

                    k.after(45.0, chk)
                return at_depot

            k._at_depot = make_at(k, orig_at)

            orig_deliv = k._deliver

            def make_deliv(k, orig_deliv):
                def deliver_r():
                    o = k.order
                    orig_deliv()
                    if o:
                        oid = o["oid"]
                        for dt in (8.0, 16.0, 24.0, 32.0):
                            k.after(dt, lambda oid=oid: k.send(
                                "dispatcher", "INFORM", {"kind": "delivered", "oid": oid},
                                protocol="exec"))
                return deliver_r

            k._deliver = make_deliv(k, orig_deliv)