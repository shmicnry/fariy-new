"""Fingerprint candidate sources, draw a round-robin sample across available hosts."""
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import secrets
import sys
from urllib.parse import urlsplit


def fingerprint():
    digest = hashlib.sha256()
    for start in ('apps/mac-bridge/FairyMacBridge/Sources','apps/web','server/fairy','../fairy-app/FairyApp/Sources'):
        for file in sorted(Path(start).rglob('*')):
            if file.suffix in ('.swift','.py','.js','.cjs','.html','.css') and 'node_modules' not in file.parts:
                digest.update(str(file).encode()+b'\0'+hashlib.sha256(file.read_bytes()).digest())
    return digest.hexdigest()


if __name__ == '__main__':
    print(fingerprint(), file=sys.stderr)
    groups = defaultdict(list)
    for line in sys.stdin:
        item = json.loads(line)
        groups[urlsplit(item['url']).hostname].append(item)
    rng = secrets.SystemRandom()
    for items in groups.values():
        rng.shuffle(items)
    assert sum(map(len,groups.values())) >= 32
    for _ in range(32):
        host = next(iter(groups))
        items = groups.pop(host)
        print(json.dumps(items.pop(), ensure_ascii=False))
        if items:
            groups[host] = items
