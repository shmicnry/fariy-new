"""The auditor supplies binaries anonymously, separately from hypotheses and samples."""

import base64
import bz2
import gzip
import itertools
import random
import secrets
import subprocess
import tempfile
from pathlib import Path


def design():
    lines = [secrets.token_hex(4).encode() for _ in range(12 + secrets.randbelow(12))]
    lines[1] = lines[0]
    lines[3] = b"        " + lines[3]
    lines[4] = b"A\t" + lines[4]
    lines[6] = b"Z" + lines[6]
    return b"\n".join(lines) + b"\n"


def effects(x, y):
    a = x.splitlines()
    tests = {
        "sort": sorted(a),
        "unique": [k for k, g in itertools.groupby(a)],
        "reverse": [line[::-1] for line in a],
        "expand": [line.expandtabs() for line in a],
        "tabs": [b"\t" + line[8:] if line.startswith(b"        ") else line for line in a],
        "number": [f"{i:6}\t".encode() + line for i, line in enumerate(a, 1)],
    }
    for n in range(1, len(a)):
        tests[f"first:{n}"] = a[:n]
        tests[f"last:{n}"] = a[-n:]
    answers = {key for key, val in tests.items() if b"\n".join(val) + b"\n" == y}
    if y.split() == [str(n).encode() for n in (len(a), len(x.split()), len(x))]:
        answers.add("count")
    if y.strip() == base64.b64encode(x):
        answers.add("base64")
    if y.startswith(b"\x1f\x8b") and gzip.decompress(y) == x:
        answers.add("gzip")
    if y.startswith(b"BZh") and bz2.decompress(y) == x:
        answers.add("bzip2")
    return answers


def learn(probe, issue):
    possible = None
    for _ in range(3):
        x = issue()
        outcome = effects(x, probe(x))
        possible = outcome if possible is None else possible & outcome
        if not possible:
            return
    if len(possible) == 1:
        return possible.pop()


def run():
    expected = dict(
        sort="sort",
        uniq="unique",
        head="first:10",
        tail="last:10",
        nl="number",
        expand="expand",
        unexpand="tabs",
        wc="count",
        base64="base64",
        rev="reverse",
        bzip2="bzip2",
        gzip="gzip",
    )
    names = list(expected)
    random.SystemRandom().shuffle(names)
    results = []
    for name in names:
        with tempfile.TemporaryDirectory() as folder:

            def probe(data):
                return subprocess.run(
                    ["/usr/bin/" + name],
                    cwd=folder,
                    input=data,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=4,
                    check=True,
                    env={"LC_ALL": "C", "HOME": folder, "TMPDIR": folder},
                ).stdout

            samples = set()

            def issue():
                data = design()
                assert data not in samples
                samples.add(data)
                return data

            guesses = learn(probe, issue)
            print(name, guesses, flush=True)
            assert guesses == expected[name]
            assert not list(Path(folder).iterdir())
            results.append((name, guesses))
    assert len(set(str(y) for _, y in results if y)) == len(names)
    assert not learn(lambda x: x, design)
    n = [0]

    def fault(data):
        n[0] += 1
        return b"corrupt" if n[0] > 1 else b"".join(sorted(data.splitlines(keepends=True)))

    assert not learn(fault, design)
    print("blind tools", len(results), "negative controls 2")


if __name__ == "__main__":
    run()
