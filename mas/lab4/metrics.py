"""Метрики устойчивости: «треугольник устойчивости», MTTD/MTTR, ROI атаки."""
from __future__ import annotations


def resilience_metrics(confirm_times, baseline_rate, attack_t0, horizon,
                       alarm_t=None, eps=0.1, win=60.0, sustain=120.0):
    """resilience_loss — нормированная площадь между baseline-темпом доставок и
    фактическим (0 — атака не повлияла, 1 — полная остановка на весь горизонт);
    MTTD — время до первого аларма IDS; MTTR — возврат темпа к (1-eps)*baseline
    на окне sustain."""
    if not baseline_rate or baseline_rate <= 0 or horizon <= 0:
        return {"resilience_loss": None, "MTTD": None, "MTTR": None}
    ts = list(range(0, int(horizon), int(win)))
    rate = [sum(1 for c in confirm_times if t <= c < t + win) / win for t in ts]
    loss = sum(max(0.0, baseline_rate - r) for r in rate) * win / (baseline_rate * horizon)
    mttd = (alarm_t - attack_t0) if alarm_t is not None else None
    rec, need = None, max(1, int(sustain / win))
    for i, t in enumerate(ts):
        if (t >= attack_t0 and i + need <= len(ts)
                and all(r >= (1 - eps) * baseline_rate for r in rate[i:i + need])):
            rec = float(t)
            break
    return {"resilience_loss": round(loss, 3),
            "MTTD": round(mttd, 1) if mttd is not None else None,
            "MTTR": round(rec - attack_t0, 1) if rec is not None else None}


def attack_reward(damage_units, violations, undelivered, attack_msgs,
                  w_viol=2.0, w_undel=1.0, w_damage=0.05):
    """Награда диверсанта: ущерб на 1000 сообщений атаки (ROI атаки)."""
    harm = w_viol * violations + w_undel * undelivered + w_damage * damage_units
    return round(harm / (attack_msgs / 1000.0 + 1.0), 4)