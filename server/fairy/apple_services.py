"""Apple provider credentials stay outside Fairy's files, exports and database."""
import base64
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import threading
import time


_LOCK = threading.Lock()
_cache = {}


def _check(path, directory=False):
    info = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if (not kind(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077
            or not directory and (info.st_nlink != 1 or info.st_size > 8192)):
        raise ValueError("unsafe_apple_credential")
    return info.st_ino, info.st_ctime_ns


def settings(service):
    if service not in ("weather", "apns"):
        return
    try:
        root = Path(os.getenv("FAIRY_APPLE_DIR") or Path.home() / "Library/Application Support/Fairy/apple-services")
        _check(root, True)
        config = root / "services.json"
        _check(config)
        data = json.loads(config.read_bytes())
        entry = data[service]
        if not all(re.fullmatch("[A-Z0-9]{10}", x) for x in (data["team"], entry["kid"])):
            return
        if service == "weather":
            if not re.fullmatch(r"[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+", entry["service"]):
                return
        elif entry["topic"] != "io.fairy.owner" or entry["environment"] not in ("sandbox", "production"):
            return
        path = root / (service + ".p8")
        return {**entry, "team": data["team"], "path": path, "stamp": _check(path)}
    except (OSError, KeyError, TypeError, ValueError):
        return None


def _base(value):
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _es256(path, data):
    # OpenSSL produces short-form DER integers. JOSE requires fixed width R || S.
    raw = subprocess.run(["/usr/bin/openssl", "dgst", "-sha256", "-sign", str(path)],
                         input=data.encode("ascii"), capture_output=True, timeout=3, check=True,
                         env={"PATH": "/usr/bin:/bin"}).stdout
    if len(raw) < 8 or raw[0] != 48 or raw[1] != len(raw) - 2:
        raise ValueError("signature")
    raw = raw[2:]
    result = bytearray()
    for _ in range(2):
        if len(raw) < 3 or raw[0] != 2 or not 1 <= raw[1] <= min(33, len(raw)-2) or raw[2] >= 128:
            raise ValueError("signature")
        size = 2 + raw[1]
        value = int.from_bytes(raw[2:size], "big")
        if not 0 < value < 2**256:
            raise ValueError("signature")
        result.extend(value.to_bytes(32, "big"))
        raw = raw[size:]
    if raw:
        raise ValueError("signature")
    return _base(result)


def token(service, *, environment=None):
    with _LOCK:
        cfg = settings(service)
        if not cfg or environment is not None and cfg.get("environment") != environment:
            return None
        now = int(time.time())
        previous, issued, cached = _cache.get(service, (None, 0, None))
        if cfg == previous and 0 <= now - issued < 2700:
            return cached
        header = dict(alg="ES256", kid=cfg["kid"])
        claims = dict(iss=cfg["team"], iat=now)
        if service == "weather":
            header["id"] = cfg["team"] + "." + cfg["service"]
            claims.update(exp=now + 3600, sub=cfg["service"])
        data = ".".join(_base(json.dumps(v, separators=(",", ":")).encode()) for v in (header, claims))
        try:
            value = data + "." + _es256(cfg["path"], data)
        except (OSError, subprocess.SubprocessError, ValueError):
            return None
        _cache[service] = cfg, now, value
        return value
