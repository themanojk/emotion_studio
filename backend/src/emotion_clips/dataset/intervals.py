"""Interval arithmetic for counting audio time without double counting overlaps."""

from __future__ import annotations

from collections.abc import Iterable

Interval = tuple[float, float]


def union(spans: Iterable[Interval]) -> list[Interval]:
    out: list[list[float]] = []
    for a, b in sorted((a, b) for a, b in spans if b > a):
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]


def total(spans: Iterable[Interval]) -> float:
    return sum(b - a for a, b in union(spans))


def subtract(base: Iterable[Interval], cut: Iterable[Interval]) -> list[Interval]:
    """Parts of `base` not covered by `cut`."""
    cuts = union(cut)
    out: list[Interval] = []
    for a, b in union(base):
        cur = a
        for c, d in cuts:
            if d <= cur or c >= b:
                continue
            if c > cur:
                out.append((cur, c))
            cur = max(cur, d)
            if cur >= b:
                break
        if cur < b:
            out.append((cur, b))
    return out
