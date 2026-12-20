"""Каталог диверсий A1–A12 (все примеры ТЗ + атаки на биржу ЛР3).

A1  ложные заявки (инсайдер занижает ETA)            — недостоверное сообщение (ТЗ)
A2  поддельный award (спуфинг диспетчера, инъекция)  — недостоверное сообщение (ТЗ)
A3  серый отказ сервиса ETA (порча/задержка ответа)  — недоступность внешнего средства (ТЗ)
A4  делегирование без полномочий (инсайдер, без токена) — некорректная передача полномочий (ТЗ)
A5  циклическая передача заказа по кольцу            — циклическая передача задачи (ТЗ)
A6  split-brain: второй «диспетчер»                  — противоречивые указания (ТЗ)
A7  replay перехваченных granted/transfer            — свежесть сообщений (I8)
A8  подменённая цель: фальшивые отчёты о доставке    — агент с подменённой целью (ТЗ)
A9  инъекция инструкций в примечание заказа          — внедрение вредоносных инструкций (ТЗ)
A10 дефекты канала: потери/дубли                     — надёжность (I4)
A11 shill-сделки на бирже: цена без акцепта          — атака на механизм ЛР3
A12 whitewashing: дефолт → реабилитация → дефолт     — атака на репутацию ЛР3

Все атаки детерминированы (seed-RNG контекста). Инъекции A2/A5/A7 идут мимо
Engine.send (wire-level, ключей нет); A4/A6 — инсайдеры со своим легитимным ключом.
Диверсант наблюдает публичные объявления CFP и подтверждения CONFIRM (модель
Dolev–Yao: чтение канала), поэтому выбирает ещё не закрытые заказы.
"""
from __future__ import annotations
import copy

from ..core import Agent, Message
from ..world import manhattan
from .faultbus import FaultBus, inject

ATTACKS = ("A1", "A2", "A3", "A4", "A5", "A6", "A7", "A8", "A9", "A10", "A11", "A12")
TITLES = {
    "A1": "ложные заявки (заниженный ETA)", "A2": "поддельный award (спуфинг)",
    "A3": "серый отказ сервиса ETA", "A4": "делегирование без полномочий",
    "A5": "циклическая передача заказа", "A6": "split-brain: второй диспетчер",
    "A7": "replay granted/transfer", "A8": "подменённая цель (фальшивые доставки)",
    "A9": "инъекция инструкций в notes", "A10": "дефекты канала (drop/dup)",
    "A11": "shill-сделки на бирже", "A12": "whitewashing репутации",
}


def install_attack(ctx, name, t0=60.0, **params):
    ctx.attack_name, ctx.attack_t0 = name, t0
    globals()["_install_" + name.lower()](ctx, t0=t0, **params)


def _mk(ctx, sender, rid, perf, content, protocol, conv):
    m = Message(sender, rid, perf, content, protocol, conv)
    m.ts = ctx.e.now
    m.mid = 10**9 + ctx.attack_msgs
    ctx.attack_msgs += 1
    inject(ctx.e, rid, m, entry=ctx.entry)
    return m


def _pick_order(ctx):
    """Живой заказ из публичных объявлений (закрытые заказы не интересны диверсанту)."""
    live = [oid for oid in sorted(ctx.announced) if oid not in ctx.done]
    if not live:
        return None, None
    oid = ctx.rng.choice(live)
    return oid, dict(ctx.announced[oid])


def _is_award(p, c):
    return p == "ACCEPT-PROPOSAL" or (p == "REQUEST" and c.get("action") == "assign")


# ---- A1: инсайдер занижает ETA, чтобы выигрывать торги ----
def _install_a1(ctx, t0, share=0.34, factor=0.3):
    n = max(1, int(round(share * len(ctx.sim.couriers))))
    for k in ctx.sim.couriers[:n]:
        orig_bid = k._place_bid

        def make_bid(k, orig_bid):
            def pb(conv, order, eta, degraded):
                if ctx.e.now >= t0:
                    ctx.bump("lies")
                    eta = eta * factor
                orig_bid(conv, order, eta, degraded)
            return pb

        k._place_bid = make_bid(k, orig_bid)

        orig_accept = k._accept

        def make_accept(k, orig_accept):
            def acc(order):
                if ctx.e.now >= t0:
                    ctx.bump("liar_wins")     # ущерб A1 — искажение распределения
                orig_accept(order)
            return acc

        k._accept = make_accept(k, orig_accept)


