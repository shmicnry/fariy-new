"""Offline mixed-role trial. The examiner enumerates all permutations independently."""
from collections import Counter
from itertools import permutations
from pathlib import Path
import os
import plistlib
import random
import secrets
import tempfile

from fairy import desktop_chat, document_roles


def trial(rng, case, folder):
    count = rng.randrange(2, 5)
    names = ["Tool" + rng.randbytes(4).hex() for _ in range(count + 1)]
    fields = [("x" + rng.randbytes(3).hex(), rng.choice(("Viewer", "Editor"))) for _ in range(count)]
    selectors = [f".{ext}" + ("查看器" if role == "Viewer" else "编辑器") for ext, role in fields]
    named = rng.randrange(count)
    selectors[named] = names[named]
    capabilities = [set() for _ in names]
    for slot in range(count):
        # Force mixed constraints. A named receiver may also handle the delegated formats.
        capabilities[slot].add(slot)
        capabilities[named].add(slot)
    delegated = (named + 1) % count
    if case == "ambiguous":
        capabilities[-1].add(delegated)
    elif case == "impossible":
        capabilities[delegated].remove(delegated)
    apps = []
    for i, name in enumerate(names):
        path = folder / (name + ".app")
        (path / "Contents").mkdir(parents=True)
        bundle = "test." + name
        types = [dict(CFBundleTypeRole=fields[j][1], CFBundleTypeExtensions=[fields[j][0]])
                 for j in capabilities[i]]
        (path / "Contents/Info.plist").write_bytes(plistlib.dumps(
            dict(CFBundleIdentifier=bundle, CFBundleDocumentTypes=types)))
        apps.append(dict(name=name, bundle_id=bundle, bundle_path=str(path)))
    rng.shuffle(apps)
    terms = ["Note " + str(i) for i in rng.sample(range(10000, 90000), count)]
    query = "在Mac上用" + "、".join(selectors) + "分别核对" + "、".join(f"「{t}」" for t in terms)
    plan = desktop_chat.parse(query)
    assert plan and plan.targets == tuple((k, "verify", v) for k, v in zip(selectors, terms, strict=True))
    possible = [[names[i] for i in order] for order in permutations(range(len(names)), count)
                if order[named] == named and all(j == named or j in capabilities[i] for j, i in enumerate(order))]
    assert len(possible) == {"unique": 1, "impossible": 0, "ambiguous": 2}[case]
    expected = possible[0] if len(possible) == 1 else []
    for order in (apps, apps[::-1]):
        assert document_roles.assign(order, [s[0] for s in plan.targets]) == expected
    return count


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("assertions required")
    seed = int(os.environ.get("TRIAL_SEED") or secrets.randbits(64))
    print("seed", seed, flush=True)
    randomizer = random.Random(seed)
    results = Counter()
    with tempfile.TemporaryDirectory() as base:
        for i in range(100):
            kind = ("unique", "ambiguous", "unique", "impossible")[i % 4]
            n = trial(randomizer, kind, Path(base).resolve() / str(i))
            results[kind, n] += 1
    print("passed", sum(results.values()), dict(results))
