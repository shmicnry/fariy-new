"""Exercise generated dependency graphs offline, with no database, model or desktop."""
import asyncio
import random

from fairy.decision import Method, Plan


async def run(seed):
    rng = random.Random(seed)
    keys = rng.sample(range(10**6), rng.randint(5, 12))
    expected, methods, calls = {}, [], []
    for index, key in enumerate(keys):
        needs = tuple(rng.sample(keys[:index], min(index, rng.randint(1, 3))))
        base = rng.randint(-100, 100)
        expected[key] = base + sum(expected[k] for k in needs)

        async def observe(inputs, base=base, key=key, needs=needs):
            assert set(inputs) == set(map(str, needs))
            calls.append(key)
            await asyncio.sleep(0)
            return base + sum(inputs.values())

        async def fail(_):
            raise OSError("simulated_unavailable")

        methods.append((Method(f"bad_{key}", str(key), (), fail),
                        Method(f"read_{key}", str(key), tuple(map(str, needs)), observe)))

    rng.shuffle(methods)
    plan = Plan([method for pair in methods for method in pair])
    for key in reversed(keys):
        assert await plan.solve(str(key)) == expected[key]
    assert plan.fallback and sorted(calls) == sorted(keys)
    assert len(plan.attempts) == 2 * len(keys)
    return len(calls)


async def main():
    sizes = [await run(seed) for seed in range(128)]
    print(f"PASS: {len(sizes)} generated graphs, {sum(sizes)} distinct facts, each read once")


if __name__ == "__main__":
    asyncio.run(main())
