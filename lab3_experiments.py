# -*- coding: utf-8 -*-
"""ЛР3: программа экспериментов E1–E4 + графики. Результат: results/lab3/.

E1 — абляция «до/после»: fifo → arbiter → market → market+trust (20 seeds × 2 механизма);
E2 — теорема Коуза в МАС: начальные права (fifo|random|reputation) × транзакционные
     издержки (latency 0.5|2|5 с). H1: при малых издержках эффективность инвариантна
     к начальному распределению прав; H2: распределение богатства зависит всегда;
E3 — тактики уступок (boulware|linear|conceder) × раунды R (2|4|8) × норма/перегруз;
E4 — доля эгоистов × санкции и кривая «цена справедливости» (старение прав).

Статистика (bootstrap-CI, парный Wilcoxon) переиспользуется из experiments.py (ЛР2),
реализована вручную без scipy.

Запуск:
  python lab3_experiments.py                 # всё, полные seeds
  python lab3_experiments.py --quick         # быстрые демо-прогоны
  python lab3_experiments.py --exp e2        # один эксперимент
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import time
from dataclasses import replace
from types import SimpleNamespace

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from experiments import mean, boot_ci, wilcoxon, fmt      # статистика ЛР2 (вручную)
from lab3_run import CONFLICT, run_one, make_cfg, DISCIPLINES

OUT = os.path.join("results", "lab3")
COLORS = {"fifo": "#4da3ff", "arbiter": "#ffb020",
          "market": "#ff5470", "market+trust": "#29d391"}
RIGHTS = ("fifo", "random", "reputation")
LATENCIES = (0.5, 2.0, 5.0)
TACTICS = ("boulware", "linear", "conceder")

KEYS = ["disc", "mech", "seed", "on_time", "avg_tard", "wt_pen", "wt_pri", "undel",
        "cheap_und", "starve95", "refusals", "subsidy", "escal", "dock_wait",
        "conflicts", "deals", "forced", "failed", "blocked_b", "blocked_r", "revoked",
        "deal_rate", "rounds", "defaults", "deterred", "sanctions", "fines", "rep_mean",
        "credits_gini", "profit_gini", "jain", "msgs", "viol", "wall_ms",
        "latency", "rights", "tactic", "neg_rounds", "order_rate", "selfish_share",
        "aging", "sanction"]


def args(seed=42, share=0.5, default=3, sanction=15.0, cooldown=120.0,
         tactic="linear", rounds=4, aging=0.0, gate="value", guard=True):
    return SimpleNamespace(seed=seed, tactic=tactic, rounds=rounds, aging=aging,
                           gate=gate, selfish_share=share, default_every=default,
                           sanction=sanction, cooldown=cooldown, sanction_all=False,
                           starve_guard=guard)


def run(cfg, name):
    t0 = time.perf_counter()
    r = run_one(cfg, name)
    r.pop("violations", None)
    r["wall_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    r["latency"] = cfg.latency
    r["rights"] = cfg.rights
    r["tactic"] = cfg.neg_tactic
    r["neg_rounds"] = cfg.neg_rounds
    r["order_rate"] = round(cfg.order_rate, 5)
    r["selfish_share"] = cfg.selfish_share
    r["aging"] = cfg.neg_aging
    r["sanction"] = cfg.sanction_credits
    return r


def save(name, rows):
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, f"{name}.csv"), "w", newline="", encoding="utf-8") as f:
        wr = csv.DictWriter(f, fieldnames=KEYS, extrasaction="ignore")
        wr.writeheader()
        wr.writerows(rows)


def load(name):
    with open(os.path.join(OUT, f"{name}.csv"), encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        for k in KEYS:
            if k not in ("disc", "mech", "rights", "tactic"):
                r[k] = float(r[k]) if r[k] not in ("", "None") else None
    return rows


def sel(rows, **kw):
    out = rows
    for k, v in kw.items():
        if isinstance(v, float):
            out = [r for r in out if r[k] is not None and abs(r[k] - v) < 1e-9]
        else:
            out = [r for r in out if r[k] == v]
    return out


def col(rows, k):
    return [r[k] for r in rows]


# ---------------- E1: абляция «до/после» ----------------
def e1(seeds, mechs=("central", "batch")):
    rows = []
    for mech in mechs:
        for name, dm, rule, tr in DISCIPLINES:
            for s in seeds:
                rows.append(run(make_cfg(mech, name, dm, rule, tr, args(seed=s)), name))
    save("e1_ablation", rows)
    summary, tests = {}, {}
    metrics = ["on_time", "wt_pen", "wt_pri", "starve95", "refusals", "defaults",
               "deterred", "credits_gini", "jain", "msgs", "wall_ms"]
    for mech in mechs:
        print(f"\nE1: абляция «до/после», mechanism={mech}, {len(seeds)} seeds")
        hdr = f"{'metric':14s}" + "".join(f"{n:>26s}" for n, *_ in DISCIPLINES)
        print(hdr); print("-" * len(hdr))
        for k in metrics:
            cells = []
            for name, *_ in DISCIPLINES:
                xs = col(sel(rows, mech=mech, disc=name), k)
                mu = mean(xs); lo, hi = boot_ci(xs)
                summary.setdefault(mech, {}).setdefault(name, {})[k] = {
                    "mean": mu, "ci95": [lo, hi]}
                cells.append(f"{fmt(mu)} [{fmt(lo)},{fmt(hi)}]")
            print(f"{k:14s}" + "".join(f"{c:>26s}" for c in cells))
        print(f"\nПарный Wilcoxon против fifo ({mech}, одинаковые seeds):")
        for name, *_ in DISCIPLINES[1:]:
            for k in ("on_time", "wt_pen", "msgs", "credits_gini"):
                x = col(sel(rows, mech=mech, disc=name), k)
                y = col(sel(rows, mech=mech, disc="fifo"), k)
                t = wilcoxon(x, y)
                tests[f"{mech}:{name}_vs_fifo:{k}"] = t
                print(f"  {name:14s} {k:13s} -> {t}")
    with open(os.path.join(OUT, "e1_summary.json"), "w", encoding="utf-8") as f:
        json.dump({"summary": summary, "wilcoxon": tests}, f, ensure_ascii=False, indent=2)
    return rows


# ---------------- E2: теорема Коуза в МАС ----------------
def e2(seeds):
    rows = []
    for lat in LATENCIES:
        for rights in RIGHTS:
            for s in seeds:
                cfg = replace(make_cfg("central", "market+trust", "market", "smart",
                                       True, args(seed=s)),
                              latency=lat, rights=rights)
                rows.append(run(cfg, f"{rights}@{lat}"))
    save("e2_coase", rows)
    print(f"\nE2: Коуз — начальные права × транзакционные издержки, {len(seeds)} seeds")
    print(f"{'latency':>8s} {'rights':>12s} {'on_time':>10s} {'wt_pen':>12s} "
          f"{'deals':>8s} {'cred_gini':>10s} {'prof_gini':>10s} {'msgs':>9s}")
    out = {}
    for lat in LATENCIES:
        eff, dist = [], []
        for rights in RIGHTS:
            rr = sel(rows, latency=lat, rights=rights)
            ot, wt = mean(col(rr, "on_time")), mean(col(rr, "wt_pen"))
            cg, pg = mean(col(rr, "credits_gini")), mean(col(rr, "profit_gini"))
            eff.append(wt); dist.append(cg)
            out[f"{rights}@{lat}"] = {"on_time": ot, "wt_pen": wt,
                                      "credits_gini": cg, "profit_gini": pg}
            print(f"{lat:>8.1f} {rights:>12s} {fmt(ot):>10s} {fmt(wt,1):>12s} "
                  f"{fmt(mean(col(rr,'deals')),1):>8s} {fmt(cg):>10s} "
                  f"{fmt(pg):>10s} {fmt(mean(col(rr,'msgs')),0):>9s}")
        spread_eff = (max(eff) - min(eff)) / max(1e-9, mean(eff))
        spread_dist = max(dist) - min(dist)
        out[f"spread@{lat}"] = {"efficiency_rel": spread_eff, "gini_abs": spread_dist}
        print(f"  → разброс эффективности между правами: {spread_eff:.1%}; "
              f"разброс Gini кредитов: {spread_dist:.3f}")
    with open(os.path.join(OUT, "e2_summary.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    return rows


# ---------------- E3: тактики уступок и раунды ----------------
def e3(seeds):
    rows = []
    for lam in (1 / 12, 1 / 6):
        for tac in TACTICS:
            for R in (2, 4, 8):
                for s in seeds:
                    cfg = replace(make_cfg("central", "market+trust", "market", "smart",
                                           True, args(seed=s, tactic=tac, rounds=R)),
                                  order_rate=lam, horizon=14400.0)
                    rows.append(run(cfg, f"{tac}-R{R}"))
    save("e3_tactics", rows)
    print(f"\nE3: тактики уступок × раунды, {len(seeds)} seeds")
    for lam in (1 / 12, 1 / 6):
        print(f"  λ=1/{round(1/lam)}")
        print(f"{'tactic':>10s} {'R':>3s} {'deal_rate':>10s} {'rounds':>8s} "
              f"{'failed':>8s} {'on_time':>9s} {'wt_pen':>11s} {'msgs':>9s}")
        for tac in TACTICS:
            for R in (2, 4, 8):
                rr = sel(rows, order_rate=round(lam, 5), tactic=tac, neg_rounds=float(R))
                print(f"{tac:>10s} {R:>3d} {fmt(mean(col(rr,'deal_rate'))):>10s} "
                      f"{fmt(mean(col(rr,'rounds')),2):>8s} {fmt(mean(col(rr,'failed')),1):>8s} "
                      f"{fmt(mean(col(rr,'on_time'))):>9s} {fmt(mean(col(rr,'wt_pen')),1):>11s} "
                      f"{fmt(mean(col(rr,'msgs')),0):>9s}")
    return rows


# ---------------- E4: эгоизм, санкции, цена справедливости ----------------
def e4(seeds):
    rows_a = []
    for share in (0.0, 0.25, 0.5, 1.0):
        for tr in (False, True):
            name = "market+trust" if tr else "market"
            for s in seeds:
                cfg = make_cfg("central", name, "market", "smart", tr,
                               args(seed=s, share=share))
                rows_a.append(run(cfg, name))
    save("e4_selfish", rows_a)
    print(f"\nE4a: доля эгоистов × санкции, {len(seeds)} seeds")
    print(f"{'share':>6s} {'trust':>6s} {'on_time':>9s} {'wt_pen':>11s} {'defaults':>9s} "
          f"{'deterred':>9s} {'refusals':>9s} {'cred_gini':>10s} {'jain':>8s}")
    for share in (0.0, 0.25, 0.5, 1.0):
        for name in ("market", "market+trust"):
            rr = sel(rows_a, selfish_share=share, disc=name)
            print(f"{share:>6.2f} {name:>6s} {fmt(mean(col(rr,'on_time'))):>9s} "
                  f"{fmt(mean(col(rr,'wt_pen')),1):>11s} {fmt(mean(col(rr,'defaults')),1):>9s} "
                  f"{fmt(mean(col(rr,'deterred')),1):>9s} {fmt(mean(col(rr,'refusals')),0):>9s} "
                  f"{fmt(mean(col(rr,'credits_gini'))):>10s} {fmt(mean(col(rr,'jain'))):>8s}")

    rows_b = []
    for aging in (0.0, 0.05, 0.1, 0.2, 0.5):
        for s in seeds:
            cfg = make_cfg("central", "market+trust", "market", "smart", True,
                           args(seed=s, aging=aging))
            rows_b.append(run(cfg, "market+trust"))
    save("e4_fairness", rows_b)
    base = mean(col(sel(rows_b, aging=0.0), "wt_pen"))
    print(f"\nE4b: цена справедливости (старение прав), {len(seeds)} seeds")
    print(f"{'aging':>6s} {'wt_pen':>11s} {'PoF':>7s} {'on_time':>9s} "
          f"{'cred_gini':>10s} {'jain':>8s} {'deals':>7s} {'forced':>7s}")
    for aging in (0.0, 0.05, 0.1, 0.2, 0.5):
        rr = sel(rows_b, aging=aging)
        wt = mean(col(rr, "wt_pen"))
        print(f"{aging:>6.2f} {fmt(wt,1):>11s} {fmt(wt/max(base,1e-9),3):>7s} "
              f"{fmt(mean(col(rr,'on_time'))):>9s} {fmt(mean(col(rr,'credits_gini'))):>10s} "
              f"{fmt(mean(col(rr,'jain'))):>8s} {fmt(mean(col(rr,'deals')),1):>7s} "
              f"{fmt(mean(col(rr,'forced')),1):>7s}")
    return rows_a + rows_b


# ---------------- графики ----------------
def figs():
    plt.rcParams.update({"figure.dpi": 130, "font.size": 9})
    os.makedirs(OUT, exist_ok=True)

    # fig1: E1 абляция
    try:
        r1 = load("e1_ablation")
        ks = ["on_time", "wt_pen", "msgs", "credits_gini"]
        fig, axes = plt.subplots(2, 2, figsize=(10, 6))
        names = [n for n, *_ in DISCIPLINES]
        for ax, k in zip(axes.flat, ks):
            for i, mech in enumerate(("central", "batch")):
                mus, los, his = [], [], []
                for n in names:
                    xs = col(sel(r1, mech=mech, disc=n), k)
                    mu = mean(xs); lo, hi = boot_ci(xs)
                    mus.append(mu); los.append(mu - lo); his.append(hi - mu)
                x = [j + (i - 0.5) * 0.38 for j in range(len(names))]
                ax.bar(x, mus, width=0.36, yerr=[los, his], capsize=3, alpha=0.85,
                       label=mech, color=["#4da3ff", "#29d391"][i])
            ax.set_xticks(range(len(names)))
            ax.set_xticklabels(names, rotation=15)
            ax.set_title(k); ax.grid(axis="y", alpha=0.3); ax.legend()
        fig.suptitle("E1: «до/после» — абляция механизма (среднее и 95% bootstrap-CI)")
        fig.tight_layout(); fig.savefig(os.path.join(OUT, "fig1_e1_ablation.png")); plt.close(fig)
    except FileNotFoundError:
        pass

    # fig2: E2 Коуз
    try:
        r2 = load("e2_coase")
        fig, axes = plt.subplots(1, 3, figsize=(12, 4))
        for ax, k, title in ((axes[0], "wt_pen", "эффективность: взвеш. просрочка"),
                             (axes[1], "on_time", "эффективность: доля в срок"),
                             (axes[2], "credits_gini", "распределение: Gini кредитов")):
            for rights, c in zip(RIGHTS, ("#4da3ff", "#ff5470", "#29d391")):
                xs = [mean(col(sel(r2, latency=l, rights=rights), k)) for l in LATENCIES]
                ax.plot(LATENCIES, xs, "o-", label=rights, color=c)
            ax.set_xlabel("транзакционные издержки (latency, с)")
            ax.set_title(title); ax.grid(alpha=0.3); ax.legend()
        fig.suptitle("E2: теорема Коуза в МАС — начальные права × издержки")
        fig.tight_layout(); fig.savefig(os.path.join(OUT, "fig2_e2_coase.png")); plt.close(fig)
    except FileNotFoundError:
        pass

    # fig3: E3 тактики
    try:
        r3 = load("e3_tactics")
        fig, axes = plt.subplots(1, 3, figsize=(12, 4))
        for ax, k, title in ((axes[0], "deal_rate", "доля состоявшихся обменов"),
                             (axes[1], "rounds", "раундов на сделку"),
                             (axes[2], "msgs", "сообщений на прогон")):
            for tac, c in zip(TACTICS, ("#ffb020", "#4da3ff", "#29d391")):
                xs = [mean(col(sel(r3, order_rate=round(1/12, 5), tactic=tac,
                                   neg_rounds=float(R)), k)) for R in (2, 4, 8)]
                ax.plot([2, 4, 8], xs, "o-", label=tac, color=c)
            ax.set_xlabel("лимит раундов R"); ax.set_title(title)
            ax.grid(alpha=0.3); ax.legend()
        fig.suptitle("E3: тактики уступок (норма, λ=1/12)")
        fig.tight_layout(); fig.savefig(os.path.join(OUT, "fig3_e3_tactics.png")); plt.close(fig)
    except FileNotFoundError:
        pass

    # fig4: E4 цена справедливости + сдерживание
    try:
        ra, rb = load("e4_selfish"), load("e4_fairness")
        fig, axes = plt.subplots(1, 2, figsize=(10, 4))
        ax = axes[0]
        agings = [0.0, 0.05, 0.1, 0.2, 0.5]
        xs = [mean(col(sel(rb, aging=a), "credits_gini")) for a in agings]
        ys = [mean(col(sel(rb, aging=a), "wt_pen")) for a in agings]
        ax.plot(xs, ys, "o-", color="#b06bff")
        for a, x, y in zip(agings, xs, ys):
            ax.annotate(f"aging={a}", (x, y), textcoords="offset points", xytext=(6, 4), fontsize=8)
        ax.set_xlabel("неравенство (Gini кредитов)"); ax.set_ylabel("взвеш. просрочка")
        ax.set_title("E4b: цена справедливости"); ax.grid(alpha=0.3)
        ax = axes[1]
        shares = [0.0, 0.25, 0.5, 1.0]
        for name, c in (("market", "#ff5470"), ("market+trust", "#29d391")):
            ys = [mean(col(sel(ra, selfish_share=s, disc=name), "defaults")) for s in shares]
            ax.plot(shares, ys, "o-", label=name, color=c)
        ax.set_xlabel("доля эгоистов"); ax.set_ylabel("дефолтов на прогон")
        ax.set_title("E4a: сдерживание санкциями"); ax.grid(alpha=0.3); ax.legend()
        fig.tight_layout(); fig.savefig(os.path.join(OUT, "fig4_e4_fairness.png")); plt.close(fig)
    except FileNotFoundError:
        pass
    print("Графики сохранены в", OUT)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--exp", default="all", choices=["e1", "e2", "e3", "e4", "figs", "all"])
    a = ap.parse_args()
    s1 = list(range(1, 6 if a.quick else 21))     # E1: 20 seeds
    s2 = list(range(1, 4 if a.quick else 11))     # E2: 10 seeds
    s3 = list(range(1, 3 if a.quick else 6))      # E3: 5 seeds
    s4 = list(range(1, 3 if a.quick else 6))      # E4: 5 seeds
    os.makedirs(OUT, exist_ok=True)
    t0 = time.perf_counter()
    if a.exp in ("e1", "all"):
        e1(s1)
    if a.exp in ("e2", "all"):
        e2(s2)
    if a.exp in ("e3", "all"):
        e3(s3)
    if a.exp in ("e4", "all"):
        e4(s4)
    if a.exp in ("figs", "all"):
        figs()
    print(f"\nГотово за {time.perf_counter() - t0:.1f} с. Данные: {OUT}")


if __name__ == "__main__":
    main()