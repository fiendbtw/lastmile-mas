"""ЛР2: факторное сравнение механизмов распределения задач.

Дизайн (источник информации x горизонт/параллелизм решения):
  central — beliefs + жадно по одному заказу (ЛР1);
  cnp     — приватные заявки + параллельные аукционы (ЛР1);
  ssi     — приватные заявки + последовательные однолотовые аукционы (ЛР2);
  batch   — beliefs + окно накопления + точное назначение, венгерский алгоритм (ЛР2).

Эксперименты:
  E1 — базовый сценарий, 30 seeds, парный Wilcoxon + bootstrap-CI;
  E2 — масштабируемость по числу курьеров N (10 seeds, два режима нагрузки);
  E3 — нагрузка λ: недогруз -> насыщение дока -> перегруз (5 seeds);
  E4 — параметры: окно пакета Δ (batch), окно заявок bid_timeout (cnp) (5 seeds);
  E4c — граничный дефект бюджета таймаутов (быстрый демо-прогон).

Запуск:  python experiments.py [--quick] [--exp e1|e2|e3|e4|figs|all]
Выход:   results/lab2/*.csv, *.json, fig*.png
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import random
import time
from dataclasses import replace

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from mas.sim import Simulation
from mas.world import Config
from mas.agents.dispatcher import MECHANISMS

OUT = os.path.join("results", "lab2")
COLORS = {"central": "#4da3ff", "cnp": "#ff5470", "ssi": "#ffb020", "batch": "#29d391"}
KEYS = ["mechanism", "seed", "n_couriers", "order_rate", "batch_window", "bid_timeout",
        "delivered", "undelivered", "on_time_rate", "avg_tardiness", "max_tardiness",
        "total_distance", "makespan", "messages", "msgs_per_delivered",
        "coord_bytes", "bytes_per_delivered", "dispatcher_share", "races", "requeues",
        "avg_attempts", "avg_cfp_rounds", "avg_assign_delay", "avg_belief_age",
        "avg_coordination_time", "fairness_jain", "violations", "peak_backlog", "wall_ms"]


def run_one(cfg: Config) -> dict:
    t0 = time.perf_counter()
    sim = Simulation(cfg)
    e = sim.engine
    peak = 0
    while not sim.finished() and e.now < cfg.horizon:
        if not e.step():
            break
        b = len(sim.dispatcher.pending) + len(sim.dispatcher.auctions)
        if b > peak:
            peak = b
    m = sim.metrics()
    m["wall_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    m["peak_backlog"] = peak
    m["n_couriers"] = cfg.n_couriers
    m["order_rate"] = round(cfg.order_rate, 5)
    m["batch_window"] = cfg.batch_window
    m["bid_timeout"] = cfg.bid_timeout
    return m


def save_rows(name: str, rows: list[dict]):
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, f"{name}.csv"), "w", newline="", encoding="utf-8") as f:
        wr = csv.DictWriter(f, fieldnames=KEYS, extrasaction="ignore")
        wr.writeheader()
        wr.writerows(rows)


def load_rows(name: str) -> list[dict]:
    with open(os.path.join(OUT, f"{name}.csv"), encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        for k in KEYS:
            if k != "mechanism":
                r[k] = float(r[k]) if r[k] not in ("", "None") else None
    return rows


# ---------- статистика (вручную, без scipy) ----------
def mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else float("nan")


def boot_ci(xs, B=2000, seed=7):
    xs = [x for x in xs if x is not None]
    if not xs:
        return float("nan"), float("nan")
    rng = random.Random(seed)
    n = len(xs)
    means = sorted(sum(xs[rng.randrange(n)] for _ in range(n)) / n for _ in range(B))
    return means[int(0.025 * B)], means[int(0.975 * B)]


def wilcoxon(x, y):
    """Парный двусторонний Wilcoxon signed-rank, нормальная аппроксимация
    с поправкой на связи и непрерывность."""
    d = [a - b for a, b in zip(x, y) if a is not None and b is not None and a != b]
    n = len(d)
    if n < 5:
        return None
    order = sorted(range(n), key=lambda i: abs(d[i]))
    ranks = [0.0] * n
    i = 0
    tie_term = 0.0
    while i < n:
        j = i
        while j + 1 < n and abs(d[order[j + 1]]) == abs(d[order[i]]):
            j += 1
        r = (i + j + 2) / 2.0
        t = j - i + 1
        tie_term += (t ** 3 - t) / 48.0
        for k in range(i, j + 1):
            ranks[order[k]] = r
        i = j + 1
    wp = sum(ranks[i] for i in range(n) if d[i] > 0)
    wn = sum(ranks[i] for i in range(n) if d[i] < 0)
    T = min(wp, wn)
    mu = n * (n + 1) / 4.0
    var = n * (n + 1) * (2 * n + 1) / 24.0 - tie_term
    z = (T - mu + 0.5) / math.sqrt(var)
    p = math.erfc(abs(z) / math.sqrt(2.0))
    med = sorted(d)[n // 2]
    return {"n": n, "z": round(z, 3), "p": float(f"{p:.4g}"), "median_diff": round(med, 4)}


def fmt(v, nd=3):
    return "—" if v is None or (isinstance(v, float) and math.isnan(v)) else f"{v:.{nd}f}"


# ---------- E1 ----------
def e1(seeds):
    base = Config(n_orders=120)
    rows = [run_one(replace(base, mechanism=m, seed=s))
            for m in MECHANISMS for s in seeds]
    save_rows("e1_base", rows)
    summary = {}
    print(f"\nE1: базовый сценарий (N=6, 120 заказов, λ=1/12), {len(seeds)} seeds")
    metrics = ["on_time_rate", "total_distance", "makespan", "msgs_per_delivered",
               "bytes_per_delivered", "dispatcher_share", "races", "avg_assign_delay",
               "avg_belief_age", "fairness_jain", "wall_ms"]
    hdr = f"{'metric':22s}" + "".join(f"{m:>26s}" for m in MECHANISMS)
    print(hdr); print("-" * len(hdr))
    for k in metrics:
        cells = []
        for m in MECHANISMS:
            xs = [r[k] for r in rows if r["mechanism"] == m]
            mu = mean(xs); lo, hi = boot_ci(xs)
            summary.setdefault(m, {})[k] = {"mean": mu, "ci95": [lo, hi]}
            cells.append(f"{fmt(mu)} [{fmt(lo)},{fmt(hi)}]")
        print(f"{k:22s}" + "".join(f"{c:>26s}" for c in cells))
    print("\nПарный Wilcoxon против central (одинаковые seeds):")
    tests = {}
    for m in MECHANISMS[1:]:
        for k in ("on_time_rate", "total_distance", "messages", "makespan"):
            x = [r[k] for r in rows if r["mechanism"] == m]
            y = [r[k] for r in rows if r["mechanism"] == "central"]
            t = wilcoxon(x, y)
            tests[f"{m}_vs_central:{k}"] = t
            print(f"  {m:8s} {k:16s} -> {t}")
    with open(os.path.join(OUT, "e1_summary.json"), "w", encoding="utf-8") as f:
        json.dump({"summary": summary, "wilcoxon": tests}, f, ensure_ascii=False, indent=2)
    return rows


# ---------- E2 ----------
def e2(seeds, ns=(3, 6, 12, 24), rates=(1 / 30, 1 / 12)):
    base = Config(n_orders=120)
    rows = [run_one(replace(base, mechanism=m, seed=s, n_couriers=n, order_rate=lam))
            for lam in rates for n in ns for m in MECHANISMS for s in seeds]
    save_rows("e2_scaling", rows)
    print("\nE2: msgs/заказ (среднее) по числу курьеров N")
    for lam in rates:
        print(f"  λ=1/{round(1/lam)}")
        print(f"{'N':>4s}" + "".join(f"{m:>12s}" for m in MECHANISMS))
        for n in ns:
            cells = [fmt(mean([r["msgs_per_delivered"] for r in rows
                               if r["mechanism"] == m and r["n_couriers"] == n
                               and abs(r["order_rate"] - round(lam, 5)) < 1e-9]), 1)
                     for m in MECHANISMS]
            print(f"{n:>4d}" + "".join(f"{c:>12s}" for c in cells))
    return rows


# ---------- E3 ----------
RATES = [1 / 30, 1 / 12, 1 / 6, 1 / 3]


def e3(seeds, rates=RATES):
    base = Config(n_orders=120)
    rows = [run_one(replace(base, mechanism=m, seed=s, order_rate=lam))
            for lam in rates for m in MECHANISMS for s in seeds]
    save_rows("e3_load", rows)
    print("\nE3: метрики по нагрузке λ")
    for k in ("on_time_rate", "races", "peak_backlog", "msgs_per_delivered"):
        print(f"  {k}")
        print(f"{'λ':>8s}" + "".join(f"{m:>12s}" for m in MECHANISMS))
        for lam in rates:
            cells = [fmt(mean([r[k] for r in rows if r["mechanism"] == m
                               and abs(r["order_rate"] - round(lam, 5)) < 1e-9]), 2)
                     for m in MECHANISMS]
            print(f"1/{round(1/lam):<6d}" + "".join(f"{c:>12s}" for c in cells))
    return rows


# ---------- E4 ----------
def e4(seeds):
    base = Config(n_orders=120)
    rows_b = [run_one(replace(base, mechanism="batch", seed=s, batch_window=d))
              for d in (2, 5, 10, 20, 40) for s in seeds]
    save_rows("e4_batch_window", rows_b)
    # ВАЖНО: bid_timeout строго больше eta_timeout + 2*latency (=2.0).
    # На границе 2.0 заявки приходят ровно в момент закрытия аукциона и
    # проигрывают по порядку событий -> livelock (демо: e4_border ниже).
    rows_c = [run_one(replace(base, mechanism="cnp", seed=s, bid_timeout=t))
              for t in (3, 4, 6, 10) for s in seeds]
    save_rows("e4_bid_timeout", rows_c)
    print("\nE4a: batch, окно Δ")
    for d in (2, 5, 10, 20, 40):
        rr = [r for r in rows_b if r["batch_window"] == d]
        print(f"  Δ={d:>2}: delay={fmt(mean([r['avg_assign_delay'] for r in rr]),1)}"
              f"  on_time={fmt(mean([r['on_time_rate'] for r in rr]))}"
              f"  dist={fmt(mean([r['total_distance'] for r in rr]),0)}")
    print("E4b: cnp, окно заявок")
    for t in (3, 4, 6, 10):
        rr = [r for r in rows_c if r["bid_timeout"] == t]
        print(f"  t={t:>2}: coord={fmt(mean([r['avg_coordination_time'] for r in rr]),2)}"
              f"  on_time={fmt(mean([r['on_time_rate'] for r in rr]))}"
              f"  msgs/order={fmt(mean([r['msgs_per_delivered'] for r in rr]),1)}")
    e4_border()
    return rows_b + rows_c


def e4_border():
    """Граничный отказ бюджета таймаутов: bid_timeout = eta_timeout + 2*latency.

    Быстрый демо-прогон (20 заказов, горизонт 600 с): на границе 2.0 с
    fallback-заявка курьера приходит в диспетчер ровно в момент закрытия
    аукциона и проигрывает ему по порядку событий -> аукцион срывается,
    заказ переобъявляется каждые ~7 с, доставки не происходит (livelock).
    При 2.5 с всё доставляется. Дефект задокументирован в отчёте ЛР2.
    """
    base = replace(Config(n_orders=20), mechanism="cnp", horizon=600.0)
    rows = [run_one(replace(base, seed=s, bid_timeout=t))
            for t in (2.0, 2.5) for s in (1, 2, 3)]
    save_rows("e4_border", rows)
    print("E4c: граница бюджета таймаутов (20 заказов, горизонт 600 с)")
    for t in (2.0, 2.5):
        rr = [r for r in rows if r["bid_timeout"] == t]
        print(f"  bid_timeout={t}: delivered={mean([r['delivered'] for r in rr]):.0f}/20"
              f"  undelivered={mean([r['undelivered'] for r in rr]):.0f}"
              f"  messages={mean([r['messages'] for r in rr]):.0f}"
              f"  cfp_rounds_per_order={mean([r['avg_cfp_rounds'] for r in rr]):.1f}")


# ---------- графики ----------
def figs():
    plt.rcParams.update({"figure.dpi": 130, "font.size": 9})
    e1r = load_rows("e1_base")
    ks = ["on_time_rate", "total_distance", "msgs_per_delivered",
          "bytes_per_delivered", "avg_assign_delay", "fairness_jain"]
    fig, axes = plt.subplots(2, 3, figsize=(11, 6))
    for ax, k in zip(axes.flat, ks):
        mus, los, his = [], [], []
        for m in MECHANISMS:
            xs = [r[k] for r in e1r if r["mechanism"] == m]
            mu = mean(xs); lo, hi = boot_ci(xs)
            mus.append(mu); los.append(mu - lo); his.append(hi - mu)
        ax.bar(MECHANISMS, mus, color=[COLORS[m] for m in MECHANISMS],
               yerr=[los, his], capsize=4, alpha=0.85)
        ax.set_title(k); ax.grid(axis="y", alpha=0.3)
    fig.suptitle("E1: базовый сценарий, среднее и 95% bootstrap-CI")
    fig.tight_layout(); fig.savefig(os.path.join(OUT, "fig1_e1_bars.png")); plt.close(fig)

    e2r = load_rows("e2_scaling")
    ns = sorted({int(r["n_couriers"]) for r in e2r})
    fig, axes = plt.subplots(1, 2, figsize=(10, 4))
    for ax, lam in zip(axes, (1 / 30, 1 / 12)):
        for m in MECHANISMS:
            xs = [mean([r["msgs_per_delivered"] for r in e2r
                        if r["mechanism"] == m and r["n_couriers"] == n
                        and abs(r["order_rate"] - round(lam, 5)) < 1e-9]) for n in ns]
            ax.plot(ns, xs, "o-", color=COLORS[m], label=m)
        ax.set_xlabel("N курьеров"); ax.set_ylabel("msgs_per_delivered")
        ax.set_yscale("log"); ax.grid(alpha=0.3); ax.legend()
        ax.set_title(f"λ=1/{round(1/lam)}" + (" (недогруз)" if lam < 0.05 else " (насыщение при малых N)"))
    fig.suptitle("E2: стоимость координации по числу курьеров")
    fig.tight_layout(); fig.savefig(os.path.join(OUT, "fig2_e2_scaling.png")); plt.close(fig)

    e3r = load_rows("e3_load")
    lams = sorted({r["order_rate"] for r in e3r})
    xlabels = [f"1/{round(1/l)}" for l in lams]
    fig, axes = plt.subplots(1, 3, figsize=(12, 4))
    for ax, k in zip(axes, ("on_time_rate", "races", "msgs_per_delivered")):
        for m in MECHANISMS:
            xs = [mean([r[k] for r in e3r if r["mechanism"] == m
                        and abs(r["order_rate"] - l) < 1e-9]) for l in lams]
            ax.plot(xlabels, xs, "o-", color=COLORS[m], label=m)
        ax.set_xlabel("интенсивность заказов λ"); ax.set_title(k)
        ax.grid(alpha=0.3); ax.legend()
    axes[2].set_yscale("log")
    fig.suptitle("E3: насыщение дока (m=2, 20с ⇒ пропускная способность 0.1 зак/с)")
    fig.tight_layout(); fig.savefig(os.path.join(OUT, "fig3_e3_load.png")); plt.close(fig)

    p_b = os.path.join(OUT, "e4_batch_window.csv")
    p_c = os.path.join(OUT, "e4_bid_timeout.csv")
    if os.path.exists(p_b) and os.path.exists(p_c):
        eb = load_rows("e4_batch_window"); ec = load_rows("e4_bid_timeout")
        ds = sorted({r["batch_window"] for r in eb}); ts = sorted({r["bid_timeout"] for r in ec})
        fig, axes = plt.subplots(1, 2, figsize=(10, 4))
        ax = axes[0]
        ax.plot(ds, [mean([r["avg_assign_delay"] for r in eb if r["batch_window"] == d]) for d in ds],
                "o-", color=COLORS["batch"], label="assign_delay, с")
        ax.set_xlabel("окно пакета Δ, с"); ax.set_ylabel("задержка назначения, с")
        ax2 = ax.twinx()
        ax2.plot(ds, [mean([r["on_time_rate"] for r in eb if r["batch_window"] == d]) for d in ds],
                 "s--", color="#b06bff", label="on_time_rate")
        ax2.set_ylabel("on_time_rate"); ax.set_title("E4a: batch — цена планирования"); ax.grid(alpha=0.3)
        ax = axes[1]
        ax.plot(ts, [mean([r["avg_coordination_time"] for r in ec if r["bid_timeout"] == t]) for t in ts],
                "o-", color=COLORS["cnp"], label="CFP→award, с")
        ax.set_xlabel("окно заявок bid_timeout, с"); ax.set_ylabel("время координации, с")
        ax2 = ax.twinx()
        ax2.plot(ts, [mean([r["on_time_rate"] for r in ec if r["bid_timeout"] == t]) for t in ts],
                 "s--", color="#b06bff", label="on_time_rate")
        ax2.set_ylabel("on_time_rate"); ax.set_title("E4b: cnp — окно сбора заявок"); ax.grid(alpha=0.3)
        fig.tight_layout(); fig.savefig(os.path.join(OUT, "fig4_e4_params.png")); plt.close(fig)

    fig, ax = plt.subplots(figsize=(6.5, 5))
    for rows, mark, lam, tag in ((e1r, "o", 1 / 12, "норма"), (e3r, "^", 1 / 6, "насыщение")):
        for m in MECHANISMS:
            rr = [r for r in rows if r["mechanism"] == m
                  and abs(r["order_rate"] - round(lam, 5)) < 1e-9]
            if not rr:
                continue
            x = mean([r["bytes_per_delivered"] for r in rr])
            y = mean([r["on_time_rate"] for r in rr])
            ax.scatter(x, y, marker=mark, s=70, color=COLORS[m])
            ax.annotate(f"{m} ({tag})", (x, y), textcoords="offset points",
                        xytext=(6, 4), fontsize=8)
    ax.set_xscale("log")
    ax.set_xlabel("байт на доставленный заказ (log)")
    ax.set_ylabel("on_time_rate")
    ax.set_title("Парето: качество доставки vs цена координации")
    ax.grid(alpha=0.3)
    fig.tight_layout(); fig.savefig(os.path.join(OUT, "fig5_pareto.png")); plt.close(fig)
    print("Графики сохранены в", OUT)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true", help="меньше seeds для демо")
    ap.add_argument("--exp", default="all", choices=["e1", "e2", "e3", "e4", "figs", "all"])
    a = ap.parse_args()
    s_main = list(range(1, 11 if a.quick else 31))   # E1: 30 seeds
    s_aux = list(range(1, 6 if a.quick else 11))     # E2: 10 seeds
    s_e3 = list(range(1, 4 if a.quick else 6))       # E3: 5 seeds
    s_e4 = list(range(1, 4 if a.quick else 6))       # E4: 5 seeds
    os.makedirs(OUT, exist_ok=True)
    if a.exp in ("e1", "all"):
        e1(s_main)
    if a.exp in ("e2", "all"):
        e2(s_aux)
    if a.exp in ("e3", "all"):
        e3(s_e3)
    if a.exp in ("e4", "all"):
        e4(s_e4)
    if a.exp in ("figs", "all"):
        figs()


if __name__ == "__main__":
    main()