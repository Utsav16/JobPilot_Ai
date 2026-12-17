"""Deterministic stratified k-fold splits (repeatable with a seed), for nested cross-validation of the tuners."""
from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import Any

import numpy as np


def stratified_folds(labels: Sequence[Any], k: int, seed: int) -> list[np.ndarray]:
    """`k` index arrays covering range(n) once; every label is spread as evenly as possible across folds."""
    if k < 2:
        raise ValueError("stratified_folds: k must be at least 2")
    n = len(labels)
    if n < k:
        raise ValueError(f"stratified_folds: {n} items cannot fill {k} folds")
    rng = np.random.default_rng(seed)
    folds: list[list[int]] = [[] for _ in range(k)]
    offset = 0
    for lab in sorted(set(labels), key=str):
        idx = np.array([i for i, x in enumerate(labels) if x == lab])
        rng.shuffle(idx)
        for j, i in enumerate(idx):
            folds[(j + offset) % k].append(int(i))
        offset += len(idx)
    return [np.array(sorted(f), dtype=int) for f in folds]


def splits(labels: Sequence[Any], k: int, seed: int) -> Iterator[tuple[np.ndarray, np.ndarray]]:
    """(train, test) index pairs for one k-fold pass."""
    folds = stratified_folds(labels, k, seed)
    everything = np.arange(len(labels))
    for f in folds:
        yield np.setdiff1d(everything, f), f


def repeated_splits(labels: Sequence[Any], k: int, repeats: int, seed: int
                    ) -> Iterator[tuple[int, np.ndarray, np.ndarray]]:
    """(repeat, train, test) for `repeats` independent k-fold passes."""
    for r in range(repeats):
        for train, test in splits(labels, k, seed + 1000 * r):
            yield r, train, test


__all__ = ["repeated_splits", "splits", "stratified_folds"]
