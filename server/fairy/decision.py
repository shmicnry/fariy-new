"""A turn-scoped, read-only solver. Implementations come from the host, never from a prompt."""
import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from decimal import Decimal
from time import monotonic

from . import world


class Invalidated(Exception):
    """A previously available grant, target or observation no longer holds."""


@dataclass(frozen=True)
class Method:
    key: str
    provides: str
    needs: tuple[str, ...]
    run: Callable[[dict], Awaitable[object]]
    allowed: Callable[[], bool] = lambda: True
    valid: Callable[[object], bool] = lambda v: v is not None
    timeout: float = 1.5


class Plan:
    """Resolve requirements backwards; run independent reads concurrently and serialize alternatives."""
    def __init__(self, methods, *, guard=lambda: True, seconds=10):
        if not 1 <= len(methods) <= 24 or not 0 < seconds <= 60:
            raise ValueError("plan_size")
        self.choices = {}
        self.guard = guard
        self.deadline = monotonic() + seconds
        self.values = {}
        self.locks = {}
        self.selected = {}
        self.attempts = []
        self.invalid_observation = False
        self.fallback = False
        seen = set()
        for m in methods:
            if m.key in seen or not 0 < m.timeout <= 30 or len(set(m.needs)) != len(m.needs):
                raise ValueError("invalid_method")
            seen.add(m.key)
            self.choices.setdefault(m.provides, []).append(m)

        checked = set()
        def check(goal, path):
            if goal in path or goal not in self.choices:
                raise ValueError("invalid_dependency")
            if goal not in checked:
                for method in self.choices[goal]:
                    for need in method.needs:
                        check(need, path | {goal})
                checked.add(goal)
        for goal in self.choices:
            check(goal, set())

    def verify(self):
        if not self.guard() or any(not m.allowed() for m, _ in self.attempts):
            raise Invalidated()
        if any(not m.valid(self.values[k]) for k, m in self.selected.items()):
            raise Invalidated()

    async def solve_many(self, goals):
        jobs = [asyncio.create_task(self.solve(key)) for key in goals]
        try:
            return await asyncio.gather(*jobs)
        finally:
            for job in jobs:
                if not job.done():
                    job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)

    async def solve(self, goal):
        async with self.locks.setdefault(goal, asyncio.Lock()):
            return await self._solve(goal)

    async def _solve(self, goal):
        self.verify()
        if goal in self.values:
            return self.values[goal]
        for index, method in enumerate(self.choices[goal]):
            if not method.allowed():
                continue
            inputs = {}
            for need in method.needs:
                value = await self.solve(need)
                if value is None:
                    break
                inputs[need] = value
            if len(inputs) != len(method.needs):
                continue
            self.verify()
            if not method.allowed():
                raise Invalidated()
            remaining = self.deadline - monotonic()
            if remaining <= 0:
                break
            self.fallback |= index > 0
            try:
                async with asyncio.timeout(min(method.timeout, remaining)):
                    result = await method.run(inputs)
                ok = result is not None and method.valid(result)
                self.invalid_observation |= result is not None and not ok
            except (TimeoutError, OSError, RuntimeError, ValueError):
                ok = False
            self.attempts.append((method, ok))
            if ok:
                self.selected[goal] = method
                self.values[goal] = result
            self.verify()
            if ok:
                return result
        self.values[goal] = None


def conflict(facts):
    """A new observation can contradict another, even if its method usually succeeds."""
    at = world.clock()
    sources = {key: (None, key, None) for key in facts}
    rows = [dict(id=key, subject="current", predicate="value", value=format(Decimal(str(value)).normalize(), "f"),
                 source_ids=[key], source_eligible=True, basis="observation", created_at=at.isoformat())
            for key, value in facts.items()]
    return any(row["assessment"] == "disputed" for row in world.assess_observations(rows, sources, at))


def receipt(kind, state, steps, *, fallback=False, learned=False, continued=False):
    return dict(kind=kind, state=state, steps=steps, fallback=bool(fallback),
                learned=bool(learned), continued=bool(continued))
