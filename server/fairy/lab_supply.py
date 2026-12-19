"""Operator-pinned public packages. The host only fetches bytes. No execution on the host."""

import json
import os
import re
import stat
from hashlib import sha256
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx

from .lab_course import Stopped

MAXIMUM = 300 * 1024**2
REPOSITORY = r"[a-zA-Z0-9][\w-]{0,58}/[a-zA-Z0-9][a-zA-Z0-9_.-]{0,99}"
PLATFORMS = {
    "github.com",
    "release-assets.githubusercontent.com",
    "objects.githubusercontent.com",
}


def choose(repo, release):
    if not re.fullmatch(REPOSITORY, repo):
        raise ValueError("source")
    candidates = []
    for item in release.get("assets", []):
        name = item["name"]
        if (
            not re.fullmatch(r"[\w.-]+\.dmg", name, re.ASCII)
            or re.search(r"intel|x86|amd64|debug", name, re.IGNORECASE)
            or not 0 < item["size"] <= MAXIMUM
            or not re.fullmatch("sha256:[0-9a-f]{64}", item.get("digest") or "")
        ):
            continue
        if re.fullmatch(
            "https://github.com/"
            + re.escape(repo)
            + r"/releases/download/[\w.+-]+/"
            + re.escape(name),
            item["browser_download_url"],
            re.ASCII,
        ):
            candidates.append(
                {k: item[k] for k in ("name", "size", "digest", "browser_download_url")}
            )
    native = [
        c
        for c in candidates
        if re.search(r"arm64|apple.silicon", c["name"], re.IGNORECASE)
    ]
    if len(native or candidates) != 1:
        raise ValueError("ambiguous or missing signed release candidate")
    return (native or candidates)[0]


def discover(repo):
    if not re.fullmatch(REPOSITORY, repo):
        raise ValueError("source")
    result = httpx.get(
        f"https://api.github.com/repos/{repo}/releases/latest",
        timeout=15,
        trust_env=False,
    )
    result.raise_for_status()
    return choose(repo, result.json())


def version(spec):
    return "pkg-" + sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()[:48]


def sources():
    from .lab_runtime import decode_catalog, read_json

    raw = os.getenv("FAIRY_LAB_SOURCES")
    if not raw:
        return {}
    path = Path(raw)
    try:
        st = path.lstat()
        if (
            path.resolve() != path
            or not stat.S_ISREG(st.st_mode)
            or st.st_uid != os.getuid()
            or st.st_mode & 0o077
        ):
            return {}
        items = read_json(path)
        if not isinstance(items, dict) or len(items) > 128:
            return {}
        valid = {}
        for key, spec in items.items():
            if key.casefold().startswith(("io.fairy.", "com.apple.")):
                continue
            approved = choose(spec["repo"], {"assets": [spec]})
            if spec != dict(approved, repo=spec["repo"], types=spec["types"]):
                continue
            decoded = decode_catalog(
                [{"id": key, "version": version(spec), "types": spec["types"]}]
            )
            if key in decoded and decoded[key]["types"] == spec["types"]:
                valid[key] = spec
        return valid
    except (OSError, KeyError, TypeError, ValueError, RuntimeError, RecursionError):
        return {}


def expand(catalog):
    if not catalog:
        return {}
    result = catalog.copy()
    baseline = next(iter(catalog.values())).get("baseline")
    if not baseline:
        return result
    for key, spec in sources().items():
        result.setdefault(
            key,
            {
                "types": spec["types"],
                "version": version(spec),
                "baseline": baseline,
                "package": True,
            },
        )
    return result


def download(spec, out, check):
    url = spec["browser_download_url"]
    with httpx.Client(trust_env=False, timeout=12) as client:
        for _ in range(4):
            check()
            u = urlsplit(url)
            if u.scheme != "https" or u.netloc not in PLATFORMS:
                raise Stopped("source")
            with client.stream(
                "GET", url, headers={"Accept-Encoding": "identity"}
            ) as response:
                if response.is_redirect:
                    url = urljoin(url, response.headers["location"])
                    continue
                if response.status_code != 200:
                    raise Stopped("source")
                for part in response.iter_raw(512 * 1024):
                    check()
                    if out.tell() + len(part) > spec["size"]:
                        raise Stopped("source")
                    out.write(part)
                return
    raise Stopped("source")


def prepare(folder, job, guard):
    key = job["app"]
    spec = check_source(job)
    target = folder / "Kit/package.dmg"
    try:
        with target.open("xb") as out:
            download(spec, out, guard)
        with target.open("rb") as stream:
            import hashlib

            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        guard()
        if (
            target.stat().st_size != spec["size"]
            or spec["digest"] != "sha256:" + digest
            or sources().get(key) != spec
        ):
            raise Stopped("source")
        with (folder / "Lessons/install.json").open("x") as f:
            json.dump({"bundle": key, "digest": digest}, f)
    except (httpx.HTTPError, KeyError, OSError, ValueError):
        raise Stopped("source") from None


def check_source(job):
    spec = sources().get(job["app"])
    if (
        not spec
        or version(spec) != job["identity"][1]
        or job["format"] not in spec["types"]
    ):
        raise Stopped("source")
    return spec


def verify(job, receipt, live):
    spec = check_source(job)
    if (
        not live
        or job["format"] not in live["types"]
        or receipt
        != {
            "bundle": job["app"],
            "digest": spec["digest"][7:],
            "version": live["version"],
        }
    ):
        raise Stopped("install")
