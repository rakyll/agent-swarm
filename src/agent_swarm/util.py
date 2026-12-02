"""Small helpers shared across modules."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Iterable, TypeVar

T = TypeVar("T")
R = TypeVar("R")

MAX_THREADS = 16


def parallel(fn: Callable[[T], R], items: Iterable[T]) -> list[R]:
    """fn over items concurrently (ax calls are subprocesses, so threads suffice); results in order."""
    items = list(items)
    if len(items) <= 1:
        return [fn(i) for i in items]
    with ThreadPoolExecutor(min(len(items), MAX_THREADS)) as ex:
        return list(ex.map(fn, items))


def tail(text: str, n: int) -> str:
    """The last n chars of text, marked as clipped when it is longer."""
    return text if len(text) <= n else f"[… {len(text) - n} earlier chars]\n" + text[-n:]
