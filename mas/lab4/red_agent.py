"""Адаптивный диверсант: UCB1-бандит по каталогу атак.

Награда = ущерб / цена (сообщения атаки): диверсант рационален и ищет самую
«рентабельную» диверсию против текущего набора защит (гонка вооружений, E3).
"""
from __future__ import annotations
import math


class RedAgent:
    def __init__(self, actions, rng, c=1.2):
        self.a = list(actions)
        self.n = {x: 0 for x in self.a}
        self.q = {x: 0.0 for x in self.a}
        self.t, self.c, self.rng = 0, c, rng
        self.history = []

    def select(self):
        self.t += 1
        untried = [x for x in self.a if self.n[x] == 0]
        if untried:
            return self.rng.choice(untried)
        return max(self.a, key=lambda x: self.q[x]
                   + self.c * math.sqrt(math.log(self.t) / self.n[x]))

    def update(self, x, reward):
        self.n[x] += 1
        self.q[x] += (reward - self.q[x]) / self.n[x]
        self.history.append({"t": self.t, "action": x, "reward": round(reward, 4)})