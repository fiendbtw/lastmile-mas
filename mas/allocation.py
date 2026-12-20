"""Точное решение задачи о назначениях (венгерский алгоритм, вручную).

ЛР2, механизм batch: диспетчер решает min-cost bipartite matching между
свободными курьерами и пакетом заказов. Классический алгоритм с потенциалами
O(n^3), прямоугольные матрицы n<=m; при n>m — транспонирование.
Только стандартная библиотека (требование ТЗ о явной реализации ключевых схем).
"""
from __future__ import annotations

INF = float("inf")


def _hungarian(a: list[list[float]]) -> list[int]:
    """a: n x m, n <= m. Возвращает для каждой строки выбранный столбец."""
    n, m = len(a), len(a[0])
    u = [0.0] * (n + 1)          # потенциалы строк
    v = [0.0] * (m + 1)          # потенциалы столбцов
    p = [0] * (m + 1)            # p[j] = строка, назначенная столбцу j (1-based)
    way = [0] * (m + 1)          # путь чередования
    for i in range(1, n + 1):
        p[0] = i
        j0 = 0
        minv = [INF] * (m + 1)
        used = [False] * (m + 1)
        while True:
            used[j0] = True
            i0, delta, j1 = p[j0], INF, -1
            for j in range(1, m + 1):
                if not used[j]:
                    cur = a[i0 - 1][j - 1] - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j], way[j] = cur, j0
                    if minv[j] < delta:
                        delta, j1 = minv[j], j
            for j in range(m + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break
    ans = [0] * n
    for j in range(1, m + 1):
        if p[j]:
            ans[p[j] - 1] = j - 1
    return ans


def solve_assignment(cost: list[list[float]]) -> list[tuple[int, int]]:
    """Минимальное по сумме стоимости паросочетание, покрывающее min(n, m)
    строк/столбцов. Возвращает список пар (row, col)."""
    if not cost or not cost[0]:
        return []
    n, m = len(cost), len(cost[0])
    if n <= m:
        return [(i, j) for i, j in enumerate(_hungarian(cost))]
    t = [[cost[i][j] for i in range(n)] for j in range(m)]
    return [(i, j) for j, i in enumerate(_hungarian(t))]