"""Weight search on the simplex: seeded random candidates around the defaults, then local refinement.

Weights stay non-negative and sum to 1. Components that do not vary in the data (`free=False`) keep their default
weight: the data cannot say anything about them, so moving them would only rescale the others. The objective is
penalised by the L1 distance from the defaults, so a change has to earn its keep (small data overfits easily).
"""
from __future__ import annotations

from collections.abc import Callable

import numpy as np

Objective = Callable[[np.ndarray], np.ndarray]     # (m, d) weight rows -> (m,) objective values (higher is better)


def project(w: np.ndarray, defaults: np.ndarray, free: np.ndarray) -> np.ndarray:
    """Clip to >= 0, keep fixed coordinates at their defaults and rescale the free ones to the free mass."""
    w = np.clip(np.asarray(w, dtype=float), 0.0, None)
    out = np.where(free, w, defaults)
    mass = 1.0 - float(defaults[~free].sum())
    s = out[free].sum()
    out[free] = out[free] * (mass / s) if s > 0 else mass / max(int(free.sum()), 1)
    return out


def random_candidates(defaults: np.ndarray, free: np.ndarray, n: int, rng: np.random.Generator, *,
                      concentrations: tuple[float, ...] = (5.0, 20.0, 80.0)) -> np.ndarray:
    """`n` simplex points: Dirichlet draws centred on the defaults at several spreads, plus uniform draws."""
    d = len(defaults)
    mass = 1.0 - float(defaults[~free].sum())
    centre = defaults[free] / mass
    rows = [defaults.copy()]
    per = max(1, n // (len(concentrations) + 1))
    for c in concentrations:
        alpha = np.maximum(centre * c, 0.05)
        for draw in rng.dirichlet(alpha, size=per):
            w = defaults.copy()
            w[free] = draw * mass
            rows.append(w)
    for draw in rng.dirichlet(np.ones(int(free.sum())), size=max(1, n - len(rows))):
        w = defaults.copy()
        w[free] = draw * mass
        rows.append(w)
    return np.vstack(rows)[: max(n, 1)].reshape(-1, d)


def local_refine(objective: Objective, start: np.ndarray, defaults: np.ndarray, free: np.ndarray, *,
                 step: float = 0.04, min_step: float = 0.005, max_rounds: int = 60) -> tuple[np.ndarray, float]:
    """Pairwise mass transfers between free coordinates (i loses `step`, j gains it); keep the best improving move,
    halve the step when none improves."""
    w = project(start, defaults, free)
    best = float(objective(w[None, :])[0])
    idx = np.flatnonzero(free)
    for _ in range(max_rounds):
        if step < min_step:
            break
        moves = []
        for i in idx:
            for j in idx:
                if i == j or w[i] <= 0:
                    continue
                m = w.copy()
                delta = min(step, m[i])
                m[i] -= delta
                m[j] += delta
                moves.append(m)
        if not moves:
            break
        cand = np.vstack(moves)
        vals = objective(cand)
        k = int(np.argmax(vals))
        if vals[k] > best + 1e-12:
            w, best = cand[k], float(vals[k])
        else:
            step /= 2
    return w, best


def search(objective: Objective, defaults: np.ndarray, free: np.ndarray, *, n_random: int = 1500, seed: int = 0,
           refine_top: int = 5) -> tuple[np.ndarray, float]:
    """Random search, then `local_refine` from the best `refine_top` candidates; returns (weights, objective)."""
    rng = np.random.default_rng(seed)
    cand = random_candidates(defaults, free, n_random, rng)
    vals = objective(cand)
    order = np.argsort(-vals, kind="stable")[:refine_top]
    best_w, best_v = defaults.copy(), float(objective(defaults[None, :])[0])
    for k in order:
        w, v = local_refine(objective, cand[k], defaults, free)
        if v > best_v + 1e-12:
            best_w, best_v = w, v
    return best_w, best_v


def l1_penalised(objective: Objective, defaults: np.ndarray, lam: float) -> Objective:
    """objective(w) − lam · ‖w − defaults‖₁ (a change must buy more than it moves)."""
    def f(w: np.ndarray) -> np.ndarray:
        w = np.atleast_2d(w)
        return objective(w) - lam * np.abs(w - defaults[None, :]).sum(axis=1)
    return f


__all__ = ["l1_penalised", "local_refine", "project", "random_candidates", "search"]
