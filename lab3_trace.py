# -*- coding: utf-8 -*-
"""Извлекает реальный фрагмент трассы переговоров (протокол neg) для отчёта ЛР3.

Запуск:  python lab3_trace.py
Выход:   results/lab3/trace_neg.json  (+ таблица в консоль)
"""
from __future__ import annotations

import json
import os
from dataclasses import replace

from mas.sim import Simulation
from mas.world import Config
from lab3_run import CONFLICT

OUT = os.path.join("results", "lab3")


def label(m):
    return m["p"] if m["p"] != "INFORM" else f"INFORM({m['k']})"


def note(m):
    k, c, p = m["k"], m["c"], m["p"]
    if p == "REQUEST" and c.get("action") == "reserve":
        return "запрос слота: док занят, курьер встаёт в очередь"
    if k == "neg_open":
        return f"док открывает торг: роль {c['role']}, оппонент {c['peer']}"
    if p == "PROPOSE-OFFER":
        return f"предложение покупателя: {c['price']} кр. (раунд {c['round']})"
    if p == "COUNTER-OFFER":
        return f"встречная цена продавца: {c['price']} кр."
    if p == "ACCEPT-OFFER":
        return f"принято по цене {c['price']} кр."
    if p == "REJECT-OFFER":
        return "отказ от предложения"
    if k == "neg_deal":
        return f"продавец оформляет сделку: {c['price']} кр., раундов {c['rounds']}"
    if k == "transfer":
        return f"перевод {c['amount']} кр. {c['from']}→{c['to']}; баланс {c['balance']}"
    if k == "neg_close":
        return f"закрытие торга: {c['reason']}"
    if k == "granted":
        return "слот выдан новому первому в очереди (обмен состоялся)"
    return k or p


def cid_index(cid):
    try:
        return int(cid.rsplit("-", 1)[-1])
    except ValueError:
        return 1


def main():
    cfg = replace(Config(**CONFLICT), mechanism="central", seed=42,
                  dock_mechanism="market", arbiter_rule="smart", neg_gate="value",
                  selfish_model="lr3", selfish_share=0.5, default_every=0,
                  rep_weight=1.0, rep_gate=0.35,
                  sanction_credits=15.0, sanction_cooldown=120.0)
    sim = Simulation(cfg)
    e = sim.engine
    msgs = []

    def tap(m):
        msgs.append({"t": round(m.ts, 2), "s": m.sender, "r": m.receiver,
                     "p": m.performative, "k": m.content.get("kind", ""),
                     "v": m.conv, "c": dict(m.content)})

    e.taps.append(tap)
    while not sim.finished() and e.now < cfg.horizon:
        if not e.step():
            break

    tx = next((m for m in msgs
               if m["k"] == "transfer" and m["c"].get("reason") == "deal"), None)
    if tx is None:
        print("Сделок не найдено — измени seed в cfg.")
        return
    nid = tx["c"].get("ref")
    opens = [m for m in msgs if m["k"] == "neg_open" and m["c"].get("neg_id") == nid]
    holder = next(m["r"] for m in opens if m["c"]["role"] == "holder")
    challenger = next(m["r"] for m in opens if m["c"]["role"] == "challenger")
    t_open = opens[0]["t"]

    def last_reserve(cid):
        cand = [m for m in msgs if m["p"] == "REQUEST"
                and m["c"].get("action") == "reserve"
                and m["s"] == cid and m["t"] <= t_open]
        return cand[-1] if cand else None

    pre = [m for m in (last_reserve(holder), last_reserve(challenger)) if m]
    pre.sort(key=lambda m: m["t"])
    core = [m for m in msgs
            if m["v"] == nid or (m["k"] == "transfer" and m["c"].get("ref") == nid)]
    grant = next((m for m in msgs if m["k"] == "granted"
                  and m["r"] == challenger and m["t"] >= tx["t"]), None)
    seq = (pre + core + ([grant] if grant else []))[:17]
    rows = [[f"{m['t']:.2f}", f"{m['s']} → {m['r']}", label(m), note(m)] for m in seq]

    # ---- аналитика фрагмента: резервные цены, ZOPA, балансы ----
    n_selfish = int(round(cfg.selfish_share * cfg.n_couriers))
    buyer_selfish = cfg.selfish or cid_index(challenger) <= n_selfish
    seller_selfish = cfg.selfish or cid_index(holder) <= n_selfish
    open_frac = cfg.buyer_open * (0.4 if buyer_selfish else 1.0)
    margin = cfg.seller_margin * (1.8 if seller_selfish else 1.0)
    R = max(1, cfg.neg_rounds)

    first_offer = next((m for m in core if m["p"] == "PROPOSE-OFFER"), None)
    first_ask = next((m for m in core if m["p"] == "COUNTER-OFFER"), None)
    deal = next((m for m in core if m["k"] == "neg_deal"), None)
    buyer_res = round(first_offer["c"]["price"] / open_frac, 2) if first_offer else None
    seller_res = (round(first_ask["c"]["price"] / (1.0 + margin * (1.0 - 1.0 / R)), 2)
                  if first_ask else None)
    balances = {m["r"]: m["c"]["balance"] for m in core if m["k"] == "transfer"}

    data = {"nid": nid, "holder": holder, "challenger": challenger,
            "price": tx["c"]["amount"],
            "rounds": deal["c"].get("rounds") if deal else None,
            "buyer_selfish": buyer_selfish, "seller_selfish": seller_selfish,
            "open_frac": open_frac, "margin": margin,
            "first_offer": first_offer["c"]["price"] if first_offer else None,
            "first_ask": first_ask["c"]["price"] if first_ask else None,
            "buyer_res": buyer_res, "seller_res": seller_res,
            "balance_buyer": balances.get(challenger),
            "balance_seller": balances.get(holder),
            "latency": cfg.latency, "rows": rows}

    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, "trace_neg.json"), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

    print(f"Торг {nid}: продавец {holder}, покупатель {challenger}, цена {data['price']} кр.")
    print(f"Резервные цены: покупатель {buyer_res}, продавец {seller_res}; "
          f"раундов {data['rounds']}; балансы {balances}")
    for r in rows:
        print(" | ".join(r))
    print("\nСохранено:", os.path.join(OUT, "trace_neg.json"))


if __name__ == "__main__":
    main()