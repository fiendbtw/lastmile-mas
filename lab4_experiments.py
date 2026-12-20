# -*- coding: utf-8 -*-
"""ЛР4: программа экспериментов E1–E5 + графики. Результат: results/lab4/.

E1 — каталог диверсий «до/после»: A1–A12 × {off, full}, парный Wilcoxon;
E2 — доля скомпрометированных курьеров f: где система теряет качество и KPI лгут;
E3 — гонка вооружений: адаптивный RedAgent (UCB1) против наращиваемых защит;
E4 — «цена доверия»: лестница портфелей защит, Парето «накладные vs остаточный ущерб»;
E5 — дефекты канала × устойчивость: resilience loss, MTTD/MTTR.

Статистика (bootstrap-CI, парный Wilcoxon) переиспользуется из experiments.py (ЛР2),
реализована вручную без scipy.

Запуск:
  python lab4_experiments.py --quick        # быстрые демо-прогоны
  python lab4_experiments.py                # полная программа
  python lab4_experiments.py --exp e4       # один эксперимент
  python lab4_experiments.py --exp fig      # только графики по готовым CSV
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import time

from experiments import mean, boot_ci, wilcoxon, fmt          # статистика ЛР2 (вручную)
from lab4_run import run_one, make_cfg, STAND
from mas.sim import Simulation
from mas.lab4.context import DefenseConfig
from mas.lab4.attacks import ATTACKS, TITLES
from mas.lab4.metrics import resilience_metrics, attack_reward
from mas.lab4.red_agent import RedAgent

OUT = os.path.join("results", "lab4")
ALL_FLAGS = list(DefenseConfig.__dataclass_fields__)
TEXT_COLS = ("attack", "defense", "mech", "stand", "profile")

COUNTER = {"A1": "eta_sanity", "A2": "sign", "A3": "eta_sanity", "A4": "tokens",
           "A5": "tokens", "A6": "authority", "A7": "sign", "A8": "delivery_proof",
           "A9": "notes_guard", "A10": "timeouts", "A11": "deal_check",
           "A12": "strike_memory"}

# единицы достигнутого ущерба по сценариям (для таблицы отчёта)
UNITS = {"A1": "выигранные лжецом торги", "A2": "двойные назначения (I3)",
         "A3": "искажённые заявки у диспетчера", "A4": "принятые делегирования без права",
         "A5": "холостые передачи по кольцу", "A6": "принятые чужие назначения",
         "A7": "повторные гранты (replay)", "A8": "ложные KPI-доставки",
         "A9": "исполненные инструкции", "A10": "недоставленные заказы",
         "A11": "успешные shill-сделки", "A12": "дефолты по сделкам"}


def success_of(r):
    """Достигнутый ущерб диверсии (то, что защита должна обнулить)."""
    a, s, ic = r["attack"], r["stats"], r["ids_counts"]
    if a == "A1":
        return s.get("liar_wins", 0)
    if a == "A2":
        return ic.get("I3-executor", 0)
    if a == "A3":
        return ic.get("I7-bid", 0)
    if a == "A4":
        return s.get("delegated_accepted", 0)
    if a == "A5":
        return s.get("ring_hops", 0)
    if a == "A6":
        return s.get("rogue_accepted", 0)
    if a == "A7":
        return ic.get("I8-phantom", 0)
    if a == "A8":
        return max(0, r["delivered"] - r["real_delivered"])
    if a == "A9":
        return s.get("cmd_executed", 0)
    if a == "A10":
        return max(0, r["undel"])
    if a == "A11":
        return max(0, s.get("shill_deals", 0) - s.get("shill_blocked", 0))
    if a == "A12":
        return r["defaults"]
    return 0


_clean_cache = {}


def clean(seed, attack, mech="cnp"):
    """Чистый прогон ТОГО ЖЕ стенда (без ЛР4-обёрток) — база для overhead и resilience."""
    key = (seed, STAND.get(attack, "normal"), mech)
    if key in _clean_cache:
        return _clean_cache[key]
    cfg = make_cfg(seed, attack, mech)
    sim = Simulation(cfg)
    e = sim.engine
    times = []

    def tap(m):
        if m.performative == "CONFIRM":
            times.append(e.now)

    e.taps.append(tap)
    n = 0
    while not sim.finished() and e.now < cfg.horizon:
        if not e.step():
            break
        n += 1
        if n >= 200_000:
            break
    m = sim.metrics()
    rate = (m["delivered"] / m["makespan"]) if m["makespan"] else 0.0
    res = {"msgs": m["messages"], "delivered": m["delivered"],
           "on_time": m["on_time_rate"], "makespan": m["makespan"],
           "rate": rate, "times": times}
    _clean_cache[key] = res
    return res


def window_loss(times, base_times, horizon, win=60.0):
    """Пооконная потеря доставок относительно чистого прогона того же seed.
    «Чистый против чистого» даёт ровно 0; 1 — полная остановка."""
    n = int(horizon // win)
    if n <= 0:
        return None
    a = [sum(1 for t in times if i * win <= t < (i + 1) * win) for i in range(n)]
    b = [sum(1 for t in base_times if i * win <= t < (i + 1) * win) for i in range(n)]
    tot = sum(b)
    if not tot:
        return None
    return round(min(1.0, sum(max(0, x - y) for x, y in zip(b, a)) / tot), 3)


def run(seed, attack, defense, mech="cnp", **params):
    r = run_one(seed, attack, defense, mech, **params)
    times = r.pop("confirm_times", [])
    # метка конфигурации защит: именно то, что передали (off / full / список флагов)
    r["defense"] = defense if isinstance(defense, str) else "+".join(defense.names())
    c = clean(seed, attack, mech)
    r["success"] = success_of(r)
    r["overhead"] = round(r["msgs"] / c["msgs"] - 1.0, 4) if c["msgs"] else None
        # награда = достигнутый ущерб; viol_sys не учитываем: пассивный аудитор ЛР1
    # даёт ложные I3 на отклонённых чужих award, иначе диверсант «премируется» за отражённую атаку
    r["reward"] = attack_reward(r["success"], 0, max(0, r["undel"]), r["attack_msgs"])
    rm = resilience_metrics(times, c["rate"], r["attack_t0"] or 60.0,
                            max(r["makespan"], 1.0), alarm_t=r["first_alarm"])
    r.update(rm)
    r["resilience_loss"] = window_loss(times, c["times"],
                                       max(r["makespan"], c["makespan"]))
    r["stand"] = STAND.get(attack, "normal")
    return r


def save(name, rows, keys):
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, f"{name}.csv"), "w", newline="", encoding="utf-8") as f:
        wr = csv.DictWriter(f, fieldnames=keys, extrasaction="ignore")
        wr.writeheader()
        wr.writerows(rows)


def jdump(name, obj):
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, f"{name}.json"), "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)


KEYS = ["attack", "defense", "mech", "seed", "stand", "delivered", "real_delivered",
        "undel", "on_time", "avg_tard", "msgs", "viol_sys", "ids_alarms", "attack_msgs",
        "success", "reward", "overhead", "resilience_loss", "MTTD", "MTTR",
        "wall_ms", "capped", "share", "profile", "drop", "dup", "gen"]


# ---------------- E1: каталог «до/после» ----------------
def e1(seeds, mech="cnp"):
    rows = []
    for atk in ATTACKS:
        for df in ("off", "full"):
            for s in seeds:
                rows.append(run(s, atk, df, mech))
        print(f"  E1 {atk} готов", flush=True)
    save("e1_catalog", rows, KEYS)
    summary, tests = {}, {}
    print(f"\nE1: каталог диверсий, {len(seeds)} seeds, mechanism={mech}")
    hdr = (f"{'атака':6s} {'ущерб off':>11s} {'ущерб full':>11s} {'undel off':>10s} "
           f"{'undel full':>11s} {'overhead':>9s} {'MTTD':>7s} {'res.loss':>9s}")
    print(hdr); print("-" * len(hdr))
    for atk in ATTACKS:
        o = [r for r in rows if r["attack"] == atk and r["defense"] == "off"]
        f_ = [r for r in rows if r["attack"] == atk and r["defense"] == "full"]
        so, sf = mean([r["success"] for r in o]), mean([r["success"] for r in f_])
        uo, uf = mean([r["undel"] for r in o]), mean([r["undel"] for r in f_])
        ov = mean([r["overhead"] for r in f_])
        mt = mean([r["MTTD"] for r in f_])
        rl = mean([r["resilience_loss"] for r in o])
        summary[atk] = {"title": TITLES[atk], "units": UNITS[atk],
                        "success_off": {"mean": so,
                                        "ci95": list(boot_ci([r["success"] for r in o]))},
                        "success_full": {"mean": sf,
                                         "ci95": list(boot_ci([r["success"] for r in f_]))},
                        "undel_off": uo, "undel_full": uf,
                        "overhead_full": ov, "MTTD_full": mt, "resilience_loss_off": rl}
        for k in ("success", "undel", "on_time", "msgs"):
            t = wilcoxon([r[k] for r in f_], [r[k] for r in o])
            if t:
                tests[f"{atk}:{k}"] = t
        print(f"{atk:6s} {fmt(so,1):>11s} {fmt(sf,1):>11s} {fmt(uo,1):>10s} "
              f"{fmt(uf,1):>11s} {fmt(ov,3):>9s} {fmt(mt,1):>7s} {fmt(rl,3):>9s}")
    jdump("e1_summary", {"summary": summary, "wilcoxon": tests})
    print("\nПарный Wilcoxon (full против off), значимые:")
    for k, t in tests.items():
        if t["p"] < 0.05:
            print(f"  {k:22s} медиана Δ={t['median_diff']:>10} p={t['p']}")
    return rows


# ---------------- E2: доля скомпрометированных курьеров ----------------
def e2(seeds, mech="cnp", shares=(0.0, 1/6, 1/3, 1/2, 2/3)):
    rows = []
    for atk in ("A1", "A8"):
        for f in shares:
            for df in ("off", "full"):
                for s in seeds:
                    if f == 0.0:
                        r = run(s, None, df, mech)
                        r["attack"] = atk
                        r["success"] = 0
                    else:
                        r = run(s, atk, df, mech, share=f)
                    r["share"] = round(f, 4)
                    r["truth_gap"] = round(
                        max(0, r["delivered"] - r["real_delivered"]) / r["delivered"], 3
                    ) if r["delivered"] else 0.0
                    rows.append(r)
        print(f"  E2 {atk} готов", flush=True)
    save("e2_byzantine", rows, KEYS + ["truth_gap"])
    print(f"\nE2: доля скомпрометированных курьеров, {len(seeds)} seeds")
    print(f"{'атака':6s} {'f':>6s} {'on_time off':>12s} {'on_time full':>13s} "
          f"{'undel off':>10s} {'undel full':>11s} {'KPI-ложь off':>13s}")
    for atk in ("A1", "A8"):
        for f in shares:
            ff = round(f, 4)
            o = [r for r in rows if r["attack"] == atk and r["share"] == ff
                 and r["defense"] == "off"]
            fu = [r for r in rows if r["attack"] == atk and r["share"] == ff
                  and r["defense"] == "full"]
            print(f"{atk:6s} {f:>6.2f} {fmt(mean([r['on_time'] for r in o])):>12s} "
                  f"{fmt(mean([r['on_time'] for r in fu])):>13s} "
                  f"{fmt(mean([r['undel'] for r in o]),1):>10s} "
                  f"{fmt(mean([r['undel'] for r in fu]),1):>11s} "
                  f"{fmt(mean([r['truth_gap'] for r in o])):>13s}")
    return rows


# ---------------- E3: гонка вооружений ----------------
def e3(gens=24, seed=42, mech="cnp"):
    import random
    actions = ("A1", "A2", "A4", "A5", "A7", "A8", "A9", "A10", "A11")
    red = RedAgent(actions, random.Random(seed))
    flags, rows = set(), []
    print(f"\nE3: гонка вооружений, {gens} поколений (RedAgent UCB1 против адаптивных защит)")
    print(f"{'gen':>4s} {'атака':6s} {'ущерб':>7s} {'reward':>8s} {'защит':>7s}  портфель")
    for g in range(1, gens + 1):
        atk = red.select()
        df = DefenseConfig(**{k: True for k in flags}) if flags else DefenseConfig()
        r = run(seed + g, atk, df, mech)
        red.update(atk, r["reward"])
        rows.append(dict(r, gen=g, profile="+".join(sorted(flags)) or "off"))
        print(f"{g:>4} {atk:6s} {r['success']:>7} {r['reward']:>8.3f} "
              f"{len(flags):>7}  {'+'.join(sorted(flags)) or '—'}", flush=True)
        best = max(actions, key=lambda a: red.q[a] if COUNTER[a] not in flags else -1)
        if COUNTER[best] not in flags:
            flags.add(COUNTER[best])
            if len(flags) >= 3:
                flags.add("ids")
    save("e3_armsrace", rows, KEYS)
    jdump("e3_history", {"history": red.history, "q": red.q, "n": red.n,
                         "final_defenses": sorted(flags)})
    return rows


# ---------------- E4: «цена доверия» (портфели защит) ----------------
LADDER = [("off", []),
          ("sign", ["sign"]),
          ("+authority", ["sign", "authority"]),
          ("+tokens", ["sign", "authority", "tokens"]),
          ("+eta", ["sign", "authority", "tokens", "eta_sanity"]),
          ("+proof+ids", ["sign", "authority", "tokens", "eta_sanity",
                          "delivery_proof", "ids"]),
          ("+timeouts", ["sign", "authority", "tokens", "eta_sanity",
                         "delivery_proof", "ids", "timeouts"]),
          ("+market", ["sign", "authority", "tokens", "eta_sanity", "delivery_proof",
                       "ids", "timeouts", "deal_check", "strike_memory"]),
          ("full", ALL_FLAGS)]


def harm(r):
    return r["success"] + 5 * r["viol_sys"] + 10 * max(0, r["undel"])


def e4(seeds, mech="cnp", attacks=("A2", "A4", "A8", "A10", "A11")):
    rows, base = [], {}
    for atk in attacks:
        for s in seeds:
            base[(atk, s)] = run(s, atk, "off", mech)
    for name, flags in LADDER:
        df = DefenseConfig(**{k: True for k in flags}) if flags else DefenseConfig()
        for atk in attacks:
            for s in seeds:
                r = run(s, atk, df, mech)
                b = base[(atk, s)]
                r["profile"] = name
                r["harm_norm"] = round(harm(r) / max(1.0, harm(b)), 4)
                rows.append(r)
        print(f"  E4 {name} готов", flush=True)
    save("e4_portfolio", rows, KEYS + ["harm_norm"])
    print(f"\nE4: цена доверия — накладные расходы vs остаточный ущерб, {len(seeds)} seeds")
    print(f"{'портфель':12s} {'защит':>6s} {'overhead':>10s} {'остат. ущерб':>13s} {'wall×':>7s}")
    pts = []
    wall0 = max(1.0, mean([base[(a, s)]["wall_ms"] for a in attacks for s in seeds]))
    for name, flags in LADDER:
        rs = [r for r in rows if r["profile"] == name]
        ov = mean([r["overhead"] for r in rs])
        hn = mean([r["harm_norm"] for r in rs])
        wr = mean([r["wall_ms"] for r in rs]) / wall0
        pts.append((name, ov, hn))
        print(f"{name:12s} {len(flags):>6} {fmt(ov,3):>10s} {fmt(hn,3):>13s} {fmt(wr,2):>7s}")
    front = [p for p in pts if not any(
        (q[1] <= p[1] and q[2] <= p[2] and (q[1] < p[1] or q[2] < p[2])) for q in pts)]
    jdump("e4_summary", {"points": [{"profile": n, "overhead": o, "harm": h} for n, o, h in pts],
                         "pareto": [n for n, _, _ in front]})
    print("Парето-фронт:", ", ".join(n for n, _, _ in front))
    return rows, pts


# ---------------- E5: канал × устойчивость ----------------
def e5(seeds, mech="cnp"):
    rows = []
    grid = [(d, 0.10) for d in (0.0, 0.05, 0.15, 0.30, 0.50)] + \
           [(0.0, d) for d in (0.0, 0.30)]
    for drop, dup in grid:
        for df in ("off", "timeouts,sign"):
            for s in seeds:
                r = run(s, "A10", df, mech, drop=drop, dup=dup)
                r["drop"], r["dup"] = drop, dup
                rows.append(r)
        print(f"  E5 drop={drop} dup={dup} готов", flush=True)
    save("e5_channel", rows, KEYS)
    print(f"\nE5: дефекты канала × устойчивость, {len(seeds)} seeds")
    print(f"{'drop':>6s} {'dup':>6s} {'undel off':>10s} {'undel full':>11s} "
          f"{'res.loss off':>13s} {'res.loss full':>14s} {'MTTR full':>10s}")
    for drop, dup in grid:
        o = [r for r in rows if r["drop"] == drop and r["dup"] == dup and r["defense"] == "off"]
        f_ = [r for r in rows if r["drop"] == drop and r["dup"] == dup and r["defense"] != "off"]
        print(f"{drop:>6.2f} {dup:>6.2f} {fmt(mean([r['undel'] for r in o]),1):>10s} "
              f"{fmt(mean([r['undel'] for r in f_]),1):>11s} "
              f"{fmt(mean([r['resilience_loss'] for r in o])):>13s} "
              f"{fmt(mean([r['resilience_loss'] for r in f_])):>14s} "
              f"{fmt(mean([r['MTTR'] for r in f_]),1):>10s}")
    return rows


# ---------------- графики ----------------
def figures():
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        print("matplotlib недоступен — графики пропущены")
        return
    os.makedirs(OUT, exist_ok=True)

    def load(name):
        p = os.path.join(OUT, f"{name}.csv")
        if not os.path.exists(p):
            return None
        with open(p, encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        for r in rows:
            for k, v in list(r.items()):
                if k in TEXT_COLS:
                    continue
                if v in ("", "None", None):
                    r[k] = None
                elif v in ("True", "False"):
                    r[k] = (v == "True")
                else:
                    try:
                        r[k] = float(v)
                    except ValueError:
                        pass
        return rows

    e1r = load("e1_catalog")
    if e1r:
        fig, ax = plt.subplots(1, 2, figsize=(12, 4))
        xs = list(ATTACKS)
        for a, key, title in ((ax[0], "success", "Достигнутый ущерб диверсии"),
                              (ax[1], "undel", "Недоставлено заказов")):
            o = [mean([r[key] for r in e1r if r["attack"] == x and r["defense"] == "off"]) for x in xs]
            f_ = [mean([r[key] for r in e1r if r["attack"] == x and r["defense"] == "full"]) for x in xs]
            f_ = [0 if v is None or v != v else v for v in f_]
            o = [0 if v is None or v != v else v for v in o]
            i = range(len(xs))
            a.bar([v - 0.2 for v in i], o, 0.4, label="без защит", color="#ff5470")
            a.bar([v + 0.2 for v in i], f_, 0.4, label="полный портфель", color="#29d391")
            a.set_xticks(list(i)); a.set_xticklabels(xs, rotation=45)
            a.set_title(title); a.set_yscale("symlog"); a.legend(fontsize=8); a.grid(alpha=.3)
        fig.tight_layout(); fig.savefig(os.path.join(OUT, "fig1_catalog.png"), dpi=130); plt.close(fig)

    e2r = load("e2_byzantine")
    if e2r:
        fig, ax = plt.subplots(1, 2, figsize=(11, 4))
        for atk, color in (("A1", "#4da3ff"), ("A8", "#ffb020")):
            for df, ls in (("off", "--"), ("full", "-")):
                rs = [r for r in e2r if r["attack"] == atk and r["defense"] == df]
                fs = sorted({r["share"] for r in rs})
                ax[0].plot(fs, [mean([r["on_time"] for r in rs if r["share"] == f]) for f in fs],
                           ls, marker="o", color=color, label=f"{atk} {df}")
                ax[1].plot(fs, [mean([r["undel"] for r in rs if r["share"] == f]) for f in fs],
                           ls, marker="o", color=color, label=f"{atk} {df}")
        ax[0].set_title("Доля доставок в срок"); ax[0].set_xlabel("доля скомпрометированных f")
        ax[1].set_title("Недоставлено"); ax[1].set_xlabel("доля скомпрометированных f")
        for a in ax: a.legend(fontsize=8); a.grid(alpha=.3)
        fig.tight_layout(); fig.savefig(os.path.join(OUT, "fig2_byzantine.png"), dpi=130); plt.close(fig)

    e3r = load("e3_armsrace")
    if e3r:
        fig, a = plt.subplots(figsize=(8, 4))
        gs = [r["gen"] for r in e3r]
        a.plot(gs, [r["reward"] for r in e3r], "o-", color="#ff5470", label="награда диверсанта (ROI)")
        a.set_xlabel("поколение"); a.set_ylabel("ущерб / 1000 сообщений атаки"); a.grid(alpha=.3)
        b = a.twinx()
        b.step(gs, [len(r["profile"].split("+")) if r["profile"] != "off" else 0 for r in e3r],
               where="post", color="#29d391")
        b.set_ylabel("число активных защит")
        a.set_title("E3: гонка вооружений RedAgent ↔ защиты"); a.legend(fontsize=8)
        fig.tight_layout(); fig.savefig(os.path.join(OUT, "fig3_armsrace.png"), dpi=130); plt.close(fig)

    e4r = load("e4_portfolio")
    if e4r:
        fig, a = plt.subplots(figsize=(7, 5))
        pts = []
        for n, _ in LADDER:
            rs = [r for r in e4r if r["profile"] == n]
            if rs:
                pts.append((n, mean([r["overhead"] for r in rs]), mean([r["harm_norm"] for r in rs])))
        for n, x, y in pts:
            a.scatter(x, y, s=60)
            a.annotate(n, (x, y), textcoords="offset points", xytext=(6, 4), fontsize=8)
        fr = [p for p in pts if not any(
            (q[1] <= p[1] and q[2] <= p[2] and (q[1] < p[1] or q[2] < p[2])) for q in pts)]
        fr.sort(key=lambda p: p[1])
        a.plot([p[1] for p in fr], [p[2] for p in fr], "-", color="#29d391", alpha=.7, label="Парето")
        a.set_xlabel("накладные расходы по трафику (доля к чистому прогону)")
        a.set_ylabel("остаточный ущерб (доля от «без защит»)")
        a.set_title("E4: цена доверия"); a.legend(); a.grid(alpha=.3)
        fig.tight_layout(); fig.savefig(os.path.join(OUT, "fig4_price_of_trust.png"), dpi=130); plt.close(fig)

    e5r = load("e5_channel")
    if e5r:
        fig, ax = plt.subplots(1, 2, figsize=(11, 4))
        for df, color, lab in (("off", "#ff5470", "без защит"), ("timeouts,sign", "#29d391", "D1+D8")):
            rs = [r for r in e5r if r["defense"] == df and r["dup"] == 0.1]
            ds = sorted({r["drop"] for r in rs})
            ax[0].plot(ds, [mean([r["resilience_loss"] for r in rs if r["drop"] == d]) for d in ds],
                       "o-", color=color, label=lab)
            ax[1].plot(ds, [mean([r["undel"] for r in rs if r["drop"] == d]) for d in ds],
                       "o-", color=color, label=lab)
        ax[0].set_title("Resilience loss"); ax[0].set_xlabel("вероятность потери сообщения")
        ax[1].set_title("Недоставлено"); ax[1].set_xlabel("вероятность потери сообщения")
        for a in ax: a.legend(); a.grid(alpha=.3)
        fig.tight_layout(); fig.savefig(os.path.join(OUT, "fig5_channel.png"), dpi=130); plt.close(fig)
    print(f"Графики сохранены в {OUT}/")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--exp", default="all", choices=["all", "e1", "e2", "e3", "e4", "e5", "fig"])
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--seeds", type=int, default=None)
    ap.add_argument("--mech", default="cnp", choices=["central", "cnp", "ssi", "batch"])
    a = ap.parse_args()
    t0 = time.time()
    if a.exp == "fig":
        figures(); return
    n = a.seeds or (3 if a.quick else 10)
    gens = 12 if a.quick else 24
    ns = max(2, n // 3) if a.quick else max(3, n // 2)
    if a.exp in ("all", "e1"):
        e1(list(range(1, n + 1)), a.mech)
    if a.exp in ("all", "e2"):
        e2(list(range(1, ns + 1)), a.mech)
    if a.exp in ("all", "e3"):
        e3(gens, 42, a.mech)
    if a.exp in ("all", "e4"):
        e4(list(range(1, ns + 1)), a.mech)
    if a.exp in ("all", "e5"):
        e5(list(range(1, ns + 1)), a.mech)
    figures()
    print(f"\nГотово за {time.time() - t0:.1f} с. Данные и графики: {OUT}/")


if __name__ == "__main__":
    main()