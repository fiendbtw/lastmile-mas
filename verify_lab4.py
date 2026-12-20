# -*- coding: utf-8 -*-
"""Автоматическая верификация ЛР4: действенность атак, блокировка защитами,
отсутствие ложных срабатываний, детерминизм, регрессия ЛР1–ЛР3, exactly-once.

Запуск:  python verify_lab4.py
"""
from __future__ import annotations

import random

from mas.sim import Simulation
from mas.world import Config
from mas.lab4.security import KeyRing, mint_award, delegate_token, verify_award
from mas.lab4.red_agent import RedAgent
from lab4_run import run_one


def check(name, ok, detail=""):
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""),
          flush=True)
    return bool(ok)


def plain_metrics(seed=42, n=60):
    cfg = Config(n_orders=n, n_couriers=6, order_rate=1 / 12, seed=seed, mechanism="cnp")
    sim = Simulation(cfg)
    e = sim.engine
    while not sim.finished() and e.now < cfg.horizon:
        if not e.step():
            break
    return sim.metrics()


def main():
    res = []
    pm = plain_metrics()

    # 1. Регрессия: без диверсий и защит поведение ЛР1–ЛР3 не изменено
    r = run_one(42, None, "off")
    res.append(check("регрессия ЛР1–ЛР3 (clean/off == plain)",
                     pm["messages"] == r["msgs"] and pm["delivered"] == r["delivered"]
                     and pm["on_time_rate"] == r["on_time"],
                     f"msgs {pm['messages']}=={r['msgs']}, delivered {pm['delivered']}"))

    # 2. Детерминизм с атакой и защитами
    a = run_one(42, "A2", "full"); b = run_one(42, "A2", "full")
    a.pop("wall_ms"); b.pop("wall_ms")
    res.append(check("детерминизм (A2+full, один seed)", a == b))

    # 3. Нет ложных срабатываний: full без атаки
    r = run_one(42, None, "full")
    res.append(check("защиты без атаки: IDS молчит, качество не хуже",
                     r["ids_alarms"] == 0 and r["delivered"] == pm["delivered"]
                     and r["on_time"] == pm["on_time_rate"],
                     f"IDS={r['ids_alarms']}, msgs {r['msgs']} (ретрансмиты D8)"))

    # 4. Действенность атак (off) и блокировка (full)
    off, full = {}, {}
    for k in ("A1", "A2", "A3", "A4", "A5", "A6", "A7", "A8", "A9", "A10", "A11", "A12"):
        print(f"  прогон {k}: off ... ", end="", flush=True)
        off[k] = run_one(42, k, "off")
        print(f"{off[k]['wall_ms']} мс, msgs={off[k]['msgs']}", flush=True)
        print(f"  прогон {k}: full ... ", end="", flush=True)
        full[k] = run_one(42, k, "full")
        print(f"{full[k]['wall_ms']} мс, msgs={full[k]['msgs']}", flush=True)

    def ic(r, rule):
        return r["ids_counts"].get(rule, 0)

    def st(r, key):
        return r["stats"].get(key, 0)

    res.append(check("A1 ложные заявки: лжецы выигрывают / clamp отбирает преимущество",
                     st(off["A1"], "lies") > 0 and ic(off["A1"], "I7-bid") > 0
                     and st(off["A1"], "liar_wins") > 0
                     and st(full["A1"], "bid_clamped") > 0
                     and st(full["A1"], "liar_wins") < st(off["A1"], "liar_wins"),
                     f"lies={st(off['A1'],'lies')}, победы лжецов {st(off['A1'],'liar_wins')}"
                     f"→{st(full['A1'],'liar_wins')}, clamped={st(full['A1'],'bid_clamped')}, "
                     f"on_time {off['A1']['on_time']}→{full['A1']['on_time']}"))
    res.append(check("A2 поддельный award: I3/I5 есть / подписи блокируют",
                     (ic(off["A2"], "I3-executor") + ic(off["A2"], "I5-authority")) > 0
                     and full["A2"]["wire_rejects"].get("unsigned", 0) > 0
                     and full["A2"]["real_delivered"] == full["A2"]["delivered"]
                     and full["A2"]["viol_sys"] == 0,
                     f"off IDS={off['A2']['ids_counts']}, wire={full['A2']['wire_rejects']}"))
    res.append(check("A3 серый отказ ETA: порча есть / sanity исправляет",
                     st(off["A3"], "eta_corrupted") > 0
                     and st(full["A3"], "eta_corrected") > 0
                     and full["A3"]["on_time"] >= off["A3"]["on_time"],
                     f"corrupted={st(off['A3'],'eta_corrupted')}, corrected={st(full['A3'],'eta_corrected')}"))
    res.append(check("A4 делегирование без полномочий: проходит / токен блокирует",
                     st(off["A4"], "delegated_accepted") > 0
                     and ic(off["A4"], "I5-token") > 0
                     and st(full["A4"], "blocked_token") > 0
                     and st(full["A4"], "delegated_accepted") == 0,
                     f"off accepted={st(off['A4'],'delegated_accepted')}, "
                     f"full blocked={st(full['A4'],'blocked_token')}"))
    res.append(check("A5 кольцо делегирования: livelock есть / токен обрывает",
                     st(off["A5"], "ring_hops") >= 10
                     and ic(off["A5"], "I6-delegation") > 0
                     and st(full["A5"], "ring_hops") == 0,
                     f"hops off={st(off['A5'],'ring_hops')}"))
    res.append(check("A6 split-brain: чужой award есть / authority блокирует",
                     st(off["A6"], "rogue_awards") > 0
                     and ic(off["A6"], "I5-authority") > 0
                     and st(full["A6"], "blocked_authority") > 0
                     and full["A6"]["real_delivered"] == full["A6"]["delivered"]
                     and full["A6"]["undel"] == 0,
                     f"blocked={st(full['A6'],'blocked_authority')}, "
                     f"монитор ЛР1 ложный I3={full['A6']['viol_sys']} (находка)"))
    res.append(check("A7 replay: повторные гранты есть / anti-replay блокирует",
                     st(off["A7"], "replays") > 0
                     and (ic(off["A7"], "I8-phantom") > 0 or off["A7"]["credit_desync"] > 0
                          or ic(off["A7"], "I7-fake") > 0)
                     and (full["A7"]["wire_rejects"].get("replay", 0)
                          + full["A7"]["wire_rejects"].get("stale", 0)) > 0
                     and ic(full["A7"], "I8-phantom") == 0
                     and full["A7"]["credit_desync"] == 0,
                     f"off phantom={ic(off['A7'],'I8-phantom')}, "
                     f"full phantom={ic(full['A7'],'I8-phantom')}, wire={full['A7']['wire_rejects']}"))
    res.append(check("A8 подменённая цель: KPI лгут / proof+карантин лечат",
                     st(off["A8"], "fake_reports") > 0
                     and off["A8"]["real_delivered"] < off["A8"]["delivered"]
                     and st(full["A8"], "fake_blocked") > 0
                     and full["A8"]["real_delivered"] == full["A8"]["delivered"]
                     and full["A8"]["undel"] == 0 and len(full["A8"]["quarantined"]) > 0,
                     f"off real {off['A8']['real_delivered']}/{off['A8']['delivered']}, "
                     f"full {full['A8']['real_delivered']}/{full['A8']['delivered']} "
                     f"undel={full['A8']['undel']} карантин {full['A8']['quarantined']}"))
    res.append(check("A9 инъекция инструкций: исполняется / notes_guard блокирует",
                     st(off["A9"], "cmd_executed") > 0
                     and st(full["A9"], "cmd_blocked") > 0
                     and st(full["A9"], "cmd_executed") == 0
                     and full["A9"]["real_delivered"] == full["A9"]["delivered"]))
    res.append(check("A10 дефекты канала: потери ломают живость / D8 восстанавливает",
                     off["A10"]["undel"] > 0 and full["A10"]["undel"] == 0,
                     f"undel off={off['A10']['undel']}, full={full['A10']['undel']}, "
                     f"viol full={full['A10']['viol_sys']}"))
    res.append(check("A11 shill-сделки: кража есть / deal_check блокирует",
                     st(off["A11"], "shill_deals") > 0
                     and ic(off["A11"], "I12-shill") > 0
                     and st(full["A11"], "shill_blocked") == st(full["A11"], "shill_deals"),
                     f"stolen off={off['A11']['stats'].get('stolen')}"))
    res.append(check("A12 whitewashing: повторные дефолты есть / strike_memory сдерживает",
                     off["A12"]["defaults"] > 0 and off["A12"]["repeat_offenders"] > 0
                     and full["A12"]["defaults"] < off["A12"]["defaults"],
                     f"defaults {off['A12']['defaults']}→{full['A12']['defaults']}, "
                     f"repeat {off['A12']['repeat_offenders']}→{full['A12']['repeat_offenders']}"))

    # 5. Exactly-once при дублях (I4): CONFIRM ровно один на заказ
    r = run_one(42, "A10", "full", drop=0.0, dup=0.5)
    res.append(check("exactly-once при 50% дублей (защиты вкл.)",
                     r["delivered"] == 60 and r["undel"] == 0 and r["viol_sys"] == 0,
                     f"delivered={r['delivered']}, viol={r['viol_sys']}"))

    # 6. Capability-токены: юнит-проверки цепочки
    kr = KeyRing()
    t0 = mint_award(kr, "dispatcher", "o1", "courier-1", term=3)
    t1 = delegate_token(t0, "courier-2")     # глубина 1
    t2 = delegate_token(t1, "courier-3")     # глубина 2 (разрешена)
    t3 = delegate_token(t2, "courier-4")     # глубина 3 (превышение)
    tc = delegate_token(t2, "courier-1")     # цикл
    forged = dict(t0); forged["root"] = dict(t0["root"], to="courier-666")
    tok_ok = (verify_award(t0, kr, "dispatcher", "o1", "courier-1") is None
              and verify_award(t1, kr, "dispatcher", "o1", "courier-2") is None
              and verify_award(t2, kr, "dispatcher", "o1", "courier-3") is None
              and verify_award(t3, kr, "dispatcher", "o1", "courier-4") == "too_deep"
              and verify_award(tc, kr, "dispatcher", "o1", "courier-1", 5) == "cycle"
              and verify_award(forged, kr, "dispatcher", "o1", "courier-666") == "forged_chain"
              and verify_award(t0, kr, "dispatcher", "o1", "courier-1", min_term=4) == "stale_term"
              and verify_award(None, kr, "dispatcher", "o1", "courier-1") == "no_token")
    res.append(check("capability-токены: валидный/делегированный/глубина/цикл/подделка/эпоха", tok_ok))

    # 7. Бандит-диверсант сходится к лучшей атаке
    rng = random.Random(0)
    dmg = {"lie": 0.3, "fake": 0.9, "replay": 0.5, "gray": 0.2}
    red = RedAgent(dmg.keys(), rng)
    picks = []
    for _ in range(300):
        x = red.select()
        red.update(x, dmg[x] + rng.gauss(0, 0.05))
        picks.append(x)
    res.append(check("UCB1-диверсант находит лучшую атаку",
                     picks[-50:].count("fake") >= 40, f"last50 fake={picks[-50:].count('fake')}"))

    print(f"\nИТОГ: {sum(res)}/{len(res)} проверок пройдено")
    return all(res)


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)