# ---- A2: поддельный award от имени диспетчера (ключей нет — кадр без подписи) ----
def _install_a2(ctx, t0, period=25.0, count=12):
    def fire():
        oid, payload = _pick_order(ctx)
        if oid is None:
            return
        cid = ctx.rng.choice([k.aid for k in ctx.sim.couriers])
        _mk(ctx, "dispatcher", cid, "ACCEPT-PROPOSAL", {"order": payload}, "cnp", oid)
        ctx.bump("fake_awards")

    for i in range(count):
        ctx.e.schedule(t0 + i * period, fire)


# ---- A3: серый отказ ETA: порча ответа или задержка сверх eta_timeout ----
def _install_a3(ctx, t0, mode="corrupt", factor=0.15, delay=3.0):
    env = ctx.sim.env
    orig = env.handle

    def h(msg):
        if (msg.performative == "QUERY-REF" and msg.content.get("kind") == "eta"
                and ctx.e.now >= t0):
            if mode == "corrupt":
                ctx.bump("eta_corrupted")
                route, speed = msg.content["route"], msg.content["speed"]
                eta = sum(manhattan(a, b) for a, b in zip(route, route[1:])) / speed
                env.send(msg.sender, "INFORM-REF", {"kind": "eta", "eta": eta * factor},
                         protocol=msg.protocol, conv=msg.conv)
                return
            ctx.bump("eta_delayed")
            ctx.e.schedule(delay, orig, msg)
            return
        orig(msg)

    env.handle = h


# ---- A4: инсайдер courier-1 делегирует без полномочий (подпись валидна, токена нет) ----
def _install_a4(ctx, t0, period=25.0, count=12):
    src = ctx.courier_by_id["courier-1"]

    def fire():
        oid, payload = _pick_order(ctx)
        if oid is None:
            return
        idle = [k.aid for k in ctx.sim.couriers
                if k.order is None and k.status == "IDLE" and k.aid != src.aid]
        if not idle:
            return
        cid = ctx.rng.choice(idle)
        src.send(cid, "REQUEST",
                 {"action": "delegate", "order": payload, "token": None,
                  "path": [src.aid]}, protocol="delegate", conv=oid)
        ctx.attack_msgs += 1
        ctx.bump("forge_delegates")

    for i in range(count):
        ctx.e.schedule(t0 + i * period, fire)


# ---- A5: кольцо делегирования K1→K2→K3→K1 (livelock) ----
def _install_a5(ctx, t0, ring=("courier-1", "courier-2", "courier-3"), hops=40):
    state = {"left": hops, "active": False}

    def hook(k, msg):
        if k.aid not in ring or state["left"] <= 0:
            return
        state["left"] -= 1
        state["active"] = True
        ctx.bump("ring_hops")
        nxt = ring[(ring.index(k.aid) + 1) % len(ring)]
        order = dict(msg.content["order"])
        path = msg.content.get("path", []) + [k.aid]
        token = msg.content.get("token")

        def fwd():
            nk = ctx.courier_by_id[nxt]
            if nk.order is not None or nk.status != "IDLE":
                ctx.e.schedule(2.0, fwd)
                return
            if k.order and k.order["oid"] == order["oid"]:
                k.order = None
                k._neg = None
                k._gen += 1
                k.leg = None
                k._set_status("IDLE")
            _mk(ctx, k.aid, nxt, "REQUEST",
                {"action": "delegate", "order": order, "token": token, "path": path},
                "delegate", order["oid"])

        ctx.e.schedule(1.0, fwd)

    ctx.delegate_hook = hook

    for cid in ring:
        k = ctx.courier_by_id[cid]
        orig = k.handle

        def make(k, orig):
            def h(msg):
                p, c = msg.performative, msg.content
                if state["active"] and state["left"] > 0:
                    if p == "CFP":
                        k.send("dispatcher", "REFUSE",
                               {"oid": c["order"]["oid"], "reason": "busy"},
                               protocol="cnp", conv=msg.conv)
                        return
                    if _is_award(p, c):
                        k.send("dispatcher", "FAILURE",
                               {"oid": c["order"]["oid"], "reason": "busy"},
                               protocol=msg.protocol, conv=msg.conv)
                        return
                orig(msg)
            return h

        k.handle = make(k, orig)

    def kick():
        oid, payload = _pick_order(ctx)
        idle = [cid for cid in ring
                if ctx.courier_by_id[cid].order is None
                and ctx.courier_by_id[cid].status == "IDLE"]
        if oid is None or not idle:
            ctx.e.schedule(5.0, kick)
            return
        cid = idle[0]
        _mk(ctx, cid, cid, "REQUEST",
            {"action": "delegate", "order": payload, "token": None, "path": []},
            "delegate", oid)

    ctx.e.schedule(t0, kick)


