"""Only the operator-pinned FFmpeg adapter can be installed. No shell or package scripts."""
from datetime import datetime
import hashlib
import http.client
import os
import re
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from . import file_plan, link_fetch, resource_gate as gate, resource_video, storage_layout
from .home import _change, _rows
from .service import fail
from .store import Record, view

SCOPE = ("FFmpeg 用于本机生成视频副本。仅接受预设 SHA-256 的独立程序，不收费，不使用管理员权限。"
         "下载到 Fairy 私有目录 state/resource-tools，安装后另行同意运行两个合成样例。"
         "程序使用当前系统账户权限，试验目录不提供系统级隔离。读取个人视频仍需单独指定。"
         "选择卸载可移除这份程序，原有软件保持不变。")
TRANSITIONS = {"download": ("pending", "downloaded"), "install": ("downloaded", "installed"),
               "trial": ("installed", "verified")}


class ToolChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1, strict=True)
    action: Literal["deny", "download", "install", "trial", "uninstall"]


def candidate():
    url = os.getenv("FAIRY_FFMPEG_SOURCE")
    digest = os.getenv("FAIRY_FFMPEG_SHA256", "").lower()
    if not url or not re.fullmatch("[a-f0-9]{64}", digest):
        return None
    try:
        parsed = link_fetch.validate_url(url)
        if parsed.query or not parsed.path or not url.isascii():
            return None
    except ValueError:
        return None
    return {"url": url, "sha256": digest}


def _directory(rid):
    root = storage_layout.state_dir() / "resource-tools"
    folder = root / rid
    if root.is_symlink() or folder.is_symlink():
        fail(409, "invalid_tool_folder")
    return folder


def _matches(path, digest):
    if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == digest


def verified(s):
    # Only use this at execution. Status reads must not hash executable contents.
    for row in s.scalars(_rows("resource_install", "verified")):
        data = view(row)
        if data["candidate"] != candidate():
            continue
        gate.require(s, {"host": data["host"], "epoch": data["epoch"]})
        path = _directory(row.id) / "ffmpeg"
        if _matches(path, data["candidate"]["sha256"]):
            tool = resource_video.Tool.from_path(path)
            if tool.version == data.get("version"):
                return tool
    return None


def _download(target, plan, guard):
    address = link_fetch.validate_url(plan["url"])
    ip = link_fetch.public_addresses(address.hostname)[0]
    conn = link_fetch.PinnedHTTPS(address.hostname, ip)
    try:
        guard()
        conn.request("GET", address.path, headers={"Accept-Encoding": "identity"})
        response = conn.getresponse()
        if response.status != 200:
            fail(409, "tool_download_failed")
        with target.open("xb") as stream:
            while chunk := response.read(1024 * 1024):
                guard()
                if stream.tell() + len(chunk) > 192 * 1024 * 1024:
                    fail(409, "tool_too_large")
                stream.write(chunk)
        if not _matches(target, plan["sha256"]):
            fail(409, "tool_hash_mismatch")
    finally:
        conn.close()


def public(row):
    return {key: view(row).get(key) for key in (
        "id", "status", "revision", "scope", "candidate", "expires", "code", "encoder")}


def remove(folder):
    for filename in ("candidate", "ffmpeg"):
        (folder / filename).unlink(missing_ok=True)


def register(router, db, busy):
    @router.post("/installation")
    def propose():
        plan = candidate()
        if not plan:
            fail(409, "pinned_adapter_required")
        with db.tx() as s:
            stamp = gate.require(s)
            active = s.scalar(_rows("resource_install").where(
                Record.status.in_(("pending", "downloaded", "installed", "approved", "testing", "verified"))).limit(1))
            if active:
                fail(409, "installation_pending")
            row = db.add(s, "owner", "resource_install",
                         {**stamp, "scope": SCOPE, "candidate": plan, "expires": gate.expires(1200)}, "pending")
            return public(row)

    @router.post("/installation/{rid}")
    def decide(rid: str, body: ToolChoice):
        with db.tx() as s:
            row = gate.get(s, rid, "resource_install")
            data = view(row)
            if row.revision != body.revision or row.status in ("denied", "uninstalled", "revoked"):
                fail(409, "installation_changed")
            if body.action in ("deny", "uninstall"):
                if row.status == "verified" and body.action == "deny":
                    fail(409, "use_uninstall")
                remove(_directory(rid))
                _change(row, "denied" if body.action == "deny" else "uninstalled")
                return public(row)
            gate.require(s, data)
            prior, target = TRANSITIONS[body.action]
            if (prior != row.status or data["candidate"] != candidate()
                    or gate.clock() >= datetime.fromisoformat(data["expires"])):
                fail(409, "installation_changed")
            _change(row, "testing" if body.action == "trial" else "approved", action=body.action)
            revision = row.revision

        def check(s):
            row = gate.get(s, rid, "resource_install")
            gate.require(s, data)
            if (row.revision != revision or data["candidate"] != candidate() or
                    gate.clock() >= datetime.fromisoformat(data["expires"])):
                fail(409, "installation_changed")
            return row

        def guard():
            with db.sessions() as s:
                check(s)

        folder = _directory(rid)
        package = folder / "candidate"
        binary = folder / "ffmpeg"
        extra = {}
        try:
            if body.action == "download":
                folder.mkdir(mode=0o700, parents=True, exist_ok=False)
                _download(package, data["candidate"], guard)
            elif body.action == "install":
                if not _matches(package, data["candidate"]["sha256"]):
                    fail(409, "tool_hash_mismatch")
                with db.tx() as s:
                    check(s)
                    package.rename(binary)
                    binary.chmod(0o500)
            else:
                if not _matches(binary, data["candidate"]["sha256"]):
                    fail(409, "tool_hash_mismatch")
                tool = resource_video.Tool.from_path(binary)
                with resource_video.SLOT:
                    encoder = resource_video.trial(tool, busy, guard)
                extra.update(version=tool.version, encoder=encoder, tests=2)
            with db.tx() as s:
                row = check(s)
                _change(row, target, **extra)
                if body.action == "install":
                    file_plan.produced(db, s, binary.absolute(), origin="tool", task_id=rid,
                                       digest=data["candidate"]["sha256"])
                return public(row)
        except (OSError, ValueError, HTTPException, http.client.HTTPException) as exc:
            remove(folder)
            with db.tx() as s:
                row = gate.get(s, rid, "resource_install")
                if row.revision == revision:
                    code = exc.detail if isinstance(exc, HTTPException) else "tool_verification_failed"
                    _change(row, "failed", code=code)
                return public(row)
