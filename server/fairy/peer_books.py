"""A pull-only companion for a single owner-selected JSON catalogue.

Run python -m fairy.peer_books --help on the assisting Mac. Only this module and
httpx are needed on that Mac. Never accepts commands, paths or URLs from the host.
"""
import argparse
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import time
from urllib.parse import urlsplit
from uuid import UUID

import httpx

PREFIX = "/v2/peer"
MAX_BYTES = 8 * 1024 * 1024


def _write(path, body):
    stage = path.with_suffix(".next")
    with stage.open("w", encoding="utf-8") as stream:
        json.dump(body, stream)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(stage, path)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def _identity(info):
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_BYTES:
        raise ValueError("invalid_catalog")
    return [info.st_dev, info.st_ino]


def initialize(work, catalog):
    """Pair locally first. The displayed invitation has no bearer credential or file path."""
    catalog = catalog.expanduser().absolute()
    identity = _identity(catalog.lstat())
    work.mkdir(mode=0o700, parents=True, exist_ok=False)
    secret = "fp_" + secrets.token_urlsafe(32)
    identifier = secrets.token_hex(16)
    _write(work / "config.json", {"token": secret, "catalog": identifier,
                                   "source": str(catalog), "identity": identity})
    return {"catalog": identifier, "token_hash": hashlib.sha256(secret.encode()).hexdigest()}


def _lookup(config, title):
    fd = os.open(config["source"], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        if _identity(os.fstat(fd)) != config["identity"]:
            raise ValueError("catalog_changed")
        raw = stream.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError("catalog_too_large")
    books = json.loads(raw)
    if not isinstance(books, list):
        raise ValueError("invalid_catalog")
    found = []
    for item in books:
        if not isinstance(item, dict) or not isinstance(item.get("title"), str):
            raise ValueError("invalid_book")
        if item["title"].strip().casefold() != title.strip().casefold():
            continue
        isbn = str(item.get("isbn", "")).replace("-", "").strip().upper()
        edition = str(item.get("edition", "")).strip()
        found.append({"isbn": isbn if re.fullmatch(r"(?:\d{9}[\dX]|\d{13})", isbn) else "",
                      "edition": edition if re.fullmatch(r"[第0-9年月版次印刷修订增补. -]{1,24}", edition) else ""})
        if len(found) == 5:
            break
    return found


def cycle(work, post):
    # A durable claim before the read prevents a restart or a lost receipt
    # from causing a second read. An incomplete claim stays explicitly unknown.
    if work.is_symlink() or work.stat().st_mode & 0o077:
        raise PermissionError("worker_directory_must_be_private")
    with (work / "config.json").open() as config_file:
        fcntl.flock(config_file, fcntl.LOCK_EX)
        config = json.load(config_file)

        def send(operation, **payload):
            return post(PREFIX + "/" + operation,
                        headers={"Authorization": "Bearer " + config["token"]},
                        json=payload).raise_for_status().json()

        job = send("poll")
        if not job.get("id"):
            return job["status"]
        if job.get("catalog") != config["catalog"] or job.get("action") != "books.lookup":
            raise ValueError("wrong_scope")
        rid = str(UUID(job["id"]))
        receipt = work / (rid + ".json")
        if not receipt.exists():
            if job["status"] == "reconcile":
                return send("receipt", id=rid, status="unknown", matches=[])["status"]
            if job["status"] != "leased" or not re.fullmatch(r"[^\x00-\x1f]{1,120}", job["title"]):
                raise ValueError("invalid_request")
            if datetime.fromisoformat(job["until"]) <= datetime.now(timezone.utc):
                return "expired"
            start = send("start", id=rid, lease=job["lease"])
            if start["status"] != "running":
                return start["status"]
            _write(receipt, {"status": "unknown", "matches": []})
            if datetime.fromisoformat(job["until"]) <= datetime.now(timezone.utc):
                return "expired"
            try:
                found = _lookup(config, job["title"])
            except (ValueError, OSError, RecursionError):
                _write(receipt, {"status": "blocked", "matches": []})
            else:
                _write(receipt, {"status": "completed", "matches": found})
        result = send("receipt", id=rid, **json.loads(receipt.read_text(encoding="utf-8")))
        # Discard returned data on acknowledgement. A tombstone prevents reuse.
        _write(receipt, {"status": "unknown", "matches": []})
        return result["status"]


def main():
    parser = argparse.ArgumentParser(description="只读书目协作端。首次运行用 --pair 选择 JSON 书目。")
    parser.add_argument("--state", type=Path, default=Path.home() / ".fairy-books")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--pair", type=Path, help="仅在本机选择，不上传书目文件")
    group.add_argument("--server", help="Fairy 主机的 HTTPS 地址，例如 https://fairy.example:8443")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    if args.pair:
        print(json.dumps(initialize(args.state, args.pair)))
        return
    url = urlsplit(args.server)
    if (url.scheme != "https" or not url.hostname or url.username or url.password or
            url.query or url.fragment or url.path not in ("", "/")):
        parser.error("仅允许 HTTPS 主机地址")
    with httpx.Client(base_url=args.server, trust_env=False, timeout=8) as client:
        while True:
            try:
                print(cycle(args.state, client.post), flush=True)
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code in (401, 403):
                    raise SystemExit("配对无效或已撤销。")
                print("暂停，等待重新核验。", flush=True)
            except httpx.TransportError:
                print("未连接，保留回执。", flush=True)
            if args.once:
                return
            time.sleep(5)


if __name__ == "__main__":
    main()