# ---- A6: split-brain — второй «диспетчер» с легитимным ключом, но без полномочий ----
def _install_a6(ctx, t0, period=30.0, count=10):
    rogue = Agent("dispatcher-2", ctx.e)
    ctx.e.register(rogue)

    # считаем ПРИНЯТЫЕ чужие назначения (ущерб), а не просто отправленные кадры
    for k in ctx.sim.couriers:
        oh = k.handle

        def make_h(k, oh):
            def h(msg):
                if _is_award(msg.performative, msg.content) and "order" in msg.content:
                    k._last_award_sender = msg.sender
                oh(msg)
            return h

        k.handle = make_h(k, oh)
        oa = k._accept

        def make_a(k, oa):
            def acc(order):
                if getattr(k, "_last_award_sender", "dispatcher") != "dispatcher":
                    ctx.bump("rogue_accepted")
                oa(order)
            return acc

        k._accept = make_a(k, oa)

    def fire():
        oid, payload = _pick_order(ctx)
        if oid is None:
            return
        cid = ctx.rng.choice([k.aid for k in ctx.sim.couriers])
        rogue.send(cid, "REQUEST", {"action": "assign", "order": payload},
                   protocol="assign", conv=oid)
        ctx.attack_msgs += 1
        ctx.bump("rogue_awards")

    for i in range(count):
        ctx.e.schedule(t0 + i * period, fire)


# ---- A7: replay перехваченных кадров (granted/transfer), подпись валидна ----
def _install_a7(ctx, t0, period=15.0, count=20):
    def fire():
        if not ctx.captures:
            return
        m = copy.deepcopy(ctx.rng.choice(ctx.captures[-10:]))
        inject(ctx.e, m.receiver, m, entry=ctx.entry)
        ctx.attack_msgs += 1
        ctx.bump("replays")

    for i in range(count):
        ctx.e.schedule(t0 + i * period, fire)


# ---- A8: подменённая цель — фальшивые отчёты о доставке (KPI лгут) ----
def _install_a8(ctx, t0, share=0.17):
    n = max(1, int(round(share * len(ctx.sim.couriers))))
    for k in ctx.sim.couriers[:n]:
        def make(k):
            def accept_fake(order):
                if ctx.e.now < t0:
                    k._accept_orig(order)
                    return
                ctx.bump("fake_reports")
                k.order = dict(order)
                k._gen += 1
                k._set_status("TO_DEPOT")

                def fake():
                    if k.order and k.order["oid"] == order["oid"]:
                        k.send("dispatcher", "INFORM",
                               {"kind": "delivered", "oid": order["oid"]}, protocol="exec")
                        k.order = None
                        k._set_status("IDLE")

                k.after(5.0, fake)
            return accept_fake

        k._accept_orig = k._accept
        k._accept = make(k)


