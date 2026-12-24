"""Capped results that do not reveal how much was hidden."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class Page[T]:
    raw_count: int  # entries the backend returned, hidden ones included
    visible: list[T]


@dataclass(frozen=True)
class Capped[T]:
    items: list[T]
    total: int
    truncated: bool


def fetch_visible[T](fetch: Callable[[int], Page[T]], wanted: int, max_fetch: int) -> Capped[T]:
    """Up to ``wanted`` visible entries, and whether there are more visible ones.

    One entry more than wanted is asked for. If hidden entries took up part of the reply, a
    larger one is fetched, so the result is the same as if they had never been stored.
    """
    limit = wanted + 1
    while True:
        page = fetch(limit)
        exhausted = page.raw_count < limit
        if len(page.visible) > wanted or exhausted or limit >= max_fetch:
            total = min(len(page.visible), wanted + 1)
            # At max_fetch without an answer, say there may be more rather than claim there is not.
            return Capped(page.visible[:wanted], total, total > wanted or not exhausted)
        limit = min(limit * 4, max_fetch)