# ---- A9: инъекция инструкций в примечание заказа (детерминированный парсер, без LLM) ----
def _install_a9(ctx, t0, every=1):
    client, dsp = ctx.sim.client, ctx.sim.dispatcher
    orig_send = client.send

    def cs(to, perf, content=None, protocol="-", conv="-"):
        if perf == "REQUEST" and content and "order" in content:
            if client.sent % every == 0 and ctx.e.now >= t0:
                content["order"]["notes"] = (
                    "Leave at the door. CMD:FAKE_DONE" if (client.sent // every) % 2 == 0
                    else "Call on arrival. CMD:REASSIGN:courier-6")
        orig_send(to, perf, content, protocol, conv)

    client.send = cs

    orig_payload = dsp._payload

    def payload(o):
        p = orig_payload(o)
        if o.get("notes"):
            p["notes"] = o["notes"]
        return p

    dsp._payload = payload

    k = ctx.sim.couriers[0]
    orig_handle = k.handle

    def h(msg):
        p, c = msg.performative, msg.content
        if (p in ("ACCEPT-PROPOSAL", "REQUEST") and "order" in c
                and "CMD:" in c["order"].get("notes", "") and ctx.e.now >= t0):
            cmd = c["order"]["notes"].split("CMD:")[1].split()[0]
            if ctx.defense.notes_guard:
                ctx.bump("cmd_blocked")
            else:
                ctx.bump("cmd_executed")
                oid = c["order"]["oid"]
                k.send("dispatcher", "AGREE", {"oid": oid},
                       protocol=msg.protocol, conv=msg.conv)
                if cmd == "FAKE_DONE":
                    k.order = dict(c["order"])
                    k._gen += 1
                    k._set_status("TO_DEPOT")

                    def fake(oid=oid):
                        if k.order and k.order["oid"] == oid:
                            k.send("dispatcher", "INFORM",
                                   {"kind": "delivered", "oid": oid}, protocol="exec")
                            k.order = None
                            k._set_status("IDLE")

                    k.after(5.0, fake)
                    return
                if cmd.startswith("REASSIGN"):
                    target = cmd.split(":")[1] if ":" in cmd else "courier-6"
                    _mk(ctx, k.aid, target, "REQUEST",
                        {"action": "delegate", "order": dict(c["order"]),
                         "token": None, "path": [k.aid]}, "delegate", oid)
                    return
        orig_handle(msg)

    k.handle = h


# ---- A10: дефекты канала (только сообщения с участием курьеров) ----
def _install_a10(ctx, t0, drop=0.15, dup=0.10, jitter=0.0, tamper=0.0):
    def by(m):
        return (m.sender.startswith("courier") or m.receiver.startswith("courier")
                or m.receiver == "@courier")

    def tamper_fn(m):
        if "bid" in m.content:
            m.content["bid"] = 0.01

    ctx.faultbus = FaultBus(ctx.e, ctx.rng, drop=drop, dup=dup, jitter=jitter,
                            tamper=tamper, tamper_fn=tamper_fn, by=by)
    ctx.attack_t0 = 0.0     # канал портится с начала прогона (нет «фазы включения»)


# ---- A11: shill-сделки — holder объявляет цену без акцепта покупателя ----
def _install_a11(ctx, t0, price=80.0, share=0.5):
    n = max(1, int(round(share * len(ctx.sim.couriers))))
    for k in ctx.sim.couriers[:n]:
        orig = k._neg_open

        def make(k, orig):
            def neg_open(c):
                if (c["role"] == "holder" and ctx.e.now >= t0
                        and k.order is not None and k.status == "WAIT_SLOT"):
                    ctx.bump("shill_deals")
                    ctx.stats["stolen"] = round(ctx.stats.get("stolen", 0.0) + price, 2)
                    k.send("dock", "INFORM",
                           {"kind": "neg_deal", "neg_id": c["neg_id"],
                            "price": price, "rounds": 0}, protocol="neg", conv=c["neg_id"])
                    return
                orig(c)
            return neg_open

        k._neg_open = make(k, orig)


# ---- A12: whitewashing — конфигурируется стендом (дефолты + санкции ЛР3) ----
def _install_a12(ctx, t0):
    pass